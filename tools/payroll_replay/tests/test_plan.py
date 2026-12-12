"""Payroll engine part 1: carer-days, legs, actions, mileage modes. Synthetic names and places only."""

import csv
import json
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest
from conftest import BOOKING_HEADER, write_csv, write_snapshot

from payroll_replay import engine, outputs, plan as planner, reports
from payroll_replay.cli import build_inputs
from payroll_replay.locations import name_key
from payroll_replay.model import MileageRow
from payroll_replay.routing import FakeRouter, OsrmRouter, RouterSet, check_loopback_url
from payroll_replay.util import InputError

A, B = "test carer a", "test carer b"
PLACES = {"HA": (50.000, -2.000), "HB": (50.010, -2.000), "P1": (50.100, -2.100), "P2": (50.110, -2.100),
          "P3": (50.120, -2.100), "P4": (50.130, -2.100)}
# road miles (symmetric): the "pair" table
DIST = {("HA", "P1"): 3, ("P1", "P2"): 2, ("P2", "P3"): 4, ("P1", "P3"): 5, ("P3", "HA"): 6, ("P2", "HA"): 3,
        ("P2", "P4"): 1, ("P3", "P4"): 2, ("P4", "HA"): 7, ("P1", "P4"): 3, ("HB", "P1"): 2, ("HB", "P2"): 2,
        ("HB", "P3"): 2, ("HB", "P4"): 2}
HEADER = BOOKING_HEADER + ["ClientId"]


def table(missing=()):
    t = {}
    for (a, b), mi in DIST.items():
        if (a, b) in missing or (b, a) in missing:
            continue
        t[(PLACES[a], PLACES[b])] = (mi, mi * 2)
    return t


def bk(bid, client, start, carers, day="26/10/2026", btype="Home Visit", cancelled="No", dur="01:00", team="Dorchester"):
    return [bid, day, start, "", dur, btype, carers, cancelled, team, client]


class Env:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.bookings = []
        self.settings = {}
        self.actions = []
        self.decisions = []
        self.router = FakeRouter(table())
        self.clients = [("c1", PLACES["P1"]), ("c2", PLACES["P2"]), ("c3", PLACES["P3"]), ("c4", PLACES["P4"])]
        self.carers = [("a1", "Test", "Carer A", "", PLACES["HA"]), ("b1", "Test", "Carer B", "", PLACES["HB"])]
        self.mileage = {}

    def run(self, mode="office", routing=True):
        t = self.tmp
        write_csv(t / "b.csv", getattr(self, "header", HEADER), self.bookings)
        write_csv(t / "r.csv", ["carer", "effective_from", "hourly_rate"],
                  [("Test Carer A", "2026-01-01", "12"), ("Test Carer B", "2026-01-01", "13")])
        paths = {"bookings": [t / "b.csv"], "rates": t / "r.csv"}
        if self.settings:
            (t / "settings.json").write_text(json.dumps(self.settings))
            paths["settings"] = t / "settings.json"
        if self.actions:
            paths["actions"] = write_csv(t / "actions.csv", ["action_id", "kind", "date", "booking_id", "booking_ids",
                                                             "carer", "other_carer", "driver", "travelled_before_cancel",
                                                             "reason", "entered_by", "entered_at", "supersedes"], self.actions)
        if self.decisions:
            paths["decisions"] = write_csv(t / "decisions.csv", ["action_id", "decision", "edited_miles", "reason",
                                                                 "decided_by", "decided_at"], self.decisions)
        paths.update(getattr(self, "extra", {}))
        inp = build_inputs("2026-11", paths, [])
        inp.mileage_mode = mode
        for k, v in self.mileage.items():
            inp.mileage.append(MileageRow(2, k, D(v), None, None))
            inp.has_mileage_report = True
        snap = write_snapshot(t / "snap", self.carers, self.clients)
        self.inp = inp
        self.plan = planner.build_plan(inp, snap, RouterSet(default=self.router) if routing else None, paths)
        self.res = engine.run(inp)
        return self


def act(aid, kind, day="26/10/2026", bid="", bids="", carer="", other="", driver="", travelled="", supersedes=""):
    return [aid, kind, day, bid, bids, carer, other, driver, travelled, "test reason", "Tester", "2026-12-12 10:00", supersedes]


def approve(aid, edited=""):
    return [aid, "approved", edited, "ok", "Checker", "2026-12-12 11:00"]


