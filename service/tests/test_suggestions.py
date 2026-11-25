"""Schedule suggestions from a real week. Made-up data only; pure functions plus one endpoint check."""

import json
from datetime import date, timedelta

import pytest

from loidis_service import fake_data
from loidis_service.bookings import Booking
from loidis_service.errors import ServiceError
from loidis_service.settings_file import ClientSchedule, ScheduleVisit
from loidis_service.suggestions import match_visit, suggest_schedule_changes

WEEK = date(2026, 11, 23)  # a Monday


def bk(client, wd, start, dur=30, btype="Morning Visit", need=1, n=[0]):
    n[0] += 1
    return Booking(row=n[0], booking_id=f"B{n[0]}", client_id=client, client_ref=f"R-{client}", client_name="",
                   day=WEEK + timedelta(days=wd), start=start, duration=dur, booking_type=btype, expected=need,
                   carer_names=[], teams=[], cancelled=False)


def visit(vid, days, start, dur=30, btype="Morning Visit", need=1, **kw):
    return ScheduleVisit(id=vid, days=days, start=start, duration_min=dur, booking_type=btype, carers_needed=need, **kw)


def sched(*visits, confirmed=True):
    return ClientSchedule(client_ref="", confirmed=confirmed, visits=list(visits))


def by_client(res):
    return {c["client_id"]: c for c in res["clients"]}


def test_matching_by_weekday_type_and_window():
    v = [visit("v1", ["mon"], "08:00")]
    assert match_visit(bk("A", 0, 8 * 60 + 30), v, 30).id == "v1"
    assert match_visit(bk("A", 0, 8 * 60 + 31), v, 30) is None
    assert match_visit(bk("A", 1, 8 * 60), v, 30) is None  # another weekday
    assert match_visit(bk("A", 0, 8 * 60, btype="Tea Visit"), v, 30) is None  # another type


def test_two_carer_booking_where_schedule_says_one():
    s = {"A": sched(visit("v1", ["mon", "tue", "wed"], "08:00", need=1))}
    rows = [bk("A", 0, 480), bk("A", 1, 480, need=2), bk("A", 2, 480, need=2)]
    res = suggest_schedule_changes(rows, s)
    sug = by_client(res)["A"]["set_carers"]
    assert len(sug) == 1 and sug[0]["visit_id"] == "v1" and sug[0]["days"] == ["tue", "wed"]
    assert sug[0]["carers_needed"] == 1 and sug[0]["expected_carers"] == 2 and sug[0]["bookings"] == 2
    assert sug[0]["all_days"] is False and by_client(res)["A"]["add_visits"] == []
    assert res["counts"]["set_carers"] == 1 and res["counts"]["matched"] == 3


def test_all_days_flag_and_no_suggestion_when_schedule_already_enough():
    s = {"A": sched(visit("v1", ["mon", "tue"], "08:00", need=2)), "B": sched(visit("v1", ["mon", "tue"], "09:00", need=1))}
    rows = [bk("A", 0, 480, need=1), bk("A", 1, 480, need=2), bk("B", 0, 540, need=2), bk("B", 1, 540, need=2)]
    res = suggest_schedule_changes(rows, s)
    assert "A" not in by_client(res)  # fewer carers than the schedule says is not suggested
    sug = by_client(res)["B"]["set_carers"]
    assert sug[0]["all_days"] is True and sug[0]["days"] == ["mon", "tue"]


def test_missing_weekday_visit_is_grouped_across_days():
    s = {"A": sched(visit("v1", ["mon", "tue"], "08:00"))}
    rows = [bk("A", 0, 480), bk("A", 1, 480),
            bk("A", 3, 17 * 60, btype="Tea Visit", dur=45), bk("A", 5, 17 * 60 + 2, btype="Tea Visit", dur=45),
            bk("A", 4, 12 * 60, btype="Lunch Visit")]
    res = suggest_schedule_changes(rows, s)
    add = by_client(res)["A"]["add_visits"]
    tea = next(v for v in add if v["booking_type"] == "Tea Visit")
    assert tea["days"] == ["thu", "sat"] and tea["start"] == "17:00" and tea["duration_min"] == 45
    assert tea["carers_needed"] == 1 and tea["bookings"] == 2 and tea["dates"] == ["2026-11-26", "2026-11-28"]
    lunch = next(v for v in add if v["booking_type"] == "Lunch Visit")
    assert lunch["days"] == ["fri"] and lunch["start"] == "12:00"
    assert res["counts"]["add_visits"] == 2 and res["counts"]["not_in_schedule"] == 3


