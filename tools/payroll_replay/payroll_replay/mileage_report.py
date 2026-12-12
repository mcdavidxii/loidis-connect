"""Reader for the CareLineLive Mileage report xlsx (sheet 'Mileage').

Layout: header rows (Booked / Payable / Paid, then Miles / Travel Time), then one row per carer:
A = name (may contain a comma), B = period label, C Booked Miles, D Booked Travel Time (hours),
E Payable Miles, F Payable Travel Time, G Paid Miles, H Paid Travel Time. 'Total' rows are skipped.
The header row is found by its 'Booked' / 'Payable' / 'Paid' words.
"""

from __future__ import annotations

import datetime as dt
import io
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional

from openpyxl import load_workbook

from .model import Issues, MileageRow
from .util import InputError


def _num(v: Any) -> Optional[Decimal]:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return Decimal(str(v))
    if isinstance(v, dt.time):
        return Decimal(v.hour) + Decimal(v.minute) / 60
    if isinstance(v, dt.timedelta):
        return Decimal(v.total_seconds()) / 3600
    if isinstance(v, str):
        try:
            d = Decimal(v.strip().replace(",", ""))
        except InvalidOperation:
            return None
        return d if d.is_finite() else None
    return None


def _text(v: Any) -> str:
    return " ".join(str(v).split()).lower() if isinstance(v, str) else ""


def _find_columns(rows: List[tuple]) -> tuple:
    """Return (header_index, {'booked_miles': col, 'payable_miles': col, 'paid_miles': col})."""
    for i, row in enumerate(rows):
        words = " ".join(_text(c) for c in row)
        if "booked" in words and "payable" in words and "paid" in words:
            nxt = rows[i + 1] if i + 1 < len(rows) else ()
            cols: Dict[str, int] = {}
            for j, c in enumerate(row):
                label = _text(c)
                if not label:
                    continue
                below = _text(nxt[j]) if j < len(nxt) else ""
                full = label + " " + below
                if "mile" not in full:
                    continue
                for word in ("booked", "payable", "paid"):
                    if label.startswith(word) or full.startswith(word):
                        cols.setdefault(word + "_miles", j)
            if "booked_miles" in cols:
                # Two-row headers: values start after the second header row.
                two_rows = bool(nxt) and any("mile" in _text(c) for c in nxt)
                return (i + 1 if two_rows else i), cols
    raise InputError("Mileage report: no header row with Booked, Payable and Paid columns found.")


def read_mileage_report(path: Path, issues: Issues) -> List[MileageRow]:
    try:
        source = io.BytesIO(path.read_bytes()) if hasattr(path, "read_bytes") and not isinstance(path, Path) else Path(path)
        wb = load_workbook(source, data_only=True, read_only=True)
    except Exception:
        raise InputError("Cannot read %s as an xlsx workbook." % (path.name if hasattr(path, "name") else Path(path).name))
    try:
        if "Mileage" in wb.sheetnames:
            ws = wb["Mileage"]
        else:
            if not isinstance(path, Path) and hasattr(path, "read_bytes"):
                raise InputError("Mileage report: sheet 'Mileage' is required for uploads.")
            ws = wb[wb.sheetnames[0]]
            issues.add("mileage report sheet", "No sheet named 'Mileage'; the first sheet was used.")
        if (ws.max_row or 0) > 100000 or (ws.max_column or 0) > 32:
            raise InputError("Mileage report exceeds the supported worksheet dimensions.")
        rows = [tuple(r) for r in ws.iter_rows(max_col=32, values_only=True)]
    finally:
        wb.close()
    hdr, cols = _find_columns(rows)
    out: List[MileageRow] = []
    for idx in range(hdr + 1, len(rows)):
        row = rows[idx]
        number = idx + 1
        first = row[0] if row else None
        if not (isinstance(first, str) and first.strip()):
            continue
        name = " ".join(first.split())
        if name.lower().rstrip(":") in ("total", "totals", "grand total"):
            continue
        def col(key: str) -> Optional[Decimal]:
            j = cols.get(key)
            return _num(row[j]) if j is not None and len(row) > j else None
        booked = col("booked_miles")
        if booked is None:
            if any(c not in (None, "") for c in row[1:]):
                issues.add("mileage report row", "Row %d has no Booked Miles figure; skipped." % number)
            continue
        lab = row[1] if len(row) > 1 else None
        if isinstance(lab, (dt.datetime, dt.date)):
            lab = lab.strftime("%Y-%m-%d")
        out.append(MileageRow(number, name, booked, col("payable_miles"), col("paid_miles"), " ".join(str(lab).split()) if lab is not None else ""))
    return out
