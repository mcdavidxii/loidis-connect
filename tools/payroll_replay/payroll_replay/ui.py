"""Local browser UI over the replay and compare. Loopback only, standard library only.

Shows real names on the user's own screen. Nothing is paid; every figure is a draft.
Follows tools/mileage_check/check.py: binds 127.0.0.1, checks the Host header, sends no
request logs, and never prints names. Extra guards: a per-run token (cookie), a CSRF token on
every POST, and a git-ignore check on the output dir and on any folder the forms write to."""

from __future__ import annotations

import argparse
import csv
import hmac
import html
import io
import os
import re
import secrets
import sys
import threading
from collections import OrderedDict
from datetime import datetime
from decimal import Decimal
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit, urlencode

from . import actions as act, chrome, itinerary, review_flow, review_bookings
from .client_names import client_display_names
from . import plan as planner
from . import cli, engine, finalise, outputs, rates_source, reports, suggest, upload_inputs, upload_view, visit_times
from . import compare as cmp
from .chrome import Err
from .icons import icon
from .memory_files import MemoryDirectory, MemoryFile
from .model import Settings
from .tables import hkey
from .util import InputError, clean, is_standard, norm, parse_date, period_bounds, period_text

DRAFT = "Draft — figures to review, nothing is paid"
COOKIE = "pr_session"
MAX_BODY = 65536
ZERO = Decimal(0)
Q2 = Decimal("0.01")

# kind -> (file name, header written when the file is created, label)
FORMS = OrderedDict([
    ("hours_adjustments", ("hours_adjustments.csv", ["carer", "date", "minutes", "reason", "approved_by"], "Hours adjustment")),
    ("mileage_adjustments", ("mileage_adjustments.csv", ["carer", "date", "miles", "kind", "reason", "approved_by"], "Mileage adjustment")),
    ("extra_mileage", ("extra_mileage.csv", ["carer", "date", "miles", "reason", "approved_by"], "Extra mileage")),
])
MILEAGE_KINDS = ("passenger", "cancelled", "other")
# Office entries made in the tool during an upload run (never auto-loaded from a file).
ENTRY_FORMS = OrderedDict([
    ("leave", ("leave.csv", ["carer", "days", "hours", "reason", "approved_by"], "Leave")),
    ("rota_paid", ("rota_paid.csv", ["carer", "shifts", "hours_per_shift", "hourly_rate", "on_call_days"], "Rota-paid carer")),
])

HERE = Path(__file__).resolve().parent
# Self-contained: tools/workspace.css belongs to the mileage checker and is not loaded here.
CSS = "".join((HERE / name).read_text(encoding="utf-8") for name in ("payroll.css", "itinerary.css", "review_flow.css"))
JS = (HERE / "payroll.js").read_text(encoding="utf-8")
BOOT = "document.documentElement.classList.add('js');\n"   # runs in <head> so the phone drawer never flashes open


def e(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def amount_text(amount: Decimal, unset: int, lines: int) -> str:
    """A money total that never turns an unset rate into 0.00: all lines unpriced -> "rate not set"."""
    if not unset:
        return d2(amount)
    if unset >= lines:
        return "rate not set"
    return "%s + rate not set on %d line(s)" % (d2(amount), unset)


def d2(v: Optional[Decimal]) -> str:
    return "" if v is None else str(v.quantize(Q2))


def _num(v) -> str:
    return "" if v is None else str(v)


# --------------------------------------------------------------------------- state

class State:
    """Holds the latest run. All access under one lock; runs are serialised."""

    def __init__(self, a: argparse.Namespace, out: Path, adj_dir: Optional[Path]) -> None:
        self.file_mode = bool(getattr(a, "file_mode", False))
        self.a, self.out, self.adj_dir = a, out, adj_dir
        self.session_inputs = MemoryDirectory()
        # The upload desk: started with no period or files. A run then uses only the uploaded files
        # and the office entries made in the tool (see start_upload).
        self.blank = not self.file_mode and a.period is None and not a.bookings and not a.period_dir
        self.upload: Optional[dict] = None
        self.clockings: dict = {}
        self.location_source = ""
        if not self.file_mode:
            self.adj_dir = self.session_inputs
            initial = {} if self.blank else cli._resolve_paths(a)
            for key, spec in list(FORMS.items()) + list(APPEND_FILES.items()):
                if key in initial:
                    try:
                        raw = initial[key].read_bytes()
                    except OSError:
                        raise InputError("Cannot read %s." % spec[0]) from None
                    try:
                        text = raw.decode("utf-8-sig")
                    except UnicodeDecodeError:
                        text = raw.decode("latin-1")
                    (self.session_inputs / spec[0]).content = text
        self.lock = threading.RLock()
        self.res = None
        self.inp = None
        self.paths: dict = {}
        self.cmp_rows: list = []
        self.cmp_review: list = []
        self.error: Optional[str] = None
        self.runs = 0
        self.checked: Dict[str, dict] = {}   # review item id -> {"by", "at"}: warnings the office has checked (memory only)
        self.reviewer = ""                   # name typed once per session for checks
        self.by_code: Dict[str, str] = {}
        self.plan = None
        self.routers = None  # kept between runs so an action does not re-fetch every distance

    def run(self, reset_routers: bool = False) -> None:
        """Re-run replay, plan and compare. On failure keep the old results and record a message."""
        with self.lock:
            try:
                clockings: dict = {}
                if self.upload is not None:
                    # Upload mode: only the uploaded files and the in-tool office entries. No default
                    # folders, no period folder, no API snapshot and no settings file are read.
                    paths = dict(self.upload["files"])
                    for key, spec in list(FORMS.items()) + list(APPEND_FILES.items()) + list(ENTRY_FORMS.items()):
                        source = self.session_inputs / spec[0]
                        if source.exists():
                            paths[key] = source
                    paths["rates"] = rates_source.rows_to_file(self.effective_rate_rows())
                    rates = self.upload["rates"]
                    settings = Settings(sleep_in_flat=rates.get("sleep_in_flat"), waking_night_rate=rates.get("waking_night_rate"),
                                        on_call_per_day=rates.get("on_call_per_day"), mileage_rate=rates.get("mileage_rate"),
                                        extra_mileage_rate=rates.get("extra_mileage_rate"))
                    inp = self._upload_inputs(paths, settings)
                    plan, source = self._upload_plan(inp, paths, reset_routers)
                    if plan is None:  # locations or roads unavailable: start again without them
                        inp = self._upload_inputs(paths, settings)
                        inp.mileage_mode = "office"
                        plan = planner.build_plan(inp, None, None, paths, no_locations=True)
                        source = "No address data or road maps available: journeys are not measured"
                    self.location_source = source
                    rows = visit_times.read_visit_times(paths["visit_times"])
                    clockings = visit_times.check_clockings(inp, rows, planner._add(inp))
                else:
                    paths = cli._resolve_paths(self.a)
                    if not self.file_mode:
                        for key, spec in list(FORMS.items()) + list(APPEND_FILES.items()):
                            source = self.session_inputs / spec[0]
                            if source.exists():
                                paths[key] = source
                            else:
                                paths.pop(key, None)
                    inp = cli.build_inputs(self.a.period, paths, self.a.team)
                    if reset_routers or self.routers is None:
                        self.routers = None if getattr(self.a, "no_routing", False) else cli.osrm_routers(inp.settings.osrm_urls)
                    plan = cli.build_plan(self.a, paths, inp, self.routers)
                names = client_display_names(inp.bookings, plan.locs if plan else None)
                res = engine.run(inp)
                outputs.write_replay(res, self.out, inp.has_baseline)
                outputs.write_plan(res, plan, inp, self.out)
                rows, review = [], []
                if self.a.final:
                    rows, review = cmp.run_compare(self.a.final, self.out / outputs.PAY_LINES, paths.get("aliases"))
                    cmp.write_compare(rows, review, self.out)
            except InputError as ex:
                self.error = str(ex)
                return
            except Exception as ex:  # never echo details: they could carry cell values
                self.error = "The run failed (%s). Check the input files." % type(ex).__name__
                return
            self.client_names = names
            self.clockings = clockings
            self.paths, self.inp, self.res, self.plan = paths, inp, res, plan
            self.cmp_rows, self.cmp_review = rows, review
            self.by_code = {c: k for k, c in res.codes.items()}
            self.error = None
            self.runs += 1

    def _upload_plan(self, inp, paths, reset_routers):
        """Locations for an upload run come from the CareLineLive address snapshot folder (read-only; not payroll
        data), with road distances from the local routing servers. Returns (plan, source text), or (None, "") when
        the addresses or the road maps are unavailable, so the caller can fall back to "journeys not measured"."""
        snap = getattr(self.a, "snapshot_dir", None) or cli.default_snapshot_dir()
        if snap is None:
            return None, ""
        if getattr(self.a, "no_routing", False):
            self.routers = None
        elif reset_routers or self.routers is None:
            self.routers = cli.osrm_routers(inp.settings.osrm_urls)
        inp.mileage_mode = "rules" if self.routers else "office"
        try:
            plan = planner.build_plan(inp, snap, self.routers, paths)
        except (InputError, OSError):
            return None, ""
        if self.routers is not None and any(getattr(r, "errors", []) for r in self.routers.all()):
            return None, ""
        try:
            when = datetime.fromtimestamp(Path(snap).stat().st_mtime).strftime("%d %b %Y")
        except OSError:
            when = "date unknown"
        return plan, "Saved CareLineLive addresses (%s)%s" % (when, "" if self.routers else "; road distances are switched off")

    def _upload_inputs(self, paths: dict, settings) -> "Inputs":
        """Inputs for an upload run. Hourly rates are kept only for carers who matter this period (booked, or named by a
        leave, rota or adjustment entry), so a pre-filled rates file does not add the whole workforce to the screens."""
        inp = cli.build_inputs(self.upload["period"], paths, [], settings=settings)
        rs = inp.resolver
        keep = {rs.key(c) for b in inp.bookings for c in b.carers}
        keep |= {rs.key(x.name) for x in inp.leave + inp.rota + inp.hours_adj + inp.mileage_adj + inp.extra}
        keep |= {rs.key(n) for n in self.upload["carer_edits"]}
        for k in [k for k in inp.rates if k not in keep]:
            del inp.rates[k]
            rs.display.pop(k, None)
        return inp

    def effective_rate_rows(self) -> list:
        """Per-carer hourly rates for this run: the file (or uploaded CSV) rows, with in-session edits laid over them."""
        u = self.upload
        edited = {norm(n) for n in u["carer_edits"]}
        rows = [r for r in u["carer_rows"] if norm(r[0]) not in edited]
        start = period_bounds(u["period"])[0].isoformat()
        rows += [(n, start, v) for n, v in u["carer_edits"].items() if v is not None]
        return rows

    def start_upload(self, period: str, files: dict, rates: dict) -> None:
        """Replace the session with a run built only from these uploaded files. If the run fails the
        previous session (if any) is left exactly as it was and self.error says why."""
        with self.lock:
            before = (self.upload, self.session_inputs, self.adj_dir, self.a.period, self.a.final, self.a.team, self.runs)
            rates = dict(rates)
            by = rates.pop("changed_by", "")
            period_by = rates.pop("period_by", "")
            log = [{"what": "%s rate" % label, "old": rates_source.COMPANY_DEFAULTS[f], "new": rates.get(f), "by": by or "not named",
                    "at": datetime.now().strftime("%Y-%m-%d %H:%M")}
                   for f, (label, _u) in rates_source.COMPANY_FIELDS.items() if rates.get(f) != rates_source.COMPANY_DEFAULTS[f]]
            carer_rows, source = [], "none: no hourly rates file"
            try:
                if "rates" in files:
                    carer_rows, source = rates_source.read_rate_rows(files.pop("rates")), "the uploaded rates file"
                else:
                    path = self.a.rates_file if getattr(self.a, "rates_file", None) else rates_source.default_rates_file(outputs.repo_root())
                    if path is not None:
                        carer_rows = rates_source.read_rate_rows(Path(path))
                        source = "office rates file, loaded %s" % rates_source.loaded_on(path)
            except InputError:
                carer_rows, source = [], "none: the rates file could not be read"
            self.upload = {"period": period, "files": files, "rates": rates, "carer_rows": carer_rows, "carer_source": source,
                           "carer_edits": {}, "rate_log": log, "period_by": period_by, "period_at": datetime.now().strftime("%Y-%m-%d %H:%M")}
            self.session_inputs = MemoryDirectory()
            self.adj_dir = self.session_inputs
            self.a.period, self.a.final, self.a.team = period, None, []
            self.run()
            if self.runs == before[-1]:  # the run failed: put everything back
                (self.upload, self.session_inputs, self.adj_dir, self.a.period, self.a.final, self.a.team) = before[:-1]
                return
            self.blank = False
            self.checked = {}  # the name given earlier in the session is kept

    # -- derived figures
    def carer_totals(self, key: str) -> dict:
        t = {"base": ZERO, "waking": ZERO, "sleep": ZERO, "leave": ZERO, "miles": ZERO, "extra": ZERO, "total": ZERO,
             "unset": 0, "lines": 0}
        for l in self.res.lines:
            if l.key != key:
                continue
            t["lines"] += 1
            t["unset"] += l.amount is None
            t["total"] += l.amount or ZERO
            q = l.quantity
            if l.bucket in ("base", "rota_hours"):
                t["base"] += q
            elif l.bucket == "waking_night":
                t["waking"] += q
            elif l.bucket == "sleep_in":
                t["sleep"] += q
            elif l.bucket == "leave":
                t["leave"] += q
            elif l.bucket == "mileage":
                t["miles"] += q
            elif l.bucket == "extra_mileage":
                t["extra"] += q
        return t


# --------------------------------------------------------------------------- adjustment files

def read_raw(path: Path) -> Tuple[List[str], List[Tuple[int, Dict[str, str]]]]:
    """Raw rows for display: (header, [(row number, {header-key: cell})]). Row 1 is the header."""
    try:
        text = path.read_bytes().decode("utf-8-sig", errors="replace")
    except OSError:
        return [], []
    rows = list(csv.reader(text.splitlines(True)))
    if not rows:
        return [], []
    header = rows[0]
    keys = [hkey(h) for h in header]
    out = []
    for n, r in enumerate(rows[1:], start=2):
        if not any(c.strip() for c in r):
            continue
        out.append((n, {k: (r[i] if i < len(r) else "") for i, k in enumerate(keys)}))
    return header, out


def _safe(s: str) -> str:
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def validate_form(kind: str, form: Dict[str, str], st: State) -> Tuple[Optional[dict], List[str]]:
    """Return (clean values, errors). Messages never repeat what was typed."""
    errs: List[str] = []
    inp = st.inp
    start, end = inp.period_start, inp.period_end
    v: dict = {}
    code = form.get("carer", "")
    key = st.by_code.get(code)
    if key is None:
        errs.append(Err("Choose a carer from the list.", "carer"))
    else:
        v["carer"], v["key"] = st.res.names.get(key, key), key
    raw_date = form.get("date", "").strip()
    if raw_date:
        d = parse_date(raw_date)
        if d is None:
            errs.append(Err("The date is not readable (use the date picker or yyyy-mm-dd).", "date"))
        elif not start <= d <= end:
            errs.append(Err("The date must be inside the period (%s to %s)." % (start.isoformat(), end.isoformat()), "date"))
        else:
            v["date"] = d.isoformat()
    elif kind != "hours_adjustments":
        errs.append(Err("A date is required.", "date"))
    v.setdefault("date", "")
    num = form.get("minutes" if kind == "hours_adjustments" else "miles", "").strip()
    if kind == "hours_adjustments":
        if not re.fullmatch(r"[+-]?\d{1,6}", num) or int(num) == 0:
            errs.append(Err("Minutes must be a non-zero whole number (negative to deduct).", "minutes"))
        else:
            v["minutes"] = str(int(num))
    else:
        try:
            m = Decimal(num)
            if not m.is_finite() or m == 0 or abs(m) > 100000 or len(num) > 12:
                raise ValueError
            v["miles"] = format(m.normalize(), "f")
        except Exception:
            errs.append(Err("Miles must be a non-zero number (negative to deduct).", "miles"))
    if kind == "mileage_adjustments":
        k = form.get("kind", "").strip().lower()
        if k not in MILEAGE_KINDS:
            errs.append(Err("Kind must be passenger, cancelled or other.", "kind"))
        else:
            v["kind"] = k
    for f, label in (("reason", "A reason"), ("approved_by", "Approved by")):
        t = clean(form.get(f, ""))
        if not t:
            errs.append(Err("%s is required." % label, f))
        elif len(t) > 300:
            errs.append(Err("%s is too long (300 characters at most)." % label, f))
        else:
            v[f] = _safe(t)
    if "carer" in v:
        v["carer"] = _safe(v["carer"])
    return (v if not errs else None), errs


def append_row(path: Path, header: List[str], values: dict, must: Tuple[str, ...] = ("carer", "minutes", "miles", "date")) -> int:
    """Append one row. Creates the file with the header if missing. Never rewrites existing rows.
    Returns the row number written."""
    memory = isinstance(path, MemoryFile)
    exists = bool(path.content) if memory else path.exists() and path.stat().st_size > 0
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    if exists:
        h, _rows = read_raw(path)
        have = {hkey(c): i for i, c in enumerate(h)}
        missing = [c for c in header if hkey(c) not in have and c in must]
        if missing:
            raise InputError("%s: columns not found: %s." % (path.name, ", ".join(missing)))
        row = [""] * len(h)
        for c in header:
            if hkey(c) in have:
                row[have[hkey(c)]] = values.get(c, "")
        if memory:
            needs_nl = not path.content.endswith(("\n", "\r"))
        else:
            with open(path, "rb") as f:
                f.seek(-1, os.SEEK_END)
                needs_nl = f.read(1) not in (b"\n", b"\r")
        if needs_nl:
            buf.write("\r\n")
    else:
        writer.writerow(header)
        row = [values.get(c, "") for c in header]
    writer.writerow(row)
    if memory:
        path.content = (path.content or "") + buf.getvalue()
    else:
        with open(path, "a", newline="", encoding="utf-8") as f:
            f.write(buf.getvalue())
    return read_raw(path)[1][-1][0] if exists else 2


# --------------------------------------------------------------------------- pages

def page(title: str, body: str, st: State, active: str = "", guide: Optional[str] = None, heading: Optional[str] = None,
         subtitle: str = "", search: Optional[str] = None, head_extra: str = "") -> str:
    """One page inside the shared chrome: sidebar, top bar, header with Back / Next, then the body."""
    current = chrome.active_href(title, active)
    has_run = st.res is not None and getattr(st, "inp", None) is not None
    head = chrome.page_head(heading or title, current if has_run or current == "/upload" else "", subtitle, head_extra, with_actions=has_run)
    # Keep wide financial tables scrollable independently of the page.
    body = body.replace("<table", '<div class="table-wrap" tabindex="0"><table').replace("</table>", "</table></div>")
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{e(title)} · Payroll</title>'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta name="referrer" content="same-origin"><link rel="stylesheet" href="/static/app.css">'
            '<script src="/static/boot.js"></script><script src="/static/app.js" defer></script></head><body><div class="app">'
            f'{chrome.sidebar(st, current)}<div class="shell">{chrome.topbar(st, chrome.search_box() if search is None else search)}'
            f'<main id="main">{head}{body}</main></div></div></body></html>')


