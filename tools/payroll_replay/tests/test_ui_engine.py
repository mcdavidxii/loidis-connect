"""UI part 2: actions, decisions, engine pages. Synthetic data; routing is a fake."""

import csv
import shutil
import threading
import uuid
from urllib.parse import urlencode

import pytest
from conftest import TOOL, write_csv, write_snapshot
from test_part2 import HEAD2, bk2, shared_day
from test_plan import PLACES, table
from test_ui import PERIOD_DIR_ROOT, code_of, post, req

from payroll_replay import cli, ui
from payroll_replay.routing import FakeRouter, RouterSet


@pytest.fixture
def eserver(monkeypatch):
    d = PERIOD_DIR_ROOT / ("uie" + uuid.uuid4().hex[:8])
    inputs = d / "inputs"
    inputs.mkdir(parents=True)
    rows = shared_day("26/10/2026", 5) + [bk2("solo", "c4", "16:00:00", "Test Carer A", day="26/10/2026"),
                                            bk2("x1", "c1", "09:00:00", "Test Carer B", day="27/10/2026")]
    write_csv(inputs / "bookings1.csv", HEAD2, rows)
    write_csv(inputs / "rates.csv", ["carer", "effective_from", "hourly_rate"],
              [("Test Carer A", "2026-01-01", "12"), ("Test Carer B", "2026-01-01", "13")])
    snap = write_snapshot(d / "snap", [("a1", "Test", "Carer A", "", PLACES["HA"]), ("b1", "Test", "Carer B", "", PLACES["HB"])],
                          [("c1", PLACES["P1"]), ("c2", PLACES["P2"]), ("c3", PLACES["P3"]), ("c4", PLACES["P4"])])
    monkeypatch.setattr(cli, "osrm_routers", lambda urls: RouterSet(default=FakeRouter(table())))
    a = cli._parser().parse_args(["ui", "--file-mode", "--period", "2026-11", "--period-dir", str(inputs), "--out", str(d / "out"),
                                  "--snapshot-dir", str(snap), "--port", "0"])
    srv = ui.create_server(a)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, inputs
    srv.shutdown()
    srv.server_close()
    shutil.rmtree(d, ignore_errors=True)


def rows_of(path):
    return list(csv.DictReader(open(path)))


def cancel_fields(srv, **kw):
    ca = code_of(srv, "Test Carer A")
    f = {"booking": "26-1", "travelled_before_cancel": "no", "reason": "client cancelled", "entered_by": "Test Office"}
    f.update(kw)
    return f, ca


def test_memory_session_preserves_proposal_and_decision_flow(eserver):
    import copy

    original, inputs = eserver
    args = copy.copy(original.state.a)
    args.file_mode = False
    before = {p.relative_to(inputs.parent): p.read_bytes() for p in inputs.parent.rglob("*") if p.is_file()}
    srv = ui.create_server(args)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        fields, carer = cancel_fields(srv, booking="solo")
        fields["carers"] = carer
        assert post(srv, "/action/cancel_visit", fields)[0] == 303
        assert srv.state.error is None
        assert ui._action_rows(srv.state)[0][1]["actionid"] == "A0001"
        assert any(p.action_id == "A0001" for p in srv.state.plan.proposals)
        assert post(srv, "/decide", {"action_id": "A0001", "decision": "approved",
                                     "reason": "Synthetic review", "decided_by": "Test Manager"})[0] == 303
        assert srv.state.error is None
        assert [p.state for p in srv.state.plan.proposals if p.action_id == "A0001"] == ["approved"]
        assert req(srv, "GET", "/")[0] == 200
        assert req(srv, "GET", "/proposals")[0] == 200
        assert {p.relative_to(inputs.parent): p.read_bytes() for p in inputs.parent.rglob("*") if p.is_file()} == before
    finally:
        srv.shutdown()
        srv.server_close()


def test_new_posts_need_csrf_and_cookie(eserver):
    srv, inputs = eserver
    f, ca = cancel_fields(srv)
    body = urlencode(dict(f, carers=ca))
    for path in ("/action/cancel_visit", "/action/not_driving", "/action/add_carer_to_visit", "/decide"):
        assert req(srv, "POST", path, body)[0] == 403
        assert req(srv, "POST", path, body + "&csrf=" + srv.csrf, cookie=False)[0] == 403
        assert req(srv, "POST", path, body + "&csrf=" + srv.csrf, headers={"Origin": "http://evil.example"})[0] == 403
        assert req(srv, "POST", path, body + "&csrf=wrong")[0] == 403
    assert not (inputs / "actions.csv").exists() and not (inputs / "decisions.csv").exists()


