"""time_step_minutes: a moved visit starts on the time step; the booked start is always allowed.
All fixtures are made up."""
from dataclasses import replace
from datetime import date

from loidis_rota.models import Block, Carer, Client, Location, Problem, Settings, Visit
from loidis_rota import solver
from loidis_rota.solver import Pin, solve_day, solve_improve_week, solve_week
from loidis_rota.travel import MODES

MON = date(2026, 11, 16)


def _problem(visits, step, carers=1, shift_cost=10, blocks=None):
    home = Location(50.61, -2.45)
    people = [
        Carer(id=f"K{i}", area="Weymouth", home=home, travel_mode="car", skills=[],
              gender="female", contracted_minutes_week=0, max_minutes_week=3000,
              dbs_expiry=date(2028, 1, 1), training_expiry=date(2028, 1, 1),
              availability=blocks or [Block(d, 7 * 60, 20 * 60) for d in range(7)])
        for i in range(carers)
    ]
    client = Client(id="C001", area="Weymouth", location=Location(50.612, -2.452),
                    commissioned_minutes_week=0, funder="council")
    return Problem(MON, [client], people, visits,
                   settings=Settings(shift_pence_per_min=shift_cost, time_step_minutes=step))


def _v(vid, start, window, duration=60, **kw):
    return Visit(id=vid, client_id="C001", day=0, start=start, window=window, duration=duration, **kw)


# V1 (time-critical) runs 10:00-10:52, so V2 (booked 10:30, +-30) cannot start before 10:52.
def _forced_move(step):
    return _problem([_v("V1", 600, 0, 52), _v("V2", 630, 30)], step)


def test_step_one_keeps_minute_precision():
    start = solve_week(_forced_move(1), seconds_per_day=2)[0].starts["V2"]
    assert 10 * 60 + 52 <= start < 11 * 60


def test_step_fifteen_lands_on_the_grid():
    week = solve_week(_forced_move(15), seconds_per_day=2)
    assert set(week[0].assigned) == {"V1", "V2"}
    assert week[0].starts["V2"] == 11 * 60
    assert week[0].starts["V1"] == 600


def test_every_moved_start_is_on_the_grid_and_unmoved_off_grid_stays():
    visits = [_v("V1", 600, 0, 52), _v("V2", 630, 30),
              _v("OFF", 14 * 60 + 10, 30, 30)]  # booked 14:10, nothing forces it to move
    day = solve_week(_problem(visits, 15), seconds_per_day=2)[0]
    assert day.starts["OFF"] == 14 * 60 + 10
    for vid, start in day.starts.items():
        booked = next(v for v in visits if v.id == vid).start
        assert start == booked or start % 15 == 0


def test_time_critical_never_moves_even_off_grid():
    visits = [_v("V1", 7 * 60 + 7, 0, 30), _v("V2", 9 * 60, 30, 30)]
    day = solve_week(_problem(visits, 30), seconds_per_day=2)[0]
    assert day.starts["V1"] == 7 * 60 + 7


def test_double_up_moved_keeps_both_carers_on_one_grid_start():
    visits = [_v("V1", 600, 0, 52), _v("D", 630, 30, carers_needed=2)]
    day = solve_week(_problem(visits, 15, carers=2), seconds_per_day=3)[0]
    assert len(day.assigned["D"]) == 2
    starts = {st.start for route in day.routes.values() for st in route if st.visit_id == "D"}
    assert starts == {11 * 60}


def test_improve_validation_keeps_coordinator_chain_at_booked_starts():
    visits = [_v("A", 7 * 60 + 10, 30, 30, current_carers=["K0"]),
              _v("B", 8 * 60 + 5, 30, 30, current_carers=["K0"])]
    week, baseline = solve_improve_week(_problem(visits, 15), 2)
    assert baseline[0].starts == {"A": 430, "B": 485}
    assert week[0].starts == {"A": 430, "B": 485}


