"""Rates that may pre-fill an upload run.

Company-wide rates are the replay defaults in model.Settings (the values that reproduced the November 2026 payroll).
Per-carer hourly rates are personal pay data: they are never kept in git. They are loaded at run time from the
git-ignored office rates CSV (columns carer, effective_from, hourly_rate; the replay format) when it exists, and
every value stays editable in memory. Nothing here is written to disk."""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import List, Optional, Tuple

from .memory_files import MemoryFile
from .model import Settings
from .tables import read_table
from .util import InputError, clean, parse_date, parse_decimal

DEFAULT_RATES_FILE = Path("data") / "private" / "payroll" / "rates.csv"  # as in the README replay examples
PREFILL_NOTE = "Pre-filled from the November 2026 payroll: check before use"

# field -> (label, unit)
COMPANY_FIELDS = OrderedDict([
    ("mileage_rate", ("Mileage", "£ per mile")),
    ("extra_mileage_rate", ("Extra authorised mileage", "£ per mile")),
    ("waking_night_rate", ("Waking night", "£ per hour")),
    ("sleep_in_flat", ("Sleep-in", "£ per night")),
    ("on_call_per_day", ("On-call", "£ per day")),
])
COMPANY_DEFAULTS = {f: getattr(Settings(), f) for f in COMPANY_FIELDS}

Row = Tuple[str, str, Decimal]  # carer name, effective_from (ISO), hourly rate


def default_rates_file(repo_root: Path) -> Optional[Path]:
    p = repo_root / DEFAULT_RATES_FILE
    return p if p.is_file() else None


def read_rate_rows(source) -> List[Row]:
    """Rows of a rates CSV (a path or an in-memory file). Unreadable rows are skipped; a bad file raises InputError."""
    out: List[Row] = []
    for _n, r in read_table(source, ["carer", "effective_from", "hourly_rate"]):
        d, rate = parse_date(r["effectivefrom"]), parse_decimal(r["hourlyrate"])
        if clean(r["carer"]) and d is not None and rate is not None and rate >= 0:
            out.append((clean(r["carer"]), d.isoformat(), rate))
    return out


def loaded_on(path: Path) -> str:
    try:
        return datetime.fromtimestamp(Path(path).stat().st_mtime).strftime("%d %b %Y")
    except OSError:
        return "date unknown"


def rows_to_file(rows: List[Row]) -> MemoryFile:
    f = MemoryFile("rates.csv")
    f.content = "carer,effective_from,hourly_rate\r\n" + "".join(
        "%s,%s,%s\r\n" % (n.replace(",", " ").replace('"', ""), d, r) for n, d, r in rows)
    return f
