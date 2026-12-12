"""Payroll engine part 2: suggestions, passenger check, journal reader, fixes. Synthetic data only."""

import csv
import http.server
import threading
from datetime import date, datetime, time
from decimal import Decimal as D

import pytest
from conftest import write_csv
from test_plan import A, B, HEADER, PLACES, Env, bk

from payroll_replay import cli, engine, evidence, outputs, plan as planner, reports, suggest
from payroll_replay.routing import FakeRouter, OsrmRouter
from payroll_replay.util import InputError

SENTINEL = "ZZSENTINELZZ-note-text"
HEAD2 = HEADER + ["ClientName"]
CLIENT_NAMES = {"c1": "Fake Client One", "c2": "Fake Client Two", "c3": "Fake Client Three", "c4": "Fake Client Four"}
CLIENT_JOURNAL = {"c1": "One, Fake Client", "c2": "Fake Two Client".replace("Two Client", "Client Two"),
                  "c3": "Fake Client Three", "c4": "Fake Client Four"}
BOTH = "Test Carer A, Test Carer B"


def bk2(bid, client, start, carers, day="26/10/2026", **kw):
    return bk(bid, client, start, carers, day=day, **kw) + [CLIENT_NAMES[client]]


def shared_day(day, n=5, carers=BOTH, prefix=None):
    """n shared visits, one hour apart, from 09:00."""
    prefix = prefix or day[:2]
    cl = ["c1", "c2", "c3", "c4", "c1", "c2"]
    return [bk2("%s-%d" % (prefix, i), cl[i], "%02d:00:00" % (9 + i), carers, day=day) for i in range(n)]


def make_env(tmp_path, bookings, **extra):
    e = Env(tmp_path)
    e.header = HEAD2
    e.bookings = bookings
    e.clients = e.clients + []
    e.extra = extra
    return e


def write_journal(path, rows, content_first=False, header_row=3, sheet="Client Journal"):
    """rows: (date, time, client, type, author). Content holds a sentinel in every row."""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.cell(1, 1, "Client Journal report")
    for r in range(2, header_row):
        ws.cell(r, 1, "")
    cols = (["Group", "Date", "Time", "Client", "Type", "Categories", "Attachments", "Author", "Content"] if not content_first
            else ["Group", "Content", "Date", "Time", "Client", "Type", "Categories", "Attachments", "Author"])
    for i, c in enumerate(cols, start=1):
        ws.cell(header_row, i, c)
    for n, (d, t, cl, ty, au) in enumerate(rows, start=header_row + 1):
        vals = {"Group": "g", "Date": d, "Time": t, "Client": cl, "Type": ty, "Categories": SENTINEL, "Attachments": SENTINEL,
                "Author": au, "Content": SENTINEL}
        for i, c in enumerate(cols, start=1):
            ws.cell(n, i, vals[c])
    wb.save(path)
    return path


def notes_for(client_key, day, who, times, ty="Visit Note"):
    return [(day, t, CLIENT_JOURNAL[client_key], ty, who) for t in times]


def pair_one(e):
    e.run()
    return e.plan.suggestions


# ------------------------------------------------------------------ pair-days
def test_pair_day_detection(tmp_path):
    rows = shared_day("26/10/2026", 5)  # 5 of 5 shared: a pair-day
    # 27th: A has 5 visits, only 3 shared with B (60%): not a pair-day
    rows += [bk2("27-%d" % i, "c1", "%02d:00:00" % (9 + i), BOTH if i < 3 else "Test Carer A", day="27/10/2026") for i in range(5)]
    # 28th: 4 shared visits: below the minimum
    rows += shared_day("28/10/2026", 4)
    e = make_env(tmp_path, rows)
    sugg = pair_one(e)
    assert [(s.day, s.a, s.b, len(s.shared)) for s in sugg] == [(date(2026, 10, 26), A, B, 5)]
    assert sugg[0].shared == ["26-0", "26-1", "26-2", "26-3", "26-4"]


def test_pair_day_threshold_settings(tmp_path):
    rows = shared_day("28/10/2026", 4)
    e = make_env(tmp_path, rows)
    e.settings = {"pair_day_min_visits": 4}
    assert len(pair_one(e)) == 1
    rows2 = [bk2("27-%d" % i, "c1", "%02d:00:00" % (9 + i), BOTH if i < 4 else "Test Carer A", day="27/10/2026") for i in range(5)]
    e = make_env(tmp_path, rows2)  # 4 of 5 = 80% exactly: a pair-day
    assert len(pair_one(e)) == 1
    e.settings = {"pair_day_min_share": 0.9}
    assert len(pair_one(e)) == 0


