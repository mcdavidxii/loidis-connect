"""Agency defaults for carers without their own limits: 60 h and 5 days a week (made-up data)."""

import json

from loidis_service.bookings import parse_bookings
from loidis_service.build import build
from loidis_service.cll import fetch_api_data
from loidis_service.settings_file import DEFAULT_MAX_DAYS_WEEK, DEFAULT_WEEKLY_MAX_HOURS, SettingsFile


def _carers(b):
    return {c.id: c for r in b.regions for c in r.problem.carers}


def test_unset_limits_use_the_defaults_and_set_limits_win(files):
    raw = json.loads(files["settings"])
    for c in raw["carers"]:
        c["weekly_max_hours"] = None
        c.pop("max_days_week", None)
    raw["carers"][0]["weekly_max_hours"] = 30
    raw["carers"][0]["max_days_week"] = 3
    s = SettingsFile.from_json(json.dumps(raw).encode())
    b = build(parse_bookings(files["bookings"])[0], fetch_api_data(), s, "new", 0, {}, None)
    carers = _carers(b)
    first = carers[raw["carers"][0]["id"]]
    assert first.max_days_week == 3 and first.max_minutes_week <= 30 * 60
    others = [c for cid, c in carers.items() if cid != raw["carers"][0]["id"]]
    assert others and all(c.max_days_week == DEFAULT_MAX_DAYS_WEEK for c in others)
    assert all(c.max_minutes_week <= DEFAULT_WEEKLY_MAX_HOURS * 60 for c in others)
    assert any(c.max_minutes_week == DEFAULT_WEEKLY_MAX_HOURS * 60 for c in others)


def test_max_days_round_trips_and_bad_values_are_dropped(files):
    raw = json.loads(files["settings"])
    raw["carers"][0]["max_days_week"] = 4
    raw["carers"][1]["max_days_week"] = 9
    s = SettingsFile.from_json(json.dumps(raw).encode())
    assert s.carers[0].max_days_week == 4 and s.carers[1].max_days_week is None
    again = SettingsFile.from_json(json.dumps(s.to_dict()).encode())
    assert again.carers[0].max_days_week == 4
