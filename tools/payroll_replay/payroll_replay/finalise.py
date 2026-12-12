"""Final review figures and the in-memory draft export. Pure functions: nothing is written to disk or sent anywhere.

Blocking items are those that make a figure wrong or unknown (the office must fix the cause first). Warnings
can be acknowledged. The download is labelled DRAFT until every proposed change has been approved or rejected."""

from __future__ import annotations

import io
from collections import OrderedDict
from datetime import datetime
from decimal import Decimal
from typing import Dict, List, Optional

from . import review_bookings, reports
from .outputs import _safe

ZERO = Decimal(0)
# Review items that stop an export. Everything else is a warning the office can acknowledge.
BLOCKING = {
    "mileage unknown": "A carer's mileage could not be worked out, so no mileage amount is given.",
    "negative quantity": "A figure comes to less than zero.",
    "negative mileage": "Miles come to less than zero.",
    "unresolved carer name": "A name in an input does not match any carer.",
    "action needs review": "A recorded change has no mileage figure and needs checking by hand.",
    "adjustment without reason or approver": "An adjustment has no reason or no approver.",
    "decision without decided_by": "An approval has no approver name.",
    "conflicting duplicate BookingIds": "The same booking appears twice with different details.",
}
EFFECT = review_bookings.GUIDANCE


def classify(st) -> Dict[str, list]:
    """errors / warnings: lists of (carer key or None, title, detail). Same visible set as the review page."""
    errors, warnings = [], []
    for key, issue in review_bookings.issues(st):
        (errors if issue.item in BLOCKING else warnings).append((key, issue.item, issue.detail))
    if review_bookings.unassigned_count(st):
        warnings.append((None, "bookings with no carer", "%d booking(s) have no carer assigned; their hours are counted for nobody." %
                         review_bookings.unassigned_count(st)))
    for reason, ids in sorted(review_bookings.excluded(st).items()):
        if ids and reason != review_bookings.EXPECTED:
            title = review_bookings.REASONS.get(reason, ("Check the journey", ""))[0]
            warnings.append((None, title, "%d booking(s) are left out of the route calculation, so mileage may be incomplete." % len(ids)))
    pending = [p for p in (st.plan.proposals if st.plan else []) if p.state not in ("approved", "rejected")]
    return {"errors": errors, "warnings": warnings, "pending": pending}


def period_file_part(st) -> str:
    from .util import is_standard, period_label
    s, e_ = st.inp.period_start, st.inp.period_end
    return e_.strftime("%Y-%m") if is_standard(s, e_) else "%s_to_%s" % (s.isoformat(), e_.isoformat())


def period_summary(st) -> List[str]:
    """Pay period lines for the final review and the export. Names who set a non-standard period."""
    from .util import is_standard, period_text
    s, e_ = st.inp.period_start, st.inp.period_end
    out = ["Pay period: %s (%d days)" % (period_text(s, e_), (e_ - s).days + 1)]
    if not is_standard(s, e_):
        u = getattr(st, "upload", None) or {}
        out.append("Non-standard pay period (not 24th to 23rd), set by %s on %s" % (u.get("period_by") or "not named", u.get("period_at", "")))
    if (e_ - s).days + 1 > 35:
        out.append("Warning: this pay period is longer than 35 days. Check the dates.")
    return out


def rates_summary(st) -> List[str]:
    """Where the rates in this draft came from and who changed them. Empty outside an upload run."""
    from .rates_source import COMPANY_DEFAULTS, COMPANY_FIELDS, PREFILL_NOTE
    u = getattr(st, "upload", None)
    if not u:
        return []
    out = []
    for f, (label, unit) in COMPANY_FIELDS.items():
        v = u["rates"].get(f)
        how = PREFILL_NOTE if v == COMPANY_DEFAULTS[f] else ("cleared: rate not set" if v is None else "changed from £%s" % COMPANY_DEFAULTS[f])
        out.append("%s: %s (%s) - %s" % (label, "rate not set" if v is None else "£%s" % v, unit, how))
    out.append("Hourly rates per carer: %s" % u["carer_source"])
    for x in u["rate_log"]:
        out.append("Changed: %s from %s to %s by %s on %s" % (x["what"], "not set" if x["old"] is None else "£%s" % x["old"],
                                                         "not set" if x["new"] is None else "£%s" % x["new"], x["by"], x["at"]))
    return out


