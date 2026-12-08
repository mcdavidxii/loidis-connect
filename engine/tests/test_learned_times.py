"""Learned travel, slow-period extra, overrun buffer and the 4-minute car overhead. Made-up data."""
from datetime import date

from loidis_rota.models import Block, Carer, Client, Location, Problem, Settings, Visit
from loidis_rota.solver import solve_week
from loidis_rota.travel import MODES, EstimateTravel, LearnedTravel, distance_km, travel_minutes

MON = date(2026, 11, 16)
A = Location(50.60, -2.45)
B = Location(50.62, -2.45)
HOME = Location(50.61, -2.45)


def test_car_overhead_is_four_minutes():
    assert MODES["car"][1] == 4
    far = Location(A.lat + 0.032, A.lon)
    assert travel_minutes(A, far, "car") == int(round(distance_km(A, far) / MODES["car"][0] * 60)) + 4


def test_learned_pair_is_directional_and_has_no_extra_overhead():
    base = EstimateTravel()
    t = LearnedTravel(base, {(A, B): 9})
    assert t.minutes(A, B, "car") == 9  # exactly the learned figure, no +4
    assert t.minutes(B, A, "car") == base.minutes(B, A, "car")  # reverse not learned: estimate
    assert t.minutes(A, B, "foot") == base.minutes(A, B, "foot")  # only car
    assert t.miles(A, B) == base.miles(A, B)
    assert t.minutes(A, A, "car") == 0


def test_learned_figure_has_a_floor():
    base = EstimateTravel()
    t = LearnedTravel(base, {(A, B): 0, (B, A): 1})
    est_no_overhead = base.minutes(A, B, "car") - MODES["car"][1]
    assert t.minutes(A, B, "car") == max(3, est_no_overhead) >= 3
    assert t.minutes(B, A, "car") == max(3, est_no_overhead)


def _carer(cid, home=HOME):
    return Carer(id=cid, area="W", home=home, travel_mode="car", skills=[], gender="female",
                 contracted_minutes_week=0, max_minutes_week=3000, dbs_expiry=date(2030, 1, 1),
                 training_expiry=date(2030, 1, 1), availability=[Block(0, 7 * 60, 20 * 60)])


def _stops(day):
    return {st.visit_id: st for r in day.routes.values() for st in r}


def test_learned_pair_changes_the_planned_travel():
    clients = [Client("C1", "W", A, 0, "private"), Client("C2", "W", B, 0, "private")]
    visits = [Visit("V1", "C1", 0, 540, 0, 30), Visit("V2", "C2", 0, 660, 0, 30)]
    st = Settings(mileage_pence_per_mile=0)
    est = solve_week(Problem(MON, clients, [_carer("K")], visits, settings=st), 1)[0]
    p = Problem(MON, clients, [_carer("K")], visits, settings=st, travel=LearnedTravel(EstimateTravel(), {(A, B): 17}))
    day = solve_week(p, 1)[0]
    assert _stops(est)["V2"].travel_before == travel_minutes(A, B, "car")
    assert _stops(day)["V2"].travel_before == 17


def test_buffer_after_blocks_the_next_visit_but_not_the_reported_end():
    clients = [Client("C1", "W", A, 0, "private")]
    def problem(buffer, carers):
        visits = [Visit("V1", "C1", 0, 540, 0, 60, buffer_after=buffer), Visit("V2", "C1", 0, 600, 0, 60)]
        return Problem(MON, clients, carers, visits, settings=Settings(mileage_pence_per_mile=0))

    day = solve_week(problem(0, [_carer("K")]), 1)[0]  # no buffer: back to back at the same address
    assert not day.unfilled
    day = solve_week(problem(15, [_carer("K")]), 1)[0]  # 15-minute buffer: V2 cannot follow at 10:00
    assert len(day.unfilled) == 1
    day = solve_week(problem(15, [_carer("K"), _carer("L")]), 1)[0]  # a second carer takes it
    assert not day.unfilled and day.assigned["V1"] != day.assigned["V2"]
    s = _stops(day)["V1"]
    assert (s.start, s.end) == (540, 600)  # reported end is the booked end


