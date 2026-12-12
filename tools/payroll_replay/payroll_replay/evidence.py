"""Readers for the two evidence files that feed suggestions.

* The CareLineLive Client Journal report (xlsx, sheet "Client Journal"). Only Date, Time, Client,
  Type and Author are read. The Content, Categories and Attachments columns are never loaded: the
  worksheet is read only as far right as the last needed column, and every other cell in that
  span is dropped without being looked at. Note text must never reach memory, output or an error.
* The office's passenger log (the private checks CSV): date, carer names, logged passenger, miles.

Errors name files, sheets and columns only, never cell values."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Sequence

from .locations import name_key
from .tables import hkey, read_table
from .util import InputError, clean, parse_clock, parse_date, parse_decimal

JOURNAL_SHEET = "client journal"
NEEDED = ("date", "time", "client", "type", "author")
VISIT_NOTE, DEPARTURE, HANDOVER = "visit note", "departure comment", "handover note"
NOTE_KINDS = (VISIT_NOTE, DEPARTURE, HANDOVER)


@dataclass
class JournalEntry:
    day: date
    minute: Optional[int]  # minutes after midnight; None if the time is unreadable
    client: FrozenSet[str]  # name_key of the journal's Client cell
    kind: str  # casefolded Type
    author: str  # raw Author cell (resolved to a carer elsewhere)


@dataclass
class Journal:
    entries: List[JournalEntry] = field(default_factory=list)
    rows: int = 0  # data rows read
    skipped: int = 0  # rows without a readable date, client, type or author
    other_types: int = 0  # rows of a type that is not a note kind
    files: int = 0


def _minute(v) -> Optional[int]:
    if isinstance(v, datetime):
        return v.hour * 60 + v.minute
    if isinstance(v, time):
        return v.hour * 60 + v.minute
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 1:
        return int(round(v * 1440)) % 1440
    if isinstance(v, str):
        m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?::\d{2})?\s*([AaPp][Mm])?\s*", v)
        if not m or int(m[2]) >= 60:
            return None
        h = int(m[1])
        if m[3]:
            if h < 1 or h > 12:
                return None
            h = h % 12 + (12 if m[3].lower() == "pm" else 0)
        return h * 60 + int(m[2]) if h < 24 else None
    return None


def _day(v) -> Optional[date]:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, str):
        return parse_date(v)
    return None


def read_journal(paths: Sequence[Path]) -> Journal:
    """`paths` may hold real paths or in-memory uploads (objects with read_bytes and a name)."""
    try:
        from openpyxl import load_workbook
    except ImportError:  # pragma: no cover
        raise InputError("openpyxl is needed to read the Client Journal report.")
    j = Journal()
    for path in paths:
        memory = not isinstance(path, Path) and hasattr(path, "read_bytes")
        name = path.name if memory else Path(path).name
        try:
            wb = load_workbook(io.BytesIO(path.read_bytes()) if memory else str(path), read_only=True, data_only=True)
        except Exception as ex:
            raise InputError("Cannot read %s as an xlsx workbook (%s)." % (name, type(ex).__name__))
        try:
            sheet = next((s for s in wb.sheetnames if clean(s).casefold() == JOURNAL_SHEET), None)
            if sheet is None:
                raise InputError('%s: sheet "Client Journal" not found.' % name)
            ws = wb[sheet]
            hdr_row, idx = None, {}
            for n, row in enumerate(ws.iter_rows(min_row=1, max_row=60, max_col=20, values_only=True), start=1):
                cells = [clean(str(c)).casefold() if c is not None else "" for c in row]
                if "author" in cells:
                    hdr_row = n
                    for i, c in enumerate(cells):
                        if c and c not in idx:  # a repeated header keeps its first column
                            idx[c] = i
                    break
            if hdr_row is None:
                raise InputError("%s: no header row with an Author column in the first 60 rows." % name)
            missing = [c for c in NEEDED if c not in idx]
            if missing:
                raise InputError("%s: columns not found: %s." % (name, ", ".join(missing)))
            width = max(idx[c] for c in NEEDED) + 1
            for row in ws.iter_rows(min_row=hdr_row + 1, max_col=width, values_only=True):
                cells = list(row) + [None] * (width - len(row))
                d, t, cl, ty, au = (cells[idx[c]] for c in NEEDED)
                cells = None  # drop the rest of the span (it may include Content) at once
                if d is None and cl is None and ty is None and au is None:
                    continue
                j.rows += 1
                day = _day(d)
                client = name_key(cl) if cl is not None else frozenset()
                kind = clean(str(ty)).casefold() if ty is not None else ""
                author = clean(str(au)) if au is not None else ""
                if day is None or not client or not kind or not author:
                    j.skipped += 1
                    continue
                if kind not in NOTE_KINDS:
                    j.other_types += 1
                    continue
                j.entries.append(JournalEntry(day, _minute(t), client, kind, author))
            j.files += 1
        finally:
            wb.close()
    return j


@dataclass
class LogRow:
    row: int
    day: date
    name_a: str
    name_b: str
    id_a: str
    id_b: str
    passenger_name: str
    passenger_id: str
    miles: Optional[Decimal]


def read_passenger_log(path: Path) -> List[LogRow]:
    """The office passenger log. The IDs in it (Carer#N) belong to the log, not to CareLineLive:
    carers are matched by name; the IDs only tell which of the two named carers was logged."""
    cols = ["date", "carer_a_name", "carer_b_name"]
    opt = ["carer_a_id", "carer_b_id", "logged_passenger_name", "logged_passenger_id", "logged_miles"]
    out: List[LogRow] = []
    for n, r in read_table(path, cols, opt):
        day = parse_date(r.get(hkey("date"), ""))
        if day is None:
            continue
        g = lambda c: clean(r.get(hkey(c), ""))
        out.append(LogRow(n, day, g("carer_a_name"), g("carer_b_name"), g("carer_a_id"), g("carer_b_id"),
                          g("logged_passenger_name"), g("logged_passenger_id"),
                          parse_decimal(r.get(hkey("logged_miles"), ""))))
    return out
