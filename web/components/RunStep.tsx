"use client";

import { useEffect, useRef, useState } from "react";
import { preflightRun } from "@/lib/api";
import { DAY_LABELS, type PreflightResult, type SettingsFile } from "@/lib/types";
import { addDays, niceDate } from "@/lib/time";
import { isMonday, mondayOf, nextMondays, todayIso } from "@/lib/schedules";
import { useApp } from "./AppProvider";
import { IconLock, IconPlay, IconRerun, IconSchedule, IconSliders, IconSparkles, IconTimeCritical, IconWarning } from "./icons";
import { Button, Notice, PageHeader, RadioRow, Section, inputCls, tableCls, tdCls, thCls } from "./ui";

const COSTS: { pence: number; label: string; text: string }[] = [
  { pence: 300, label: "More changes", text: "Biggest savings, longest list" },
  { pence: 500, label: "Fewer changes", text: "Most of the savings, a shorter list" },
  { pence: 1000, label: "Balanced (recommended)", text: "Changes that clearly help, without a long list" },
  { pence: 2000, label: "Only clear wins", text: "Fewest edits in CareLineLive" },
];

const SEARCH = [
  { s: 10, label: "Quick", text: "10 seconds per daily search" },
  { s: 30, label: "Thorough", text: "30 seconds per daily search" },
];

const ISSUE_LABELS: Record<string, string> = {
  day_off: "Booked on a saved day off", outside_hours: "Booked outside saved hours",
  inactive: "Marked inactive in Settings", unmatched: "Booking name is not matched to a saved carer",
  weekly_hours: "Booked hours exceed the saved weekly limit", weekly_days: "Booked days exceed the saved weekly day limit",
  contract_dates: "Booked outside saved contract dates",
};

function AvailabilityReview({ result }: { result: PreflightResult }) {
  const hours = (n: number) => `${Number(n.toFixed(1))}h`;
  return (
    <div className="space-y-4">
      <Notice tone={result.summary.issues ? "warn" : "info"} title={`${result.summary.issues} availability flag(s) across ${result.summary.affected_carers} carer(s)`}>{result.disclaimer}</Notice>
      {(result.summary.over_48_hours ?? 0) > 0 && (
        <Notice tone="warn" title={`${result.summary.over_48_hours} booked carer(s) are over 48 hours a week`}>
          Over 48 hours needs an opt-out check under the Working Time Regulations (an HR check; not a block here). The weekly maximum in Settings still applies.{result.summary.over_48_hours_carers?.length ? ` Carer ids: ${result.summary.over_48_hours_carers.join(", ")}.` : ""}
        </Notice>
      )}
      {result.summary.working_days_mode === "preferred" && (result.summary.carer_days_off_pattern ?? 0) > 0 && (
        <p className="text-sm">{result.summary.carer_days_off_pattern} booked carer-day(s) fall outside the carers&apos; saved working days. Saved days are a preference, so these are allowed.</p>
      )}
      <p className="text-sm">{result.summary.visits} bookings · {result.summary.assigned_carers} booked carers · week starting {niceDate(result.week_start)}</p>
      <div className="overflow-x-auto">
        <table className={tableCls}>
          <caption className="mb-2 text-left font-semibold">Staffing by actual booking branch and day</caption>
          <thead><tr><th scope="col" className={thCls}>Branch / date</th><th scope="col" className={thCls}>Booked carers</th><th scope="col" className={thCls}>Allowed by saved availability</th></tr></thead>
          <tbody>{result.branches.map((row) => (
            <tr key={`${row.branch}-${row.date}`}>
              <th scope="row" className={`${tdCls} font-medium`}>{row.branch || "Branch not set"}<br />{DAY_LABELS[row.day]} {niceDate(row.date)}</th>
              <td className={tdCls}>{row.booked_carers.join(", ") || "None"}<div className="text-muted">{hours(row.booked_hours)} booked</div></td>
              <td className={tdCls}>{row.eligible_carers.join(", ") || "None"}<div className="text-muted">{hours(row.eligible_hours)} saved availability</div></td>
            </tr>
          ))}</tbody>
        </table>
      </div>
      <p className="text-xs text-muted">Allowed staffing shows saved branch membership and availability, not a guarantee that every visit can be covered. Weekly limits, travel and visit rules still apply.</p>
      <details>
        <summary className="cursor-pointer font-semibold">Booked carers: days off, limits and flags</summary>
        <ul className="mt-3 space-y-3 text-sm">{result.carers.map((carer, i) => (
          <li key={`${carer.carer_id ?? "unmatched"}-${i}`} className="rounded-md border border-line p-3">
            <p className="font-semibold">{carer.name}{!carer.carer_id && " — unmatched"}</p>
            <p>{hours(carer.booked_hours)} booked over {carer.booked_days.length} days. Saved weekly limit: {carer.weekly_max_hours === null ? "not matched" : hours(carer.weekly_max_hours)}; day limit: {carer.max_days_week ?? "not matched"}.</p>
            <p>Saved days off: {carer.carer_id ? carer.saved_days_off.map((day) => DAY_LABELS[day]).join(", ") || "none" : "unknown until matched"}.</p>
            {carer.booked_by_day && <p>Booked by day: {carer.booked_by_day.map((d) => `${DAY_LABELS[d.day]} ${hours(d.hours)}`).join(", ")}.</p>}
            {carer.issues.length > 0 && <ul className="mt-1 list-disc pl-5">{carer.issues.map((issue, index) => <li key={index}>{ISSUE_LABELS[issue.code] ?? "Check saved availability"}{issue.date ? ` · ${niceDate(issue.date)}` : ""}{issue.start ? ` ${issue.start}` : ""}{issue.branch ? ` · ${issue.branch}` : ""}</li>)}</ul>}
          </li>
        ))}</ul>
      </details>
    </div>
  );
}

