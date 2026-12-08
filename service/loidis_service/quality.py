"""Weekly plan-against-actual check from CareLineLive visit times reports (xlsx).

Reads sheet "Visit Times" (header row detected; one row per carer, no booking id) and
summarises, for visits that are already past: punctuality (Arrived - Start, minutes), the
length actually spent against the booked length, missed visits, visits with no check-in
(a second carer on a double-up is separated from a single carer), and lateness on visits
booked straight after a different client. Breakdowns by branch (Team), weekday, time
window and booking type.

The result carries counts, percentages, minutes and row positions only. NO client or carer
names (the web app already holds the file when it wants names). Names are read here only to
group rows (double-ups, back-to-back) and to compare with a bookings CSV, and are never
returned or put in an error message.

Nothing here changes a plan or a care record; shortened and missed visits are for a manager
to review.

Parsing is shared with the learning module (`visit_times.parse_report`).
"""

from __future__ import annotations

import math
from datetime import datetime

from .errors import ServiceError
from .visit_times import name_key, parse_report

PUNCTUALITY_BUCKETS = [  # (key, label, test on whole minutes)
    ("early_15", "15 or more minutes early", lambda m: m <= -15),
    ("early_6_14", "6 to 14 minutes early", lambda m: -14 <= m <= -6),
    ("on_time", "within 5 minutes", lambda m: -5 <= m <= 5),
    ("late_6_10", "6 to 10 minutes late", lambda m: 6 <= m <= 10),
    ("late_11_15", "11 to 15 minutes late", lambda m: 11 <= m <= 15),
    ("late_16_30", "16 to 30 minutes late", lambda m: 16 <= m <= 30),
    ("late_over_30", "more than 30 minutes late", lambda m: m > 30),
]
DURATION_BUCKETS = [
    ("shorter_over_10", "more than 10 minutes shorter", lambda d: d < -10),
    ("shorter_6_10", "6 to 10 minutes shorter", lambda d: -10 <= d <= -6),
    ("as_booked", "within 5 minutes of booked", lambda d: -5 <= d <= 5),
    ("longer_6_10", "6 to 10 minutes longer", lambda d: 6 <= d <= 10),
    ("longer_over_10", "more than 10 minutes longer", lambda d: d > 10),
]
FORGOTTEN_CHECKOUT_MIN = 90  # |actual - booked| above this is treated as a forgotten check-out
BACK_TO_BACK_GAP_MIN = 15  # booked to start within this many minutes of the same carer's previous visit end
WINDOWS = [("07-10", 7, 10), ("10-14", 10, 14), ("14-18", 14, 18), ("18-23", 18, 23)]
OTHER_WINDOW = "other hours"
DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def read_reports(files: list[bytes]) -> list[dict]:
    """One dict per report row, in file order (row positions continue across files).

    Parsing is `visit_times.parse_report` (one parser for learning and for this check);
    cancelled rows and rows with no client are dropped here.

    Keys: i (position, 0-based among kept data rows), file, client, carer (name keys: sets of
    lower-case words without titles, internal only), team, type, start, finish, arrived,
    departed (datetimes or None), status, punct (minutes or None), booked (minutes or None)."""
    rows: list[dict] = []
    for fi, data in enumerate(files):
        for v in parse_report(data):
            if v.cancelled or not v.client_key:
                continue
            punct = v.punct
            if punct is None and v.arrived:
                punct = (v.arrived - v.start).total_seconds() / 60
            rows.append({
                "i": len(rows), "file": fi, "client": v.client_key, "carer": v.carer_key,
                "team": v.team, "type": v.booking_type, "start": v.start, "finish": v.finish,
                "arrived": v.arrived, "departed": v.departed, "status": v.status_text, "punct": punct,
                "booked": v.booked_min or None,
            })
    return rows


def _dedupe(rows: list[dict]) -> list[dict]:
    """The same visit in two overlapping reports is counted once (the later report wins)."""
    seen: dict[tuple, int] = {}
    for k, r in enumerate(rows):
        seen[(r["client"], r["carer"], r["start"])] = k
    keep = set(seen.values())
    return [r for k, r in enumerate(rows) if k in keep]


