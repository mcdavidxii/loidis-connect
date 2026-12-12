"""Suggestions: pair-days (shared car) and who was probably the passenger. Pure functions.

Everything here only suggests. A suggestion does nothing until a person records it as a
`not_driving` action and approves it. Outputs and messages use carer keys and booking ids only;
the caller turns keys into codes. Journal text never gets here: only author, date, time, client
and entry type."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

from .days import DayBook
from .evidence import DEPARTURE, HANDOVER, VISIT_NOTE, JournalEntry, LogRow
from .locations import name_key
from .model import Settings
from .util import parse_clock

TESTS = ("note writer", "pair history", "fewer visits")
UNKNOWN = "unknown"


class NameIndex:
    """Carer key from a name written by someone else (journal author, passenger log): the tool's
    own key and aliases first, then an order- and case-tolerant name match that must be unique."""

    def __init__(self, resolver, keys: Iterable[str]) -> None:
        self.rs = resolver
        self.keys = set(keys)
        self.by_set: Dict[FrozenSet[str], Set[str]] = defaultdict(set)
        for k in self.keys:
            self._add(resolver.display.get(k, k), k)
        for alias, target in resolver.alias.items():
            if target in self.keys:
                self._add(alias, target)

    def _add(self, name: str, key: str) -> None:
        nk = name_key(name)
        if nk:
            self.by_set[nk].add(key)

    def lookup(self, name: str) -> Optional[str]:
        k = self.rs.key(name)
        if k in self.keys:
            return k
        found = self.by_set.get(name_key(name), set())
        return next(iter(found)) if len(found) == 1 else None


@dataclass
class Note:
    day: date
    minute: Optional[int]
    client: FrozenSet[str]
    kind: str
    key: str  # carer key of the author


def resolve_notes(entries: Sequence[JournalEntry], index: NameIndex) -> Tuple[Dict[date, List[Note]], int]:
    """Journal entries by date with the author as a carer key. Returns (notes, authors not matched to a carer)."""
    out: Dict[date, List[Note]] = defaultdict(list)
    unmatched = 0
    for e in entries:
        k = index.lookup(e.author)
        if k is None:
            unmatched += 1
            continue
        out[e.day].append(Note(e.day, e.minute, e.client, e.kind, k))
    return out, unmatched


@dataclass
class PairDay:
    day: date
    a: str
    b: str
    shared: List[str]  # booking ids both carers are on, in a's time order
    visits_a: int
    visits_b: int


def shared_between(book: DayBook, day: date, ka: str, kb: str) -> List[str]:
    da, db = book.days.get((ka, day)), book.days.get((kb, day))
    if da is None or db is None:
        return []
    ids_b = {v.booking_id for v in db.visits}
    return [v.booking_id for v in da.visits if v.booking_id in ids_b]


def find_pair_days(book: DayBook, st: Settings) -> List[PairDay]:
    """A carer with at least `pair_day_min_visits` allocated visits that day, of which at least
    `pair_day_min_share` are shared with one partner. One row per pair and date."""
    by_day: Dict[date, Dict[str, object]] = defaultdict(dict)
    for (k, d), cd in book.days.items():
        by_day[d][k] = cd
    found: Dict[Tuple[date, str, str], PairDay] = {}
    for d in sorted(by_day):
        for k, cd in sorted(by_day[d].items()):
            n = len(cd.visits)
            if n < st.pair_day_min_visits or n == 0:
                continue
            best: Optional[Tuple[int, str]] = None
            for o in sorted(by_day[d]):
                if o == k:
                    continue
                c = len(shared_between(book, d, k, o))
                if c and (best is None or c > best[0]):
                    best = (c, o)
            if best is None or Decimal(best[0]) / Decimal(n) < st.pair_day_min_share:
                continue
            a, b = sorted((k, best[1]))
            if (d, a, b) not in found:
                found[(d, a, b)] = PairDay(d, a, b, shared_between(book, d, a, b),
                                           len(by_day[d][a].visits), len(by_day[d][b].visits))
    return [found[k] for k in sorted(found)]


# ----------------------------------------------------------------------------- the three tests
@dataclass
class NoteEvidence:
    visit_a: int = 0
    visit_b: int = 0
    other_a: int = 0  # departure comments and handover notes (counted, never deciding)
    other_b: int = 0


def note_evidence(book: DayBook, notes: Dict[date, List[Note]], day: date, ka: str, kb: str,
                  shared: Sequence[str], st: Settings) -> NoteEvidence:
    """Notes by each carer that fall on the shared visits: same client (name match), same date, time
    from `journal_window_before` minutes before the start to `journal_window_after` after the finish.
    An entry counts once however many shared visits it fits. No readable time or start: not matched."""
    ev = NoteEvidence()
    windows: List[Tuple[FrozenSet[str], int, int]] = []
    for bid in shared:
        b = book.bookings.get(bid)
        s = parse_clock(b.start) if b else None
        nk = name_key(b.client_name) if b else frozenset()
        if b is None or s is None or not nk:
            continue
        windows.append((nk, s - st.journal_window_before, s + b.minutes + st.journal_window_after))
    for n in notes.get(day, []):
        if n.key not in (ka, kb) or n.minute is None:
            continue
        if not any(n.client == nk and lo <= n.minute <= hi for nk, lo, hi in windows):
            continue
        is_visit = n.kind == VISIT_NOTE
        if n.key == ka:
            ev.visit_a += is_visit
            ev.other_a += n.kind in (DEPARTURE, HANDOVER)
        else:
            ev.visit_b += is_visit
            ev.other_b += n.kind in (DEPARTURE, HANDOVER)
    return ev


def note_writer(ev: NoteEvidence, ka: str, kb: str, st: Settings) -> Optional[str]:
    """The suggested passenger by the note-writer rule, or None to fall through. Exactly one of the
    pair wrote visit notes on the shared visits, or one wrote at least `note_writer_min_share` of them."""
    total = ev.visit_a + ev.visit_b
    if total == 0:
        return None
    if ev.visit_b == 0:
        return ka
    if ev.visit_a == 0:
        return kb
    if Decimal(ev.visit_a) / Decimal(total) >= st.note_writer_min_share:
        return ka
    if Decimal(ev.visit_b) / Decimal(total) >= st.note_writer_min_share:
        return kb
    return None


# pair history entries: (date, frozenset of the two carer keys, passenger key)
History = List[Tuple[date, FrozenSet[str], str]]


def pair_history(history: History, day: date, ka: str, kb: str) -> Optional[str]:
    """The pair's most frequent passenger on OTHER dates; a tie at the top is no answer."""
    pair = frozenset((ka, kb))
    counts = Counter(p for d, pr, p in history if d != day and pr == pair and p in pair)
    top = counts.most_common(2)
    if not top or (len(top) > 1 and top[0][1] == top[1][1]):
        return None
    return top[0][0]


