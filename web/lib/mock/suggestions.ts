// Mock of POST /schedules/suggestions (service/loidis_service/suggestions.py). Made-up data only.

import { parseCsv } from "../csv";
import { toMins } from "../time";
import { DAYS, type ClientSuggestions, type DayKey, type ScheduleSuggestions, type SettingsFile, type SuggestedVisit } from "../types";

interface Row { client: string; ref: string; date: string; wd: number; start: number; dur: number; type: string; need: number }

const hhmm = (m: number) => `${String(Math.floor(((m % 1440) + 1440) % 1440 / 60)).padStart(2, "0")}:${String(((m % 1440) + 1440) % 1440 % 60).padStart(2, "0")}`;
const norm = (s: string) => s.toLowerCase().split(/\s+/).filter(Boolean).join(" ");
const gap = (a: number, b: number) => { const d = Math.abs(a - b) % 1440; return Math.min(d, 1440 - d); };
const median = (v: number[]) => { const s = [...v].sort((a, b) => a - b); const h = s.length >> 1; return s.length % 2 ? s[h] : (s[h - 1] + s[h]) / 2; };
const mode = (v: number[]) => { const c = new Map<number, number>(); v.forEach((x) => c.set(x, (c.get(x) ?? 0) + 1)); return [...c].sort((a, b) => b[1] - a[1] || b[0] - a[0])[0][0]; };

function visitsFrom(rows: Row[], prefix: string): SuggestedVisit[] {
  const slots = new Map<string, Row[]>();
  rows.forEach((r) => slots.set(`${r.wd}|${r.type}`, [...(slots.get(`${r.wd}|${r.type}`) ?? []), r]));
  const merged = new Map<string, { start: number; dur: number; type: string; need: number; days: Set<number>; dates: Set<string>; n: number }>();
  for (const items of slots.values()) {
    const clusters: Row[][] = [];
    for (const r of [...items].sort((a, b) => a.start - b.start)) {
      const last = clusters.at(-1);
      if (last && Math.abs(r.start - median(last.map((x) => x.start))) <= 30) last.push(r); else clusters.push([r]);
    }
    for (const c of clusters) {
      const start = (Math.round(median(c.map((x) => x.start)) / 5) * 5) % 1440, dur = mode(c.map((x) => x.dur)), need = mode(c.map((x) => x.need));
      const key = `${start}|${dur}|${c[0].type}|${need}`;
      const m = merged.get(key) ?? { start, dur, type: c[0].type, need, days: new Set<number>(), dates: new Set<string>(), n: 0 };
      m.days.add(c[0].wd);
      c.forEach((x) => m.dates.add(x.date));
      m.n += c.length;
      merged.set(key, m);
    }
  }
  return [...merged.values()].sort((a, b) => Math.min(...a.days) - Math.min(...b.days) || a.start - b.start).map((m) => {
    const days = [...m.days].sort().map((d) => DAYS[d]) as DayKey[];
    return { key: `${prefix}|${days.join("-")}|${hhmm(m.start)}|${m.type}|${m.dur}|${m.need}`, days, start: hhmm(m.start), duration_min: m.dur,
      booking_type: m.type, carers_needed: m.need, bookings: m.n, dates: [...m.dates].sort(), crosses_midnight: m.start + m.dur > 1440 };
  });
}

