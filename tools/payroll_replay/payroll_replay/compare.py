"""Compare mode: replay pay_lines.csv against the final payroll xlsx.

Final sheet layout (first sheet, header row 1, data from row 2): A carer id, B forename,
C middle, D surname, E rate 1, F hours, G rate 2, H second quantity or text, I rate 3, J hours 3,
K mileage rate, L miles, M second mileage rate (may be stored as an Excel time such as 00:45
meaning 0.45), N miles at the second rate, O and P flat items (text).

Output holds carer codes only, never names."""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter, OrderedDict, defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from openpyxl import load_workbook

from .model import Issues, Resolver
from .tables import read_table
from .util import InputError, clean, norm

TOL = Decimal("0.01")
HOURLY_ORDER = ["base", "leave", "waking_night", "rota_hours"]
NUM = re.compile(r"-?\d+(?:\.\d+)?")
WORD = re.compile(r"[A-Za-z]{4,}")
MANUAL = "manual item in final sheet (not reproduced)"


def _is_al(v: Any) -> bool:
    return isinstance(v, str) and v.strip().lower().startswith("a/l")


def _first_num(v: Any) -> Optional[Decimal]:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return Decimal(str(v))
    if isinstance(v, str):
        m = NUM.search(v.replace(",", ""))
        return Decimal(m.group(0)) if m else None
    return None


def _flat_kind(r: Any, q: Any) -> Optional[str]:
    """'on_call' or 'sleep_in' when the pair is a text flat item such as "£30 per day on call" + "15 days"."""
    text = " ".join(x.lower().replace("-", " ") for x in (r, q) if isinstance(x, str))
    if not text:
        return None
    if "on call" in text:
        return "on_call"
    if "sleep" in text or "per night" in text:
        return "sleep_in"
    return None


def _is_manual(r: Any, q: Any) -> bool:
    return isinstance(q, str) and not _is_al(q) and bool(WORD.search(q)) and _flat_kind(r, q) is None


class Row:
    def __init__(self, code: str, field: str, replay: Any, final: Any, ok: bool, note: str = "",
                 review: bool = False) -> None:
        self.code, self.field, self.replay, self.final, self.ok, self.note = code, field, replay, final, ok, note
        self.review = review  # a review item, not a comparison: never counted as a match or a mismatch


