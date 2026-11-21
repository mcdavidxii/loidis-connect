"""The settings file in the database: import a SettingsFile into the tables and export it
back unchanged (docs/DATABASE.md, build order step 1).

Import replaces the stored settings with the file's contents, in one transaction. Both
directions check the user's role and write an audit row (field names only).

Safeguarding bars (decision of 2026-11-15) are manager-only: export leaves them out for
anyone without `read_safeguarding`; import refuses a file that carries bars unless the user
has `write_safeguarding`, and keeps the stored bars when it is a coordinator importing.
"""

from __future__ import annotations

import json
from datetime import date

from sqlalchemy import Connection, delete, func, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import audit
from . import db_schema as t
from .access import PermissionDenied, User, can, require
from .settings_file import SETTINGS_VERSION, SettingsFile

SETTINGS_FIELDS = ["agency", "carers", "clients", "carer_name_matches", "client_schedules"]


def import_settings(conn: Connection, sf: SettingsFile, user: User) -> dict[str, int]:
    """Replace the stored settings with `sf`. Returns row counts."""
    require(user, "write_settings")
    has_bars = any(c.safeguarding_bar for c in sf.clients)
    may_write_bars = can(user, "write_safeguarding")
    if has_bars and not may_write_bars:
        raise PermissionDenied("write_safeguarding")

    carer_ids = [c.id for c in sf.carers]
    for table in (t.carer_settings, t.client_rules, t.carer_name_match, t.agency_settings, t.settings_meta):
        conn.execute(delete(table))
    conn.execute(delete(t.client_schedule))  # slots go with it (ON DELETE CASCADE)
    kinds = ["do_not_send", "safeguarding_bar"] if may_write_bars else ["do_not_send"]
    conn.execute(delete(t.client_carer_rule).where(t.client_carer_rule.c.kind.in_(kinds)))
    if carer_ids:
        conn.execute(delete(t.carer_team).where(t.carer_team.c.carer_id.in_(carer_ids)))

    for pos, c in enumerate(sf.carers):
        gone = None if c.active else func.coalesce(t.carer.c.deactivated_at, func.now())
        conn.execute(pg_insert(t.carer).values(id=c.id, display_name=c.name, active=c.active, deactivated_at=gone)
                     .on_conflict_do_update(index_elements=["id"], set_={
                         "display_name": c.name, "active": c.active, "deactivated_at": gone}))
        for tp, team in enumerate(dict.fromkeys(c.teams)):
            conn.execute(insert(t.carer_team).values(carer_id=c.id, team=team, position=tp))
        conn.execute(insert(t.carer_settings).values(
            carer_id=c.id, position=pos, working_hours=c.working_hours, weekly_max_hours=c.weekly_max_hours,
            max_days_week=c.max_days_week,
            available_any_time=c.available_any_time, skills=list(c.skills), dbs_expiry=c.dbs_expiry,
            training_expiry=c.training_expiry, contract_start_date=c.contract_start_date,
            contract_finish_date=c.contract_finish_date))

    for pos, c in enumerate(sf.clients):
        conn.execute(pg_insert(t.client).values(id=c.id, reference_code=c.ref, team=c.team)
                     .on_conflict_do_update(index_elements=["id"], set_={"reference_code": c.ref, "team": c.team}))
        conn.execute(insert(t.client_rules).values(
            client_id=c.id, position=pos, gender_preference=c.gender_preference,
            required_skills=list(c.required_skills),
            time_critical_booking_types=list(c.time_critical_booking_types)))
        lists = [("do_not_send", c.do_not_send)] + ([("safeguarding_bar", c.safeguarding_bar)] if may_write_bars else [])
        for kind, ids in lists:
            for rp, carer_id in enumerate(dict.fromkeys(ids)):
                conn.execute(insert(t.client_carer_rule).values(
                    client_id=c.id, carer_id=carer_id, kind=kind, position=rp, set_by=user.id))

    for pos, m in enumerate(sf.carer_name_matches):
        conn.execute(insert(t.carer_name_match).values(
            position=pos, booking_name=m["booking_name"], carer_id=m["carer_id"]))

    for key, value in sf.agency.items():
        conn.execute(insert(t.agency_settings).values(key=key, value=value))
    for key, value in (("saved_at", sf.saved_at), ("tolerance_defaulted", sf.tolerance_defaulted)):
        conn.execute(insert(t.settings_meta).values(key=key, value=value))

    slots = 0
    for pos, (cid, sch) in enumerate(sf.client_schedules.items()):
        conn.execute(insert(t.client_schedule).values(
            client_id=cid, position=pos, client_ref=sch.client_ref, confirmed=sch.confirmed,
            learned_from=list(sch.learned_from), updated_at=sch.updated_at))
        for vp, v in enumerate(sch.visits):
            slots += 1
            conn.execute(insert(t.schedule_slot).values(
                client_id=cid, position=vp, visit_id=v.id, days=list(v.days), start_time=v.start,
                duration_min=v.duration_min, booking_type=v.booking_type, carers_needed=v.carers_needed,
                repeat=v.repeat, fortnight_anchor=v.fortnight_anchor))

    audit.record(conn, user.id, "import", "settings_file", None, SETTINGS_FIELDS)
    return {"carers": len(sf.carers), "clients": len(sf.clients), "carer_name_matches": len(sf.carer_name_matches),
            "client_schedules": len(sf.client_schedules), "schedule_slots": slots, "agency_settings": len(sf.agency)}


