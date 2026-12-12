"""Output safety, file writers and the name-free console summary."""

from __future__ import annotations

import csv
import os
import subprocess
from collections import OrderedDict
from decimal import Decimal
from pathlib import Path
from typing import Iterable, List, Optional, Sequence

from .engine import Result
from . import reports
from .util import InputError

PAY_LINES = "pay_lines.csv"
REVIEW_ITEMS = "review_items.csv"
HOURS_VS_BASELINE = "hours_vs_baseline.csv"
COMPARE = "compare.csv"
COMPARE_REVIEW = "compare_review_items.csv"
MILEAGE_MODES = "mileage_modes.csv"
TRAVEL_TIME = "travel_time.csv"
PROPOSALS = "proposals.csv"
CARER_DAYS = "carer_days.csv"
LEGS = "legs.csv"
SUGGESTIONS = "suggestions.csv"
PASSENGER_CHECK = "passenger_check.csv"
PLAN_FILES = [MILEAGE_MODES, TRAVEL_TIME, PROPOSALS, CARER_DAYS, LEGS, SUGGESTIONS]  # PASSENGER_CHECK only with --passenger-log


def _git(args: Sequence[str], cwd: Path) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True)


def repo_root() -> Path:
    here = Path(__file__).resolve().parent
    r = _git(["rev-parse", "--show-toplevel"], here)
    if r.returncode != 0:
        raise InputError("Cannot find the git repository, so output safety cannot be checked.")
    return Path(r.stdout.strip()).resolve()


def check_output_dir(out: Path, filenames: Iterable[str]) -> Path:
    """Return the resolved output dir, or raise InputError.

    Safest rule, with no override: the directory must be inside this repository AND every file
    the tool will write there must be git-ignored. A directory outside the repo is refused
    (it would escape the repo's git-ignore protection). A tracked path counts as not ignored."""
    root = repo_root()
    target = Path(os.path.realpath(str(out)))
    try:
        target.relative_to(root)
    except ValueError:
        raise InputError("Refusing to write output outside the repository. Use a git-ignored folder "
                         "inside it, such as data/private/payroll_out.")
    for name in filenames:
        probe = target / name
        r = _git(["check-ignore", "-q", str(probe)], root)
        if r.returncode != 0:
            raise InputError("Refusing to write output: the output folder is not git-ignored "
                             "(%s would not be ignored). Use a folder under data/private/." % name)
    target.mkdir(parents=True, exist_ok=True)
    return target


def _safe(s: Optional[str]) -> str:
    """Stop spreadsheet formula injection from text cells."""
    s = s or ""
    return "'" + s if s[:1] in ("=", "+", "@", "\t", "\r") else s


def _fmt(d: Optional[Decimal]) -> str:
    return "" if d is None else str(d)


