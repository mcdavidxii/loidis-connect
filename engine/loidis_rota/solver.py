"""Rota engine: assign carers to visits and order each carer's day.

Each day is solved as a vehicle routing problem with time windows (OR-Tools):

- a "vehicle" is one availability block of one carer, starting and ending at home;
  night blocks run past midnight;
- a visit needing two carers becomes two linked stops that must start at the same
  time with different carers; each carer travels in from and out to their own places;
- must-have rules (skills, compliance, leave and sickness, gender preference,
  do-not-send, locks, availability) decide which vehicles may serve each stop;
- the cost, in pence, is: paid travel time + mileage for drivers + a penalty for
  carers new to the client (continuity) + penalties that balance hours (carers below
  their target share, or above their contract) + an optional penalty per minute a visit
  starts away from its booked time;
- any visit may be left unfilled, at a very large penalty, and is explained afterwards.

Days are solved Monday to Sunday so weekly hours and rest after night shifts carry
forward.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from ortools.constraint_solver import pywrapcp, routing_enums_pb2

from .models import Block, Carer, Problem, Visit
from .rules import carer_rule_failure, explain_unfilled, fits_block
from .travel import MODES

DAY_MINUTES = 24 * 60
MIN_BLOCK = 60  # shortest availability block worth a vehicle, in minutes


@dataclass
class Stop:
    visit_id: str
    start: int
    end: int
    travel_before: int  # minutes
    miles_before: float  # driving miles (0 for walkers and bus users)


@dataclass
class DayResult:
    day: int
    assigned: dict[str, list[str]] = field(default_factory=dict)  # visit -> carers
    starts: dict[str, int] = field(default_factory=dict)  # visit -> start
    unfilled: dict[str, str] = field(default_factory=dict)  # visit -> reason
    routes: dict[str, list[Stop]] = field(default_factory=dict)  # carer -> stops
    travel_home: dict[str, tuple[int, float]] = field(default_factory=dict)  # last stop -> home
    # Improve mode only: what the gap-recovery step did with this day. "" = not attempted (no
    # gaps, or no weekly-capacity shortfall to recover); "accepted" = the recovered plan was
    # kept; "rejected: solver failed" = the recovery solve could not keep every retained visit;
    # "rejected: no gain" = it kept them all but covered no more visits.
    recovery: str = ""
    # Visits that were left unfilled on the time-step grid and got a start off the grid (minute
    # precision) by the fill-safe fallback, so they could be covered.
    off_grid: set[str] = field(default_factory=set)


@dataclass
class Pin:
    """Keep a visit with given carers near a given start."""

    carers: list[str]
    start: int
    tolerance: int = 10
    required: bool = False
    prefer_booked_start: bool = False


def _no_overlap_pairs(visits: list[Visit]) -> list[tuple[Visit, Visit]]:
    """Pairs (earlier, later) of one client's visits, by booked start, that did not overlap as
    booked but could if both moved inside their windows. Overlaps that were booked stay as they
    are. (A double-up is one Visit with carers_needed >= 2, so it is never paired with itself.)"""
    by_client: dict[str, list[Visit]] = {}
    for v in visits:
        by_client.setdefault(v.client_id, []).append(v)
    pairs = []
    for vs in by_client.values():
        vs = sorted(vs, key=lambda v: (v.start, v.id))
        for i, a in enumerate(vs):
            for b in vs[i + 1:]:
                if a.start + a.duration > b.start:
                    continue  # overlapped as booked: leave alone
                if a.latest + a.duration > b.earliest:
                    pairs.append((a, b))
    return pairs


def _working_days_left(problem: Problem, carer: Carer, day: int) -> int:
    """Days from `day` the carer could work, not counting days outside their usual days (a
    contracted share is spread over the days they normally work) unless there are no others."""
    open_days = [d for d in range(day, 7) if carer.blocks_on(d) and not problem.absence(carer.id, d)]
    usual = [d for d in open_days if not all(b.off_pattern for b in carer.blocks_on(d))]
    return len(usual) or len(open_days)


def _saved_days_after(problem: Problem, carer: Carer, day: int) -> int:
    """Later days this week on which the carer still has a saved (not off-pattern) block and is
    not on leave. Leave, contract dates and region are already reflected in their availability."""
    return sum(
        1 for d in range(day + 1, 7)
        if any(not b.off_pattern for b in carer.blocks_on(d)) and not problem.absence(carer.id, d)
    )


def _pin_range(visit: Visit, pin: Pin | None) -> tuple[int, int]:
    """Start range of a visit: its window, narrowed to the pin's tolerance (improve mode).
    A never-late visit (late_window) whose pin starts after the booked start would get an empty
    range, so the coordinator's own pinned time stays allowed: the range becomes that one minute."""
    if not pin:
        return visit.earliest, visit.latest
    lo = max(visit.earliest, pin.start - pin.tolerance)
    hi = min(visit.latest, pin.start + pin.tolerance)
    if lo > hi and visit.late_window is not None and pin.start > visit.latest:
        lo = hi = pin.start
    return lo, hi


def _booked_visit_fits(
    visits: list[Visit], pins: dict[str, Pin], carer_id: str, start: int, end: int,
) -> bool:
    """True if a visit booked (or pinned) to this carer can be served inside [start, end]."""
    for v in visits:
        pin = pins.get(v.id)
        if carer_id not in (pin.carers if pin else v.current_carers):
            continue
        lo, hi = _pin_range(v, pin)
        lo = max(lo, start)
        if lo <= hi and lo + v.duration <= end:
            return True
    return False


