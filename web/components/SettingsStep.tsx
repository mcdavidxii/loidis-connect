"use client";

import { useMemo, useRef, useState, type ReactNode } from "react";
import { DEFAULT_AGENCY, DEFAULT_MAX_DAYS_WEEK, MAX_SUGGESTED_DAYS_WEEK, DEFAULT_WEEKLY_MAX_HOURS, MOVE_COST_BALANCE, MOVE_COST_KEEP_TIME, hasAnyHours, isAnyTime, moveCostChoice, settingsToJson, settingsWarnings } from "@/lib/settings";
import { DAYS, DAY_LABELS, type DayKey, type HoursBlock, type SettingsCarer, type SettingsClient } from "@/lib/types";
import { areaLabel } from "@/lib/areas";
import { WORKING_DAYS_TEMPLATE, applyWorkingDays, matchWorkingDays, parseWorkingDaysCsv, suggestWorkingDays, type WorkingDaysMatch } from "@/lib/workingDays";
import { useApp } from "./AppProvider";
import { IconAdd, IconDelete, IconDownload, IconNext, IconUpload, IconWarning } from "./icons";
import { Badge, Button, Notice, PageHeader, ScrollBox, inputCls, tableCls, tdCls, thCls } from "./ui";

type Tab = "carers" | "clients" | "agency";
// Default block when "Add" is pressed on a day: a 12-hour day shift, edited per carer.
const DEFAULT_SHIFT: HoursBlock = { start: "07:00", end: "19:00" };
const SKILL_OPTIONS = ["medication", "hoist", "nights", "dementia", "peg feeding"];
const BOOKING_TYPES = ["Morning Visit", "Medication Call", "Lunch Visit", "Tea Visit", "Bed Visit", "Night Check"];

export function downloadText(text: string, filename: string, type: string) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function Chips({ label, options, value, onChange }: { label: string; options: string[]; value: string[]; onChange: (v: string[]) => void }) {
  const all = [...new Set([...options, ...value])];
  const [extra, setExtra] = useState("");
  return (
    <fieldset>
      <legend className="mb-1 text-sm font-semibold">{label}</legend>
      <div className="flex flex-wrap items-center gap-1.5">
        {all.map((o) => {
          const on = value.includes(o);
          return (
            <label
              key={o}
              className={`inline-flex h-7 cursor-pointer items-center gap-1 rounded-md border px-2 text-sm has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-brand ${
                on ? "border-brand bg-brand-soft font-semibold text-brand-strong" : "border-line bg-surface text-ink hover:bg-hover"
              }`}
            >
              <input type="checkbox" className="sr-only" checked={on} onChange={() => onChange(on ? value.filter((x) => x !== o) : [...value, o])} />
              <span aria-hidden>{on ? "✓" : "+"}</span>
              {o}
            </label>
          );
        })}
        <input
          aria-label={`Add another to ${label}`}
          className={`${inputCls} h-7 w-32`}
          placeholder="Add other"
          value={extra}
          onChange={(e) => setExtra(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && extra.trim()) {
              e.preventDefault();
              onChange([...value, extra.trim()]);
              setExtra("");
            }
          }}
        />
      </div>
    </fieldset>
  );
}

function CarerPicker({ label, carers, value, onChange }: { label: string; carers: SettingsCarer[]; value: string[]; onChange: (v: string[]) => void }) {
  return (
    <fieldset>
      <legend className="mb-1 text-sm font-semibold">{label}</legend>
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        {carers.map((c) => (
          <label key={c.id} className="inline-flex items-center gap-1.5 text-sm">
            <input
              type="checkbox"
              className="accent-[#0f7b6c]"
              checked={value.includes(c.id)}
              onChange={() => onChange(value.includes(c.id) ? value.filter((x) => x !== c.id) : [...value, c.id])}
            />
            {c.name}
          </label>
        ))}
        {carers.length === 0 && <span className="text-sm text-muted">No carers yet.</span>}
      </div>
    </fieldset>
  );
}

function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1 block text-sm font-semibold">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-xs text-muted">{hint}</span>}
    </label>
  );
}

