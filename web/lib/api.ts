// Browser-side client for the engine API. Requests go to /api/engine/..., which is the
// mock or a proxy to the real service (see app/api/engine/[...path]/route.ts).

import type { LearnResult, PreflightResult, QualityResult, RunState, ScheduleSuggestions, SettingsFile, SyncResult } from "./types";
import { settingsToJson } from "./settings";

const BASE = "/api/engine";

// Error messages come from the API and never contain personal data by contract.
async function fail(res: Response): Promise<never> {
  let msg = `The request failed (${res.status}).`;
  try {
    const body = await res.json();
    if (typeof body?.error === "string") msg = body.error;
  } catch {
    /* keep the generic message */
  }
  throw new Error(msg);
}

export async function getHealth(): Promise<{ ok: boolean; mock: boolean; fake_api?: boolean }> {
  const res = await fetch(`${BASE}/health`, { cache: "no-store" });
  if (!res.ok) return fail(res);
  return res.json();
}

export async function fetchSample(name: string): Promise<File> {
  const res = await fetch(`${BASE}/sample/${name}`, { cache: "no-store" });
  if (!res.ok) return fail(res);
  const blob = await res.blob();
  return new File([blob], `sample-${name}`, { type: blob.type });
}

export async function syncFromCareLineLive(files: { bookings?: File; settings?: SettingsFile }): Promise<SyncResult> {
  const form = new FormData();
  if (files.bookings) form.set("bookings", files.bookings);
  if (files.settings) form.set("settings", new File([settingsToJson(files.settings)], "settings.json", { type: "application/json" }));
  const res = await fetch(`${BASE}/sync`, { method: "POST", body: form });
  if (!res.ok) return fail(res);
  return res.json();
}

// Learns each client's weekly pattern from several past weeks of bookings.
export async function learnSchedules(input: { bookings: File[]; clientList?: File; settings?: SettingsFile; visitTimes?: File[] }): Promise<LearnResult> {
  const form = new FormData();
  input.bookings.forEach((f) => form.append("bookings", f));
  (input.visitTimes ?? []).forEach((f) => form.append("visit_times", f));
  if (input.clientList) form.set("client_list", input.clientList);
  if (input.settings) form.set("settings", new File([settingsToJson(input.settings)], "settings.json", { type: "application/json" }));
  const res = await fetch(`${BASE}/schedules/learn`, { method: "POST", body: form });
  if (!res.ok) return fail(res);
  const body = await res.json();
  return { weeks: body.weeks ?? [], schedules: body.schedules ?? {}, one_offs: body.one_offs ?? [], flags: body.flags ?? [], counts: body.counts, carer_links: body.carer_links, carer_weekdays: body.carer_weekdays, carer_weekdays_unmatched: body.carer_weekdays_unmatched, continuity_shares: body.continuity_shares, client_activity: body.client_activity, visit_evidence: body.visit_evidence, visit_rules: body.visit_rules, possibly_ended: body.possibly_ended, notes: body.notes, learned_times: body.learned_times, visit_times_info: body.visit_times_info };
}

// Compares one real week's bookings with the saved schedules and returns suggestions. Nothing is applied or stored.
export async function suggestScheduleChanges(bookings: File, settings: SettingsFile): Promise<ScheduleSuggestions> {
  const form = new FormData();
  form.set("bookings", bookings);
  form.set("settings", new File([settingsToJson(settings)], "settings.json", { type: "application/json" }));
  const res = await fetch(`${BASE}/schedules/suggestions`, { method: "POST", body: form });
  if (!res.ok) return fail(res);
  return res.json();
}

// Plan against actual from visit times reports (xlsx). The optional bookings CSV adds a planned-carer comparison.
export async function checkVisitTimes(reports: File[], bookings?: File | null): Promise<QualityResult> {
  const form = new FormData();
  reports.forEach((f) => form.append("visit_times", f));
  if (bookings) form.set("bookings", bookings);
  const res = await fetch(`${BASE}/quality/visit-times`, { method: "POST", body: form });
  if (!res.ok) return fail(res);
  return res.json();
}

export interface StartRunInput {
  source: "bookings" | "schedules";
  bookings?: File; // source "bookings"
  weekStart?: string; // source "schedules": a Monday
  draft?: File; // source "bookings": an allocation.csv exported from a draft run
  clientList?: File; // the CareLineLive client CSV, if uploaded (both sources)
  settings: SettingsFile;
  continuity?: File;
  continuityShares?: Record<string, Record<string, number>>; // from the bookings history (Learn schedules)
  mode: "new" | "improve";
  changeCostPence: number;
  locks: Record<string, string>; // booking_id -> carer id
}

export async function preflightRun(bookings: File, settings: SettingsFile, signal?: AbortSignal): Promise<PreflightResult> {
  const form = new FormData();
  form.set("bookings", bookings);
  form.set("settings", new File([settingsToJson(settings)], "settings.json", { type: "application/json" }));
  const res = await fetch(`${BASE}/runs/preflight`, { method: "POST", body: form, signal });
  if (!res.ok) return fail(res);
  return res.json();
}

export async function startRun(input: StartRunInput): Promise<string> {
  const form = new FormData();
  form.set("source", input.source);
  if (input.clientList) form.set("client_list", input.clientList);
  if (input.source === "schedules") form.set("week_start", input.weekStart ?? "");
  else {
    if (input.bookings) form.set("bookings", input.bookings);
    if (input.draft) form.set("draft", input.draft);
  }
  form.set("settings", new File([settingsToJson(input.settings)], "settings.json", { type: "application/json" }));
  if (input.continuity) form.set("continuity", input.continuity);
  if (input.continuityShares && Object.keys(input.continuityShares).length) form.set("continuity_shares", JSON.stringify(input.continuityShares));
  form.set("mode", input.mode);
  form.set("change_cost_pence", String(input.changeCostPence));
  form.set("locks", JSON.stringify(input.locks));
  const res = await fetch(`${BASE}/runs`, { method: "POST", body: form });
  if (!res.ok) return fail(res);
  return (await res.json()).run_id;
}

export async function getRun(id: string): Promise<RunState> {
  const res = await fetch(`${BASE}/runs/${encodeURIComponent(id)}`, { cache: "no-store" });
  if (!res.ok) return fail(res);
  return res.json();
}

export function deleteRun(id: string): void {
  // keepalive lets this finish while the tab is closing.
  fetch(`${BASE}/runs/${encodeURIComponent(id)}`, { method: "DELETE", keepalive: true }).catch(() => undefined);
}

export interface ExportQuery {
  teams?: string[];
  clients?: string[];
  carers?: string[];
  days?: string[]; // "mon".."sun"
  changesOnly?: boolean;
}

// Ids and day keys only, never names. A missing or empty list means "no limit".
export function exportUrl(
  id: string,
  file: "allocation.csv" | "changes.csv" | "notes.csv" | "entry-by-client.csv" | "entry-by-carer.csv",
  options?: ExportQuery,
): string {
  const q = new URLSearchParams();
  if (options?.teams?.length) q.set("teams", options.teams.join(","));
  if (options?.clients?.length) q.set("clients", options.clients.join(","));
  if (options?.carers?.length) q.set("carers", options.carers.join(","));
  if (options?.days?.length) q.set("days", options.days.join(","));
  if (options?.changesOnly) q.set("changes_only", "1");
  const qs = q.toString();
  return `${BASE}/runs/${encodeURIComponent(id)}/export/${file}${qs ? `?${qs}` : ""}`;
}
