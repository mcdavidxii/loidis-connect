"""Turn a solved week into the JSON the viewer reads, with plain-language explanations."""

from __future__ import annotations

from datetime import date, datetime, timezone

from .models import DAYS, Problem, Visit, hhmm
from .rules import DO_NOT_SEND, carer_rule_failure, fits_block
from .solver import DayResult


def _unfilled_detail(problem: Problem, day: DayResult, visit: Visit, limit: int = 3) -> list[str]:
    """Nearest carers who pass every rule and are working, and what stopped each one."""
    client = problem.client_by_id[visit.client_id]
    out = []
    candidates = []
    for carer in problem.carers:
        if carer_rule_failure(problem, carer, visit):
            continue
        if not any(fits_block(visit, b) for b in carer.blocks_on(visit.day)):
            continue
        candidates.append((problem.travel.minutes(carer.home, client.location, carer.travel_mode), carer))
    candidates.sort(key=lambda x: x[0])
    for _, carer in candidates[:limit]:
        busy = [
            st
            for st in day.routes.get(carer.id, [])
            if st.start < visit.latest + visit.duration and st.end > visit.earliest
        ]
        if busy:
            st = busy[0]
            other = next(v for v in problem.visits if v.id == st.visit_id)
            out.append(
                f"{carer.id} busy {hhmm(st.start)}–{hhmm(st.end)} with {other.client_id}"
            )
        else:
            out.append(f"{carer.id} has no overlapping visit in this time window (travel to or from their other visits may rule them out)")
    return out


def _override_suggestions(problem: Problem, day: DayResult, visit: Visit) -> list[str]:
    """Carers blocked only by the client's do-not-send list who are working and free.

    These are suggestions for the coordinator; the planner never books them. Carers on
    a safeguarding bar are never suggested.
    """
    out = []
    for carer in problem.carers:
        if carer_rule_failure(problem, carer, visit) != DO_NOT_SEND:
            continue
        if carer_rule_failure(problem, carer, visit, ignore_do_not_send=True):
            continue
        if not any(fits_block(visit, b) for b in carer.blocks_on(visit.day)):
            continue
        busy = any(
            st.start < visit.latest + visit.duration and st.end > visit.earliest
            for st in day.routes.get(carer.id, [])
        )
        if not busy:
            out.append(carer.id)
    return out


