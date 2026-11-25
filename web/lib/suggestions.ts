// Applying ticked schedule suggestions to the saved schedules. Pure: returns a new map and changes nothing else.
// Only the coordinator's ticked suggestions are applied (nothing is applied automatically).

import { emptySchedule, newVisitId, toMin } from "./schedules";
import type { ClientSchedule, ClientSuggestions, DayKey, LearnResult, ScheduleVisit, SuggestedCarers, SuggestedVisit } from "./types";

// ---------- Differences between the confirmed schedules and the latest learning ----------

export interface VisitShape { start: string; duration_min: number; carers_needed: number }

export interface LearnedDiffItem {
  key: string; // stable id for ticking
  kind: "add" | "change" | "remove";
  clientId: string;
  clientRef: string;
  days: DayKey[]; // only these weekdays are affected
  booking_type: string;
  savedVisitId?: string; // change and remove: the saved visit
  from?: VisitShape; // change and remove: what is saved
  to?: VisitShape & { repeat: "weekly" | "fortnightly"; fortnight_anchor: string | null }; // add and change: what was learned
  recent?: boolean; // add: only the last-4-weeks rule qualified it ("new in the last 4 weeks")
  lastSeenWeek?: string; // remove: last week the visit was seen
}

export interface LearnedDiffClient { client_id: string; client_ref: string; items: LearnedDiffItem[] }

const dayOrder: DayKey[] = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const sortDays = (days: DayKey[]) => [...days].sort((a, b) => dayOrder.indexOf(a) - dayOrder.indexOf(b));

