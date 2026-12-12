"""Where clients and carers are, from a CareLineLive API snapshot folder (read from disk only).

Mirrors how service/loidis_service/cll.py reads the snapshot (this tool must not import service/).
Coordinates are held in memory for routing and are never printed, logged or written."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Set, Tuple

from .routing import Coord
from .util import InputError

_TITLES = {"mr", "mrs", "miss", "ms", "dr", "mx", "master", "sir", "lady", "rev", "prof"}


def name_key(text: object) -> FrozenSet[str]:
    """Order- and case-tolerant name: 'Surname, First' and 'First Surname' give the same set."""
    words = re.findall(r"[a-z0-9']+", str(text or "").lower())
    return frozenset(w for w in words if w not in _TITLES)


def _geo(owner: Optional[dict]) -> Optional[Coord]:
    geo = ((owner or {}).get("meta") or {}).get("geocoding") or {}
    if geo.get("status") == "success" and geo.get("latitude") is not None and geo.get("longitude") is not None:
        try:
            return float(geo["latitude"]), float(geo["longitude"])
        except (TypeError, ValueError):
            return None
    return None


def _load(folder: Path, name: str):
    try:
        return json.loads((folder / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise InputError("Cannot read %s in the snapshot folder." % name)


def _client_label(client: dict) -> str:
    relationships = client.get("relationships")
    if not isinstance(relationships, dict):
        return ""
    person = relationships.get("person")
    if not isinstance(person, dict) or not isinstance(person.get("attributes"), dict):
        return ""
    attributes = person["attributes"]
    first = attributes.get("first_name") or attributes.get("preferred_name") or ""
    last = attributes.get("last_name") or ""
    if not isinstance(first, str) or not isinstance(last, str):
        return ""
    return " ".join((first + " " + last).split())


@dataclass
class Locations:
    clients: Dict[str, Coord] = field(default_factory=dict)  # API client id -> coordinate
    carers: Dict[str, Optional[Coord]] = field(default_factory=dict)  # API carer id -> home (None if no geocode)
    carer_names: Dict[str, List[FrozenSet[str]]] = field(default_factory=dict)
    clients_in_snapshot: int = 0
    client_display_names: Dict[str, str] = field(default_factory=dict, repr=False)  # local UI only
    ambiguous_client_ids: Set[str] = field(default_factory=set, repr=False)

    def match_carers(self, display: Dict[str, str]) -> Tuple[Dict[str, str], List[str], List[str]]:
        """Tool carer key -> API carer id by normalised name. Returns (matched, unmatched keys,
        ambiguous keys). An exact word-set match wins; otherwise one name containing the other."""
        matched: Dict[str, str] = {}
        unmatched: List[str] = []
        ambiguous: List[str] = []
        for key in sorted(display):
            nk = name_key(display[key])
            if not nk:
                unmatched.append(key)
                continue
            exact = sorted({cid for cid, sets in self.carer_names.items() if nk in sets})
            if len(exact) == 1:
                matched[key] = exact[0]
                continue
            if len(exact) > 1:
                ambiguous.append(key)
                continue
            loose = sorted({cid for cid, sets in self.carer_names.items()
                            if any(s and (nk <= s or s <= nk) for s in sets)})
            if len(loose) == 1:
                matched[key] = loose[0]
            elif loose:
                ambiguous.append(key)
            else:
                unmatched.append(key)
        return matched, unmatched, ambiguous


def load_snapshot(folder: Path) -> Locations:
    folder = Path(folder)
    if not folder.is_dir():
        raise InputError("Snapshot folder not found.")
    loc = Locations()
    carers = _load(folder, "carers.json")
    addrs = _load(folder, "carer_addresses.json")
    clients = _load(folder, "clients.json")
    if not isinstance(carers, list) or not isinstance(clients, list) or not isinstance(addrs, dict):
        raise InputError("Snapshot files have an unexpected shape (carers/clients lists, carer_addresses object).")
    for c in carers:
        cid = str(c.get("id"))
        person = ((c.get("relationships") or {}).get("person") or {}).get("attributes") or {}
        first, last, pref = (person.get(k) or "" for k in ("first_name", "last_name", "preferred_name"))
        sets = [s for s in (name_key("%s %s" % (first, last)), name_key("%s %s" % (pref, last))) if s]
        loc.carer_names[cid] = list(dict.fromkeys(sets))
        a = addrs.get(cid) or []
        loc.carers[cid] = _geo(a[0]) if a else None
    seen_client_ids = set()
    for c in clients:
        raw_id = c.get("id")
        cid = str(raw_id) if isinstance(raw_id, (str, int)) and not isinstance(raw_id, bool) else ""
        if cid:
            if cid in seen_client_ids:
                loc.ambiguous_client_ids.add(cid)
                loc.client_display_names.pop(cid, None)
            seen_client_ids.add(cid)
            label = _client_label(c)
            if label and cid not in loc.ambiguous_client_ids:
                loc.client_display_names[cid] = label
        pref = ((c.get("relationships") or {}).get("preferred_address") or {})
        g = _geo(pref)
        if g is not None:
            loc.clients[str(c.get("id"))] = g
    loc.clients_in_snapshot = len(clients)
    return loc
