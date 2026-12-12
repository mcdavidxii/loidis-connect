# Payroll replay

A local, offline tool that replays a payroll period from CareLineLive exports and calculates a
**draft** set of pay lines for a person to review. It is Stage 1 of
[`docs/PAYROLL_MILEAGE_PLAN.md`](../../docs/PAYROLL_MILEAGE_PLAN.md). Nothing is paid, nothing is
written back to CareLineLive, and there are no CareLineLive API calls. The only network access is
HTTP to a **loopback** OSRM server for road distances (see "Payroll engine, part 1" below); any other URL
is refused in code.

Python 3.9+ (written to run on 3.11+), standard library plus `openpyxl`. It does not need the
service. Dependencies: `requirements.txt` (`openpyxl`, `pytest`).

## Look and layout

The UI follows `docs/design/UI_DIRECTION.md`, which is shared with the rota app. Icons are Lucide,
inlined from `payroll_replay/icons.py`; the page chrome (sidebar, top bar, page header) is in
`payroll_replay/chrome.py`. Breakpoints: full sidebar from 1200px, icon rail from 768px to 1199px,
menu drawer below 768px. No inline styles or scripts, because of the CSP. The sidebar's Rota link
defaults to `http://localhost:3000/`; use `ui --rota-url <address>` to point it elsewhere.

## Privacy rules

- Run it on real data only with inputs and output under `data/private/` (git-ignored).
- The console shows counts, totals, row numbers and short carer codes (`C01`... in sorted order of
  carer key; `U01`... for names that match no carer). It never prints names.
- Named reports go to files only.
- **The tool refuses to write unless the output folder is inside this repository and every output
  file would be git-ignored** (`git check-ignore`). A folder outside the repo is refused, and there
  is no override flag. This check runs before any input is read.
- Tests use invented names only.

## Run

From `tools/payroll_replay/`:

```
python -m payroll_replay replay --period 2026-11 \
  --bookings ../../data/private/payroll/bookings_a.csv ../../data/private/payroll/bookings_b.csv \
  --rates ../../data/private/payroll/rates.csv \
  --settings ../../data/private/payroll/settings.json \
  --baseline ../../data/private/payroll/booked_baseline.csv \
  --mileage-report ../../data/private/payroll/mileage_report.xlsx \
  --out ../../data/private/payroll/out

python -m payroll_replay replay --period 2026-11 --period-dir ../../data/private/payroll/2026-11 \
  --out ../../data/private/payroll/2026-11/out

python -m payroll_replay compare --replay-dir ../../data/private/payroll/out \
  --final ../../data/private/payroll/final.xlsx --aliases ../../data/private/payroll/aliases.csv
python -m pytest
```

`--period 2026-11` means 24 Oct 2026 to 23 Nov 2026 inclusive (24th of the previous month to the
23rd of the named month). A booking counts by its `Date` only; an overnight booking is not split at
the cut-off.

`--period-dir` looks for these names (an explicit flag overrides): `bookings*.csv` (sorted by file
name, so the last name sorts last and wins), `settings.json`, `rates.csv`, `aliases.csv`,
`booked_baseline.csv`, `hours_adjustments.csv`, `leave.csv`, `rota_paid.csv`, `mileage_report.xlsx`,
`mileage_adjustments.csv`, `extra_mileage.csv`, `actions.csv`, `decisions.csv`. `--team NAME` (repeatable) keeps bookings in that team.

## Upload desk (start a run from CareLineLive exports)

```sh
python3 -m payroll_replay ui
```

With no `--period` or files, the tool opens a blank upload screen. Choose the pay period (a quick closing-month picker fills the usual 24th-to-23rd start and end dates; both stay editable) and add the
exports; the tool parses them in memory, runs the calculation and opens the review pages for that run.
Nothing is written to disk (`--file-mode` is not available here).