function HoursEditor({ carer, onChange }: { carer: SettingsCarer; onChange: (h: SettingsCarer["working_hours"]) => void }) {
  const wh = carer.working_hours;
  const set = (d: DayKey, blocks: HoursBlock[]) => onChange({ ...wh, [d]: blocks });
  return (
    <fieldset>
      <legend className="mb-1 text-sm font-semibold">Working hours</legend>
      <p className="mb-2 text-xs text-muted">An end earlier than the start means a night that ends the next morning.</p>
      <table className={tableCls}>
        <caption className="sr-only">Working hours by weekday</caption>
        <tbody>
          {DAYS.map((d) => {
            const blocks = wh[d] ?? [];
            return (
              <tr key={d}>
                <th scope="row" className={`${tdCls} w-28 font-normal`}>
                  {DAY_LABELS[d]}
                </th>
                <td className={tdCls}>
                  <div className="flex flex-wrap items-center gap-2">
                    {blocks.length === 0 && <span className="text-muted">Not working</span>}
                    {blocks.map((b, i) => (
                      <span key={i} className="inline-flex items-center gap-1">
                        <input
                          type="time"
                          aria-label={`${DAY_LABELS[d]} block ${i + 1} start`}
                          className={inputCls}
                          value={b.start}
                          onChange={(e) => set(d, blocks.map((x, j) => (j === i ? { ...x, start: e.target.value } : x)))}
                        />
                        <span aria-hidden className="text-muted">
                          to
                        </span>
                        <input
                          type="time"
                          aria-label={`${DAY_LABELS[d]} block ${i + 1} end`}
                          className={inputCls}
                          value={b.end}
                          onChange={(e) => set(d, blocks.map((x, j) => (j === i ? { ...x, end: e.target.value } : x)))}
                        />
                        {b.end <= b.start && <span className="text-xs text-muted">night</span>}
                        <button
                          type="button"
                          aria-label={`Remove ${DAY_LABELS[d]} block ${i + 1}`}
                          className="rounded-md p-1 text-muted hover:bg-hover"
                          onClick={() => set(d, blocks.filter((_, j) => j !== i))}
                        >
                          <IconDelete aria-hidden className="h-4 w-4" />
                        </button>
                      </span>
                    ))}
                  </div>
                </td>
                <td className={`${tdCls} w-28 text-right`}>
                  <Button variant="ghost" onClick={() => set(d, [...blocks, { ...DEFAULT_SHIFT }])}>
                    <IconAdd aria-hidden className="h-4 w-4 text-muted" />
                    Add
                  </Button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <div className="mt-2">
        <Button
          onClick={() => {
            const mon = wh.mon ?? [];
            onChange({ ...wh, tue: mon, wed: mon, thu: mon, fri: mon });
          }}
        >
          Copy Monday to Tuesday-Friday
        </Button>
      </div>
    </fieldset>
  );
}

// Load carers' working days from a CSV once, then keep them in the settings file. Nothing changes until Apply.
function WorkingDaysImport() {
  const { settings, setSettings } = useApp();
  const input = useRef<HTMLInputElement>(null);
  const [fileName, setFileName] = useState<string | null>(null);
  const [preview, setPreview] = useState<{ matches: WorkingDaysMatch[]; invalid: { line: number; reason: string }[] } | null>(null);
  const [useClose, setUseClose] = useState<Set<number>>(new Set());
  const [applied, setApplied] = useState<number | null>(null);

  async function onFile(f: File | undefined) {
    if (!f) return;
    const parsed = parseWorkingDaysCsv(await f.text());
    setFileName(f.name);
    setApplied(null);
    setUseClose(new Set());
    setPreview({ matches: matchWorkingDays(parsed.rows, settings.carers), invalid: parsed.invalid });
    if (input.current) input.current.value = "";
  }
  function downloadTemplate() {
    const url = URL.createObjectURL(new Blob([WORKING_DAYS_TEMPLATE], { type: "text/csv" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = "working-days-template.csv";
    a.click();
    URL.revokeObjectURL(url);
  }
  const usable = (preview?.matches ?? []).filter((m) => m.carer && (m.kind !== "close" || useClose.has(m.row.line)));
  function apply() {
    const byId = new Map(usable.map((m) => [m.carer!.id, m.row]));
    setSettings((st) => ({ ...st, carers: st.carers.map((c) => (byId.has(c.id) ? applyWorkingDays(c, byId.get(c.id)!) : c)) }));
    setApplied(byId.size);
    setPreview(null);
  }
  const days = (m: WorkingDaysMatch) => m.row.days.map((d) => DAY_LABELS[d].slice(0, 3)).join(" ");
  const label: Record<string, string> = { exact: "Matched", first_name: "Matched by first name", close: "Close spelling: use it?" };

  return (
    <div className="mb-4 rounded-xl border border-line p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold">Working days</span>
        <span className="text-xs text-muted">Load which days each carer works from a CSV, once; then keep them in the settings file.</span>
        <input ref={input} type="file" accept=".csv,text/csv" className="sr-only" id="working-days-file" onChange={(e) => void onFile(e.target.files?.[0])} />
        <Button onClick={() => input.current?.click()}><IconUpload aria-hidden className="h-4 w-4 text-muted" />Import working days (CSV)</Button>
        <Button variant="ghost" onClick={downloadTemplate}><IconDownload aria-hidden className="h-4 w-4 text-muted" />Download template</Button>
      </div>
      {applied != null && (
        <p className="mt-2 text-ok" aria-live="polite">Working days set for {applied} carer{applied === 1 ? "" : "s"}. Download the settings file to keep them for next time.</p>
      )}
      {preview && (
        <div className="mt-3">
          <p className="mb-2 text-xs text-muted">{fileName}: nothing changes until you apply.</p>
          <ul className="space-y-1">
            {preview.matches.map((m) => (
              <li key={m.row.line} className={m.carer ? "" : "text-warn"}>
                {m.kind === "close" ? (
                  <label className="flex items-center gap-2">
                    <input type="checkbox" checked={useClose.has(m.row.line)} onChange={() => setUseClose((s) => { const n = new Set(s); if (n.has(m.row.line)) n.delete(m.row.line); else n.add(m.row.line); return n; })} />
                    <span>&ldquo;{m.row.carer}&rdquo; → <span className="font-semibold">{m.carer!.name}</span>? {label.close} · {days(m)}</span>
                  </label>
                ) : m.carer ? (
                  <span>&ldquo;{m.row.carer}&rdquo; → <span className="font-semibold">{m.carer.name}</span> · {label[m.kind]} · {days(m)}{m.row.start ? ` · ${m.row.start}–${m.row.end}` : " · any time those days"}{m.row.maxHours != null ? ` · max ${m.row.maxHours} h` : ""}{m.row.maxDays != null ? ` · max ${m.row.maxDays} days` : ""}</span>
                ) : (
                  <span>&ldquo;{m.row.carer}&rdquo; (row {m.row.line}): {m.kind === "ambiguous" ? "more than one carer could match – use the full name" : "no carer with this name"}</span>
                )}
              </li>
            ))}
            {preview.invalid.map((x) => (
              <li key={`bad-${x.line}`} className="text-bad">Row {x.line}: {x.reason}</li>
            ))}
          </ul>
          <div className="mt-3 flex gap-2">
            <Button variant="primary" disabled={usable.length === 0} onClick={apply}>Apply to {usable.length} carer{usable.length === 1 ? "" : "s"}</Button>
            <Button onClick={() => setPreview(null)}>Cancel</Button>
          </div>
        </div>
      )}
    </div>
  );
}

// Suggest each carer's working days from the bookings history learned on the Schedules screen.
// Nothing changes until Apply; carers who already have days are unticked so imported days are kept.
function SuggestWorkingDays() {
  const { settings, setSettings, learned } = useApp();
  const [open, setOpen] = useState(false);
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [flexibleTicked, setFlexibleTicked] = useState<Set<string>>(new Set());
  const [applied, setApplied] = useState<number | null>(null);
  const [limitTicked, setLimitTicked] = useState<Set<string>>(new Set());

  const entries = useMemo(() => new Map((learned?.carer_weekdays ?? []).map((e) => [e.carer_id, e])), [learned]);
  const rows = settings.carers.map((c) => {
    const e = entries.get(c.id);
    return { c, e, s: e ? suggestWorkingDays(e, c.max_days_week ?? DEFAULT_MAX_DAYS_WEEK) : null };
  });
  const usable = rows.filter((r) => r.s && r.s.days.length > 0);
  // Days a week: the most days the carer worked in any supplied week, at most 6, where it differs from the limit now.
  const limits = rows.flatMap((r) => {
    const seen = r.e?.max_days_in_a_week;
    if (!r.c.active || !seen) return [];
    const suggested = Math.min(MAX_SUGGESTED_DAYS_WEEK, seen);
    const current = r.c.max_days_week ?? DEFAULT_MAX_DAYS_WEEK;
    return suggested === current ? [] : [{ c: r.c, suggested, current, seen }];
  });
  const limitsChosen = limits.filter((l) => limitTicked.has(l.c.id));
  const flexible = rows.filter((r) => r.c.active && !hasAnyHours(r.c) && !r.s?.days.length);
  const flexibleOptIns = flexible.filter((r) => !isAnyTime(r.c) && flexibleTicked.has(r.c.id));

  function show() {
    setApplied(null);
    setTicked(new Set(usable.filter((r) => isAnyTime(r.c)).map((r) => r.c.id)));
    setFlexibleTicked(new Set());
    setLimitTicked(new Set());
    setOpen(true);
  }
  const chosen = usable.filter((r) => ticked.has(r.c.id));
  const chosenCount = chosen.length + flexibleOptIns.length + limitsChosen.length;
  function apply() {
    const byId = new Map(chosen.map((r) => [r.c.id, r.s!.days]));
    const flexibleIds = new Set(flexibleOptIns.map((r) => r.c.id));
    const limitById = new Map(limitsChosen.map((l) => [l.c.id, l.suggested]));
    setSettings((st) => ({
      ...st,
      carers: st.carers.map((c0) => {
        const c = limitById.has(c0.id) ? { ...c0, max_days_week: limitById.get(c0.id)! } : c0;
        return byId.has(c.id)
          ? applyWorkingDays(c, { line: 0, carer: c.name, days: byId.get(c.id)!, start: null, end: null, maxHours: null, maxDays: null })
          : flexibleIds.has(c.id) && c.active && !hasAnyHours(c) && !isAnyTime(c)
            ? { ...c, available_any_time: true }
            : c;
      }),
    }));
    setApplied(chosenCount);
    setOpen(false);
  }
  const toggle = (id: string) => setTicked((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const unmatched = learned?.carer_weekdays_unmatched ?? 0;

  return (
    <div className="mb-4 rounded-xl border border-line p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold">Suggest working days</span>
        <span className="text-xs text-muted">Fill the days each carer usually works from the past bookings; you choose which to apply.</span>
        <Button onClick={show}>Suggest from bookings</Button>
      </div>
      {applied != null && (
        <p className="mt-2 text-ok" aria-live="polite">Availability updated for {applied} carer{applied === 1 ? "" : "s"}. Download the settings file to keep the changes for next time.</p>
      )}
      {open && !learned?.carer_weekdays && (
        <p className="mt-2 text-warn" aria-live="polite">Learn schedules from past bookings on the Schedules screen for fixed working-day suggestions. Flexible availability can be reviewed below.</p>
      )}
      {open && (
        <div className="mt-3">
          <p className="mb-2 text-xs text-muted">Nothing changes until you apply. Carers who already have working days are not ticked, so their days are kept unless you tick them. Enabling flexible availability requires an individual tick.</p>
          {unmatched > 0 && <p className="mb-2 text-warn">{unmatched} name{unmatched === 1 ? "" : "s"} in the bookings did not match a carer in Settings.</p>}
          <ul className="space-y-1">
            {(learned?.carer_weekdays ? rows : flexible).map(({ c, e, s }) => (
              <li key={c.id} className={e ? "" : "text-muted"}>
                {e && s && s.days.length > 0 ? (
                  <label className="flex flex-wrap items-center gap-2">
                    <input type="checkbox" checked={ticked.has(c.id)} onChange={() => toggle(c.id)} />
                    <span className="font-semibold">{c.name}</span>
                    <span>{s.days.map((d) => DAY_LABELS[d].slice(0, 3)).join(" ")}</span>
                    <span className="text-muted">worked {e.weeks_worked} of {e.weeks_supplied} weeks, about {Math.round(e.avg_hours_per_week_worked)} h a week · {s.reason}{hasAnyHours(c) ? " · already has working days" : ""}</span>
                  </label>
                ) : c.active && !hasAnyHours(c) ? (
                  isAnyTime(c) ? (
                    <span><span className="font-semibold">{c.name}</span>: Flexible · Rota can choose up to {c.max_days_week ?? DEFAULT_MAX_DAYS_WEEK} days a week</span>
                  ) : (
                    <label className="flex flex-wrap items-center gap-2">
                      <input type="checkbox" checked={flexibleTicked.has(c.id)} onChange={(event) => setFlexibleTicked((previous) => {
                        const next = new Set(previous);
                        if (event.target.checked) next.add(c.id); else next.delete(c.id);
                        return next;
                      })} />
                      <span className="font-semibold">{c.name}</span>
                      <span>Currently unavailable. Enable flexible availability: rota can choose up to {c.max_days_week ?? DEFAULT_MAX_DAYS_WEEK} days a week.</span>
                    </label>
                  )
                ) : (
                  <span><span className="font-semibold">{c.name}</span>: {e ? `${s?.reason ?? "no clear days"} – not changed` : "no visits in the bookings supplied – not changed"}</span>
                )}
              </li>
            ))}
          </ul>
          {limits.length > 0 && (
            <div className="mt-3">
              <p className="mb-1 font-semibold">Days a week limit</p>
              <p className="mb-2 text-xs text-muted">The most days each carer worked in any one week of the bookings (at most {MAX_SUGGESTED_DAYS_WEEK}). Saved days are a preference, so this limit is what stops the rota giving a carer too many days.</p>
              <ul className="space-y-1">
                {limits.map((l) => (
                  <li key={l.c.id}>
                    <label className="flex flex-wrap items-center gap-2">
                      <input type="checkbox" checked={limitTicked.has(l.c.id)} onChange={() => setLimitTicked((p) => { const n = new Set(p); if (n.has(l.c.id)) n.delete(l.c.id); else n.add(l.c.id); return n; })} />
                      <span className="font-semibold">{l.c.name}</span>
                      <span>{l.current} → {l.suggested} days a week</span>
                      <span className="text-muted">worked up to {l.seen} days in a week</span>
                    </label>
                  </li>
                ))}
              </ul>
              <div className="mt-2"><Button onClick={() => setLimitTicked(new Set(limits.map((l) => l.c.id)))}>Tick all days-a-week limits</Button></div>
            </div>
          )}
          <div className="mt-3 flex gap-2">
            <Button variant="primary" disabled={chosenCount === 0} onClick={apply}>Apply to {chosenCount} carer{chosenCount === 1 ? "" : "s"}</Button>
            {usable.length > 0 && <Button onClick={() => setTicked(new Set(usable.map((r) => r.c.id)))}>Tick all fixed-day suggestions</Button>}
            <Button onClick={() => setOpen(false)}>Cancel</Button>
          </div>
        </div>
      )}
    </div>
  );
}

function CarersTab() {
  const { settings, setSettings } = useApp();
  const [sel, setSel] = useState<string | null>(settings.carers[0]?.id ?? null);
  const carer = settings.carers.find((c) => c.id === sel) ?? settings.carers[0];
  const patch = (p: Partial<SettingsCarer>) =>
    setSettings((s) => ({ ...s, carers: s.carers.map((c) => (c.id === carer?.id ? { ...c, ...p } : c)) }));
  const incomplete = (c: SettingsCarer) => c.active && (!c.dbs_expiry || !c.training_expiry);

  if (!carer) return <Notice title="No carers yet">Upload a settings file or sync from CareLineLive on the Upload screen.</Notice>;
  return (
    <div>
      <WorkingDaysImport />
      <SuggestWorkingDays />
      <ScrollBox count={settings.carers.length} label="Carers"><table className={tableCls}>
        <caption className="sr-only">Carers. Choose a row to edit.</caption>
        <thead>
          <tr>
            <th scope="col" className={thCls}>Carer</th>
            <th scope="col" className={thCls}>Team</th>
            <th scope="col" className={thCls}>Hours</th>
            <th scope="col" className={thCls}>Max hours</th>
            <th scope="col" className={thCls}>Max days</th>
            <th scope="col" className={thCls}>DBS expiry</th>
            <th scope="col" className={thCls}>Training expiry</th>
            <th scope="col" className={thCls}>Status</th>
          </tr>
        </thead>
        <tbody>
          {settings.carers.map((c) => (
            <tr key={c.id} className={c.id === carer.id ? "bg-brand-soft" : "hover:bg-canvas"}>
              <th scope="row" className={`${tdCls} font-normal`}>
                <button
                  type="button"
                  aria-current={c.id === carer.id ? "true" : undefined}
                  onClick={() => setSel(c.id)}
                  className={`text-left ${c.id === carer.id ? "font-semibold" : ""}`}
                >
                  {c.name}
                </button>
              </th>
              <td className={tdCls}>{c.teams.map(areaLabel).join(", ")}</td>
              <td className={tdCls}>{isAnyTime(c) ? "Any time" : `${DAYS.filter((d) => (c.working_hours[d]?.length ?? 0) > 0).length} days`}</td>
              <td className={tdCls}>{c.weekly_max_hours ?? <span className="text-muted">{DEFAULT_WEEKLY_MAX_HOURS} (default)</span>}</td>
              <td className={tdCls}>{c.max_days_week ?? <span className="text-muted">{DEFAULT_MAX_DAYS_WEEK} (default)</span>}</td>
              <td className={tdCls}>{c.dbs_expiry ?? "-"}</td>
              <td className={tdCls}>{c.training_expiry ?? "-"}</td>
              <td className={tdCls}>
                {!c.active ? (
                  <Badge tone="neutral">Inactive</Badge>
                ) : incomplete(c) ? (
                  <Badge tone="warn" icon={<IconWarning aria-hidden className="h-3 w-3" />}>
                    Incomplete
                  </Badge>
                ) : (
                  <span className="text-muted">Complete</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table></ScrollBox>

      <div className="mt-6 border-t border-line pt-5"><h2 className="mb-3 text-base">{carer.name}</h2>
        <div className="space-y-5">
          <div className="grid gap-4 md:grid-cols-4">
            <Field label="Weekly maximum hours" hint={`Empty: the default, ${DEFAULT_WEEKLY_MAX_HOURS} h.`}>
              <input
                type="number"
                min={0}
                max={80}
                placeholder={`${DEFAULT_WEEKLY_MAX_HOURS}`}
                className={`${inputCls} w-24`}
                value={carer.weekly_max_hours ?? ""}
                onChange={(e) => patch({ weekly_max_hours: e.target.value === "" ? null : Number(e.target.value) })}
              />
            </Field>
            <Field label="Maximum days a week" hint={`Empty: the default, ${DEFAULT_MAX_DAYS_WEEK} days.`}>
              <input
                type="number"
                min={1}
                max={7}
                placeholder={`${DEFAULT_MAX_DAYS_WEEK}`}
                className={`${inputCls} w-24`}
                value={carer.max_days_week ?? ""}
                onChange={(e) => patch({ max_days_week: e.target.value === "" ? null : Math.min(7, Math.max(1, Math.round(Number(e.target.value)))) })}
              />
            </Field>
            <Field label="DBS expiry">
              <input type="date" className={inputCls} value={carer.dbs_expiry ?? ""} onChange={(e) => patch({ dbs_expiry: e.target.value || null })} />
            </Field>
            <Field label="Training expiry">
              <input type="date" className={inputCls} value={carer.training_expiry ?? ""} onChange={(e) => patch({ training_expiry: e.target.value || null })} />
            </Field>
            <Field label="Contract start">
              <input type="date" className={inputCls} value={carer.contract_start_date ?? ""} onChange={(e) => patch({ contract_start_date: e.target.value || null })} />
            </Field>
            <Field label="Contract finish (blank = ongoing)">
              <input type="date" className={inputCls} value={carer.contract_finish_date ?? ""} onChange={(e) => patch({ contract_finish_date: e.target.value || null })} />
            </Field>
            <label className="flex items-center gap-2 self-end pb-1 text-sm">
              <input type="checkbox" className="accent-[#0f7b6c]" checked={carer.active} onChange={(e) => patch({ active: e.target.checked })} />
              Active in planning
            </label>
          </div>
          <Chips label="Skills" options={SKILL_OPTIONS} value={carer.skills} onChange={(skills) => patch({ skills })} />
          <div>
            <label className="mb-2 flex items-center gap-2 text-sm font-semibold">
              <input
                type="checkbox"
                className="accent-[#0f7b6c]"
                checked={isAnyTime(carer)}
                onChange={(e) =>
                  e.target.checked
                    ? patch({ available_any_time: true, working_hours: {} })
                    : patch({
                        available_any_time: false,
                        // With no blocks a carer counts as any time, so start with one 12-hour block.
                        working_hours: hasAnyHours(carer) ? carer.working_hours : { mon: [{ ...DEFAULT_SHIFT }] },
                      })
                }
              />
              Available any time
            </label>
            {isAnyTime(carer) ? (
              <p className="text-sm text-muted">Any time — we&apos;ll suggest this carer&apos;s hours.</p>
            ) : (
              <HoursEditor carer={carer} onChange={(working_hours) => patch({ working_hours })} />
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

function ClientsTab() {
  const { settings, setSettings } = useApp();
  const [sel, setSel] = useState<string | null>(settings.clients[0]?.id ?? null);
  const client = settings.clients.find((c) => c.id === sel) ?? settings.clients[0];
  const patch = (p: Partial<SettingsClient>) =>
    setSettings((s) => ({ ...s, clients: s.clients.map((c) => (c.id === client?.id ? { ...c, ...p } : c)) }));
  if (!client) return <Notice title="No clients yet">Upload a settings file or sync from CareLineLive on the Upload screen.</Notice>;
  const teamCarers = settings.carers.filter((c) => c.teams.includes(client.team));
  return (
    <div>
      <ScrollBox count={settings.clients.length} label="Clients"><table className={tableCls}>
        <caption className="sr-only">Clients. Choose a row to edit.</caption>
        <thead>
          <tr>
            <th scope="col" className={thCls}>Client</th>
            <th scope="col" className={thCls}>Team</th>
            <th scope="col" className={thCls}>Gender preference</th>
            <th scope="col" className={thCls}>Do not send</th>
            <th scope="col" className={thCls}>Bar</th>
            <th scope="col" className={thCls}>Required skills</th>
            <th scope="col" className={thCls}>Time-critical types</th>
          </tr>
        </thead>
        <tbody>
          {settings.clients.map((c) => (
            <tr key={c.id} className={c.id === client.id ? "bg-brand-soft" : "hover:bg-canvas"}>
              <th scope="row" className={`${tdCls} font-normal`}>
                <button
                  type="button"
                  aria-current={c.id === client.id ? "true" : undefined}
                  onClick={() => setSel(c.id)}
                  className={`text-left ${c.id === client.id ? "font-semibold" : ""}`}
                >
                  {c.ref}
                </button>
              </th>
              <td className={tdCls}>{areaLabel(c.team)}</td>
              <td className={tdCls}>{c.gender_preference ?? "-"}</td>
              <td className={tdCls}>{c.do_not_send.length || "-"}</td>
              <td className={tdCls}>{c.safeguarding_bar.length || "-"}</td>
              <td className={tdCls}>{c.required_skills.join(", ") || "-"}</td>
              <td className={tdCls}>{c.time_critical_booking_types.join(", ") || "-"}</td>
            </tr>
          ))}
        </tbody>
      </table></ScrollBox>

      <div className="mt-6 border-t border-line pt-5"><h2 className="mb-3 text-base">{client.ref}</h2>
        <div className="space-y-5">
          <Field label="Gender preference of carer">
            <select
              className={inputCls}
              value={client.gender_preference ?? ""}
              onChange={(e) => patch({ gender_preference: (e.target.value || null) as SettingsClient["gender_preference"] })}
            >
              <option value="">No preference</option>
              <option value="female">Female carers only</option>
              <option value="male">Male carers only</option>
            </select>
          </Field>
          <CarerPicker label="Do not send (a last resort, with a warning)" carers={teamCarers} value={client.do_not_send} onChange={(do_not_send) => patch({ do_not_send })} />
          <CarerPicker label="Safeguarding bar (never booked or suggested)" carers={teamCarers} value={client.safeguarding_bar} onChange={(safeguarding_bar) => patch({ safeguarding_bar })} />
          <Chips label="Required skills" options={SKILL_OPTIONS} value={client.required_skills} onChange={(required_skills) => patch({ required_skills })} />
          <Chips
            label="Time-critical booking types (never moved from the booked time)"
            options={BOOKING_TYPES}
            value={client.time_critical_booking_types}
            onChange={(time_critical_booking_types) => patch({ time_critical_booking_types })}
          />
        </div>
      </div>
    </div>
  );
}

function NumberInput({
  label,
  suffix,
  value,
  onChange,
  allowEmpty,
}: {
  label: string;
  suffix: string;
  value: number | null;
  onChange: (v: number | null) => void;
  allowEmpty?: boolean;
}) {
  return (
    <span className="inline-flex items-center gap-2">
      <input
        type="number"
        aria-label={label}
        min={0}
        className={`${inputCls} w-24`}
        value={value ?? ""}
        placeholder={allowEmpty ? "default" : undefined}
        onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))}
      />
      <span className="text-xs text-muted">{suffix}</span>
    </span>
  );
}

function AgencyTab() {
  const { settings, setSettings } = useApp();
  const a = settings.agency;
  // A late minute may not cost more than a moved one (the service rejects it), so lowering the move cost lowers it too.
  const set = (p: Partial<typeof a>) =>
    setSettings((s) => {
      const agency = { ...s.agency, ...p };
      if (p.move_cost_pence_per_min != null && (agency.late_cost_pence_per_min ?? 0) > p.move_cost_pence_per_min) agency.late_cost_pence_per_min = p.move_cost_pence_per_min;
      return { ...s, agency };
    });
  const rows: { name: string; input: ReactNode; meaning: string }[] = [
    {
      name: "How far a visit may move",
      meaning: "How far a visit that is not time-critical may move.",
      input: <NumberInput label="Visit move window" suffix="minutes either way" value={a.move_window_minutes} onChange={(v) => set({ move_window_minutes: v ?? 30 })} />,
    },
    {
      name: "When a visit can't keep both its time and its carer",
      meaning: "Time-critical visits never move. A moved time is only ever a suggestion for you to approve.",
      input: (
        <span className="flex flex-wrap items-center gap-2">
          <select
            aria-label="When a visit can't keep both its time and its carer"
            className={inputCls}
            value={moveCostChoice(a.move_cost_pence_per_min)}
            onChange={(e) => {
              if (e.target.value === "keep_time") set({ move_cost_pence_per_min: MOVE_COST_KEEP_TIME });
              else if (e.target.value === "balance") set({ move_cost_pence_per_min: MOVE_COST_BALANCE });
            }}
          >
            <option value="keep_time">Keep the time (move only if needed)</option>
            <option value="balance">Balance time and travel</option>
            {moveCostChoice(a.move_cost_pence_per_min) === "custom" && <option value="custom">Custom (set below)</option>}
          </select>
          <NumberInput label="Move cost (advanced)" suffix="p a minute" value={a.move_cost_pence_per_min} onChange={(v) => set({ move_cost_pence_per_min: v ?? MOVE_COST_BALANCE })} />
        </span>
      ),
    },
    {
      name: "Late arrival allowed for back-to-back visits",
      meaning: "When two visits are booked back to back and the travel does not fit, the carer may arrive a few minutes late instead of the visit being moved or given to someone else. The visit keeps its full length, time-critical visits are never late, and every late arrival is listed on the plan for you to approve. Carers already do this in practice.",
      input: (
        <span className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Late arrival allowed for back-to-back visits"
            className={inputCls}
            value={a.late_arrival_minutes ?? 15}
            onChange={(e) => set({ late_arrival_minutes: Number(e.target.value) })}
          >
            <option value={0}>None</option>
            <option value={5}>Up to 5 minutes</option>
            <option value={10}>Up to 10 minutes</option>
            <option value={15}>Up to 15 minutes (recommended)</option>
          </select>
          {(a.late_arrival_minutes ?? 15) > 0 && (
            <NumberInput label="Cost of a late minute (advanced)" suffix="p a minute" value={a.late_cost_pence_per_min ?? 45} onChange={(v) => set({ late_cost_pence_per_min: Math.max(0, Math.min(a.move_cost_pence_per_min, Math.round(v ?? 45))) })} />
          )}
        </span>
      ),
    },
    {
      name: "Morning, tea and bed visits are never late",
      meaning: `They may start up to ${a.never_late_early_minutes ?? 15} minutes early instead. Lunch and other visits keep the late arrival allowance.`,
      input: (
        <span className="flex flex-col gap-2">
          <span className="flex flex-wrap items-center gap-2">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={a.never_late_calls ?? true}
                onChange={(e) => set({ never_late_calls: e.target.checked })}
              />
              Morning, tea and bed visits are never late
            </label>
            {(a.never_late_calls ?? true) && (
              <select
                aria-label="How early a morning, tea or bed visit may start"
                className={inputCls}
                value={a.never_late_early_minutes ?? 15}
                onChange={(e) => set({ never_late_early_minutes: Number(e.target.value) })}
              >
                {[0, 5, 10, 15, 30].map((m) => (
                  <option key={m} value={m}>{m === 0 ? "Not earlier either" : `Up to ${m} minutes early`}</option>
                ))}
              </select>
            )}
          </span>
          {(a.never_late_calls ?? true) && (
            <span className="flex flex-col gap-1">
              <span className="text-xs text-slate-500">Used only when the booking type doesn&apos;t say which call it is</span>
              <span className="flex flex-wrap items-center gap-3">
                {(["morning", "tea", "bed"] as const).map((call) => {
                  const bands = a.call_time_bands ?? DEFAULT_AGENCY.call_time_bands!;
                  const [from, to] = bands[call];
                  const label = call === "morning" ? "Morning" : call === "tea" ? "Tea" : "Bed";
                  const put = (i: 0 | 1, v: string) => {
                    const next: [string, string] = [from, to];
                    next[i] = v;
                    if (v) set({ call_time_bands: { ...bands, [call]: next } });
                  };
                  return (
                    <span key={call} className="flex items-center gap-1">
                      {label}
                      <input type="time" aria-label={`${label} from`} className={inputCls} value={from} onChange={(e) => put(0, e.target.value)} />
                      to
                      <input type="time" aria-label={`${label} until`} className={inputCls} value={to} onChange={(e) => put(1, e.target.value)} />
                    </span>
                  );
                })}
              </span>
            </span>
          )}
        </span>
      ),
    },
    {
      name: "Saved working days",
      meaning: "Preferred: a carer may be planned on a day they do not usually work (never on leave or outside their contract), at the cost below, up to their days-a-week limit. Fixed: saved days only. In the coordinator's rotas for 16-29 Nov, 26% of worked days fell outside the saved days.",
      input: (
        <span className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Saved working days"
            className={inputCls}
            value={a.working_days_mode ?? "preferred"}
            onChange={(e) => set({ working_days_mode: e.target.value as "preferred" | "fixed" })}
          >
            <option value="preferred">Preferred (plan other days when it helps)</option>
            <option value="fixed">Fixed (saved days only)</option>
          </select>
          {(a.working_days_mode ?? "preferred") === "preferred" && (
            <NumberInput label="Cost of a day outside saved days" suffix="£ a carer-day" value={(a.off_pattern_day_pence ?? 1500) / 100} onChange={(v) => set({ off_pattern_day_pence: Math.round((v ?? 15) * 100) })} />
          )}
        </span>
      ),
    },
    {
      name: "Move visits in steps of",
      meaning: "A moved visit starts on this step (15 = :00, :15, :30, :45), like the times you book. A visit left where it was keeps its booked time. Steps leave fewer start times; when a day would leave visits unfilled, those visits alone are retried at exact minutes, so fill is not lost.",
      input: (
        <select
          aria-label="Move visits in steps of"
          className={inputCls}
          value={a.time_step_minutes ?? 15}
          onChange={(e) => set({ time_step_minutes: Number(e.target.value) })}
        >
          <option value={1}>Exact minutes (fills the most)</option>
          <option value={5}>5 minutes</option>
          <option value={10}>10 minutes</option>
          <option value={15}>15 minutes (:00, :15, :30, :45) (recommended)</option>
          <option value={30}>30 minutes</option>
        </select>
      ),
    },
    {
      name: "Value of a familiar carer",
      meaning: "How much it is worth sending a carer the client has seen in the last 4 weeks.",
      input: <NumberInput label="Continuity weight" suffix="£ per visit" value={a.continuity_weight_pence / 100} onChange={(v) => set({ continuity_weight_pence: Math.round((v ?? 10) * 100) })} />,
    },
    {
      name: "Fair hours",
      meaning: "Hours are shared as evenly as possible within each team.",
      input: <span>Each carer in a team gets an equal share</span>,
    },
    {
      name: "Planning time",
      meaning: "Longer can give slightly better suggestions. Also set on the Plan screen.",
      input: <NumberInput label="Search time" suffix="seconds a day" value={a.search_seconds_per_day} onChange={(v) => set({ search_seconds_per_day: v ?? 10 })} />,
    },
    {
      name: "Small time changes we ignore",
      meaning: "A time change this small needs no edit in CareLineLive. Placeholder: confirm with the coordinator / contracts.",
      input: <NumberInput label="Small time changes we ignore (minutes)" suffix="minutes" value={a.arrival_tolerance_minutes} onChange={(v) => set({ arrival_tolerance_minutes: v ?? 15 })} />,
    },
    {
      name: "Areas planned together",
      meaning: "Which teams are planned together. Set for you; read-only.",
      input: a.team_regions ? (
        <ul>
          {Object.keys(a.team_regions).map((area) => (
            <li key={area}>{areaLabel(area)}</li>
          ))}
        </ul>
      ) : (
        <span className="text-muted">Service default</span>
      ),
    },
    {
      name: "How many changes",
      meaning: "Chosen on the Plan screen.",
      input: <span>{({ 300: "More changes", 500: "Fewer changes", 1000: "Balanced (recommended)", 2000: "Only clear wins" } as Record<number, string>)[a.change_cost_pence] ?? "Custom"}</span>,
    },
    {
      name: "Pay rate",
      meaning: "Used to cost travel. Empty uses the standard value.",
      input: <NumberInput label="Pay rate" suffix="p an hour" value={a.pay_pence_per_hour} onChange={(v) => set({ pay_pence_per_hour: v })} allowEmpty />,
    },
    {
      name: "Mileage rate",
      meaning: "Used to cost travel. Empty uses the standard value.",
      input: <NumberInput label="Mileage rate" suffix="p a mile" value={a.mileage_pence_per_mile} onChange={(v) => set({ mileage_pence_per_mile: v })} allowEmpty />,
    },
    {
      name: "Travel time paid",
      meaning: "Whether carers are paid for travel between visits.",
      input: (
        <select
          aria-label="Travel time paid"
          className={inputCls}
          value={a.travel_time_paid == null ? "" : a.travel_time_paid ? "yes" : "no"}
          onChange={(e) => set({ travel_time_paid: e.target.value === "" ? null : e.target.value === "yes" })}
        >
          <option value="">Standard</option>
          <option value="yes">Yes</option>
          <option value="no">No</option>
        </select>
      ),
    },
  ];
  return (
    <table className={tableCls}>
      <caption className="sr-only">Agency settings</caption>
      <thead>
        <tr>
          <th scope="col" className={thCls}>Setting</th>
          <th scope="col" className={thCls}>Value</th>
          <th scope="col" className={thCls}>Meaning</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.name}>
            <th scope="row" className={`${tdCls} w-48 font-semibold`}>{r.name}</th>
            <td className={`${tdCls} w-72`}>{r.input}</td>
            <td className={`${tdCls} text-muted`}>{r.meaning}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function SettingsStep() {
  const { settings, loadSettingsFile, setStep } = useApp();
  const [tab, setTab] = useState<Tab>("carers");
  const [error, setError] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const warnings = useMemo(() => settingsWarnings(settings, new Date().toISOString().slice(0, 10)), [settings]);

  const tabs: { id: Tab; label: string }[] = [
    { id: "carers", label: `Carers (${settings.carers.length})` },
    { id: "clients", label: `Clients (${settings.clients.length})` },
    { id: "agency", label: "Agency" },
  ];

  return (
    <div className="w-full">
      <PageHeader
        title="Settings"
        subtitle="Kept in a settings file you download and upload again next week. It holds personal data."
        actions={
          <>
            <Button onClick={() => fileRef.current?.click()}>
              <IconUpload aria-hidden className="h-4 w-4 text-muted" />
              Upload settings
            </Button>
            <Button onClick={() => downloadText(settingsToJson(settings), "loidis-settings.json", "application/json")}>
              <IconDownload aria-hidden className="h-4 w-4 text-muted" />
              Download settings
            </Button>
            <Button variant="primary" onClick={() => setStep("run")}>
              Continue
              <IconNext aria-hidden className="h-3.5 w-3.5" />
            </Button>
          </>
        }
      />
      <input
        ref={fileRef}
        type="file"
        accept=".json,application/json"
        className="sr-only"
        aria-label="Upload settings file"
        onChange={async (e) => {
          const f = e.target.files?.[0];
          if (f) setError(await loadSettingsFile(f));
          e.target.value = "";
        }}
      />
      {error && (
        <div className="mb-4">
          <Notice tone="bad" title="The settings file could not be used">
            {error}
          </Notice>
        </div>
      )}

      {settings.carers.some((c) => c.active && isAnyTime(c)) && (
        <p className="mb-4 text-sm text-muted">
          {settings.carers.filter((c) => c.active && isAnyTime(c)).length} carer(s) are available any time; we&apos;ll suggest their hours.
        </p>
      )}
      {warnings.length > 0 && (
        <details className="mb-5 rounded-xl bg-warn-soft px-4 py-3 text-sm">
          <summary className="flex cursor-pointer items-center gap-2 font-semibold">
            <IconWarning aria-hidden className="h-4 w-4 text-warn" />
            {warnings.length} thing(s) to check before planning
          </summary>
          <ul className="mt-2 list-disc space-y-0.5 pl-6 text-muted">
            {warnings.map((w) => (
              <li key={w.code}>{w.message}</li>
            ))}
          </ul>
        </details>
      )}

      <div role="tablist" aria-label="Settings sections" className="mb-4 inline-flex gap-0.5 rounded-lg bg-hover p-0.5">
        {tabs.map((t) => (
          <button
            key={t.id}
            role="tab"
            id={`tab-${t.id}`}
            aria-selected={tab === t.id}
            aria-controls={`panel-${t.id}`}
            type="button"
            onClick={() => setTab(t.id)}
            className={`h-8 rounded-md px-3 text-sm ${tab === t.id ? "bg-surface font-semibold text-ink shadow-sm" : "text-muted hover:text-ink"}`}
          >
            {t.label}
          </button>
        ))}
      </div>
      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`} className="panel p-6">
        {tab === "carers" && <CarersTab />}
        {tab === "clients" && <ClientsTab />}
        {tab === "agency" && <AgencyTab />}
      </div>
    </div>
  );
}
