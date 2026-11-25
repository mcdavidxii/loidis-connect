import csv
import io
import json

from loidis_service.bookings import REQUIRED_COLUMNS
from loidis_service.preflight import availability_preflight
from loidis_service.settings_file import SettingsFile


def bookings(rows):
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=REQUIRED_COLUMNS)
    writer.writeheader()
    for index, row in enumerate(rows):
        writer.writerow(dict(BookingId=f"synthetic-{index}", ClientId="synthetic-client",
            Date=row.get("date", "16/11/2026"), Start=row.get("start", "08:00"),
            Duration=row.get("duration", "1:00"), BookingType="Care", ClientReferenceCode="TEST",
            ExpectedCarers=2, Carers=row.get("carers", "Example One"),
            IsCancelled=row.get("cancelled", "false"), Team=row.get("team", "Branch A")))
    return text.getvalue().encode()


def settings(carers, **agency):
    return SettingsFile.from_dict({"version": 2, "carers": carers, "agency": agency} if agency
                                  else {"version": 2, "carers": carers})


def test_saved_days_hours_limits_and_actual_branches():
    saved = settings([{"id": "one", "name": "Example One", "teams": ["Branch A"],
        "working_hours": {"mon": [{"start": "09:00", "end": "17:00"}]},
        "weekly_max_hours": 1, "max_days_week": 1}], working_days_mode="fixed")
    report = availability_preflight(bookings([{}, {"date": "17/11/2026", "team": "Branch B"}]), saved)
    carer = report["carers"][0]
    assert {i["code"] for i in carer["issues"]} == {"outside_hours", "day_off", "weekly_hours", "weekly_days"}
    assert carer["booked_hours"] == 2
    assert carer["booked_days"] == ["mon", "tue"]
    assert report["branches"][0]["eligible_carers"] == ["Example One"]
    assert report["branches"][1]["branch"] == "Branch B"
    assert report["branches"][1]["eligible_carers"] == []
    assert report["summary"]["affected_carers"] == 1
    assert "synthetic-client" not in json.dumps(report)
    assert "synthetic-0" not in json.dumps(report)


def test_inactive_unmatched_double_up_cancelled_and_overnight():
    saved = settings([{"id": "one", "name": "Example One", "active": False,
                      "working_hours": {"sun": [{"start": "22:00", "end": "09:00"}]}}])
    report = availability_preflight(bookings([
        {"carers": "Example One, Missing Person"},
        {"carers": "Ignored Person", "cancelled": "true"}]), saved)
    assert report["summary"]["visits"] == 1
    assert report["summary"]["assigned_carers"] == 2
    assert [i["code"] for i in report["carers"][0]["issues"]] == ["inactive"]
    assert [i["code"] for i in report["carers"][1]["issues"]] == ["unmatched"]
    assert report["branches"][0]["booked_hours"] == 2


def test_endpoint_requires_files_and_does_not_create_or_fetch(client, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("preflight must remain local")
    monkeypatch.setattr("loidis_service.app.fetch_api_data", forbidden)
    monkeypatch.setattr("loidis_service.app.RunStore.create", forbidden)
    saved = settings([{"id": "one", "name": "Example One", "teams": ["Branch A"]}])
    response = client.post("/runs/preflight", files={
        "bookings": ("test.csv", bookings([{}])),
        "settings": ("test.json", saved.to_json().encode())})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["summary"]["issues"] == 0
    assert client.post("/runs/preflight", files={"bookings": ("test.csv", bookings([{}]))}).status_code == 400
    assert client.post("/runs/preflight", files={
        "bookings": ("test.csv", b"bad"), "settings": ("test.json", saved.to_json().encode())}).status_code == 422


def test_weekly_hours_use_the_engines_counting_rule(monkeypatch):
    from loidis_rota.models import Settings
    from loidis_service import preflight

    saved = settings([{"id": "one", "name": "Example One", "teams": ["Branch A"],
        "working_hours": {"mon": [{"start": "00:00", "end": "23:59"}]}, "weekly_max_hours": 20}])
    data = bookings([{"start": "22:00", "duration": "10:00", "carers": "Example One"}])
    # as the engine plans today: every booking is ordinary care, counted at full length
    assert availability_preflight(data, saved)["carers"][0]["booked_hours"] == 10
    # if a booking is a sleep-in and sleep-ins count 8 hours, preflight counts 8 like the engine
    monkeypatch.setattr(preflight, "visit_kind", lambda booking: "sleep_in")
    report = availability_preflight(data, saved, Settings(sleep_in_counted_minutes=480))
    assert report["carers"][0]["booked_hours"] == 8
    assert report["carers"][0]["booked_by_day"][0]["hours"] == 8


def test_preferred_days_allow_a_day_off_and_count_it():
    carer = {"id": "one", "name": "Example One", "teams": ["Branch A"],
             "working_hours": {"mon": [{"start": "00:00", "end": "23:59"}]}}
    visit = {"date": "17/11/2026", "start": "09:00"}  # a Tuesday: not a saved day
    preferred = availability_preflight(bookings([visit]), settings([carer]))  # preferred is the default
    assert preferred["carers"][0]["issues"] == []
    assert preferred["carers"][0]["off_pattern_days"] == ["tue"]
    assert preferred["summary"]["carer_days_off_pattern"] == 1
    assert preferred["branches"][0]["eligible_carers"] == ["Example One"]
    fixed = availability_preflight(bookings([visit]), settings([carer], working_days_mode="fixed"))
    assert [i["code"] for i in fixed["carers"][0]["issues"]] == ["day_off"]
    assert fixed["summary"]["carer_days_off_pattern"] == 0


def test_over_48_hours_is_a_warning_not_an_issue():
    saved = settings([{"id": "one", "name": "Example One", "teams": ["Branch A"], "weekly_max_hours": 60}])
    long_week = bookings([{"date": f"{16 + d}/11/2026", "duration": "10:00"} for d in range(5)])  # 50 h
    report = availability_preflight(long_week, saved)
    assert report["carers"][0]["booked_hours"] == 50 and report["carers"][0]["over_48_hours"] is True
    assert report["carers"][0]["issues"] == []  # under the 60 h cap, so not blocked
    assert report["summary"]["over_48_hours"] == 1 and report["summary"]["over_48_hours_carers"] == ["one"]
    short = availability_preflight(bookings([{}]), saved)
    assert short["summary"]["over_48_hours"] == 0