def _iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def export_settings(conn: Connection, user: User) -> SettingsFile:
    """The stored settings as a SettingsFile. Safeguarding bars are included only for a user
    with `read_safeguarding`."""
    require(user, "read_personal")
    with_bars = can(user, "read_safeguarding")

    agency = {k: v for k, v in conn.execute(select(t.agency_settings.c.key, t.agency_settings.c.value))}
    meta = {k: v for k, v in conn.execute(select(t.settings_meta.c.key, t.settings_meta.c.value))}
    if meta.get("tolerance_defaulted", True):
        agency.pop("arrival_tolerance_minutes", None)  # the file did not set it; from_dict restores the default

    teams: dict[str, list[str]] = {}
    for r in conn.execute(select(t.carer_team).order_by(t.carer_team.c.carer_id, t.carer_team.c.position)):
        teams.setdefault(r.carer_id, []).append(r.team)
    carers = []
    q = (select(t.carer_settings, t.carer.c.display_name, t.carer.c.active)
         .join(t.carer, t.carer.c.id == t.carer_settings.c.carer_id).order_by(t.carer_settings.c.position))
    for r in conn.execute(q):
        carers.append({
            "id": r.carer_id, "name": r.display_name, "teams": teams.get(r.carer_id, []),
            "working_hours": r.working_hours, "weekly_max_hours": r.weekly_max_hours, "max_days_week": r.max_days_week, "skills": list(r.skills),
            "dbs_expiry": _iso(r.dbs_expiry), "training_expiry": _iso(r.training_expiry),
            "contract_start_date": _iso(r.contract_start_date), "contract_finish_date": _iso(r.contract_finish_date),
            "active": r.active, "available_any_time": r.available_any_time})

    rules: dict[tuple[str, str], list[str]] = {}
    for r in conn.execute(select(t.client_carer_rule).order_by(t.client_carer_rule.c.position)):
        rules.setdefault((r.client_id, r.kind), []).append(r.carer_id)
    clients = []
    q = (select(t.client_rules, t.client.c.reference_code, t.client.c.team)
         .join(t.client, t.client.c.id == t.client_rules.c.client_id).order_by(t.client_rules.c.position))
    for r in conn.execute(q):
        clients.append({
            "id": r.client_id, "ref": r.reference_code, "team": r.team, "gender_preference": r.gender_preference,
            "do_not_send": rules.get((r.client_id, "do_not_send"), []),
            "safeguarding_bar": rules.get((r.client_id, "safeguarding_bar"), []) if with_bars else [],
            "required_skills": list(r.required_skills),
            "time_critical_booking_types": list(r.time_critical_booking_types)})

    matches = [{"booking_name": r.booking_name, "carer_id": r.carer_id}
               for r in conn.execute(select(t.carer_name_match).order_by(t.carer_name_match.c.position))]

    visits: dict[str, list[dict]] = {}
    for r in conn.execute(select(t.schedule_slot).order_by(t.schedule_slot.c.client_id, t.schedule_slot.c.position)):
        visits.setdefault(r.client_id, []).append({
            "id": r.visit_id, "days": list(r.days), "start": r.start_time, "duration_min": r.duration_min,
            "booking_type": r.booking_type, "carers_needed": r.carers_needed, "repeat": r.repeat,
            "fortnight_anchor": _iso(r.fortnight_anchor)})
    schedules = {
        r.client_id: {"client_ref": r.client_ref, "confirmed": r.confirmed, "learned_from": list(r.learned_from),
                      "updated_at": r.updated_at, "visits": visits.get(r.client_id, [])}
        for r in conn.execute(select(t.client_schedule).order_by(t.client_schedule.c.position))}

    raw = {"version": SETTINGS_VERSION, "saved_at": meta.get("saved_at"), "agency": agency, "carers": carers,
           "clients": clients, "carer_name_matches": matches, "client_schedules": schedules}
    audit.record(conn, user.id, "export", "settings_file", None, SETTINGS_FIELDS)
    return SettingsFile.from_dict(json.loads(json.dumps(raw)))