| Field | Required | Notes |
|---|---|---|
| Optimised Bookings CSV | Yes (one or more) | Needs BookingId, Date, Duration, BookingType, Carers, IsCancelled. Start, Team, ClientId and ClientName are used when present. ClientName and Start are needed to match Visit Times and the Client Journal. |
| Mileage report XLSX | **Yes** | Sheet "Mileage" with Booked, Payable and Paid miles. The control total for the calculated miles. |
| Visit Times XLSX | **Yes** | Attendance. Needs the columns Client (or Section / ClientName), Carer, Start, Arrived, Departed. Also read when present: Original Start, Finish, Duration, Duration Hours, Status, Cancelled, Date. Header row is found by name, anywhere in the first 40 rows. |
| Client Journal XLSX | Optional, recommended | Sheet "Client Journal" with Date, Time, Client, Type, Author (note text is never read). Without it passenger suggestions fall back to the carer with fewer visits that day, then pair history. |
| Hourly rates CSV and five company rates | Optional | The five company rates (mileage and extra mileage per mile, waking night per hour, sleep-in per night, on-call per day) are pre-filled and editable; see the rates rule below. An uploaded rates CSV replaces the office rates file for that run. |
| Visit Financials | Not yet | Columns unknown; supported when a sample export is available. |

Rules for an upload-started run:

- **Historical payroll figures are never loaded.** No period folder, `settings.json`, `booked_baseline.csv`, `rota_paid.csv`,
  `leave.csv` or `hours_adjustments.csv` is read. `booked_baseline.csv` is a replay and compare (development-only)
  input: booked hours come from the bookings CSV. Hours adjustments, leave and rota-paid carers are office
  entries typed in the tool (Adjustments page; Settings and rates page) and held in memory.
- **Locations are allowed.** The CareLineLive address snapshot (client and carer pins, fetched read-only; not payroll data)
  is read from `--snapshot-dir`, or the tool's existing default folder if that is not given, and road distances come from
  the local routing servers. The Settings page shows the source and its date. If the snapshot or the roads are unavailable,
  the run falls back to "journeys not measured" and CareLineLive Booked miles. For synthetic-only checks always pass
  `--snapshot-dir` so the default folder is not used.
- **Mileage:** with locations, visit-to-visit "rules" miles are the pay line and CareLineLive booked ("office") miles are
  shown beside them (Mileage page). Home journeys are not paid, so a missing carer home address raises no warning.
- **Review by carer, with shared checks.**
  - Step 5 groups items by carer (severity badge, expandable Effect on pay / What to do / affected visits), with Must fix / Warnings / Info chips, a type filter, a carer search and a "Show checked" link.
  - "Mark as checked" (warnings only, in memory, reviewer name typed once per session) is the same acknowledgement the Final review and export use; the export asks only for the warnings still unchecked, and its open-items CSV records who checked each.
  - Must-fix items cannot be checked away; they link to the page that fixes them.
  - Step 7 opens with a readiness banner and checklist (files, rates, must fix, corrections, warnings checked, pay period), four stats, totals per carer with a Total row (miles to 2 decimals; an unpriced carer shows "+ rate not set"), and a compact open-items list linking back to step 5.
  - On the Settings page, Enter in a rate box moves to the next one (Shift+Enter back, arrow keys up and down, last box to "Changed by"). This is plain JavaScript in `payroll.js`; without it the forms still submit with the button.
- **Pay period is a start and an end date (both included).**
  - The closing-month picker fills 24th to 23rd. Any other dates need your name in "Period set by"; the end must be after the start, and a
    period over 45 days is refused (over 35 days is allowed with a warning in the final review).
  - Every stage uses these dates: booking filtering, carer-days and mileage, Visit Times and Journal joins, in-period checks for office
    entries, page headers, final review, the export file name (`payroll-2026-10-24_to_2026-11-05-DRAFT.zip` for a non-standard period) and the status CSV.
  - A non-standard period shows "Non-standard pay period" on the overview and is recorded in the final review and export with who set it.
  - If the Mileage report's period label names different dates, one review item says its CareLineLive totals may not match.
  - CLI: `--period 2026-11` still means 24 Oct to 23 Nov. `--start YYYY-MM-DD --end YYYY-MM-DD` gives an exact period.