def test_missing_visit_keeps_expected_carers():
    s = {"A": sched(visit("v1", ["mon"], "08:00"))}
    res = suggest_schedule_changes([bk("A", 0, 480), bk("A", 2, 20 * 60, btype="Bed Visit", need=2)], s)
    assert by_client(res)["A"]["add_visits"][0]["carers_needed"] == 2


def test_client_with_no_schedule_gets_a_create_offer():
    rows = [bk("N", 0, 480, 45), bk("N", 1, 480, 45), bk("N", 0, 20 * 60, btype="Bed Visit", need=2)]
    res = suggest_schedule_changes(rows, {"A": sched(visit("v1", ["mon"], "08:00"))})
    c = by_client(res)["N"]
    assert c["has_schedule"] is False and c["add_visits"] == [] and c["create_schedule"]["bookings"] == 3
    vs = c["create_schedule"]["visits"]
    assert [v["id"] for v in vs] == ["v1", "v2"]
    assert vs[0]["days"] == ["mon", "tue"] and vs[0]["start"] == "08:00" and vs[1]["carers_needed"] == 2
    assert res["counts"]["no_schedule_clients"] == 1
    # a schedule entry with no visits counts as no schedule
    res = suggest_schedule_changes(rows, {"N": sched()})
    assert by_client(res)["N"]["create_schedule"]["bookings"] == 3


def test_overnight_visit_is_suggested_and_flagged():
    s = {"A": sched(visit("v1", ["mon"], "08:00"))}
    rows = [bk("A", 0, 480), bk("A", 2, 22 * 60, dur=9 * 60, btype="Waking Night", need=1),
            bk("A", 4, 22 * 60, dur=9 * 60, btype="Waking Night")]
    res = suggest_schedule_changes(rows, s)
    night = by_client(res)["A"]["add_visits"][0]
    assert night["booking_type"] == "Waking Night" and night["days"] == ["wed", "fri"]
    assert night["start"] == "22:00" and night["duration_min"] == 540 and night["crosses_midnight"] is True
    assert res["counts"]["overnight_visits"] == 1 and any("past midnight" in n for n in res["notes"])
    assert res["by_booking_type"] == {"Waking Night": 2}


def test_a_matched_overnight_visit_is_not_suggested():
    s = {"A": sched(visit("v1", ["wed"], "22:00", dur=540, btype="Waking Night"))}
    res = suggest_schedule_changes([bk("A", 2, 22 * 60 + 10, 540, "Waking Night")], s)
    assert res["clients"] == [] and res["counts"]["matched"] == 1


def test_cancelled_ignored_and_more_than_one_week_refused():
    s = {"A": sched(visit("v1", ["mon"], "08:00"))}
    gone = bk("A", 3, 600)
    gone.cancelled = True
    assert suggest_schedule_changes([bk("A", 0, 480), gone], s)["clients"] == []
    late = bk("A", 0, 480)
    late.day += timedelta(days=7)
    with pytest.raises(ServiceError):
        suggest_schedule_changes([bk("A", 0, 480), late], s)


def test_endpoint_returns_ids_and_counts_only(client):
    d = fake_data.settings_dict(all_matches=True)
    d["client_schedules"] = {"api-C01": {"client_ref": "CL-001", "confirmed": True, "visits": [
        {"id": "v1", "days": ["mon"], "start": "08:00", "duration_min": 45, "booking_type": "Morning Visit",
         "carers_needed": 1, "repeat": "weekly", "fortnight_anchor": None}]}}
    rows = [{"client": "C01", "date": WEEK, "start": 480, "duration": 45, "type": "Morning Visit", "need": 2, "cancelled": False},
            {"client": "C02", "date": WEEK, "start": 600, "duration": 30, "type": "Lunch Visit", "need": 1, "cancelled": False}]
    r = client.post("/schedules/suggestions", files={
        "bookings": ("b.csv", fake_data.rows_csv(rows).encode(), "text/csv"),
        "settings": ("s.json", json.dumps(d).encode(), "application/json")})
    assert r.status_code == 200, r.text
    out = r.json()
    cl = {c["client_id"]: c for c in out["clients"]}
    assert cl["api-C01"]["set_carers"][0]["expected_carers"] == 2 and cl["api-C02"]["create_schedule"]["bookings"] == 1
    assert out["week_start"] == "2026-11-23"
    text = r.text
    assert not any(n in text for n in fake_data.CLIENT_FIRST + fake_data.CLIENT_LAST)  # no names
    assert client.post("/schedules/suggestions", files={"bookings": ("b.csv", b"x", "text/csv")}).status_code == 400
