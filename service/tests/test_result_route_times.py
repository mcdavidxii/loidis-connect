"""Synthetic handoff regressions: full visits and travel survive advisory filtering."""

from datetime import date
from types import SimpleNamespace

import pytest

from loidis_rota.models import Block, Carer, Client, Location, Problem, Settings, Visit
from loidis_rota.solver import DayResult, Stop, solve_week
from loidis_service.build import Build, RegionBuild, VisitMeta
from loidis_service.result import build_result, changes_csv, notes_csv


def _result(current=True, mode="improve", safe_gap=False):
    day = date(2026, 11, 16)
    loc = Location(50.6, -2.4)
    carer = Carer(id="K1", area="W", home=loc, travel_mode="car", skills=[], gender="female",
                  contracted_minutes_week=0, max_minutes_week=3000, dbs_expiry=date(2028, 1, 1),
                  training_expiry=date(2028, 1, 1), availability=[Block(0, 0, 1440)])
    client = Client(id="C1", area="W", location=loc, commissioned_minutes_week=60, funder="council")
    booked = [1170, 1210 if safe_gap else 1200]
    planned = [1170, booked[1] + 10]
    visits = [Visit(id=f"V{i}", client_id="C1", day=0, start=start, duration=30, window=30,
                    current_carers=["K1"] if current and mode == "improve" else [])
              for i, start in enumerate(booked)]
    problem = Problem(day, [client], [carer], visits, settings=Settings(arrival_tolerance_minutes=15))
    meta = {v.id: VisitMeta(SimpleNamespace(booking_id=v.id, generated=False, day=day,
                                          booking_type="Care"), False, None) for v in visits}
    rb = RegionBuild("W", problem, meta, {"C1": "SYN-1"}, {"K1": "Synthetic Carer"},
                     {v.id: ["K1"] if current else [] for v in visits}, set(), {})
    week = [DayResult(d) for d in range(7)]
    week[0].assigned = {v.id: ["K1"] for v in visits}
    week[0].starts = {v.id: start for v, start in zip(visits, planned)}
    week[0].routes = {"K1": [Stop(v.id, start, start + 30, 10 if i else 0, 0)
                                for i, (v, start) in enumerate(zip(visits, planned))]}
    return build_result(Build(day, [rb], [], 1, mode), {"W": week}, 1000)


@pytest.mark.parametrize("current", [True, False])
def test_required_evening_start_reaches_changes_and_csv(current):
    result = _result(current=current)
    visit = result["teams"]["W"]["visits"][1]
    assert visit["route_time_required"]
    change = next(c for c in result["changes"] if c["booking_id"] == "V1")
    assert change["new_time_needed"] and change["new_start"] == "20:10"
    assert "full visit duration and travel" in change["reason"]
    assert all(n["booking_id"] != "V1" for n in result["time_notes"])
    assert "20:10" in changes_csv(result)
    assert len(notes_csv(result).splitlines()) == 1
    assert result["comparison"]["engine"]["care_hours"] == 1


def test_safe_gap_stays_advisory_in_service():
    result = _result(safe_gap=True)
    assert result["changes"] == []
    assert result["time_notes"][0]["kind"] == "time_within_tolerance"
    assert not result["teams"]["W"]["visits"][1]["route_time_required"]
    assert "within 15 min – no edit needed" in notes_csv(result)


def test_new_service_keeps_all_planned_times_without_improve_changes():
    result = _result(mode="new")
    assert result["changes"] == [] and result["time_notes"] == []
    visit = result["teams"]["W"]["visits"][1]
    assert visit["start"] == 1210 and visit["change_class"] is None
    assert not visit["route_time_required"]


def test_first_visit_reassignment_exports_shift_needed_for_availability():
    day = date(2026, 11, 16)
    loc = Location(50.6, -2.4)
    expiry = date(2028, 1, 1)
    old = Carer("old", "W", loc, "car", [], "female", 0, 3000, expiry, expiry, [Block(0, 480, 720)])
    new = Carer("new", "W", loc, "car", ["skill"], "female", 0, 3000, date.max, expiry, [Block(0, 550, 720)])
    client = Client("C1", "W", loc, 30, "council")
    visit = Visit("V1", client.id, 0, 540, 15, 30, required_skills=["skill"], current_carers=[old.id])
    problem = Problem(day, [client], [old, new], [visit], settings=Settings(arrival_tolerance_minutes=15))
    booking = SimpleNamespace(booking_id=visit.id, generated=False, day=day, booking_type="Care")
    region = RegionBuild(
        "W", problem, {visit.id: VisitMeta(booking, False, None)}, {client.id: "SYN-1"},
        {old.id: "Synthetic Old", new.id: "Synthetic New"}, {visit.id: [old.id]}, set(), {},
    )
    week = solve_week(problem, seconds_per_day=1)

    result = build_result(Build(day, [region], [], 1, "improve"), {"W": week}, 1000)

    assert result["changes"][0]["new_start"] == "09:10"
    assert result["changes"][0]["new_time_needed"]
    assert result["teams"]["W"]["handoff_issues"] == []
    carers = {carer["id"]: carer for carer in result["teams"]["W"]["carers"]}
    assert carers[new.id]["expiry_checks"] == {"dbs": False, "training": True}
    assert "09:10" in changes_csv(result)
