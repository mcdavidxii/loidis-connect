# Payroll engine

**Status** Local draft implemented, 2026-12-12 (updated after Phase B). Built: upload-started run (bookings, Mileage report, Visit Times, optional Client Journal and rates), locations from the CareLineLive address snapshot with local road maps, rules-mode mileage as the default with office mode alongside, visit-to-visit routes that flag unmeasured legs, Visit Times clocking checks (evidence only), office entries (hours adjustments, leave, rota-paid carer) in memory, per-proposal approvals with approver name, final review per carer, and an in-memory draft download (zip of CSV files). Not built: Visit Financials (Method 1), minimum-wage verdict (needs a confirmed rate), shared service and database integration. The [payroll UI](../tools/payroll_replay/README.md#ui) defaults to session memory. Local file writes require `--file-mode`. Shared service integration is pending. The business plan, evidence and reviewer decisions are in [`PAYROLL_MILEAGE_PLAN.md`](PAYROLL_MILEAGE_PLAN.md). This page is the build spec for the calculation engine, the counterpart of [`ROTA_ENGINE.md`](ROTA_ENGINE.md).

The payroll engine turns one pay period's CareLineLive exports into **proposed** pay quantities for each carer: hours by pay category, and mileage. The office then acts on single visits or days, for example "cancel this visit" or "she wasn't driving on Tuesday". The engine recalculates hours and distance and shows the change as a proposal with its evidence. **It only proposes.** Nothing changes pay until an office user approves it, and nothing is ever written back to CareLineLive.

## The picture

```mermaid
flowchart LR
  subgraph Exports["CareLineLive exports (read only)"]
    B[Bookings CSV]
    VT[Visit Times]
    VF[Visit Financials]
    MR[Mileage report]
  end
  B & VT & VF --> IMP[Import and match]
  MR --> CTRL[Control totals]
  IMP --> DAYS["Carer-days<br/>ordered visits and legs"]
  DAYS --> BASE[Baseline pay<br/>hours and miles]
  ACT["Office actions<br/>cancel visit, not driving,<br/>hours change, extra trip"] --> PROP[Proposals with evidence]
  DAYS --> SUG["Suggestions<br/>pair-days, missing clockings"] --> PROP
  PROP -->|office approves| APP[Approved changes]
  BASE & APP --> LINES[Pay lines]
  CTRL --> LINES
  LINES --> REV[Review and sign-off] --> EXP[Payroll export]
```

## What the engine works on

| Thing | What it holds |
|---|---|
| **Period** | 24th to 23rd, `Europe/London`. Rates, settings and the import versions used. |
| **Visit** | Booking ID, client ID, date, planned start and finish, status and cancellation flags from the export, one **allocation** per carer (a double-up has two). |
| **Carer-day** | One carer's visits on one date in time order, with **legs**: home to first visit, visit to visit, last visit to home. This is the unit that mileage is calculated and corrected on. |
| **Leg** | From and to (booking location references), CareLineLive miles for that visit (Visit Financials) and local road miles (our router), each with its source. Home legs (home to first visit, last visit to home) are kept but marked **not paid**: Loidis does not pay them (owner, 2026-12-12). |
| **Pay line** | Carer, category (regular hours, waking night, sleep-in, on-call, leave, mileage 35p, extra mileage 45p, other), quantity, unit, rate, and the trail back to the visits and actions behind it. |
| **Action** | Something the office did: who, when, what it applies to, reason, evidence, state. |
| **Proposal** | The engine's calculated effect of an action or suggestion: before, after, difference, method. |
| **Review item** | Something the engine cannot decide: an unknown driver, a missing figure, a conflict between exports. |

## Baseline (before anyone touches it)

Reproduces how the office works today (November 2026 replay: all 23 carers' hours and rates match the final payroll).

- **Hours** = CareLineLive booked durations of every allocated booking, including cancelled ones, with double-ups counted in full for each carer. Waking nights, sleep-ins, on-call and leave are taken out of base hours and paid as their own lines. A mid-period rate change splits the base hours by date.
- **Mileage**: Loidis pays visit-to-visit miles only, not home legs (owner, 2026-12-12). **Conflict to resolve:** in November the office paid CareLineLive **Booked** miles (the sheet figure equals Booked for 21 of 22 carers, Payable for none), and CareLineLive says Booked includes home legs. Payable is lower than Booked for 21 of 23 carers (16,646.67 vs 11,847.82 miles in total) and may be the visit-to-visit figure, depending on contract mileage settings. Until that is confirmed the engine shows Booked, Payable and its own visit-to-visit estimate side by side, at the mileage rate. Per-visit miles come from Visit Financials once we have that export; until then the period total from the Mileage report is the only figure, and corrections are day totals.

## Office actions

Each action is recorded once and never edited. A correction is a new action that supersedes the old one.

| Action | Office enters | Engine proposes | Then |
|---|---|---|---|
| **Cancel a visit** | Visit, which carers it affects, whether they travelled before the cancellation, reason | Mileage: rebuild that carer-day without the visit (A → B → C becomes A → C) and take the difference in **paid** legs. Home legs are unpaid, so cancelling the first visit removes the leg from it to the second (A → B), and cancelling the last removes the leg into it; a day left with one visit has no paid miles. Method 1: the visit's own CareLineLive miles from Visit Financials. Method 2, fallback or check: our road distance before minus after. Hours: no change by default, because the office pays booked hours for cancelled visits today; a cancellation-pay setting can change that once the rule is confirmed. | Office checks the before/after route on a map and approves, edits the miles with a reason, or rejects. |
| **Not driving (passenger)** | Date, the two carers, who drove, which visits were shared (default: all the visits they did together that day) | Remove the passenger's miles for the shared legs only. Legs the passenger drove alone stay. | Office approves. An unknown driver stays in review and nothing is deducted. |
| **Worked a double-up / added to a visit** | Visit and the carer who attended but isn't in the export | Add the visit's hours to that carer and the legs to their carer-day | Office approves. |
| **Hours adjustment** | Carer, signed minutes, booking or date, reason | The hours change on the right pay line | Office approves. Replaces today's free-text notes. |
| **Extra trip (45p)** | Date, from, to, miles, reason | An extra-mileage line | Office approves. What qualifies is still unknown. |
| **Leave, rate change, rota-paid role** | Dates, days or rate | The matching lines | Settings, effective-dated. |

Every proposal shows: the carer-day before and after, the miles from each source, the method used, and anything it could not work out. If the route can't be calculated, the result is negative, the visit order is ambiguous (tied times), or the export has already removed the visit, the proposal goes to review instead of calculating a number.

## Suggestions (engine finds them, office confirms)

| Suggestion | How it's found | Reliability (November 2026 check) |
|---|---|---|
| **Shared car / pair-day** | A carer with at least 5 visits that day, at least 80% of them with one partner | 52 pair-days found; 41 of the 48 entries in the office's passenger log fall on one. Finds the pair, not the driver. |
| **Who was the passenger** | 1. **Note writer:** on the shared double-up visits, the carer who wrote the visit notes (Client Journal report, Author) is the non-driver. This is office practice (owner, 2026-12-12). If both or neither wrote notes, or they split, fall back. 2. The carer with fewer visits that day. 3. Pair history. The suggestion shows which test decided it. | Note writer: not yet measured; needs the Client Journal report for 24 Oct to 23 Nov 2026, tested against the office's passenger log. Pair history right 18 of 23, fewer visits 25 of 29 on logged days. Built in part 2 (`suggest.py`, `passenger_check.csv`); the tool's own November run over the 45 logged days in the period (pair history leaving the tested date out): pair history 19 hit, 9 miss, 17 unknown; fewer visits 28 hit, 5 miss, 12 unknown; note writer not run (no journal yet). In this order (fewer visits before pair history) the combined suggestion got 34 right, 6 wrong, 5 unknown; with pair history first it was 28 / 12 / 5. Always a suggestion only. |
| **Who wrote the visit notes** | The CareLineLive **Client Journal report** (xlsx) names the writer: columns Group, Date, Time, Client, Type, Categories, Attachments, **Author**, Content. A 12 Dec 2026 sample had Author on 43 of 43 entries, all of them rostered carers; types Visit Note, Departure Comment, Handover Note. No booking ID: join on client, date and time. The **Task Completions** export names `CompletionCarer` and `CompletionWhen` (23% of task rows completed in the same sample), also without a booking ID. The engine reads only who, when, which client and entry type; it never imports note text, task content or medication columns. | Not yet tested against the passenger log: needs both reports for 24 Oct to 23 Nov 2026. A note shows who was at a visit, not who drove: a signal only. |
| **Cancelled in CareLineLive but miles still counted** | Cancelled booking with legs in the carer-day | To measure once Visit Financials is in. |
| **Missing or odd clocking** | Visit Times row missing, or check-out far from booked | Uses the existing Visit Times join. |

## Where the code lives

| Part | Location | Notes |
|---|---|---|
| Calculation engine | Part 1 is built inside [`tools/payroll_replay/payroll_replay/`](../tools/payroll_replay/README.md) (the planned `payroll/loidis_payroll/` package comes later): `days.py` (carer-days and legs), `actions.py` (cancel, not driving, add carer; proposals), `plan.py` (ties it together before `engine.run`), `reports.py` (mileage modes, travel time), `engine.py` (baseline and the mileage mode switch). Part 2: `suggest.py` (pair-days, passenger tests, passenger check; pure), `evidence.py` (Client Journal and passenger log readers), and the UI pages in `ui.py` | Pure functions: no database, no logging of personal data. Python 3.9 compatible; the tool does not import from `service/`. |
| Distances | `tools/payroll_replay/payroll_replay/routing.py`: a `Router` interface, `OsrmRouter` (loopback OSRM `/table` only, cached) and `FakeRouter` for tests. Mirrors [`service/loidis_service/routing.py`](../service/loidis_service/routing.py) | Private addresses never leave Loidis Connect. |
| Locations | `tools/payroll_replay/payroll_replay/locations.py`: reads the API snapshot folder from disk (client and carer coordinates, carer name matching) | Mirrors `service/loidis_service/cll.py`; no API calls. |
| Imports | The replay tool's own loaders (`inputs.py`); the bookings loader now also reads `ClientId`. New parser for Visit Financials once a sample exists | |
| Local screens | Guided local draft review with a booked-visit timeline, local client labels and separate estimated journeys | Until the payroll data scope is approved. |
| Service and web app | `service/` endpoints and `web/` screens, like the rota | Only after the payroll data scope, permissions and retention are approved ([`DATABASE.md`](DATABASE.md)). |

## Build steps

| Step | Builds | Done when (synthetic test data) |
|---|---|---|
| 1 | Engine package with the baseline, carer-days and legs, moved out of the replay tool | November replay gives the same pay lines as today's tool. |
| 2 | Actions and proposals: cancel visit (Method 2, our routing), not driving, hours adjustment, extra trip; append-only action log | Tests for a cancelled middle, first and last visit, a fully cancelled day, travel before cancellation, a shared day with one solo leg, an unknown driver staying in review, and a superseded action counted once. |
| 3 | Visit Financials import and Method 1 | Needs a sample export first. Per-visit miles add up to the Mileage report total, or the difference is shown. |
| 4 | Suggestions on the review screen: pair-days, passenger, notes evidence if it proves useful | Each suggestion links to its evidence and does nothing until confirmed. |
| 5 | December 2026 run in shadow, next to the office's own payroll | Office explains every difference. |

## Blocked on

- A **Visit Financials** export for 24 Oct to 23 Nov 2026 (for Method 1 and per-visit passenger deductions).
- One carer's **contract mileage settings** (what "Payable" includes).
- **Travel time is not paid** (user, 2026-12-12). Still needed before December payroll closes on 23 Dec 2026: the minimum-wage check that counts visit-to-visit travel time, confirmed against GOV.UK guidance.
- The rule for **pay on cancelled visits**, and what qualifies for **45p**.
- **Home legs:** confirm whether November's Booked-mile payments included home legs, and which CareLineLive figure (Booked or Payable) matches "visit to visit only".
- CareLineLive's answers on how they calculate distance (asked 2026-12-11).
