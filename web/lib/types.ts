// Types for the engine API contract (see docs/ENGINE_API.md).

export const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] as const;
export type DayKey = (typeof DAYS)[number];
export const DAY_LABELS: Record<DayKey, string> = {
  mon: "Monday",
  tue: "Tuesday",
  wed: "Wednesday",
  thu: "Thursday",
  fri: "Friday",
  sat: "Saturday",
  sun: "Sunday",
};

// ---------- Settings file ----------

export interface HoursBlock {
  start: string; // "HH:MM"
  end: string; // "HH:MM"; earlier than start means it ends the next day (nights)
}

export interface SettingsCarer {
  id: string;
  name: string;
  teams: string[];
  working_hours: Partial<Record<DayKey, HoursBlock[]>>;
  // true (default for new carers): available 00:00-24:00 and the engine chooses their hours.
  // A carer with no blocks is treated the same way.
  available_any_time?: boolean;
  weekly_max_hours: number | null; // null: DEFAULT_WEEKLY_MAX_HOURS
  max_days_week?: number | null; // null: DEFAULT_MAX_DAYS_WEEK
  skills: string[];
  dbs_expiry: string | null; // YYYY-MM-DD
  training_expiry: string | null;
  // contract dates (later from CareLineLive contracts: start_date, finish_date); blank = no limit
  contract_start_date?: string | null;
  contract_finish_date?: string | null;
  active: boolean;
}

export interface SettingsClient {
  id: string;
  ref: string;
  team: string;
  gender_preference: "female" | "male" | null;
  do_not_send: string[]; // carer ids
  safeguarding_bar: string[]; // carer ids
  required_skills: string[];
  time_critical_booking_types: string[];
}

export interface AgencySettings {
  move_window_minutes: number;
  move_cost_pence_per_min: number;
  continuity_weight_pence: number;
  hours_balance: "equal_share_within_team";
  search_seconds_per_day: number;
  change_cost_pence: number;
  arrival_tolerance_minutes: number;
  // A back-to-back visit may start up to this many minutes after its booked start (0, 5, 10 or 15; default 15),
  // costed below moving it; never for time-critical visits. Every late arrival is listed on the plan.
  late_arrival_minutes?: number;
  // Morning, tea and bed visits are never late (default true): they may start up to `never_late_early_minutes` early
  // (0 to 60, steps of 5; default 15) instead. Lunch and other visits keep the late arrival allowance.
  never_late_calls?: boolean;
  never_late_early_minutes?: number;
  // Used only when the booking type does not say which call it is: [start, end) as HH:MM.
  call_time_bands?: { morning: [string, string]; tea: [string, string]; bed: [string, string] };
  // Booking-type words naming each call ("other" = a different kind of visit); edited in the settings file only.
  call_booking_type_words?: { morning: string[]; tea: string[]; bed: string[]; other: string[] };
  // Pence per minute a late arrival costs (0 up to the move cost); keep it below the move cost so a late arrival beats a new time.
  late_cost_pence_per_min?: number;
  // Use the learned travel, slow-period and overrun figures (settings.learned_times) when there are any.
  use_learned_times?: boolean;
  // A moved visit starts on a multiple of this many minutes (1, 5, 10, 15 or 30); booked times stay as booked.
  time_step_minutes: number;
  // "preferred" (default): a carer may be planned on any day except leave and outside contract dates, at
  // `off_pattern_day_pence` for each day outside their saved working days; "fixed": saved days only.
  working_days_mode?: "preferred" | "fixed";
  off_pattern_day_pence?: number;
  // Planning area -> the teams planned in it, for example {"Leeds": ["Leeds"], "Weymouth": ["Weymouth"], "Dorchester": ["Dorchester"]}.
  // Set by the service; shown read-only. Older files map team -> area (a string); the web app
  // converts those when it reads the file.
  team_regions?: Record<string, string[]>;
  pay_pence_per_hour: number | null;
  mileage_pence_per_mile: number | null;
  travel_time_paid: boolean | null;
}

