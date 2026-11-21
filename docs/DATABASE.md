# Database design (draft)

Status: **proposed 2026-11-18, for review.** Replaces "No database for now" in
[`MVP.md`](MVP.md) once agreed; see [`DECISIONS.md`](DECISIONS.md). B2 (made-up data) is
built in `service/`, see "Build order" and "How to run it locally"; nothing uses it yet. This is general guidance, not legal advice.

## Why now

The engine test ran without a database: each run was upload, run, download, and the
coordinator kept a settings file. The direction agreed on 2026-11-18 needs memory that a
file cannot give safely:

- **Regular carers per timetable slot:** learned from 6 to 8 weeks of bookings, then
  confirmed by the coordinator.
- **Feedback from trials:** what the coordinator accepted, changed or rejected, and why.
- **Read-only sync from CareLineLive on a schedule:** carers, teams, carer contract dates
  and leave (for example, noticing approved leave and suggesting cover).
- **No more settings file:** it can be lost, go stale or be copied around.

## Ground rules

1. **Store only what the rota needs.** No care plans, health details, medication,
   contacts (next of kin, GP, power of attorney), NHS numbers, DBS numbers, dates of
   birth, payroll or free-text notes about clients. Client addresses are reduced to a
   postcode and map coordinates (all the road routing needs).
2. **Treat everything stored as sensitive.** A client's name and postcode alone show
   that the person receives care.
3. **CareLineLive's IDs are the keys** (carer, client and booking UUIDs). Names sit in
   one column per table, so they are easy to find, export or erase.
4. **One owner of the database: the Python service.** The Next.js app never connects
   to PostgreSQL. It calls the service, which checks the user's role and writes the
   audit log. One place for access control and auditing, at the cost of every screen
   going through the service API.
5. **Loidis only.** No agency column, as decided on 2026-11-17. Adding a second agency
   later means adding one.
6. **Real data goes in only after the security checklist below is signed off by the
   user**, and after the data processing agreement with Loidis is in place
   (`COMPLIANCE.md` item 3).

## Hosting

**For now: locally on the developer's PC** (user, 2026-11-18). PostgreSQL runs in a
Docker container, like the road-routing containers, and this is enough for the trial
phase, where the user runs the engine and enters the results into CareLineLive. Rules
for the local set-up:

- PostgreSQL listens on **127.0.0.1 only**.
- Its data folder and any backups sit **outside OneDrive** (or any other synced folder),
  on a disk with **BitLocker** turned on.
- Backups go on an encrypted external drive, kept apart from the PC.
- The Windows account has a password, and the screen locks when the PC is left.

The server comes later, when the coordinator needs to use it from their own computer.

**Later: our own server**, a **Hetzner server in Germany**, with the user as the only
administrator; backups to be decided (user, 2026-11-18).

**This differs from the hosting decision of 2026-11-17, which said "UK region".**
- **Made-up data (B2):** Germany is fine.
- **Real data:** first check whether Loidis's council contracts require UK-only hosting
  (`COMPLIANCE.md` item 1, and item 7, UK vs EEA). If they do, real data needs a UK host.
  Hetzner has no UK data centre, as far as we know; confirm on their site.
- **Hetzner becomes a sub-processor.** That needs Hetzner's data processing agreement in
  place, and Loidis told about it, before real data. This is not legal advice.
- **Keep it portable.** Run everything in containers, with the database restorable from a
  backup, so moving to a UK host later is a restore rather than a rebuild.

- PostgreSQL 16, **listening only on the server itself** (or a private network), never
  on the internet.
- **Disk encryption** on the server, and **encrypted backups** stored somewhere
  separate.
- The database password and the CareLineLive token are server environment settings,
  never in the repo.

## Tables

Names are illustrative; the build may adjust them. *Personal* marks columns holding
personal data.