- **Rates are the one pre-filled input, and they stay editable.**
  - Company rates (sleep-in 60, waking night 14, on-call 30, mileage 0.35, extra mileage 0.45) are pre-filled on the upload
    screen and the Settings and rates page from the replay defaults in `model.py`, labelled "Pre-filled from the November
    2026 payroll: check before use". Changing one needs your name ("Rates changed by"); the new value is used for the run
    (memory only) and shown as changed. A blank value means "rate not set": the amounts stay blank and a review item is added.
  - Per-carer hourly rates are personal pay data and are never in git. At run time the tool loads them from the git-ignored office rates
    CSV given with `--rates-file`, or by default `data/private/payroll/rates.csv` when it exists (same columns as the replay:
    `carer`, `effective_from`, `hourly_rate`). They pre-fill an editable per-carer table (with an add-a-carer row) on the Settings and
    rates page. A rates CSV uploaded on the upload screen replaces the file for that run. A missing or unreadable file gives an empty
    table, never a crash. Only carers who matter this period (booked, or named in an entry made here) are brought in.
  - Every change re-runs the calculation. Final review and the export list where each rate came from and each change with who
    made it and when. A carer with no rate still shows "no rate".
- **Visit Times is evidence only.** Rows are joined to the bookings per carer per visit (client name, date, booked start,
  carer name). Review items: no clocking, a check-in without a check-out (or the reverse), and a check-out more than 30
  minutes from the booked finish (`CHECKOUT_TOLERANCE_MIN` in `visit_times.py`, the tool's own threshold). Pay hours do not change.
- **Warnings** state what happened, which visits (client where matched, date and time, type, length, cancelled flag,
  export row; searchable), the effect on pay and what to do.
- **Approve, review, export:** each proposed change is approved or rejected on the Proposals page with the approver's
  name. Final review shows totals per carer. Items that make a figure wrong or unknown (for example unknown mileage)
  block the export; other warnings need a tick to acknowledge them. The Export page downloads a zip of CSV files built in
  memory (status, carer totals, pay lines, open items, mileage). It is named and marked DRAFT until every proposal is
  approved or rejected. Nothing is written to disk, published or sent.
- The Visit Times reader in `payroll_replay/visit_times.py` is a trimmed port of `service/loidis_service/visit_times.py`
  (this tool must not import from `service/`). Keep the two in step if the report layout changes.
- Uploading again needs the "replace" box ticked, which discards the current draft and its in-tool entries. If the new
  files fail, the current draft is kept.

## UI

The browser UI defaults to **memory only**. Launch from `tools/payroll_replay/` with your period and input directory.

```sh
python3 -m payroll_replay ui --period 2026-11 --period-dir ../../data/private/payroll/2026-11
```

Open the per-run link printed locally. Keep it private. The sidebar identifies the active mode.

- **Memory only** reads existing files. Adjustments, actions and decisions are copied into memory at startup.
  Replay refreshes the other inputs and keeps those session edits. All tabs on this server share the draft.
  Closing a tab does not end the session. Stopping the server discards all session changes and reports.
  Passing `--out` alone does not enable writes.
- **Local files** requires adding `--file-mode` at launch. Reports go to `out/` inside the period folder
  unless `--out` is supplied. Forms append to eligible input CSVs. Restarting in file mode cannot recover a
  previous memory session. The separate `replay` and `compare` commands still write reports.
- Both modes accept the input flags above, `--final` for comparison and `--port` for a custom local port.

Pages, all labelled "Draft - figures to review,
nothing is paid":

- **Overview**: period, input file names, booking counts, totals by bucket (quantity, GBP, bar), review item
  count, and with `--final` the matched/compared count per field. Use **Run replay** to recalculate.
- **Carers**: one row per carer (base, waking, sleep-ins, leave, miles, extra miles, total GBP). Red row: a
  compare mismatch. Amber row: a review item. Search by name or code, filter to **Needs attention**, sort by a heading or open a row.
- **Carer page**: every pay line with rate, amount and notes; the carer's review items; replay vs final
  rows (match, mismatch, review); and that carer's rows from the three adjustment CSVs.
- **Flagged items** groups missing client links, map pins and travel areas by the check required.
  Each affected booking appears once. Select an assigned carer to open that visit in their day.
  Configured mileage exclusions appear separately under **For information** and do not increase the
  outstanding count. The counter counts checks, so one check can cover several bookings. Skipping a
  stop for routing does not remove its booked hours. Technical CSV reports keep their original diagnostics.
- **Adjustments**: forms for `hours_adjustments.csv`, `mileage_adjustments.csv` and `extra_mileage.csv` in
  `--period-dir`. Each validates on the server (carer from the list, date inside the period, numbers,
  reason and approved-by required), appends one row in the active mode, re-runs,
  and opens the carer page. Existing rows are shown read-only with row numbers and are never rewritten or
  deleted. In file mode the forms switch off unless `--period-dir` is git-ignored and the standard file names are used.

Safety: it binds to 127.0.0.1 only, rejects any `Host` other than `127.0.0.1:PORT` or `localhost:PORT`,
requires the per-run token on every request and a CSRF token on every POST, logs no requests, loads no
external assets (the CSS and JS are served by the tool, with a strict CSP), and in file mode refuses to start unless the
output folder is inside the repo and git-ignored. It shows **real names on your own screen**: do not
screen-share or screenshot it to anyone not authorised. The URL and token are for this session only.

## Inputs

Column names are matched ignoring case, spaces and underscores. Dates are `dd/mm/yyyy` or `yyyy-mm-dd`.
A name is trimmed, whitespace-collapsed and casefolded before matching, then mapped through `aliases.csv`.

| File | Columns | Notes |
| --- | --- | --- |
| Bookings CSV(s) | `BookingId`, `Date`, `Duration` (`HH:MM`), `BookingType`, `Carers` (comma-separated), `IsCancelled`; optional `Start`, `Finish`, `Team` | De-duplicated on `BookingId` only; the file listed last wins. Each carer on a booking gets the full duration. |
| `settings.json` | `booking_type_buckets` (type to `base`/`waking_night`/`sleep_in`), `include_cancelled` (true), `hours_per_leave_day` (7.5), `sleep_in_flat` (60), `waking_night_rate` (14), `on_call_per_day` (30), `mileage_rate` (0.35), `extra_mileage_rate` (0.45), plus the engine settings below | Defaults map "Waking Night" and "Sleeping Night"; all else, including "Office", is base. A `booking_type_buckets` entry replaces that default map. |
| `rates.csv` | `carer`, `effective_from`, `hourly_rate` | Several rows per carer are rate changes. |
| `aliases.csv` | `alias`, `carer` | Other spellings (bookings, mileage report, final sheet). |
| `booked_baseline.csv` | `carer`, `booked_hours` (decimal or `h:mm`) | Office booked totals, which include waking and sleep-in bookings. |
| `hours_adjustments.csv` | `carer`, `date` (optional), `minutes` (signed whole number), `reason`, `approved_by` | Undated goes to the last rate period. A missing reason or approver is a review item. |
| `leave.csv` | `carer`, `days` or `hours`, `reason` | Paid at the carer's rate on the period end. |
| `rota_paid.csv` | `carer`, `shifts`, `hours_per_shift`, `hourly_rate`, `on_call_days` | Paid from this file, not from bookings hours. |
| Mileage report xlsx | Sheet `Mileage`: one row per carer: A name (may contain a comma), B period label, C Booked Miles, D Booked Travel Time, E Payable Miles, F Payable Travel Time, G Paid Miles, H Paid Travel Time; Total rows are skipped | Header found by its Booked/Payable/Paid words. Only Booked Miles feeds pay; payable and paid are noted. Travel time is not used. |
| `mileage_adjustments.csv` | `carer`, `date`, `miles` (deductions negative), `kind` (`passenger`/`cancelled`/`other`), `reason`, `approved_by` | Dates outside the period are reported and not applied. |
| `extra_mileage.csv` | `carer`, `date`, `miles`, `reason`, `approved_by` | Paid at the extra rate. |

## Payroll engine, part 1

Design: [`docs/PAYROLL_ENGINE.md`](../../docs/PAYROLL_ENGINE.md). The engine builds **carer-days** (a carer's
visits on one date in time order) with **legs** (home to first visit, visit to visit, last visit to home),
measures them by road, and proposes mileage changes from office actions. It only proposes: nothing changes
pay until a person approves in `decisions.csv`, and nothing is written to CareLineLive. Default pay is
unchanged (**office** mode); the November `compare` results do not change.

New flags on `replay` and `ui` (the UI shows the outputs, see "Engine pages" below):

| Flag | Meaning |
| --- | --- |
| `--snapshot-dir DIR` | CareLineLive API snapshot (`carers.json`, `carer_addresses.json`, `clients.json`), read from disk. Default `data/private/trial/api_raw`. Gives client coordinates by API client id (bookings `ClientId`) and carer home coordinates (carers matched by normalised name, order and case tolerant, through `aliases.csv` keys). |
| `--no-routing` | Do not call OSRM. Legs are listed but road miles are unknown, so rules-mode figures are blank (never zero). |
| `--mileage-mode office\|rules` | Source of the mileage pay line. `office` (default): CLL Booked + mileage adjustments. `rules`: engine paid-leg miles after approved actions; a carer with an unknown figure gets **no** mileage amount (the office figure is not substituted) and a "mileage unknown" review item that blocks sign-off. |
| `--journal FILE...` | CareLineLive Client Journal report xlsx (sheet "Client Journal"). Only Date, Time, Client, Type and Author are read; Content, Categories and Attachments are never loaded. |
| `--passenger-log FILE` | The office passenger log (private checks CSV). Carers are matched by name (its `Carer#N` ids belong to the log, not CareLineLive). Adds `passenger_check.csv` and feeds pair history. |

**OSRM must be running** for rules-mode figures: Docker containers `loidis-osrm-dorset` and
`loidis-osrm-leeds` on 127.0.0.1 ports 5001 and 5002 (maps already built in `data/routing/`). The tool makes one
`/table` request set per region for the whole period and caches it in memory. If OSRM is down, or a leg cannot
be routed, the distance is unknown (blank in the outputs) and a review item says so. Only `http` to
`127.0.0.1`, `localhost` or `::1` is accepted, in the settings and in code; redirects are refused.

Settings (`settings.json`, all optional): `pay_home_legs` (default **false**: home to first visit and last visit
to home are not paid, owner rule 2026-12-12), `minimum_wage_rate` (no default; without it `travel_time.csv` has no
verdict column), `osrm_urls` (default `{"dorset": "http://127.0.0.1:5001", "leeds": "http://127.0.0.1:5002"}`),
`team_regions` (default dorchester and weymouth to dorset, leeds to leeds; a booking whose team is not listed is
skipped from legs with a review item) and `no_location_types` (default `["office"]`, booking types with no place).
Bookings need the `ClientId` column. A booking with no coordinate for its client, or of a no-location type, is
left out of the legs and reported once per reason (client ids and booking ids only). Cancelled bookings stay in the
day, flagged; waking nights and sleep-ins are visits like any other.

New outputs (in `--out`, same git-ignore guard; carer codes and booking ids only, no coordinates):

- `mileage_modes.csv`: per carer, CLL Booked and Payable, engine visit-to-visit, home-leg and total road miles,
  `office_miles` (CLL Booked + adjustments), `rules_miles` (engine paid legs + approved action changes), the
  differences in miles and GBP at `mileage_rate` (office minus rules; CLL Booked minus engine total). Blank = unknown.
- `travel_time.csv`: per carer, paid-leg travel minutes (home legs only if `pay_home_legs`), hourly-based pay,
  flat pay (sleep-in, on-call, other flat items: shown in its own column and left out of the arithmetic), paid hours and
  `hourly pay / (hourly-paid hours + travel hours)`. Every row carries the label **arithmetic only, not a legal finding;
  confirm with GOV.UK**. A verdict column appears only if `minimum_wage_rate` is set.
- `proposals.csv`: `action_id, kind, carer_code, date, before_miles, after_miles, change_miles, change_£, method, state, notes`.
- `carer_days.csv` and `legs.csv`: the day and leg structure behind the figures (from/to booking ids or HOME, miles,
  minutes, paid flag, cancelled flags, order-ambiguous flag).

### Actions and decisions

Two append-only CSVs in `--period-dir` (or `--actions` / `--decisions`). The engine never edits them.

- `actions.csv`: `action_id, kind, date, booking_id, booking_ids, carer, other_carer, driver, travelled_before_cancel, reason, entered_by, entered_at, supersedes`.
  A row naming an earlier `action_id` in `supersedes` replaces it; the earlier one is ignored.
- `decisions.csv`: `action_id, decision (approved|rejected), edited_miles, reason, decided_by, decided_at`.
  The latest decision per action wins. `edited_miles` is a change in miles with the proposal's sign (a deduction is
  negative) and replaces the calculated figure for a single-carer action. An approval without `decided_by` is not applied.

