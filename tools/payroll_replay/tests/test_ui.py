import http.client
import re
import threading
import uuid
from decimal import Decimal

import pytest
from conftest import NAMES, TOOL, booking, write_csv

from payroll_replay import cli, ui

PERIOD_DIR_ROOT = TOOL / ".test_out"


@pytest.fixture
def server():
    d = PERIOD_DIR_ROOT / ("ui" + uuid.uuid4().hex[:8])
    inputs = d / "inputs"
    inputs.mkdir(parents=True)
    from conftest import BOOKING_HEADER
    write_csv(inputs / "bookings1.csv", BOOKING_HEADER, [
        booking("1", "25/10/2026", "Test Carer A", dur="02:00"),
        booking("2", "26/10/2026", "Test Carer B", dur="01:30"),
        booking("3", "27/10/2026", "<script>alert(1)</script> Evil", dur="01:00"),
    ])
    write_csv(inputs / "rates.csv", ["carer", "effective_from", "hourly_rate"], [
        ("Test Carer A", "2026-01-01", "12"), ("Test Carer B", "2026-01-01", "13"),
        ("<script>alert(1)</script> Evil", "2026-01-01", "10")])
    a = cli._parser().parse_args(["ui", "--file-mode", "--period", "2026-11", "--period-dir", str(inputs), "--out", str(d / "out"), "--port", "0"])
    srv = ui.create_server(a)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv, inputs
    srv.shutdown()
    srv.server_close()
    import shutil
    shutil.rmtree(d, ignore_errors=True)


