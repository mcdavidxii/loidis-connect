"""Part 1 of the payroll engine: carer-days, legs, mileage modes and office actions.

`build_plan` runs before `engine.run`. It fills `inp.rules_miles` (rules-mode miles, known carers
only) and appends approved hours changes to `inp.hours_adj`. Everything it learns about a carer
that the office must look at goes to `inp.issues` as an ordinary review item: ids, counts and
column names only, never names, addresses or coordinates."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional, Set

from . import actions as act
from . import evidence, suggest
from .days import DayBook, build_days, paid_miles, sum_legs
from .locations import Locations, load_snapshot
from .model import Inputs
from .routing import RouterSet
from .util import InputError

ZERO = Decimal(0)


@dataclass
class CarerMiles:
    key: str
    days: int = 0
    legs: int = 0
    v2v: Optional[Decimal] = ZERO  # visit-to-visit road miles (None = some leg unknown)
    home: Optional[Decimal] = ZERO  # home-leg road miles
    paid: Optional[Decimal] = ZERO  # paid legs only (home legs only if pay_home_legs)
    travel_min: Optional[Decimal] = ZERO  # paid legs' minutes
    unknown_legs: int = 0


@dataclass
class Plan:
    active: bool = False
    book: Optional[DayBook] = None
    locs: Optional[Locations] = None
    miles: Dict[str, CarerMiles] = field(default_factory=dict)
    rules: Dict[str, Optional[Decimal]] = field(default_factory=dict)  # carer key -> rules miles (None = unknown)
    approved_change: Dict[str, Decimal] = field(default_factory=dict)
    proposals: List[act.Proposal] = field(default_factory=list)
    routing_used: bool = False
    suggestions: List[suggest.Suggestion] = field(default_factory=list)
    check: List[suggest.CheckRow] = field(default_factory=list)
    have_journal: bool = False
    have_log: bool = False
    evidence_stats: Dict[str, int] = field(default_factory=dict)
    stats: Dict[str, int] = field(default_factory=dict)
    note: str = ""


def _add(inp: Inputs):
    def add(item: str, detail: str, key: Optional[str] = None, refs: tuple = ()) -> None:
        inp.issues.add(item, detail, inp.resolver.display.get(key, key) if key else None, refs)
    return add


def _plus(a: Optional[Decimal], b: Optional[Decimal]) -> Optional[Decimal]:
    return None if a is None or b is None else a + b


def _capped(items: List[str], n: int = 20) -> str:
    items = sorted(items)
    return ", ".join(items[:n]) + (" (first %d of %d shown)" % (n, len(items)) if len(items) > n else "")


def build_plan(inp: Inputs, snapshot_dir: Optional[Path], routers: Optional[RouterSet],
               paths: Dict[str, object], no_locations: bool = False) -> Plan:
    """`no_locations` is the upload-started run: no snapshot folder is read (not even a default one), carer-days
    are built from the bookings alone, and journeys are not measured, so rules-mode miles are not calculated."""
    add = _add(inp)
    plan = Plan()
    if no_locations:
        locs = Locations()
        routers = None
    elif snapshot_dir is None:
        add("rules mileage not calculated", "No saved address data was found; journeys between visits and calculated mileage are not available.")
        return plan
    else:
        locs = load_snapshot(Path(snapshot_dir))
    plan.locs = locs
    rs = inp.resolver
    start, end = inp.period_start, inp.period_end
    keys = set()
    for b in inp.bookings:
        if start <= b.day <= end and (not inp.teams or set(b.teams) & set(inp.teams)):
            keys |= {rs.key(c) for c in b.carers}
    display = {k: rs.display.get(k, k) for k in keys}
    matched, nohome = {}, []
    homes = {}
    if not no_locations:
        matched, unmatched, ambiguous = locs.match_carers(display)
        homes = {k: locs.carers.get(cid) for k, cid in matched.items()}
        for k in unmatched:
            add("carer not matched to an API carer", "No CareLineLive carer record matches this carer's name; no home position, so home legs are unknown.", k)
        for k in ambiguous:
            add("carer matches several API carers", "More than one CareLineLive carer record matches this carer's name; no home position used.", k)
        nohome = [k for k in matched if homes.get(k) is None]
        for k in nohome:
            add("carer has no home coordinate", "The matched carer record has no saved home address; home legs are unknown.", k)
    else:
        add("journeys not measured", "No location data is used for an uploaded run, so journeys between visits are not measured and "
            "calculated (rules) mileage is not available. Mileage pay uses the CareLineLive Mileage report plus any mileage "
            "adjustments entered here.")

    book = build_days(inp, locs.clients, homes, routers, add)
    plan.book = book
    plan.active = True
    plan.routing_used = bool(routers)

    # Review items for places that could not be used.
    for reason, n in sorted({} if no_locations else book.bookings_skipped.items()):
        detail = "%d booking(s) skipped from legs: %s." % (n, reason)
        if reason == "no client coordinate":
            top = ", ".join("%s (%d)" % (c, v) for c, v in book.skipped_clients.most_common(20))
            detail += " Client ids (bookings): %s." % top
        elif reason == "unknown team":
            teams = sorted({t for b in book.bookings.values() for t in b.teams
                            if inp.settings.team_regions.get(t) is None})
            detail += " Team names not in team_regions: %s." % (", ".join(teams) or "(none given)")
            detail += " Booking ids: %s." % _capped(book.skipped_ids[reason])
        else:
            detail += " Booking ids: %s." % _capped(book.skipped_ids[reason])
        add("booking without a location", detail)
    for k, days in sorted(book.ambiguous_days.items()):
        shown = ", ".join(d.isoformat() for d in sorted(days)[:5])
        add("visit order ambiguous", "%d carer-day(s) have visits with tied start times (first dates: %s); legs use booking id order." %
            (len(days), shown), k)

    # Router health.
    unknown_total = 0
    if no_locations:
        pass
    elif routers:
        for r in routers.all():
            errs = getattr(r, "errors", [])
            if errs:
                add("routing unavailable", "%d routing error(s) (%s); legs not measured, rules-mode miles blank for affected carers." %
                    (len(errs), ", ".join(sorted(set(errs)))))
    else:
        add("rules mileage not calculated", "Road maps are switched off; journeys are listed but road miles are unknown, so calculated mileage is blank.")

    # Per-carer totals (not measured without location data).
    for (k, d), cd in sorted({} if no_locations else book.days.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        m = plan.miles.setdefault(k, CarerMiles(k))
        m.days += 1
        m.legs += len(cd.legs)
        m.v2v = _plus(m.v2v, sum_legs(cd.legs, False))
        m.home = _plus(m.home, sum_legs(cd.legs, True))
        m.paid = _plus(m.paid, paid_miles(cd.legs))
        m.travel_min = _plus(m.travel_min, sum_legs(cd.legs, None, "minutes", only_paid=True))
        m.unknown_legs += sum(1 for l in cd.legs if l.miles is None)
    unknown_total = sum(m.unknown_legs for m in plan.miles.values())
    for k, m in sorted(plan.miles.items()):
        if m.unknown_legs and routers:
            add("legs with unknown distance", "%d leg(s) have no road distance; this carer's rules-mode miles are blank." % m.unknown_legs, k)

    # Office actions.
    actions: List[act.Action] = []
    decisions: List[act.Decision] = []
    if "actions" in paths:
        actions = act.load_actions(paths["actions"], add)
    if "decisions" in paths:
        decisions = act.load_decisions(paths["decisions"], add)
    ares = act.run_actions(inp, book, actions, decisions, add, keys)
    plan.proposals = ares.proposals
    plan.approved_change = dict(ares.approved_change)
    inp.hours_adj.extend(ares.hours_adj)

    # Rules-mode miles per carer: engine paid legs plus approved changes. Unknown stays unknown.
    for k in sorted(set(plan.miles) | set(ares.approved_change)):
        base = plan.miles[k].paid if k in plan.miles else (None if no_locations else ZERO)
        val = None if base is None or k in ares.unknown_keys else base + ares.approved_change.get(k, ZERO)
        plan.rules[k] = val
        if val is not None:
            inp.rules_miles[k] = val
        else:
            inp.rules_unknown.add(k)

    _suggestions(inp, plan, book, keys, actions, ares, paths, add)
    plan.stats = {
        "carer_days": len(book.days),
        "legs": len(book.all_legs()),
        "legs_missing_place": sum(1 for l in book.all_legs() if l.missing_place),
        "legs_unknown_miles": unknown_total,
        "bookings_skipped": sum(book.bookings_skipped.values()),
        "carers": len(keys),
        "carers_matched": len(matched),
        "carers_with_home": len(matched) - len(nohome),
        "clients": book.clients_total,
        "clients_located": book.clients_located,
        "actions": ares.actions_read,
        "decisions": ares.decisions_read,
        "superseded": ares.superseded,
        "proposals": len(ares.proposals),
    }
    return plan


def _suggestions(inp: Inputs, plan: Plan, book: DayBook, keys: Set[str], actions: List[act.Action],
                 ares: act.ActionResult, paths: Dict[str, object], add) -> None:
    """Pair-days, suggested passengers and (with --passenger-log) the check against the office log."""
    rs, st = inp.resolver, inp.settings
    index = suggest.NameIndex(rs, keys)
    notes = None
    es = plan.evidence_stats
    if paths.get("journal"):
        j = evidence.read_journal([p if not isinstance(p, str) else Path(p) for p in paths["journal"]])
        notes, unmatched = suggest.resolve_notes(j.entries, index)
        plan.have_journal = True
        es.update(journal_rows=j.rows, journal_note_entries=len(j.entries), journal_skipped=j.skipped,
                  journal_authors_unmatched=unmatched)
        if unmatched:
            add("journal authors not matched", "%d journal entries have an author that matches no carer; they are ignored." % unmatched)
        if j.skipped:
            add("journal rows skipped", "%d journal rows lack a readable date, client, type or author." % j.skipped)
        if not any(b.client_name for b in book.bookings.values()):
            add("journal cannot be matched", "The bookings have no ClientName column, so journal notes cannot be matched to visits.")
    # History: approved not_driving actions first, then the office log (one entry per date and pair).
    by_id = {a.action_id: a for a in actions}
    history: suggest.History = []
    seen = set()
    for p in ares.proposals:
        a = by_id.get(p.action_id)
        if a is None or p.kind != "not_driving" or p.state != "approved" or p.key is None or p.day is None:
            continue
        pair = frozenset((rs.key(a.carer), rs.key(a.other_carer)))
        if p.key in pair and len(pair) == 2 and (p.day, pair) not in seen:
            seen.add((p.day, pair))
            history.append((p.day, pair, p.key))
    mapped = []
    if paths.get("passenger_log"):
        rows = evidence.read_passenger_log(Path(paths["passenger_log"]))
        h_log, mapped, bad = suggest.history_from_log(rows, index)
        plan.have_log = True
        es.update(log_rows=len(rows), log_rows_with_passenger=len(mapped) + bad, log_rows_not_mapped=bad)
        if bad:
            add("passenger log rows not mapped", "%d passenger log row(s) name a carer that could not be matched; ignored." % bad)
        for d, pair, p in h_log:
            if (d, pair) not in seen:
                seen.add((d, pair))
                history.append((d, pair, p))
    plan.suggestions = suggest.build_suggestions(book, notes, history, st)
    for sg in plan.suggestions:  # state: has the office recorded (and decided) this pair-day?
        for p in ares.proposals:
            a = by_id.get(p.action_id)
            if a is not None and p.kind == "not_driving" and p.day == sg.day and \
                    frozenset((rs.key(a.carer), rs.key(a.other_carer))) == frozenset((sg.a, sg.b)):
                sg.state = {"approved": "approved", "rejected": "rejected"}.get(p.state, "recorded, awaiting decision")
                break
    if plan.have_log:
        plan.check = suggest.passenger_check(book, notes, history, mapped, st,
                                             lambda d: inp.period_start <= d <= inp.period_end)
    es.update(pair_days=len(plan.suggestions))


def summary(plan: Plan) -> str:
    if not plan.active:
        return "Carer-days: not built (no location snapshot)."
    s = plan.stats
    lines = [
        "Carer-days %d | legs %d (missing a place %d, unknown miles %d) | bookings skipped from legs %d" %
        (s["carer_days"], s["legs"], s["legs_missing_place"], s["legs_unknown_miles"], s["bookings_skipped"]),
        "Carers matched to API carers %d of %d (with home position %d) | clients with coordinates %d of %d" %
        (s["carers_matched"], s["carers"], s["carers_with_home"], s["clients_located"], s["clients"]),
        "Actions %d (superseded %d), decisions %d, proposals %d | routing %s" %
        (s["actions"], s["superseded"], s["decisions"], s["proposals"], "on" if plan.routing_used else "off"),
    ]
    sg = plan.suggestions
    by_test = {}
    for x in sg:
        by_test[x.test] = by_test.get(x.test, 0) + 1
    lines.append("Pair-days %d | suggested passenger decided by: %s" % (
        len(sg), ", ".join("%s %d" % (t, by_test.get(t, 0)) for t in suggest.TESTS + (suggest.UNKNOWN,))))
    if plan.have_log:
        summ = suggest.check_summary(plan.check, plan.have_journal)
        es = plan.evidence_stats
        lines.append("Passenger check: %d logged day(s) in the period (log rows with a passenger %d, not mapped to carers %d)" % (
            len(plan.check), es.get("log_rows_with_passenger", 0), es.get("log_rows_not_mapped", 0)))
        for t in suggest.TESTS + ("cascade",):
            c = summ[t]
            lines.append("  %-13s hit %d | miss %d | unknown %d%s" % (
                t, c["hit"], c["miss"], c["unknown"], " | no journal %d" % c["no journal"] if c["no journal"] else ""))
    return "\n".join(lines)
