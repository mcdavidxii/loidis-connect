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
  // Planning area -> the teams planned in it, for example {"Weymouth": ["Weymouth", "Dorchester"]}.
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
  flags: ScheduleFlag[];
  carer_links?: CarerLink[]; // absent from an older service
  counts?: Record<string, number>;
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
  unfilled_cause?: "rules" | "hours" | "weekly_max" | "days" | "travel_or_booked" | null;
  change_class?: "carer" | "time_with_change" | "time_note" | "time_within_tolerance" | "unchanged" | null;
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
  kind: "time_note" | "time_within_tolerance";
  within_tolerance?: boolean;
  reason: string;
}

export interface FillCheck {
  unfilled: number;
  because_rules: number;
  because_hours: number;
  because_weekly_max: number;
  because_days?: number;
  because_travel_or_booked: number;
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

export interface RunNotice {
  code: string;
  message: string;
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
  arrival_tolerance_minutes?: number;
  change_summary?: ChangeSummary | null;
  fill_check?: FillCheck | null;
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
