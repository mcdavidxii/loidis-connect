import re
"""Default UI sessions never persist edits or derived payroll reports."""

from decimal import Decimal

from conftest import booking
from payroll_replay import cli, ui


def test_default_session_adjustment_is_transient(period, tmp_path, monkeypatch):
    period.add_bookings([booking("synthetic-1", "25/10/2026", "Test Carer A", dur="02:00")])
    period.put("hours_adjustments", ["carer", "date", "minutes", "reason", "approved_by"],
               [["Test Carer A", "2026-10-25", "30", "Synthetic adjustment", "Test Office"]])
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    args = cli._parser().parse_args(["ui", "--period", "2026-11", "--period-dir", str(tmp_path),
                                     "--out", str(tmp_path / "must-not-exist"), "--no-routing", "--port", "0"])
    def no_disk_output(*a, **kw):
        raise AssertionError("Memory mode must not create an output directory")
    monkeypatch.setattr(ui.outputs, "check_output_dir", no_disk_output)
    srv = ui.create_server(args)
    try:
        st = srv.state
        assert not st.file_mode
        assert "Memory-only session" in ui.render_overview(st, "")
        assert "Input files remain unchanged" in ui.render_adjustments(st, "")
        assert 'aria-current="page"' in ui.render_carers(st)
        assert re.search(r"Known rules miles</div><div class=\"v\">—<", ui.render_mileage(st))
        code = next(c for k, c in st.res.codes.items() if st.res.names[k] == "Test Carer A")
        vals, errors = ui.validate_form("hours_adjustments", {
            "carer": code, "date": "2026-10-25", "minutes": "60",
            "reason": "Synthetic extra cover", "approved_by": "Test Office"}, st)
        assert not errors
        ui.append_row(ui._form_path(st, "hours_adjustments"), ui.FORMS["hours_adjustments"][1], vals)
        st.run()
        assert st.error is None
        assert sum(l.quantity for l in st.res.lines if l.bucket == "base") == Decimal("3.5")
        assert len(ui.read_raw(ui._form_path(st, "hours_adjustments"))[1]) == 2
        assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    finally:
        srv.server_close()
    restarted = ui.create_server(args)
    try:
        assert sum(l.quantity for l in restarted.state.res.lines if l.bucket == "base") == Decimal("2.5")
    finally:
        restarted.server_close()


def test_session_actions_and_decisions_are_memory_only(period, tmp_path):
    period.add_bookings([booking("synthetic-1", "25/10/2026", "Test Carer A")])
    args = cli._parser().parse_args(["ui", "--period", "2026-11", "--period-dir", str(tmp_path),
                                     "--no-routing", "--port", "0"])
    srv = ui.create_server(args)
    try:
        st = srv.state
        ui.append_checked(st, "actions", {"action_id": "A0001", "kind": "cancel_visit"})
        ui.append_checked(st, "decisions", {"action_id": "A0001", "decision": "rejected"})
        assert ui._action_rows(st)[0][1]["actionid"] == "A0001"
        assert ui._decision_rows(st)[0][1]["decision"] == "rejected"
        assert not (tmp_path / "actions.csv").exists()
        assert not (tmp_path / "decisions.csv").exists()
        assert not (tmp_path / "out").exists()
    finally:
        srv.server_close()


def test_compare_uses_session_report_without_disk_output(period, tmp_path):
    from openpyxl import Workbook

    period.add_bookings([booking("synthetic-1", "25/10/2026", "Test Carer A", dur="02:00")])
    final = tmp_path / "final.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["Id", "F", "M", "S", "Rate1", "Hours"])
    ws.append([1, "Test", None, "Carer A", 12, 2])
    wb.save(final)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    args = cli._parser().parse_args(["ui", "--period", "2026-11", "--period-dir", str(tmp_path),
                                     "--final", str(final), "--no-routing", "--port", "0"])
    srv = ui.create_server(args)
    try:
        assert srv.state.cmp_rows
        assert any(r.ok and r.field == "hours1" for r in srv.state.cmp_rows)
        assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    finally:
        srv.server_close()