| kind | Fields used | Proposal |
| --- | --- | --- |
| `cancel_visit` | `date`, `booking_id`, optional `carer` (blank = every carer on the visit), `travelled_before_cancel` | Rebuild the carer-day without the visit; change = paid miles after minus before (home legs unpaid, so cancelling the first visit removes the first-to-second leg, and a one-visit day has no paid miles). Travelled before cancelling: no deduction, review item. Route unknown, a longer route, or tied start times: review, no number. Hours unchanged. |
| `not_driving` | `date`, `carer`, `other_carer`, `driver`, optional `booking_ids` (`;` or space separated) | Passenger = the carer who is not the driver. Their paid legs with both ends in the shared visits (default: visits both carers are on that day) are removed; legs to or from a solo visit stay. Unknown driver: review, no deduction. |
| `add_carer_to_visit` | `booking_id`, `carer` | Adds the visit to that carer's day (legs) and, once approved, the booking's minutes as an hours adjustment (base-hours bookings only). |

Only approved proposals change `rules`-mode mileage or hours; approved changes on one carer-day are applied in
file order. Review items cover anything the engine cannot decide (action and decision ids only).

Tests: `tests/test_plan.py` (synthetic carers, places and a fake router; no OSRM, no real data).

## Payroll engine, part 2: suggestions and engine pages