def friendly_page(title: str, heading: str, lines: List[str], code: str = "") -> str:
    """A small centred card for pages shown before a session exists (nothing else on the page, no sidebar)."""
    paras = "".join("<p>%s</p>" % e(x) for x in lines)
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{e(title)} · Payroll</title>'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="same-origin">'
            '<link rel="stylesheet" href="/static/app.css"></head><body class="plain"><main class="plain-card">'
            '<span class="mark" aria-hidden="true">LC</span><h1>%s</h1>%s'
            '<p class="muted">Loidis Connect · Payroll. Nothing is paid or sent from this tool.</p></main></body></html>'
            % (e(heading), paras))


def render_upload(st: State, csrf: str, error: Optional[str] = None, values: Optional[dict] = None) -> str:
    current = st.a.period if st.res is not None else None
    path = st.a.rates_file if getattr(st.a, "rates_file", None) else rates_source.default_rates_file(outputs.repo_root())
    note = ("Hourly rates per carer are pre-filled from the office rates file (loaded %s). A rates file uploaded here replaces it." % rates_source.loaded_on(path)
            if path is not None else "No office rates file was found, so carers show \"no rate\" unless you upload a rates file here.")
    return page("Start a payroll check", upload_view.form(csrf, current, error, note, st.inp if st.res is not None else None, values,
                                                          upload_inputs.field_for_error(error) if error else "", getattr(st, "reviewer", "")), st,
                heading="Upload exports")


def validate_entry(kind: str, form: Dict[str, str], st: State) -> Tuple[Optional[dict], List[str]]:
    """Leave and rota-paid entries made in the tool. Messages never repeat what was typed."""
    errs: List[str] = []
    key = st.by_code.get(form.get("carer", ""))
    if key is None:
        errs.append(Err("Choose a carer from the list.", "carer"))
    v = {"carer": _safe(st.res.names.get(key, key)) if key else ""}

    def number(name: str, label: str, required: bool = True) -> None:
        raw = form.get(name, "").strip()
        if not raw:
            if required:
                errs.append(Err("%s is required." % label, name))
            return
        if not re.fullmatch(r"\d{1,4}(?:\.\d{1,2})?", raw):
            errs.append(Err("%s must be a number from 0 to 9999.99." % label, name))
        else:
            v[name] = raw
    if kind == "leave":
        number("days", "Days", False)
        number("hours", "Hours", False)
        if not v.get("days") and not v.get("hours") and not errs:
            errs.append(Err("Enter the leave as days or as hours.", "days"))
        v["reason"] = _safe(_text(form, "reason", "A reason", errs))
        v["approved_by"] = _safe(_text(form, "approved_by", "Approved by", errs))
    else:
        number("shifts", "Shifts")
        number("hours_per_shift", "Hours per shift")
        number("hourly_rate", "Hourly rate")
        number("on_call_days", "On-call days", False)
    return (v if not errs else None), errs


def _mine(kind_err: str, kind: str, form: Optional[Dict[str, str]]) -> Dict[str, str]:
    """The submitted values for the form that failed, so nothing the person typed is lost. Other forms keep their defaults."""
    return form if (form and kind_err == kind) else {}


def _name_default(st: State, mine: Dict[str, str], field: str) -> str:
    """A name box: what was typed, else the name used earlier in this session."""
    return mine[field] if field in mine else getattr(st, "reviewer", "")


def _errs_for(errors: Optional[List[str]], kind_err: str, kind: str) -> List[str]:
    return list(errors or []) if kind_err == kind else []


def _summary_errors(errors: Optional[List[str]], note: str = "Nothing was saved.") -> str:
    if not errors:
        return ""
    return '<div class="msg err" role="alert"><ul>%s</ul><p>%s</p></div>' % ("".join("<li>%s</li>" % e(x) for x in errors), note)


def render_settings(st: State, csrf: str, errors: Optional[List[str]] = None, kind_err: str = "", form: Optional[Dict[str, str]] = None) -> str:
    inp, res = st.inp, st.res
    s = inp.settings
    show = lambda v, unit: "<strong>rate not set</strong>" if v is None else "£%s %s" % (e(v), unit)
    carers_with_rate = sum(1 for k in res.carers if k in inp.rates)
    b = _error_box(st)
    if errors:
        b += _summary_errors(errors)
    if st.upload is not None:
        b += render_rate_forms(st, csrf, errors, kind_err, form)
    else:
        rows = ('<tr><td>Hourly rate per carer</td><td>%d of %d carers have one</td></tr>' % (carers_with_rate, len(res.carers))
                + f'<tr><td>Mileage</td><td>{show(s.mileage_rate, "per mile")}</td></tr>'
                f'<tr><td>Extra authorised mileage</td><td>{show(s.extra_mileage_rate, "per mile")}</td></tr>'
                f'<tr><td>Waking night</td><td>{show(s.waking_night_rate, "per hour")}</td></tr>'
                f'<tr><td>Sleep-in</td><td>{show(s.sleep_in_flat, "per night")}</td></tr>'
                f'<tr><td>On-call</td><td>{show(s.on_call_per_day, "per day")}</td></tr>')
        b += chrome.card("Rates in use", '<p class="bar-note">Only rates you supplied are used. A rate that is not set leaves its amounts blank '
                         'and adds a review item. To change a rate, upload the files again.</p><table><tr><th>Rate</th><th>Value</th></tr>%s</table>' % rows,
                         "", "sliders-horizontal")
    mode = "visit to visit journeys (rules)" if inp.mileage_mode == "rules" else "CareLineLive booked miles plus adjustments (office)"
    b += ('<section class="panel"><h2>Mileage and locations</h2>'
          f'<p>Mileage pay uses: <strong>{e(mode)}</strong>. The other figure is shown on the Mileage page for comparison.</p>'
          f'<p>Home journeys are {"" if s.pay_home_legs else "not "}paid. Location source: {e(st.location_source or "not used")}.</p></section>')
    if st.upload is None:
        return page("Settings and rates", b, st)
    if not errors and "saved" in (form or {}):
        b += '<div class="msg okay" role="status">Saved to this session.</div>'
    lv, rp = _mine(kind_err, "leave", form), _mine(kind_err, "rota_paid", form)
    le, re_ = _errs_for(errors, kind_err, "leave"), _errs_for(errors, kind_err, "rota_paid")

    def inp_(name, label, mine, errs, extra="", attrs=""):
        return ('<label for="%s-%s">%s</label><input id="%s-%s" name="%s" %s value="%s"%s%s>%s'
                % (e(name), e(label[:3]), e(label), e(name), e(label[:3]), e(name), extra, e(mine.get(name, "")), attrs, chrome.field_attrs(errs, name), chrome.field_error(errs, name)))
    carer_sel = lambda mine, errs, kind: ('<label for="%s-carer">Carer</label><select id="%s-carer" name="carer" required%s><option value="">Choose...</option>%s</select>%s'
                                          % (kind, kind, chrome.field_attrs(errs, "carer"), _carer_options(st, mine.get("carer", "")), chrome.field_error(errs, "carer")))
    b += ('<section class="panel"><h2>Office entries</h2><p>These stay in this session only. Leave is paid only when the carer has a rate.</p>'
          f'<form class="card" method="post" action="/entry/leave">{csrf}<h3>Leave</h3>'
          + carer_sel(lv, le, "leave")
          + inp_("days", "Days", lv, le, 'inputmode="decimal"') + inp_("hours", "or hours", lv, le, 'inputmode="decimal"')
          + inp_("reason", "Reason", lv, le, 'maxlength="300" required')
          + ('<label for="leave-by">Approved by</label><input id="leave-by" name="approved_by" maxlength="300" required value="%s"%s>%s'
             % (e(_name_default(st, lv, "approved_by")), chrome.field_attrs(le, "approved_by"), chrome.field_error(le, "approved_by")))
          + f'<button type="submit">{icon("plus", 14)}Add leave</button></form>'
          f'<form class="card" method="post" action="/entry/rota_paid">{csrf}<h3>Carer paid by rota instead of bookings</h3>'
          + carer_sel(rp, re_, "rota")
          + inp_("shifts", "Shifts", rp, re_, 'inputmode="decimal" required') + inp_("hours_per_shift", "Hours per shift", rp, re_, 'inputmode="decimal" required')
          + inp_("hourly_rate", "Hourly rate (£)", rp, re_, 'inputmode="decimal" required') + inp_("on_call_days", "On-call days (optional)", rp, re_, 'inputmode="decimal"')
          + f'<button type="submit">{icon("plus", 14)}Add rota-paid carer</button></form></section>')
    for kind, (fname, _h, label) in ENTRY_FORMS.items():
        f = st.session_inputs / fname
        if f.exists():
            header, rows = read_raw(f)
            b += chrome.card("%s entries" % label, "<table><tr>%s</tr>%s</table>" % ("".join("<th>%s</th>" % e(c) for c in header),
                "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % e(r.get(hkey(c), "")) for c in header) for _n, r in rows)), "", "file-check")
    return page("Settings and rates", b, st)


def render_rate_forms(st: State, csrf: str, errors: Optional[List[str]] = None, kind_err: str = "", form: Optional[Dict[str, str]] = None) -> str:
    """Editable company rates and per-carer hourly rates for an upload run. Changes stay in memory and re-run the calculation.
    After a failed save the same page comes back with every typed value kept, the message beside the field at fault, and that field focused."""
    u, res, inp = st.upload, st.res, st.inp
    cm, cr = _mine(kind_err, "company", form), _mine(kind_err, "carer", form)
    ce, re_ = _errs_for(errors, kind_err, "company"), _errs_for(errors, kind_err, "carer")
    b = ('<section class="panel"><h2>Company rates</h2><p>A blank rate is "rate not set": its amounts stay blank. Any change is recorded '
         'with your name in the final review and the export.</p>'
         f'<form class="card" method="post" action="/settings/rates" data-rate-form>{csrf}<table><tr><th>Rate</th><th>Value</th><th>Source</th></tr>')
    for f, (label, unit) in rates_source.COMPANY_FIELDS.items():
        v, d = u["rates"].get(f), rates_source.COMPANY_DEFAULTS[f]
        src = (rates_source.PREFILL_NOTE if v == d else "Cleared: rate not set" if v is None else "Changed in this session (was £%s)" % d)
        shown = cm[f] if f in cm else ("" if v is None else v)
        b += ('<tr><td>%s (%s)</td><td><input name="%s" type="number" min="0" max="9999.99" step="0.01" value="%s" data-nav="rate" aria-label="%s"%s>%s</td><td>%s</td></tr>'
              % (e(label), e(unit), f, e(shown), e(label), chrome.field_attrs(ce, f), chrome.field_error(ce, f), e(src)))
    b += ('</table><label for="company-by">Changed by (your name)</label><input id="company-by" name="changed_by" maxlength="100" required data-nav="after" value="%s" autocomplete="name"%s>%s'
          '<button type="submit">%sSave rates and run the calculation again</button></form></section>'
          % (e(_name_default(st, cm, "changed_by")), chrome.field_attrs(ce, "changed_by"), chrome.field_error(ce, "changed_by"), icon("check", 14)))
    b += ('<section class="panel"><h2>Hourly rates per carer</h2>'
          f'<p>Source: {e(u["carer_source"])}. An uploaded rates file replaces the office rates file for the run. A carer with no rate shows "no rate" '
          'and their hours are left unpriced.</p>'
          f'<form class="card" method="post" action="/settings/carer-rates" data-rate-form>{csrf}<table><tr><th>Carer</th><th>Hourly rate (£)</th><th>Source</th></tr>')
    end = inp.period_end
    for key in sorted(res.carers, key=lambda k: res.names.get(k, k).casefold()):
        name = res.names.get(key, key)
        cur = [r for d, r in inp.rates.get(key, []) if d <= end]
        src = ("Changed in this session" if norm(name) in {norm(n) for n in u["carer_edits"]} else u["carer_source"].capitalize() if cur else "No rate")
        field = "rate_%s" % res.codes.get(key, "")
        shown = cr[field] if field in cr else (e(cur[-1]) if cur else "")
        b += ('<tr><td>%s</td><td><input name="%s" inputmode="decimal" value="%s" data-nav="rate" aria-label="Hourly rate for %s"%s>%s</td><td>%s</td></tr>'
              % (chrome.who(name), e(field), e(shown) if field in cr else shown, e(name), chrome.field_attrs(re_, field), chrome.field_error(re_, field), e(src)))
    b += ('</table><h3>Add a carer</h3><label for="new-name">Carer name (as in the bookings)</label><input id="new-name" name="new_name" maxlength="100" data-nav="add" value="%s"%s>%s'
          '<label for="new-rate">Hourly rate (£)</label><input id="new-rate" name="new_rate" inputmode="decimal" data-nav="add" value="%s"%s>%s'
          '<label for="carer-by">Changed by (your name)</label><input id="carer-by" name="changed_by" maxlength="100" required data-nav="after" value="%s" autocomplete="name"%s>%s'
          '<button type="submit">%sSave rates and run the calculation again</button></form></section>'
          % (e(cr.get("new_name", "")), chrome.field_attrs(re_, "new_name"), chrome.field_error(re_, "new_name"),
             e(cr.get("new_rate", "")), chrome.field_attrs(re_, "new_rate"), chrome.field_error(re_, "new_rate"),
             e(_name_default(st, cr, "changed_by")), chrome.field_attrs(re_, "changed_by"), chrome.field_error(re_, "changed_by"), icon("check", 14)))
    if u["rate_log"]:
        b += chrome.card("Rate changes in this draft", '<table><tr><th>Rate</th><th>Was</th><th>Now</th><th>By</th><th>When</th></tr>%s</table>'
                         % "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
                             e(x["what"]), e("not set" if x["old"] is None else x["old"]), e("not set" if x["new"] is None else x["new"]), e(x["by"]), e(x["at"]))
                             for x in u["rate_log"]), "", "file-check")
    return b


