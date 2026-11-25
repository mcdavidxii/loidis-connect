"""Why a visit is unfilled: busy, travel and days, from made-up problems (no real data)."""

from datetime import date
from types import SimpleNamespace

from loidis_rota.models import Block, Carer, Client, Location, Problem, Visit
from loidis_rota.solver import DayResult, Stop

from loidis_service.result import unfilled_cause

MONDAY = date(2026, 11, 23)
NEAR = Location(50.60, -2.40)
FAR = Location(50.60, -1.90)  # tens of minutes' drive from NEAR
EXPIRY = date(2030, 1, 1)


def _carer(cid, *, days=(0,), max_days=7):
    return Carer(cid, "Region", NEAR, "car", [], "female", 0, 3000, EXPIRY, EXPIRY,
                 [Block(d, 480, 780) for d in days], max_days_week=max_days)


def _setup(carers, visits, stops, *, day=0):
    """stops: {carer id: [(visit id, start, end)]} on `day`; returns (rb, week)."""
    clients = [Client("near", "Region", NEAR, 90, "private"), Client("far", "Region", FAR, 90, "private")]
    problem = Problem(MONDAY, clients, carers, visits)
    week = [DayResult(d) for d in range(7)]
    for cid, items in stops.items():
        week[day].routes[cid] = [Stop(vid, s, e, 0, 0) for vid, s, e in items]
    return SimpleNamespace(problem=problem), week


def _cause(rb, week, target="target", days_of=None):
    return unfilled_cause(rb, target, {}, [], days_of, week=week)


def test_every_eligible_carer_busy_overlapping_is_busy():
    visits = [Visit("target", "near", 0, 560, 15, 30),
              Visit("a1", "near", 0, 520, 0, 120), Visit("b1", "near", 0, 540, 0, 90)]
    rb, week = _setup([_carer("A"), _carer("B")], visits,
                      {"A": [("a1", 520, 640)], "B": [("b1", 540, 630)]})
    cause, text = _cause(rb, week)
    assert cause == "busy"
    assert text == "All 2 carers who could do it are busy with other visits at this time."


def test_gap_that_fits_without_travel_but_not_with_it_is_travel():
    # A is free from 09:15 with zero travel, but the last visit was a long drive away
    visits = [Visit("target", "near", 0, 570, 10, 30), Visit("a1", "far", 0, 500, 0, 55)]
    rb, week = _setup([_carer("A")], visits, {"A": [("a1", 500, 555, )]})
    cause, text = _cause(rb, week)
    assert cause == "travel"
    assert text == ("1 carer(s) are free at this time but cannot reach it in time "
                    "between their other visits (travel).")


def test_next_visit_too_close_for_the_journey_is_travel():
    visits = [Visit("target", "near", 0, 600, 0, 30), Visit("a1", "far", 0, 630, 0, 30)]
    rb, week = _setup([_carer("A")], visits, {"A": [("a1", 630, 660)]})
    assert _cause(rb, week)[0] == "travel"


def test_days_capped_carer_who_would_fit_is_days():
    visits = [Visit("target", "near", 0, 600, 0, 30), Visit("t1", "near", 1, 600, 0, 30)]
    carer = _carer("A", days=(0, 1), max_days=1)
    rb, week = _setup([carer], visits, {})
    cause, text = _cause(rb, week, days_of={"A": {1}})
    assert cause == "days"
    assert text == ("1 carer(s) who could do it are on a day off because they have "
                    "reached their maximum days this week.")


def test_carer_already_working_that_day_is_not_counted_as_open_if_busy():
    # B has reached the maximum days but works Monday and is busy then; A is days-capped and free
    visits = [Visit("target", "near", 0, 560, 15, 30), Visit("b1", "near", 0, 520, 0, 120)]
    a, b = _carer("A", days=(0, 1), max_days=1), _carer("B", days=(0, 1), max_days=1)
    rb, week = _setup([a, b], visits, {"B": [("b1", 520, 640)]})
    cause, text = _cause(rb, week, days_of={"A": {1}, "B": {0}})
    assert cause == "days" and text.startswith("1 carer(s)")


def test_double_up_needs_two_carers_free_at_the_same_time():
    # each is free at a different time inside the window, never together
    visits = [Visit("target", "near", 0, 600, 30, 30, carers_needed=2),
              Visit("a1", "near", 0, 600, 0, 60), Visit("b1", "near", 0, 540, 0, 60)]
    rb, week = _setup([_carer("A"), _carer("B")], visits,
                      {"A": [("a1", 600, 660)], "B": [("b1", 540, 600)]})
    cause, text = _cause(rb, week)
    assert cause == "busy"
    assert text == "All 2 carers who could do it are busy with other visits at this time."


def test_double_up_with_one_carer_cut_off_by_travel_is_travel():
    visits = [Visit("target", "near", 0, 570, 10, 30, carers_needed=2), Visit("a1", "far", 0, 500, 0, 55)]
    rb, week = _setup([_carer("A"), _carer("B")], visits, {"A": [("a1", 500, 555)]})
    cause, text = _cause(rb, week)
    assert cause == "travel"
    assert text.startswith("2 carer(s) are free")


def test_nothing_shown_in_the_plan_falls_back():
    visits = [Visit("target", "near", 0, 600, 0, 30)]
    rb, week = _setup([_carer("A")], visits, {})
    cause, text = _cause(rb, week)
    assert cause == "travel_or_booked"
    assert text.startswith("Carers are busy or too far away")