- **Pair-days** (`suggestions.csv`): per date, a carer with at least `pair_day_min_visits` (5) allocated visits, at least
  `pair_day_min_share` (0.8) of them shared with one partner. One row per pair and date with the shared booking ids.
- **Suggested passenger**, first test that decides, and the deciding test is recorded: (1) **note writer** (needs
  `--journal` and a `ClientName` column in the bookings): visit notes (type "Visit Note"; "Departure Comment" and "Handover Note" are counted
  apart and never decide) matched to the shared visits by client name (order and case tolerant), date, and time from
  `journal_window_before` (15) minutes before the start to `journal_window_after` (60) after the finish. Exactly one of the pair wrote notes, or one wrote at
  least `note_writer_min_share` (0.66) of them: that carer is the suggested passenger. (2) **pair history**: the pair's most
  frequent passenger on other dates, from approved `not_driving` actions and the passenger log. (3) **fewer visits** that day. A tie or no
  evidence: `unknown`. A suggestion records nothing; it only pre-fills the "Not driving" form.
- **Passenger check** (`passenger_check.csv`, only with `--passenger-log`): for each logged day in the period, the logged passenger against each
  test on its own (pair history leaves that date out) and the cascade: `hit`, `miss` or `unknown` (`no journal` for the note writer without
  `--journal`), and engine shared-leg passenger miles against `logged_miles` (blank if routing is unknown). The console prints counts per test.