def solve_day(
    problem: Problem,
    day: int,
    used_minutes: dict[str, int],
    seconds: int = 10,
    pins: dict[str, Pin] | None = None,
    absent: set[str] | None = None,
    not_before: dict[str, int] | None = None,
    initial: dict[str, list[str]] | None = None,
    days_worked: dict[str, int] | None = None,
    latest_visit_end: dict[str, int] | None = None,
    required_visits: set[str] | None = None,
    keep_booked_short_blocks: bool = False,
) -> DayResult:
    """Plan one day. Moved visits start on the agency's time step (15 minutes by default), but
    the grid never costs fill: if that leaves visits unfilled, the day is solved once more with
    only those visits free to start at any minute, starting from the grid plan. The new plan is
    kept only if it covers every visit the first covered and more besides; the visits that
    ended up off the grid are listed in DayResult.off_grid. Arguments are as _solve_day_once."""
    kwargs = dict(
        pins=pins, absent=absent, not_before=not_before, initial=initial,
        days_worked=days_worked, latest_visit_end=latest_visit_end,
        required_visits=required_visits, keep_booked_short_blocks=keep_booked_short_blocks,
    )
    first, gaps = _solve_day_once(problem, day, used_minutes, seconds, **kwargs)
    step = problem.settings.time_step_minutes
    if step <= 1 or not gaps:
        return first
    # The plan is seeded, so it needs only to find room for the gaps: half the time is enough.
    try:
        second, _ = _solve_day_once(
            problem, day, used_minutes, max(2, seconds // 2), free_starts=gaps,
            seed={cid: [(st.visit_id, st.start) for st in stops] for cid, stops in first.routes.items()},
            **kwargs,
        )
    except RuntimeError:
        return first
    if not (set(first.assigned) <= set(second.assigned)) or len(second.assigned) <= len(first.assigned):
        return first
    for vid in gaps:
        visit = problem.visit_by_id[vid]
        pin = (pins or {}).get(vid)
        start = second.starts.get(vid)
        if (
            start is not None and start % step and visit.window > 0
            and start != visit.start and not (pin and start == pin.start)
        ):
            second.off_grid.add(vid)
    return second


def _solve_day_once(
    problem: Problem,
    day: int,
    used_minutes: dict[str, int],
    seconds: int = 10,
    pins: dict[str, Pin] | None = None,
    absent: set[str] | None = None,
    not_before: dict[str, int] | None = None,
    initial: dict[str, list[str]] | None = None,
    days_worked: dict[str, int] | None = None,
    latest_visit_end: dict[str, int] | None = None,
    required_visits: set[str] | None = None,
    keep_booked_short_blocks: bool = False,
    free_starts: set[str] | None = None,
    seed: dict[str, list[tuple[str, int]]] | None = None,
) -> tuple[DayResult, set[str]]:
    """One solve of the day; returns the result and the visits the search could have placed but
    left unfilled (the candidates for minute-precision starts).

    used_minutes: care minutes each carer has already worked this week.
    pins: visits to keep with given carers (sickness cover).
    absent: extra carers to treat as unavailable today.
    not_before: earliest start per carer today (rest after a night shift).
    initial: an existing plan to start from (carer -> visit ids in order), so the
        search keeps it unless it finds something better (sickness cover).
    days_worked: days each carer has already worked this week; a carer at their
        max_days_week is not offered another day.
    latest_visit_end: latest finish per carer, protecting an untouched next day.
    keep_booked_short_blocks: Improve mode. Availability left under MIN_BLOCK minutes is
        normally ignored; with this set it is still used when a visit the coordinator booked
        (or pinned) for that carer fits inside it.
    free_starts: visits allowed any minute start (no time-step grid).
    seed: a full plan to start from, as carer -> (visit, start) in order (the grid plan the
        fallback re-solve improves on); unlike `initial` it is not limited to pinned visits.
    """
    s = problem.settings
    pins = pins or {}
    absent = absent or set()
    not_before = not_before or {}
    days_worked = days_worked or {}
    latest_visit_end = latest_visit_end or {}
    required_visits = required_visits or set()
    result = DayResult(day)
    visits = [v for v in problem.visits if v.day == day]
    visit_by_id = {v.id: v for v in visits}
    pay_per_min = s.pay_pence_per_hour / 60 if s.travel_time_paid else 0.0

    # --- vehicles: one per carer availability block --------------------------------
    vehicles: list[tuple[Carer, Block]] = []
    for carer in problem.carers:
        if carer.id in absent or problem.absence(carer.id, day):
            continue
        if carer.max_minutes_week - used_minutes.get(carer.id, 0) <= 0:
            continue
        if days_worked.get(carer.id, 0) >= carer.max_days_week:
            continue
        # Overlapping availability is one vehicle: two simultaneous routes for
        # the same person would otherwise appear feasible.
        # An off-pattern day may only use spare capacity: working it must not cost a later saved
        # day under the days limit (one fewer saved day worked than the carer is free for).
        off_day = all(b.off_pattern for b in carer.blocks_on(day))
        spare = (not off_day or days_worked.get(carer.id, 0) + 1 + _saved_days_after(problem, carer, day)
                 <= carer.max_days_week)
        blocks: list[Block] = []
        for block in sorted(carer.blocks_on(day), key=lambda b: b.start):
            if blocks and block.start <= blocks[-1].end:
                blocks[-1] = Block(day, blocks[-1].start, max(blocks[-1].end, block.end),
                                   blocks[-1].off_pattern and block.off_pattern)
            else:
                blocks.append(block)
        for block in blocks:
            start = max(block.start, not_before.get(carer.id, 0))
            length = block.end - start
            if block.off_pattern and not spare and not (
                keep_booked_short_blocks and _booked_visit_fits(visits, pins, carer.id, start, block.end)
            ):
                continue  # Improve keeps a day the coordinator already booked
            if length >= MIN_BLOCK or (
                length > 0 and keep_booked_short_blocks
                and _booked_visit_fits(visits, pins, carer.id, start, block.end)
            ):
                vehicles.append((carer, Block(day, start, block.end, block.off_pattern)))

    # --- stops: one per carer needed on each visit ----------------------------------
    stops: list[tuple[Visit, int]] = []  # (visit, slot number)
    allowed: list[list[int]] = []
    slot_of: dict[tuple[str, str], int] = {}  # (visit, pinned carer) -> stop number
    for visit in visits:
        pin = pins.get(visit.id)
        ok_vehicles = []
        for vi, (carer, block) in enumerate(vehicles):
            if carer_rule_failure(problem, carer, visit):
                continue
            lo, hi = _pin_range(visit, pin)
            end = min(block.end, latest_visit_end.get(carer.id, block.end))
            start = max(lo, block.start)
            if start > hi or start + visit.duration > end:
                continue
            ok_vehicles.append(vi)

        distinct = {vehicles[vi][0].id for vi in ok_vehicles}
        if len(distinct) < visit.carers_needed:
            if (pin and pin.required) or visit.id in required_visits:
                raise RuntimeError("Cannot preserve an unaffected visit during sickness cover")
            result.unfilled[visit.id] = explain_unfilled(problem, visit)
            continue

        pinned = [c for c in (pin.carers if pin else []) if c not in absent]
        for slot in range(visit.carers_needed):
            slot_vehicles = ok_vehicles
            if slot < len(pinned):
                kept = [vi for vi in ok_vehicles if vehicles[vi][0].id == pinned[slot]]
                slot_vehicles = kept
                if not kept and pin.required:
                    raise RuntimeError("Cannot preserve an unaffected carer during sickness cover")
                if kept:
                    slot_of[(visit.id, pinned[slot])] = len(stops)
            stops.append((visit, slot))
            allowed.append(slot_vehicles)

    if not vehicles or not stops:
        return result, set()

    # --- nodes: vehicle homes first, then stops --------------------------------------
    n_veh = len(vehicles)
    locations = [carer.home for carer, _ in vehicles]
    locations += [problem.client_by_id[v.client_id].location for v, _ in stops]
    service = [0] * n_veh + [v.duration for v, _ in stops]  # time on site (reported)
    # routing time on site: also holds the learned overrun buffer, so the next visit cannot be
    # planned within it; never charged on the trip home, never shown in a stop's end
    buffer = [0] * n_veh + [max(0, v.buffer_after) for v, _ in stops]
    counted = [0] * n_veh + [problem.counted_minutes(v) for v, _ in stops]  # towards hours
    client_of = [None] * n_veh + [v.client_id for v, _ in stops]
    current_of = [None] * n_veh + [v.current_carers for v, _ in stops]
    n = len(locations)

    tp = problem.travel
    travel = {
        mode: [[tp.minutes(locations[i], locations[j], mode) for j in range(n)] for i in range(n)]
        for mode in MODES
    }
    # learned slow-period extra: car travel into a visit takes travel_extra more minutes (never where
    # there is no trip). It is measured against the travel estimate, so it applies only to estimated
    # trips: a learned pair already includes slow periods and gets no extra. Added to the matrix, so
    # the time dimension, the travel cost and the reported travel_before all agree.
    is_learned = getattr(tp, "is_learned", None)
    for j in range(n_veh, n):
        extra = max(0, stops[j - n_veh][0].travel_extra)
        if extra:
            row = travel["car"]
            for i in range(n):
                if row[i][j] > 0 and not (is_learned and is_learned(locations[i], locations[j], "car")):
                    row[i][j] += extra
    dist = [[tp.miles(locations[i], locations[j]) for j in range(n)] for i in range(n)]

    no_overlap_pairs = _no_overlap_pairs([v for v in visits if v.id not in result.unfilled])

    def build(strict_pairs: bool):
        """Build the routing model. strict_pairs adds "both carers or neither" for
        double-ups; insertion heuristics cannot start from it, so it is only used to
        polish a plan found without it."""
        manager = pywrapcp.RoutingIndexManager(n, n_veh, list(range(n_veh)), list(range(n_veh)))
        routing = pywrapcp.RoutingModel(manager)
        solver = routing.solver()

        # time = service at the stop you leave + travel to the next one
        time_cb = {
            mode: routing.RegisterTransitMatrix(
                [[service[i] + (buffer[i] if j >= n_veh else 0) + travel[mode][i][j] for j in range(n)]
                 for i in range(n)]
            )
            for mode in MODES
        }
        routing.AddDimensionWithVehicleTransits(
            [time_cb[carer.travel_mode] for carer, _ in vehicles],
            DAY_MINUTES,  # waiting allowed between visits
            2 * DAY_MINUTES,  # night shifts run into the next morning
            False,
            "Time",
        )
        time_dim = routing.GetDimensionOrDie("Time")
        # A late arrival (up to late_arrival_minutes after the booked start) costs the cheaper
        # late_pence_per_min, beyond that the full move cost. A cumul var takes one soft upper
        # bound, so the cost is split over two mirror dimensions: "Time" charges the cheap rate
        # from the booked start, "Late" (equal to Time at every visit) charges the difference
        # to the full rate from start + allowance. Early moves keep the full rate (Time lower bound).
        late_cheap = min(s.late_pence_per_min, s.shift_pence_per_min)
        allowance = max(0, s.late_arrival_minutes) if s.shift_pence_per_min > late_cheap >= 0 else 0
        late_dim = None
        if allowance:
            zero_cb = routing.RegisterTransitCallback(lambda i, j: 0)
            routing.AddDimension(zero_cb, 2 * DAY_MINUTES, 2 * DAY_MINUTES, False, "Late")
            late_dim = routing.GetDimensionOrDie("Late")

        # cost per carer, in pence: paid travel time + mileage + continuity penalty
        cost_cb: dict[str, int] = {}
        for vi, (carer, _) in enumerate(vehicles):
            if carer.id not in cost_cb:
                cost_cb[carer.id] = routing.RegisterTransitMatrix(cost_matrix[carer.id])
            routing.SetArcCostEvaluatorOfVehicle(cost_cb[carer.id], vi)
        # a fixed cost for using a carer on the day, shared by their blocks that day: a day outside
        # their usual days (off_pattern), plus day_spread_pence for each day they have already
        # worked this week (when they have a days limit), so days are rotated and a carer's last
        # days are not all spent early in the week. Neither outweighs filling a visit.
        for cid, ids in by_carer.items():
            carer = problem.carer_by_id[cid]
            spread = s.day_spread_pence * days_worked.get(cid, 0) if carer.max_days_week < 7 else 0
            off = [vi for vi in ids if vehicles[vi][1].off_pattern]
            for vi in ids:
                fixed = spread // len(ids)
                if vi in off and s.off_pattern_day_pence > 0:
                    fixed += s.off_pattern_day_pence // len(off)
                if fixed:
                    routing.SetFixedCostOfVehicle(fixed, vi)

        # work minutes, capped by remaining weekly maximum, softly balanced
        work_cb = routing.RegisterUnaryTransitVector(counted)
        routing.AddDimensionWithVehicleCapacity(work_cb, 0, caps, True, "Work")
        work_dim = routing.GetDimensionOrDie("Work")
        for cid, vis in by_carer.items():
            if len(vis) > 1:
                solver.Add(
                    solver.Sum([work_dim.CumulVar(routing.End(v)) for v in vis]) <= remaining_max[cid]
                )
        for v, (lower, upper) in balance.items():
            work_dim.SetCumulVarSoftLowerBound(routing.End(v), lower, s.under_target_pence_per_min)
            work_dim.SetCumulVarSoftUpperBound(routing.End(v), upper, s.over_contract_pence_per_min)

        # availability windows
        for vi, (_, block) in enumerate(vehicles):
            time_dim.CumulVar(routing.Start(vi)).SetRange(block.start, block.end)
            time_dim.CumulVar(routing.End(vi)).SetRange(block.start, block.end)

        # stops: time windows, allowed carers, optional
        first_slot: dict[str, int] = {}
        previous_slots: dict[str, list[int]] = {}
        for k, (visit, slot) in enumerate(stops):
            idx = manager.NodeToIndex(n_veh + k)
            pin = pins.get(visit.id)
            time_dim.CumulVar(idx).SetRange(*_pin_range(visit, pin))
            # a moved visit starts on the time step (the coordinator books on the quarter-hour);
            # the booked start stays allowed even when it is off the grid. Time-critical
            # visits (window 0) have a single value already.
            step = s.time_step_minutes
            if step > 1 and visit.window > 0 and visit.id not in (free_starts or ()):
                var = time_dim.CumulVar(idx)
                lo, hi = var.Min(), var.Max()
                keep = {t for t in range(-(-lo // step) * step, hi + 1, step)}
                for booked in (visit.start, pin.start if pin else None):
                    if booked is not None and lo <= booked <= hi:
                        keep.add(booked)
                if allowance and visit.may_be_late and (visit.id not in (free_starts or ())):
                    # a late arrival is not a retime, so it may sit off the grid
                    for t in range(visit.start + 1, visit.start + allowance + 1):
                        if lo <= t <= hi:
                            keep.add(t)
                if keep:
                    var.SetValues(sorted(keep))
            # moving a visit off its booked start costs pence per minute (same units as
            # the arc costs); a double-up is charged once, on its first stop
            if visit.window > 0 and slot == 0 and (not pin or pin.prefer_booked_start):
                shift_cost = max(1, s.shift_pence_per_min) if pin else s.shift_pence_per_min
                if shift_cost:
                    if late_dim is not None and shift_cost > late_cheap:
                        solver.Add(late_dim.CumulVar(idx) == time_dim.CumulVar(idx))
                        if late_cheap:
                            time_dim.SetCumulVarSoftUpperBound(idx, visit.start, late_cheap)
                        late_dim.SetCumulVarSoftUpperBound(idx, visit.start + allowance, shift_cost - late_cheap)
                    else:
                        time_dim.SetCumulVarSoftUpperBound(idx, visit.start, shift_cost)
                    time_dim.SetCumulVarSoftLowerBound(idx, visit.start, shift_cost)
            # -1 means "not served"; otherwise only the allowed vehicles
            routing.VehicleVar(idx).SetValues([-1] + allowed[k])
            for vi in allowed[k]:
                cid = vehicles[vi][0].id
                if cid in latest_visit_end and visit.latest + visit.duration > latest_visit_end[cid]:
                    assigned_here = solver.IsEqualCstVar(routing.VehicleVar(idx), vi)
                    ends_in_time = solver.IsLessOrEqualCstVar(
                        time_dim.CumulVar(idx), latest_visit_end[cid] - visit.duration
                    )
                    solver.Add(assigned_here <= ends_in_time)
            # visits already in the plan (pinned) must never be dropped to cover others
            routing.AddDisjunction([idx], s.unfilled_penalty * (10 if pin else 1))
            if (pin and pin.required) or visit.id in required_visits:
                solver.Add(routing.ActiveVar(idx) == 1)
            if slot == 0:
                first_slot[visit.id] = idx
            else:  # second carer: same start, different carer
                a = first_slot[visit.id]
                solver.Add(time_dim.CumulVar(idx) == time_dim.CumulVar(a))
                for previous in previous_slots[visit.id]:
                    for vehicle_ids in by_carer.values():
                        solver.Add(
                            solver.IsMemberVar(routing.VehicleVar(idx), vehicle_ids)
                            + solver.IsMemberVar(routing.VehicleVar(previous), vehicle_ids) <= 1
                        )
                if strict_pairs:
                    solver.Add(routing.ActiveVar(idx) == routing.ActiveVar(a))
            previous_slots.setdefault(visit.id, []).append(idx)

        # a client's visits that did not overlap as booked must not overlap once moved: keep the
        # booked order, and the later starts no earlier than the earlier ends (when both are
        # served; the booked starts always satisfy it, so it never forces a visit to be dropped)
        for a, b in no_overlap_pairs:
            if a.id in first_slot and b.id in first_slot:
                ia, ib = first_slot[a.id], first_slot[b.id]
                ok = solver.IsGreaterOrEqualVar(time_dim.CumulVar(ib), time_dim.CumulVar(ia) + a.duration)
                solver.Add(routing.ActiveVar(ia) * routing.ActiveVar(ib) <= ok)

        for vi in range(n_veh):
            routing.AddVariableMinimizedByFinalizer(time_dim.CumulVar(routing.End(vi)))
            routing.AddVariableMaximizedByFinalizer(time_dim.CumulVar(routing.Start(vi)))
        return manager, routing, time_dim

    # precompute costs and limits shared by both passes
    cost_matrix: dict[str, list[list[int]]] = {}
    for carer, _ in vehicles:
        if carer.id in cost_matrix:
            continue
        t = travel[carer.travel_mode]
        per_mile = s.mileage_pence_per_mile if carer.travel_mode == "car" else 0
        rows = []
        for i in range(n):
            row = []
            for j in range(n):
                c = t[i][j] * pay_per_min + dist[i][j] * per_mile
                if j >= n_veh:
                    cl = problem.client_by_id[client_of[j]]
                    if cl.familiarity:
                        # Weighted familiarity: cost = penalty * (1 - w), w = min(1, share / full),
                        # full = the smaller of 0.5 and the client's top share. So the client's
                        # most regular carer (or anyone with half the visits) is fully familiar,
                        # even where care is spread over many carers; an occasional carer is
                        # partly familiar; a stranger pays it all.
                        full = min(0.5, max(cl.familiarity.values()))
                        w = min(1.0, cl.familiarity.get(carer.id, 0.0) / full) if full > 0 else 0.0
                        c += round(s.continuity_penalty_pence * (1 - w))
                    elif carer.id not in cl.recent_carers:
                        c += s.continuity_penalty_pence
                # improve mode: a carer other than the current one costs a change
                if (
                    s.change_pence_per_visit > 0
                    and j >= n_veh
                    and current_of[j]
                    and carer.id not in current_of[j]
                ):
                    c += s.change_pence_per_visit
                row.append(int(round(c)))
            rows.append(row)
        cost_matrix[carer.id] = rows

    caps = [
        min(block.end - block.start, carer.max_minutes_week - used_minutes.get(carer.id, 0))
        for carer, block in vehicles
    ]
    by_carer: dict[str, list[int]] = {}
    for vi, (carer, _) in enumerate(vehicles):
        by_carer.setdefault(carer.id, []).append(vi)
    remaining_max: dict[str, int] = {}
    balance: dict[int, tuple[int, int]] = {}
    for cid, vis in by_carer.items():
        carer = problem.carer_by_id[cid]
        used = used_minutes.get(cid, 0)
        remaining_max[cid] = carer.max_minutes_week - used
        # fair share today = contracted minutes still to work / working days left
        remaining_contract = max(0, carer.contracted_minutes_week - used)
        target_today = remaining_contract / max(1, _working_days_left(problem, carer, day))
        total_len = sum(vehicles[v][1].end - vehicles[v][1].start for v in vis)
        for v in vis:
            share = (vehicles[v][1].end - vehicles[v][1].start) / total_len
            balance[v] = (int(target_today * share), int(remaining_contract * share))

    params = pywrapcp.DefaultRoutingSearchParameters()
    params.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PARALLEL_CHEAPEST_INSERTION
    params.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH

    # pass 1: find a plan, double-ups may end up half-filled
    def vehicles_ok(k: int, carer_id: str) -> bool:
        return any(vehicles[vi][0].id == carer_id for vi in allowed[k])

    manager, routing, time_dim = build(strict_pairs=False)
    params.time_limit.FromSeconds(max(1, seconds // 2))
    solution = None
    if seed:
        taken: set[int] = set()
        start_routes = []
        for carer, block in vehicles:
            route = []
            for vid, at in sorted(seed.get(carer.id, []), key=lambda x: x[1]):
                if not block.start <= at <= block.end:
                    continue
                k = next(
                    (k for k, (v, _) in enumerate(stops)
                     if v.id == vid and k not in taken and vehicles_ok(k, carer.id)), None,
                )
                if k is not None:
                    taken.add(k)
                    route.append(manager.NodeToIndex(n_veh + k))
            start_routes.append(route)
        routing.CloseModelWithParameters(params)
        seeded = routing.ReadAssignmentFromRoutes(start_routes, True)
        if seeded is not None:
            solution = routing.SolveFromAssignmentWithParameters(seeded, params) or seeded
    elif initial:
        start_routes = []
        for carer, block in vehicles:
            route = []
            for vid in initial.get(carer.id, []):
                k = slot_of.get((vid, carer.id))
                if k is not None and block.start <= pins[vid].start <= block.end:
                    route.append(manager.NodeToIndex(n_veh + k))
            start_routes.append(route)
        routing.CloseModelWithParameters(params)
        seed = routing.ReadAssignmentFromRoutes(start_routes, True)
        if seed is not None:
            solution = routing.SolveFromAssignmentWithParameters(seed, params) or seed
    if solution is None:
        solution = routing.SolveWithParameters(params)
    if solution is None:
        raise RuntimeError(f"No rota found for day {day}")
    routes = []  # routing indices of the stops on each vehicle, in order
    for vi in range(n_veh):
        idx = solution.Value(routing.NextVar(routing.Start(vi)))
        route = []
        while not routing.IsEnd(idx):
            route.append(idx)
            idx = solution.Value(routing.NextVar(idx))
        routes.append(route)

    # drop half-filled double-ups, then pass 2: polish with "both or neither"
    def visit_at(idx):
        return stops[manager.IndexToNode(idx) - n_veh][0]

    slots_served: dict[str, int] = {}
    for route in routes:
        for idx in route:
            vid = visit_at(idx).id
            slots_served[vid] = slots_served.get(vid, 0) + 1
    half = {vid for vid, cnt in slots_served.items() if cnt < visit_by_id[vid].carers_needed}
    routes = [[idx for idx in route if visit_at(idx).id not in half] for route in routes]

    manager, routing, time_dim = build(strict_pairs=True)
    routing.CloseModelWithParameters(params)
    initial = routing.ReadAssignmentFromRoutes(routes, True)
    params.time_limit.FromSeconds(max(1, seconds - seconds // 2))
    polished = routing.SolveFromAssignmentWithParameters(initial, params) if initial else None
    solution = polished or initial
    if solution is None:
        raise RuntimeError(f"No rota found for day {day} (polish step)")

    # --- read the answer ---------------------------------------------------------------
    for vi, (carer, _) in enumerate(vehicles):
        idx = routing.Start(vi)
        prev = manager.IndexToNode(idx)
        idx = solution.Value(routing.NextVar(idx))
        t = travel[carer.travel_mode]
        drives = carer.travel_mode == "car"
        while not routing.IsEnd(idx):
            node = manager.IndexToNode(idx)
            visit, _ = stops[node - n_veh]
            start = solution.Min(time_dim.CumulVar(idx))
            result.routes.setdefault(carer.id, []).append(
                Stop(
                    visit.id,
                    start,
                    start + visit.duration,
                    t[prev][node],
                    round(dist[prev][node], 2) if drives else 0.0,
                )
            )
            result.assigned.setdefault(visit.id, []).append(carer.id)
            result.starts[visit.id] = start
            prev = node
            idx = solution.Value(routing.NextVar(idx))
        if prev != manager.IndexToNode(routing.Start(vi)):  # worked: trip home
            home = manager.IndexToNode(routing.Start(vi))
            result.travel_home[carer.id] = (t[prev][home], round(dist[prev][home], 2) if drives else 0.0)

    for visit, _ in stops:
        if visit.id not in result.assigned and visit.id not in result.unfilled:
            result.unfilled[visit.id] = explain_unfilled(problem, visit)
    for route in result.routes.values():
        route.sort(key=lambda st: st.start)
    gaps = {visit.id for visit, _ in stops if visit.id not in result.assigned}
    return result, gaps


def _counted(problem: Problem, stops: list[Stop]) -> int:
    return sum(problem.counted_minutes(problem.visit_by_id[st.visit_id]) for st in stops)


def _rest_after(problem: Problem, res: DayResult) -> dict[str, int]:
    """Earliest start next day for carers who worked past midnight."""
    out = {}
    for cid, stops in res.routes.items():
        last_end = max(st.end for st in stops)
        if last_end > DAY_MINUTES:
            out[cid] = last_end - DAY_MINUTES + problem.settings.rest_after_sleep_in_minutes
    return out


@dataclass(frozen=True)
class _CapacityReservation:
    day: int
    minutes: int
    days: int


def _record_work(problem: Problem, result: DayResult, used: dict[str, int], worked: dict[str, int]) -> None:
    for cid, stops in result.routes.items():
        if stops:
            used[cid] = used.get(cid, 0) + _counted(problem, stops)
            worked[cid] = worked.get(cid, 0) + 1


def _reserve_for_unfilled(problem: Problem, week: list[DayResult]) -> dict[str, _CapacityReservation]:
    """Find later visits whose only eligible carers ran short of weekly capacity."""
    used: dict[str, int] = {}
    worked: dict[str, int] = {}
    reservations: dict[str, _CapacityReservation] = {}
    for result in week:
        required: dict[str, int] = {}
        for vid in result.unfilled:
            visit = problem.visit_by_id[vid]
            eligible = [
                carer.id for carer in problem.carers
                if not carer_rule_failure(problem, carer, visit)
                and any(fits_block(visit, block) for block in carer.blocks_on(visit.day))
            ]
            if len(eligible) != visit.carers_needed:
                continue
            for cid in eligible:
                required[cid] = required.get(cid, 0) + problem.counted_minutes(visit)
        for cid, additional in required.items():
            if cid in reservations:
                continue
            carer = problem.carer_by_id[cid]
            minutes = _counted(problem, result.routes.get(cid, [])) + additional
            used_before = used.get(cid, 0)
            remaining = carer.max_minutes_week - used_before
            reserve_minutes = minutes if used_before and remaining < minutes <= carer.max_minutes_week else 0
            reserve_day = 0 < carer.max_days_week <= worked.get(cid, 0)
            if reserve_minutes or reserve_day:
                reservations[cid] = _CapacityReservation(result.day, reserve_minutes, int(reserve_day))
        _record_work(problem, result, used, worked)
    return reservations


def _plan_week(
    problem: Problem,
    seconds_per_day: int,
    reservations: dict[str, _CapacityReservation],
    progress=None,
    required_visits: set[str] | None = None,
) -> list[DayResult]:
    used: dict[str, int] = {}
    worked: dict[str, int] = {}
    not_before: dict[str, int] = {}
    results = []
    for day in range(7):
        minutes_before = used.copy()
        days_before = worked.copy()
        for cid, reservation in reservations.items():
            if day < reservation.day:
                minutes_before[cid] = used.get(cid, 0) + reservation.minutes
                days_before[cid] = worked.get(cid, 0) + reservation.days
        res = solve_day(problem, day, minutes_before, seconds_per_day, not_before=not_before,
                        days_worked=days_before, required_visits=required_visits)
        _record_work(problem, res, used, worked)
        not_before = _rest_after(problem, res)
        results.append(res)
        if progress:
            progress(day, res)
    return results


def solve_week(problem: Problem, seconds_per_day: int = 10, progress=None, travel=None) -> list[DayResult]:
    """Plan a week, with one shorter retry to recover cover lost to weekly limits."""
    if travel is not None:
        problem.travel = travel
    week = _plan_week(problem, seconds_per_day, {}, progress)
    reservations = _reserve_for_unfilled(problem, week)
    if not reservations:
        return week

    try:
        retry = _plan_week(problem, max(1, seconds_per_day // 2), reservations)
    except RuntimeError:
        return week  # The first plan is still available if the retry's search fails.
    covered = {vid for day in week for vid in day.assigned}
    retry_covered = {vid for day in retry for vid in day.assigned}
    return retry if covered < retry_covered else week


def _validate_day(
    problem: Problem, day: int, used: dict[str, int], worked: dict[str, int],
    rest: dict[str, int], seconds: int,
) -> DayResult:
    """Keep the coordinator's bookings for one day where they are feasible.

    Pins are soft (a conflicting booking may be dropped rather than make the day
    infeasible). The search starts from the coordinator's own routes: one per carer, their
    booked visits in booked order, so a feasible chain is kept rather than rebuilt.
    """
    booked = [v for v in problem.visits if v.day == day
              and len(set(v.current_carers)) == v.carers_needed
              and len(v.current_carers) == v.carers_needed]
    subset = replace(problem, visits=booked)
    pins = {
        v.id: Pin(list(v.current_carers), v.start, v.window, prefer_booked_start=True)
        for v in booked
    }
    seed: dict[str, list[str]] = {}
    for v in sorted(booked, key=lambda v: (v.start, v.id)):
        for cid in v.current_carers:
            seed.setdefault(cid, []).append(v.id)
    try:
        result = solve_day(subset, day, used, seconds, pins=pins, days_worked=worked,
                           not_before=rest, initial=seed, keep_booked_short_blocks=True)
    except RuntimeError:  # a seed the solver cannot use: start from scratch
        result = solve_day(subset, day, used, seconds, pins=pins, days_worked=worked,
                           not_before=rest, keep_booked_short_blocks=True)
    for visit in problem.visits:
        if visit.day == day and visit.id not in result.assigned:
            result.unfilled.setdefault(visit.id, explain_unfilled(problem, visit))
    return result


def _fits_carried_state(
    problem: Problem, res: DayResult, used: dict[str, int], worked: dict[str, int],
    rest: dict[str, int],
) -> bool:
    """Would this day's plan still respect weekly minutes, days and rest after earlier days?"""
    for cid, stops in res.routes.items():
        if not stops:
            continue
        carer = problem.carer_by_id[cid]
        if used.get(cid, 0) + _counted(problem, stops) > carer.max_minutes_week:
            return False
        if worked.get(cid, 0) >= carer.max_days_week:
            return False
        if min(st.start for st in stops) < rest.get(cid, 0):
            return False
    return True


def solve_improve_week(
    problem: Problem, seconds_per_day: int = 10, progress=None, travel=None,
) -> tuple[list[DayResult], list[DayResult]]:
    """Validate coordinator cover, recover gaps, then polish a feasible incumbent.

    Bounded to four seven-day sweeps, each day using solve_day's search budget
    (minimum two seconds). This is a conservative local search, not a proof of
    maximum weekly coverage. Validation may discard conflicting bookings rather
    than find the largest feasible subset. Every accepted replacement preserves
    every already-covered booking ID, including newly recovered cover.
    """
    if travel is not None:
        problem.travel = travel
    used: dict[str, int] = {}
    worked: dict[str, int] = {}
    rest: dict[str, int] = {}
    validated = []
    for day in range(7):
        result = _validate_day(problem, day, used, worked, rest, seconds_per_day)
        validated.append(result)
        _record_work(problem, result, used, worked)
        rest = _rest_after(problem, result)
        if progress:
            progress(day, result)

    week = list(validated)
    reservations = _reserve_for_unfilled(problem, week)
    if reservations:
        # Recover day by day. Each day is re-solved with the capacity reservations, keeping every
        # visit validated for it, carrying weekly minutes, days and rest from the days before.
        # An earlier day may gain nothing itself yet free a carer for a later one, so recovered
        # days are kept up to the last day that gains; after that every day goes back to its
        # validated plan (re-validated if the carried state no longer fits it).
        used, worked, rest = {}, {}, {}
        tentative: list[DayResult] = []
        gains: list[bool] = []
        for day in range(7):
            fallback = validated[day]
            if not _fits_carried_state(problem, fallback, used, worked, rest):
                fallback = _validate_day(problem, day, used, worked, rest, seconds_per_day)
            minutes_before, days_before = used.copy(), worked.copy()
            for cid, reservation in reservations.items():
                if day < reservation.day:
                    minutes_before[cid] = used.get(cid, 0) + reservation.minutes
                    days_before[cid] = worked.get(cid, 0) + reservation.days
            chosen, gained = fallback, False
            try:
                candidate = solve_day(
                    problem, day, minutes_before, seconds_per_day, not_before=rest,
                    days_worked=days_before, required_visits=set(fallback.assigned),
                    keep_booked_short_blocks=True)
            except RuntimeError:
                fallback.recovery = "rejected: solver failed"
            else:
                if set(fallback.assigned) <= set(candidate.assigned):
                    chosen = candidate
                    # A gain is measured against the original validated day, so a day that only
                    # wins back bookings lost to re-validation does not count as recovery.
                    gained = (set(validated[day].assigned) <= set(candidate.assigned)
                              and len(candidate.assigned) > len(validated[day].assigned))
                else:
                    fallback.recovery = "rejected: solver failed"
            tentative.append(chosen)
            gains.append(gained)
            _record_work(problem, chosen, used, worked)
            rest = _rest_after(problem, chosen)
        last_gain = max((d for d in range(7) if gains[d]), default=-1)
        used, worked, rest = {}, {}, {}
        for day in range(7):
            if day <= last_gain:
                chosen = tentative[day]
                if chosen is not validated[day] and not chosen.recovery:
                    same = ({c: [(st.visit_id, st.start) for st in r] for c, r in chosen.routes.items()}
                            == {c: [(st.visit_id, st.start) for st in r]
                                for c, r in validated[day].routes.items()})
                    chosen.recovery = "rejected: no gain" if same else "accepted"
            else:
                chosen = validated[day]
                if not _fits_carried_state(problem, chosen, used, worked, rest):
                    chosen = _validate_day(problem, day, used, worked, rest, seconds_per_day)
                if tentative[day] is not validated[day] and not chosen.recovery:
                    chosen.recovery = "rejected: no gain"
            week[day] = chosen
            _record_work(problem, chosen, used, worked)
            rest = _rest_after(problem, chosen)

    def priority(day):
        gaps = [problem.visit_by_id[vid] for vid in week[day].unfilled]
        # Days with double-ups and narrow eligibility come first; Sunday wins ties.
        constrained = sum(
            1 for v in gaps if sum(not carer_rule_failure(problem, c, v)
                                    for c in problem.carers) <= v.carers_needed
        )
        return (any(v.carers_needed > 1 for v in gaps), constrained, day)

    def cost(result):
        travel_minutes = sum(st.travel_before for route in result.routes.values() for st in route)
        travel_minutes += sum(t[0] for t in result.travel_home.values())
        miles = sum(st.miles_before for route in result.routes.values() for st in route)
        miles += sum(t[1] for t in result.travel_home.values())
        settings = problem.settings
        # Reporting-compatible surrogate: count each changed booking once,
        # including arrival moves beyond the configured coordinator tolerance.
        edits = sum(
            set(cs) != set(problem.visit_by_id[vid].current_carers)
            or result.starts[vid] != problem.visit_by_id[vid].start
            for vid, cs in result.assigned.items()
        )
        return (edits,
                travel_minutes * (settings.pay_pence_per_hour / 60 if settings.travel_time_paid else 0)
                + miles * settings.mileage_pence_per_mile)

    for recovery in (True, False):
        for day in sorted(range(7), key=priority, reverse=True):
            before = week[day]
            if recovery and not before.unfilled:
                continue
            used, worked = {}, {}
            for other in week:
                if other.day != day:
                    _record_work(problem, other, used, worked)
            rest = _rest_after(problem, week[day - 1]) if day else {}
            latest = {}
            if day < 6:
                for cid, stops in week[day + 1].routes.items():
                    if stops:
                        first = min(stops, key=lambda st: st.start)
                        latest[cid] = max(DAY_MINUTES, DAY_MINUTES + first.start
                                          - first.travel_before
                                          - problem.settings.rest_after_sleep_in_minutes)
            # A worked day already reserved elsewhere counts once, not per route.
            try:
                candidate = solve_day(problem, day, used, seconds_per_day,
                                      days_worked=worked, not_before=rest,
                                      latest_visit_end=latest,
                                      required_visits=set(before.assigned),
                                      keep_booked_short_blocks=True)
            except RuntimeError:
                continue
            old_ids, new_ids = set(before.assigned), set(candidate.assigned)
            if old_ids <= new_ids and (old_ids < new_ids or cost(candidate) < cost(before)):
                candidate.recovery = before.recovery
                week[day] = candidate
    return week, validated


def cover_absence(
    problem: Problem,
    week: list[DayResult],
    day: int,
    absent_carer: str,
    seconds: int = 10,
    travel=None,
) -> tuple[DayResult, dict]:
    """Re-plan one day after a carer drops out, keeping everyone else's visits in place.

    Returns the new day plan and a summary of what changed.
    """
    if travel is not None:
        problem.travel = travel
    before = week[day]
    used: dict[str, int] = {}
    worked: dict[str, int] = {}
    for d in range(7):
        if d != day:
            _record_work(problem, week[d], used, worked)
    not_before = _rest_after(problem, week[day - 1]) if day > 0 else {}

    pins = {}
    for vid, carers in before.assigned.items():
        others = [c for c in carers if c != absent_carer]
        if not others:
            continue  # the absent carer's solo visits are free to move
        tolerance = 10 if len(others) == len(carers) else 30
        pins[vid] = Pin(
            carers=others, start=before.starts[vid], tolerance=tolerance,
            required=len(others) == len(carers),
        )

    initial = {
        cid: [st.visit_id for st in stops]
        for cid, stops in before.routes.items()
        if cid != absent_carer
    }
    # The following day is untouched: an overnight replacement must leave enough rest
    # before that carer's first existing visit. Daytime work remains possible.
    latest_visit_end = {}
    if day < 6:
        for cid, stops in week[day + 1].routes.items():
            if stops:
                first = min(stops, key=lambda stop: stop.start)
                latest_visit_end[cid] = max(
                    DAY_MINUTES,
                    DAY_MINUTES + first.start - first.travel_before
                    - problem.settings.rest_after_sleep_in_minutes,
                )
    after = solve_day(
        problem, day, used, seconds, pins=pins, absent={absent_carer},
        not_before=not_before, initial=initial, days_worked=worked,
        latest_visit_end=latest_visit_end,
    )

    affected = [vid for vid, carers in before.assigned.items() if absent_carer in carers]
    summary = {
        "day": day,
        "absent_carer": absent_carer,
        "affected_visits": len(affected),
        "covered": [
            {"visit_id": vid, "new_carers": after.assigned[vid], "start": after.starts[vid]}
            for vid in affected
            if vid in after.assigned
        ],
        "still_unfilled": [
            {"visit_id": vid, "reason": after.unfilled.get(vid, "")}
            for vid in affected
            if vid not in after.assigned
        ],
        "other_visits_moved": sum(
            1
            for vid, carers in before.assigned.items()
            if absent_carer not in carers and set(after.assigned.get(vid, [])) != set(carers)
        ),
        "previously_unfilled_now_filled": sum(
            1 for vid in before.unfilled if vid in after.assigned
        ),
    }
    return after, summary
