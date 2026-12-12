"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { fetchSample, learnSchedules } from "@/lib/api";
import { clientNamesFromCsv, resolveClientNames, summariseBookings, type BookingsInfo, type ClientNameEvidence } from "@/lib/csv";
import { CLASH_GAP_MIN, DAY_SHORT, blankVisit, clashStillOpen, emptySchedule, endTime, fromMin, lengthText, mergeObservedStartTimes, mergeSameVisits, mondayOf, newVisitId, nextFortnightDates, planClashFixes, travelAllowance, restoreCandidates, PREVIOUS_TIME_REASON, shiftedStartTimes, switchedWeek, timeConflicts, toMin, totalVisitsPerWeek, visitsOnDay, type ClashFix, type ProposedTime, type RestoreCandidate } from "@/lib/schedules";
import { niceDate } from "@/lib/time";
import { DAYS, DAY_LABELS, type CarerLink, type ClientSchedule, type DayKey, type LearnedTimes, type ObservedStartTime, type ScheduleFlag, type ScheduleVisit } from "@/lib/types";
import { useApp } from "./AppProvider";
import { ScheduleSuggestionsPanel } from "./ScheduleSuggestions";
import { IconAdd, IconChanged, IconCheck, IconClose, IconDelete, IconDemo, IconDoubleUp, IconNext, IconRefresh, IconSchedule, IconSearch, IconSparkles, IconUpload, IconWarning } from "./icons";
import { TYPES, typeKey, typeStyle } from "./rosterShared";
import { VisitTimesPreview } from "./VisitTimesPreview";
import { Avatar, Badge, Button, Notice, PageHeader, Section, Segmented, inputCls, tableCls, tdCls, thCls } from "./ui";

const BOOKING_TYPES = ["Morning Visit", "Medication Call", "Lunch Visit", "Tea Visit", "Bed Visit", "Night Check"];
type StatusFilter = "all" | "check" | "confirmed" | "none" | "flags" | "adjusted" | "evidence";
type FlagKind = ScheduleFlag["kind"] | "new_client" | "one_offs_only";
const FLAG_KIND_LABEL: Record<FlagKind, string> = {
  shared_carer_overlap: "Shared-carer clashes",
  changed: "Changed",
  changed_in_period: "Changed in period",
  suspended: "Suspended",
  no_bookings_in_period: "No bookings",
  new_client: "New client",
  one_offs_only: "Only one-off visits",
};
const ONE_OFFS_ONLY_TEXT = "Only one-off visits in the weeks supplied – add a schedule if they are regular";
const COLS ="180px repeat(7, minmax(104px, 1fr)) 150px";
const clientBranch = (c: { team?: string | null }) => c.team?.trim() || "Branch not set";

function flagText(f: ScheduleFlag, names: ReadonlyMap<string, string>): string {
  if (f.kind === "shared_carer_overlap") {
    const related = f.related_client_id && names.get(f.related_client_id);
    return related ? `Shared-carer clash with ${related}. ${f.detail}` : `Shared-carer clash. ${f.detail}`;
  }
  if (f.detail) return f.detail;
  if (f.kind === "changed") return "Schedule changed in CareLineLive – check their visits";
  if (f.kind === "suspended") return "Suspended – left out";
  return "No bookings in the weeks uploaded";
}

// Shared-carer clashes are shown as one short line per other client (the days are collected), not one sentence per day.
function clashGroups(flags: ScheduleFlag[]): { relatedId: string; days: DayKey[] }[] {
  const byRelated = new Map<string, Set<DayKey>>();
  flags.forEach((f) => {
    if (f.kind !== "shared_carer_overlap") return;
    const key = f.related_client_id ?? "";
    const set = byRelated.get(key) ?? new Set<DayKey>();
    if (f.day) set.add(f.day);
    byRelated.set(key, set);
  });
  return [...byRelated.entries()].map(([relatedId, days]) => ({ relatedId, days: DAYS.filter((d) => days.has(d)) }));
}
const daysText = (days: DayKey[]) => days.map((d) => DAY_SHORT[d]).join(", ");

interface ClashItem {
  flag: ScheduleFlag;
  day: DayKey;
  ownName: string;
  otherName: string;
  ownClientId: string;
  otherClientId?: string;
  own?: ScheduleVisit; // the visits as they are in the schedules now (undefined: could not be found)
  other?: ScheduleVisit;
}

interface VisitEdit {
  clientId: string;
  visitId: string;
  day: DayKey;
  start: string;
  duration_min: number;
  // undefined: a deliberate change of the usual time, so any suggestion on that visit-day is cleared.
  // An object sets the suggestion (the caller passes the unchanged start); null clears it.
  suggestion?: { start: string; reason: string } | null;
}

// Start and end as typed -> a length in minutes, or why it cannot be used.
function spanOf(start: string, end: string): { s: number; e: number; len: number } | { error: string } {
  if (!start || !end) return { error: "Enter a start and an end time." };
  const s = toMin(start);
  const e = toMin(end);
  if (!(e > s)) return { error: "The end must be after the start, on the same day." };
  return { s, e, len: e - s };
}

function lengthWarning(from: number, to: number): string | null {
  return from === to ? null : `Length changes from ${from} to ${to} min. This changes the care time the client receives – check it matches their care plan before saving.`;
}

// Change one end of a visit. With "keep length" on (and a usable current span) the other end moves by
// the same amount; a result outside 00:00-23:59 is refused rather than wrapped.
function editEnds(start: string, end: string, field: "start" | "end", value: string, keep: boolean): { start: string; end: string } | { error: string } {
  const next = field === "start" ? { start: value, end } : { start, end: value };
  const prev = spanOf(start, end);
  if (!keep || !value || "error" in prev) return next;
  const delta = toMin(value) - toMin(field === "start" ? start : end);
  const other = toMin(field === "start" ? end : start) + delta;
  if (other < 0 || other > 1439) return { error: "That would move the other end past midnight. Turn off \"Keep length\" to change the times separately." };
  return field === "start" ? { start: value, end: fromMin(other) } : { start: fromMin(other), end: value };
}

function KeepLength({ checked, onChange }: { checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label className="mt-2 flex items-center gap-2 text-xs text-muted">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      Keep length (changing one time moves the other)
    </label>
  );
}

function TimeRow({ label, name, type, start, end, onChange, readOnly, original }: {
  label: string;
  name: string;
  type: string;
  start: string;
  end: string;
  onChange: (start: string, end: string) => void;
  readOnly?: boolean;
  original?: number; // the visit's current length, for the length warning
}) {
  const [keep, setKeep] = useState(true);
  const [rangeError, setRangeError] = useState<string | null>(null);
  const edit = (field: "start" | "end", value: string) => {
    const r = editEnds(start, end, field, value, keep);
    if ("error" in r) { setRangeError(r.error); return; }
    setRangeError(null);
    onChange(r.start, r.end);
  };
  const span = spanOf(start, end);
  const warn = !readOnly && !("error" in span) && original != null ? lengthWarning(original, span.len) : null;
  return (
    <div className="rounded-lg border border-line p-2.5 text-sm">
      <p><span className="text-muted">{label}: </span><span className="font-semibold">{name}</span> – {type}</p>
      {readOnly ? (
        <p className="mt-1 text-muted">{start}–{end} (not found in the schedules, so it cannot be edited here)</p>
      ) : (
        <>
          <div className="mt-1.5 grid grid-cols-1 gap-2 sm:grid-cols-2">
            <label className="block text-xs text-muted">
              Start
              <input type="time" required aria-label={`${label} start time`} className={`${inputCls} mt-0.5 w-full`} value={start} onChange={(e) => edit("start", e.target.value)} />
            </label>
            <label className="block text-xs text-muted">
              End
              <input type="time" required aria-label={`${label} end time`} className={`${inputCls} mt-0.5 w-full`} value={end} onChange={(e) => edit("end", e.target.value)} />
            </label>
          </div>
          <KeepLength checked={keep} onChange={(v) => { setKeep(v); setRangeError(null); }} />
          {rangeError && <p className="mt-1 text-xs text-bad" role="alert">{rangeError}</p>}
          {"error" in span && <p className="mt-1 text-xs text-bad" role="alert">{span.error}</p>}
          {warn && <p className="mt-1 text-xs text-warn">{warn}</p>}
        </>
      )}
    </div>
  );
}

type Span = { s: number; e: number; len: number } | { error: string };

// A small timeline of the two visits, redrawn from the values being edited. Plain divs; theme colours.
function ClashTimeline({ a, b, aType, bType, gap }: { a: Span; b: Span; aType: string; bType: string; gap: number }) {
  if ("error" in a || "error" in b) return null;
  const lo = Math.max(0, Math.floor((Math.min(a.s, b.s) - 30) / 30) * 30);
  const hi = Math.min(1440, Math.ceil((Math.max(a.e, b.e) + 30) / 30) * 30);
  const range = hi - lo;
  const pct = (m: number) => `${((Math.min(hi, Math.max(lo, m)) - lo) / range) * 100}%`;
  const wid = (from: number, to: number) => `${((Math.min(hi, Math.max(lo, to)) - Math.min(hi, Math.max(lo, from))) / range) * 100}%`;
  const step = range / 30 > 10 ? 60 : 30;
  const ticks: number[] = [];
  for (let m = Math.ceil(lo / step) * step; m <= hi; m += step) ticks.push(m);
  const overlap = Math.min(a.e, b.e) - Math.max(a.s, b.s);
  const first = a.s <= b.s ? "a" : "b";
  const firstEnd = first === "a" ? a.e : b.e;
  const summary = `This visit ${fromMin(a.s)} to ${fromMin(a.e)}, other client ${fromMin(b.s)} to ${fromMin(b.e)}. ${
    overlap > 0 ? `They overlap by ${overlap} minutes.` : `${-overlap} minutes between them; about ${gap} needed.`}`;
  const rows = [
    { key: "a", label: "This visit", span: a, type: aType, top: 0 },
    { key: "b", label: "Other client", span: b, type: bType, top: 26 },
  ];
  return (
    <div className="mb-3" role="img" aria-label={summary}>
      <div className="relative h-[52px]">
        {rows.map((r) => (
          <div key={r.key} className="absolute h-6" style={{ top: r.top, left: 0, right: 0 }}>
            <div
              className="absolute h-6 overflow-hidden whitespace-nowrap rounded border px-1 text-[11px] leading-[22px]"
              style={{ left: pct(r.span.s), width: wid(r.span.s, r.span.e), ...typeStyle(typeKey(r.type)) }}
            >
              {r.label}
            </div>
            {first === r.key && (
              <div
                className="absolute h-6 rounded border border-dashed border-muted"
                style={{
                  left: pct(firstEnd), width: wid(firstEnd, firstEnd + gap),
                  backgroundImage: "repeating-linear-gradient(45deg, transparent 0 3px, var(--color-muted) 3px 4px)",
                  opacity: 0.55,
                }}
              />
            )}
          </div>
        ))}
        {overlap > 0 && (
          <div
            className="pointer-events-none absolute top-0 h-[52px] rounded border-2 border-warn"
            style={{ left: pct(Math.max(a.s, b.s)), width: wid(Math.max(a.s, b.s), Math.min(a.e, b.e)), background: "color-mix(in srgb, var(--color-warn) 25%, transparent)" }}
          />
        )}
      </div>
      <div className="relative mt-0.5 h-4 border-t border-line text-[10px] text-muted" aria-hidden>
        {ticks.map((m) => (
          <span key={m} className="absolute -translate-x-1/2" style={{ left: pct(m) }}>{fromMin(m === 1440 ? 1439 : m)}</span>
        ))}
      </div>
      <p className="text-[11px] text-muted" aria-hidden>
        Hatched: about {gap} min of travel{overlap > 0 ? <> · <span className="text-warn">outlined: overlap</span></> : null}
      </p>
    </div>
  );
}

// What the coordinator needs to check a proposed time (advisory: it never blocks a save).
interface TimeCheckCtx {
  schedules: Record<string, ClientSchedule | undefined>;
  links?: CarerLink[]; // undefined: the service is older and sends no carer links
  nameOf: (id: string | undefined) => string;
  learned?: LearnedTimes; // real travel between clients, learned from visit times
}

