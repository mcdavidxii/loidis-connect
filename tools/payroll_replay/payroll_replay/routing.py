"""Road distances between two places, behind a small interface so tests use a fake.

The only network access in this tool is HTTP to a loopback OSRM server (127.0.0.1, localhost,
::1), and only from this module. Any other URL is refused. Coordinates never appear in error
messages, logs or output: failures record the exception class name only."""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Tuple

try:  # Python 3.8+
    from typing import Protocol
except ImportError:  # pragma: no cover
    Protocol = object  # type: ignore

from .util import InputError

Coord = Tuple[float, float]  # (latitude, longitude)
LegResult = Optional[Tuple[Decimal, Decimal]]  # (miles, minutes)

METRES_PER_MILE = Decimal("1609.344")
MAX_TABLE_CELLS = 1500  # per request; the OSRM server allows 2000 coordinates per table
MAX_POINTS = 1900
TIMEOUT_S = 30
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def check_loopback_url(url: str) -> str:
    """Return the URL without a trailing slash, or raise InputError if it is not http to loopback."""
    try:
        u = urllib.parse.urlparse(str(url).strip())
        host, scheme, port = u.hostname, u.scheme, u.port
    except ValueError:
        raise InputError("OSRM URL is not valid; only http://127.0.0.1 or http://localhost is allowed.")
    if scheme != "http" or host not in LOOPBACK_HOSTS or u.username or u.password:
        raise InputError("OSRM URL refused: only http to 127.0.0.1, localhost or ::1 is allowed.")
    return str(url).strip().rstrip("/")


def _pt(c: Coord) -> Coord:
    return (round(float(c[0]), 6), round(float(c[1]), 6))


class Router(Protocol):
    def leg(self, a: Coord, b: Coord) -> LegResult:
        """Road miles and minutes from a to b, or None if unknown."""
        ...


class RedirectRefused(Exception):
    """A loopback server tried to send us elsewhere. Carries no URL."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # refuse every redirect, never follow or look at the target
        raise RedirectRefused("redirect refused")


class OsrmRouter:
    """Loopback OSRM /table, cached in memory. Never raises from `leg`: failure gives None and is
    recorded in `errors` (exception class names only)."""

    def __init__(self, base_url: str, timeout: float = TIMEOUT_S) -> None:
        self.base = check_loopback_url(base_url)
        self.timeout = timeout
        self.cache: Dict[Tuple[Coord, Coord], Tuple[Decimal, Decimal]] = {}
        self.errors: List[str] = []
        self.down = False
        self.requests = 0
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    # -- network
    def _get(self, path: str, params: dict) -> dict:
        url = "%s%s?%s" % (self.base, path, urllib.parse.urlencode(params, safe=";,"))
        self.requests += 1
        try:
            req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
            with self._opener.open(req, timeout=self.timeout) as r:
                body = json.loads(r.read())
        except Exception as e:  # noqa: BLE001 - the class name is all we keep
            raise _OsrmError(type(e).__name__)
        if not isinstance(body, dict) or body.get("code") != "Ok":
            raise _OsrmError("BadAnswer")
        return body

    def prepare(self, points: Iterable[Coord]) -> None:
        """Fetch the distance table for every pair of these points in a few requests."""
        pts = sorted({_pt(p) for p in points})
        if len(pts) < 2 or len(pts) > MAX_POINTS or self.down:
            return
        try:
            self._table(pts)
        except _OsrmError as e:
            self.down = True
            self.errors.append(str(e))

    def _table(self, pts: List[Coord]) -> None:
        n = len(pts)
        coords = ";".join("%.6f,%.6f" % (p[1], p[0]) for p in pts)  # OSRM wants lon,lat
        rows_per = max(1, MAX_TABLE_CELLS // n)
        for start in range(0, n, rows_per):
            idx = list(range(start, min(n, start + rows_per)))
            body = self._get("/table/v1/driving/" + coords,
                             {"annotations": "duration,distance", "sources": ";".join(map(str, idx))})
            dur, dist = body.get("durations"), body.get("distances")
            if not isinstance(dur, list) or not isinstance(dist, list) or len(dist) != len(idx):
                raise _OsrmError("BadAnswer")
            for r, i in enumerate(idx):
                for j in range(n):
                    try:
                        m, s = dist[r][j], dur[r][j]
                    except (IndexError, TypeError):
                        raise _OsrmError("BadAnswer")
                    if m is None or s is None:
                        continue
                    self.cache[(pts[i], pts[j])] = (
                        (Decimal(str(m)) / METRES_PER_MILE).quantize(Decimal("0.0001")),
                        (Decimal(str(s)) / 60).quantize(Decimal("0.01")))

    # -- Router
    def leg(self, a: Coord, b: Coord) -> LegResult:
        a, b = _pt(a), _pt(b)
        if a == b:
            return Decimal(0), Decimal(0)
        hit = self.cache.get((a, b))
        if hit is not None or self.down:
            return hit
        try:  # a pair not in the prepared table: ask for just these two points
            self._table(sorted({a, b}))
        except _OsrmError as e:
            self.down = True
            self.errors.append(str(e))
            return None
        return self.cache.get((a, b))


class _OsrmError(Exception):
    """Carries an exception class name only."""


def _haversine_miles(a: Coord, b: Coord) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 3958.7613 * 2 * math.asin(math.sqrt(h))


class FakeRouter:
    """For tests. `table` maps (a, b) to (miles, minutes); a pair missing from a given table is
    unknown (None). Without a table: straight-line miles x `factor`, 2 minutes per mile.
    `fail=True` makes every leg unknown."""

    def __init__(self, table: Optional[Dict[Tuple[Coord, Coord], Tuple[object, object]]] = None,
                 factor: str = "1.3", fail: bool = False) -> None:
        self.table = None if table is None else {
            (_pt(a), _pt(b)): (Decimal(str(m)), Decimal(str(t))) for (a, b), (m, t) in table.items()}
        self.factor = Decimal(factor)
        self.fail = fail
        self.errors: List[str] = ["Fake"] if fail else []
        self.down = fail
        self.calls = 0

    def leg(self, a: Coord, b: Coord) -> LegResult:
        self.calls += 1
        a, b = _pt(a), _pt(b)
        if self.fail:
            return None
        if a == b:
            return Decimal(0), Decimal(0)
        if self.table is not None:
            return self.table.get((a, b)) or self.table.get((b, a))
        miles = (Decimal(str(_haversine_miles(a, b))) * self.factor).quantize(Decimal("0.0001"))
        return miles, (miles * 2).quantize(Decimal("0.01"))


class RouterSet:
    """Routers by region. `default` serves any region without its own."""

    def __init__(self, by_region: Optional[Dict[str, object]] = None, default: Optional[object] = None) -> None:
        self.by_region = dict(by_region or {})
        self.default = default

    def for_region(self, region: Optional[str]) -> Optional[object]:
        return self.by_region.get(region or "", self.default)

    def all(self) -> List[object]:
        out = list(self.by_region.values())
        if self.default is not None:
            out.append(self.default)
        return out

    def __bool__(self) -> bool:
        return bool(self.by_region) or self.default is not None


def osrm_routers(urls: Dict[str, str]) -> RouterSet:
    return RouterSet({region: OsrmRouter(url) for region, url in urls.items()})