export function RunStep() {
  const app = useApp();
  const { mode, setMode, settings, setSettings, running, runState, runError, bookings, locks, source, setSource, weekStart, setWeekStart, draftFile } = app;
  const fromSchedules = source === "schedules";
  const sch = settings.client_schedules;
  const scheduleCounts = {
    confirmed: settings.clients.filter((c) => sch[c.id]?.confirmed).length,
    unconfirmed: settings.clients.filter((c) => sch[c.id] && !sch[c.id].confirmed).length,
    missing: settings.clients.filter((c) => !sch[c.id]).length,
  };
  const weekValid = isMonday(weekStart);
  const thisMonday = mondayOf(todayIso());
  const weekStarted = weekValid && weekStart <= thisMonday;
  const weekInPast = weekValid && weekStart < thisMonday;
  // Any picked date snaps to the Monday of its week; a cleared or invalid value is ignored by the Monday check.
  const pickWeek = (iso: string) => setWeekStart(/^\d{4}-\d{2}-\d{2}$/.test(iso) && !Number.isNaN(Date.parse(iso)) ? mondayOf(iso) : "");
  const canRun = fromSchedules ? settings.clients.length > 0 && weekValid : Boolean(bookings);
  const lockCount = Object.keys(locks).length;
  const pct = Math.round((runState?.progress ?? 0) * 100);
  const needsReview = mode === "improve" && !fromSchedules;
  const request = useRef<AbortController | null>(null);
  const [preview, setPreview] = useState<{
    bookings: File; settings: SettingsFile; draft: File | null; signal: AbortSignal;
    result?: PreflightResult; error?: string;
  } | null>(null);
  const currentPreview = needsReview && preview?.bookings === bookings && preview?.settings === settings && preview?.draft === draftFile && !preview.signal.aborted ? preview : null;
  const checking = Boolean(currentPreview && !currentPreview.result && !currentPreview.error);
  useEffect(() => () => { request.current?.abort(); request.current = null; }, [bookings, settings, draftFile, mode, source]);

  async function reviewAvailability() {
    if (!bookings || running || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    const inputs = { bookings, settings, draft: draftFile, signal: controller.signal };
    setPreview(inputs);
    try {
      const result = await preflightRun(bookings, settings, controller.signal);
      if (!controller.signal.aborted) setPreview({ ...inputs, result });
    } catch {
      if (!controller.signal.aborted) setPreview({ ...inputs, error: "The availability review could not be completed. Check the bookings and settings, then try again." });
    } finally {
      if (request.current === controller) request.current = null;
    }
  }

  return (
    <div className="w-full">
      <PageHeader
        title="Plan"
        subtitle="These are suggestions. You make every change in CareLineLive yourself."
        actions={
          <>
            {app.result && !running && <Button onClick={() => app.setStep("review")}>Back to suggestions</Button>}
            <Button variant="primary" onClick={() => void (needsReview ? reviewAvailability() : app.start())} disabled={!canRun || running || checking}>
              {app.result ? <IconRerun aria-hidden className="h-4 w-4" /> : <IconPlay aria-hidden className="h-4 w-4" />}
              {running ? "Planning" : checking ? "Reviewing availability" : needsReview ? "Review availability before planning" : app.result ? "Make suggestions again" : "Make suggestions"}
            </Button>
          </>
        }
      />

      {!fromSchedules && !bookings && (
        <div className="mb-6">
          <Notice tone="warn" title="No bookings file yet">
            Upload the week&apos;s bookings CSV first.{" "}
            <button type="button" className="text-brand-strong underline" onClick={() => app.setStep("upload")}>
              Go to Upload
            </button>
          </Notice>
        </div>
      )}

      <Section title="What do you want to plan?" icon={<IconSchedule />}>
        <fieldset className="grid gap-2 md:grid-cols-2">
          <legend className="sr-only">What to plan</legend>
          <RadioRow name="source" checked={!fromSchedules} onChange={() => setSource("bookings")} title="This week's bookings" text="Upload them on the Upload screen" />
          <RadioRow name="source" checked={fromSchedules} onChange={() => setSource("schedules")} title="A future week from client schedules (draft)" text="Plan a week CareLineLive has not generated yet" />
        </fieldset>
        {fromSchedules && (
          <div className="mt-4 space-y-3">
            <div className="text-sm">
              <label htmlFor="week-start" className="mb-1 block font-semibold">Week starting (Monday)</label>
              <div className="flex flex-wrap items-center gap-2">
                <input id="week-start" type="date" className={`${inputCls} w-full max-w-[12rem]`} value={weekStart} onChange={(e) => pickWeek(e.target.value)} aria-describedby="week-range" />
                <Button onClick={() => setWeekStart(thisMonday)}>This week</Button>
                <Button onClick={() => setWeekStart(nextMondays(1)[0])}>Next week</Button>
              </div>
              <p id="week-range" className="mt-1 text-muted" aria-live="polite">
                {weekValid ? `Mon ${niceDate(weekStart)} to Sun ${niceDate(addDays(weekStart, 6))}` : "Choose a date. Any day works; the week starts on its Monday."}
              </p>
            </div>
            {weekStarted ? (
              <Notice tone="warn" title={weekInPast ? "This week is in the past" : "This week has already started"}>
                CareLineLive may already have real bookings for this week. This draft is for comparison and planning only.
              </Notice>
            ) : (
              <p className="text-sm text-muted">This is a draft until CareLineLive generates the week. Plan the real bookings when they exist, and check them against this draft.</p>
            )}
            <dl className="flex flex-wrap gap-x-8 gap-y-2">
              <div>
                <dt className="text-xs text-muted">Clients with confirmed schedules</dt>
                <dd className="text-base font-semibold">{scheduleCounts.confirmed}</dd>
              </div>
              <div>
                <dt className="text-xs text-muted">Not confirmed yet</dt>
                <dd className="text-base font-semibold">{scheduleCounts.unconfirmed}</dd>
              </div>
              <div>
                <dt className="text-xs text-muted">No schedule (left out)</dt>
                <dd className="text-base font-semibold">{scheduleCounts.missing}</dd>
              </div>
            </dl>
            {(scheduleCounts.unconfirmed > 0 || scheduleCounts.missing > 0) && (
              <Notice tone="warn" title="Some schedules need attention">
                <button type="button" className="text-brand-strong underline" onClick={() => app.setStep("schedules")}>
                  Go to Schedules
                </button>{" "}
                to confirm or add them.
              </Notice>
            )}
          </div>
        )}
      </Section>

      <Section title="What do you want?" icon={<IconSparkles />}>
        <fieldset className="grid gap-2 md:grid-cols-2">
          <legend className="sr-only">What to plan</legend>
          <RadioRow name="mode" checked={mode === "new"} onChange={() => setMode("new")} title="Plan the whole week" text={fromSchedules ? "A draft is always the whole week" : draftFile ? "Not available while a draft is uploaded" : "Plan every booking from scratch"} disabled={fromSchedules || Boolean(draftFile)} />
          <RadioRow name="mode" checked={mode === "improve" && !fromSchedules} onChange={() => setMode("improve")} title="Improve my rota" text={draftFile ? "Chosen because you uploaded a draft to check against" : "Suggest a short list of changes to your rota"} disabled={fromSchedules} />
        </fieldset>
      </Section>

      {mode === "improve" && !fromSchedules && (
        <Section
          title="How many changes?"
          icon={<IconSliders />}
          info="A change is only suggested if it saves enough to be worth making by hand. The options mean about £3, £5, £10 or £20 saved per change; a carer's paid time costs about 21p a minute, so £10 is roughly 48 minutes. A lower amount gives a longer list."
        >
          <fieldset className="grid gap-2 md:grid-cols-2 desk:grid-cols-4">
            <legend className="sr-only">How many changes</legend>
            {COSTS.map((c) => (
              <RadioRow
                key={c.pence}
                name="change-cost"
                checked={settings.agency.change_cost_pence === c.pence}
                onChange={() => setSettings((s) => ({ ...s, agency: { ...s.agency, change_cost_pence: c.pence } }))}
                title={c.label}
                text={c.text}
              />
            ))}
          </fieldset>
        </Section>
      )}

      {needsReview && (
        <Section title="Review availability before improving" icon={<IconWarning />}>
          <p className="mb-3 text-sm text-muted">Compare this CSV with the availability currently in Settings. Check saved days off, hours and day limits before asking for suggestions. This review does not fetch leave or availability from CareLineLive.</p>
          {checking && <p role="status" className="text-sm">Checking bookings against saved availability…</p>}
          {currentPreview?.error && <Notice tone="bad" title="Availability review did not finish">{currentPreview.error}</Notice>}
          {currentPreview?.result && <AvailabilityReview result={currentPreview.result} />}
          {currentPreview?.result && (
            <div className="mt-4 flex flex-wrap items-center gap-3">
              <Button onClick={() => app.setStep("settings")}>Check or edit Settings</Button>
              <Button variant="primary" disabled={running} onClick={() => void app.start()}>I have reviewed availability — make suggestions</Button>
            </div>
          )}
        </Section>
      )}

      <Section title="Planning time" icon={<IconTimeCritical />}>
        {needsReview && <p className="mb-3 text-sm text-muted">Improve runs several daily searches to validate and retain starting coverage, then try repairs.</p>}
        <fieldset className="grid gap-2 md:grid-cols-2">
          <legend className="sr-only">Planning time</legend>
          {SEARCH.map((o) => (
            <RadioRow
              key={o.s}
              name="search-time"
              checked={settings.agency.search_seconds_per_day === o.s}
              onChange={() => setSettings((st) => ({ ...st, agency: { ...st.agency, search_seconds_per_day: o.s } }))}
              title={o.label}
              text={o.text}
            />
          ))}
        </fieldset>
      </Section>

      {lockCount > 0 && (
        <p className="mb-6 flex items-center gap-1.5 text-sm text-muted">
          <IconLock aria-hidden className="h-4 w-4" />
          {lockCount} booking(s) kept with a carer in the next plan.
        </p>
      )}

      {runState && (running || runError) && (
        <div className="mb-6">
          <div className="mb-1 flex justify-between text-sm">
            <span aria-live="polite">{runState.message}</span>
            <span>{pct}%</span>
          </div>
          <div
            role="progressbar"
            aria-label="Planning progress"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={pct}
            className="h-2 overflow-hidden rounded-md bg-hover"
          >
            <div className="h-full bg-brand transition-all" style={{ width: `${pct}%` }} />
          </div>
        </div>
      )}
      {runError && <Notice tone="bad" title="Planning did not finish">{runError}</Notice>}
    </div>
  );
}
