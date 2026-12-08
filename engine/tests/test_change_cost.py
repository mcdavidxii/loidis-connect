"""change_pence_per_visit: improve mode keeps the current carer unless the gain is worth it."""

from datetime import date

from loidis_rota.models import Block, Carer, Client, Location, Problem, Settings, Visit
from loidis_rota.report import build_report
from loidis_rota.solver import DayResult, Stop, solve_week


def _carer(cid, lat):
    return Carer(
        id=cid, area="Weymouth", home=Location(lat, -2.452), travel_mode="car", skills=[],
        gender="female", contracted_minutes_week=0, max_minutes_week=3000,
        dbs_expiry=date(2028, 1, 1), training_expiry=date(2028, 1, 1),
        availability=[Block(0, 7 * 60, 20 * 60)],
    )


def _problem(current, change_cost, near="K001", far="K002"):
    carers = [_carer(near, 50.612), _carer(far, 50.76)]  # far is roughly 10 miles away
    client = Client(
        id="C001", area="Weymouth", location=Location(50.612, -2.452),
        commissioned_minutes_week=0, funder="council",
    )
    visit = Visit(
        id="V1", client_id="C001", day=0, start=10 * 60, window=0, duration=60,
        current_carers=current,
    )
    return Problem(
        date(2026, 11, 16), [client], carers, [visit],
        settings=Settings(change_pence_per_visit=change_cost, continuity_penalty_pence=0),
    )


def _run(problem):
    week = solve_week(problem, seconds_per_day=2)
    return week, build_report(problem, week)


def test_zero_cost_ignores_current_allocation():
    week, _ = _run(_problem(["K002"], 0))
    assert week[0].assigned["V1"] == ["K001"]


def test_high_cost_keeps_a_good_enough_current_allocation():
    week, rep = _run(_problem(["K002"], 1_000_000))
    assert week[0].assigned["V1"] == ["K002"]
    m = rep["metrics"]
    assert m["visits_carer_changed"] == 0 and m["visits_unchanged"] == 1


def test_clearly_bad_current_allocation_still_changes_at_moderate_cost():
    week, rep = _run(_problem(["K002"], 300))
    assert week[0].assigned["V1"] == ["K001"]
    v = rep["visits"][0]
    assert v["carer_changed"] and v["current_carers"] == ["K002"]
    assert v["change_reason"] == "replaces_current"
    assert rep["metrics"]["visits_carer_changed"] == 1


def test_unallocated_visit_has_no_change_cost():
    week, rep = _run(_problem([], 1_000_000))
    assert week[0].assigned["V1"] == ["K001"]
    v = rep["visits"][0]
    assert "current_carers" not in v and v["change_reason"] == "fills_unallocated"
    assert rep["metrics"]["visits_carer_changed"] == 0


def test_round_trip_of_new_fields():
    p = _problem(["K002"], 700)
    q = Problem.from_dict(p.to_dict())
    assert q.visits[0].current_carers == ["K002"]
    assert q.settings.change_pence_per_visit == 700
    old = p.to_dict()
    del old["visits"][0]["current_carers"]
    del old["settings"]["change_pence_per_visit"]
    r = Problem.from_dict(old)
    assert r.visits[0].current_carers == [] and r.settings.change_pence_per_visit == 0


def test_change_classes_time_with_change_and_time_note():
    # K001 is current on V1 (day 0, 10:00) and V2 (day 0, 10:30 booked, window 30, so it must
    # slide to 11:00). V3 is a different day, also K001, in no conflict. Nothing else changes
    # carers; the day-0 shift must still be applied to avoid overlapping V1.
    # Then add V4 unallocated on day 0 to touch K001's day.
    def mk(extra):
        client = Client(id="C001", area="W", location=Location(50.612, -2.452),
                        commissioned_minutes_week=0, funder="council")
        mk_v = lambda i, d, s, w, cur: Visit(id=i, client_id="C001", day=d, start=s, window=w,
                                              duration=60, current_carers=cur)
        visits = [mk_v("V1", 0, 600, 0, ["K001"]), mk_v("V2", 0, 630, 30, ["K001"]),
                  mk_v("V3", 1, 600, 0, ["K001"])] + extra
        carer = _carer("K001", 50.612)
        carer.availability.append(Block(1, 7 * 60, 20 * 60))
        p = Problem(date(2026, 11, 16), [client], [carer], visits,
                    settings=Settings(change_pence_per_visit=100000, continuity_penalty_pence=0,
                                      shift_pence_per_min=5))
        return build_report(p, solve_week(p, seconds_per_day=2))

    m = mk([])["metrics"]
    assert m["time_notes"] == 0 and m["visits_time_with_change"] == 1 and m["changes_to_apply"] == 1
    assert m["visits_unchanged"] == 2 and m["visits_carer_changed"] == 0
    rep = mk([Visit(id="V4", client_id="C001", day=0, start=720, window=0, duration=60)])
    m = rep["metrics"]
    assert m["visits_time_with_change"] == 1 and m["time_notes"] == 0 and m["changes_to_apply"] == 2  # V4 fills + V2 shift


