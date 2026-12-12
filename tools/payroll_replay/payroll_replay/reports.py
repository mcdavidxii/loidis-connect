"""Rows for mileage_modes.csv and travel_time.csv (arithmetic over the replay result and the plan).

Blank means unknown, never zero. Travel time and the effective rate are arithmetic only, not a
legal finding; confirm minimum-wage rules with GOV.UK."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Dict, List, Optional

from .engine import Result
from .model import Inputs
from .plan import Plan
from .util import money

ZERO = Decimal(0)
BASIS = "arithmetic only, not a legal finding; confirm with GOV.UK"
MODE_HEADER = ["carer", "carer_code", "cll_booked_miles", "cll_payable_miles", "engine_visit_to_visit_miles",
               "engine_home_leg_miles", "engine_total_miles", "office_miles", "rules_miles",
               "approved_action_change_miles", "office_minus_rules_miles", "office_minus_rules_gbp",
               "booked_minus_engine_total_miles", "booked_minus_engine_total_gbp", "notes"]


def _q(d: Optional[Decimal], places: str = "0.01") -> Optional[Decimal]:
    return None if d is None else d.quantize(Decimal(places), rounding=ROUND_HALF_UP)


def _sub(a: Optional[Decimal], b: Optional[Decimal]) -> Optional[Decimal]:
    return None if a is None or b is None else a - b


def mileage_mode_rows(res: Result, plan: Plan, inp: Inputs) -> List[dict]:
    rate = inp.settings.mileage_rate
    rows = []
    for k in sorted(set(res.office_miles) | set(plan.miles) | set(plan.rules), key=lambda x: res.codes.get(x, x)):
        m = plan.miles.get(k)
        booked, payable, _paid = res.cll.get(k, (None, None, None))
        v2v = m.v2v if m else None
        home = m.home if m else None
        total = None if v2v is None or home is None else v2v + home
        office = res.office_miles.get(k)
        rules = plan.rules.get(k)
        d_or = _sub(office, rules)
        d_be = _sub(booked, total)
        notes = []
        if m is None:
            notes.append("no carer-days built")
        elif m.unknown_legs:
            notes.append("%d leg(s) unknown" % m.unknown_legs)
        if k in plan.approved_change:
            notes.append("approved actions %s mi" % plan.approved_change[k])
        rows.append({
            "key": k, "booked": booked, "payable": payable, "v2v": _q(v2v), "home": _q(home), "total": _q(total),
            "office": office, "rules": _q(rules), "approved": plan.approved_change.get(k),
            "d_or": _q(d_or), "d_or_gbp": None if d_or is None or rate is None else money(d_or * rate),
            "d_be": _q(d_be), "d_be_gbp": None if d_be is None or rate is None else money(d_be * rate),
            "notes": "; ".join(notes)})
    return rows


def travel_time_rows(res: Result, plan: Plan, inp: Inputs) -> List[dict]:
    """Per carer: paid travel minutes (home legs only if pay_home_legs), hourly-based pay, paid
    hours, flat pay (shown apart, never in the arithmetic) and
    hourly-based pay / (hourly-paid hours + visit-to-visit travel hours).
    The verdict key is set only when minimum_wage_rate is set."""
    minimum = inp.settings.minimum_wage_rate
    by_key: Dict[str, List] = {}
    for l in res.lines:
        by_key.setdefault(l.key, []).append(l)
    rows = []
    for k in sorted(by_key, key=lambda x: res.codes.get(x, x)):
        lines = [l for l in by_key[k] if l.bucket not in ("mileage", "extra_mileage")]
        if not lines:
            continue
        hourly = [l for l in lines if l.unit == "hour"]
        flat_lines = [l for l in lines if l.unit != "hour"]  # sleep-in, on-call, any other flat item
        pay = None if any(l.amount is None for l in hourly) else sum((l.amount for l in hourly), ZERO)
        hours = sum((l.quantity for l in hourly), ZERO)
        flat = sum((l.amount or ZERO for l in flat_lines), ZERO)
        m = plan.miles.get(k)
        tmin = m.travel_min if m else None
        thours = None if tmin is None else tmin / 60
        eff = None
        if pay is not None and thours is not None and hours + thours > 0:
            eff = pay / (hours + thours)
        row = {"key": k, "tmin": _q(tmin), "thours": _q(thours), "pay": _q(pay), "flat": _q(flat) if flat_lines else None,
               "hours": _q(hours), "eff": _q(eff), "verdict": None,
               "notes": "flat pay (sleep-in, on-call, other flat items) is shown apart and left out of the effective rate" if flat_lines else ""}
        if minimum is not None:
            row["verdict"] = "" if eff is None else ("at or above" if eff >= minimum else "below")
        rows.append(row)
    return rows