def test_buffer_does_not_apply_to_the_trip_home_or_shorten_the_visit():
    # a visit that ends exactly at the end of the carer's block still fits with a buffer
    clients = [Client("C1", "W", HOME, 0, "private")]
    carer = _carer("K")
    carer.availability = [Block(0, 540, 600)]
    visits = [Visit("V1", "C1", 0, 540, 0, 60, buffer_after=20)]
    day = solve_week(Problem(MON, clients, [carer], visits, settings=Settings(mileage_pence_per_mile=0)), 1)[0]
    assert day.assigned == {"V1": ["K"]} and _stops(day)["V1"].end == 600


def test_peak_extra_is_added_to_travel_into_that_visit_only():
    clients = [Client("C1", "W", A, 0, "private"), Client("C2", "W", B, 0, "private")]
    def run(extra):
        visits = [Visit("V1", "C1", 0, 540, 0, 30), Visit("V2", "C2", 0, 660, 0, 30, travel_extra=extra)]
        p = Problem(MON, clients, [_carer("K")], visits, settings=Settings(mileage_pence_per_mile=0))
        return _stops(solve_week(p, 1)[0])
    base = run(0)["V2"].travel_before
    assert run(7)["V2"].travel_before == base + 7
    assert run(7)["V1"].travel_before == run(0)["V1"].travel_before  # the other visit is unaffected


def _v2_travel_before(pairs, extra):
    clients = [Client("C1", "W", A, 0, "private"), Client("C2", "W", B, 0, "private")]
    visits = [Visit("V1", "C1", 0, 540, 0, 30), Visit("V2", "C2", 0, 660, 0, 30, travel_extra=extra)]
    p = Problem(MON, clients, [_carer("K")], visits, settings=Settings(mileage_pence_per_mile=0),
                travel=LearnedTravel(EstimateTravel(), pairs))
    return _stops(solve_week(p, 1)[0])["V2"].travel_before


def test_peak_extra_is_not_added_on_a_learned_pair():
    assert _v2_travel_before({(A, B): 17}, 7) == 17  # learned minutes already include slow periods


def test_peak_extra_is_still_added_when_only_the_reverse_pair_is_learned():
    assert _v2_travel_before({(B, A): 17}, 7) == travel_minutes(A, B, "car") + 7


def test_is_learned_is_directional_and_car_only():
    t = LearnedTravel(EstimateTravel(), {(A, B): 17, (A, A): 5})
    assert t.is_learned(A, B, "car")
    assert not t.is_learned(B, A, "car")
    assert not t.is_learned(A, B, "foot")
    assert not t.is_learned(A, A, "car")
    assert not EstimateTravel().is_learned(A, B, "car")


def test_peak_extra_is_not_added_when_there_is_no_trip():
    clients = [Client("C1", "W", A, 0, "private")]
    visits = [Visit("V1", "C1", 0, 540, 0, 30), Visit("V2", "C1", 0, 600, 0, 30, travel_extra=9)]
    p = Problem(MON, clients, [_carer("K", home=A)], visits, settings=Settings(mileage_pence_per_mile=0))
    assert _stops(solve_week(p, 1)[0])["V2"].travel_before == 0


def test_visit_dict_round_trip_is_backward_compatible():
    v = Visit("V", "C", 0, 540, 0, 30)
    p = Problem(MON, [Client("C", "W", A, 0, "private")], [_carer("K")], [v])
    d = p.to_dict()
    assert d["visits"][0]["buffer_after"] == 0
    del d["visits"][0]["buffer_after"], d["visits"][0]["travel_extra"]
    assert Problem.from_dict(d).visits[0].buffer_after == 0