def remember_name(st: State, raw: str) -> None:
    """Keep the last name given in this session so the next form can pre-fill it (memory only)."""
    name = " ".join(str(raw or "").split())[:100]
    if name:
        st.reviewer = name


def validate_rate_edit(kind: str, form: Dict[str, str], st: State):
    """Returns (changes, errors). changes: company -> {field: Decimal|None}; carer -> {name: Decimal|None}. Never echoes input."""
    errs: List[str] = []
    u = st.upload
    ok = lambda raw: re.fullmatch(r"\d{1,4}(?:\.\d{1,2})?", raw) is not None
    changes: dict = {}
    if kind == "company":
        for f, (label, _u) in rates_source.COMPANY_FIELDS.items():
            raw = form.get(f, "").strip()
            if raw and not ok(raw):
                errs.append(Err("%s must be a rate from 0 to 9999.99." % label, f))
                continue
            new = Decimal(raw) if raw else None
            if new != u["rates"].get(f):
                changes[f] = new
    else:
        end = st.inp.period_end
        for key, code in st.res.codes.items():
            if "rate_" + code not in form:
                continue
            name = st.res.names.get(key, key)
            cur = [r for d, r in st.inp.rates.get(key, []) if d <= end]
            raw = form.get("rate_" + code, "").strip()
            if raw and not ok(raw):
                errs.append(Err("The hourly rate for a carer must be from 0 to 9999.99.", "rate_" + code))
                continue
            new = Decimal(raw) if raw else None
            if new != (cur[-1] if cur else None):
                changes[name] = new
        nn, nr = clean(form.get("new_name", "")), form.get("new_rate", "").strip()
        if nn or nr:
            if not nn or not ok(nr):
                errs.append(Err("To add a carer, give a name and an hourly rate from 0 to 9999.99.", "new_name" if not nn else "new_rate"))
            else:
                changes[nn] = Decimal(nr)
    if changes and not clean(form.get("changed_by", "")):
        errs.append(Err("Enter your name in 'Changed by' so the draft records who changed the rates.", "changed_by"))
    if not changes and not errs:
        errs.append("No rate was changed.")
    return changes, errs


def render_validate(st: State) -> str:
    inp, res = st.inp, st.res
    c = st.clockings or {}
    items = [("Bookings", "%d rows read from %d file(s); %d are in the pay period." % (inp.booking_rows_read, inp.booking_files, res.bookings_in_period)),
             ("Mileage report", "%d carer row(s) read." % len(inp.mileage) if inp.has_mileage_report else "Not supplied."),
             ("Hourly rates", "%d carer(s) have a rate." % len(inp.rates))]
    if c:
        items.append(("Visit Times", "%d visit(s) checked; %d with no clocking, %d without a check-in, %d without a check-out, %d checked out far from the booked finish; "
                      "%d export row(s) matched no booking." % (c["visits_checked"], c["no_row"], c["no_check_in"], c["no_check_out"], c["far_from_booked"], c["unmatched_rows"])))
    if st.plan is not None and st.plan.have_journal:
        es = st.plan.evidence_stats
        items.append(("Client Journal", "%d note entries read." % es.get("journal_note_entries", 0)))
    elif st.upload is not None:
        items.append(("Client Journal", "Not supplied: passenger suggestions use fewer visits that day, then pair history."))
    items.append(("Locations", st.location_source or "Not used."))
    b = _error_box(st) + chrome.card("What was read", '<table><tr><th>Export</th><th>Result</th></tr>%s</table>' % "".join(
        "<tr><td>%s</td><td>%s</td></tr>" % (e(k), e(v)) for k, v in items), "", "file-check")
    b += '<p>Items that need a decision are listed under <a href="/review">Review carers and exceptions</a>.</p>'
    return page("Validate", b, st)


def render_export(st: State, csrf: str, error: str = "") -> str:
    info = finalise.classify(st)
    b = _error_box(st) + ('<div class="msg err">%s</div>' % e(error) if error else "")
    b += '<section class="panel"><h2>%sDownload for the office</h2><p><strong>%s</strong></p>' % (icon("download", 18) + " ", e(finalise.status_label(st, info)))
    b += ('<p>The download is a zip of CSV files (open them in Excel) made in memory and saved by your browser. Nothing is written by the tool, paid or sent anywhere. '
          'It lists totals per carer, every pay line, the open items and the recorded approvals.</p>')
    if info["errors"]:
        b += '<p class="flow-warning">Export is blocked until the %d item(s) marked Must fix are resolved. <a href="/final">See them →</a></p>' % len(info["errors"])
    else:
        n = len(finalise.unchecked_warnings(st, info))
        b += '<form method="post" action="/export">%s' % csrf
        if n:
            b += ('<p class="flow-warning">%s not checked yet. <a href="/review">Check them on the review page →</a></p>'
                  '<label><input type="checkbox" name="ack" value="yes" required> Export anyway with %s unchecked.</label>'
                  '<input type="hidden" name="ack_count" value="%d">' % (finalise.plural(n, "warning is", "warnings are"), finalise.plural(n, "warning"), n))
        elif info["warnings"]:
            b += '<p class="muted">All %s have been checked.</p>' % finalise.plural(len(info["warnings"]), "warning")
        b += '<button type="submit">%sDownload %s</button></form>' % (icon("download", 14), "draft (zip of CSV files)" if info["pending"] else "zip of CSV files")
    b += '</section>'
    return page("Export", b, st)


def _error_box(st: State) -> str:
    return '<div class="msg err">%s</div>' % e(st.error) if st.error else ""


def _csrf(h) -> str:
    return '<input type="hidden" name="csrf" value="%s">' % e(h.server.csrf)


def gbp(v: Decimal) -> str:
    return "£" + format(v, ",.2f")


def gbp_text(amount: Decimal, unset: int, lines: int) -> str:
    """Money for a carer row: never turns an unset rate into £0.00."""
    if not unset:
        return gbp(amount)
    if unset >= lines:
        return "rate not set"
    return "%s + rate not set" % gbp(amount)


def _carer_overview(st: State, info: dict) -> List[dict]:
    """One row per carer for the overview: hours, miles (ours, CareLineLive, difference), amount and a status."""
    ck = finalise.checked_map(st)
    status = finalise.carer_status(st, info)
    open_n: Dict[str, int] = {}
    done_n: Dict[str, int] = {}
    for key, title, detail in info["warnings"]:
        if key:
            bucket = done_n if finalise.item_id(key, title, detail) in ck else open_n
            bucket[key] = bucket.get(key, 0) + 1
    out = []
    for r in finalise.carer_rows(st):
        key = r["key"]
        _booked, payable, _paid = st.res.cll.get(key, (None, None, None))
        cll = payable if payable is not None else _booked
        ours = r["miles"]
        if status.get(key) == "must":
            tone, label = "bad", "Must fix"
        elif r["no_rate"]:
            tone, label = "bad", "Rate missing"
        elif open_n.get(key):
            tone, label = "warn", finalise.plural(open_n[key], "warning")
        elif done_n.get(key):
            tone, label = "ok", "Checked"
        else:
            tone, label = "ok", "No issues"
        out.append(dict(r, ours=ours, cll=cll, diff=None if cll is None else ours - cll, tone=tone, label=label,
                        attention=tone in ("bad", "warn"), unset=r["no_rate"]))
    return out


def render_overview(st: State, csrf: str, q: Optional[dict] = None) -> str:
    res, inp = st.res, st.inp
    a = st.a
    q = q or {}
    tot: "OrderedDict[str, list]" = OrderedDict()
    for l in res.lines:
        t = tot.setdefault(l.bucket, [ZERO, ZERO, 0, 0])
        t[0] += l.quantity
        t[1] += l.amount or ZERO
        t[2] += l.amount is None
        t[3] += 1
    allsum = sum((t[1] for t in tot.values()), ZERO)
    biggest = max([abs(t[1]) for t in tot.values()] or [ZERO]) or Decimal(1)
    any_unset = any(t[2] for t in tot.values())
    info = finalise.classify(st)
    rows = _carer_overview(st, info)
    ready = finalise.readiness(st, info)
    b = _error_box(st)
    total_label = "Known amounts" if any(line.amount is None for line in res.lines) else "Draft total"
    unpriced = sum(1 for r in rows if r["unset"])
    hours = sum((r["hours"] for r in rows), ZERO)
    miles = sum((r["ours"] for r in rows), ZERO)
    known = [r for r in rows if r["diff"] is not None]
    if known:
        d = sum((r["diff"] for r in known), ZERO)
        mfoot = '<span class="%s">%s%s</span> vs CareLineLive%s' % ("neg dn" if d < 0 else "pos", "+" if d > 0 else "−" if d < 0 else "", format(abs(d), ",.2f"),
                                                                   "" if inp.settings.pay_home_legs else " (home journeys excluded)")
    else:
        mfoot = "No CareLineLive mileage to compare"
    n_must = len(info["errors"])
    n_check = n_must + ready["unchecked"]
    b += ('<div class="stats">'
          + chrome.stat_card("pound-sterling", "Known pay" if any_unset else "Draft pay", gbp(allsum),
                             ("%s unpriced" % finalise.plural(unpriced, "carer")) if unpriced else "Every carer has a rate")
          + chrome.stat_card("clock", "Paid hours", format(hours, ",.2f"), "From %s in this period" % finalise.plural(res.bookings_in_period, "booking"))
          + chrome.stat_card("route", "Paid miles", format(miles, ",.2f"), mfoot, "info", foot_html=True)
          + chrome.stat_card("triangle-alert", "To check", str(n_check), "%d must fix · %s" % (n_must, finalise.plural(ready["unchecked"], "warning")),
                             "warn", href="/review")
          + "</div>")
    # miles per carer, ours against CareLineLive
    top = sorted(rows, key=lambda r: max(r["ours"], r["cll"] or ZERO), reverse=True)[:8]
    scale = max([max(r["ours"], r["cll"] or ZERO) for r in top] or [ZERO]) or Decimal(1)
    pct = lambda v: max(1.0, min(100.0, float(v / scale) * 100))
    bars = ""
    for r in top:
        bars += ('<div class="bar"><span class="lbl" title="%s">%s</span>%s'
                 '<span class="v">%s</span></div>' % (
                     e(r["name"]), e(r["name"]), chrome.bar_pair(pct(r["ours"]), pct(r["cll"]) if r["cll"] is not None else None),
                     e("%s / %s" % (format(r["ours"], ".1f"), format(r["cll"], ".1f")) if r["cll"] is not None else format(r["ours"], ".1f"))))
    miles_card = chrome.card("Miles per carer", ('<div class="bars">%s</div>' % bars) if bars else '<p class="bar-note muted">No carers in this period.</p>',
                             '<div class="legend"><span class="a">Our calculation</span><span class="b">CareLineLive</span></div>', "route")
    checks = ""
    for tone, text, href in ready["checks"]:
        label, _sep, rest = text.partition(" (")
        glyph = {"ok": "circle-check", "warn": "triangle-alert", "bad": "circle-x"}[tone]
        checks += '<li class="%s">%s<a href="%s">%s</a><small class="muted">%s</small></li>' % (
            tone, icon(glyph, 17), e(href), e(label), e(rest.rstrip(")")))
    done = sum(1 for t, _l, _h in ready["checks"] if t == "ok")
    total = len(ready["checks"])
    ready_card = chrome.card("Ready to export?", '<div class="ready-body">%s<ul class="chk-list">%s</ul></div>' % (chrome.progress(done, total), checks),
                             '<span class="muted">%d of %d done</span>' % (done, total), "list-checks")
    b += '<div class="grid2">%s%s</div>' % (miles_card, ready_card)
    pnote = [x for x in finalise.period_summary(st) if x.startswith(("Non-standard", "Warning"))]
    if pnote:
        b += '<div class="msg err"><strong>Non-standard pay period.</strong> %s</div>' % " ".join(e(x) for x in pnote)
    # carers table with tabs
    tab = (q.get("tab") or ["all"])[0]
    tab = tab if tab in ("all", "attention", "checked") else "all"
    n_att = sum(1 for r in rows if r["attention"])
    shown = [r for r in rows if tab == "all" or (tab == "attention") == r["attention"]]
    tabs = '<div class="tabs" role="tablist">%s</div>' % "".join(
        '<a href="%s"%s>%s %d</a>' % (href, ' class="on" aria-current="page"' if tab == key else "", label, n)
        for key, href, label, n in (("all", "/", "All", len(rows)), ("attention", "/?tab=attention", "Needs attention", n_att),
                                    ("checked", "/?tab=checked", "Checked", len(rows) - n_att)))
    trs = ""
    for r in shown:
        diff = "" if r["diff"] is None else ("+" if r["diff"] > 0 else "−" if r["diff"] < 0 else "") + format(abs(r["diff"]), ".2f")
        trs += ('<tr><td>%s</td><td>%s</td><td class="n">%s</td><td class="n">%s</td><td class="n muted">%s</td><td class="n %s">%s</td>'
                '<td class="n"><b>%s</b></td><td class="act"><a href="/carer/%s" aria-label="Open %s">%s</a></td></tr>' % (
                    chrome.who(r["name"], "/carer/" + r["code"]), chrome.pill(r["tone"], r["label"]), e(format(r["hours"], ",.2f")),
                    e(format(r["ours"], ",.2f")), e("" if r["cll"] is None else format(r["cll"], ",.2f")),
                    "neg" if r["diff"] is not None and r["diff"] < 0 else "", e(diff),
                    e(gbp_text(r["total"], r["unset"], r["lines"])), e(r["code"]), e(r["name"]), icon("ellipsis", 18)))
    table = ('<table><thead><tr><th>Carer</th><th>Status</th><th class="n">Hours</th><th class="n">Miles (ours)</th><th class="n">CareLineLive</th>'
             '<th class="n">Difference</th><th class="n">Amount</th><th></th></tr></thead><tbody>%s</tbody></table>' % trs) if shown else '<p class="bar-note muted">No carers in this list.</p>'
    b += chrome.card("Carers", table, tabs, "users")
    b += ('<form class="refresh" method="post" action="/run">%s<span>%s – %s</span><span class="muted">Run %d · %d bookings</span>'
          '<button type="submit" class="secondary">%sRun the calculation again</button></form>'
          % (csrf, inp.period_start.strftime("%d %b %Y"), inp.period_end.strftime("%d %b %Y"), st.runs, res.bookings_in_period, icon("rotate-cw", 14)))
    b += '<details class="panel"><summary>Input files and calculation details</summary>'
    if st.plan is not None:
        b += "<h2>Engine</h2><pre>%s</pre>" % e(planner.summary(st.plan))
    b += "<h2>Input files</h2><ul>"
    labels = {"bookings": "Bookings export", "journal": "Client Journal", "rates": "Office rates file", "mileage_report": "Mileage report",
              "visit_times": "Visit Times export", "hours_adjustments": "Hours adjustments entered here", "mileage_adjustments": "Mileage adjustments entered here",
              "extra_mileage": "Extra mileage entered here", "leave": "Leave entered here", "rota_paid": "Rota-paid carers entered here",
              "actions": "Recorded changes", "decisions": "Approvals"}
    for name, p in st.paths.items():
        if st.upload is not None:
            b += "<li>%s%s</li>" % (e(labels.get(name, name)), (": %d file(s)" % len(p)) if isinstance(p, list) else "")
        elif name in ("bookings", "journal"):
            for bp in p:
                b += "<li>%s: %s</li>" % (e(name), e(getattr(bp, "name", None) or Path(bp).name))
        else:
            b += "<li>%s: %s</li>" % (e(name), e(p.name))
    if a.final:
        b += "<li>final sheet: %s</li>" % e(Path(a.final).name)
    b += "</ul>"
    b += ("<h2>Bookings</h2><p>%d rows read from %d file(s); in period %d; cancelled included %d, excluded %d; "
          "conflicting duplicate BookingIds %d.</p>"
          % (inp.booking_rows_read, inp.booking_files, res.bookings_in_period, res.cancelled_included,
             res.cancelled_excluded, inp.conflicts))
    b += "</details>"
    brk = "<table><tr><th>Pay category</th><th class=\"n\">Quantity</th><th class=\"n\">Amount (GBP)</th><th></th></tr>"
    for name, (qty, amt, unset, nlines) in tot.items():
        w = max(0.0, float(abs(amt) / biggest) * 100)
        brk += ('<tr><td>%s</td><td class="n">%s</td><td class="n">%s</td><td><svg class="share" viewBox="0 0 100 10" '
                'preserveAspectRatio="none" role="img" aria-label="%s"><rect width="%.1f" height="10"></rect></svg></td></tr>'
                % (e(name.replace("_", " ").capitalize()), e(qty), e(amount_text(amt, unset, nlines)), e("%s share of the largest bucket" % name), w))
    brk += '<tr><th>%s</th><th></th><th class="n">%s</th><th></th></tr></table>' % (total_label, d2(allsum) + (" (some amounts not set)" if any_unset else ""))
    b += chrome.card("Pay breakdown", brk, "", "wallet")
    if a.final:
        per: "OrderedDict[str, list]" = OrderedDict()
        for r in sorted((r for r in st.cmp_rows if not r.review), key=lambda r: r.field):
            c = per.setdefault(r.field, [0, 0])
            c[1] += 1
            c[0] += 1 if r.ok else 0
        cm = "<table><tr><th>Field</th><th class=\"n\">Matched</th><th class=\"n\">Compared</th></tr>"
        for f, (ok, n) in per.items():
            cm += '<tr class="%s"><td>%s</td><td class="n">%d</td><td class="n">%d</td></tr>' % ("" if ok == n else "bad", e(f), ok, n)
        cm += "</table><p class=\"muted bar-note\">Compare review items: %d (listed on the review page).</p>" % len(st.cmp_review)
        b += chrome.card("Compare with the final sheet", cm, "", "file-check")
    heading = ("%s payroll" % inp.period_end.strftime("%B %Y")) if is_standard(inp.period_start, inp.period_end) else "Payroll for %s" % period_text(inp.period_start, inp.period_end)
    return page("Overview", b, st, heading=heading)