function TimeCheck({ ctx, proposed, others, hide }: { ctx: TimeCheckCtx; proposed: ProposedTime; others?: ProposedTime[]; hide?: { clientId?: string; visitId?: string } }) {
  const found = timeConflicts({ proposed, schedules: ctx.schedules, links: ctx.links, others, learned: ctx.learned }).filter((c) => !(hide && c.clientId === hide.clientId && c.visit.id === hide.visitId)); // visit ids are only unique within one client
  const start = toMin(proposed.start);
  const lines = found.map((c, i) => {
    const v = c.visit;
    const what = `${v.booking_type} ${v.start}–${endTime(v.start, v.duration_min)}`;
    if (c.kind === "own") return <li key={i}>Overlaps this client&apos;s own {what}{c.overlapMin ? ` by ${c.overlapMin} min` : ""}</li>;
    const name = ctx.nameOf(c.clientId);
    const evidence = `same carer on ${c.sharedDates} ${DAY_LABELS[proposed.day]}s`;
    if (c.gapMin == null) return <li key={i}>Would overlap {name}&apos;s {what} by {c.overlapMin} min ({evidence})</li>;
    const after = start >= toMin(v.start);
    return <li key={i}>Only {c.gapMin} min {after ? "after" : "before"} {name}&apos;s {what} (about {c.neededMin} min needed, {c.neededSource}; {evidence})</li>;
  });
  return (
    <div className="mt-2 text-xs" aria-live="polite">
      {lines.length > 0 && <ul className="list-disc space-y-0.5 pl-4 text-warn">{lines}</ul>}
      {lines.length === 0 && ctx.links && <p className="text-muted">No other clashes with clients who share this carer on {DAY_LABELS[proposed.day]}.</p>}
      {!ctx.links && <p className="mt-1 text-muted">Re-run Learn schedules to also check clients who share a carer.</p>}
    </div>
  );
}

function ClashSection({ item, first, onApply, check }: { item: ClashItem; first: boolean; onApply: (edits: VisitEdit[]) => void; check: TimeCheckCtx }) {
  const f = item.flag;
  const own = item.own;
  const other = item.other;
  const [oS, setOS] = useState(own?.start ?? f.start ?? "");
  const [oE, setOE] = useState(own ? endTime(own.start, own.duration_min) : f.start && f.duration_min != null ? endTime(f.start, f.duration_min) : "");
  const [rS, setRS] = useState(other?.start ?? f.related_start ?? "");
  const [rE, setRE] = useState(other ? endTime(other.start, other.duration_min) : f.related_start && f.related_duration_min != null ? endTime(f.related_start, f.related_duration_min) : "");
  const a = spanOf(oS, oE);
  const b = spanOf(rS, rE);
  const hasDistance = f.travel_min_car != null;
  // The allowance depends on which visit comes first (learned travel is directional).
  const ownId = item.ownClientId;
  const otherId = item.otherClientId ?? f.related_client_id ?? "";
  const tripFor = (firstId: string, nextId: string) => travelAllowance(firstId, nextId, f, check.learned);
  const ownFirst = !("error" in a) && !("error" in b) ? a.s <= b.s : true;
  const trip = ownFirst ? tripFor(ownId, otherId) : tripFor(otherId, ownId);
  const gapNeeded = trip.minutes;

  // Quick fills keep each row's current length and leave the allowance between the visits.
  const fills: { key: string; label: string; apply: () => void }[] = [];
  if (!("error" in a) && !("error" in b)) {
    const place = (side: "this" | "other", dir: "later" | "earlier") => {
      const mover = side === "this" ? a : b;
      const fixed = side === "this" ? b : a;
      // later: the other visit comes first, then the mover; earlier: the mover comes first.
      const moverId = side === "this" ? ownId : otherId;
      const fixedId = side === "this" ? otherId : ownId;
      const need = dir === "later" ? tripFor(fixedId, moverId).minutes : tripFor(moverId, fixedId).minutes;
      const start = dir === "later" ? fixed.e + need : fixed.s - need - mover.len;
      const end = start + mover.len;
      if (start < 0 || end > 1439) return;
      const name = side === "this" ? "This visit" : item.otherName;
      fills.push({
        key: `${side}-${dir}`,
        label: `${name} ${dir} ${fromMin(start)}`,
        apply: () => {
          if (side === "this") { setOS(fromMin(start)); setOE(fromMin(end)); }
          else { setRS(fromMin(start)); setRE(fromMin(end)); }
        },
      });
    };
    place("this", "later");
    place("this", "earlier");
    if (other) {
      place("other", "later");
      place("other", "earlier");
    }
  }

  let status: { text: string; tone: "warn" | "ok" } | null = null;
  if (!("error" in a) && !("error" in b)) {
    const overlap = Math.min(a.e, b.e) - Math.max(a.s, b.s);
    if (overlap > 0) status = { text: `Still overlaps by ${overlap} min`, tone: "warn" };
    else {
      const gap = Math.max(a.s, b.s) - (a.s < b.s ? a.e : b.e);
      status = gap < gapNeeded
        ? { text: `Clear, but only ${gap} min between the visits – about ${gapNeeded} min needed (${trip.label})`, tone: "warn" }
        : { text: `Clear: ${gap} min between the visits (about ${gapNeeded} min needed, ${trip.label})`, tone: "ok" };
    }
  }

  const edits: VisitEdit[] = [];
  if (own && !("error" in a) && (oS !== own.start || a.len !== own.duration_min)) edits.push({ clientId: item.ownClientId, visitId: own.id, day: item.day, start: oS, duration_min: a.len });
  if (other && item.otherClientId && !("error" in b) && (rS !== other.start || b.len !== other.duration_min)) edits.push({ clientId: item.otherClientId, visitId: other.id, day: item.day, start: rS, duration_min: b.len });
  const invalid = (!!own && "error" in a) || (!!other && "error" in b);

  return (
    <section className={first ? "" : "mt-5 border-t border-line pt-4"}>
      <h3 className="text-base">Shared-carer clash · {DAY_LABELS[item.day]}</h3>
      <p className="mb-2 text-xs text-muted">
        Overlap {f.overlap_min} min{f.shared_dates != null ? ` · same carer on ${f.shared_dates} dates in the bookings` : ""}
      </p>
      <p className="mb-2 text-xs text-muted">
        {trip.source === "learned" && `Travel between these clients: ${trip.minutes} min, ${trip.label}. `}
        {hasDistance
          ? `About ${f.distance_km} km apart (straight line) · roughly ${f.travel_min_car} min by car${f.travel_min_foot != null ? `, ${f.travel_min_foot} min on foot` : ""}`
          : `Distance unknown – no location for one of the clients; assuming ${CLASH_GAP_MIN} minutes to get between them.`}
      </p>
      <ClashTimeline a={a} b={b} aType={f.booking_type ?? ""} bType={f.related_booking_type ?? ""} gap={gapNeeded} />
      <div className="space-y-2">
        <TimeRow label="This visit" name={item.ownName} type={f.booking_type ?? "visit"} start={oS} end={oE} onChange={(s, e) => { setOS(s); setOE(e); }} readOnly={!own} original={own?.duration_min} />
        <TimeRow label="Other client" name={item.otherName} type={f.related_booking_type ?? "visit"} start={rS} end={rE} onChange={(s, e) => { setRS(s); setRE(e); }} readOnly={!other} original={other?.duration_min} />
      </div>
      {own && !("error" in a) && <TimeCheck ctx={check} proposed={{ clientId: item.ownClientId, visitId: own.id, day: item.day, start: oS, duration_min: a.len }}
        others={other && item.otherClientId && !("error" in b) ? [{ clientId: item.otherClientId, visitId: other.id, day: item.day, start: rS, duration_min: b.len }] : []} hide={{ clientId: item.otherClientId, visitId: other?.id }} />}
      {other && item.otherClientId && !("error" in b) && <TimeCheck ctx={check} proposed={{ clientId: item.otherClientId, visitId: other.id, day: item.day, start: rS, duration_min: b.len }}
        others={own && !("error" in a) ? [{ clientId: item.ownClientId, visitId: own.id, day: item.day, start: oS, duration_min: a.len }] : []} hide={{ clientId: item.ownClientId, visitId: own?.id }} />}
      {fills.length > 0 && (
        <div className="mt-3">
          <p className="mb-1 text-xs text-muted">Quick fill (sets the times above; nothing is saved yet)</p>
          <div className="flex flex-wrap gap-1.5">
            {fills.map((o) => <Button key={o.key} className="!h-7 !px-2" onClick={o.apply}>{o.label}</Button>)}
          </div>
        </div>
      )}
      {status && <p className={`mt-3 text-sm font-semibold ${status.tone === "ok" ? "text-ok" : "text-warn"}`} aria-live="polite">{status.text}</p>}
      <div className="mt-3 flex gap-2">
        <Button variant="primary" disabled={edits.length === 0 || invalid} onClick={() => onApply(edits)}>Save changes</Button>
      </div>
    </section>
  );
}

function ClashDialog({ items, onApply, onClose, check }: {
  check: TimeCheckCtx;
  items: ClashItem[];
  onApply: (edits: VisitEdit[]) => void;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (dialog.current && !dialog.current.open) dialog.current.showModal();
  }, []);
  return (
    <dialog
      ref={dialog}
      aria-label="Shared-carer clash details"
      className="m-auto w-[min(30rem,calc(100vw-2rem))] rounded-xl border border-line bg-surface p-0 text-ink shadow-2xl backdrop:bg-black/40"
      onCancel={(event) => { event.preventDefault(); onClose(); }}
      onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}
    >
      <div className="max-h-[80vh] overflow-auto p-5">
        {items.map((it, i) => (
          <ClashSection key={`${it.flag.related_client_id}-${i}`} item={it} first={i === 0} onApply={onApply} check={check} />
        ))}
        <p className="mt-4 text-xs text-muted">
          {check.learned?.pair_travel?.length ? "Where the carers' own visit times show the trip between two clients, that is used (at least 3 minutes). " : ""}
          {items.length > 0 && items.every((it) => it.flag.travel_min_car != null)
            ? "Travel times are rough estimates from the clients' locations (not road routing), with at least 5 minutes allowed. "
            : `Where a distance is unknown, ${CLASH_GAP_MIN} minutes is assumed to get between the two clients. `}
          Nothing changes until you save.
        </p>
        <div className="mt-4">
          <Button onClick={onClose}>Close</Button>
        </div>
      </div>
    </dialog>
  );
}

function FixReviewDialog({ fixes, nameOf, onApply, onClose }: {
  fixes: ClashFix[];
  nameOf: (id: string | undefined) => string;
  onApply: (picked: ClashFix[]) => void;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (dialog.current && !dialog.current.open) dialog.current.showModal();
  }, []);
  const clean = (f: ClashFix) => f.selectable && f.warnings.length === 0;
  const [checked, setChecked] = useState<Set<string>>(() => new Set(fixes.filter(clean).map((f) => f.key)));
  const picked = fixes.filter((f) => f.selectable && checked.has(f.key));
  const selectable = fixes.filter((f) => f.selectable); // "Apply all" includes fixes with warnings; Undo is there
  const toggle = (key: string) => setChecked((c) => {
    const n = new Set(c);
    if (n.has(key)) n.delete(key); else n.add(key);
    return n;
  });
  return (
    <dialog
      ref={dialog}
      aria-label="Suggested clash fixes"
      className="m-auto w-[min(40rem,calc(100vw-2rem))] rounded-xl border border-line bg-surface p-0 text-ink shadow-2xl backdrop:bg-black/40"
      onCancel={(event) => { event.preventDefault(); onClose(); }}
      onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}
    >
      <div className="max-h-[80vh] overflow-auto p-5">
        <h2 className="text-base font-semibold">Suggested fixes for clashes</h2>
        <p className="mt-1 text-xs text-muted">The visit that starts first keeps its time. The other moves to start after it ends, plus the travel allowance.</p>
        <ul className="mt-3 space-y-2">
          {fixes.map((f) => (
            <li key={f.key} className="rounded-lg border border-line p-2.5 text-sm">
              <label className="flex items-start gap-2">
                <input type="checkbox" className="mt-1" disabled={!f.selectable} checked={f.selectable && checked.has(f.key)} onChange={() => toggle(f.key)} />
                <span className="min-w-0">
                  <span className="block font-semibold">
                    {DAY_LABELS[f.day]} · {nameOf(f.move.clientId)} {f.move.booking_type} {f.selectable ? `from ${f.move.from} to ${f.move.to}` : `at ${f.move.from}`}
                  </span>
                  {f.selectable && <span className="block text-muted">{f.reason}</span>}
                  {f.warnings.map((w) => (
                    <span key={w} className="block text-warn">{w}</span>
                  ))}
                </span>
              </label>
            </li>
          ))}
        </ul>
        <p className="mt-3 text-xs text-muted">Nothing changes until you apply. You can undo it straight after.</p>
        <div className="mt-4 flex flex-wrap gap-2">
          <Button variant="primary" disabled={selectable.length === 0} onClick={() => onApply(selectable)}>
            Apply all ({selectable.length})
          </Button>
          <Button disabled={picked.length === 0} onClick={() => onApply(picked)}>
            Apply selected ({picked.length})
          </Button>
          <Button onClick={() => setChecked(new Set(fixes.filter(clean).map((f) => f.key)))}>Select all without warnings</Button>
          <Button onClick={onClose}>Close</Button>
        </div>
      </div>
    </dialog>
  );
}

