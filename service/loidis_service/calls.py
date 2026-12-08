"""Which call (morning, tea or bed) a booked visit is, for the never-late rule. Pure functions."""
from __future__ import annotations

import re

CALLS = ("morning", "tea", "bed")


def _hhmm(text: str) -> int:
    h, m = text.split(":")
    return int(h) * 60 + int(m)


def _has_word(booking_type: str, words: list[str]) -> bool:
    tokens = set(re.findall(r"[a-z0-9]+", (booking_type or "").lower()))
    return any(w.strip().lower() in tokens for w in words)


def call_of(booking_type: str | None, start_minute: int, settings: dict) -> str | None:
    """"morning", "tea", "bed" or None (lunch and everything else).

    1. a morning/tea/bed word in the booking type decides it;
    2. else an "other" word (lunch, respite, domestic, night ...) means a different kind of visit: None;
    3. else the booked start inside a time band (start inclusive, end exclusive); else None.
    `settings` is the agency settings dict (call_booking_type_words, call_time_bands)."""
    from .settings_file import DEFAULT_AGENCY  # missing keys (older settings) fall back to the defaults

    words = settings.get("call_booking_type_words") or DEFAULT_AGENCY["call_booking_type_words"]
    bands = settings.get("call_time_bands") or DEFAULT_AGENCY["call_time_bands"]
    for call in CALLS:
        if _has_word(booking_type or "", words.get(call, [])):
            return call
    if _has_word(booking_type or "", words.get("other", [])):
        return None
    minute = start_minute % 1440
    for call in CALLS:
        lo, hi = bands[call]
        if _hhmm(lo) <= minute < _hhmm(hi):
            return call
    return None