### People and access
| Table | Holds |
|---|---|
| `app_user` | Login, display name *(personal)*, role, two-factor secret (encrypted), active |
| `audit_log` | Append-only: when, who, action (view, create, update, delete, export, login), entity type and ID, what changed as field names only (no values). See "Audit". |

Roles:
- **coordinator:** plans, imports, enters settings.
- **manager:** everything a coordinator does, plus safeguarding bars and user management.
- **admin:** the dev team; no access to personal data screens unless granted for support, and that access is audited.

### From CareLineLive (read-only sync and exports)
| Table | Holds | Source |
|---|---|---|
| `carer` | CareLineLive carer ID, display name *(personal)*, active, transport type | API `GET /carers` |
| `carer_team` | Carer ID, team | API `/carers/{carer}/teams` |
| `carer_contract` | Carer ID, contract ID, start date, finish date | API `/carers/{carer}/contracts` |
| `leave` | Leave ID, carer ID, start, finish, approved, declined | API `GET /leaves` |
| `client` | CareLineLive client ID, reference code, short name ("Surname, I") *(personal)*, team, active | API `GET /clients`; bookings export |
| `client_location` | Client ID, postcode, latitude, longitude *(personal)* | API preferred address, reduced to postcode and coordinates |
| `booking_import` | One row per uploaded bookings export: who, when, file fingerprint, dates covered, row counts | Upload |
| `booking` | Import ID, booking ID, client ID, date, start, length, booking type, expected carers, cancelled, team | Bookings CSV |
| `booking_carer` | Import ID, booking ID, carer ID (or unmatched name) *(personal)* | Bookings CSV |
| `sync_run` | Each API sync: when, what, counts, status (no personal data) | Sync job |

### Entered by the coordinator (today's settings file)
| Table | Holds |
|---|---|
| `carer_settings` | Working hours, weekly maximum, available any time, skills, DBS expiry date, training expiry date, gender *(personal)* |
| `client_rules` | Gender preference, required skills, time-critical booking types |
| `client_carer_rule` | Client ID, carer ID, kind (`do_not_send` or `safeguarding_bar`), who set it and when. **Safeguarding bars are visible to managers only**, and are never suggested (decision of 2026-11-15) |
| `carer_name_match` | Name as it appears in exports, mapped to a carer ID |
| `agency_settings` | Engine settings (costs, tolerance, etc.), one row per setting |

### Plans, suggestions and feedback
| Table | Holds |
|---|---|
| `schedule_slot` | Client ID, weekday, start, length, booking type, carers needed, weekly or fortnightly (with anchor week), confirmed, learned from which weeks, **suggested regular carer(s)**, **confirmed regular carer(s)** |
| `engine_run` | Mode, week, settings used, import used, who started it, when, status, summary figures |
| `suggestion` | Run ID, booking ID, current carer(s), suggested carer(s), time shift, reason |
| `feedback` | Suggestion ID, decision (accepted, changed, rejected), final carer(s), reason chosen from a list, who and when |

## Audit

`COMPLIANCE.md` requires an append-only log of every view, create, change and delete of
personal data.

- The service writes one `audit_log` row per request that **reads or changes** personal
  data, and per export or download.
- The app's database role can only **insert** into `audit_log`: no update or delete
  rights, plus a trigger that rejects both. A separate role reads it for review.
- Rows record entity type, ID and field names, never personal values, so the log does
  not become a second copy of the data.

## Retention (placeholders until Loidis's retention schedule exists)

`COMPLIANCE.md` item 9 makes retention Loidis's decision. Until then, proposed values,
all to confirm:

| Data | Proposed | Why |
|---|---|---|
| Bookings imports and their rows | 26 weeks | Learning timetables needs 6 to 8 weeks; continuity looks back 4 |
| Engine runs, suggestions, feedback | 26 weeks | Enough to measure trials |
| Leave, contracts, carers, clients | While active, then 26 weeks | Planning only |
| Audit log | To be set by Loidis | Not decided here |

