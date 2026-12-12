"use client";

import { useEffect, useRef, type ReactNode } from "react";
import { IconCheck, IconClose, IconExternal, IconInfo, IconPayroll, IconRota, type IconType } from "./icons";

export interface NavItem<Id extends string = string> {
  id: Id;
  label: string;
  Icon: IconType;
  done?: boolean;
  disabled?: boolean;
}
export interface NavGroup<Id extends string = string> {
  label: string;
  items: NavItem<Id>[];
}

// The local payroll tool runs as a separate program; this is where it listens by default.
const PAYROLL_URL = process.env.NEXT_PUBLIC_PAYROLL_URL || "http://127.0.0.1:8765/";

const RAIL_HIDE = "hidden desk:inline"; // labels hide in the 64px icon rail

function NavBody<Id extends string>({
  groups,
  current,
  onSelect,
  footer,
  rail,
}: {
  groups: NavGroup<Id>[];
  current: Id;
  onSelect: (id: Id) => void;
  footer?: ReactNode;
  rail: boolean; // true: collapses to icons between 768 and 1199px
}) {
  const lbl = rail ? RAIL_HIDE : "";
  return (
    <>
      <div className={`flex items-center gap-2.5 px-2 pb-3.5 pt-1 ${rail ? "max-[1199px]:justify-center max-[1199px]:px-0" : ""}`}>
        <span aria-hidden className="grid h-[34px] w-[34px] shrink-0 place-items-center rounded-lg bg-brand font-bold tracking-[-0.5px] text-white">
          LC
        </span>
        <span className={`leading-tight ${rail ? "max-[1199px]:hidden" : ""}`}>
          <span className="block text-[15px] font-semibold tracking-[-0.2px]">Loidis Connect</span>
          <span className="block text-xs text-muted">Rota planner</span>
        </span>
      </div>

      <div className={`mx-1 mb-3 grid grid-cols-2 rounded-lg bg-canvas p-[3px] text-[13px] font-medium ${rail ? "max-[1199px]:mx-0 max-[1199px]:grid-cols-1" : ""}`}>
        <span
          aria-current="page"
          title="Rota"
          className="flex items-center justify-center gap-1.5 rounded-md bg-surface p-1.5 text-ink shadow-[0_1px_2px_rgba(15,23,42,0.08)] max-md:min-h-10"
        >
          <IconRota aria-hidden className="h-3.5 w-3.5" />
          <span className={lbl}>Rota</span>
          {rail && <span className="sr-only desk:hidden">Rota</span>}
        </span>
        <a
          href={PAYROLL_URL}
          target="_blank"
          rel="noopener noreferrer"
          title="Opens the local payroll tool in a new tab"
          className="flex items-center justify-center gap-1.5 rounded-md p-1.5 text-muted hover:text-ink max-md:min-h-10"
        >
          <IconPayroll aria-hidden className="h-3.5 w-3.5" />
          <span className={lbl}>Payroll</span>
          <IconExternal aria-hidden className={`h-3 w-3 ${lbl}`} />
          {rail && <span className="sr-only desk:hidden">Payroll</span>}
          <span className="sr-only">(opens the local payroll tool in a new tab)</span>
        </a>
      </div>

      <nav aria-label="Steps" className="min-h-0 flex-1 overflow-y-auto">
        {groups.map((g) => (
          <div key={g.label}>
            <p className={`px-2.5 pb-1.5 pt-3.5 text-[11px] font-semibold uppercase tracking-[0.06em] text-[#94a3b8] ${rail ? "max-[1199px]:hidden" : ""}`}>{g.label}</p>
            <ol className="space-y-0.5">
              {g.items.map(({ id, label, Icon, done, disabled }) => {
                const isCurrent = current === id;
                return (
                  <li key={id}>
                    <button
                      type="button"
                      disabled={disabled}
                      title={label}
                      aria-current={isCurrent ? "step" : undefined}
                      onClick={() => onSelect(id)}
                      className={`relative flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-left font-medium max-md:min-h-11 disabled:cursor-not-allowed disabled:opacity-40 ${
                        rail ? "max-[1199px]:justify-center max-[1199px]:px-0" : ""
                      } ${isCurrent ? "bg-brand-soft text-brand-strong" : "text-[#334155] hover:bg-hover"}`}
                    >
                      <Icon aria-hidden className={`h-[18px] w-[18px] shrink-0 ${isCurrent ? "text-brand" : "text-muted"}`} />
                      <span className={`flex-1 ${rail ? "max-[1199px]:sr-only" : ""}`}>
                        {label}
                        {done && <span className="sr-only"> (done)</span>}
                      </span>
                      {done && <IconCheck aria-hidden className={`h-[15px] w-[15px] text-brand ${rail ? "max-[1199px]:absolute max-[1199px]:right-1 max-[1199px]:top-1 max-[1199px]:h-3 max-[1199px]:w-3" : ""}`} />}
                    </button>
                  </li>
                );
              })}
            </ol>
          </div>
        ))}
      </nav>

      {footer && (
        <div className={`mt-2 rounded-xl border border-line p-3 text-[12.5px] text-muted ${rail ? "max-[1199px]:hidden" : ""}`}>
          <p className="mb-0.5 flex items-center gap-1.5 text-[13px] font-semibold text-ink">
            <IconInfo aria-hidden className="h-3.5 w-3.5" />
            Memory-only session
          </p>
          {footer}
        </div>
      )}
    </>
  );
}