def test_setting_round_trips_and_old_files_default_to_one():
    p = _problem([_v("V1", 600, 0)], 15)
    assert Problem.from_dict(p.to_dict()).settings.time_step_minutes == 15
    old = p.to_dict()
    del old["settings"]["time_step_minutes"]
    assert Problem.from_dict(old).settings.time_step_minutes == 1
    assert replace(Settings()).time_step_minutes == 1


# --- fill-safe fallback: the grid never costs a visit -----------------------------------------
# One carer, two blocks: 07:00-09:00 and 09:45-11:55 (plus the car overhead's extra minutes beyond 1, so
# the trip home after V2 still fits as it did when the overhead was 1 minute). V1 (time-critical, 10:00-10:52) leaves V2
# (booked 10:30, +-30, an hour long) only 10:52-11:00 as a start. The next grid time, 11:00, would
# end at 12:00, after the carer finishes, so on the grid alone V2 cannot be covered.
# V4 (08:00-08:20) pushes V3 (booked 08:10, +-60, half an hour) to 08:20 or later: grid 08:30.
def _gap_problem(step):
    blocks = [Block(0, 7 * 60, 9 * 60), Block(0, 9 * 60 + 45, 11 * 60 + 55 + MODES["car"][1] - 1)]
    visits = [_v("V1", 600, 0, 52), _v("V2", 630, 30), _v("V3", 490, 60, 30), _v("V4", 480, 0, 20)]
    return _problem(visits, step, blocks=blocks)


def test_minute_precision_fills_what_the_grid_cannot():
    assert set(solve_week(_gap_problem(1), seconds_per_day=2)[0].assigned) == {"V1", "V2", "V3", "V4"}
    # without the fallback the grid solve alone leaves V2 unfilled
    grid_only, _ = solver._solve_day_once(_gap_problem(15), 0, {}, 2)
    assert "V2" in grid_only.unfilled and not grid_only.off_grid


def test_fallback_fills_the_gap_and_only_that_visit_is_off_grid():
    day = solve_week(_gap_problem(15), seconds_per_day=4)[0]
    assert set(day.assigned) == {"V1", "V2", "V3", "V4"} and not day.unfilled
    assert day.off_grid == {"V2"}
    assert 10 * 60 + 52 <= day.starts["V2"] <= 11 * 60 - 1 and day.starts["V2"] % 15
    for vid in ("V1", "V3", "V4"):  # the rest keep the grid (V1 and V4 are time-critical)
        assert day.starts[vid] % 15 == 0 or vid == "V1" and day.starts[vid] == 600


def test_no_gaps_means_no_second_solve_and_everything_on_the_grid(monkeypatch):
    calls = []
    real = solver._solve_day_once
    monkeypatch.setattr(solver, "_solve_day_once", lambda *a, **k: calls.append(1) or real(*a, **k))
    day = solve_day(_problem([_v("V1", 600, 0, 52), _v("V2", 630, 30)], 15), 0, {}, 2)
    assert len(calls) == 1 and not day.unfilled and not day.off_grid
    assert day.starts["V2"] % 15 == 0


def test_step_one_never_runs_the_fallback(monkeypatch):
    calls = []
    real = solver._solve_day_once
    monkeypatch.setattr(solver, "_solve_day_once", lambda *a, **k: calls.append(1) or real(*a, **k))
    solve_day(_gap_problem(1), 0, {}, 2)
    assert len(calls) == 1


def test_fallback_respects_required_visits_and_pins():
    problem = _gap_problem(15)
    pin = Pin(["K0"], 480, tolerance=0, required=True)
    day = solve_day(problem, 0, {}, 4, pins={"V4": pin}, required_visits={"V3"})
    assert day.starts["V4"] == 480 and day.assigned["V4"] == ["K0"]
    assert "V3" in day.assigned and set(day.assigned) == {"V1", "V2", "V3", "V4"}
    assert day.off_grid == {"V2"}
