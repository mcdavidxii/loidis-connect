# Rota engine

The engine builds a draft week of visits and suggests cover for absences. It follows
every must-have rule, keeps travel and mileage down, balances carers' hours, and
rewards continuity. **It only suggests; a coordinator approves before anything is
published.** Prototype code: [`../engine/`](../engine/).

## Inputs

| Input | Fields |
|---|---|
| Visits | Client, day, preferred start, time window (e.g. ±15 or ±30 min), duration, carers needed (1 or 2), required skills, locked carer (optional) |
| Clients | Location, commissioned hours per week, funder (council/private), gender preference, do-not-send carers, recent carers |
| Carers | Home location, availability blocks (including night shifts past midnight), skills, travel mode (car/foot/bus), contracted and maximum hours, DBS and training expiry |
| Absences | Annual leave, sickness, training, by day |
| Travel | Time and miles between every pair of locations, per travel mode |
| Settings | Pay rate, mileage rate, whether travel time is paid, weights for continuity and hours balance, rest after nights |

## Rules

| Rule | Type | Status |
|---|---|---|
| Carer available, not on annual leave or sick | Must | Built |
| DBS check and mandatory training current on the visit date | Must | Checked when expiry dates are supplied. The Review screen identifies suggested assignments with missing dates. |
| Carer's contract active on the visit date (optional start and finish date, inclusive; blank = no limit). Failure reason: "contract not active". Later from CareLineLive `/carers/{carer}/contracts` (`start_date`, `finish_date`) | Must | Built |
| Required skills present (hoist, medication, nights) | Must | Built |
| Visit starts within its time window (±15/±30 min, set per visit) | Must | Built |
| One client's visits on the same day keep their booked order when both are filled. Visits that overlapped as booked keep that exception. A double-up is one visit needing two carers. | Must | Built |
| Two different carers on double-up visits, starting together; each travels from and to their own places | Must | Built |
| Client's gender preference (e.g. no male carers) | Must | Built |
| Client's do-not-send list (carers not allowed to that client) | Must; may be **suggested** to the coordinator when it blocks a visit | Built |
| Client's safeguarding bar | Must; **never** suggested | Built |
| Weekly maximum hours | Must | Built |
| Sleep-ins (22:00 to 07:00 at the client's home); count towards carers' hours in full, as in CareLineLive (setting); sleep-in pay handled in payroll later | Must | Built |
| Rest after a sleep-in before the next shift (default 11 h, to confirm) | Must | Built |
| Late shift followed by an early shift | Allowed (Loidis) | — |
| Meal breaks on long shifts | Must | Not yet (policy to confirm) |
| Lowest cost of travel: paid travel time + mileage for drivers | Preference, **priority** (Loidis) | Built |
| Balanced hours: carers reach their target share, avoid going over. Loidis (decision 2026-11-16, `DECISIONS.md`) sets the target as an equal share of hours within each team; the weekly maximum is the hard limit | Preference, **priority** (Loidis) | Built |
| Same carers as recently (continuity) | Preference, tie-breaker | Built |

## How a run works

1. Take the week's visits (from each client's repeating pattern).
2. Keep locked visits as they are.
3. Solve each day as a vehicle routing problem with time windows (OR-Tools): each
   carer availability block is a "vehicle" starting and ending at home. The engine
   plans each carer's whole day at once, so the next visit is close to the last one.
4. Double-ups are solved in two passes: first find a plan, drop any half-filled
   double-ups, then polish with "both carers or neither".
5. Days run Monday to Sunday so weekly hours and rest after nights carry forward. If a later visit is unfilled and only the required number of carers are eligible, the engine can retry once with capacity from their weekly minutes or days set aside. The retry must cover all the visits the first plan covered and at least one more.
6. Output: each carer's route and timeline, travel time and miles, unfilled visits
   with reasons and the nearest carers who were busy, client and carer hours gaps,
   and unfilled carer-minutes by hour (where extra carers are needed).

## Costs the engine balances (pence, all settings)