def build_report(problem: Problem, week: list[DayResult], settings_note: str = "", *, improve: bool | None = None) -> dict:
    s = problem.settings
    visit_by_id = {v.id: v for v in problem.visits}
    improve = any(v.current_carers for v in problem.visits) if improve is None else improve

    # --- per visit ---------------------------------------------------------------------
    visits_out = []
    for v in problem.visits:
        day = week[v.day]
        item = {
            "id": v.id,
            "client_id": v.client_id,
            "day": v.day,
            "preferred_start": v.start,
            "window": v.window,
            "duration": v.duration,
            "carers_needed": v.carers_needed,
            "skills": v.required_skills,
            "kind": v.kind,
            "assigned": day.assigned.get(v.id, []),
            "start": day.starts.get(v.id),
        }
        assigned = item["assigned"]
        item["time_changed"] = bool(assigned) and day.starts.get(v.id) != v.start
        # a small late start (1..late_arrival_minutes after the booked start) is a late arrival, not
        # a retime: the booked time stays, the carer arrives late. Never for time-critical or never-late visits.
        late = (day.starts.get(v.id) or v.start) - v.start
        item["_late"] = bool(assigned) and v.window > 0 and v.may_be_late and 1 <= late <= s.late_arrival_minutes
        if v.current_carers:
            item["current_carers"] = list(v.current_carers)
            item["carer_changed"] = bool(assigned) and set(assigned) != set(v.current_carers)
        elif assigned:
            item["carer_changed"] = False
            item["change_reason"] = "fills_unallocated"
        if item.get("carer_changed") and v.current_carers:
            item["change_reason"] = "replaces_current"
        if v.id in day.unfilled:
            item["unfilled_reason"] = day.unfilled[v.id]
            item["unfilled_detail"] = _unfilled_detail(problem, day, v)
            item["override_suggestions"] = _override_suggestions(problem, day, v)
        visits_out.append(item)

    # improve mode: classify filled visits. A carer-day is touched when that carer gains or
    # loses a visit compared with current_carers (unallocated visits count as gains).
    if improve:
        tol = s.arrival_tolerance_minutes
        touched = set()
        for item, v in zip(visits_out, problem.visits):
            for cid in set(v.current_carers) ^ set(item["assigned"]):
                touched.add((cid, v.day))
        for item, v in zip(visits_out, problem.visits):
            if not item["assigned"]:
                continue
            if (item.get("carer_changed") and v.current_carers) or not v.current_carers:
                # replaces a current carer, or fills a visit the coordinator left unallocated
                item["change_class"] = "carer"
                item["new_time_needed"] = abs(item["start"] - v.start) > tol and not item["_late"]
            elif item["_late"]:
                item["change_class"] = "late_arrival"
            elif item["time_changed"]:
                if abs(item["start"] - v.start) <= tol:
                    item["change_class"] = "time_within_tolerance"
                    continue
                day_touched = any((cid, v.day) in touched for cid in item["assigned"])
                item["change_class"] = "time_with_change" if day_touched else "time_note"
            else:
                item["change_class"] = "unchanged"

        # The handoff applies required edits, leaving advisory starts at their booked
        # times. That mixture must still leave the full visit duration plus travel.
        # Promote suppressed shifts on conflicting edges until every route is stable;
        # a shared visit can expose a further conflict on another carer's route.
        by_id = {item["id"]: item for item in visits_out}

        def handoff_start(item):
            needed = item["change_class"] == "time_with_change" or (
                item["change_class"] == "carer" and item.get("new_time_needed")
            )
            return item["start"] if needed else item["preferred_start"]

        def arrival(item):
            """When the carer actually arrives: a planned late arrival is later than the booked time."""
            return item["start"] if item["_late"] else handoff_start(item)

        def conflicts():
            """Constraints on the schedule a coordinator gets after required edits only."""
            failures = []
            for res in week:
                for cid, stops in res.routes.items():
                    carer = problem.carer_by_id[cid]
                    blocks = carer.blocks_on(res.day)
                    for index, stop in enumerate(stops):
                        item = by_id[stop.visit_id]
                        start = arrival(item)
                        # Routes flatten availability blocks; each block starts/ends at home.
                        # Keep the solved block, rather than silently moving a booking across
                        # an unavailable interval when suppressing its time edit.
                        candidates = [b for b in blocks if b.start <= stop.start and stop.end <= b.end]
                        fits = False
                        for block in candidates:
                            first = index == 0 or stops[index - 1].start < block.start
                            last = index == len(stops) - 1 or stops[index + 1].end > block.end
                            location = problem.client_by_id[item["client_id"]].location
                            outward = stop.travel_before if first else 0
                            inward = (res.travel_home.get(cid, (0, 0))[0] if index == len(stops) - 1 else
                                      problem.travel.minutes(location, carer.home, carer.travel_mode)) if last else 0
                            if block.start + outward <= start and start + item["duration"] + inward <= block.end:
                                fits = True
                                break
                        if not fits:
                            failures.append(([item], "availability and travel home", cid, res.day))
                    for previous, following in zip(stops, stops[1:]):
                        left, right = by_id[previous.visit_id], by_id[following.visit_id]
                        previous_blocks = [b for b in blocks if b.start <= previous.start and previous.end <= b.end]
                        following_blocks = [b for b in blocks if b.start <= following.start and following.end <= b.end]
                        if previous_blocks and following_blocks and not any(
                            b in following_blocks for b in previous_blocks
                        ):
                            # Different shifts each return to home; availability checks
                            # above check both home legs, rather than a direct route edge.
                            continue
                        if arrival(left) + left["duration"] + following.travel_before > arrival(right):
                            failures.append(([left, right], "full visit duration and travel between visits", cid, res.day))
                    if res.day > 0 and stops:
                        previous = week[res.day - 1].routes.get(cid, [])
                        overnight = [by_id[st.visit_id] for st in previous
                                     if handoff_start(by_id[st.visit_id]) + by_id[st.visit_id]["duration"] > 1440]
                        if overnight:
                            latest = max(overnight, key=lambda v: handoff_start(v) + v["duration"])
                            rest_end = handoff_start(latest) + latest["duration"] - 1440 + s.rest_after_sleep_in_minutes
                            first = by_id[stops[0].visit_id]
                            if handoff_start(first) - stops[0].travel_before < rest_end:
                                failures.append(([latest, first], "rest after overnight work", cid, res.day))
            # A client cannot receive two distinct visits simultaneously, even with
            # different carers. A double-up remains one shared visit here.
            grouped = {}
            for item in visits_out:
                if item["assigned"]:
                    grouped.setdefault(item["client_id"], []).append(item)
            absolute_start = lambda item: item["day"] * 1440 + handoff_start(item)
            for items in grouped.values():
                ordered = sorted(items, key=lambda item: (item["day"], item["preferred_start"], item["id"]))
                for index, left in enumerate(ordered):
                    for right in ordered[index + 1:]:
                        booked_left = left["day"] * 1440 + left["preferred_start"]
                        booked_right = right["day"] * 1440 + right["preferred_start"]
                        if booked_left + left["duration"] > booked_right:
                            continue  # preserve deliberate overlaps in the source rota
                        if absolute_start(left) + left["duration"] <= absolute_start(right):
                            continue
                        failures.append(([left, right], "client visits must not overlap", None, right["day"]))
            return failures

        while True:
            promoted = False
            for items, reason, cid, day in conflicts():
                for item in items:
                    if reason == "availability and travel home" and not any(
                        block.start <= item["start"] and item["start"] + item["duration"] <= block.end
                        for block in problem.carer_by_id[cid].blocks_on(day)
                    ):
                        # A malformed/current fixture may already be outside availability.
                        # An unusable solved start cannot repair that; expose the issue.
                        continue
                    if item["start"] == handoff_start(item):
                        continue
                    item["route_time_required"] = True
                    item["_late"] = False  # the start must be entered after all
                    item.setdefault("required_time_reasons", []).append(reason)
                    if item["change_class"] == "carer":
                        item["new_time_needed"] = True
                    else:
                        item["change_class"] = "time_with_change"
                    promoted = True
            if not promoted:
                break
        handoff_issues = [
            {"visit_ids": [item["id"] for item in items], "carer_id": cid,
             "day": day, "reason": reason}
            for items, reason, cid, day in conflicts()
        ]

        # The changes sheet never removes a current allocation automatically. An
        # unfilled solver visit therefore still needs an explicit human decision.
        for visit in problem.visits:
            if visit.current_carers and not by_id[visit.id]["assigned"]:
                for cid in visit.current_carers:
                    handoff_issues.append({"visit_ids": [visit.id], "carer_id": cid,
                                           "day": visit.day,
                                           "reason": "current allocation remains until reviewed"})

    handoff_issues = handoff_issues if improve else []
    for item in visits_out:
        item["late_minutes"] = item["start"] - item["preferred_start"] if item.pop("_late") else 0

    # --- per carer -----------------------------------------------------------------------
    routes_out: dict[str, dict[str, list]] = {}
    carers_out = []
    for c in problem.carers:
        care = travel = sleep_ins = 0
        mi = 0.0
        days = {}
        for d, res in enumerate(week):
            stops = res.routes.get(c.id, [])
            if not stops:
                continue
            home_t, home_mi = res.travel_home.get(c.id, (0, 0.0))
            days[DAYS[d]] = [
                {
                    "visit_id": st.visit_id,
                    "client_id": visit_by_id[st.visit_id].client_id,
                    "start": st.start,
                    "end": st.end,
                    "travel_before": st.travel_before,
                    "miles_before": st.miles_before,
                    "shared_with": [x for x in res.assigned[st.visit_id] if x != c.id],
                }
                for st in stops
            ]
            care += sum(problem.counted_minutes(visit_by_id[st.visit_id]) for st in stops)
            sleep_ins += sum(1 for st in stops if visit_by_id[st.visit_id].kind == "sleep_in")
            travel += sum(st.travel_before for st in stops) + home_t
            mi += sum(st.miles_before for st in stops) + home_mi
        routes_out[c.id] = days

        issues = ["Handoff requires coordinator review: " + issue["reason"]
                  for issue in handoff_issues if issue["carer_id"] == c.id or (
                      issue["carer_id"] is None and any(
                          c.id in by_id[vid]["assigned"] for vid in issue["visit_ids"]))]
        start, end = problem.week_start, problem.date_of(6)
        if c.dbs_expiry < start:
            issues.append(f"DBS check expired {c.dbs_expiry.isoformat()}")
        elif c.dbs_expiry <= end:
            issues.append(f"DBS check expires {c.dbs_expiry.isoformat()}")
        if c.training_expiry < start:
            issues.append(f"Mandatory training expired {c.training_expiry.isoformat()}")
        elif c.training_expiry <= end:
            issues.append(f"Mandatory training expires {c.training_expiry.isoformat()}")
        absences = [{"day": a.day, "type": a.type} for a in problem.absences if a.carer_id == c.id]

        carers_out.append(
            {
                "id": c.id,
                "area": c.area,
                "travel_mode": c.travel_mode,
                "gender": c.gender,
                "skills": c.skills,
                "home": {"lat": c.home.lat, "lon": c.home.lon},
                "contracted_minutes": c.contracted_minutes_week,
                "max_minutes": c.max_minutes_week,
                "scheduled_minutes": care,
                "sleep_ins": sleep_ins,
                "travel_minutes": travel,
                "miles": round(mi, 1),
                "mileage_pence": int(round(mi * s.mileage_pence_per_mile)) if c.travel_mode == "car" else 0,
                "availability": [{"day": b.day, "start": b.start, "end": b.end} for b in c.availability],
                "expiry_checks": {"dbs": c.dbs_expiry != date.max, "training": c.training_expiry != date.max},
                "absences": absences,
                "issues": issues,
            }
        )

    # --- per client ----------------------------------------------------------------------
    clients_out = []
    for cl in problem.clients:
        mine = [v for v in problem.visits if v.client_id == cl.id and v.kind == "care"]
        nights = [v for v in problem.visits if v.client_id == cl.id and v.kind == "sleep_in"]
        scheduled = sum(v.duration for v in mine if v.id in week[v.day].assigned)
        clients_out.append(
            {
                "id": cl.id,
                "area": cl.area,
                "location": {"lat": cl.location.lat, "lon": cl.location.lon},
                "funder": cl.funder,
                "gender_preference": cl.gender_preference,
                "do_not_send": cl.do_not_send,
                "recent_carers": cl.recent_carers,
                "commissioned_minutes": cl.commissioned_minutes_week,
                "scheduled_minutes": scheduled,
                "gap_minutes": cl.commissioned_minutes_week - scheduled,
                "sleep_ins_needed": len(nights),
                "sleep_ins_covered": sum(1 for v in nights if v.id in week[v.day].assigned),
            }
        )

    # --- shortfall by day and hour (where extra carers are needed) -------------------
    shortfall: dict[tuple[int, int], int] = {}
    for v in problem.visits:
        if v.id in week[v.day].unfilled:
            key = (v.day, (v.start // 60) % 24)
            shortfall[key] = shortfall.get(key, 0) + v.duration * v.carers_needed

    # --- totals ----------------------------------------------------------------------------
    filled = [v for v in problem.visits if v.id in week[v.day].assigned]
    continuity_hits = continuity_total = 0
    for v in filled:
        for cid in week[v.day].assigned[v.id]:
            continuity_total += 1
            continuity_hits += cid in problem.client_by_id[v.client_id].recent_carers
    shifts = [abs(week[v.day].starts[v.id] - v.start) for v in filled if v.id in week[v.day].starts]
    total_miles = sum(c["miles"] for c in carers_out)
    metrics = {
        "visits": len(problem.visits),
        "filled": len(filled),
        "unfilled": len(problem.visits) - len(filled),
        "fill_rate": round(len(filled) / max(1, len(problem.visits)), 3),
        "care_hours": round(sum(c["scheduled_minutes"] for c in carers_out) / 60, 1),
        "travel_hours": round(sum(c["travel_minutes"] for c in carers_out) / 60, 1),
        "miles": round(total_miles, 1),
        "mileage_pounds": round(sum(c["mileage_pence"] for c in carers_out) / 100, 2),
        "continuity_rate": round(continuity_hits / max(1, continuity_total), 3),
        "visits_shifted": sum(1 for x in shifts if x),
        "mean_abs_shift_minutes": round(sum(shifts) / max(1, len(shifts)), 1),
        "max_abs_shift_minutes": max(shifts, default=0),
        "visits_carer_changed": (
            sum(1 for x in visits_out if x.get("change_class") == "carer")
            if improve
            else sum(1 for x in visits_out if x.get("carer_changed") and x.get("current_carers"))
        ),
        "visits_time_changed_only": sum(
            1 for x in visits_out if x["time_changed"] and not (x.get("carer_changed") and x.get("current_carers"))
        ),
        "visits_unchanged": sum(
            1 for x in visits_out if x["assigned"] and not x["time_changed"] and not (x.get("carer_changed") and x.get("current_carers"))
        ),
        "visits_time_with_change": sum(1 for x in visits_out if x.get("change_class") == "time_with_change"),
        "time_notes": sum(1 for x in visits_out if x.get("change_class") == "time_note"),
        "time_within_tolerance": sum(
            1 for x in visits_out if x.get("change_class") == "time_within_tolerance"
        ),
        "carer_changes_new_time": sum(
            1 for x in visits_out if x.get("change_class") == "carer" and x.get("new_time_needed")
        ),
        "changes_to_apply": sum(
            1 for x in visits_out if x.get("change_class") in ("carer", "time_with_change")
        ),
        "clients_short": sum(1 for c in clients_out if c["gap_minutes"] > 0),
        "sleep_ins": sum(1 for v in problem.visits if v.kind == "sleep_in"),
        "sleep_ins_filled": sum(
            1 for v in filled if v.kind == "sleep_in"
        ),
    }

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "week_start": problem.week_start.isoformat(),
        "days": DAYS,
        "settings": {**s.__dict__},
        "note": settings_note,
        "handoff_issues": handoff_issues,
        "metrics": metrics,
        "carers": carers_out,
        "clients": clients_out,
        "visits": visits_out,
        "routes": routes_out,
        "shortfall": [
            {"day": d, "hour": h, "minutes": m} for (d, h), m in sorted(shortfall.items())
        ],
    }
