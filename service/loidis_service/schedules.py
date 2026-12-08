"""Client schedules: learned from past bookings, kept in the settings file, turned into the
visits of a draft week (docs/ENGINE_API.md, "Client schedules").

CareLineLive has no API or export for client schedule entries, so the service learns them from
bookings CSVs of past weeks; the coordinator confirms them. Nothing here is stored or logged:
logs and errors carry counts only.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from .bookings import Booking, _date, monday_of, require_valid, short_client_name
from .errors import ServiceError
from .settings_file import DAYS, ClientSchedule, ScheduleVisit, SettingsFile, hhmm_to_min, norm_name

log = logging.getLogger("loidis_service")

ROUND_MIN = 5
DRAFT_NOTICE = "Draft from client schedules – bookings for this week are not generated in CareLineLive yet."


def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _truthy(s: str) -> bool:
    return (s or "").strip().lower() in {"yes", "true", "1", "y", "suspended"}


def hhmm(minutes: int) -> str:
    m = minutes % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


_DAYNAME = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
RECENT_WEEKS = 4  # a visit is judged first on the last this-many weeks of bookings supplied
RECENT_MIN = 3  # seen in at least this many of them: regular, even if new
SLOT_MIN = 30 # a booking belongs to a slot if its start is within this many minutes of the slot's median


def _mode(values: list[int]) -> int:
    """Most common value; ties go to the larger one."""
    c: dict[int, int] = defaultdict(int)
    for v in values:
        c[v] += 1
    return max(c, key=lambda v: (c[v], v))


def _recent_mode(items: list[Booking], attr: str) -> int:
    """Most frequent value of a booking field; a tie goes to the value seen in the latest week."""
    count: dict[int, int] = defaultdict(int)
    latest: dict[int, date] = {}
    for b in items:
        v = getattr(b, attr)
        count[v] += 1
        latest[v] = max(latest.get(v, b.day), b.day)
    return max(count, key=lambda v: (count[v], latest[v], v))


def _cluster(items: list[Booking]) -> list[list[Booking]]:
    """Greedy by start time: a booking joins the current slot while its start is within SLOT_MIN of the
    slot's median start, else it starts a new slot."""
    out: list[list[Booking]] = []
    for b in sorted(items, key=lambda b: (b.start, b.day)):
        if out and abs(b.start - statistics.median([x.start for x in out[-1]])) <= SLOT_MIN:
            out[-1].append(b)
        else:
            out.append([b])
    return out


def _uk(d: date) -> str:
    return d.strftime("%d/%m/%Y")


