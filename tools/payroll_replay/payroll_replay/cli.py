"""Command line: `replay` rebuilds a period; `compare` checks it against the final payroll sheet."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

from . import compare as cmp
from . import engine, inputs, outputs, plan as planner
from .routing import RouterSet, osrm_routers
from .model import Inputs, Issues, Resolver
from datetime import date
from .util import InputError, period_bounds, period_label

PERIOD_FILES = {
    "settings": "settings.json", "rates": "rates.csv", "aliases": "aliases.csv",
    "baseline": "booked_baseline.csv", "hours_adjustments": "hours_adjustments.csv",
    "leave": "leave.csv", "rota_paid": "rota_paid.csv", "mileage_report": "mileage_report.xlsx",
    "mileage_adjustments": "mileage_adjustments.csv", "extra_mileage": "extra_mileage.csv",
    "actions": "actions.csv", "decisions": "decisions.csv",
}
DEFAULT_SNAPSHOT = Path("data") / "private" / "trial" / "api_raw"


def _add_input_args(r: argparse.ArgumentParser, *, require_period=True) -> None:
    r.add_argument("--period", required=False, help="Month the period closes in, e.g. 2026-11 (24 Oct to 23 Nov).")
    r.add_argument("--start", help="Optional exact pay period start (YYYY-MM-DD); use with --end instead of --period for a non-standard period.")
    r.add_argument("--end", help="Optional exact pay period end, included (YYYY-MM-DD).")
    r.add_argument("--period-dir", type=Path, help="Folder holding the standard file names (see README).")
    r.add_argument("--bookings", type=Path, nargs="+", help="Bookings CSV(s); later files win on the same BookingId.")
    for name in PERIOD_FILES:
        r.add_argument("--" + name.replace("_", "-"), type=Path)
    r.add_argument("--team", action="append", default=[], help="Only bookings in this team (repeatable).")
    r.add_argument("--snapshot-dir", type=Path, help="CareLineLive API snapshot folder (default data/private/trial/api_raw).")
    r.add_argument("--journal", type=Path, nargs="+",
                   help="CareLineLive Client Journal report xlsx (Author, Date, Time, Client, Type only are read).")
    r.add_argument("--passenger-log", type=Path, help="Office passenger log CSV (private checks file); adds passenger_check.csv.")
    r.add_argument("--no-routing", action="store_true", help="Do not call OSRM: legs are listed, rules-mode miles are blank.")
    r.add_argument("--mileage-mode", choices=("office", "rules"), default="office",
                   help="Source of the mileage pay line: office (CLL Booked + adjustments, default) or rules (engine legs).")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="payroll_replay", description="Replay a payroll period from CareLineLive exports (draft only).")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("replay", help="Rebuild pay lines for a period.")
    _add_input_args(r)
    r.add_argument("--out", type=Path, required=True, help="Output folder; must be inside the repo and git-ignored.")
    u = sub.add_parser("ui", help="Start a blank local upload desk. Supply --period and source paths only for historical replay.")
    _add_input_args(u, require_period=False)
    u.add_argument("--out", type=Path, help="Only used with --file-mode. Defaults to out/ inside --period-dir and must be git-ignored.")
    u.add_argument("--rates-file", type=Path, help="Office hourly rates CSV (carer, effective_from, hourly_rate) used to pre-fill the upload run. "
                   "Default data/private/payroll/rates.csv if it exists. An uploaded rates file overrides it.")
    u.add_argument("--file-mode", action="store_true", help="Persist UI adjustments and generated reports to local files; default is session memory only.")
    u.add_argument("--final", type=Path, help="Final payroll xlsx, to compare against.")
    u.add_argument("--port", type=int, default=8765, help="Port on 127.0.0.1 (default 8765).")
    u.add_argument("--rota-url", help="Address of the rota app for the sidebar's Rota link (default http://localhost:3000/).")
    c = sub.add_parser("compare", help="Compare replay pay_lines.csv with the final payroll xlsx.")
    c.add_argument("--replay-dir", type=Path, required=True, help="Folder holding pay_lines.csv from a replay.")
    c.add_argument("--final", type=Path, required=True, help="Final payroll xlsx.")
    c.add_argument("--aliases", type=Path)
    c.add_argument("--out", type=Path, help="Output folder (default: the replay folder).")
    return p


def _resolve_paths(a: argparse.Namespace) -> dict:
    paths = {}
    for name, fname in PERIOD_FILES.items():
        explicit = getattr(a, name)
        if explicit is not None:
            paths[name] = explicit
        elif a.period_dir and (a.period_dir / fname).exists():
            paths[name] = a.period_dir / fname
    bookings = list(a.bookings or [])
    if not bookings and a.period_dir:
        bookings = sorted(a.period_dir.glob("bookings*.csv"), key=lambda p: p.name)
    if not bookings:
        raise InputError("No bookings CSV given (use --bookings or a --period-dir with bookings*.csv).")
    paths["bookings"] = bookings
    if getattr(a, "journal", None):
        paths["journal"] = list(a.journal)
    if getattr(a, "passenger_log", None):
        paths["passenger_log"] = a.passenger_log
    if "rates" not in paths:
        raise InputError("rates.csv is required (use --rates or --period-dir).")
    return paths


def default_snapshot_dir() -> Optional[Path]:
    d = outputs.repo_root() / DEFAULT_SNAPSHOT
    return d if d.is_dir() else None


def build_plan(a: argparse.Namespace, paths: dict, inp: Inputs, routers: Optional[RouterSet] = None) -> "planner.Plan":
    """Carer-days, legs, mileage modes and actions. Runs before engine.run; sets inp.rules_miles."""
    inp.mileage_mode = getattr(a, "mileage_mode", "office")
    snap = getattr(a, "snapshot_dir", None)
    if snap is not None and not Path(snap).is_dir():
        raise InputError("--snapshot-dir is not a folder.")
    snap = snap or default_snapshot_dir()
    if getattr(a, "no_routing", False):
        routers = None
    elif routers is None:
        routers = osrm_routers(inp.settings.osrm_urls)
    return planner.build_plan(inp, snap, routers, paths)


def build_inputs(label: str, paths: dict, teams: List[str], settings=None) -> Inputs:
    """`settings` replaces the settings file (the upload desk passes its own, with unset rates left empty)."""
    start, end = period_bounds(label)
    inp = Inputs(start, end, settings if settings is not None else inputs.load_settings(paths.get("settings")), Resolver(), Issues())
    inp.teams = [t.casefold() for t in teams]
    if "aliases" in paths:
        inputs.load_aliases(paths["aliases"], inp.resolver, inp.issues)
    if "rates" in paths:
        inputs.load_rates(paths["rates"], inp)
    inputs.load_bookings(paths["bookings"], inp)
    for name, fn in (("baseline", inputs.load_baseline), ("hours_adjustments", inputs.load_hours_adjustments),
                     ("leave", inputs.load_leave), ("rota_paid", inputs.load_rota),
                     ("mileage_report", inputs.load_mileage_report),
                     ("mileage_adjustments", inputs.load_mileage_adjustments),
                     ("extra_mileage", inputs.load_extra_mileage)):
        if name in paths:
            fn(paths[name], inp)
    return inp


def cmd_replay(a: argparse.Namespace) -> int:
    paths = _resolve_paths(a)
    names = ([outputs.PAY_LINES, outputs.REVIEW_ITEMS] + ([outputs.HOURS_VS_BASELINE] if "baseline" in paths else [])
             + outputs.PLAN_FILES + ([outputs.PASSENGER_CHECK] if "passenger_log" in paths else []))
    out = outputs.check_output_dir(a.out, names)  # before reading any data
    inp = build_inputs(a.period, paths, a.team)
    pl = build_plan(a, paths, inp)
    res = engine.run(inp)
    written = outputs.write_replay(res, out, inp.has_baseline) + outputs.write_plan(res, pl, inp, out)
    print(outputs.console_summary(res, a.period, inp.period_start, inp.period_end, inp, written, out))
    print(planner.summary(pl))
    return 0


def cmd_compare(a: argparse.Namespace) -> int:
    out = outputs.check_output_dir(a.out or a.replay_dir, [outputs.COMPARE, outputs.COMPARE_REVIEW])
    rows, review = cmp.run_compare(a.final, a.replay_dir / outputs.PAY_LINES, a.aliases)
    cmp.write_compare(rows, review, out)
    print(cmp.summary(rows, review))
    print("Written to %s: %s, %s" % (out.name, outputs.COMPARE, outputs.COMPARE_REVIEW))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    a = _parser().parse_args(argv)
    try:
        if getattr(a, "start", None) or getattr(a, "end", None):
            if not (a.start and a.end):
                raise InputError("Give both --start and --end, or use --period.")
            try:
                s, e = date.fromisoformat(a.start), date.fromisoformat(a.end)
            except ValueError:
                raise InputError("--start and --end must be dates like 2026-10-24.") from None
            if e <= s or (e - s).days + 1 > 45:
                raise InputError("--end must be after --start, and the period at most 45 days.")
            a.period = period_label(s, e)
        if a.cmd == "replay" and not getattr(a, "period", None):
            raise InputError("Give --period (e.g. 2026-11), or --start and --end.")
        if a.cmd == "ui":
            from . import chrome, ui
            if a.rota_url:
                chrome.ROTA_URL = a.rota_url
            return ui.cmd_ui(a)
        return cmd_replay(a) if a.cmd == "replay" else cmd_compare(a)
    except InputError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 2