// Compare each CONFIRMED client's saved visits with the re-learned ones, per weekday and booking type, matching
// starts within the move window. Unconfirmed clients are skipped (learning already replaced them). Pure.
export function diffLearned(schedules: Record<string, ClientSchedule>, learned: LearnResult, windowMin: number = 30): LearnedDiffClient[] {
  const out: LearnedDiffClient[] = [];
  for (const [cid, saved] of Object.entries(schedules)) {
    const fresh = learned.schedules[cid];
    if (!saved?.confirmed || !fresh) continue;
    const rules = learned.visit_rules?.[cid] ?? {};
    const ended = learned.possibly_ended?.[cid]?.items ?? [];
    const ref = saved.client_ref || fresh.client_ref;
    type Entry = { v: ScheduleVisit; day: DayKey };
    const expand = (vs: ScheduleVisit[]) => vs.flatMap((v) => v.days.map((day): Entry => ({ v, day })));
    const savedE = expand(saved.visits);
    const freshE = expand(fresh.visits);
    const pairs: { s: Entry; l: Entry; gap: number }[] = [];
    for (const s of savedE) for (const l of freshE) {
      if (s.day !== l.day || s.v.booking_type !== l.v.booking_type) continue;
      const gap = Math.abs(toMin(s.v.start) - toMin(l.v.start));
      if (gap <= windowMin) pairs.push({ s, l, gap });
    }
    pairs.sort((a, b) => a.gap - b.gap);
    const usedS = new Set<Entry>();
    const usedL = new Set<Entry>();
    const matched: { s: Entry; l: Entry }[] = [];
    for (const p of pairs) {
      if (usedS.has(p.s) || usedL.has(p.l)) continue;
      usedS.add(p.s); usedL.add(p.l); matched.push({ s: p.s, l: p.l });
    }
    const items: LearnedDiffItem[] = [];
    const shape = (v: ScheduleVisit): VisitShape => ({ start: v.start, duration_min: v.duration_min, carers_needed: v.carers_needed });
    const toShape = (v: ScheduleVisit) => ({ ...shape(v), repeat: v.repeat, fortnight_anchor: v.fortnight_anchor });

    // add: learned visit-days with no saved counterpart, grouped per learned visit
    const addByVisit = new Map<ScheduleVisit, DayKey[]>();
    for (const l of freshE) if (!usedL.has(l)) addByVisit.set(l.v, [...(addByVisit.get(l.v) ?? []), l.day]);
    for (const [v, days] of addByVisit) {
      items.push({ key: `la|${cid}|${v.id}`, kind: "add", clientId: cid, clientRef: ref, days: sortDays(days), booking_type: v.booking_type, to: toShape(v), recent: rules[v.id]?.rule === "recent" });
    }
    // change: matched but different, grouped per saved visit + learned visit + identical difference
    const changeGroups = new Map<string, { s: ScheduleVisit; l: ScheduleVisit; days: DayKey[] }>();
    for (const { s, l } of matched) {
      if (s.v.start === l.v.start && s.v.duration_min === l.v.duration_min && s.v.carers_needed === l.v.carers_needed) continue;
      const k = `${s.v.id}|${l.v.id}`;
      const g = changeGroups.get(k) ?? { s: s.v, l: l.v, days: [] };
      g.days.push(s.day);
      changeGroups.set(k, g);
    }
    for (const [k, g] of changeGroups) {
      items.push({ key: `lc|${cid}|${k}`, kind: "change", clientId: cid, clientRef: ref, days: sortDays(g.days), booking_type: g.s.booking_type, savedVisitId: g.s.id, from: shape(g.s), to: toShape(g.l) });
    }
    // remove: saved visit-days not matched and listed as possibly ended
    const removeByVisit = new Map<ScheduleVisit, { days: DayKey[]; lastSeen: string }>();
    for (const s of savedE) {
      if (usedS.has(s)) continue;
      const e = ended.find((x) => x.day === s.day && x.booking_type === s.v.booking_type && Math.abs(toMin(x.start) - toMin(s.v.start)) <= windowMin);
      if (!e) continue;
      const g = removeByVisit.get(s.v) ?? { days: [], lastSeen: e.last_seen_week };
      g.days.push(s.day);
      if (e.last_seen_week > g.lastSeen) g.lastSeen = e.last_seen_week;
      removeByVisit.set(s.v, g);
    }
    for (const [v, g] of removeByVisit) {
      items.push({ key: `lr|${cid}|${v.id}`, kind: "remove", clientId: cid, clientRef: ref, days: sortDays(g.days), booking_type: v.booking_type, savedVisitId: v.id, from: shape(v), lastSeenWeek: g.lastSeen });
    }
    if (items.length) out.push({ client_id: cid, client_ref: ref, items });
  }
  return out;
}

export type SuggestionPick =
  | { kind: "add"; clientId: string; clientRef: string; item: SuggestedVisit }
  | { kind: "carers"; clientId: string; clientRef: string; item: SuggestedCarers }
  | { kind: "create"; clientId: string; clientRef: string; items: SuggestedVisit[] }
  | { kind: "learned"; clientId: string; clientRef: string; item: LearnedDiffItem };

export const learnedKey = (item: LearnedDiffItem) => pickKey("learned", item.clientId, item.key);

export function pickKey(kind: SuggestionPick["kind"], clientId: string, key?: string): string {
  return `${kind}|${clientId}|${key ?? ""}`;
}

// Every suggestion of the result as a pick, with the key the screen ticks it by.
export function allPicks(clients: ClientSuggestions[]): { key: string; pick: SuggestionPick }[] {
  return clients.flatMap((c) => [
    ...(c.create_schedule ? [{ key: pickKey("create", c.client_id), pick: { kind: "create", clientId: c.client_id, clientRef: c.client_ref, items: c.create_schedule.visits } as SuggestionPick }] : []),
    ...c.add_visits.map((item) => ({ key: pickKey("add", c.client_id, item.key), pick: { kind: "add", clientId: c.client_id, clientRef: c.client_ref, item } as SuggestionPick })),
    ...c.set_carers.map((item) => ({ key: pickKey("carers", c.client_id, item.key), pick: { kind: "carers", clientId: c.client_id, clientRef: c.client_ref, item } as SuggestionPick })),
  ]);
}