def test_filling_an_unallocated_visit_counts_as_a_change_to_apply():
    client = Client(id="C001", area="W", location=Location(50.612, -2.452),
                    commissioned_minutes_week=0, funder="council")
    visits = [
        Visit(id="V1", client_id="C001", day=0, start=600, window=0, duration=60, current_carers=["K001"]),
        Visit(id="V2", client_id="C001", day=0, start=720, window=0, duration=60),  # unallocated
    ]
    p = Problem(date(2026, 11, 16), [client], [_carer("K001", 50.612)], visits,
                settings=Settings(change_pence_per_visit=100000, continuity_penalty_pence=0))
    rep = build_report(p, solve_week(p, seconds_per_day=2))
    by = {v["id"]: v for v in rep["visits"]}
    assert by["V2"]["change_class"] == "carer" and by["V2"]["change_reason"] == "fills_unallocated"
    assert by["V1"]["change_class"] == "unchanged"
    m = rep["metrics"]
    assert m["changes_to_apply"] == 1 and m["visits_carer_changed"] == 1


# --- arrival tolerance (reporting only) -----------------------------------------------


def _shifted_report(shift, tol, current=("K001",)):
    """One visit, same carer unless current differs, started `shift` minutes after the booked start."""
    p = _problem(list(current), 0)
    p.settings.arrival_tolerance_minutes = tol
    week = solve_week(p, seconds_per_day=2)
    week[0].starts["V1"] = p.visits[0].start + shift
    return build_report(p, week), week


def test_shift_within_tolerance_is_a_note():
    rep, _ = _shifted_report(10, 15)
    v = rep["visits"][0]
    assert v["change_class"] == "time_within_tolerance"
    m = rep["metrics"]
    assert m["time_within_tolerance"] == 1 and m["changes_to_apply"] == 0


def test_shift_beyond_tolerance_is_a_change_or_note_as_before():
    rep, _ = _shifted_report(20, 15)
    v = rep["visits"][0]
    # carer-day untouched, so today's class is time_note (not within tolerance)
    assert v["change_class"] == "time_note"
    assert rep["metrics"]["time_within_tolerance"] == 0


def test_zero_tolerance_keeps_current_results():
    rep, _ = _shifted_report(10, 0)
    assert rep["visits"][0]["change_class"] == "time_note"
    assert rep["metrics"]["time_within_tolerance"] == 0


def test_carer_change_flags_new_time_needed():
    p = _problem(["K002"], 300)
    p.settings.arrival_tolerance_minutes = 15
    week = solve_week(p, seconds_per_day=2)
    assert week[0].assigned["V1"] == ["K001"]
    week[0].starts["V1"] = p.visits[0].start + 10
    rep = build_report(p, week)
    v = rep["visits"][0]
    assert v["change_class"] == "carer" and v["new_time_needed"] is False
    week[0].starts["V1"] = p.visits[0].start + 20
    rep = build_report(p, week)
    assert rep["visits"][0]["new_time_needed"] is True
    assert rep["metrics"]["carer_changes_new_time"] == 1 and rep["metrics"]["changes_to_apply"] == 1


def test_tolerance_setting_round_trips():
    p = _problem(["K001"], 0)
    p.settings.arrival_tolerance_minutes = 15
    assert Problem.from_dict(p.to_dict()).settings.arrival_tolerance_minutes == 15
    old = p.to_dict()
    del old["settings"]["arrival_tolerance_minutes"]
    assert Problem.from_dict(old).settings.arrival_tolerance_minutes == 0


