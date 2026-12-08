"""Schema, roles and the append-only audit log, against the test PostgreSQL (skipped if it is not running)."""

import uuid

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from loidis_service import audit, db_schema


def test_schema_matches_the_migration(db):
    insp = inspect(db["owner"])
    assert set(insp.get_table_names()) - {"alembic_version"} == set(db_schema.metadata.tables)
    for table in db_schema.metadata.tables.values():
        assert {c["name"] for c in insp.get_columns(table.name)} == {c.name for c in table.columns}, table.name


def test_record_stores_field_names_only(db):
    uid = uuid.uuid4()
    with db["app"].begin() as c:
        audit.record(c, uid, "update", "carer_settings", "K001", ["dbs_expiry", "weekly_max_hours"])
    with db["audit_reader"].connect() as c:
        row = c.execute(text("SELECT action, entity, entity_id, fields FROM audit_log WHERE user_id = :u"),
                        {"u": uid}).one()
    assert tuple(row) == ("update", "carer_settings", "K001", ["dbs_expiry", "weekly_max_hours"])


@pytest.mark.parametrize("bad", [{"dbs_expiry": "2027-01-01"}, "dbs_expiry", ["Jane Smith"], ["BH1 1AA"],
                                 ["dbs expiry"], [3], ["x" * 80]])
def test_record_refuses_values(db, bad):
    uid = uuid.uuid4()
    with pytest.raises((TypeError, ValueError)):
        with db["app"].begin() as c:
            audit.record(c, uid, "view", "client", "C1", bad)
    with db["audit_reader"].connect() as c:
        assert c.execute(text("SELECT count(*) FROM audit_log WHERE user_id = :u"), {"u": uid}).scalar() == 0


def test_record_refuses_unknown_action_and_free_text_entity(db):
    with pytest.raises(ValueError):
        with db["app"].begin() as c:
            audit.record(c, None, "peek", "client")
    with pytest.raises(ValueError):
        with db["app"].begin() as c:
            audit.record(c, None, "view", "Jane Smith")


def _seed(db):
    uid = uuid.uuid4()
    with db["app"].begin() as c:
        audit.record(c, uid, "view", "client", "C1", ["reference_code"])
    return uid


def test_app_role_cannot_update_or_delete_audit_log(db):
    uid = _seed(db)
    for sql in ("UPDATE audit_log SET entity = 'x' WHERE user_id = :u", "DELETE FROM audit_log WHERE user_id = :u",
                "TRUNCATE audit_log"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            with db["app"].begin() as c:
                c.execute(text(sql), {"u": uid} if ":u" in sql else {})


def test_app_role_cannot_read_audit_log(db):
    with pytest.raises(ProgrammingError, match="permission denied"):
        with db["app"].begin() as c:
            c.execute(text("SELECT * FROM audit_log"))


def test_trigger_rejects_update_delete_and_truncate_even_for_the_owner(db):
    uid = _seed(db)
    for sql in ("UPDATE audit_log SET entity = 'x' WHERE user_id = :u", "DELETE FROM audit_log WHERE user_id = :u",
                "TRUNCATE audit_log"):
        with pytest.raises(DBAPIError, match="append-only"):
            with db["owner"].begin() as c:
                c.execute(text(sql), {"u": uid} if ":u" in sql else {})
    with db["audit_reader"].connect() as c:
        assert c.execute(text("SELECT count(*) FROM audit_log WHERE user_id = :u"), {"u": uid}).scalar() == 1


def test_audit_reader_can_only_read(db):
    with pytest.raises(ProgrammingError, match="permission denied"):
        with db["audit_reader"].begin() as c:
            c.execute(text("INSERT INTO audit_log (action, entity) VALUES ('view', 'client')"))
    with pytest.raises(ProgrammingError, match="permission denied"):
        with db["audit_reader"].begin() as c:
            c.execute(text("SELECT * FROM carer"))


def test_app_role_cannot_touch_the_migration_table(db):
    with pytest.raises(ProgrammingError, match="permission denied"):
        with db["app"].begin() as c:
            c.execute(text("SELECT * FROM alembic_version"))
