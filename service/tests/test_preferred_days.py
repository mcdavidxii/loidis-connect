"""Saved working days as a preference: availability on other days, the days limit, the 48-hour
warning and the setting itself. Made-up data only."""

from datetime import date
from types import SimpleNamespace

import pytest
from loidis_rota.models import Block, Carer, Client, Location, Problem, Visit
from loidis_rota.solver import DayResult, Stop

from loidis_service import fake_data
from loidis_service.bookings import parse_bookings
from loidis_service.build import build
from loidis_service.cll import fetch_api_data
from loidis_service.errors import ServiceError
from loidis_service.result import unfilled_cause, working_days_summary
from loidis_service.schedules import carer_weekdays
from loidis_service.settings_file import DEFAULT_OFF_PATTERN_DAY_PENCE, CarerSettings, SettingsFile

FULL = {"start": "00:00", "end": "23:59"}
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _carer(**kw):
    return CarerSettings(id="k", name="Example", **kw)


# --- the pattern used on a day with no saved hours -------------------------------------------
def test_pattern_is_the_most_common_day_and_ties_go_to_the_earlier_weekday():
    day = [{"start": "08:00", "end": "16:00"}]
    other = [{"start": "10:00", "end": "18:00"}]
    c = _carer(working_hours={"mon": day, "tue": day, "wed": other})
    assert c.pattern_blocks() == [(480, 960)]
    tie = _carer(working_hours={"tue": other, "mon": day})
    assert tie.pattern_blocks() == [(480, 960)]  # Monday comes first
    assert _carer().pattern_blocks() == []


def test_a_day_off_gets_the_pattern_only_when_working_days_are_a_preference():
    c = _carer(working_hours={"mon": [dict(FULL)], "tue": [dict(FULL)]})
    assert c.blocks(3) == [] and c.blocks(3, preferred=False) == []
    assert c.blocks(3, preferred=True) == [(0, 1439)]
    assert c.blocks(0, preferred=True) == [(0, 1439)]  # a saved day is unchanged


def test_through_midnight_rule_applies_on_days_that_use_the_pattern():
    c = _carer(working_hours={"mon": [dict(FULL)]})
    assert c.blocks_through_midnight(0) == [(0, 1439)]  # fixed: Tuesday is off
    assert c.blocks_through_midnight(0, preferred=True) == [(0, 1440 + 1439)]
    assert c.blocks_through_midnight(5, preferred=True) == [(0, 1440 + 1439)]  # Saturday into Sunday
    assert c.blocks_through_midnight(6, preferred=True) == [(0, 1440 + 1439)]  # Sunday into Monday
    assert c.blocks_through_midnight(5, next_day_ok=False, preferred=True) == [(0, 1439)]


# --- the settings --------------------------------------------------------------------------
def test_working_days_settings_default_and_validation():
    s = SettingsFile.from_dict({"version": 2})
    assert s.agency["working_days_mode"] == "preferred"
    assert s.agency["off_pattern_day_pence"] == DEFAULT_OFF_PATTERN_DAY_PENCE
    assert SettingsFile.from_dict({"version": 2, "agency": {"working_days_mode": "fixed"}}).agency["working_days_mode"] == "fixed"
    for bad in ({"working_days_mode": "sometimes"}, {"off_pattern_day_pence": -1}, {"off_pattern_day_pence": True}):
        with pytest.raises(ServiceError):
            SettingsFile.from_dict({"version": 2, "agency": bad})


def test_days_a_week_limit_up_to_seven_is_kept():
    s = SettingsFile.from_dict({"version": 2, "carers": [
        {"id": "a", "max_days_week": 6}, {"id": "b", "max_days_week": 8}, {"id": "c"}]})
    assert [c.max_days_week for c in s.carers] == [6, None, None]


# --- the build ----------------------------------------------------------------------------------
def _built(files, mode, hours):
    d = dict(files["settings_dict"])
    d["agency"] = {**d["agency"], "working_days_mode": mode}
    d["carers"] = [dict(c) for c in d["carers"]]
    k = next(c for c in d["carers"] if c["id"] == "K013")
    k["working_hours"] = hours
    k["available_any_time"] = False
    k["max_days_week"] = 6
    s = SettingsFile.from_dict(d)
    rows = parse_bookings(files["bookings"])[0]
    b = build(rows, fetch_api_data(), s, "new", 0, {}, None)
    return next(rb.problem.carer_by_id["K013"] for rb in b.regions if "K013" in rb.problem.carer_by_id), b