export interface CarerNameMatch {
  booking_name: string;
  carer_id: string;
}

// ---------- Client schedules (learned from past bookings, kept in the settings file) ----------

export interface ScheduleVisit {
  id: string;
  days: DayKey[];
  start: string; // "HH:MM"
  duration_min: number;
  booking_type: string;
  carers_needed: number;
  repeat: "weekly" | "fortnightly";
  fortnight_anchor: string | null; // a Monday (YYYY-MM-DD) of a week the visit happens, for "fortnightly"
  // A proposed alternative time (e.g. a clash fix). `start` stays the usual time; drafts use `start`.
  suggested_start?: string | null; // "HH:MM"
  suggested_reason?: string | null;
}

export interface ObservedStartTime {
  day: DayKey;
  booking_type: string;
  start: string; // Exact "HH:MM" observed in bookings, not a selected draft time.
  weeks: string[]; // ISO Mondays
}

export interface ClientSchedule {
  client_ref: string;
  confirmed: boolean;
  learned_from: string[]; // week starts (Mondays)
  updated_at: string | null;
  visits: ScheduleVisit[];
  observed_start_times?: ObservedStartTime[];
}

export interface SettingsFile {
  version: 2; // 2 added client_schedules; version 1 files are still read
  saved_at: string | null;
  agency: AgencySettings;
  carers: SettingsCarer[];
  clients: SettingsClient[];
  carer_name_matches: CarerNameMatch[];
  client_schedules: Record<string, ClientSchedule>; // by client id
  learned_times?: LearnedTimes; // figures learned from visit times reports; absent until the coordinator applies them
}

// Learned from CareLineLive visit times reports. Keyed by client ID: no names, no carer IDs.
// Booked visit lengths are never shortened (overruns are never negative).
export interface LearnedTimes {
  source_weeks: string[]; // Mondays covered
  updated_at: string;
  pair_travel: { from: string; to: string; minutes: number; n: number }[]; // door to door, between two clients
  peak_extra: { team: string | null; from: string; to: string; minutes: number; n: number }[]; // extra minutes in slow periods
  overruns: { client_id: string; booking_type: string; minutes: number; n: number }[]; // buffer after visits that run over
  punctuality: {
    n: number;
    median: number;
    p90: number;
    within_5: number; // shares 0-1
    within_10: number;
    within_15: number;
    by_window: { from: string; to: string; n: number; median: number; within_15: number }[];
    back_to_back?: { n: number; median: number; p90: number; within_5: number; within_10: number; within_15: number; basis: "back_to_back" | "all" };
    suggested_allowance?: number; // 5, 10 or 15: a suggestion only
  };
  peak_extra_basis?: "travel_estimate" | "lateness_back_to_back";
}

// Counts only, from POST /schedules/learn when visit times reports were uploaded.
export interface VisitTimesInfo {
  rows: number;
  matched: number;
  unmatched: number;
  weeks: number;
  missed: number;
  cancelled?: number;
  pairs_learned: number;
  overruns_learned: number;
}

export interface OneOffVisit {
  client_id: string;
  client_ref: string;
  display_name?: string;
  date: string; // YYYY-MM-DD
  start: string;
  duration_min: number;
  booking_type: string;
}

export interface ScheduleFlag {
  client_id: string;
  client_ref: string;
  display_name?: string;
  kind: "changed" | "changed_in_period" | "suspended" | "no_bookings_in_period" | "shared_carer_overlap";
  related_client_id?: string;
  // shared_carer_overlap only: this client's visit and the other client's, for suggesting a fix.
  day?: DayKey;
  booking_type?: string;
  start?: string; // "HH:MM", this client's visit
  duration_min?: number;
  related_start?: string;
  related_duration_min?: number;
  related_booking_type?: string;
  shared_dates?: number;
  overlap_min?: number;
  // Between the two clients, when both have a location in CareLineLive (numbers only).
  distance_km?: number; // straight line, 1 decimal
  travel_min_car?: number;
  travel_min_foot?: number;
  // changed_in_period only (day and booking_type above also apply): what changed, as data.
  change?: "moved" | "one_week" | "variation";
  from_start?: string | null; // usual "HH:MM"; null for a variation
  to_start?: string; // the new or variant "HH:MM"
  week?: string | null; // ISO Monday of the first week at the new time; null for a variation
  detail: string; // a ready-made sentence (dates already dd/mm/yyyy): shown as it is
}

