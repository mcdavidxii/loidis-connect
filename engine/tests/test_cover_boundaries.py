"""Synthetic sickness-cover boundary regressions; no imported care records."""

from datetime import date

import pytest

from loidis_rota.models import Block, Carer, Client, Location, Problem, Visit
from loidis_rota.solver import DayResult, Pin, Stop, cover_absence, solve_day


def problem_with(visits, blocks):
    home = Location(50.61, -2.45)
    carers = [
        Carer(cid, "test", home, "car", [], "female", 3000, 6000,
              date(2028, 1, 1), date(2028, 1, 1), availability=availability)
        for cid, availability in blocks.items()
    ]
    clients = [Client(cid, "test", home, 3000, "private")
               for cid in sorted({v.client_id for v in visits})]
    return Problem(date(2026, 11, 16), clients, carers, visits)


def assigned_day(day, visit, cid):
    return DayResult(day, {visit.id: [cid]}, {visit.id: visit.start}, routes={
        cid: [Stop(visit.id, visit.start, visit.start + visit.duration, 0, 0.0)]})


@pytest.mark.parametrize(("next_start", "travel"), [(720, 0), (1080, 10)])
def test_cover_respects_untouched_next_day_rest(next_start, travel):
    night = Visit("night", "a", 0, 1320, 0, 540, kind="sleep_in")
    tomorrow = Visit("tomorrow", "b", 1, next_start, 0, 30)
    problem = problem_with([night, tomorrow], {
        "absent": [Block(0, 1320, 1860)],
        "backup": [Block(0, 1320, 1860), Block(1, next_start - travel, next_start + 120)],
    })
    week = [DayResult(d) for d in range(7)]
    week[0] = assigned_day(0, night, "absent")
    week[1] = assigned_day(1, tomorrow, "backup")
    week[1].routes["backup"][0].travel_before = travel
    after, summary = cover_absence(problem, week, 0, "absent", seconds=1)
    assert "night" not in after.assigned
    assert summary["still_unfilled"][0]["visit_id"] == "night"
    assert week[1].starts == {"tomorrow": next_start}


def test_cover_can_use_an_earlier_start_to_preserve_next_day_rest():
    night = Visit("night", "a", 0, 1325, 5, 540, kind="sleep_in")
    tomorrow = Visit("tomorrow", "b", 1, 1085, 0, 30)
    problem = problem_with([night, tomorrow], {
        "absent": [Block(0, 1320, 1900)],
        "backup": [Block(0, 1320, 1900), Block(1, 1080, 1200)],
    })
    week = [DayResult(d) for d in range(7)]
    week[0] = assigned_day(0, night, "absent")
    week[1] = assigned_day(1, tomorrow, "backup")
    week[1].routes["backup"][0].travel_before = 5

    after, _ = cover_absence(problem, week, 0, "absent", seconds=1)

    assert after.assigned == {"night": ["backup"]}
    assert after.starts == {"night": 1320}


def test_pins_intersect_original_windows_and_keep_client_order():
    early = Visit("early", "a", 0, 600, 0, 30)
    late = Visit("late", "a", 0, 630, 30, 30)
    problem = problem_with([early, late], {
        "one": [Block(0, 500, 800)], "two": [Block(0, 500, 800)],
    })
    result = solve_day(problem, 0, {}, seconds=1, pins={
        "early": Pin(["one"], 600, 10, required=True),
        "late": Pin(["two"], 620, 30, required=True),
    })
    assert result.starts["early"] == 600
    assert result.starts["late"] >= 630


def test_unaffected_assignment_is_not_sacrificed_for_cover():
    kept = Visit("kept", "a", 0, 600, 0, 60)
    lost = Visit("lost", "b", 0, 600, 0, 60)
    problem = problem_with([kept, lost], {
        "absent": [Block(0, 500, 800)], "backup": [Block(0, 500, 800)],
    })
    week = [DayResult(d) for d in range(7)]
    week[0] = assigned_day(0, kept, "backup")
    week[0].assigned["lost"] = ["absent"]
    week[0].starts["lost"] = 600
    week[0].routes["absent"] = [Stop("lost", 600, 660, 0, 0.0)]
    result, _ = cover_absence(problem, week, 0, "absent", seconds=1)
    assert result.assigned == {"kept": ["backup"]}


def test_invalid_protected_assignment_fails_explicitly():
    visit = Visit("kept", "a", 0, 600, 0, 60)
    problem = problem_with([visit], {"backup": [Block(0, 700, 800)]})
    with pytest.raises(RuntimeError, match="preserve"):
        solve_day(problem, 0, {}, seconds=1,
                  pins={"kept": Pin(["backup"], 600, required=True)})