function RestoreDialog({ candidates, nameOf, onApply, onClose }: {
  candidates: RestoreCandidate[];
  nameOf: (id: string | undefined) => string;
  onApply: (picked: RestoreCandidate[]) => void;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (dialog.current && !dialog.current.open) dialog.current.showModal();
  }, []);
  const keyOf = (c: RestoreCandidate) => `${c.clientId}|${c.visitId}|${c.day}`;
  const [checked, setChecked] = useState<Set<string>>(() => new Set()); // nothing is pre-ticked
  const picked = candidates.filter((c) => checked.has(keyOf(c)));
  const toggle = (key: string) => setChecked((c) => {
    const n = new Set(c);
    if (n.has(key)) n.delete(key); else n.add(key);
    return n;
  });
  return (
    <dialog
      ref={dialog}
      aria-label="Restore usual times"
      className="m-auto w-[min(40rem,calc(100vw-2rem))] rounded-xl border border-line bg-surface p-0 text-ink shadow-2xl backdrop:bg-black/40"
      onCancel={(event) => { event.preventDefault(); onClose(); }}
      onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}
    >
      <div className="max-h-[80vh] overflow-auto p-5">
        <h2 className="text-base font-semibold">Restore usual times ({candidates.length})</h2>
        <p className="mt-1 text-xs text-muted">These visits are at a time that was never seen in the bookings for that weekday and visit type, possibly from an earlier clash fix. Tick the ones to put back to the most frequent observed time. The current time is kept as a suggestion, so you can switch back.</p>
        <ul className="mt-3 space-y-2">
          {candidates.map((c) => (
            <li key={keyOf(c)} className="rounded-lg border border-line p-2.5 text-sm">
              <label className="flex items-start gap-2">
                <input type="checkbox" className="mt-1" checked={checked.has(keyOf(c))} onChange={() => toggle(keyOf(c))} />
                <span className="min-w-0">
                  <span className="block font-semibold">{DAY_LABELS[c.day]} · {nameOf(c.clientId)} {c.booking_type}</span>
                  <span className="block text-muted">Now {c.current} · most often booked at {c.observed} ({c.observedWeeks} week{c.observedWeeks === 1 ? "" : "s"}) · {Math.abs(c.diffMin)} min {c.diffMin < 0 ? "earlier" : "later"}</span>
                </span>
              </label>
            </li>
          ))}
        </ul>
        <div className="mt-4 flex flex-wrap gap-2">
          <Button variant="primary" disabled={picked.length === 0} onClick={() => onApply(picked)}>Restore selected ({picked.length})</Button>
          <Button onClick={() => setChecked(new Set(candidates.map(keyOf)))}>Select all</Button>
          <Button onClick={onClose}>Close</Button>
        </div>
      </div>
    </dialog>
  );
}

const shortDate = (iso: string) => {
  const [, m, d] = iso.split("-");
  return `${d}/${m}`;
};

function changeSentence(f: ScheduleFlag): string {
  if (!f.change || !f.to_start) return f.detail;
  const week = f.week ? shortDate(f.week) : "";
  if (f.change === "moved" && f.from_start && week) return `Usually ${f.from_start}. Booked at ${f.to_start} from the week of ${week}.`;
  if (f.change === "one_week" && f.from_start && week) return `Booked at ${f.to_start} instead of ${f.from_start} in the week of ${week} only – a one-off or a new time?`;
  if (f.change === "variation") return `${f.to_start} was also used on some weeks, never alongside the usual visit – kept as a time variation.`;
  return f.detail;
}

function TimeChangeDialog({ day, visit, flags, observed, onUse, onClose }: {
  day: DayKey;
  visit: ScheduleVisit;
  flags: ScheduleFlag[];
  observed: ObservedStartTime[];
  onUse: (start: string) => void;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (dialog.current && !dialog.current.open) dialog.current.showModal();
  }, []);
  return (
    <dialog
      ref={dialog}
      aria-label="Time change details"
      className="m-auto w-[min(28rem,calc(100vw-2rem))] rounded-xl border border-line bg-surface p-0 text-ink shadow-2xl backdrop:bg-black/40"
      onCancel={(event) => { event.preventDefault(); onClose(); }}
      onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}
    >
      <div className="max-h-[80vh] overflow-auto p-5">
        <h3 className="text-base">{DAY_LABELS[day]} {visit.booking_type} · time changed</h3>
        <div className="my-2 space-y-1 text-sm">
          {flags.map((f, i) => <p key={i}>{changeSentence(f)}</p>)}
        </div>
        <p className="text-sm"><span className="text-muted">In the schedule now: </span><span className="font-semibold">{visit.start}–{endTime(visit.start, visit.duration_min)}</span> ({lengthText(visit.duration_min)})</p>
        {observed.length > 0 && (
          <div className="mt-3">
            <p className="mb-1 text-xs font-semibold text-muted">Times seen in the bookings</p>
            <ul className="space-y-2">
              {observed.map((o) => (
                <li key={o.start} className="flex items-center justify-between gap-2 text-sm">
                  <span>
                    <span className="font-semibold">{o.start}</span>
                    <span className="block text-xs text-muted">Weeks starting {o.weeks.map(shortDate).join(", ")}</span>
                  </span>
                  <Button className="!h-7 !px-2" onClick={() => onUse(o.start)}>Use {o.start}</Button>
                </li>
              ))}
            </ul>
          </div>
        )}
        <p className="mt-3 text-xs text-muted">Nothing changes until you save a time.</p>
        <div className="mt-4 flex gap-2">
          <Button onClick={onClose}>Keep current time</Button>
          <Button onClick={onClose}>Close</Button>
        </div>
      </div>
    </dialog>
  );
}

interface Picked {
  file: File;
  info: BookingsInfo;
}

function FilePicker({
  id,
  title,
  hint,
  multiple,
  accept = ".csv,text/csv",
  onFiles,
}: {
  id: string;
  title: string;
  hint: string;
  multiple?: boolean;
  accept?: string;
  onFiles: (f: File[]) => void;
}) {
  const [over, setOver] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  return (
    <div
      onDragOver={(e) => {
        e.preventDefault();
        setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        setOver(false);
        const fs = [...e.dataTransfer.files];
        if (fs.length) onFiles(multiple ? fs : fs.slice(0, 1));
      }}
      className={`rounded-xl border border-dashed px-4 py-3.5 ${over ? "border-brand bg-brand-soft" : "border-[#cbd5e1] bg-surface"}`}
    >
      <label htmlFor={id} className="block text-sm font-semibold">
        {title}
      </label>
      <p className="mb-2 text-xs text-muted">{hint}</p>
      <input
        ref={input}
        id={id}
        type="file"
        accept={accept}
        multiple={multiple}
        className="sr-only"
        onChange={(e) => {
          const fs = [...(e.target.files ?? [])];
          if (fs.length) onFiles(fs);
          e.target.value = "";
        }}
      />
      <div className="flex items-center gap-2">
        <Button onClick={() => input.current?.click()}>
          <IconUpload aria-hidden className="h-4 w-4 text-muted" />
          {multiple ? "Add files" : "Choose file"}
        </Button>
        <span className="text-xs text-muted">or drop {multiple ? "them" : "it"} here</span>
      </div>
    </div>
  );
}

const dateList = (dates: string[]) => dates.map(niceDate).join(", ");

function VisitCard({ v, day, weeksNote, recentNote, onEdit, clash, onClash, timeChanged, onTimeChange, onMakeUsual, onClearSuggestion }: { v: ScheduleVisit; day: DayKey; weeksNote?: string; recentNote?: boolean; onEdit: (button: HTMLButtonElement) => void; clash?: boolean; onClash?: (button: HTMLButtonElement) => void; timeChanged?: boolean; onTimeChange?: (button: HTMLButtonElement) => void; onMakeUsual?: () => void; onClearSuggestion?: () => void }) {
  const k = typeKey(v.booking_type);
  const label = TYPES.find((t) => t.key === k)?.label ?? v.booking_type;
  return (
    <div className="space-y-0.5">
    <button
      type="button"
      className={`block w-full select-none rounded-lg border px-2 py-1.5 text-left text-xs leading-[15px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand${clash ? " ring-2 ring-warn" : ""}`}
      style={typeStyle(k)}
      title="Double-click to edit this day’s time"
      aria-label={`Edit ${v.booking_type} at ${v.start} for ${lengthText(v.duration_min)}`}
      onDoubleClick={(event) => onEdit(event.currentTarget)}
      onClick={(event) => { if (event.detail === 0) onEdit(event.currentTarget); }}
    >
      <span className="flex items-center justify-between gap-1">
        <span className="font-semibold">
          {v.start}–{endTime(v.start, v.duration_min)}
        </span>
        {v.carers_needed > 1 && (
          <span className="flex items-center">
            <IconDoubleUp aria-hidden className="h-3 w-3" />
            <span className="font-semibold">{v.carers_needed}</span>
            <span className="sr-only"> carers needed</span>
          </span>
        )}
      </span>
      <span className="block truncate">
        {label} · {lengthText(v.duration_min)}
      </span>
      {v.repeat === "weekly" ? (
        <span className="mt-0.5 inline-block rounded-full bg-white/70 px-1.5">every week</span>
      ) : (
        <span className="mt-0.5 block rounded-md bg-white/70 px-1.5" title={nextFortnightDates(v, 4, day).length ? `Happens on: ${dateList(nextFortnightDates(v, 4, day))}` : undefined}>
          every other week{nextFortnightDates(v, 2, day).length > 0 && ` · next: ${dateList(nextFortnightDates(v, 2, day))}`}
        </span>
      )}
    </button>
    {recentNote && (
      <span title="Regular in the last 4 weeks only, so it may be new – check it is right" className="flex w-full items-center justify-center rounded-md border border-line bg-surface px-1.5 py-0.5 text-xs font-semibold text-muted">
        New in the last 4 weeks
      </span>
    )}
    {weeksNote && (
      <span title={weeksNote} className="flex w-full items-center justify-center gap-1 rounded-md border border-warn bg-warn-soft px-1.5 py-0.5 text-xs font-semibold text-warn">
        <IconWarning aria-hidden className="h-3 w-3" />
        Check weeks
      </span>
    )}
    {clash && onClash && (
      <button
        type="button"
        aria-label="Show clash details"
        className="flex w-full items-center justify-center gap-1 rounded-md border border-warn bg-warn-soft px-1.5 py-0.5 text-xs font-semibold text-warn focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand"
        onDoubleClick={(event) => event.stopPropagation()}
        onClick={(event) => { event.stopPropagation(); onClash(event.currentTarget); }}
      >
        <IconWarning aria-hidden className="h-3 w-3" />
        {v.suggested_start ? "Clash · fix suggested" : "Clash"}
      </button>
    )}
    {v.suggested_start && (
      <div title={v.suggested_reason ?? undefined} className="space-y-1 rounded-md border border-ok bg-ok-soft px-1.5 py-1 text-xs text-ok">
        <span className="block font-semibold">usual {v.start} · {v.suggested_reason?.startsWith("Previous") ? "previous time" : "clash fix suggests"} {v.suggested_start}</span>
        <span className="flex flex-wrap gap-x-2">
          {onMakeUsual && <button type="button" className="underline focus-visible:outline-2 focus-visible:outline-brand" onClick={onMakeUsual}>Make this the usual time</button>}
          {onClearSuggestion && <button type="button" className="underline focus-visible:outline-2 focus-visible:outline-brand" onClick={onClearSuggestion}>Clear suggestion</button>}
        </span>
      </div>
    )}
    {timeChanged && onTimeChange && (
      <button
        type="button"
        aria-label="Show time change details"
        className="flex w-full items-center justify-center gap-1 rounded-md border border-brand bg-brand-soft px-1.5 py-0.5 text-xs font-semibold text-brand-strong focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand"
        onDoubleClick={(event) => event.stopPropagation()}
        onClick={(event) => { event.stopPropagation(); onTimeChange(event.currentTarget); }}
      >
        <IconChanged aria-hidden className="h-3 w-3" />
        Time changed
      </button>
    )}
    </div>
  );
}

