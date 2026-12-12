# Loidis Connect UI direction (agreed 2026-12-12)

Both apps use this: the rota (`web/`, Next.js) and the payroll tool (`tools/payroll_replay/`,
server-rendered Python). The reference mockup is [`payroll-ui-direction.html`](payroll-ui-direction.html),
which uses made-up data only. The two apps should feel like one product.

## Principles

- **Our colours, not a template's:** brand teal `#0f7b6c`, with no new brand colours.
- **Icons carry meaning:** use them on every navigation item, figure box, status, primary button and
  section heading where they help scanning.
  - Only Lucide icons, the set the rota already ships with as `lucide-react`.
  - Stroke 1.75, 18px by default and 14px inside labels.
  - The payroll tool inlines the same SVG shapes.
- **Calm surfaces:** white cards with a 1px `#e5e9f0` border, 14px radius and no heavy shadows, on
  a `#f4f6f9` canvas.
- **Numbers first:** tabular numerals, figures right-aligned, 2 decimals for miles and hours, £ with
  thousands separators.
- **Plain English:** no file names, IDs or engine terms on screen.

## Tokens

| Token | Value |
|---|---|
| ink / muted | `#0f172a` / `#64748b` |
| line / canvas / surface / hover | `#e5e9f0` / `#f4f6f9` / `#fff` / `#f6f8fb` |
| brand / brand-strong / brand-soft | `#0f7b6c` / `#0b6457` / `#e6f4f1` |
| ok, warn, bad, info (each with a soft background) | `#15803d`/`#ecfdf3`, `#a16207`/`#fff6db`, `#b91c1c`/`#fdeeee`, `#1d4ed8`/`#eaf1ff` |
| radius | 8px (controls), 10px (buttons, chips, icon tiles), 14px (cards), 99px (labels) |
| type | system-ui; body 14px; page title 24px weight 650, letter-spacing −0.4px; card title 15px |

## Components

1. **Sidebar** (248px, white, sticky)
   - Logo mark (teal rounded square "LC") with "Loidis Connect" and a subtitle.
   - A **Rota | Payroll** switch.
   - Grouped navigation with small uppercase group labels.
   - Each item has an icon and label. The current item is brand-soft with a brand icon. A finished
     step shows a small check on the right.
   - A footer card for session notes.
2. **Top bar** (64px, white, bottom border)
   - Search box (it can be a filter where search isn't wired up).
   - Context chips, such as the date range and the draft label.
   - Icon buttons and one primary button.
3. **Page header:** title, a one-line subtitle, and Back / Next actions on the right.
4. **Stat card:** an icon tile (34px, brand-soft, or warn-soft / info-soft for meaning), a muted label,
   a 26px value, and a one-line footnote. A row holds at most 4.
5. **Card:** a header row (title, optional tabs or legend, actions on the right), then the body.
6. **Table:**
   - Light header (`#fafbfc`, 12px muted labels), 12px by 18px cells and row hover.
   - Figures right-aligned.
   - The first column can have an initials badge.
   - A row menu (ellipsis) on the right.
7. **Status label:** icon plus text, in ok, warn, bad or info, with a soft background.
8. **Buttons:** primary (brand), ghost (bordered) and icon-only (38px square).
9. **Checklist:** icon by state, label, and a muted value on the right.
10. **Bars:** paired horizontal bars, brand for ours and `#cbd5e1` for the comparison, with a legend.

## Responsive

Both apps use the same breakpoints (Tailwind: `md` = 768px, custom `min-[1200px]`).

| Width | Layout |
|---|---|
| 1200px and up | Full layout: 248px sidebar, 4 stat cards per row, two-column card grids. |
| 768 to 1199px | Sidebar collapses to a 64px icon rail (labels stay as `title` and accessible names), 2 stat cards per row, card grids stack. |
| Under 768px | No fixed sidebar. The top bar has a menu button that opens the nav as an overlay drawer (Esc closes it, focus is trapped inside and returned to the button). 1 stat card per row, top-bar chips wrap onto their own row. Wide tables scroll sideways inside their card with the first column sticky. Forms are single column. Tap targets are at least 40px. |

No horizontal page scroll at 375px. Only a wide roster chart may scroll sideways, inside its own panel.

## Do not

- No gradients, glassmorphism, emoji or decorative illustrations.
- No dark mode for now.
- No new fonts loaded from the web. The payroll tool's CSP forbids it.
- No real personal data in mockups, tests or screenshots.
