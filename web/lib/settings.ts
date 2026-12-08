import type { AgencySettings, ClientSchedule, RunWarning, SettingsCarer, SettingsFile, SyncResult } from "./types";
import { DAYS } from "./types";
import { normaliseRegions } from "./areas";
import { mergeObservedStartTimes } from "./schedules";

// Used for a carer whose own limits are not set (agency defaults, 2026-11-19). 60 h is above the
// Working Time Regulations' 48 h average unless the carer has opted out: to confirm. Same values as the service.
export const DEFAULT_WEEKLY_MAX_HOURS = 60;
export const DEFAULT_MAX_DAYS_WEEK = 5;
export const MAX_SUGGESTED_DAYS_WEEK = 6; // the most a suggestion from booking history proposes

// Time-move cost choices (docs/DECISIONS.md, 2026-11-23). Pence per minute a visit is moved off its
// booked start. "Keep the time" is high so a visit moves only when nothing else fills it;
// "Balance" lets a move pay for itself in saved travel. Measured on the 23-29 Nov week.
export const MOVE_COST_BALANCE = 15;
export const MOVE_COST_KEEP_TIME = 60;
export type MoveCostChoice = "keep_time" | "balance" | "custom";
export function moveCostChoice(pencePerMin: number): MoveCostChoice {
  return pencePerMin === MOVE_COST_KEEP_TIME ? "keep_time" : pencePerMin === MOVE_COST_BALANCE ? "balance" : "custom";
}

export const DEFAULT_AGENCY: AgencySettings = {
  move_window_minutes: 30,
  move_cost_pence_per_min: 60, // "Keep the time" (MOVE_COST_KEEP_TIME); measured 2026-11-23
  continuity_weight_pence: 1000,
  hours_balance: "equal_share_within_team",
  search_seconds_per_day: 10,
  change_cost_pence: 1000,
  arrival_tolerance_minutes: 15,
  late_arrival_minutes: 15, // the coordinator's way (DECISIONS 2026-11-26); 0, 5, 10 or 15; never time-critical visits
  late_cost_pence_per_min: 45, // pence a late minute costs (measured 2026-11-26; 0 up to the move cost); same as the service DEFAULT_AGENCY
  never_late_calls: true, // morning, tea and bed visits are never late (the coordinator's rule); same as the service DEFAULT_AGENCY
  never_late_early_minutes: 15, // how much earlier such a visit may start
  call_time_bands: { morning: ["06:00", "11:30"], tea: ["15:00", "18:45"], bed: ["19:00", "22:00"] },
  call_booking_type_words: {
    morning: ["morning", "breakfast"],
    tea: ["tea", "teatime"],
    bed: ["bed", "bedtime"],
    other: ["lunch", "respite", "domestic", "night", "sleep", "social", "shopping", "sit", "escort"],
  },
  use_learned_times: true,
  working_days_mode: "preferred", // saved days are a preference; "fixed" plans on saved days only
  off_pattern_day_pence: 1500, // cost of a carer working a day outside their saved days (DEFAULT_OFF_PATTERN_DAY_PENCE)
  time_step_minutes: 15, // the coordinator's quarter-hour; a day with unfilled visits is retried with exact minutes for those visits
  pay_pence_per_hour: null,
  mileage_pence_per_mile: null,
  travel_time_paid: null,
};

export function emptySettings(): SettingsFile {
  return {
    version: 2,
    saved_at: null,
    agency: { ...DEFAULT_AGENCY },
    carers: [],
    clients: [],
    carer_name_matches: [],
    client_schedules: {},
  };
}

export function blankCarer(id: string, name: string, teams: string[]): SettingsCarer {
  return {
    id,
    name,
    teams,
    working_hours: {},
    available_any_time: true,
    weekly_max_hours: null,
    max_days_week: null,
    skills: [],
    dbs_expiry: null,
    training_expiry: null,
    contract_start_date: null,
    contract_finish_date: null,
    active: true,
  };
}

export function hasAnyHours(c: SettingsCarer): boolean {
  return DAYS.some((d) => (c.working_hours[d]?.length ?? 0) > 0);
}

// Available any time: the flag is on, or there are no hour blocks at all.
// Explicit hour blocks always win; with none, the carer is any time unless the flag is false.
export function isAnyTime(c: SettingsCarer): boolean {
  return !hasAnyHours(c) && c.available_any_time !== false;
}

