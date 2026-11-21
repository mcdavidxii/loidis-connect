// What the Export screen includes: team(s), clients, carers and days, plus "changes only".
// The same selection filters the preview here and the downloads on the service
// (service/loidis_service/result.py filter_result), so keep the two rules in step.

import type { ExportQuery } from "./api";
import { DAYS, type Report, type ReportVisit } from "./types";

export interface ExportSelection {
  teams: string[];
  clients: string[];
  carers: string[];
  days: number[]; // 0 = Monday
  changesOnly: boolean;
}

export interface ExportUniverse {
  teams: string[];
  clients: { id: string; label: string; sub: string }[];
  carers: { id: string; label: string }[];
}

export function universeOf(reports: Record<string, Report>): ExportUniverse {
  const clients = new Map<string, { id: string; label: string; sub: string }>();
  const carers = new Map<string, { id: string; label: string }>();
  for (const r of Object.values(reports)) {
    for (const c of r.clients) clients.set(c.id, { id: c.id, label: c.display_name || c.ref, sub: c.ref });
    for (const c of r.carers) carers.set(c.id, { id: c.id, label: c.name });
  }
  const byLabel = (a: { label: string }, b: { label: string }) => a.label.localeCompare(b.label);
  return { teams: Object.keys(reports), clients: [...clients.values()].sort(byLabel), carers: [...carers.values()].sort(byLabel) };
}

export function allSelected(u: ExportUniverse): ExportSelection {
  return { teams: u.teams, clients: u.clients.map((c) => c.id), carers: u.carers.map((c) => c.id), days: [0, 1, 2, 3, 4, 5, 6], changesOnly: false };
}

const isAll = (sel: unknown[], total: number) => sel.length >= total;

// A change is a different carer or a different start time.
export const visitChanges = (v: ReportVisit) =>
  [...v.assigned].sort().join() !== [...v.current_assigned].sort().join() || (v.start != null && v.start !== v.preferred_start);

export function keepVisit(v: ReportVisit, s: ExportSelection, u: ExportUniverse, mode: string): boolean {
  if (!isAll(s.clients, u.clients.length) && !s.clients.includes(v.client_id)) return false;
  if (!isAll(s.days, 7) && !s.days.includes(v.day)) return false;
  if (!isAll(s.carers, u.carers.length)) {
    const who = v.assigned.length ? v.assigned : v.current_assigned;
    if (!who.some((k) => s.carers.includes(k))) return false;
  }
  if (s.changesOnly && mode === "improve" && !visitChanges(v)) return false;
  return true;
}

// The reports the preview shows: only chosen teams, visits, clients and carers.
export function filterReports(reports: Record<string, Report>, s: ExportSelection, u: ExportUniverse, mode: string): Record<string, Report> {
  const out: Record<string, Report> = {};
  for (const [name, r] of Object.entries(reports)) {
    if (!s.teams.includes(name)) continue;
    out[name] = {
      ...r,
      visits: r.visits.filter((v) => keepVisit(v, s, u, mode)),
      clients: isAll(s.clients, u.clients.length) ? r.clients : r.clients.filter((c) => s.clients.includes(c.id)),
      carers: isAll(s.carers, u.carers.length) ? r.carers : r.carers.filter((c) => s.carers.includes(c.id)),
    };
  }
  return out;
}

export function countVisits(reports: Record<string, Report>) {
  return Object.values(reports).reduce((n, r) => n + r.visits.length, 0);
}

// Query for the downloads: a dimension that is fully selected is left out (no limit).
export function toQuery(s: ExportSelection, u: ExportUniverse, mode: string): ExportQuery {
  return {
    teams: isAll(s.teams, u.teams.length) ? undefined : s.teams,
    clients: isAll(s.clients, u.clients.length) ? undefined : s.clients,
    carers: isAll(s.carers, u.carers.length) ? undefined : s.carers,
    days: isAll(s.days, 7) ? undefined : s.days.map((d) => DAYS[d]),
    changesOnly: mode === "improve" && s.changesOnly,
  };
}
