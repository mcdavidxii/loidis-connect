"use client";

import { useMemo, useState } from "react";
import { exportUrl } from "@/lib/api";
import { allSelected, countVisits, filterReports, toQuery, universeOf, type ExportSelection } from "@/lib/exportOptions";
import { settingsToJson } from "@/lib/settings";
import { niceDate } from "@/lib/time";
import { useApp } from "./AppProvider";
import { ExportOptions } from "./ExportOptions";
import { IconDownload, IconFileSheet, IconFileText, IconListChecks, IconPrint, IconSliders, IconSync } from "./icons";
import { Roster } from "./Roster";
import { downloadText } from "./SettingsStep";
import { Button, Notice, PageHeader, Section, tableCls, tdCls, thCls } from "./ui";
import { Worksheet } from "./Worksheet";

const linkCls =
  "inline-flex h-8 items-center justify-center gap-1.5 rounded-md border border-line bg-surface px-3 text-sm font-semibold text-ink hover:bg-hover";

const PREVIEW_FILE = {
  client: { file: "entry-by-client.csv", use: "for a Roster Plan in CareLineLive" },
  carer: { file: "entry-by-carer.csv", use: "for the live roster" },
} as const;

// Print only the preview, landscape. The other sections carry "not-preview" (see globals.css).
function printPreview() {
  const style = document.createElement("style");
  style.textContent = "@page { size: landscape; }";
  document.head.appendChild(style);
  document.body.dataset.print = "preview";
  const done = () => {
    delete document.body.dataset.print;
    style.remove();
    window.removeEventListener("afterprint", done);
  };
  window.addEventListener("afterprint", done);
  window.print();
}

