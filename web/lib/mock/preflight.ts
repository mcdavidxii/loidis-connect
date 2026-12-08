import { parseCsv, summariseBookings } from "../csv";
import { isAnyTime } from "../settings";
import { addDays, toMins } from "../time";
import { DAYS, type PreflightResult, type SettingsCarer, type SettingsFile } from "../types";

// Local demonstration only: compare the uploaded CSV with the current settings,
// rather than inventing staffing counts or contacting CareLineLive.
// Hours: the service counts hours with the engine's rule (service/loidis_service/counting.py), where a
// sleep-in may count fewer minutes than its length. The service plans every booking as ordinary care
// today and the engine default counts the full length, so the full duration here matches; if sleep-in
// counting is ever configured, this simplification must follow it.
export function mockPreflight(text: string, settings: SettingsFile): PreflightResult | string {
  const info = summariseBookings(text);
  if (info.problems.length || !info.firstDate) return "Upload a valid single-week bookings CSV.";
  const rows = parseCsv(text);
  const header = rows[0].map((h) => h.toLowerCase().replace(/[^a-z0-9]/g, ""));
  const cell = (row: string[], key: string) => (row[header.indexOf(key)] ?? "").trim();
  const normal = (s: string) => s.trim().toLowerCase().replace(/\s+/g, " ").replace(/[^a-z ]/g, "");
  const intervals = (carer: SettingsCarer, day: number): [number, number][] => {
    if (isAnyTime(carer)) return [[0, 1440]];
    const blocks: [number, number][] = [];
    for (const block of carer.working_hours[DAYS[day]] ?? []) {
      const start = toMins(block.start), end = toMins(block.end);
      blocks.push([start, end <= start ? 1440 : end]);
    }
    for (const block of carer.working_hours[DAYS[(day + 6) % 7]] ?? []) {
      const start = toMins(block.start), end = toMins(block.end);
      if (end <= start && end > 0) blocks.push([0, end]);
    }
    return blocks.sort((a, b) => a[0] - b[0]).reduce<[number, number][]>((merged, block) => {
      const last = merged.at(-1);
      if (last && block[0] <= last[1]) last[1] = Math.max(last[1], block[1]);
      else merged.push([...block]);
      return merged;
    }, []);
  };
  const onContract = (carer: SettingsCarer, date: string) => (!carer.contract_start_date || date >= carer.contract_start_date) && (!carer.contract_finish_date || date <= carer.contract_finish_date);
  const match = (name: string): SettingsCarer | undefined => {
    const linked = settings.carer_name_matches.filter((m) => normal(m.booking_name) === normal(name));
    const candidates = linked.length ? settings.carers.filter((c) => linked.some((m) => m.carer_id === c.id)) : settings.carers.filter((c) => normal(c.name) === normal(name));
    return candidates.length === 1 ? candidates[0] : undefined;
  };
  const carers = new Map<string, PreflightResult["carers"][number]>();
  const branches = new Map<string, PreflightResult["branches"][number]>();
  let visits = 0;
  for (const row of rows.slice(1)) {
    if (["true", "yes", "1"].includes(cell(row, "iscancelled").toLowerCase())) continue;
    if (!cell(row, "clientid") && !cell(row, "clientreferencecode") && !cell(row, "clientname")) continue;
    const rawDate = cell(row, "date");
    const dmy = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(rawDate);
    const date = dmy ? `${dmy[3]}-${dmy[2].padStart(2, "0")}-${dmy[1].padStart(2, "0")}` : rawDate.slice(0, 10);
    const dayIndex = (new Date(`${date}T00:00:00Z`).getUTCDay() + 6) % 7;
    const day = DAYS[dayIndex];
    const start = cell(row, "start").slice(0, 5), startMin = toMins(start);
    const duration = toMins(cell(row, "duration"));
    if (!day || !Number.isFinite(duration)) return "The bookings CSV contains an invalid date or duration.";
    const names = [...new Set(cell(row, "carers").split(",").map((n) => n.trim()).filter(Boolean))];
    const bookingBranches = cell(row, "team").split(",").map((b) => b.trim()).filter(Boolean);
    if (!bookingBranches.length) bookingBranches.push("");
    const branch = bookingBranches.join(", ");
    const branchRows = bookingBranches.map((branch) => {
      const branchKey = `${branch}\u0000${date}`;
      let group = branches.get(branchKey);
      if (!group) {
        const eligible = settings.carers.filter((c) => c.active && c.teams.includes(branch) && onContract(c, date) && intervals(c, dayIndex).length > 0);
        group = { branch, day, date, booked_carers: [], eligible_carers: eligible.map((c) => c.name), booked_hours: 0, eligible_hours: eligible.reduce((total, c) => total + intervals(c, dayIndex).reduce((sum, [a, b]) => sum + b - a, 0) / 60, 0) };
        branches.set(branchKey, group);
      }
      return group;
    });
    visits++;
    const assigned = new Set<string>();
    for (const name of names) {
      const carer = match(name), key = carer?.id ?? `unmatched:${normal(name)}`;
      if (assigned.has(key)) continue;
      assigned.add(key);
      for (const group of branchRows) {
        const displayName = carer?.name ?? name;
        if (!group.booked_carers.includes(displayName)) group.booked_carers.push(displayName);
        group.booked_hours += duration / 60;
      }
      let entry = carers.get(key);
      if (!entry) {
        entry = { name: carer?.name ?? name, carer_id: carer?.id ?? null, booked_hours: 0, booked_days: [], saved_days_off: carer ? DAYS.filter((_, index) => intervals(carer, index).length === 0) : [], weekly_max_hours: carer ? carer.weekly_max_hours ?? 60 : null, max_days_week: carer ? carer.max_days_week ?? 5 : null, issues: [] };
        carers.set(key, entry);
      }
      entry.booked_hours += duration / 60;
      if (!entry.booked_days.includes(day)) entry.booked_days.push(day);
      const flag = (code: string) => entry!.issues.push({ code, day, date, start, duration_min: duration, branch });
      if (!carer) flag("unmatched");
      else {
        if (!carer.active) flag("inactive");
        if (!onContract(carer, date)) flag("contract_dates");
        const blocks = intervals(carer, dayIndex);
        if (!blocks.length) flag("day_off");
        else {
          // Include the next day's carry for a visit crossing midnight.
          const extended = [...blocks, ...intervals(carer, (dayIndex + 1) % 7).map(([a, b]): [number, number] => [a + 1440, b + 1440])];
          let coveredUntil = startMin;
          for (const [a, b] of extended) if (a <= coveredUntil && b > coveredUntil) coveredUntil = b;
          if (coveredUntil < startMin + duration) flag("outside_hours");
        }
      }
    }
  }
  for (const entry of carers.values()) {
    if (entry.weekly_max_hours !== null && entry.booked_hours > entry.weekly_max_hours) entry.issues.push({ code: "weekly_hours" });
    if (entry.max_days_week !== null && entry.booked_days.length > entry.max_days_week) entry.issues.push({ code: "weekly_days" });
  }
  // Show every weekday for each branch represented in the bookings.
  for (const branch of new Set([...branches.values()].map((b) => b.branch))) for (let i = 0; i < 7; i++) {
    const date = addDays(info.firstDate, i), key = `${branch}\u0000${date}`;
    if (branches.has(key)) continue;
    const eligible = settings.carers.filter((c) => c.active && c.teams.includes(branch) && onContract(c, date) && intervals(c, i).length > 0);
    branches.set(key, { branch, day: DAYS[i], date, booked_carers: [], eligible_carers: eligible.map((c) => c.name), booked_hours: 0, eligible_hours: eligible.reduce((sum, c) => sum + intervals(c, i).reduce((n, [a, b]) => n + b - a, 0) / 60, 0) });
  }
  const profiles = [...carers.values()];
  return {
    week_start: info.firstDate,
    disclaimer: "Demo review of the uploaded CSV and current Settings only. No live availability, leave, skills or travel checks are fetched. Confirm the saved information before planning.",
    summary: { visits, assigned_carers: profiles.length, issues: profiles.reduce((n, c) => n + c.issues.length, 0), affected_carers: profiles.filter((c) => c.issues.length > 0).length },
    carers: profiles,
    branches: [...branches.values()].sort((a, b) => a.branch.localeCompare(b.branch) || a.date.localeCompare(b.date)),
  };
}