// Two different clients who shared a carer on >= 2 distinct dates on this weekday (ids and numbers only).
export interface CarerLink {
  client_id: string;
  related_client_id: string;
  day: DayKey;
  shared_dates: number;
  distance_km?: number;
  travel_min_car?: number;
  travel_min_foot?: number;
}

// How many distinct weeks a carer (by settings id) worked each weekday in the bookings supplied.
export interface CarerWeekdays {
  carer_id: string;
  weeks_supplied: number;
  weeks_worked: number;
  weekday_weeks: Partial<Record<DayKey, number>>;
  avg_hours_per_week_worked: number;
  max_days_in_a_week?: number; // most distinct days worked in any one supplied week; absent from an older service
}

// Per client seen in the bookings: ISO Mondays and a count only.
export interface ClientActivity {
  client_id: string;
  first_week: string;
  last_week: string;
  weeks_booked: number;
}

// For an every-other-week visit: weeks it was seen vs weeks of that parity since it started.
export interface VisitEvidence {
  weeks_seen: number;
  weeks_expected: number;
}

// Which rule qualified a learned visit: "recent" = only the last-4-weeks rule (new in the last 4 weeks);
// "varying_time" = same visit booked at varying times, combined into one weekly visit.
export interface VisitRule {
  rule: "recent" | "long-run" | "varying_time";
  recent_weeks_seen: number | null;
}

// A visit regular over the long run but absent from all of the last 4 weeks: not planned, for the coordinator to check.
export interface PossiblyEndedItem {
  day: DayKey;
  booking_type: string;
  start: string;
  repeat: "weekly" | "fortnightly";
  last_seen_week: string; // ISO Monday
  weeks_seen: number;
}

export interface LearnResult {
  weeks: string[]; // Mondays covered
  carer_weekdays?: CarerWeekdays[]; // absent from an older service
  carer_weekdays_unmatched?: number; // booking carer names not matched to a carer in Settings
  continuity_shares?: Record<string, Record<string, number>>; // client id -> carer id -> share (0-1) of visits, from the history
  // display_name is for the screen only: it is not part of the stored schedule (strip it when saving).
  schedules: Record<string, ClientSchedule & { display_name?: string }>;
  one_offs: OneOffVisit[];
  client_activity?: ClientActivity[]; // absent from an older service
  visit_evidence?: Record<string, Record<string, VisitEvidence>>; // client id -> visit id; absent from an older service
  visit_rules?: Record<string, Record<string, VisitRule>>; // client id -> visit id; absent from an older service
  possibly_ended?: Record<string, { client_ref: string; display_name: string; items: PossiblyEndedItem[] }>; // client id
  notes?: string[]; // e.g. fewer than 4 weeks supplied, so the recent-weeks rule was not used
  flags: ScheduleFlag[];
  carer_links?: CarerLink[]; // absent from an older service
  counts?: Record<string, number>;
  learned_times?: LearnedTimes; // only when visit times reports were uploaded; a preview until applied
  visit_times_info?: VisitTimesInfo;
}

// ---------- Report (engine report shape, simplified) ----------

export interface ReportMetrics {
  visits: number;
  filled: number;
  unfilled: number;
  fill_rate: number;
  care_hours: number;
  travel_hours: number;
  miles: number;
  continuity_rate: number;
  hours_min: number;
  hours_median: number;
  hours_max: number;
  hours_stdev: number;
  visits_moved: number;
}

