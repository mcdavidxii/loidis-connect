"""Hard rules: carer contract dates, and no new overlap between one client's visits."""

from datetime import date

from loidis_rota import solver
from loidis_rota.models import Block, Carer, Client, Location, Problem, Settings, Visit
from loidis_rota.rules import carer_rule_failure, explain_unfilled
from loidis_rota.solver import solve_day, solve_week

WEEK = date(2026, 11, 16)  # a Monday
HOME = Location(50.61, -2.45)


def _carer(cid, blocks, **kw):
    return Carer(
        id=cid, area="Weymouth", home=HOME, travel_mode="car", skills=[], gender="female",
        contracted_minutes_week=0, max_minutes_week=3000,
        dbs_expiry=date(2028, 1, 1), training_expiry=date(2028, 1, 1),
        availability=[Block(0, s, e) for s, e in blocks], **kw,
    )


CLIENT = Client(id="C1", area="Weymouth", location=Location(50.612, -2.452),
                commissioned_minutes_week=0, funder="council")


def _v(vid, start, window=30, duration=60, **kw):
    return Visit(id=vid, client_id="C1", day=0, start=start, window=window, duration=duration, **kw)


def _span(res, v):
    s = res.starts[v.id]
    return s, s + v.duration


# --- contract dates -------------------------------------------------------------------

def test_contract_dates_are_inclusive_and_blank_means_no_limit():
    visit = _v("V1", 600)
    p = Problem(WEEK, [CLIENT], [], [visit])
    open_ended = _carer("K1", [(420, 900)])
    assert carer_rule_failure(p, open_ended, visit) is None
    c = _carer("K2", [(420, 900)], contract_start_date=WEEK, contract_finish_date=WEEK)
    assert carer_rule_failure(p, c, visit) is None  # start and finish days count
    before = _carer("K3", [(420, 900)], contract_start_date=date(2026, 11, 17))
    after = _carer("K4", [(420, 900)], contract_finish_date=date(2026, 11, 15))
    assert carer_rule_failure(p, before, visit) == "contract not active"
    assert carer_rule_failure(p, after, visit) == "contract not active"


def test_carer_outside_contract_is_never_assigned_and_reason_is_explained():
    visit = _v("V1", 600)
    carer = _carer("K1", [(420, 900)], contract_finish_date=date(2026, 11, 15))
    p = Problem(WEEK, [CLIENT], [carer], [visit])
    res = solve_week(p, seconds_per_day=1)
    assert "V1" not in res[0].assigned and "V1" in res[0].unfilled
    assert "contract not active" in explain_unfilled(p, visit)


def test_contract_dates_round_trip_through_problem_json():
    carer = _carer("K1", [(420, 900)], contract_start_date=WEEK, contract_finish_date=date(2026, 12, 1))
    p = Problem(WEEK, [CLIENT], [carer], [_v("V1", 600)])
    c = Problem.from_dict(p.to_dict()).carers[0]
    assert (c.contract_start_date, c.contract_finish_date) == (WEEK, date(2026, 12, 1))


# --- client overlap -------------------------------------------------------------------

def test_pairs_only_for_moveable_non_overlapping_visits():
    a, b = _v("A", 600), _v("B", 660)  # 10:00-11:00 then 11:00-12:00, windows 30: could overlap
    assert solver._no_overlap_pairs([a, b]) == [(a, b)]
    assert solver._no_overlap_pairs([_v("A", 600), _v("B", 600)]) == []  # booked overlap: left alone
    assert solver._no_overlap_pairs([_v("A", 600, 0), _v("B", 660, 0)]) == []  # cannot move
    assert solver._no_overlap_pairs([_v("A", 600), _v("B", 900)]) == []  # far apart
    other = Visit(id="X", client_id="C2", day=0, start=630, window=30, duration=60)
    assert solver._no_overlap_pairs([_v("A", 600), other]) == []  # different clients


def _forced_overlap_problem(**kw):
    """K1 is only free 10:20-11:45, so A (booked 10:00, window 30) lands at about 10:27-11:30.
    B is booked 11:00-12:00 (window 30) and only K2 can start it that late."""
    a, b = _v("A", 600), _v("B", 660)
    k1, k2 = _carer("K1", [(620, 705)]), _carer("K2", [(620, 790)])
    return Problem(WEEK, [CLIENT], [k1, k2], [a, b], settings=Settings(shift_pence_per_min=10, **kw))


def test_shifting_would_overlap_without_the_rule_and_does_not_with_it(monkeypatch):
    # without the rule: A is forced to 10:30-11:30 and B stays near 11:00, so they overlap
    monkeypatch.setattr(solver, "_no_overlap_pairs", lambda visits: [])
    p = _forced_overlap_problem()
    res = solve_day(p, 0, {}, seconds=2)
    a, b = p.visit_by_id["A"], p.visit_by_id["B"]
    (as_, ae), (bs, be) = _span(res, a), _span(res, b)
    assert bs < ae and as_ < be
    monkeypatch.undo()

    p = _forced_overlap_problem()
    res = solve_day(p, 0, {}, seconds=2)
    (as_, ae), (bs, be) = _span(res, a), _span(res, b)
    assert not (bs < ae and as_ < be)
    assert bs >= ae and not res.unfilled  # both still filled, B pushed to start as A ends


def test_constraint_stays_feasible_when_visits_are_left_unperformed():
    a, b = _v("A", 600), _v("B", 660)
    # nobody can do A (no carer free then); B can be done: only B is served, no error
    k = _carer("K1", [(660, 900)])
    res = solve_day(Problem(WEEK, [CLIENT], [k], [a, b]), 0, {}, seconds=1)
    assert "B" in res.assigned and "A" in res.unfilled
    # nobody at all: both unfilled, still solves
    res = solve_day(Problem(WEEK, [CLIENT], [_carer("K1", [(900, 1000)])], [a, b]), 0, {}, seconds=1)
    assert set(res.unfilled) == {"A", "B"}


def test_booked_times_satisfy_the_constraint():
    a, b = _v("A", 600), _v("B", 660)
    # one carer, plenty of time: the booked plan (A 10:00, B 11:00) is feasible and chosen
    p = Problem(WEEK, [CLIENT], [_carer("K1", [(420, 1000)])], [a, b], settings=Settings(shift_pence_per_min=10))
    res = solve_day(p, 0, {}, seconds=1)
    assert res.starts == {"A": 600, "B": 660}


def test_double_up_is_one_visit_and_unaffected():
    v = _v("D", 600, carers_needed=2)
    assert solver._no_overlap_pairs([v]) == []
    p = Problem(WEEK, [CLIENT], [_carer("K1", [(420, 900)]), _carer("K2", [(420, 900)])], [v])
    res = solve_day(p, 0, {}, seconds=1)
    assert sorted(res.assigned["D"]) == ["K1", "K2"]
