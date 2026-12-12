# Open questions

Tick items off and record answers in `DECISIONS.md` where they lead to a decision.

## From CareLineLive (logged in)

- [ ] Screenshots (names blurred): rota day and week view, assigning a visit, a client's
      package/hours page, a carer profile, travel and mileage settings, the Reports menu
- [x] Which exports exist (rota/visits, clients, carers, timesheets) and in what format.
      **Answered 2026-12-11 (CareLineLive support):** exports only, no booking API. Bookings
      CSV, Visit Financials (per-visit mileage), Visit Times (actual times) and the Mileage
      report (period totals). No exports for client schedules or compatibility rules. See
      `CARELINELIVE.md`. Still to see: Visit Financials columns (needs a sample export)
- [x] Is there an API? **Yes, but no bookings endpoints** (see `CARELINELIVE.md`)
- [x] Ask CareLineLive support to enable API access for Loidis. **Enabled; token works** (read-only check 2026-11-16)
- [ ] Which export or report lists bookings **with booking IDs**, carers and times?
      (Needed for the "round per carer" bridge). **Not the .xlsx Bookings report** (names
      only, no IDs; checked 2026-11-16). **The CSV export `bookings_optimised.csv` has
      them** (a UUID per row, client IDs match the API; 2026-11-16). Kept open until a
      full week's CSV is checked (see below). Tempaid and Hastee integration exports and
      other reports are no longer needed if the CSV works
- [ ] How exactly is `bookings_optimised.csv` produced in CareLineLive? **Answered in
      part (2026-11-16):** another option of the Bookings report in Reports, so it is
      reproducible from the web app whenever bookings exist. Remaining: note the exact
      option name as shown on screen, and run it for a full generated week to confirm
      every day is present with a booking ID on every row
- [x] Why was the Bookings report for 2026-11-24 to 2026-11-29 (and 23-29) empty?
      **Bookings not yet generated** (2026-11-16): the coordinator generates the next
      bookings once staff availability is known, with no fixed day. Bookings exist up to
      22 Nov and none after
- [ ] Where does the coordinator keep carers' availability? It is not in CareLineLive
      (the Carer Availability and Work Patterns reports are empty), so it must come from
      the coordinator. The key input question for the engine
      *Note 2026-11-16: Loidis Connect will hold carers' working hours and weekly
      maximum, entered by the coordinator (see DECISIONS.md). Current practice is still
      worth asking.*
- [ ] Where are carer compatibility rules kept? No report or export lists them, nor
      client schedule entries or rounds (checked 2026-11-16, public help centre and
      reports run). Ask the coordinator and CareLineLive
      *Note 2026-11-16: Loidis Connect will hold each client's do-not-send carers,
      entered by the coordinator (see DECISIONS.md). Current practice is still worth
      asking.*
- [x] Do task completions (`/client-task-completions`) include future, planned visits?
      **No**, only completed tasks (read-only check 2026-11-16). Booking IDs for future
      visits must come from an export; completions are for history and continuity only
- [ ] Create a dedicated view-only CareLineLive user and replace the API token with one
      created from it
- [x] Ask CareLineLive whether booking read and allocation endpoints are planned.
      **No** (2026-12-11, CareLineLive support): no booking, visit or timesheet endpoints
      are planned; only static data is available via the API
- [ ] How Loidis uses carer compatibility today (Warn / Exclude / Preferred / Only)
- [ ] Are regular carers set on client schedule entries, or allocated each week?
- [ ] Do clients have multi-week schedules (week 1 / week 2)?
- [ ] Are carer service areas set up?

## Rota (care coordinator)

- [ ] Is the rota copied forward from last week or built from scratch? Hours per week?
- [ ] How often is sickness cover needed, and how long does it take?
- [ ] Rank what makes a good rota: travel, continuity, carer hours, client preferences
- [ ] Top 3 frustrations with the CareLineLive rota
- [ ] How do you see which clients are short of hours today?
- [ ] Do carers have fixed areas or rounds?
- [ ] How many visits need two carers?
- [x] Is travel time paid, and how is it calculated? **No**, travel time is not paid (user, 2026-12-12)
- [ ] Number of active clients, carers, and visits per week
- [ ] How many carers drive vs walk or use buses?

## Rota rules (engine settings to confirm)

- [ ] Carer pay rate (engine assumes £12.71/h)
- [x] Is travel time between visits paid? **No** (user, 2026-12-12; corrects the
      "Yes" of 2026-11-15, which November 2026 payroll and CareLineLive's 0 payable
      travel time did not support)
  - The rota engine still assumes travel time is paid (`travel_time_paid` defaults to
    true and the Loidis settings file leaves it unset). Setting it to false changes how
    the engine weighs travel against mileage: to decide before changing it.
  - Payroll still runs a minimum-wage check that counts visit-to-visit travel time
    (arithmetic only; the rule to confirm against GOV.UK guidance).
- [ ] Mileage rate per mile (engine assumes 45p) and does it include the first and last
      trip from and to home?
  - 2026-12-11 (CareLineLive support): CareLineLive "Booked" miles include home legs;
    "Payable" depends on carer contract mileage settings. November 2026 payroll used
    Booked. Should home legs be paid? **No** (owner, 2026-12-12). Still to confirm with
    the office whether November's Booked-mile payments included them.
- [x] Night shifts are **sleep-ins** (2026-11-15)
- [x] Sleep-ins count towards carers' hours in full (CareLineLive shows a 10 h block in
      the carer's total) (2026-11-15)
- [x] Sleep-in pay (flat rate or hourly): **flat £60 a night** (November 2026 payroll);
      whether time woken during a sleep-in is paid on top is still open
- [ ] Rest needed after a sleep-in (engine: 11 hours)?
- [x] Late shift followed by an early shift: **allowed** (2026-11-15)
- [ ] Breaks: is a meal break required on long shifts?
- [ ] Hours balancing: contracted hours guaranteed, or zero-hours?
- [x] Priority when they conflict: **less travel and carers getting their hours**, then
      continuity (2026-11-15)
- [x] Do-not-send: **hard rule**, but can be suggested to the coordinator when it
      blocks a visit (2026-11-15). Which restrictions are safeguarding (never suggested)?
- [ ] Any clients who accept only named carers (an allow-list, not just do-not-send)?
- [ ] Which time windows are standard (±15, ±30) and which visits are time-critical?

## Owner / manager

- [ ] Which councils fund clients? Do contracts require a call monitoring provider
      (e.g. CM2000), UK-only hosting, or an NHS-assured records system?
- [ ] CareLineLive renewal date and notice period
- [ ] Is there a registered nurse who could be the Clinical Safety Officer?
- [ ] Budget, target date, and whether Loidis owns the software or licenses it

## Development team

- [ ] Team size and skills
- [ ] Will the development team host and support the platform after launch?
- [ ] Might the platform be sold to other agencies later? (Affects naming and NHS assurance)