def _carer_flags(st: State) -> Tuple[set, set]:
    bad = {r.code for r in st.cmp_rows if not r.review and not r.ok}
    warn = {st.res.codes[k] for k, _i in review_bookings.issues(st) if k and k in st.res.codes}
    warn |= {c for c, _i, _d in st.cmp_review}
    warn |= {st.res.codes[k] for k in review_bookings.affected(st) if k in st.res.codes}
    return bad, warn


def render_carers(st: State, q: Optional[dict] = None) -> str:
    res = st.res
    bad, warn = _carer_flags(st)
    hdr = [("Name", ""), ("Code", ""), ("Base h", "n"), ("Waking h", "n"), ("Sleep-ins", "n"), ("Leave h", "n"),
           ("Miles", "n"), ("Extra miles", "n"), ("Total GBP", "n")]
    start = ((q or {}).get("q") or [""])[0][:100]
    search = ('<div class="search">%s<input id="search" type="search" aria-label="Find a carer" placeholder="Search by name or code" '
              'autocomplete="off" value="%s"></div>' % (icon("search", 18), e(start)))
    b = ('<div class="filters"><label><input id="flagged" type="checkbox"> Needs attention</label><output id="count"></output></div>'
         '<p class="muted">Red: a compare mismatch. Amber: a review item. Click a heading to sort, a row to open the carer. '
         'Base h includes rota-paid hours.</p><table data-sortable><thead><tr>')
    b += "".join('<th data-sort class="%s"><button type="button">%s</button></th>' % (c, e(t)) for t, c in hdr)
    b += "</tr></thead><tbody>"
    for key in sorted(res.codes, key=lambda k: res.codes[k]):
        code, t = res.codes[key], st.carer_totals(key)
        cls = "bad" if code in bad else ("warn" if code in warn else "")
        name = res.names.get(key, key)
        b += '<tr class="%s" data-href="/carer/%s">' % (cls, e(code))
        b += '<td data-v="%s">%s</td><td data-v="%s">%s</td>' % (e(name.casefold()), chrome.who(name, "/carer/" + code), e(code), e(code))
        for f in ("base", "waking", "sleep", "leave", "miles", "extra"):
            b += '<td class="n" data-v="%s">%s</td>' % (t[f], e(t[f]))
        b += '<td class="n" data-v="%s">%s</td></tr>' % (t["total"], e(amount_text(t["total"], t["unset"], t["lines"])))
    return page("Carers", b + "</tbody></table>", st, search=search)


def _raw_for_carer(st: State, kind: str, key: str) -> List[Tuple[int, Dict[str, str]]]:
    if st.adj_dir is None:
        return []
    path = _form_path(st, kind)
    if not path.exists():
        return []
    return [(n, r) for n, r in read_raw(path)[1] if st.inp.resolver.key(r.get("carer", "")) == key]


def _form_path(st: State, kind: str) -> Path:
    return st.adj_dir / FORMS[kind][0]


def render_carer(st: State, code: str) -> Optional[str]:
    key = st.by_code.get(code)
    if key is None:
        return None
    res = st.res
    name = res.names.get(key, key)
    lines = [l for l in res.lines if l.key == key]
    t = st.carer_totals(key)
    amount_label = "Known amounts" if any(line.amount is None for line in lines) else "Draft total"
    hours = t["base"] + t["waking"] + t["leave"]
    b = ('<div class="stats">'
         + chrome.stat_card("pound-sterling", amount_label, "£" + d2(t["total"]), ("Rate not set on %d line(s)" % t["unset"]) if t["unset"] else "Every line has a rate")
         + chrome.stat_card("clock", "Paid hours", format(hours, ",.2f"), "Includes leave and waking nights")
         + chrome.stat_card("route", "Paid miles", format(t["miles"] + t["extra"], ",.2f"), "Includes extra authorised miles", "info")
         + chrome.stat_card("user", "Sleep-ins", str(t["sleep"]), "Nights in this period", "warn") + "</div>")
    b += render_carer_days(st, key, code)
    b += "<h2>Pay lines</h2>"
    if lines:
        b += "<table><tr><th>Pay category</th><th class=\"n\">Quantity</th><th>Unit</th><th class=\"n\">Rate</th><th class=\"n\">Amount</th><th>Notes / source</th></tr>"
        for l in sorted(lines, key=lambda l: l.bucket):
            b += '<tr><td>%s</td><td class="n">%s</td><td>%s</td><td class="n">%s</td><td class="n">%s</td><td>%s</td></tr>' % (
                e(l.bucket), e(l.quantity), e(l.unit), e(_num(l.rate)), e(d2(l.amount) if l.amount is not None else "no rate"), e(l.notes))
        b += "</table>"
    else:
        b += "<p>No pay lines.</p>"
    b += "<h2>Review items</h2>"
    if key in review_bookings.affected(st):
        b += '<p class="flow-warning">Some visits are missing travel information. <a href="/review">Check affected bookings →</a></p>'

    mine = [i for k, i in review_bookings.issues(st) if k == key]
    cmine = [(i, d) for c, i, d in st.cmp_review if c == code]
    if mine or cmine:
        b += "<table><tr><th>Item</th><th>Detail</th></tr>"
        for issue in mine:
            title, explanation = review_bookings.explain(st, key, issue)
            b += "<tr><td>%s</td><td>%s</td></tr>" % (e(title), review_bookings.rich(st, issue, explanation, "c%d" % len(b)))
        b += "".join("<tr><td>%s (compare)</td><td>%s</td></tr>" % (e(i), e(d)) for i, d in cmine)
        b += "</table>"
    elif key not in review_bookings.affected(st):
        b += "<p>None.</p>"
    if st.a.final:
        b += "<h2>Compare: replay vs final sheet</h2>"
        rows = sorted((r for r in st.cmp_rows if r.code == code), key=lambda r: r.field)
        if rows:
            b += "<table><tr><th>Field</th><th class=\"n\">Replay</th><th class=\"n\">Final</th><th>Result</th><th>Note</th></tr>"
            for r in rows:
                res_t, cls = ("review", "") if r.review else (("match", "ok") if r.ok else ("mismatch", "no"))
                b += '<tr class="%s"><td>%s</td><td class="n">%s</td><td class="n">%s</td><td class="%s">%s</td><td>%s</td></tr>' % (
                    "" if r.ok or r.review else "bad", e(r.field), e(_num(r.replay)), e(_num(r.final)), cls, res_t, e(r.note))
            b += "</table>"
        else:
            b += "<p>No compare rows for this carer.</p>"
    b += "<h2>Adjustments</h2>"
    any_adj = False
    for kind, (fname, _h, label) in FORMS.items():
        rows = _raw_for_carer(st, kind, key)
        if rows:
            any_adj = True
            cols = [c for c in read_raw(_form_path(st, kind))[0]]
            b += "<h3>%s (%s)</h3><table><tr><th>Row</th>%s</tr>" % (e(label), e(fname), "".join("<th>%s</th>" % e(c) for c in cols))
            for n, r in rows:
                b += "<tr><td>%d</td>%s</tr>" % (n, "".join("<td>%s</td>" % e(r.get(hkey(c), "")) for c in cols))
            b += "</table>"
    if not any_adj:
        b += "<p>None.</p>"
    b += '<p><a href="/adjustments?carer=%s">Add an adjustment for this carer</a></p>' % e(code)
    return page(name, b, st, "Carers", head_extra=chrome.btn("All carers", "/carers", "ghost", "chevron-left"))


def _pill(tone: str, text: str) -> str:
    return chrome.pill(tone, text)


SEVERITY = {"must": ("bad", "Must fix"), "warn": ("warn", "Warning"), "info": ("info", "Info"), "ok": ("ok", "OK")}


def _summary(text: str) -> str:
    """One line: the first sentence."""
    first = text.split(". ")[0].rstrip(".")
    return first + "."


def _long(text: str) -> bool:
    return _summary(text) != text.rstrip(".") + "." or len(text) > 140