def test_build_gives_off_days_the_pattern_in_preferred_mode_and_not_in_fixed(files):
    hours = {"mon": [dict(FULL)], "tue": [dict(FULL)]}
    fixed, _ = _built(files, "fixed", hours)
    assert {b.day for b in fixed.availability} == {0, 1}
    assert not any(b.off_pattern for b in fixed.availability)
    preferred, b = _built(files, "preferred", hours)
    assert {x.day for x in preferred.availability} == set(range(7))
    assert {x.day for x in preferred.availability if x.off_pattern} == {2, 3, 4, 5, 6}
    assert preferred.max_days_week == 6
    assert all(rb.problem.settings.off_pattern_day_pence == DEFAULT_OFF_PATTERN_DAY_PENCE for rb in b.regions)
    assert b.working_days_mode == "preferred"
    f, bf = _built(files, "fixed", hours)
    assert all(rb.problem.settings.off_pattern_day_pence == 0 for rb in bf.regions)


# --- reporting -----------------------------------------------------------------------------------
def _problem(carers, visits):
    clients = [Client("c", "Region", Location(50.6, -2.4), 0, "private")]
    return Problem(date(2026, 11, 23), clients, carers, visits)


def _carer_engine(cid, blocks, max_minutes=4000):
    return Carer(cid, "Region", Location(50.6, -2.4), "car", [], "female", 0, max_minutes,
                 date(2030, 1, 1), date(2030, 1, 1), blocks)


def test_summary_counts_off_pattern_carer_days_and_carers_over_48_hours():
    a = _carer_engine("A", [Block(0, 0, 1440), Block(1, 0, 1440, off_pattern=True)])
    visits = [Visit(f"v{d}", "c", d, 480, 0, 600) for d in (0, 1)] + [Visit("w", "c", 1, 1100, 0, 600)]
    problem = _problem([a], visits)
    week = [DayResult(d) for d in range(7)]
    week[0].routes["A"] = [Stop("v0", 480, 1080, 0, 0)]
    week[1].routes["A"] = [Stop("v1", 480, 1080, 0, 0)]
    week2 = [DayResult(d) for d in range(7)]
    for d, r in enumerate(week):
        week2[d] = r
    # 20 h so far; add three more 10-hour days to pass 48 h
    for d in (2, 3, 4):
        problem.visits.append(Visit(f"x{d}", "c", d, 480, 0, 600))
        problem.visit_by_id[f"x{d}"] = problem.visits[-1]
        problem.carers[0].availability.append(Block(d, 0, 1440))
        week2[d].routes["A"] = [Stop(f"x{d}", 480, 1080, 0, 0)]
    build_ = SimpleNamespace(regions=[SimpleNamespace(name="R", problem=problem)], working_days_mode="preferred")
    out = working_days_summary(build_, {"R": week2})
    assert out["off_pattern_carer_days"] == 1
    assert out["off_pattern_carers"] == [{"carer_id": "A", "days": [1]}]
    assert out["carers_over_48_hours"] == [{"carer_id": "A", "hours": 50.0}]


def test_hours_cause_is_not_reported_when_the_carer_has_an_off_pattern_block():
    near = Location(50.6, -2.4)
    carers = [_carer_engine("A", [Block(0, 480, 780, off_pattern=True)])]
    visits = [Visit("target", "c", 0, 560, 15, 30), Visit("a1", "c", 0, 520, 0, 120)]
    problem = _problem(carers, visits)
    problem.clients[0].location = near
    week = [DayResult(d) for d in range(7)]
    week[0].routes["A"] = [Stop("a1", 520, 640, 0, 0)]
    cause, _ = unfilled_cause(SimpleNamespace(problem=problem), "target", {}, [], None, week=week)
    assert cause == "busy"


def test_carer_weekdays_reports_the_most_days_worked_in_one_week():
    # CarerSettings need a name match: made-up names from the fake data
    s = SettingsFile.from_json(fake_data_settings_json())
    rows = parse_bookings(fake_data.bookings_csv().encode())[0]
    out, _ = carer_weekdays([b for b in rows if not b.cancelled], s)
    assert out and all(1 <= e["max_days_in_a_week"] <= 7 for e in out)
    assert all(e["max_days_in_a_week"] <= len(e["weekday_weeks"]) for e in out)


def fake_data_settings_json():
    import json
    return json.dumps(fake_data.settings_dict(all_matches=True))
