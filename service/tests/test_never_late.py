"""Morning, tea and bed visits are never late: settings, classification, build and an end-to-end plan.
Made-up data only."""
import copy

import pytest

from loidis_rota.solver import solve_week
from loidis_service.bookings import parse_bookings
from loidis_service.build import build
from loidis_service.calls import call_of
from loidis_service.cll import fetch_api_data
from loidis_service.errors import ServiceError
from loidis_service.result import never_late_notice
from loidis_service.settings_file import DEFAULT_AGENCY, SettingsFile

AG = copy.deepcopy(DEFAULT_AGENCY)


def _min(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


# --------------------------------------------------------------------------- settings
def test_defaults_and_old_files():
    a = SettingsFile.from_dict({"version": 2}).agency
    assert a["never_late_calls"] is True and a["never_late_early_minutes"] == 15
    assert a["call_time_bands"] == {"morning": ["06:00", "11:30"], "tea": ["15:00", "18:45"], "bed": ["19:00", "22:00"]}
    assert "breakfast" in a["call_booking_type_words"]["morning"] and "lunch" in a["call_booking_type_words"]["other"]
    old = {"version": 2, "agency": {"late_arrival_minutes": 10}}  # a file saved before the settings existed
    assert SettingsFile.from_dict(old).agency["never_late_calls"] is True


def test_round_trip_and_custom_values():
    raw = {"version": 2, "agency": {
        "never_late_calls": False, "never_late_early_minutes": 30,
        "call_time_bands": {"morning": ["05:00", "10:00"], "tea": ["15:00", "18:00"], "bed": ["18:30", "23:00"]},
        "call_booking_type_words": {"morning": ["AM"], "tea": ["tea"], "bed": ["bed"], "other": ["lunch"]}}}
    s = SettingsFile.from_dict(raw)
    again = SettingsFile.from_json(s.to_json()).agency
    assert again["never_late_calls"] is False and again["never_late_early_minutes"] == 30
    assert again["call_time_bands"]["morning"] == ["05:00", "10:00"]
    assert again["call_booking_type_words"]["morning"] == ["am"]  # lower-cased


@pytest.mark.parametrize("key,bad", [
    ("never_late_calls", "yes"), ("never_late_early_minutes", 7), ("never_late_early_minutes", 65),
    ("never_late_early_minutes", -5), ("never_late_early_minutes", True),
    ("call_time_bands", {"morning": ["06:00", "11:30"]}),
    ("call_time_bands", {"morning": ["6:00", "11:30"], "tea": ["15:00", "18:45"], "bed": ["19:00", "22:00"]}),
    ("call_time_bands", {"morning": ["12:00", "11:30"], "tea": ["15:00", "18:45"], "bed": ["19:00", "22:00"]}),
    ("call_booking_type_words", {"morning": ["morning"]}),
    ("call_booking_type_words", {"morning": "morning", "tea": [], "bed": [], "other": []}),
])
def test_invalid_values_are_422(key, bad):
    with pytest.raises(ServiceError) as e:
        SettingsFile.from_dict({"version": 2, "agency": {key: bad}})
    assert e.value.status == 422


# --------------------------------------------------------------------------- classification
@pytest.mark.parametrize("name,expected", [
    ("Morning Visit", "morning"), ("Tea Visit", "tea"), ("Bed Visit", "bed"), ("Lunch Visit", None),
    ("Client Respite", None), ("Domestic Care", None), ("Waking Night", None),
])
def test_real_booking_types_by_name(name, expected):
    # the booked start is deliberately misleading: the name decides
    for start in (_min("07:30"), _min("13:00"), _min("17:00"), _min("21:00")):
        assert call_of(name, start, AG) == expected


def test_unknown_name_falls_back_to_time_bands():
    assert call_of("Care Call", _min("07:30"), AG) == "morning"
    assert call_of("Care Call", _min("13:00"), AG) is None
    assert call_of("Care Call", _min("17:00"), AG) == "tea"
    assert call_of("Care Call", _min("20:00"), AG) == "bed"
    assert call_of("Care Call", _min("06:00"), AG) == "morning"  # start inclusive
    assert call_of("Care Call", _min("11:30"), AG) is None  # end exclusive
    assert call_of("Care Call", _min("22:00"), AG) is None
    assert call_of(None, _min("07:30"), AG) == "morning"


def test_words_match_whole_words_only():
    assert call_of("Bedtime check", 0, AG) == "bed"
    assert call_of("Embedded Visit", _min("13:00"), AG) is None  # "bed" inside "embedded" is not the word
    assert call_of("MORNING visit", _min("13:00"), AG) == "morning"


# --------------------------------------------------------------------------- build
def _build(files, **agency):
    d = copy.deepcopy(files["settings_dict"])
    d["agency"].update({"time_step_minutes": 15, "late_arrival_minutes": 15})
    d["agency"].update(agency)
    rows = parse_bookings(files["bookings"])[0]
    return build(rows, fetch_api_data(), SettingsFile.from_dict(d), "new", 0, {}, None)


def test_build_sets_window_late_window_and_meta(files):
    b = _build(files, move_window_minutes=30)
    seen = set()
    for rb in b.regions:
        for v in rb.problem.visits:
            meta = rb.visit_meta[v.id]
            t = meta.booking.booking_type
            if v.window == 0:
                assert not meta.never_late  # time-critical and locked visits keep window 0
                continue
            if t in ("Morning Visit", "Tea Visit", "Bed Visit"):
                assert (v.window, v.late_window, meta.never_late) == (15, 0, True)
                assert meta.call == {"Morning Visit": "morning", "Tea Visit": "tea", "Bed Visit": "bed"}[t]
                assert v.latest == v.start
            else:
                assert (v.window, v.late_window, meta.never_late, meta.call) == (30, None, False, None)
            seen.add(t)
    assert {"Morning Visit", "Tea Visit", "Bed Visit", "Lunch Visit"} <= seen


def test_early_minutes_is_capped_by_the_move_window(files):
    b = _build(files, move_window_minutes=10, never_late_early_minutes=30)
    windows = {v.window for rb in b.regions for v in rb.problem.visits if rb.visit_meta[v.id].never_late}
    assert windows == {10}


def test_time_critical_client_stays_locked(files):
    b = _build(files)
    crit = [(rb, v) for rb in b.regions for v in rb.problem.visits
            if rb.visit_meta[v.id].lock_reason == "time-critical booking type"]
    assert crit
    for rb, v in crit:
        assert v.window == 0 and v.latest == v.start and not rb.visit_meta[v.id].never_late


def test_toggle_off_restores_old_behaviour(files):
    b = _build(files, never_late_calls=False)
    for rb in b.regions:
        for v in rb.problem.visits:
            assert v.late_window is None and not rb.visit_meta[v.id].never_late
            assert v.window in (0, 30)


# --------------------------------------------------------------------------- end to end
def test_end_to_end_no_call_is_late(files):
    b = _build(files, search_seconds_per_day=1)
    rb = max(b.regions, key=lambda r: len(r.problem.visits))
    week = solve_week(rb.problem, seconds_per_day=1)
    checked = 0
    for day in week:
        for vid, start in day.starts.items():
            v = rb.problem.visit_by_id[vid]
            if rb.visit_meta[vid].never_late:
                assert start <= v.start, f"{vid} planned after its booked time"
                assert start >= v.start - 15
                checked += 1
            else:
                assert v.earliest <= start <= v.latest  # ordinary visits keep the late allowance range
    assert checked > 10
    weeks = {r.name: week for r in b.regions}
    notice = never_late_notice(b, weeks)
    assert notice and notice["code"] == "never_late_calls" and "never late" in notice["message"]
    assert never_late_notice(_build(files, never_late_calls=False), weeks) is None
