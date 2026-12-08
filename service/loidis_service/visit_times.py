"""Learning from CareLineLive "Visit Times" reports (docs/ENGINE_API.md, docs/DECISIONS.md 2026-11-26).

The report (.xlsx, one row per carer) has actual check-in and check-out times but no booking
ID and no CareLineLive client ID. Rows are joined to the bookings uploaded with it by client
name + date + booked start (then carer name as a tie-break). The learned figures are keyed by
client ID only: no names, no carer IDs. Everything here is a pure function; nothing is
logged, and errors carry column names and counts only. Booked visit lengths are never
shortened: overruns are never negative.
"""

from __future__ import annotations

import io
import math
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from .bookings import Booking, _duration, monday_of
from .errors import ServiceError

MAX_DURATION_DIFF = 90  # |actual - booked| beyond this is a forgotten check-out: not learned from
MAX_GAP = 90  # door-to-door minutes kept
GAP_SLACK = 60  # ... and no more than the booked gap plus this (longer is a wait, not travel)
MIN_PAIR_N = 3
MIN_OVERRUN_N = 3
PEAK_MIN_N = 20  # a slow-period window needs this many trips ...
PEAK_MIN_MINUTES = 5  # ... and a median extra of at least this many minutes (smaller is noise)
MIN_OVERRUN_MIN = 5  # median overrun must exceed this
BACK_TO_BACK_MAX_GAP = 15  # booked gap that counts as back to back
WINDOWS = [("07:00", "10:00"), ("10:00", "14:00"), ("14:00", "18:00"), ("18:00", "23:00")]
ALLOWANCES = (5, 10, 15)  # the late-arrival choices a coordinator can pick (0 = off)

# the travel estimate peak_extra is measured against (engine/loidis_rota/travel.py, 2026-11-26)
ROAD_FACTOR = 1.40
CAR_KMH = 33.0
CAR_FIXED_MIN = 4

_TITLES = {"mr", "mrs", "miss", "ms", "dr", "mx", "master", "sir", "lady", "rev", "prof"}


@dataclass
class VisitRow:
    client_key: frozenset
    carer_key: frozenset
    team: str
    booking_type: str
    start: datetime
    orig_start: datetime | None
    booked_min: int
    arrived: datetime | None
    departed: datetime | None
    status: str
    cancelled: bool
    client_id: str = ""  # filled by the join
    finish: datetime | None = None  # booked finish, when the report has it
    punct: float | None = None  # the report's own Punctuality minutes, when numeric
    status_text: str = ""  # status as written (status is lower-cased)


# ---------------------------------------------------------------------------------------
# reading the report

def _k(s: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def name_key(text: object) -> frozenset:
    """Order- and case-tolerant name: "Surname, Mrs First" and "First Surname" both give the
    same word set once titles are dropped."""
    words = re.findall(r"[a-z0-9']+", str(text or "").lower())
    return frozenset(w for w in words if w not in _TITLES)


def _names_agree(a: frozenset, b: frozenset) -> bool:
    return bool(a) and bool(b) and (a <= b or b <= a)


def _dt(v: object) -> datetime | None:
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    if isinstance(v, str):
        t = v.strip()
        for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                    "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y"):
            try:
                return datetime.strptime(t, fmt)
            except ValueError:
                continue
    return None


_NEEDED = {
    "start": ("start",),
    "carer": ("carer",),
    "arrived": ("arrived",),
    "departed": ("departed",),
}
_CLIENT_NAMES = ("client", "section", "clientname")


def _find_header(rows: list[tuple]) -> tuple[int, dict[str, int]] | None:
    for i, r in enumerate(rows[:40]):
        keys: dict[str, int] = {}
        for j, c in enumerate(r):
            kk = _k(c)
            if kk and kk not in keys:
                keys[kk] = j
        if all(any(n in keys for n in names) for names in _NEEDED.values()) and any(n in keys for n in _CLIENT_NAMES):
            return i, keys
    return None


