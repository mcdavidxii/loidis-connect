"""Exact-ID client labels for the local browser only; never export or log these values."""

from collections import defaultdict
from typing import Dict, Iterable, Optional

from .locations import Locations
from .model import Booking
from .util import clean


def _label_key(label: str) -> str:
    label = clean(label)
    if label.count(",") == 1:
        surname, given = (clean(part) for part in label.split(","))
        if surname and given:
            label = given + " " + surname
    return label.casefold()


def client_display_names(bookings: Iterable[Booking], locations: Optional[Locations] = None) -> Dict[str, str]:
    """Return booking-ID labels only where the supplied sources agree.

    No name matching, partial-ID matching or inference from other clients is allowed.
    A conflicting name anywhere for an exact client ID suppresses that client's labels.
    Duplicate booking IDs with different client identities are also suppressed.
    Callers must HTML-escape labels and keep the map out of reports and logs.
    """
    rows = list(bookings)
    by_booking = defaultdict(list)
    by_client = defaultdict(dict)
    blocked = set(locations.ambiguous_client_ids if locations else ())

    def note(client_id, label):
        label = clean(label)
        if client_id and label:
            by_client[client_id].setdefault(_label_key(label), label)

    if locations:
        for client_id, label in locations.client_display_names.items():
            note(client_id, label)
    for booking in rows:
        by_booking[booking.booking_id].append(booking)
        note(booking.client_id, booking.client_name)

    result = {}
    for booking_id, candidates in by_booking.items():
        if not booking_id:
            continue
        identities = {(b.client_id, _label_key(b.client_name)) for b in candidates}
        if len(identities) != 1:
            continue
        booking = candidates[0]
        if booking.client_id:
            labels = by_client[booking.client_id]
            if booking.client_id in blocked or len(labels) != 1:
                continue
            result[booking_id] = next(iter(labels.values()))
        elif clean(booking.client_name):
            # The booking itself supplies the label; it is never matched to a snapshot name.
            result[booking_id] = clean(booking.client_name)
    return result


def client_display_name(booking_id: str, bookings: Iterable[Booking],
                        locations: Optional[Locations] = None) -> Optional[str]:
    """Look up one exact booking ID; unknown or ambiguous identities return None."""
    return client_display_names(bookings, locations).get(booking_id)
