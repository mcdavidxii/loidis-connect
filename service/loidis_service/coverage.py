"""Reconcile the Improve result with the coordinator's booked coverage."""

from __future__ import annotations

from collections import Counter, defaultdict

from loidis_rota.models import hhmm
from loidis_rota.rules import carer_rule_failure, fits_block


def _fully_staffed(problem, week):
    return {
        vid for day in week for vid, carers in day.assigned.items()
        if len(set(carers)) >= problem.visit_by_id[vid].carers_needed
    }


def fall_back_to_validated(build, weeks, validated_weeks):
    """Where the planned week lost a booking the validated rota covers, use the validated week
    for that region. Returns (weeks, warnings); the warning carries counts and booking IDs only."""
    weeks = dict(weeks)
    warnings = []
    for rb in build.regions:
        baseline = validated_weeks.get(rb.name)
        if baseline is None:
            continue
        lost = _fully_staffed(rb.problem, baseline) - _fully_staffed(rb.problem, weeks[rb.name])
        if not lost:
            continue
        weeks[rb.name] = baseline
        ids = sorted(lost)
        shown = ", ".join(ids[:10]) + (f" and {len(ids) - 10} more" if len(ids) > 10 else "")
        warnings.append({
            "code": "improve_fell_back_to_validated",
            "message": (
                f"For {rb.name}, the improved plan would have left {len(ids)} booking(s) uncovered that the "
                f"validated starting rota covers, so the validated rota is shown for {rb.name} instead and no "
                f"improvements were made there. Booking IDs: {shown}."),
        })
    return weeks, warnings


RECOVERY_TEXT = {
    "accepted": "recovered gaps",
    "rejected: no gain": "no gaps recovered",
    "rejected: solver failed": "recovery could not keep every covered booking, kept the validated day",
}
FELL_BACK_TEXT = "fell back to validated rota"


def recovery_by_day(build, weeks, fell_back=frozenset()):
    """Per region and day, what gap recovery did, in plain words (DayResult.recovery).
    Days where recovery was not attempted ("") are omitted. A region that fell back to the
    validated week reports every day as fallen back."""
    out = []
    for rb in build.regions:
        for day in weeks[rb.name]:
            if rb.name in fell_back:
                status = FELL_BACK_TEXT
            else:
                status = RECOVERY_TEXT.get(getattr(day, "recovery", ""), "")
            if status:
                out.append({"region": rb.name, "day": day.day, "date": rb.problem.date_of(day.day).isoformat(),
                            "status": status})
    return out


def _travel_on_visits(problem, week, common):
    """Score both plans with one route per carer/day through the common visits."""
    minutes = miles = 0
    for day in week:
        for cid, stops in day.routes.items():
            route = [stop for stop in stops if stop.visit_id in common]
            if not route:
                continue
            carer = problem.carer_by_id[cid]
            points = [carer.home]
            points.extend(
                problem.client_by_id[problem.visit_by_id[stop.visit_id].client_id].location
                for stop in route
            )
            points.append(carer.home)
            for origin, destination in zip(points, points[1:]):
                minutes += problem.travel.minutes(origin, destination, carer.travel_mode)
                if carer.travel_mode == "car":
                    miles += problem.travel.miles(origin, destination)
    return minutes, miles


def _review_reason(rb, visit, current, days, minutes):
    if len(current) < visit.carers_needed:
        return "An original carer is outside this planning region or unavailable for planning."
    problem = rb.problem
    for cid in current:
        carer = problem.carer_by_id.get(cid)
        if carer is None:
            return "An original carer is outside this planning region."
        reason = carer_rule_failure(problem, carer, visit)
        if reason:
            return f"An original carer fails an assignment rule ({reason})."
        if not any(fits_block(visit, block) for block in carer.blocks_on(visit.day)):
            return "An original carer has no fitting working hours within the visit window."
        if visit.day not in days[cid] and len(days[cid]) >= carer.max_days_week:
            return "Adding this visit to the validated rota would exceed an original carer's weekly days limit."
        if minutes[cid] + problem.counted_minutes(visit) > carer.max_minutes_week:
            return "Adding this visit to the validated rota would exceed an original carer's weekly hours limit."
    return "The validation search did not find a route for the original carers within the time and rest rules."