# ------------------------------------------------------------------ note writer
def journal_env(tmp_path, notes, extra_rows=None):
    j = write_journal(tmp_path / "j.xlsx", notes)
    e = make_env(tmp_path, shared_day("26/10/2026", 5), journal=[j])
    return e


def test_note_writer_one_writer(tmp_path):
    d = date(2026, 10, 26)
    notes = [(d, time(9 + i, 30), CLIENT_JOURNAL[c], "Visit Note", "Carer A, Test") for i, c in enumerate(["c1", "c2", "c3"])]
    e = journal_env(tmp_path, notes)
    (s,) = pair_one(e)
    assert (s.passenger, s.test) == (A, "note writer")  # the writer is the passenger
    assert (s.evidence.visit_a, s.evidence.visit_b) == (3, 0)


def test_note_writer_other_carer_and_two_thirds(tmp_path):
    d = date(2026, 10, 26)
    notes = notes_for("c1", d, "Test Carer B", [time(9, 30)]) + notes_for("c2", d, "test carer b", [time(10, 30)]) + \
        notes_for("c3", d, "Test Carer A", [time(11, 30)])
    e = journal_env(tmp_path, notes)
    (s,) = pair_one(e)
    assert (s.passenger, s.test) == (B, "note writer")  # 2 of 3 notes by B
    assert (s.evidence.visit_a, s.evidence.visit_b) == (1, 2)


def test_note_writer_both_equal_falls_through(tmp_path):
    d = date(2026, 10, 26)
    notes = notes_for("c1", d, "Test Carer A", [time(9, 30)]) + notes_for("c2", d, "Test Carer B", [time(10, 30)])
    e = journal_env(tmp_path, notes)
    (s,) = pair_one(e)
    assert s.test == "unknown" and s.passenger is None  # no history, equal visits
    assert (s.evidence.visit_a, s.evidence.visit_b) == (1, 1)


def test_note_writer_neither_and_out_of_window_times(tmp_path):
    d = date(2026, 10, 26)
    # c1 visit is 09:00-10:00, window 08:45 to 11:00. A note at 11:01 or 08:44 is outside; a wrong client or wrong day is not a match
    notes = [(d, time(11, 1), CLIENT_JOURNAL["c1"], "Visit Note", "Test Carer A"),
             (d, time(8, 44), CLIENT_JOURNAL["c1"], "Visit Note", "Test Carer A"),
             (d, time(9, 30), "Someone Else", "Visit Note", "Test Carer A"),
             (date(2026, 10, 27), time(9, 30), CLIENT_JOURNAL["c1"], "Visit Note", "Test Carer A"),
             (d, "not a time", CLIENT_JOURNAL["c1"], "Visit Note", "Test Carer A")]
    e = journal_env(tmp_path, notes)
    (s,) = pair_one(e)
    assert (s.evidence.visit_a, s.evidence.visit_b) == (0, 0) and s.test == "unknown"
    # edges of the window do count: 08:45 and 11:00 for the first visit
    e = journal_env(tmp_path, [(d, time(8, 45), CLIENT_JOURNAL["c1"], "Visit Note", "Test Carer A"),
                               (d, time(11, 0), CLIENT_JOURNAL["c1"], "Visit Note", "Test Carer A")])
    assert pair_one(e)[0].evidence.visit_a == 2


def test_other_note_types_counted_apart_and_do_not_decide(tmp_path):
    d = date(2026, 10, 26)
    notes = notes_for("c1", d, "Test Carer A", [time(10, 5)], ty="Departure Comment") + \
        notes_for("c2", d, "Test Carer A", [time(11, 5)], ty="Handover Note") + \
        notes_for("c3", d, "Test Carer A", [time(12, 5)], ty="Something Else")
    e = journal_env(tmp_path, notes)
    (s,) = pair_one(e)
    assert (s.evidence.visit_a, s.evidence.other_a) == (0, 2) and s.test == "unknown"


