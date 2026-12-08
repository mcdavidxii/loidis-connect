// Small CSV helpers (no dependencies).

export function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let inQuotes = false;
  const src = text.replace(/^﻿/, "");
  for (let i = 0; i < src.length; i++) {
    const c = src[i];
    if (inQuotes) {
      if (c === '"' && src[i + 1] === '"') {
        cell += '"';
        i++;
      } else if (c === '"') inQuotes = false;
      else cell += c;
    } else if (c === '"') inQuotes = true;
    else if (c === ",") {
      row.push(cell);
      cell = "";
    } else if (c === "\n" || c === "\r") {
      if (c === "\r" && src[i + 1] === "\n") i++;
      row.push(cell);
      cell = "";
      if (row.length > 1 || row[0] !== "") rows.push(row);
      row = [];
    } else cell += c;
  }
  if (cell !== "" || row.length) {
    row.push(cell);
    rows.push(row);
  }
  return rows;
}

export function toCsv(rows: (string | number | null | undefined)[][]): string {
  return (
    rows
      .map((r) =>
        r
          .map((v) => {
            const s = v == null ? "" : String(v);
            return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
          })
          .join(","),
      )
      .join("\r\n") + "\r\n"
  );
}

export interface BookingsInfo {
  rows: number;
  visits: number;
  clients: number;
  carers: number;
  doubleUps: number;
  cancelled: number;
  unallocated: number;
  weeks: number;
  firstDate: string | null; // ISO date of the Monday
  problems: string[]; // never contain names or other personal data
}

// The real CareLineLive optimised bookings CSV (27 columns). Names are matched ignoring
// case, spaces and punctuation. Only these are needed; the rest are ignored.
const REQUIRED = [
  "BookingId",
  "ClientId",
  "Date",
  "Start",
  "Duration",
  "BookingType",
  "ClientReferenceCode",
  "ExpectedCarers",
  "Carers",
  "IsCancelled",
  "Team",
] as const;

const norm = (h: string) => h.toLowerCase().replace(/[^a-z0-9]/g, "");

export interface ClientNameEvidence { id: string; ref: string; name: string }

// Session-only display labels: never add these to saved settings or diagnostics.
export function clientNamesFromCsv(text: string): ClientNameEvidence[] {
  const rows = parseCsv(text);
  const header = (rows[0] ?? []).map(norm);
  const cell = (row: string[], column: string) => (row[header.indexOf(column)] ?? "").trim();
  const titles = new Set(["mr", "mrs", "miss", "ms", "dr", "mx", "master", "sir", "lady", "rev", "prof"]);
  const withoutTitles = (words: string[]) => words.filter((word) => !titles.has(word.replace(/^\.+|\.+$/g, "").toLowerCase()));
  return rows.slice(1).flatMap((row) => {
    const full = cell(row, "clientname").replace(/\s+/g, " ");
    const id = cell(row, "clientid");
    const ref = cell(row, "clientreferencecode");
    if (!full || (!id && !ref) || full.toLowerCase() === ref.toLowerCase()) return [];
    const comma = full.indexOf(",");
    const parts = full.split(" ");
    const surname = comma >= 0 ? full.slice(0, comma) : parts.pop()!;
    const given = withoutTitles(comma >= 0 ? full.slice(comma + 1).trim().split(" ") : parts).filter(Boolean);
    const last = withoutTitles(surname.split(" ")).join(" ") || surname;
    return [{ id, ref, name: given.length ? `${last}, ${given[0][0].toUpperCase()}` : last }];
  });
}

export function resolveClientNames(evidence: ClientNameEvidence[], clients: { id: string; ref?: string | null }[]): Map<string, string> {
  const refKey = (value: string | null | undefined) => (value ?? "").trim().toLowerCase();
  const unique = (values: string[]) => {
    const names = new Map(values.map((name) => [name.toLowerCase(), name]));
    return names.size === 1 ? [...names.values()][0] : undefined;
  };
  const idsByRef = new Map<string, Set<string>>();
  const evidenceById = new Map<string, ClientNameEvidence[]>();
  const evidenceByRef = new Map<string, ClientNameEvidence[]>();
  evidence.forEach((entry) => {
    if (entry.id) {
      const list = evidenceById.get(entry.id) ?? [];
      list.push(entry);
      evidenceById.set(entry.id, list);
    }
    const key = refKey(entry.ref);
    if (key) {
      const list = evidenceByRef.get(key) ?? [];
      list.push(entry);
      evidenceByRef.set(key, list);
    }
  });
  clients.forEach((c) => {
    const key = refKey(c.ref);
    if (key) idsByRef.set(key, new Set([...(idsByRef.get(key) ?? []), c.id]));
  });
  const names = new Map<string, string>();
  clients.forEach((c) => {
    const byId = evidenceById.get(c.id) ?? [];
    const refEvidence = evidenceByRef.get(refKey(c.ref)) ?? [];
    const byRef = idsByRef.get(refKey(c.ref))?.size === 1 && refEvidence.every((e) => !e.id || e.id === c.id)
      ? refEvidence : [];
    const name = unique((byId.length ? byId : byRef).map((e) => e.name));
    if (name) names.set(c.id, name);
  });
  return names;
}