export function ExportStep() {
  const { result, runId, settings, setStep } = useApp();
  const universe = useMemo(() => universeOf(result?.teams ?? {}), [result]);
  const [sel, setSel] = useState<ExportSelection | null>(null);
  const [group, setGroup] = useState<"client" | "carer">("client");
  const selection = sel ?? allSelected(universe);
  if (!result || !runId) {
    return (
      <div className="w-full">
        <PageHeader title="Export" />
        <Notice title="Nothing to export yet">Make suggestions first.</Notice>
      </div>
    );
  }
  const weekStart = Object.values(result.teams)[0]?.week_start ?? "";
  const improve = result.mode === "improve";
  const handoffNeedsReview = Object.values(result.teams).some((report) => report.handoff_issues?.length);
  const filtered = filterReports(result.teams, selection, universe, result.mode);
  const selectedVisits = countVisits(filtered);
  const totalVisits = countVisits(result.teams);
  const query = toQuery(selection, universe, result.mode);
  const dl = (file: "changes.csv" | "allocation.csv" | "notes.csv" | "entry-by-client.csv" | "entry-by-carer.csv") => (
    selectedVisits === 0 ? (
      <span className="text-xs text-muted">Nothing selected</span>
    ) : (
      <a className={linkCls} href={exportUrl(runId, file, query)} download>
        <IconDownload aria-hidden className="h-4 w-4 text-muted" />
        Download
      </a>
    )
  );
  const rows: { name: string; what: string; action: React.ReactNode }[] = [];
  if (result.mode === "improve") {
    rows.push({ name: "changes.csv", what: `${result.changes.length} suggested change(s), by day and carer, with the reason for each`, action: dl("changes.csv") });
    if (result.time_notes.length > 0) {
      rows.push({ name: "notes.csv", what: `${result.time_notes.length} small time change(s) and short gap(s): no edit needed, or check travel`, action: dl("notes.csv") });
    }
  }
  rows.push({ name: "allocation.csv", what: "Every booking by day and carer, unfilled ones first", action: dl("allocation.csv") });
  rows.push({ name: "entry-by-client.csv", what: "Entry sheet for a Roster Plan: every visit by client, date and time, with the suggested carer and a Change marker", action: dl("entry-by-client.csv") });
  rows.push({ name: "entry-by-carer.csv", what: "Entry sheet for the live roster: every visit by carer, date and time, so one carer's day is a block", action: dl("entry-by-carer.csv") });
  rows.push({
    name: "loidis-settings.json",
    what: "The settings file; keep the latest copy for next week",
    action: (
      <Button onClick={() => downloadText(settingsToJson(settings), "loidis-settings.json", "application/json")}>
        <IconDownload aria-hidden className="h-4 w-4 text-muted" />
        Download
      </Button>
    ),
  });

  return (
    <div className="w-full">
      <div className="print:hidden not-preview">
        <PageHeader
          title="Export"
          subtitle="Review the worksheet and hand off the suggested allocations to CareLineLive."
          actions={
            <>
              <Button onClick={() => setStep("review")}>Back to suggestions</Button>
              <Button variant="primary" onClick={() => window.print()}>
                <IconPrint aria-hidden className="h-4 w-4" />
                Print worksheet
              </Button>
            </>
          }
        />
      </div>
      {handoffNeedsReview && (
        <div className="not-preview mb-4">
          <Notice tone="warn" title="Some bookings need coordinator review">
            Open Suggestions to see which bookings need a decision before applying the changes.
          </Notice>
        </div>
      )}
      <p className="not-preview mb-3 hidden text-sm print:block">
        Loidis Connect worksheet, week of {weekStart ? niceDate(weekStart) : ""} ({result.draft ? "Draft from client schedules" : result.mode === "new" ? "Whole week planned" : "Improve my rota"})
      </p>

      <div className="print:hidden not-preview">
        <Section title="Export options" icon={<IconSliders />} info="Choose what to include. The preview and the CSV downloads below follow these choices; the settings file and the printed worksheet do not.">
          <ExportOptions universe={universe} value={selection} onChange={setSel} improve={improve} visits={selectedVisits} total={totalVisits} />
        </Section>
      </div>

      <div className="preview-wrap">
        <Section
          title="Preview"
          icon={<IconFileText />}
          actions={
            <Button className="print:hidden" onClick={printPreview} disabled={selectedVisits === 0}>
              <IconPrint aria-hidden className="h-4 w-4" />
              Print this view
            </Button>
          }
        >
          {selectedVisits === 0 ? (
            <Notice title="Nothing selected">Choose at least one team, client, carer and day.</Notice>
          ) : (
            <div className="preview-section">
              <p className="mb-3 hidden text-sm print:block">
                Loidis Connect export preview, week of {weekStart ? niceDate(weekStart) : ""}: {selectedVisits} of {totalVisits} visits, {PREVIEW_FILE[group].file} ({PREVIEW_FILE[group].use})
              </p>
              <Roster
                reports={filtered}
                changes={result.changes}
                readOnly
                onGroupChange={setGroup}
                note={(g) => (
                  <>
                    <strong className="text-ink">{PREVIEW_FILE[g].file}</strong> matches this view, {PREVIEW_FILE[g].use}.
                  </>
                )}
              />
            </div>
          )}
        </Section>
      </div>

      <div className="print:hidden not-preview">
        <Section title="CareLineLive handoff" icon={<IconSync />}>
          {result.draft ? (
            <Notice title="Generate bookings before handing off this draft">
              When the bookings exist in CareLineLive, upload the Bookings CSV and this draft&apos;s allocation.csv together for a final check. That matches suggestions to the actual booking IDs.
            </Notice>
          ) : (
            <p className="mb-3 text-sm text-muted">
              Download entry-by-client.csv below. In CareLineLive, open Rostering → Plans, then find the existing bookings by client, date and time. Queue the suggested allocations, review the changes and apply the plan once approved.
            </p>
          )}
          <details className="mt-3 text-sm text-muted">
            <summary className="cursor-pointer font-semibold text-ink">How visit rounds fit</summary>
            <p className="mt-2">
              The worksheet groups suggestions by day and carer. A CareLineLive visit round is a separate group of existing bookings. In the regular Roster, the coordinator can drag a round onto a carer to allocate its bookings together. Inside a Roster Plan, use the bookings to queue the allocations. Loidis Connect does not create rounds or load allocations into a plan.
            </p>
          </details>
        </Section>
      </div>

      <Section title={result.mode === "new" ? "Whole-week worksheet" : "Changes worksheet"} icon={<IconListChecks />} className="not-preview print:mb-0">
        <Worksheet result={result} />
      </Section>

      <div className="print:hidden not-preview">
        <Section title="Files" icon={<IconFileSheet />}>
          <table className={tableCls}>
            <caption className="sr-only">Files to download</caption>
            <thead>
              <tr>
                <th scope="col" className={thCls}>File</th>
                <th scope="col" className={thCls}>Contents</th>
                <th scope="col" className={`${thCls} text-right`}>
                  <span className="sr-only">Download</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.name}>
                  <th scope="row" className={`${tdCls} font-semibold`}>{r.name}</th>
                  <td className={`${tdCls} text-muted`}>{r.what}</td>
                  <td className={`${tdCls} text-right`}>{r.action}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
        <p className="text-xs text-muted">These files and the printout hold personal data. Store them like other staff and client files. Ticks on screen are kept only in this browser session.</p>
      </div>
    </div>
  );
}