# ------------------------------------------------------------------ pair history and fewer visits
def test_pair_history_excludes_tested_date_and_ties():
    d1, d2, d3 = date(2026, 10, 24), date(2026, 10, 25), date(2026, 10, 26)
    pair = frozenset((A, B))
    hist = [(d1, pair, A), (d2, pair, A), (d3, pair, B)]
    assert suggest.pair_history(hist, d3, A, B) == A  # B's own date left out
    assert suggest.pair_history(hist, d1, A, B) is None  # A once, B once on the other dates: tie
    assert suggest.pair_history(hist, date(2026, 11, 1), A, B) == A  # A twice, B once
    assert suggest.pair_history([], d1, A, B) is None
    assert suggest.pair_history(hist, d1, A, "z") is None


def solo_day(day, a_extra):
    rows = shared_day(day, 5)
    rows += [bk2("%s-solo%d" % (day[:2], i), "c4", "%02d:00:00" % (15 + i), "Test Carer A", day=day) for i in range(a_extra)]
    return rows


def test_fewer_visits_fallback_and_tie_unknown(tmp_path):
    # A has 5 shared + 1 solo = 6 visits; B has 5 (87% pair-day for A: 5/6 = 83%): B has fewer, so B is the passenger
    e = make_env(tmp_path, solo_day("26/10/2026", 1))
    (s,) = pair_one(e)
    assert (s.passenger, s.test) == (B, "fewer visits")
    e = make_env(tmp_path, solo_day("26/10/2026", 0))  # 5 and 5: tie
    (s,) = pair_one(e)
    assert (s.passenger, s.test) == (None, "unknown")


def log_csv(path, rows):
    header = ["date", "team", "carer_a_name", "carer_b_name", "carer_a_id", "carer_b_id", "visits_a", "visits_b", "shared_visits",
              "pair_day", "logged_passenger_name", "logged_passenger_id", "log_name_cell", "log_miles_cell", "logged_miles",
              "rule_predictions", "note"]
    out = []
    for d, na, nb, pn, miles in rows:
        out.append([d, "Dorchester", na, nb, "Carer#1", "Carer#2", "", "", "", "Y", pn, ("Carer#1" if pn == na else "Carer#2") if pn else "",
                    "", "", miles, "", ""])
    return write_csv(path, header, out)


def test_history_from_approved_actions_and_cascade_order(tmp_path):
    # Two earlier days approved as "A was the passenger"; today fewer visits (B) decides ahead of pair history (A)
    rows = shared_day("24/10/2026", 5) + shared_day("25/10/2026", 5) + solo_day("26/10/2026", 1)
    e = make_env(tmp_path, rows)
    e.actions = [["X%d" % i, "not_driving", d, "", "", "Test Carer A", "Test Carer B", "Test Carer B", "", "r", "T", "2026-12-12 10:00", ""]
                 for i, d in ((1, "24/10/2026"), (2, "25/10/2026"))]
    e.decisions = [[a[0], "approved", "", "ok", "Checker", "2026-12-12 11:00"] for a in e.actions]
    e.run()
    s = [x for x in e.plan.suggestions if x.day == date(2026, 10, 26)][0]
    assert (s.passenger, s.test) == (B, "fewer visits")


# ------------------------------------------------------------------ passenger check
def test_passenger_check_counts(tmp_path):
    rows = shared_day("24/10/2026", 5) + shared_day("25/10/2026", 5) + shared_day("26/10/2026", 5)
    log = log_csv(tmp_path / "log.csv", [("2026-10-24", "Test Carer A", "Test Carer B", "Test Carer A", "6"),
                                         ("2026-10-25", "Test Carer A", "Test Carer B", "Test Carer A", "6"),
                                         ("2026-10-26", "Test Carer B", "Test Carer A", "Test Carer B", "7.5"),
                                         ("2026-10-27", "Test Carer A", "Test Carer B", "", "")])  # no logged passenger: ignored
    e = make_env(tmp_path, rows, passenger_log=log)
    e.run()
    chk = e.plan.check
    assert len(chk) == 3 and e.plan.have_log and not e.plan.have_journal
    summ = suggest.check_summary(chk, False)
    # pair history leaves the tested date out: 24th -> others A,B tie -> unknown; 25th -> A,B tie -> unknown; 26th -> A,A -> A, a miss
    assert (summ["pair history"]["hit"], summ["pair history"]["miss"], summ["pair history"]["unknown"]) == (0, 1, 2)
    assert summ["note writer"]["no journal"] == 3 and summ["note writer"]["hit"] == 0
    assert summ["fewer visits"]["unknown"] == 3  # equal visits every day
    assert summ["cascade"]["miss"] == 1 and summ["cascade"]["unknown"] == 2
    # engine miles for the shared legs: A's legs c1->c2 (2) + c2->c3 (4) + c3->c4 (2) + c4->c1 (3), per the fake table; blank-safe
    out = tmp_path / "o"
    out.mkdir()
    files = outputs.write_plan(e.res, e.plan, e.inp, out)
    assert "passenger_check.csv" in files
    got = list(csv.DictReader(open(out / "passenger_check.csv")))
    assert [r["date"] for r in got] == ["2026-10-24", "2026-10-25", "2026-10-26"]
    assert got[0]["pair_history_result"] == "unknown" and got[2]["pair_history_result"] == "miss"
    assert got[0]["note_writer_result"] == "no journal"
    assert got[0]["logged_miles"] == "6" and got[0]["engine_shared_leg_miles"] != ""
    text = (out / "passenger_check.csv").read_text()
    assert "Test Carer" not in text  # codes only