def render_review(st: State, csrf: str = "", q: Optional[dict] = None, notice: str = "", err_id: str = "") -> str:
    """Review items grouped by carer. A warning can be marked as checked (in memory); that is the same check the final review and export use."""
    q = q or {}
    res = st.res
    show_checked = bool(q.get("show"))
    info = finalise.classify(st)
    ck = finalise.checked_map(st)
    checks_html, notes_html = review_bookings.sections(st)
    entries = []  # (key, Issue, title, explanation, id, severity)
    for k, i in review_bookings.issues(st):
        title, explanation = review_bookings.explain(st, k, i)
        sev = "must" if i.item in finalise.BLOCKING else "warn"
        entries.append((k, i, title, explanation, finalise.item_id(k, i.item, i.detail), sev))
    known_ids = {x[4] for x in entries}
    general = [(w[1], w[1], finalise.tidy(w[2]), finalise.item_id(*w)) for w in info["warnings"] if finalise.item_id(*w) not in known_ids]
    n_must = sum(1 for x in entries if x[5] == "must")
    n_warn = sum(1 for x in entries if x[5] == "warn") + len(general)
    n_info = len([r for r, ids in review_bookings.excluded(st).items() if ids and r == review_bookings.EXPECTED]) + len(st.cmp_review)
    types = sorted({x[2] for x in entries} | {g[1] for g in general})
    reviewer = getattr(st, "reviewer", "")

    def check_form(iid: str, checked: bool) -> str:
        if checked:
            c = ck[iid]
            return ('<form class="inline" method="post" action="/review/check">%s<input type="hidden" name="id" value="%s">'
                    '<input type="hidden" name="action" value="uncheck"><span class="muted">Checked by %s, %s</span> '
                    '<button type="submit" class="secondary">Undo</button></form>' % (csrf, e(iid), e(c["by"]), e(c["at"])))
        bad_name = err_id == iid
        name = ('<input type="hidden" name="reviewer" value="%s">' % e(reviewer) if reviewer else
                '<label class="inline-label">Your name <input name="reviewer" maxlength="100" required%s></label>%s'
                % (' aria-invalid="true" autofocus aria-describedby="err-reviewer"' if bad_name else "",
                   '<p class="field-err" id="err-reviewer" role="alert">Enter your name so the check is recorded against someone.</p>' if bad_name else ""))
        return ('<form class="inline check-form" method="post" action="/review/check">%s<input type="hidden" name="id" value="%s">'
                '<input type="hidden" name="action" value="check">%s<button type="submit">Mark as checked</button></form>' % (csrf, e(iid), name))

    def item_row(key, item, title, summary, iid, sev, body_html, code):
        is_ck = sev == "warn" and iid in ck
        if is_ck and not show_checked:
            return ""
        tone, label = SEVERITY[sev]
        top = ('<summary>%s <strong>%s</strong> <span class="item-sum">%s</span>%s</summary>'
               % (_pill(tone, label), e(title[:1].upper() + title[1:]), e(summary), " " + _pill("ok", "Checked") if is_ck else ""))
        if sev == "must":
            foot = '<p class="fix"><strong>How to fix:</strong> <a href="%s">Open the page that fixes this →</a> The export stays blocked until it is fixed.</p>' % e(finalise.fix_link(item, key, code))
        else:
            foot = '<div class="check-row">%s</div>' % check_form(iid, is_ck)
        return ('<details class="item" id="i-%s" data-type="%s" data-sev="%s"%s>%s<div class="item-body">%s%s</div></details>'
                % (e(iid), e(title), sev, " data-checked" if is_ck else "", top, body_html, foot))

    cards, quiet = [], []
    by_carer: Dict[str, list] = {}
    loose = []
    for x in entries:
        (by_carer.setdefault(x[0], []) if x[0] in res.carers else loose).append(x)
    status = finalise.carer_status(st, info)
    for key in sorted(res.carers, key=lambda k: res.names.get(k, k).casefold()):
        code, name = res.codes.get(key, ""), res.names.get(key, key)
        t = (st.carer_totals(key) if hasattr(st, "carer_totals") else
             {"base": ZERO, "waking": ZERO, "leave": ZERO, "miles": ZERO, "extra": ZERO, "total": ZERO, "unset": 0, "lines": 0}) if by_carer.get(key) else None
        rows = "".join(item_row(key, i.item, title, _summary(finalise.tidy(expl.split(" Visits: ")[0])), iid, sev,
                                review_bookings.rich(st, i, finalise.tidy(expl), "u-" + iid, show_text=_long(finalise.tidy(expl.split(" Visits: ")[0]))), code)
                       for _k, i, title, expl, iid, sev in by_carer.get(key, []))
        stat = status.get(key, "ok")
        tone = {"must": "bad", "warn": "warn", "ok": "ok"}[stat]
        label = {"must": "Must fix", "warn": "Warning", "ok": "OK"}[stat]
        if not by_carer.get(key):
            quiet.append('<li><a href="/carer/%s">%s</a> %s</li>' % (e(code), e(name), _pill("ok", "OK")))
            continue
        cards.append(
            '<section class="panel carer-card" data-carer="%s" data-status="%s"><header><h2><a href="/carer/%s">%s</a></h2>%s'
            '<span class="carer-figs">%s h · %s mi · %s</span></header>%s</section>'
            % (e(name.casefold()), stat, e(code), e(name), _pill(tone, label), e(t["base"] + t["waking"] + t["leave"]),
               e("%.2f" % (t["miles"] + t["extra"])), e(amount_text(t["total"], t["unset"], t["lines"])), rows or '<p class="muted">All checked.</p>'))
    gen_rows = ""
    for _k, i, title, expl, iid, sev in loose:
        gen_rows += item_row(None, i.item, title, _summary(finalise.tidy(expl.split(" Visits: ")[0])), iid, sev,
                             review_bookings.rich(st, i, finalise.tidy(expl), "u-" + iid, show_text=_long(finalise.tidy(expl.split(" Visits: ")[0]))), "")
    for item, title, summary, iid in general:
        body = ""
        effect, todo = review_bookings.guidance(item)
        body += "<p><em>Effect on pay:</em> %s</p><p><em>What to do:</em> %s</p>" % (e(effect), e(todo))
        gen_rows += item_row(None, item, title, summary, iid, "warn", body, "")
    if gen_rows or checks_html:
        cards.insert(0, '<section class="panel carer-card" data-carer="all bookings" data-status="warn"><header><h2>Not tied to one carer</h2>%s'
                        '<span class="carer-figs">Bookings and journeys</span></header>%s%s</section>'
                     % (_pill("warn", "Warning"), gen_rows,
                        '<details class="item"><summary>%s <strong>Show the bookings behind these</strong></summary><div class="item-body">%s</div></details>' % (_pill("info", "Info"), checks_html) if checks_html else ""))
    b = _error_box(st)
    if notice:
        b += '<div class="msg err">%s</div>' % e(notice)
    chips = ('<div class="tally"><span class="bad">%s<strong>%d</strong> Must fix</span><span class="warn">%s<strong>%d</strong> Warnings</span>'
             '<span class="info">%s<strong>%d</strong> Info</span><span class="ok">%s<strong>%d</strong> Checked</span></div>'
             % (icon("circle-x", 16), n_must, icon("triangle-alert", 16), n_warn - len([1 for x in entries if x[5] == "warn" and x[4] in ck]), icon("info", 16), n_info,
                icon("circle-check", 16), len([1 for w in info["warnings"] if finalise.item_id(*w) in ck])))
    b += chips
    b += ('<div class="filters" id="review-filters"><label for="review-type">Type</label><select id="review-type"><option value="">All types</option>%s</select>'
          '<a class="toggle" href="%s">%s</a></div>'
          % ("".join('<option>%s</option>' % e(t_) for t_ in types), "/review" if show_checked else "/review?show=checked",
             "Hide checked" if show_checked else "Show checked"))
    if not (n_must or n_warn or n_info):
        b += "<p>No outstanding flags.</p>"
    b += "".join(cards)
    if quiet:
        b += '<details class="panel"><summary>No issues (%d)</summary><ul class="quiet">%s</ul></details>' % (len(quiet), "".join(quiet))
    if notes_html:
        b += '<details class="panel" id="routine"><summary>Information: bookings excluded by mileage settings</summary>%s</details>' % notes_html
    if st.cmp_review:
        cg: "OrderedDict[str, list]" = OrderedDict()
        for c, i, d in sorted(st.cmp_review, key=lambda t: (t[1], t[0])):
            cg.setdefault(i, []).append((c, d))
        b += "<h2>Compare review items</h2>"
        for item, items in cg.items():
            b += "<h3>%s (%d)</h3><table><tr><th>Carer</th><th>Detail</th></tr>" % (e(item), len(items))
            for c, d in items:
                k = st.by_code.get(c)
                who = "<a href=\"/carer/%s\">%s</a>" % (e(c), e(res.names.get(k, c))) if k else e(c)
                b += "<tr><td>%s</td><td>%s</td></tr>" % (who, e(d))
            b += "</table>"
    search = ('<div class="search">%s<input type="search" id="review-carer" placeholder="Filter by carer" aria-label="Filter by carer" autocomplete="off"></div>'
              % icon("search", 18))
    return page("Review carers and exceptions", b, st, search=search)


def _carer_options(st: State, selected: str = "") -> str:
    items = sorted(((st.res.names.get(k, k), c) for k, c in st.res.codes.items()), key=lambda t: t[0].casefold())
    return "".join('<option value="%s"%s>%s (%s)</option>' % (e(c), " selected" if c == selected else "", e(n), e(c)) for n, c in items)


def render_adjustments(st: State, csrf: str, selected: str = "", errors: Optional[List[str]] = None,
                       kind_err: str = "", form: Optional[Dict[str, str]] = None, notice: str = "") -> str:
    res, inp = st.res, st.inp
    form = form or {}
    b = _error_box(st)
    if notice:
        b += '<div class="msg okay">%s</div>' % e(notice)
    if st.adj_dir is None:
        b += ('<div class="msg err">Adjustments are off: they need --period-dir inside this repository and git-ignored, '
              'and the input files must be the standard names in it.</div>')
    b += ("<p>New rows are appended to local CSV files. " if st.file_mode else
          "<p>New rows stay in this session. Input files remain unchanged. ")
    b += "Use dates from %s to %s.</p>" % (e(inp.period_start.isoformat()), e(inp.period_end.isoformat()))
    for kind, (fname, header, label) in FORMS.items():
        mine = form if kind_err == kind else {}
        b += "<h2>%s%s</h2>" % (e(label), "" if st.upload is not None else " <span class=\"muted\">%s</span>" % e(fname))
        if kind_err == kind and errors:
            b += '<div class="msg err" role="alert"><ul>%s</ul><p>Nothing was saved.</p></div>' % "".join("<li>%s</li>" % e(x) for x in errors)
        if st.adj_dir is not None:
            sel = mine.get("carer", selected)
            errs = errors if kind_err == kind else []
            fa, fe = (lambda n: chrome.field_attrs(errs, n)), (lambda n: chrome.field_error(errs, n))
            f = '<form class="card" method="post" action="/adjust/%s">%s' % (kind, csrf)
            f += ('<label for="%s-carer">Carer</label><select id="%s-carer" name="carer" required%s><option value="">Choose...</option>%s</select>%s'
                  % (kind, kind, fa("carer"), _carer_options(st, sel), fe("carer")))
            f += ('<label for="%s-date">Date%s</label><input id="%s-date" type="date" name="date" min="%s" max="%s" value="%s"%s%s>%s'
                  % (kind, " (optional)" if kind == "hours_adjustments" else "", kind, inp.period_start.isoformat(), inp.period_end.isoformat(),
                     e(mine.get("date", "")), "" if kind == "hours_adjustments" else " required", fa("date"), fe("date")))
            if kind == "hours_adjustments":
                f += ('<label for="%s-minutes">Minutes (signed whole number)</label><input id="%s-minutes" name="minutes" inputmode="numeric" value="%s" required%s>%s'
                      % (kind, kind, e(mine.get("minutes", "")), fa("minutes"), fe("minutes")))
            else:
                f += ('<label for="%s-miles">Miles (signed)</label><input id="%s-miles" name="miles" inputmode="decimal" value="%s" required%s>%s'
                      % (kind, kind, e(mine.get("miles", "")), fa("miles"), fe("miles")))
            if kind == "mileage_adjustments":
                f += '<label for="%s-kind">Kind</label><select id="%s-kind" name="kind"%s>%s</select>%s' % (kind, kind, fa("kind"), "".join(
                    '<option value="%s"%s>%s</option>' % (k, " selected" if mine.get("kind") == k else "", k) for k in MILEAGE_KINDS), fe("kind"))
            f += ('<label for="%s-reason">Reason</label><input id="%s-reason" name="reason" maxlength="300" value="%s" required%s>%s'
                  % (kind, kind, e(mine.get("reason", "")), fa("reason"), fe("reason")))
            f += ('<label for="%s-by">Approved by</label><input id="%s-by" name="approved_by" maxlength="300" value="%s" required autocomplete="name"%s>%s'
                  % (kind, kind, e(_name_default(st, mine, "approved_by")), fa("approved_by"), fe("approved_by")))
            b += f + '<button type="submit">%sAdd row</button></form>' % icon("plus", 14)
        path = _form_path(st, kind) if st.adj_dir is not None else None
        if path is not None and path.exists():
            header_row, rows = read_raw(path)
            b += "<h3>Existing rows (read-only)</h3>"
            if rows:
                b += "<table><tr><th>Row</th>%s</tr>" % "".join("<th>%s</th>" % e(c) for c in header_row)
                for n, r in rows:
                    b += "<tr><td>%d</td>%s</tr>" % (n, "".join("<td>%s</td>" % e(r.get(hkey(c), "")) for c in header_row))
                b += "</table>"
            else:
                b += "<p>No rows yet.</p>"
        else:
            b += "<p class=\"muted\">No adjustments yet.</p>"
    return page("Adjustments", b, st)


# --------------------------------------------------------------------------- engine pages (part 2)

APPEND_FILES = OrderedDict([
    ("actions", ("actions.csv", act.ACTION_FIELDS)),
    ("decisions", ("decisions.csv", act.DECISION_FIELDS)),
])
KIND_LABEL = {"cancel_visit": "Cancel visit", "not_driving": "Not driving", "add_carer_to_visit": "Add carer to visit"}
MAX_TEXT = 300


def _hm(minutes: Optional[int]) -> str:
    return "" if minutes is None else "%02d:%02d" % (minutes // 60, minutes % 60)


def _miles(v: Optional[Decimal]) -> str:
    return "unknown" if v is None else str(v.quantize(Q2))


def _plan_ready(st: State) -> bool:
    return st.plan is not None and st.plan.active and st.plan.book is not None


def _key_of(st: State, code: str) -> Optional[str]:
    return st.by_code.get(code)


def _code_of(st: State, key: str) -> str:
    return st.res.codes.get(key, "")


def _name_of(st: State, key: str) -> str:
    return st.res.names.get(key, key)


def _carer_label(st: State, key: str) -> str:
    return "%s (%s)" % (_name_of(st, key), _code_of(st, key))


def _link_btn(href: str, label: str, **params) -> str:
    """A GET form with one button: nothing is recorded by pressing it."""
    hidden = "".join('<input type="hidden" name="%s" value="%s">' % (e(k), e(v)) for k, v in params.items() if v not in (None, ""))
    return '<form class="inline" method="get" action="%s">%s<button type="submit">%s</button></form>' % (e(href), hidden, e(label))


def _booking_keys(st: State, bid: str) -> List[str]:
    b = st.plan.book.bookings.get(bid) if _plan_ready(st) else None
    if b is None:
        return []
    return list(dict.fromkeys(st.inp.resolver.key(c) for c in b.carers))


def _pair_suggestion(st: State, key: str, day) -> Optional[object]:
    for sg in (st.plan.suggestions if st.plan else []):
        if sg.day == day and key in (sg.a, sg.b):
            return sg
    return None


def render_carer_days(st: State, key: str, code: str) -> str:
    if not _plan_ready(st):
        return "<h2>Carer-days</h2><p>Visit details require a local location snapshot.</p>"
    days = sorted((d, cd) for (k, d), cd in st.plan.book.days.items() if k == key)
    if not days:
        return "<h2>Carer-days</h2><p>No visits in the period.</p>"
    options = "".join(f'<option value="day-{d.isoformat()}">{d.strftime("%a %d %b")}</option>' for d, _ in days)
    parts = [f'<div class="day-header"><h2 aria-label="Carer-days">Daily visits · {len(days)} {"day" if len(days) == 1 else "days"}</h2>'
             f'<select id="jump-day" aria-label="Jump to a working day"><option value="">Jump to date</option>{options}</select></div>'
             '<p class="muted day-intro">Original bookings, including any listed cancellations. Travel is estimated. '
             'Check <a href="/proposals">proposed changes</a> separately. '
             '<a href="#pay-detail">Skip to pay lines ↓</a></p>']

    parts.append(itinerary.roster(days, st.client_names, st.plan.book.bookings))

    def controls(v):
        return (_link_btn("/cancel", "Cancel visit", booking=v.booking_id, carer=code)
                + _link_btn("/addcarer", "Add carer to visit", booking=v.booking_id))

    for d, cd in days:
        sg = _pair_suggestion(st, key, d)
        pair = other = driver = ""
        if sg is not None:
            partner = sg.b if sg.a == key else sg.a
            other = _code_of(st, partner)
            pair = _name_of(st, partner)
            if sg.passenger:
                driver = other if sg.passenger == key else code
        form = _link_btn("/notdriving", "Not driving", carer=code, date=d.isoformat(), other=other, driver=driver)
        parts.append(itinerary.day_panel(cd, st.client_names, controls, form, pair, expanded=d == days[0][0]))
    return "".join(parts) + '<div id="pay-detail"></div>'


def _action_rows(st: State) -> List[Tuple[int, Dict[str, str]]]:
    if st.adj_dir is None:
        return []
    p = st.adj_dir / "actions.csv"
    return read_raw(p)[1] if p.exists() else []


def _decision_rows(st: State) -> List[Tuple[int, Dict[str, str]]]:
    if st.adj_dir is None:
        return []
    p = st.adj_dir / "decisions.csv"
    return read_raw(p)[1] if p.exists() else []


def _live_action_ids(st: State) -> set:
    """Action ids that exist in the actions file and have not been superseded."""
    rows = _action_rows(st)
    ids = {r.get("actionid", "").strip() for _n, r in rows} - {""}
    sup = {r.get("supersedes", "").strip() for _n, r in rows} - {""}
    return ids - sup


def _notice(q: dict) -> str:
    saved = (q.get("saved") or [""])[0]
    if re.fullmatch(r"[A-Za-z0-9]{1,12}", saved or ""):
        return '<div class="msg okay">Recorded %s and refreshed the draft.</div>' % e(saved)
    return ""


def render_proposals(st: State, csrf: str, q: Optional[dict] = None, errors: Optional[List[str]] = None, err_id: str = "", form: Optional[Dict[str, str]] = None) -> str:
    b = _error_box(st) + _notice(q or {})
    if not _plan_ready(st):
        return page("Proposals", b + "<p>No carer-days are built, so there are no proposals.</p>", st)
    if st.adj_dir is None:
        b += ('<div class="msg err">Recording is off: it needs --period-dir inside this repository and git-ignored, '
              'with the standard file names.</div>')
    rate = st.inp.settings.mileage_rate
    acts = {r.get("actionid", "").strip(): r for _n, r in _action_rows(st)}
    byid: "OrderedDict[str, list]" = OrderedDict()
    for p in sorted(st.plan.proposals, key=lambda p: (p.action_id, st.res.codes.get(p.key, "") if p.key else "")):
        byid.setdefault(p.action_id, []).append(p)
    b += ("<p>%d action(s) with proposals. Miles change = after minus before (a deduction is negative). A proposal changes rules-mode pay "
          "only once approved; office-mode pay never changes.</p>" % len(byid))
    for aid, props in byid.items():
        row = acts.get(aid, {})
        b += "<h2>%s <span class=\"muted\">%s</span></h2>" % (e(aid), e(KIND_LABEL.get(props[0].kind, props[0].kind)))
        booking = st.plan.book.visit_template.get(row.get("bookingid", ""))
        if booking:
            b += "<p><strong>%s</strong> · %s · %s</p>" % (e(itinerary.visit_label(booking, st.client_names)),
                                                            e(booking.btype), e(itinerary.interval(booking)))
        b += '<p class="muted">Entered by %s. Reason: %s</p>' % (e(row.get("enteredby", "")), e(row.get("reason", "")))
        if err_id == aid and errors:
            b += '<div class="msg err" role="alert"><ul>%s</ul><p>Nothing was saved.</p></div>' % "".join("<li>%s</li>" % e(x) for x in errors)
        b += ('<table><tr><th>Carer</th><th>Date</th><th class="n">Before</th><th class="n">After</th><th class="n">Change (mi)</th>'
              '<th class="n">Change (GBP)</th><th>Method</th><th>State</th><th>Notes</th></tr>')
        for p in props:
            shown = p.applied if p.applied is not None else p.change
            gbp = None if shown is None or rate is None else (shown * rate).quantize(Q2)
            who = '<a href="/carer/%s">%s</a>' % (e(_code_of(st, p.key)), e(_name_of(st, p.key))) if p.key else "(not identified)"
            b += ('<tr class="%s"><td>%s</td><td>%s</td><td class="n">%s</td><td class="n">%s</td><td class="n">%s</td><td class="n">%s</td>'
                  '<td>%s</td><td>%s</td><td>%s</td></tr>' % (
                      "warn" if shown is None else "", who, e(p.day.isoformat() if p.day else ""), e(_miles(p.before)), e(_miles(p.after)),
                      e(_miles(shown)), e("" if gbp is None else gbp), e(p.method), e(p.state), e(p.notes)))
        b += "</table>"
        if st.adj_dir is not None:
            mine = form if (form and err_id == aid) else {}
            errs = errors if err_id == aid else []
            fa, fe = (lambda n: chrome.field_attrs(errs, n)), (lambda n: chrome.field_error(errs, n))
            b += ('<form class="card" method="post" action="/decide">%s<input type="hidden" name="action_id" value="%s">'
                  '<label for="by-%s">Decided by</label><input id="by-%s" name="decided_by" maxlength="300" required autocomplete="name" value="%s"%s>%s'
                  '<label for="why-%s">Reason</label><input id="why-%s" name="reason" maxlength="300" required value="%s"%s>%s'
                  '<label for="ed-%s">Edited miles (optional, a change with the proposal\'s sign; single-carer actions only)</label>'
                  '<input id="ed-%s" name="edited_miles" inputmode="decimal" value="%s"%s>%s'
                  '<button type="submit" name="decision" value="approved">%sApprove</button> '
                  '<button type="submit" name="decision" value="rejected" class="secondary">%sReject</button>%s '
                  '<a href="/replace?action=%s">Replace this action</a></form>' % (
                      csrf, e(aid), e(aid), e(aid), e(_name_default(st, mine, "decided_by")), fa("decided_by"), fe("decided_by"),
                      e(aid), e(aid), e(mine.get("reason", "")), fa("reason"), fe("reason"),
                      e(aid), e(aid), e(mine.get("edited_miles", "")), fa("edited_miles"), fe("edited_miles"),
                      icon("circle-check", 14), icon("circle-x", 14), fe("decision"), e(aid)))
    drows = _decision_rows(st)
    if drows:
        b += "<h2>Decisions recorded (read-only)</h2><table><tr><th>Row</th><th>Action</th><th>Decision</th><th class=\"n\">Edited miles</th><th>Decided by</th><th>Reason</th><th>At</th></tr>"
        for n, r in drows:
            b += "<tr><td>%d</td><td>%s</td><td>%s</td><td class=\"n\">%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
                n, e(r.get("actionid", "")), e(r.get("decision", "")), e(r.get("editedmiles", "")), e(r.get("decidedby", "")),
                e(r.get("reason", "")), e(r.get("decidedat", "")))
        b += "</table>"
    return page("Proposals", b, st)


