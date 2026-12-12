from decimal import Decimal as D

from conftest import booking, hours, items, lines

from payroll_replay.util import period_bounds

A = "test carer a"
B = "test carer b"


def test_period_bounds():
    assert period_bounds("2026-11") == (__import__("datetime").date(2026, 10, 24), __import__("datetime").date(2026, 11, 23))
    assert period_bounds("2027-01")[0].isoformat() == "2026-12-24"


def test_period_boundaries(period):
    period.add_bookings([
        booking("1", "24/10/2026", "Test Carer A"),   # first day: in
        booking("2", "23/11/2026", "Test Carer A"),   # last day: in
        booking("3", "23/10/2026", "Test Carer A"),   # before: out
        booking("4", "24/11/2026", "Test Carer A"),   # the 24th after: out
    ])
    inp, res = period.run()
    assert res.bookings_in_period == 2
    assert hours(res, A, "base") == D("2.00")


def test_dedupe_last_file_wins(period):
    period.add_bookings([booking("1", "25/10/2026", "Test Carer A", "01:00"),
                         booking("2", "25/10/2026", "Test Carer A", "01:00")])
    period.add_bookings([booking("1", "25/10/2026", "Test Carer A", "03:00")])
    inp, res = period.run()
    assert inp.conflicts == 1
    assert res.bookings_in_period == 2
    assert hours(res, A, "base") == D("4.00")  # 3h (later file) + 1h
    assert "conflicting duplicate BookingIds" in items(res)


def test_identical_duplicates_not_a_conflict(period):
    row = booking("1", "25/10/2026", "Test Carer A")
    period.add_bookings([row])
    period.add_bookings([row])
    inp, res = period.run()
    assert inp.conflicts == 0
    assert hours(res, A, "base") == D("1.00")


def test_double_up_full_for_each_and_cancelled_setting(period):
    period.add_bookings([booking("1", "25/10/2026", "Test Carer A, Test Carer B", "02:00"),
                         booking("2", "26/10/2026", "Test Carer A", "01:00", cancelled="Yes")])
    _, res = period.run()
    assert hours(res, A, "base") == D("3.00") and hours(res, B, "base") == D("2.00")
    assert res.cancelled_included == 1
    period.settings('{"include_cancelled": false}')
    _, res = period.run()
    assert hours(res, A, "base") == D("2.00")
    assert res.cancelled_excluded == 1


def test_waking_and_sleep_in_removed_from_base(period):
    period.add_bookings([
        booking("1", "25/10/2026", "Test Carer A", "04:00"),
        booking("2", "26/10/2026", "Test Carer A", "08:00", btype="Waking Night"),
        booking("3", "27/10/2026", "Test Carer A", "09:00", btype="Sleeping Night"),
        booking("4", "28/10/2026", "Test Carer A", "09:00", btype="Sleeping Night"),
        booking("5", "29/10/2026", "Test Carer A", "02:00", btype="Office"),
    ])
    _, res = period.run()
    assert hours(res, A, "base") == D("6.00")  # 4 + office 2
    wn = lines(res, A, "waking_night")[0]
    assert (wn.quantity, wn.rate, wn.amount) == (D("8.00"), D("14"), D("112.00"))
    sl = lines(res, A, "sleep_in")[0]
    assert (sl.quantity, sl.amount) == (D("2"), D("120.00"))


def test_baseline_mode(period):
    period.add_bookings([
        booking("1", "25/10/2026", "Test Carer A", "10:00"),
        booking("2", "26/10/2026", "Test Carer A", "08:00", btype="Waking Night"),
        booking("3", "27/10/2026", "Test Carer A", "09:00", btype="Sleeping Night"),
    ])  # bookings total 27h
    period.put("baseline", ["carer", "booked_hours"], [("Test Carer A", "30")])
    period.put("hours_adjustments", ["carer", "date", "minutes", "reason", "approved_by"],
               [("Test Carer A", "", "-90", "test", "Test Approver")])
    inp, res = period.run()
    # 30h baseline + (-1.5h) - 8h waking - 9h sleep-in = 11.5h
    assert hours(res, A, "base") == D("11.50")
    row = res.baseline_rows[0]
    assert row["baseline_h"] == D("30.00") and row["bookings_total_h"] == D("27.00") and row["diff_h"] == D("3.00")
    assert any("baseline" in l.notes for l in lines(res, A, "base"))


