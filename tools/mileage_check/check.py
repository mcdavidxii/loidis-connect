"""Run the address and mileage checker on loopback."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import getpass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import re
import sys
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener
import unicodedata
from uuid import uuid4

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PRIVATE = REPO / "data" / "private"
sys.path[:0] = [str(REPO / "engine"), str(REPO / "service")]

from loidis_rota.models import Location
from loidis_service.routing import METRES_PER_MILE, OsrmClient, road_provider
from loidis_service.safe_http import NoRedirect

POSTCODE = re.compile(r"\b([a-z]{1,2}\d[a-z\d]?)\s*(\d[a-z]{2})\b", re.I)
COORDINATES = re.compile(r"\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*")
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/workspace.css": ("../workspace.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
MAX_BODY = 4096
DEFAULT_SNAPSHOT = PRIVATE / "trial" / "api_raw"
STREET_WORDS = {"rd": "road", "ave": "avenue", "ln": "lane", "dr": "drive", "cl": "close"}


class InputError(ValueError):
    pass


def location(lat, lon):
    lat, lon = float(lat), float(lon)
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        raise InputError("Enter valid latitude and longitude.")
    return Location(lat, lon)


def parse_pin(value):
    match = COORDINATES.fullmatch(value)
    return location(*match.groups()) if match else None


def place_result(pin, match):
    return {"coordinates": f"{pin.lat:.6f}, {pin.lon:.6f}", "match": match}


def words(value):
    letters = unicodedata.normalize("NFKD", value).casefold()
    letters = "".join(c for c in letters if not unicodedata.combining(c))
    return re.findall(r"[^\W_]+", letters)


def text_key(value):
    return " ".join(STREET_WORDS.get(word, word) for word in words(value))


def address_parts(value):
    match = POSTCODE.search(value)
    postcode = "".join(match.groups()).casefold() if match else ""
    locality = POSTCODE.sub(" ", value)
    locality = re.sub(r"\b(?:united kingdom|great britain|uk|england)\b", " ", locality, flags=re.I)
    return text_key(locality), postcode


@dataclass(frozen=True)
class SavedAddress:
    variants: frozenset[str]
    postcode: str
    pin: Location

    def matches(self, name, postcode):
        return (not postcode or self.postcode == postcode) and (not name or name in self.variants)


@dataclass(frozen=True)
class SavedClient:
    label: str
    aliases: tuple[str, ...]
    detail: str
    pin: Location


def saved_address(record):
    attributes = record.get("attributes") or {}
    geocode = (record.get("meta") or {}).get("geocoding") or {}
    if geocode.get("status") != "success":
        return None
    try:
        pin = location(geocode["latitude"], geocode["longitude"])
    except (KeyError, ValueError, TypeError):
        return None
    line1, line2, town, county, postcode = (
        attributes.get(key) or "" for key in ("line_1", "line_2", "town", "county", "post_code")
    )
    _, code = address_parts(postcode)
    streets = (line1, f"{line1} {line2}") if line1 else ()
    tails = ("", town, f"{town} {county}")
    variants = frozenset(text_key(f"{street} {tail}") for street in streets for tail in tails)
    return SavedAddress(variants, code, pin)


class AddressIndex:
    def __init__(self, addresses, clients=None):
        self.addresses = addresses
        self.clients = clients if clients is not None else {}

    @classmethod
    def from_snapshot(cls, directory):
        def read(filename, default):
            path = directory / filename
            if not path.is_file():
                return default
            if path.resolve().parent != directory:
                raise InputError("The saved snapshot files must stay in the selected private folder.")
            with path.open(encoding="utf-8") as stream:
                return json.load(stream)

        clients = {}
        saved = []
        for row in read("clients.json", []):
            relationships = row.get("relationships") or {}
            record = relationships.get("preferred_address") or {}
            address = saved_address(record)
            if not address:
                continue
            saved.append(address)
            person = (relationships.get("person") or {}).get("attributes") or {}
            first = (person.get("first_name") or person.get("preferred_name") or "").strip()
            last = (person.get("last_name") or "").strip()
            label = f"{first} {last}".strip()
            if not label:
                continue
            preferred = (person.get("preferred_name") or first).strip()
            aliases = tuple(dict.fromkeys(" ".join(words(name)) for name in (label, f"{preferred} {last}")))
            attributes = record.get("attributes") or {}
            detail = " · ".join(part for part in (attributes.get("town"), attributes.get("post_code")) if part)
            clients[uuid4().hex] = SavedClient(label, aliases, detail, address.pin)

        for addresses in read("carer_addresses.json", {}).values():
            for record in addresses:
                address = saved_address(record)
                if address:
                    saved.append(address)
        return cls(saved, clients)

    def search_clients(self, value):
        query = words(value)
        text = " ".join(query)
        if len("".join(query)) < 2:
            return []
        matches = []
        for key, client in self.clients.items():
            for alias in client.aliases:
                if all(any(word.startswith(part) for word in alias.split()) for part in query):
                    matches.append((text not in client.aliases, client.label.casefold(), client.detail, key, client))
                    break
        return [
            {"id": key, "label": client.label, "detail": client.detail}
            for _, _, _, key, client in sorted(matches)[:8]
        ]

    def select_client(self, key, label):
        client = self.clients.get(key)
        if not client or words(client.label) != words(label):
            raise InputError("Choose the saved client again to refresh their pin.")
        return client.pin, "CareLineLive client pin"

    def lookup(self, value, label):
        pin = parse_pin(value)
        if pin:
            return pin, "Entered coordinates"
        name, postcode = address_parts(value)
        candidates = {record.pin for record in self.addresses if (name or postcode) and record.matches(name, postcode)}
        if len(candidates) != 1:
            message = "matches more than one saved pin" if candidates else "has no matching saved pin"
            raise InputError(f"The {label} {message}. Enter the full address and postcode or paste coordinates.")
        return candidates.pop(), "CareLineLive saved pin"

    def is_private(self, value):
        pin = parse_pin(value)
        if pin:
            return any(abs(pin.lat - row.pin.lat) <= .0001 and abs(pin.lon - row.pin.lon) <= .0001
                       for row in self.addresses)
        name, postcode = address_parts(value)
        name_text = " ".join(words(value))
        return (any(row.matches(name, postcode) for row in self.addresses if name or postcode)
                or any(name_text in client.aliases for client in self.clients.values()))


def typed(payload, key, required=True):
    value = payload.get(key, "")
    if not isinstance(value, str) or len(value) > 256 or (required and not value.strip()):
        raise InputError(f"Enter a valid {key} of up to 256 characters.")
    return value.strip()


def alternate_pin(value):
    pin = parse_pin(value)
    if not pin:
        raise InputError("Enter alternate pins as latitude, longitude.")
    return pin


def route_summary(miles, minutes):
    return {"miles": miles, "minutes": minutes}


class LocalRoads:
    def __init__(self, dorset_port, leeds_port):
        self.ports = {"Dorset": dorset_port, "West Yorkshire": leeds_port}

    def distance(self, a, b):
        if a == b:
            return route_summary(0, 0)
        area_a = "Dorset" if a.lat < 52 else "West Yorkshire"
        area_b = "Dorset" if b.lat < 52 else "West Yorkshire"
        if area_a != area_b:
            return None
        port = self.ports[area_a]
        osrm = OsrmClient(f"http://127.0.0.1:{port}")
        osrm._opener = build_opener(ProxyHandler({}), NoRedirect())
        provider, _ = road_provider(area_a, [a, b], client=osrm)
        trip = provider.table.get((a, b)) if provider else None
        return route_summary(trip[1], trip[0]) if trip is not None else None


class PublicGoogle:
    def __init__(self, key):
        self.key = key
        self.opener = build_opener(NoRedirect())

    def request(self, request):
        try:
            with self.opener.open(request, timeout=10) as response:
                return json.load(response)
        except (OSError, RuntimeError, ValueError):
            raise InputError("Google could not complete the request. Check the API settings or use the Maps link.") from None

    def geocode(self, address):
        url = "https://maps.googleapis.com/maps/api/geocode/json?" + urlencode(
            {"address": address, "key": self.key}
        )
        response = self.request(Request(url))
        if response.get("status") not in {"OK", "ZERO_RESULTS"}:
            raise InputError("Google Geocoding is unavailable. Check the API key restrictions and billing.")
        results = response.get("results", [])
        if len(results) != 1 or results[0].get("partial_match"):
            raise InputError("Google did not find one precise public address. Add the town and postcode.")
        try:
            result = results[0]["geometry"]
            pin = result["location"]
            return location(pin["lat"], pin["lng"]), result.get("location_type") or "Google geocode"
        except (KeyError, ValueError, TypeError):
            raise InputError("Google returned an unusable pin.") from None

    def route(self, origin, destination):
        def waypoint(value):
            if isinstance(value, Location):
                return {"location": {"latLng": {"latitude": value.lat, "longitude": value.lon}}}
            return {"address": value}

        body = {
            "origin": waypoint(origin), "destination": waypoint(destination),
            "travelMode": "DRIVE", "routingPreference": "TRAFFIC_UNAWARE",
        }
        response = self.request(Request(
            "https://routes.googleapis.com/directions/v2:computeRoutes",
            method="POST", data=json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json", "X-Goog-Api-Key": self.key,
                "X-Goog-FieldMask": "routes.distanceMeters,routes.duration",
            },
        ))
        try:
            route = response["routes"][0]
            return route_summary(route["distanceMeters"] / METRES_PER_MILE, float(route["duration"][:-1]) / 60)
        except (IndexError, KeyError, TypeError, ValueError):
            raise InputError("Google did not return a driving route for those locations.") from None


class Checker:
    def __init__(self, index, roads, google=None):
        self.index = index
        self.roads = roads
        self.google = google

    def local_clients(self, payload):
        return {"clients": self.index.search_clients(typed(payload, "query", required=False))}

    def local_place(self, payload, label):
        value = typed(payload, label)
        client = typed(payload, f"{label}ClientId", required=False)
        if client:
            return self.index.select_client(client, value)
        return self.index.lookup(value, label)

    def local(self, payload):
        a, ma = self.local_place(payload, "origin")
        b, mb = self.local_place(payload, "destination")
        entered_a = typed(payload, "originPin", required=False)
        entered_b = typed(payload, "destinationPin", required=False)
        saved = self.roads.distance(a, b)
        alternate = None
        if entered_a or entered_b:
            x = alternate_pin(entered_a) if entered_a else a
            y = alternate_pin(entered_b) if entered_b else b
            alternate = self.roads.distance(x, y)
        notice = None
        if saved is None or ((entered_a or entered_b) and alternate is None):
            notice = "A road distance is unavailable. Check that the local road server is running and both pins are on the same map."
        return {
            "places": {"origin": place_result(a, ma), "destination": place_result(b, mb)},
            "saved": saved, "alternate": alternate, "notice": notice,
        }

    def public_inputs(self, payload):
        origin, destination = typed(payload, "origin"), typed(payload, "destination")
        pins = typed(payload, "originPin", False), typed(payload, "destinationPin", False)
        if any(self.index.is_private(v) for v in (origin, destination, *pins) if v):
            raise InputError("A saved private address or pin was detected. Use the local checker for it.")
        return origin, destination, pins

    def public_link(self, payload):
        origin, destination, _ = self.public_inputs(payload)
        url = "https://www.google.com/maps/dir/?" + urlencode(
            {"api": "1", "origin": origin, "destination": destination, "travelmode": "driving"}
        )
        if len(url) > 2048:
            raise InputError("Shorten the public addresses to open the Maps link.")
        return {"url": url}

    def public_compare(self, payload):
        if not self.google:
            raise InputError("The Google API is off. You can open the public route in Google Maps.")
        origin, destination, pins = self.public_inputs(payload)
        if parse_pin(origin) or parse_pin(destination):
            raise InputError("Enter public addresses in the address fields and coordinates in the pin fields.")
        manual = [alternate_pin(v) if v else None for v in pins]
        a, ma = self.google.geocode(origin)
        b, mb = self.google.geocode(destination)
        if any(self.index.is_private(place_result(p, "")["coordinates"]) for p in (a, b)):
            raise InputError("A saved private pin was resolved. Use the local checker for it.")
        return {
            "places": {"origin": place_result(a, ma), "destination": place_result(b, mb)},
            "addressRoute": self.google.route(origin, destination),
            "pinRoute": self.google.route(manual[0] or a, manual[1] or b),
        }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def send_body(self, code, content_type, body):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def reply(self, code, body):
        self.send_body(code, "application/json; charset=utf-8", json.dumps(body, allow_nan=False).encode())

    def is_local(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def do_GET(self):
        if not self.is_local():
            return self.reply(403, {"error": "Open the checker using its 127.0.0.1 address."})
        if self.path == "/api/config":
            return self.reply(200, {"googleEnabled": self.server.checker.google is not None})
        asset = STATIC.get(self.path)
        if not asset:
            return self.reply(404, {"error": "Page unavailable."})
        filename, media = asset
        self.send_body(200, media, (HERE / filename).read_bytes())

    def do_POST(self):
        origin = f"http://127.0.0.1:{self.server.server_port}"
        if not self.is_local() or self.headers.get("Origin") != origin:
            return self.reply(403, {"error": "The checker only accepts requests from its own local page."})
        methods = {
            "/api/local/compare": self.server.checker.local,
            "/api/local/clients": self.server.checker.local_clients,
            "/api/public/link": self.server.checker.public_link,
            "/api/public/compare": self.server.checker.public_compare,
        }
        method = methods.get(self.path)
        if not method:
            return self.reply(404, {"error": "Page unavailable."})
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, {"error": "Send a JSON request from the checker."})
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= MAX_BODY:
                raise InputError("The address request is too large or empty.")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise InputError("Enter two addresses in the checker.")
            result = method(payload)
        except InputError as exc:
            return self.reply(400, {"error": str(exc)})
        except (ValueError, TypeError, OSError, KeyError):
            return self.reply(400, {"error": "The comparison could not be read. Check the addresses and try again."})
        audit = {"/api/local/compare": "local mileage lookup", "/api/local/clients": "local client search"}
        if event := audit.get(self.path):
            print(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')} {event}", flush=True)
        return self.reply(200, result)


def port_number(value):
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("Enter a TCP port from 1 to 65535.")
    return port


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=port_number, default=8787)
    parser.add_argument("--dorset-port", type=port_number, default=5001)
    parser.add_argument("--leeds-port", type=port_number, default=5002)
    parser.add_argument("--snapshot-dir", type=Path, default=DEFAULT_SNAPSHOT)
    parser.add_argument("--google", action="store_true", help="Prompt for a Google key for public address comparison.")
    args = parser.parse_args()
    directory = args.snapshot_dir.resolve()
    if not directory.is_relative_to(PRIVATE.resolve()):
        parser.error("The address snapshot must stay inside data/private.")
    try:
        index = AddressIndex.from_snapshot(directory)
    except (InputError, OSError, ValueError, TypeError):
        parser.error("The saved address snapshot could not be read.")
    google = None
    if args.google:
        if not sys.stdin.isatty():
            parser.error("Run --google from an interactive terminal so the key can be entered securely.")
        key = getpass.getpass("Google Maps Platform key for public tests: ").strip()
        if not key:
            parser.error("Enter a key or start without --google.")
        google = PublicGoogle(key)
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.checker = Checker(index, LocalRoads(args.dorset_port, args.leeds_port), google)
        print(f"Open http://127.0.0.1:{args.port}", flush=True)
        print(f"Loaded {len(index.addresses)} saved address pins and {len(index.clients)} searchable clients.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