def test_passenger_check_hit_counting_with_journal(tmp_path):
    d = date(2026, 10, 26)
    notes = notes_for("c1", d, "Test Carer A", [time(9, 30)]) + notes_for("c2", d, "Test Carer A", [time(10, 30)])
    j = write_journal(tmp_path / "j.xlsx", notes)
    log = log_csv(tmp_path / "log.csv", [("2026-10-26", "Test Carer A", "Test Carer B", "Test Carer A", "4")])
    e = make_env(tmp_path, shared_day("26/10/2026", 5), journal=[j], passenger_log=log)
    e.run()
    summ = suggest.check_summary(e.plan.check, True)
    assert summ["note writer"]["hit"] == 1 and summ["cascade"]["hit"] == 1
    assert e.plan.check[0].engine_miles is not None


def test_passenger_check_unknown_routing_blank(tmp_path):
    log = log_csv(tmp_path / "log.csv", [("2026-10-26", "Test Carer A", "Test Carer B", "Test Carer A", "4")])
    e = make_env(tmp_path, shared_day("26/10/2026", 5), passenger_log=log)
    e.router = FakeRouter(fail=True)
    e.run()
    assert e.plan.check[0].engine_miles is None
    out = tmp_path / "o"
    out.mkdir()
    outputs.write_plan(e.res, e.plan, e.inp, out)
    assert list(csv.DictReader(open(out / "passenger_check.csv")))[0]["engine_shared_leg_miles"] == ""


def test_log_with_unmatched_carers_counted_not_crashing(tmp_path):
    log = log_csv(tmp_path / "log.csv", [("2026-10-26", "Nobody Known", "Test Carer B", "Test Carer B", "4")])
    e = make_env(tmp_path, shared_day("26/10/2026", 5), passenger_log=log)
    e.run()
    assert e.plan.check == [] and e.plan.evidence_stats["log_rows_not_mapped"] == 1
    assert any(i.item == "passenger log rows not mapped" for i in e.inp.issues.items)


# ------------------------------------------------------------------ journal reader
def test_journal_reader_never_returns_content(tmp_path):
    for content_first in (False, True):
        p = write_journal(tmp_path / ("j%d.xlsx" % content_first), notes_for("c1", date(2026, 10, 26), "Test Carer A", [time(9, 30)]),
                          content_first=content_first, header_row=1 if content_first else 4)
        j = evidence.read_journal([p])
        assert len(j.entries) == 1 and j.rows == 1
        assert SENTINEL not in repr(j) and "Categories" not in repr(j)


def test_content_never_in_outputs_or_errors(tmp_path):
    d = date(2026, 10, 26)
    p = write_journal(tmp_path / "j.xlsx", notes_for("c1", d, "Test Carer A", [time(9, 30)]))
    log = log_csv(tmp_path / "log.csv", [("2026-10-26", "Test Carer A", "Test Carer B", "Test Carer A", "4")])
    e = make_env(tmp_path, shared_day("26/10/2026", 5), journal=[p], passenger_log=log)
    e.run()
    out = tmp_path / "o"
    out.mkdir()
    outputs.write_replay(e.res, out, False)
    outputs.write_plan(e.res, e.plan, e.inp, out)
    blob = planner.summary(e.plan) + "".join(f.read_text() for f in out.iterdir())
    blob += "".join(i.detail for i in e.res.issues) + repr(e.plan.suggestions)
    assert SENTINEL not in blob
    # error paths: a missing column, a missing sheet, a file that is not a workbook
    bad = tmp_path / "bad.xlsx"
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.title = "Client Journal"
    wb.active.append(["Date", "Client", "Author", "Content"])
    wb.active.append([d, "x", "y", SENTINEL])
    wb.save(bad)
    with pytest.raises(InputError) as ex:
        evidence.read_journal([bad])
    assert SENTINEL not in str(ex.value) and "columns not found" in str(ex.value)
    wb2 = Workbook()
    wb2.active.title = "Other"
    wb2.active.append([SENTINEL])
    wb2.save(tmp_path / "other.xlsx")
    with pytest.raises(InputError) as ex:
        evidence.read_journal([tmp_path / "other.xlsx"])
    assert SENTINEL not in str(ex.value)
    junk = tmp_path / "junk.xlsx"
    junk.write_text(SENTINEL)
    with pytest.raises(InputError) as ex:
        evidence.read_journal([junk])
    assert SENTINEL not in str(ex.value)