export function mockSuggestions(text: string, settings: SettingsFile): ScheduleSuggestions | string {
  const csv = parseCsv(text);
  if (csv.length < 2) return "The bookings file has no booking rows.";
  const head = csv[0].map((h) => h.toLowerCase().replace(/[^a-z0-9]/g, ""));
  const cell = (r: string[], k: string) => (r[head.indexOf(k)] ?? "").trim();
  const rows: Row[] = [];
  for (const r of csv.slice(1)) {
    if (["true", "yes", "1"].includes(cell(r, "iscancelled").toLowerCase())) continue;
    const dmy = /^(\d{1,2})\/(\d{1,2})\/(\d{4})/.exec(cell(r, "date"));
    const date = dmy ? `${dmy[3]}-${dmy[2].padStart(2, "0")}-${dmy[1].padStart(2, "0")}` : cell(r, "date").slice(0, 10);
    const start = toMins(cell(r, "start").slice(0, 5)), dur = toMins(cell(r, "duration"));
    if (!cell(r, "clientid") || !Number.isFinite(start) || !Number.isFinite(dur) || Number.isNaN(Date.parse(date))) continue;
    rows.push({ client: cell(r, "clientid"), ref: cell(r, "clientreferencecode"), date, wd: (new Date(`${date}T00:00:00Z`).getUTCDay() + 6) % 7, start, dur,
      type: cell(r, "bookingtype"), need: Math.max(1, Math.round(Number(cell(r, "expectedcarers")) || 1)) });
  }
  if (!rows.length) return "The bookings file has no live (not cancelled) bookings.";
  const mondays = new Set(rows.map((r) => { const d = new Date(`${r.date}T00:00:00Z`); d.setUTCDate(d.getUTCDate() - r.wd); return d.toISOString().slice(0, 10); }));
  if (mondays.size > 1) return `The bookings cover ${mondays.size} different weeks; upload one week (Monday to Sunday).`;
  const window = typeof settings.agency?.move_window_minutes === "number" ? settings.agency.move_window_minutes : 30;
  const byClient = new Map<string, Row[]>();
  rows.forEach((r) => byClient.set(r.client, [...(byClient.get(r.client) ?? []), r]));
  const clients: ClientSuggestions[] = [];
  let matched = 0, missing = 0;
  const byType: Record<string, number> = {};
  for (const [cid, bs] of [...byClient].sort((a, b) => a[0].localeCompare(b[0]))) {
    const sc = settings.client_schedules[cid];
    const base = { client_id: cid, client_ref: bs[0].ref, has_schedule: !!sc?.visits.length, schedule_confirmed: !!sc?.confirmed, add_visits: [], set_carers: [], create_schedule: null } as ClientSuggestions;
    if (!sc || !sc.visits.length) {
      const visits = visitsFrom(bs, `${cid}|new`).map((v, i) => ({ ...v, id: `v${i + 1}` }));
      bs.forEach((b) => { byType[b.type] = (byType[b.type] ?? 0) + 1; });
      missing += bs.length;
      clients.push({ ...base, create_schedule: { bookings: bs.length, visits } });
      continue;
    }
    const hits = new Map<string, Map<string, number>>();
    const rest: Row[] = [];
    for (const b of bs) {
      const cands = sc.visits.filter((v) => v.days.includes(DAYS[b.wd]) && norm(v.booking_type) === norm(b.type) && gap(toMins(v.start), b.start) <= window)
        .sort((x, y) => gap(toMins(x.start), b.start) - gap(toMins(y.start), b.start) || x.id.localeCompare(y.id));
      if (!cands.length) { rest.push(b); byType[b.type] = (byType[b.type] ?? 0) + 1; continue; }
      matched++;
      const per = hits.get(cands[0].id) ?? new Map<string, number>();
      per.set(b.date, Math.max(per.get(b.date) ?? 0, b.need));
      hits.set(cands[0].id, per);
    }
    missing += rest.length;
    base.add_visits = visitsFrom(rest, `${cid}|add`);
    for (const [vid, per] of [...hits].sort((a, b) => a[0].localeCompare(b[0]))) {
      const v = sc.visits.find((x) => x.id === vid)!;
      const groups = new Map<number, string[]>();
      per.forEach((need, d) => { if (need > v.carers_needed) groups.set(need, [...(groups.get(need) ?? []), d]); });
      for (const [need, dates] of [...groups].sort((a, b) => a[0] - b[0])) {
        const days = [...new Set(dates.map((d) => (new Date(`${d}T00:00:00Z`).getUTCDay() + 6) % 7))].sort().map((d) => DAYS[d]) as DayKey[];
        base.set_carers.push({ key: `${cid}|carers|${vid}|${days.join("-")}|${need}`, visit_id: vid, days, carers_needed: v.carers_needed, expected_carers: need,
          bookings: dates.length, dates: dates.sort(), all_days: v.days.every((d) => days.includes(d)) });
      }
    }
    if (base.add_visits.length || base.set_carers.length) clients.push(base);
  }
  const added = clients.flatMap((c) => [...c.add_visits, ...(c.create_schedule?.visits ?? [])]);
  const overnight = added.filter((v) => v.crosses_midnight).length;
  const notes = ["No booking type is left out when schedules are learned, and visits that run past midnight are kept. A booking type missing from the schedules was dropped because it happened in fewer than half of the weeks learned from, or the client had no bookings in those weeks."];
  if (overnight) notes.push(`${overnight} suggested visit(s) run past midnight (for example Waking Night): their start is the booked start and the duration carries them into the next morning.`);
  return {
    week_start: [...mondays][0], move_window_minutes: window,
    counts: { bookings: rows.length, matched, not_in_schedule: missing, clients: byClient.size, clients_with_suggestions: clients.length,
      add_visits: clients.reduce((n, c) => n + c.add_visits.length, 0), set_carers: clients.reduce((n, c) => n + c.set_carers.length, 0),
      no_schedule_clients: clients.filter((c) => c.create_schedule).length, overnight_visits: overnight },
    by_booking_type: Object.fromEntries(Object.entries(byType).sort()), clients, notes,
  };
}
