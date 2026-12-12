"""Carer-days: one carer's visits on one date in time order, with legs between them.

Legs: home to first visit, visit to visit, last visit to home. Home legs are built and measured
but are marked not paid unless the `pay_home_legs` setting is on (owner rule 2026-12-12).
Cancelled bookings stay in the day (CareLineLive booked mileage includes them; removing one is an
office action). Pure functions over a router; no output and no coordinates in any message."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

from .model import Booking, Inputs
from .routing import Coord, RouterSet
from .util import norm, parse_clock

HOME = "HOME"
ZERO = Decimal(0)
NO_START = 10 ** 6
NO_PLACE_TYPE = "no place for booking type"


@dataclass
class Visit:
    booking_id: str
    client_id: str
    day: date
    start: Optional[int]  # minutes after midnight
    minutes: int
    btype: str
    cancelled: bool
    coord: Optional[Coord]
    region: Optional[str]
    skip_reason: str = ""  # "" if located, else why the visit has no place


@dataclass
class Leg:
    frm: str  # booking id or HOME
    to: str
    miles: Optional[Decimal]
    minutes: Optional[Decimal]
    paid: bool
    home: bool
    missing_place: bool = False  # an end has no coordinate (carer home unknown)


@dataclass
class CarerDay:
    key: str
    day: date
    home: Optional[Coord]
    region: Optional[str]
    visits: List[Visit] = field(default_factory=list)  # every allocated visit, in time order
    legs: List[Leg] = field(default_factory=list)
    ambiguous: bool = False  # two located visits tie on start time (or have none)

    def located(self) -> List[Visit]:
        return [v for v in self.visits if v.skip_reason == ""]

    def routable(self) -> List[Visit]:
        """Visits that belong in the route: the located ones plus any visit whose place is missing for a reason the
        office should fix. Those stay in the route with no coordinate, so the legs touching them are "not measured"
        (unknown miles) instead of being dropped, which would silently shorten the route. Only visits of a type
        that needs no journey (settings: no_location_types) are left out on purpose."""
        return [v for v in self.visits if v.skip_reason != NO_PLACE_TYPE]

    def has_visit(self, booking_id: str) -> bool:
        return any(v.booking_id == booking_id for v in self.visits)


def order_visits(visits: Iterable[Visit]) -> Tuple[List[Visit], bool]:
    """Time order; ties (or missing starts on two or more visits) set the ambiguous flag."""
    vs = sorted(visits, key=lambda v: (v.start if v.start is not None else NO_START, v.booking_id))
    starts = Counter(v.start if v.start is not None else NO_START for v in vs)
    return vs, any(n > 1 for n in starts.values())


def compute_legs(visits: Iterable[Visit], home: Optional[Coord], router, pay_home: bool) -> Tuple[List[Leg], bool]:
    """Legs for these located visits. `router` may be None (all miles unknown)."""
    vs, ambiguous = order_visits(visits)
    legs: List[Leg] = []
    if not vs:
        return legs, ambiguous

    def make(a_id: str, a: Optional[Coord], b_id: str, b: Optional[Coord], is_home: bool) -> Leg:
        paid = pay_home if is_home else True
        if a is None or b is None:
            return Leg(a_id, b_id, None, None, paid, is_home, missing_place=True)
        r = router.leg(a, b) if router is not None else None
        return Leg(a_id, b_id, r[0] if r else None, r[1] if r else None, paid, is_home)

    legs.append(make(HOME, home, vs[0].booking_id, vs[0].coord, True))
    for a, b in zip(vs, vs[1:]):
        legs.append(make(a.booking_id, a.coord, b.booking_id, b.coord, False))
    legs.append(make(vs[-1].booking_id, vs[-1].coord, HOME, home, True))
    return legs, ambiguous


def paid_miles(legs: Iterable[Leg], excluded: FrozenSet[Tuple[str, str]] = frozenset()) -> Optional[Decimal]:
    """Sum of paid legs, or None if any paid leg is unknown."""
    total = ZERO
    for l in legs:
        if not l.paid or (l.frm, l.to) in excluded:
            continue
        if l.miles is None:
            return None
        total += l.miles
    return total


def sum_legs(legs: Iterable[Leg], home: Optional[bool], attr: str = "miles",
             only_paid: bool = False) -> Optional[Decimal]:
    """Sum miles or minutes over home legs (True), visit-to-visit legs (False) or both (None)."""
    total = ZERO
    for l in legs:
        if (home is not None and l.home != home) or (only_paid and not l.paid):
            continue
        v = getattr(l, attr)
        if v is None:
            return None
        total += v
    return total


@dataclass
class DayBook:
    days: Dict[Tuple[str, date], CarerDay] = field(default_factory=dict)
    bookings: Dict[str, Booking] = field(default_factory=dict)  # in-period bookings by id
    homes: Dict[str, Optional[Coord]] = field(default_factory=dict)  # carer key -> home coordinate
    routers: Optional[RouterSet] = None
    pay_home: bool = False
    visit_template: Dict[str, Visit] = field(default_factory=dict)  # booking id -> visit (carer-independent)
    # counts for the console
    bookings_skipped: Counter = field(default_factory=Counter)  # reason -> bookings (a booking counts once)
    skipped_clients: Counter = field(default_factory=Counter)  # client id -> visits skipped for no coordinate
    skipped_ids: Dict[str, List[str]] = field(default_factory=lambda: defaultdict(list))
    ambiguous_days: Dict[str, List[date]] = field(default_factory=lambda: defaultdict(list))
    clients_total: int = 0
    clients_located: int = 0

    def router_for(self, region: Optional[str]):
        return self.routers.for_region(region) if self.routers else None

    def legs_for(self, key: str, day: date, visits: Iterable[Visit], region: Optional[str]) -> Tuple[List[Leg], bool]:
        return compute_legs(visits, self.homes.get(key), self.router_for(region), self.pay_home)

    def all_legs(self) -> List[Leg]:
        return [l for d in self.days.values() for l in d.legs]


def booking_region(b: Booking, team_regions: Dict[str, str]) -> Optional[str]:
    regions = {team_regions.get(t) for t in b.teams}
    if not b.teams or None in regions or len(regions) != 1:
        return None
    return next(iter(regions))


def make_visit(b: Booking, coords: Dict[str, Coord], inp: Inputs) -> Visit:
    st = inp.settings
    region = booking_region(b, st.team_regions)
    reason, coord = "", None
    if norm(b.btype) in st.no_location_types:
        reason = "no place for booking type"
    elif not b.client_id:
        reason = "no client id"
    elif b.client_id not in coords:
        reason = "no client coordinate"
    elif region is None:
        reason = "unknown team"
    else:
        coord = coords[b.client_id]
    return Visit(b.booking_id, b.client_id, b.day, parse_clock(b.start), b.minutes, b.btype,
                 b.cancelled, coord, region, reason)


def build_days(inp: Inputs, client_coords: Dict[str, Coord], carer_homes: Dict[str, Optional[Coord]],
               routers: Optional[RouterSet], issues_add) -> DayBook:
    """Build every carer-day in the period. `issues_add(item, detail, key_or_None)` records review items."""
    st, rs = inp.settings, inp.resolver
    book = DayBook(homes=dict(carer_homes), routers=routers, pay_home=st.pay_home_legs)
    groups: Dict[Tuple[str, date], List[Visit]] = defaultdict(list)
    clients_seen: Set[str] = set()
    for b in inp.bookings:
        if not (inp.period_start <= b.day <= inp.period_end):
            continue
        if inp.teams and not (set(b.teams) & set(inp.teams)):
            continue
        if b.cancelled and not st.include_cancelled:
            continue
        if not b.carers:
            continue
        book.bookings[b.booking_id] = b
        v = make_visit(b, client_coords, inp)
        book.visit_template[b.booking_id] = v
        if b.client_id:
            clients_seen.add(b.client_id)
        if v.skip_reason:
            book.bookings_skipped[v.skip_reason] += 1
            if v.skip_reason == "no client coordinate":
                book.skipped_clients[b.client_id] += 1
            book.skipped_ids[v.skip_reason].append(b.booking_id)
        seen: Set[str] = set()
        for c in b.carers:
            k = rs.key(c)
            if k in seen:
                continue
            seen.add(k)
            groups[(k, b.day)].append(v)
    book.clients_total = len(clients_seen)
    book.clients_located = sum(1 for c in clients_seen if c in client_coords)

    # One distance table per region, over every place the period uses.
    if routers:
        pts: Dict[Optional[str], Set[Coord]] = defaultdict(set)
        for (k, d), vs in groups.items():
            for v in vs:
                if v.coord is not None:
                    pts[v.region].add(v.coord)
                    if book.homes.get(k) is not None:
                        pts[v.region].add(book.homes[k])
        for region, coords in pts.items():
            r = routers.for_region(region)
            if r is not None and hasattr(r, "prepare"):
                r.prepare(coords)

    for (k, d), vs in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        ordered, _amb = order_visits(vs)
        located = [v for v in ordered if v.skip_reason == ""]
        routable = [v for v in ordered if v.skip_reason != NO_PLACE_TYPE]
        regions = Counter(v.region for v in located)
        region = regions.most_common(1)[0][0] if regions else None
        if len(regions) > 1:
            issues_add("carer-day spans regions", "A carer-day has visits in more than one region (%s); routed with %s." %
                       (d.isoformat(), region), k)
        cd = CarerDay(k, d, book.homes.get(k), region, ordered)
        cd.legs, cd.ambiguous = book.legs_for(k, d, routable, region)
        if cd.ambiguous:
            book.ambiguous_days[k].append(d)
        book.days[(k, d)] = cd
    return book