function EditVisitTime({ clientId, check, visit, day, initialStart, note, onSave, onSwitchWeek, onClose }: {
  clientId: string;
  check: TimeCheckCtx;
  visit: ScheduleVisit;
  day: DayKey;
  initialStart?: string; // pre-filled but not saved until the coordinator presses Save
  note?: string;
  onSave: (start: string, duration_min: number) => void;
  onSwitchWeek: () => void;
  onClose: () => void;
}) {
  // A native modal dialog: centred, with a dimmed backdrop, focus kept inside, Escape closes it.
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (dialog.current && !dialog.current.open) dialog.current.showModal();
  }, []);
  const [start, setStart] = useState(initialStart ?? visit.start);
  const [end, setEnd] = useState(endTime(initialStart ?? visit.start, visit.duration_min));
  const [keep, setKeep] = useState(true);
  const [rangeError, setRangeError] = useState<string | null>(null);
  const edit = (field: "start" | "end", value: string) => {
    const r = editEnds(start, end, field, value, keep);
    if ("error" in r) { setRangeError(r.error); return; }
    setRangeError(null);
    setStart(r.start);
    setEnd(r.end);
  };
  const span = spanOf(start, end);
  const warn = "error" in span ? null : lengthWarning(visit.duration_min, span.len);
  return (
    <dialog
      ref={dialog}
      aria-label="Edit visit time"
      className="m-auto w-[min(24rem,calc(100vw-2rem))] rounded-xl border border-line bg-surface p-0 text-ink shadow-2xl backdrop:bg-black/40"
      onCancel={(event) => { event.preventDefault(); onClose(); }}
      onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}
    >
      <form className="p-5" onSubmit={(event) => {
        event.preventDefault();
        if (!("error" in span)) onSave(start, span.len);
      }}>
        <h3 className="text-base">Edit visit time</h3>
        <p className="my-2 text-sm text-muted">{DAY_LABELS[day]} · {visit.booking_type} · {lengthText(visit.duration_min)}</p>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 sm:gap-3">
          <label className="block text-sm font-semibold">
            Start
            <input autoFocus required name="start" type="time" className={`${inputCls} mt-1 w-full`} value={start} onChange={(e) => edit("start", e.target.value)} />
          </label>
          <label className="block text-sm font-semibold">
            End
            <input required name="end" type="time" className={`${inputCls} mt-1 w-full`} value={end} onChange={(e) => edit("end", e.target.value)} />
          </label>
        </div>
        <KeepLength checked={keep} onChange={(v) => { setKeep(v); setRangeError(null); }} />
        {!("error" in span) && <TimeCheck ctx={check} proposed={{ clientId, visitId: visit.id, day, start, duration_min: span.len }} />}
        {rangeError && <p className="mt-2 text-xs text-bad" role="alert">{rangeError}</p>}
        {"error" in span && <p className="mt-2 text-xs text-bad" role="alert">{span.error}</p>}
        {warn && <p className="mt-2 text-xs text-warn">{warn}</p>}
        {note && <p className="mt-2 text-xs text-muted">{note}</p>}
        {visit.repeat === "fortnightly" && (
          <div className="mt-3 rounded-lg bg-hover px-3 py-2 text-xs">
            <p>
              Every other week · next: <span className="font-semibold">{dateList(nextFortnightDates(visit, 4, day)) || "unknown"}</span>
            </p>
            <p className="mt-0.5 text-muted">Wrong week? Switching moves every day of this visit to the other week and confirms the schedule. Switch again to undo.</p>
            <Button className="mt-1.5 !h-7 !px-2" onClick={onSwitchWeek}>Switch week</Button>
          </div>
        )}
        <div className="mt-4 flex gap-2">
          <Button type="submit" variant="primary" disabled={"error" in span}>Save time</Button>
          <Button onClick={onClose}>Cancel</Button>
        </div>
      </form>
    </dialog>
  );
}

