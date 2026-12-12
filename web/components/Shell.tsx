"use client";

import { useApp, type Step } from "./AppProvider";
import { IconCalendar, IconDemo, IconMenu, IconDownload, IconPlay, IconReview, IconSchedule, IconSettings, IconUpload, IconWarning, type IconType } from "./icons";
import { UploadStep } from "./UploadStep";
import { SettingsStep } from "./SettingsStep";
import { SchedulesStep } from "./SchedulesStep";
import { RunStep } from "./RunStep";
import { ReviewStep } from "./ReviewStep";
import { ExportStep } from "./ExportStep";
import { useState } from "react";
import { NavDrawer, Sidebar, type NavGroup } from "./Sidebar";
import { Chip, TopBar } from "./TopBar";
import { Button } from "./ui";

const ICONS: Record<Step, IconType> = {
  upload: IconUpload,
  settings: IconSettings,
  schedules: IconSchedule,
  run: IconPlay,
  review: IconReview,
  export: IconDownload,
};
const LABELS: Record<Step, string> = {
  upload: "Upload",
  settings: "Settings",
  schedules: "Schedules",
  run: "Plan",
  review: "Suggestions",
  export: "Export",
};

const longDate = (iso: string) =>
  new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });

export function Shell() {
  const app = useApp();
  const [menuOpen, setMenuOpen] = useState(false);
  const done: Record<Step, boolean> = {
    upload: Boolean(app.bookings) && (app.bookingsInfo?.problems.length ?? 0) === 0,
    settings: app.settings.carers.length > 0,
    schedules: Object.values(app.settings.client_schedules).some((s) => s.confirmed),
    run: Boolean(app.result),
    review: Boolean(app.result),
    export: false,
  };
  const blocked = (id: Step) => (id === "review" || id === "export") && !app.result;
  const item = (id: Step) => ({ id, label: LABELS[id], Icon: ICONS[id], done: done[id], disabled: blocked(id) });
  const groups: NavGroup<Step>[] = [
    { label: "Set up", items: [item("upload"), item("settings"), item("schedules")] },
    { label: "Rota", items: [item("run"), item("review"), item("export")] },
  ];

  const week = app.source === "schedules" ? app.weekStart : app.bookingsInfo?.firstDate;
  // One primary action in the bar: jump to the next stage of the work.
  const next: Step | null = app.result ? (app.step === "export" ? null : "export") : app.step === "run" ? null : "run";

  return (
    <div className="flex min-h-screen overflow-x-clip print:block">
      <Sidebar
        groups={groups}
        current={app.step}
        onSelect={app.setStep}
        footer={<p>Nothing is stored on the server. Results are deleted when you close this page.</p>}
      />

      <NavDrawer groups={groups} current={app.step} onSelect={app.setStep} open={menuOpen} onClose={() => setMenuOpen(false)} />

      <div className="min-w-0 flex-1">
        <TopBar
          menuButton={
            <Button variant="icon" className="h-10 w-10 md:hidden" aria-label="Open menu" aria-haspopup="dialog" aria-expanded={menuOpen} onClick={() => setMenuOpen(true)}>
              <IconMenu aria-hidden className="h-[18px] w-[18px]" />
            </Button>
          }
          search={{ value: app.query, onChange: app.setQuery, label: "Search clients and carers", placeholder: "Search clients and carers" }}
          chips={
            <>
              {week && <Chip icon={<IconCalendar />}>Week of {longDate(week)}</Chip>}
              {app.result?.draft && <Chip tone="warn" icon={<IconWarning />}>Draft</Chip>}
              {app.mock && <Chip icon={<IconDemo />}>Demo data</Chip>}
            </>
          }
          primary={
            next && (
              <Button variant="primary" onClick={() => app.setStep(next)}>
                {next === "export" ? <IconDownload aria-hidden className="h-3.5 w-3.5" /> : <IconPlay aria-hidden className="h-3.5 w-3.5" />}
                {next === "export" ? "Go to export" : "Go to plan"}
              </Button>
            )
          }
        />
        <main className="mx-auto min-w-0 max-w-[1280px] px-4 pb-10 pt-6 md:px-7 print:max-w-none print:p-0">
          {app.step === "upload" && <UploadStep />}
          {app.step === "settings" && <SettingsStep />}
          {app.step === "schedules" && <SchedulesStep />}
          {app.step === "run" && <RunStep />}
          {app.step === "review" && <ReviewStep />}
          {app.step === "export" && <ExportStep />}
        </main>
      </div>
    </div>
  );
}
