"""Build the `result` of a run (docs/ENGINE_API.md) from the engine's week plans, and the two
CSV exports. Reasons for changes are worked out from the numbers, never invented.

Nothing here puts home coordinates, client names or health details in the result: carers are
shown by ID and display name (as the settings file has them), clients by reference code.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass
from datetime import timedelta

from dataclasses import replace

from loidis_rota.report import build_report
from loidis_rota.rules import carer_rule_failure, fits_block
from loidis_rota.solver import DayResult

from .build import ANY_TIME_END, Build, RegionBuild
from .coverage import coverage_check, fall_back_to_validated
from .csvutil import to_csv
from .scoring import feasible_current, score_current


def clock(minutes: int | float) -> str:
    m = int(round(minutes)) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


# --------------------------------------------------------------------------- metrics
def contract_metrics(reports: list[dict], moved: int) -> dict:
    """The metrics object of the contract, from one or more region reports (the same code
    scores the engine's plan and the current rota, so the two are comparable)."""
    visits = filled = 0
    care = travel = miles = 0.0
    hits = slots = 0
    carer_off = carer_changed = 0
    pooled: dict[str, list[float]] = {}  # carer id -> [care minutes across regions, home share]
    for rep in reports:
        recent = {c["id"]: set(c["recent_carers"]) for c in rep["clients"]}
        for v in rep["visits"]:
            visits += 1
            if len(v["assigned"]) >= v["carers_needed"]:
                filled += 1
            if v["assigned"] and v.get("start") is not None and v["start"] != v.get("preferred_start", v["start"]):
                carer_off += 1
            if v["assigned"] and "current_assigned" in v and set(v["assigned"]) != set(v["current_assigned"]):
                carer_changed += 1
            for k in v["assigned"]:
                slots += 1
                hits += k in recent.get(v["client_id"], set())
        for c in rep["carers"]:
            care += c["scheduled_minutes"]
            travel += c["travel_minutes"]
            miles += c["miles"]
            row = pooled.setdefault(c["id"], [0.0, 0.0])
            row[0] += c["scheduled_minutes"]
            row[1] = max(row[1], c.get("contracted_minutes", 0))
    # Hours per carer as in the trial: care hours (what the weekly maximum limits, travel not
    # included), each carer once with their hours summed across regions, home carers only
    # (guest entries have no equal-hours share and are left out).
    hours = sorted(m / 60 for m, share in pooled.values() if share > 0)
    r1 = lambda x: round(x, 1)  # noqa: E731
    return {
        "visits": visits,
        "filled": filled,
        "unfilled": visits - filled,
        "fill_rate": round(filled / max(1, visits), 3),
        "care_hours": r1(care / 60),
        "travel_hours": r1(travel / 60),
        "miles": r1(miles),
        "continuity_rate": round(hits / max(1, slots), 3),
        "hours_min": r1(hours[0]) if hours else 0,
        "hours_median": r1(statistics.median(hours)) if hours else 0,
        "hours_max": r1(hours[-1]) if hours else 0,
        "hours_stdev": r1(statistics.pstdev(hours)) if len(hours) > 1 else 0,
        "visits_moved": moved,
        "visits_carer_changed": carer_changed,
        "visits_started_off_booked_time": carer_off,
    }


# --------------------------------------------------------------------------- report
def _humanise(text: str, names: dict[str, str]) -> str:
    """Replace carer and client IDs inside an engine explanation with display names/refs."""
    for key in sorted(names, key=len, reverse=True):
        text = re.sub(rf"(?<![\w-]){re.escape(key)}(?![\w-])", names[key], text)
    return text


def _starts_to_try(p, carers, vv, stops_of) -> list[int]:
    """Start times worth testing for a visit: the ends of other visits (with and without the
    travel on from them), the starts of the next ones less this visit's length, the working
    block edges, and the window edges. Anything else is no better than one of these."""
    client = p.client_by_id[vv.client_id].location
    cand = {vv.earliest, vv.latest}
    for k in carers:
        for b in k.blocks_on(vv.day):
            cand.update((b.start, b.end - vv.duration))
        for st in stops_of(k):
            other = p.client_by_id[p.visit_by_id[st.visit_id].client_id].location
            cand.update((st.end, st.end + p.travel.minutes(other, client, k.travel_mode),
                         st.start - vv.duration,
                         st.start - vv.duration - p.travel.minutes(client, other, k.travel_mode)))
    return sorted(s for s in cand if vv.earliest <= s <= vv.latest)


def _free_at(p, k, vv, s: int, stops, *, travel: bool) -> bool:
    """Can carer k do visit vv starting at s, between their planned stops (sorted by start)?
    With travel False only overlaps count (even zero travel would not help); with travel True the
    journey from the previous visit and on to the next must also fit."""
    if not any(b.start <= s and s + vv.duration <= b.end for b in k.blocks_on(vv.day)):
        return False
    end = s + vv.duration
    prev = nxt = None
    for st in stops:
        if st.start < end and st.end > s:
            return False
        if st.end <= s:
            prev = st
        elif st.start >= end and nxt is None:
            nxt = st
    if travel:
        here = p.client_by_id[vv.client_id].location

        def where(st):
            return p.client_by_id[p.visit_by_id[st.visit_id].client_id].location

        if prev is not None and s < prev.end + p.travel.minutes(where(prev), here, k.travel_mode):
            return False
        if nxt is not None and end + p.travel.minutes(here, where(nxt), k.travel_mode) > nxt.start:
            return False
    return True


def _reach(p, vv, carers, week) -> tuple[bool, bool, int]:
    """(some start works with zero travel, some start works with travel, most carers free at
    one start with zero travel), for `need` carers at once; routes come from the planned week."""
    day = week[vv.day] if week is not None else None
    stops = {k.id: sorted(day.routes.get(k.id, []), key=lambda st: st.start) if day else [] for k in carers}
    need = vv.carers_needed
    zero_ok = travel_ok = False
    most_zero = 0
    for s in _starts_to_try(p, carers, vv, lambda k: stops[k.id]):
        free = [k for k in carers if _free_at(p, k, vv, s, stops[k.id], travel=False)]
        most_zero = max(most_zero, len(free))
        if len(free) >= need:
            zero_ok = True
            if sum(_free_at(p, k, vv, s, stops[k.id], travel=True) for k in free) >= need:
                travel_ok = True
                break
    return zero_ok, travel_ok, most_zero


def unfilled_cause(rb: RegionBuild, visit_id: str, sched: dict[str, int], details: list[str],
                   days_of: dict[str, set[int]] | None = None, *, improve: bool = False,
                   week: list[DayResult] | None = None):
    """Why a visit is unfilled, as ("rules" | "hours" | "weekly_max" | "days" | "busy" | "travel" |
    "travel_or_booked", plain sentence), tested in that order. `details` are the nearest carers
    and what kept them busy (display names); `days_of` is the set of days each carer works in the
    planned week; `week` is the planned week, whose routes show who is busy or cannot reach it.
    "travel_or_booked" is only the fallback, when neither busy nor travel can be shown."""
    p = rb.problem
    vv = replace(p.visit_by_id[visit_id], locked_carers=[])
    need = vv.carers_needed
    elig = [k for k in p.carers if carer_rule_failure(p, k, vv) is None]
    rules = "skills, gender, not allowed or leave"
    if len(elig) < need:
        if need > 1 and elig:
            return "rules", f"This visit needs {need} carers but only {len(elig)} meet the rules for it ({rules})."
        return "rules", f"No carer meets the rules for this visit ({rules})."
    work = [k for k in elig if any(fits_block(vv, b) for b in k.blocks_on(vv.day))]
    if len(work) < need:
        if not work:
            return "hours", "No carer is working then."
        return "hours", f"Only {len(work)} carer(s) working then; this visit needs {need}."
    room = [k for k in work if sched.get(k.id, 0) + p.counted_minutes(vv) <= k.max_minutes_week]
    if len(room) < need:
        return "weekly_max", "The carers who are working then are at their weekly maximum."
    # carers with no visit that day who have already reached their maximum days: a day off for them
    capped = [k for k in room if days_of is not None and vv.day not in days_of.get(k.id, set())
              and len(days_of.get(k.id, set())) >= k.max_days_week]
    open_ = [k for k in room if k not in capped]
    zero_ok, travel_ok, most_zero = _reach(p, vv, open_, week)
    if capped and not travel_ok and _reach(p, vv, room, week)[1]:
        return "days", (f"{len(capped)} carer(s) who could do it are on a day off because they have "
                        "reached their maximum days this week.")
    if not travel_ok:
        if not zero_ok:
            if len(open_) == 1:
                return "busy", "The only carer who could do it is busy with other visits at this time."
            return "busy", f"All {len(open_)} carers who could do it are busy with other visits at this time."
        return "travel", (f"{most_zero} carer(s) are free at this time but cannot reach it in time "
                          "between their other visits (travel).")
    nearest = f" (nearest: {'; '.join(details[:2])})" if details else ""
    if improve:
        return "travel_or_booked", f"The search did not find a route for this visit{nearest}."
    return "travel_or_booked", f"Carers are busy or too far away at this time{nearest}."


def _region_report(
    rb: RegionBuild, week: list[DayResult], cur_week: list[DayResult], *, improve: bool | None = None
) -> tuple[dict, dict, dict]:
    """(contract report, raw engine report, raw current report) for a region."""
    p = rb.problem
    raw = build_report(p, week, settings_note="", improve=improve)
    from .scoring import current_problem

    cur_p = current_problem(rb)
    cur_raw = build_report(cur_p, cur_week, settings_note="")
    names = {**rb.carer_name, **{cid: ref for cid, ref in rb.client_ref.items() if ref}}

    sched = {c["id"]: c["scheduled_minutes"] for c in raw["carers"]}
    days_of: dict[str, set[int]] = {}
    for dr in week:
        for cid, stops in dr.routes.items():
            if stops:
                days_of.setdefault(cid, set()).add(dr.day)
    carers = []
    for c in raw["carers"]:
        issues = list(c.get("issues", [])) + list(rb.carer_notes.get(c["id"], []))
        carers.append(
            {
                "id": c["id"], "name": rb.carer_name.get(c["id"], c["id"]), "area": c["area"],
                "gender": c["gender"], "skills": c["skills"],
                "contracted_minutes": c["contracted_minutes"], "max_minutes": c["max_minutes"],
                "scheduled_minutes": c["scheduled_minutes"], "travel_minutes": c["travel_minutes"],
                "miles": c["miles"],
                "availability": [{**a, "end": 1440} if a["end"] >= ANY_TIME_END else a for a in c["availability"]],
                "issues": issues,
                "expiry_checks": c["expiry_checks"],
                "travel_mode": c["travel_mode"],
            }
        )
    clients = [
        {"id": c["id"], "ref": rb.client_ref.get(c["id"], ""), "display_name": rb.client_display.get(c["id"], ""),
         "area": c["area"], "recent_carers": c["recent_carers"]}
        for c in raw["clients"]
    ]
    visits = []
    for v in raw["visits"]:
        meta = rb.visit_meta[v["id"]]
        cur = rb.current.get(v["id"], [])
        assigned = v["assigned"]
        moved = set(assigned) != set(cur) or (bool(assigned) and v["start"] != v["preferred_start"])
        reason, cause = None, None
        details = [_humanise(d, names) for d in v.get("unfilled_detail", [])]
        if not assigned:
            cause, reason = unfilled_cause(rb, v["id"], sched, details, days_of, improve=bool(improve), week=week)
        visits.append(
            {
                "id": v["id"], "booking_id": None if meta.booking.generated else meta.booking.booking_id, "client_id": v["client_id"],
                "day": v["day"], "preferred_start": v["preferred_start"], "window": v["window"],
                "duration": v["duration"], "carers_needed": v["carers_needed"], "kind": v["kind"],
                "booking_type": meta.booking.booking_type, "call": meta.call, "never_late": meta.never_late,
                "assigned": assigned, "start": v["start"],
                "current_assigned": cur, "moved": moved, "locked": meta.locked,
                "lock_reason": meta.lock_reason,
                "unfilled_reason": reason,
                "unfilled_cause": cause,
                "unfilled_detail": details,
                "override_suggestions": v.get("override_suggestions", []),
                "change_class": v.get("change_class"),
                "new_time_needed": v.get("new_time_needed"),
                "route_time_required": bool(v.get("route_time_required")),
                "required_time_reasons": v.get("required_time_reasons", []),
                "late_minutes": int(v.get("late_minutes") or 0),
            }
        )
    report = {
        "week_start": raw["week_start"],
        "days": raw["days"],
        "metrics": {},  # filled by the caller
        "carers": carers,
        "clients": clients,
        "visits": visits,
        "routes": raw["routes"],
        "handoff_issues": raw.get("handoff_issues", []),
        "current_routes": cur_raw["routes"],
    }
    cur_report = {
        "carers": [
            {"id": c["id"], "scheduled_minutes": c["scheduled_minutes"], "travel_minutes": c["travel_minutes"],
             "miles": c["miles"], "availability": c["availability"],
             "contracted_minutes": c["contracted_minutes"]}
            for c in cur_raw["carers"]
        ],
        "clients": [{"id": c["id"], "recent_carers": c["recent_carers"]} for c in cur_raw["clients"]],
        "visits": [{"client_id": v["client_id"], "assigned": v["assigned"], "carers_needed": v["carers_needed"]}
                   for v in cur_raw["visits"]],
    }
    return report, raw, cur_report


# --------------------------------------------------------------------------- changes
def _carer_day_travel(week: list[DayResult], cid: str, day: int) -> int:
    res = week[day]
    return sum(st.travel_before for st in res.routes.get(cid, [])) + res.travel_home.get(cid, (0, 0.0))[0]


def _change_class(v: dict, tolerance: int) -> str:
    """The engine's own classification (docs/ROTA_ENGINE.md, "Change classes"); a minimal
    one only if the engine's report does not have it."""
    if v.get("change_class"):
        return v["change_class"]
    if not v["assigned"]:
        return "unchanged"
    if set(v["assigned"]) != set(v["current_assigned"]):
        return "carer"
    if v["start"] is not None and abs(v["start"] - v["preferred_start"]) > tolerance:
        return "time_note"
    return "unchanged"


def _not_allowed(
    rb: RegionBuild, visit_id: str, carer_id: str, week_minutes: dict[str, int],
    plan_minutes: dict[str, int] | None = None,
) -> tuple[str, bool] | None:
    """Why the current carer is moved off this visit, as (plain reason, forced by the rules), or
    None. Forced means the rules do not allow them on it. Over the weekly maximum is forced only
    if the carer would still be over it with this visit kept (their minutes in the plan plus this
    visit); otherwise it is only a reason."""
    p = rb.problem
    carer = p.carer_by_id.get(carer_id)
    if carer is None:
        return None
    visit = replace(p.visit_by_id[visit_id], locked_carers=[])
    why = carer_rule_failure(p, carer, visit)
    if why:
        if "do-not-send" in why:
            text = "current carer not allowed: do-not-send"
        elif why.startswith("barred"):
            text = "current carer not allowed: safeguarding bar"
        elif why.startswith("client needs"):
            text = "current carer not allowed: gender preference"
        elif why.startswith("missing skill"):
            text = f"current carer not allowed: {why}"
        elif why in ("on annual leave", "off sick", "absent"):
            text = "current carer not allowed: on leave" if why != "off sick" else "current carer not allowed: off sick"
        elif why.startswith("DBS"):
            text = "current carer not allowed: DBS expired"
        elif why.startswith("mandatory training"):
            text = "current carer not allowed: training expired"
        else:
            text = f"current carer not allowed: {why}"
        return text, True
    if not carer.availability:
        return "current carer not allowed: no working hours", True
    if not any(fits_block(visit, blk) for blk in carer.blocks_on(visit.day)):
        return "current carer not allowed: outside working hours", True
    if week_minutes.get(carer_id, 0) > carer.max_minutes_week:
        stays_over = plan_minutes is not None and plan_minutes.get(carer_id, 0) + visit.duration > carer.max_minutes_week
        if stays_over:
            return "current carer not allowed: over weekly maximum", True
        return "current carer over weekly maximum", False
    return None


def build_changes(
    build: Build, reports: dict[str, dict], weeks: dict[str, list[DayResult]],
    cur_weeks: dict[str, list[DayResult]], cur_reports: dict[str, dict],
) -> tuple[list[dict], list[dict]]:
    rbs = {rb.name: rb for rb in build.regions}
    rows: list[dict] = []
    notes: list[dict] = []
    for region, rep in reports.items():
        rb = rbs[region]
        tolerance = int(getattr(rb.problem.settings, "arrival_tolerance_minutes", 0) or 0)
        names = rb.carer_name
        refs = {c["id"]: c["ref"] for c in rep["clients"]}
        cur_minutes = {c["id"]: c["scheduled_minutes"] for c in cur_reports[region]["carers"]}
        plan_minutes = {c["id"]: c["scheduled_minutes"] for c in rep["carers"]}
        recent = {c["id"]: set(c["recent_carers"]) for c in rep["clients"]}
        cands = []
        for v in rep["visits"]:
            cls = _change_class(v, tolerance)
            if cls in ("carer", "time_with_change"):
                cands.append((v, cls))
        # carer-days touched by each change, so a day's travel saving is shared, not repeated
        touch: dict[tuple[str, int], int] = {}
        for v, _ in cands:
            for k in set(v["current_assigned"]) | set(v["assigned"]):
                touch[(k, v["day"])] = touch.get((k, v["day"]), 0) + 1
        for v, cls in cands:
            d = v["day"]
            saved = 0.0
            for k in set(v["current_assigned"]) | set(v["assigned"]):
                delta = _carer_day_travel(cur_weeks[region], k, d) - _carer_day_travel(weeks[region], k, d)
                saved += delta / touch[(k, d)]
            cur, new = v["current_assigned"], v["assigned"]
            carers_differ = set(cur) != set(new)
            needed = bool(v.get("new_time_needed")) if cls == "carer" else True
            if cls == "carer" and v.get("new_time_needed") is None and v["start"] is not None:
                needed = abs(v["start"] - v["preferred_start"]) > tolerance
            reasons: list[str] = []
            forced = False
            if carers_differ:
                for k in cur:
                    if k in new:
                        continue
                    res = _not_allowed(rb, v["id"], k, cur_minutes, plan_minutes)
                    if res and res[0] not in reasons:
                        reasons.append(res[0])
                        forced = forced or res[1]
                if not cur:
                    reasons.append("fills an unallocated booking")
                if round(saved) >= 1:
                    reasons.append(f"saves {round(saved)} min travel")
                gained = [k for k in new if k not in cur]
                if gained and any(k in recent.get(v["client_id"], set()) for k in gained) and not all(
                    k in recent.get(v["client_id"], set()) for k in cur if k not in new
                ):
                    reasons.append("familiar carer")
                if cur and len(cur) == len(new) == 1 and cur_minutes.get(cur[0], 0) - cur_minutes.get(new[0], 0) >= 240:
                    reasons.append("fairer hours")
                if not reasons:
                    reasons.append("better overall (travel and hours)")
            elif not v.get("route_time_required"):
                reasons.append("start moves to fit the other changes to this carer's day")
            if v.get("route_time_required"):
                primary = 1 if forced or not cur else 0
                reasons.insert(primary, "start must move to allow " + "; ".join(
                    v.get("required_time_reasons") or ["the full visit duration and travel between visits"]))
            meta = rb.visit_meta[v["id"]]
            rows.append(
                {
                    "booking_id": v["booking_id"], "client_ref": refs.get(v["client_id"], ""),
                    "date": meta.booking.day.isoformat(), "booked_start": clock(v["preferred_start"]),
                    "new_start": clock(v["start"]) if needed else None,
                    "from_carers": [names.get(k, k) for k in cur],
                    "to_carers": [names.get(k, k) for k in new],
                    "kind": "time_with_change" if needed else "carer",
                    "new_time_needed": needed,
                    "forced_by_rules": forced,
                    "reason": ", ".join(reasons[:3]),
                    "_sort": (meta.booking.day.isoformat(), v["preferred_start"], v["booking_id"]),
                }
            )
        for v in rep["visits"]:
            cls = _change_class(v, tolerance)
            late = int(v.get("late_minutes") or 0)
            if late:
                # a planned late arrival (also when the carer changes): listed, never a retime
                cls = "late_arrival"
            if cls not in ("time_note", "time_within_tolerance", "late_arrival") or v["start"] is None:
                continue
            meta = rb.visit_meta[v["id"]]
            shift = v["start"] - v["preferred_start"]
            how = f"{abs(shift)} min {'later' if shift > 0 else 'earlier'}"
            if cls == "late_arrival":
                reason = (f"Arrives {late} min late (back-to-back from the previous visit). "
                          "The booked time stays; no edit needed.")
            elif cls == "time_note":
                reason = f"Same carer; {how} to fit the travel time. Check the gap."
            else:
                reason = f"Same carer; {how}, within the {tolerance} min arrival tolerance. No change needed."

            notes.append(
                {
                    "booking_id": v["booking_id"], "client_ref": refs.get(v["client_id"], ""),
                    "date": meta.booking.day.isoformat(),
                    "carer": " + ".join(names.get(k, k) for k in v["assigned"]),
                    "booked_start": clock(v["preferred_start"]), "new_start": clock(v["start"]),
                    "kind": cls, "reason": reason, "late_minutes": late,
                    "_sort": (meta.booking.day.isoformat(), v["preferred_start"], v["booking_id"]),
                }
            )
    for lst in (rows, notes):
        lst.sort(key=lambda r: r["_sort"])
        for r in lst:
            del r["_sort"]
    return rows, notes


def change_summary(changes: list[dict], notes: list[dict]) -> dict:
    forced = sum(1 for c in changes if c["forced_by_rules"])
    fills = sum(1 for c in changes if not c["forced_by_rules"] and not c["from_carers"])
    return {
        "total": len(changes),
        "forced_by_rules": forced,
        "fills_unallocated": fills,
        "for_travel_continuity_hours": len(changes) - forced - fills,
        "new_time_needed": sum(1 for c in changes if c["new_time_needed"]),
        "time_notes": sum(1 for n in notes if n["kind"] == "time_note"),
        "time_within_tolerance": sum(1 for n in notes if n["kind"] == "time_within_tolerance"),
        "late_arrivals": sum(1 for n in notes if n["kind"] == "late_arrival"),
    }


def late_arrival_summary(build: Build, reports: dict[str, dict]) -> dict:
    """The planned late arrivals (a visit starting 1 to late_arrival_minutes after its booked start,
    back-to-back travel): how many, the longest, and per carer-day. Counts, names and dates only."""
    rbs = {rb.name: rb for rb in build.regions}
    per_day: dict[tuple[str, int, str], list[int]] = {}
    total = longest = 0
    for region, rep in reports.items():
        names = rbs[region].carer_name
        for v in rep["visits"]:
            late = int(v.get("late_minutes") or 0)
            if not late:
                continue
            total += 1
            longest = max(longest, late)
            for cid in v["assigned"]:
                per_day.setdefault((names.get(cid, cid), v["day"], rep["week_start"]), []).append(late)
    from datetime import date

    carer_days = [
        {"carer": who, "date": (date.fromisoformat(week) + timedelta(days=day)).isoformat(),
         "late_arrivals": len(mins), "total_minutes": sum(mins), "max_minutes": max(mins)}
        for (who, day, week), mins in per_day.items()
    ]
    carer_days.sort(key=lambda c: (c["date"], c["carer"].lower()))
    return {
        "allowed_minutes": int(getattr(build.regions[0].problem.settings, "late_arrival_minutes", 0) or 0),
        "total": total,
        "max_minutes": longest,
        "carer_days": len(carer_days),
        "max_per_carer_day": max((c["late_arrivals"] for c in carer_days), default=0),
        "max_minutes_per_carer_day": max((c["total_minutes"] for c in carer_days), default=0),
        "by_carer_day": carer_days,
    }


# --------------------------------------------------------------------------- the result
def off_grid_notice(build: Build, weeks: dict[str, list[DayResult]]) -> dict | None:
    """One notice counting the visits the engine gave a time off the time steps so they could be
    covered (no names)."""
    n = sum(len(day.off_grid) for wk in weeks.values() for day in wk)
    if not n:
        return None
    step = int(getattr(build.regions[0].problem.settings, "time_step_minutes", 1) or 1)
    return {
        "code": "off_grid_times",
        "message": (
            f"{n} visit{' uses' if n == 1 else 's use'} a time off the {step}-minute "
            f"steps so {'it' if n == 1 else 'they'} could be covered."),
    }


def never_late_notice(build: Build, weeks: dict[str, list[DayResult]]) -> dict | None:
    """One notice counting the morning, tea and bed visits planned never-late, by call, and how many
    of them ended unfilled (counts only)."""
    counts = {"morning": 0, "tea": 0, "bed": 0}
    unfilled = 0
    for rb in build.regions:
        left = {vid for day in weeks[rb.name] for vid in day.unfilled}
        for vid, meta in rb.visit_meta.items():
            if meta.never_late and meta.call in counts:
                counts[meta.call] += 1
                unfilled += vid in left
    total = sum(counts.values())
    if not total:
        return None
    parts = ", ".join(f"{n} {name}" for name, n in counts.items() if n)
    text = (f"Morning, tea and bed visits are never late: {total} visit{'' if total == 1 else 's'} "
            f"({parts}) may start earlier than booked but not later.")
    if unfilled:
        text += f" {unfilled} of them could not be covered."
    return {"code": "never_late_calls", "message": text}


OVER_48_MINUTES = 48 * 60


def working_days_summary(build: Build, weeks: dict[str, list[DayResult]]) -> dict:
    """Carer-days planned outside the carer's saved working days (preferred mode) and carers
    planned over 48 care hours in the week. Carer ids, days and counts only. Hours are summed
    across regions (a carer can work in two); a carer-day counts once even across regions."""
    off_days: dict[str, set[int]] = {}
    minutes: dict[str, int] = {}
    for rb in build.regions:
        p = rb.problem
        for dr in weeks[rb.name]:
            for cid, stops in dr.routes.items():
                if not stops:
                    continue
                minutes[cid] = minutes.get(cid, 0) + sum(p.counted_minutes(p.visit_by_id[st.visit_id]) for st in stops)
                blocks = p.carer_by_id[cid].blocks_on(dr.day)
                if blocks and all(b.off_pattern for b in blocks):
                    off_days.setdefault(cid, set()).add(dr.day)
    return {
        "mode": getattr(build, "working_days_mode", "preferred"),
        "off_pattern_carer_days": sum(len(d) for d in off_days.values()),
        "off_pattern_carers": [{"carer_id": cid, "days": sorted(d)} for cid, d in sorted(off_days.items())],
        "carers_over_48_hours": [
            {"carer_id": cid, "hours": round(m / 60, 1)} for cid, m in sorted(minutes.items()) if m > OVER_48_MINUTES],
    }


def build_result(
    build: Build, weeks: dict[str, list[DayResult]], change_cost_pence: int,
    *, validated_weeks: dict[str, list[DayResult]] | None = None, excluded_bookings=(),
) -> dict:
    improve = build.mode == "improve"
    fallback_warnings: list[dict] = []
    fell_back: set[str] = set()
    if validated_weeks:
        planned = weeks
        weeks, fallback_warnings = fall_back_to_validated(build, weeks, validated_weeks)
        fell_back = {name for name in weeks if weeks[name] is not planned[name]}
    reports: dict[str, dict] = {}
    raws: dict[str, dict] = {}
    cur_reports: dict[str, dict] = {}
    cur_weeks: dict[str, list[DayResult]] = {}
    for rb in build.regions:
        _, cw = score_current(rb)
        cur_weeks[rb.name] = cw
        rep, raw, cur_rep = _region_report(rb, weeks[rb.name], cw, improve=improve)
        reports[rb.name] = rep
        raws[rb.name] = raw
        cur_reports[rb.name] = cur_rep

    total_moved = 0
    for name, rep in reports.items():
        moved = sum(1 for v in rep["visits"] if v["moved"])
        total_moved += moved
        m = contract_metrics([rep], moved)
        rep["metrics"] = {**{k: v for k, v in raws[name]["metrics"].items() if k not in m}, **m}
    comparison = {
        "engine": contract_metrics(list(reports.values()), total_moved),
        "current": contract_metrics(list(cur_reports.values()), 0),
    }

    changes: list[dict] = []
    time_notes: list[dict] = []
    if improve:
        changes, time_notes = build_changes(build, reports, weeks, cur_weeks, cur_reports)
    coverage = (
        coverage_check(build, weeks, validated_weeks, cur_weeks, excluded_bookings, fell_back)
        if validated_weeks is not None else None
    )

    causes = {"rules": 0, "hours": 0, "weekly_max": 0, "days": 0, "busy": 0, "travel": 0, "travel_or_booked": 0}
    lost = 0
    cur_full = cur_ok = 0
    for rb in build.regions:
        for v in reports[rb.name]["visits"]:
            if v["unfilled_cause"]:
                causes[v["unfilled_cause"]] += 1
                lost += len(rb.current.get(v["id"], [])) >= v["carers_needed"]
        if coverage is None:
            cp, cw = score_current(rb)
            f, k = feasible_current(rb, cp, cw)
            cur_full += f
            cur_ok += k
    if coverage is not None:
        cur_full = coverage["originally_covered"]
        cur_ok = coverage["protected_covered"]
        lost = sum(not item["covered_in_improve"] for item in coverage["bookings"])
    fill_check = {
        "unfilled": sum(causes.values()),
        "because_rules": causes["rules"],
        "because_hours": causes["hours"],
        "because_weekly_max": causes["weekly_max"],
        "because_days": causes["days"],
        "because_busy": causes["busy"],
        "because_travel": causes["travel"],
        "because_travel_or_booked": causes["travel_or_booked"],
        "unfilled_but_filled_in_current_rota": lost,
        "current_rota_fully_staffed": cur_full,
        "current_rota_feasible": cur_ok,
    }
    warnings = list(build.warnings) + fallback_warnings
    if fill_check["unfilled"] > 0:
        route_reason = (
            "because the search did not find a route" if coverage is not None
            else "for another reason (busy or too far away, not shown more precisely)"
        )
        warnings.append({
            "code": "unallocated",
            "message": (
                f"{fill_check['unfilled']} booking(s) could not be allocated: "
                f"{causes['rules']} because no carer is allowed (rules or leave), "
                f"{causes['hours']} because too few carers work at that time, "
                f"{causes['weekly_max']} because of weekly maximums, "
                f"{causes['days']} because the carers had reached their maximum days, "
                f"{causes['busy']} because every carer who could do them is busy with other visits, "
                f"{causes['travel']} because carers are free but cannot reach them in time (travel), "
                f"{causes['travel_or_booked']} {route_reason}. "
                "See Unallocated bookings."),
        })
    if coverage is not None and coverage["needs_review"]:
        warnings.append({
            "code": "starting_coverage_review",
            "message": (
                f"{coverage['needs_review']} fully staffed booking(s) need review against the "
                "starting rota. See Starting rota coverage for the booking list and reasons."
            ),
        })
    elif cur_full > cur_ok:
        warnings.append({
            "code": "current_rota_not_feasible",
            "message": (
                f"{cur_full - cur_ok} of the {cur_full} bookings the current rota fills break the rules "
                "(skills, gender, do-not-send, leave, expired DBS or training, working hours) or cannot "
                "be reached in time (a carer double-booked, or too far from their previous visit). They "
                f"cannot be planned as they are, so only {cur_ok} of the current rota's fills are comparable "
                f"(fill_check). {lost} bookings are filled in the current rota but not in this plan."),
        })
    working_days = working_days_summary(build, weeks)
    if working_days["off_pattern_carer_days"]:
        warnings.append({
            "code": "off_pattern_days",
            "message": (
                f"{working_days['off_pattern_carer_days']} carer-day(s) across {len(working_days['off_pattern_carers'])} "
                "carer(s) are planned outside the carers' saved working days (saved days are a preference). "
                "Check the days with the carers before publishing."),
        })
    if working_days["carers_over_48_hours"]:
        n_over = len(working_days["carers_over_48_hours"])
        warnings.append({
            "code": "over_48_hours",
            "message": (
                f"{n_over} carer(s) are planned for more than 48 care hours in the week. This needs an opt-out "
                "check (Working Time Regulations) before publishing; the weekly maximum in Settings still applies."),
        })
    notices = list(build.notices)
    notice = off_grid_notice(build, weeks)
    if notice:
        notices.append(notice)
    notice = never_late_notice(build, weeks)
    if notice:
        notices.append(notice)
    result = {
        "mode": build.mode,
        "change_cost_pence": change_cost_pence if improve else None,
        "teams": reports,
        "comparison": comparison,
        "changes": changes,
        "change_summary": change_summary(changes, time_notes) if improve else None,
        "fill_check": fill_check,
        "time_notes": time_notes,
        "late_arrivals": late_arrival_summary(build, reports),
        "arrival_tolerance_minutes": int(getattr(build.regions[0].problem.settings, "arrival_tolerance_minutes", 0) or 0),
        "warnings": warnings,
        "working_days": working_days,
        "notices": notices,
        "draft": build.draft,
        "draft_check": None,
    }
    if coverage is not None:
        result["coverage_check"] = coverage
    return result


# --------------------------------------------------------------------------- exports
# One line per instruction for the coordinator, who copies them into CareLineLive by hand.
# UTF-8 with BOM (the app adds it), dates dd/mm/yyyy, times HH:MM, plain-English headers.
@dataclass(frozen=True)
class ExportFilter:
    """Which rows the exports keep. None means "no limit on this"; changes_only keeps only the
    visits whose carer or time changes (improve mode)."""

    teams: frozenset[str] | None = None
    clients: frozenset[str] | None = None
    carers: frozenset[str] | None = None
    days: frozenset[int] | None = None  # 0 = Monday
    changes_only: bool = False

    @property
    def active(self) -> bool:
        return any(x is not None for x in (self.teams, self.clients, self.carers, self.days)) or self.changes_only


def _csv_set(raw: str | None) -> set[str]:
    return {p.strip() for p in (raw or "").split(",") if p.strip()}


def parse_export_filter(result: dict, teams: str | None = None, clients: str | None = None,
                        carers: str | None = None, days: str | None = None,
                        changes_only: str | None = None) -> ExportFilter:
    """Build the filter from comma-separated query values (ids and day keys, never names).
    Values that match nothing in the result are ignored; if none match, that filter is off."""
    reps = result["teams"]
    day_index = {d.lower(): i for i, d in enumerate(_DAY)}
    known_teams = set(reps)
    known_clients = {c["id"] for r in reps.values() for c in r["clients"]}
    known_carers = {c["id"] for r in reps.values() for c in r["carers"]}
    day_set = frozenset(day_index[d] for d in (x.lower() for x in _csv_set(days)) if d in day_index)

    def known(raw, universe):
        got = frozenset(_csv_set(raw) & universe)
        return got or None

    return ExportFilter(known(teams, known_teams), known(clients, known_clients), known(carers, known_carers),
                        day_set or None,
                        result.get("mode") == "improve" and (changes_only or "").strip().lower() in ("1", "true", "yes"))


def _visit_changes(v: dict) -> bool:
    return set(v["assigned"]) != set(v["current_assigned"]) or (v["start"] is not None and v["start"] != v["preferred_start"])


def filter_result(result: dict, f: ExportFilter) -> dict:
    """A copy of the result holding only the visits the filter keeps (and the changes and time
    notes for them), so every export function works unchanged. No filter: the result itself."""
    if not f.active:
        return result
    teams, kept = {}, set()
    for name, rep in result["teams"].items():
        if f.teams is not None and name not in f.teams:
            continue
        visits = []
        for v in rep["visits"]:
            if f.clients is not None and v["client_id"] not in f.clients:
                continue
            if f.days is not None and v["day"] not in f.days:
                continue
            if f.carers is not None and not (f.carers & set(v["assigned"] or v["current_assigned"])):
                continue
            if f.changes_only and not _visit_changes(v):
                continue
            visits.append(v)
            if v["booking_id"]:
                kept.add(v["booking_id"])
        teams[name] = {**rep, "visits": visits}
    return {**result, "teams": teams,
            "changes": [c for c in result["changes"] if c["booking_id"] in kept],
            "time_notes": [n for n in result["time_notes"] if n["booking_id"] in kept]}


CHANGES_COLUMNS = ["Day", "Date", "Give to", "Booked time", "New start", "Client", "Booking type",
                   "Booking ID", "Action", "Currently with", "Required", "Why", "Done"]
NOTES_COLUMNS = ["Day", "Date", "Booked time", "New start", "Client", "Booking type", "Booking ID",
                 "Currently with", "Why", "Shift (min)", "Note", "Done"]
ALLOCATION_COLUMNS = ["Day", "Date", "Carer", "Start", "End", "New start", "Client", "Booking type",
                      "Booking ID", "Double-up with", "Compared with current", "Done"]
NOT_GENERATED = "not generated yet"  # Booking ID cell of a draft made from client schedules
_DAY = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _uk(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"{d}/{m}/{y}"


def _day(iso: str) -> str:
    from datetime import date

    return _DAY[date.fromisoformat(iso).weekday()]


def _index(result: dict) -> dict[str, dict]:
    """booking id -> {visit, client display name, week_start}."""
    out = {}
    for rep in result["teams"].values():
        names = {c["id"]: c["display_name"] for c in rep["clients"]}
        for v in rep["visits"]:
            out[v["booking_id"]] = {"v": v, "client": names.get(v["client_id"], ""), "week": rep["week_start"]}
    return out


def _booked(v: dict) -> str:
    return f"{clock(v['preferred_start'])}–{clock(v['preferred_start'] + v['duration'])}"


def changes_csv(result: dict) -> str:
    idx = _index(result)
    rows = []
    for c in result["changes"]:
        it = idx[c["booking_id"]]
        v = it["v"]
        if not c["from_carers"]:
            action = "Allocate"
        elif set(c["from_carers"]) == set(c["to_carers"]):
            action = "Change time"
        else:
            action = "Reassign + change time" if c["new_time_needed"] else "Reassign"
        give = "; ".join(c["to_carers"])
        rows.append((c["date"], give.lower(), v["preferred_start"], [
            _day(c["date"]), _uk(c["date"]), give, _booked(v), c["new_start"] or "", it["client"],
            v["booking_type"], c["booking_id"], action, "; ".join(c["from_carers"]) or "Unallocated",
            "Yes" if c["forced_by_rules"] else "", c["reason"], ""]))
    rows.sort(key=lambda r: r[:3])
    return to_csv([CHANGES_COLUMNS] + [r[3] for r in rows])


def notes_csv(result: dict) -> str:
    idx = _index(result)
    tol = result.get("arrival_tolerance_minutes", 0)
    rows = []
    for n in result["time_notes"]:
        it = idx[n["booking_id"]]
        v = it["v"]
        shift = abs(_mins(n["new_start"]) - _mins(n["booked_start"]))
        if n["kind"] == "late_arrival":
            note = f"arrives {n['late_minutes']} min late – no edit needed"
        elif n["kind"] == "time_within_tolerance":
            note = f"within {tol} min – no edit needed"
        else:
            note = "Short gap – check travel"
        rows.append((n["date"], n["carer"].lower(), v["preferred_start"], [
            _day(n["date"]), _uk(n["date"]), _booked(v), n["new_start"], it["client"], v["booking_type"],
            n["booking_id"], n["carer"], n["reason"], shift, note, ""]))
    rows.sort(key=lambda r: r[:3])
    return to_csv([NOTES_COLUMNS] + [r[3] for r in rows])


def _mins(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def allocation_csv(result: dict) -> str:
    from datetime import date

    rows = []
    for rep in result["teams"].values():
        names = {c["id"]: c["name"] for c in rep["carers"]}
        clients = {c["id"]: c["display_name"] for c in rep["clients"]}
        monday = date.fromisoformat(rep["week_start"])
        for v in rep["visits"]:
            iso = (monday + timedelta(days=v["day"])).isoformat()
            booked, planned = v["preferred_start"], v["start"]
            cur = [names.get(k, k) for k in v["current_assigned"]]
            base = [_day(iso), _uk(iso)]
            tail = [clients.get(v["client_id"], ""), v["booking_type"], v["booking_id"] or NOT_GENERATED]
            need = v["carers_needed"]
            assigned = [names.get(k, k) for k in v["assigned"]]
            missing = max(0, need - len(assigned))
            short = f"Needs {need} carers, {len(assigned)} found"
            if not v["assigned"]:
                reason = v["unfilled_reason"] or "No carer found"
                if need >= 2:
                    reason = short + ". " + reason
                for _ in range(max(1, missing)):
                    rows.append((iso, 0, "", booked, base + ["Unallocated", clock(booked),
                                                             clock(booked + v["duration"]), ""]
                                 + tail + ["", reason, ""]))
                continue
            if not v["current_assigned"]:
                compared = "Was unallocated"
            elif set(v["assigned"]) == set(v["current_assigned"]):
                compared = "No change"
            else:
                compared = "Changed from " + "; ".join(cur)
            new_start = clock(planned) if planned != booked else ""
            if v.get("late_minutes"):
                compared += f"; arrives {v['late_minutes']} min late"
            if missing and need >= 2:
                compared_found = compared + "; " + short[0].lower() + short[1:]
            else:
                compared_found = compared
            for k in assigned:
                other = "; ".join(x for x in assigned if x != k)
                rows.append((iso, 1, k.lower(), booked, base + [k, clock(booked), clock(booked + v["duration"]),
                                                                new_start] + tail + [other, compared_found, ""]))
            if missing and need >= 2:
                for _ in range(missing):
                    rows.append((iso, 0, "", booked, base + ["Unallocated", clock(booked),
                                                             clock(booked + v["duration"]), ""]
                                 + tail + ["; ".join(assigned), short + ". " + (v["unfilled_reason"] or "No carer found"),
                                           ""]))
    rows.sort(key=lambda r: r[:4])
    return to_csv([ALLOCATION_COLUMNS] + [r[4] for r in rows])


ENTRY_COLUMNS = ["Client", "Day", "Date", "Start", "New start", "Duration (min)", "Booking type", "Booking ID",
                 "Currently with", "Suggested carer(s)", "Change", "Done"]


def entry_csv(result: dict, view: str) -> str:
    """The sheet the coordinator types the suggested rota in from. `view` is "client" (sorted by
    client, date, start) or "carer" (sorted by carer, date, start: one row per carer per visit,
    with a leading Carer column, so a carer's day is one block). Unfilled visits sort first in the
    carer view, under "Unallocated"."""
    from datetime import date

    rows = []
    for rep in result["teams"].values():
        names = {c["id"]: c["name"] for c in rep["carers"]}
        clients = {c["id"]: c["display_name"] for c in rep["clients"]}
        monday = date.fromisoformat(rep["week_start"])
        for v in rep["visits"]:
            iso = (monday + timedelta(days=v["day"])).isoformat()
            booked = v["preferred_start"]
            assigned = [names.get(k, k) for k in v["assigned"]]
            cur = [names.get(k, k) for k in v["current_assigned"]]
            client = clients.get(v["client_id"], "")
            changed = bool(v["assigned"]) and set(v["assigned"]) != set(v["current_assigned"])
            late = int(v.get("late_minutes") or 0)
            # a late arrival is not typed in: the booked time stays
            new_start = clock(v["start"]) if v["assigned"] and v["start"] != booked and not late else ""
            change = ("Change" if changed else "") + ("; " if changed and late else "") + (
                f"Arrives {late} min late" if late else "")
            need = v["carers_needed"]
            missing = max(0, need - len(assigned))
            if need >= 2 and missing:
                short = f"Needs {need} carers, {len(assigned)} found"
                change = change + "; " + short if change else short
            cells = [client, _day(iso), _uk(iso), clock(booked), new_start, v["duration"], v["booking_type"],
                     v["booking_id"] or NOT_GENERATED, "; ".join(cur) or "Unallocated",
                     "; ".join(assigned + ["No carer found"] * missing) or "No carer found", change, ""]
            if view == "client":
                rows.append((client.lower(), iso, booked, v["booking_id"] or "", cells))
            else:
                for k in assigned:
                    rows.append((1, k.lower(), iso, booked, v["booking_id"] or "", [k] + cells))
                for _ in range(missing if assigned or missing else 1):
                    rows.append((0, "", iso, booked, v["booking_id"] or "", ["Unallocated"] + cells))
    rows.sort(key=lambda r: r[:-1])
    if view == "client":
        return to_csv([ENTRY_COLUMNS] + [r[-1] for r in rows])
    return to_csv([["Carer"] + ENTRY_COLUMNS] + [r[-1] for r in rows])
