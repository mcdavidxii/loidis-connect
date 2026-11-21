"""Familiar carers from the bookings history (made-up data only)."""

import json
from datetime import date

from loidis_service import fake_data
from loidis_service.bookings import Booking, parse_bookings
from loidis_service.continuity import carer_shares_from_bookings, parse_shares
from loidis_service.settings_file import SettingsFile
from conftest import post_run, wait_done


def _b(n, client, carers, cancelled=False):
    return Booking(row=n, booking_id=f"B{n}", client_id=client, client_ref="", client_name="", day=date(2026, 11, 16),
                   start=480, duration=30, booking_type="Visit", expected=30, carer_names=carers, teams=[],
                   cancelled=cancelled)


def _settings(**extra):
    return SettingsFile.from_dict({"version": 2, "carers": [
        {"id": "k1", "name": "Alex Madeup"}, {"id": "k2", "name": "Sam Pretend"},
        {"id": "k3", "name": "Pat Twin"}, {"id": "k4", "name": "Pat  twin"}], **extra})


def test_shares_count_visits_with_a_carer_and_ignore_cancelled_and_empty():
    bs = [_b(1, "c1", ["Alex Madeup"]), _b(2, "c1", ["Alex Madeup"]), _b(3, "c1", ["Alex Madeup"]),
          _b(4, "c1", ["Sam Pretend"]), _b(5, "c1", []), _b(6, "c1", ["Sam Pretend"], cancelled=True),
          _b(7, "c2", ["Sam Pretend", "Alex Madeup"])]
    shares, unmatched = carer_shares_from_bookings(bs, _settings())
    assert shares["c1"] == {"k1": 0.75, "k2": 0.25}  # 4 visits had a carer
    assert shares["c2"] == {"k1": 1.0, "k2": 1.0}  # a double-up: each carer did the visit
    assert unmatched == 0


def test_saved_match_ambiguous_and_unknown_names():
    bs = [_b(1, "c1", ["Nobody Known"]), _b(2, "c1", ["Pat Twin"]), _b(3, "c1", ["Other Stranger"]),
          _b(4, "c1", ["Sam Pretend"])]
    s = _settings(carer_name_matches=[{"booking_name": "Nobody Known", "carer_id": "k1"}])
    shares, unmatched = carer_shares_from_bookings(bs, s)
    assert shares["c1"] == {"k1": 0.25, "k2": 0.25}
    assert unmatched == 2  # "Pat Twin" is ambiguous, "Other Stranger" is unknown


def test_no_settings_gives_nothing():
    assert carer_shares_from_bookings([_b(1, "c1", ["Alex Madeup"])], None) == ({}, 0)


def test_parse_shares_validates():
    import pytest
    from loidis_service.errors import ServiceError

    assert parse_shares(None) == {} and parse_shares(" ") == {}
    assert parse_shares('{"c1": {"k1": 0.5, "k2": 1}}') == {"c1": {"k1": 0.5, "k2": 1.0}}
    for bad in ("not json", "[]", '{"c1": 3}', '{"c1": {"k1": 1.5}}', '{"c1": {"k1": "x"}}', '{"c1": {"k1": true}}'):
        with pytest.raises(ServiceError) as e:
            parse_shares(bad)
        assert e.value.status == 422 and "k1" not in e.value.message


def test_bad_shares_json_is_a_422_without_echo(client, files):
    r = client.post("/runs", data={"mode": "improve", "continuity_shares": "SECRET-NOT-JSON"},
                    files={"bookings": ("b.csv", files["bookings"], "text/csv")})
    assert r.status_code == 422 and "SECRET" not in r.text


def test_learn_returns_shares(client):
    rows = [{**r, "carers": ["Alex Madeup"]} for r in
            [dict(x) for x in _fake_rows()]]
    s = {"version": 2, "carers": [{"id": "k1", "name": "Alex Madeup"}]}
    r = client.post("/schedules/learn", data={}, files=[
        ("bookings", ("b.csv", fake_data.rows_csv(rows).encode(), "text/csv")),
        ("settings", ("s.json", json.dumps(s).encode(), "application/json"))])
    assert r.status_code == 200
    shares = r.json()["continuity_shares"]
    assert shares and all(v == {"k1": 1.0} for v in shares.values())


def _fake_rows():
    from test_schedules import _rows

    return _rows("C01", [(0, 0, 0), (1, 0, 0)])


def test_run_uses_history_shares_instead_of_the_report(client, files):
    rows, _ = parse_bookings(files["bookings"])
    settings = json.loads(files["settings"])
    carer_ids = [c["id"] for c in settings["carers"]][:3]
    clients = sorted({b.client_id for b in rows})
    shares = {c: {k: 0.6 if i == 0 else 0.1 for i, k in enumerate(carer_ids)} for c in clients}
    r = client.post("/runs", data={"mode": "improve", "change_cost_pence": "1000", "locks": "{}",
                                   "continuity_shares": json.dumps(shares)},
                    files={"bookings": ("b.csv", files["bookings"], "text/csv"),
                           "settings": ("s.json", files["settings"], "application/json")})
    assert r.status_code == 201
    body = wait_done(client, r.json()["run_id"])
    assert body["status"] == "done"
    res = body["result"]
    assert "continuity_from_history" in {n["code"] for n in res.get("notices", [])}
    assert "no_continuity" not in {w["code"] for w in res["warnings"]}