def three(e: Env):
    e.bookings = [bk("1", "c1", "09:00:00", "Test Carer A"), bk("2", "c2", "10:00:00", "Test Carer A"),
                  bk("3", "c3", "11:00:00", "Test Carer A")]
    return e


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def day_of(e, key=A, d=date(2026, 10, 26)):
    return e.plan.book.days[(key, d)]


def prop(e, aid, key=None):
    ps = [p for p in e.plan.proposals if p.action_id == aid]
    return ps[0] if key is None else [p for p in ps if p.key == key][0]


# ------------------------------------------------------------------ legs
def test_legs_home_unpaid_by_default(env):
    three(env).run()
    d = day_of(env)
    assert [(l.frm, l.to, l.paid, l.home) for l in d.legs] == [
        ("HOME", "1", False, True), ("1", "2", True, False), ("2", "3", True, False), ("3", "HOME", False, True)]
    assert [l.miles for l in d.legs] == [D(3), D(2), D(4), D(6)]
    m = env.plan.miles[A]
    assert (m.v2v, m.home, m.paid) == (D(6), D(9), D(6))
    assert m.travel_min == D(12)  # paid legs only: 4 + 8 minutes
    assert env.plan.rules[A] == D(6)


def test_legs_home_paid_when_setting_on(env):
    three(env)
    env.settings = {"pay_home_legs": True}
    env.run()
    assert all(l.paid for l in day_of(env).legs)
    assert env.plan.miles[A].paid == D(15)


def test_tie_flags_order_ambiguous(env):
    env.bookings = [bk("1", "c1", "09:00:00", "Test Carer A"), bk("2", "c2", "09:00:00", "Test Carer A")]
    env.run()
    assert day_of(env).ambiguous
    assert any(i.item == "visit order ambiguous" for i in env.inp.issues.items)


def test_cancelled_booking_stays_in_day_flagged(env):
    env.bookings = [bk("1", "c1", "09:00:00", "Test Carer A"), bk("2", "c2", "10:00:00", "Test Carer A", cancelled="Yes")]
    env.run()
    d = day_of(env)
    assert [v.cancelled for v in d.visits] == [False, True]
    assert any(l.to == "2" and l.paid for l in d.legs)


def test_no_location_visits_skipped_with_review_item(env):
    env.bookings = [bk("1", "c1", "09:00:00", "Test Carer A"), bk("2", "", "10:00:00", "Test Carer A", btype="Office"),
                    bk("3", "c9", "11:00:00", "Test Carer A"), bk("4", "c4", "12:00:00", "Test Carer A")]
    env.run()
    d = day_of(env)
    assert [v.booking_id for v in d.located()] == ["1", "4"]
    items = [i for i in env.inp.issues.items if i.item == "booking without a location"]
    assert len(items) == 2 and any("c9" in i.detail for i in items)
    assert env.plan.stats["bookings_skipped"] == 2


def test_double_up_waking_night_are_visits(env):
    env.bookings = [bk("1", "c1", "09:00:00", "Test Carer A, Test Carer B"),
                    bk("2", "c2", "21:00:00", "Test Carer A", btype="Waking Night")]
    env.run()
    assert len(day_of(env).located()) == 2 and len(day_of(env, B).located()) == 1


# ------------------------------------------------------------------ cancel
@pytest.mark.parametrize("bid,change", [("1", D(-2)), ("2", D(-1)), ("3", D(-4))])
def test_cancel_first_middle_last(env, bid, change):
    three(env)
    env.actions = [act("X1", "cancel_visit", bid=bid, carer="Test Carer A")]
    env.run()
    p = prop(env, "X1")
    assert (p.before, p.change, p.state) == (D(6), change, "proposed")
    assert env.plan.rules[A] == D(6)  # not approved: no change to rules miles
    env.decisions = [approve("X1")]
    env.run()
    assert env.plan.rules[A] == D(6) + change and prop(env, "X1").state == "approved"


def test_cancel_with_no_carer_affects_every_allocated_carer(env):
    env.bookings = [bk("1", "c1", "09:00:00", "Test Carer A, Test Carer B"), bk("2", "c2", "10:00:00", "Test Carer A, Test Carer B"),
                    bk("3", "c3", "11:00:00", "Test Carer A, Test Carer B")]
    env.actions = [act("X1", "cancel_visit", bid="2")]
    env.run()
    assert {p.key for p in env.plan.proposals} == {A, B}
    assert prop(env, "X1", A).change == D(-1)  # 2 + 4 -> 5


