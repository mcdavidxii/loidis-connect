"use client";

import { useEffect, useId, useRef, useState } from "react";
import { areaLabel } from "@/lib/areas";
import { allSelected, type ExportSelection, type ExportUniverse } from "@/lib/exportOptions";
import { DAYS, DAY_LABELS } from "@/lib/types";
import { Button, inputCls } from "./ui";

interface Item {
  id: string;
  label: string;
  sub?: string;
}

// A button that opens a searchable checkbox list. Nothing is hidden from the keyboard:
// Escape closes it and returns focus to the button.
function MultiSelect({ label, items, selected, onChange }: { label: string; items: Item[]; selected: string[]; onChange: (ids: string[]) => void }) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const box = useRef<HTMLDivElement>(null);
  const btn = useRef<HTMLButtonElement>(null);
  const uid = useId();

  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    const esc = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        btn.current?.focus();
      }
    };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", esc);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", esc);
    };
  }, [open]);

  const sel = new Set(selected);
  const needle = q.trim().toLowerCase();
  const shown = needle ? items.filter((i) => i.label.toLowerCase().includes(needle) || (i.sub ?? "").toLowerCase().includes(needle)) : items;
  const summary = selected.length >= items.length ? `All (${items.length})` : selected.length === 0 ? "None" : `${selected.length} of ${items.length}`;
  const toggle = (id: string) => onChange(sel.has(id) ? selected.filter((x) => x !== id) : [...selected, id]);

  return (
    <div className="relative" ref={box}>
      <span className="mb-1 block text-xs text-muted">{label}</span>
      <button
        ref={btn}
        type="button"
        aria-expanded={open}
        aria-controls={`${uid}-list`}
        onClick={() => setOpen(!open)}
        className={`${inputCls} flex min-w-44 items-center justify-between gap-2 text-left hover:bg-hover`}
      >
        <span className="truncate">{summary}</span>
        <span aria-hidden className="text-muted">▾</span>
      </button>
      {open && (
        <div id={`${uid}-list`} role="group" aria-label={label} className="absolute left-0 top-full z-30 mt-1 w-72 rounded-xl border border-line bg-surface p-3 text-sm shadow-xl">
          {items.length > 8 && (
            <input type="search" aria-label={`Search ${label.toLowerCase()}`} placeholder="Search" value={q} onChange={(e) => setQ(e.target.value)} className={`${inputCls} mb-2 w-full`} />
          )}
          <div className="mb-2 flex gap-2">
            <Button className="!h-7 !px-2 text-xs" onClick={() => onChange(items.map((i) => i.id))}>Select all</Button>
            <Button className="!h-7 !px-2 text-xs" onClick={() => onChange([])}>Clear</Button>
          </div>
          <ul className="max-h-60 space-y-0.5 overflow-auto">
            {shown.map((i) => (
              <li key={i.id}>
                <label className="flex cursor-pointer items-center gap-2 rounded-md px-1 py-1 hover:bg-hover">
                  <input type="checkbox" className="h-4 w-4 accent-[#0f7b6c]" checked={sel.has(i.id)} onChange={() => toggle(i.id)} />
                  <span className="truncate">{i.label}</span>
                  {i.sub && i.sub !== i.label && <span className="ml-auto text-xs text-muted">{i.sub}</span>}
                </label>
              </li>
            ))}
            {shown.length === 0 && <li className="px-1 py-1 text-muted">No match.</li>}
          </ul>
        </div>
      )}
    </div>
  );
}

// The choices that decide what the preview shows and what the downloads hold, laid out like
// CareLineLive's Roster Plan form (team(s), clients) with carers, days and changes only added.
export function ExportOptions({
  universe,
  value,
  onChange,
  improve,
  visits,
  total,
}: {
  universe: ExportUniverse;
  value: ExportSelection;
  onChange: (v: ExportSelection) => void;
  improve: boolean;
  visits: number;
  total: number;
}) {
  const set = (p: Partial<ExportSelection>) => onChange({ ...value, ...p });
  const toggleDay = (d: number) => set({ days: value.days.includes(d) ? value.days.filter((x) => x !== d) : [...value.days, d].sort() });
  return (
    <div>
      <div className="flex flex-wrap items-end gap-4">
        <MultiSelect label="Team(s) this plan applies to" items={universe.teams.map((t) => ({ id: t, label: areaLabel(t) }))} selected={value.teams} onChange={(teams) => set({ teams })} />
        <MultiSelect label="Clients included in the plan" items={universe.clients} selected={value.clients} onChange={(clients) => set({ clients })} />
        <MultiSelect label="Carers" items={universe.carers} selected={value.carers} onChange={(carers) => set({ carers })} />
        <div>
          <span className="mb-1 block text-xs text-muted" id="export-days">Days</span>
          <div role="group" aria-labelledby="export-days" className="flex gap-1">
            {DAYS.map((d, i) => (
              <button
                key={d}
                type="button"
                aria-pressed={value.days.includes(i)}
                aria-label={DAY_LABELS[d]}
                onClick={() => toggleDay(i)}
                className={`h-9 rounded-lg border px-2.5 text-sm capitalize ${value.days.includes(i) ? "border-brand bg-brand-soft font-semibold text-ink" : "border-line bg-surface text-muted hover:bg-hover"}`}
              >
                {d}
              </button>
            ))}
          </div>
        </div>
        {improve && (
          <label className="flex h-9 items-center gap-2 text-sm">
            <input type="checkbox" className="h-4 w-4 accent-[#0f7b6c]" checked={value.changesOnly} onChange={(e) => set({ changesOnly: e.target.checked })} />
            Changes only
          </label>
        )}
        <Button variant="ghost" onClick={() => onChange(allSelected(universe))}>Reset</Button>
      </div>
      <p className="mt-3 text-sm font-semibold" aria-live="polite">
        {visits} {visits === 1 ? "visit" : "visits"} selected{visits !== total ? <span className="font-normal text-muted"> of {total}</span> : null}
      </p>
    </div>
  );
}