def carer_rows(st) -> List[dict]:
    res = st.res
    rows = []
    for key in sorted(res.carers, key=lambda k: res.names.get(k, k).casefold()):
        t = st.carer_totals(key)
        lines = [l for l in res.lines if l.key == key]
        rows.append({"key": key, "code": res.codes.get(key, ""), "name": res.names.get(key, key), "hours": t["base"] + t["waking"] + t["leave"],
                     "nights": t["sleep"], "miles": t["miles"] + t["extra"], "total": t["total"],
                     "no_rate": sum(1 for l in lines if l.amount is None), "lines": len(lines)})
    return rows


def status_label(st, info: dict, acknowledged: int = 0) -> str:
    if info["errors"]:
        return "DRAFT - blocked: %d item(s) must be fixed first" % len(info["errors"])
    if info["pending"]:
        return "DRAFT - %d proposed change(s) not yet approved or rejected" % len(info["pending"])
    return "Approvals recorded - office review still required before any payment (%d warning(s) acknowledged)" % acknowledged


def build_zip(st, decisions: List[dict], acknowledged: int) -> bytes:
    """A zip of CSV files built entirely in memory (a spreadsheet library would write temporary files)."""
    import csv
    import zipfile
    res = st.res
    info = classify(st)
    files: "OrderedDict[str, list]" = OrderedDict()
    status = [[status_label(st, info, acknowledged)],
              ["Pay period", "%s to %s" % (st.inp.period_start.isoformat(), st.inp.period_end.isoformat())],
              ["Generated", datetime.now().strftime("%Y-%m-%d %H:%M")],
              ["Open warnings", len(info["warnings"]), "acknowledged by the office: %d" % acknowledged],
              ["Changes awaiting approval", len(info["pending"])],
              ["Nothing in these files has been paid or sent anywhere."], [], ["Pay period details"]] + [[x] for x in period_summary(st)] + [[], ["Rates used"]] + [[x] for x in rates_summary(st)] + [[],
              ["Change", "Carer", "Date", "Miles change", "State", "Decided by"]]
    by = {d.get("action_id", ""): d for d in decisions}
    for p in st.plan.proposals if st.plan else []:
        d = by.get(p.action_id, {})
        status.append([p.action_id, _safe(res.names.get(p.key, "") if p.key else ""), p.day.isoformat() if p.day else "",
                       "" if p.change is None else p.change, p.state, _safe(d.get("decided_by", ""))])
    files["1_status.csv"] = status
    files["2_carer_totals.csv"] = [["Carer", "Hours", "Sleep-in nights", "Miles", "Known amount (GBP)", "Lines with no rate"]] + [
        [_safe(r["name"]), r["hours"], r["nights"], r["miles"],
         "rate not set" if r["no_rate"] and r["no_rate"] >= r["lines"] else r["total"], r["no_rate"]] for r in carer_rows(st)]
    files["3_pay_lines.csv"] = [["Carer", "Pay type", "Quantity", "Unit", "Rate", "Amount", "Notes"]] + [
        [_safe(res.names.get(l.key, l.key)), l.bucket, l.quantity, l.unit, "rate not set" if l.rate is None else l.rate,
         "no rate" if l.amount is None else l.amount, _safe(l.notes)]
        for l in sorted(res.lines, key=lambda l: (res.names.get(l.key, l.key).casefold(), l.bucket))]
    items = [["Level", "Carer", "Item", "Detail", "Effect on pay", "What to do"]]
    for level, rows in (("Must fix", info["errors"]), ("Warning", info["warnings"])):
        for key, title, detail in rows:
            effect, todo = review_bookings.guidance(title)
            items.append([level, _safe(res.names.get(key, "") if key else ""), title, _safe(detail), effect, todo])
    files["4_open_items.csv"] = items
    if st.plan is not None and st.plan.active:
        f = lambda v: "not measured" if v is None else v
        files["5_mileage.csv"] = [["Carer", "CareLineLive booked", "CareLineLive payable", "Rules (visit to visit)", "Office (booked + adjustments)"]] + [
            [_safe(res.names.get(r["key"], r["key"])), f(r["booked"]), f(r["payable"]), f(r["rules"]), f(r["office"])]
            for r in reports.mileage_mode_rows(res, st.plan, st.inp)]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, rows in files.items():
            buf = io.StringIO(newline="")
            csv.writer(buf).writerows(rows)
            z.writestr(name, "\ufeff" + buf.getvalue())
    return out.getvalue()
