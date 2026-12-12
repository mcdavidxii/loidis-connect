"""Small shared helpers: names, dates, decimals, money."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Optional, Tuple


class InputError(Exception):
    """A problem with an input file. Messages name files and columns only, never cell values."""


def clean(s: Optional[str]) -> str:
    """Trim and collapse internal whitespace."""
    return " ".join((s or "").split())


def norm(s: Optional[str]) -> str:
    """Name key: trimmed, whitespace collapsed, casefolded."""
    return clean(s).casefold()


def standard_bounds(y: int, mo: int) -> Tuple[date, date]:
    py, pm = (y - 1, 12) if mo == 1 else (y, mo - 1)
    return date(py, pm, 24), date(y, mo, 23)


def period_label(start: date, end: date) -> str:
    """The short label for a period: 'YYYY-MM' when it is the usual 24th to 23rd, else 'YYYY-MM-DD..YYYY-MM-DD'."""
    if start.day == 24 and end.day == 23 and standard_bounds(end.year, end.month) == (start, end):
        return end.strftime("%Y-%m")
    return "%s..%s" % (start.isoformat(), end.isoformat())


def period_text(start: date, end: date) -> str:
    return "%s – %s" % (start.strftime("%d %b %Y"), end.strftime("%d %b %Y"))


def is_standard(start: date, end: date) -> bool:
    return "." not in period_label(start, end)


def period_bounds(label: str) -> Tuple[date, date]:
    """'2026-11' -> (2026-10-24, 2026-11-23), both inclusive. 'YYYY-MM-DD..YYYY-MM-DD' gives those dates."""
    r = re.fullmatch(r"\s*(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})\s*", label or "")
    if r:
        try:
            return date.fromisoformat(r[1]), date.fromisoformat(r[2])
        except ValueError:
            raise InputError("The pay period dates are not valid dates.") from None
    m = re.fullmatch(r"\s*(\d{4})-(\d{2})\s*", label or "")
    if not m or not 1 <= int(m[2]) <= 12:
        raise InputError("--period must look like 2026-11 (the month the period closes in).")
    return standard_bounds(int(m[1]), int(m[2]))


def parse_date(s: Optional[str]) -> Optional[date]:
    s = (s or "").strip().split(" ")[0]
    for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def parse_decimal(s: Optional[str]) -> Optional[Decimal]:
    t = (s or "").strip().replace("£", "").replace(",", "")
    if not t:
        return None
    try:
        d = Decimal(t)
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def parse_minutes_hhmm(s: Optional[str]) -> Optional[int]:
    """'1:30' or '01:30:00' -> 90."""
    m = re.fullmatch(r"\s*(\d+):(\d{2})(?::\d{2})?\s*", s or "")
    return int(m[1]) * 60 + int(m[2]) if m else None


def parse_clock(s: Optional[str]) -> Optional[int]:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?::\d{2})?\s*", s or "")
    if not m or int(m[2]) >= 60:
        return None
    return int(m[1]) * 60 + int(m[2])


def parse_hours(s: Optional[str]) -> Optional[Decimal]:
    """Hours as a decimal ('37.5') or h:mm ('37:30')."""
    mins = parse_minutes_hhmm(s)
    if mins is not None:
        return Decimal(mins) / 60
    return parse_decimal(s)


def money(d: Decimal) -> Decimal:
    return d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def hours_from_minutes(minutes: int) -> Decimal:
    return (Decimal(minutes) / 60).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def daterange_days(start: date, end: date) -> int:
    return (end - start + timedelta(days=1)).days
