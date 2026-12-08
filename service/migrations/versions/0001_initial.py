"""Initial schema (docs/DATABASE.md "Tables"), roles and the append-only audit log.

Revision ID: 0001
Revises:
"""
import os

from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

SCHEMA = """
CREATE TABLE app_user (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    login text NOT NULL UNIQUE,
    display_name text NOT NULL,
    role text NOT NULL CHECK (role IN ('coordinator', 'manager', 'admin')),
    totp_secret_encrypted bytea,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE audit_log (
    id bigserial PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    user_id uuid,
    action text NOT NULL CHECK (action IN ('view', 'create', 'update', 'delete', 'export', 'import', 'login')),
    entity text NOT NULL,
    entity_id text,
    fields text[] NOT NULL DEFAULT '{}'
);

CREATE TABLE carer (
    id text PRIMARY KEY,
    display_name text NOT NULL DEFAULT '',
    active boolean NOT NULL DEFAULT true,
    transport_type text,
    deactivated_at timestamptz
);
CREATE TABLE carer_team (
    carer_id text NOT NULL REFERENCES carer ON DELETE CASCADE,
    team text NOT NULL,
    position integer NOT NULL DEFAULT 0,
    PRIMARY KEY (carer_id, team)
);
CREATE TABLE carer_contract (
    carer_id text NOT NULL REFERENCES carer ON DELETE CASCADE,
    contract_id text NOT NULL,
    start_date date,
    finish_date date,
    PRIMARY KEY (carer_id, contract_id)
);
CREATE TABLE leave (
    id text PRIMARY KEY,
    carer_id text NOT NULL REFERENCES carer ON DELETE CASCADE,
    start_at timestamp NOT NULL,
    finish_at timestamp NOT NULL,
    approved boolean NOT NULL DEFAULT false,
    declined boolean NOT NULL DEFAULT false
);
CREATE TABLE client (
    id text PRIMARY KEY,
    reference_code text NOT NULL DEFAULT '',
    short_name text NOT NULL DEFAULT '',
    team text NOT NULL DEFAULT '',
    active boolean NOT NULL DEFAULT true,
    deactivated_at timestamptz
);
CREATE TABLE client_location (
    client_id text PRIMARY KEY REFERENCES client ON DELETE CASCADE,
    postcode text,
    latitude double precision,
    longitude double precision
);

CREATE TABLE booking_import (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    uploaded_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    file_sha256 text NOT NULL,
    date_from date,
    date_to date,
    row_count integer NOT NULL DEFAULT 0,
    booking_count integer NOT NULL DEFAULT 0
);
CREATE TABLE booking (
    import_id uuid NOT NULL REFERENCES booking_import ON DELETE CASCADE,
    booking_id text NOT NULL,
    client_id text NOT NULL,
    booking_date date NOT NULL,
    start_time time NOT NULL,
    length_min integer NOT NULL,
    booking_type text NOT NULL DEFAULT '',
    expected_carers integer NOT NULL DEFAULT 1,
    cancelled boolean NOT NULL DEFAULT false,
    team text NOT NULL DEFAULT '',
    PRIMARY KEY (import_id, booking_id)
);
CREATE TABLE booking_carer (
    id bigserial PRIMARY KEY,
    import_id uuid NOT NULL,
    booking_id text NOT NULL,
    carer_id text,
    unmatched_name text,
    FOREIGN KEY (import_id, booking_id) REFERENCES booking ON DELETE CASCADE,
    CHECK (carer_id IS NOT NULL OR unmatched_name IS NOT NULL)
);
CREATE TABLE sync_run (
    id bigserial PRIMARY KEY,
    started_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    kind text NOT NULL,
    status text NOT NULL,
    counts jsonb NOT NULL DEFAULT '{}'
);

CREATE TABLE carer_settings (
    carer_id text PRIMARY KEY REFERENCES carer ON DELETE CASCADE,
    position integer NOT NULL DEFAULT 0,
    working_hours jsonb NOT NULL DEFAULT '{}',
    weekly_max_hours double precision,
    available_any_time boolean NOT NULL DEFAULT true,
    skills text[] NOT NULL DEFAULT '{}',
    dbs_expiry date,
    training_expiry date,
    contract_start_date date,
    contract_finish_date date
);
CREATE TABLE client_rules (
    client_id text PRIMARY KEY REFERENCES client ON DELETE CASCADE,
    position integer NOT NULL DEFAULT 0,
    gender_preference text CHECK (gender_preference IN ('female', 'male')),
    required_skills text[] NOT NULL DEFAULT '{}',
    time_critical_booking_types text[] NOT NULL DEFAULT '{}'
);
CREATE TABLE client_carer_rule (
    client_id text NOT NULL REFERENCES client ON DELETE CASCADE,
    carer_id text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('do_not_send', 'safeguarding_bar')),
    position integer NOT NULL DEFAULT 0,
    set_by uuid,
    set_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (client_id, kind, carer_id)
);
CREATE TABLE carer_name_match (
    position integer PRIMARY KEY,
    booking_name text NOT NULL,
    carer_id text NOT NULL
);
CREATE TABLE agency_settings (
    key text PRIMARY KEY,
    value jsonb
);
CREATE TABLE settings_meta (
    key text PRIMARY KEY,
    value jsonb
);

CREATE TABLE client_schedule (
    client_id text PRIMARY KEY,
    position integer NOT NULL DEFAULT 0,
    client_ref text NOT NULL DEFAULT '',
    confirmed boolean NOT NULL DEFAULT false,
    learned_from text[] NOT NULL DEFAULT '{}',
    updated_at text
);
CREATE TABLE schedule_slot (
    id bigserial PRIMARY KEY,
    client_id text NOT NULL REFERENCES client_schedule ON DELETE CASCADE,
    position integer NOT NULL DEFAULT 0,
    visit_id text NOT NULL,
    days text[] NOT NULL,
    start_time text NOT NULL,
    duration_min integer NOT NULL,
    booking_type text NOT NULL DEFAULT '',
    carers_needed integer NOT NULL DEFAULT 1,
    repeat text NOT NULL DEFAULT 'weekly' CHECK (repeat IN ('weekly', 'fortnightly')),
    fortnight_anchor date,
    suggested_carer_ids text[] NOT NULL DEFAULT '{}',
    confirmed_carer_ids text[] NOT NULL DEFAULT '{}'
);

CREATE TABLE engine_run (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    mode text NOT NULL,
    week_start date NOT NULL,
    settings_sha256 text,
    import_id uuid REFERENCES booking_import ON DELETE SET NULL,
    started_by uuid,
    started_at timestamptz NOT NULL DEFAULT now(),
    status text NOT NULL DEFAULT 'running',
    summary jsonb NOT NULL DEFAULT '{}'
);
CREATE TABLE suggestion (
    id bigserial PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES engine_run ON DELETE CASCADE,
    booking_id text NOT NULL,
    current_carer_ids text[] NOT NULL DEFAULT '{}',
    suggested_carer_ids text[] NOT NULL DEFAULT '{}',
    shift_minutes integer NOT NULL DEFAULT 0,
    reason text NOT NULL DEFAULT ''
);
CREATE TABLE feedback (
    id bigserial PRIMARY KEY,
    suggestion_id bigint NOT NULL REFERENCES suggestion ON DELETE CASCADE,
    decision text NOT NULL CHECK (decision IN ('accepted', 'changed', 'rejected')),
    final_carer_ids text[] NOT NULL DEFAULT '{}',
    reason_code text,
    decided_by uuid,
    decided_at timestamptz NOT NULL DEFAULT now()
);

-- audit_log is append-only: the trigger rejects UPDATE, DELETE and TRUNCATE for everyone,
-- including the owner; the app role also has no such privileges.
CREATE FUNCTION audit_log_reject() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    RAISE EXCEPTION 'audit_log is append-only: % not allowed', TG_OP;
END $fn$;
CREATE TRIGGER audit_log_no_change BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_reject();
CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION audit_log_reject();
"""

