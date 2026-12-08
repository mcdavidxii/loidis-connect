// Helpers for client schedules (the weekly pattern kept in the settings file).

import { addDays } from "./time";
import { DAYS, type CarerLink, type ClientSchedule, type DayKey, type LearnedTimes, type ObservedStartTime, type ScheduleFlag, type ScheduleVisit, type SettingsClient } from "./types";

// Relearning adds evidence without changing a person's confirmed choice of times.
export function mergeObservedStartTimes(...sources: (ObservedStartTime[] | undefined)[]): ObservedStartTime[] {
  const merged = new Map<string, ObservedStartTime>();
  for (const source of sources) {
    if (!Array.isArray(source)) continue;
    for (const row of source) {
      if (!row || !DAYS.includes(row.day) || typeof row.booking_type !== "string" || !/^([01]\d|2[0-3]):[0-5]\d$/.test(row.start)) continue;
      const key = JSON.stringify([row.day, row.booking_type, row.start]);
      const weeks = Array.isArray(row.weeks)
        ? row.weeks.filter((week) => typeof week === "string" && isMonday(week)
          && new Date(week + "T00:00:00Z").toISOString().slice(0, 10) === week)
        : [];
      if (!weeks.length) continue;
      const previousWeeks = merged.get(key)?.weeks ?? [];
      merged.set(key, {
        day: row.day,
        booking_type: row.booking_type,
        start: row.start,
        weeks: [...new Set([...previousWeeks, ...weeks])].sort(),
      });
    }
  }
  return [...merged.values()].sort((a, b) =>
    DAYS.indexOf(a.day) - DAYS.indexOf(b.day)
    || a.booking_type.localeCompare(b.booking_type)
    || a.weeks[0].localeCompare(b.weeks[0])
    || a.start.localeCompare(b.start),
  );
}

export function shiftedStartTimes(rows: ObservedStartTime[] | undefined): ObservedStartTime[] {
  const normalised = mergeObservedStartTimes(rows);
  const counts = new Map<string, number>();
  const key = (row: ObservedStartTime) => JSON.stringify([row.day, row.booking_type]);
  normalised.forEach((row) => counts.set(key(row), (counts.get(key(row)) ?? 0) + 1));
  return normalised.filter((row) => (counts.get(key(row)) ?? 0) > 1);
}

export const DAY_SHORT: Record<DayKey, string> = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" };

export function mondayOf(iso: string): string {
  const d = new Date(iso + "T00:00:00Z");
  return addDays(iso, -((d.getUTCDay() + 6) % 7));
}