def test_pages_render_and_nothing_recorded_by_get(eserver):
    srv, inputs = eserver
    ca = code_of(srv, "Test Carer A")
    for path in ("/proposals", "/suggestions", "/mileage", "/travel", "/carers", "/"):
        s, body, _ = req(srv, "GET", path)
        assert s == 200 and "nothing is paid" in body.lower(), path
    s, body, _ = req(srv, "GET", "/carer/" + ca)
    assert s == 200 and "Carer-days" in body and "Cancel visit" in body and "Not driving" in body and "Add carer to visit" in body
    assert "26-1" in body and "2026-10-26" in body
    s, body, _ = req(srv, "GET", "/suggestions")
    assert "Record not driving" in body and "fewer visits" in body or "unknown" in body
    # the forms open pre-filled and record nothing
    s, body, _ = req(srv, "GET", "/cancel?booking=26-1&carer=" + ca)
    assert s == 200 and 'action="/action/cancel_visit"' in body
    s, body, _ = req(srv, "GET", "/notdriving?carer=%s&date=2026-10-26&other=%s&driver=%s" % (ca, code_of(srv, "Test Carer B"), ca))
    assert s == 200 and 'name="bk"' in body and "26-0" in body
    assert req(srv, "GET", "/addcarer?booking=26-1")[0] == 200
    assert req(srv, "GET", "/cancel?booking=nope")[0] == 200  # a page saying the booking is not found
    assert not (inputs / "actions.csv").exists()
    # tokens and csrf only via the hidden field, never in links
    assert srv.token not in body


def test_cancel_visit_appends_exactly_one_row(eserver):
    srv, inputs = eserver
    f, ca = cancel_fields(srv)
    cb = code_of(srv, "Test Carer B")
    # both carers are on booking 26-1: default is all of them -> one row with a blank carer
    from urllib.parse import urlencode as ue
    body = ue([("csrf", srv.csrf)] + list(f.items()) + [("carers", ca), ("carers", cb)])
    s, _b, r = req(srv, "POST", "/action/cancel_visit", body)
    assert s == 303 and r.getheader("Location").startswith("/proposals?saved=A0001")
    rows = rows_of(inputs / "actions.csv")
    assert len(rows) == 1
    row = rows[0]
    assert (row["action_id"], row["kind"], row["booking_id"], row["date"], row["carer"]) == ("A0001", "cancel_visit", "26-1", "2026-10-26", "")
    assert (row["travelled_before_cancel"], row["entered_by"], row["reason"]) == ("no", "Test Office", "client cancelled")
    # the plan was re-run: a proposal exists, nothing approved
    props = [p for p in srv.state.plan.proposals if p.action_id == "A0001"]
    assert len(props) == 2 and all(p.state == "proposed" for p in props)
    assert "A0001" in req(srv, "GET", "/proposals")[1]


def test_cancel_one_carer_and_validation(eserver):
    srv, inputs = eserver
    f, ca = cancel_fields(srv)
    cb = code_of(srv, "Test Carer B")
    from urllib.parse import urlencode as ue

    def send(fields, carers):
        return req(srv, "POST", "/action/cancel_visit", ue([("csrf", srv.csrf)] + list(fields.items()) + [("carers", c) for c in carers]))
    for bad in (dict(f, reason=""), dict(f, entered_by=""), dict(f, booking="nope"), dict(f, travelled_before_cancel="maybe")):
        s, body, _ = send(bad, [ca])
        assert s == 400 and "Nothing was saved" in body
    assert send(f, [])[0] == 400  # no carer chosen
    assert send(f, ["ZZ99"])[0] == 400
    assert not (inputs / "actions.csv").exists()
    assert send(f, [ca])[0] == 303  # one of two carers: one row naming that carer
    rows = rows_of(inputs / "actions.csv")
    assert len(rows) == 1 and rows[0]["carer"] == "Test Carer A"


