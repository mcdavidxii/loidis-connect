"use client";

import type { ReactNode } from "react";
import { IconSearch } from "./icons";
import { inputCls } from "./ui";

// Context chip: date range, draft label and similar. tone "warn" is the amber draft style.
export function Chip({ icon, tone = "neutral", children }: { icon?: ReactNode; tone?: "neutral" | "warn"; children: ReactNode }) {
  return (
    <span
      className={`inline-flex items-center gap-2 rounded-lg border px-3 py-[7px] font-medium ${
        tone === "warn" ? "border-[#f5e2a8] bg-warn-soft text-[#854d0e]" : "border-line bg-surface"
      }`}
    >
      {icon && (
        <span aria-hidden className={`[&>svg]:h-3.5 [&>svg]:w-3.5 ${tone === "warn" ? "" : "text-muted"}`}>
          {icon}
        </span>
      )}
      {children}
    </span>
  );
}

// Top bar (64px, white, bottom border): menu button (below 768px), search/filter box, context
// chips, icon buttons, one primary button. Below 768px it wraps and the chips take their own row.
export function TopBar({
  search,
  chips,
  iconButtons,
  primary,
  menuButton,
}: {
  search: { value: string; onChange: (v: string) => void; label: string; placeholder: string };
  chips?: ReactNode;
  iconButtons?: ReactNode;
  primary?: ReactNode;
  menuButton?: ReactNode;
}) {
  return (
    <div className="flex min-h-16 flex-wrap items-center gap-x-3 gap-y-2 border-b border-line bg-surface px-4 py-2 md:px-7 print:hidden">
      {menuButton}
      <div className="relative min-w-0 flex-1 md:max-w-[380px]">
        <IconSearch aria-hidden className="pointer-events-none absolute left-3 top-[11px] h-[18px] w-[18px] text-muted" />
        <input
          type="search"
          aria-label={search.label}
          placeholder={search.placeholder}
          className={`${inputCls} h-10 w-full rounded-lg bg-canvas pl-10 md:h-[38px]`}
          value={search.value}
          onChange={(e) => search.onChange(e.target.value)}
        />
      </div>
      <div className="hidden flex-1 md:block" />
      <div className="order-last flex w-full flex-wrap items-center gap-2 md:order-none md:w-auto md:flex-nowrap">{chips}</div>
      {iconButtons}
      {primary}
    </div>
  );
}
