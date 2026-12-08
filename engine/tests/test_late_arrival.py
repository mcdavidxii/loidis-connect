"""late_arrival_minutes: a back-to-back visit may start a few minutes after its booked start at a
cheap rate (never time-critical, never shortened); beyond the allowance the full move cost applies.
All fixtures are made up; travel times are exact (a table), mileage is free."""
from datetime import date

from loidis_rota.models import Block, Carer, Client, Location, Problem, Settings, Visit
from loidis_rota.report import build_report
from loidis_rota.solver import solve_improve_week, solve_week
from loidis_rota.travel import MODES, MatrixTravel

MON = date(2026, 11, 16)
C1 = Location(50.60, -2.45)
C2 = Location(50.62, -2.45)  # carer "A" lives here
HB = Location(50.64, -2.45)  # carer "B" lives here
OVERHEAD = MODES["car"][1]


def _travel(t_chain, x):
    """Car minutes: C1<->C2 = t_chain, HB<->C2 = x, HB<->C1 far."""
    pairs = {(C1, C2): t_chain, (C2, C1): t_chain, (HB, C2): x, (C2, HB): x, (HB, C1): 40, (C1, HB): 40}
    return MatrixTravel({k: (m - OVERHEAD, 1.0) for k, m in pairs.items()})


def _problem(t_chain, x, allowance, v1_window=0, v2_window=30, with_b=True, improve=False, tol=0):
    def carer(cid, home):
        return Carer(id=cid, area="Weymouth", home=home, travel_mode="car", skills=[],
                     gender="female", contracted_minutes_week=0, max_minutes_week=3000,
                     dbs_expiry=date(2030, 1, 1), training_expiry=date(2030, 1, 1),
                     availability=[Block(d, 7 * 60, 20 * 60) for d in range(7)])

    carers = [carer("A", C2)] + ([carer("B", HB)] if with_b else [])
    clients = [Client("C1", "Weymouth", C1, 0, "private"), Client("C2", "Weymouth", C2, 0, "private")]
    visits = [
        Visit(id="V1", client_id="C1", day=0, start=540, window=v1_window, duration=60,
              current_carers=["A"] if improve else []),
        Visit(id="V2", client_id="C2", day=0, start=600, window=v2_window, duration=60,
              current_carers=["A"] if improve else []),
    ]
    settings = Settings(shift_pence_per_min=60, mileage_pence_per_mile=0, continuity_penalty_pence=0,
                        late_arrival_minutes=allowance, arrival_tolerance_minutes=tol)
    return Problem(MON, clients, carers, visits, settings=settings, travel=_travel(t_chain, x))


def _stops(day):
    return {st.visit_id: st for stops in day.routes.values() for st in stops}


def test_chain_is_late_with_allowance_and_keeps_duration():
    day = solve_week(_problem(8, 4, 10), seconds_per_day=2)[0]
    assert day.assigned == {"V1": ["A"], "V2": ["A"]}
    st = _stops(day)["V2"]
    assert st.start == 600 + 8 and st.end - st.start == 60


def test_without_allowance_the_visit_goes_to_another_carer():
    day = solve_week(_problem(8, 4, 0), seconds_per_day=2)[0]
    assert day.assigned["V2"] == ["B"]
    assert day.starts["V2"] == 600


def test_lateness_beyond_allowance_costs_the_full_move_rate():
    # 12 min late: 10 at the cheap rate + 2 at the full rate is dearer than B's detour
    day = solve_week(_problem(12, 5, 10), seconds_per_day=2)[0]
    assert day.assigned["V2"] == ["B"]
    # the same chain at 10 min is within the allowance: carer A, late
    day = solve_week(_problem(10, 5, 10), seconds_per_day=2)[0]
    assert day.assigned["V2"] == ["A"] and day.starts["V2"] == 610


def test_time_critical_visit_is_never_late():
    day = solve_week(_problem(8, 4, 10, v2_window=0), seconds_per_day=2)[0]
    assert day.assigned["V2"] == ["B"] and day.starts["V2"] == 600
    day = solve_week(_problem(8, 4, 10, v2_window=0, with_b=False), seconds_per_day=2)[0]
    assert len(day.unfilled) == 1  # the chain cannot be driven at booked times, and nobody is late
    assert all(start == {"V1": 540, "V2": 600}[vid] for vid, start in day.starts.items())


def test_improve_pin_may_arrive_late_and_report_classes_it():
    p = _problem(8, 4, 10, improve=True, tol=0)
    week, _ = solve_improve_week(p, 2)
    assert week[0].assigned == {"V1": ["A"], "V2": ["A"]} and week[0].starts["V2"] == 608
    items = {v["id"]: v for v in build_report(p, week, improve=True)["visits"]}
    assert items["V2"]["change_class"] == "late_arrival"
    assert items["V2"]["late_minutes"] == 8
    assert items["V1"]["late_minutes"] == 0
    assert not items["V2"].get("route_time_required")


def test_old_settings_json_still_loads():
    d = _problem(8, 4, 0).to_dict()
    del d["settings"]["late_arrival_minutes"], d["settings"]["late_pence_per_min"]
    assert Problem.from_dict(d).settings.late_arrival_minutes == 0