def fewer_visits(book: DayBook, day: date, ka: str, kb: str) -> Optional[str]:
    da, db = book.days.get((ka, day)), book.days.get((kb, day))
    if da is None or db is None or len(da.visits) == len(db.visits):
        return None
    return ka if len(da.visits) < len(db.visits) else kb


@dataclass
class Suggestion:
    day: date
    a: str
    b: str
    shared: List[str]
    passenger: Optional[str]  # None = unknown
    test: str  # which test decided, or "unknown"
    evidence: Optional[NoteEvidence]  # None = no journal given
    state: str = "suggested"
    visits_a: int = 0
    visits_b: int = 0


def suggest_passenger(book: DayBook, notes: Optional[Dict[date, List[Note]]], history: History,
                      day: date, ka: str, kb: str, st: Settings
                      ) -> Tuple[Optional[str], str, Optional[NoteEvidence], List[str]]:
    """Run the tests in order: note writer, fewer visits, pair history. Returns (passenger key or None, deciding test, journal evidence or None, shared ids)."""
    shared = shared_between(book, day, ka, kb)
    ev = note_evidence(book, notes, day, ka, kb, shared, st) if notes is not None else None
    if ev is not None:
        p = note_writer(ev, ka, kb, st)
        if p:
            return p, TESTS[0], ev, shared
    # Fewer visits before pair history: on the November 2026 passenger log the cascade in this
    # order got 34 right, 6 wrong, 5 unknown of 45 days, against 28 / 12 / 5 with history first.
    p = fewer_visits(book, day, ka, kb)
    if p:
        return p, TESTS[2], ev, shared
    p = pair_history(history, day, ka, kb)
    if p:
        return p, TESTS[1], ev, shared
    return None, UNKNOWN, ev, shared