export interface ReportCarer {
  id: string;
  name: string;
  area: string;
  gender: string;
  skills: string[];
  contracted_minutes: number;
  max_minutes: number;
  scheduled_minutes: number;
  travel_minutes: number;
  miles: number;
  travel_mode?: string; // "car" or other; the roster shows a car or a walking icon
  availability: { day: number; start: number; end: number }[];
  issues: string[];
  // Supplied expiry dates only; true does not certify the underlying records.
  expiry_checks?: { dbs: boolean; training: boolean };
}

export interface ReportClient {
  id: string;
  ref: string;
  display_name?: string; // for example "Smith, J"; falls back to ref
  area: string;
  recent_carers: string[];
}

export interface ReportVisit {
  id: string;
  booking_id: string | null; // null in a draft: CareLineLive has not generated the booking yet
  client_id: string;
  day: number; // 0 = Monday
  preferred_start: number; // minutes after midnight
  window: number;
  duration: number;
  carers_needed: number;
  kind: string;
  booking_type: string;
  assigned: string[]; // carer ids
  start: number | null;
  current_assigned: string[];
  moved: boolean; // carer(s) or time differ from the current rota
  locked: boolean;
  lock_reason: string | null;
  unfilled_cause?: "rules" | "hours" | "weekly_max" | "days" | "busy" | "travel" | "travel_or_booked" | null;
  change_class?: "carer" | "time_with_change" | "time_note" | "time_within_tolerance" | "late_arrival" | "unchanged" | null;
  late_minutes?: number; // planned to start this many minutes after the booked start (back-to-back travel)
  unfilled_reason: string | null;
  unfilled_detail: string[];
}

export interface RouteStop {
  visit_id: string;
  client_id: string;
  start: number;
  end: number;
  travel_before: number;
  miles_before: number;
  shared_with: string[];
}

export interface Report {
  week_start: string;
  days: DayKey[];
  metrics: ReportMetrics;
  carers: ReportCarer[];
  clients: ReportClient[];
  visits: ReportVisit[];
  routes: Record<string, Partial<Record<DayKey, RouteStop[]>>>;
  handoff_issues?: { visit_ids: string[]; carer_id: string | null; day: number; reason: string }[];
  // The current rota in the same shape as `routes`, with travel_before per stop. Optional:
  // the roster rebuilds it from visits (without travel) when it is missing.
  current_routes?: Record<string, Partial<Record<DayKey, RouteStop[]>>>;
}

export interface Comparison {
  engine: ReportMetrics;
  current: ReportMetrics;
}

export interface Change {
  booking_id: string;
  client_ref: string;
  date: string;
  booked_start: string;
  new_start: string | null;
  from_carers: string[];
  to_carers: string[];
  kind: "carer" | "time_with_change";
  new_time_needed?: boolean;
  forced_by_rules?: boolean;
  reason: string;
}

export interface TimeNote {
  booking_id: string;
  client_ref: string;
  date: string;
  carer: string;
  booked_start: string;
  new_start: string;
  kind: "time_note" | "time_within_tolerance" | "late_arrival";
  late_minutes?: number;
  within_tolerance?: boolean;
  reason: string;
}

export interface FillCheck {
  unfilled: number;
  because_rules: number;
  because_hours: number;
  because_weekly_max: number;
  because_days?: number;
  because_busy?: number; // every carer who could do it is busy with other visits then
  because_travel?: number; // carers are free then but cannot reach it in time (travel)
  because_travel_or_booked: number; // fallback: neither of the two above could be shown
  unfilled_but_filled_in_current_rota: number;
  current_rota_fully_staffed: number;
  current_rota_feasible: number;
}

export interface ChangeSummary {
  total: number;
  forced_by_rules: number;
  fills_unallocated: number;
  for_travel_continuity_hours: number;
  new_time_needed: number;
  time_notes: number;
  time_within_tolerance: number;
  late_arrivals?: number;
}

export interface LateArrivalSummary {
  allowed_minutes: number;
  total: number;
  max_minutes: number;
  carer_days: number;
  max_per_carer_day: number;
  max_minutes_per_carer_day: number;
  by_carer_day: { carer: string; date: string; late_arrivals: number; total_minutes: number; max_minutes: number }[];
}

