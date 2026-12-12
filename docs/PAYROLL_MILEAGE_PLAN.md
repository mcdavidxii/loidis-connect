# Payroll and mileage implementation plan

**Status** Draft for office and technical review. Direction agreed 2026-12-09; inputs confirmed with CareLineLive support 2026-12-11. A [local draft tool](../tools/payroll_replay/README.md#upload-desk-start-a-run-from-carelinelive-exports) is available and covers upload, validate, settings and rates, calculate, review, approve corrections, final review and export (all in memory). Still not built: Visit Financials import, the minimum-wage verdict, and the shared service. Shared payroll and database integration remain pending. The MVP excludes it ([`MVP.md`](MVP.md)); it is Phase 2 (Finance) in [`SCOPE.md`](SCOPE.md) and the "next module" step in [`PLAN.md`](PLAN.md).

Build a monthly payroll review in Loidis Connect. The office can reconcile hours, correct cancelled visits, confirm who drove and approve mileage before exporting pay quantities. CareLineLive stays read-only. The first release runs alongside the existing payroll process and produces a draft for comparison. The receiving payroll system handles statutory calculations and payment.

The proposed first release keeps **CareLineLive mileage, Loidis road estimates and approved payroll mileage** visible as separate figures. Use a verified CareLineLive baseline during the pilot. Use local road routing to check it and to calculate the effect of an office-confirmed route change. CareLineLive figures are the starting point for pay mileage, and the office approves the payable quantity. Local routing only splits them, checks them and flags anomalies.

## How payroll is done today (November 2026)

Two hand-typed spreadsheets, with no formulas. Private analysis evidence lives in `data/private/Payroll/` (git-ignored); nothing from it is copied into this repo.

- **Hours** start from CareLineLive "Booked" hours: the planned durations of all allocated bookings, including cancelled ones. Two-carer visits count in full for each carer. Actual times are not used.
- **Hand adjustments** are made in minutes or hours, with no recorded reason.
- **Special pay**, taken out of base hours: waking nights at £14/h, sleep-ins (9 h bookings) flat £60/night, on-call flat £30/day, annual leave counted at 7.5 h/day. A mid-period rate change is split into two lines. One role is paid from the rota.
- **Mileage:** CareLineLive Booked miles (which include home legs), minus passenger deductions on shared-car days (from a hand-kept daily log) and legs of cancelled visits. Paid at 35p/mile. A separate list of extra trips is paid at 45p/mile; the rule for it is unknown.
- **Travel time between visits** is booked in CareLineLive but is not paid as a separate line.

## Inputs and evidence

| Input | Use in the review | What to check |
| --- | --- | --- |
| CareLineLive Optimised Bookings CSV | Booking and client IDs, allocated carers, planned times and cancellation flags | Saved exports may differ by date or version. Match names to stable carer IDs and review ambiguous or missing allocations. |
| CareLineLive Visits or Visit Times export | Check-in and check-out evidence, visit order and attendance | Match to the booking and each affected carer. Show uncertain joins, blank clockings and conflicts with the booked record. A missing clocking needs review before it can determine pay. |
| CareLineLive Visit Financials report | Per-visit, per-day mileage payments: the source for individual deductions | Columns not yet seen; needs a sample export. |
| CareLineLive Mileage report | Period totals only (support, 2026-12-11: no per-day export), as a reconciliation control | Check the period, team, carer, scope and field used. "Booked" miles include home legs; "Payable" depends on each carer's contract mileage settings. Individual deductions need evidence for their specific journey or day, so use Visit Financials. |
| Address and contract data | Booking location, saved pins, transport type, approved rates and eligible home journeys | Prefer the address selected for the booking. If the only available pin is the client's saved preferred address, flag that fallback. Planning defaults need an approved payroll rule before they can affect pay. |
| Office records | Manual cancellations, attendance corrections, driver and passenger records, leave and other pay adjustments | Capture the applicable visit or day, the reason, the evidence and the approving user. Keep personal details in the restricted payroll record. |

There are no booking, visit or timesheet API endpoints and none are planned (CareLineLive support, 2026-12-11; see [`CARELINELIVE.md`](CARELINELIVE.md)), so every period input is an export. Take the bookings CSV after the period closes. Visit Times has no booking ID: join on carer, client, date and start time.

A missing figure stays unknown. An explicit zero carries its source and the reason for zero where required. Retain the original input details and import version so a reviewer can reproduce the calculation. Overlapping exports with the same booking ID are versions of the same record. Show changes that affect an approved adjustment before accepting a newer record.

## Monthly office workflow

1. **Create the period.** Use the 24th of the previous month through the 23rd of the closing month, inclusive, in `Europe/London`. The calculation window ends at midnight starting the next 24th. Keep overnight lines crossing that boundary in review until the office agrees how to allocate them. Each payable segment and adjustment belongs to one run. A split across the boundary gives each segment a distinct source reference.
2. **Import and reconcile visits.** Show booked, clocked and approved hours for each carer. The office resolves missing clockings, reassigned visits, duplicates, double-ups and changes to booked times. A double-up has one allocation and attendance decision per carer.
3. **Enter office corrections.** A coordinator can record a cancellation even when the imported booking is still active. Capture the visit, affected allocations, reported cancellation time when known, whether travel occurred, the reason, the source and the reviewer. Keep both the imported status and the office decision. The office can also approve a dated mileage adjustment when its original record is at day level.
4. **Review pay quantities.** Keep regular care, waking nights, sleep-ins, leave, paid travel, other allowances and cancellation pay in separate categories. The office selects approved effective-dated rates and units. Resolve split-rate periods and rota-based exceptions before export. Record hand changes to hours in an **hours adjustments log** (signed minutes, booking or date, reason, approver), which replaces free-text notes. Record the 45p trips as **extra mileage claims** (date, from, to, miles, reason, approver); what qualifies is unknown. Run a **minimum-wage check** per carer per pay period: total pay divided by (care hours plus travel time between visits), compared with the minimum-wage rate setting, with shortfalls flagged for review. Which travel and which pay count must be confirmed against GOV.UK guidance (see [`COMPLIANCE.md`](COMPLIANCE.md) item 11).
5. **Calculate mileage and review exceptions.** Show the source miles, local route, effect of each approved change and proposed payable miles. Record who drove and who travelled as a passenger where the office has evidence. Driver confirmation determines the driving claim; an unknown driver stays in review.
6. **Approve and export.** The reviewer opens the underlying evidence for exceptions and approves a numbered version of the run. Freeze its inputs, policy, results and export. A later import or manual change creates a reviewed correction linked to the original period, approved revision and export. The reviewer assigns the correction to the agreed open period and checks whether the original line was already submitted.

## Distance differences and deductions

### Compare the same journey

Record the CareLineLive screen or export column, date, carer, units and endpoints. A roster travel estimate describes one leg. The Mileage report can include multiple visits and home legs. Payable and Paid are distinct from Booked. Show comparable differences only when the scope on both sides is known. [CareLineLive travel estimates](https://support.carelinelive.com/hc/en-us/articles/5947875395103-Travel-Time-Estimates) · [CareLineLive Mileage report](https://support.carelinelive.com/hc/en-us/articles/5947875629599-Mileage-Report)

For a single leg, compare the direction, actual booking address, pin or location fidelity, and transport mode. CareLineLive can use a different address for an individual booking and can calculate distances using postcode, full address or geocoded location. Save the location references and local map and routing version used in the calculation. Use the existing mileage checker for individual legs and local OSRM for the day route. [CareLineLive booking addresses](https://support.carelinelive.com/hc/en-us/articles/6022868660511-Carer-Client-Addresses) · [CareLineLive mileage settings](https://support.carelinelive.com/hc/en-us/articles/5947875699871-Mileage-Settings) · [Loidis mileage checker](MILEAGE_CHECK.md)

Keep four values visible in the review:

| Value | How the office uses it |
| --- | --- |
| CareLineLive source miles | The imported Booked, Payable or Paid figure, identified by field and scope. The office confirms which figure is the starting basis for the run. |
| Loidis road miles before and after | Estimates using the same router, pin versions, transport mode and home-journey rules on both sides. |
| Office adjustments | Approved route reductions or other mileage adjustments with a reason, a source and a check for any upstream deduction. |
| Approved payable miles | The final quantity sent to payroll, with its rate, unit and supporting calculation. |

### Calculate the effect of a cancellation

Use CareLineLive's own per-visit mileage from Visit Financials as the **first source** for the deduction. Use the local route difference described below as the fallback when Visit Financials does not isolate the cancelled stop's legs, or as a check on it.

If a carer was going from A to B to C and B was cancelled before travel, recalculate the route from A directly to C. Subtract the corrected local route from the original local route. When several stops are removed, rebuild the whole affected route so neighbouring changes share the correct replacement legs. Apply the same home-journey rules before and after. If a cancellation changes the first or last stop, recalculate the relevant home leg when it is eligible. If every stop was cancelled before travel, the corrected route has zero visit and home-leg miles. If the carer actually travelled to a cancelled address, retain that evidence and review the actual journey and any separate cancellation allowance. CareLineLive allows cancellation mileage to be authorised. [CareLineLive cancellation guide](https://support.carelinelive.com/hc/en-us/articles/5947909573279-Cancel-a-Booking)

Use the local calculation to **propose** a deduction. Subtracting a Loidis route difference from CareLineLive is a combined calculation that requires an approved policy for the period. The two routers may assign different mileage to the same cancelled detour. Retain the original source figure and the calculation method with the approval. Before applying the difference, verify that the starting miles include the affected route and reconcile deductions already applied in CareLineLive or the office worksheet. If inclusion is unknown, keep the difference in review. An independently supported office amount can be approved and applied in its own right. If the route cannot be calculated, the result is negative, or tied visit times make order ambiguous, show the case for review and withhold an automatic deduction.

**Synthetic example.** CareLineLive shows 12.00 miles for a comparable day. Loidis calculates 10.00 miles before the cancellation and 8.50 after it. The cancellation changes the local route by 1.50 miles. If the office confirms CareLineLive included that stop and approves the combined method, the proposed payable quantity is 12.00 − 1.50 = **10.50 miles**. It uses the CareLineLive baseline and the Loidis adjustment. The original 2.00-mile difference between the systems stays visible. If CareLineLive already removed the stop, the additional cancellation deduction is zero.

### Handle shared journeys

The transport profile is not reliable for identifying the driver (November 2026 check against the office's passenger log: right on 5 of the 29 shared-car days where it gave an answer). Instead, suggest a **pair-day**: a carer with at least 5 visits that day, at least 80% of them with one partner. The data identifies the pair but not who drove. The system suggests the passenger (pair history first, then the carer with fewer visits that day) and an office user confirms. Deduct the passenger's per-visit mileage for only the shared visits, using Visit Financials. An unknown driver stays in review.

Record the driver, passenger or unknown role and the date or journey covered. When an office entry covers part of a day, record which visits it affects. Pay the approved driving claim once for that journey. Review any passenger mileage or travel-time treatment separately against office rules.

Calculate one payable outcome per affected journey and carer allocation from the versioned starting figure and the combined approved corrections. Apply cancellation changes to the route first, then assess driving eligibility on the remaining legs. Link each adjustment to the impacted journey, allocation or day. Overlapping day-level adjustments go to review when the records cannot identify which legs they cover. If a fresh CareLineLive import already includes the same cancellation, reconcile the earlier local deduction against the new version before approving it. Keep the earlier evidence and count the deduction once.

## Hours rates and export

Store hours internally as minutes and keep the original unit. Share the evidence used to convert hours and minutes, decimal hours, days and nights. Store mileage at full calculation precision and currency using exact decimal or minor-unit amounts. Apply the agreed rounding at the agreed stage. Flag text quantities, unknown units and Excel time values in rate columns for review.

An approved pay line records carer, category, approved quantity, unit, effective rate, pay period and traceable source. Produce a reviewer view of the totals by carer and category and a versioned file in the payroll provider's agreed format. The draft can be exported for comparison during the pilot. Final export requires a signed-off version and independently reconciled totals for that version.

Give each approved export a stable identifier and checksum. Regeneration of the same version yields the same identity. Track whether it was generated, submitted or reconciled with the receiving payroll. Where the receiving system accepts a non-duplicate submission key, use the stable identifier. Otherwise the office confirms the receipt and totals before submitting again. Agree how to replace an unsubmitted file or send an incremental correction after submission. Link corrections to the earlier export and show which pay lines they change.

## Implementation and access

Reuse the [bookings importer](../service/loidis_service/bookings.py), [Visit Times parsing](../service/loidis_service/visit_times.py) and [local route provider](../service/loidis_service/routing.py). Build payroll as a separate review workflow. Replay the approved visit sequence and calculate distances without invoking the rota optimiser. Import reports through the office's existing export workflow. Use the read-only CareLineLive integration for reference data where available. [CareLineLive integration notes](CARELINELIVE.md)

| Record | What it must preserve |
| --- | --- |
| Period and import | Date window, report type and filter scope, version, fingerprint, importer and evidence references. |
| Visit and allocation | Stable booking and carer references, planned and observed times, cancellation and attendance evidence, and a booking-location reference. |
| Office correction | Affected visit, leg or day, superseded record when applicable, source, amount and unit, approval state, actor and timestamp. |
| Journey and driver claim | Ordered legs, location and rule versions, role confirmation, local mileage evidence, starting-mile inclusion and links to each adjustment. |
| Rate and pay line | Effective dates, approved unit and rate, source, submitted amount and trace to the approved quantities. |
| Run revision and export | Approved input and policy versions, approver, totals, export format, checksum and links to later corrections. |

Keep payroll permissions separate from access to rota screens. The service enforces preparer, reviewer and export permissions. Use append-only audit events for sensitive reads, changes, approvals and exports. Keep names, addresses and totals in authorised records, and keep operational logs free of those values. Use encrypted storage and backups, agreed retention and tested restore. Private addresses and coordinates use local routing and stay within Loidis Connect. The public Google comparison is for public examples. [Project security baseline](COMPLIANCE.md) · [Database design and current rota storage scope](DATABASE.md)

The current database design covers the rota. Before storing real payroll data in a shared application, approve its separate data scope, permissions, retention and deployment controls. Start development and integration tests with synthetic records.

## Build sequence and acceptance

| Stage | Deliverable | Accept when |
| --- | --- | --- |
| 0. Now, no code | Fix rates and quantities stored as clock times or text in the payroll sheet | The payroll sheet holds proper numbers in every rate and quantity column. |
| 1. Import and review | Monthly draft with stable source references, pay categories, missing-data states and validation | Importing the same file twice leaves quantities unchanged. Conflicting versions, a missing clocking, an ambiguous carer and a time-formatted rate each produce an actionable review item. |
| 2. Correct visits and calculate mileage | Manual cancellation entry, driver and passenger review, route comparison and adjustment evidence | Test interior, adjacent and boundary cancellations, an entirely cancelled day, and travel before cancellation. Apply a cancellation and a passenger correction, then import a source that already reflects the cancellation. The overlapping mileage changes are counted once. An unknown driver or out-of-map route stays in review. |
| 3. Calculate pay and approve the export | Effective-dated rates, approved pay lines, reviewer controls and versioned output | Test a mid-period rate change and reconcile regular, waking-night, sleep-in, leave and travel lines. A later import leaves the approved run frozen. A correction links to its original pay line and enters one period. Regenerating an export preserves its identity and totals. Verify the duplicate-submission or receipt-reconciliation control with the downstream test import. |
| 4. Run in parallel | One cancellation replay, a full historical reconciliation (November 2026, replayed locally against the private workpapers) and a live period in shadow mode | The replay reproduces the final payroll rows, given the approved adjustments. Office staff reproduce the historical route adjustment, explain remaining differences and approve the rule settings. They compare a full draft to their existing process before authorising live use. The existing payroll process is available as a fallback. |

Stage 1 starts as a local replay tool: [`tools/payroll_replay/`](../tools/payroll_replay/README.md) (offline, git-ignored output, draft figures only).

The acceptance checks use synthetic fixtures during development. Use the confidential local payroll workpapers for authorised historical review. Keep those workpapers in the private payroll folder.

**Later:** capture driver, passenger and actual times at source in the carer app, so the office no longer reconstructs them from exports.

## Decisions for the reviewers

| Reviewer | Decision needed |
| --- | --- |
| Payroll lead | Which CareLineLive mileage field or office-approved figure starts the run, how evidence shows a cancellation is still in that figure, and whether subtracting a Loidis route difference from it is acceptable policy. Agree a tolerance and what difference requires investigation. |
| Payroll lead | Confirm pay categories, effective rates and units, qualifying travel time, eligible home journeys, any gap rules, overnight allocation and rounding. Confirm the receiving payroll import format and required totals (the payroll software is not yet known). |
| Payroll lead | **Urgent, before December payroll closes on 23 December 2026:** the rule for paying travel time between visits and the minimum-wage check, confirmed against GOV.UK guidance. Also decide whether home legs are paid (CareLineLive "Booked" includes them), what qualifies for the 45p rate, and the rule for overnight work crossing the 23rd/24th cut-off. |
| Rota coordinator | Agree who can record a manual cancellation, the evidence for travel before cancellation, the process for resolving conflicting exports, and how drivers, passengers and replacements are recorded. Say where the office gets passenger information today, and the reasons for the current hand adjustments. |
| Payroll approver | Agree who prepares, approves and submits each run, which unresolved items block export, and how the office confirms receipt or authorises a replacement or cross-period correction. |
| Technical and data protection reviewers | Approve import and matching rules, versioning and repeat-run behaviour, audit and access controls, retention and the approach to testing on real data. Supply a sample Visit Financials export so its columns can be checked. |

Record each answer, owner and approval in the project decision log. Advance each stage after its prerequisites and acceptance checks have been agreed.