def _evening_report(booked=(1170, 1200), planned=(1170, 1210), travel=10, current=("K001",)):
    p = _problem(list(current), 0)
    p.settings.arrival_tolerance_minutes = 15
    p.visits = [Visit(id=f"V{i}", client_id="C001", day=0, start=start, window=30,
                      duration=30, current_carers=list(current)) for i, start in enumerate(booked)]
    week = [DayResult(d) for d in range(7)]
    week[0].assigned = {v.id: ["K001"] for v in p.visits}
    week[0].starts = {v.id: start for v, start in zip(p.visits, planned)}
    week[0].routes = {"K001": [Stop(v.id, start, start + v.duration, travel if i else 0, 0)
                                   for i, (v, start) in enumerate(zip(p.visits, planned))]}
    return build_report(p, week)


def test_evening_shift_within_tolerance_is_required_for_full_duration_and_travel():
    rep = _evening_report()
    visit = rep["visits"][1]
    assert visit["change_class"] == "time_with_change" and visit["route_time_required"]
    assert rep["metrics"]["changes_to_apply"] == 1
    assert rep["metrics"]["max_abs_shift_minutes"] == 10


def test_safe_evening_gap_leaves_within_tolerance_shift_advisory():
    rep = _evening_report(booked=(1170, 1210), planned=(1170, 1220))
    assert rep["visits"][1]["change_class"] == "time_within_tolerance"
    assert not rep["visits"][1].get("route_time_required")


def test_required_evening_shift_propagates_along_route():
    rep = _evening_report(booked=(1170, 1200, 1240), planned=(1170, 1210, 1250))
    assert all(v.get("route_time_required") for v in rep["visits"][1:])


def test_reassigned_evening_visit_needs_start_even_within_tolerance():
    rep = _evening_report(current=("K002",))
    visit = rep["visits"][1]
    assert visit["change_class"] == "carer" and visit["new_time_needed"]
    assert visit["route_time_required"]


def test_new_evening_plan_does_not_gain_improve_classification():
    rep = _evening_report(current=())
    assert all("change_class" not in v and "route_time_required" not in v for v in rep["visits"])


def test_shared_visit_promotion_rechecks_other_carer_route():
    p = _problem(["K001"], 0)
    p.settings.arrival_tolerance_minutes = 15
    p.visits = [
        Visit(id="V0", client_id="C001", day=0, start=1130, window=0, duration=30, current_carers=["K002"]),
        Visit(id="V1", client_id="C001", day=0, start=1160, window=15, duration=30,
              carers_needed=2, current_carers=["K001", "K002"]),
        Visit(id="V2", client_id="C001", day=0, start=1200, window=15, duration=30, current_carers=["K001"]),
    ]
    week = [DayResult(d) for d in range(7)]
    week[0].assigned = {v.id: list(v.current_carers) for v in p.visits}
    week[0].starts = {"V0": 1130, "V1": 1170, "V2": 1210}
    # K001 is checked first; its gap becomes unsafe only when K002 promotes V1.
    week[0].routes = {
        "K001": [Stop("V1", 1170, 1200, 0, 0), Stop("V2", 1210, 1240, 10, 0)],
        "K002": [Stop("V0", 1130, 1160, 0, 0), Stop("V1", 1170, 1200, 10, 0)],
    }
    rep = build_report(p, week)
    assert all(v.get("route_time_required") for v in rep["visits"][1:])



def _handoff_problem(booked, planned, block, *, outbound=0, home=0):
    p = _problem(["K002"], 0)
    p.settings.arrival_tolerance_minutes = 15
    p.carers[0].availability = [block]
    p.visits = [Visit(id="V1", client_id="C001", day=0, start=booked,
                      window=15, duration=30, current_carers=["K002"])]
    week = [DayResult(d) for d in range(7)]
    week[0].assigned = {"V1": ["K001"]}
    week[0].starts = {"V1": planned}
    week[0].routes = {"K001": [Stop("V1", planned, planned + 30, outbound, 0)]}
    week[0].travel_home = {"K001": (home, 0)}
    return p, week


