"""SQLAlchemy Core table definitions, for queries. The schema itself is made by the Alembic
migrations (migrations/versions); a test checks that the two agree."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger, Boolean, Column, Date, DateTime, Float, ForeignKey, Integer, MetaData, Table, Text, Time, text,
)
from sqlalchemy.dialects.postgresql import ARRAY, BYTEA, JSONB, UUID

metadata = MetaData()
TEXT_ARRAY = ARRAY(Text)


def _t(name: str, *cols: Column) -> Table:
    return Table(name, metadata, *cols)


def _tz() -> DateTime:
    return DateTime(timezone=True)


app_user = _t("app_user", Column("id", UUID(as_uuid=True), primary_key=True), Column("login", Text),
              Column("display_name", Text), Column("role", Text), Column("totp_secret_encrypted", BYTEA),
              Column("active", Boolean), Column("created_at", _tz()))
audit_log = _t("audit_log", Column("id", BigInteger, primary_key=True), Column("at", _tz()),
               Column("user_id", UUID(as_uuid=True)), Column("action", Text), Column("entity", Text),
               Column("entity_id", Text), Column("fields", TEXT_ARRAY))

carer = _t("carer", Column("id", Text, primary_key=True), Column("display_name", Text), Column("active", Boolean),
           Column("transport_type", Text), Column("deactivated_at", _tz()))
carer_team = _t("carer_team", Column("carer_id", Text, ForeignKey("carer.id"), primary_key=True),
                Column("team", Text, primary_key=True), Column("position", Integer))
carer_contract = _t("carer_contract", Column("carer_id", Text, ForeignKey("carer.id"), primary_key=True),
                    Column("contract_id", Text, primary_key=True), Column("start_date", Date),
                    Column("finish_date", Date))
leave = _t("leave", Column("id", Text, primary_key=True), Column("carer_id", Text, ForeignKey("carer.id")),
           Column("start_at", DateTime), Column("finish_at", DateTime), Column("approved", Boolean),
           Column("declined", Boolean))
client = _t("client", Column("id", Text, primary_key=True), Column("reference_code", Text),
            Column("short_name", Text), Column("team", Text), Column("active", Boolean),
            Column("deactivated_at", _tz()))
client_location = _t("client_location", Column("client_id", Text, ForeignKey("client.id"), primary_key=True),
                     Column("postcode", Text), Column("latitude", Float), Column("longitude", Float))

booking_import = _t("booking_import", Column("id", UUID(as_uuid=True), primary_key=True),
                    Column("uploaded_by", UUID(as_uuid=True)), Column("created_at", _tz()),
                    Column("file_sha256", Text), Column("date_from", Date), Column("date_to", Date),
                    Column("row_count", Integer), Column("booking_count", Integer))
booking = _t("booking", Column("import_id", UUID(as_uuid=True), ForeignKey("booking_import.id"), primary_key=True),
             Column("booking_id", Text, primary_key=True), Column("client_id", Text),
             Column("booking_date", Date), Column("start_time", Time), Column("length_min", Integer),
             Column("booking_type", Text), Column("expected_carers", Integer), Column("cancelled", Boolean),
             Column("team", Text))
booking_carer = _t("booking_carer", Column("id", BigInteger, primary_key=True),
                   Column("import_id", UUID(as_uuid=True)), Column("booking_id", Text),
                   Column("carer_id", Text), Column("unmatched_name", Text))
sync_run = _t("sync_run", Column("id", BigInteger, primary_key=True), Column("started_at", _tz()),
              Column("finished_at", _tz()), Column("kind", Text), Column("status", Text), Column("counts", JSONB))

carer_settings = _t("carer_settings", Column("carer_id", Text, ForeignKey("carer.id"), primary_key=True),
                    Column("position", Integer), Column("working_hours", JSONB), Column("weekly_max_hours", Float),
                    Column("max_days_week", Integer),
                    Column("available_any_time", Boolean), Column("skills", TEXT_ARRAY), Column("dbs_expiry", Date),
                    Column("training_expiry", Date), Column("contract_start_date", Date),
                    Column("contract_finish_date", Date))
client_rules = _t("client_rules", Column("client_id", Text, ForeignKey("client.id"), primary_key=True),
                  Column("position", Integer), Column("gender_preference", Text),
                  Column("required_skills", TEXT_ARRAY), Column("time_critical_booking_types", TEXT_ARRAY))
client_carer_rule = _t("client_carer_rule", Column("client_id", Text, ForeignKey("client.id"), primary_key=True),
                       Column("carer_id", Text, primary_key=True), Column("kind", Text, primary_key=True),
                       Column("position", Integer), Column("set_by", UUID(as_uuid=True)), Column("set_at", _tz()))
carer_name_match = _t("carer_name_match", Column("position", Integer, primary_key=True),
                      Column("booking_name", Text), Column("carer_id", Text))
agency_settings = _t("agency_settings", Column("key", Text, primary_key=True), Column("value", JSONB))
settings_meta = _t("settings_meta", Column("key", Text, primary_key=True), Column("value", JSONB))

client_schedule = _t("client_schedule", Column("client_id", Text, primary_key=True), Column("position", Integer),
                     Column("client_ref", Text), Column("confirmed", Boolean), Column("learned_from", TEXT_ARRAY),
                     Column("updated_at", Text))
schedule_slot = _t("schedule_slot", Column("id", BigInteger, primary_key=True),
                   Column("client_id", Text, ForeignKey("client_schedule.client_id")), Column("position", Integer),
                   Column("visit_id", Text), Column("days", TEXT_ARRAY), Column("start_time", Text),
                   Column("duration_min", Integer), Column("booking_type", Text), Column("carers_needed", Integer),
                   Column("repeat", Text), Column("fortnight_anchor", Date),
                   Column("suggested_carer_ids", TEXT_ARRAY), Column("confirmed_carer_ids", TEXT_ARRAY))

engine_run = _t("engine_run", Column("id", UUID(as_uuid=True), primary_key=True), Column("mode", Text),
                Column("week_start", Date), Column("settings_sha256", Text),
                Column("import_id", UUID(as_uuid=True), ForeignKey("booking_import.id")),
                Column("started_by", UUID(as_uuid=True)), Column("started_at", _tz()), Column("status", Text),
                Column("summary", JSONB))
suggestion = _t("suggestion", Column("id", BigInteger, primary_key=True),
                Column("run_id", UUID(as_uuid=True), ForeignKey("engine_run.id")), Column("booking_id", Text),
                Column("current_carer_ids", TEXT_ARRAY), Column("suggested_carer_ids", TEXT_ARRAY),
                Column("shift_minutes", Integer), Column("reason", Text))
feedback = _t("feedback", Column("id", BigInteger, primary_key=True),
              Column("suggestion_id", BigInteger, ForeignKey("suggestion.id")), Column("decision", Text),
              Column("final_carer_ids", TEXT_ARRAY), Column("reason_code", Text),
              Column("decided_by", UUID(as_uuid=True)), Column("decided_at", _tz()))
