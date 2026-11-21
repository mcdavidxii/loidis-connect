"""Settings file round trip, role rules on it, and retention, against the test PostgreSQL
(skipped if it is not running). Made-up data only."""

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from loidis_service import fake_data, retention, settings_store
from loidis_service.access import PermissionDenied, User
from loidis_service.settings_file import SettingsFile


def made_up_settings() -> dict:
    """Version 2: fake carers and clients plus schedules, contract dates, rules and a saved_at."""
    d = SettingsFile.from_dict(fake_data.settings_dict()).to_dict()
    d["saved_at"] = "2026-11-18T09:00:00Z"
    d["agency"]["arrival_tolerance_minutes"] = 10
    d["agency"]["pay_pence_per_hour"] = 1250.5
    c0, c1 = d["carers"][0], d["carers"][1]
    c0["contract_start_date"], c0["contract_finish_date"] = "2025-01-06", "2027-03-31"
    c1["contract_start_date"] = "2026-02-02"
    c1["weekly_max_hours"] = 37.5
    c1["skills"] = ["moving", "medication", "double up"]
    c1["teams"] = ["Weymouth", "Dorchester"]
    cl0, cl1 = d["clients"][0], d["clients"][1]
    cl0["gender_preference"], cl0["do_not_send"] = "female", [c1["id"], c0["id"]]
    cl0["safeguarding_bar"] = [c1["id"]]
    cl1["required_skills"], cl1["time_critical_booking_types"] = ["moving"], ["Medication", "Breakfast"]
    d["client_schedules"] = {
        cl0["id"]: {"client_ref": cl0["ref"], "confirmed": True, "learned_from": ["2026-10-05", "2026-10-12"],
                    "updated_at": "2026-11-10T10:00:00Z", "visits": [
                        {"id": "v1", "days": ["mon", "wed", "fri"], "start": "08:00", "duration_min": 45,
                         "booking_type": "Breakfast", "carers_needed": 2, "repeat": "weekly",
                         "fortnight_anchor": None},
                        {"id": "v2", "days": ["tue"], "start": "17:30", "duration_min": 30,
                         "booking_type": "Tea", "carers_needed": 1, "repeat": "fortnightly",
                         "fortnight_anchor": "2026-11-09"}]},
        "NOT-A-CLIENT-ROW": {"client_ref": "ZZ9", "confirmed": False, "learned_from": [], "updated_at": None,
                             "visits": []},
    }
    d["carer_name_matches"] = [{"booking_name": "Made Up B", "carer_id": c1["id"]},
                               {"booking_name": "Made Up A", "carer_id": c0["id"]}]
    return SettingsFile.from_dict(json.loads(json.dumps(d))).to_dict()  # normalised, so it is a valid file


def user(role, **kw):
    return User(id=uuid.uuid4(), role=role, **kw)


def round_trip(db, raw, importer, exporter):
    sf = SettingsFile.from_dict(raw)
    with db["app"].begin() as c:
        settings_store.import_settings(c, sf, importer)
    with db["app"].begin() as c:
        return settings_store.export_settings(c, exporter)


def test_round_trip_is_lossless(db):
    raw = made_up_settings()
    assert raw["version"] == 2 and raw["client_schedules"] and raw["carers"][0]["contract_finish_date"]
    out = round_trip(db, raw, user("manager"), user("manager"))
    assert out.to_dict() == raw
    assert json.loads(out.to_json()) == json.loads(SettingsFile.from_dict(raw).to_json())


def test_round_trip_keeps_order_and_a_second_import_replaces_the_first(db):
    raw = made_up_settings()
    m = user("manager")
    round_trip(db, raw, m, m)
    raw2 = json.loads(json.dumps(raw))
    raw2["carers"].reverse()
    raw2["clients"] = raw2["clients"][:2]
    raw2["carer_name_matches"] = []
    raw2["client_schedules"] = {}
    out = round_trip(db, raw2, m, m)
    assert out.to_dict() == SettingsFile.from_dict(raw2).to_dict()
    assert [c.id for c in out.carers] == [c["id"] for c in raw2["carers"]]


