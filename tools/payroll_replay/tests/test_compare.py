import csv
import datetime as dt

from conftest import booking, write_csv
from openpyxl import Workbook

from payroll_replay.cli import main
from payroll_replay.engine import run  # noqa: F401  (import check)
from test_cli import _args
from test_replay import _mileage_xlsx


def _final(path, rows):
    wb = Workbook()
    ws = wb.active
    ws.append(["Id", "Forename", "Middle", "Surname", "Rate1", "Hours", "Rate2", "Qty2", "Rate3", "Hrs3",
               "Rate4", "Miles", "Rate5", "Miles2", "Flat1", "Flat2"])
    for r in rows:
        ws.append(r)
    wb.save(path)
    return path


def test_compare(period, out_dir, tmp_path, capsys):
    period.add_bookings([booking("1", "25/10/2026", "Test Carer A", "10:00"),
                         booking("2", "26/10/2026", "Test Carer B", "04:00")])
    period.paths["mileage_report"] = _mileage_xlsx(tmp_path / "m.xlsx", [("Test Carer A", 100, 90, 80),
                                                                         ("Test Carer B", 50, 50, 50)])
    period.put("extra_mileage", ["carer", "date", "miles", "reason", "approved_by"],
               [("Test Carer A", "27/10/2026", "10", "trip", "Test Approver")])
    period.put("leave", ["carer", "days", "reason"], [("Test Carer B", "1", "x")])
    period.put("aliases", ["alias", "carer"], [("Carer B Test", "Test Carer B")])
    assert main(_args(period, out_dir)) == 0
    capsys.readouterr()
    final = _final(tmp_path / "final.xlsx", [
        [1, "Test", None, "Carer A", 12, 10, None, None, None, None, 0.35, 100, dt.time(0, 45), 10, None, None],
        [2, "Carer", "B", "Test", 13, 4, 13, "A/L 7.5", None, None, 0.35, "64.7m", None, None, None, None],
    ])
    assert main(["compare", "--replay-dir", str(out_dir), "--final", str(final),
                 "--aliases", str(period.paths["aliases"])]) == 0
    shown = capsys.readouterr().out
    assert "carer a" not in shown.lower() and "carer b" not in shown.lower()
    rows = list(csv.DictReader(open(out_dir / "compare.csv")))
    by = {(r["carer_code"], r["field"]): r for r in rows}
    codes = {r["carer"]: r["carer_code"] for r in csv.DictReader(open(out_dir / "pay_lines.csv"))}
    a, b = codes["Test Carer A"], codes["Test Carer B"]
    assert by[(a, "hours1")]["match"] == "yes" and by[(a, "rate1")]["match"] == "yes"
    assert by[(a, "miles")]["match"] == "yes"
    assert by[(a, "extra_mileage_rate")]["match"] == "yes"  # 00:45 read as 0.45
    assert by[(a, "extra_miles")]["match"] == "yes"
    assert by[(b, "hours2")]["match"] == "yes"  # A/L 7.5 vs leave line (1 day x 7.5h)
    assert by[(b, "miles")]["match"] == "no"  # 64.7 vs 50
    review = list(csv.DictReader(open(out_dir / "compare_review_items.csv")))
    kinds = {r["item"] for r in review}
    assert "rate stored as time" in kinds and "text quantity" in kinds
    assert any("64.7m" in r["detail"] for r in review)
    assert "matched" in shown.lower() and "hours1" in shown


def _pay_lines(path, rows):
    write_csv(path, ["carer", "carer_code", "bucket", "quantity", "unit", "rate", "amount", "notes"], rows)
    return path


def _compare(tmp_path, pay, final_rows):
    from payroll_replay.compare import run_compare, summary
    pl = _pay_lines(tmp_path / "pay_lines.csv", pay)
    fin = _final(tmp_path / "f.xlsx", final_rows)
    rows, review = run_compare(fin, pl, None)
    return {(r.code, r.field): r for r in rows}, review, summary(rows, review)


def test_compare_leave_blank_rate_and_rota_carer(tmp_path):
    pay = [("Test Carer A", "C01", "base", "10", "h", "12", "120", ""),
           ("Test Carer A", "C01", "leave", "37.5", "h", "12", "450", ""),
           ("Test Carer C", "C02", "rota_hours", "75", "h", "11", "825", ""),
           ("Test Carer C", "C02", "leave", "30", "h", "11", "330", "")]
    final = [[1, "Test", None, "Carer A", 12, 10, None, "A/L 37.5", None, None] + [None] * 6,
             # rota carer: leave first, rota hours second, rate cell for rota blank
             [2, "Test", None, "Carer C", 11, "A/L   30", None, 75] + [None] * 8]
    by, _rev, _s = _compare(tmp_path, pay, final)
    assert by[("C01", "hours2")].ok and by[("C01", "rate2")].ok
    assert "rate blank" in by[("C01", "rate2")].note
    assert by[("C02", "hours1")].ok and by[("C02", "rate1")].ok  # A/L paired with leave regardless of order
    assert by[("C02", "hours2")].ok and by[("C02", "rate2")].ok  # rota hours, rate blank
    assert not any(k[1].startswith("replay_only") for k in by)


def test_compare_text_flat_items_and_manual_item(tmp_path):
    pay = [("Test Carer A", "C01", "on_call", "15", "days", "30", "450", ""),
           ("Test Carer A", "C01", "sleep_in", "2", "nights", "60", "120", ""),
           ("Sample Person D", "C02", "base", "5", "h", "10", "50", "")]
    final = [[1, "Test", None, "Carer A", None, None, None, None, "£30 per day on call", "15 days",
              None, None, None, None, "£60 per night", "2 sleep ins"],
             [2, "Sample", None, "Person D", 10, 5, 0.5, "87 underpayment"] + [None] * 8]
    by, review, text = _compare(tmp_path, pay, final)
    assert all(by[("C01", f)].ok for f in ("on_call_rate", "on_call_count", "sleep_in_rate", "sleep_in_count"))
    assert not any(k[1] == "flat_items" for k in by)
    assert by[("C02", "manual_item")].review and not by[("C02", "manual_item")].ok
    assert not any(k[1] == "hours2" for k in by)
    assert any(i == "manual item in final sheet (not reproduced)" for _c, i, _d in review)
    assert "Manual items (not reproduced, review): 1" in text
    assert "text quantity" not in {i for _c, i, _d in review}


def test_compare_flat_count_mismatch(tmp_path):
    pay = [("Test Carer A", "C01", "on_call", "14", "days", "30", "420", "")]
    final = [[1, "Test", None, "Carer A"] + [None] * 10 + ["£30 per day on call", "15 days"]]
    by, _r, _s = _compare(tmp_path, pay, final)
    assert by[("C01", "on_call_rate")].ok and not by[("C01", "on_call_count")].ok