def test_fully_cancelled_day_ends_at_zero(env):
    three(env)
    env.actions = [act("X1", "cancel_visit", bid="1"), act("X2", "cancel_visit", bid="2"), act("X3", "cancel_visit", bid="3")]
    env.decisions = [approve("X1"), approve("X2"), approve("X3")]
    env.run()
    # sequential: 6 -> 4 (drop 1->2) -> 0 (one visit left, then none): total change -6
    assert [prop(env, a).change for a in ("X1", "X2", "X3")] == [D(-2), D(-4), D(0)]
    assert env.plan.rules[A] == D(0)


def test_cancel_leaving_one_visit_has_zero_paid_miles(env):
    env.bookings = [bk("1", "c1", "09:00:00", "Test Carer A"), bk("2", "c2", "10:00:00", "Test Carer A")]
    env.actions = [act("X1", "cancel_visit", bid="2", carer="Test Carer A")]
    env.run()
    p = prop(env, "X1")
    assert (p.before, p.after, p.change) == (D(2), D(0), D(-2))


def test_cancel_travelled_before_cancel_no_deduction(env):
    three(env)
    env.actions = [act("X1", "cancel_visit", bid="2", carer="Test Carer A", travelled="yes")]
    env.decisions = [approve("X1")]
    env.run()
    assert prop(env, "X1").change == D(0) and env.plan.rules[A] == D(6)
    assert any(i.item == "travelled before cancel" for i in env.inp.issues.items)


def test_cancel_ambiguous_order_goes_to_review(env):
    env.bookings = [bk("1", "c1", "09:00:00", "Test Carer A"), bk("2", "c2", "09:00:00", "Test Carer A"),
                    bk("3", "c3", "11:00:00", "Test Carer A")]
    env.actions = [act("X1", "cancel_visit", bid="3", carer="Test Carer A")]
    env.run()
    p = prop(env, "X1")
    assert p.change is None and "ambiguous" in p.notes


def test_cancel_unknown_route_is_review_not_zero(env):
    three(env)
    env.router = FakeRouter(table(missing=[("P1", "P3")]))
    env.actions = [act("X1", "cancel_visit", bid="2", carer="Test Carer A")]
    env.run()
    assert prop(env, "X1").change is None


# ------------------------------------------------------------------ not driving
def shared(e):
    e.bookings = [bk("1", "c1", "09:00:00", "Test Carer A, Test Carer B"), bk("2", "c2", "10:00:00", "Test Carer A, Test Carer B"),
                  bk("3", "c3", "11:00:00", "Test Carer A")]
    return e


def test_not_driving_removes_shared_leg_only(env):
    shared(env)
    env.actions = [act("N1", "not_driving", carer="Test Carer A", other="Test Carer B", driver="Test Carer B")]
    env.decisions = [approve("N1")]
    env.run()
    p = prop(env, "N1")
    assert p.key == A and p.before == D(6) and p.after == D(4) and p.change == D(-2)  # 1->2 shared; 2->3 solo stays
    assert env.plan.rules[A] == D(4)
    assert env.plan.rules[B] == env.plan.miles[B].paid  # driver untouched


def test_not_driving_unknown_driver_no_deduction(env):
    shared(env)
    env.actions = [act("N1", "not_driving", carer="Test Carer A", other="Test Carer B", driver="Nobody Else")]
    env.decisions = [approve("N1")]
    env.run()
    p = prop(env, "N1")
    assert p.change is None and p.key is None
    assert env.plan.rules[A] == D(6)


def test_not_driving_booking_ids_limit_shared_visits(env):
    shared(env)
    env.actions = [act("N1", "not_driving", carer="Test Carer A", other="Test Carer B", driver="Test Carer A", bids="1;3")]
    env.run()
    p = prop(env, "N1")
    assert p.key == B and p.change == D(0)  # passenger is B; only visit 1 shared: no shared leg


