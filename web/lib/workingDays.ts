// Import carers' working days from a CSV the coordinator keeps (one row per carer). Client-side only.
// Columns: Carer, Mon..Sun (Y/yes/x/1/work = works that day), Start, End (HH:MM, optional), Max hours, Max days.
// A single "Days" column ("Mon Tue Fri", "Mon-Fri") may replace the seven day columns.

import { DAYS, DAY_LABELS, type CarerWeekdays, type DayKey, type HoursBlock, type SettingsCarer } from "./types";

export interface WorkingDaysRow {
  line: number; // row number in the file (header = 1)
  carer: string;
  days: DayKey[];
  start: string | null;
  end: string | null;
  maxHours: number | null;
  maxDays: number | null;
}

export interface WorkingDaysParse {
  rows: WorkingDaysRow[];
  invalid: { line: number; reason: string }[];
}

export const WORKING_DAYS_TEMPLATE =
  "Carer,Mon,Tue,Wed,Thu,Fri,Sat,Sun,Start,End,Max hours,Max days\n" +
  "Example Carer,Y,Y,,Y,Y,Y,,08:00,20:00,40,5\n" +
  "Another Example,Y,Y,Y,Y,Y,,,,,,5\n";

const DAY_WORDS: Record<string, DayKey> = {
  mon: "mon", monday: "mon", tue: "tue", tues: "tue", tuesday: "tue", wed: "wed", wednesday: "wed",
  thu: "thu", thur: "thu", thurs: "thu", thursday: "thu", fri: "fri", friday: "fri",
  sat: "sat", saturday: "sat", sun: "sun", sunday: "sun",
};
const YES = new Set(["y", "yes", "x", "1", "true", "work", "working", "on"]);

/** Lower case, letters and single spaces only (as the service compares names). */
export function normName(s: string): string {
  return (s || "").toLowerCase().trim().replace(/\s+/g, " ").replace(/[^a-z ]/g, "");
}

function splitLine(line: string, sep: string): string[] {
  const out: string[] = [];
  let cur = "";
  let quoted = false;
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    if (quoted) {
      if (ch === '"' && line[i + 1] === '"') { cur += '"'; i++; }
      else if (ch === '"') quoted = false;
      else cur += ch;
    } else if (ch === '"') quoted = true;
    else if (ch === sep) { out.push(cur); cur = ""; }
    else cur += ch;
  }
  out.push(cur);
  return out.map((c) => c.trim());
}

function parseDaysText(text: string): DayKey[] | null {
  const t = text.toLowerCase().replace(/[,;/]+/g, " ").trim();
  if (!t) return [];
  const range = t.match(/^([a-z]+)\s*(?:-|to)\s*([a-z]+)$/);
  if (range) {
    const a = DAY_WORDS[range[1]];
    const b = DAY_WORDS[range[2]];
    if (!a || !b) return null;
    const i = DAYS.indexOf(a);
    const j = DAYS.indexOf(b);
    return i <= j ? DAYS.slice(i, j + 1) : [...DAYS.slice(i), ...DAYS.slice(0, j + 1)];
  }
  const days: DayKey[] = [];
  for (const w of t.split(/\s+/)) {
    const d = DAY_WORDS[w];
    if (!d) return null;
    if (!days.includes(d)) days.push(d);
  }
  return DAYS.filter((d) => days.includes(d));
}

const TIME = /^([01]?\d|2[0-3]):([0-5]\d)$/;
const pad = (t: string) => (t.length === 4 ? `0${t}` : t);

export function parseWorkingDaysCsv(text: string): WorkingDaysParse {
  const lines = text.replace(/^﻿/, "").split(/\r?\n/);
  const headerLine = lines[0] ?? "";
  const sep = (headerLine.match(/;/g)?.length ?? 0) > (headerLine.match(/,/g)?.length ?? 0) ? ";" : ",";
  const header = splitLine(headerLine, sep).map((h) => h.toLowerCase().replace(/\s+/g, " "));
  const col = (...names: string[]) => header.findIndex((h) => names.includes(h));
  const carerCol = col("carer", "name", "staff", "carer name");
  const dayCols = DAYS.map((d) => header.findIndex((h) => DAY_WORDS[h] === d));
  const daysCol = col("days", "working days");
  const startCol = col("start", "start time", "from");
  const endCol = col("end", "end time", "finish", "to");
  const maxHoursCol = col("max hours", "weekly max hours", "max hours a week");
  const maxDaysCol = col("max days", "max days a week", "days a week");
  const res: WorkingDaysParse = { rows: [], invalid: [] };
  if (carerCol < 0 || (dayCols.every((c) => c < 0) && daysCol < 0)) {
    res.invalid.push({ line: 1, reason: "The header needs a Carer column and either Mon..Sun columns or a Days column." });
    return res;
  }
  lines.slice(1).forEach((raw, i) => {
    const line = i + 2;
    if (!raw.trim()) return;
    const cells = splitLine(raw, sep);
    const cell = (c: number) => (c >= 0 ? cells[c] ?? "" : "");
    const carer = cell(carerCol);
    if (!carer) { res.invalid.push({ line, reason: "No carer name" }); return; }
    let days: DayKey[] = DAYS.filter((d, k) => YES.has(cell(dayCols[k]).toLowerCase()));
    if (daysCol >= 0 && cell(daysCol)) {
      const parsed = parseDaysText(cell(daysCol));
      if (!parsed) { res.invalid.push({ line, reason: "The Days column is not a list of weekdays" }); return; }
      days = DAYS.filter((d) => days.includes(d) || parsed.includes(d));
    }
    const start = cell(startCol) || null;
    const end = cell(endCol) || null;
    if ((start && !TIME.test(start)) || (end && !TIME.test(end))) { res.invalid.push({ line, reason: "Start or End is not HH:MM" }); return; }
    if (!start !== !end) { res.invalid.push({ line, reason: "Give both Start and End, or neither" }); return; }
    const num = (c: number) => (cell(c) === "" ? null : Number(cell(c)));
    const maxHours = num(maxHoursCol);
    const maxDays = num(maxDaysCol);
    if (maxHours != null && !(maxHours > 0 && maxHours <= 80)) { res.invalid.push({ line, reason: "Max hours must be 1-80" }); return; }
    if (maxDays != null && !(Number.isInteger(maxDays) && maxDays >= 1 && maxDays <= 7)) { res.invalid.push({ line, reason: "Max days must be a whole number 1-7" }); return; }
    if (days.length === 0) { res.invalid.push({ line, reason: "No working days marked" }); return; }
    res.rows.push({ line, carer, days, start: start && pad(start), end: end && pad(end), maxHours, maxDays });
  });
  return res;
}

