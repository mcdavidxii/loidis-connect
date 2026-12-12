"""Mileage maths checks: leg order, cancelled-visit rebuild, incomplete routes, approval gating, report comparison."""
from decimal import Decimal as D

import pytest
from test_plan import A, B, Env, act, approve, bk, day_of, prop, shared, table, three

from payroll_replay import reports
from payroll_replay.routing import FakeRouter


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def test_legs_follow_start_time_not_file_order(env):
    env.bookings = [bk("3", "c3", "11:00:00", "Test Carer A"), bk("1", "c1", "09:00:00", "Test Carer A"),
                    bk("2", "c2", "10:00:00", "Test Carer A")]
    env.run()
    assert [(l.frm, l.to) for l in day_of(env).legs] == [("HOME", "1"), ("1", "2"), ("2", "3"), ("3", "HOME")]
    assert env.plan.rules[A] == D(6)


def test_cancel_middle_visit_rebuilds_a_c_route(env):
    three(env)
    env.actions = [act("X1", "cancel_visit", bid="2", carer="Test Carer A")]
    env.run()
    p = prop(env, "X1")
    assert (p.before, p.after, p.change) == (D(6), D(5), D(-1))  # 1->2->3 (2+4) becomes 1->3 (5)
    assert env.plan.rules[A] == D(6)  # nothing applied until approved


def test_visit_with_no_location_makes_the_route_not_measured_not_shorter(env):
    """Bug found in review: a visit with a missing map pin used to be dropped from the route, so the legs
    1->3 were measured as if the visit never happened and the miles looked complete."""
    env.bookings = [bk("1", "c1", "09:00:00", "Test Carer A"), bk("2", "c9", "10:00:00", "Test Carer A"),
                    bk("3", "c3", "11:00:00", "Test Carer A")]
    env.run(mode="rules")
    legs = day_of(env).legs
    assert [(l.frm, l.to) for l in legs] == [("HOME", "1"), ("1", "2"), ("2", "3"), ("3", "HOME")]
    unmeasured = [l for l in legs if l.miles is None]
    assert {(l.frm, l.to) for l in unmeasured} == {("1", "2"), ("2", "3")} and all(l.missing_place for l in unmeasured)
    m = env.plan.miles[A]
    assert m.v2v is None and m.paid is None and m.unknown_legs == 2
    assert env.plan.rules[A] is None                      # unknown, not 0 and not a shorter figure
    assert not [l for l in env.res.lines if l.key == A and l.bucket == "mileage"]
    assert any(i.item == "mileage unknown" for i in env.res.issues)


def test_office_type_visit_with_no_place_is_left_out_on_purpose(env):
    env.bookings = [bk("1", "c1", "09:00:00", "Test Carer A"), bk("2", "", "10:00:00", "Test Carer A", btype="Office"),
                    bk("3", "c3", "11:00:00", "Test Carer A")]
    env.run()
    assert [(l.frm, l.to) for l in day_of(env).legs] == [("HOME", "1"), ("1", "3"), ("3", "HOME")]
    assert env.plan.rules[A] == D(5)


def test_unmeasured_road_leg_is_unknown_not_zero(env):
    three(env)
    env.router = FakeRouter(table(missing=[("P2", "P3")]))
    env.run()
    assert env.plan.rules[A] is None and env.plan.miles[A].unknown_legs == 1


def test_passenger_deduction_only_after_approval(env):
    shared(env)
    env.actions = [act("N1", "not_driving", carer="Test Carer A", other="Test Carer B", driver="Test Carer B")]
    env.run()
    p = prop(env, "N1")
    assert p.state == "proposed" and p.change == D(-2) and env.plan.rules[A] == D(6)
    env.decisions = [approve("N1")]
    env.run()
    assert env.plan.rules[A] == D(4)


def test_comparison_with_mileage_report_per_carer(env):
    three(env)
    env.mileage = {"Test Carer A": "20"}
    env.run(mode="rules")
    row = [r for r in reports.mileage_mode_rows(env.res, env.plan, env.inp) if r["key"] == A][0]
    assert row["booked"] == D(20) and row["total"] == D(15) and row["d_be"] == D(5) and row["rules"] == D(6)
    assert row["office"] == D(20) and row["d_or"] == D(14)


def test_comparison_is_blank_when_route_incomplete(env):
    three(env)
    env.router = FakeRouter(table(missing=[("P1", "P2")]))
    env.mileage = {"Test Carer A": "20"}
    env.run(mode="rules")
    row = [r for r in reports.mileage_mode_rows(env.res, env.plan, env.inp) if r["key"] == A][0]
    assert row["rules"] is None and row["d_be"] is None and row["d_or"] is None