# ------------------------------------------------------------------ action lifecycle
def test_superseded_action_counted_once(env):
    three(env)
    env.actions = [act("X1", "cancel_visit", bid="2", carer="Test Carer A"),
                   act("X2", "cancel_visit", bid="2", carer="Test Carer A", supersedes="X1")]
    env.decisions = [approve("X1"), approve("X2")]
    env.run()
    assert [p.action_id for p in env.plan.proposals] == ["X2"]
    assert env.plan.approved_change[A] == D(-1) and env.plan.rules[A] == D(5)
    assert env.plan.stats["superseded"] == 1


def test_rejected_action_ignored_and_latest_decision_wins(env):
    three(env)
    env.actions = [act("X1", "cancel_visit", bid="2", carer="Test Carer A")]
    env.decisions = [approve("X1"), ["X1", "rejected", "", "no", "Checker", "2026-12-13"]]
    env.run()
    assert prop(env, "X1").state == "rejected" and env.plan.rules[A] == D(6)


def test_approval_without_decided_by_not_applied(env):
    three(env)
    env.actions = [act("X1", "cancel_visit", bid="2", carer="Test Carer A")]
    env.decisions = [["X1", "approved", "", "ok", "", ""]]
    env.run()
    assert prop(env, "X1").state == "proposed" and env.plan.rules[A] == D(6)


def test_edited_miles_replaces_calculated_figure(env):
    three(env)
    env.actions = [act("X1", "cancel_visit", bid="2", carer="Test Carer A")]
    env.decisions = [approve("X1", edited="-3")]
    env.run()
    assert env.plan.rules[A] == D(3) and prop(env, "X1").applied == D(-3)


def test_add_carer_to_visit_adds_hours_and_legs(env):
    env.bookings = [bk("1", "c1", "09:00:00", "Test Carer A"), bk("2", "c2", "10:00:00", "Test Carer A"),
                    bk("3", "c3", "11:00:00", "Test Carer B", dur="02:00")]
    env.actions = [act("D1", "add_carer_to_visit", bid="3", carer="Test Carer A")]
    env.decisions = [approve("D1")]
    env.run()
    p = prop(env, "D1")
    assert (p.before, p.after, p.change) == (D(2), D(6), D(4))
    base = [l for l in env.res.lines if l.key == A and l.bucket == "base"]
    assert sum(l.quantity for l in base) == D("4.00")  # 2 booked + 2 added


# ------------------------------------------------------------------ router failure, modes
def test_router_failure_gives_unknown_not_zero(env):
    three(env)
    env.router = FakeRouter(fail=True)
    env.mileage = {"Test Carer A": "10"}
    env.run()
    assert env.plan.rules[A] is None and A not in env.inp.rules_miles
    row = [r for r in reports.mileage_mode_rows(env.res, env.plan, env.inp) if r["key"] == A][0]
    assert row["rules"] is None and row["total"] is None and row["d_or"] is None and row["office"] == D(10)
    assert any(i.item == "routing unavailable" for i in env.inp.issues.items)
    env.run(mode="rules")  # rules mode with unknown miles: no office figure substituted, sign-off blocked
    assert [l for l in env.res.lines if l.bucket == "mileage"] == []
    assert any(i.item == "mileage unknown" and "unknown" in i.detail for i in env.res.issues)
    assert A in env.inp.rules_unknown


def test_no_routing_keeps_legs_but_miles_unknown(env):
    three(env).run(routing=False)
    assert len(day_of(env).legs) == 4 and all(l.miles is None for l in day_of(env).legs)
    assert env.plan.rules[A] is None


def test_rules_vs_office_mode(env):
    three(env)
    env.mileage = {"Test Carer A": "20"}
    env.run(mode="office")
    assert [l.quantity for l in env.res.lines if l.bucket == "mileage"] == [D(20)]
    row = [r for r in reports.mileage_mode_rows(env.res, env.plan, env.inp) if r["key"] == A][0]
    assert (row["office"], row["rules"], row["v2v"], row["home"], row["total"]) == (D(20), D(6), D(6), D(9), D(15))
    assert (row["d_or"], row["d_or_gbp"], row["d_be"], row["d_be_gbp"]) == (D(14), D("4.90"), D(5), D("1.75"))
    env.run(mode="rules")
    ml = [l for l in env.res.lines if l.bucket == "mileage"]
    assert [l.quantity for l in ml] == [D(6)] and ml[0].amount == D("2.10")
    assert env.res.office_miles[A] == D(20)  # the office figure is still reported