GRANTS = """
GRANT USAGE ON SCHEMA public TO loidis_app, loidis_audit_reader;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO loidis_app;
REVOKE ALL ON audit_log FROM loidis_app;
GRANT INSERT ON audit_log TO loidis_app;
REVOKE ALL ON alembic_version FROM loidis_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO loidis_app;
GRANT SELECT ON audit_log TO loidis_audit_reader;
"""


def _script(sql: str) -> None:
    """Run several statements at once, in the migration's own transaction (psycopg's simple
    query protocol; SQLAlchemy's exec_driver_sql would send them as one prepared statement)."""
    op.get_bind().connection.driver_connection.execute(sql)


def _role(name: str, password_var: str) -> None:
    """Create the login role, or reset its password if it exists. Passwords come from the
    environment, never from this file."""
    password = os.environ.get(password_var)
    if not password:
        raise RuntimeError(f"{password_var} must be set to run this migration (see service/.env.example).")
    conn = op.get_bind()
    exists = conn.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :n"), {"n": name}).scalar()
    verb = "ALTER ROLE %I LOGIN PASSWORD %L" if exists else "CREATE ROLE %I LOGIN PASSWORD %L"
    stmt = conn.execute(sa.text("SELECT format(CAST(:v AS text), CAST(:n AS text), CAST(:p AS text))"),
                        {"v": verb, "n": name, "p": password}).scalar()
    _script(stmt)


def upgrade() -> None:
    _role("loidis_app", "LOIDIS_DB_APP_PASSWORD")
    _role("loidis_audit_reader", "LOIDIS_DB_AUDIT_READER_PASSWORD")
    _script(SCHEMA)
    _script(GRANTS)


def downgrade() -> None:
    # Roles are kept (they are cluster-wide); the tables, trigger function and their data go.
    _script("""
        DROP TABLE feedback, suggestion, engine_run, schedule_slot, client_schedule, settings_meta,
            agency_settings, carer_name_match, client_carer_rule, client_rules, carer_settings, sync_run,
            booking_carer, booking, booking_import, client_location, client, leave, carer_contract,
            carer_team, carer, audit_log, app_user CASCADE;
        DROP FUNCTION audit_log_reject();
    """)
