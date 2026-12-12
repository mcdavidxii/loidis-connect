# Payroll and mileage: continuation brief (2026-12-12)

For the next person or agent picking up `tools/payroll_replay/`. Read `AGENTS.md` and `CLAUDE.md`
first. Everything under `tools/payroll_replay/`, `tools/mileage_check/` and the three payroll/mileage
docs is **uncommitted**. Inspect the working tree before changing anything.

## 1. The correction that drives everything

The office's hand-prepared payroll workbooks in `data/private/` are **reference material only**.
They exist so we can understand the current process and cross-check our results. They are not
CareLineLive exports and must never be inputs to a normal payroll run.

The finished tool calculates payroll from **CareLineLive exports plus approved office inputs** (rates,
adjustments, decisions). The office should never have to prepare those workbooks first.

Allowed use: the `compare` command and the `--final` flag (`README.md:41`, `:247-261`) can keep reading
the final workbook, but only as a development check.

**To investigate first:** some inputs look as though they were copied out of the office workbooks
rather than taken from CareLineLive. For each one, decide where it comes from in the target workflow:
CareLineLive (derived from bookings), an office entry made in the tool, or development-only.

- `booked_baseline.csv` ("office booked totals")
- `rota_paid.csv`
- `leave.csv`
- `hours_adjustments.csv`

The input table is in `tools/payroll_replay/README.md:103-115`.

## 2. Which CareLineLive reports were agreed

These were confirmed with CareLineLive support on 2026-12-11 (`docs/OPEN_QUESTIONS.md:9-13`,
`docs/PAYROLL_MILEAGE_PLAN.md:20-27`). There is no booking, visit or timesheet API, so every period
input is an export.

| Report | Purpose | Status in the tool |
|---|---|---|
| Optimised Bookings CSV | Visits, allocated carers, times, cancellations | Required on upload. Works. |
| Mileage report XLSX | CareLineLive period totals per carer (Booked, Payable and Paid miles), used as the reconciliation control | **Wrongly marked optional** (`upload_view.py:35`). Make it required. |
| Visit Times | Actual check-in and check-out times, i.e. attendance (the "timesheet") | Agreed in the plan, **not read by payroll_replay yet**. Reuse `service/loidis_service/visit_times.py`, as the plan says (`PAYROLL_MILEAGE_PLAN.md:88`). |
| Client Journal XLSX | Who wrote the visit notes, used to suggest the passenger on a double-up (owner rule, `DECISIONS.md:15`) | Read by `evidence.py` via the CLI `--journal` flag. **Not on the upload screen yet.** |
| Visit Financials | Per-visit mileage, the preferred source for individual deductions | Columns unknown. Ask the office for a sample export. |

**Timesheets versus the Journal:** both were decided, because they do different jobs. Visit Times
shows attendance and actual hours. The Journal shows who wrote the notes, which is the passenger
evidence. Neither replaces the other.

## 3. Mileage rules (agreed)

- Home legs (home to the first visit, last visit to home) are **not paid** (owner rule,
  `DECISIONS.md:8`). Pay only eligible visit-to-visit legs.
- CareLineLive's "Booked" miles include home legs. So "rules" mode will not match November, which was
  paid on Booked miles. The office still has to confirm this rule against what was actually paid.
- With home legs excluded, a missing home address must not raise a warning.
- Shared journeys: suggest who drove and who was the passenger, in this order: note writer, then the
  carer with fewer visits that day, then pair history. A person confirms.
- Cancelled visit: rebuild the day without it (A→B→C becomes A→C) and propose the difference. A person
  approves it.
- Extra authorised mileage is an approved claim. Every deduction carries its reason and the approver.
- Always compare the calculated mileage against the CareLineLive Mileage report. Never assume every
  CareLineLive mile is payable.
- Travel time is **not paid**, but it is still needed for the minimum-wage check per carer per period.
  This is flagged, not a legal finding.

