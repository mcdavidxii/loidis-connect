"""Office actions and decisions, and the proposals the engine calculates from them.

`actions.csv` and `decisions.csv` are append-only files in the period folder; this module only
reads them. An action is proposed until a person approves it in `decisions.csv` (the latest
decision per action wins). A superseded action is ignored. Only approved proposals change
rules-mode mileage and add hours. Sign convention for miles: a change is `after - before`, so a
deduction is negative; `edited_miles` in a decision is a change in the same sign.

Messages here carry action ids, booking ids, column names and counts. Never names or coordinates."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Callable, Dict, FrozenSet, List, Optional, Set, Tuple

from .days import CarerDay, DayBook, Leg, Visit, HOME, paid_miles
from .model import Adjustment, Inputs
from .tables import read_table
from .util import clean, parse_date, parse_decimal

KINDS = ("cancel_visit", "not_driving", "add_carer_to_visit")
YES = {"yes", "y", "true", "1"}
ACTION_FIELDS = ["action_id", "kind", "date", "booking_id", "booking_ids", "carer", "other_carer", "driver",
                 "travelled_before_cancel", "reason", "entered_by", "entered_at", "supersedes"]
DECISION_FIELDS = ["action_id", "decision", "edited_miles", "reason", "decided_by", "decided_at"]
METHOD = "Method 2: road distance (local router), paid legs before minus after"


@dataclass
class Action:
    row: int
    action_id: str
    kind: str
    day: Optional[date]
    booking_id: str
    booking_ids: List[str]
    carer: str
    other_carer: str
    driver: str
    travelled: bool
    reason: str
    entered_by: str
    entered_at: str
    supersedes: str


@dataclass
class Decision:
    row: int
    action_id: str
    decision: str
    edited: Optional[Decimal]
    reason: str
    decided_by: str
    decided_at: str


@dataclass
class Proposal:
    action_id: str
    kind: str
    key: Optional[str]  # carer key; None when the carer cannot be identified (unknown driver)
    day: Optional[date]
    before: Optional[Decimal]
    after: Optional[Decimal]
    change: Optional[Decimal]  # after - before; None = needs review, no number
    method: str
    state: str = "proposed"  # proposed / approved / rejected
    notes: str = ""
    applied: Optional[Decimal] = None  # the figure that counts once approved (edited or calculated)


@dataclass
class ActionResult:
    proposals: List[Proposal] = field(default_factory=list)
    approved_change: Dict[str, Decimal] = field(default_factory=dict)  # carer key -> summed approved change (miles)
    unknown_keys: Set[str] = field(default_factory=set)  # approved but no mileage figure: rules miles unknown
    hours_adj: List[Adjustment] = field(default_factory=list)
    actions_read: int = 0
    superseded: int = 0
    decisions_read: int = 0


# ----------------------------------------------------------------------------- loading
def load_actions(path: Path, issues_add: Callable) -> List[Action]:
    out: List[Action] = []
    for n, r in read_table(path, ["action_id", "kind"], ACTION_FIELDS[2:]):
        out.append(Action(
            n, clean(r["actionid"]), clean(r["kind"]).lower(), parse_date(r.get("date", "")) if r.get("date") else None,
            clean(r.get("bookingid", "")), [x for x in re.split(r"[;,\s]+", r.get("bookingids", "")) if x],
            clean(r.get("carer", "")), clean(r.get("othercarer", "")), clean(r.get("driver", "")),
            r.get("travelledbeforecancel", "").strip().lower() in YES, clean(r.get("reason", "")),
            clean(r.get("enteredby", "")), clean(r.get("enteredat", "")), clean(r.get("supersedes", ""))))
        if r.get("date") and out[-1].day is None:
            issues_add("action row", "actions row %d: unreadable date." % n, None)
    return out


def load_decisions(path: Path, issues_add: Callable) -> List[Decision]:
    out: List[Decision] = []
    for n, r in read_table(path, ["action_id", "decision"], DECISION_FIELDS[2:]):
        raw = r.get("editedmiles", "")
        edited = parse_decimal(raw) if raw else None
        if raw and edited is None:
            issues_add("decision row", "decisions row %d: edited_miles is not a number; ignored." % n, None)
        out.append(Decision(n, clean(r["actionid"]), clean(r["decision"]).lower(), edited,
                            clean(r.get("reason", "")), clean(r.get("decidedby", "")), clean(r.get("decidedat", ""))))
    return out


# ----------------------------------------------------------------------------- state
@dataclass
class DayState:
    removed: Set[str] = field(default_factory=set)
    added: Dict[str, Visit] = field(default_factory=dict)
    excluded: Set[Tuple[str, str]] = field(default_factory=set)


class Engine:
    def __init__(self, inp: Inputs, book: DayBook, issues_add: Callable, keys: Set[str]) -> None:
        self.inp, self.book, self.add, self.keys = inp, book, issues_add, keys
        self.rs = inp.resolver
        self.states: Dict[Tuple[str, date], DayState] = defaultdict(DayState)

    # -- legs for a (carer, day) under a state
    def _visits(self, key: str, day: date, st: DayState) -> List[Visit]:
        cd = self.book.days.get((key, day))
        base = cd.routable() if cd else []
        vs = [v for v in base if v.booking_id not in st.removed]
        vs += [v for v in st.added.values() if v.skip_reason != "no place for booking type" and v.booking_id not in st.removed]
        return vs

    def _region(self, key: str, day: date, st: DayState) -> Optional[str]:
        cd = self.book.days.get((key, day))
        if cd and cd.region:
            return cd.region
        for v in st.added.values():
            if v.region:
                return v.region
        return None

    def legs(self, key: str, day: date, st: DayState) -> Tuple[List[Leg], bool]:
        return self.book.legs_for(key, day, self._visits(key, day, st), self._region(key, day, st))

    def paid(self, key: str, day: date, st: DayState) -> Tuple[Optional[Decimal], bool]:
        legs, amb = self.legs(key, day, st)
        return paid_miles(legs, frozenset(st.excluded)), amb

    def _copy(self, st: DayState) -> DayState:
        return DayState(set(st.removed), dict(st.added), set(st.excluded))

    def _prop(self, a: Action, key: Optional[str], day: Optional[date], before, after, notes: str) -> Proposal:
        change = None if before is None or after is None else after - before
        return Proposal(a.action_id, a.kind, key, day, before, after, change, METHOD, "proposed", notes)

    def _review(self, a: Action, key: Optional[str], day: Optional[date], why: str) -> Proposal:
        self.add("action needs review", "%s (%s): %s; no mileage figure." % (a.action_id, a.kind, why), None)
        return Proposal(a.action_id, a.kind, key, day, None, None, None, METHOD, "proposed", "needs review: " + why)

    # -- the three kinds. Each returns [(proposal, new DayState or None, hours minutes to add)].
    def cancel(self, a: Action) -> List[Tuple[Proposal, Optional[Tuple[Tuple[str, date], DayState]], int]]:
        b = self.book.bookings.get(a.booking_id)
        if b is None:
            return [(self._review(a, None, a.day, "booking %s is not in the period bookings" % (a.booking_id or "(blank)")), None, 0)]
        if a.day is not None and a.day != b.day:
            return [(self._review(a, None, a.day, "date differs from booking %s" % a.booking_id), None, 0)]
        keys = [self.rs.key(a.carer)] if a.carer else [self.rs.key(c) for c in b.carers]
        out = []
        for k in dict.fromkeys(keys):
            cd = self.book.days.get((k, b.day))
            if k not in self.keys or cd is None or not cd.has_visit(a.booking_id):
                out.append((self._review(a, k if k in self.keys else None, b.day,
                                         "booking %s is not in that carer's day" % a.booking_id), None, 0))
                continue
            st = self.states[(k, b.day)]
            before, amb_b = self.paid(k, b.day, st)
            if a.travelled:
                self.add("travelled before cancel", "%s: carer travelled before the cancellation; no deduction proposed, check by hand." % a.action_id, None)
                out.append((Proposal(a.action_id, a.kind, k, b.day, before, before, Decimal(0), METHOD, "proposed",
                                     "travelled before cancel: no deduction; hours unchanged (booked hours are paid for cancelled visits today)"), None, 0))
                continue
            new = self._copy(st)
            new.removed.add(a.booking_id)
            after, amb_a = self.paid(k, b.day, new)
            if amb_b or amb_a:
                out.append((self._review(a, k, b.day, "visit order is ambiguous (tied start times)"), None, 0))
                continue
            p = self._prop(a, k, b.day, before, after, "hours unchanged (booked hours are paid for cancelled visits today)")
            if before is None or after is None:
                p = self._review(a, k, b.day, "route unavailable")
            elif p.change is not None and p.change > 0:
                p = self._review(a, k, b.day, "removing the visit lengthens the route (negative deduction)")
            out.append((p, ((k, b.day), new), 0))
        return out

    def not_driving(self, a: Action):
        ck, ok = self.rs.key(a.carer), self.rs.key(a.other_carer)
        if a.day is None or not a.carer or not a.other_carer or ck == ok or ck not in self.keys or ok not in self.keys:
            return [(self._review(a, None, a.day, "needs a date and two different known carers"), None, 0)]
        dk = self.rs.key(a.driver) if a.driver else ""
        if dk not in (ck, ok):
            return [(self._review(a, None, a.day, "driver unknown (not one of the two carers)"), None, 0)]
        passenger = ok if dk == ck else ck
        d1, d2 = self.book.days.get((ck, a.day)), self.book.days.get((ok, a.day))
        if d1 is None or d2 is None:
            return [(self._review(a, passenger, a.day, "one of the carers has no visits that day"), None, 0)]
        both = {v.booking_id for v in d1.visits} & {v.booking_id for v in d2.visits}
        if a.booking_ids:
            bad = [x for x in a.booking_ids if x not in both]
            if bad:
                self.add("action needs review", "%s: booking id(s) not shared by both carers that day: %s; ignored." %
                         (a.action_id, ", ".join(bad[:10])), None)
            shared = {x for x in a.booking_ids if x in both}
        else:
            shared = both
        st = self.states[(passenger, a.day)]
        legs, amb = self.legs(passenger, a.day, st)
        before = paid_miles(legs, frozenset(st.excluded))
        hit = [l for l in legs if l.paid and not l.home and (l.frm, l.to) not in st.excluded
               and l.frm in shared and l.to in shared]
        new = self._copy(st)
        new.excluded |= {(l.frm, l.to) for l in hit}
        after = paid_miles(legs, frozenset(new.excluded))
        if amb:
            return [(self._review(a, passenger, a.day, "visit order is ambiguous (tied start times)"), None, 0)]
        if before is None or after is None:
            return [(self._review(a, passenger, a.day, "route unavailable"), None, 0)]
        note = "driver is the other carer; %d shared visit(s), %d shared leg(s) removed; legs to or from solo visits stay" % (len(shared), len(hit))
        if not hit:
            self.add("action needs review", "%s: no shared legs found for the passenger that day; nothing deducted." % a.action_id, None)
            note = "no shared legs: nothing deducted"
        return [(self._prop(a, passenger, a.day, before, after, note), ((passenger, a.day), new), 0)]

    def add_carer(self, a: Action):
        b = self.book.bookings.get(a.booking_id)
        k = self.rs.key(a.carer)
        if b is None or k not in self.keys or not a.carer:
            return [(self._review(a, None, a.day, "needs a booking in the period and a known carer"), None, 0)]
        if a.day is not None and a.day != b.day:
            return [(self._review(a, k, a.day, "date differs from booking %s" % a.booking_id), None, 0)]
        cd = self.book.days.get((k, b.day))
        st = self.states[(k, b.day)]
        if (cd is not None and cd.has_visit(a.booking_id) and a.booking_id not in st.removed) or a.booking_id in st.added:
            return [(self._review(a, k, b.day, "carer is already on booking %s" % a.booking_id), None, 0)]
        before, amb_b = self.paid(k, b.day, st)
        new = self._copy(st)
        v = self.book.visit_template[a.booking_id]
        new.added[a.booking_id] = v
        new.removed.discard(a.booking_id)
        after, amb_a = self.paid(k, b.day, new)
        minutes = 0
        note = ""
        if self.inp.settings.bucket_for(b.btype) == "base":
            minutes = b.minutes
            note = "adds %d booked minutes to base hours when approved" % minutes
        else:
            note = "booking is not a base-hours type: no hours added, add a manual hours line"
            self.add("action needs review", "%s: booking %s is not base hours; no hours added." % (a.action_id, a.booking_id), None)
        if amb_b or amb_a:
            return [(self._review(a, k, b.day, "visit order is ambiguous (tied start times)"), None, minutes)]
        if before is None or after is None:
            p = self._review(a, k, b.day, "route unavailable")
            p.notes += "; " + note
            return [(p, None, minutes)]
        return [(self._prop(a, k, b.day, before, after, note), ((k, b.day), new), minutes)]


# ----------------------------------------------------------------------------- the pass
def run_actions(inp: Inputs, book: DayBook, actions: List[Action], decisions: List[Decision],
                issues_add: Callable, keys: Set[str]) -> ActionResult:
    res = ActionResult(actions_read=len(actions), decisions_read=len(decisions))
    eng = Engine(inp, book, issues_add, keys)
    start, end = inp.period_start, inp.period_end

    valid: List[Action] = []
    seen: Set[str] = set()
    for a in actions:
        if not a.action_id:
            issues_add("action row", "change entry %d has no change number; skipped." % a.row, None)
        elif a.action_id in seen:
            issues_add("action row", "change entry %d repeats change number %s; the first row is used." % (a.row, a.action_id), None)
        elif a.kind not in KINDS:
            issues_add("action row", "change entry %d (%s): kind must be one of %s; skipped." % (a.row, a.action_id, ", ".join(KINDS)), None)
        else:
            seen.add(a.action_id)
            valid.append(a)
    ids = {a.action_id for a in valid}
    superseded = set()
    for a in valid:
        if a.supersedes:
            if a.supersedes not in ids:
                issues_add("action row", "%s supersedes an unknown change number %s." % (a.action_id, a.supersedes), None)
            else:
                superseded.add(a.supersedes)
    res.superseded = len(superseded)
    latest: Dict[str, Decision] = {}
    for d in decisions:
        if d.action_id not in ids:
            issues_add("decision row", "approval entry %d refers to unknown change number %s; ignored." % (d.row, d.action_id), None)
        elif d.decision not in ("approved", "rejected"):
            issues_add("decision row", "approval entry %d (%s): decision must be approved or rejected; ignored." % (d.row, d.action_id), None)
        else:
            latest[d.action_id] = d  # file order: the latest decision wins

    for a in valid:
        if a.action_id in superseded:
            continue
        if not a.reason or not a.entered_by:
            issues_add("action without reason or entered_by", "%s has no reason or no name of who entered it." % a.action_id, None)
        if a.day is not None and not (start <= a.day <= end):
            issues_add("action row", "%s is dated outside the period; skipped." % a.action_id, None)
            continue
        fn = {"cancel_visit": eng.cancel, "not_driving": eng.not_driving, "add_carer_to_visit": eng.add_carer}[a.kind]
        results = fn(a)
        dec = latest.get(a.action_id)
        approved = False
        if dec is not None and dec.decision == "approved":
            if not dec.decided_by:
                issues_add("decision without decided_by", "%s: approval has no approver name; treated as not approved." % a.action_id, None)
            else:
                approved = True
        for p, _st, _m in results:
            res.proposals.append(p)
        if dec is not None and dec.decision == "rejected":
            for p, _st, _m in results:
                p.state = "rejected"
            continue
        if not approved:
            continue
        edited = dec.edited
        if edited is not None and len(results) != 1:
            issues_add("decision row", "%s has %d proposals; edited_miles cannot be applied to a multi-carer action, ignored." %
                       (a.action_id, len(results)), None)
            edited = None
        for p, new, minutes in results:
            p.state = "approved"
            if edited is not None:
                p.applied = edited
                p.notes += "; miles edited by decision (calculated %s)" % ("none" if p.change is None else p.change)
            else:
                p.applied = p.change
            if p.key is not None and p.applied is not None:
                res.approved_change[p.key] = res.approved_change.get(p.key, Decimal(0)) + p.applied
            elif p.key is not None:
                res.unknown_keys.add(p.key)
                issues_add("approved action has no mileage figure",
                           "%s is approved but has no calculated miles; rules-mode miles for that carer are unknown (enter edited_miles)." % a.action_id, None)
            if new is not None:
                eng.states[new[0]] = new[1]
            if minutes and p.key is not None:
                res.hours_adj.append(Adjustment(0, p.key, p.day, Decimal(minutes), "add_carer_to_visit"))
    return res