def parse_report(data: bytes) -> list[VisitRow]:
    """Rows of one Visit Times report. The header row is found by its column names (it need
    not be row 1) and column order does not matter. Messages carry column names only."""
    try:
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:  # noqa: BLE001
        raise ServiceError("A visit times file is not a readable .xlsx workbook.", 422) from None
    try:
        sheets = [wb["Visit Times"]] if "Visit Times" in wb.sheetnames else list(wb.worksheets)
        for ws in sheets:
            rows = list(ws.iter_rows(values_only=True))
            found = _find_header(rows)
            if found:
                break
        else:
            raise ServiceError(
                "No header row found in a visit times file. It needs the columns Client (or Section), Carer, "
                "Start, Arrived and Departed: use the Visit Times report from CareLineLive.", 422)
    finally:
        wb.close()
    h, keys = found

    def col(*names: str) -> int | None:
        return next((keys[n] for n in names if n in keys), None)

    c_client = col(*_CLIENT_NAMES)
    c_carer, c_start, c_arr, c_dep = col("carer"), col("start"), col("arrived"), col("departed")
    c_orig, c_finish = col("originalstart"), col("finish")
    c_dur, c_hours = col("duration"), col("durationhours")
    c_status, c_type, c_team, c_canc = col("status"), col("bookingtype"), col("team"), col("cancelled")
    c_date = col("date")
    c_punct = col("punctuality")

    def cell(r: tuple, i: int | None):
        return r[i] if i is not None and i < len(r) else None

    out: list[VisitRow] = []
    for r in rows[h + 1:]:
        if not any(c is not None and str(c).strip() for c in r):
            continue
        start = _dt(cell(r, c_start))
        if start is None:
            continue
        if start.hour == 0 and start.minute == 0 and (d := _dt(cell(r, c_date))) is not None and (d.hour or d.minute):
            start = d
        booked = None
        v = cell(r, c_dur)
        if isinstance(v, str):
            booked = _duration(v)
        if booked is None and hasattr(v, "hour") and not isinstance(v, datetime):  # a time cell: h:mm
            booked = v.hour * 60 + v.minute
        if booked is None and isinstance(cell(r, c_hours), (int, float)) and not isinstance(cell(r, c_hours), bool):
            booked = int(round(float(cell(r, c_hours)) * 60))
        fin = _dt(cell(r, c_finish))
        if booked is None and fin is not None:
            booked = int((fin - start).total_seconds() // 60)
        pv = cell(r, c_punct)
        punct = float(pv) if isinstance(pv, (int, float)) and not isinstance(pv, bool) else None
        canc = cell(r, c_canc)
        canc_flag = canc is True or str(canc or "").strip().lower() in {"yes", "true", "1", "y", "cancelled"}
        out.append(VisitRow(
            client_key=name_key(cell(r, c_client)), carer_key=name_key(cell(r, c_carer)),
            team=str(cell(r, c_team) or "").strip(), booking_type=str(cell(r, c_type) or "").strip(),
            start=start, orig_start=_dt(cell(r, c_orig)), booked_min=booked or 0,
            arrived=_dt(cell(r, c_arr)), departed=_dt(cell(r, c_dep)),
            status=str(cell(r, c_status) or "").strip().lower(), cancelled=canc_flag,
            finish=fin, punct=punct, status_text=str(cell(r, c_status) or "").strip()))
    if not out:
        raise ServiceError("A visit times file has a header row but no visit rows.", 422)
    return out


# ---------------------------------------------------------------------------------------
# joining to the bookings

def join_to_bookings(rows: list[VisitRow], bookings: list[Booking]) -> int:
    """Set client_id on each row that matches a booking: client name + date + booked start
    (the current start, then the original start), carer name as the tie-break. Returns the
    number matched."""
    index: dict[tuple, list[Booking]] = defaultdict(list)
    for b in bookings:
        index[(name_key(b.client_name), b.day, b.start)].append(b)
    matched = 0
    for r in rows:
        r.client_id = ""
        if r.cancelled:
            continue
        for st in (r.start, r.orig_start):
            if st is None:
                continue
            cands = index.get((r.client_key, st.date(), st.hour * 60 + st.minute), [])
            if len(cands) > 1:
                by_carer = [b for b in cands if any(_names_agree(r.carer_key, name_key(n)) for n in b.carer_names)]
                cands = by_carer or cands
            if len(cands) > 1:
                same = [b for b in cands if b.duration == r.booked_min]
                cands = same or cands
            ids = {b.client_id for b in cands}
            if len(ids) == 1:  # one client, so the ID is certain even if two bookings tie
                r.client_id = ids.pop()
                matched += 1
                break
    return matched


# ---------------------------------------------------------------------------------------
# learning

def _minutes(a: datetime, b: datetime) -> float:
    return (a - b).total_seconds() / 60.0


def _hhmm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def _window(minute: float) -> tuple[str, str] | None:
    for f, t in WINDOWS:
        if _tomin(f) <= minute < _tomin(t):
            return f, t
    return None


def _tomin(s: str) -> int:
    return int(s[:2]) * 60 + int(s[3:])


def _quantile(sorted_vals: list[float], q: float) -> float:
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _share(vals: list[float], limit: float) -> float:
    return round(sum(1 for v in vals if v <= limit) / len(vals), 3) if vals else 0.0


def _estimate_min(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Straight-line distance x road factor at the car speed, plus the fixed minutes per trip."""
    r = 6371.0
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2
    km = 2 * r * math.asin(math.sqrt(h)) * ROAD_FACTOR
    return 0.0 if km < 0.05 else km / CAR_KMH * 60 + CAR_FIXED_MIN


def _punctuality_block(lates: list[float]) -> dict:
    s = sorted(lates)
    return {"n": len(s), "median": round(statistics.median(s), 1), "p90": round(_quantile(s, 0.9), 1),
            "within_5": _share(s, 5), "within_10": _share(s, 10), "within_15": _share(s, 15)}


def suggest_allowance(within: dict[int, float]) -> int:
    """The smallest allowance covering at least 90% of arrivals, else the largest on offer."""
    return next((a for a in ALLOWANCES if within.get(a, 0) >= 0.9), ALLOWANCES[-1])


def learn_times(
    reports: list[list[VisitRow]],
    bookings: list[Booking],
    locations: dict[str, tuple[float, float]] | None = None,
    now: datetime | None = None,
) -> tuple[dict, dict]:
    """The `learned_times` object and the counts-only `visit_times_info`."""
    locations = locations or None
    rows = [r for rep in reports for r in rep]
    live = [r for r in rows if not r.cancelled]
    matched = join_to_bookings(rows, bookings)
    weeks = sorted({monday_of(r.start.date()) for r in live})
    missed = sum(1 for r in live if r.status == "missed")
    done = [r for r in live if r.arrived and r.status != "missed"]

    # each carer's day in booked order; cancelled visits are not part of the day
    days: dict[tuple, list[VisitRow]] = defaultdict(list)
    for r in live:
        days[(r.carer_key, r.start.date())].append(r)
    pairs: dict[tuple[str, str], list[float]] = defaultdict(list)
    peak: dict[tuple, list[float]] = defaultdict(list)  # (team, window) -> extra minutes
    lateness_peak: dict[tuple, list[float]] = defaultdict(list)  # fallback basis, no locations
    b2b_late: list[float] = []
    b2b_late_by: dict[tuple, list[float]] = defaultdict(list)
    for seq in days.values():
        seq.sort(key=lambda x: x.start)
        for prev, nxt in zip(seq, seq[1:]):
            booked_gap = _minutes(nxt.start, prev.start + timedelta(minutes=prev.booked_min))
            if nxt.arrived and nxt.status != "missed" and booked_gap <= BACK_TO_BACK_MAX_GAP and prev.arrived:
                late = _minutes(nxt.arrived, nxt.start)
                b2b_late.append(late)
                w = _window(nxt.start.hour * 60 + nxt.start.minute)
                if w:
                    b2b_late_by[w].append(late)
            if not (prev.departed and nxt.arrived):
                continue
            gap = _minutes(nxt.arrived, prev.departed)
            if not (0 <= gap <= MAX_GAP and gap <= max(booked_gap, 0) + GAP_SLACK):
                continue
            w = _window(prev.departed.hour * 60 + prev.departed.minute)
            if prev.client_id and nxt.client_id and prev.client_id != nxt.client_id:
                pairs[(prev.client_id, nxt.client_id)].append(gap)
                a, b = (locations or {}).get(prev.client_id), (locations or {}).get(nxt.client_id)
                if a and b and w:
                    extra = gap - _estimate_min(a, b)
                    for team in (None, nxt.team or None):
                        peak[(team, w)].append(extra)
            if locations is None and booked_gap <= BACK_TO_BACK_MAX_GAP and w:
                # no client locations: lateness on back-to-back visits stands in for the extra time
                late = _minutes(nxt.arrived, nxt.start)
                for team in (None, nxt.team or None):
                    lateness_peak[(team, w)].append(late)

    pair_travel = [
        {"from": f, "to": t, "minutes": int(round(statistics.median(g))), "n": len(g)}
        for (f, t), g in sorted(pairs.items()) if len(g) >= MIN_PAIR_N
    ]

    source = peak if locations is not None else lateness_peak
    peak_extra = []
    for (team, w), vals in sorted(source.items(), key=lambda kv: (kv[0][0] is not None, kv[0][0] or "", kv[0][1])):
        if len(vals) < PEAK_MIN_N:
            continue
        m = statistics.median(vals)
        if round(m) >= PEAK_MIN_MINUTES:
            peak_extra.append({"team": team, "from": w[0], "to": w[1], "minutes": int(round(m)), "n": len(vals)})

    # overruns: actual stay beyond the booked length, per client and booking type
    seen: set[tuple] = set()
    diffs: dict[tuple[str, str], list[float]] = defaultdict(list)
    for r in done:
        if not (r.departed and r.client_id and r.booked_min > 0):
            continue
        key = (r.client_id, r.start, r.booking_type)
        if key in seen:  # a second carer on the same visit is not a second visit
            continue
        seen.add(key)
        d = _minutes(r.departed, r.arrived) - r.booked_min
        if abs(d) <= MAX_DURATION_DIFF:
            diffs[(r.client_id, r.booking_type)].append(d)
    overruns = []
    for (cid, btype), vals in sorted(diffs.items()):
        m = statistics.median(vals)
        if len(vals) >= MIN_OVERRUN_N and m > MIN_OVERRUN_MIN:
            overruns.append({"client_id": cid, "booking_type": btype, "minutes": int(round(m)), "n": len(vals)})

    lates = [_minutes(r.arrived, r.start) for r in done]
    punctuality: dict = {"n": 0, "median": 0.0, "p90": 0.0, "within_5": 0.0, "within_10": 0.0, "within_15": 0.0,
                         "by_window": []}
    if lates:
        punctuality = _punctuality_block(lates)
        by_w: dict[tuple, list[float]] = defaultdict(list)
        for r in done:
            w = _window(r.start.hour * 60 + r.start.minute)
            if w:
                by_w[w].append(_minutes(r.arrived, r.start))
        punctuality["by_window"] = [
            {"from": w[0], "to": w[1], "n": len(v), "median": round(statistics.median(v), 1), "within_15": _share(v, 15)}
            for w, v in sorted(by_w.items())]
        base = _punctuality_block(b2b_late) if len(b2b_late) >= 20 else {k: punctuality[k] for k in punctuality if k != "by_window"}
        punctuality["back_to_back"] = {**base, "basis": "back_to_back" if len(b2b_late) >= 20 else "all"}
        punctuality["suggested_allowance"] = suggest_allowance(
            {5: base["within_5"], 10: base["within_10"], 15: base["within_15"]})

    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    learned = {
        "source_weeks": [w.isoformat() for w in weeks], "updated_at": stamp,
        "pair_travel": pair_travel, "peak_extra": peak_extra, "overruns": overruns,
        "punctuality": punctuality,
        "peak_extra_basis": "travel_estimate" if locations is not None else "lateness_back_to_back",
    }
    info = {"rows": len(rows), "matched": matched, "unmatched": len(live) - matched, "weeks": len(weeks),
            "missed": missed, "cancelled": len(rows) - len(live),
            "pairs_learned": len(pair_travel), "overruns_learned": len(overruns)}
    return learned, info
