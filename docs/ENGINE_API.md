# Engine API (contract between the web app and the Python engine service)

Status: **first version, implemented**, 2026-11-17. Written for the engine test described
in [`MVP.md`](MVP.md). The Python service is in `service/` (see `service/README.md`); the
web app (`web/`) also implements this same contract as a **mock** with made-up data. The
service must match this contract; if it needs to differ, change this file first. Changes
made while building the service are listed under [Service notes](#service-notes).

## Principles

- **Nothing is stored.** Uploaded files and results exist only for the life of a run and
  are deleted by `DELETE /runs/{id}` (the web app sends it when the page closes) and by a
  server-side time limit (the mock uses 30 minutes).
- **No personal data in errors or logs.** Error messages name row counts, column names
  and IDs only, never names, addresses or health details.
- **Read-only towards CareLineLive** (`CLAUDE.md` rule 2). `POST /sync` only makes `GET`
  calls to CareLineLive. The CareLineLive token lives on the server only.
- **The engine only suggests.** Nothing here writes a rota anywhere.
- The browser never talks to this service directly. It calls `/api/engine/...` on the
  Next.js server, which forwards to `ENGINE_API_URL` (or answers from the mock when that
  variable is not set). Paths below are relative to the service root.

Errors are `{ "error": "<plain message>" }` with a 4xx or 5xx status.

## Endpoints

### `GET /health`

`{ "ok": true, "mock": false }`. `mock` is true only for the built-in mock; the web app
shows a "Demo mode" label when it is. The real service adds `"fake_api": true` when it is
running on made-up CareLineLive data (`ENGINE_FAKE_API=1`).

### `POST /runs/preflight`

Accepts a bookings CSV and a settings JSON as multipart `bookings` and `settings`. The Plan screen
uses this preview before starting Improve. The response has `week_start`, `summary`, booked
`carers` and `branches`. The branch rows show booked and eligible staffing under saved hours
for each day. Carer issues cover unmatched names, inactivity, contract dates, saved days off,
working hours and weekly limits. The comparison uses uploaded bookings and saved settings.
Live leave, travel and client requirements are checked in the actual run. No run record is created
for the preview. Carer hours are counted with the engine's own rule (`Problem.counted_minutes`, via
`service/loidis_service/counting.py`): full booking length unless sleep-in counting is configured.

