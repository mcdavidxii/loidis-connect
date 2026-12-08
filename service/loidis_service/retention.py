"""Retention (docs/DATABASE.md, "Retention"): delete rows older than the agreed periods and
record counts only in sync_run.

The periods are PLACEHOLDERS (26 weeks) until Loidis sets its retention schedule
(COMPLIANCE.md item 9). The audit log is never purged here: its period is Loidis's decision.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import Connection, delete, text

from . import db_schema as t

DEFAULT_RETENTION_WEEKS = {
    "bookings": 26,  # booking imports and their rows
    "runs": 26,      # engine runs, suggestions, feedback
    "leave": 26,     # leave that finished this long ago
    "carers": 26,    # inactive carers (and their contracts, teams, settings) this long after deactivation
    "clients": 26,   # inactive clients, likewise
}


def purge(conn: Connection, now: datetime | None = None, weeks: dict[str, int] | None = None) -> dict[str, int]:
    """Delete what is past its period; return {table: rows deleted} and log it in sync_run."""
    now = now or datetime.now(timezone.utc)
    periods = {**DEFAULT_RETENTION_WEEKS, **(weeks or {})}
    if set(periods) != set(DEFAULT_RETENTION_WEEKS) or any(
            isinstance(w, bool) or not isinstance(w, int) or w < 0 for w in periods.values()):
        raise ValueError("retention periods must be whole weeks for: " + ", ".join(DEFAULT_RETENTION_WEEKS))
    cutoff = {k: now - timedelta(weeks=w) for k, w in periods.items()}
    started = datetime.now(timezone.utc)
    counts: dict[str, int] = {}

    def run(label: str, stmt) -> None:
        counts[label] = conn.execute(stmt).rowcount

    old_imports = text("SELECT id FROM booking_import WHERE created_at < :c")
    p = {"c": cutoff["bookings"]}
    # children first, so each table's own count is known (the foreign keys would cascade anyway)
    run("booking_carer", text(f"DELETE FROM booking_carer WHERE import_id IN ({old_imports}) ").bindparams(**p))
    run("booking", text(f"DELETE FROM booking WHERE import_id IN ({old_imports}) ").bindparams(**p))
    run("booking_import", text("DELETE FROM booking_import WHERE created_at < :c ").bindparams(**p))

    old_runs = text("SELECT id FROM engine_run WHERE started_at < :c")
    p = {"c": cutoff["runs"]}
    run("feedback", text(f"DELETE FROM feedback WHERE suggestion_id IN "
                         f"(SELECT id FROM suggestion WHERE run_id IN ({old_runs})) ").bindparams(**p))
    run("suggestion", text(f"DELETE FROM suggestion WHERE run_id IN ({old_runs}) ").bindparams(**p))
    run("engine_run", text("DELETE FROM engine_run WHERE started_at < :c ").bindparams(**p))

    run("leave", text("DELETE FROM leave WHERE finish_at < :c ").bindparams(c=cutoff["leave"].replace(tzinfo=None)))

    # inactive people: also remove what refers to them by ID without a foreign key
    gone_carers = [r[0] for r in conn.execute(
        text("DELETE FROM carer WHERE NOT active AND deactivated_at < :c RETURNING id"), {"c": cutoff["carers"]})]
    counts["carer"] = len(gone_carers)
    if gone_carers:
        run("client_carer_rule", delete(t.client_carer_rule).where(t.client_carer_rule.c.carer_id.in_(gone_carers)))
        run("carer_name_match", delete(t.carer_name_match).where(t.carer_name_match.c.carer_id.in_(gone_carers)))
    gone_clients = [r[0] for r in conn.execute(
        text("DELETE FROM client WHERE NOT active AND deactivated_at < :c RETURNING id"), {"c": cutoff["clients"]})]
    counts["client"] = len(gone_clients)
    if gone_clients:
        run("client_schedule", delete(t.client_schedule).where(t.client_schedule.c.client_id.in_(gone_clients)))

    conn.execute(
        text("INSERT INTO sync_run (started_at, finished_at, kind, status, counts) "
             "VALUES (:s, now(), 'retention', 'ok', CAST(:n AS jsonb))"),
        {"s": started, "n": json.dumps(counts)})
    return counts
