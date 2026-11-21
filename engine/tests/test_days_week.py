"""Days-a-week limit: a carer is not given visits on more days than max_days_week (made-up data)."""

from dataclasses import replace
from datetime import date

import pytest

from loidis_rota.models import Block, Carer, Client, Location, Problem, Visit
from loidis_rota.solver import solve_week

WEEK = date(2026, 11, 16)  # a Monday
HOME = Location(50.61, -2.45)
CLIENT = Client(id="C1", area="Weymouth", location=Location(50.612, -2.452),
                commissioned_minutes_week=0, funder="council")


def _carer(max_days):
    return Carer(
        id="K1", area="Weymouth", home=HOME, travel_mode="car", skills=[], gender="female",
        contracted_minutes_week=0, max_minutes_week=3000,
        dbs_expiry=date(2028, 1, 1), training_expiry=date(2028, 1, 1),
        availability=[Block(d, 420, 1200) for d in range(7)], max_days_week=max_days,
    )


def _visits():
    return [Visit(id=f"V{d}", client_id="C1", day=d, start=600, window=30, duration=60) for d in range(7)]


def _days_worked(week):
    return sum(1 for res in week if res.routes.get("K1"))


def test_carer_works_at_most_max_days_and_the_rest_stay_unfilled():
    week = solve_week(Problem(WEEK, [CLIENT], [_carer(5)], _visits()), seconds_per_day=1)
    assert _days_worked(week) == 5
    assert sum(len(res.unfilled) for res in week) == 2  # left for the coordinator to review


def test_default_seven_days_keeps_the_old_behaviour():
    week = solve_week(Problem(WEEK, [CLIENT], [_carer(7)], _visits()), seconds_per_day=1)
    assert _days_worked(week) == 7


def test_max_days_round_trips_through_problem_json():
    p = Problem(WEEK, [CLIENT], [_carer(5)], _visits())
    assert Problem.from_dict(p.to_dict()).carers[0].max_days_week == 5


@pytest.mark.parametrize(("max_days", "max_minutes"), [(1, 3000), (7, 60)])
def test_weekly_capacity_is_kept_for_visit_only_specialist_can_do(max_days, max_minutes):
    specialist = replace(
        _carer(max_days), skills=["specialist"], max_minutes_week=max_minutes,
        availability=[Block(0, 480, 720), Block(5, 480, 720)],
    )
    other = replace(_carer(7), id="K2", availability=[Block(0, 480, 720)])
    client = replace(CLIENT, location=HOME, recent_carers=[specialist.id])
    monday = Visit("monday", client.id, 0, 540, 0, 60)
    saturday = Visit("saturday", client.id, 5, 540, 0, 60, required_skills=["specialist"])
    progress = []

    week = solve_week(
        Problem(WEEK, [client], [specialist, other], [monday, saturday]),
        seconds_per_day=1, progress=lambda day, _: progress.append(day),
    )

    assert week[0].assigned == {monday.id: [other.id]}
    assert week[5].assigned == {saturday.id: [specialist.id]}
    assert progress == list(range(7))


def test_capacity_retry_preserves_existing_coverage_when_it_only_moves_the_gap():
    carer = replace(_carer(1), availability=[Block(0, 480, 720), Block(5, 480, 720)])
    monday = Visit("monday", CLIENT.id, 0, 540, 0, 60)
    saturday = Visit("saturday", CLIENT.id, 5, 540, 0, 60)

    week = solve_week(Problem(WEEK, [CLIENT], [carer], [monday, saturday]), seconds_per_day=1)

    assert week[0].assigned == {monday.id: [carer.id]}
    assert saturday.id in week[5].unfilled