def test_mid_period_rate_change_splits_by_date(period):
    period.add_rates([("Test Carer A", "2026-01-01", "12"), ("Test Carer A", "2026-11-10", "13")])
    period.add_bookings([booking("1", "25/10/2026", "Test Carer A", "02:00"),
                         booking("2", "09/11/2026", "Test Carer A", "01:00"),
                         booking("3", "10/11/2026", "Test Carer A", "03:00")])
    _, res = period.run()
    base = sorted(lines(res, A, "base"), key=lambda l: l.rate)
    assert [(l.rate, l.quantity, l.amount) for l in base] == [(D("12"), D("3.00"), D("36.00")), (D("13"), D("3.00"), D("39.00"))]


def test_baseline_difference_goes_to_last_rate_period(period):
    period.add_rates([("Test Carer A", "2026-01-01", "12"), ("Test Carer A", "2026-11-10", "13")])
    period.add_bookings([booking("1", "25/10/2026", "Test Carer A", "02:00"),
                         booking("2", "10/11/2026", "Test Carer A", "03:00")])
    period.put("baseline", ["carer", "booked_hours"], [("Test Carer A", "6")])
    _, res = period.run()
    base = sorted(lines(res, A, "base"), key=lambda l: l.rate)
    assert [l.quantity for l in base] == [D("2.00"), D("4.00")]


def test_leave_uses_rate_on_period_end(period):
    period.add_rates([("Test Carer A", "2026-01-01", "12"), ("Test Carer A", "2026-11-10", "13")])
    period.add_bookings([booking("1", "25/10/2026", "Test Carer A")])
    period.put("leave", ["carer", "days", "reason"], [("Test Carer A", "2", "annual leave")])
    _, res = period.run()
    lv = lines(res, A, "leave")[0]
    assert (lv.quantity, lv.rate, lv.amount) == (D("15.00"), D("13"), D("195.00"))


def test_rota_paid_not_from_bookings(period):
    period.add_bookings([booking("1", "25/10/2026", "Test Carer C", "05:00")])
    period.put("rota_paid", ["carer", "shifts", "hours_per_shift", "hourly_rate", "on_call_days"],
               [("Test Carer C", "10", "7.5", "12", "4")])
    _, res = period.run()
    assert not lines(res, "test carer c", "base")
    assert lines(res, "test carer c", "rota_hours")[0].amount == D("900.00")
    assert lines(res, "test carer c", "on_call")[0].amount == D("120.00")
    assert "rota-paid carer has bookings" in items(res)


def _mileage_xlsx(path, rows):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Mileage"
    ws.append(["Mileage report"])
    ws.append(["Team: Test Team"])
    ws.append([])
    ws.append([None, None, "Booked", None, "Payable", None, "Paid", None])
    ws.append(["Carer", "Period", "Miles", "Travel Time", "Miles", "Travel Time", "Miles", "Travel Time"])
    for name, booked, payable, paid in rows:
        ws.append([name, "24 Oct 2026 - 23 Nov 2026", booked, 1.5, payable, 1.4, paid, 1.3])
    ws.append(["Totals", None, 999, 9, 999, 9, 999, 9])
    wb.save(path)
    return path