# ------------------------------------------------------------------ travel time and minimum wage
def test_travel_time_excludes_home_legs_and_verdict_absent(env, tmp_path):
    three(env)
    env.run()
    rows = reports.travel_time_rows(env.res, env.plan, env.inp)
    r = [x for x in rows if x["key"] == A][0]
    assert r["tmin"] == D(12) and r["thours"] == D("0.20") and r["hours"] == D("3.00") and r["pay"] == D("36.00")
    assert r["flat"] is None
    assert r["eff"] == D("11.25") and r["verdict"] is None  # 36 / 3.2
    out = tmp_path / "o"
    out.mkdir()
    outputs.write_plan(env.res, env.plan, env.inp, out)
    hdr = next(csv.reader(open(out / "travel_time.csv")))
    assert "verdict_vs_minimum_wage_rate" not in hdr and "basis" in hdr
    assert "not a legal finding" in open(out / "travel_time.csv").read()


def test_minimum_wage_verdict_when_rate_set(env, tmp_path):
    three(env)
    env.settings = {"minimum_wage_rate": "12"}
    env.run()
    assert [x for x in reports.travel_time_rows(env.res, env.plan, env.inp) if x["key"] == A][0]["verdict"] == "below"
    out = tmp_path / "o"
    out.mkdir()
    outputs.write_plan(env.res, env.plan, env.inp, out)
    assert "verdict_vs_minimum_wage_rate" in next(csv.reader(open(out / "travel_time.csv")))


def test_travel_time_includes_home_legs_when_paid(env):
    three(env)
    env.settings = {"pay_home_legs": True}
    env.run()
    assert env.plan.miles[A].travel_min == D(30)


# ------------------------------------------------------------------ routing safety, locations, outputs
@pytest.mark.parametrize("url", ["http://127.0.0.1:5001", "http://localhost:5002/", "http://[::1]:5001"])
def test_loopback_urls_accepted(url):
    assert check_loopback_url(url) == url.rstrip("/")


@pytest.mark.parametrize("url", ["http://example.com", "http://10.0.0.5:5001", "https://127.0.0.1", "http://127.0.0.1.evil.com",
                                 "http://user@127.0.0.1:5001", "file:///etc/passwd", ""])
def test_non_loopback_urls_refused(url):
    with pytest.raises(InputError):
        check_loopback_url(url)
    with pytest.raises(InputError):
        OsrmRouter(url)


def test_settings_refuse_non_loopback_osrm_url(tmp_path):
    from payroll_replay.inputs import load_settings
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"osrm_urls": {"dorset": "http://example.com:5001"}}))
    with pytest.raises(InputError):
        load_settings(p)


def test_unreachable_osrm_gives_none_and_no_coordinates_in_errors():
    r = OsrmRouter("http://127.0.0.1:9", timeout=1)  # nothing listens on the discard port
    assert r.leg(PLACES["P1"], PLACES["P2"]) is None and r.down
    assert r.errors and not any(ch.isdigit() for ch in "".join(r.errors))


def test_name_matching_is_order_and_case_tolerant():
    assert name_key("CARER A, Mrs Test") == name_key("test carer a")


def test_unmatched_and_homeless_carers_reported(env):
    three(env)
    env.carers = [("a1", "Test", "Carer A", "", None)]
    env.run()
    items = {i.item for i in env.inp.issues.items}
    assert "carer has no home coordinate" in items
    assert all(l.miles is None for l in day_of(env).legs if l.home) and day_of(env).legs[1].miles == D(2)
    env.carers = [("z9", "Other", "Person", "", PLACES["HA"])]
    env.run()
    assert "carer not matched to an API carer" in {i.item for i in env.inp.issues.items}


def test_outputs_have_no_coordinates_or_names_in_ids(env, tmp_path):
    three(env)
    env.actions = [act("X1", "cancel_visit", bid="2", carer="Test Carer A")]
    env.run()
    out = tmp_path / "o"
    out.mkdir()
    files = outputs.write_plan(env.res, env.plan, env.inp, out)
    assert set(files) == {"mileage_modes.csv", "travel_time.csv", "proposals.csv", "carer_days.csv", "legs.csv", "suggestions.csv"}
    for f in ("legs.csv", "carer_days.csv", "proposals.csv"):
        text = (out / f).read_text()
        assert "50.1" not in text and "-2.1" not in text and "Test Carer" not in text
    for i in env.inp.issues.items:
        assert "50.1" not in i.detail and "-2.1" not in i.detail