- Travel time at the carer's pay rate (if travel time is paid)
- Mileage for drivers (default 45p per mile); walkers and bus users cost none
- Continuity penalty for a carer new to the client (small: Loidis puts travel and
  carers' hours first; on the same data this cut travel 8% and filled 2 more visits)
- Unused contracted time (paid anyway) and time beyond contract
- Moving a visit off its booked start: `shift_pence_per_min` pence per minute of difference (default 0, so any start inside the visit's window is free). Same units as the travel and hours costs above, so 15 means a 20-minute move costs the same as 300p of travel. A double-up is charged once; sickness-cover pins are not charged
- Changing a visit's carer: `change_pence_per_visit` pence for each carer slot filled by someone not in the visit's `current_carers` (default 0 = ignore the current allocation). Applied on the arcs into the visit's stop, the same way as the continuity penalty, so swapping one carer of a double-up costs one change. Visits with no current carers (unallocated) have no change cost.

### Two modes

- **New rota** (no `current_carers`, or `change_pence_per_visit` 0): plans the week from scratch.
- **Improve my rota** validates a starting plan using the coordinator's assigned carers,
  the permitted visit windows and the normal route and weekly constraints. It reserves
  scarce capacity and tries day repairs, prioritising days with double-up gaps. It keeps
  every booking already covered by the feasible plan, and at the same coverage prefers
  fewer changes to carers or booked starts followed by lower travel cost among the alternatives found. The
  validation and repair search is time-bounded. Review shows all previously covered
  bookings and which were validated with a repair or left for a decision.

### Change classes (Improve my rota)

Each visit with carers gets a `change_class`:

- `carer`: the carers differ from `current_carers`, or the visit was unallocated. If `new_time_needed` is true, include the new start when applying the change.
- `time_with_change`: same carers, start shifted beyond the tolerance, and a carer on it gains or loses another visit that day (must be applied too).
- `time_note`: same carers, shifted beyond the tolerance, carer-day untouched (only fits the travel model).
- `time_within_tolerance`: same carers, shifted by no more than the tolerance (a note).
- `late_arrival`: same carers, starting 1 to `late_arrival_minutes` after the booked start (back-to-back travel); listed for approval, never a time edit, even beyond the tolerance. Priced in the solver at `late_pence_per_min` (default 15) up to the allowance and the full `shift_pence_per_min` beyond it; never for time-critical visits.
- `unchanged`.

Metrics: `changes_to_apply` = `carer` + `time_with_change`; also `time_notes`, `time_within_tolerance` and `carer_changes_new_time`.
- `arrival_tolerance_minutes` controls which time shifts start as advisory. The report checks the result of leaving each advisory shift at its booked time and includes any edits required for availability, travel, client visit order or overnight rest. It flags conflicts that need a decision, including unfilled visits whose existing allocation remains in the current rota.
- A very large penalty for any unfilled visit, so filling visits always comes first

## Sickness cover

Mark the carer absent and replan the affected day. The search starts from the existing
plan and requires unaffected visits to stay with their existing carers. Any movement
stays within the booked window and respects the client's visit order. Overnight cover
must leave enough rest before the carer leaves for their first existing visit the following day.
If unaffected assignments cannot be preserved, the cover run stops with an error.

## Unfilled visits

Each unfilled visit shows the reason, the nearest suitable carers and what kept them
busy, and any free carer blocked only by the client's do-not-send list ("possible if
you approve"). The coordinator decides; the engine never books them.

## Travel times

- Default (the estimate): straight-line distance times a road factor (1.35), at typical speeds per mode.
- Travel is pluggable (`loidis_rota/travel.py`): a `TravelProvider` gives minutes and miles for a pair of
  places and a mode. `problem.travel` holds it (default `EstimateTravel`; it is not part of the Problem
  JSON); the solver, the report and the scoring of a current rota all use it, so every plan being compared
  uses the same figures. `solve_week(..., travel=provider)` and `cover_absence(..., travel=provider)` set it
  for a call. `MatrixTravel(table)` holds precomputed car travel keyed by (from, to) place; a pair that is
  not in the table, and every other mode (walking, bus), falls back to the estimate.
- Road routing: a local OSRM server on public OpenStreetMap extracts (see `tools/routing/README.md`); the
  service builds the table and passes a `MatrixTravel` (see `service/README.md`). Live traffic is not used.

## Open questions

See [`OPEN_QUESTIONS.md`](OPEN_QUESTIONS.md), section "Rota rules".