def render_suggestions(st: State) -> str:
    b = _error_box(st)
    if not _plan_ready(st):
        return page("Suggestions", b + "<p>No carer-days are built, so there are no suggestions.</p>", st)
    plan = st.plan
    s = st.inp.settings
    b += ('<p>Pair-days: a carer with at least %d visits that day, at least %s of them shared with one partner. The suggested passenger comes '
          'from the first test that decides: note writer (needs --journal), fewer visits, pair history. It is a suggestion only: nothing is recorded '
          'until you submit the form that the button opens.</p>' % (s.pair_day_min_visits, s.pair_day_min_share))
    if not plan.have_journal:
        b += '<p class="muted">No journal given, so the note-writer test is not run.</p>'
    b += ('<table><tr><th>Date</th><th>Carers</th><th class="n">Shared visits</th><th>Suggested passenger</th><th>Decided by</th>'
          '<th class="n">Notes a / b</th><th>State</th><th></th></tr>')
    for sg in sorted(plan.suggestions, key=lambda x: (x.day, _code_of(st, x.a))):
        ev = sg.evidence
        notes = "" if ev is None else "%d / %d" % (ev.visit_a, ev.visit_b)
        who = _carer_label(st, sg.passenger) if sg.passenger else "unknown"
        btn = ""
        if sg.state == "suggested":
            drv = ""
            if sg.passenger:
                drv = _code_of(st, sg.b if sg.passenger == sg.a else sg.a)
            btn = _link_btn("/notdriving", "Record not driving", carer=_code_of(st, sg.a), other=_code_of(st, sg.b),
                            date=sg.day.isoformat(), driver=drv)
        b += ('<tr><td>%s</td><td>%s and %s</td><td class="n">%d</td><td>%s</td><td>%s</td><td class="n">%s</td><td>%s</td><td>%s</td></tr>' % (
            e(sg.day.isoformat()), e(_carer_label(st, sg.a)), e(_carer_label(st, sg.b)), len(sg.shared), e(who), e(sg.test), e(notes), e(sg.state), btn))
    b += "</table>"
    if plan.have_log:
        summ = suggest.check_summary(plan.check, plan.have_journal)
        b += "<h2>Passenger check against the office log</h2><p>%d logged day(s) in the period. Only counts are shown here.</p>" % len(plan.check)
        b += '<table><tr><th>Test</th><th class="n">Hit</th><th class="n">Miss</th><th class="n">Unknown</th><th class="n">No journal</th></tr>'
        for t in suggest.TESTS + ("cascade",):
            c = summ[t]
            b += '<tr><td>%s</td><td class="n">%d</td><td class="n">%d</td><td class="n">%d</td><td class="n">%d</td></tr>' % (
                e(t), c["hit"], c["miss"], c["unknown"], c["no journal"])
        b += "</table>"
    return page("Suggestions", b, st)


def render_mileage(st: State) -> str:
    rows = reports.mileage_mode_rows(st.res, st.plan, st.inp) if st.plan is not None else []
    rate = st.inp.settings.mileage_rate
    b = _error_box(st)
    b += ('<details class="panel"><summary>How mileage is calculated · %s</summary>'
          '<p>Office miles use CareLineLive booked miles plus mileage adjustments. Rules miles include journeys '
          'between visits%s and approved changes.</p><p>Differences compare office with rules, and booked '
          'with engine miles. Blank values are unknown and excluded from totals.</p></details>'
          % (("£%s per mile" % e(rate)) if rate is not None else "mileage rate not set", " and home journeys" if st.inp.settings.pay_home_legs else ""))
    cols = [("Carer", ""), ("Code", ""), ("CLL Booked", "n"), ("CLL Payable", "n"), ("Engine total", "n"), ("Office", "n"), ("Rules", "n"),
            ("Office - rules mi", "n"), ("Office - rules GBP", "n"), ("Booked - engine mi", "n"), ("Booked - engine GBP", "n"), ("Notes", "")]
    b += "<table><tr>" + "".join('<th class="%s">%s</th>' % (c, e(t)) for t, c in cols) + "</tr>"
    tot = {k: ZERO for k in ("booked", "payable", "total", "office", "rules", "d_or", "d_or_gbp", "d_be", "d_be_gbp")}
    unknown_rules = 0
    for r in rows:
        for k in tot:
            if r[k] is not None:
                tot[k] += r[k]
        unknown_rules += r["rules"] is None
        cls = "warn" if r["rules"] is None else ""
        code = _code_of(st, r["key"])
        name = e(_name_of(st, r["key"]))
        if code in st.by_code:
            name = '<a href="/carer/%s">%s</a>' % (e(code), name)
        b += '<tr class="%s"><td>%s</td><td>%s</td>' % (cls, name, e(code))
        for k in ("booked", "payable", "total", "office", "rules", "d_or", "d_or_gbp", "d_be", "d_be_gbp"):
            b += '<td class="n">%s</td>' % e("" if r[k] is None else r[k])
        b += "<td>%s</td></tr>" % e(r["notes"])
    b += '<tr><th>Totals of known values</th><th></th>' + "".join('<th class="n">%s</th>' % (e(tot[k].quantize(Q2)) if any(r[k] is not None for r in rows) else "—") for k in (
        "booked", "payable", "total", "office", "rules", "d_or", "d_or_gbp", "d_be", "d_be_gbp")) + "<th></th></tr></table>"
    b += '<p class="muted">%d carer(s) have unknown rules miles; their differences are blank and left out of the totals.</p>' % unknown_rules
    def known_total(field):
        return format(tot[field], ",.2f") if any(r[field] is not None for r in rows) else "—"

    summary = ('<div class="stats">'
               + chrome.stat_card("route", "Pay line uses", e(st.inp.mileage_mode.title()), "Which figure is paid")
               + chrome.stat_card("hand-coins", "Known office miles", known_total("office"), "CareLineLive booked plus adjustments", "info")
               + chrome.stat_card("car", "Known rules miles", known_total("rules"), "Visit to visit journeys")
               + chrome.stat_card("triangle-alert", "Missing rules miles", "%d of %d" % (unknown_rules, len(rows)), "Carers with no measured journeys", "warn")
               + '</div>')
    missing = sum(len(ids) for reason, ids in review_bookings.excluded(st).items() if reason != review_bookings.EXPECTED)
    if missing:
        summary += ('<p class="flow-warning">The route calculation skipped %d bookings with missing travel information. '
                    '<a href="/review">Check the affected visits →</a></p>' % missing)
    return page("Mileage", summary + b, st)


def render_travel(st: State) -> str:
    rows = reports.travel_time_rows(st.res, st.plan, st.inp) if st.plan is not None else []
    b = _error_box(st) + '<p><b>%s.</b> Travel time is not paid. Effective rate = hourly-based pay / (hourly-paid hours + visit-to-visit travel hours); flat pay is shown apart and left out.</p>' % e(reports.BASIS)
    has_v = st.inp.settings.minimum_wage_rate is not None
    cols = ["Carer", "Code", "Travel min", "Travel h", "Hourly pay GBP", "Flat pay GBP (excluded)", "Paid hours", "Effective GBP/h"] + (["Verdict"] if has_v else [])
    b += "<table><tr>" + "".join("<th>%s</th>" % e(c) for c in cols) + "</tr>"
    for r in rows:
        vals = [r["tmin"], r["thours"], r["pay"], r["flat"], r["hours"], r["eff"]]
        b += "<tr><td>%s</td><td>%s</td>%s%s</tr>" % (
            e(_name_of(st, r["key"])), e(_code_of(st, r["key"])),
            "".join('<td class="n">%s</td>' % e("" if v is None else v) for v in vals),
            ("<td>%s</td>" % e(r["verdict"] or "")) if has_v else "")
    return page("Travel time", b + "</table>", st)


# ---- forms that record actions

def _text(form: Dict[str, str], name: str, label: str, errs: List[str]) -> str:
    t = clean(form.get(name, ""))
    if not t:
        errs.append(Err("%s is required." % label, name))
    elif len(t) > MAX_TEXT:
        errs.append(Err("%s is too long (%d characters at most)." % (label, MAX_TEXT), name))
    return t


def _pick_date(form: Dict[str, str], st: State, errs: List[str]):
    d = parse_date(form.get("date", "").strip()) if form.get("date", "").strip() else None
    if d is None:
        errs.append(Err("A readable date is required.", "date"))
    elif not st.inp.period_start <= d <= st.inp.period_end:
        errs.append(Err("The date must be inside the period (%s to %s)." % (st.inp.period_start.isoformat(), st.inp.period_end.isoformat()), "date"))
        return None
    return d


def _check_supersedes(form: Dict[str, str], st: State, errs: List[str]) -> str:
    s = form.get("supersedes", "").strip()
    if s and s not in _live_action_ids(st):
        errs.append("The action being replaced does not exist or is already replaced.")
    return s


def validate_action(kind: str, form: Dict[str, str], multi: Dict[str, List[str]], st: State) -> Tuple[List[dict], List[str]]:
    """Return (action rows to append, errors). Messages never repeat what was typed."""
    errs: List[str] = []
    rows: List[dict] = []
    rs = st.inp.resolver
    book = st.plan.book if _plan_ready(st) else None
    if book is None:
        return [], ["No carer-days are built, so nothing can be recorded."]
    reason = _text(form, "reason", "A reason", errs)
    by = _text(form, "entered_by", "Entered by", errs)
    sup = _check_supersedes(form, st, errs)
    base = {"kind": kind, "reason": _safe(reason), "entered_by": _safe(by), "supersedes": sup,
            "entered_at": datetime.now().strftime("%Y-%m-%d %H:%M")}
    if kind in ("cancel_visit", "add_carer_to_visit"):
        bid = form.get("booking", "").strip()
        b = book.bookings.get(bid)
        if b is None:
            return [], errs + ["Choose a booking that is in the period."]
        base.update(booking_id=bid, date=b.day.isoformat())
        on = _booking_keys(st, bid)
    if kind == "cancel_visit":
        picked = [c for c in multi.get("carers", []) if c]
        keys = [_key_of(st, c) for c in picked]
        if not picked or any(k is None or k not in on for k in keys):
            errs.append(Err("Choose which of the booking's carers are affected.", "carers"))
        trav = form.get("travelled_before_cancel", "").strip().lower()
        if trav not in ("yes", "no"):
            errs.append(Err("Say whether the carer travelled before the cancellation.", "travelled_before_cancel"))
        if not errs:
            coded_on = [k for k in on if k in st.res.codes]
            if set(keys) == set(coded_on):
                rows.append(dict(base, carer="", travelled_before_cancel=trav))  # blank = every carer on the visit
            else:
                for k in dict.fromkeys(keys):
                    rows.append(dict(base, carer=_safe(_name_of(st, k)), travelled_before_cancel=trav))
    elif kind == "add_carer_to_visit":
        k = _key_of(st, form.get("carer", ""))
        if k is None:
            errs.append(Err("Choose a carer from the list.", "carer"))
        elif k in on:
            errs.append(Err("That carer is already on the booking.", "carer"))
        if not errs:
            rows.append(dict(base, carer=_safe(_name_of(st, k))))
    else:  # not_driving
        d = _pick_date(form, st, errs)
        ka, kb = _key_of(st, form.get("carer", "")), _key_of(st, form.get("other_carer", ""))
        if ka is None or kb is None or ka == kb:
            errs.append(Err("Choose two different carers from the list.", "other_carer"))
        drv = form.get("driver", "")
        if drv not in (form.get("carer", ""), form.get("other_carer", "")) or not drv:
            errs.append(Err("Say which of the two carers drove.", "driver"))
        shared: List[str] = []
        if d is not None and ka and kb and ka != kb:
            shared = suggest.shared_between(book, d, ka, kb)
            if not shared:
                errs.append(Err("The two carers have no visits in common that day.", "other_carer"))
        picked = [x for x in multi.get("bk", []) if x]
        if picked and any(x not in shared for x in picked):
            errs.append(Err("A chosen visit is not shared by both carers that day.", "bk"))
        if shared and not picked and "bk_shown" in form:
            errs.append(Err("Choose at least one shared visit.", "bk"))
        if not errs:
            ids = "" if not picked or set(picked) == set(shared) else ";".join(picked)
            rows.append(dict(base, date=d.isoformat(), carer=_safe(_name_of(st, ka)), other_carer=_safe(_name_of(st, kb)),
                             driver=_safe(_name_of(st, _key_of(st, drv))), booking_ids=ids))
    return (rows if not errs else []), errs


