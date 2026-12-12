"use client";

import { IconSparkles } from "./icons";
import { useMemo, useRef, useState } from "react";
import { suggestScheduleChanges } from "@/lib/api";
import { DAY_SHORT, endTime } from "@/lib/schedules";
import { allPicks, applySuggestionPicks, diffLearned, learnedKey, type LearnedDiffClient, type LearnedDiffItem, type VisitShape } from "@/lib/suggestions";
import { niceDate } from "@/lib/time";
import type { ClientSuggestions, ScheduleSuggestions, SettingsFile } from "@/lib/types";
import { useApp } from "./AppProvider";
import { Badge, Button, Notice, Section } from "./ui";

const daysText = (days: string[]) => days.map((d) => DAY_SHORT[d as keyof typeof DAY_SHORT]).join(", ");

// "Suggestions from the real week": what the real bookings show that the saved schedules do not.
// Nothing is ticked and nothing is changed until the coordinator ticks and applies.
export function ScheduleSuggestionsPanel({ labelOf }: { labelOf: (c: { id: string; ref: string }) => string }) {
  const { bookings, settings, setSettings, learned } = useApp();
  const [own, setOwn] = useState<File | null>(null);
  const [result, setResult] = useState<ScheduleSuggestions | null>(null);
  const [checked, setChecked] = useState<Set<string>>(() => new Set()); // nothing is pre-ticked
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const file = own ?? bookings;
  const picks = useMemo(() => (result ? allPicks(result.clients) : []), [result]);
  const ticked = picks.filter((p) => checked.has(p.key));

  async function check() {
    if (!file) return;
    setBusy(true); setError(null); setDone(null);
    try {
      const res = await suggestScheduleChanges(file, settings as SettingsFile);
      setResult(res); setChecked(new Set());
    } catch (e) {
      setResult(null);
      setError(e instanceof Error ? e.message : "The check failed.");
    } finally { setBusy(false); }
  }
  function apply() {
    if (!result || !ticked.length) return;
    const n = ticked.length;
    setSettings((st) => ({ ...st, client_schedules: applySuggestionPicks(st.client_schedules, ticked.map((t) => t.pick), result.week_start) }));
    setResult((r) => r && { ...r, clients: removeApplied(r.clients, new Set(ticked.map((t) => t.key))) });
    setChecked(new Set());
    setDone(`Applied ${n} suggestion${n === 1 ? "" : "s"}. Run the check again to see what is left.`);
  }
  const toggle = (key: string) => setChecked((c) => { const n = new Set(c); if (n.has(key)) n.delete(key); else n.add(key); return n; });
  const toggleMany = (keys: string[]) => setChecked((c) => {
    const n = new Set(c);
    const all = keys.every((k) => n.has(k));
    keys.forEach((k) => (all ? n.delete(k) : n.add(k)));
    return n;
  });

  // Second source: confirmed schedules vs the latest learning. Recomputed from the saved schedules, so applied items drop out.
  const learnedDiff = useMemo(
    () => (learned ? diffLearned(settings.client_schedules, learned, settings.agency?.move_window_minutes ?? 30) : []),
    [learned, settings.client_schedules, settings.agency?.move_window_minutes],
  );
  const learnedPicks = learnedDiff.flatMap((cl) => cl.items.map((item) => ({ key: learnedKey(item), pick: { kind: "learned" as const, clientId: item.clientId, clientRef: item.clientRef, item } })));
  const learnedTicked = learnedPicks.filter((p) => checked.has(p.key));
  function applyLearned() {
    if (!learnedTicked.length) return;
    const n = learnedTicked.length;
    setSettings((st) => ({ ...st, client_schedules: applySuggestionPicks(st.client_schedules, learnedTicked.map((t) => t.pick), learned?.weeks?.[0] ?? "") }));
    setChecked(new Set());
    setDone(`Applied ${n} suggestion${n === 1 ? "" : "s"} from the latest learning. The schedules stay confirmed.`);
  }

  const c = result?.counts;
  return (
    <Section
      title="Suggestions from the real week"
      icon={<IconSparkles />}
      info="Compares one real week of bookings with the saved schedules and lists what is missing or different. Nothing changes until you tick suggestions and apply them."
    >
      {learnedDiff.length > 0 && (
        <div className="mb-4 space-y-2 rounded-lg border border-line p-3">
          <p className="text-sm font-semibold">From the latest learning (last 4 weeks)</p>
          <p className="text-xs text-muted">Confirmed schedules are never changed by learning. These are the differences it found; tick the ones you want.</p>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="primary" disabled={!learnedTicked.length} onClick={applyLearned}>Apply ticked ({learnedTicked.length})</Button>
            <Button onClick={() => toggleMany(learnedPicks.map((p) => p.key))}>{learnedPicks.every((p) => checked.has(p.key)) ? "Untick all" : "Tick all"}</Button>
          </div>
          <ul className="space-y-2">
            {learnedDiff.map((cl) => <LearnedBlock key={cl.client_id} cl={cl} title={labelOf({ id: cl.client_id, ref: cl.client_ref })} checked={checked} toggle={toggle} />)}
          </ul>
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <Button onClick={check} disabled={!file || busy}>{busy ? "Checking…" : result ? "Check again" : "Check against the real week"}</Button>
        <Button variant="ghost" onClick={() => input.current?.click()}>{own ? "Use another bookings file" : "Use a different bookings file"}</Button>
        <input ref={input} type="file" accept=".csv,text/csv" className="sr-only" aria-label="Bookings CSV for the real week" onChange={(e) => { setOwn(e.target.files?.[0] ?? null); setResult(null); e.target.value = ""; }} />
        <span className="text-muted">{file ? `Using ${own ? own.name : "the bookings file loaded for planning"} (one week).` : "Upload a one-week bookings CSV (here or in Plan) to start."}</span>
      </div>
      {error && <div className="mt-3"><Notice tone="bad">{error}</Notice></div>}
      {done && <div className="mt-3"><Notice tone="ok">{done}</Notice></div>}
      {result && c && (
        <div className="mt-3 space-y-3">
          <p className="text-sm text-muted" aria-live="polite">
            Week of {niceDate(result.week_start)}: {c.bookings} bookings, {c.matched} match a saved visit (within {result.move_window_minutes} min), {c.not_in_schedule} do not.
            {" "}{c.add_visits} visit{c.add_visits === 1 ? "" : "s"} to add, {c.set_carers} carer-number change{c.set_carers === 1 ? "" : "s"}, {c.no_schedule_clients} client{c.no_schedule_clients === 1 ? "" : "s"} with no schedule.
          </p>
          {result.notes.map((n) => <p key={n} className="text-xs text-muted">{n}</p>)}
          {result.clients.length === 0 ? (
            <Notice tone="ok">The saved schedules cover this week.</Notice>
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <Button variant="primary" disabled={!ticked.length} onClick={apply}>Apply ticked ({ticked.length})</Button>
                <Button onClick={() => toggleMany(picks.map((p) => p.key))}>{picks.every((p) => checked.has(p.key)) ? "Untick all" : "Tick all"}</Button>
                <span className="text-xs text-muted">Applied changes are saved in the settings like any other schedule edit.</span>
              </div>
              <ul className="space-y-2">
                {result.clients.map((cl) => <ClientBlock key={cl.client_id} cl={cl} title={labelOf({ id: cl.client_id, ref: cl.client_ref })} checked={checked} toggle={toggle} toggleMany={toggleMany} />)}
              </ul>
            </>
          )}
        </div>
      )}
    </Section>
  );
}

const shapeText = (s: VisitShape) => `${s.start}–${endTime(s.start, s.duration_min)}${s.carers_needed > 1 ? `, ${s.carers_needed} carers` : ""}`;

function learnedText(i: LearnedDiffItem): { text: string; note?: string } {
  const where = `${daysText(i.days)} ${i.booking_type}`;
  if (i.kind === "add") return { text: `Add a visit: ${where} ${shapeText(i.to!)}`, note: i.recent ? "New in the last 4 weeks" : "Seen regularly in the bookings but not in the schedule" };
  if (i.kind === "remove") return { text: `Remove a visit: ${where} ${shapeText(i.from!)}`, note: `Not seen in the last 4 weeks (last seen week of ${niceDate(i.lastSeenWeek ?? "")})` };
  const a = i.from!, b = i.to!;
  const parts = [
    a.start !== b.start && `start ${a.start} → ${b.start}`,
    a.duration_min !== b.duration_min && `duration ${a.duration_min} → ${b.duration_min} min`,
    a.carers_needed !== b.carers_needed && `carers ${a.carers_needed} → ${b.carers_needed}`,
  ].filter(Boolean);
  return { text: `Change ${where}: ${parts.join(", ")}`, note: "Only these days change; any suggested time on them is cleared" };
}

function LearnedBlock({ cl, title, checked, toggle }: { cl: LearnedDiffClient; title: string; checked: Set<string>; toggle: (k: string) => void }) {
  return (
    <li className="rounded-lg border border-line p-3 text-sm">
      <span className="font-semibold">{title}</span>
      <ul className="mt-2 space-y-1.5">
        {cl.items.map((i) => {
          const k = learnedKey(i);
          const t = learnedText(i);
          return (
            <li key={k}>
              <label className="flex items-start gap-2">
                <input type="checkbox" className="mt-1" checked={checked.has(k)} onChange={() => toggle(k)} />
                <span className="min-w-0"><span className="block">{t.text}</span>{t.note && <span className="block text-xs text-muted">{t.note}</span>}</span>
              </label>
            </li>
          );
        })}
      </ul>
    </li>
  );
}

function removeApplied(clients: ClientSuggestions[], keys: Set<string>): ClientSuggestions[] {
  return clients.map((c) => ({
    ...c,
    create_schedule: keys.has(`create|${c.client_id}|`) ? null : c.create_schedule,
    add_visits: c.add_visits.filter((v) => !keys.has(`add|${c.client_id}|${v.key}`)),
    set_carers: c.set_carers.filter((v) => !keys.has(`carers|${c.client_id}|${v.key}`)),
  })).filter((c) => c.create_schedule || c.add_visits.length || c.set_carers.length);
}

function ClientBlock({ cl, title, checked, toggle, toggleMany }: {
  cl: ClientSuggestions; title: string; checked: Set<string>; toggle: (k: string) => void; toggleMany: (k: string[]) => void;
}) {
  const rows: { key: string; text: string; note?: string }[] = [
    ...(cl.create_schedule ? [{
      key: `create|${cl.client_id}|`,
      text: `No schedule yet: create one from this week's ${cl.create_schedule.bookings} booking${cl.create_schedule.bookings === 1 ? "" : "s"} (${cl.create_schedule.visits.length} visit${cl.create_schedule.visits.length === 1 ? "" : "s"}), left unconfirmed for you to check`,
      note: cl.create_schedule.visits.map(visitText).join(" · "),
    }] : []),
    ...cl.add_visits.map((v) => ({ key: `add|${cl.client_id}|${v.key}`, text: `Add a visit: ${visitText(v)}`, note: `${v.bookings} booking${v.bookings === 1 ? "" : "s"} this week with no matching visit` })),
    ...cl.set_carers.map((v) => ({
      key: `carers|${cl.client_id}|${v.key}`,
      text: `Needs ${v.expected_carers} carers on ${daysText(v.days)} (schedule says ${v.carers_needed})`,
      note: v.all_days ? "Changes the whole visit" : "Splits those days into their own visit",
    })),
  ];
  const keys = rows.map((r) => r.key);
  return (
    <li className="rounded-lg border border-line p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold">{title}</span>
        {!cl.has_schedule && <Badge tone="warn">No schedule</Badge>}
        {cl.has_schedule && !cl.schedule_confirmed && <Badge tone="neutral">Unconfirmed</Badge>}
        {keys.length > 1 && <button type="button" className="ml-auto text-xs text-brand underline" onClick={() => toggleMany(keys)}>{keys.every((k) => checked.has(k)) ? "Untick" : "Tick"} this client</button>}
      </div>
      <ul className="mt-2 space-y-1.5">
        {rows.map((r) => (
          <li key={r.key}>
            <label className="flex items-start gap-2">
              <input type="checkbox" className="mt-1" checked={checked.has(r.key)} onChange={() => toggle(r.key)} />
              <span className="min-w-0"><span className="block">{r.text}</span>{r.note && <span className="block text-xs text-muted">{r.note}</span>}</span>
            </label>
          </li>
        ))}
      </ul>
    </li>
  );
}

function visitText(v: { days: string[]; start: string; duration_min: number; booking_type: string; carers_needed: number; crosses_midnight: boolean }): string {
  return `${daysText(v.days)} ${v.start}–${endTime(v.start, v.duration_min)}${v.crosses_midnight ? " (next day)" : ""} ${v.booking_type}${v.carers_needed > 1 ? `, ${v.carers_needed} carers` : ""}`;
}
