"""Loaders for every input file. Problems become review items; nothing is silently fixed."""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .mileage_report import read_mileage_report
from .model import (Adjustment, Booking, ExtraRow, Inputs, Issues, LeaveRow, MileageRow,
                    Resolver, RotaRow, Settings)
from .tables import read_table
from .util import (standard_bounds, InputError, clean, norm, parse_clock, parse_date, parse_decimal, parse_hours,
                   parse_minutes_hhmm)

CANCELLED_WORDS = {"yes", "true", "1", "y", "cancelled", "canceled"}
KINDS = {"passenger", "cancelled", "other"}


def _split_names(cell: str) -> List[str]:
    import re
    return [clean(x) for x in re.split(r"[;,]", cell or "") if clean(x)]


def load_settings(path: Optional[Path]) -> Settings:
    s = Settings()
    if path is None:
        return s
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"), parse_float=Decimal)
    except (OSError, ValueError):
        raise InputError("Cannot read %s as JSON." % Path(path).name)
    if not isinstance(raw, dict):
        raise InputError("%s must hold a JSON object." % Path(path).name)
    mapping = raw.get("booking_type_buckets")
    if isinstance(mapping, dict):
        s.buckets = {norm(k): str(v) for k, v in mapping.items()}
    if isinstance(raw.get("include_cancelled"), bool):
        s.include_cancelled = raw["include_cancelled"]
    for name in ("hours_per_leave_day", "sleep_in_flat", "waking_night_rate", "on_call_per_day",
                 "mileage_rate", "extra_mileage_rate"):
        if name in raw:
            v = raw[name]
            try:
                setattr(s, name, Decimal(str(v)))
            except Exception:
                raise InputError("%s: %s must be a number." % (Path(path).name, name))
    if "pay_home_legs" in raw:
        if not isinstance(raw["pay_home_legs"], bool):
            raise InputError("%s: pay_home_legs must be true or false." % Path(path).name)
        s.pay_home_legs = raw["pay_home_legs"]
    if raw.get("minimum_wage_rate") is not None:
        try:
            s.minimum_wage_rate = Decimal(str(raw["minimum_wage_rate"]))
        except Exception:
            raise InputError("%s: minimum_wage_rate must be a number." % Path(path).name)
    if isinstance(raw.get("osrm_urls"), dict):
        from .routing import check_loopback_url
        s.osrm_urls = {}
        for region, url in raw["osrm_urls"].items():
            s.osrm_urls[norm(region)] = check_loopback_url(str(url))
    if isinstance(raw.get("team_regions"), dict):
        s.team_regions = {norm(k): norm(v) for k, v in raw["team_regions"].items()}
    if isinstance(raw.get("no_location_types"), list):
        s.no_location_types = [norm(x) for x in raw["no_location_types"]]
    for name in ("pair_day_min_visits", "journal_window_before", "journal_window_after"):
        if name in raw:
            v = raw[name]
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise InputError("%s: %s must be a whole number." % (Path(path).name, name))
            setattr(s, name, v)
    for name in ("pair_day_min_share", "note_writer_min_share"):
        if name in raw:
            try:
                v = Decimal(str(raw[name]))
            except Exception:
                raise InputError("%s: %s must be a number." % (Path(path).name, name))
            if not Decimal(0) < v <= Decimal(1):
                raise InputError("%s: %s must be above 0 and at most 1." % (Path(path).name, name))
            setattr(s, name, v)
    for v in s.buckets.values():
        if v not in ("base", "waking_night", "sleep_in"):
            raise InputError("%s: bucket must be base, waking_night or sleep_in." % Path(path).name)
    return s


def load_aliases(path: Path, res: Resolver, issues: Issues) -> None:
    for n, r in read_table(path, ["alias", "carer"]):
        a, c = norm(r["alias"]), norm(r["carer"])
        if not a or not c:
            issues.add("alias row", "aliases row %d is missing the alias or the carer." % n)
            continue
        if a in res.alias and res.alias[a] != c:
            issues.add("alias conflict", "aliases row %d maps a spelling already mapped to a different carer; the later row is used." % n)
        res.alias[a] = c
        res.display.setdefault(c, clean(r["carer"]))