function similarity(a: string, b: string): number {
  // 1 - edit distance / longer length; two swapped letters count as one edit
  if (!a.length || !b.length) return 0;
  const d: number[][] = Array.from({ length: a.length + 1 }, (_, i) => Array.from({ length: b.length + 1 }, (_, j) => (i === 0 ? j : j === 0 ? i : 0)));
  for (let i = 1; i <= a.length; i++) {
    for (let j = 1; j <= b.length; j++) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1;
      d[i][j] = Math.min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost);
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) d[i][j] = Math.min(d[i][j], d[i - 2][j - 2] + 1);
    }
  }
  return 1 - d[a.length][b.length] / Math.max(a.length, b.length);
}

export type MatchKind = "exact" | "first_name" | "close" | "none" | "ambiguous";
export interface WorkingDaysMatch {
  row: WorkingDaysRow;
  kind: MatchKind;
  carer?: SettingsCarer; // for exact / first_name / close
}

/**
 * Match rows to carers: exact id or full name; else a unique first-name match; else a single close
 * spelling (one or two letters off) for the coordinator to confirm. Two carers with the same first
 * name = ambiguous (the file must use the full name).
 */
export function matchWorkingDays(rows: WorkingDaysRow[], carers: SettingsCarer[]): WorkingDaysMatch[] {
  const first = (c: SettingsCarer) => normName(c.name).split(" ")[0] ?? "";
  return rows.map((row) => {
    const key = normName(row.carer);
    const exact = carers.filter((c) => c.id === row.carer.trim() || normName(c.name) === key);
    if (exact.length === 1) return { row, kind: "exact", carer: exact[0] };
    if (exact.length > 1) return { row, kind: "ambiguous" };
    const byFirst = key.includes(" ") ? [] : carers.filter((c) => first(c) === key);
    if (byFirst.length === 1) return { row, kind: "first_name", carer: byFirst[0] };
    if (byFirst.length > 1) return { row, kind: "ambiguous" };
    const target = (c: SettingsCarer) => (key.includes(" ") ? normName(c.name) : first(c));
    const close = carers.filter((c) => similarity(key, target(c)) >= 0.8);
    if (close.length === 1) return { row, kind: "close", carer: close[0] };
    return { row, kind: close.length > 1 ? "ambiguous" : "none" };
  });
}

/** What the import sets on one carer. */
export function applyWorkingDays(c: SettingsCarer, row: WorkingDaysRow): SettingsCarer {
  // no times given: the whole day (23:59 rather than 24:00, which a time field cannot show)
  const block: HoursBlock = { start: row.start ?? "00:00", end: row.end ?? "23:59" };
  const working_hours: SettingsCarer["working_hours"] = {};
  row.days.forEach((d) => { working_hours[d] = [{ ...block }]; });
  return {
    ...c,
    working_hours,
    available_any_time: false,
    ...(row.maxHours != null ? { weekly_max_hours: row.maxHours } : {}),
    ...(row.maxDays != null ? { max_days_week: row.maxDays } : {}),
  };
}

/**
 * Weekdays a carer usually works, from the bookings history: those worked in at least half of the
 * weeks they worked (rounded up, at least 1). If that is more than `maxDays`, keep the most frequent
 * (ties: the earlier weekday). Ordered Mon..Sun.
 */
export function suggestWorkingDays(entry: CarerWeekdays, maxDays: number): { days: DayKey[]; reason: string } {
  const need = Math.max(1, Math.ceil(entry.weeks_worked / 2));
  const count = (d: DayKey) => entry.weekday_weeks[d] ?? 0;
  const usual = DAYS.filter((d) => count(d) >= need);
  const kept = usual.length > maxDays
    ? [...usual].sort((a, b) => count(b) - count(a) || DAYS.indexOf(a) - DAYS.indexOf(b)).slice(0, maxDays)
    : usual;
  const days = DAYS.filter((d) => kept.includes(d));
  const text = days.map((d) => `${DAY_LABELS[d].slice(0, 3)} on ${count(d)}`).join(", ");
  const reason = days.length === 0
    ? "No weekday was worked often enough"
    : `Worked ${text} of ${entry.weeks_worked} weeks${usual.length > days.length ? ` (the ${maxDays} most frequent)` : ""}`;
  return { days, reason };
}