def req(srv, method, path, body=None, host=None, cookie=True, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
    h = {"Host": host or "127.0.0.1:%d" % srv.server_port}
    if cookie:
        h["Cookie"] = "%s=%s" % (ui.COOKIE, srv.token)
    h.update(headers or {})
    if body is not None:
        h["Content-Type"] = "application/x-www-form-urlencoded"
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read().decode()
    c.close()
    return r.status, data, r


def code_of(srv, name):
    st = srv.state
    k = [k for k, n in st.res.names.items() if n == name][0]
    return st.res.codes[k]


def post(srv, path, fields, **kw):
    fields = dict(fields, csrf=srv.csrf)
    from urllib.parse import urlencode
    return req(srv, "POST", path, urlencode(fields), **kw)


def test_token_and_host(server):
    srv, _ = server
    assert req(srv, "GET", "/", cookie=False)[0] == 403
    assert req(srv, "GET", "/", host="evil.example:%d" % srv.server_port)[0] == 403
    assert req(srv, "GET", "/", host="localhost:%d" % srv.server_port)[0] == 200
    s, _b, r = req(srv, "GET", "/?t=" + srv.token, cookie=False)
    assert s == 303 and ui.COOKIE in r.getheader("Set-Cookie")
    assert req(srv, "GET", "/?t=wrong", cookie=False)[0] == 403


def test_pages_render_with_totals(server):
    srv, _ = server
    s, body, _ = req(srv, "GET", "/")
    assert s == 200 and "Draft" in body and "nothing is paid" in body
    total = Decimal("2") * 12 + Decimal("1.5") * 13 + 10
    assert str(total.quantize(Decimal("0.01"))) in body
    s, body, _ = req(srv, "GET", "/carers")
    assert s == 200 and "Test Carer A" in body
    code = code_of(srv, "Test Carer A")
    s, body, _ = req(srv, "GET", "/carer/" + code)
    assert s == 200 and "24.00" in body
    assert req(srv, "GET", "/review")[0] == 200
    assert req(srv, "GET", "/adjustments")[0] == 200
    assert req(srv, "GET", "/carer/ZZ99")[0] == 404


def test_html_escaping(server):
    srv, _ = server
    for path in ("/carers", "/adjustments"):
        body = req(srv, "GET", path)[1]
        assert "<script>alert(1)" not in body
        assert "&lt;script&gt;alert(1)" in body
    code = code_of(srv, "<script>alert(1)</script> Evil")
    body = req(srv, "GET", "/carer/" + code)[1]
    assert "<script>alert" not in body


def test_post_requires_csrf(server):
    srv, inputs = server
    code = code_of(srv, "Test Carer A")
    f = {"carer": code, "minutes": "30", "reason": "r", "approved_by": "x"}
    from urllib.parse import urlencode
    assert req(srv, "POST", "/adjust/hours_adjustments", urlencode(f))[0] == 403
    assert req(srv, "POST", "/run", urlencode({}))[0] == 403
    assert req(srv, "POST", "/run", urlencode({"csrf": srv.csrf}), cookie=False)[0] == 403
    assert req(srv, "POST", "/run", urlencode({"csrf": srv.csrf}), headers={"Origin": "http://evil.example"})[0] == 403
    assert not (inputs / "hours_adjustments.csv").exists()


def test_add_hours_adjustment(server):
    srv, inputs = server
    code = code_of(srv, "Test Carer A")
    s, _b, r = post(srv, "/adjust/hours_adjustments", {"carer": code, "date": "2026-11-02", "minutes": "60",
                                                      "reason": "extra cover", "approved_by": "Test Manager"})
    assert s == 303 and r.getheader("Location").startswith("/carer/" + code)
    text = (inputs / "hours_adjustments.csv").read_text().splitlines()
    assert text[0] == "carer,date,minutes,reason,approved_by" and len(text) == 2
    body = req(srv, "GET", "/carer/" + code)[1]
    assert "<td class=\"n\">3.00</td>" in body  # 2h booked + 1h adjustment
    # second add appends, first row unchanged
    post(srv, "/adjust/hours_adjustments", {"carer": code, "minutes": "-30", "reason": "r", "approved_by": "x"})
    text2 = (inputs / "hours_adjustments.csv").read_text().splitlines()
    assert text2[:2] == text and len(text2) == 3
    assert "<td class=\"n\">2.50</td>" in req(srv, "GET", "/carer/" + code)[1]


def test_invalid_input_not_written(server):
    srv, inputs = server
    code = code_of(srv, "Test Carer A")
    good = {"carer": code, "date": "2026-11-02", "minutes": "60", "reason": "r", "approved_by": "x"}
    for bad in ({"date": "2026-12-25"}, {"reason": ""}, {"approved_by": ""}, {"minutes": "1.5"}, {"carer": "ZZ9"}):
        s, body, _ = post(srv, "/adjust/hours_adjustments", dict(good, **bad))
        assert s == 400 and "Nothing was saved" in body
    for kind, extra in (("mileage_adjustments", {"kind": "bogus"}), ("extra_mileage", {"date": "2026-10-01"})):
        s, _b, _ = post(srv, "/adjust/" + kind, dict(good, miles="3", **extra))
        assert s == 400
    assert not (inputs / "hours_adjustments.csv").exists()
    assert not (inputs / "mileage_adjustments.csv").exists()
    assert not (inputs / "extra_mileage.csv").exists()


def test_mileage_and_extra_forms_write(server):
    srv, inputs = server
    code = code_of(srv, "Test Carer B")
    f = {"carer": code, "date": "2026-11-05", "miles": "-4.5", "reason": "r", "approved_by": "x"}
    assert post(srv, "/adjust/mileage_adjustments", dict(f, kind="passenger"))[0] == 303
    assert post(srv, "/adjust/extra_mileage", dict(f, miles="10"))[0] == 303
    assert (inputs / "mileage_adjustments.csv").read_text().splitlines()[0] == "carer,date,miles,kind,reason,approved_by"
    assert (inputs / "extra_mileage.csv").read_text().splitlines()[0] == "carer,date,miles,reason,approved_by"
    assert "4.50" in req(srv, "GET", "/adjustments")[1] or "-4.5" in req(srv, "GET", "/adjustments")[1]


def test_run_button(server):
    srv, _ = server
    before = srv.state.runs
    s, _b, r = post(srv, "/run", {})
    assert s == 303 and srv.state.runs == before + 1


def test_refuses_unignored_out():
    a = cli._parser().parse_args(["ui", "--file-mode", "--period", "2026-11", "--out", str(TOOL / "tests" / "nope_out")])
    with pytest.raises(Exception):
        ui.create_server(a)


def test_compare_in_ui(server):
    from openpyxl import Workbook
    srv, inputs = server
    final = inputs.parent / "final.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["Id", "F", "M", "S", "Rate1", "Hours"])
    ws.append([1, "Test", None, "Carer A", 12, 2])   # matches
    ws.append([2, "Test", None, "Carer B", 13, 9])   # mismatch (replay 1.5 h)
    wb.save(final)
    a = cli._parser().parse_args(["ui", "--file-mode", "--period", "2026-11", "--period-dir", str(inputs),
                                  "--out", str(inputs.parent / "out2"), "--final", str(final), "--port", "0"])
    s2 = ui.create_server(a)
    threading.Thread(target=s2.serve_forever, daemon=True).start()
    try:
        body = req(s2, "GET", "/")[1]
        assert "Compare with the final sheet" in body
        carers = req(s2, "GET", "/carers")[1]
        assert 'class="bad"' in carers
        cb = code_of(s2, "Test Carer B")
        page = req(s2, "GET", "/carer/" + cb)[1]
        assert "mismatch" in page and "Compare: replay vs final sheet" in page
    finally:
        s2.shutdown()
        s2.server_close()


def test_origin_check_and_referrer_policy(server):
    srv, inputs = server
    from urllib.parse import urlencode
    own = "http://127.0.0.1:%d" % srv.server_port
    body = urlencode({"csrf": srv.csrf})
    st, _, r = req(srv, "POST", "/run", body, headers={"Origin": own})
    assert st != 403
    assert r.getheader("Referrer-Policy") == "same-origin"
    for bad in ("null", "http://evil.example"):
        st, text, r = req(srv, "POST", "/run", body, headers={"Origin": bad})
        assert st == 403 and "Cross-origin" in text
        assert r.getheader("Referrer-Policy") == "same-origin"
    st, page, r = req(srv, "GET", "/")
    assert r.getheader("Referrer-Policy") == "same-origin"
    assert 'name="referrer" content="same-origin"' in page
