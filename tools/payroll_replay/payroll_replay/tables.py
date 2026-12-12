"""Generic CSV table reader with forgiving header matching."""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Dict, Iterable, List, Sequence, Tuple

from .util import InputError

Row = Tuple[int, Dict[str, str]]  # (spreadsheet-style row number, header-key -> cell)


def hkey(s: str) -> str:
    """Header key: lowercase letters and digits only ('Booked_Hours' -> 'bookedhours')."""
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def read_table(path: Path, required: Sequence[str], optional: Iterable[str] = ()) -> List[Row]:
    """Read a CSV. Row 1 is the header, so the first data row is 2. Blank rows are skipped.

    Errors name the file and the missing columns, never cell values."""
    path = path if hasattr(path, "read_bytes") else Path(path)
    try:
        data = path.read_bytes()
    except OSError:
        raise InputError("Cannot read %s." % path.name)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise InputError("%s is empty." % path.name)
    header = [hkey(h) for h in rows[0]]
    missing = [c for c in required if hkey(c) not in header]
    if missing:
        raise InputError("%s: columns not found: %s." % (path.name, ", ".join(missing)))
    wanted = {hkey(c) for c in list(required) + list(optional)}
    out: List[Row] = []
    for n, r in enumerate(rows[1:], start=2):
        if not any(c.strip() for c in r):
            continue
        d: Dict[str, str] = {}
        for i, h in enumerate(header):
            if h in wanted and h not in d:
                d[h] = r[i].strip() if i < len(r) else ""
        out.append((n, d))
    return out
