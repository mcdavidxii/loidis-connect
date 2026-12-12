"""The replay calculation. Minutes are integers; money and miles are Decimal.

Everything here is a suggestion for a person to review. Nothing is paid."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional, Set

from .model import Inputs, Issue, PayLine
from .util import hours_from_minutes, money, norm

ZERO = Decimal(0)


@dataclass
class Result:
    lines: List[PayLine] = field(default_factory=list)
    issues: List[Issue] = field(default_factory=list)
    codes: Dict[str, str] = field(default_factory=dict)  # carer key -> C01 / U01
    names: Dict[str, str] = field(default_factory=dict)  # carer key -> display name (files only)
    carers: Set[str] = field(default_factory=set)
    bookings_in_period: int = 0
    cancelled_included: int = 0
    cancelled_excluded: int = 0
    baseline_rows: List[dict] = field(default_factory=list)
    issue_keys: List[Optional[str]] = field(default_factory=list)
    # Mileage as the office works today, whatever the mode: carer key -> miles paid (CLL Booked + adjustments)
    office_miles: Dict[str, Decimal] = field(default_factory=dict)
    cll: Dict[str, tuple] = field(default_factory=dict)  # carer key -> (booked, payable or None, paid or None)


def _rate_idx(periods: List[tuple], day: date) -> int:
    idx = 0
    for i, (eff, _r) in enumerate(periods):
        if eff <= day:
            idx = i
    return idx


def _hours_line(key: str, bucket: str, minutes: int, rate: Optional[Decimal], notes: str) -> PayLine:
    amount = money(Decimal(minutes) / 60 * rate) if rate is not None else None
    return PayLine(key, bucket, hours_from_minutes(minutes), "hour", rate, amount, notes)


def run(inp: Inputs) -> Result:
    res = Result()
    st, rs = inp.settings, inp.resolver
    start, end = inp.period_start, inp.period_end
    issues: List[tuple] = [(None, i) for i in inp.issues.items]  # (key|None, Issue) after resolution

    def add(item: str, detail: str, key: Optional[str] = None) -> None:
        issues.append((key, Issue(item, detail)))

    # Resolve names on loader-level issues.
    issues = [((rs.key(i.name) if i.name else None), i) for _k, i in issues]

    # Known carers: bookings, rates, rota and alias targets.
    known: Set[str] = set(inp.rates) | set(rs.alias.values())
    rota_keys = {rs.key(r.name) for r in inp.rota}
    known |= rota_keys

    unallocated = 0
    # Bookings in period.
    mins: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    nights: Dict[str, int] = defaultdict(int)
    base_by_day: Dict[str, List[tuple]] = defaultdict(list)
    booked_keys: Set[str] = set()
    for b in inp.bookings:
        if not (start <= b.day <= end):
            continue
        if inp.teams and not (set(b.teams) & set(inp.teams)):
            continue
        if b.cancelled and not st.include_cancelled:
            res.cancelled_excluded += 1
            continue
        res.bookings_in_period += 1
        if not b.carers:
            unallocated += 1
        if b.cancelled:
            res.cancelled_included += 1
        bucket = st.bucket_for(b.btype)
        for c in b.carers:
            k = rs.key(c)
            booked_keys.add(k)
            known.add(k)
            mins[k][bucket] += b.minutes
            if bucket == "base":
                base_by_day[k].append((b.day, b.minutes))
            elif bucket == "sleep_in":
                nights[k] += 1
    if unallocated:
        add("bookings with no carer", "%d booking(s) in the period list no carer; no hours counted." % unallocated)

    def resolve(name: str, source: str, row: int) -> Optional[str]:
        k = rs.key(name)
        if k in known:
            return k
        add("unresolved carer name", "%s row %d: name does not match any carer (add an alias)." % (source, row), k)
        res.names.setdefault(k, name)
        return None

    # Adjustments, leave, mileage inputs resolved to keys (unresolved ones are reported, not used).
    adj_by: Dict[str, List[tuple]] = defaultdict(list)
    for a in inp.hours_adj:
        k = resolve(a.name, "hours_adjustments", a.row)
        if k is None:
            continue
        if a.day is not None and not (start <= a.day <= end):
            add("adjustment outside period", "hours adjustment entry %d is dated outside the period; not applied." % a.row, k)
            continue
        adj_by[k].append((a.day, int(a.value)))
    leave_by: Dict[str, Decimal] = defaultdict(lambda: ZERO)
    for lv in inp.leave:
        k = resolve(lv.name, "leave", lv.row)
        if k is not None:
            leave_by[k] += lv.hours
    base_in: Dict[str, Decimal] = {}
    for k0, (row, nm) in inp.baseline_rows.items():
        k = resolve(nm, "booked_baseline", row)
        if k is not None:
            base_in[k] = inp.baseline[k0]
    mil: Dict[str, List] = defaultdict(list)
    for m in inp.mileage:
        k = resolve(m.name, "mileage report", m.row)
        if k is not None:
            mil[k].append(m)
    madj: Dict[str, List] = defaultdict(list)
    for a in inp.mileage_adj:
        k = resolve(a.name, "mileage_adjustments", a.row)
        if k is None:
            continue
        if not (start <= a.day <= end):
            add("adjustment outside period", "mileage adjustment entry %d is dated outside the period; not applied." % a.row, k)
            continue
        madj[k].append(a)
    extra: Dict[str, List] = defaultdict(list)
    for e in inp.extra:
        k = resolve(e.name, "extra_mileage", e.row)
        if k is None:
            continue
        if not (start <= e.day <= end):
            add("adjustment outside period", "extra_mileage row %d is dated outside the period; not applied." % e.row, k)
            continue
        extra[k].append(e)

    lines: List[PayLine] = []

    # --- Rota-paid carers: paid from rota_paid.csv, never from bookings.
    for r in inp.rota:
        k = rs.key(r.name)
        h = r.shifts * r.hours_per_shift
        lines.append(PayLine(k, "rota_hours", h.quantize(Decimal("0.01")), "hour", r.rate,
                             money(h * r.rate), "from the rota-paid entry (%s shifts)" % r.shifts))
        if r.on_call_days:
            if st.on_call_per_day is None:
                add("rate not set", "The on-call day rate is not set; the on-call amount is left blank.", k)
            lines.append(PayLine(k, "on_call", r.on_call_days, "day", st.on_call_per_day,
                                 None if st.on_call_per_day is None else money(r.on_call_days * st.on_call_per_day),
                                 "from the rota-paid entry"))
        if k in booked_keys:
            add("rota-paid carer has bookings", "Bookings hours (%s h) are ignored; paid from the rota-paid entry." %
                hours_from_minutes(sum(mins[k].values())), k)

    # --- Hours-based pay for everyone else.
    hours_carers = (booked_keys | set(base_in) | set(adj_by)) - rota_keys
    rate_end: Dict[str, Optional[Decimal]] = {}
    for k in sorted(hours_carers):
        rates = inp.rates.get(k, [])
        i0 = max([i for i, (d, _r) in enumerate(rates) if d <= start], default=0)
        periods = [(d, r) for d, r in rates[i0:] if d <= end]
        m = mins[k]
        book_total = m["base"] + m["waking_night"] + m["sleep_in"]
        if inp.has_baseline and k in base_in:
            start_m = base_in[k]
            diff = start_m - book_total
        else:
            if inp.has_baseline and k in booked_keys:
                add("not in baseline", "Carer has bookings but no baseline row; the bookings total was used.", k)
            start_m, diff = Decimal(book_total), ZERO
        if inp.has_baseline and k in base_in and k not in booked_keys:
            add("baseline carer without bookings", "Baseline row but no bookings in the period.", k)
        diff_m = int(diff.quantize(Decimal(1)))
        adj_total = sum(v for _d, v in adj_by[k])
        base_total = int(start_m.quantize(Decimal(1))) + adj_total - m["waking_night"] - m["sleep_in"]
        if base_total < 0:
            add("negative quantity", "Base hours come to %s h (below zero)." % hours_from_minutes(base_total), k)

        if k not in rates and not periods:
            add("no rate", "Carer has hours but no hourly rate in the office rates file; amounts left blank.", k)
        elif rates and not periods:
            add("no rate", "No rate is effective by the end of the period; amounts left blank.", k)
        pl = periods or [(start, None)]
        split = [0] * len(pl)
        early = 0
        for d, mm in base_by_day[k]:
            if periods and d < periods[0][0]:
                early += mm
            split[_rate_idx(pl, d) if periods else 0] += mm
        if early:
            add("booking before first rate", "%s h of bookings are dated before the first effective rate; paid at the first rate." %
                hours_from_minutes(early), k)
        undated = 0
        for d, v in adj_by[k]:
            if d is None:
                undated += v
                split[-1] += v
            else:
                split[_rate_idx(pl, d) if periods else 0] += v
        split[-1] += diff_m
        for i, ((eff, rate), q) in enumerate(zip(pl, split)):
            if q == 0:
                continue
            note = ["base hours by booking date", "rate effective %s" % eff.isoformat() if rate is not None else "no rate"]
            if i == len(pl) - 1:
                if diff_m:
                    note.append("includes baseline difference of %s h (baseline minus bookings), apportioned to the last rate period" %
                                hours_from_minutes(diff_m))
                if undated:
                    note.append("includes %d undated adjustment minutes" % undated)
            if q < 0:
                add("negative quantity", "A base-hours line comes to %s h (below zero)." % hours_from_minutes(q), k)
            lines.append(_hours_line(k, "base", q, rate, "; ".join(note)))
        if m["waking_night"]:
            if st.waking_night_rate is None:
                add("rate not set", "The waking-night hourly rate is not set; the waking-night amount is left blank.", k)
            lines.append(_hours_line(k, "waking_night", m["waking_night"], st.waking_night_rate, "booking type mapped to waking_night"))
        if nights[k]:
            if st.sleep_in_flat is None:
                add("rate not set", "The sleep-in rate per night is not set; the sleep-in amount is left blank.", k)
            lines.append(PayLine(k, "sleep_in", Decimal(nights[k]), "night", st.sleep_in_flat,
                                 None if st.sleep_in_flat is None else money(nights[k] * st.sleep_in_flat), "flat per night; %s h of bookings removed from base" %
                                 hours_from_minutes(m["sleep_in"])))
        if inp.has_baseline:
            res.baseline_rows.append({
                "key": k,
                "baseline_h": hours_from_minutes(int(base_in[k])) if k in base_in else None,
                "bookings_total_h": hours_from_minutes(book_total),
                "diff_h": hours_from_minutes(diff_m) if k in base_in else None,
                "base_h": hours_from_minutes(m["base"]),
                "waking_h": hours_from_minutes(m["waking_night"]),
                "sleep_h": hours_from_minutes(m["sleep_in"]),
                "adj_h": hours_from_minutes(adj_total),
                "final_base_h": hours_from_minutes(base_total),
            })

    # --- Leave at the carer's rate on the period end.
    for k in sorted(leave_by):
        rates = inp.rates.get(k, [])
        rate = None
        for d, r in rates:
            if d <= end:
                rate = r
        if rate is None and k in rota_keys:
            rate = [r.rate for r in inp.rota if rs.key(r.name) == k][0]
        h = leave_by[k]
        if h < 0:
            add("negative quantity", "Leave hours are negative.", k)
        if rate is None:
            add("no rate", "Leave recorded but no rate for the carer; amount left blank.", k)
        lines.append(PayLine(k, "leave", h.quantize(Decimal("0.01")), "hour", rate,
                             money(h * rate) if rate is not None else None,
                             "leave at the rate effective on the period end (%s h per day setting)" % st.hours_per_leave_day))
        hours_carers.add(k)

    # --- Mileage. Office mode: CLL Booked + office adjustments. Rules mode: engine paid-leg miles
    # (plus approved actions), computed by plan.build_plan; a carer without a known figure keeps the office one.
    rules_mode = inp.mileage_mode == "rules"
    mileage_keys = set(mil) | set(madj) | set(extra)
    rule_keys = {k for k in inp.rules_miles if k in known} if rules_mode else set()
    # Rules mode never falls back to the office figure: unknown stays unknown and blocks sign-off.
    unknown_rules = ({k for k in mil if k not in inp.rules_miles} | set(inp.rules_unknown)) if rules_mode else set()
    for k in sorted(mileage_keys | rule_keys | unknown_rules):
        if k not in booked_keys and k in mil:
            add("mileage report carer without bookings", "Carer is in the Mileage report but has no bookings in the period.", k)
        office_net: Optional[Decimal] = None
        note = ""
        clamped = False
        if k in mil:
            booked = sum((m.booked for m in mil[k]), ZERO)
            if len(mil[k]) > 1:
                add("mileage report duplicate", "Carer appears %d times in the Mileage report; the rows were added together." % len(mil[k]), k)
            adj = sum((a.value for a in madj[k]), ZERO)
            net = booked + adj
            note = "CLL booked %s mi, adjustments %s mi" % (booked, adj)
            pay = [m.payable for m in mil[k] if m.payable is not None]
            paid = [m.paid for m in mil[k] if m.paid is not None]
            if pay:
                note += "; CLL payable %s mi" % sum(pay, ZERO)
            if paid:
                note += "; CLL paid %s mi" % sum(paid, ZERO)
            res.cll[k] = (booked, sum(pay, ZERO) if pay else None, sum(paid, ZERO) if paid else None)
            clamped = net < 0
            if clamped:
                add("negative mileage", "Booked %s mi plus adjustments %s mi is negative; payable set to 0 for review." % (booked, adj), k)
                note += "; clamped to 0 from %s" % net
                net = ZERO
            if booked < 0:
                add("negative quantity", "Booked miles are negative in the Mileage report.", k)
            office_net = net
            res.office_miles[k] = net
        elif k in madj:
            add("mileage adjustment without report row", "Mileage adjustments exist but the carer has no row in the Mileage report; no mileage line.", k)
        qty = office_net
        if rules_mode:
            if k in inp.rules_miles:
                qty = inp.rules_miles[k]
                note = "rules mode: engine paid-leg miles after approved actions %s mi" % qty
                if office_net is not None:
                    note += " (office figure would be %s mi)" % office_net
                if qty < 0:
                    add("negative mileage", "Rules-mode miles are negative (%s); set to 0 for review." % qty, k)
                    qty, clamped = ZERO, True
            elif k in unknown_rules:
                qty = None
                add("mileage unknown", "Rules-mode miles are unknown for this carer (route, home position or location missing); "
                    "no mileage amount is given. Sign-off is blocked until this is resolved%s." %
                    ("; the office figure would be %s mi" % office_net if office_net is not None else ""), k)
        if qty is not None and (qty != 0 or clamped):
            if st.mileage_rate is None:
                add("rate not set", "The mileage rate per mile is not set; the mileage amount is left blank.", k)
            lines.append(PayLine(k, "mileage", qty, "mile", st.mileage_rate,
                                 None if st.mileage_rate is None else money(qty * st.mileage_rate), note))
        if k in extra:
            q = sum((e.miles for e in extra[k]), ZERO)
            if q < 0:
                add("negative quantity", "Extra mileage is negative.", k)
            if st.extra_mileage_rate is None:
                add("rate not set", "The extra-mileage rate per mile is not set; the extra-mileage amount is left blank.", k)
            lines.append(PayLine(k, "extra_mileage", q, "mile", st.extra_mileage_rate,
                                 None if st.extra_mileage_rate is None else money(q * st.extra_mileage_rate), "%d extra mileage claim(s)" % len(extra[k])))

    # No-rate check for carers with bookings is done above; carers in the mileage report only have no rate need.
    res.lines = lines
    res.carers = booked_keys | set(base_in) | set(leave_by) | rota_keys | mileage_keys | set(adj_by) | rule_keys

    # Codes: C01.. over every known carer sorted by key; U01.. over unresolved names.
    for i, k in enumerate(sorted(known), start=1):
        res.codes[k] = "C%02d" % i if len(known) < 100 else "C%03d" % i
    unresolved = sorted({k for k, _i in issues if k is not None and k not in known})
    for i, k in enumerate(unresolved, start=1):
        res.codes[k] = "U%02d" % i
    for k in set(rs.display) | known:
        res.names.setdefault(k, rs.display.get(k, k))
    for k in unresolved:
        res.names.setdefault(k, k)
    res.issues = [i for _k, i in issues]
    res.issue_keys = [k for k, _i in issues]
    return res