def next_action_ids(st: State, n: int) -> List[str]:
    top = 0
    for _r, r in _action_rows(st):
        m = re.fullmatch(r"A(\d+)", r.get("actionid", "").strip())
        if m:
            top = max(top, int(m[1]))
    return ["A%04d" % (top + i) for i in range(1, n + 1)]


def append_checked(st: State, key: str, values: dict) -> None:
    """Append one row to an allow-listed file inside the git-ignored period folder. Never rewrites."""
    fname, header = APPEND_FILES[key]
    if st.adj_dir is None:
        raise InputError("Recording is off.")
    target = st.adj_dir / fname
    if st.file_mode and (os.path.realpath(str(target.parent)) != os.path.realpath(str(st.adj_dir)) or target.is_symlink()):
        raise InputError("The target file is not inside the period folder.")
    append_row(target, header, values, must=tuple(header))


def validate_decision(form: Dict[str, str], st: State) -> Tuple[Optional[dict], List[str]]:
    errs: List[str] = []
    aid = form.get("action_id", "").strip()
    if aid not in _live_action_ids(st):
        return None, ["That action does not exist (or has been replaced); nothing was saved."]
    nprops = sum(1 for p in (st.plan.proposals if st.plan else []) if p.action_id == aid)
    if nprops == 0:
        errs.append("That action has no proposal to decide on.")
    dec = form.get("decision", "").strip().lower()
    if dec not in ("approved", "rejected"):
        errs.append(Err("Choose Approve or Reject.", "decision"))
    by = _text(form, "decided_by", "Decided by", errs)
    reason = _text(form, "reason", "A reason", errs)
    edited = ""
    raw = form.get("edited_miles", "").strip()
    if raw:
        try:
            m = Decimal(raw)
            if not m.is_finite() or abs(m) > 100000 or len(raw) > 12:
                raise ValueError
            edited = format(m.normalize(), "f")
        except Exception:
            errs.append(Err("Edited miles must be a number (a change; a deduction is negative).", "edited_miles"))
        if nprops != 1 and not errs:
            errs.append(Err("Edited miles can only be used on an action with a single proposal.", "edited_miles"))
    if errs:
        return None, errs
    return {"action_id": aid, "decision": dec, "edited_miles": edited, "reason": _safe(reason), "decided_by": _safe(by),
            "decided_at": datetime.now().strftime("%Y-%m-%d %H:%M")}, []


def _checks(name: str, values: List[str], options: List[Tuple[str, str]], default_all: bool) -> str:
    out = ""
    for val, label in options:
        on = default_all if not values else val in values
        out += '<label class="chk"><input type="checkbox" name="%s" value="%s"%s> %s</label>' % (e(name), e(val), " checked" if on else "", e(label))
    return out


def render_action_form(st: State, csrf: str, kind: str, v: Dict[str, object], errors: Optional[List[str]] = None) -> str:
    """The small form for one action. `v` holds pre-filled values (strings; lists for carers and bk)."""
    gs = lambda k: str(v.get(k) or "")
    gl = lambda k: list(v.get(k) or [])
    b = _error_box(st)
    if errors:
        b += '<div class="msg err" role="alert"><ul>%s</ul><p>Nothing was saved.</p></div>' % "".join("<li>%s</li>" % e(x) for x in errors)
    if st.adj_dir is None or not _plan_ready(st):
        return page(KIND_LABEL[kind], b + '<div class="msg err">Recording is off: it needs carer-days and a git-ignored --period-dir with the standard file names.</div>', st)
    book = st.plan.book
    f = '<p class="muted">Nothing is recorded until you press Propose change. The action is then proposed; a person approves it on the Proposals page.</p>'
    f += '<form class="card" method="post" action="/action/%s">%s' % (kind, csrf)
    if gs("supersedes"):
        f += '<div class="msg">This replaces action %s.</div><input type="hidden" name="supersedes" value="%s">' % (e(gs("supersedes")), e(gs("supersedes")))
    if kind in ("cancel_visit", "add_carer_to_visit"):
        bid = gs("booking")
        bk = book.bookings.get(bid)
        if bk is None:
            return page(KIND_LABEL[kind], b + "<p>Booking not found in the period.</p>", st)
        v_on = _booking_keys(st, bid)
        visit = book.visit_template[bid]
        f += ('<input type="hidden" name="booking" value="%s"><p><strong>%s</strong> · %s</p>'
              '<p>%s · %s</p><details class="refs"><summary>References</summary>Booking ID %s · Client ID %s</details>'
              % (e(bid), e(itinerary.visit_label(visit, st.client_names)), e(bk.btype),
                 e(bk.day.strftime("%A %d %B")), e(itinerary.interval(visit)), e(bid), e(bk.client_id or "Unavailable")))
        if kind == "cancel_visit":
            opts = [(_code_of(st, k), _carer_label(st, k)) for k in v_on if k in st.res.codes]
            f += "<label>Carers affected (default: all allocated)</label>" + _checks("carers", gl("carers"), opts, True) + chrome.field_error(errors, "carers")
            tr = gs("travelled_before_cancel") or "no"
            f += '<label>Travelled before the cancellation?</label><select name="travelled_before_cancel">%s</select>' % "".join(
                '<option value="%s"%s>%s</option>' % (x, " selected" if tr == x else "", x) for x in ("no", "yes"))
        else:
            others = [(c, "%s (%s)" % (n, c)) for n, c in sorted(((st.res.names.get(k, k), c) for k, c in st.res.codes.items()
                                                              if k not in v_on and not c.startswith("U")), key=lambda t: t[0].casefold())]
            f += '<label for="act-carer">Carer to add</label><select id="act-carer" name="carer" required%s><option value="">Choose...</option>%s</select>%s' % (
                chrome.field_attrs(errors, "carer"), "".join(
                    '<option value="%s"%s>%s</option>' % (e(c), " selected" if gs("carer") == c else "", e(lab)) for c, lab in others), chrome.field_error(errors, "carer"))
    else:
        ka, kb = _key_of(st, gs("carer")), _key_of(st, gs("other_carer"))
        d = parse_date(gs("date")) if gs("date") else None
        f += ('<label for="act-date">Date</label><input id="act-date" type="date" name="date" min="%s" max="%s" value="%s" required%s>%s' % (
            st.inp.period_start.isoformat(), st.inp.period_end.isoformat(), e(d.isoformat() if d else ""), chrome.field_attrs(errors, "date"), chrome.field_error(errors, "date")))
        carers = sorted(((st.res.names.get(k, k), c) for k, c in st.res.codes.items() if not c.startswith("U")), key=lambda t: t[0].casefold())
        sel = lambda cur: "".join('<option value="%s"%s>%s (%s)</option>' % (e(c), " selected" if cur == c else "", e(n), e(c)) for n, c in carers)
        f += '<label for="act-carer">Carer</label><select id="act-carer" name="carer" required%s><option value="">Choose...</option>%s</select>%s' % (
            chrome.field_attrs(errors, "carer"), sel(gs("carer")), chrome.field_error(errors, "carer"))
        f += '<label for="act-other">Other carer</label><select id="act-other" name="other_carer" required%s><option value="">Choose...</option>%s</select>%s' % (
            chrome.field_attrs(errors, "other_carer"), sel(gs("other_carer")), chrome.field_error(errors, "other_carer"))
        f += "<label>Who drove?</label>" + chrome.field_error(errors, "driver")
        for c, lab in ((gs("carer"), "the first carer"), (gs("other_carer"), "the other carer")):
            if c:
                f += '<label class="chk"><input type="radio" name="driver" value="%s"%s> %s (%s)</label>' % (
                    e(c), " checked" if gs("driver") == c else "", e(_name_of(st, _key_of(st, c)) if _key_of(st, c) else lab), e(c))
        if not gs("carer") or not gs("other_carer"):
            f += '<p class="muted">Pick both carers and press "Show shared visits" (below the form) to choose the driver and visits.</p>'
        if ka and kb and ka != kb and d is not None:
            shared = suggest.shared_between(book, d, ka, kb)
            opts = [(x, "%s · %s · %s" % (itinerary.interval(book.visit_template[x]),
                    itinerary.visit_label(book.visit_template[x], st.client_names), book.visit_template[x].btype)) for x in shared]
            f += '<input type="hidden" name="bk_shown" value="1"><label>Shared visits (default: all)</label>' + (
                _checks("bk", gl("bk"), opts, True) if opts else "<p>The two carers have no visits in common that day.</p>")
    fa, fe = (lambda n: chrome.field_attrs(errors, n)), (lambda n: chrome.field_error(errors, n))
    f += ('<label for="act-reason">Reason</label><input id="act-reason" name="reason" maxlength="%d" value="%s" required%s>%s'
          % (MAX_TEXT, e(gs("reason")), fa("reason"), fe("reason")))
    f += ('<label for="act-by">Entered by</label><input id="act-by" name="entered_by" maxlength="%d" value="%s" required autocomplete="name"%s>%s'
          % (MAX_TEXT, e(gs("entered_by") or getattr(st, "reviewer", "")), fa("entered_by"), fe("entered_by")))
    f += '<button type="submit">%sPropose change</button></form>' % icon("check", 14)
    if kind == "not_driving":
        f += ('<form method="get" action="/notdriving"><input type="hidden" name="carer" value="%s"><input type="hidden" name="date" value="%s">'
              '<label>Other carer</label><select name="other"><option value="">Choose...</option>%s</select>'
              '<button type="submit">Show shared visits</button></form>' % (
                  e(gs("carer")), e(gs("date")), "".join('<option value="%s">%s</option>' % (e(c), e("%s (%s)" % (n, c)))
                                                           for n, c in sorted(((st.res.names.get(k, k), c) for k, c in st.res.codes.items()
                                                                               if not c.startswith("U")), key=lambda t: t[0].casefold()))))
    return page(KIND_LABEL[kind], b + f, st, "Proposals")


def prefill_from_query(kind: str, q: dict) -> Dict[str, object]:
    g = lambda k: (q.get(k) or [""])[0]
    v: Dict[str, object] = {"booking": g("booking"), "carer": g("carer"), "date": g("date"), "driver": g("driver"),
                            "other_carer": g("other") or g("other_carer"), "supersedes": g("supersedes"),
                            "carers": [x for x in q.get("carers", []) if x]}
    return v


def prefill_from_action(st: State, row: Dict[str, str]) -> Tuple[Optional[str], Dict[str, object]]:
    """Values of an existing action for the Replace form (no secrets: the action file only)."""
    kind = row.get("kind", "").strip().lower()
    rs = st.inp.resolver
    code = lambda name: st.res.codes.get(rs.key(name), "") if name.strip() else ""
    v: Dict[str, object] = {"supersedes": row.get("actionid", "").strip(), "reason": row.get("reason", ""), "entered_by": "",
                            "booking": row.get("bookingid", "").strip(), "date": row.get("date", "").strip()}
    if kind == "cancel_visit":
        v["carers"] = [code(row.get("carer", ""))] if row.get("carer", "").strip() else []
        v["travelled_before_cancel"] = "yes" if row.get("travelledbeforecancel", "").strip().lower() in act.YES else "no"
    elif kind == "add_carer_to_visit":
        v["carer"] = code(row.get("carer", ""))
    elif kind == "not_driving":
        v.update(carer=code(row.get("carer", "")), other_carer=code(row.get("othercarer", "")), driver=code(row.get("driver", "")),
                 bk=[x for x in re.split(r"[;,\s]+", row.get("bookingids", "")) if x])
    else:
        return None, {}
    return kind, v


# --------------------------------------------------------------------------- server

