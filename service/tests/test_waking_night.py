"""A visit that starts late and ends after midnight (a waking night) needs a block that runs
through midnight. Made-up data only."""

from datetime import date

from loidis_rota.models import Block, Carer, Client, Location, Problem, Visit
from loidis_rota.solver import solve_week

from loidis_service.build import _next_day_ok
from loidis_service.preflight import _intervals
from loidis_service.settings_file import CarerSettings, SettingsFile

MONDAY = date(2026, 11, 23)
HOME = Location(50.6, -2.4)
FULL = {"start": "00:00", "end": "23:59"}
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _settings(days_on, **kw):
    return CarerSettings(id="k", name="Example", working_hours={d: [dict(FULL)] for d in days_on}, **kw)


def _problem(carer_settings, visits, day_ok=lambda d: True):
    """Blocks built the way build.py does it, from the saved hours."""
    blocks = []
    for d in range(7):
        blocks += [Block(d, s, e) for s, e in carer_settings.blocks_through_midnight(d, day_ok(d + 1))]
    carer = Carer("k", "area", HOME, "car", [], "female", 0, 60 * 60, date(2030, 1, 1), date(2030, 1, 1), blocks)
    return Problem(MONDAY, [Client("c", "area", HOME, 0, "private")], [carer], visits)


def _night(day, vid="night"):
    return Visit(vid, "c", day, 22 * 60, 0, 9 * 60)  # 22:00 for 9 hours


def test_blocks_run_through_midnight_only_into_an_available_next_day():
    s = _settings(["mon", "tue"])
    assert s.blocks(0) == [(0, 1439)]
    assert s.blocks_through_midnight(0) == [(0, 1440 + 1439)]  # Mon -> Tue
    assert s.blocks_through_midnight(1) == [(0, 1439)]  # Tue -> Wed is off
    assert s.blocks_through_midnight(0, next_day_ok=False) == [(0, 1439)]


def test_sunday_uses_mondays_pattern():
    s = CarerSettings(id="k", name="E", working_hours={
        "sun": [dict(FULL)], "mon": [{"start": "00:00", "end": "07:00"}]})
    assert s.blocks_through_midnight(6) == [(0, 1440 + 420)]
    assert s.blocks_through_midnight(0) == [(0, 420)]
    # no Monday block starting at 00:00: no extension
    s2 = CarerSettings(id="k", name="E", working_hours={"sun": [dict(FULL)], "mon": [{"start": "08:00", "end": "17:00"}]})
    assert s2.blocks_through_midnight(6) == [(0, 1439)]


def test_mid_day_block_and_contract_dates_are_not_extended():
    s = CarerSettings(id="k", name="E", working_hours={
        "mon": [{"start": "08:00", "end": "17:00"}], "tue": [dict(FULL)]})
    assert s.blocks_through_midnight(0) == [(480, 1020)]
    assert not _next_day_ok(_settings(["mon"], contract_finish_date=MONDAY), date(2026, 11, 24), False)
    assert _next_day_ok(_settings(["mon"]), date(2026, 11, 24), False)
    assert not _next_day_ok(_settings(["mon"]), date(2026, 11, 24), True)  # leave / other region


def test_waking_night_is_filled_by_a_carer_available_both_days():
    p = _problem(_settings(["mon", "tue"]), [_night(0)])
    week = solve_week(p, seconds_per_day=2)
    assert week[0].assigned == {"night": ["k"]}
    assert not week[0].unfilled


def test_waking_night_not_filled_when_next_day_is_off():
    p = _problem(_settings(["mon"]), [_night(0)])
    week = solve_week(p, seconds_per_day=2)
    assert set(week[0].unfilled) == {"night"}


def test_sunday_night_filled_from_mondays_availability():
    p = _problem(_settings(["sun", "mon"]), [_night(6)])
    week = solve_week(p, seconds_per_day=2)
    assert week[6].assigned == {"night": ["k"]}


def test_carer_on_a_waking_night_is_not_planned_for_an_overlapping_morning_visit():
    # night Mon 22:00-07:00; Tue 05:00 overlaps it, Tue 12:00 is inside the rest period (to 18:00)
    visits = [_night(0), Visit("early", "c", 1, 5 * 60, 0, 30), Visit("noon", "c", 1, 12 * 60, 0, 30),
              Visit("evening", "c", 1, 19 * 60, 0, 30)]
    week = solve_week(_problem(_settings(["mon", "tue"]), visits), seconds_per_day=2)
    assert week[0].assigned == {"night": ["k"]}
    assert set(week[1].unfilled) == {"early", "noon"}
    assert week[1].assigned == {"evening": ["k"]}


def test_weekly_minutes_count_the_whole_night_once():
    p = _problem(_settings(["mon", "tue"]), [_night(0)])
    week = solve_week(p, seconds_per_day=2)
    stops = week[0].routes["k"]
    assert sum(p.counted_minutes(p.visit_by_id[st.visit_id]) for st in stops) == 540
    assert not week[1].routes.get("k")


def test_a_late_day_visit_cannot_run_past_midnight_unless_the_next_day_allows_it():
    long_visit = Visit("late", "c", 0, 22 * 60, 0, 180)  # 22:00-01:00
    assert set(solve_week(_problem(_settings(["mon"]), [long_visit]), 2)[0].unfilled) == {"late"}
    assert solve_week(_problem(_settings(["mon", "tue"]), [long_visit]), 2)[0].assigned == {"late": ["k"]}


def test_preflight_does_not_flag_a_waking_night_for_a_carer_available_both_days():
    s = _settings(["mon", "tue"])
    assert any(a <= 22 * 60 and 22 * 60 + 540 <= b for a, b in _intervals(s, 0, date(2026, 11, 23)))
    mon_only = _settings(["mon"])
    assert not any(a <= 22 * 60 and 22 * 60 + 540 <= b for a, b in _intervals(mon_only, 0, date(2026, 11, 23)))


def test_cause_stays_hours_when_next_day_is_off():
    from types import SimpleNamespace

    from loidis_service.result import unfilled_cause
    p = _problem(_settings(["mon"]), [_night(0)])
    week = solve_week(p, seconds_per_day=2)
    assert unfilled_cause(SimpleNamespace(problem=p), "night", {}, [], None, week=week)[0] == "hours"