function parseDate(s: string): Date | null {
  const t = s.trim();
  const m = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(t) ?? null;
  const d = m ? new Date(Date.UTC(+m[3], +m[2] - 1, +m[1])) : /^\d{4}-\d{2}-\d{2}/.test(t) ? new Date(t.slice(0, 10) + "T00:00:00Z") : null;
  return d && !Number.isNaN(d.getTime()) ? d : null;
}

// Checks the bookings CSV in the browser, only to show counts and problems.
// Messages mention counts and column names, never cell values.
export function summariseBookings(text: string): BookingsInfo {
  const info: BookingsInfo = {
    rows: 0, visits: 0, clients: 0, carers: 0, doubleUps: 0, cancelled: 0, unallocated: 0, weeks: 0, firstDate: null, problems: [],
  };
  const rows = parseCsv(text);
  if (rows.length < 2) {
    info.problems.push("The file has no booking rows.");
    return info;
  }
  const header = rows[0].map(norm);
  const col: Record<string, number> = {};
  for (const name of REQUIRED) col[name] = header.indexOf(norm(name));
  const missingCols = REQUIRED.filter((n) => col[n] < 0);
  if (missingCols.length) {
    info.problems.push(`Required column(s) not found: ${missingCols.join(", ")}.`);
    return info;
  }
  const cell = (r: string[], name: string) => (r[col[name]] ?? "").trim();

  const clients = new Set<string>();
  const carers = new Set<string>();
  const mondays = new Set<string>();
  const seenIds = new Set<string>();
  let missingId = 0;
  let badDate = 0;
  let duplicateIds = 0;
  let shortRows = 0;
  for (const r of rows.slice(1)) {
    info.rows++;
    if (r.length < header.length) shortRows++;
    if (["true", "yes", "1"].includes(cell(r, "IsCancelled").toLowerCase())) {
      info.cancelled++;
      continue;
    }
    // Bookings with no client at all (e.g. "Office" time) are not client visits; skip them.
    if (!cell(r, "ClientId") && !cell(r, "ClientReferenceCode") && !cell(r, "ClientName")) continue;
    const id = cell(r, "BookingId");
    if (!id) missingId++;
    else if (seenIds.has(id)) duplicateIds++;
    else seenIds.add(id);
    info.visits++;
    clients.add(cell(r, "ClientId"));
    const d = parseDate(cell(r, "Date"));
    if (!d) badDate++;
    else {
      const monday = new Date(d);
      monday.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7));
      const iso = monday.toISOString().slice(0, 10);
      mondays.add(iso);
      if (!info.firstDate || iso < info.firstDate) info.firstDate = iso;
    }
    if (Number(cell(r, "ExpectedCarers")) >= 2) info.doubleUps++;
    const names = cell(r, "Carers").split(",").map((n) => n.trim()).filter(Boolean);
    if (names.length === 0) info.unallocated++;
    names.forEach((n) => carers.add(n));
  }
  info.clients = clients.size;
  info.carers = carers.size;
  info.weeks = mondays.size;
  if (info.visits === 0) info.problems.push("Every row is cancelled; there is nothing to plan.");
  if (shortRows) info.problems.push(`${shortRows} row(s) have fewer columns than the header.`);
  if (missingId) info.problems.push(`${missingId} row(s) have no BookingId.`);
  if (duplicateIds) info.problems.push(`${duplicateIds} row(s) repeat a BookingId.`);
  if (badDate) info.problems.push(`${badDate} row(s) have a Date that is not dd/mm/yyyy.`);
  if (mondays.size > 1) {
    info.problems.push(`The file covers ${mondays.size} different weeks; upload one week (Monday to Sunday).`);
  }
  return info;
}