def test_not_driving_and_add_carer_forms(eserver):
    srv, inputs = eserver
    ca, cb = code_of(srv, "Test Carer A"), code_of(srv, "Test Carer B")
    from urllib.parse import urlencode as ue
    good = [("csrf", srv.csrf), ("date", "2026-10-26"), ("carer", ca), ("other_carer", cb), ("driver", cb), ("reason", "r"),
            ("entered_by", "Test Office"), ("bk_shown", "1")] + [("bk", "26-%d" % i) for i in range(5)]
    s, _b, r = req(srv, "POST", "/action/not_driving", ue(good))
    assert s == 303
    row = rows_of(inputs / "actions.csv")[0]
    assert (row["kind"], row["carer"], row["other_carer"], row["driver"], row["booking_ids"]) == (
        "not_driving", "Test Carer A", "Test Carer B", "Test Carer B", "")  # all shared visits: blank
    p = [p for p in srv.state.plan.proposals if p.action_id == "A0001"][0]
    assert p.key == srv.state.by_code[ca]  # driver is B, so A is the passenger
    # a driver who is neither carer, or a visit not shared, is refused
    for bad in ([x for x in good if x[0] != "driver"] + [("driver", "C99")], good + [("bk", "solo")]):
        assert req(srv, "POST", "/action/not_driving", ue(bad))[0] == 400
    # a subset of shared visits is written out
    sub = [x for x in good if x[0] != "bk"] + [("bk", "26-1"), ("bk", "26-2")]
    assert req(srv, "POST", "/action/not_driving", ue(sub))[0] == 303
    assert rows_of(inputs / "actions.csv")[1]["booking_ids"] == "26-1;26-2"
    # add carer to visit: solo visit belongs to A, so add B
    add = ue([("csrf", srv.csrf), ("booking", "solo"), ("carer", cb), ("reason", "r"), ("entered_by", "Test Office")])
    assert req(srv, "POST", "/action/add_carer_to_visit", add)[0] == 303
    assert rows_of(inputs / "actions.csv")[2]["kind"] == "add_carer_to_visit"
    again = ue([("csrf", srv.csrf), ("booking", "solo"), ("carer", ca), ("reason", "r"), ("entered_by", "T")])
    assert req(srv, "POST", "/action/add_carer_to_visit", again)[0] == 400  # already on it
    assert len(rows_of(inputs / "actions.csv")) == 3


def test_approve_appends_one_decision_and_changes_state(eserver):
    srv, inputs = eserver
    f, ca = cancel_fields(srv, booking="solo")
    from urllib.parse import urlencode as ue
    assert req(srv, "POST", "/action/cancel_visit", ue([("csrf", srv.csrf)] + list(f.items()) + [("carers", ca)]))[0] == 303
    d = {"action_id": "A0001", "decision": "approved", "decided_by": "Test Manager", "reason": "checked", "edited_miles": ""}
    s, _b, r = post(srv, "/decide", d)
    assert s == 303
    rows = rows_of(inputs / "decisions.csv")
    assert len(rows) == 1 and rows[0]["action_id"] == "A0001" and rows[0]["decision"] == "approved" and rows[0]["decided_by"] == "Test Manager"
    assert [p.state for p in srv.state.plan.proposals if p.action_id == "A0001"] == ["approved"]
    # a second decision appends (the latest wins); edited miles accepted on a single-proposal action
    assert post(srv, "/decide", dict(d, decision="rejected", edited_miles="-1.5"))[0] == 303
    rows = rows_of(inputs / "decisions.csv")
    assert len(rows) == 2 and rows[1]["edited_miles"] == "-1.5"
    assert [p.state for p in srv.state.plan.proposals if p.action_id == "A0001"] == ["rejected"]


def test_decisions_on_unknown_or_invalid_refused(eserver):
    srv, inputs = eserver
    d = {"action_id": "A0099", "decision": "approved", "decided_by": "Test Manager", "reason": "x"}
    assert post(srv, "/decide", d)[0] == 400
    assert not (inputs / "decisions.csv").exists()
    f, ca = cancel_fields(srv, booking="solo")
    from urllib.parse import urlencode as ue
    req(srv, "POST", "/action/cancel_visit", ue([("csrf", srv.csrf)] + list(f.items()) + [("carers", ca)]))
    ok = dict(d, action_id="A0001")
    for bad in (dict(ok, decided_by=""), dict(ok, reason=""), dict(ok, decision="maybe"), dict(ok, edited_miles="abc"), dict(ok, edited_miles="1e999")):
        s, body, _ = post(srv, "/decide", bad)
        assert s == 400 and "Nothing was saved" in body or "does not exist" in body
    assert not (inputs / "decisions.csv").exists()


def test_replace_supersedes_and_old_action_is_ignored(eserver):
    srv, inputs = eserver
    f, ca = cancel_fields(srv, booking="solo")
    from urllib.parse import urlencode as ue
    req(srv, "POST", "/action/cancel_visit", ue([("csrf", srv.csrf)] + list(f.items()) + [("carers", ca)]))
    s, body, _ = req(srv, "GET", "/replace?action=A0001")
    assert s == 200 and 'name="supersedes" value="A0001"' in body
    assert req(srv, "GET", "/replace?action=A0777")[0] == 404
    new = ue([("csrf", srv.csrf), ("supersedes", "A0001")] + list(dict(f, reason="changed my mind").items()) + [("carers", ca)])
    assert req(srv, "POST", "/action/cancel_visit", new)[0] == 303
    rows = rows_of(inputs / "actions.csv")
    assert len(rows) == 2 and rows[1]["supersedes"] == "A0001" and rows[0]["action_id"] == "A0001"
    ids = {p.action_id for p in srv.state.plan.proposals}
    assert ids == {"A0002"}  # the superseded one is not proposed
    # replacing something already replaced, or something unknown, is refused
    assert req(srv, "POST", "/action/cancel_visit", ue([("csrf", srv.csrf), ("supersedes", "A0001")] + list(f.items()) + [("carers", ca)]))[0] == 400
    # and the replaced action cannot be decided
    assert post(srv, "/decide", {"action_id": "A0001", "decision": "approved", "decided_by": "T", "reason": "r"})[0] == 400