- New settings: `pair_day_min_visits`, `pair_day_min_share`, `journal_window_before`, `journal_window_after`, `note_writer_min_share`.

### Engine pages (UI)

The sidebar guides reviewers from **Pay period** through **Flagged items**, **Review carers**,
**Shared journeys**, **Review changes**, **Compare mileage** and **Review the draft**.
Adjustments and travel time remain available as tools. The summary is read-only. Visiting a step
does not mark it approved. Period files are still supplied at startup.

In **Review carers**, choose a carer and use **Jump to date** or expand a day. The chart uses the rota's hourly grid, booking colours and S/M/L zoom levels. Each row
is a working day. Select a block to preview the visit, then use **Open visit**, double-click or
press Enter to reach the visit and its actions. Each block uses the booked start and duration.
Overlaps stack, dashed amber outlines mark cancellations and missing times stay in the list.
Green cars indicate that estimated travel fits the booked gap. Amber cars flag a short gap. Gaps between bookings can
include travel. The journey rows show road estimates separately, including the original home legs.
These are the original bookings, before any approved mileage corrections.

Client labels use the local snapshot and optional booking names. Exact IDs link records. Missing or
conflicting names remain unnamed. **References** reveals the original booking and client IDs.
Names resolved for this view stay out of generated reports and logs.

