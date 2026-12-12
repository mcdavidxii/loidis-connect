"use client";

import { useRef, useState } from "react";
import { checkVisitTimes } from "@/lib/api";
import { niceDate } from "@/lib/time";
import { DAY_LABELS, type DayKey, type QualityGroup, type QualityPunctuality, type QualityResult } from "@/lib/types";
import { useApp } from "./AppProvider";
import { IconTimeCritical, IconUpload } from "./icons";
import { Button, Notice, Section, tableCls, tdCls, thCls } from "./ui";

const pc = (n: number, d: number) => (d ? `${Math.round((100 * n) / d)}%` : "-");
const mins = (v: number | null | undefined) => (v == null ? "-" : `${v > 0 ? "+" : ""}${v}`);

function Table({ title, rows, label }: { title: string; rows: QualityGroup[]; label: (k: string) => string }) {
  if (!rows.length) return null;
  return (
    <div className="min-w-0">
      <p className="mb-1 text-sm font-semibold">{title}</p>
      <table className={tableCls}>
        <thead>
          <tr>
            <th className={thCls}>&nbsp;</th>
            <th className={`${thCls} text-right`}>Visits</th>
            <th className={`${thCls} text-right`}>Median (min)</th>
            <th className={`${thCls} text-right`}>Not over 15 late</th>
            <th className={`${thCls} text-right`}>Missed</th>
            <th className={`${thCls} text-right`}>Shortened</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((g) => (
            <tr key={g.key}>
              <td className={tdCls}>{label(g.key)}</td>
              <td className={`${tdCls} text-right`}>{g.visits}</td>
              <td className={`${tdCls} text-right`}>{mins(g.median)}</td>
              <td className={`${tdCls} text-right`}>{g.up_to_15_pct == null ? "-" : `${Math.round(g.up_to_15_pct)}%`}</td>
              <td className={`${tdCls} text-right`}>{g.missed}</td>
              <td className={`${tdCls} text-right`}>{g.shortened}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Bars({ rows }: { rows: { key: string; label: string; n: number; pct: number | null }[] }) {
  return (
    <ul className="space-y-1 text-sm">
      {rows.map((b) => (
        <li key={b.key} className="flex items-center gap-2">
          <span className="w-52 shrink-0">{b.label}</span>
          <span className="h-2 flex-1 rounded bg-line" aria-hidden>
            <span className="block h-2 rounded bg-brand" style={{ width: `${Math.min(100, b.pct ?? 0)}%` }} />
          </span>
          <span className="w-20 shrink-0 text-right">{b.n} ({b.pct == null ? "-" : `${Math.round(b.pct)}%`})</span>
        </li>
      ))}
    </ul>
  );
}

function b2bText(p: QualityPunctuality) {
  return p.n ? `${p.n} visits, median ${mins(p.median)} min, ${p.late_over_15_pct ?? 0}% more than 15 minutes late` : "none";
}

// Plan against actual: the real check-in times from a CareLineLive visit times report.
// Counts only; nothing here changes a plan.
export function QualityCheck() {
  const { bookings } = useApp();
  const [files, setFiles] = useState<File[]>([]);
  const [usePlan, setUsePlan] = useState(false);
  const [result, setResult] = useState<QualityResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);

  async function run() {
    if (!files.length) return;
    setBusy(true); setError(null);
    try {
      setResult(await checkVisitTimes(files, usePlan ? bookings : null));
    } catch (e) {
      setResult(null);
      setError(e instanceof Error ? e.message : "The check failed.");
    } finally { setBusy(false); }
  }

  const r = result;
  const p = r?.punctuality;
  const worst = r ? [...r.visits].filter((v) => v.punctuality != null).sort((a, b) => (b.punctuality ?? 0) - (a.punctuality ?? 0)).slice(0, 10) : [];
  return (
    <Section
      title="Check against actual times"
      icon={<IconTimeCritical />}
      info="Upload the CareLineLive Visit Times report (xlsx) for a week. It shows how the visits actually went against the booked times. Only counts and times are shown; nothing is changed."
    >
      <div className="flex flex-wrap items-center gap-3">
        <input ref={input} type="file" accept=".xlsx" multiple className="hidden" onChange={(e) => { setFiles(Array.from(e.target.files ?? [])); setResult(null); }} />
        <Button onClick={() => input.current?.click()}><IconUpload /> Choose visit times report</Button>
        <span className="text-sm text-muted">{files.length ? files.map((f) => f.name).join(", ") : "No report chosen"}</span>
        {bookings && (
          <label className="flex items-center gap-1.5 text-sm">
            <input type="checkbox" checked={usePlan} onChange={(e) => setUsePlan(e.target.checked)} /> Compare with the bookings file loaded
          </label>
        )}
        <Button variant="primary" onClick={run} disabled={!files.length || busy}>{busy ? "Checking..." : "Check"}</Button>
      </div>
      {error && <div className="mt-3"><Notice tone="bad">{error}</Notice></div>}
      {r && p && (
        <div className="mt-5 space-y-6">
          <p className="text-sm text-muted">
            {niceDate(r.period.from)} to {niceDate(r.period.to)}. {r.counts.past} visits are already past ({r.counts.future} still to come and not counted).
          </p>
          <div>
            <p className="mb-1 text-sm font-semibold">Arrival against the booked start ({p.n} carer visits with a check-in)</p>
            <p className="mb-2 text-sm">
              Median {mins(p.median)} min ({p.median != null && p.median > 0 ? "late" : "early"}), 9 in 10 arrive by {mins(p.p90)} min.
              No more than 5 minutes late: {pc(p.up_to_5, p.n)}. 10 minutes: {pc(p.up_to_10, p.n)}. 15 minutes: {pc(p.up_to_15, p.n)}.
              More than 15 minutes late: {p.late_over_15}. More than 5 minutes early: {p.early_over_5}.
            </p>
            <Bars rows={p.buckets} />
          </div>
          <div>
            <p className="mb-1 text-sm font-semibold">Visits straight after a different client</p>
            <p className="text-sm">Booked within {r.back_to_back.gap_minutes} minutes of the carer&apos;s last visit: {b2bText(r.back_to_back.back_to_back)}.</p>
            <p className="text-sm">All other visits: {b2bText(r.back_to_back.other)}.</p>
          </div>
          <div>
            <p className="mb-1 text-sm font-semibold">Time spent against the booked length ({r.duration.n} visits)</p>
            <Bars rows={r.duration.buckets} />
            <p className="mt-1 text-xs text-muted">
              {r.duration.forgotten_checkouts} visits were left out because the check-out looks forgotten (over {r.duration.excluded_over_minutes} minutes from the booked length, or missing).
            </p>
          </div>
          <div className="text-sm">
            <p className="mb-1 font-semibold">Missed and no check-in</p>
            <p>Missed: {r.counts.missed}. No check-in: {r.counts.no_checkin}, of which second carers on a double-up {r.counts.no_checkin_second_carer} (they usually do not check in) and single carers {r.counts.no_checkin_single}.</p>
          </div>
          {r.plan && (
            <div className="text-sm">
              <p className="mb-1 font-semibold">Planned carer against who went</p>
              <p>Of {r.plan.visits_with_arrival} carer visits with a check-in: the planned carer {r.plan.same_carer}, a different carer {r.plan.different_carer}, no matching booking {r.plan.no_plan_found}.</p>
            </div>
          )}
          <div className="grid gap-6 desk:grid-cols-2">
            <Table title="By branch" rows={r.by_team} label={(k) => k} />
            <Table title="By time of day" rows={r.by_window} label={(k) => (k.includes("-") ? `${k.replace("-", ":00 to ")}:00` : k)} />
            <Table title="By visit type" rows={r.by_type} label={(k) => k} />
            <Table title="By day" rows={r.by_day} label={(k) => DAY_LABELS[k as DayKey] ?? k} />
          </div>
          {worst.length > 0 && (
            <div>
              <p className="mb-1 text-sm font-semibold">Latest arrivals</p>
              <table className={tableCls}>
                <thead>
                  <tr><th className={thCls}>Date</th><th className={thCls}>Booked</th><th className={thCls}>Branch</th><th className={thCls}>Type</th><th className={`${thCls} text-right`}>Minutes late</th></tr>
                </thead>
                <tbody>
                  {worst.map((v) => (
                    <tr key={v.i}><td className={tdCls}>{niceDate(v.date)}</td><td className={tdCls}>{v.start}</td><td className={tdCls}>{v.team}</td><td className={tdCls}>{v.type}</td><td className={`${tdCls} text-right`}>{v.punctuality}</td></tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <Notice>Shortened and missed visits are for a manager to review against commissioned visit lengths.</Notice>
        </div>
      )}
    </Section>
  );
}