def test_appends_never_rewrite_and_allow_list(eserver):
    srv, inputs = eserver
    assert set(ui.APPEND_FILES) == {"actions", "decisions"}
    f, ca = cancel_fields(srv, booking="solo")
    from urllib.parse import urlencode as ue
    send = lambda: req(srv, "POST", "/action/cancel_visit", ue([("csrf", srv.csrf)] + list(f.items()) + [("carers", ca)]))
    send()
    first = (inputs / "actions.csv").read_text()
    send()
    second = (inputs / "actions.csv").read_text()
    assert second.startswith(first) and len(rows_of(inputs / "actions.csv")) == 2
    # routes outside the fixed list do not exist
    assert req(srv, "POST", "/action/other", ue({"csrf": srv.csrf}))[0] == 404
    assert req(srv, "GET", "/static/../../etc/passwd")[0] in (403, 404)


def test_mileage_and_travel_pages_have_figures(eserver):
    srv, _ = eserver
    body = req(srv, "GET", "/mileage")[1]
    assert "Totals of known values" in body and "Office - rules mi" in body
    body = req(srv, "GET", "/travel")[1]
    assert "not a legal finding" in body and "Flat pay" in body


def test_local_itinerary_and_review_flow(eserver):
    srv, _ = eserver
    code = code_of(srv, "Test Carer A")
    s, html, _ = req(srv, "GET", "/carer/" + code)
    assert s == 200 and "Fake Client One" in html
    assert 'href="#day-2026-10-26-1"' in html and 'id="day-2026-10-26-1"' in html
    assert "09:00 – 10:00" in html and "Home → 1. Fake Client One" in html
    # home leg: no distance or minutes shown, only the not-paid label
    assert "Home → 1. Fake Client One</span><span>Home journey · not paid</span>" in html
    assert "Excluded from rules" not in html and "Included in rules" not in html
    assert "<summary>References</summary>Booking ID 26-0 · Client ID c1" in html
    assert "<th>Client id</th>" not in html
    assert "Fake Client Two" in req(srv, "GET", "/cancel?booking=26-1&carer=" + code)[1]
    assert "Fake Client Two" in req(srv, "GET", "/addcarer?booking=26-1")[1]
    assert "Fake Client One" in req(srv, "GET", "/notdriving?carer=%s&date=2026-10-26&other=%s" %
                                   (code, code_of(srv, "Test Carer B")))[1]
    assert 'href="/final"' in req(srv, "GET", "/mileage")[1]
    s, body, _ = req(srv, "GET", "/final")
    assert s == 200 and "Step 7 of 8" in body and "Totals per carer" in body
    assert "Fake Client" not in body and "Test Carer A" in body  # totals per carer by name, never client names


def test_itinerary_overnight_ties_missing_and_escaped_names():
    from datetime import date
    from payroll_replay import itinerary
    from payroll_replay.days import CarerDay, Visit

    day = date(2026, 10, 26)
    visits = [Visit(str(n), "c", day, start, 90, "Visit", n == 1, None, None)
              for n, start in enumerate([1380, 1380, None])]
    cd = CarerDay("test", day, None, None, visits, ambiguous=True)
    html = itinerary.day_panel(cd, {"0": "<b>Demo</b>"}, lambda v: "", "", "")
    assert "23:00 – 00:30 (+1d)" in html and "Overlapping booking" in html
    assert "Time unavailable" in html and html.count('class="stop"') == 3
    from types import SimpleNamespace
    chart = itinerary.roster([(day, cd)], {}, {v.booking_id: SimpleNamespace(carers=["A"]) for v in visits})
    assert chart.count('class="visit-block') == 2 and 'data-rows="2"' in chart
    assert 'data-end="25"' in chart and 'data-start="4"' in chart
    assert 'data-zoom="96"' in chart and "bt-other cancelled" in chart
    assert "Client name unavailable" in html and "Cancelled" in html
    assert "<b>Demo</b>" not in html and "&lt;b&gt;Demo&lt;/b&gt;" in html