# ---- statistics -----------------------------------------------------------------------------
def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    pos = (len(s) - 1) * p
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def _r1(x: float | None) -> float | None:
    return None if x is None else round(x, 1)


def _pct(n: int, d: int) -> float | None:
    return round(100 * n / d, 1) if d else None


def _whole(m: float) -> int:
    return math.floor(m + 0.5)


def _window(start: datetime) -> str:
    h = start.hour
    for name, a, b in WINDOWS:
        if a <= h < b:
            return name
    return OTHER_WINDOW


def _punctuality(vals: list[float]) -> dict:
    n = len(vals)
    whole = [_whole(v) for v in vals]
    return {
        "n": n,
        "median": _r1(_percentile(vals, 0.5)),
        "p90": _r1(_percentile(vals, 0.9)),
        "buckets": [{"key": k, "label": lab, "n": sum(1 for m in whole if t(m)), "pct": _pct(sum(1 for m in whole if t(m)), n)}
                    for k, lab, t in PUNCTUALITY_BUCKETS],
        # "no more than N minutes late" (early arrivals count): the usual on-time measure
        "up_to_5": sum(1 for v in vals if v <= 5),
        "up_to_10": sum(1 for v in vals if v <= 10),
        "up_to_15": sum(1 for v in vals if v <= 15),
        "late_over_15": sum(1 for v in vals if v > 15),
        "early_over_5": sum(1 for v in vals if v < -5),
    }


def _group(rows: list[dict], keyfn, order: list[str] | None = None) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(keyfn(r), []).append(r)
    keys = [k for k in (order or []) if k in groups] + sorted(k for k in groups if k not in (order or []))
    out = []
    for k in keys:
        g = groups[k]
        p = [r["punct"] for r in g if r["punct"] is not None and r["arrived"]]
        out.append({
            "key": k, "visits": len(g), "with_arrival": len(p),
            "median": _r1(_percentile(p, 0.5)), "p90": _r1(_percentile(p, 0.9)),
            "up_to_15_pct": _pct(sum(1 for v in p if v <= 15), len(p)),
            "late_over_15": sum(1 for v in p if v > 15),
            "missed": sum(1 for r in g if r["status"].lower() == "missed"),
            "shortened": sum(1 for r in g if r.get("dur_diff") is not None and r["dur_diff"] < -10),
        })
    return out


def _compare_plan(rows: list[dict], bookings: bytes) -> dict:
    """Counts only: of the past visits that had a carer check in, how many were by the planned carer."""
    from .bookings import parse_bookings

    plan, info = parse_bookings(bookings)

    planned: dict[tuple, set[frozenset[str]]] = {}
    for b in plan:
        if b.cancelled:
            continue
        planned.setdefault((name_key(b.client_name), b.day, b.start), set()).update(name_key(n) for n in b.carer_names)
    out = {"visits_with_arrival": 0, "no_plan_found": 0, "same_carer": 0, "different_carer": 0, "plan_visits": sum(1 for b in plan if not b.cancelled)}
    for r in rows:
        if not r["arrived"]:
            continue
        out["visits_with_arrival"] += 1
        key = (r["client"], r["start"].date(), r["start"].hour * 60 + r["start"].minute)
        names = planned.get(key)
        if not names:
            out["no_plan_found"] += 1
        elif r["carer"] in names:
            out["same_carer"] += 1
        else:
            out["different_carer"] += 1
    return out