def coverage_check(build, weeks, validated_weeks, current_weeks, excluded_bookings, fell_back=frozenset()):
    results = []
    current_minutes = current_miles = plan_minutes = plan_miles = 0
    common_count = recovered = 0
    for rb in build.regions:
        problem = rb.problem
        baseline = validated_weeks[rb.name]
        plan = weeks[rb.name]
        validated = _fully_staffed(problem, baseline)
        planned = _fully_staffed(problem, plan)
        # build_result has already swapped in the validated week where Improve lost coverage
        # (`fall_back_to_validated`), so `validated <= planned` holds here.
        original = {
            visit.id for visit in problem.visits
            if len(set(rb.current.get(visit.id, [])) | set(rb.left_out_current.get(visit.id, [])))
            >= visit.carers_needed
        }
        common = original & planned & _fully_staffed(problem, current_weeks[rb.name])
        common_count += len(common)
        recovered += len(planned - original)
        current_tm, current_mi = _travel_on_visits(problem, current_weeks[rb.name], common)
        plan_tm, plan_mi = _travel_on_visits(problem, plan, common)
        current_minutes += current_tm
        current_miles += current_mi
        plan_minutes += plan_tm
        plan_miles += plan_mi
        days = defaultdict(set)
        minutes = Counter()
        for day in baseline:
            for cid, stops in day.routes.items():
                if stops:
                    days[cid].add(day.day)
                    minutes[cid] += sum(problem.counted_minutes(problem.visit_by_id[stop.visit_id]) for stop in stops)
        for vid in sorted(original):
            visit = problem.visit_by_id[vid]
            booking = rb.visit_meta[vid].booking
            current = rb.current[vid]
            start = baseline[visit.day].starts.get(vid)
            if vid not in validated:
                status, reason = "needs_review", _review_reason(rb, visit, current, days, minutes)
            elif start != visit.start or set(current) != set(baseline[visit.day].assigned[vid]):
                status, reason = "with_repair", ""
            else:
                status, reason = "as_booked", ""
            results.append({
                "booking_id": vid,
                "date": booking.day.isoformat(),
                "branch": booking.team,
                "booked_start": hhmm(visit.start),
                "validated_start": hhmm(start) if start is not None else None,
                "status": status,
                "reason": reason,
                "covered_in_improve": vid in planned,
            })
    for booking in excluded_bookings:
        results.append({
            "booking_id": booking.booking_id,
            "date": booking.day.isoformat(),
            "branch": booking.team,
            "booked_start": hhmm(booking.start),
            "validated_start": None,
            "status": "needs_review",
            "reason": "The booking is outside the planning regions.",
            "covered_in_improve": False,
        })
    results.sort(key=lambda item: (item["date"], item["booked_start"], item["booking_id"]))
    statuses = Counter(item["status"] for item in results)
    return {
        "originally_covered": len(results),
        "as_booked": statuses["as_booked"],
        "with_repair": statuses["with_repair"],
        "needs_review": statuses["needs_review"],
        "protected_covered": statuses["as_booked"] + statuses["with_repair"],
        "recovered_gaps": recovered,
        "common_travel": {
            "label": "Travel on the same bookings (estimated route over shared visits)",
            "visits": common_count,
            "current_hours": round(current_minutes / 60, 1),
            "improve_hours": round(plan_minutes / 60, 1),
            "current_miles": round(current_miles, 1),
            "improve_miles": round(plan_miles, 1),
        },
        "recovery_by_day": recovery_by_day(build, weeks, fell_back),
        "bookings": results,
    }