def test_file_without_arrival_tolerance_round_trips_as_defaulted(db):
    raw = made_up_settings()
    del raw["agency"]["arrival_tolerance_minutes"]
    out = round_trip(db, raw, user("manager"), user("manager"))
    assert out.tolerance_defaulted is True and out.agency["arrival_tolerance_minutes"] == 15


def test_version_1_file_imports(db):
    out = round_trip(db, fake_data.settings_dict(), user("manager"), user("manager"))
    assert out.to_dict() == SettingsFile.from_dict(fake_data.settings_dict()).to_dict()


def test_coordinator_cannot_see_or_import_safeguarding_bars(db):
    raw = made_up_settings()
    manager, coord = user("manager"), user("coordinator")
    round_trip(db, raw, manager, manager)
    # a coordinator export has no bars, but everything else is there
    no_bars = {**raw, "clients": [{**c, "safeguarding_bar": []} for c in raw["clients"]]}
    out = round_trip(db, no_bars, coord, coord)
    assert all(c.safeguarding_bar == [] for c in out.clients)
    # the bars survive the coordinator import, visible to the manager
    with db["app"].begin() as c:
        again = settings_store.export_settings(c, manager)
    assert again.to_dict() == raw
    # a file carrying bars is refused for a coordinator, and nothing changes
    with pytest.raises(PermissionDenied):
        with db["app"].begin() as c:
            settings_store.import_settings(c, SettingsFile.from_dict(raw), coord)


def test_roles_gate_import_and_export(db):
    raw = made_up_settings()
    for u in (user("admin"), user("coordinator", active=False)):
        with pytest.raises(PermissionDenied):
            round_trip(db, raw, u, user("manager"))
    round_trip(db, raw, user("manager"), user("manager"))
    with pytest.raises(PermissionDenied):
        round_trip(db, raw, user("manager"), user("admin"))
    assert round_trip(db, raw, user("manager"), user("admin", support_grant=True)).carers


def test_import_and_export_are_audited_without_values(db):
    raw = made_up_settings()
    m = user("manager")
    round_trip(db, raw, m, m)
    with db["audit_reader"].connect() as c:
        rows = c.execute(text("SELECT action, entity, fields FROM audit_log WHERE user_id = :u ORDER BY id"),
                         {"u": m.id}).all()
    assert [(r[0], r[1]) for r in rows] == [("import", "settings_file"), ("export", "settings_file")]
    blob = json.dumps([list(r) for r in rows])
    for carer in raw["carers"]:
        assert carer["name"] not in blob


# --------------------------------------------------------------------------- retention
NOW = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)