def test_journal_reader_string_times_and_dates(tmp_path):
    p = write_journal(tmp_path / "j.xlsx", [("26/10/2026", "09:15", "Fake Client One", "Visit Note", "Test Carer A"),
                                            (datetime(2026, 10, 26, 0, 0), "9:15 PM", "Fake Client One", "Visit Note", "Test Carer A"),
                                            ("26/10/2026", None, "Fake Client One", "Visit Note", "Test Carer A"),
                                            ("26/10/2026", "09:15", "", "Visit Note", "Test Carer A")])
    j = evidence.read_journal([p])
    assert [x.minute for x in j.entries] == [555, 21 * 60 + 15, None] and j.skipped == 1


# ------------------------------------------------------------------ fixes
def test_rules_mode_unknown_blocks_signoff_no_office_substitute(tmp_path):
    e = make_env(tmp_path, shared_day("26/10/2026", 3))
    e.mileage = {"Test Carer A": "10", "Test Carer B": "8"}
    e.run(mode="rules", routing=False)
    assert [l for l in e.res.lines if l.bucket == "mileage"] == []
    blocked = [i for i in e.res.issues if i.item == "mileage unknown"]
    assert len(blocked) == 2
    row = [r for r in reports.mileage_mode_rows(e.res, e.plan, e.inp) if r["key"] == A][0]
    assert row["rules"] is None and row["office"] == D(10)
    e.run(mode="office", routing=False)  # office mode unchanged
    assert sorted(l.quantity for l in e.res.lines if l.bucket == "mileage") == [D(8), D(10)]
    assert not [i for i in e.res.issues if i.item == "mileage unknown"]


def test_flat_pay_excluded_from_effective_rate(tmp_path):
    rows = [bk2("1", "c1", "09:00:00", "Test Carer A", dur="01:00"), bk2("2", "c2", "10:00:00", "Test Carer A", dur="01:00"),
            bk2("3", "c3", "22:00:00", "Test Carer A", dur="08:00", btype="Sleeping Night")]
    e = make_env(tmp_path, rows)
    e.run()
    r = [x for x in reports.travel_time_rows(e.res, e.plan, e.inp) if x["key"] == A][0]
    assert r["flat"] == D("60.00") and r["pay"] == D("24.00") and r["hours"] == D("2.00")
    paid_travel_h = e.plan.miles[A].travel_min / 60
    assert r["eff"] == (D("24") / (D("2") + paid_travel_h)).quantize(D("0.01"))
    out = tmp_path / "o"
    out.mkdir()
    outputs.write_plan(e.res, e.plan, e.inp, out)
    text = (out / "travel_time.csv").read_text()
    assert "flat_pay_gbp_excluded" in text and "not a legal finding" in text and "60.00" in text


def test_redirects_are_refused():
    hits = {"target": 0}

    class Target(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits["target"] += 1
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    target = http.server.HTTPServer(("127.0.0.1", 0), Target)

    class Redirector(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:%d/x" % target.server_port)
            self.end_headers()

        def log_message(self, *a):
            pass

    red = http.server.HTTPServer(("127.0.0.1", 0), Redirector)
    for s in (target, red):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        r = OsrmRouter("http://127.0.0.1:%d" % red.server_port, timeout=5)
        r.prepare([(50.0, -2.0), (50.1, -2.1)])
        assert r.down and r.errors == ["RedirectRefused"]
        assert r.leg((50.0, -2.0), (50.1, -2.1)) is None
        assert hits["target"] == 0
    finally:
        for s in (target, red):
            s.shutdown()
            s.server_close()
