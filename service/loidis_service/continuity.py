"""Read a CareLineLive Continuity report (xlsx, the 4 weeks before the planned week).

Same layout and matching as tools/shadow_trial/continuity.py: sheet "Continuity", client
name on the first row of each group (carried down), carer name in column 2, share in
column 4 (0-1 or 0-100). Names are matched to the problem's clients and carers by
normalised name; the carer's name only has to contain the matched carer's words.
"""

from __future__ import annotations

import io
from collections import defaultdict

from .errors import ServiceError
from .settings_file import norm_name

RECENT_SHARE = 0.2  # a carer who did at least this share of a client's visits is "familiar"


def parse_continuity(data: bytes) -> list[tuple[str, str, float]]:
    """Rows of (normalised client name, normalised carer text, share 0-1)."""
    import openpyxl

    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        sheet = wb["Continuity"] if "Continuity" in wb.sheetnames else wb[wb.sheetnames[0]]
        rows = list(sheet.iter_rows(values_only=True))
    except Exception:
        raise ServiceError("The Continuity report could not be read as an xlsx file.", 422) from None
    cur = None
    raw: list[tuple[str, str, float]] = []
    for r in rows[1:]:
        if len(r) < 4:
            continue
        if r[0]:
            cur = norm_name(str(r[0]))
        if not r[1] or cur is None or not isinstance(r[3], (int, float)):
            continue
        raw.append((cur, norm_name(str(r[1])), float(r[3])))
    scale = 100.0 if raw and max(p for _, _, p in raw) > 1.0 else 1.0
    return [(c, k, p / scale) for c, k, p in raw]


def recent_carers_from_report(
    rows: list[tuple[str, str, float]],
    client_by_name: dict[str, str],
    carer_names: dict[str, set[str]],
) -> tuple[dict[str, list[str]], dict[str, int]]:
    """{client id: [carer ids]} for shares >= RECENT_SHARE, and counts of rows used/unmatched.

    carer_names: carer id -> set of normalised names that identify them."""
    out: dict[str, set[str]] = defaultdict(set)
    stats = {"rows": len(rows), "used": 0, "client_unmatched": 0, "carer_unmatched": 0, "carer_ambiguous": 0}
    for client, carer_text, share in rows:
        cid = client_by_name.get(client)
        if cid is None:
            stats["client_unmatched"] += 1
            continue
        words = set(carer_text.split())
        hits = {k for k, names in carer_names.items() if any(set(n.split()) <= words for n in names if n)}
        if len(hits) > 1:
            stats["carer_ambiguous"] += 1
            continue
        if not hits:
            stats["carer_unmatched"] += 1
            continue
        stats["used"] += 1
        if share >= RECENT_SHARE:
            out[cid].add(next(iter(hits)))
    return {c: sorted(v) for c, v in out.items()}, stats


def carer_shares_from_bookings(live_bookings, settings) -> tuple[dict[str, dict[str, float]], int]:
    """{client id: {carer id: share 0-1}} from the bookings history, and how many booking carer
    names could not be matched to a settings carer. IDs and numbers only.

    share = the carer's visits to the client / the client's visits that had a carer. Visits with no
    carer do not count. Names are matched without the API, as `schedules.carer_weekdays` does: a
    saved name match first, then a unique normalised-name match against the settings carers."""
    if settings is None:
        return {}, 0
    saved = settings.saved_matches()
    by_name: dict[str, set[str]] = defaultdict(set)
    for c in settings.carers:
        if n := norm_name(c.name):
            by_name[n].add(c.id)
    known = {c.id for c in settings.carers}
    resolved: dict[str, str | None] = {}

    def carer_id(name: str) -> str | None:
        n = norm_name(name)
        if n not in resolved:
            if saved.get(n) in known:
                resolved[n] = saved[n]
            else:
                ids = by_name.get(n, set())
                resolved[n] = next(iter(ids)) if len(ids) == 1 else None
        return resolved[n]

    visits: dict[str, int] = defaultdict(int)
    by_carer: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for b in live_bookings:
        if getattr(b, "cancelled", False):
            continue
        names = {n for n in b.carer_names if norm_name(n)}
        if not names:
            continue
        visits[b.client_id] += 1
        for cid in {carer_id(n) for n in names} - {None}:
            by_carer[b.client_id][cid] += 1
    unmatched = len([n for n, cid in resolved.items() if cid is None])
    shares = {
        client: {carer: round(k / visits[client], 3) for carer, k in sorted(cs.items())}
        for client, cs in by_carer.items()
    }
    return shares, unmatched


def parse_shares(raw: str | None) -> dict[str, dict[str, float]]:
    """Validate the `continuity_shares` form field (JSON: client id -> carer id -> 0-1)."""
    import json

    if not raw or not raw.strip():
        return {}
    bad = ServiceError("continuity_shares must be a JSON object of client ID to carer ID to a share from 0 to 1.", 422)
    try:
        data = json.loads(raw)
    except ValueError:
        raise bad from None
    if not isinstance(data, dict):
        raise bad
    out: dict[str, dict[str, float]] = {}
    for cid, inner in data.items():
        if not isinstance(inner, dict):
            raise bad
        row = {}
        for k, v in inner.items():
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
                raise bad
            row[str(k)] = float(v)
        out[str(cid)] = row
    return out