## 4. Target workflow (mirror the rota app's step sidebar)

1. Upload exports
2. Validate
3. Settings and rates
4. Calculate hours and mileage
5. Review carers and exceptions
6. Approve corrections
7. Final review
8. Export

Everything stays in memory, with no database. Historical files must never pre-fill a new run. If a
rate is missing, show the line as "no rate", never invent an amount.

Every warning must answer four questions:

1. What happened?
2. Which bookings or carers are affected? List them individually, with client, date and time, type,
   duration, cancelled flag and export row, plus search and filter.
3. What does it do to pay?
4. What should the office do?

No raw UUIDs, API terms or engine jargon.

## 5. State of the work (updated after Phase B)

- **Done and tested** (the suite: see `tools/payroll_replay`):
  - Upload desk: Mileage report and Visit Times required, Client Journal optional, review items grouped by carer with a shared "checked" state (final review and export use it), a readiness banner on the final review, Enter-key navigation on rate boxes; pay period chosen as start and end dates (closing-month picker fills 24th to 23rd; other dates need a name and are recorded in final review and export; Mileage report label mismatch raises a review item); rates pre-filled and editable: company rates from the November 2026 replay defaults, per-carer hourly rates from the git-ignored office rates CSV (`--rates-file`, default `data/private/payroll/rates.csv`) or an uploaded rates file; a blank rate is "rate not set"; changes need a name and are recorded in the final review and export.
  - Locations from the CareLineLive address snapshot (not payroll data) with the local road maps; falls back to "journeys not measured" and office miles when either is missing. Rules mode (visit to visit) is the default when locations load.
  - Missing home addresses raise no warning because home legs are not paid.
  - The four workbook-derived inputs: baseline is dev/replay only and never used in an upload run; hours adjustments, leave and rota-paid carers are office entries made in the tool (in memory).
  - Mileage maths reviewed. One bug fixed: a visit with a missing map pin was dropped from the route, so the remaining legs looked complete. It now stays in the route and the legs touching it are "not measured".
  - Visit Times clocking checks (evidence only), warnings that state the effect on pay and what to do, with the affected visits listed and searchable.
  - 8-step sidebar, per-proposal approvals with approver name, final review per carer (errors block, warnings need an acknowledgement), draft download generated in memory.
- **Not done:**
  - Visit Financials import (columns unknown).
  - Travel-time minimum-wage verdict (needs a confirmed rate and GOV.UK check).
  - Browser verification of every page (the office/owner should click through with the synthetic sample files).
  - Optional CSV upload of leave and rota-paid entries (entries are typed in the tool).
  - The cancelled-visit "approved by" for hours adjustments is the approver typed on the form; there is no separate approval step for those.
  - December shadow run against the office's own payroll.

## 6. Running it

```bash
cd tools/payroll_replay
/private/tmp/loidis-ui-check/bin/python -m pytest -q
```

`/private/tmp` can be cleared. If that environment is gone, make a new virtualenv from
`requirements.txt`.

Ports used earlier:

| Service | Port |
|---|---|
| Rota (`web/`) | 3000 |
| payroll_replay versions | 8765, 8766, 8767 |
| Mileage checker | 8787 |
| Routing (Dorset / Leeds) | 5001 / 5002 |

Check which are still running. Don't kill anyone else's sessions without asking.

## 7. Rules (unchanged)

- Never read `.env` files.
- CareLineLive API: GET only.
- Real data stays in `data/private/`. Never quote names, addresses or health details in chat,
  commits or logs.
- Tests use made-up data only.
- The tool only suggests. A person approves every correction and the export.
- Record choices in `docs/DECISIONS.md`.

## Acceptance

An office administrator downloads the agreed CareLineLive reports, uploads them, reviews the flagged
discrepancies, approves corrections and exports payroll. They never prepare the office workbooks by
hand. Those workbooks are used only during development, to check that our figures reproduce the
office's.