def test_mileage_report_adjustments_extra_and_negative_guard(period, tmp_path):
    period.add_bookings([booking("1", "25/10/2026", "Test Carer A"), booking("2", "25/10/2026", "Test Carer B")])
    period.paths["mileage_report"] = _mileage_xlsx(tmp_path / "m.xlsx", [
        ("Test Carer A", 100.5, 90, 80), ("Test Carer B", 10, 10, 10), ("Test Carer Z", 5, 5, 5)])
    period.put("mileage_adjustments", ["carer", "date", "miles", "kind", "reason", "approved_by"],
               [("Test Carer A", "26/10/2026", "-20.5", "passenger", "shared car", "Test Approver"),
                ("Test Carer B", "26/10/2026", "-15", "cancelled", "cancelled visit", "Test Approver")])
    period.put("extra_mileage", ["carer", "date", "miles", "reason", "approved_by"],
               [("Test Carer A", "27/10/2026", "10", "trip", "Test Approver")])
    _, res = period.run()
    m = lines(res, A, "mileage")[0]
    assert (m.quantity, m.amount) == (D("80.0"), D("28.00"))  # (100.5 - 20.5) * 0.35
    e = lines(res, A, "extra_mileage")[0]
    assert (e.quantity, e.amount) == (D("10"), D("4.50"))
    mb = lines(res, B, "mileage")[0]
    assert mb.quantity == D("0") and mb.amount == D("0.00")  # clamped, not negative
    assert "negative mileage" in items(res)
    assert "unresolved carer name" in items(res)  # Test Carer Z


def test_alias_resolution_and_unresolved_name(period):
    period.add_bookings([booking("1", "25/10/2026", "Carer A Test", "02:00"),
                         booking("2", "26/10/2026", "Test  Carer A", "01:00")])  # internal double space
    period.put("aliases", ["alias", "carer"], [("Carer A Test", "Test Carer A")])
    period.put("leave", ["carer", "days", "reason"], [("Nobody Known", "1", "x")])
    inp, res = period.run()
    assert hours(res, A, "base") == D("3.00")
    assert "unresolved carer name" in items(res)
    unresolved = [k for k, c in res.codes.items() if c.startswith("U")]
    assert unresolved == ["nobody known"]


def test_missing_rate_and_negative_quantity_flagged(period):
    period.add_bookings([booking("1", "25/10/2026", "Brand New Carer", "02:00")])
    period.put("hours_adjustments", ["carer", "date", "minutes", "reason", "approved_by"],
               [("Brand New Carer", "", "-600", "", "")])
    _, res = period.run()
    its = items(res)
    assert "no rate" in its and "negative quantity" in its and "adjustment without reason or approver" in its
    assert lines(res, "brand new carer", "base")[0].amount is None


def test_adjustment_outside_period_not_applied(period):
    period.add_bookings([booking("1", "25/10/2026", "Test Carer A", "02:00")])
    period.put("hours_adjustments", ["carer", "date", "minutes", "reason", "approved_by"],
               [("Test Carer A", "01/01/2026", "60", "x", "y")])
    _, res = period.run()
    assert hours(res, A, "base") == D("2.00")
    assert "adjustment outside period" in items(res)


def test_codes_follow_sorted_carer_key(period):
    period.add_bookings([booking("1", "25/10/2026", "Test Carer B"), booking("2", "25/10/2026", "Sample Person D")])
    _, res = period.run()
    assert res.codes["sample person d"] == "C01" and res.codes["test carer b"] == "C03"


def test_mileage_report_comma_name_and_totals_row(period, tmp_path):
    from payroll_replay.mileage_report import read_mileage_report
    from payroll_replay.model import Issues
    path = _mileage_xlsx(tmp_path / "m.xlsx", [("Carer, Test", 12.5, 11, 10), ("Test Carer B", 7, 7, 7)])
    issues = Issues()
    got = read_mileage_report(path, issues)
    assert [r.name for r in got] == ["Carer, Test", "Test Carer B"]
    assert [r.booked for r in got] == [D("12.5"), D("7")]