A nightly job deletes what is past its period and records counts (not names) in
`sync_run`.

## Security checklist before real data (user signs off)

- [ ] Data processing agreement with Loidis signed (`COMPLIANCE.md` item 3)
- [ ] Loidis's DPIA covers this system, or Loidis confirms none is needed (Loidis's call, item 6)
- [ ] Hosting location allowed by Loidis's council contracts (Germany, or move to a UK host); Hetzner's data processing agreement in place and Loidis told
- [ ] A second, emergency administrator (or sealed credentials) agreed, so access does not depend on one person
- [ ] PostgreSQL not reachable from the internet; TLS on the web app
- [ ] Disk encryption on, encrypted backups stored separately, one restore tested
- [ ] Two-factor login for every user; session timeout
- [ ] Roles enforced in the service, with tests; safeguarding bars manager-only
- [ ] Audit log append-only, with tests; no personal data in logs (checked)
- [ ] Retention job running with agreed periods
- [ ] CareLineLive token from a view-only user, stored only on the server

## Build order

1. **B2, made-up data only (built 2026-11-18, local; see "How to run it locally"):** schema and migrations (Alembic), PostgreSQL in a local
   container for development, data access in the Python service, audit log with its
   permissions, role checks, retention job, and tests for all of it. Import an existing
   settings file into the tables, and export it back, so nothing is lost in the move.
2. **Read-only sync jobs** for carers, teams, contracts and leave (GET only, per
   `CLAUDE.md` rule 2), against made-up responses in tests.
3. **B3:** the checklist above, then real data.

The trial with Roster Plans keeps using today's upload, run and download flow until B3
is done, so it does not wait for the database.

## How to run it locally

Everything is in `service/`; commands in [`service/README.md`](../service/README.md).

- `docker compose up -d db` starts PostgreSQL 16 on **127.0.0.1:5433** with the named volume
  `loidis_pgdata` (in Docker Desktop's disk, not in the repo or OneDrive). Passwords come from
  `service/.env` (git-ignored; placeholders in `service/.env.example`).
- `python -m alembic upgrade head` (as the owner role) creates the tables, the `loidis_app` role
  (no UPDATE or DELETE on `audit_log`) and the read-only `loidis_audit_reader` role.
- Tests use a separate throwaway PostgreSQL (`docker-compose.test.yml`, 127.0.0.1:5434, in memory) and
  skip if it is not running.

**B2 progress** (all with tests on made-up data; nothing wired into the web app or the run flow):
- [x] Local PostgreSQL in Docker, Alembic migration, SQLAlchemy Core (no ORM)
- [x] Tables from "Tables" above (see the notes below for the differences)
- [x] Audit log: insert-only role, rejecting trigger, `audit.record` (field names only)
- [x] Roles and `require(user, permission)`; safeguarding bars manager-only
- [x] Settings file (version 2) in and out of the tables, lossless
- [x] Retention function (26-week placeholders); counts only, in `sync_run`
- [ ] Nightly scheduling of the retention job; login, two-factor and wiring roles into the API
- [ ] Data access for bookings, runs, suggestions and feedback (tables exist, no code yet)

**Where the build differs from the table list:** keys are text (CareLineLive IDs; the made-up data
uses IDs like `K001`); `client_schedule` holds a client's schedule header and `schedule_slot` one
row per visit (days as a list); `carer_settings` carries the contract start and finish dates the
settings file holds, so `carer_contract` stays for the later sync; gender is not stored (the
settings file has none); `engine_run` keeps a hash of the settings used, not a copy.

## Open questions

1. Server: Hetzner, Germany, the user administers it (2026-11-18). Still open: whether
   council contracts allow hosting outside the UK, and where backups go (they must be
   stored separately from the server, and the same location question applies to them).
2. Which people get which role (names stay out of the repo; agree them in person).
3. Retention periods (Loidis).
4. Is the audit log reviewed by someone at Loidis, and how often?
