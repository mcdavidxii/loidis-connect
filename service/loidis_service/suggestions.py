"""Schedule suggestions from a real week (docs/ENGINE_API.md, "Suggestions from the real week").

Compares one week of real bookings with the saved client schedules and lists what the coordinator
may want to change in the schedules. Nothing is applied here: every item is a suggestion that a
person ticks (AI and the engine only suggest). Output holds client ids and references, times,
booking types, weekdays, dates and counts; no names and no carers. Pure functions, nothing stored,
nothing logged.

Matching: a booking matches a schedule visit of the same client when the weekday is one of the
visit's days, the booking type is the same and the start is within the move window of the visit's
usual start (`agency.move_window_minutes`, default 30). Duration is not compared.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date

from .bookings import Booking, monday_of
from .errors import ServiceError
from .schedules import ROUND_MIN, _cluster, _mode, hhmm
from .settings_file import DAYS, ClientSchedule, ScheduleVisit, SettingsFile, hhmm_to_min

DEFAULT_WINDOW_MIN = 30


def _type(s: str) -> str:
    return " ".join((s or "").lower().split())


def _gap(a: int, b: int) -> int:
    d = abs(a - b) % 1440
    return min(d, 1440 - d)


def match_visit(booking: Booking, visits: list[ScheduleVisit], window: int) -> ScheduleVisit | None:
    """The saved visit this booking belongs to: nearest usual start within the window, else None."""
    day = DAYS[booking.day.weekday()]
    best: tuple[int, str, ScheduleVisit] | None = None
    for v in visits:
        if day not in v.days or _type(v.booking_type) != _type(booking.booking_type):
            continue
        gap = _gap(hhmm_to_min(v.start), booking.start)
        if gap <= window and (best is None or (gap, v.id) < best[:2]):
            best = (gap, v.id, v)
    return best[2] if best else None


def visits_from_bookings(bookings: list[Booking], key_prefix: str) -> list[dict]:
    """Recurring visits as the bookings show them: per weekday and booking type the bookings are
    clustered by start (as learning does), and identical slots on several weekdays become one
    visit with several days. Start is the median rounded to 5 minutes, duration and carers needed
    the most common (ties: larger)."""
    by_slot: dict[tuple[int, str], list[Booking]] = defaultdict(list)
    for b in bookings:
        by_slot[(b.day.weekday(), b.booking_type)].append(b)
    merged: dict[tuple, dict] = {}
    for (wd, btype), items in sorted(by_slot.items()):
        for slot in _cluster(items):
            start = (int(round(statistics.median([b.start for b in slot]) / ROUND_MIN)) * ROUND_MIN) % 1440
            dur = _mode([b.duration for b in slot])
            need = _mode([b.expected for b in slot])
            m = merged.setdefault((start, dur, btype, need), {"days": set(), "dates": set(), "bookings": 0})
            m["days"].add(wd)
            m["dates"].update(b.day for b in slot)
            m["bookings"] += len(slot)
    out = []
    for (start, dur, btype, need), m in sorted(merged.items(), key=lambda kv: (min(kv[1]["days"]), kv[0][0], kv[0][2])):
        days = [DAYS[d] for d in sorted(m["days"])]
        out.append({
            "key": f"{key_prefix}|{'-'.join(days)}|{hhmm(start)}|{btype}|{dur}|{need}",
            "days": days, "start": hhmm(start), "duration_min": dur, "booking_type": btype, "carers_needed": need,
            "bookings": m["bookings"], "dates": sorted(d.isoformat() for d in m["dates"]),
            "crosses_midnight": start + dur > 1440,
        })
    return out


def suggest_schedule_changes(bookings: list[Booking], schedules: dict[str, ClientSchedule],
                             window: int = DEFAULT_WINDOW_MIN, client_refs: dict[str, str] | None = None) -> dict:
    live = [b for b in bookings if not b.cancelled]
    weeks = sorted({monday_of(b.day) for b in live})
    if not live:
        raise ServiceError("The bookings file has no live (not cancelled) bookings.", 422)
    if len(weeks) > 1:
        raise ServiceError(f"The bookings cover {len(weeks)} different weeks; upload one week (Monday to Sunday).", 422)
    refs = client_refs or {}
    by_client: dict[str, list[Booking]] = defaultdict(list)
    for b in live:
        by_client[b.client_id].append(b)

    clients: list[dict] = []
    matched = unmatched = no_schedule_bookings = 0
    by_type: dict[str, int] = defaultdict(int)
    for cid, bs in sorted(by_client.items()):
        sc = schedules.get(cid)
        ref = next((b.client_ref for b in bs if b.client_ref), "") or refs.get(cid, "")
        entry = {"client_id": cid, "client_ref": ref, "has_schedule": bool(sc and sc.visits),
                 "schedule_confirmed": bool(sc and sc.confirmed), "add_visits": [], "set_carers": [],
                 "create_schedule": None}
        if not sc or not sc.visits:
            visits = visits_from_bookings(bs, f"{cid}|new")
            for i, v in enumerate(visits, 1):
                v["id"] = f"v{i}"
            entry["create_schedule"] = {"bookings": len(bs), "visits": visits}
            no_schedule_bookings += len(bs)
            for b in bs:
                by_type[b.booking_type] += 1
            clients.append(entry)
            continue
        hits: dict[str, dict[date, int]] = defaultdict(dict)  # visit id -> date -> most carers expected
        rest: list[Booking] = []
        for b in bs:
            v = match_visit(b, sc.visits, window)
            if v is None:
                rest.append(b)
            else:
                matched += 1
                hits[v.id][b.day] = max(hits[v.id].get(b.day, 0), b.expected)
        unmatched += len(rest)
        for b in rest:
            by_type[b.booking_type] += 1
        entry["add_visits"] = visits_from_bookings(rest, f"{cid}|add")
        by_id = {v.id: v for v in sc.visits}
        for vid, per_date in sorted(hits.items()):
            v = by_id[vid]
            groups: dict[int, list[date]] = defaultdict(list)
            for d, need in per_date.items():
                if need > v.carers_needed:
                    groups[need].append(d)
            for need, dates in sorted(groups.items()):
                days = sorted({d.weekday() for d in dates})
                names = [DAYS[d] for d in days]
                entry["set_carers"].append({
                    "key": f"{cid}|carers|{vid}|{'-'.join(names)}|{need}", "visit_id": vid, "days": names,
                    "carers_needed": v.carers_needed, "expected_carers": need, "bookings": len(dates),
                    "dates": sorted(d.isoformat() for d in dates), "all_days": set(names) >= set(v.days),
                })
        if entry["add_visits"] or entry["set_carers"]:
            clients.append(entry)

    clients = [c for c in clients if c["add_visits"] or c["set_carers"] or c["create_schedule"]]
    add_visits = [v for c in clients for v in c["add_visits"]]
    created = [v for c in clients if c["create_schedule"] for v in c["create_schedule"]["visits"]]
    overnight = sum(1 for v in [*add_visits, *created] if v["crosses_midnight"])
    notes = [
        "No booking type is left out when schedules are learned, and visits that run past midnight are kept. "
        "A booking type missing from the schedules was dropped because it happened in fewer than half of the weeks "
        "learned from, or the client had no bookings in those weeks.",
    ]
    if overnight:
        notes.append(f"{overnight} suggested visit(s) run past midnight (for example Waking Night): their start is the "
                     "booked start and the duration carries them into the next morning.")
    return {
        "week_start": weeks[0].isoformat(),
        "move_window_minutes": window,
        "counts": {
            "bookings": len(live), "matched": matched, "not_in_schedule": unmatched + no_schedule_bookings,
            "clients": len(by_client), "clients_with_suggestions": len(clients),
            "add_visits": len(add_visits), "set_carers": sum(len(c["set_carers"]) for c in clients),
            "no_schedule_clients": sum(1 for c in clients if c["create_schedule"]),
            "overnight_visits": overnight,
        },
        "by_booking_type": dict(sorted(by_type.items())),
        "clients": clients,
        "notes": notes,
    }


def suggestions_for(data: bytes, settings: SettingsFile) -> dict:
    from .bookings import require_valid

    rows, _info = require_valid(data)
    window = settings.agency.get("move_window_minutes", DEFAULT_WINDOW_MIN)
    window = int(window) if isinstance(window, (int, float)) and not isinstance(window, bool) and window >= 0 else DEFAULT_WINDOW_MIN
    refs = {c.id: c.ref for c in settings.clients if c.ref}
    return suggest_schedule_changes(rows, settings.client_schedules, window, refs)
