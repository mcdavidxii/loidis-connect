"""Local, ephemeral checks of raw bookings against the saved availability settings."""
from __future__ import annotations

from datetime import date, timedelta

from loidis_rota.models import Settings

from .bookings import require_valid
from .counting import counted_minutes, visit_kind
from .settings_file import (DAYS, DEFAULT_MAX_DAYS_WEEK, DEFAULT_WEEKLY_MAX_HOURS,
                            CarerSettings, SettingsFile, norm_name)

DISCLAIMER = (
    "Raw saved-availability check only. This does not fetch live CareLineLive availability or leave, "
    "check travel, overlaps or client requirements, or predict the engine's final allocation. "
    "Hours are booked care hours, excluding travel, counted as the engine counts them towards a carer's weekly hours. Eligible means active and within saved hours and "
    "contract dates only; it does not guarantee capacity or suitability."
)


OVER_48_HOURS = 48  # Working Time Regulations average; over it needs an opt-out check (warning only)


def _intervals(carer: CarerSettings, weekday: int, day: date | None = None,
               preferred: bool = False) -> list[tuple[int, int]]:
    """Saved availability for a weekday; with `preferred` (working days are a preference) a day
    with no saved hours gets the carer's usual pattern, as the planner does."""
    if not carer.has_hours():
        return [(0, 1440)] if carer.available_any_time else []
    # a block to the end of the day carries on past midnight when the next date is also workable
    # (the same rule the planner uses; leave is not checked here)
    blocks = carer.blocks_through_midnight(
        weekday, day is None or _contract(carer, day + timedelta(days=1)), preferred)
    # Overnight blocks saved on yesterday also cover this morning.
    blocks += [(max(0, s - 1440), e - 1440) for s, e in carer.blocks((weekday - 1) % 7, preferred) if e > 1440]
    merged: list[tuple[int, int]] = []
    for start, end in sorted(blocks):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _contract(carer, day):
    return (not carer.contract_start_date or day >= carer.contract_start_date) and (
        not carer.contract_finish_date or day <= carer.contract_finish_date)