def write_csv(path: Path, header: List[str], rows: Iterable[Sequence[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def write_replay(res: Result, out: Path, has_baseline: bool) -> List[str]:
    written = []
    code = res.codes
    lines = sorted(res.lines, key=lambda l: (code[l.key], l.bucket))
    write_csv(out / PAY_LINES, ["carer", "carer_code", "bucket", "quantity", "unit", "rate", "amount", "notes"],
              [[_safe(res.names.get(l.key, l.key)), code[l.key], l.bucket, _fmt(l.quantity), l.unit,
                _fmt(l.rate), _fmt(l.amount), _safe(l.notes)] for l in lines])
    written.append(PAY_LINES)
    issues = sorted(zip(res.issue_keys, res.issues), key=lambda t: (code.get(t[0], "") if t[0] else "~", t[1].item))
    write_csv(out / REVIEW_ITEMS, ["carer_code", "carer", "item", "detail"],
              [[code.get(k, "") if k else "", _safe(res.names.get(k, k)) if k else "", i.item, _safe(i.detail)]
               for k, i in issues])
    written.append(REVIEW_ITEMS)
    if has_baseline:
        rows = sorted(res.baseline_rows, key=lambda r: code[r["key"]])
        write_csv(out / HOURS_VS_BASELINE,
                  ["carer", "carer_code", "baseline_hours", "bookings_total_hours", "difference_hours",
                   "bookings_base_hours", "bookings_waking_hours", "bookings_sleep_in_hours",
                   "adjustments_hours", "base_hours_after"],
                  [[_safe(res.names.get(r["key"], r["key"])), code[r["key"]], _fmt(r["baseline_h"]),
                    _fmt(r["bookings_total_h"]), _fmt(r["diff_h"]), _fmt(r["base_h"]), _fmt(r["waking_h"]),
                    _fmt(r["sleep_h"]), _fmt(r["adj_h"]), _fmt(r["final_base_h"])] for r in rows])
        written.append(HOURS_VS_BASELINE)
    return written


def write_plan(res: Result, plan, inp, out: Path) -> List[str]:
    """mileage_modes, travel_time, proposals, carer_days and legs. Carer codes and booking ids only
    (carer names appear in mileage_modes and travel_time like pay_lines.csv); no coordinates."""
    code = res.codes
    nm = lambda k: _safe(res.names.get(k, k))
    rows = reports.mileage_mode_rows(res, plan, inp)
    write_csv(out / MILEAGE_MODES, reports.MODE_HEADER,
              [[nm(r["key"]), code.get(r["key"], ""), _fmt(r["booked"]), _fmt(r["payable"]), _fmt(r["v2v"]),
                _fmt(r["home"]), _fmt(r["total"]), _fmt(r["office"]), _fmt(r["rules"]), _fmt(r["approved"]),
                _fmt(r["d_or"]), _fmt(r["d_or_gbp"]), _fmt(r["d_be"]), _fmt(r["d_be_gbp"]), r["notes"]] for r in rows])
    trows = reports.travel_time_rows(res, plan, inp)
    header = ["carer", "carer_code", "travel_minutes_paid_legs", "travel_hours", "hourly_pay_gbp", "flat_pay_gbp_excluded",
              "paid_hours", "effective_rate_gbp_per_hour"]
    if inp.settings.minimum_wage_rate is not None:
        header.append("verdict_vs_minimum_wage_rate")
    header += ["basis", "notes"]
    body = []
    for r in trows:
        row = [nm(r["key"]), code.get(r["key"], ""), _fmt(r["tmin"]), _fmt(r["thours"]), _fmt(r["pay"]),
               _fmt(r["flat"]), _fmt(r["hours"]), _fmt(r["eff"])]
        if inp.settings.minimum_wage_rate is not None:
            row.append(r["verdict"] or "")
        body.append(row + [reports.BASIS, r["notes"]])
    write_csv(out / TRAVEL_TIME, header, body)
    props = sorted(plan.proposals, key=lambda p: (p.action_id, code.get(p.key, "") if p.key else ""))
    rate = inp.settings.mileage_rate
    write_csv(out / PROPOSALS, ["action_id", "kind", "carer_code", "date", "before_miles", "after_miles", "change_miles",
                                "change_£", "method", "state", "notes"],
              [[p.action_id, p.kind, code.get(p.key, "") if p.key else "", p.day.isoformat() if p.day else "",
                _fmt(_q2(p.before)), _fmt(_q2(p.after)), _fmt(_q2(_shown(p))),
                _fmt(money_(_shown(p), rate)), p.method, p.state, _safe(p.notes)] for p in props])
    days, legs = [], []
    book = plan.book
    if book is not None:
        for (k, d), cd in sorted(book.days.items(), key=lambda kv: (code.get(kv[0][0], ""), kv[0][1])):
            days.append([code.get(k, ""), d.isoformat(), len(cd.visits), len(cd.located()),
                         sum(1 for v in cd.visits if v.cancelled), len(cd.legs), "yes" if cd.ambiguous else ""])
            canc = {v.booking_id for v in cd.visits if v.cancelled}
            for i, l in enumerate(cd.legs, start=1):
                legs.append([code.get(k, ""), d.isoformat(), i, l.frm, l.to,
                             _fmt(l.miles.quantize(Decimal("0.0001")) if l.miles is not None else None),
                             _fmt(l.minutes), "yes" if l.paid else "no", "yes" if l.home else "",
                             "yes" if l.frm in canc else "", "yes" if l.to in canc else "",
                             "yes" if cd.ambiguous else ""])
    write_csv(out / CARER_DAYS, ["carer_code", "date", "visits", "visits_with_location", "cancelled_visits", "legs",
                                 "order_ambiguous"], days)
    write_csv(out / LEGS, ["carer_code", "date", "seq", "from", "to", "miles", "minutes", "paid", "home_leg",
                           "from_cancelled", "to_cancelled", "order_ambiguous"], legs)
    written = list(PLAN_FILES)
    write_csv(out / SUGGESTIONS, SUGGESTION_HEADER, [
        [sg.day.isoformat(), code.get(sg.a, ""), code.get(sg.b, ""), sg.visits_a, sg.visits_b, len(sg.shared),
         ";".join(sg.shared), code.get(sg.passenger, "") if sg.passenger else "", sg.test,
         *(_ev(sg.evidence, f) for f in ("visit_a", "visit_b", "other_a", "other_b")), sg.state]
        for sg in sorted(plan.suggestions, key=lambda x: (x.day, code.get(x.a, ""), code.get(x.b, "")))])
    if plan.have_log:
        write_csv(out / PASSENGER_CHECK, check_header(), [_check_row(r, plan, code) for r in plan.check])
        written.append(PASSENGER_CHECK)
    return written


SUGGESTION_HEADER = ["date", "carer_a", "carer_b", "visits_a", "visits_b", "shared_visits", "shared_booking_ids",
                     "suggested_passenger", "deciding_test", "visit_notes_by_a", "visit_notes_by_b",
                     "other_notes_by_a", "other_notes_by_b", "state"]


def _ev(ev, f) -> str:
    return "" if ev is None else str(getattr(ev, f))


def check_header() -> List[str]:
    h = ["date", "carer_a", "carer_b", "shared_visits", "logged_passenger"]
    for t in ("note_writer", "pair_history", "fewer_visits", "cascade"):
        h += [t + "_suggested", t + "_result"]
    return h + ["cascade_deciding_test", "logged_miles", "engine_shared_leg_miles", "engine_minus_logged_miles"]


def _check_row(r, plan, code) -> list:
    from . import suggest
    row = [r.day.isoformat(), code.get(r.a, ""), code.get(r.b, ""), r.shared, code.get(r.logged, "")]
    for t in suggest.TESTS + ("cascade",):
        s = r.cascade if t == "cascade" else r.per_test.get(t)
        row += [code.get(s, "") if s else "", suggest.outcome(r, t, plan.have_journal)]
    diff = None if r.engine_miles is None or r.logged_miles is None else r.engine_miles - r.logged_miles
    return row + [r.cascade_test, _fmt(r.logged_miles), _fmt(_q2(r.engine_miles)), _fmt(_q2(diff))]


def _q2(d: Optional[Decimal]) -> Optional[Decimal]:
    return None if d is None else d.quantize(Decimal("0.01"))


def _shown(p) -> Optional[Decimal]:
    return p.applied if p.applied is not None else p.change


def money_(change: Optional[Decimal], rate: Optional[Decimal]) -> Optional[Decimal]:
    return None if change is None or rate is None else (change * rate).quantize(Decimal("0.01"))


def console_summary(res: Result, label: str, start, end, inp, written: List[str], out: Path) -> str:
    """Counts, codes and totals only. No names."""
    tot = OrderedDict()
    for l in res.lines:
        q, a = tot.get(l.bucket, (Decimal(0), Decimal(0)))
        tot[l.bucket] = (q + l.quantity, a + (l.amount or Decimal(0)))
    out_lines = [
        "Payroll replay DRAFT: figures to review, nothing is paid.",
        "Period %s: %s to %s (inclusive)" % (label, start.isoformat(), end.isoformat()),
        "Bookings: %d rows read from %d file(s); in period %d (cancelled included %d, excluded %d); "
        "conflicting duplicate BookingIds %d" % (inp.booking_rows_read, inp.booking_files,
                                                res.bookings_in_period, res.cancelled_included,
                                                res.cancelled_excluded, inp.conflicts),
        "Carers %d | pay lines %d | review items %d" % (len(res.carers), len(res.lines), len(res.issues)),
        "Totals by bucket (quantity, amount):",
    ]
    for b, (q, a) in tot.items():
        out_lines.append("  %-14s %10s  GBP %s" % (b, q, a.quantize(Decimal("0.01"))))
    out_lines.append("  %-14s %10s  GBP %s" % ("ALL", "", sum((a for _q, a in tot.values()), Decimal(0)).quantize(Decimal("0.01"))))
    if res.issues:
        counts = {}
        for i in res.issues:
            counts[i.item] = counts.get(i.item, 0) + 1
        out_lines.append("Review items by type:")
        for item, n in sorted(counts.items()):
            out_lines.append("  %3d  %s" % (n, item))
    out_lines.append("Written to %s: %s" % (out.name, ", ".join(written)))
    return "\n".join(out_lines)