export function todayIso(): string {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

// The next `n` Mondays after today (a future week to plan).
export function nextMondays(n: number): string[] {
  const first = addDays(mondayOf(todayIso()), 7);
  return Array.from({ length: n }, (_, i) => addDays(first, 7 * i));
}

export function isMonday(iso: string): boolean {
  return /^\d{4}-\d{2}-\d{2}$/.test(iso) && new Date(iso + "T00:00:00Z").getUTCDay() === 1;
}

const weekIndex = (iso: string) => Math.round(Date.parse(iso + "T00:00:00Z") / (7 * 86400000));

// Does this visit happen in the week starting `weekStart`?
export function happensInWeek(v: ScheduleVisit, weekStart: string): boolean {
  if (v.repeat !== "fortnightly" || !v.fortnight_anchor) return true;
  return (((weekIndex(weekStart) - weekIndex(v.fortnight_anchor)) % 2) + 2) % 2 === 0;
}

// The next `n` dates (from `from`, today by default) on which an every-other-week visit happens. With `day`
// only that weekday, otherwise every day of the visit. Empty for a weekly visit or one with no anchor.
export function nextFortnightDates(v: ScheduleVisit, n: number, day?: DayKey, from: string = todayIso()): string[] {
  if (v.repeat !== "fortnightly" || !v.fortnight_anchor) return [];
  const days = (day ? [day] : v.days).map((d) => DAYS.indexOf(d)).filter((i) => i >= 0).sort((x, y) => x - y);
  const out: string[] = [];
  for (let week = mondayOf(from), i = 0; out.length < n && i < 12; week = addDays(week, 7), i++) {
    if (!happensInWeek(v, week)) continue;
    for (const d of days) {
      const date = addDays(week, d);
      if (date >= from) out.push(date);
    }
  }
  return out.slice(0, n);
}

// The same visit one week later (or earlier): switches which of the two weeks it falls in.
export function switchedWeek(v: ScheduleVisit): ScheduleVisit {
  return v.repeat === "fortnightly" && v.fortnight_anchor ? { ...v, fortnight_anchor: addDays(v.fortnight_anchor, 7) } : v;
}

export function newVisitId(): string {
  return `sv-${Math.random().toString(36).slice(2, 9)}`;
}

export function blankVisit(): ScheduleVisit {
  return { id: newVisitId(), days: [], start: "08:00", duration_min: 30, booking_type: "Morning Visit", carers_needed: 1, repeat: "weekly", fortnight_anchor: null };
}

export function emptySchedule(ref: string): ClientSchedule {
  return { client_ref: ref, confirmed: false, learned_from: [], updated_at: null, visits: [] };
}

export function visitsOnDay(s: ClientSchedule | undefined, day: DayKey): ScheduleVisit[] {
  return (s?.visits ?? []).filter((v) => v.days.includes(day)).sort((a, b) => a.start.localeCompare(b.start));
}

export function endTime(start: string, mins: number): string {
  const t = Number(start.slice(0, 2)) * 60 + Number(start.slice(3, 5)) + mins;
  const m = ((t % 1440) + 1440) % 1440;
  return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
}

export const lengthText = (m: number) => (m >= 60 ? `${Math.floor(m / 60)}h${m % 60 ? ` ${m % 60}m` : ""}` : `${m} min`);

export function totalVisitsPerWeek(s: ClientSchedule | undefined): number {
  return (s?.visits ?? []).reduce((a, v) => a + v.days.length, 0);
}

// Assumed minutes to get between the two clients. The schedules have no addresses, so this is a
// fixed allowance that the coordinator adjusts in the dialog.
export const CLASH_GAP_MIN = 10;

// Learned door-to-door figures below this are treated as bad logs.
export const LEARNED_TRAVEL_FLOOR_MIN = 3;

export interface TravelAllowance {
  minutes: number;
  source: "learned" | "estimated" | "assumed";
  trips?: number; // learned only
  label: string; // "learned from visit times (6 trips)" / "estimated" / "assumed"
}

// Minutes to allow between two visits of a shared carer, for the trip fromClientId (visit first) -> toClientId (next).
// Preference: learned pair_travel (directional, floored at 3) > rough estimate from locations (at least 5) > CLASH_GAP_MIN.
export function travelAllowance(
  fromClientId: string,
  toClientId: string,
  flag: { travel_min_car?: number | null } | undefined,
  learned?: Pick<LearnedTimes, "pair_travel">,
): TravelAllowance {
  const hit = learned?.pair_travel?.find((p) => p.from === fromClientId && p.to === toClientId && Number.isFinite(p.minutes));
  if (hit) {
    const minutes = Math.max(LEARNED_TRAVEL_FLOOR_MIN, Math.round(hit.minutes));
    return { minutes, source: "learned", trips: hit.n, label: `learned from visit times (${hit.n} trip${hit.n === 1 ? "" : "s"})` };
  }
  if (flag?.travel_min_car != null) return { minutes: Math.max(5, flag.travel_min_car), source: "estimated", label: "estimated" };
  return { minutes: CLASH_GAP_MIN, source: "assumed", label: "assumed" };
}

export const toMin = (hhmm: string) => Number(hhmm.slice(0, 2)) * 60 + Number(hhmm.slice(3, 5));
export const fromMin = (m: number) => `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;

export interface ClashOption {
  side: "this" | "other";
  direction: "later" | "earlier";
  start: string;
}

// Starts that clear the clash by moving EITHER visit (this client's or the other client's), later or earlier.
export function clashOptions(flag: ScheduleFlag): ClashOption[] {
  if (!flag.start || !flag.related_start || flag.duration_min == null || flag.related_duration_min == null) return [];
  const own = toMin(flag.start);
  const ownLen = flag.duration_min;
  const rel = toMin(flag.related_start);
  const relLen = flag.related_duration_min;
  const candidates: [ClashOption["side"], ClashOption["direction"], number][] = [
    ["this", "later", rel + relLen + CLASH_GAP_MIN],
    ["this", "earlier", rel - CLASH_GAP_MIN - ownLen],
    ["other", "later", own + ownLen + CLASH_GAP_MIN],
    ["other", "earlier", own - CLASH_GAP_MIN - relLen],
  ];
  return candidates
    .filter(([, , m]) => Number.isFinite(m) && m >= 0 && m <= 1439)
    .map(([side, direction, m]) => ({ side, direction, start: fromMin(m) }));
}

// Live re-check against the current schedules: is the clash still there?
export function clashStillOpen(flag: ScheduleFlag, own: ClientSchedule | undefined, related: ClientSchedule | undefined): boolean {
  if (!flag.day) return true; // an older service sends no day: cannot re-check, so keep the warning
  if (!own || !related) return false;
  const others = visitsOnDay(related, flag.day);
  for (const a of visitsOnDay(own, flag.day)) {
    for (const b of others) {
      if (a.repeat === "fortnightly" && b.repeat === "fortnightly" && a.fortnight_anchor && b.fortnight_anchor) {
        const days = Math.round((Date.parse(a.fortnight_anchor + "T00:00:00Z") - Date.parse(b.fortnight_anchor + "T00:00:00Z")) / 86400000);
        if (days % 14 !== 0) continue;
      }
      const aStart = toMin(a.start);
      const bStart = toMin(b.start);
      if (aStart + a.duration_min > bStart && aStart < bStart + b.duration_min) return true;
    }
  }
  return false;
}

export interface ProposedTime {
  clientId: string;
  visitId: string;
  day: DayKey;
  start: string; // "HH:MM"
  duration_min: number;
}

export interface TimeConflict {
  kind: "own" | "linked";
  clientId: string; // whose visit it is
  visit: ScheduleVisit; // that visit as it would be (with any proposed edit applied)
  overlapMin?: number;
  gapMin?: number; // tight: minutes between the visits
  neededMin?: number;
  neededSource?: string; // where neededMin comes from (see TravelAllowance.label)
  sharedDates?: number; // linked only
}

const sameParity = (a: ScheduleVisit, b: ScheduleVisit) => {
  if (a.repeat !== "fortnightly" || b.repeat !== "fortnightly" || !a.fortnight_anchor || !b.fortnight_anchor) return true;
  const days = Math.round((Date.parse(a.fortnight_anchor + "T00:00:00Z") - Date.parse(b.fortnight_anchor + "T00:00:00Z")) / 86400000);
  return days % 14 === 0;
};

// What would a proposed new time clash with? Advisory only. `others` are further edits saved in the same go.
// "own": the client's other visits that day. "linked": visits that day of clients who shared a carer with this
// one on that weekday (carer_links). Overlap, or less than the travel allowance between them.
export function timeConflicts(params: {
  proposed: ProposedTime;
  schedules: Record<string, ClientSchedule | undefined>;
  links?: CarerLink[];
  others?: ProposedTime[];
  learned?: Pick<LearnedTimes, "pair_travel">;
}): TimeConflict[] {
  const { proposed, schedules, links = [], others = [], learned } = params;
  const edits = [proposed, ...others];
  const onDay = (clientId: string): ScheduleVisit[] =>
    visitsOnDay(schedules[clientId], proposed.day).map((v) => {
      const e = edits.find((x) => x.clientId === clientId && x.visitId === v.id && x.day === proposed.day);
      return e ? { ...v, start: e.start, duration_min: e.duration_min } : v;
    });
  const edited = onDay(proposed.clientId).find((v) => v.id === proposed.visitId);
  if (!edited) return [];
  const s = toMin(proposed.start);
  const e = s + proposed.duration_min;
  const out: TimeConflict[] = [];
  for (const v of onDay(proposed.clientId)) {
    if (v.id === proposed.visitId || !sameParity(edited, v)) continue;
    const vs = toMin(v.start);
    const overlap = Math.min(e, vs + v.duration_min) - Math.max(s, vs);
    if (overlap > 0) out.push({ kind: "own", clientId: proposed.clientId, visit: v, overlapMin: overlap });
  }
  for (const link of links) {
    if (link.day !== proposed.day) continue;
    const other = link.client_id === proposed.clientId ? link.related_client_id
      : link.related_client_id === proposed.clientId ? link.client_id : null;
    if (!other || other === proposed.clientId) continue;
    for (const v of onDay(other)) {
      if (!sameParity(edited, v)) continue;
      const vs = toMin(v.start);
      const ve = vs + v.duration_min;
      const overlap = Math.min(e, ve) - Math.max(s, vs);
      if (overlap > 0) {
        out.push({ kind: "linked", clientId: other, visit: v, overlapMin: overlap, sharedDates: link.shared_dates });
        continue;
      }
      const gap = Math.max(s, vs) - (s < vs ? e : ve);
      // The visit that comes first -> the next one.
      const trip = s < vs ? travelAllowance(proposed.clientId, other, link, learned) : travelAllowance(other, proposed.clientId, link, learned);
      if (gap < trip.minutes) out.push({ kind: "linked", clientId: other, visit: v, gapMin: gap, neededMin: trip.minutes, neededSource: trip.label, sharedDates: link.shared_dates });
    }
  }
  return out;
}

// ---------- Suggested clash fixes (advisory: nothing changes until the coordinator applies them) ----------

export interface ClashFix {
  key: string;
  day: DayKey;
  move: { clientId: string; visitId: string; from: string; to: string; duration_min: number; booking_type: string };
  keep: { clientId: string; booking_type: string; start: string; end: string };
  allowanceMin: number;
  allowanceSource: string; // see TravelAllowance.label
  reason: string;
  warnings: string[];
  selectable: boolean;
}

interface FixVisit { clientId: string; visit: ScheduleVisit; start: number; end: number }

// Merge visits of one client that are identical apart from id and days (per-day splits that ended up the same).
export function mergeSameVisits(schedule: ClientSchedule): ClientSchedule {
  const byKey = new Map<string, ScheduleVisit>();
  const out: ScheduleVisit[] = [];
  for (const v of schedule.visits) {
    const k = [v.start, v.duration_min, v.booking_type, v.carers_needed, v.repeat, v.fortnight_anchor ?? "", v.suggested_start ?? "", v.suggested_reason ?? ""].join("|");
    const first = byKey.get(k);
    if (!first) {
      const copy = { ...v, days: [...v.days] };
      byKey.set(k, copy);
      out.push(copy);
    } else {
      first.days = DAYS.filter((d) => first.days.includes(d) || v.days.includes(d));
    }
  }
  return out.length === schedule.visits.length ? schedule : { ...schedule, visits: out };
}

// One fix per open clash pair per weekday: the visit that starts first keeps its time and the other moves to
// start after it ends plus the travel allowance (or, if that one is time-critical, the first moves earlier).
export function planClashFixes(params: {
  flags: ScheduleFlag[];
  schedules: Record<string, ClientSchedule | undefined>;
  links?: CarerLink[];
  clients: SettingsClient[];
  nameOf?: (id: string) => string;
  timeStep?: number; // minutes; the agency's time step (default 5)
  learned?: Pick<LearnedTimes, "pair_travel">; // real travel between clients, learned from visit times
}): ClashFix[] {
  const { flags, schedules, links = [], clients, learned } = params;
  const step = Math.max(1, params.timeStep ?? 5);
  const nameOf = params.nameOf ?? ((id: string) => clients.find((c) => c.id === id)?.ref ?? "the other client");
  const critical = (clientId: string, type: string) => !!clients.find((c) => c.id === clientId)?.time_critical_booking_types?.includes(type);
  const find = (clientId: string, day: DayKey, start: string | undefined, type: string | undefined): ScheduleVisit | undefined =>
    start ? visitsOnDay(schedules[clientId], day).find((v) => v.start === start && (!type || v.booking_type === type)) : undefined;

  // Pair up the mirrored flags.
  const pairs = new Map<string, { day: DayKey; a: FixVisit; b: FixVisit; flag: ScheduleFlag }>();
  for (const f of flags) {
    if (f.kind !== "shared_carer_overlap" || !f.day || !f.related_client_id) continue;
    const va = find(f.client_id, f.day, f.start, f.booking_type);
    const vb = find(f.related_client_id, f.day, f.related_start, f.related_booking_type);
    if (!va || !vb) continue;
    const key = `${f.day}|${[`${f.client_id}:${va.id}`, `${f.related_client_id}:${vb.id}`].sort().join("|")}`;
    if (pairs.has(key)) continue;
    pairs.set(key, {
      day: f.day,
      flag: f,
      a: { clientId: f.client_id, visit: va, start: toMin(va.start), end: toMin(va.start) + va.duration_min },
      b: { clientId: f.related_client_id, visit: vb, start: toMin(vb.start), end: toMin(vb.start) + vb.duration_min },
    });
  }
  const ordered = [...pairs.entries()].sort(([, x], [, y]) =>
    DAYS.indexOf(x.day) - DAYS.indexOf(y.day) || Math.min(x.a.start, x.b.start) - Math.min(y.a.start, y.b.start));

  const moved: ProposedTime[] = []; // the working copy: moves planned so far
  const fixes: ClashFix[] = [];
  for (const [key, p] of ordered) {
    const eff = (x: FixVisit): FixVisit => {
      const m = moved.find((q) => q.clientId === x.clientId && q.visitId === x.visit.id && q.day === p.day);
      return m ? { ...x, start: toMin(m.start), end: toMin(m.start) + x.visit.duration_min } : x;
    };
    const ea = eff(p.a);
    const eb = eff(p.b);
    if (!(Math.min(ea.end, eb.end) > Math.max(ea.start, eb.start))) continue; // an earlier fix already cleared it
    // First: starts earlier; tie: the longer stays; equal length: the client whose id sorts first.
    const lenA = ea.end - ea.start;
    const lenB = eb.end - eb.start;
    const aFirst = ea.start !== eb.start ? ea.start < eb.start : lenA !== lenB ? lenA > lenB : ea.clientId <= eb.clientId;
    const first = aFirst ? ea : eb;
    const second = aFirst ? eb : ea;
    const trip = travelAllowance(first.clientId, second.clientId, p.flag, learned); // first visit -> next visit
    const allowance = trip.minutes;
    const warnings: string[] = [];
    let selectable = true;
    const firstCrit = critical(first.clientId, first.visit.booking_type);
    const secondCrit = critical(second.clientId, second.visit.booking_type);
    let mover = second;
    let keeper = first;
    // Round to the time step (default 5 minutes) in the safe direction (later up, earlier down), so the gap is never shorter.
    let to = Math.ceil((first.end + allowance) / step) * step;
    let reason = `starts after ${nameOf(first.clientId)}'s ${first.visit.booking_type} ends at ${fromMin(first.end)}, plus ${allowance} min to get there – ${trip.label}`;
    if (secondCrit) {
      mover = first;
      keeper = second;
      to = Math.floor((second.start - allowance - first.visit.duration_min) / step) * step;
      reason = `ends ${allowance} min before ${nameOf(second.clientId)}'s time-critical ${second.visit.booking_type} – ${trip.label}`;
    }
    if (secondCrit && firstCrit) {
      selectable = false;
      warnings.push("Both visits are time-critical – decide manually");
      to = mover.start;
    }
    const dur = mover.visit.duration_min;
    if (selectable && (to < 0 || to + dur > 1439)) {
      selectable = false;
      warnings.push("The new time would fall outside 00:00–23:59");
    }
    if (selectable && moved.some((q) => q.clientId === mover.clientId && q.visitId === mover.visit.id && q.day === p.day)) {
      selectable = false;
      warnings.push("This visit is already moved by another suggested fix – apply that first, then review again");
    }
    if (selectable) {
      const proposed: ProposedTime = { clientId: mover.clientId, visitId: mover.visit.id, day: p.day, start: fromMin(to), duration_min: dur };
      if (Math.abs(to - mover.start) > 60) warnings.push(`Moves the visit by ${Math.abs(to - mover.start)} min`);
      for (const c of timeConflicts({ proposed, schedules, links, others: moved, learned })) {
        if (c.clientId === keeper.clientId && c.visit.id === keeper.visit.id) continue;
        const who = c.kind === "own" ? "their own" : `${nameOf(c.clientId)}'s`;
        const when = `${c.visit.booking_type} ${c.visit.start}–${endTime(c.visit.start, c.visit.duration_min)}`;
        warnings.push(c.overlapMin ? `Would then overlap ${who} ${when}` : `Would then be only ${c.gapMin} min from ${who} ${when} (${c.neededMin} min needed)`);
      }
      moved.push(proposed);
    }
    fixes.push({
      key, day: p.day,
      move: { clientId: mover.clientId, visitId: mover.visit.id, from: fromMin(mover.start), to: fromMin(to), duration_min: dur, booking_type: mover.visit.booking_type },
      keep: { clientId: keeper.clientId, booking_type: keeper.visit.booking_type, start: fromMin(keeper.start), end: fromMin(keeper.end) },
      allowanceMin: allowance, allowanceSource: trip.label, reason, warnings, selectable,
    });
  }
  return fixes;
}