export interface RunWarning {
  code: string;
  message: string;
}

// One line of the "Changes since the draft" check.
export interface DraftCheckItem {
  client: string; // display name, or the reference when no name is known
  client_ref: string; // blank for "removed" rows
  date: string;
  start: string;
  end: string;
  booking_type: string;
  summary: string;
  draft_start?: string; // only on "retimed" rows
}

export interface DraftCheck {
  matched: number;
  added: DraftCheckItem[];
  removed: DraftCheckItem[];
  retimed: DraftCheckItem[];
  tolerance_minutes: number;
  summary: string;
}

// Suggested schedule changes from one real week's bookings (POST /schedules/suggestions). Ids, times and counts only.
export interface SuggestedVisit {
  key: string;
  id?: string; // only on a new client's schedule
  days: DayKey[];
  start: string; // "HH:MM", as booked
  duration_min: number;
  booking_type: string;
  carers_needed: number;
  bookings: number;
  dates: string[];
  crosses_midnight: boolean;
}

export interface SuggestedCarers {
  key: string;
  visit_id: string;
  days: DayKey[]; // the weekdays of the real week that need more carers
  carers_needed: number; // what the schedule says now
  expected_carers: number; // what the bookings need
  bookings: number;
  dates: string[];
  all_days: boolean; // covers every day of that visit
}

export interface ClientSuggestions {
  client_id: string;
  client_ref: string;
  has_schedule: boolean;
  schedule_confirmed: boolean;
  add_visits: SuggestedVisit[];
  set_carers: SuggestedCarers[];
  create_schedule: { bookings: number; visits: SuggestedVisit[] } | null;
}

export interface ScheduleSuggestions {
  week_start: string;
  move_window_minutes: number;
  counts: {
    bookings: number; matched: number; not_in_schedule: number; clients: number; clients_with_suggestions: number;
    add_visits: number; set_carers: number; no_schedule_clients: number; overnight_visits: number;
  };
  by_booking_type: Record<string, number>;
  clients: ClientSuggestions[];
  notes: string[];
}

export interface RunNotice {
  code: string;
  message: string;
}

export interface PreflightResult {
  week_start: string;
  disclaimer: string;
  summary: {
    visits: number; assigned_carers: number; issues: number; affected_carers: number;
    working_days_mode?: "preferred" | "fixed";
    carer_days_off_pattern?: number; // booked carer-days outside saved working days (preferred mode)
    over_48_hours?: number; // booked carers over 48 h (a warning, not a block)
    over_48_hours_carers?: string[]; // carer ids
  };
  carers: {
    name: string;
    carer_id: string | null;
    booked_hours: number;
    booked_days: DayKey[];
    booked_by_day?: { date: string; day: DayKey; hours: number }[];
    saved_days_off: DayKey[];
    weekly_max_hours: number | null;
    max_days_week: number | null;
    off_pattern_days?: DayKey[];
    over_48_hours?: boolean;
    issues: { code: string; day?: DayKey; date?: string; start?: string; duration_min?: number; branch?: string }[];
  }[];
  branches: {
    branch: string;
    day: DayKey;
    date: string;
    booked_carers: string[];
    eligible_carers: string[];
    booked_hours: number;
    eligible_hours: number;
  }[];
}

export interface CoverageCheck {
  originally_covered: number;
  as_booked: number;
  with_repair: number;
  needs_review: number;
  protected_covered: number;
  recovered_gaps: number;
  common_travel: {
    label?: string; // "Travel on the same bookings (estimated route over shared visits)"
    visits: number;
    current_hours: number;
    improve_hours: number;
    current_miles: number;
    improve_miles: number;
  };
  /** Improve only: what gap recovery did each day. Days where it was not attempted are omitted. */
  recovery_by_day?: { region: string; day: number; date: string; status: string }[];
  bookings: {
    booking_id: string;
    date: string;
    branch: string;
    booked_start: string;
    validated_start: string | null;
    status: "as_booked" | "with_repair" | "needs_review";
    reason: string;
    covered_in_improve: boolean;
  }[];
}