def test_reassignment_exports_small_shift_required_by_availability_and_outbound():
    p, week = _handoff_problem(540, 550, Block(0, 545, 700), outbound=5)
    rep = build_report(p, week)
    assert rep["visits"][0]["new_time_needed"]
    assert rep["visits"][0]["required_time_reasons"] == ["availability and travel home"]
    assert rep["handoff_issues"] == []


def test_return_home_exports_small_earlier_shift():
    p, week = _handoff_problem(600, 590, Block(0, 500, 630), home=10)
    rep = build_report(p, week)
    assert rep["visits"][0]["new_time_needed"]
    assert rep["handoff_issues"] == []


def test_client_overlap_promotes_shifts_on_different_carers():
    p, week = _handoff_problem(540, 550, Block(0, 420, 1200))
    p.visits.append(Visit(id="V2", client_id="C001", day=0, start=570,
                          window=15, duration=30, current_carers=["K002"]))
    week[0].assigned["V2"] = ["K002"]
    week[0].starts["V2"] = 580
    week[0].routes["K002"] = [Stop("V2", 580, 610, 0, 0)]
    # V1's start is required by availability; it then forces V2's start.
    p.carers[0].availability = [Block(0, 550, 1200)]
    rep = build_report(p, week)
    assert rep["visits"][1]["change_class"] == "time_with_change"
    assert "client visits must not overlap" in rep["visits"][1]["required_time_reasons"]
    assert rep["handoff_issues"] == []


def test_irreconcilable_handoff_is_exposed_for_coordinator_review():
    p, week = _handoff_problem(540, 550, Block(0, 560, 700))
    rep = build_report(p, week)
    assert rep["handoff_issues"][0]["reason"] == "availability and travel home"
    assert any("coordinator review" in issue for issue in rep["carers"][0]["issues"])


def test_rest_after_overnight_promotes_next_day_start():
    p, week = _handoff_problem(600, 610, Block(0, 0, 1600))
    p.visits[0].day = 1
    p.carers[0].availability = [Block(0, 0, 1600), Block(1, 0, 1440)]
    p.visits.append(Visit(id="N", client_id="C001", day=0, start=1300, window=0,
                          duration=90, current_carers=["K001"], kind="sleep_in"))
    # End 1390 would not invoke the existing overnight rest rule; end 1450 does.
    p.visits[-1].start = 1360
    week[1] = week[0]
    week[1].day = 1
    week[0] = DayResult(0, assigned={"N": ["K001"]}, starts={"N": 1360},
                        routes={"K001": [Stop("N", 1360, 1450, 0, 0)]})
    p.settings.rest_after_sleep_in_minutes = 600
    rep = build_report(p, week)
    assert rep["visits"][0]["new_time_needed"]
    assert rep["handoff_issues"] == []



def test_deliberate_booked_client_overlap_is_preserved():
    p, week = _handoff_problem(540, 540, Block(0, 420, 1200))
    p.visits.append(Visit(id="V2", client_id="C001", day=0, start=550,
                          window=15, duration=30, current_carers=["K002"]))
    week[0].assigned["V2"] = ["K002"]
    week[0].starts["V2"] = 550
    week[0].routes["K002"] = [Stop("V2", 550, 580, 0, 0)]
    assert build_report(p, week)["handoff_issues"] == []


def test_separate_shifts_use_home_legs_instead_of_direct_route_edge():
    p, week = _handoff_problem(540, 540, Block(0, 500, 580), home=0)
    p.carers[0].availability.append(Block(0, 560, 700))
    p.visits.append(Visit(id="V2", client_id="C001", day=0, start=600,
                          window=15, duration=30, current_carers=["K001"]))
    week[0].assigned["V2"] = ["K001"]
    week[0].starts["V2"] = 600
    # 40 is the second shift's outbound leg, not direct travel after V1.
    week[0].routes["K001"].append(Stop("V2", 600, 630, 40, 0))
    assert build_report(p, week)["handoff_issues"] == []



def test_unfilled_current_allocation_requires_human_review():
    p = _problem(["K001"], 0)
    week = [DayResult(d) for d in range(7)]
    week[0].unfilled["V1"] = "no feasible route"
    rep = build_report(p, week)
    assert rep["handoff_issues"] == [{"visit_ids": ["V1"], "carer_id": "K001",
                                      "day": 0, "reason": "current allocation remains until reviewed"}]