class Handler(BaseHTTPRequestHandler):
    server_version = "PayrollReplayUI"
    sys_version = ""

    def log_message(self, fmt, *args):  # no request logging: paths and bodies can hold names
        return

    # -- plumbing
    def _send(self, code: int, ctype: str, body: bytes, extra: Optional[List[Tuple[str, str]]] = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; "
                         "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        for k, v in extra or []:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _text(self, code: int, msg: str) -> None:
        self._send(code, "text/plain; charset=utf-8", msg.encode())

    def _html(self, body: str, code: int = 200) -> None:
        self._send(code, "text/html; charset=utf-8", body.encode("utf-8"))

    def _redirect(self, where: str, extra: Optional[List[Tuple[str, str]]] = None) -> None:
        self._send(303, "text/plain; charset=utf-8", b"", [("Location", where)] + (extra or []))

    def _host_ok(self) -> bool:
        port = self.server.server_port
        return self.headers.get("Host") in ("127.0.0.1:%d" % port, "localhost:%d" % port)

    def _cookie_ok(self) -> bool:
        jar = cookies.SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            return False
        m = jar.get(COOKIE)
        return bool(m) and hmac.compare_digest(m.value.encode(), self.server.token.encode())

    def _guard(self) -> bool:
        if not self._host_ok():
            self._text(403, "Open this page using its 127.0.0.1 address.")
            return False
        return True

    # -- GET
    def do_GET(self) -> None:
        try:
            self._get()
        except Exception:
            self._text(500, "Something went wrong.")

    do_HEAD = do_GET

    def _get(self) -> None:
        if not self._guard():
            return
        parts = urlsplit(self.path)
        q = parse_qs(parts.query)
        given = (q.get("t") or [""])[0]
        if given and hmac.compare_digest(given.encode(), self.server.token.encode()):
            rest = {k: v for k, v in q.items() if k != "t"}
            where = parts.path + ("?" + urlencode(rest, doseq=True) if rest else "")
            return self._redirect(where, [("Set-Cookie", "%s=%s; HttpOnly; SameSite=Strict; Path=/" % (COOKIE, self.server.token))])
        path = parts.path
        # The stylesheet and script hold no data, so the "open the link" page can use them before a session exists.
        if path == "/static/app.css":
            return self._send(200, "text/css; charset=utf-8", CSS.encode())
        if path == "/static/boot.js":
            return self._send(200, "application/javascript; charset=utf-8", BOOT.encode())
        if path == "/static/app.js":
            return self._send(200, "application/javascript; charset=utf-8", JS.encode())
        if not self._cookie_ok():
            return self._html(friendly_page(
                "Open the link", "Open the link from the terminal",
                ["This page needs the private link that the payroll tool printed in the terminal when it started.",
                 "Copy that whole link (it ends with ?t= and a code) into this browser. Each run has its own link."], "403"), 403)
        st: State = self.server.state
        with st.lock:
            csrf = _csrf(self)
            if path == "/upload" or (st.res is None and st.blank and path == "/"):
                return self._html(render_upload(st, csrf))
            if st.res is None:
                return self._html(page("Payroll", _error_box(st) or "<p>No results yet.</p>", st), 200)
            if path == "/":
                return self._html(render_overview(st, csrf, q))
            if path == "/final":
                return self._html(page("Final review", review_flow.final_review(st, csrf), st))
            if path == "/validate":
                return self._html(render_validate(st))
            if path == "/settings":
                return self._html(render_settings(st, csrf, form=({"saved": "1"} if q.get("saved") else None)))
            if path == "/export":
                return self._html(render_export(st, csrf))
            if path == "/carers":
                return self._html(render_carers(st, q))
            if path == "/review":
                return self._html(render_review(st, csrf, q))
            if path == "/adjustments":
                return self._html(render_adjustments(st, csrf, selected=(q.get("carer") or [""])[0]))
            if path == "/proposals":
                return self._html(render_proposals(st, csrf, q))
            if path == "/suggestions":
                return self._html(render_suggestions(st))
            if path == "/mileage":
                return self._html(render_mileage(st))
            if path == "/travel":
                return self._html(render_travel(st))
            form_kind = {"/cancel": "cancel_visit", "/notdriving": "not_driving", "/addcarer": "add_carer_to_visit"}.get(path)
            if form_kind:
                return self._html(render_action_form(st, csrf, form_kind, prefill_from_query(form_kind, q)))
            if path == "/replace":
                aid = (q.get("action") or [""])[0]
                row = next((r for _n, r in _action_rows(st) if r.get("actionid", "").strip() == aid), None)
                if row is None or aid not in _live_action_ids(st):
                    return self._text(404, "No such action.")
                kind, v = prefill_from_action(st, row)
                if kind is None:
                    return self._text(404, "No such action.")
                return self._html(render_action_form(st, csrf, kind, v))
            m = re.fullmatch(r"/carer/([A-Za-z0-9]+)", path)
            if m:
                body = render_carer(st, m.group(1))
                if body is None:
                    return self._text(404, "No such carer.")
                if (q.get("saved") or [""])[0]:
                    body = body.replace("<h2>Pay lines</h2>", '<div class="msg okay">Adjustment applied to the draft.</div><h2>Pay lines</h2>', 1)
                return self._html(body)
        self._text(404, "Not found.")

    # -- POST
    def do_POST(self) -> None:
        try:
            self._post()
        except Exception:
            self._text(500, "Something went wrong.")

    def _post(self) -> None:
        if not self._guard():
            return
        if not self._cookie_ok():
            return self._text(403, "Missing or wrong session.")
        origin = self.headers.get("Origin")
        if origin is not None and origin not in ("http://127.0.0.1:%d" % self.server.server_port,
                                                 "http://localhost:%d" % self.server.server_port):
            return self._text(403, "Cross-origin request refused.")
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            n = -1
        if urlsplit(self.path).path == "/upload":
            return self._post_upload(n)
        if n < 0 or n > MAX_BODY:
            return self._text(413, "Request too large.")
        raw = self.rfile.read(n).decode("utf-8", errors="replace")
        multi = parse_qs(raw, keep_blank_values=True)
        form = {k: v[0] for k, v in multi.items()}
        if not hmac.compare_digest(form.get("csrf", "").encode(), self.server.csrf.encode()):
            return self._text(403, "Missing or wrong CSRF token.")
        st: State = self.server.state
        path = urlsplit(self.path).path
        with st.lock:
            if path == "/run":
                st.run(reset_routers=True)
                return self._redirect("/")
            if path == "/export" and st.res is not None:
                return self._post_export(st, form)
            if path == "/review/check" and st.res is not None:
                return self._post_check(st, form)
            m = re.fullmatch(r"/settings/(rates|carer-rates)", path)
            if m and st.res is not None and st.upload is not None:
                return self._post_rates(st, "company" if m.group(1) == "rates" else "carer", form)
            m = re.fullmatch(r"/entry/(leave|rota_paid)", path)
            if m and st.res is not None and st.upload is not None:
                return self._post_entry(st, m.group(1), form)
            m = re.fullmatch(r"/action/(cancel_visit|not_driving|add_carer_to_visit)", path)
            if m and st.res is not None:
                return self._post_action(st, m.group(1), form, multi)
            if path == "/decide" and st.res is not None:
                return self._post_decide(st, form)
            m = re.fullmatch(r"/adjust/([a-z_]+)", path)
            if not m or m.group(1) not in FORMS or st.res is None:
                return self._text(404, "Not found.")
            kind = m.group(1)
            csrf = _csrf(self)
            if st.adj_dir is None:
                return self._html(render_adjustments(st, csrf), 403)
            remember_name(st, form.get("approved_by", ""))
            vals, errs = validate_form(kind, form, st)
            if errs:
                return self._html(render_adjustments(st, csrf, errors=errs, kind_err=kind, form=form), 400)
            fname, header, _label = FORMS[kind]
            target = st.adj_dir / fname
            if st.file_mode and (os.path.realpath(str(target.parent)) != os.path.realpath(str(st.adj_dir)) or target.is_symlink()):
                return self._html(render_adjustments(st, csrf, errors=["The target file is not inside the period folder."], kind_err=kind, form=form), 400)
            try:
                append_row(target, header, vals)
            except (InputError, OSError) as ex:
                msg = str(ex) if isinstance(ex, InputError) else "The file could not be written."
                return self._html(render_adjustments(st, csrf, errors=[msg], kind_err=kind, form=form), 400)
            st.run()
            code = st.res.codes.get(vals["key"], "") if st.res else ""
            return self._redirect("/carer/%s?saved=1" % code if code else "/")


    def _post_upload(self, n: int) -> None:
        st: State = self.server.state
        csrf = _csrf(self)
        if n <= 0 or n > upload_inputs.MAX_UPLOAD:
            self.close_connection = True
            with st.lock:
                return self._html(render_upload(st, csrf, "Upload must be no larger than 20 MiB."), 413)
        body = self.rfile.read(n)
        try:
            period, files, rates, replace = upload_inputs.parse_upload(self.headers.get("Content-Type", ""), body, self.server.csrf)
        except PermissionError:
            return self._text(403, "Missing or wrong CSRF token.")
        except InputError as ex:
            with st.lock:
                return self._html(render_upload(st, csrf, str(ex), upload_inputs.text_fields(self.headers.get("Content-Type", ""), body)), 400)
        kept = upload_inputs.text_fields(self.headers.get("Content-Type", ""), body)
        remember_name(st, kept.get("period_by", "") or kept.get("rates_by", ""))
        with st.lock:
            if st.res is not None and not replace:
                return self._html(render_upload(st, csrf, "A draft is already open. Tick the box to replace it and discard its edits.", kept), 400)
            st.start_upload(period, files, rates)
            if st.upload is None or st.upload["files"] is not files:
                return self._html(render_upload(st, csrf, st.error or "The run failed. Check the files.", kept), 400)
        return self._redirect("/")

    def _post_export(self, st: State, form: Dict[str, str]) -> None:
        csrf = _csrf(self)
        info = finalise.classify(st)
        if info["errors"]:
            return self._html(render_export(st, csrf, "The export is blocked: fix the items marked Must fix first."), 400)
        n = len(finalise.unchecked_warnings(st, info))
        if n and (form.get("ack") != "yes" or form.get("ack_count") != str(n)):
            return self._html(render_export(st, csrf, "Check the %s on the review page, or tick the box to export with them unchecked." % finalise.plural(n, "warning")), 400)
        rows = [r for _n, r in _decision_rows(st)]
        data = finalise.build_zip(st, [{"action_id": r.get("actionid", "").strip(), "decided_by": r.get("decidedby", "")} for r in rows],
                                  len(info["warnings"]) - n)
        name = "payroll-%s-%s.zip" % (finalise.period_file_part(st), "DRAFT" if info["pending"] else "approvals-recorded")
        self._send(200, "application/zip", data,
                   [("Content-Disposition", 'attachment; filename="%s"' % name)])

    def _post_check(self, st: State, form: Dict[str, str]) -> None:
        """Mark a warning as checked (or undo it). Must-fix items can never be checked away."""
        csrf = _csrf(self)
        info = finalise.classify(st)
        iid, action = form.get("id", ""), form.get("action", "check")
        warn = {finalise.item_id(*w) for w in info["warnings"]}
        if iid not in warn:
            msg = ("A Must fix item cannot be marked as checked: fix its cause first." if iid in {finalise.item_id(*x) for x in info["errors"]}
                   else "That item is no longer on the list.")
            return self._html(render_review(st, csrf, {}, msg), 400)
        if action == "uncheck":
            st.checked.pop(iid, None)
        else:
            name = " ".join((form.get("reviewer") or st.reviewer or "").split())[:100]
            if not name:
                return self._html(render_review(st, csrf, {}, "Enter your name so the check is recorded against someone.", iid), 400)
            st.reviewer = name
            st.checked[iid] = {"by": name, "at": datetime.now().strftime("%Y-%m-%d %H:%M")}
        return self._redirect("/review#i-" + iid)

    def _post_rates(self, st: State, kind: str, form: Dict[str, str]) -> None:
        csrf = _csrf(self)
        remember_name(st, form.get("changed_by", ""))
        changes, errs = validate_rate_edit(kind, form, st)
        if errs:
            return self._html(render_settings(st, csrf, errs, kind, form), 400)
        u, by, at = st.upload, clean(form.get("changed_by", ""))[:100], datetime.now().strftime("%Y-%m-%d %H:%M")
        before = (dict(u["rates"]), dict(u["carer_edits"]), list(u["rate_log"]), st.res)
        if kind == "company":
            for f, new in changes.items():
                u["rate_log"].append({"what": "%s rate" % rates_source.COMPANY_FIELDS[f][0], "old": u["rates"].get(f), "new": new, "by": by, "at": at})
                u["rates"][f] = new
        else:
            for name, new in changes.items():
                old = [r for d, r in st.inp.rates.get(st.inp.resolver.key(name), []) if d <= st.inp.period_end]
                u["rate_log"].append({"what": "Hourly rate for %s" % name, "old": old[-1] if old else None, "new": new, "by": by, "at": at})
                u["carer_edits"][name] = new
        runs = st.runs
        st.run()
        if st.runs == runs:  # the run failed: undo the edit
            u["rates"], u["carer_edits"], u["rate_log"] = before[0], before[1], before[2]
            return self._html(render_settings(st, csrf, [st.error or "The run failed."], kind, form), 400)
        return self._redirect("/settings?saved=1")

    def _post_entry(self, st: State, kind: str, form: Dict[str, str]) -> None:
        csrf = _csrf(self)
        remember_name(st, form.get("approved_by", ""))
        vals, errs = validate_entry(kind, form, st)
        if not errs:
            fname, header, _label = ENTRY_FORMS[kind]
            try:
                append_row(st.session_inputs / fname, header, vals, must=())
            except (InputError, OSError):
                errs = ["The entry could not be saved."]
        if errs:
            return self._html(render_settings(st, csrf, errs, kind, form), 400)
        st.run()
        return self._redirect("/settings?saved=1")

    def _post_action(self, st: State, kind: str, form: Dict[str, str], multi: Dict[str, List[str]]) -> None:
        csrf = _csrf(self)
        if st.adj_dir is None:
            return self._html(render_action_form(st, csrf, kind, {}), 403)
        remember_name(st, form.get("entered_by", ""))
        rows, errs = validate_action(kind, form, multi, st)
        values = dict(form, carers=multi.get("carers", []), bk=multi.get("bk", []))
        if errs:
            return self._html(render_action_form(st, csrf, kind, dict(values, other_carer=form.get("other_carer", "")), errs), 400)
        ids = next_action_ids(st, len(rows))
        try:
            for aid, r in zip(ids, rows):
                append_checked(st, "actions", dict(r, action_id=aid))
        except (InputError, OSError) as ex:
            msg = str(ex) if isinstance(ex, InputError) else "The file could not be written."
            return self._html(render_action_form(st, csrf, kind, values, [msg]), 400)
        st.run()
        return self._redirect("/proposals?saved=%s" % ids[0])

    def _post_decide(self, st: State, form: Dict[str, str]) -> None:
        csrf = _csrf(self)
        if st.adj_dir is None:
            return self._html(render_proposals(st, csrf), 403)
        remember_name(st, form.get("decided_by", ""))
        vals, errs = validate_decision(form, st)
        if errs:
            return self._html(render_proposals(st, csrf, None, errs, form.get("action_id", ""), form), 400)
        try:
            append_checked(st, "decisions", vals)
        except (InputError, OSError) as ex:
            msg = str(ex) if isinstance(ex, InputError) else "The file could not be written."
            return self._html(render_proposals(st, csrf, None, [msg], form.get("action_id", ""), form), 400)
        st.run()
        return self._redirect("/proposals?saved=%s" % vals["action_id"])


class UIServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address) -> None:  # no tracebacks: they could carry names
        print("Request error (%s)." % sys.exc_info()[0].__name__, file=sys.stderr)


def adjustments_dir(a: argparse.Namespace) -> Optional[Path]:
    """The period folder the forms may write to: only if given, git-ignored, and the standard file
    names are not overridden to somewhere else. Otherwise None (forms off)."""
    if not a.period_dir:
        return None
    try:
        d = outputs.check_output_dir(a.period_dir, [f[0] for f in FORMS.values()] + [f[0] for f in APPEND_FILES.values()])
    except InputError:
        return None
    for kind, fname in [(k, f[0]) for k, f in FORMS.items()] + [(k, f[0]) for k, f in APPEND_FILES.items()]:
        explicit = getattr(a, kind)
        if explicit is not None and os.path.realpath(str(explicit)) != os.path.realpath(str(d / fname)):
            return None
    return d


def create_server(a: argparse.Namespace) -> UIServer:
    file_mode = bool(getattr(a, "file_mode", False))
    if file_mode:
        if a.period is None:
            raise InputError("--file-mode replays a period folder: give --period and --period-dir. "
                             "Start without --file-mode for the upload desk.")
        if a.out is None:
            if not a.period_dir:
                raise InputError("ui --file-mode needs --out, or --period-dir.")
            a.out = a.period_dir / "out"
        names = [outputs.PAY_LINES, outputs.REVIEW_ITEMS, outputs.HOURS_VS_BASELINE] + outputs.PLAN_FILES
        if getattr(a, "passenger_log", None):
            names.append(outputs.PASSENGER_CHECK)
        if a.final:
            names += [outputs.COMPARE, outputs.COMPARE_REVIEW]
        out = outputs.check_output_dir(a.out, names)
        adj_dir = adjustments_dir(a)
    else:
        out, adj_dir = MemoryDirectory(), None
    st = State(a, out, adj_dir)
    if not st.blank:
        st.run()
        if st.res is None:
            raise InputError(st.error or "The first run failed.")
    srv = UIServer(("127.0.0.1", a.port), Handler)
    srv.state = st
    srv.token = secrets.token_urlsafe(16)
    srv.csrf = secrets.token_urlsafe(16)
    return srv


def cmd_ui(a: argparse.Namespace) -> int:
    srv = create_server(a)
    port = srv.server_port
    print("Payroll replay UI (draft, nothing is paid). Shows real names on your own screen: do not screen-share it.")
    print("File mode: local changes and reports are saved." if srv.state.file_mode else "Memory-only session: no changes or reports are saved to disk.")
    if srv.state.adj_dir is None:
        print("Adjustment forms are off (need a git-ignored --period-dir with the standard file names).")
    print("Open http://127.0.0.1:%d/?t=%s" % (port, srv.token), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0