# --------------------------------------------------------------------------- client list
def parse_client_list(data: bytes) -> list[dict]:
    """The CareLineLive client CSV: ClientReferenceCode (required), ClientName, ClientDefaultTeam,
    LastCompletedBooking, LastScheduleUpdate, ClientSuspended, SuspensionReason."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    rows = [r for r in csv.reader(io.StringIO(text)) if any(c.strip() for c in r)]
    if len(rows) < 2:
        raise ServiceError("The client list has no rows.", 422)
    col = {_key(h): i for i, h in enumerate(rows[0])}
    if "clientreferencecode" not in col:
        raise ServiceError("Columns not found in the client list: ClientReferenceCode.", 422)

    def cell(r: list[str], name: str) -> str:
        i = col.get(_key(name))
        return r[i].strip() if i is not None and i < len(r) else ""

    out = []
    for r in rows[1:]:
        ref = cell(r, "ClientReferenceCode")
        if not ref:
            continue
        out.append({
            "ref": ref, "name": cell(r, "ClientName"), "team": cell(r, "ClientDefaultTeam"),
            "last_booking": _date(cell(r, "LastCompletedBooking")) if cell(r, "LastCompletedBooking") else None,
            "last_update": _date(cell(r, "LastScheduleUpdate")) if cell(r, "LastScheduleUpdate") else None,
            "suspended": _truthy(cell(r, "ClientSuspended")),
        })
    if not out:
        raise ServiceError("The client list has no rows with a ClientReferenceCode.", 422)
    return out


# --------------------------------------------------------------------------- learning
def _combine(files: list[bytes]) -> list[Booking]:
    seen: set[str] = set()
    live: list[Booking] = []
    for n, data in enumerate(files, 1):
        try:
            rows, _ = require_valid(data, allow_many_weeks=True)
        except ServiceError as e:
            if len(files) > 1:
                raise ServiceError(f"Bookings file {n}: {e.message}", e.status) from None
            raise
        for b in rows:
            if b.cancelled or b.booking_id in seen:
                continue
            seen.add(b.booking_id)
            live.append(b)
    return live


def _shared_carer_overlaps(slots: list[dict], schedules: dict, settings: SettingsFile | None) -> list[dict]:
    """Advisory only: use date-level evidence for each selected slot; emit no carer names.

    Confirmed visits are preserved by the caller's UI. Match their times to source slots
    only by an unambiguous, mutual nearest match within the same weekday and type.
    """
    effective = []
    for slot in slots:
        cid, wd, btype = slot["client_id"], slot["weekday"], slot["booking_type"]
        previous = settings.client_schedules.get(cid) if settings else None
        current = dict(slot)
        if previous and previous.confirmed:
            peers = [s for s in slots if (s["client_id"], s["weekday"], s["booking_type"]) == (cid, wd, btype)]
            candidates = [v for v in previous.visits if DAYS[wd] in v.days and v.booking_type == btype]
            if not candidates:
                continue
            distance = min(abs(hhmm_to_min(v.start) - slot["start"]) for v in candidates)
            nearest = [v for v in candidates if abs(hhmm_to_min(v.start) - slot["start"]) == distance]
            if len(nearest) != 1:
                continue
            visit = nearest[0]
            reverse_distance = min(abs(s["start"] - hhmm_to_min(visit.start)) for s in peers)
            if sum(abs(s["start"] - hhmm_to_min(visit.start)) == reverse_distance for s in peers) != 1 or distance != reverse_distance:
                continue
            current.update(start=hhmm_to_min(visit.start), duration=visit.duration_min,
                           repeat=visit.repeat, anchor=visit.fortnight_anchor)
        effective.append(current)

    flags = []
    for i, a in enumerate(effective):
        for b in effective[i + 1:]:
            if a["client_id"] == b["client_id"] or a["weekday"] != b["weekday"]:
                continue
            if a["repeat"] == b["repeat"] == "fortnightly" and (a["anchor"] - b["anchor"]).days % 14:
                continue
            overlap = min(a["start"] + a["duration"], b["start"] + b["duration"]) - max(a["start"], b["start"])
            if overlap <= 0:
                continue
            shared_dates = {d for d in a["carers"] if a["carers"][d] & b["carers"].get(d, set())}
            # Count dates, not rows or shared carers. Duplicates and double-up visits
            # must not turn a single historical occasion into repeated evidence.
            if len(shared_dates) < 2:
                continue
            for own, other in ((a, b), (b, a)):
                cid = own["client_id"]
                flags.append({
                    "client_id": cid, "client_ref": schedules[cid]["client_ref"],
                    "display_name": schedules[cid]["display_name"], "related_client_id": other["client_id"],
                    "kind": "shared_carer_overlap",
                    "day": DAYS[own["weekday"]], "booking_type": own["booking_type"],
                    "start": hhmm(own["start"]), "duration_min": own["duration"],
                    "related_start": hhmm(other["start"]), "related_duration_min": other["duration"],
                    "related_booking_type": other["booking_type"], "shared_dates": len(shared_dates),
                    "overlap_min": overlap,
                    "detail": (f"{_DAYNAME[own['weekday']]} {hhmm(own['start'])}–{hhmm(own['start'] + own['duration'])} "
                               f"and {hhmm(other['start'])}–{hhmm(other['start'] + other['duration'])} overlap by {overlap} minutes; "
                               f"a shared carer was recorded on {len(shared_dates)} distinct dates in the supplied bookings. "
                               "Review the times or plan separate carers.")})
    return flags


def shared_carer_links(slots: list[dict]) -> list[dict]:
    """Pairs of different clients who had a carer in common on >=2 distinct dates on a
    weekday (any slots that day). One entry per pair per weekday, client_id < related_client_id.
    Ids, day and counts only: no names."""
    by_day_client: dict[tuple[int, str], dict[date, set[str]]] = {}
    for s in slots:
        per_date = by_day_client.setdefault((s["weekday"], s["client_id"]), defaultdict(set))
        for d, names in s["carers"].items():
            per_date[d] |= names
    links = []
    keys = sorted(by_day_client)
    for i, (wd_a, a) in enumerate(keys):
        for wd_b, b in keys[i + 1:]:
            if wd_a != wd_b or a == b:
                continue
            ca, cb = by_day_client[(wd_a, a)], by_day_client[(wd_b, b)]
            n = sum(1 for d, names in ca.items() if names & cb.get(d, set()))
            if n >= 2:
                lo, hi = sorted((a, b))
                links.append({"client_id": lo, "related_client_id": hi, "day": DAYS[wd_a], "shared_dates": n})
    links.sort(key=lambda x: (DAYS.index(x["day"]), x["client_id"], x["related_client_id"]))
    return links


def add_clash_distances(flags: list[dict], locations: dict[str, tuple[float, float]]) -> int:
    """Add distance_km (straight line), travel_min_car and travel_min_foot to each flag
    or carer link (any dict with client_id / related_client_id; flags of another kind are
    skipped) whose two clients both have a location. Numbers only.
    Returns how many entries were given a distance."""
    from loidis_rota.models import Location
    from loidis_rota.travel import ROAD_FACTOR, distance_km, travel_minutes

    n = 0
    for f in flags:
        if f.get("kind", "shared_carer_overlap") != "shared_carer_overlap":
            continue
        a, b = locations.get(f["client_id"]), locations.get(f.get("related_client_id"))
        if not a or not b:
            continue
        la, lb = Location(*a), Location(*b)
        f["distance_km"] = round(distance_km(la, lb) / ROAD_FACTOR, 1)  # undo the road factor: straight line
        f["travel_min_car"] = travel_minutes(la, lb, "car")
        f["travel_min_foot"] = travel_minutes(la, lb, "foot")
        n += 1
    return n


def carer_weekdays(live: list[Booking], settings: SettingsFile | None) -> tuple[list[dict], int]:
    """Which weekdays each carer usually works, from the live bookings (no API, no names returned).

    Booking carer names are mapped to settings carer ids by the saved name matches, else by a unique
    normalised-name match. Returns ({carer_id, weeks_supplied, weeks_worked, weekday_weeks,
    avg_hours_per_week_worked, max_days_in_a_week} per carer id, number of booking names left unmatched)."""
    if settings is None:
        return [], 0
    saved = settings.saved_matches()
    by_name: dict[str, set[str]] = defaultdict(set)
    for c in settings.carers:
        if n := norm_name(c.name):
            by_name[n].add(c.id)
    known = {c.id for c in settings.carers}

    def carer_id(name: str) -> str | None:
        n = norm_name(name)
        if saved.get(n) in known:
            return saved[n]
        ids = by_name.get(n, set())
        return next(iter(ids)) if len(ids) == 1 else None

    resolved: dict[str, str | None] = {}
    weeks_supplied = len({monday_of(b.day) for b in live})
    days: dict[str, dict[int, set[date]]] = defaultdict(lambda: defaultdict(set))
    minutes: dict[str, dict[date, int]] = defaultdict(lambda: defaultdict(int))
    by_week: dict[str, dict[date, set[int]]] = defaultdict(lambda: defaultdict(set))
    for b in live:
        wk = monday_of(b.day)
        for name in {n for n in b.carer_names if norm_name(n)}:
            if name not in resolved:
                resolved[name] = carer_id(name)
            cid = resolved[name]
            if cid:
                days[cid][b.day.weekday()].add(wk)
                by_week[cid][wk].add(b.day.weekday())
                minutes[cid][wk] += b.duration
    unmatched = len({norm_name(n) for n, cid in resolved.items() if cid is None})
    out = []
    for cid in sorted(days):
        worked = {w for ws in days[cid].values() for w in ws}
        out.append({
            "carer_id": cid, "weeks_supplied": weeks_supplied, "weeks_worked": len(worked),
            "weekday_weeks": {DAYS[wd]: len(ws) for wd, ws in sorted(days[cid].items())},
            "avg_hours_per_week_worked": round(sum(minutes[cid].values()) / 60 / len(worked), 1),
            # the most distinct days worked in any one supplied week (for a suggested days-a-week limit)
            "max_days_in_a_week": max(len(d) for d in by_week[cid].values())})
    return out, unmatched


def learn(files: list[bytes], client_list: bytes | None, settings: SettingsFile | None) -> dict:
    live = _combine(files)
    if not live:
        raise ServiceError("The bookings files have no live (not cancelled) bookings.", 422)
    weeks = sorted({monday_of(b.day) for b in live})
    n_weeks = len(weeks)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    by_client: dict[str, list[Booking]] = defaultdict(list)
    for b in live:
        by_client[b.client_id].append(b)

    schedules: dict[str, dict] = {}
    one_offs: list[dict] = []
    counts = {"weekly": 0, "fortnightly": 0, "visits": 0, "possibly_ended": 0, "recent_only": 0}
    # the last RECENT_WEEKS Mondays covered; with fewer weeks uploaded the older rules apply unchanged
    recent: set[date] = set(weeks[-RECENT_WEEKS:]) if n_weeks >= RECENT_WEEKS else set()
    notes: list[str] = []
    if not recent:
        notes.append(f"Only {n_weeks} week(s) of bookings were supplied (fewer than {RECENT_WEEKS}), so the "
                     "recent-weeks rule was not used: visits are learned from all weeks supplied.")
    possibly_ended: dict[str, dict] = {}
    visit_rules: dict[str, dict[str, dict]] = {}
    irregular = 0
    period_changes: list[dict] = []
    display: dict[str, str] = {}
    refs: dict[str, str] = {}
    retained_slots: list[dict] = []
    visit_evidence: dict[str, dict[str, dict]] = {}

    for cid, bs in sorted(by_client.items()):
        refs[cid] = next((b.client_ref for b in bs if b.client_ref), "")
        display[cid] = short_client_name(next((b.client_name for b in bs if b.client_name), "")) or refs[cid]
        base_c = {"client_id": cid, "client_ref": refs[cid], "display_name": display[cid]}
        merged: dict[tuple, dict] = {}
        ended: list[tuple] = []  # (weekday, booking type, start, weeks present, repeat) for possibly-ended visits
        observed_start_times: list[dict] = []
        by_slot: dict[tuple[int, str], list[Booking]] = defaultdict(list)
        for b in bs:
            by_slot[(b.day.weekday(), b.booking_type)].append(b)
        for (wd, btype), items in sorted(by_slot.items()):
            observed: dict[int, set[date]] = defaultdict(set)
            for b in items:
                observed[b.start].add(monday_of(b.day))
            for observed_start, observed_weeks in sorted(observed.items()):
                observed_start_times.append({"day": DAYS[wd], "booking_type": btype, "start": hhmm(observed_start),
                                             "weeks": [w.isoformat() for w in sorted(observed_weeks)]})
            slots = _cluster(items)
            ended_before = len(ended)
            infos = []
            for sl in slots:
                present: dict[date, list[date]] = defaultdict(list)
                for b in sl:
                    present[monday_of(b.day)].append(b.day)
                # start, length and carers needed come from the recent weeks when the slot has any
                # bookings there (most frequent value; a tie goes to the latest week), else from all
                basis = [b for b in sl if monday_of(b.day) in recent] if recent else []
                basis = basis or sl
                med = statistics.median(sorted(b.start for b in basis))
                start = (int(round(med / ROUND_MIN)) * ROUND_MIN) % 1440
                dur = _recent_mode(basis, "duration")
                need = _recent_mode(basis, "expected")
                infos.append((sl, present, start, dur, need))
            # A recurring time on both week parities establishes a weekly visit. Other
            # clusters can be retimings of that visit; only a shared booking date is
            # evidence that they are an additional visit rather than a replacement.
            weekly_dates = [
                {b.day for b in sl}
                for sl, present, *_ in infos
                if len(present) * 2 >= len(weeks)
                and any((w - min(present)).days % 14 != 0 for w in present)
            ]
            # a slot that moved by more than 30 minutes inside the period: its earlier and later
            # clusters share no week (counts only; the flag text has times, not names)
            for i, (_, pa, sa, *_r) in enumerate(infos):
                for _, pb, sb, *_r2 in infos[i + 1:]:
                    if max(pa) < min(pb) or max(pb) < min(pa):
                        (ea, sa_), (la, sb_) = ((pa, sa), (pb, sb)) if max(pa) < min(pb) else ((pb, sb), (pa, sa))
                        change = "moved" if len(la) >= 2 else "one_week"
                        if len(la) >= 2:
                            text = (f"{_DAYNAME[wd]} {btype}: the usual time moved from {hhmm(sa_)} to "
                                    f"{hhmm(sb_)} during the weeks supplied – check their visits")
                        else:
                            wk0 = min(la)
                            text = (f"{_DAYNAME[wd]} {btype}: at {hhmm(sb_)} instead of the usual {hhmm(sa_)} in the "
                                    f"week of {wk0.strftime('%d/%m')} – a one-off or a new time? Check their visits")
                        period_changes.append({
                            **base_c, "kind": "changed_in_period", "detail": text,
                            "day": DAYS[wd], "booking_type": btype, "change": change,
                            "from_start": hhmm(sa_), "to_start": hhmm(sb_), "week": min(la).isoformat()})
            classified = []
            for i, (sl, present, start, dur, need) in enumerate(infos):
                pw = sorted(present)
                # a later slot that shares no week with this one replaced it (a time change inside the
                # period): keep only the later slot, and drop this one without listing it as irregular
                # (only if the later slot is in 2 or more weeks; a single later week is a one-off)
                if any(min(q[1]) > max(present) and len(q[1]) >= 2 for q in infos if q is not infos[i]):
                    continue
                earlier = any(max(q[1]) < min(present) for q in infos if q is not infos[i])
                replaced = earlier and len(pw) >= 2
                single_later = earlier and len(pw) < 2
                # a slot that replaced an earlier one is judged on the weeks since it started
                wk = [w for w in weeks if w >= pw[0]] if replaced else weeks
                repeat, anchor = None, None
                retimed_weekly = False
                rule = "long-run"
                recent_n = sum(1 for w in pw if w in recent) if recent else 0
                half_rule = len(pw) * 2 >= len(wk)  # at least half the weeks counted (rounded up)
                # fortnightly: 4+ weeks counted, in 2+ weeks all the same parity and none of the other
                if single_later:
                    pass  # one week at a new time after a regular one: listed, not added
                elif (len(wk) >= 4 and len(pw) >= 2 and all((w - pw[0]).days % 14 == 0 for w in pw)):
                    dates = {b.day for b in sl}
                    retimed_weekly = any(
                        max(dates) >= min(baseline) and max(baseline) >= min(dates)
                        and not dates & baseline for baseline in weekly_dates)
                    if not retimed_weekly:
                        repeat, anchor = "fortnightly", pw[0]
                        if recent and recent_n == 0:  # none of the recent weeks: not planned, check it
                            repeat, anchor = None, None
                            ended.append((wd, btype, start, pw, "fortnightly"))
                            continue
                elif recent and recent_n >= RECENT_MIN:
                    repeat = "weekly"
                    rule = "long-run" if half_rule else "recent"
                elif half_rule:
                    if recent and recent_n == 0:  # regular over the long run but gone in the recent weeks
                        ended.append((wd, btype, start, pw, "weekly"))
                        continue
                    repeat = "weekly"
                classified.append((sl, present, start, dur, need, repeat, anchor, retimed_weekly, rule, recent_n))

            # Varying time: the same visit booked at different times can split into slots that each
            # miss the weekly rules. When no slot is recurring, at most one booking of this type falls
            # on any date, and the slots' weeks combined qualify, plan ONE weekly visit and flag it.
            if (len(infos) >= 2 and not any(c[5] for c in classified)
                    and len({b.day for b in items}) == len(items)):
                union = {w for _, present, *_ in infos for w in present}
                union_recent_n = sum(1 for w in union if w in recent) if recent else 0
                if ((recent and union_recent_n >= RECENT_MIN)
                        or (len(union) * 2 >= len(weeks) and (not recent or union_recent_n > 0))):
                    basis = [b for b in items if monday_of(b.day) in recent] if recent else []
                    basis = basis or items
                    med = statistics.median(sorted(b.start for b in basis))
                    start = (int(round(med / ROUND_MIN)) * ROUND_MIN) % 1440
                    present_all: dict[date, list[date]] = defaultdict(list)
                    for b in items:
                        present_all[monday_of(b.day)].append(b.day)
                    earliest, latest = min(b.start for b in items), max(b.start for b in items)
                    classified = [(sorted(items, key=lambda b: (b.start, b.day)), present_all, start,
                                   _recent_mode(basis, "duration"), _recent_mode(basis, "expected"),
                                   "weekly", None, False, "varying_time", union_recent_n)]
                    del ended[ended_before:]
                    period_changes.append({
                        **base_c, "kind": "changed_in_period",
                        "detail": (f"{_DAYNAME[wd]} {btype}: booked at varying times ({hhmm(earliest)} to "
                                   f"{hhmm(latest)}) – planned as one weekly visit at {hhmm(start)}; "
                                   "check their visits"),
                        "day": DAYS[wd], "booking_type": btype, "change": "variation",
                        "from_start": hhmm(earliest), "to_start": hhmm(start), "week": None})

            # Shorter windows after a phased move can make two replacement times
            # qualify as weekly. Keep the better-supported candidate unless a
            # shared date proves that both visits occurred alongside each other.
            # Resolve only overlapping ranges: phased moves retain their handling above.
            selected_weekly_dates = []
            retimed_weekly_indices = set()
            weekly_candidates = sorted(
                (i for i, candidate in enumerate(classified) if candidate[5] == "weekly"),
                key=lambda i: (len(classified[i][1]), max(classified[i][1])), reverse=True)
            for i in weekly_candidates:
                dates = {b.day for b in classified[i][0]}
                if any(max(dates) >= min(baseline) and max(baseline) >= min(dates)
                       and not dates & baseline for baseline in selected_weekly_dates):
                    retimed_weekly_indices.add(i)
                else:
                    selected_weekly_dates.append(dates)

            for i, (sl, present, start, dur, need, repeat, anchor, retimed_weekly, rule, recent_n) in enumerate(classified):
                if repeat == "fortnightly":
                    dates = {b.day for b in sl}
                    if any(max(dates) >= min(baseline) and max(baseline) >= min(dates)
                           and not dates & baseline for baseline in selected_weekly_dates):
                        repeat, retimed_weekly = None, True
                if i in retimed_weekly_indices:
                    repeat, retimed_weekly = None, True
                    period_changes.append({
                        **base_c, "kind": "changed_in_period",
                        "detail": (f"{_DAYNAME[wd]} {btype}: {hhmm(start)} overlaps another weekly time, "
                                   "with no bookings alongside it on the same date – kept as a time variation; "
                                   "check their visits"),
                        "day": DAYS[wd], "booking_type": btype, "change": "variation",
                        "from_start": None, "to_start": hhmm(start), "week": None})
                if repeat is None:
                    irregular += 1
                    for b in sorted(sl, key=lambda b: (b.day, b.start)):
                        one_offs.append({
                            **base_c, "date": b.day.isoformat(), "start": hhmm(round(b.start / ROUND_MIN) * ROUND_MIN),
                            "duration_min": b.duration, "booking_type": btype,
                            "detail": ("A weekly visit was observed at another time, with no evidence of a separate visit "
                                       "alongside the weekly pattern; "
                                       "kept as a time variation for review, not an additional recurring visit."
                                       if retimed_weekly else
                                       "Happened in fewer than half of the weeks supplied, so it was not added.")})
                    continue
                m = merged.setdefault((start, dur, btype, need, repeat, anchor), {"days": set()})
                m["days"].add(wd)
                m.setdefault("rules", []).append((rule, recent_n))
                if repeat == "fortnightly":
                    expected = sum(1 for w in weeks if w >= anchor and (w - anchor).days % 14 == 0)
                    m.setdefault("evidence", []).append((len(present), expected))
                carers: dict[date, set[str]] = defaultdict(set)
                for b in sl:
                    carers[b.day].update(n for name in b.carer_names if (n := norm_name(name)))
                retained_slots.append({"client_id": cid, "weekday": wd, "booking_type": btype,
                                       "start": start, "duration": dur, "repeat": repeat, "anchor": anchor,
                                       "carers": carers})
        visits: list[ScheduleVisit] = []
        evidence: dict[str, dict] = {}
        for i, ((start, dur, btype, need, repeat, anchor), m) in enumerate(
                sorted(merged.items(), key=lambda kv: (min(kv[1]["days"]), kv[0][0], kv[0][2])), 1):
            visits.append(ScheduleVisit(
                id=f"v{i}", days=[DAYS[d] for d in sorted(m["days"])], start=hhmm(start), duration_min=dur,
                booking_type=btype, carers_needed=need, repeat=repeat, fortnight_anchor=anchor))
            counts[repeat] += 1
            if m.get("evidence"):
                # the least supported day of the visit decides
                seen, expected = min(m["evidence"], key=lambda e: (e[0] - e[1], e[0]))
                evidence[f"v{i}"] = {"weeks_seen": seen, "weeks_expected": expected}
            # which rule qualified the visit; "recent" = only the recent-weeks rule (the least supported day)
            rules = m["rules"]
            rule_ = ("recent" if any(r == "recent" for r, _ in rules)
                     else "varying_time" if any(r == "varying_time" for r, _ in rules) else "long-run")
            counts["recent_only"] += rule_ == "recent"
            visit_rules.setdefault(cid, {})[f"v{i}"] = {
                "rule": rule_, "recent_weeks_seen": min(n for _, n in rules) if recent else None}
        if evidence:
            visit_evidence[cid] = evidence
        if ended:
            ended.sort(key=lambda e: (e[0], e[1], e[2]))
            possibly_ended[cid] = {**base_c, "items": [
                {"day": DAYS[wd], "booking_type": btype, "start": hhmm(st), "repeat": rp,
                 "last_seen_week": max(pw).isoformat(), "weeks_seen": len(pw)}
                for wd, btype, st, pw, rp in ended]}
            counts["possibly_ended"] += len(ended)
        if visits:
            # Preserve evidence across imports without affecting the selected visit pattern.
            previous = settings.client_schedules.get(cid) if settings else None
            history: dict[tuple[str, str, str], set[str]] = defaultdict(set)
            for h in [*(previous.observed_start_times if previous else []), *observed_start_times]:
                history[(h["day"], h["booking_type"], h["start"])].update(h["weeks"])
            observed_start_times = [
                {"day": day, "booking_type": btype, "start": start, "weeks": sorted(observed_weeks)}
                for (day, btype, start), observed_weeks in sorted(
                    history.items(), key=lambda entry: (DAYS.index(entry[0][0]), entry[0][1], entry[0][2]))]
            sc = ClientSchedule(client_ref=refs[cid], confirmed=False, learned_from=[w.isoformat() for w in weeks],
                                updated_at=now, visits=visits, observed_start_times=observed_start_times)
            schedules[cid] = {**sc.to_dict(), "display_name": display[cid]}
            counts["visits"] += len(visits)
    one_offs.sort(key=lambda o: (o["date"], o["start"], o["client_id"]))
    client_activity = [
        {"client_id": cid, "first_week": min(monday_of(b.day) for b in bs).isoformat(),
         "last_week": max(monday_of(b.day) for b in bs).isoformat(),
         "weeks_booked": len({monday_of(b.day) for b in bs})}
        for cid, bs in sorted(by_client.items())]

    flags: list[dict] = [*period_changes, *_shared_carer_overlaps(retained_slots, schedules, settings)]
    if client_list:
        ref_to_id = {r: c for c, r in refs.items() if r}
        if settings:
            for sc_ in settings.clients:
                if sc_.ref:
                    ref_to_id.setdefault(sc_.ref, sc_.id)
        for row in parse_client_list(client_list):
            cid = ref_to_id.get(row["ref"], row["ref"])
            name = short_client_name(row["name"]) or display.get(cid) or row["ref"]
            display.setdefault(cid, name)
            base = {"client_id": cid, "client_ref": row["ref"], "display_name": name}
            if row["suspended"]:
                flags.append({**base, "kind": "suspended",
                              "detail": "Suspended in CareLineLive – check before using their schedule."})
            elif cid not in by_client:
                flags.append({**base, "kind": "no_bookings_in_period",
                              "detail": "No bookings in the weeks supplied, so no schedule was learned."})
            if row["last_update"] and row["last_update"] > weeks[0]:
                flags.append({**base, "kind": "changed",
                              "detail": f"Schedule changed in CareLineLive on {_uk(row['last_update'])} – check their visits"})
    log.info("learn weeks=%d bookings=%d schedules=%d irregular=%d changed_in_period=%d flags=%d",
             n_weeks, len(live), len(schedules), irregular, len(period_changes), len(flags))
    cw, cw_unmatched = carer_weekdays(live, settings)
    return {
        "weeks": [w.isoformat() for w in weeks],
        "carer_weekdays": cw,
        "carer_weekdays_unmatched": cw_unmatched,
        "schedules": schedules,
        "one_offs": one_offs,
        "client_activity": client_activity,
        "visit_evidence": visit_evidence,
        "visit_rules": visit_rules,
        "possibly_ended": possibly_ended,
        "notes": notes,
        "recent_weeks": [w.isoformat() for w in sorted(recent)],
        "flags": flags,
        "carer_links": shared_carer_links(retained_slots),
        "counts": {
            "weeks": n_weeks, "bookings": len(live), "clients": len(by_client), "schedules": len(schedules),
            "visits": counts["visits"], "weekly": counts["weekly"], "fortnightly": counts["fortnightly"],
            "one_offs": len(one_offs), "irregular": irregular, "changed_in_period": len(period_changes),
            "flags": len(flags), "possibly_ended": counts["possibly_ended"], "recent_only": counts["recent_only"],
        },
    }


# --------------------------------------------------------------------------- generating a draft week
def scheduled_bookings(
    settings: SettingsFile, week_start: date, suspended_refs: set[str] | None = None,
    names: dict[str, str] | None = None,
) -> tuple[list[Booking], dict]:
    """The visits of a draft week from the confirmed client schedules, as Booking objects (not
    cancelled, no carers, `generated` True, a synthetic booking id). Info: unconfirmed (clients
    whose schedule is not confirmed), suspended (clients with a schedule left out), the ids of
    clients with any schedule entry."""
    suspended_refs = suspended_refs or set()
    names = names or {}
    refs_by_id = {c.id: c.ref for c in settings.clients}
    out: list[Booking] = []
    unconfirmed = suspended = 0
    suspended_ids: set[str] = set()
    for cid, sc in sorted(settings.client_schedules.items()):
        ref = sc.client_ref or refs_by_id.get(cid, "")
        if ref and ref in suspended_refs:
            suspended += 1
            suspended_ids.add(cid)
            continue
        if not sc.confirmed:
            unconfirmed += 1
            continue
        team = (settings.client(cid).team if settings.client(cid) else "") or ""
        seen: set[str] = set()
        for i, v in enumerate(sc.visits, 1):
            if not v.happens_in(week_start):
                continue
            h, m = v.start.split(":")
            start = int(h) * 60 + int(m)
            for d in v.days:
                day = week_start + timedelta(days=DAYS.index(d))
                bid = f"DRAFT-{cid}-{v.id}-{d}"
                if bid in seen:
                    bid = f"DRAFT-{cid}-{v.id}{i}-{d}"
                seen.add(bid)
                out.append(Booking(
                    row=0, booking_id=bid, client_id=cid, client_ref=ref, client_name=names.get(ref, ""),
                    day=day, start=start, duration=v.duration_min, booking_type=v.booking_type,
                    expected=v.carers_needed, carer_names=[], teams=[team] if team else [], cancelled=False,
                    generated=True))
    info = {
        "unconfirmed": unconfirmed, "suspended": suspended, "suspended_ids": suspended_ids,
        "clients_with_schedule": set(settings.client_schedules),
    }
    return out, info