**Access and audit (runs).** `POST /runs/preflight`, `POST /schedules/learn` and `POST /sync` (role permission `read_personal`;
the learn entry's counts are bookings, clients and visit_times rows),
`POST /runs` and `DELETE /runs/{id}` (`run_engine`), `GET /runs/{id}` (`read_personal`) and the
exports (`export_data`) go through `RunGuard` (`service/loidis_service/run_access.py`): a role check
with `access.require`, then one audit entry per personal-data access (action, run ID, field names,
counts; never names). The service has no login yet, so with no `authenticate` function configured the
guard is open and the entries are logged without a user. Once login exists, pass it to `create_app`
(`401` not signed in, `403` role not allowed). Coordinator and manager hold these permissions; admin does not.

### `POST /runs`
`multipart/form-data`:

| Field | Type | Notes |
|---|---|---|
| `source` | `bookings` or `schedules` | Optional, default `bookings`. `schedules` makes a **draft** for a week CareLineLive has not generated yet, from the settings file's `client_schedules` (see [Client schedules](#client-schedules)). |
| `week_start` | `YYYY-MM-DD` | Required with `source=schedules`; must be a Monday (else `400`). |
| `bookings` | file, CSV | Required with `source=bookings`. One week, from CareLineLive Reports > Bookings (the optimised CSV, 27 columns, see [Bookings CSV](#bookings-csv)). Needs a booking ID on every row. The allocated carers are the current rota. Not used with `source=schedules`. |
| `client_list` | file, CSV | Optional, with `source=schedules`: the CareLineLive client CSV (`ClientReferenceCode`, `ClientName`, `ClientDefaultTeam`, `LastCompletedBooking`, `LastScheduleUpdate`, `ClientSuspended`, `SuspensionReason`). Suspended clients are left out of the draft (notice `clients_suspended`); `ClientName` gives the draft its client display names. |
| `draft` | file, CSV | Optional, with `source=bookings`: the `allocation.csv` exported from a draft run. Each real booking is matched to a draft row, matched rows become the current rota, and the run is forced to `mode: "improve"`. Adds `draft_check` to the result (see [Final check against the real week](#final-check-against-the-real-week)). |
| `settings` | file, JSON | Optional. The [settings file](#settings-file). |
| `continuity` | file, xlsx | Optional. Continuity report for the 4 weeks before. Used only when `continuity_shares` is absent or matches nothing. |
| `continuity_shares` | JSON | Optional. `{client id: {carer id: share 0-1}}`, the `continuity_shares` returned by `POST /schedules/learn`. Not valid JSON, or not that shape (shares outside 0-1) is a 422 with a plain message. Unknown client or carer ids are ignored. |
| `mode` | `new` or `improve` | Required with `source=bookings` (forced to `improve` when `draft` is given). With `source=schedules` only `new` makes sense: `improve` is refused with `422` ("Improve my rota needs the bookings that are already in CareLineLive. A draft from client schedules can only make a new rota."); if omitted it is `new`. |
| `change_cost_pence` | int | Improve mode: how much a change must save, in pence. The web app offers 300, 500, 1000 (default) and 2000. A carer's paid time is about 21p a minute. Ignored in `new` mode. |
| `locks` | JSON object | Optional. `{ "<booking_id>": "<carer id>" }`. Those bookings keep that carer. Time-critical bookings (see settings) never move in either mode. |

Returns `201 { "run_id": "<opaque string>" }`. A bad bookings file or settings file is
refused at once with `422` and a plain message (counts and column names only). Problems
found later (for example a carer name that is not matched, see `POST /sync`) end the run
with `status: "failed"` and the same kind of message.

### `GET /runs/{id}`
```json
{ "status": "queued|running|done|failed", "progress": 0.0, "message": "Planning day 3 of 7", "result": { } }
```
`progress` is 0 to 1. `message` is plain text with no personal data (when `status` is
`failed` it says why). `result` is present only when `status` is `done`. Poll every 0.5
to 2 seconds. The planning regions search at the same time. Each region starts with
  seven daily searches. Improve uses additional searches to validate, recover and refine
  coverage. New rota can also retry to recover scarce cover.

### `result`
```json
{
  "mode": "new | improve",
  "change_cost_pence": 1000,
  "teams": { "<team name>": { "<report>": "..." } },
  "comparison": { "engine": { "<metrics>": "..." }, "current": { "<metrics>": "..." } },
  "changes": [ ],
  "time_notes": [ ],
  "warnings": [ { "code": "no_dbs_date", "message": "..." } ],
  "draft": false,
  "draft_check": null
}
```

**`teams[name]` (report)** follows the engine report (`engine/loidis_rota/report.py`,
example `viewer/rota.json`). Teams are planned separately. Fields the web app reads:

- `week_start` (Monday, `YYYY-MM-DD`), `days` (`mon`..`sun`).
- `metrics`: `visits, filled, unfilled, fill_rate, care_hours, travel_hours, miles,
  continuity_rate, hours_min, hours_median, hours_max, hours_stdev, visits_moved`.
  Hours per carer are care hours only (what the weekly maximum limits; travel is in `travel_hours`), each home carer counted once with their hours summed across regions (see Service notes).
- `carers[]`: `id, name, area, gender, skills, contracted_minutes, max_minutes,
  scheduled_minutes, travel_minutes, miles, availability[{day,start,end}], issues[]`.
  `expiry_checks: { dbs, training }` indicates whether each expiry date was supplied.
  Minutes are after midnight; `day` 0 is Monday. **`name` is an addition** to the engine
  report (which has IDs only) so the roster can show names.
- `clients[]`: `id, ref, area, recent_carers[]`. **`ref` is an addition** (the client
  reference code, not a name).
- `visits[]`: `id, booking_id, client_id, day, preferred_start, window, duration,
  carers_needed, kind, booking_type, assigned[], start|null, unfilled_reason,
  unfilled_detail[]`, plus these additions: `current_assigned[]` (carer ids in the
  current rota), `moved` (carer(s) or time differ from the current rota), `locked`
  (time-critical or locked by the coordinator) and `lock_reason`; also `call` (`"morning"`, `"tea"`, `"bed"` or null)
  and `never_late` (true when the visit may not start after its booked time).
  The engine's own `Visit` has `late_window` (integer or null, default null): the most minutes the start may be
  after `start`; null = `window` (symmetric, as before), 0 = never late. `latest = start + min(window, late_window)`;
  `earliest` and `window` are unchanged (window 0 is still time-critical). It is in the Problem JSON; older JSON
  without it loads as null.
- `routes{ <carer id>: { <day>: [ { visit_id, client_id, start, end, travel_before,
  miles_before, shared_with[] } ] } }`.
- `handoff_issues[]`: unresolved Improve my rota checks, each with `visit_ids`, `carer_id`
  (null for a client overlap), `day` and `reason`. Review and Export surface these for the coordinator.

**`comparison`**: the same `metrics` object for the whole agency, once for the engine's
result and once for the current rota scored with the same travel model. The web app
shows the two side by side, with the difference.

**`coverage_check` (Improve)** lists all fully staffed starting bookings by ID, including
bookings outside the planning regions. Their status is `as_booked`, `with_repair` or
`needs_review`. The search preserves the protected visit IDs and keeps both carers on
double-ups. `common_travel` is travel "on the same bookings (estimated route over shared visits)"
(`label`): both plans are priced with one estimated route per carer and day over only the fully
staffed visits common to both, so it is not the travel of either whole plan (use
`comparison` for that). A starting booking in `as_booked` keeps its original carers and start;
`with_repair` stays covered but the carer may differ or the start may move within the allowed
window. If the improved week would lose any booking the validated rota covers, the service shows
the validated week for that region instead and adds the warning `improve_fell_back_to_validated`
(booking IDs and counts only; the run does not fail).

`coverage_check.recovery_by_day` (Improve only) is `[{ region, day, date, status }]`, built from the
engine's `DayResult.recovery` for each day. `status` is plain words: `recovered gaps`
(`accepted`), `no gaps recovered` (`rejected: no gain`), `recovery could not keep every covered
booking, kept the validated day` (`rejected: solver failed`). Days where recovery was not attempted
are omitted. For a region that fell back to the validated rota every day reads
`fell back to validated rota`. No names or booking details.

**`run_record`** contains an effective settings fingerprint, travel mode per planning region,
search seconds per day and counts by unallocated reason. The service logs only the fingerprint,
travel mode values and aggregate counts alongside its usual run timings.

**`changes[]`** (improve mode; empty in new mode), sorted by date and time:
```json
{ "booking_id": "B10060", "client_ref": "CL-009", "date": "2026-11-16",
  "booked_start": "08:05", "new_start": null,
  "from_carers": [], "to_carers": ["Carer H"],
  "kind": "carer", "reason": "fills an unallocated booking" }
```
`kind` is `carer` (a different carer, same time) or `time_with_change` (a new start time,
which then needs `new_start`: a different carer and a new time, or the same carer, with
`from_carers` equal to `to_carers`, whose start must move to fit other changes to their
day). `reason` is short plain
text, for example `saves 18 min travel`, `familiar carer`, `fills an unallocated booking`,
`fairer hours`; more than one may be joined with a comma. Carer fields are display names
because the coordinator applies the change in CareLineLive by hand.

**`time_notes[]`** (improve mode): same carer, only the start time shifts to fit the
travel estimate. Shown as "Tight gaps to check", not as changes.
```json
{ "booking_id": "B10031", "client_ref": "CL-007", "date": "2026-11-17", "carer": "Carer C",
  "booked_start": "08:50", "new_start": "08:58", "kind": "time_note",
  "reason": "Same carer; 8 min later to fit the travel time. Check the gap." }
```

**`warnings[]`**: rules that were not checked because an input is missing, or need
attention (`no_settings`, `no_working_hours`, `no_dbs_date`, `no_training_date`,
`expired`, `no_weekly_max`, `agency_defaults`, `unallocated`). Preferred working days add `off_pattern_days` (counts of carer-days planned outside saved days) and `over_48_hours` (number of carers planned over 48 care hours; needs an opt-out check; the 60 h cap is unchanged); both give counts only. The result also has `working_days`: `{mode, off_pattern_carer_days, off_pattern_carers: [{carer_id, days}], carers_over_48_hours: [{carer_id, hours}]}` (ids only). `POST /runs/preflight` `summary` gains `working_days_mode`, `carer_days_off_pattern`, `over_48_hours` and `over_48_hours_carers` (ids), each carer `off_pattern_days` and `over_48_hours`, and `day_off` is no longer raised in preferred mode. `message` may list carer
IDs, client reference codes and counts, never names. The service also raises
`no_continuity`, `continuity_unreadable`, `missing_address`, `carer_no_location`,
`transport_defaulted`, `clients_not_in_settings`, `unmapped_team`, `cross_region_carers`,
`carer_no_team`, `hours_padded`, `lock_ignored`, `schedule_unconfirmed` and `schedule_missing` (see [Service notes](#service-notes)). The trial's placeholders (DBS and training 2099, empty
rules) must not be used to fill gaps.

### Client schedules

CareLineLive has no API or export for client schedule entries. The service **learns** them from past
bookings, the coordinator **confirms** them, and they live in the settings file
([`client_schedules`](#settings-file)). With them a week can be drafted before CareLineLive has generated it.

#### `POST /schedules/learn`

The response also carries `continuity_shares` (`{client id: {carer id: share 0-1}}`: a carer's
non-cancelled visits to the client / the client's visits that had a carer, names matched to
settings carers as for `carer_weekdays`; IDs and numbers only). Send it back with a run.

`multipart/form-data`: `bookings` (one or more optimised bookings CSVs, repeat the field; any number of weeks, a
file may hold several weeks; each is validated as for `POST /runs` and a bad one is refused with `422` naming the
file number), optional `client_list` (CSV as above), optional `settings` (used to find a client's id from its
reference code). Nothing is stored. Cancelled bookings are ignored. Per client, per weekday and booking type,
bookings are clustered into **slots**: greedy by start time, a booking joins the slot while its start is within 30 min
of the slot's median start (duration and carers needed never split a slot). A slot's start is its median start rounded
to 5 min, its duration the most common and its carers needed the most common (ties: the value seen in the latest
week). When the slot has bookings in the **recent weeks** (below) these three come from those bookings only, else from
all weeks. Then:

- slot present in 2 or more weeks that are all the same parity (a whole number of fortnights apart), with at least 4
  weeks supplied and so a supplied week of the other parity without it: **fortnightly**, `fortnight_anchor` = the first
  week it appears (checked first, otherwise two of four weeks would count as weekly);
- else present in at least `RECENT_MIN` (3) of the **recent weeks** (the last `RECENT_WEEKS` = 4 Monday-weeks covered by
  the bookings supplied), even if new: **weekly**; or present in at least half of the weeks supplied (rounded up) *and*
  in at least one recent week: **weekly**. A visit absent from all recent weeks is not learned (below);
- **varying time** (2026-11-26): when a weekday and booking type has 2 or more slots, none of them recurring, and no
  date has more than one booking of that type, the slots' weeks are combined and judged by the same weekly rules (in at
  least 3 of the recent weeks, or in at least half of all weeks and at least one recent week). If they qualify, ONE
  weekly visit is learned: start = median of the recent-week starts (else all), rounded to 5 minutes; length and carers
  needed as for any slot; `visit_rules` rule `"varying_time"`. Its bookings leave `one_offs`, and a `changed_in_period`
  flag with `change: "variation"` says "booked at varying times (earliest to latest) – planned as one weekly visit at
  HH:MM; check their visits". This is the coordinator booking the same visit at different times from week to week
  (for example 19:15, 19:45, 20:00, 20:30), which split into slots that each missed the rules;
- otherwise **irregular**: its bookings are listed in `one_offs` ("Happened in fewer than half of the weeks supplied, so
  it was not added.") and not added to the schedule. `counts.irregular` is the number of irregular slots and
  `counts.one_offs` the bookings listed.

**Recent-weeks rule** (docs/DECISIONS.md, 2026-11-23). With fewer than 4 weeks supplied it is not used (the older
rules apply unchanged) and `notes` says so. A slot that would qualify on the long run (fortnightly, or in at least half
the weeks) but is absent from all recent weeks is not added to the schedule and is listed in
`possibly_ended`: `{client id: {client_ref, display_name, items: [{day, booking_type, start, repeat, last_seen_week,
weeks_seen}]}}`, for the coordinator to check. `visit_rules` (`{client id: {visit id: {rule, recent_weeks_seen}}}`,
a sibling of `visit_evidence`, which keeps its every-other-week meaning) says which rule qualified each learned visit:
`"recent"` only the recent-weeks rule (in at least 3 of the last 4 weeks but fewer than half of all), `"varying_time"`
the varying-time rule above, else `"long-run"`;
a visit on several days is `"recent"` if any day is. `recent_weeks` lists the Mondays used (empty when not used) and
`counts.possibly_ended` / `counts.recent_only` count the two. Everything stays a proposal until the coordinator confirms.

When the observed date ranges overlap, a fortnightly-looking slot needs at least one shared booking date with
each established weekly slot for the same client, weekday and booking type. Without that evidence, the shifted
occurrences stay in `one_offs` and `observed_start_times`. A weekly slot appears in at least half the supplied
weeks and on both week parities. This rule leaves genuine alternating schedules without a weekly baseline and
changes to a new time after the old pattern ends to the usual repeat rules.

Two weekly candidates with overlapping observation ranges for the same client, weekday and booking type
represent competing times when they never occur together on a booking date. Prefer the candidate observed
in more weeks, using the latest observation to break a tie. Keep the other dates and times for review in
`one_offs` and `observed_start_times`, and flag the weekly split for review. The retained weekly slot also
blocks a conflicting fortnightly candidate when the weekly slot qualified on the shorter window after a move.
Two weekly slots can be retained when booked together.

A slot whose usual time moved by more than 30 min inside the period (an earlier and a later slot on the same weekday
and type that share no week) gives a `changed_in_period` flag ("<Day> <type>: the usual time moved from HH:MM to HH:MM
during the weeks supplied – check their visits"); `counts.changed_in_period`. Only the **later** slot stays in the schedule when it appears in 2 or more weeks (the earlier one is dropped, not listed as irregular), and it is judged weekly or fortnightly on the weeks from its first appearance onwards. If the later slot is in only 1 week, the earlier slot stays as the regular visit, the single booking is listed as irregular, and the flag reads "<Day> <type>: at HH:MM instead of the usual HH:MM in the week of dd/mm – a one-off or a new time? Check their visits". The logs hold counts only.

Groups with the same start, duration, type, carers needed and repeat are merged into one visit with several `days`.
Each returned schedule can also carry `observed_start_times`, a history of booked starts grouped by weekday,
booking type and exact start minute. Each entry has `day`, `booking_type`, `start` (`HH:MM`) and `weeks` (the
ISO Mondays when that start occurred). This history includes one-off times and survives additional learning and
confirmation in the settings file. Observations can include separate visits of the same type on the same day.
The coordinator chooses the start to use in a draft by confirming or editing the visit in `visits`.

`shared_carer_overlap` flags overlapping effective timetable slots for two clients when the imported bookings
show a shared carer on at least two dates. Each affected client gets a flag with `related_client_id` so the
review screen can identify the other visit. The flag is advisory and reflects the most recent learning run.
The allocation engine can still resolve the overlap by moving a flexible visit or assigning another carer.
Returns:
```json
{
  "weeks": ["2026-10-26", "2026-11-02"],
  "schedules": { "<client id>": {
      "client_ref": "CL-001", "confirmed": false, "learned_from": ["2026-10-26", "2026-11-02"],
      "updated_at": "2026-11-17T10:00:00Z", "display_name": "Smith, J",
      "observed_start_times": [ { "day": "mon", "booking_type": "Morning Visit", "start": "08:00",
                                  "weeks": ["2026-10-26", "2026-11-02"] } ],
      "visits": [ { "id": "v1", "days": ["mon", "tue"], "start": "08:00", "duration_min": 45,
                    "booking_type": "Morning Visit", "carers_needed": 1,
                    "repeat": "weekly", "fortnight_anchor": null } ] } },
  "one_offs": [ { "client_id": "...", "client_ref": "CL-009", "display_name": "Smith, J", "date": "2026-11-06",
                  "start": "14:00", "duration_min": 30, "booking_type": "Tea Visit" } ],
  "flags": [ { "client_id": "...", "client_ref": "CL-006", "display_name": "Smith, J",
               "kind": "changed | changed_in_period | suspended | no_bookings_in_period", "detail": "..." } ],
  "counts": { "weeks": 4, "bookings": 87, "clients": 9, "schedules": 8, "visits": 9, "weekly": 8,
              "fortnightly": 1, "one_offs": 1, "irregular": 1, "changed_in_period": 0, "flags": 13 }
}
```
`schedules` is keyed by CareLineLive client id (the bookings' `ClientId`); `display_name` is **not** part of the
settings file's schedule entry (the web app should drop it when saving). Clients with only one-offs have no
schedule. Flags (need `client_list`; clients are matched by `ClientReferenceCode`): `changed` when `LastScheduleUpdate`
is after the first learned week ("Schedule changed in CareLineLive on dd/mm/yyyy – check their visits");
`suspended` when `ClientSuspended` is yes; `no_bookings_in_period` for a listed client with no bookings in the
weeks supplied (not suspended). `confirmed` is always `false`: the coordinator confirms in the app. Display names
are personal data for the coordinator only; logs hold counts only.

#### Learning from visit times (`POST /schedules/learn`, optional `visit_times`)

Optional extra file field `visit_times` (repeat for several weeks): CareLineLive **Visit Times** report(s), `.xlsx`, one row
per carer. The header row is found by its column names (it need not be row 1) and column order does not matter; it needs
`Client` (or `Section`), `Carer`, `Start`, `Arrived` and `Departed`, and uses `Duration`, `Status`, `Booking Type`, `Team`,
`Cancelled` and `Original start` when present. A file that is not a readable workbook, or has no header row, is a `422` naming the
file number. The report has no booking id and its client reference does not match the bookings, so rows are joined to the bookings
uploaded in the same request by **client name + date + booked start** (then the original start), with the carer's name as tie-break
(surname and first name, any order or case). Cancelled rows are ignored; `Missed` rows are counted and not learned from; rows with no
`Arrived` are not learned from (second carers on a double-up usually have none). Nothing is stored. The response adds:

- `visit_times_info`: counts only, `{ rows, matched, unmatched, weeks, missed, cancelled, pairs_learned, overruns_learned }`.
- `learned_times`: the object below. It is a preview: the web app writes it to the settings file (`learned_times`) only when the
  coordinator chooses "Apply learned times". It holds client IDs, teams and numbers: no names and no carer IDs.

```json
"learned_times": {
  "source_weeks": ["2026-11-23"], "updated_at": "2026-11-26T09:00:00Z",
  "pair_travel": [ { "from": "client id", "to": "client id", "minutes": 9, "n": 6 } ],
  "peak_extra": [ { "team": null, "from": "07:00", "to": "10:00", "minutes": 4, "n": 40 } ],
  "overruns": [ { "client_id": "...", "booking_type": "Morning Visit", "minutes": 10, "n": 5 } ],
  "punctuality": { "n": 434, "median": 4.4, "p90": 20.8, "within_5": 0.516, "within_10": 0.684, "within_15": 0.825,
                   "by_window": [ { "from": "07:00", "to": "10:00", "n": 109, "median": 9.7, "within_15": 0.716 } ],
                   "back_to_back": { "n": 201, "median": 6.4, "p90": 21.6, "within_5": 0.463, "within_10": 0.617, "within_15": 0.791, "basis": "back_to_back" },
                   "suggested_allowance": 15 },
  "peak_extra_basis": "travel_estimate"
}
```

- `pair_travel`: door-to-door minutes, the previous visit's `Departed` to the next visit's `Arrived` for the same carer on the same day,
  consecutive visits (nothing between them, cancelled aside) at **different** clients, both matched. A gap is kept when it is 0 to 90 min
  and not more than the booked gap (next booked start minus previous booked finish, at least 0) plus 60 min (longer is a wait, not travel).
  Median per ordered pair, whole minutes, only pairs seen at least 3 times (`n`).
- `peak_extra`: extra minutes over the travel estimate in four windows of the previous visit's check-out time (07:00-10:00, 10:00-14:00,
  14:00-18:00, 18:00-23:00): the median of (kept gap minus estimate), estimate = straight-line km x 1.40 / 33 km/h x 60 + 4 min (0 under 50 m),
  client positions from the read-only client locations the service already fetches. One entry per team (`team` = the team's name) and one for all
  teams (`team: null`), only where `n` is at least 20 and the median is at least 5 min (`PEAK_MIN_N`, `PEAK_MIN_MINUTES`; smaller windows were noise: on 23-29 Nov they added a flat 2-4 min to almost every trip and filled 14 visits fewer). `peak_extra_basis` is `"travel_estimate"` for this; the engine adds it only to trips that use the estimate, never to a learned pair. If no client
  locations are available it is `"lateness_back_to_back"` and `minutes` is instead the median minutes the next carer was late against the booked
  start, on back-to-back visits (booked gap of 15 min or less).
- `overruns`: per client and booking type, the median of (`Departed` minus `Arrived` minus booked length), kept when above 5 min and `n` is at least 3.
  Visits more than 90 min away from the booked length (a forgotten check-out) are left out, and a second carer on the same visit counts once.
  **Never negative: booked visit lengths are never shortened.**
- `punctuality`: minutes after the booked start (early is negative) over all visits with an `Arrived` that are not missed; `within_N` is the
  share (0 to 1) no more than N minutes late. `back_to_back` is the same over visits whose carer had another visit booked 15 min or less
  before (`basis` is `"all"` when fewer than 20 such visits). `suggested_allowance` (5, 10 or 15) is the smallest late-arrival allowance covering 90% of
  those arrivals, else 15: a suggestion for Settings > Agency, never applied by the service.

The settings file's optional top-level `learned_times` is this object (absent in older files and kept when saving; a value that is not an object is a `422`).

#### Draft run (`POST /runs` with `source=schedules`)
Visits are generated for `week_start` from the settings file's `client_schedules`: a visit happens on its
`days`; a fortnightly one only in weeks where `(week_start - fortnight_anchor)` is a whole number of fortnights.
Only **confirmed** schedules are used, with the start in `visits`. Observed start times are for coordinator review.
Generated visits have `booking_id: null` and a synthetic `id`
(`DRAFT-<client id>-<visit id>-<day>`). The result has `draft: true` and the notice `draft_from_schedules` ("Draft from
client schedules – bookings for this week are not generated in CareLineLive yet."). Warnings: `schedule_unconfirmed`
("N client schedule(s) are not confirmed yet, so those clients are left out of this draft."), `schedule_missing` ("N
clients have no schedule yet, so they are not in this draft": clients synced from CareLineLive with no schedule entry;
suspended clients are not counted). Suspended clients (from `client_list`) are left out with the notice
`clients_suspended`. There is no current rota (`current_assigned` is empty; nobody is counted as familiar unless a
Continuity report is uploaded). Refused: no settings file (`422`), no confirmed visit in that week (`422`), `improve`
(`422`), a `week_start` that is not a Monday (`400`).

#### Final check against the real week
`POST /runs` with `source=bookings` and a `draft` file (the `allocation.csv` of the draft run). A real booking matches
a draft row with the same client, date and booking type and a start within 15 minutes (nearest first); the client
column of the export is the display name, or the client reference where no name was known, and a booking matches on
either. Matched rows give the booking its `current_carers` (the carers named in the draft), so Improve my rota starts
from the draft plan. A second pass pairs what is left on the same client, date and type with a start more than 15
minutes away. Result:
```json
"draft_check": {
  "matched": 80,
  "added":   [ { "client": "Smith, J", "client_ref": "CL-001", "date": "2026-11-28", "start": "10:00", "end": "10:45",
                 "booking_type": "Morning Visit", "summary": "In the real week but not in the draft: ..." } ],
  "removed": [ { "client": "Smith, J", "client_ref": "", "date": "2026-11-27", "start": "17:00", "end": "17:30",
                 "booking_type": "Tea Visit", "summary": "In the draft but not in the real week: ..." } ],
  "retimed": [ { "client": "Smith, J", "client_ref": "CL-005", "date": "2026-11-23", "start": "09:45", "end": "10:15",
                 "draft_start": "09:00", "booking_type": "Morning Visit",
                 "summary": "...the draft had 09:00, the real booking starts at 09:45 (45 min later)." } ],
  "tolerance_minutes": 15,
  "summary": "80 of 83 bookings in the real week match the draft; 1 not in the draft, 1 in the draft but not in the real week, 1 at a different time."
}
```
`added`: real bookings not in the draft; `removed`: draft rows with no real booking (`client_ref` is blank: the
export has no reference); `retimed`: same client, date and type but starting more than the tolerance away (`start` is the
real start). `matched` counts the exact matches only. `draft_check` is `null` in every other run. A bad draft file is
refused with `422` (column names and counts only).

#### Suggestions from the real week
`POST /schedules/suggestions` (multipart: `bookings`, one real week's bookings CSV; `settings`, the settings file with the saved
`client_schedules`). Role check `read_personal` and one audit entry (field names and counts) through the run guard, as for the run
endpoints. Nothing is stored and nothing is applied: the web app lists the items and the coordinator ticks the ones to apply
(AI and the engine only suggest). The output carries client ids and references, weekdays, times, booking types, dates and counts,
no names and no carers. More than one week, no live bookings or a bad file is refused with `422`.

A booking matches a saved visit of the same client when its weekday is one of the visit's `days`, the booking type is the same
(ignoring case) and its start is within `agency.move_window_minutes` (default 30) of the visit's usual `start`; duration is not
compared. Per client:

- `add_visits`: bookings that match no visit are clustered as learning does (per weekday and type, starts within 30 min), and
  identical slots on several weekdays become one visit with several `days` (start = median rounded to 5 min, duration and
  `carers_needed` = most common, ties larger). Includes Waking Night and other visits that run past midnight (`crosses_midnight`).
- `set_carers`: matched bookings whose `ExpectedCarers` is higher than the visit's `carers_needed`. `days` are the weekdays of
  the real week that need more, `expected_carers` the new number, `all_days` true when they cover every day of the visit
  (the web app then edits the visit; otherwise it splits those days into their own visit).
- `create_schedule`: a client with live bookings and no schedule (no entry, or an entry with no visits): visits built from that
  week's bookings in the same way, each with an `id` (`v1`...). The web app saves them unconfirmed.

```json
{
  "week_start": "2026-11-23", "move_window_minutes": 30,
  "counts": { "bookings": 120, "matched": 100, "not_in_schedule": 20, "clients": 30, "clients_with_suggestions": 6,
              "add_visits": 5, "set_carers": 2, "no_schedule_clients": 1, "overnight_visits": 1 },
  "by_booking_type": { "Waking Night": 6, "Tea Visit": 14 },
  "clients": [ { "client_id": "...", "client_ref": "CL-001", "has_schedule": true, "schedule_confirmed": true,
    "add_visits": [ { "key": "...", "days": ["wed", "fri"], "start": "22:00", "duration_min": 540, "booking_type": "Waking Night",
                      "carers_needed": 1, "bookings": 2, "dates": ["2026-11-25", "2026-11-27"], "crosses_midnight": true } ],
    "set_carers": [ { "key": "...", "visit_id": "v1", "days": ["tue"], "carers_needed": 1, "expected_carers": 2,
                      "bookings": 1, "dates": ["2026-11-24"], "all_days": false } ],
    "create_schedule": null } ],
  "notes": [ "..." ]
}
```
Why bookings are missing from learned schedules: learning (`schedules.learn`) does not filter on booking type or time of day, so
Waking Night and overnight visits are learned like any other. A slot is missing when it was in fewer than half of the weeks
learned from (listed in `one_offs`), the client had no bookings in those weeks, or the schedule was changed or confirmed later.
`carers_needed` of a learned visit is the most common `ExpectedCarers` of its slot, so it reads 1 when most learned weeks booked
one carer (for example a double-up that began in the latest week). Only suggested visits are checked against the saved schedules,
confirmed or not; a fortnightly visit is matched whichever week it falls in.

### Exports (layout of 2026-11-17, replaces the first draft)
The coordinator copies the export into CareLineLive by hand, day by day, carer by carer, so
each line is one instruction. All exports are UTF-8 **with BOM** (Excel shows names and pound
signs), dates `dd/mm/yyyy`, times `HH:MM`, sent as downloads (`Content-Disposition`), and end
with a blank `Done` column for ticking. Carer and client names are the display names of the
result (personal data for the coordinator only).

#### Export options (query parameters, 2026-11-19)
All the CSV endpoints (`allocation.csv`, `changes.csv`, `notes.csv`, `entry-by-client.csv` and
`entry-by-carer.csv`) accept these optional query parameters. Values are ids and day keys, never
names. Without them the output is unchanged.

| Parameter | Value | Keeps |
|---|---|---|
| `teams` | comma-separated team (region) names, the keys of `teams` | visits of those teams |
| `clients` | comma-separated client ids (`teams.*.clients[].id`) | visits of those clients |
| `carers` | comma-separated carer ids | visits where one of those carers is assigned (the current carer(s) when the visit is unallocated) |
| `days` | comma-separated `mon`..`sun` | visits on those days |
| `changes_only` | `1` | improve mode only: visits whose carer(s) or start time change. Ignored in New rota mode. |

Filters combine with AND. Unknown values are ignored; if none of a parameter's values is known the
parameter is ignored. `changes.csv` and `notes.csv` keep only rows for the kept visits (matched by
booking id, so a draft's visits without a booking id are never in them). In the by-carer sheet and
`allocation.csv` a double-up that is kept still lists all its carers. The pure filter is
`filter_result` in `service/loidis_service/result.py`; the web mirror is `web/lib/exportOptions.ts`.

### `GET /runs/{id}/export/allocation.csv` (New rota)
Columns, in order: `Day, Date, Carer, Start, End, New start, Client, Booking type, Booking ID,
Double-up with, Compared with current, Done`. One row per carer per booking (a double-up has a
row for each carer; `Double-up with` names the other), sorted by date, then carer, then start.
`Start`/`End` are the booked times; `New start` is blank if the plan keeps the booked start.
`Compared with current` is `No change`, `Changed from <carer(s)>` or `Was unallocated`. Unfilled
bookings come first on each day with `Carer` = `Unallocated` and the reason in
`Compared with current`. There is one `Unallocated` row per missing carer (2026-11-26): an unfilled
double-up has two, and a double-up with one carer found has that carer's row plus one `Unallocated`
row whose `Double-up with` names the found carer. On a visit needing 2 or more carers the reason
starts `Needs N carers, M found.`, and a found carer's row of a part-filled visit ends
`; needs N carers, M found`. Single-carer visits are unchanged.

### `GET /runs/{id}/export/changes.csv` (Improve my rota)
Columns, in order: `Day, Date, Give to, Booked time, New start, Client, Booking type, Booking ID,
Action, Currently with, Required, Why, Done`. One row per booking to change, sorted by date, then
`Give to`, then booked start. `Booked time` is `HH:MM–HH:MM` (en dash). `Action` is `Allocate`
(unallocated booking), `Reassign`, `Reassign + change time` or `Change time` (same carer in
`Give to`). `Currently with` is the current carer(s) or `Unallocated`. `Required` is `Yes` when
`forced_by_rules`, else blank. `Why` is the change reason. Within-tolerance shifts and time notes
are not in this file.

### `GET /runs/{id}/export/notes.csv` (Improve my rota)
Columns, in order: `Day, Date, Booked time, New start, Client, Booking type, Booking ID,
Currently with, Why, Shift (min), Note, Done`, sorted by date, carer, booked start. One row per
entry of `time_notes` (same carer, start moved). `Shift (min)` is the size of the shift (no sign;
`New start` shows the direction). `Note` is `within N min – no edit needed` (N is
`arrival_tolerance_minutes`, now also in the result) or `Short gap – check travel`. In New rota mode
the file has only the header.

### `GET /runs/{id}/export/entry-by-client.csv` and `entry-by-carer.csv`
Entry sheets for typing the suggested rota into CareLineLive by hand: by client into a Roster Plan
(client by date grid), by carer on the live roster (select one carer's visits for a day, then
"Allocate carer(s)"). Both are the whole run (either mode), one row per visit, UTF-8 with BOM,
dates `dd/mm/yyyy`. Columns: `Client, Day, Date, Start, New start, Duration (min), Booking type,
Booking ID, Currently with, Suggested carer(s), Change, Done`. `Client` is the short display name.
`Start` is the booked start; `New start` is blank unless the plan moves it. `Currently with` is
the carer(s) as booked or `Unallocated`. `Suggested carer(s)` lists every carer of a double-up, or
`No carer found` once per missing carer (for example `Name; No carer found` for a double-up with one
carer found). `Change` is `Change` when the suggested carers differ from the current ones, and
gets `Needs N carers, M found` (joined with `; `) when a visit needing 2 or more carers is short.
By client: sorted by client, date, start. By carer: a leading `Carer` column, one row per carer
per visit (a double-up appears under each carer), sorted by carer, date, start; visits with no
carer come first under `Unallocated`, with one `Unallocated` row per missing carer. Any other `{view}` is `404`; no result yet is `409`.

### `DELETE /runs/{id}`
Deletes the uploaded files and the result. `{ "deleted": true }`. Idempotent in effect
(a second call returns 404).

### `POST /sync`
Reads carers, clients, addresses, teams, transport types and leave from CareLineLive
(GET only). Optional multipart fields `settings` and `bookings` let the service say what
is new or unmatched. Returns:
```json
{
  "counts": { "carers": 8, "clients": 15, "addresses": 14, "leave": 3 },
  "carers":  [ { "id": "K001", "name": "Carer A", "teams": ["Leeds"] } ],
  "clients": [ { "id": "C01", "ref": "CL-001", "team": "Leeds" } ],
  "missing": {
    "addresses": ["CL-014"],
    "carers_not_in_settings": ["K008"],
    "clients_not_in_settings": ["CL-003"],
    "unmatched_booking_carers": ["Carer H (Dorset)"]
  }
}
```
`missing.addresses` and `clients_not_in_settings` use client reference codes.
`unmatched_booking_carers` are carer names found in the bookings CSV that match neither
an API carer nor a saved name match. The web app adds the listed carers and clients to
the settings with blank rules, and asks the coordinator to confirm each unmatched name;
confirmed matches go into `carer_name_matches`.

### Sample endpoints
`GET /sample/bookings.csv` and `GET /sample/settings.json` return made-up files. The
mock's match its own agency. The real service serves its own made-up files too (they
match its fake API mode, not a real CareLineLive account).

### `POST /validate` (service only, optional)
Multipart field `bookings`. Returns the checks the service makes before a run (`rows,
visits, clients, carers, double_ups, cancelled, unallocated, week_start, problems,
notes`), with the same plain messages. The web app does not need it.

## Bookings CSV

The optimised bookings CSV from CareLineLive, 27 columns (`docs/CARELINELIVE.md`):
BookingId, ClientId, Date (dd/mm/yyyy), Start and Finish (hh:mm:ss), Duration (h:mm),
ConfirmedDuration, DurationVarianceSeconds, BookingType, ClientName, ClientReferenceCode,
ExpectedCarers, AllocatedCarers, Carers (names, comma-separated for double-ups), Status,
CarerNotes, IsCancelled, CancellationReason, CancellationCharged, OriginalStart,
OriginalFinish, OriginalDuration, HasBeenInvoiced, ServiceContract, ServiceContractType,
Unplanned, Team. Required: BookingId, ClientId, Date, Start, Duration, BookingType,
ClientReferenceCode, ExpectedCarers, Carers, IsCancelled, Team. Column names are matched
ignoring case, spaces and punctuation; other columns are ignored (and counted). Cancelled
rows are ignored. All live rows must fall in one Monday to Sunday week. `ClientId` is the
CareLineLive client ID, which is the `id` of a client in the settings file; carers appear
by name only. The `Team` of a client's rows decides the planning region.

## Settings file

A JSON file the coordinator downloads and keeps (see `MVP.md`, "No database for now").
It holds personal data. Versioned so that a later release can read old files.

```json
{
  "version": 2,
  "saved_at": "2026-11-17T09:30:00Z",
  "agency": {
    "move_window_minutes": 30,
    "move_cost_pence_per_min": 15,
    "continuity_weight_pence": 1000,
    "hours_balance": "equal_share_within_team",
    "search_seconds_per_day": 10,
    "change_cost_pence": 1000,
    "time_step_minutes": 15,
    "never_late_calls": true,
    "never_late_early_minutes": 15,
    "working_days_mode": "preferred",
    "off_pattern_day_pence": 1500,
    "day_spread_pence": 0,
    "pay_pence_per_hour": null,
    "mileage_pence_per_mile": null,
    "travel_time_paid": null,
    "team_regions": { "Leeds": ["Leeds"], "Weymouth": ["Weymouth"], "Dorchester": ["Dorchester"] }
  },
  "carers": [
    {
      "id": "K001", "name": "Carer A", "teams": ["Leeds"],
      "working_hours": {
        "mon": [ { "start": "07:00", "end": "14:00" } ],
        "fri": [ { "start": "22:00", "end": "07:00" } ]
      },
      "weekly_max_hours": 35,
      "skills": ["medication", "hoist"],
      "dbs_expiry": "2027-06-30",
      "training_expiry": "2027-03-31",
      "active": true
    }
  ],
  "clients": [
    {
      "id": "C01", "ref": "CL-001", "team": "Leeds",
      "gender_preference": null,
      "do_not_send": ["K002"],
      "safeguarding_bar": [],
      "required_skills": ["hoist"],
      "time_critical_booking_types": ["Medication Call"]
    }
  ],
  "carer_name_matches": [ { "booking_name": "Carer H (Dorset)", "carer_id": "K008" } ],
  "client_schedules": {
    "C01": {
      "client_ref": "CL-001", "confirmed": true, "learned_from": ["2026-10-26", "2026-11-02"],
      "updated_at": "2026-11-17T10:00:00Z",
      "visits": [
        { "id": "v1", "days": ["mon", "tue", "wed"], "start": "08:00", "duration_min": 45,
          "booking_type": "Morning Visit", "carers_needed": 1, "repeat": "weekly", "fortnight_anchor": null },
        { "id": "v2", "days": ["thu"], "start": "16:30", "duration_min": 30, "booking_type": "Tea Visit",
          "carers_needed": 1, "repeat": "fortnightly", "fortnight_anchor": "2026-10-26" }
      ]
    }
  }
}
```

| Field | Rules |
|---|---|
| `version` | Integer, currently `2` (2 added `client_schedules`). The service reads `1` and `2`; a version-1 file loads with no schedules, and the service writes `2`. It rejects any other version with a plain message. |
| `agency.*` | The agency settings table in `MVP.md`. `null` for the pay, mileage and travel-time fields means "engine default" (and raises the `agency_defaults` warning). `change_cost_pence` is overridden by the `change_cost_pence` form field of `POST /runs`. |
| `agency.team_regions` | **Added by the service.** `{ region: [CareLineLive teams] }`. Teams in the same region are planned together and each region is one entry in `result.teams` (region names are shown to the coordinator). Optional; the default is the mapping shown: **Leeds**, **Weymouth** and **Dorchester**, one region per team (the agency has three teams). The old shape `{ team: region }` is still read, and a region called "Dorset" is read as "Weymouth", with no warning. A client's team comes from the `Team` column of the bookings; a carer's regions come from `carers[].teams` (else CareLineLive); a carer with no team in either is not planned (see Service notes). |
| `client_schedules` | **Added by the service.** `{ client id: { client_ref, confirmed, learned_from[week starts], updated_at, visits[], observed_start_times[] } }` (see [Client schedules](#client-schedules)). A visit is `{ id, days[mon..sun], start "HH:MM", duration_min, booking_type, carers_needed, repeat "weekly" or "fortnightly", fortnight_anchor }`. Optional `suggested_start` (`HH:MM`) and `suggested_reason` (plain words, no client names) hold a proposed alternative time such as a shared-carer clash fix; absent in older files and omitted when empty. `start` is always the usual time: drafts (`scheduled_bookings`) and clash detection use `start` and never `suggested_start`; only a coordinator's deliberate edit ("Make this the usual time", a manual time edit) moves a suggestion into `start`. `fortnight_anchor` is a Monday, required when fortnightly: the visit happens in weeks where `(week_start - anchor)` is a whole number of fortnights. Only `confirmed: true` entries are planned. `observed_start_times` is optional and defaults to an empty history in older files. A missing map is empty. Invalid schedule entries are refused with a count. The web app preserves this map when reading and writing settings. |
| `carers[].working_hours` | Keys `mon`..`sun`; each a list of blocks with `HH:MM` `start` and `end`. An `end` earlier than or equal to `start` means the block ends the next day (a night). **A carer with no blocks at all is available any time** (see `available_any_time`); a carer with some blocks is only available in them (a missing day or empty list on such a carer means not working that day). |
| `carers[].available_any_time` | **Added by the service.** Boolean, default `true` (also when the key is missing, and for carers new to the file). With no working-hours blocks: `true` = available 00:00 to 24:00 every day they are not on leave, and the engine chooses their hours; `false` = not planned. Explicit blocks always win. |
| `carers[].weekly_max_hours` | Number or `null`. `null` uses the agency default of **60 h** (`DEFAULT_WEEKLY_MAX_HOURS`), with a warning saying so. |
| `agency.working_days_mode`, `off_pattern_day_pence`, `day_spread_pence` | **Added by the service.** `working_days_mode`: `"preferred"` (default, also when missing) or `"fixed"`; anything else is a `422`. Preferred: saved working days are a preference. A carer with saved hours is also available on their other days, using the most common daily block pattern of their saved days (a tie goes to the earlier weekday), with the through-midnight rule applied as on saved days; leave, other-region days and dates outside the contract still block. Those blocks are marked `off_pattern` and the engine charges `off_pattern_day_pence` (0 to 1,000,000; default 1,500) once per carer-day (`Settings.off_pattern_day_pence`), far below an unfilled visit, so a carer is used on such a day only if it helps. An off-pattern day is offered only from spare capacity: when days already worked + 1 + the carer's later saved days this week (not on leave or otherwise unavailable) exceed their days limit it is not offered, so a flexible day never costs a later saved day (a carer with 5 saved days and a limit of 5 is never planned off-pattern; Improve still keeps an off-pattern day a coordinator already booked). Fixed: saved days only, no cost. Carers with no saved hours (available any time) have no saved days and are never off-pattern. `day_spread_pence` (0 to 100,000; default 0; preferred mode only) adds that many pence per day already worked this week when using a carer who has a days limit below 7, so days are rotated and not spent early in the week. |
| `carers[].max_days_week` | **Added by the service.** Whole number 1 to 7 or `null`/missing. `null` uses the default of **5 days** (`DEFAULT_MAX_DAYS_WEEK`). It is the hard limit once working days are a preference; the Settings screen suggests it (at most 6) from the most days a carer worked in any one week of the bookings (`carer_weekdays[].max_days_in_a_week` in the learn result), and nothing is applied until the coordinator ticks Apply. A day counts once the carer has any visit that day. The first pass plans in day order. The engine can retry with days or minutes reserved for a later visit with scarce cover, provided it covers more visits and preserves existing coverage. |
| `carers[].dbs_expiry`, `training_expiry` | `YYYY-MM-DD` or `null`. `null` means that rule is not checked, with a warning. A date before the visit means the carer is not planned for it. |
| `carers[].contract_start_date`, `contract_finish_date` | **Added by the service.** `YYYY-MM-DD` or `null`/missing (no limit; old files load unchanged). Both inclusive. The carer is never given a visit outside them; the unfilled reason is "contract not active". A bad date or a finish before the start is refused with `422` (counts only). Named to match CareLineLive's `/carers/{carer}/contracts` (`start_date`, `finish_date`), which will fill them later. |
| `carers[].active` | `false` for carers who are employed but not on the rota. |
| `clients[].gender_preference` | `"female"`, `"male"` or `null`. |
| `clients[].do_not_send` | Carer IDs. Never booked; may be suggested as a last resort with a warning, as the engine does today. |
| `clients[].safeguarding_bar` | Carer IDs. Never booked or suggested. |
| `clients[].time_critical_booking_types` | Booking types (for example `Morning Visit`) whose visits must not move from their booked time. |
| `carer_name_matches` | Maps a carer name as written in the bookings CSV to an API carer ID. |

The web app tolerates missing optional fields when reading (it fills defaults), and
always writes the full shape.

## Mock behaviour (the web app's stand-in)

- Always plans its own made-up agency (2 teams, 8 carers, 15 clients, about 116 visits),
  so uploaded bookings are only checked for presence. It does honour the posted
  settings (hours, skills, active, DBS and training dates, client rules, time-critical
  types), `mode`, `change_cost_pence` and `locks`, so the settings screens have a visible
  effect.
- A simple greedy allocator, not the real engine. Numbers are not meaningful.
- `GET /runs/{id}` reports a fake `queued`, then `running` with `progress` rising over
  about 3 seconds, then `done`.
- Runs are kept in memory only and purged after 30 minutes or on `DELETE`.

## Service notes

Differences and additions found while building `service/` (2026-11-17). None changes what
the web app already sends or reads.

- **Bookings CSV format.** The contract only said "from Reports > Bookings". The service
  reads the real 27-column optimised CSV ([Bookings CSV](#bookings-csv)). **The web app's
  own pre-upload check (`web/lib/csv.ts`) does not understand that format** (it looks for
  `client ref`, ISO dates and `;` or `|` between carer names), so with a real file it
  reports a problem and blocks the Upload step. The mock's sample CSV uses the guessed
  format. The web app needs its check updated to the real columns.
- **`changes[].kind = time_with_change`** also covers the same carer whose start moves
  because other changes touch their day (`from_carers` equals `to_carers`); the contract
  only described a different carer with a new time.
- **`agency.team_regions`** is new (above). It is kept inside `agency` because the web
  app preserves unknown `agency` keys when it reads and writes the settings file, but
  drops unknown top-level keys.
- **Unmatched carer names stop a run** (status `failed`, message with the count). The
  web app is expected to have confirmed them via `POST /sync` first.
- **Missing DBS or training dates are not filled in.** The engine
  needs a date, so the service gives it `date.max` (no expiry, rule unchecked), never a
  real-looking date, and raises the warning; the carer's `issues` say "rule not checked".
  A missing weekly maximum or days a week uses the defaults (60 h, 5 days), and the
  carer's `issues` say the default is used.
- **Time-critical visits at the edge of a shift.** A visit with window 0 cannot move, so
  the carer must be able to travel there first; the service stretches a working-hours
  block by the carer's travel time (at most 90 minutes) where a time-critical visit would
  otherwise not fit, and raises `hours_padded` (the trial padded locked visits the same way).
- **Locks on double-ups** keep the named carer plus the other carers currently on the
  visit; if the others are not known the lock is ignored with `lock_ignored`.
- **Familiar carers (continuity).** In order: the bookings-history shares (`continuity_shares`),
  else the uploaded Continuity report, else the carers on the current rota (with a
  `no_continuity` warning). With history, `recent_carers` is the carers with at least 20% of
  a client's visits and the engine also gets `Client.familiarity` (carer id to share): the
  continuity penalty for a carer is `penalty * (1 - min(1, share / full))` with `full` = the smaller of
  0.5 and the client's top share, so the client's most regular carer (or anyone with half or more of
  the visits) costs nothing extra and a stranger pays it all. On the real history only 11 of 65 clients
  have one carer with half their visits, hence the top-share rule. A `notices[]` entry
  `continuity_from_history` says the history was used (clients counted). Without shares the
  engine keeps the yes/no rule.
- **Result privacy.** `carers[].name` is a carer's display name from the settings file
  (else CareLineLive); no client names, home coordinates or addresses are in the result.
  `unfilled_detail` shows carer display names and client reference codes.
- **Run expiry** is 60 minutes (configurable), not 30 as in the mock.
- **`POST /sync`** lists every CareLineLive carer and client; a client's `ref` comes from
  CareLineLive if it has one, else from the bookings file; teams from CareLineLive's
  default team, else the bookings' `Team`. `carers_not_in_settings` lists active carers
  only. `addresses` counts clients with a geocoded address.

### Service notes: second round (carers in two regions, forced changes, arrival tolerance)

- **Carers with visits in more than one region** are no longer planned independently. A
  carer's home region is where the current rota gives them most visits (ties: the earlier
  region); with no current visits it is the region of their settings team (the first, if
  several). In their home region they get no default hours on days they have visits in
  another region, and their weekly maximum is reduced by those minutes. In the other
  region they are a guest: availability only around their own visits there (plus 90 min
  travel slack), no share of the equal-hours target, and those visits are locked to them
  (`locked: true`, `lock_reason: "kept: carer's home area is elsewhere"`, window 0). This
  applies in both modes. Warning `cross_region_carers` says this and lists the carer IDs.
  (From 2026-11-17 a carer with no team is not planned at all: see the last service notes.)
- **Changes forced by rules.** In improve mode, when a current carer is not allowed (do-not-send,
  safeguarding bar, gender preference, missing skill, on leave, expired DBS or training,
  outside working hours, no working hours, over weekly maximum), the change's `reason`
  starts with a plain statement, for example `current carer not allowed: do-not-send` or
  `current carer not allowed: on leave`, and the change has `forced_by_rules: true`. Other reasons
  may follow. The result has a new top-level `change_summary` (null in new mode):
  `{ total, forced_by_rules, fills_unallocated, for_travel_continuity_hours,
  new_time_needed, time_notes, time_within_tolerance }`. Show forced changes separately from
  the others. The three counts add up to `total`.
- **Arrival tolerance.** `agency.arrival_tolerance_minutes` (new, integer) goes to the engine.
  If the settings file does not have it, 15 is used (a placeholder to confirm) and the
  warning `arrival_tolerance_default` is raised. Every change now has `new_time_needed`
  (boolean): false means keep the booked time (`kind: "carer"`, `new_start: null`); true
  means change the time to `new_start` (`kind: "time_with_change"`). A same-carer start
  shift beyond the tolerance on an untouched day is a `time_notes` entry with
  `kind: "time_note"` (check the gap); a shift within the tolerance is a `time_notes`
  entry with `kind: "time_within_tolerance"` when the booked start still works. If keeping booked starts
  would break availability, travel, client visit order or overnight rest, the required start moves
  are included in `changes` even within tolerance. Report visits identify them with `route_time_required`
  and `required_time_reasons`. Any unresolved checks go into the team's `handoff_issues`.

- **Late arrival allowance.** `agency.late_arrival_minutes` (integer: 0, 5, 10 or 15; default 15; null or missing = 15 since 2026-11-26 (was 0, off);
  anything else is a 422) goes to the engine as `Settings.late_arrival_minutes` (engine default 0, so older callers and
  Problem JSON without it behave as before; `Settings.late_pence_per_min`, engine default 15, is the cheap rate, set from `agency.late_cost_pence_per_min`). A visit with a
  move window may start up to that many minutes after its booked start at `late_pence_per_min` (capped at the move cost);
  beyond the allowance a later start costs the full `move_cost_pence_per_min` for the extra minutes; an earlier start always
  costs the full rate. Time-critical visits (window 0) are never late, and a late visit keeps its full duration.
  **Morning, tea and bed visits are no longer late either while `agency.never_late_calls` is on** (the default): they
  have `late_window` 0 (see Never-late calls below); the allowance applies only to lunch and other visits. The
  solver prices it with a second, mirror OR-Tools dimension ("Late", equal to "Time" at each visit) because a cumul var has
  only one soft upper bound: Time charges the cheap rate from the booked start, Late charges the difference to the full
  rate from start + allowance. Late starts may sit off the time step (a late arrival is not a retime). Improve pins
  follow the same rule. Result: each report visit has `late_minutes` (0 or the minutes after the booked start, 1 to the
  allowance); engine `change_class` `"late_arrival"` for a same-carer visit; a carer change with a late start has
  `new_time_needed: false`. A late arrival is never a time edit, whatever the arrival tolerance: the booked time stays in
  CareLineLive, and the handoff checks (travel between visits, availability) use the planned arrival. If a late start would
  still break one of those checks the start is promoted to a required new time as before and is not a late arrival.
  `time_notes` gets entries with `kind: "late_arrival"` and `late_minutes` (also when the carer changes); `change_summary.late_arrivals`
  counts them; the result has `late_arrivals: { allowed_minutes, total, max_minutes, carer_days, max_per_carer_day,
  max_minutes_per_carer_day, by_carer_day: [{carer, date, late_arrivals, total_minutes, max_minutes}] }`. `notes.csv` says
  "arrives N min late – no edit needed"; `entry.csv` leaves "New start" blank and writes "Arrives N min late" under Change;
  `allocation.csv` keeps the planned start and adds "arrives N min late" to "Compared with current".
- **Cost of a late minute.** `agency.late_cost_pence_per_min` (whole number from 0 up to `move_cost_pence_per_min`; default
  **45**; null or missing = 45, or the move cost if that is lower ("Balance", 15); anything else is a 422) goes to the engine as `Settings.late_pence_per_min`. Keep it below the move
  cost so a late arrival is preferred to a new time. A low value (15p, below travel at about 21p a minute) lets the engine choose lateness
  just to save driving; 45 keeps carers on time when they can be. Measured on 23-29 Nov in New mode (15, 30, 45): filled 1,049 / 1,050 /
  1,056 of 1,067; at 45, 460 visits exactly on time against 444 at 15 and 298 late arrivals against 321. Settings screen: "Cost of a late minute (advanced)".
- **Learned times in planning (2026-11-26).** `agency.use_learned_times` (boolean, default true; anything else is a 422;
  false ignores the settings file's `learned_times`). When on and `learned_times` exists, `build.py` uses it so the plan
  matches real travel, and Improve and New rota both get it (all figures are by client ID, no names):
  1. `pair_travel` (n >= 3): the region's travel provider is wrapped in the engine's `LearnedTravel(base, {(from_place,
     to_place): minutes})`. For a known client-to-client pair, car travel is the learned door-to-door minutes
     (previous check-out to next check-in), which already hold parking and door time, so the per-trip overhead is **not**
     added again. Directional: a learned A to B says nothing about B to A (that uses the base provider). Floor against bad
     logs (0-2 minute pairs from bulk check-ins): `max(learned, base minutes without the per-trip overhead, 3)`. Other
     modes (foot, bus) and miles come from the base. Clients with no geocoded address are never matched.
  2. `peak_extra` (only when `peak_extra_basis` is `"travel_estimate"`; `"lateness_back_to_back"` is informational and
     never added): each visit whose booked start is in a window `from <= start < to` and whose booking team matches (team
     null = all; the largest matching entry wins) gets `Visit.travel_extra` minutes. The engine adds it to car travel
     **into** that visit in the travel matrix (not where there is no trip), so the time dimension, the travel cost (paid
     time) and the reported `travel_before` all agree. It is added only to trips that use the travel estimate, never to a learned client pair (`TravelProvider.is_learned`): learned pair minutes are measured door to door and already include slow periods.
  3. `overruns` (client_id plus booking_type match): `Visit.buffer_after` (minutes, default 0, backward compatible in the
     Problem JSON). The routing service time of the stop is duration + buffer, so the same carer's next visit cannot be planned
     within the usual overrun (both slots of a double-up; time-critical visits too); the buffer is not charged on the trip
     home and is time only (no cost). The reported visit duration and end stay as booked: visit lengths are never shortened
     and never shown longer.
  The run's `notices` gains `learned_times_used` (counts of pairs, slow-period visits and buffers, no names) when any figure
  was used. The car trip overhead in `MODES["car"]` is now 4 minutes (was 1): back-to-back legs on 23-25 Nov took a median 8.2
  minutes door to door against 5.0 estimated; `MatrixTravel` (road routes) adds the same overhead to its driving minutes.
- **Never-late calls.** Morning, teatime and bedtime visits must not start after their booked time; they may start
  earlier. Lunch and other visits are booked back to back with no travel time and keep the late arrival allowance.
  Agency settings (all optional in the file; older files load with the defaults):

  | Setting | Default | Meaning |
  |---|---|---|
  | `never_late_calls` | `true` | Boolean. Off restores the old behaviour (every visit with a window may be late) |
  | `never_late_early_minutes` | `15` | How much earlier such a visit may start: 0 to 60, a multiple of 5 (else 422). The visit's `window` becomes min(this, `move_window_minutes`) and `late_window` 0; earlier starts follow the time step |
  | `call_time_bands` | `{"morning": ["06:00","11:30"], "tea": ["15:00","18:45"], "bed": ["19:00","22:00"]}` | Start inclusive, end exclusive, HH:MM, start before end. Used only when the booking type names no call |
  | `call_booking_type_words` | `{"morning": ["morning","breakfast"], "tea": ["tea","teatime"], "bed": ["bed","bedtime"], "other": ["lunch","respite","domestic","night","sleep","social","shopping","sit","escort"]}` | Whole words, any case, matched against the CareLineLive booking type. File only (not shown in the web app) |

  Classification (`loidis_service/calls.py`, `call_of`): a morning, tea or bed word in the booking type decides; else an
  `other` word means a different kind of visit (not a call); else the booked start inside a band; else not a call. A visit
  already window 0 (client time-critical booking type, coordinator lock, kept guest or outside-hours visit) stays window 0.
  A visit starting earlier than booked is an ordinary time change (`moved`, a new time to enter), never a late arrival.
  In Improve, if the coordinator's current time for a never-late visit is after its booked time, that pinned time stays
  allowed (the visit's range becomes that one minute) so the visit is never left unplannable; any other start is not later
  than booked. A run notice (`never_late_calls`) counts these visits by call and how many ended unfilled.

- **Time step.** `agency.time_step_minutes` (integer: 1, 5, 10, 15 or 30; default 15; null or missing = 15; anything
  else is a 422) goes to the engine as `Settings.time_step_minutes` (engine default 1, so older callers and Problem
  JSON without it behave as before). A visit with a move window may only start on a multiple of the step, or at its
  booked start, which is always allowed even when it is off the grid. Time-critical visits (window 0) never move.
  A double-up keeps both carers on one start. The solver lets a carer arrive early and wait for the step.
  **The grid never costs fill.** When `solve_day` leaves visits unfilled and the step is above 1, it solves that day
  once more with only those visits free to start at any minute (the others keep the grid), starting from the first
  plan and with half the day's search time (at least 2 s; the seed means it only has to find room for the gaps). The
  new plan replaces the first only if it covers every visit the first covered and strictly more in total; otherwise
  the grid plan stays. Required visits and pins apply to both solves. The visits given an off-grid time (not the grid,
  not their booked or pinned start; never time-critical ones) are in `DayResult.off_grid`, and the result's `notices`
  gets one entry `{"code": "off_grid_times", "message": "N visits use a time off the 15-minute steps so they could be
  covered."}` (no names). The fallback runs inside `solve_day`, so New, drafts, Improve (validation, recovery,
  polish) and cover-absence all get it.

### Service notes: why fewer bookings are filled than in the current rota

- Each unfilled visit has `unfilled_cause` (null when filled): `rules` (too few carers are
  allowed to do it: skills, gender, do-not-send, bar, leave, expired DBS or training),
  `hours` (enough are allowed but too few work at that time), `weekly_max`, `days` (carers who could do it, with no visit that day, are on a day off because they have
  reached their maximum days this week), `busy` (every carer who could do it has another planned visit
  overlapping the visit's allowed window, so even with zero travel it could not be done; for a double-up
  the carers would have to be free at the same start), `travel` (enough carers have a gap that fits the
  visit but not with the journey from the previous visit or on to the next), or `travel_or_booked`
  (fallback, only when neither busy nor travel can be shown from the planned routes). Tested in the order
  rules, hours, weekly_max, days, busy, travel. `unfilled_reason` says it in plain words.
- New top-level `fill_check`: `unfilled`, `because_rules`, `because_hours`,
  `because_weekly_max`, `because_days`, `because_busy`, `because_travel`, `because_travel_or_booked`
  (these seven add up to `unfilled`; `because_travel_or_booked` is kept for the fallback and for older
  readers, which should treat a missing `because_busy` or `because_travel` as 0),
  `unfilled_but_filled_in_current_rota`, `current_rota_fully_staffed` and
  `current_rota_feasible` (how many of those the engine's rules could keep: every carer
  passes the rules, is working then, and can reach the visit after their previous visit
  under the travel model). The `unallocated` warning spells out the same counts, and
  `current_rota_not_feasible` is raised when the current rota fills visits the engine
  cannot keep. Show these next to the fill figures so a drop in fills is explained.
- `agency.search_seconds_per_day` is the first-pass search time for each of the 7 days, per
  region. An optional second pass uses about half the daily budget to check whether reserving
  weekly capacity improves coverage. Regions are searched at the same time. On the made-up
  week, 2, 5, 12 and 30 seconds a day gave the same fill (47, 46, 46, 46 unfilled) and, at
  5 and 30, identical travel (55.7 hours), but 30 took 301 s and 5 took 48 s. Suggested UI
  default: 5 to 10 seconds a day; offer 30 as "slower, may be slightly better" for the real
  week, where the trial used 30.

### Service notes: real-week check (hours, outside-hours visits, weekly maximum)

- **Hours per carer** (`hours_min`, `hours_median`, `hours_max`, `hours_stdev`) are **care hours
  only**, as in the trial (the weekly maximum limits care, not travel; travel is in
  `travel_hours`). Each home carer is counted once, with their hours summed across regions, and
  guest entries (no equal-hours share) are left out. A region's own `metrics` count only that
  region's hours for its home carers.
- **Visits moved.** `visits_moved` is visits whose carers or start differ from the current rota.
  The trial's "started off booked time" is now `visits_started_off_booked_time`, and
  `visits_carer_changed` counts visits whose carers differ (including ones the current rota left
  unallocated); both are in every `metrics` object (0 for the current rota).
- **Outside-hours visits.** A visit the current rota fully staffs, that no carer allowed to do it
  is working at (even allowing for its move window), stays with its current carers (window 0,
  their availability stretched by 90 minutes around it), as the trial did for nights. Both
  modes. Warning `locked_outside_hours` gives the count; `lock_reason` is "outside working hours:
  kept with current carer(s)". Partly staffed or unstaffed visits are not locked.
- **Weekly maximum.** A change away from a carer who is over the cap in the current rota has the
  reason `current carer over weekly maximum` and is counted as forced (`forced_by_rules`) only
  when the carer would still be over the cap with that visit kept
  (`current carer not allowed: over weekly maximum`).

- **Search time default.** `agency.search_seconds_per_day` defaults to 10 when the settings file lacks it
  (Quick); the UI offers 10 (Quick) and 30 (Thorough). Any value from 1 to 120 is accepted; outside that
  range the settings file is refused with a 422.

### Service notes: display names, travel modes, current routes

- `teams[].clients[].display_name` is a short client name for the coordinator's screens,
  "Surname, I" (for example "Smith, J"), built from the bookings CSV's `ClientName` with titles
  (Mr, Mrs, Miss, Ms, Dr, ...) removed. Like carer names, it is **personal data shown to the
  coordinator only**: it exists in the result returned to the web app, is deleted with the run,
  and is never written to a log or an error message. No other client name is in a result.
- `teams[].carers[].travel_mode` is `car`, `foot` or `bus`, as the engine uses it.
- `teams[].current_routes` is the current rota's routes in the same shape as `routes`
  (`{ <carer id>: { <day>: [ { visit_id, client_id, start, end, travel_before, miles_before,
  shared_with[] } ] } }`), from the scoring of the current rota with the same travel model.

### Service notes: blocks that run through midnight (2026-11-24)
- A saved block that runs to the end of the day (`end` 23:59 or later up to 24:00) is passed to the
  engine stretched to 24:00 plus the end of the next day's block that starts at 00:00 (Sunday uses
  Monday's pattern), so a visit starting late and ending after midnight (a Waking Night, 22:00 for
  9 h) fits a carer available on both days. Not stretched when the next date is leave, a day in
  another region or outside the carer's contract dates, or when the next day has no 00:00 block
  (`CarerSettings.blocks_through_midnight`, used by `build.py` and the availability preflight).
  The next day's own block is not changed: after a stop that ends past midnight the engine keeps the
  carer from starting before the end plus the rest period (`_rest_after`), and a visit counts its
  whole length once, on the day it starts.

### Service notes: availability any time, exports
- **Available any time (decision 2026-11-17).** A carer with no working-hours blocks is available at
  any time unless `available_any_time` is `false`. The engine gets one block a day from 00:00 to
  48:00 (a block ending at 24:00 could not hold a visit that runs past midnight, because the engine
  needs the whole visit inside the block; the next day's block starts at 00:00 again, and the
  engine's rest after anything ending past midnight stops a late-night carer starting early). In
  the result the block is shown as 00:00 to 24:00. The weekly maximum, equal-hours balancing and
  leave still apply. The `no_working_hours` warning is now raised only for a carer marked not
  available with no hours. A quiet **notice** replaces it: the result has `notices`, a list of
  `{ code, message }` (not warnings), with `available_any_time` and a count: "N carer(s) are
  available any time (no working hours set), so the engine chooses their hours".
- **Long days.** Nothing stops one carer getting a very long or split day (for example 06:00 and
  23:00 visits): there is no per-day hours limit, no span limit and no break rule; only the weekly
  maximum (a carer with none set has no limit at all) and the 11-hour rest after anything that runs
  past midnight. Proposed, not built: settings `max_hours_per_day` and `max_span_hours` (first start
  to last end), done in the engine as a cap on the day's work and `SetSpanUpperBoundForVehicle` on
  the time dimension.
- **Exports** are laid out as above (UTF-8 with BOM, `dd/mm/yyyy`, `HH:MM`); the old column lists
  are gone and `notes.csv` is new. The result has `arrival_tolerance_minutes`.

### Service notes: wording (coordinator language)
Every coordinator-visible text is plain language and never says engine, solver, optimise, model,
penalty, feasible or pence per minute (a test checks the result and the CSVs). Texts:
- **Change reasons** (joined by commas, at most three): `current carer not allowed: <do-not-send |
  safeguarding bar | gender preference | missing skill: x | on leave | off sick | DBS expired | training
  expired | outside working hours | no working hours | over weekly maximum>`, `current carer over weekly
  maximum`, `fills an unallocated booking`, `saves N min travel`, `familiar carer`, `fairer hours`,
  `better overall (travel and hours)`, `start moves to fit the other changes to this carer's day`.
- **Unfilled reasons** (`unfilled_reason`, by `unfilled_cause`): `rules`: "No carer meets the rules for
  this visit (skills, gender, not allowed or leave)." or "This visit needs N carers but only K meet the
  rules for it (...)."; `hours`: "No carer is working then." or "Only K carer(s) working then; this visit
  needs N."; `weekly_max`: "The carers who are working then are at their weekly maximum."; `days`: "N carer(s) who could do
  it are on a day off because they have reached their maximum days this week."; `busy`: "All N carers who
  could do it are busy with other visits at this time." (N = 1: "The only carer who could do it is busy with
  other visits at this time."); `travel`: "N carer(s) are free at this time but cannot reach it in time
  between their other visits (travel)."; `travel_or_booked` (fallback):
  "Carers are busy or too far away at this time (nearest: ...)." (the nearest carers and what kept them busy).
- **Kept-as-is reasons** (`lock_reason`): "kept with the carer who already has it (outside everyone's hours)",
  "kept: carer's home area is elsewhere", "locked by coordinator", "time-critical booking type".
- **Notes**: reasons "Same carer; N min later to fit the travel time. Check the gap." and "Same carer; N min
  later, within the N min arrival tolerance. No change needed."; `notes.csv` `Note`: "within N min – no edit
  needed" or "Short gap – check travel".
- **allocation.csv**: `Carer` "Unallocated"; `Compared with current` "No change", "Changed from <carer(s)>",
  "Was unallocated" (or the unfilled reason for an unallocated row). Column headers are unchanged.

### Service notes: road routing
- Car travel can use real road times and miles from a local OSRM server (`LOIDIS_OSRM_URLS`, see
  `service/README.md`; off by default). Per run and region the service builds one table of travel
  between every client and car-driving carer's home, in memory for the run only, and uses it for the plan
  and for scoring the current rota, so the comparison stays fair. Walking and bus carers, and any place
  the map does not cover, keep the estimate.
- `notices` has `travel_source` with plain wording: "Travel: road routes (OpenStreetMap), worked out on
  this computer.", "Travel: road routes for X; estimated travel for Y." or "Travel: estimated
  (straight-line distance with an allowance for roads), not road routes." The UI should show it near the
  travel figures.
- Warnings: `routing_unavailable` (the routing server was set up but did not answer; estimates were used
  for the regions named) and `routing_partial` (N places more than 1 km from a mapped road, for example a
  carer living outside the county; estimated travel is used for trips to or from them).
- `missing_address` now says travel to those clients can't be estimated (a position near the team's
  other clients is used, and they are never routed). Carers with no usable home keep the nearby-position
  fallback, are never routed, and are listed in `carer_no_location`.

### Service notes: areas, carers without a team, client schedules (2026-11-17)
- **Superseded 2026-11-19:** the Active in planning tick decides who is planned. A carer with no team is placed in
  the region of their visits in the current rota, and is only left out (warning `carer_no_team`: "N carers have no
  team and no visits this week, so there is no region to plan them in.") when there are none. Carers' teams are now
  read from CareLineLive with `include=person,teams` (the API returns no teams without it, so before this fix every
  carer looked team-less to the service). New carers from a sync take CareLineLive's own active flag.
- *(Before 2026-11-19)* **Carers with no team are not eligible.** A carer with no team in CareLineLive and none in the settings file is
  left out of planning entirely (not in any region, no hours, no visits), with the warning `carer_no_team`: "N carers
  have no team in CareLineLive, so they were left out of the rota." (singular: "1 carer has no team ..."), then the
  count of their current bookings and their carer ids. Visits they are on in the current rota are **not kept with
  them**: they have no current carer in the comparison (the current rota counts them as unallocated) and the plan
  gives them to other carers where it can; the engine is not told to keep them unallocated. An inactive carer with no
  team and no visits does not raise the warning. The earlier behaviour (placing them in the busiest region) is gone.
- **Areas.** Three CareLineLive teams: Leeds, Weymouth, Dorchester. Each is its own planning area, so the
  regions (and `result.teams` keys) are **"Leeds"**, **"Weymouth"** and **"Dorchester"** (previously "Dorset", then
  Dorchester inside Weymouth). `LOIDIS_OSRM_URLS` keys are region names; `Dorset` is still accepted as an alias of
  `Weymouth`, and Weymouth and Dorchester share one road map: a URL given for `Dorset`, `Weymouth` or `Dorchester`
  serves both unless each has its own.
- **Settings file version 2** adds `client_schedules`. The service writes version 2 with `client_schedules`; version 1
  files still load.
- **Client schedules** are described above. They hold personal data (client ids and references with their visit times)
  and live only in the coordinator's settings file; the service stores nothing. The learn endpoint accepts several weeks
  per file and per request; `POST /runs` with a bookings file still takes one week only.
- **Draft runs are new-rota only.** Generated bookings have no booking id, so `changes.csv` and `notes.csv` do not apply;
  `allocation.csv` has `not generated yet` in the Booking ID column. In a draft the client column of the export is the
  display name from the uploaded `client_list` if there was one, else the client reference.

#### Plan against actual (visit times)
`POST /quality/visit-times` (multipart: `visit_times`, one or more CareLineLive Visit Times reports (xlsx, sheet "Visit Times",
header row detected); optional `bookings`, the week's bookings CSV). Role check `read_personal` and one audit entry (field names
and counts) through the run guard. Nothing is stored or changed; shortened and missed visits are for a manager to review against
commissioned visit lengths. The response has **no client or carer names**: counts, percentages, minutes and row positions only
(the web app shows names, if ever needed, from the file it already holds). A file that is not an xlsx, or lacks the Client, Carer,
Start, Finish or Arrived columns, is refused with `422` (column names only).

Only visits that are already past are counted (start at or before the latest check-in or check-out in the reports). The report has no
booking id and one row per carer, so rows are grouped by client and booked start (double-ups) and by carer and day (back-to-back).
Rows in overlapping reports for the same client, carer and start count once.

- `punctuality`: carer visits with an arrival (`Punctuality` column, or Arrived minus Start): `n`, `median`, `p90` (minutes, late is
  positive), `buckets` (15 or more early, 6-14 early, within 5, 6-10 late, 11-15 late, 16-30 late, over 30 late; whole minutes),
  `up_to_5/10/15` (not more than N minutes late, early arrivals count), `late_over_15`, `early_over_5`.
- `back_to_back`: the same figures for visits booked within 15 minutes of the same carer's previous visit end, for a different
  client, against all other visits (`late_over_15_pct` added).
- `duration`: actual (Departed minus Arrived) against the booked length, in buckets (shorter over 10, 6-10, within 5, longer 6-10,
  over 10). A difference over 90 minutes, or an arrival with no check-out, is a forgotten check-out: left out and counted in
  `forgotten_checkouts`.
- `counts`: `past`, `future`, `with_arrival`, `missed` (Status Missed), `no_checkin` split into `no_checkin_second_carer` (another
  carer checked in to the same client and start) and `no_checkin_single`.
- `by_team`, `by_day`, `by_window` (07-10, 10-14, 14-18, 18-23, other hours), `by_type`: visits, `with_arrival`, `median`, `p90`,
  `up_to_15_pct`, `late_over_15`, `missed`, `shortened` (more than 10 minutes under).
- `visits`: per past visit `{i, date, start, team, type, punctuality, duration_diff, status, back_to_back, no_checkin}`; `i` is the
  data row position (0-based) in the uploaded report(s).
- `plan` (only with `bookings`): of the carer visits with a check-in, `same_carer`, `different_carer` and `no_plan_found` (counts
  only; matched on client, date, start and carer names).

There is one report parser: `visit_times.parse_report` (header found by column names, `Departed` required, `Finish` and
`Punctuality` optional). `quality.read_reports` calls it, drops cancelled rows and rows with no client, and compares client and
carer as title-free name word sets (so "Surname, Mrs First" and "First Surname" are the same person).
