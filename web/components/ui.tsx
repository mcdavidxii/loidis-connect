"use client";

import { useState, type ButtonHTMLAttributes, type ReactNode } from "react";
import { IconBack, IconError, IconInfo, IconNext, IconOk, IconPending, IconWarning } from "./icons";

type Variant = "primary" | "secondary" | "ghost" | "icon";

// One brand-coloured primary action per screen. "ghost" (alias "secondary") is bordered;
// "icon" is a 38px square for icon-only actions (pass an aria-label).
export function Button({
  variant = "secondary",
  className = "",
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant }) {
  const base =
    "inline-flex shrink-0 items-center justify-center gap-2 rounded-lg text-[13.5px] font-semibold disabled:cursor-not-allowed disabled:opacity-50";
  const styles: Record<Variant, string> = {
    primary: "h-10 px-3.5 md:h-9 bg-brand text-white hover:bg-brand-strong",
    secondary: "h-10 px-3.5 md:h-9 border border-line bg-surface text-ink hover:bg-hover",
    ghost: "h-10 px-3.5 md:h-9 border border-line bg-surface text-ink hover:bg-hover",
    icon: "h-[38px] w-[38px] border border-line bg-surface text-[#475569] hover:bg-hover",
  };
  return <button type="button" className={`${base} ${styles[variant]} ${className}`} {...props} />;
}

// Title, a one-line subtitle, and the actions on the right. Back / Next are optional shortcuts
// for step screens; other actions go in `actions`.
export function PageHeader({
  title,
  subtitle,
  actions,
  onBack,
  backLabel = "Back",
  onNext,
  nextLabel = "Next",
  nextDisabled,
}: {
  title: ReactNode;
  subtitle?: string;
  actions?: ReactNode;
  onBack?: () => void;
  backLabel?: string;
  onNext?: () => void;
  nextLabel?: string;
  nextDisabled?: boolean;
}) {
  return (
    <header className="mb-5 flex flex-wrap items-end justify-between gap-x-4 gap-y-3">
      <div className="min-w-0">
        <h1 className="text-2xl">{title}</h1>
        {subtitle && <p className="mt-1 text-muted">{subtitle}</p>}
      </div>
      {(actions || onBack || onNext) && (
        <div className="flex flex-wrap items-center gap-2 print:hidden">
          {actions}
          {onBack && (
            <Button onClick={onBack}>
              <IconBack aria-hidden className="h-3.5 w-3.5" />
              {backLabel}
            </Button>
          )}
          {onNext && (
            <Button variant="primary" onClick={onNext} disabled={nextDisabled}>
              {nextLabel}
              <IconNext aria-hidden className="h-3.5 w-3.5" />
            </Button>
          )}
        </div>
      )}
    </header>
  );
}

// Card: white, 1px border, 14px radius; a header row (icon, title, optional tabs/legend, actions
// on the right) then the body.
export function Section({
  title,
  icon,
  info,
  tabs,
  actions,
  children,
  className = "",
  bodyClassName = "",
}: {
  title?: ReactNode;
  icon?: ReactNode;
  info?: string;
  tabs?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
}) {
  return (
    <section className={`panel mb-4 ${className}`}>
      {(title || actions || tabs) && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-line px-[18px] py-3.5">
          <div className="flex items-center gap-2">
            <h2 className="flex items-center gap-2 text-[15px]">
              {icon && (
                <span aria-hidden className="text-brand [&>svg]:h-[18px] [&>svg]:w-[18px]">
                  {icon}
                </span>
              )}
              {title}
            </h2>
            {info && <InfoTip text={info} />}
          </div>
          {tabs}
          {actions && <div className="ml-auto flex flex-wrap items-center gap-2">{actions}</div>}
        </div>
      )}
      <div className={`p-[18px] ${bodyClassName}`}>{children}</div>
    </section>
  );
}
export const Card = Section;

// Small (i) with the explanation in a tooltip; also readable by screen readers.
export function InfoTip({ text }: { text: string }) {
  return (
    <span className="group relative inline-flex">
      <span tabIndex={0} role="img" aria-label={`Info: ${text}`} className="inline-flex cursor-help text-muted hover:text-ink">
        <IconInfo aria-hidden className="h-4 w-4" />
      </span>
      <span
        role="tooltip"
        className="pointer-events-none absolute left-0 top-6 z-30 hidden w-72 rounded-lg border border-line bg-surface p-3 text-xs font-normal text-ink shadow-lg group-focus-within:block group-hover:block"
      >
        {text}
      </span>
    </span>
  );
}