const toVisit = (s: SuggestedVisit): ScheduleVisit => ({
  id: newVisitId(), days: [...s.days], start: s.start, duration_min: s.duration_min, booking_type: s.booking_type,
  carers_needed: s.carers_needed, repeat: "weekly", fortnight_anchor: null,
});

export function applySuggestionPicks(
  schedules: Record<string, ClientSchedule>, picks: SuggestionPick[], weekStart: string, now: string = new Date().toISOString(),
): Record<string, ClientSchedule> {
  const out: Record<string, ClientSchedule> = { ...schedules };
  for (const p of picks) {
    const current = out[p.clientId];
    if (p.kind === "create") {
      // A new client's schedule is left unconfirmed: the coordinator confirms it on the screen.
      const base = current ?? emptySchedule(p.clientRef);
      out[p.clientId] = {
        ...base, client_ref: base.client_ref || p.clientRef, confirmed: false, updated_at: now,
        learned_from: [...new Set([...(base.learned_from ?? []), weekStart])],
        visits: [...base.visits, ...p.items.map(toVisit)],
      };
    } else if (p.kind === "learned") {
      if (p.item.kind === "add") {
        const base = current ?? emptySchedule(p.clientRef);
        const to = p.item.to!;
        const v: ScheduleVisit = { id: newVisitId(), days: [...p.item.days], start: to.start, duration_min: to.duration_min, booking_type: p.item.booking_type, carers_needed: to.carers_needed, repeat: to.repeat, fortnight_anchor: to.fortnight_anchor };
        out[p.clientId] = { ...base, client_ref: base.client_ref || p.clientRef, updated_at: now, visits: [...base.visits, v] };
        continue;
      }
      const target = current?.visits.find((v) => v.id === p.item.savedVisitId);
      if (!current || !target) continue;
      const days = new Set(p.item.days);
      const hit = target.days.filter((d) => days.has(d));
      if (!hit.length) continue;
      const rest = target.days.filter((d) => !days.has(d));
      let visits: ScheduleVisit[];
      if (p.item.kind === "remove") {
        visits = current.visits.flatMap((v) => (v !== target ? [v] : rest.length ? [{ ...v, days: rest }] : []));
      } else {
        const to = p.item.to!;
        const edit = (v: ScheduleVisit): ScheduleVisit => ({ ...v, start: to.start, duration_min: to.duration_min, carers_needed: to.carers_needed, suggested_start: null, suggested_reason: null });
        visits = current.visits.flatMap((v) => {
          if (v !== target) return [v];
          if (!rest.length) return [edit(v)];
          return [{ ...v, days: rest }, edit({ ...v, id: newVisitId(), days: hit })];
        });
      }
      out[p.clientId] = { ...current, updated_at: now, visits };
    } else if (p.kind === "add") {
      const base = current ?? emptySchedule(p.clientRef);
      out[p.clientId] = { ...base, client_ref: base.client_ref || p.clientRef, updated_at: now, visits: [...base.visits, toVisit(p.item)] };
    } else if (current) {
      const target = current.visits.find((v) => v.id === p.item.visit_id);
      if (!target) continue;
      const days = new Set(p.item.days);
      const covers = target.days.every((d) => days.has(d));
      const visits = covers
        ? current.visits.map((v) => (v === target ? { ...v, carers_needed: p.item.expected_carers } : v))
        : current.visits.flatMap((v) => {
            if (v !== target) return [v];
            const rest = v.days.filter((d) => !days.has(d));
            const moved = { ...v, id: newVisitId(), days: v.days.filter((d) => days.has(d)), carers_needed: p.item.expected_carers };
            return rest.length ? [{ ...v, days: rest }, moved] : [moved];
          });
      out[p.clientId] = { ...current, updated_at: now, visits };
    }
  }
  return out;
}