def load_rates(path: Path, inp: Inputs) -> None:
    for n, r in read_table(path, ["carer", "effective_from", "hourly_rate"]):
        d, rate = parse_date(r["effectivefrom"]), parse_decimal(r["hourlyrate"])
        if not clean(r["carer"]) or d is None or rate is None:
            inp.issues.add("rates row", "rates row %d has a missing carer, a bad date or a bad rate; skipped." % n)
            continue
        if rate < 0:
            inp.issues.add("negative quantity", "rates row %d has a negative rate." % n, r["carer"])
        k = inp.resolver.note(r["carer"])
        lst = inp.rates.setdefault(k, [])
        old = [x for x in lst if x[0] == d]
        if old and old[0][1] != rate:
            inp.issues.add("rates conflict", "rates row %d repeats an effective date with a different rate; the later row is used." % n, r["carer"])
        lst[:] = [x for x in lst if x[0] != d] + [(d, rate)]
    for lst in inp.rates.values():
        lst.sort()


def load_bookings(paths: Sequence[Path], inp: Inputs) -> None:
    """De-duplicate on BookingId only; a later file replaces an earlier one."""
    by_id: Dict[str, Booking] = {}
    conflicting: List[str] = []
    bad = {"date": 0, "duration": 0, "id": 0}
    for fi, path in enumerate(paths, start=1):
        rows = read_table(path, ["BookingId", "Date", "Duration", "BookingType", "Carers", "IsCancelled"],
                          ["Start", "Finish", "Team", "ClientId", "ClientName"])
        inp.booking_files += 1
        for n, r in rows:
            inp.booking_rows_read += 1
            bid = r["bookingid"]
            day = parse_date(r["date"])
            mins = parse_minutes_hhmm(r["duration"])
            if mins is None:
                s, f = parse_clock(r.get("start", "")), parse_clock(r.get("finish", ""))
                if s is not None and f is not None:
                    mins = (f - s) % 1440 or None
            if not bid:
                bad["id"] += 1
                continue
            if day is None:
                bad["date"] += 1
                continue
            if mins is None:
                bad["duration"] += 1
                continue
            carers: List[str] = []
            for nm in _split_names(r["carers"]):
                if norm(nm) not in {norm(c) for c in carers}:
                    carers.append(nm)
            b = Booking(bid, day, mins, r["bookingtype"], carers,
                        r["iscancelled"].lower() in CANCELLED_WORDS,
                        [norm(t) for t in _split_names(r.get("team", ""))],
                        r.get("start", ""), "%s#%d" % (path.name if hasattr(path, "name") else Path(path).name, n), r.get("clientid", ""),
                        clean(r.get("clientname", "")))
            old = by_id.get(bid)
            if old is not None and old.content() != b.content() and bid not in conflicting:
                conflicting.append(bid)
            by_id[bid] = b
    for key, label in (("id", "no BookingId"), ("date", "an unreadable Date"),
                       ("duration", "an unreadable Duration")):
        if bad[key]:
            inp.issues.add("bookings rows skipped", "%d booking row(s) with %s were skipped." % (bad[key], label))
    inp.conflicts = len(conflicting)
    if conflicting:
        shown = ", ".join(sorted(conflicting)[:20])
        more = "" if len(conflicting) <= 20 else " (first 20 shown)"
        inp.issues.add("conflicting duplicate BookingIds",
                       "%d BookingId(s) appear more than once with different content; the last file listed wins. IDs: %s%s"
                       % (len(conflicting), shown, more))
    inp.bookings = list(by_id.values())
    for b in inp.bookings:
        for c in b.carers:
            inp.resolver.note(c)


def load_baseline(path: Path, inp: Inputs) -> None:
    inp.has_baseline = True
    for n, r in read_table(path, ["carer", "booked_hours"]):
        h = parse_hours(r["bookedhours"])
        if not clean(r["carer"]) or h is None:
            inp.issues.add("baseline row", "baseline row %d has a missing carer or unreadable hours; skipped." % n)
            continue
        k = inp.resolver.key(r["carer"])
        if k in inp.baseline:
            inp.issues.add("baseline duplicate", "baseline row %d repeats a carer; the later row is used." % n, r["carer"])
        inp.baseline[k] = h * 60
        inp.baseline_rows[k] = (n, r["carer"])


def load_hours_adjustments(path: Path, inp: Inputs) -> None:
    for n, r in read_table(path, ["carer", "minutes"], ["date", "reason", "approved_by"]):
        v = parse_decimal(r["minutes"])
        d = parse_date(r.get("date", "")) if r.get("date") else None
        if v is None or v != v.to_integral_value() or not clean(r["carer"]):
            inp.issues.add("hours adjustment row", "hours adjustment entry %d: missing carer or minutes is not a whole number; skipped." % n)
            continue
        if r.get("date") and d is None:
            inp.issues.add("hours adjustment row", "hours adjustment entry %d: unreadable date; skipped." % n, r["carer"])
            continue
        if not r.get("reason") or not r.get("approvedby"):
            inp.issues.add("adjustment without reason or approver", "hours adjustment entry %d has no reason or no approver." % n, r["carer"])
        inp.hours_adj.append(Adjustment(n, r["carer"], d, v))