// ---------- Restore usual times ----------

export const PREVIOUS_TIME_REASON = "Previous saved time (may have been a clash fix)";

export interface RestoreCandidate {
  clientId: string;
  visitId: string;
  day: DayKey;
  booking_type: string;
  duration_min: number;
  current: string; // the visit's start now
  observed: string; // the most frequent observed start for that weekday and booking type
  observedWeeks: number;
  diffMin: number; // observed minus current (negative: the observed time is earlier)
}

// Visit-days whose start is not among the observed starts for that weekday and booking type. Proposes the most
// frequent observed start (ties: the one seen in the most recent week). Visit-days with no observed history for that
// weekday and type are left out - there is nothing to restore to.
export function restoreCandidates(schedules: Record<string, ClientSchedule | undefined>): RestoreCandidate[] {
  const out: RestoreCandidate[] = [];
  for (const [clientId, schedule] of Object.entries(schedules)) {
    if (!schedule) continue;
    const history = mergeObservedStartTimes(schedule.observed_start_times);
    for (const v of schedule.visits) {
      for (const day of v.days) {
        const seen = history.filter((h) => h.day === day && h.booking_type === v.booking_type);
        if (seen.length === 0 || seen.some((h) => h.start === v.start)) continue;
        const latest = (h: ObservedStartTime) => h.weeks.reduce((m, w) => (w > m ? w : m), "");
        const best = [...seen].sort((x, y) => y.weeks.length - x.weeks.length || (latest(y) > latest(x) ? 1 : latest(y) < latest(x) ? -1 : 0))[0];
        out.push({
          clientId, visitId: v.id, day, booking_type: v.booking_type, duration_min: v.duration_min,
          current: v.start, observed: best.start, observedWeeks: best.weeks.length, diffMin: toMin(best.start) - toMin(v.start),
        });
      }
    }
  }
  return out.sort((a, b) => a.clientId.localeCompare(b.clientId) || DAYS.indexOf(a.day) - DAYS.indexOf(b.day) || a.current.localeCompare(b.current));
}

export { DAYS };