def availability_preflight(data: bytes, settings: SettingsFile, engine_settings: Settings | None = None) -> dict:
    bookings, info = require_valid(data)
    bookings = [b for b in bookings if not b.cancelled]
    preferred = settings.agency.get("working_days_mode", "preferred") == "preferred"
    by_name: dict[str, set[str]] = {}
    by_id = {c.id: c for c in settings.carers}
    for carer in settings.carers:
        if norm_name(carer.name):
            by_name.setdefault(norm_name(carer.name), set()).add(carer.id)
    saved = settings.saved_matches()
    profiles: dict[str, dict] = {}
    groups: dict[tuple[str, object], dict] = {}
    for booking in bookings:
        branches = booking.teams or [""]
        for branch in branches:
            key = (branch, booking.day)
            if key not in groups:
                eligible = [c for c in settings.carers if c.active and branch
                            and any(team.casefold() == branch.casefold() for team in c.teams)
                            and _contract(c, booking.day) and _intervals(c, booking.day.weekday(), None, preferred)]
                groups[key] = {"branch": branch, "date": booking.day.isoformat(),
                               "day": DAYS[booking.day.weekday()], "booked_carers": set(),
                               "eligible_carers": sorted(c.name or c.id for c in eligible),
                               "booked_hours": 0, "eligible_hours": round(sum(
                                   sum(max(0, min(1440, e) - s) for s, e in _intervals(c, booking.day.weekday(), None, preferred))
                                   for c in eligible) / 60, 2)}
        # Deduplicate repeated aliases for one carer on a double-up booking.
        assigned = set()
        for name in booking.carer_names:
            hits = by_name.get(norm_name(name), set())
            cid = saved.get(norm_name(name))
            if cid not in by_id:
                cid = next(iter(hits)) if len(hits) == 1 else None
            key = cid or "unmatched:" + norm_name(name)
            if key in assigned:
                continue
            assigned.add(key)
            carer = by_id.get(cid)
            profile = profiles.setdefault(key, {
                "name": (carer.name or name) if carer else name, "carer_id": cid,
                "booked_hours": 0, "booked_days": set(), "booked_by_day": {},
                "weekly_max_hours": (carer.weekly_max_hours or DEFAULT_WEEKLY_MAX_HOURS) if carer else None,
                "max_days_week": (carer.max_days_week or DEFAULT_MAX_DAYS_WEEK) if carer else None,
                "saved_days_off": [DAYS[d] for d in range(7) if not _intervals(carer, d)] if carer else [],
                "off_pattern_days": [],
                "issues": [],
            })
            # the engine's own counting rule (a sleep-in may count fewer hours than its length)
            counted = counted_minutes(booking.duration, visit_kind(booking), engine_settings) / 60
            profile["booked_hours"] += counted
            profile["booked_days"].add(DAYS[booking.day.weekday()])
            if (preferred and carer and carer.has_hours() and not carer.is_saved_day(booking.day.weekday())
                    and DAYS[booking.day.weekday()] not in profile["off_pattern_days"]):
                profile["off_pattern_days"].append(DAYS[booking.day.weekday()])
            date_key = booking.day.isoformat()
            profile["booked_by_day"][date_key] = profile["booked_by_day"].get(date_key, 0) + counted
            codes = []
            if not carer:
                codes.append("unmatched")
            else:
                if not carer.active:
                    codes.append("inactive")
                if not _contract(carer, booking.day):
                    codes.append("contract_dates")
                intervals = _intervals(carer, booking.day.weekday(), booking.day, preferred)
                if not intervals:
                    codes.append("day_off")
                elif not any(s <= booking.start and booking.start + booking.duration <= e for s, e in intervals):
                    codes.append("outside_hours")
            for code in codes:
                profile["issues"].append({"code": code, "day": DAYS[booking.day.weekday()],
                    "date": booking.day.isoformat(), "start": f"{booking.start // 60:02}:{booking.start % 60:02}",
                    "duration_min": booking.duration, "branch": ", ".join(branches)})
            for branch in branches:
                group = groups[(branch, booking.day)]
                group["booked_carers"].add(profile["name"])
                group["booked_hours"] += booking.duration / 60
    for profile in profiles.values():
        if profile["carer_id"]:
            if profile["booked_hours"] > profile["weekly_max_hours"] + 1e-8:
                profile["issues"].append({"code": "weekly_hours"})
            if len(profile["booked_days"]) > profile["max_days_week"]:
                profile["issues"].append({"code": "weekly_days"})
        profile["over_48_hours"] = profile["booked_hours"] > OVER_48_HOURS + 1e-8
        profile["booked_days"] = [d for d in DAYS if d in profile["booked_days"]]
        profile["booked_hours"] = round(profile["booked_hours"], 2)
        profile["booked_by_day"] = [{"date": day, "day": DAYS[date.fromisoformat(day).weekday()],
                                    "hours": round(hours, 2)}
                                   for day, hours in sorted(profile["booked_by_day"].items())]
    for group in groups.values():
        group["booked_carers"] = sorted(group["booked_carers"])
        group["booked_hours"] = round(group["booked_hours"], 2)
    return {"week_start": info.week_start.isoformat(), "disclaimer": DISCLAIMER,
            "summary": {"visits": len(bookings), "assigned_carers": len(profiles),
                        "issues": sum(len(p["issues"]) for p in profiles.values()),
                        "affected_carers": sum(bool(p["issues"]) for p in profiles.values()),
                        "working_days_mode": "preferred" if preferred else "fixed",
                        "carer_days_off_pattern": sum(len(p["off_pattern_days"]) for p in profiles.values()),
                        "over_48_hours": sum(p["over_48_hours"] for p in profiles.values()),
                        "over_48_hours_carers": sorted(p["carer_id"] for p in profiles.values()
                                                       if p["over_48_hours"] and p["carer_id"])},
            "carers": sorted(profiles.values(), key=lambda p: p["name"]),
            "branches": [groups[k] for k in sorted(groups)]}