export interface RunRecord {
  settings_fingerprint: string;
  travel_modes: Record<string, "road_with_estimates" | "estimate">;
  unfilled_reasons: Record<string, number>;
  search_seconds_per_day: number;
}

export interface RunResult {
  mode: "new" | "improve";
  draft: boolean; // planned from client schedules, so there are no booking IDs yet
  draft_check?: DraftCheck | null;
  notices?: RunNotice[];
  change_cost_pence: number | null;
  teams: Record<string, Report>;
  comparison: Comparison;
  changes: Change[];
  time_notes: TimeNote[];
  late_arrivals?: LateArrivalSummary;
  arrival_tolerance_minutes?: number;
  change_summary?: ChangeSummary | null;
  fill_check?: FillCheck | null;
  coverage_check?: CoverageCheck;
  // Preferred working days: carer-days planned outside the saved days, and carers over 48 care hours (ids only)
  working_days?: {
    mode: "preferred" | "fixed";
    off_pattern_carer_days: number;
    off_pattern_carers: { carer_id: string; days: number[] }[]; // days: 0 = Monday
    carers_over_48_hours: { carer_id: string; hours: number }[];
  };
  run_record?: RunRecord;
  warnings: RunWarning[];
}

export type RunStatus = "queued" | "running" | "done" | "failed";

export interface RunState {
  status: RunStatus;
  progress: number;
  message: string;
  result?: RunResult;
}

export interface SyncResult {
  counts: { carers: number; clients: number; addresses: number; leave: number };
  carers: { id: string; name: string; teams: string[]; active?: boolean }[];
  clients: { id: string; ref: string; team: string }[];
  missing: {
    addresses: string[]; // client refs
    carers_not_in_settings: string[]; // carer ids
    clients_not_in_settings: string[]; // client refs
    unmatched_booking_carers: string[]; // names as in the bookings CSV
  };
}

// POST /quality/visit-times: plan against actual from a CareLineLive visit times report.
// Counts, percentages and minutes only. No client or carer names.
export interface QualityPunctuality {
  n: number;
  median: number | null;
  p90: number | null;
  buckets: { key: string; label: string; n: number; pct: number | null }[];
  up_to_5: number; // no more than N minutes late (early counts)
  up_to_10: number;
  up_to_15: number;
  late_over_15: number;
  early_over_5: number;
  late_over_15_pct?: number | null;
}
export interface QualityGroup {
  key: string;
  visits: number;
  with_arrival: number;
  median: number | null;
  p90: number | null;
  up_to_15_pct: number | null;
  late_over_15: number;
  missed: number;
  shortened: number;
}
export interface QualityVisit {
  i: number; // row position in the report
  date: string;
  start: string;
  team: string;
  type: string;
  punctuality: number | null;
  duration_diff: number | null;
  status: string | null;
  back_to_back: boolean;
  no_checkin: "second_carer" | "single" | null;
}
export interface QualityResult {
  files: number;
  period: { from: string; to: string };
  counts: { rows: number; past: number; future: number; with_arrival: number; missed: number; no_checkin: number; no_checkin_second_carer: number; no_checkin_single: number };
  punctuality: QualityPunctuality;
  back_to_back: { back_to_back: QualityPunctuality; other: QualityPunctuality; gap_minutes: number };
  duration: { n: number; forgotten_checkouts: number; median_diff: number | null; buckets: { key: string; label: string; n: number; pct: number | null }[]; excluded_over_minutes: number };
  by_team: QualityGroup[];
  by_day: QualityGroup[];
  by_window: QualityGroup[];
  by_type: QualityGroup[];
  visits: QualityVisit[];
  plan?: { visits_with_arrival: number; no_plan_found: number; same_carer: number; different_carer: number; plan_visits: number };
}
