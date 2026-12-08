"""late_window: a never-late visit (morning, tea, bed) is never planned after its booked start,
but may start earlier on the time step. All fixtures are made up."""
from datetime import date

from loidis_rota.models import Block, Carer, Client, Location, Problem, Settings, Visit
from loidis_rota.report import build_report
from loidis_rota.solver import Pin, solve_day, solve_improve_week, solve_week

MON = date(2026, 11, 16)


def _problem(visits, carers=1, step=15, **settings):
    home = Location(50.61, -2.45)
    people = [
        Carer(id=f"K{i}", area="Weymouth", home=home, travel_mode="car", skills=[],
              gender="female", contracted_minutes_week=0, max_minutes_week=3000,
              dbs_expiry=date(2028, 1, 1), training_expiry=date(2028, 1, 1),
              availability=[Block(d, 7 * 60, 20 * 60) for d in range(7)])
        for i in range(carers)
    ]
    client = Client(id="C001", area="Weymouth", location=Location(50.612, -2.452),
                    commissioned_minutes_week=0, funder="council")
    return Problem(MON, [client], people, visits, settings=Settings(
        shift_pence_per_min=10, time_step_minutes=step, **settings))


def _v(vid, start, window, duration=60, **kw):
    return Visit(id=vid, client_id="C001", day=0, start=start, window=window, duration=duration, **kw)


def test_latest_and_earliest():
    v = _v("V", 600, 15, late_window=0)
    assert (v.earliest, v.latest, v.may_be_late) == (585, 600, False)
    assert _v("V", 600, 15).latest == 615
    assert _v("V", 600, 15, late_window=5).latest == 605
    assert _v("V", 600, 15, late_window=30).latest == 615  # never beyond window
    assert _v("V", 600, 0, late_window=0).earliest == 600


# V1 (time-critical) runs 10:00-11:00, so V2 (booked 10:30) cannot start before 11:00 on one
# carer: a symmetric visit moves later, a never-late visit cannot and is left unfilled.
def test_never_late_is_never_after_booked_start():
    day = solve_week(_problem([_v("V1", 600, 0), _v("V2", 630, 30, late_window=0)]), seconds_per_day=2)[0]
    assert "V2" in day.unfilled and "V2" not in day.starts
    day = solve_week(_problem([_v("V1", 600, 0), _v("V2", 630, 30)]), seconds_per_day=2)[0]
    assert day.starts["V2"] > 630


def test_never_late_may_start_earlier_on_the_grid():
    # V1 is time-critical 10:30-11:30; V2 booked 10:30 can only fit by finishing before: 09:30 start
    visits = [_v("V1", 630, 0), _v("V2", 630, 60, late_window=0)]
    day = solve_week(_problem(visits), seconds_per_day=2)[0]
    assert set(day.assigned) == {"V1", "V2"}
    assert day.starts["V2"] == 630 - 60  # earliest allowed, on the grid


def test_late_allowance_still_applies_to_ordinary_visits_in_same_problem():
    visits = [_v("V1", 600, 0, 52), _v("N", 600, 15, 30, late_window=0), _v("V2", 540, 15, 40)]
    p = _problem(visits, carers=2, late_arrival_minutes=15)
    day = solve_week(p, seconds_per_day=2)[0]
    assert day.starts["N"] <= 600  # never late
    assert p.visit_by_id["V2"].latest == 555 and p.visit_by_id["N"].latest == 600


def test_double_up_never_late():
    visits = [_v("V1", 600, 0, 60), _v("D", 630, 30, 30, carers_needed=2, late_window=0)]
    p = _problem(visits, carers=3)
    day = solve_week(p, seconds_per_day=2)[0]
    assert len(day.assigned["D"]) == 2 and day.starts["D"] <= 630


def test_improve_pin_later_than_booked_never_late_keeps_pin_time():
    # the coordinator's rota has the visit at 10:10 although booked 10:00: range must not be empty
    v = _v("V", 600, 15, 30, late_window=0, current_carers=["K0"])
    p = _problem([v])
    pins = {"V": Pin(["K0"], 610, 0, prefer_booked_start=True)}
    day = solve_day(p, 0, {}, seconds=2, pins=pins)
    assert day.assigned == {"V": ["K0"]}
    assert day.starts["V"] == 610
    item = {i["id"]: i for i in build_report(p, [day] + [solve_day(p, d, {}, seconds=1) for d in range(1, 7)],
                                              improve=True)["visits"]}["V"]
    assert item["late_minutes"] == 0 and item["time_changed"]


def test_improve_pin_tolerance_still_moves_earlier():
    v = _v("V", 600, 15, 30, late_window=0, current_carers=["K0"])
    p = _problem([v])
    week, _ = solve_improve_week(p, 2)
    assert week[0].assigned == {"V": ["K0"]} and week[0].starts["V"] <= 600


def test_round_trip():
    p = _problem([_v("V", 600, 15, late_window=0), _v("W", 700, 15)])
    q = Problem.from_dict(p.to_dict())
    assert [v.late_window for v in q.visits] == [0, None]
    d = p.to_dict()
    del d["visits"][0]["late_window"]
    assert Problem.from_dict(d).visits[0].late_window is None