def _seed_retention(db):
    old, new = NOW - timedelta(weeks=27), NOW - timedelta(weeks=2)
    ids = {}
    with db["owner"].begin() as c:
        for label, when in (("old", old), ("new", new)):
            imp = c.execute(text("INSERT INTO booking_import (created_at, file_sha256) VALUES (:t, 'x') RETURNING id"),
                            {"t": when}).scalar()
            c.execute(text("INSERT INTO booking (import_id, booking_id, client_id, booking_date, start_time, length_min) "
                           "VALUES (:i, 'B1', 'C1', '2026-05-04', '08:00', 30)"), {"i": imp})
            c.execute(text("INSERT INTO booking_carer (import_id, booking_id, unmatched_name) VALUES (:i, 'B1', 'Made Up')"),
                      {"i": imp})
            run = c.execute(text("INSERT INTO engine_run (mode, week_start, started_at) VALUES ('new', '2026-05-04', :t) "
                                 "RETURNING id"), {"t": when}).scalar()
            sug = c.execute(text("INSERT INTO suggestion (run_id, booking_id) VALUES (:r, 'B1') RETURNING id"),
                            {"r": run}).scalar()
            c.execute(text("INSERT INTO feedback (suggestion_id, decision) VALUES (:s, 'accepted')"), {"s": sug})
            ids[label] = imp
        c.execute(text("INSERT INTO carer (id, active, deactivated_at) VALUES ('K-gone', false, :o), "
                       "('K-recent', false, :n), ('K-live', true, NULL)"), {"o": old, "n": new})
        c.execute(text("INSERT INTO carer_team (carer_id, team) VALUES ('K-gone', 'Leeds')"))
        c.execute(text("INSERT INTO leave (id, carer_id, start_at, finish_at) VALUES "
                       "('L-old', 'K-live', '2026-04-01', '2026-04-03'), ('L-new', 'K-live', '2026-11-01', '2026-11-03')"))
        c.execute(text("INSERT INTO client (id, active, deactivated_at) VALUES ('C-gone', false, :o), ('C-live', true, NULL)"),
                  {"o": old})
        c.execute(text("INSERT INTO client_schedule (client_id) VALUES ('C-gone'), ('C-live')"))
        c.execute(text("INSERT INTO client_carer_rule (client_id, carer_id, kind) VALUES ('C-live', 'K-gone', 'do_not_send')"))
    return ids


def test_retention_deletes_only_what_is_past_its_period_and_logs_counts(db):
    ids = _seed_retention(db)
    with db["app"].begin() as c:
        counts = retention.purge(c, NOW)
    assert counts == {"booking_carer": 1, "booking": 1, "booking_import": 1, "feedback": 1, "suggestion": 1,
                      "engine_run": 1, "leave": 1, "carer": 1, "client_carer_rule": 1, "carer_name_match": 0,
                      "client": 1, "client_schedule": 1}
    with db["owner"].connect() as c:
        def left(sql):
            return c.execute(text(sql)).scalars().all()

        assert left("SELECT id FROM booking_import") == [ids["new"]]
        assert left("SELECT count(*) FROM engine_run") == [1] and left("SELECT count(*) FROM feedback") == [1]
        assert sorted(left("SELECT id FROM carer")) == ["K-live", "K-recent"]
        assert left("SELECT carer_id FROM carer_team") == []
        assert left("SELECT id FROM leave") == ["L-new"]
        assert left("SELECT id FROM client") == ["C-live"]
        assert left("SELECT client_id FROM client_schedule") == ["C-live"]
        run = c.execute(text("SELECT kind, status, counts FROM sync_run")).one()
    assert (run.kind, run.status) == ("retention", "ok") and run.counts == counts
    assert all(isinstance(v, int) for v in run.counts.values())  # counts only


def test_retention_periods_are_configurable_and_validated(db):
    _seed_retention(db)
    with db["app"].begin() as c:
        counts = retention.purge(c, NOW, {"bookings": 1, "runs": 1, "leave": 52, "carers": 52, "clients": 52})
    assert counts["booking_import"] == 2 and counts["engine_run"] == 2
    assert counts["leave"] == 0 and counts["carer"] == 0 and counts["client"] == 0
    for bad in ({"bookings": -1}, {"bookings": 1.5}, {"nope": 1}):
        with pytest.raises(ValueError):
            with db["app"].begin() as c:
                retention.purge(c, NOW, bad)


def test_retention_leaves_the_audit_log_alone(db):
    uid = uuid.uuid4()
    with db["owner"].begin() as c:
        c.execute(text("INSERT INTO audit_log (at, user_id, action, entity) VALUES (:t, :u, 'view', 'client')"),
                  {"t": NOW - timedelta(weeks=200), "u": uid})
    with db["app"].begin() as c:
        retention.purge(c, NOW)
    with db["audit_reader"].connect() as c:
        assert c.execute(text("SELECT count(*) FROM audit_log WHERE user_id = :u"), {"u": uid}).scalar() == 1
