"""Late arrivals on back-to-back visits: setting, reporting, summary and exports. Made-up data."""
import json
from datetime import date
from types import SimpleNamespace

import pytest

from loidis_rota.models import Block, Carer, Client, Location, Problem, Settings, Visit
from loidis_rota.solver import DayResult, Stop
from loidis_service.build import Build, RegionBuild, VisitMeta
from loidis_service.result import allocation_csv, build_result, changes_csv, entry_csv, notes_csv
from loidis_service.errors import ServiceError
from loidis_service.settings_file import DEFAULT_AGENCY, SettingsFile


def _result(allowance=10, late=8, window=30, same_carer=True):
    day = date(2026, 11, 16)
    loc = Location(50.6, -2.4)
    mk = lambda cid: Carer(id=cid, area="W", home=loc, travel_mode="car", skills=[], gender="female",
                           contracted_minutes_week=0, max_minutes_week=3000, dbs_expiry=date(2028, 1, 1),
                           training_expiry=date(2028, 1, 1), availability=[Block(0, 0, 1440)])
    client = Client(id="C1", area="W", location=loc, commissioned_minutes_week=120, funder="council")
    visits = [Visit(id="V0", client_id="C1", day=0, start=540, duration=60, window=window, current_carers=["K1"]),
              Visit(id="V1", client_id="C1", day=0, start=600, duration=60, window=window,
                    current_carers=["K1"] if same_carer else ["K2"])]
    problem = Problem(day, [client], [mk("K1"), mk("K2")], visits,
                      settings=Settings(arrival_tolerance_minutes=15, late_arrival_minutes=allowance))
    meta = {v.id: VisitMeta(SimpleNamespace(booking_id=v.id, generated=False, day=day,
                                          booking_type="Care"), False, None) for v in visits}
    rb = RegionBuild("W", problem, meta, {"C1": "SYN-1"}, {"K1": "Synthetic One", "K2": "Synthetic Two"},
                     {v.id: list(v.current_carers) for v in visits}, set(), {})
    week = [DayResult(d) for d in range(7)]
    week[0].assigned = {"V0": ["K1"], "V1": ["K1"]}
    starts = {"V0": 540, "V1": 600 + late}
    week[0].starts = starts
    week[0].routes = {"K1": [Stop("V0", 540, 600, 0, 0), Stop("V1", 600 + late, 660 + late, late, 0)]}
    return build_result(Build(day, [rb], [], 1, "improve"), {"W": week}, 1000)


def test_small_late_start_is_a_late_arrival_not_a_new_time():
    r = _result(late=8)
    v = r["teams"]["W"]["visits"][1]
    assert v["change_class"] == "late_arrival" and v["late_minutes"] == 8
    assert r["changes"] == [] and not v["route_time_required"]
    (note,) = r["time_notes"]
    assert note["kind"] == "late_arrival" and "Arrives 8 min late" in note["reason"]
    assert "arrives 8 min late – no edit needed" in notes_csv(r)
    assert changes_csv(r).count("\n") <= 1  # header only: nothing to enter


def test_late_arrival_summary_counts_per_carer_day():
    r = _result(late=8)
    la = r["late_arrivals"]
    assert (la["total"], la["max_minutes"], la["carer_days"], la["max_per_carer_day"]) == (1, 8, 1, 1)
    assert la["by_carer_day"][0]["date"] == "2026-11-16" and la["by_carer_day"][0]["total_minutes"] == 8
    assert r["change_summary"]["late_arrivals"] == 1
    assert "Arrives 8 min late" in entry_csv(r, "client")
    assert "arrives 8 min late" in allocation_csv(r)


def test_lateness_beyond_the_allowance_is_a_normal_time_change():
    r = _result(late=12)
    v = r["teams"]["W"]["visits"][1]
    assert v["late_minutes"] == 0 and v["change_class"] != "late_arrival"
    assert r["late_arrivals"]["total"] == 0


def test_time_critical_and_zero_allowance_never_report_late():
    assert _result(window=0)["late_arrivals"]["total"] == 0
    assert _result(allowance=0)["late_arrivals"]["total"] == 0


def test_late_arrival_when_the_carer_changes_is_listed_but_needs_no_time_edit():
    r = _result(late=8, same_carer=False)
    # the plan gives V1 to K1 (was K2) and it starts 8 min late
    (change,) = r["changes"]
    assert change["new_time_needed"] is False and change["new_start"] is None
    assert [n["kind"] for n in r["time_notes"]] == ["late_arrival"]


def test_setting_default_validation_and_engine_mapping():
    assert DEFAULT_AGENCY["late_arrival_minutes"] == 15
    base = json.loads(SettingsFile().to_json())
    base["agency"].pop("late_arrival_minutes", None)
    assert SettingsFile.from_dict(base).agency["late_arrival_minutes"] == 15  # an older file: the coordinator's way
    for ok in (0, 5, 10, 15):
        base["agency"]["late_arrival_minutes"] = ok
        s = SettingsFile.from_dict(base)
        assert SettingsFile.from_json(s.to_json()).agency["late_arrival_minutes"] == ok
    for bad in (7, 20, -5, "10", True):
        base["agency"]["late_arrival_minutes"] = bad
        with pytest.raises(ServiceError):
            SettingsFile.from_dict(base)


def test_late_cost_setting_default_validation_and_mapping():
    base = json.loads(SettingsFile().to_json())
    base["agency"].pop("late_cost_pence_per_min", None)
    assert SettingsFile.from_dict(base).agency["late_cost_pence_per_min"] == DEFAULT_AGENCY["late_cost_pence_per_min"]
    assert 0 <= DEFAULT_AGENCY["late_cost_pence_per_min"] < DEFAULT_AGENCY["move_cost_pence_per_min"]
    base["agency"]["move_cost_pence_per_min"] = 15  # "Balance": a missing late cost stays within it
    assert SettingsFile.from_dict(base).agency["late_cost_pence_per_min"] == 15
    base["agency"]["move_cost_pence_per_min"] = 60
    for ok in (0, 15, 60):
        base["agency"]["late_cost_pence_per_min"] = ok
        s = SettingsFile.from_dict(base)
        assert SettingsFile.from_json(s.to_json()).agency["late_cost_pence_per_min"] == ok
    for bad in (-1, 61, 7.5, "15", True):
        base["agency"]["late_cost_pence_per_min"] = bad
        with pytest.raises(ServiceError):
            SettingsFile.from_dict(base)