function DayChips({ value, onChange }: { value: DayKey[]; onChange: (d: DayKey[]) => void }) {
  return (
    <fieldset>
      <legend className="mb-1 text-sm font-semibold">Days</legend>
      <div className="flex flex-wrap gap-1.5">
        {DAYS.map((d) => {
          const on = value.includes(d);
          return (
            <label
              key={d}
              className={`inline-flex h-8 cursor-pointer items-center rounded-md border px-2.5 text-sm has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-brand ${
                on ? "border-brand bg-brand-soft font-semibold text-brand-strong" : "border-line bg-surface hover:bg-hover"
              }`}
            >
              <input type="checkbox" className="sr-only" checked={on} onChange={() => onChange(on ? value.filter((x) => x !== d) : DAYS.filter((x) => x === d || value.includes(x)))} />
              <span aria-hidden>{on ? "✓ " : ""}</span>
              {DAY_SHORT[d]}
              <span className="sr-only"> ({DAY_LABELS[d]})</span>
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}

function ObservedTimes({ schedule }: { schedule: ClientSchedule | undefined }) {
  const rows = shiftedStartTimes(schedule?.observed_start_times);
  if (!rows.length) return null;
  return (
    <details className="my-3 rounded-lg border border-line p-3 text-xs">
      <summary className="cursor-pointer font-semibold">Observed start times</summary>
      <p className="my-2 text-muted">Bookings used different times for these weekday visits. Check the weeks below, then edit the selected start if needed. The confirmed start in the weekly pattern is used in drafts.</p>
      <ul className="space-y-2">
        {rows.map((row) => (
          <li key={JSON.stringify([row.day, row.booking_type, row.start])}>
            <span className="font-semibold">{DAY_LABELS[row.day]} · {row.booking_type} · {row.start}</span>
            <span className="block text-muted">Weeks starting {row.weeks.map((week) => week.split("-").reverse().join("/")).join(", ")}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}

function EditDrawer({
  clientId,
  clientRef,
  initial,
  learnedWeeks,
  onSave,
  onClose,
}: {
  clientId: string;
  clientRef: string;
  initial: ClientSchedule | undefined;
  learnedWeeks: string[];
  onSave: (s: ClientSchedule) => void;
  onClose: () => void;
}) {
  const [visits, setVisits] = useState<ScheduleVisit[]>(() => (initial?.visits.length ? initial.visits.map((v) => ({ ...v })) : [blankVisit()]));
  const patch = (id: string, p: Partial<ScheduleVisit>) => setVisits((vs) => vs.map((v) => (v.id === id ? { ...v, ...p } : v)));
  // The two weeks of an "every other week" visit, to choose which one it falls in.
  const thisMonday = mondayOf(new Date().toISOString().slice(0, 10));
  const anchors = learnedWeeks.length ? [learnedWeeks[learnedWeeks.length - 1], learnedWeeks[learnedWeeks.length - 2] ?? mondayOf(thisMonday)] : [thisMonday, mondayOf(thisMonday)];
  const weekOptions = [anchors[0], anchors[1] === anchors[0] ? thisMonday : anchors[1]];
  const invalid = visits.some((v) => v.days.length === 0 || !v.start || v.duration_min < 5);

  return (
    <aside role="dialog" aria-modal="false" aria-label={`${initial?.visits.length ? "Edit" : "Add"} schedule for ${clientRef}`} className="fixed bottom-4 right-4 top-4 z-40 w-[min(28rem,calc(100vw-2rem))] overflow-y-auto rounded-xl border border-line bg-surface p-5 shadow-2xl">
      <div className="mb-3 flex items-start justify-between gap-2">
        <div>
          <h3 className="text-base">{initial?.visits.length ? "Edit schedule" : "Add schedule"}</h3>
          <p className="text-xs text-muted">{clientRef}</p>
        </div>
        <button type="button" aria-label="Close" onClick={onClose} className="grid h-8 w-8 place-items-center rounded-lg hover:bg-hover">
          <IconClose aria-hidden className="h-4 w-4" />
        </button>
      </div>
      <ObservedTimes schedule={initial} />
      <p className="mb-3 text-xs text-muted">The start you save and confirm is used in future drafts.</p>
      <div className="space-y-4">
        {visits.map((v, i) => (
          <div key={v.id} className="space-y-3 rounded-xl border border-line p-3">
            <div className="flex items-center justify-between">
              <p className="text-sm font-semibold">Visit {i + 1}</p>
              <button type="button" aria-label={`Remove visit ${i + 1}`} onClick={() => setVisits((vs) => vs.filter((x) => x.id !== v.id))} className="grid h-8 w-8 place-items-center rounded-lg text-muted hover:bg-hover">
                <IconDelete aria-hidden className="h-4 w-4" />
              </button>
            </div>
            <DayChips value={v.days} onChange={(days) => patch(v.id, { days })} />
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 sm:gap-3">
              <label className="block text-sm">
                <span className="mb-1 block text-xs text-muted">Start</span>
                <input type="time" className={`${inputCls} w-full`} value={v.start} onChange={(e) => patch(v.id, { start: e.target.value })} />
              </label>
              <label className="block text-sm">
                <span className="mb-1 block text-xs text-muted">Length (minutes)</span>
                <input type="number" min={5} step={5} className={`${inputCls} w-full`} value={v.duration_min} onChange={(e) => patch(v.id, { duration_min: Number(e.target.value) })} />
              </label>
              <label className="block text-sm">
                <span className="mb-1 block text-xs text-muted">Booking type</span>
                <input list="schedule-booking-types" className={`${inputCls} w-full`} value={v.booking_type} onChange={(e) => patch(v.id, { booking_type: e.target.value })} />
              </label>
              <label className="block text-sm">
                <span className="mb-1 block text-xs text-muted">Carers needed</span>
                <select className={`${inputCls} w-full`} value={v.carers_needed} onChange={(e) => patch(v.id, { carers_needed: Number(e.target.value) })}>
                  {[1, 2, 3].map((n) => (
                    <option key={n} value={n}>
                      {n}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <div>
              <Segmented<"weekly" | "fortnightly">
                label="How often"
                value={v.repeat}
                onChange={(repeat) => patch(v.id, { repeat, fortnight_anchor: repeat === "fortnightly" ? (v.fortnight_anchor ?? weekOptions[0]) : null })}
                options={[
                  { id: "weekly", label: "Every week" },
                  { id: "fortnightly", label: "Every other week" },
                ]}
              />
              {v.repeat === "fortnightly" && (
                <label className="mt-2 block text-sm">
                  <span className="mb-1 block text-xs text-muted">Which week</span>
                  <select className={`${inputCls} w-full`} value={v.fortnight_anchor ?? ""} onChange={(e) => patch(v.id, { fortnight_anchor: e.target.value })}>
                    {[...new Set([...weekOptions, ...(v.fortnight_anchor ? [v.fortnight_anchor] : [])])].map((w) => (
                      <option key={w} value={w}>
                        Week starting {niceDate(w)} (and every other week after)
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>
          </div>
        ))}
        <datalist id="schedule-booking-types">
          {BOOKING_TYPES.map((t) => (
            <option key={t} value={t} />
          ))}
        </datalist>
        <Button onClick={() => setVisits((vs) => [...vs, blankVisit()])}>
          <IconAdd aria-hidden className="h-4 w-4 text-muted" />
          Add a visit
        </Button>
      </div>
      {invalid && <p className="mt-3 text-xs text-warn">Every visit needs at least one day, a start time and a length.</p>}
      <div className="mt-4 flex flex-wrap gap-2">
        <Button
          variant="primary"
          disabled={invalid}
          onClick={() =>
            onSave({
              ...(initial ?? emptySchedule(clientRef)),
              client_ref: clientRef,
              // Editing a schedule by hand counts as checking it.
              confirmed: true,
              updated_at: new Date().toISOString(),
              visits: visits.map((v) => ({ ...v, days: DAYS.filter((d) => v.days.includes(d)) })),
            })
          }
        >
          Save and confirm
        </Button>
        <Button onClick={onClose}>Cancel</Button>
      </div>
      <p className="sr-only">{clientId}</p>
    </aside>
  );
}

export function SchedulesStep() {
  const app = useApp();
  const { settings, setSettings, learned, setLearned } = app;
  const [picked, setPicked] = useState<Picked[]>([]);
  const { clientList, setClientList } = app;
  const [visitFiles, setVisitFiles] = useState<File[]>([]); // CareLineLive visit times reports (.xlsx)
  const [timesDecision, setTimesDecision] = useState<"applied" | "dismissed" | null>(null);
  const nameFiles = useMemo(() => [...new Set([clientList, app.bookings, ...picked.map((p) => p.file)].filter((file): file is File => file !== null))], [clientList, app.bookings, picked]);
  const [fileNames, setFileNames] = useState<{ files: File[]; evidence: ClientNameEvidence[] } | null>(null);
  useEffect(() => {
    let current = true;
    void Promise.all(nameFiles.map(async (file) => {
      try { return clientNamesFromCsv(await file.text()); } catch { return []; }
    })).then((parts) => {
      if (current) setFileNames({ files: nameFiles, evidence: parts.flat() });
    });
    return () => { current = false; };
  }, [nameFiles]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [edit, setEdit] = useState<string | null>(null);
  const [timeEdit, setTimeEdit] = useState<{ clientId: string; visitId: string; day: DayKey; initialStart?: string; note?: string } | null>(null);
  const timeEditTrigger = useRef<HTMLButtonElement | null>(null);
  const [clash, setClash] = useState<{ clientId: string; day: DayKey; start: string; bookingType: string } | null>(null);
  const [timeChange, setTimeChange] = useState<{ clientId: string; day: DayKey; visitId: string } | null>(null);
  const [oneOffsOpen, setOneOffsOpen] = useState(false);
  const [oneOffsClient, setOneOffsClient] = useState<string | null>(null);
  const [idleOpen, setIdleOpen] = useState(false);
  const [branch, setBranch] = useState<string>("all");
  const [status, setStatus] = useState<StatusFilter>("all");
  const [dayFilter, setDayFilter] = useState<DayKey | "any">("any");
  const [typeFilter, setTypeFilter] = useState<string>("any");
  const [flagKind, setFlagKind] = useState<FlagKind | "all">("all");
  const [fixesOpen, setFixesOpen] = useState(false);
  const [restoreOpen, setRestoreOpen] = useState(false);

  const flagsBy = useMemo(() => {
    const m = new Map<string, ScheduleFlag[]>();
    (learned?.flags ?? []).forEach((f) => m.set(f.client_id, [...(m.get(f.client_id) ?? []), f]));
    return m;
  }, [learned]);

  const schedules = settings.client_schedules;
  const hasPattern = (id: string) => (schedules[id]?.visits.length ?? 0) > 0;
  // A shared-carer clash that no longer overlaps in the current schedules counts as resolved:
  // it is left out of everything shown or counted.
  const openFlagsBy = useMemo(() => {
    const m = new Map<string, ScheduleFlag[]>();
    flagsBy.forEach((list, id) => {
      const open = list.filter((f) => f.kind !== "shared_carer_overlap"
        || clashStillOpen(f, schedules[id], f.related_client_id ? schedules[f.related_client_id] : undefined));
      if (open.length) m.set(id, open);
    });
    return m;
  }, [flagsBy, schedules]);
  // Names from uploaded files and the learn result stay in this session's display state.
  const names = useMemo(() => {
    const m = new Map<string, string>();
    const refs = new Map(settings.clients.map((c) => [c.id, (c.ref ?? "").trim().toLowerCase()]));
    const add = (id: string, name: string | undefined, sourceRef?: string) => {
      const value = name?.trim();
      const key = value?.toLowerCase();
      if (value && key !== refs.get(id) && key !== sourceRef?.trim().toLowerCase() && key !== id.trim().toLowerCase()) m.set(id, value);
    };
    Object.entries(learned?.schedules ?? {}).forEach(([id, s]) => add(id, s.display_name, s.client_ref));
    (learned?.flags ?? []).forEach((f) => add(f.client_id, f.display_name, f.client_ref));
    (learned?.one_offs ?? []).forEach((o) => add(o.client_id, o.display_name, o.client_ref));
    if (fileNames?.files === nameFiles) resolveClientNames(fileNames.evidence, settings.clients).forEach((name, id) => m.set(id, name));
    return m;
  }, [learned, fileNames, nameFiles, settings.clients]);
  const clients = settings.clients;
  const nameOf = (id: string | undefined) => (id && (names.get(id) ?? clients.find((x) => x.id === id)?.ref)) || "the other client";
  const labelOf = (c: { id: string; ref: string }) => names.get(c.id) ?? (c.ref || `Client ${c.id.slice(-6)}`);
  const compareClients = (x: { id: string; ref: string }, y: { id: string; ref: string }) =>
    Number(names.has(y.id)) - Number(names.has(x.id)) || labelOf(x).localeCompare(labelOf(y), "en-GB", { sensitivity: "base" }) || (x.ref ?? "").localeCompare(y.ref ?? "") || x.id.localeCompare(y.id);
  // Clients with no schedule, told apart by what the bookings showed (only once schedules have been learned).
  const activityBy = useMemo(() => new Map((learned?.client_activity ?? []).map((a) => [a.client_id, a])), [learned]);
  const oneOffClients = useMemo(() => new Set((learned?.one_offs ?? []).map((o) => o.client_id)), [learned]);
  const newSince = [...(learned?.weeks ?? [])].sort().slice(-2)[0] ?? "";
  type Bare = "idle" | "one_offs_only" | "new" | "plain";
  const bareKind = (id: string): Bare | null => {
    if (hasPattern(id)) return null;
    if (!learned || !learned.client_activity) return "plain"; // nothing learned yet (or an older service): no judgement
    const a = activityBy.get(id);
    if (!a) return "idle";
    if (oneOffClients.has(id)) return "one_offs_only";
    return a.first_week >= newSince ? "new" : "plain";
  };
  const isIdle = (id: string) => bareKind(id) === "idle" && !(openFlagsBy.get(id) ?? []).some((f) => f.kind === "suspended");
  // An every-other-week visit whose weeks are doubtful: seen fewer times than expected, or too few to be sure.
  const weeksNoteFor = (clientId: string, v: ScheduleVisit): string | undefined => {
    if (v.repeat !== "fortnightly") return undefined;
    const e = learned?.visit_evidence?.[clientId]?.[v.id];
    const was = learned?.schedules[clientId]?.visits.find((x) => x.id === v.id);
    if (!e || !was || was.fortnight_anchor !== v.fortnight_anchor) return undefined; // not learned, or the week was since changed by hand
    if (e.weeks_seen >= e.weeks_expected && e.weeks_expected >= 3) return undefined;
    return e.weeks_seen < e.weeks_expected
      ? `Seen on ${e.weeks_seen} of ${e.weeks_expected} expected weeks – check which week this falls on`
      : `Seen on ${e.weeks_seen} of ${e.weeks_expected} expected weeks – too few weeks to be sure, check which week this falls on`;
  };
  const hasWeeksToCheck = (id: string) => (schedules[id]?.visits ?? []).some((v) => !!weeksNoteFor(id, v));
  const timeCheck: TimeCheckCtx = { schedules, links: learned?.carer_links, nameOf, learned: settings.learned_times };
  const fixesAll = useMemo(
    () => planClashFixes({
      flags: [...openFlagsBy.values()].flat().filter((f) => f.kind === "shared_carer_overlap"),
      schedules, links: learned?.carer_links, clients, timeStep: settings.agency.time_step_minutes, learned: settings.learned_times,
      nameOf: (id) => names.get(id) ?? clients.find((x) => x.id === id)?.ref ?? "the other client",
    }),
    [openFlagsBy, schedules, learned, clients, names, settings.agency.time_step_minutes, settings.learned_times],
  );
  // Visit-days that carry a suggested time (saved in the settings file, so Undo works any time).
  const suggestedDays = Object.entries(schedules).flatMap(([clientId, sch]) =>
    (sch?.visits ?? []).filter((v) => v.suggested_start).flatMap((v) => v.days.map((day) => ({ clientId, day, visit: v }))));
  const adjustedIds = new Set(suggestedDays.map((x) => x.clientId));
  // Fixes already stored as a suggestion are not offered again; the clash flag stays and says "fix suggested".
  const fixes = fixesAll.filter((f) => {
    const mv = schedules[f.move.clientId]?.visits.find((x) => x.id === f.move.visitId);
    return !(mv && mv.suggested_start === f.move.to);
  });
  const restore = useMemo(() => restoreCandidates(schedules), [schedules]);
  // Open shared-carer clashes that involve one visit card (this client, this weekday, this start and type).
  const clashesFor = (clientId: string, day: DayKey, v: ScheduleVisit) =>
    (openFlagsBy.get(clientId) ?? []).filter((f) => f.kind === "shared_carer_overlap" && f.day === day && f.start === v.start && f.booking_type === v.booking_type);
  const otherVisitOf = (f: ScheduleFlag) =>
    f.related_client_id && f.day
      ? visitsOnDay(schedules[f.related_client_id], f.day).find((x) => x.start === f.related_start && (!f.related_booking_type || x.booking_type === f.related_booking_type))
      : undefined;
  const clashItems: ClashItem[] = clash
    ? clashesFor(clash.clientId, clash.day, { start: clash.start, booking_type: clash.bookingType } as ScheduleVisit)
        .map((f) => ({
          flag: f, day: clash.day, ownName: nameOf(clash.clientId), otherName: nameOf(f.related_client_id),
          ownClientId: clash.clientId, otherClientId: f.related_client_id,
          own: visitsOnDay(schedules[clash.clientId], clash.day).find((x) => x.start === f.start && x.booking_type === f.booking_type),
          other: otherVisitOf(f),
        }))
    : [];
  // Open "changed in period" flags are shown on the visit card they belong to (same day and booking type).
  const timeChangesFor = (clientId: string, day: DayKey, bookingType: string) =>
    (openFlagsBy.get(clientId) ?? []).filter((f) => f.kind === "changed_in_period" && f.day === day && f.booking_type === bookingType);
  // Those that match a visit card are collapsed to one line of days; the rest keep their sentence so nothing is lost.
  const splitTimeChanges = (clientId: string) => {
    const marked: ScheduleFlag[] = [];
    const plain: ScheduleFlag[] = [];
    (openFlagsBy.get(clientId) ?? []).forEach((f) => {
      if (f.kind !== "changed_in_period") return;
      const onCard = !!f.day && !!f.booking_type && visitsOnDay(schedules[clientId], f.day).some((v) => v.booking_type === f.booking_type);
      (onCard ? marked : plain).push(f);
    });
    const days = DAYS.filter((d) => marked.some((f) => f.day === d));
    return { marked, plain, days };
  };
  const branches = useMemo(() => [...new Set(clients.map(clientBranch))].sort(), [clients]);
  const suspended = (id: string) => (openFlagsBy.get(id) ?? []).some((f) => f.kind === "suspended");
  const hasFlags = (id: string) => !isIdle(id) && ((openFlagsBy.get(id) ?? []).length > 0 || ["new", "one_offs_only"].includes(bareKind(id) ?? ""));
  const unconfirmedClean = clients.filter((c) => hasPattern(c.id) && !schedules[c.id].confirmed && !hasFlags(c.id));
  const counts = {
    confirmed: clients.filter((c) => hasPattern(c.id) && schedules[c.id].confirmed).length,
    toCheck: clients.filter((c) => hasPattern(c.id) && !schedules[c.id].confirmed).length,
    none: clients.filter((c) => !hasPattern(c.id) && !isIdle(c.id)).length,
    idle: clients.filter((c) => isIdle(c.id)).length,
  };

  const setSchedule = (id: string, s: ClientSchedule) => setSettings((st) => ({ ...st, client_schedules: { ...st.client_schedules, [id]: s } }));
  const closeTimeEdit = () => {
    setTimeEdit(null);
    timeEditTrigger.current?.focus();
  };
  const timeSchedule = timeEdit && schedules[timeEdit.clientId];
  const timeVisit = timeSchedule && timeSchedule.visits.find((visit) => visit.id === timeEdit?.visitId);

  // Applies every edit in ONE settings update. Each edit splits that weekday into its own visit
  // (other days keep the old time) and confirms the schedule, like the Edit drawer.
  function applyVisitEdits(edits: VisitEdit[]) {
    const newIds = edits.map(() => newVisitId());
    setSettings((st) => {
      const next = { ...st.client_schedules };
      const now = new Date().toISOString();
      edits.forEach(({ clientId, visitId, day, start, duration_min, suggestion }, i) => {
        const schedule = next[clientId];
        const visit = schedule?.visits.find((x) => x.id === visitId);
        if (!schedule || !visit || !visit.days.includes(day)) return;
        if (suggestion === undefined && start === visit.start && duration_min === visit.duration_min && !visit.suggested_start) return;
        const remainingDays = visit.days.filter((value) => value !== day);
        const usual: ScheduleVisit = { ...visit, suggested_start: null, suggested_reason: null };
        const edited: ScheduleVisit = { ...usual, start, duration_min, days: [day], ...(suggestion ? { suggested_start: suggestion.start, suggested_reason: suggestion.reason } : {}) };
        const replacement = remainingDays.length
          ? [{ ...visit, days: remainingDays }, { ...edited, id: newIds[i] }]
          : [edited];
        next[clientId] = {
          ...schedule,
          confirmed: true,
          updated_at: now,
          visits: schedule.visits.flatMap((x) => (x.id === visit.id ? replacement : [x])),
        };
      });
      // Per-day splits that ended up identical (same time, length and type) are joined back into one visit.
      new Set(edits.map((e) => e.clientId)).forEach((id) => { if (next[id]) next[id] = mergeSameVisits(next[id]); });
      return { ...st, client_schedules: next };
    });
  }
  // A clash fix is only a suggestion: the usual time stays, and the proposed time is stored beside it.
  function applyFixes(picked: ClashFix[]) {
    applyVisitEdits(picked.map((f) => ({
      clientId: f.move.clientId, visitId: f.move.visitId, day: f.day, start: f.move.from, duration_min: f.move.duration_min,
      suggestion: { start: f.move.to, reason: `Shared-carer clash with another client's ${f.keep.booking_type} on ${DAY_LABELS[f.day]} — ${f.allowanceMin} min between them, ${f.allowanceSource}` },
    })));
    setFixesOpen(false);
  }
  const suggestionEdit = (clientId: string, day: DayKey, v: ScheduleVisit, action: "clear" | "usual"): VisitEdit =>
    action === "usual" && v.suggested_start
      ? { clientId, visitId: v.id, day, start: v.suggested_start, duration_min: v.duration_min } // deliberate: becomes the usual time
      : { clientId, visitId: v.id, day, start: v.start, duration_min: v.duration_min, suggestion: null };
  function clearAllSuggestions() {
    applyVisitEdits(suggestedDays.map(({ clientId, day, visit }) => suggestionEdit(clientId, day, visit, "clear")));
  }
  function applyRestore(picked: RestoreCandidate[]) {
    applyVisitEdits(picked.map((c) => ({
      clientId: c.clientId, visitId: c.visitId, day: c.day, start: c.observed, duration_min: c.duration_min,
      suggestion: { start: c.current, reason: PREVIOUS_TIME_REASON },
    })));
    setRestoreOpen(false);
  }
  function saveVisitTime(start: string, duration_min: number) {
    if (timeEdit && timeVisit) applyVisitEdits([{ clientId: timeEdit.clientId, visitId: timeVisit.id, day: timeEdit.day, start, duration_min }]);
    closeTimeEdit();
  }
  function switchWeek() {
    if (!timeEdit) return;
    const { clientId, visitId } = timeEdit;
    setSettings((st) => {
      const schedule = st.client_schedules[clientId];
      if (!schedule?.visits.some((x) => x.id === visitId)) return st;
      return {
        ...st,
        client_schedules: {
          ...st.client_schedules,
          [clientId]: { ...schedule, confirmed: true, updated_at: new Date().toISOString(), visits: schedule.visits.map((x) => (x.id === visitId ? switchedWeek(x) : x)) },
        },
      };
    });
  }
  const confirm = (ids: string[]) =>
    setSettings((st) => {
      const next = { ...st.client_schedules };
      ids.forEach((id) => next[id] && (next[id] = { ...next[id], confirmed: true }));
      return { ...st, client_schedules: next };
    });

  async function addFiles(files: File[]) {
    const out: Picked[] = [];
    for (const file of files) out.push({ file, info: summariseBookings(await file.text()) });
    setPicked((p) => [...p, ...out]);
  }

  async function learn() {
    setBusy(true);
    setError(null);
    try {
      const res = await learnSchedules({ bookings: picked.map((p) => p.file), clientList: clientList ?? undefined, settings, visitTimes: visitFiles });
      setLearned(res);
      setTimesDecision(null);
      setSettings((st) => {
        const next = { ...st.client_schedules };
        for (const [id, s] of Object.entries(res.schedules)) {
          const observed_start_times = mergeObservedStartTimes(next[id]?.observed_start_times, s.observed_start_times);
          if (next[id]?.confirmed) {
            next[id] = { ...next[id], observed_start_times };
            continue; // keep confirmed visit choices while retaining new observations
          }
          // display_name is for the screen only; it is not saved in the settings file.
          const { display_name: _name, ...stored } = s;
          void _name;
          next[id] = { ...stored, observed_start_times, confirmed: false };
        }
        // Clients the files mention that the settings do not know yet.
        const known = new Set(st.clients.map((c) => c.id));
        const added = Object.entries(res.schedules)
          .filter(([id]) => !known.has(id))
          .map(([id, s]) => ({ id, ref: s.client_ref || id, team: "Leeds", gender_preference: null, do_not_send: [], safeguarding_bar: [], required_skills: [], time_critical_booking_types: [] }));
        return { ...st, client_schedules: next, clients: [...st.clients, ...added] };
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not learn the schedules.");
    } finally {
      setBusy(false);
    }
  }

  async function loadSamples() {
    setError(null);
    try {
      const files: File[] = [];
      for (let i = 1; i <= 4; i++) files.push(await fetchSample(`learn-bookings-${i}.csv`));
      setPicked([]);
      await addFiles(files);
      setClientList(await fetchSample("client-list.csv"));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load the sample files.");
    }
  }

  const editClient = clients.find((c) => c.id === edit);
  // A file may hold one week or several (e.g. one export for 26 Oct - 15 Nov); count every week.
  const weeksCovered = { size: picked.reduce((n, p) => n + (p.info.weeks || 0), 0) };
  const problems = picked.filter((p) => p.info.problems.some((x) => !x.includes("different weeks")));
  const topFlags = clients.flatMap((c) => {
    const out: { id: string; ref: string; text: string; kind: FlagKind }[] = [];
    if (isIdle(c.id)) return out; // no visits in the weeks supplied: not something to look at
    const bare = bareKind(c.id);
    if (bare === "new" && !suspended(c.id)) out.push({ id: c.id, ref: c.ref, text: "New client – no schedule yet", kind: "new_client" });
    if (bare === "one_offs_only" && !suspended(c.id)) out.push({ id: c.id, ref: c.ref, text: ONE_OFFS_ONLY_TEXT, kind: "one_offs_only" });
    const open = openFlagsBy.get(c.id) ?? [];
    const tc = splitTimeChanges(c.id);
    open.filter((f) => f.kind !== "shared_carer_overlap" && !tc.marked.includes(f)).forEach((f) => out.push({ id: c.id, ref: c.ref, text: flagText(f, names), kind: f.kind }));
    if (tc.marked.length) out.push({ id: c.id, ref: c.ref, kind: "changed_in_period", text: `time changes on ${daysText(tc.days)} – see the marked visits` });
    clashGroups(open).forEach((g) => out.push({
      id: c.id, ref: c.ref, kind: "shared_carer_overlap",
      text: `Shared-carer clash with ${nameOf(g.relatedId)}${g.days.length ? ` on ${daysText(g.days)}` : ""} – see the marked visits`,
    }));
    return out;
  });

  // ---- Search and filters (view only: nothing here changes what "Confirm all without flags" confirms) ----
  const query = app.query.trim().toLowerCase();
  const matchesQuery = (clientId: string, ref: string) => !query || (ref ?? "").toLowerCase().includes(query) || labelOf({ id: clientId, ref }).toLowerCase().includes(query);
  const branchOfId = useMemo(() => new Map(clients.map((c) => [c.id, clientBranch(c)])), [clients]);
  const bookingTypes = useMemo(() => {
    const present = new Set<string>();
    Object.values(schedules).forEach((s) => s.visits.forEach((v) => v.booking_type && present.add(v.booking_type)));
    return [...BOOKING_TYPES.filter((t) => present.has(t)), ...[...present].filter((t) => !BOOKING_TYPES.includes(t)).sort()];
  }, [schedules]);
  const filtersActive = status !== "all" || dayFilter !== "any" || typeFilter !== "any" || branch !== "all" || query !== "";
  function showOneOffsOf(clientId: string) {
    setOneOffsClient(clientId);
    setOneOffsOpen(true);
    requestAnimationFrame(() => document.getElementById("one-offs-panel")?.scrollIntoView({ behavior: "smooth", block: "start" }));
  }
  const clearFilters = () => {
    setStatus("all");
    setDayFilter("any");
    setTypeFilter("any");
    setBranch("all");
    setFlagKind("all");
    app.setQuery("");
  };

  // Clients passing search, branch, day and type; status is applied separately so its counts can be worked out.
  const baseRows = clients.filter((c) => {
    if (branch !== "all" && clientBranch(c) !== branch) return false;
    if (!matchesQuery(c.id, c.ref) && !(schedules[c.id]?.visits ?? []).some((v) => v.booking_type.toLowerCase().includes(query) || v.start.includes(query))) return false;
    if (dayFilter === "any" && typeFilter === "any") return true;
    const days = dayFilter === "any" ? DAYS : [dayFilter];
    return days.some((d) => visitsOnDay(schedules[c.id], d).some((v) => typeFilter === "any" || v.booking_type === typeFilter));
  });
  const statusOf = (id: string, f: StatusFilter) =>
    f === "all" ? hasPattern(id) : (f === "check" ? hasPattern(id) && !schedules[id].confirmed : f === "confirmed" ? hasPattern(id) && schedules[id].confirmed : f === "none" ? !hasPattern(id) : f === "adjusted" ? adjustedIds.has(id) : f === "evidence" ? hasWeeksToCheck(id) : (openFlagsBy.get(id) ?? []).length > 0);
  const idleRows = status === "none" ? baseRows.filter((c) => isIdle(c.id)).sort(compareClients) : [];
  const shownRows = baseRows.filter((c) => !isIdle(c.id));
  const statusCount = (f: StatusFilter) => (f === "none" ? baseRows : shownRows).filter((c) => statusOf(c.id, f)).length;
  const visibleRows = shownRows.filter((c) => statusOf(c.id, status));
  const groups = branches
    .map((branch) => ({ branch, shown: visibleRows.filter((c) => clientBranch(c) === branch).sort(compareClients) }))
    .filter((g) => g.shown.length > 0);

  const flagsInScope = topFlags.filter((f) => (branch === "all" || branchOfId.get(f.id) === branch) && matchesQuery(f.id, f.ref));
  const flagKindCounts = new Map<FlagKind, number>();
  flagsInScope.forEach((f) => flagKindCounts.set(f.kind, (flagKindCounts.get(f.kind) ?? 0) + 1));
  const activeFlagKind: FlagKind | "all" = flagKind !== "all" && flagKindCounts.has(flagKind) ? flagKind : "all";
  const shownFlags = flagsInScope.filter((f) => activeFlagKind === "all" || f.kind === activeFlagKind);

  const shownOneOffs = (learned?.one_offs ?? []).filter((o) => {
    const ref = o.client_ref || clients.find((c) => c.id === o.client_id)?.ref || o.client_id;
    if (!matchesQuery(o.client_id, ref)) return false; // names already includes one-off display names
    if (oneOffsClient && o.client_id !== oneOffsClient) return false;
    const clientBranchName = branchOfId.get(o.client_id);
    return branch === "all" || clientBranchName === branch;
  });

  return (
    <div className="w-full">
      <PageHeader
        title="Client schedules"
        subtitle="Each client's usual visits in a week. Used to draft a future week before CareLineLive generates it."
        actions={
          <>
            {app.mock && (
              <Button onClick={loadSamples}>
                <IconDemo aria-hidden className="h-4 w-4 text-muted" />
                Use sample files
              </Button>
            )}
            <Button variant="primary" onClick={() => app.setStep("run")}>
              Continue to Plan
              <IconNext aria-hidden className="h-3.5 w-3.5" />
            </Button>
          </>
        }
      />

      <Section title="Learn from past bookings" icon={<IconSparkles />}>
        <div className="grid gap-3 md:grid-cols-2">
          <FilePicker id="learn-bookings" title="Bookings CSVs" hint="Several past weeks, from Reports > Bookings (one file per week)." multiple onFiles={(f) => void addFiles(f)} />
          <FilePicker id="learn-clients" title="Client list CSV (optional)" hint="From CareLineLive. Adds client names for this session and helps spot changed schedules and suspended clients." onFiles={(f) => setClientList(f[0])} />
          <FilePicker id="learn-visit-times" title="Visit times reports (optional)" hint="From CareLineLive, Reports > Visit Times (.xlsx), for the same weeks. Learns real travel times, visits that run over and how punctual arrivals are. Nothing is applied until you say so." multiple accept=".xlsx" onFiles={(f) => setVisitFiles((l) => [...l, ...f])} />
        </div>
        {visitFiles.length > 0 && (
          <ul className="mt-3 space-y-1.5">
            {visitFiles.map((f, i) => (
              <li key={`${f.name}-${i}`} className="flex items-center gap-3 rounded-lg bg-hover px-3 py-2 text-sm">
                <span className="min-w-0 flex-1 truncate font-semibold">{f.name}</span>
                <span className="text-muted">Visit times</span>
                <button type="button" aria-label={`Remove ${f.name}`} onClick={() => setVisitFiles((l) => l.filter((_, j) => j !== i))} className="rounded-md p-1 text-muted hover:bg-surface">
                  <IconClose aria-hidden className="h-4 w-4" />
                </button>
              </li>
            ))}
          </ul>
        )}
        {(picked.length > 0 || clientList) && (
          <div className="mt-4">
            {picked.length > 0 && (
              <ul className="space-y-1.5">
                {picked.map((p, i) => (
                  <li key={`${p.file.name}-${i}`} className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-lg bg-hover px-3 py-2 text-sm">
                    <span className="min-w-0 flex-1 truncate font-semibold">{p.file.name}</span>
                    <span className="text-muted">
                      {!p.info.firstDate
                        ? "No week found"
                        : p.info.weeks > 1
                          ? `${p.info.weeks} weeks from ${niceDate(p.info.firstDate)}`
                          : `Week of ${niceDate(p.info.firstDate)}`}
                    </span>
                    <span className="text-muted">{p.info.visits} visits</span>
                    <span className="text-muted">{p.info.clients} clients</span>
                    {p.info.cancelled > 0 && <span className="text-muted">{p.info.cancelled} cancelled (ignored)</span>}
                    {p.info.problems.filter((x) => !x.includes("different weeks")).map((x) => (
                      <Badge key={x} tone="bad">
                        {x}
                      </Badge>
                    ))}
                    <button type="button" aria-label={`Remove ${p.file.name}`} onClick={() => setPicked((l) => l.filter((_, j) => j !== i))} className="rounded-md p-1 text-muted hover:bg-surface">
                      <IconClose aria-hidden className="h-4 w-4" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {clientList && (
              <p className="mt-2 flex items-center gap-1 text-sm">
                Client list: <span className="font-semibold">{clientList.name}</span>
                <button type="button" aria-label="Remove the client list" onClick={() => setClientList(null)} className="rounded-md p-1 text-muted hover:bg-hover">
                  <IconClose aria-hidden className="h-4 w-4" />
                </button>
              </p>
            )}
            <p className="mt-2 text-xs text-muted">
              {picked.length} file{picked.length === 1 ? "" : "s"} covering {weeksCovered.size} week{weeksCovered.size === 1 ? "" : "s"}.
              {weeksCovered.size < 3 && picked.length > 0 && " Three or four weeks work best for spotting visits that happen every other week."}
            </p>
          </div>
        )}
        <div className="mt-4 flex items-center gap-3">
          <Button variant="primary" onClick={() => void learn()} disabled={busy || picked.length === 0 || problems.length > 0}>
            {busy && <IconRefresh aria-hidden className="h-4 w-4 animate-spin" />}
            {busy ? "Learning" : "Learn schedules"}
          </Button>
          {problems.length > 0 && <span className="text-xs text-bad">Fix or remove the files with problems first.</span>}
        </div>
        {error && (
          <div className="mt-3">
            <Notice tone="bad" title="Could not learn the schedules">
              {error}
            </Notice>
          </div>
        )}
        {learned?.learned_times && timesDecision !== "dismissed" && (
          <VisitTimesPreview
            result={learned}
            applied={timesDecision === "applied"}
            onApply={(lt) => {
              setSettings((st) => ({ ...st, learned_times: lt }));
              setTimesDecision("applied");
            }}
            onDismiss={() => setTimesDecision("dismissed")}
          />
        )}
      </Section>

      {topFlags.length > 0 && (
        <div className="mb-6 rounded-xl bg-warn-soft px-4 py-3 text-sm">
          <p className="mb-1 flex items-center gap-2 font-semibold">
            <IconWarning aria-hidden className="h-4 w-4 text-warn" />
            {shownFlags.length === topFlags.length
              ? `${topFlags.length} thing${topFlags.length === 1 ? "" : "s"} to look at`
              : `${shownFlags.length} of ${topFlags.length} things to look at`}
          </p>
          {flagKindCounts.size > 1 && (
            <div className="my-2 overflow-x-auto">
              <Segmented<FlagKind | "all">
                label="Kind of thing to look at"
                value={activeFlagKind}
                onChange={setFlagKind}
                options={[
                  { id: "all", label: "All", count: flagsInScope.length },
                  ...(Object.keys(FLAG_KIND_LABEL) as FlagKind[]).filter((k) => flagKindCounts.has(k)).map((k) => ({ id: k, label: FLAG_KIND_LABEL[k], count: flagKindCounts.get(k) })),
                ]}
              />
            </div>
          )}
          {shownFlags.length === 0 ? (
            <p className="text-muted">Nothing matches the current search and filters.</p>
          ) : (
            <ul className="relative max-h-40 list-disc space-y-0.5 overflow-auto pl-6">
              {shownFlags.map((f, i) => (
                <li key={`${f.id}-${i}`}>
                  <span className="font-semibold">{labelOf({ id: f.id, ref: f.ref })}</span>: {f.text}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      <Section
        title="Weekly pattern"
        icon={<IconSchedule />}
        actions={
          <div className="flex flex-wrap items-center gap-3">
            <span className="text-xs text-muted">
              {counts.confirmed} confirmed · {counts.toCheck} to check · {counts.none} without a schedule{counts.idle > 0 && ` · ${counts.idle} with no visits`}
            </span>
            <Button onClick={() => confirm(unconfirmedClean.map((c) => c.id))} disabled={unconfirmedClean.length === 0}>
              <IconCheck aria-hidden className="h-4 w-4 text-muted" />
              Confirm all without flags ({unconfirmedClean.length})
            </Button>
          </div>
        }
      >
        {clients.length === 0 ? (
          <Notice title="No clients yet">Upload a settings file or sync from CareLineLive on the Upload screen, or learn schedules from bookings above.</Notice>
        ) : (
          <>
            <div className="mb-3"><ScheduleSuggestionsPanel labelOf={labelOf} /></div>
            {fixes.length > 0 && (
              <div className="mb-3 flex flex-wrap items-center gap-3 rounded-xl bg-warn-soft px-4 py-3 text-sm">
                <IconWarning aria-hidden className="h-4 w-4 text-warn" />
                <span className="font-semibold">{fixes.length} clash{fixes.length === 1 ? "" : "es"} {fixes.length === 1 ? "has" : "have"} a suggested fix</span>
                <Button onClick={() => setFixesOpen(true)}>Review suggested fixes</Button>
                {fixes.some((f) => f.selectable) && (
                  <Button variant="primary" onClick={() => applyFixes(fixes.filter((f) => f.selectable))}>
                    Apply all ({fixes.filter((f) => f.selectable).length})
                  </Button>
                )}
              </div>
            )}
            {restore.length > 0 && (
              <div className="mb-3 flex flex-wrap items-center gap-3 rounded-xl bg-hover px-4 py-3 text-sm">
                <span className="font-semibold">{restore.length} visit{restore.length === 1 ? "" : "s"} at a time never seen in the bookings</span>
                <Button onClick={() => setRestoreOpen(true)}>Restore usual times</Button>
              </div>
            )}
            {suggestedDays.length > 0 && (
              <div className="mb-3 flex flex-wrap items-center gap-3 rounded-xl bg-ok-soft px-4 py-3 text-sm" aria-live="polite">
                <IconCheck aria-hidden className="h-4 w-4 text-ok" />
                <span className="font-semibold">{suggestedDays.length} visit{suggestedDays.length === 1 ? "" : "s"} with a suggested time (the usual time is unchanged)</span>
                <Button onClick={clearAllSuggestions}>Clear all suggestions</Button>
              </div>
            )}
            <div className="mb-3 flex flex-wrap items-center gap-x-4 gap-y-2">
              <div className="relative w-full sm:w-64">
                <IconSearch aria-hidden className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted" />
                <input
                  type="search"
                  aria-label="Search the weekly pattern"
                  placeholder="Search client, time or visit type"
                  className={`${inputCls} w-full pl-8`}
                  value={app.query}
                  onChange={(e) => app.setQuery(e.target.value)}
                />
              </div>
              {branches.length > 1 && (
                <Segmented<string> label="Branch" value={branch} onChange={setBranch} options={[{ id: "all", label: "All branches" }, ...branches.map((branch) => ({ id: branch, label: branch }))]} />
              )}
              <Segmented<StatusFilter>
                label="Status"
                value={status}
                onChange={setStatus}
                options={[
                  { id: "all", label: "All schedules", count: statusCount("all") },
                  { id: "check", label: "To check", count: statusCount("check") },
                  { id: "confirmed", label: "Confirmed", count: statusCount("confirmed") },
                  { id: "none", label: "No schedule", count: statusCount("none") },
                  { id: "flags", label: "Has flags", count: statusCount("flags") },
                  ...(learned?.visit_evidence ? [{ id: "evidence" as const, label: "Every other week to check", count: statusCount("evidence") }] : []),
                  ...(suggestedDays.length > 0 ? [{ id: "adjusted" as const, label: "Time suggested", count: statusCount("adjusted") }] : []),
                ]}
              />
              <label className="flex items-center gap-2 text-xs text-muted">
                Day
                <select className={inputCls} value={dayFilter} onChange={(e) => setDayFilter(e.target.value as DayKey | "any")}>
                  <option value="any">Any day</option>
                  {DAYS.map((d) => (
                    <option key={d} value={d}>
                      {DAY_LABELS[d]}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex items-center gap-2 text-xs text-muted">
                Visit type
                <select className={inputCls} value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)}>
                  <option value="any">Any type</option>
                  {bookingTypes.map((t) => (
                    <option key={t} value={t}>
                      {t}
                    </option>
                  ))}
                </select>
              </label>
              <span className="text-xs text-muted" aria-live="polite">
                Showing {visibleRows.length + (idleOpen ? idleRows.length : 0)} of {clients.length} clients
              </span>
              {filtersActive && (
                <Button onClick={clearFilters}>
                  <IconClose aria-hidden className="h-4 w-4 text-muted" />
                  Clear filters
                </Button>
              )}
            </div>
            <div tabIndex={0} role="region" aria-label="Weekly pattern, scrollable" className="relative max-h-[calc(100vh-180px)] overflow-auto rounded-xl border border-line bg-surface">
              <div style={{ minWidth: 180 + 7 * 104 + 150 }} role="table" aria-label="Client schedules by weekday">
                <div className="sticky top-0 z-20 grid border-b border-line bg-surface" style={{ gridTemplateColumns: COLS }} role="row">
                  <div className="sticky left-0 z-30 bg-surface px-3 py-2 text-xs font-semibold text-muted" role="columnheader">
                    Client
                  </div>
                  {DAYS.map((d) => (
                    <div key={d} role="columnheader" className="px-1 py-2 text-center text-xs font-semibold uppercase text-muted">
                      {DAY_SHORT[d]}
                    </div>
                  ))}
                  <div className="px-3 py-2 text-xs font-semibold text-muted" role="columnheader">
                    Status
                  </div>
                </div>
                {groups.length === 0 && idleRows.length === 0 && <p className="px-3 py-6 text-sm text-muted">{filtersActive ? "No clients match the current search and filters." : "No schedules yet. Learn schedules above or use No schedule to add one."}</p>}
                {groups
                  .map(({ branch, shown }) => {
                    return (
                      <div key={branch}>
                        <div className="sticky top-[34px] z-10 bg-canvas px-3 py-1.5 text-xs font-semibold text-muted" role="row">
                          <span role="rowheader">
                            {branch} <span className="font-normal">({shown.length})</span>
                          </span>
                        </div>
                        {shown.map((c) => {
                          const s = schedules[c.id];
                          const pattern = hasPattern(c.id);
                          const fl = openFlagsBy.get(c.id) ?? [];
                          const sus = suspended(c.id);
                          const tc = splitTimeChanges(c.id);
                          return (
                            <div key={c.id} className="grid border-b border-line" style={{ gridTemplateColumns: COLS }} role="row">
                              <div className="sticky left-0 z-10 bg-surface px-3 py-2" role="rowheader">
                                <div className="flex items-start gap-2">
                                  <Avatar name={labelOf(c)} size={28} />
                                  <span className="min-w-0 leading-tight">
                                    <span className="block truncate font-semibold">{labelOf(c)}</span>
                                    {(pattern || (names.has(c.id) && c.ref)) && <span className="block text-xs text-muted">{names.has(c.id) && c.ref ? c.ref : ""}{pattern ? `${names.has(c.id) && c.ref ? " · " : ""}${totalVisitsPerWeek(s)} visits a week` : ""}</span>}
                                  </span>
                                </div>
                                {!pattern && !sus && bareKind(c.id) === "new" && <p className="mt-1 text-xs text-warn">New client – no schedule yet</p>}
                                {!pattern && !sus && bareKind(c.id) === "one_offs_only" && (
                                  <p className="mt-1 text-xs text-warn">
                                    {ONE_OFFS_ONLY_TEXT}{" "}
                                    <button type="button" className="font-semibold underline focus-visible:outline-2 focus-visible:outline-brand" onClick={() => showOneOffsOf(c.id)}>
                                      See their one-off visits
                                    </button>
                                  </p>
                                )}
                                {fl.filter((f) => f.kind !== "shared_carer_overlap" && !tc.marked.includes(f)).map((f, i) => (
                                  <p key={`${f.kind}-${i}`} className="mt-1 text-xs text-warn">{flagText(f, names)}</p>
                                ))}
                                {(learned?.possibly_ended?.[c.id]?.items ?? []).map((e, i) => (
                                  <p key={`ended-${i}`} className="mt-1 text-xs text-warn">
                                    Possibly ended: {DAY_LABELS[e.day]} {e.start} {e.booking_type}{e.repeat === "fortnightly" ? " (every other week)" : ""} – last seen week of {niceDate(e.last_seen_week)}, {e.weeks_seen} week{e.weeks_seen === 1 ? "" : "s"} seen. Not planned; check it.{s?.confirmed ? " See the removal suggestion under Suggestions above." : ""}
                                  </p>
                                ))}
                                {tc.marked.length > 0 && <p className="mt-1 text-xs text-brand-strong">Time changes · {daysText(tc.days)}</p>}
                                {clashGroups(fl).map((g) => (
                                  <p key={g.relatedId} className="mt-1 text-xs text-warn">
                                    Clashes with {nameOf(g.relatedId)}{g.days.length ? ` · ${daysText(g.days)}` : ""}
                                  </p>
                                ))}
                              </div>
                              {DAYS.map((d) => (
                                <div key={d} role="cell" className={`space-y-1 border-l border-line px-1 py-1.5 ${sus ? "opacity-40" : ""}`}>
                                  {visitsOnDay(s, d).map((v) => (
                                    <VisitCard key={v.id} v={v} day={d} weeksNote={weeksNoteFor(c.id, v)} recentNote={learned?.visit_rules?.[c.id]?.[v.id]?.rule === "recent" && learned?.schedules[c.id]?.visits.some((x) => x.id === v.id && x.start === v.start)} onMakeUsual={() => applyVisitEdits([suggestionEdit(c.id, d, v, "usual")])} onClearSuggestion={() => applyVisitEdits([suggestionEdit(c.id, d, v, "clear")])} clash={clashesFor(c.id, d, v).length > 0} timeChanged={timeChangesFor(c.id, d, v.booking_type).length > 0} onTimeChange={(button) => {
                                      timeEditTrigger.current = button;
                                      setTimeChange({ clientId: c.id, day: d, visitId: v.id });
                                    }} onEdit={(button) => {
                                      setEdit(null);
                                      timeEditTrigger.current = button;
                                      setTimeEdit({ clientId: c.id, visitId: v.id, day: d });
                                    }} onClash={(button) => {
                                      timeEditTrigger.current = button;
                                      setClash({ clientId: c.id, day: d, start: v.start, bookingType: v.booking_type });
                                    }} />
                                  ))}
                                </div>
                              ))}
                              <div className="space-y-1.5 border-l border-line px-3 py-2" role="cell">
                                {sus ? (
                                  <Badge tone="neutral">Suspended</Badge>
                                ) : pattern ? (
                                  s.confirmed ? (
                                    <Badge tone="ok" icon={<IconCheck aria-hidden className="h-3 w-3" />}>
                                      Confirmed
                                    </Badge>
                                  ) : (
                                    <Badge tone="warn" icon={<IconWarning aria-hidden className="h-3 w-3" />}>
                                      To check
                                    </Badge>
                                  )
                                ) : (
                                  <Badge tone="neutral">No schedule</Badge>
                                )}
                                <ObservedTimes schedule={s} />
                                <div className="flex flex-wrap gap-1">
                                  {pattern && !s.confirmed && (
                                    <Button className="!h-7 !px-2" onClick={() => confirm([c.id])}>
                                      Confirm
                                    </Button>
                                  )}
                                  <Button className="!h-7 !px-2" onClick={() => { setTimeEdit(null); setEdit(c.id); }}>
                                    {pattern ? <IconChanged aria-hidden className="h-3.5 w-3.5 text-muted" /> : <IconAdd aria-hidden className="h-3.5 w-3.5 text-muted" />}
                                    {pattern ? "Edit" : "Add schedule"}
                                  </Button>
                                </div>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    );
                  })}
                {idleRows.length > 0 && (
                  <div>
                    <button
                      type="button"
                      aria-expanded={idleOpen}
                      className="sticky left-0 block w-full bg-canvas px-3 py-1.5 text-left text-xs font-semibold text-muted focus-visible:outline-2 focus-visible:outline-brand"
                      onClick={() => setIdleOpen((o) => !o)}
                    >
                      {idleOpen ? "▾" : "▸"} No visits in the weeks supplied ({idleRows.length})
                    </button>
                    {idleOpen && idleRows.map((c) => (
                      <div key={c.id} className="grid border-b border-line" style={{ gridTemplateColumns: COLS }} role="row">
                        <div className="sticky left-0 z-10 bg-surface px-3 py-2" role="rowheader">
                          <span className="block truncate font-semibold">{labelOf(c)}</span>
                          <span className="block text-xs text-muted">{names.has(c.id) && c.ref ? `${c.ref} · ` : ""}No schedule</span>
                        </div>
                        <div role="cell" className="border-l border-line px-3 py-2 text-xs text-muted" style={{ gridColumn: "2 / 9" }}>
                          No bookings for this client in the weeks supplied.
                        </div>
                        <div className="border-l border-line px-3 py-2" role="cell">
                          <Button className="!h-7 !px-2" onClick={() => { setTimeEdit(null); setEdit(c.id); }}>
                            <IconAdd aria-hidden className="h-3.5 w-3.5 text-muted" />
                            Add schedule
                          </Button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
            <p className="mt-3 text-xs text-muted">Double-click a visit to edit its time for that day. Editing a schedule confirms it. Download your settings file to keep the changes.</p>
          </>
        )}
      </Section>

      {(learned?.notes ?? []).map((n, i) => (
        <p key={`note-${i}`} className="mb-3 text-xs text-muted">{n}</p>
      ))}

      {learned && learned.one_offs.length > 0 && (
        <details id="one-offs-panel" className="panel mb-6 p-4 text-sm" open={oneOffsOpen} onToggle={(e) => setOneOffsOpen((e.target as HTMLDetailsElement).open)}>
          <summary className="cursor-pointer font-semibold">Not added – happened only once ({shownOneOffs.length === learned.one_offs.length ? learned.one_offs.length : `${shownOneOffs.length} of ${learned.one_offs.length}`})</summary>
          <p className="my-2 text-xs text-muted">These visits appeared in one week only, so they are not part of anyone&apos;s usual schedule.</p>
          {oneOffsClient && (
            <p className="mb-2 text-xs">
              Showing {nameOf(oneOffsClient)} only.{" "}
              <button type="button" className="font-semibold underline focus-visible:outline-2 focus-visible:outline-brand" onClick={() => setOneOffsClient(null)}>Show everyone</button>
            </p>
          )}
          <div className="relative max-h-[300px] overflow-auto">
            <table className={tableCls}>
              <thead>
                <tr>
                  {["Client", "Date", "Time", "Length", "Type"].map((h) => (
                    <th key={h} scope="col" className={`sticky top-0 ${thCls}`}>
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {shownOneOffs.length === 0 && (
                  <tr>
                    <td colSpan={5} className={`${tdCls} text-muted`}>
                      No one-off visits match the current search and branch.
                    </td>
                  </tr>
                )}
                {shownOneOffs.map((o, i) => (
                  <tr key={i}>
                    <td className={tdCls}>{names.get(o.client_id) || o.client_ref || clients.find((c) => c.id === o.client_id)?.ref || o.client_id}</td>
                    <td className={tdCls}>{niceDate(o.date)}</td>
                    <td className={tdCls}>{o.start}</td>
                    <td className={tdCls}>{lengthText(o.duration_min)}</td>
                    <td className={tdCls}>{o.booking_type}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}

      {restoreOpen && restore.length > 0 && (
        <RestoreDialog candidates={restore} nameOf={nameOf} onApply={applyRestore} onClose={() => setRestoreOpen(false)} />
      )}

      {fixesOpen && fixes.length > 0 && (
        <FixReviewDialog fixes={fixes} nameOf={nameOf} onApply={applyFixes} onClose={() => setFixesOpen(false)} />
      )}

      {clash && clashItems.length > 0 && (
        <ClashDialog check={timeCheck} key={`${clash.clientId}:${clash.day}:${clash.start}:${clash.bookingType}`} items={clashItems} onApply={(edits) => { applyVisitEdits(edits); setClash(null); timeEditTrigger.current?.focus(); }} onClose={() => { setClash(null); timeEditTrigger.current?.focus(); }} />
      )}

      {timeChange && (() => {
        const visit = schedules[timeChange.clientId]?.visits.find((x) => x.id === timeChange.visitId);
        if (!visit) return null;
        const flags = timeChangesFor(timeChange.clientId, timeChange.day, visit.booking_type);
        const observed = shiftedStartTimes(schedules[timeChange.clientId]?.observed_start_times).filter((o) => o.day === timeChange.day && o.booking_type === visit.booking_type);
        const closeChange = () => { setTimeChange(null); timeEditTrigger.current?.focus(); };
        return (
          <TimeChangeDialog
            key={`${timeChange.clientId}:${timeChange.visitId}:${timeChange.day}`}
            day={timeChange.day}
            visit={visit}
            flags={flags}
            observed={observed}
            onUse={(start) => {
              setTimeChange(null);
              setEdit(null);
              setTimeEdit({ clientId: timeChange.clientId, visitId: visit.id, day: timeChange.day, initialStart: start, note: "Suggested from the times seen in the bookings. Nothing changes until you save." });
            }}
            onClose={closeChange}
          />
        );
      })()}

      {timeEdit && timeVisit && (
        <EditVisitTime clientId={timeEdit.clientId} check={timeCheck} key={`${timeEdit.clientId}:${timeEdit.visitId}:${timeEdit.day}`} visit={timeVisit} day={timeEdit.day} initialStart={timeEdit.initialStart} note={timeEdit.note} onSave={saveVisitTime} onSwitchWeek={switchWeek} onClose={closeTimeEdit} />
      )}

      {editClient && (
        <EditDrawer
          key={editClient.id}
          clientId={editClient.id}
          clientRef={editClient.ref}
          initial={schedules[editClient.id]}
          learnedWeeks={schedules[editClient.id]?.learned_from ?? learned?.weeks ?? []}
          onSave={(s) => {
            setSchedule(editClient.id, s);
            setEdit(null);
          }}
          onClose={() => setEdit(null)}
        />
      )}
    </div>
  );
}