Buttons: per visit "Cancel visit" and "Add carer to visit"; per
day "Not driving" (other carer and driver pre-filled from the pair-day suggestion); on Suggestions "Record not driving". Each opens a small form
(entered by and reason required) that adds an action in memory or appends to `actions.csv` in file mode. On Proposals, **Approve** or **Reject** (decided by and reason required, optional
edited miles for a single-carer action) records a decision in memory or appends to `decisions.csv` in file mode, and "Replace this action" opens the form with `supersedes` set. After any POST
the plan is re-run. `actions.csv` and `decisions.csv` join the append-only allow-list in the git-ignored `--period-dir`; every new POST goes through the same
token, cookie, Host, Origin and CSRF checks. The UI keeps its OSRM caches between runs; "Run replay" resets them.

## Calculation

- Minutes per carer per bucket. Base hours = (baseline if given, else bookings total) + hours
  adjustments - waking-night hours - sleep-in hours. With a baseline, the bookings-derived waking and
  sleep-in hours are subtracted from it because the baseline includes them.
- Base hours are split by booking date at each `effective_from`. The baseline difference (baseline minus
  bookings total) and undated adjustments go to the last rate period, and the line note says so.
- Waking-night hours x rate; sleep-in nights x flat; leave hours x rate on the period end; rota-paid
  lines; mileage = Mileage report Booked Miles + mileage adjustments, at the mileage rate (a negative
  total is set to 0 and flagged); extra mileage at the extra rate.
- Hours are shown to 2 decimals; amounts are computed from exact minutes and rounded to pence.

## Outputs (`--out`)

- `pay_lines.csv`: `carer, carer_code, bucket, quantity, unit, rate, amount, notes`.
- `review_items.csv`: `carer_code, carer, item, detail`. Covers unresolved names, no rate, negative
  quantities, conflicting duplicate BookingIds (count and IDs), mileage report carers with no bookings,
  mileage going negative, adjustments without reason or approver or dated outside the period, and more.
  Nothing is silently fixed.
- `hours_vs_baseline.csv` when a baseline is given.
- `compare` writes `compare.csv` (`carer_code, field, replay_value, final_value, match, note`, no names)
  and `compare_review_items.csv`.

### Compare mode

Reads the final payroll xlsx (first sheet, header row 1): A id, B-D name, E/F rate and hours, G/H, I/J
further rate and quantity pairs, K/L mileage rate and miles, M/N second mileage rate and miles, O/P flat
items. Rows are matched to carers by name and aliases. Heuristics, all best effort:
- Hourly pairs (E/F, G/H, I/J) are matched to replay lines by rate. A quantity starting "A/L" is
  compared to the leave line whether the rate cell is blank (noted "rate blank in final sheet") or
  equal. For rota-paid carers (no base line) the hours pair is matched to `rota_hours`, whatever the order.
- Text flat items ("£30 per day on call" + "15 days", "£60 per night" + "2 sleep ins", in I/J or O/P) are
  compared as rate and count to the replay on-call / sleep-in lines.
- A text quantity that is not leave or a flat item (e.g. rate 0.5, "87 underpayment") is a review item,
  "manual item in final sheet (not reproduced)", not a mismatch.
- An Excel time in a rate cell (00:45) is read as 0.45 and flagged; other text quantities ("64.7m") are
  flagged with the first number parsed. Numeric O/P values are compared as a total to replay flat amounts.
- Tolerance is 0.01. The console shows matched / compared per field, plus manual items, rate-stored-as-time
  and text-quantity review counts.

## Limitations

- A bookings snapshot taken before the period closes under-counts; take the CSV after close.
- No Visit Financials, Visit Times or travel-time lines yet. Individual mileage deductions come from the
  office's hand-kept records via `mileage_adjustments.csv`.
- Booking dates only: no overnight split at the 23rd/24th cut-off.
- The output is a draft. A person reviews every figure and every review item before anything is used.