def load_leave(path: Path, inp: Inputs) -> None:
    for n, r in read_table(path, ["carer"], ["days", "hours", "reason"]):
        days, hours = parse_decimal(r.get("days", "")), parse_hours(r.get("hours", ""))
        if days is None and hours is None:
            inp.issues.add("leave row", "leave row %d has neither days nor hours; skipped." % n, r["carer"])
            continue
        if days is not None and hours is not None:
            inp.issues.add("leave row", "leave row %d has both days and hours; hours used." % n, r["carer"])
        h = hours if hours is not None else days * inp.settings.hours_per_leave_day
        inp.leave.append(LeaveRow(n, r["carer"], h))


def load_rota(path: Path, inp: Inputs) -> None:
    for n, r in read_table(path, ["carer", "shifts", "hours_per_shift", "hourly_rate"], ["on_call_days"]):
        sh, hps = parse_decimal(r["shifts"]), parse_hours(r["hourspershift"])
        rate = parse_decimal(r["hourlyrate"])
        oc = parse_decimal(r.get("oncalldays", "")) or Decimal(0)
        if None in (sh, hps, rate) or not clean(r["carer"]):
            inp.issues.add("rota row", "rota-paid entry %d has a missing carer or an unreadable number; skipped." % n)
            continue
        inp.resolver.note(r["carer"])
        inp.rota.append(RotaRow(n, r["carer"], sh, hps, rate, oc))


def load_mileage_adjustments(path: Path, inp: Inputs) -> None:
    for n, r in read_table(path, ["carer", "date", "miles"], ["kind", "reason", "approved_by"]):
        v, d = parse_decimal(r["miles"]), parse_date(r["date"])
        if v is None or d is None or not clean(r["carer"]):
            inp.issues.add("mileage adjustment row", "mileage adjustment entry %d: missing carer, bad date or bad miles; skipped." % n)
            continue
        kind = r.get("kind", "").lower()
        if kind not in KINDS:
            inp.issues.add("mileage adjustment kind", "mileage adjustment entry %d: kind must be passenger, cancelled or other." % n, r["carer"])
        if not r.get("reason") or not r.get("approvedby"):
            inp.issues.add("adjustment without reason or approver", "mileage adjustment entry %d has no reason or no approver." % n, r["carer"])
        inp.mileage_adj.append(Adjustment(n, r["carer"], d, v, kind))


def load_extra_mileage(path: Path, inp: Inputs) -> None:
    for n, r in read_table(path, ["carer", "date", "miles"], ["reason", "approved_by"]):
        v, d = parse_decimal(r["miles"]), parse_date(r["date"])
        if v is None or d is None or not clean(r["carer"]):
            inp.issues.add("extra mileage row", "extra mileage entry %d: missing carer, bad date or bad miles; skipped." % n)
            continue
        if not r.get("reason") or not r.get("approvedby"):
            inp.issues.add("adjustment without reason or approver", "extra mileage entry %d has no reason or no approver." % n, r["carer"])
        inp.extra.append(ExtraRow(n, r["carer"], d, v))


def load_mileage_report(path: Path, inp: Inputs) -> None:
    inp.has_mileage_report = True
    inp.mileage = read_mileage_report(path, inp.issues)
    check_report_period(inp)


_LABEL_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})|(\d{1,2}/\d{1,2}/\d{4})")


def check_report_period(inp: Inputs) -> None:
    """If the Mileage report's period label names dates (or a closing month) that differ from the chosen pay period,
    add one review item: its CareLineLive totals may not match. A label that cannot be read is not judged."""
    seen = set()
    for r in inp.mileage:
        lab = r.label.strip()
        if not lab or lab in seen:
            continue
        seen.add(lab)
        dates = []
        for m in _LABEL_DATE.finditer(lab):
            d = parse_date(m[0])
            if d:
                dates.append(d)
        if len(dates) >= 2:
            same = (min(dates), max(dates)) == (inp.period_start, inp.period_end)
        elif re.fullmatch(r"\d{4}-\d{2}", lab) and 1 <= int(lab[5:]) <= 12:
            same = standard_bounds(int(lab[:4]), int(lab[5:])) == (inp.period_start, inp.period_end)
        else:
            continue
        if not same:
            inp.issues.add("mileage report period",
                           "The Mileage report is labelled for a different period from the pay period chosen (%s to %s), so its "
                           "CareLineLive miles may not match this pay period. Check you exported the right dates." % (
                               inp.period_start.isoformat(), inp.period_end.isoformat()))
            return