type SidebarProps<Id extends string> = {
  groups: NavGroup<Id>[];
  current: Id;
  onSelect: (id: Id) => void;
  footer?: ReactNode;
};

// Desktop sidebar: 248px from 1200px, a 64px icon rail from 768px, hidden below 768px
// (the top bar's menu button opens NavDrawer instead).
export function Sidebar<Id extends string>(props: SidebarProps<Id>) {
  return (
    <aside className="sticky top-0 hidden h-screen w-16 shrink-0 flex-col gap-1 border-r border-line bg-surface px-2 py-[18px] md:flex desk:w-[248px] desk:px-3.5 print:hidden">
      <NavBody {...props} rail />
    </aside>
  );
}

// Mobile navigation overlay: Esc closes, Tab stays inside, focus returns to the opener.
export function NavDrawer<Id extends string>({ open, onClose, ...props }: SidebarProps<Id> & { open: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const opener = document.activeElement as HTMLElement | null;
    const panel = ref.current;
    const focusable = () =>
      Array.from(panel?.querySelectorAll<HTMLElement>('a[href], button:not([disabled]), input, [tabindex]:not([tabindex="-1"])') ?? []);
    focusable()[0]?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      } else if (e.key === "Tab") {
        const f = focusable();
        if (f.length === 0) return;
        const first = f[0];
        const last = f[f.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      opener?.focus();
    };
  }, [open, onClose]);
  // Close if the window grows past the mobile breakpoint.
  useEffect(() => {
    if (!open) return;
    const mq = window.matchMedia("(min-width: 768px)");
    const h = () => mq.matches && onClose();
    mq.addEventListener("change", h);
    return () => mq.removeEventListener("change", h);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 md:hidden print:hidden">
      <div aria-hidden className="absolute inset-0 bg-black/40" onClick={onClose} />
      <div ref={ref} role="dialog" aria-modal="true" aria-label="Navigation" className="absolute inset-y-0 left-0 flex w-[min(280px,85vw)] flex-col gap-1 bg-surface px-3.5 py-[18px] shadow-2xl">
        <button
          type="button"
          aria-label="Close menu"
          onClick={onClose}
          className="absolute right-2 top-2 grid h-10 w-10 place-items-center rounded-lg text-muted hover:bg-hover"
        >
          <IconClose aria-hidden className="h-[18px] w-[18px]" />
        </button>
        <NavBody
          {...props}
          rail={false}
          onSelect={(id) => {
            props.onSelect(id);
            onClose();
          }}
        />
      </div>
    </div>
  );
}