def _time_as_rate(v: Any) -> Optional[Decimal]:
    """h:mm read as h.mm (00:45 -> 0.45). Used for comparison only."""
    if isinstance(v, dt.timedelta):
        total = int(v.total_seconds() // 60)
        return Decimal("%d.%02d" % (total // 60, total % 60))
    if isinstance(v, (dt.time, dt.datetime)):
        return Decimal("%d.%02d" % (v.hour, v.minute))
    return None


def _decimal(v: Any) -> Optional[Decimal]:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return Decimal(str(v))
    return None


def _parse_cell(v: Any, ref: str, code: str, kind: str, review: List[Tuple[str, str, str]]) -> Optional[Decimal]:
    """Numeric value for a rate or quantity cell. Times and text are reported as review items."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    d = _decimal(v)
    if d is not None:
        return d
    t = _time_as_rate(v)
    if t is not None:
        if kind == "rate":
            review.append((code, "rate stored as time", "%s holds a time value; read as %s for the comparison. "
                           "Fix the cell to a number." % (ref, t)))
            return t
        hrs = Decimal(v.hour) + Decimal(v.minute) / 60 if not isinstance(v, dt.timedelta) else Decimal(v.total_seconds()) / 3600
        review.append((code, "quantity stored as time", "%s holds a time value; read as %s hours." % (ref, hrs.quantize(TOL))))
        return hrs
    if isinstance(v, str):
        m = NUM.search(v)
        parsed = Decimal(m.group(0)) if m else None
        review.append((code, "text %s" % ("rate" if kind == "rate" else "quantity"),
                       "%s holds text %r; best-effort number %s." % (ref, v.strip(), parsed if parsed is not None else "none")))
        return parsed
    return None


def _load_replay(path: Path, res: Resolver) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    for _n, r in read_table(path, ["carer", "carer_code", "bucket", "quantity", "rate", "amount"]):
        k = res.key(r["carer"])
        d = out.setdefault(k, {"code": r["carercode"], "lines": []})
        q = Decimal(r["quantity"]) if r["quantity"] else Decimal(0)
        rate = Decimal(r["rate"]) if r["rate"] else None
        amt = Decimal(r["amount"]) if r["amount"] else Decimal(0)
        d["lines"].append({"bucket": r["bucket"], "q": q, "rate": rate, "amount": amt, "used": False})
    return out


def _match(code: str, field: str, replay: Optional[Decimal], final: Optional[Decimal], note: str = "") -> Row:
    ok = replay is not None and final is not None and abs(replay - final) <= TOL
    return Row(code, field, replay, final, ok, note)


def run_compare(final_path: Path, replay_lines: Path, aliases: Optional[Path]):
    res = Resolver()
    if aliases is not None:
        from .inputs import load_aliases
        load_aliases(aliases, res, Issues())
    replay = _load_replay(replay_lines, res)
    try:
        wb = load_workbook(Path(final_path), data_only=True, read_only=True)
    except Exception:
        raise InputError("Cannot read %s as an xlsx workbook." % Path(final_path).name)
    try:
        ws = wb[wb.sheetnames[0]]
        sheet = [tuple(r) for r in ws.iter_rows(values_only=True)]
    finally:
        wb.close()

    rows: List[Row] = []
    review: List[Tuple[str, str, str]] = []
    seen: set = set()
    for idx, raw in enumerate(sheet[1:], start=2):
        cells = list(raw) + [None] * (16 - len(raw))
        parts = [clean(str(c)) for c in cells[1:4] if c is not None and clean(str(c))]
        if not parts:
            continue
        key = res.key(" ".join(parts))
        if key not in replay and len(parts) == 3:
            alt = res.key(parts[0] + " " + parts[2])
            key = alt if alt in replay else key
        if key not in replay:
            code = "FINAL-R%d" % idx
            review.append((code, "final sheet row not matched", "Row %d does not match any replay carer (add an alias)." % idx))
            rows.append(Row(code, "carer_present", "no", "yes", False, "final row %d" % idx))
            continue
        code = replay[key]["code"]
        seen.add(key)
        lines = replay[key]["lines"]

        def ref(col: str) -> str:
            return "%s%d" % (col, idx)

        # Hourly pairs: E/F, G/H, I/J (and flat-item pairs O/P) matched to replay lines.
        has_base = any(l["bucket"] == "base" for l in lines)
        has_rota = any(l["bucket"] == "rota_hours" for l in lines)

        def take(bucket: str, rate: Optional[Decimal] = None) -> Optional[dict]:
            for ln in lines:
                if ln["bucket"] == bucket and not ln["used"] and (rate is None or ln["rate"] == rate):
                    ln["used"] = True
                    return ln
            return None

        for n, (rc, qc) in enumerate((("E", "F"), ("G", "H"), ("I", "J"), ("O", "P")), start=1):
            rraw, qraw = cells[ord(rc) - 65], cells[ord(qc) - 65]
            kind = _flat_kind(rraw, qraw)
            if kind:
                rate_f, count_f = _first_num(rraw), _first_num(qraw)
                if rate_f is None or count_f is None:
                    review.append((code, "text flat item", "%s/%s: could not read rate and count." % (ref(rc), ref(qc))))
                    continue
                ln = take(kind)
                note = "text flat item %s x %s" % (rate_f, count_f)
                rows.append(_match(code, kind + "_rate", ln["rate"] if ln else None, rate_f, note))
                rows.append(_match(code, kind + "_count", ln["q"] if ln else None, count_f, note))
                continue
            if _is_manual(rraw, qraw):
                review.append((code, MANUAL, "%s/%s holds %r at rate %s." % (ref(rc), ref(qc), str(qraw).strip(), rraw)))
                rows.append(Row(code, "manual_item", None, None, False, "%s/%s" % (ref(rc), ref(qc)), review=True))
                continue
            if rc == "O":
                continue  # numeric O/P is handled as the best-effort flat total below
            rv = _parse_cell(rraw, ref(rc), code, "rate", review)
            qv = _parse_cell(qraw, ref(qc), code, "qty", review)
            if rv is None and qv is None:
                continue
            cand = None
            blank_ok = False
            if _is_al(qraw):
                cand = take("leave")
                blank_ok = True
            else:
                order = HOURLY_ORDER if has_base or not has_rota else ["rota_hours"] + [b for b in HOURLY_ORDER if b != "rota_hours"]
                for b in (order if rv is not None else []):
                    cand = take(b, rv)
                    if cand:
                        break
                if not cand and not has_base and has_rota:
                    cand = take("rota_hours")
                    blank_ok = True
            note = "replay line: %s" % cand["bucket"] if cand else "no unused replay hourly line at this rate"
            if cand and blank_ok and rv is None:
                rows.append(Row(code, "rate%d" % n, cand["rate"], None, True, "rate blank in final sheet; " + note))
            else:
                rows.append(_match(code, "rate%d" % n, cand["rate"] if cand else None, rv, note))
            rows.append(_match(code, "hours%d" % n, cand["q"] if cand else None, qv, note))
        for ln in lines:
            if ln["bucket"] in HOURLY_ORDER and not ln["used"] and ln["q"] != 0:
                rows.append(Row(code, "replay_only_" + ln["bucket"], ln["q"], None, False, "replay hourly line not found in final sheet"))

        # Mileage pairs.
        for (rc, qc, bucket, f1, f2) in (("K", "L", "mileage", "mileage_rate", "miles"),
                                          ("M", "N", "extra_mileage", "extra_mileage_rate", "extra_miles")):
            rv = _parse_cell(cells[ord(rc) - 65], ref(rc), code, "rate", review)
            qv = _parse_cell(cells[ord(qc) - 65], ref(qc), code, "qty", review)
            ln = next((l for l in lines if l["bucket"] == bucket), None)
            if rv is None and qv is None and ln is None:
                continue
            rows.append(_match(code, f1, ln["rate"] if ln else None, rv))
            rows.append(_match(code, f2, ln["q"] if ln else None, qv))

        # Numeric flat items in O/P: best-effort total against the replay amounts not already compared.
        flat_final: Optional[Decimal] = None
        for col in ("O", "P"):
            v = cells[ord(col) - 65]
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                flat_final = (flat_final or Decimal(0)) + Decimal(str(v))
        flat_replay = sum((l["amount"] for l in lines if l["bucket"] in ("sleep_in", "on_call") and not l["used"]), Decimal(0))
        if flat_final is not None or flat_replay:
            rows.append(_match(code, "flat_items", flat_replay, flat_final, "best effort: replay sleep-in and on-call amount against numbers in O and P"))

    for key, d in replay.items():
        if key not in seen:
            rows.append(Row(d["code"], "carer_present", "yes", "no", False, "replay carer has no row in the final sheet"))
    return rows, review


def write_compare(rows: List[Row], review: List[Tuple[str, str, str]], out: Path) -> None:
    from .outputs import COMPARE, COMPARE_REVIEW, _safe, write_csv
    fmt = lambda v: "" if v is None else str(v)
    write_csv(out / COMPARE, ["carer_code", "field", "replay_value", "final_value", "match", "note"],
              [[r.code, r.field, fmt(r.replay), fmt(r.final), "review" if r.review else ("yes" if r.ok else "no"), _safe(r.note)]
               for r in sorted(rows, key=lambda r: (r.code, r.field))])
    write_csv(out / COMPARE_REVIEW, ["carer_code", "item", "detail"], [[c, i, _safe(d)] for c, i, d in sorted(review)])


def summary(rows: List[Row], review: List[Tuple[str, str, str]]) -> str:
    per: Dict[str, Counter] = OrderedDict()
    for r in sorted((r for r in rows if not r.review), key=lambda r: r.field):
        c = per.setdefault(r.field, Counter())
        c["total"] += 1
        c["ok"] += 1 if r.ok else 0
    kinds = Counter(i for _c, i, _d in review)
    out = ["Compare: replay against the final payroll sheet (draft for review).",
           "Matched / compared per field:"]
    for f, c in per.items():
        out.append("  %-24s %3d / %3d" % (f, c["ok"], c["total"]))
    out.append("Manual items (not reproduced, review): %d" % kinds.get(MANUAL, 0))
    out.append("Rate stored as time (review): %d" % kinds.get("rate stored as time", 0))
    out.append("Text quantity (review): %d" % kinds.get("text quantity", 0))
    out.append("Review items: %d" % len(review))
    for k, n in sorted(kinds.items()):
        out.append("  %3d  %s" % (n, k))
    return "\n".join(out)