// Warnings for rules that cannot be checked because an input is missing.
// `today` is passed in so the same function runs in the browser and in the mock.
export function settingsWarnings(s: SettingsFile, today: string): RunWarning[] {
  const out: RunWarning[] = [];
  const active = s.carers.filter((c) => c.active);
  const noHours = active.filter((c) => !hasAnyHours(c) && c.available_any_time === false);
  if (noHours.length) {
    out.push({
      code: "no_working_hours",
      message: `${noHours.length} active carer(s) are marked not available any time but have no working hours, so they will not be planned: ${noHours.map((c) => c.id).join(", ")}.`,
    });
  }
  const noDbs = active.filter((c) => !c.dbs_expiry);
  if (noDbs.length) {
    out.push({
      code: "no_dbs_date",
      message: `DBS expiry is missing for ${noDbs.length} carer(s), so the DBS rule is not checked for them: ${noDbs.map((c) => c.id).join(", ")}.`,
    });
  }
  const noTraining = active.filter((c) => !c.training_expiry);
  if (noTraining.length) {
    out.push({
      code: "no_training_date",
      message: `Training expiry is missing for ${noTraining.length} carer(s), so the training rule is not checked for them: ${noTraining.map((c) => c.id).join(", ")}.`,
    });
  }
  const expired = active.filter((c) => (c.dbs_expiry && c.dbs_expiry < today) || (c.training_expiry && c.training_expiry < today));
  if (expired.length) {
    out.push({
      code: "expired",
      message: `DBS or training has expired for ${expired.length} carer(s); they will not be planned: ${expired.map((c) => c.id).join(", ")}.`,
    });
  }
  const noMax = active.filter((c) => c.weekly_max_hours == null);
  if (noMax.length) {
    out.push({
      code: "no_weekly_max",
      message: `Weekly maximum hours is not set for ${noMax.length} carer(s), so the default of ${DEFAULT_WEEKLY_MAX_HOURS} h is used for them: ${noMax.map((c) => c.id).join(", ")}.`,
    });
  }
  const a = s.agency;
  if (a.pay_pence_per_hour == null || a.mileage_pence_per_mile == null || a.travel_time_paid == null) {
    out.push({
      code: "agency_defaults",
      message: "Pay rate, mileage rate or travel-time-paid are not set; standard values are used to cost travel.",
    });
  }
  return out;
}

function readSchedules(raw: unknown): SettingsFile["client_schedules"] {
  const out: SettingsFile["client_schedules"] = {};
  if (!raw || typeof raw !== "object") return out;
  for (const [id, v] of Object.entries(raw as Record<string, Partial<ClientSchedule>>)) {
    if (!v || typeof v !== "object") continue;
    out[id] = {
      client_ref: v.client_ref ?? "",
      confirmed: Boolean(v.confirmed),
      learned_from: v.learned_from ?? [],
      updated_at: v.updated_at ?? null,
      observed_start_times: mergeObservedStartTimes(v.observed_start_times),
      visits: (v.visits ?? []).map((x) => ({
        id: x.id,
        days: x.days ?? [],
        start: x.start,
        duration_min: x.duration_min,
        booking_type: x.booking_type,
        carers_needed: x.carers_needed ?? 1,
        repeat: x.repeat === "fortnightly" ? "fortnightly" : "weekly",
        fortnight_anchor: x.fortnight_anchor ?? null,
      })),
    };
  }
  return out;
}

export function validateSettings(raw: unknown): { settings?: SettingsFile; error?: string } {
  if (!raw || typeof raw !== "object") return { error: "Not a settings file." };
  const o = raw as Partial<Omit<SettingsFile, "version">> & { version?: number };
  if (o.version !== 1 && o.version !== 2) return { error: "Unsupported settings file version (expected version 1 or 2)." };
  if (!Array.isArray(o.carers) || !Array.isArray(o.clients)) return { error: "The file is missing the carers or clients list." };
  return {
    settings: {
      version: 2,
      saved_at: o.saved_at ?? null,
      agency: { ...DEFAULT_AGENCY, ...(o.agency ?? {}), ...(o.agency?.team_regions ? { team_regions: normaliseRegions(o.agency.team_regions) } : {}) },
      carers: o.carers.map((c) => {
        const merged = { ...blankCarer(c.id, c.name, c.teams ?? []), ...c };
        return { ...merged, available_any_time: c.available_any_time ?? true };
      }),
      clients: o.clients.map((c) => ({
        ...c,
        gender_preference: c.gender_preference ?? null,
        do_not_send: c.do_not_send ?? [],
        safeguarding_bar: c.safeguarding_bar ?? [],
        required_skills: c.required_skills ?? [],
        time_critical_booking_types: c.time_critical_booking_types ?? [],
      })),
      carer_name_matches: o.carer_name_matches ?? [],
      client_schedules: readSchedules(o.client_schedules),
      ...(o.learned_times && typeof o.learned_times === "object" ? { learned_times: o.learned_times } : {}),
    },
  };
}

// Adds carers and clients that the sync found and the settings file does not have yet.
export function mergeSync(s: SettingsFile, sync: SyncResult): SettingsFile {
  const carerIds = new Set(s.carers.map((c) => c.id));
  const clientIds = new Set(s.clients.map((c) => c.id));
  return {
    ...s,
    carers: [...s.carers, ...sync.carers.filter((c) => !carerIds.has(c.id)).map((c) => ({ ...blankCarer(c.id, c.name, c.teams), active: c.active !== false }))],
    clients: [
      ...s.clients,
      ...sync.clients
        .filter((c) => !clientIds.has(c.id))
        .map((c) => ({
          id: c.id,
          ref: c.ref,
          team: c.team,
          gender_preference: null,
          do_not_send: [],
          safeguarding_bar: [],
          required_skills: [],
          time_critical_booking_types: [],
        })),
    ],
  };
}

export function settingsToJson(s: SettingsFile): string {
  return JSON.stringify({ ...s, saved_at: new Date().toISOString() }, null, 2);
}