def check_visit_times(files: list[bytes], bookings: bytes | None = None, cutoff: datetime | None = None) -> dict:
    """The plan-against-actual summary. `cutoff`: visits starting after it are not yet past
    (default: the latest check-in or check-out in the reports)."""
    rows = _dedupe(read_reports(files))
    if not rows:
        raise ServiceError("The visit times report has no visit rows.", 422)
    if cutoff is None:
        stamps = [t for r in rows for t in (r["arrived"], r["departed"]) if t]
        cutoff = max(stamps) if stamps else max(r["start"] for r in rows)
    past = [r for r in rows if r["start"] <= cutoff]

    # who went with whom (double-ups) and who went straight from whom (back-to-back); names stay inside
    by_visit: dict[tuple, list[dict]] = {}
    by_carer_day: dict[tuple, list[dict]] = {}
    for r in rows:
        by_visit.setdefault((r["client"], r["start"]), []).append(r)
        by_carer_day.setdefault((r["carer"], r["start"].date()), []).append(r)
    for g in by_carer_day.values():
        g.sort(key=lambda r: r["start"])
        for prev, cur in zip(g, g[1:]):
            gap = (cur["start"] - (prev["finish"] or prev["start"])).total_seconds() / 60
            cur["b2b"] = gap <= BACK_TO_BACK_GAP_MIN and prev["client"] != cur["client"]
    forgotten = 0
    for r in past:
        r.setdefault("b2b", False)
        r["dur_diff"] = None
        if r["arrived"] and r["departed"] and r["booked"] is not None and r["departed"] > r["arrived"]:
            d = (r["departed"] - r["arrived"]).total_seconds() / 60 - r["booked"]
            if abs(d) > FORGOTTEN_CHECKOUT_MIN:
                forgotten += 1
            else:
                r["dur_diff"] = d
        elif r["arrived"] and not r["departed"]:
            forgotten += 1

    arrived = [r for r in past if r["arrived"] and r["punct"] is not None]
    missed = [r for r in past if r["status"].lower() == "missed"]
    no_checkin = [r for r in past if not r["arrived"] and r["status"].lower() != "missed"]
    second = single = 0
    for r in no_checkin:
        mates = by_visit[(r["client"], r["start"])]
        r["no_checkin"] = "second_carer" if any(m is not r and m["arrived"] for m in mates) else "single"
        if r["no_checkin"] == "second_carer":
            second += 1
        else:
            single += 1

    punct = [r["punct"] for r in arrived]
    b2b = [r["punct"] for r in arrived if r["b2b"]]
    other = [r["punct"] for r in arrived if not r["b2b"]]
    durs = [r["dur_diff"] for r in past if r["dur_diff"] is not None]
    dur_whole = [_whole(d) for d in durs]

    def day_of(r): return DAY_KEYS[r["start"].weekday()]

    result = {
        "files": len(files),
        "period": {"from": min(r["start"] for r in rows).date().isoformat(), "to": max(r["start"] for r in rows).date().isoformat()},
        "counts": {
            "rows": len(rows), "past": len(past), "future": len(rows) - len(past), "with_arrival": len(arrived),
            "missed": len(missed), "no_checkin": len(no_checkin),
            "no_checkin_second_carer": second, "no_checkin_single": single,
        },
        "punctuality": _punctuality(punct),
        "back_to_back": {
            "back_to_back": {**_punctuality(b2b), "late_over_15_pct": _pct(sum(1 for v in b2b if v > 15), len(b2b))},
            "other": {**_punctuality(other), "late_over_15_pct": _pct(sum(1 for v in other if v > 15), len(other))},
            "gap_minutes": BACK_TO_BACK_GAP_MIN,
        },
        "duration": {
            "n": len(durs), "forgotten_checkouts": forgotten, "median_diff": _r1(_percentile(durs, 0.5)),
            "buckets": [{"key": k, "label": lab, "n": sum(1 for d in dur_whole if t(d)), "pct": _pct(sum(1 for d in dur_whole if t(d)), len(durs))}
                        for k, lab, t in DURATION_BUCKETS],
            "excluded_over_minutes": FORGOTTEN_CHECKOUT_MIN,
        },
        "by_team": _group(past, lambda r: r["team"] or "Branch not set"),
        "by_day": _group(past, day_of, DAY_KEYS),
        "by_window": _group(past, lambda r: _window(r["start"]), [w[0] for w in WINDOWS] + [OTHER_WINDOW]),
        "by_type": _group(past, lambda r: r["type"] or "Not set"),
        "visits": [
            {
                "i": r["i"], "date": r["start"].date().isoformat(), "start": r["start"].strftime("%H:%M"),
                "team": r["team"], "type": r["type"],
                "punctuality": _r1(r["punct"]) if r["arrived"] else None,
                "duration_diff": _r1(r["dur_diff"]),
                "status": r["status"] or None,
                "back_to_back": bool(r["b2b"]),
                "no_checkin": r.get("no_checkin"),
            }
            for r in past
        ],
    }
    if bookings:
        result["plan"] = _compare_plan(past, bookings)
    return result