def build_suggestions(book: DayBook, notes: Optional[Dict[date, List[Note]]], history: History,
                      st: Settings) -> List[Suggestion]:
    out = []
    for pd in find_pair_days(book, st):
        p, test, ev, shared = suggest_passenger(book, notes, history, pd.day, pd.a, pd.b, st)
        out.append(Suggestion(pd.day, pd.a, pd.b, shared, p, test, ev, "suggested", pd.visits_a, pd.visits_b))
    return out


# ----------------------------------------------------------------------------- passenger check
@dataclass
class CheckRow:
    row: int
    day: date
    a: str
    b: str
    logged: str  # passenger key
    shared: int
    per_test: Dict[str, Optional[str]]  # test -> suggested key or None (None with journal None = no journal)
    cascade: Optional[str]
    cascade_test: str
    logged_miles: Optional[Decimal]
    engine_miles: Optional[Decimal]


def shared_leg_miles(book: DayBook, day: date, passenger: str, shared: Iterable[str]) -> Optional[Decimal]:
    """Paid visit-to-visit miles of the passenger with both ends in the shared visits (the miles a
    not_driving action would remove). None if the passenger has no day or any such leg is unknown."""
    cd = book.days.get((passenger, day))
    if cd is None:
        return None
    sh = set(shared)
    total = Decimal(0)
    for l in cd.legs:
        if l.paid and not l.home and l.frm in sh and l.to in sh:
            if l.miles is None:
                return None
            total += l.miles
    return total


def history_from_log(rows: Sequence[LogRow], index: NameIndex) -> Tuple[History, List[Tuple[LogRow, str, str, str]], int]:
    """Map the office log to carer keys. Returns (history, mapped rows (row, a, b, passenger key), rows not mapped).
    Only rows that name a logged passenger count. The passenger must be one of the two carers."""
    hist: History = []
    mapped: List[Tuple[LogRow, str, str, str]] = []
    bad = 0
    for r in rows:
        if not (r.passenger_name or r.passenger_id):
            continue
        a, b = index.lookup(r.name_a), index.lookup(r.name_b)
        if r.passenger_name:
            p = index.lookup(r.passenger_name)
        elif r.passenger_id and r.passenger_id == r.id_a:
            p = a
        elif r.passenger_id and r.passenger_id == r.id_b:
            p = b
        else:
            p = None
        if not a or not b or a == b or p not in (a, b):
            bad += 1
            continue
        hist.append((r.day, frozenset((a, b)), p))
        mapped.append((r, a, b, p))
    return hist, mapped, bad


def passenger_check(book: DayBook, notes: Optional[Dict[date, List[Note]]], history: History,
                    mapped: Sequence[Tuple[LogRow, str, str, str]], st: Settings,
                    in_period) -> List[CheckRow]:
    """Each logged day tested three ways (and as the cascade). Pair history leaves the tested date out."""
    out = []
    for r, a, b, p in sorted(mapped, key=lambda t: (t[0].day, t[0].row)):
        if not in_period(r.day):
            continue
        shared = shared_between(book, r.day, a, b)
        per: Dict[str, Optional[str]] = {}
        ev = note_evidence(book, notes, r.day, a, b, shared, st) if notes is not None else None
        per[TESTS[0]] = note_writer(ev, a, b, st) if ev is not None else None
        per[TESTS[1]] = pair_history(history, r.day, a, b)
        per[TESTS[2]] = fewer_visits(book, r.day, a, b)
        cp, ct, _ev, _sh = suggest_passenger(book, notes, history, r.day, a, b, st)
        out.append(CheckRow(r.row, r.day, a, b, p, len(shared), per, cp, ct, r.miles,
                            shared_leg_miles(book, r.day, p, shared)))
    return out


def outcome(row: CheckRow, test: str, have_journal: bool) -> str:
    if test == TESTS[0] and not have_journal:
        return "no journal"
    s = row.per_test.get(test) if test != "cascade" else row.cascade
    if s is None:
        return "unknown"
    return "hit" if s == row.logged else "miss"


def check_summary(rows: Sequence[CheckRow], have_journal: bool) -> Dict[str, Counter]:
    out: Dict[str, Counter] = {}
    for t in TESTS + ("cascade",):
        out[t] = Counter(outcome(r, t, have_journal) for r in rows)
    return out
