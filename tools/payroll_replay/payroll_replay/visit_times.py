"""CareLineLive Visit Times export (attendance: actual check-in and check-out) and the clocking check.

DUPLICATION NOTE: the reader below is a deliberate, trimmed port of `parse_report`, `name_key`, `_dt`
and the header search in service/loidis_service/visit_times.py. This tool must not import from
service/ (docs/DECISIONS.md), so the logic is copied. If the CareLineLive report layout changes, change
both. Differences: errors are InputError, only the columns the clocking check needs are read, and
the file may be an in-memory upload.

Evidence only. Visit Times never changes pay hours: pay stays on the booked hours (or whatever the
engine's pay basis is). The check raises review items for the office to look at.

The report (.xlsx, one row per carer per visit) has no booking id. Rows are joined to the bookings by
client name + date + booked start, and the carer's name. Review items name booking ids, dates and
times only; no client names, no cell text beyond a column name."""

from __future__ import annotations

import io
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable, Dict, FrozenSet, List, Optional, Tuple

from .model import Inputs
from .util import InputError, parse_clock

# A check-out more than this many minutes away from the booked finish is raised for review.
# This is the tool's own review threshold, not a rule from CareLineLive or a regulator.
CHECKOUT_TOLERANCE_MIN = 30
LIST_LIMIT = 20

_TITLES = {"mr", "mrs", "miss", "ms", "dr", "mx", "master", "sir", "lady", "rev", "prof"}
_CLIENT_NAMES = ("client", "section", "clientname")
_NEEDED = {"start": ("start",), "carer": ("carer",), "arrived": ("arrived",), "departed": ("departed",)}
_DT_FORMATS = ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
               "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y")
COLUMNS_MESSAGE = ("The Visit Times export needs the columns Client (or Section), Carer, Start, Arrived and Departed. "
                   "Use the Visit Times report from CareLineLive (XLSX).")


@dataclass
class VisitRow:
    client_key: FrozenSet[str]
    carer_key: FrozenSet[str]
    start: datetime  # booked start
    orig_start: Optional[datetime]
    booked_min: int  # 0 if the report does not say
    arrived: Optional[datetime]
    departed: Optional[datetime]
    status: str
    cancelled: bool
    sheet_row: int