type Tone = "info" | "warn" | "bad" | "ok";
const TONES: Record<Tone, { cls: string; Icon: typeof IconInfo; label: string; icon: string }> = {
  info: { cls: "bg-info-soft", Icon: IconInfo, label: "Note", icon: "text-info" },
  warn: { cls: "bg-warn-soft", Icon: IconWarning, label: "Warning", icon: "text-warn" },
  bad: { cls: "bg-bad-soft", Icon: IconError, label: "Problem", icon: "text-bad" },
  ok: { cls: "bg-ok-soft", Icon: IconOk, label: "OK", icon: "text-ok" },
};

export function Notice({ tone = "info", title, children }: { tone?: Tone; title?: string; children?: ReactNode }) {
  const { cls, Icon, label, icon } = TONES[tone];
  return (
    <div role={tone === "bad" ? "alert" : "status"} className={`flex gap-2.5 rounded-lg px-4 py-3 text-sm ${cls}`}>
      <Icon aria-hidden className={`mt-0.5 h-4 w-4 shrink-0 ${icon}`} />
      <div className="min-w-0">
        {title && (
          <p className="font-semibold">
            <span className="sr-only">{label}: </span>
            {title}
          </p>
        )}
        {children && <div className={title ? "mt-0.5 text-muted" : ""}>{children}</div>}
      </div>
    </div>
  );
}

// Status label: icon plus text on a soft background (never colour alone).
const PILL_ICONS = { ok: IconOk, warn: IconWarning, bad: IconError, info: IconInfo } as const;
export function StatusPill({
  tone,
  icon,
  children,
}: {
  tone: "ok" | "warn" | "bad" | "info" | "neutral";
  icon?: ReactNode | false;
  children: ReactNode;
}) {
  const cls = {
    ok: "bg-ok-soft text-ok",
    warn: "bg-warn-soft text-warn",
    bad: "bg-bad-soft text-bad",
    info: "bg-info-soft text-info",
    neutral: "bg-hover text-muted",
  }[tone];
  const Default = tone === "neutral" ? null : PILL_ICONS[tone];
  const shown = icon === false ? null : (icon ?? (Default ? <Default aria-hidden className="h-3.5 w-3.5" /> : null));
  return (
    <span className={`inline-flex items-center gap-[5px] whitespace-nowrap rounded-full py-[3px] pl-[7px] pr-[9px] text-xs font-semibold ${cls}`}>
      {shown}
      {children}
    </span>
  );
}
export const Badge = StatusPill;

export function StatusDot({ color, label }: { color: string; label: string }) {
  return (
    <span className="inline-flex items-center gap-1 text-xs text-muted">
      <span aria-hidden className="inline-block h-2 w-2 rounded-full" style={{ background: color }} />
      {label}
    </span>
  );
}

// Initials badge (brand-soft circle).
export function Avatar({ name, size = 32 }: { name: string; size?: number }) {
  const parts = name.replace(/[(),]/g, " ").split(/\s+/).filter(Boolean);
  const initials = ((parts[0]?.[0] ?? "") + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase();
  return (
    <span
      aria-hidden
      className="inline-grid shrink-0 place-items-center rounded-full bg-brand-soft font-bold text-brand-strong"
      style={{ width: size, height: size, fontSize: size >= 28 ? 12 : 10 }}
    >
      {initials}
    </span>
  );
}

// Segmented control / pill tabs: the selected option is bold and raised, not only coloured.
export function Segmented<T extends string>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: { id: T; label: ReactNode; count?: number }[];
  value: T;
  onChange: (v: T) => void;
}) {
  return (
    <div role="group" aria-label={label} className="inline-flex max-w-full flex-wrap gap-0.5 rounded-lg bg-canvas p-0.5">
      {options.map((o) => (
        <button
          key={o.id}
          type="button"
          aria-pressed={value === o.id}
          onClick={() => onChange(o.id)}
          className={`inline-flex h-10 items-center gap-1.5 rounded-md px-3 text-[13px] md:h-8 font-medium ${
            value === o.id ? "bg-surface font-semibold text-ink shadow-[0_1px_2px_rgba(15,23,42,0.08)]" : "text-muted hover:text-ink"
          }`}
        >
          {o.label}
          {o.count != null && <span className={`text-xs ${value === o.id ? "text-brand" : "text-muted"}`}>{o.count}</span>}
        </button>
      ))}
    </div>
  );
}