def _k(s: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def name_key(text: object) -> FrozenSet[str]:
    """Order- and case-tolerant name: "Surname, Mrs First" and "First Surname" give the same word set."""
    words = re.findall(r"[a-z0-9']+", str(text or "").lower())
    return frozenset(w for w in words if w not in _TITLES)


def _names_agree(a: FrozenSet[str], b: FrozenSet[str]) -> bool:
    return bool(a) and bool(b) and (a <= b or b <= a)


def _dt(v: object) -> Optional[datetime]:
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    if isinstance(v, str):
        t = v.strip()
        for fmt in _DT_FORMATS:
            try:
                return datetime.strptime(t, fmt)
            except ValueError:
                continue
    return None


def _find_header(rows: List[tuple]) -> Optional[Tuple[int, Dict[str, int]]]:
    for i, r in enumerate(rows[:40]):
        keys: Dict[str, int] = {}
        for j, c in enumerate(r):
            kk = _k(c)
            if kk and kk not in keys:
                keys[kk] = j
        if all(any(n in keys for n in names) for names in _NEEDED.values()) and any(n in keys for n in _CLIENT_NAMES):
            return i, keys
    return None


def read_visit_times(source) -> List[VisitRow]:
    """Rows of one Visit Times report. `source` is a path or an in-memory upload (read_bytes)."""
    try:
        from openpyxl import load_workbook
        data = source.read_bytes() if hasattr(source, "read_bytes") else open(str(source), "rb").read()
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise InputError("The Visit Times export is not a readable XLSX workbook.") from None
    try:
        sheets = [wb["Visit Times"]] if "Visit Times" in wb.sheetnames else list(wb.worksheets)
        found = None
        for ws in sheets:
            rows = [tuple(r) for r in ws.iter_rows(max_col=40, values_only=True)]
            found = _find_header(rows)
            if found:
                break
        if not found:
            raise InputError(COLUMNS_MESSAGE)
    finally:
        wb.close()
    h, keys = found

    def col(*names: str) -> Optional[int]:
        return next((keys[n] for n in names if n in keys), None)

    c_client, c_carer, c_start = col(*_CLIENT_NAMES), col("carer"), col("start")
    c_arr, c_dep, c_orig = col("arrived"), col("departed"), col("originalstart")
    c_finish, c_dur, c_hours = col("finish"), col("duration"), col("durationhours")
    c_status, c_canc, c_date = col("status"), col("cancelled"), col("date")

    def cell(r: tuple, i: Optional[int]):
        return r[i] if i is not None and i < len(r) else None

    out: List[VisitRow] = []
    for n, r in enumerate(rows[h + 1:], start=h + 2):
        if not any(c is not None and str(c).strip() for c in r):
            continue
        start = _dt(cell(r, c_start))
        if start is None:
            continue
        if start.hour == 0 and start.minute == 0:
            d = _dt(cell(r, c_date))
            if d is not None and (d.hour or d.minute):
                start = d
        booked = 0
        v = cell(r, c_dur)
        if isinstance(v, str):
            m = re.fullmatch(r"\s*(\d{1,3}):(\d{2})(?::\d{2})?\s*", v)
            if m:
                booked = int(m[1]) * 60 + int(m[2])
        elif hasattr(v, "hour") and not isinstance(v, datetime):
            booked = v.hour * 60 + v.minute
        if not booked:
            hv = cell(r, c_hours)
            if isinstance(hv, (int, float)) and not isinstance(hv, bool):
                booked = int(round(float(hv) * 60))
        fin = _dt(cell(r, c_finish))
        if not booked and fin is not None:
            booked = int((fin - start).total_seconds() // 60)
        canc = cell(r, c_canc)
        out.append(VisitRow(
            name_key(cell(r, c_client)), name_key(cell(r, c_carer)), start, _dt(cell(r, c_orig)), booked,
            _dt(cell(r, c_arr)), _dt(cell(r, c_dep)), str(cell(r, c_status) or "").strip().lower(),
            canc is True or str(canc or "").strip().lower() in {"yes", "true", "1", "y", "cancelled"}, n))
    if not out:
        raise InputError("The Visit Times export has a header row but no visit rows.")
    return out


def _row_label(b) -> str:
    """Where the booking sits in the bookings export: 'file 1 row 7' (row 1 is the header)."""
    source, _sep, row = b.source.rpartition("#")
    m = re.fullmatch(r"bookings_0*(\d+)\.csv", source)
    return ("file %s " % m.group(1) if m else "") + ("row %s" % row if row.isdigit() else "row unknown")


def _fmt_visit(b) -> str:
    return "%s %s, %s, %d min, %s" % (b.day.strftime("%d %b"), b.start[:5] or "no start", b.btype or "booking", b.minutes, _row_label(b))


def _capped(items) -> str:
    items = sorted(t for t, _bid in items)
    return "; ".join(items[:LIST_LIMIT]) + (" (first %d of %d shown)" % (LIST_LIMIT, len(items)) if len(items) > LIST_LIMIT else "")


def check_clockings(inp: Inputs, rows: List[VisitRow], add: Callable[..., None]) -> Dict[str, int]:
    """Join the rows to the in-period bookings per carer per visit and raise review items.

    `add(item, detail, carer_key_or_None)` records a review item. Pay hours are not touched.
    Returns counts for display."""
    rs = inp.resolver
    index: Dict[Tuple[FrozenSet[str], date, int], List[VisitRow]] = defaultdict(list)
    for r in rows:
        if r.cancelled:
            continue
        for st in (r.start, r.orig_start):
            if st is not None:
                index[(r.client_key, st.date(), st.hour * 60 + st.minute)].append(r)
    used = set()
    missing_row: Dict[str, list] = defaultdict(list)
    no_in: Dict[str, list] = defaultdict(list)
    no_out: Dict[str, list] = defaultdict(list)
    far: Dict[str, list] = defaultdict(list)
    unjoinable = 0
    unjoinable_ids = []
    checked = 0
    for b in inp.bookings:
        if not (inp.period_start <= b.day <= inp.period_end) or b.cancelled or not b.carers:
            continue
        if inp.teams and not (set(b.teams) & set(inp.teams)):
            continue
        clock = parse_clock(b.start)
        client = name_key(b.client_name)
        if clock is None or not client:
            unjoinable += 1
            unjoinable_ids.append(b.booking_id)
            continue
        cands = index.get((client, b.day, clock), [])
        for c in b.carers:
            checked += 1
            ck = name_key(c)
            key = rs.key(c)
            row = next((r for r in cands if _names_agree(r.carer_key, ck)), None)
            if row is None:
                missing_row[key].append((_fmt_visit(b), b.booking_id))
                continue
            used.add(id(row))
            if row.arrived is None and row.departed is None:
                missing_row[key].append((_fmt_visit(b), b.booking_id))
            elif row.arrived is None:
                no_in[key].append((_fmt_visit(b), b.booking_id))
            elif row.departed is None:
                no_out[key].append((_fmt_visit(b), b.booking_id))
            else:
                booked_end = datetime(b.day.year, b.day.month, b.day.day) + timedelta(minutes=clock + b.minutes)
                gap = int(round((row.departed - booked_end).total_seconds() / 60))
                if abs(gap) > CHECKOUT_TOLERANCE_MIN:
                    far[key].append(("%s, checked out %d min %s the booked finish" %
                                    (_fmt_visit(b), abs(gap), "after" if gap > 0 else "before"), b.booking_id))
    unmatched_rows = sum(1 for r in rows if not r.cancelled and id(r) not in used)
    # The detail says what happened and lists the visits. Effect on pay and what to do come from review_bookings.GUIDANCE.
    def refs(items):
        return tuple(b for _t, b in items)
    for key, items in sorted(missing_row.items()):
        add("missing clocking", "%d visit(s) have no check-in or check-out in the Visit Times export. Visits: %s." % (len(items), _capped(items)), key, refs(items))
    for key, items in sorted(no_in.items()):
        add("missing check-in", "%d visit(s) have a check-out but no check-in. Visits: %s." % (len(items), _capped(items)), key, refs(items))
    for key, items in sorted(no_out.items()):
        add("missing check-out", "%d visit(s) have a check-in but no check-out. Visits: %s." % (len(items), _capped(items)), key, refs(items))
    for key, items in sorted(far.items()):
        add("check-out far from booked", "%d visit(s) were checked out more than %d minutes from the booked finish. Visits: %s." %
            (len(items), CHECKOUT_TOLERANCE_MIN, _capped(items)), key, refs(items))
    if unjoinable:
        add("visits could not be checked against Visit Times", "%d booking(s) have no start time or no client name in the bookings "
            "export, so they cannot be matched to the Visit Times export." % unjoinable, None, tuple(unjoinable_ids))
    if unmatched_rows:
        add("Visit Times rows without a booking", "%d row(s) in the Visit Times export match no booking in the period "
            "(a different period, team or client name spelling)." % unmatched_rows, None)
    return {"visits_checked": checked, "no_row": sum(len(v) for v in missing_row.values()),
            "no_check_in": sum(len(v) for v in no_in.values()), "no_check_out": sum(len(v) for v in no_out.values()),
            "far_from_booked": sum(len(v) for v in far.values()), "unmatched_rows": unmatched_rows,
            "unjoinable_bookings": unjoinable}