// Stat card: icon tile (brand-soft, or warn / info for meaning), muted label, 26px value, footnote.
export function StatCard({
  icon,
  label,
  value,
  sub,
  tone = "brand",
  children,
}: {
  icon: ReactNode;
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  tone?: "brand" | "warn" | "info" | "bad";
  children?: ReactNode;
}) {
  const tile = {
    brand: "bg-brand-soft text-brand",
    warn: "bg-warn-soft text-warn",
    info: "bg-info-soft text-info",
    bad: "bg-bad-soft text-bad",
  }[tone];
  return (
    <div className="panel px-[18px] py-4">
      <div className="flex items-center gap-2.5 font-medium text-muted">
        <span aria-hidden className={`grid h-[34px] w-[34px] shrink-0 place-items-center rounded-lg ${tile} [&>svg]:h-[18px] [&>svg]:w-[18px]`}>
          {icon}
        </span>
        {label}
      </div>
      <p className="mb-1 mt-3 text-[26px] font-[650] leading-tight tracking-[-0.6px]">{value}</p>
      {sub && <p className="text-[12.5px] text-muted">{sub}</p>}
      {children}
    </div>
  );
}
export const StatPanel = StatCard;

// Checklist: icon by state, label, muted value on the right.
export function Checklist({
  items,
  label,
}: {
  label?: string;
  items: { state: "ok" | "warn" | "bad" | "todo"; label: ReactNode; value?: ReactNode }[];
}) {
  const icons = { ok: IconOk, warn: IconWarning, bad: IconError, todo: IconPending } as const;
  const colour = { ok: "text-ok", warn: "text-warn", bad: "text-bad", todo: "text-muted" } as const;
  const word = { ok: "Done", warn: "Needs a look", bad: "Problem", todo: "Not done" } as const;
  return (
    <ul aria-label={label} className="grid gap-0.5">
      {items.map((it, i) => {
        const Icon = icons[it.state];
        return (
          <li key={i} className="flex items-center gap-2.5 rounded-lg px-2.5 py-2 hover:bg-hover">
            <Icon aria-hidden className={`h-[17px] w-[17px] shrink-0 ${colour[it.state]}`} />
            <span className="sr-only">{word[it.state]}: </span>
            <span>{it.label}</span>
            {it.value != null && <span className="ml-auto text-muted">{it.value}</span>}
          </li>
        );
      })}
    </ul>
  );
}

export const inputCls = "h-10 md:h-9 rounded-md border border-line bg-surface px-2.5 text-sm text-ink placeholder:text-muted";

// Table class names used by every list: light header, 12px muted labels, roomy cells, row hover.
// Right-align figures with `text-right` on both th and td.
export const tableCls = "data-table w-full border-collapse text-left text-sm";
export const thCls = "border-b border-line bg-head px-[18px] py-2.5 text-xs font-semibold text-muted";
export const tdCls = "border-b border-line px-[18px] py-3 align-top";

export function RadioRow({
  name,
  checked,
  onChange,
  title,
  text,
  disabled,
}: {
  name: string;
  checked: boolean;
  onChange: () => void;
  title: string;
  text?: string;
  disabled?: boolean;
}) {
  return (
    <label
      className={`flex ${disabled ? "cursor-not-allowed opacity-60" : "cursor-pointer"} items-start gap-2.5 rounded-lg border px-4 py-3 has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-brand ${
        checked ? "border-brand bg-brand-soft" : "border-line bg-surface hover:bg-hover"
      }`}
    >
      <input type="radio" name={name} checked={checked} disabled={disabled} onChange={onChange} className="mt-1 accent-[#0f7b6c]" />
      <span>
        <span className="block font-semibold">{title}</span>
        {text && <span className="block text-xs text-muted">{text}</span>}
      </span>
    </label>
  );
}

// A long list scrolls inside its panel (about 400px) with a sticky header, and can be expanded.
// The scroll area is focusable so the keyboard can scroll it.
export function ScrollBox({
  count,
  threshold = 8,
  label,
  children,
}: {
  count: number;
  threshold?: number;
  label: string;
  children: ReactNode;
}) {
  const [all, setAll] = useState(false);
  const long = count > threshold;
  return (
    <div>
      <div
        className={`scrollbox relative ${long && !all ? "max-h-[400px] overflow-auto" : ""}`}
        {...(long && !all ? { tabIndex: 0, role: "region", "aria-label": `${label}, scrollable` } : {})}
      >
        {children}
      </div>
      {long && (
        <div className="mt-2 flex justify-end">
          <button type="button" aria-expanded={all} onClick={() => setAll(!all)} className="rounded-lg px-2 py-1 text-xs font-semibold text-brand-strong hover:bg-hover">
            {all ? "Show less" : `Show all ${count}`}
          </button>
        </div>
      )}
    </div>
  );
}
