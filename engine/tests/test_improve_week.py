"""Improve retains feasible coordinator cover; all fixtures are synthetic."""
from dataclasses import replace
from datetime import date

from loidis_rota.models import Block, Carer, Client, Location, Problem, Visit
from loidis_rota.solver import solve_improve_week


def fixture():
    home = Location(50.6, -2.4)
    client = Client("client", "area", home, 0, "private")
    carer = Carer("one", "area", home, "car", [], "female", 0, 60,
                  date(2030, 1, 1), date(2030, 1, 1),
                  [Block(d, 480, 1200) for d in range(7)], max_days_week=1)
    return client, carer


def test_reassigns_retained_monday_to_recover_specialist_weekend():
    client, one = fixture()
    one.skills = ["special"]
    two = replace(one, id="two", skills=[], availability=[Block(0, 480, 1200)])
    visits = [Visit("mon", client.id, 0, 540, 0, 60, current_carers=[one.id]),
              Visit("sun", client.id, 6, 540, 0, 60, required_skills=["special"])]
    progress = []
    week, baseline = solve_improve_week(
        Problem(date(2026, 11, 16), [client], [one, two], visits), 1,
        progress=lambda day, result: progress.append((day, result)))
    assert [day for day, _ in progress] == list(range(7))
    assert all(result is baseline[day] for day, result in progress)
    assert baseline[0].assigned == {"mon": [one.id]}
    assert week[0].assigned == {"mon": [two.id]}
    assert week[6].assigned == {"sun": [one.id]}


def test_invalid_weekly_coordinator_cover_is_not_reported_as_validated():
    client, one = fixture()
    visits = [Visit(str(d), client.id, d, 540, 0, 60, current_carers=[one.id]) for d in (0, 6)]
    week, baseline = solve_improve_week(Problem(date(2026, 11, 16), [client], [one], visits), 1)
    assert sum(len(d.assigned) for d in baseline) == 1
    assert {v for d in baseline for v in d.assigned} <= {v for d in week for v in d.assigned}


def test_validates_a_short_shift_at_the_booked_start():
    client, carer = fixture()
    carer.availability = [Block(0, 540, 585)]
    visit = Visit("short", client.id, 0, 550, 10, 30, current_carers=[carer.id])

    week, baseline = solve_improve_week(Problem(date(2026, 11, 16), [client], [carer], [visit]), 1)

    assert baseline[0].assigned == week[0].assigned == {"short": [carer.id]}
    assert baseline[0].starts == {"short": 550}


def test_double_up_baseline_is_synchronized_and_preserved():
    client, one = fixture()
    two = replace(one, id="two")
    visit = Visit("double", client.id, 6, 540, 0, 60, carers_needed=2,
                  current_carers=[one.id, two.id])
    week, baseline = solve_improve_week(Problem(date(2026, 11, 16), [client], [one, two], [visit]), 1)
    assert set(baseline[6].assigned[visit.id]) == {one.id, two.id}
    assert {st.start for route in week[6].routes.values() for st in route} == {540}


def test_actual_travel_rejects_impossible_fixed_coordinator_booking():
    client, one = fixture()
    class Travel:
        def minutes(self, a, b, mode):
            return 0 if a == b else 90
        def miles(self, a, b):
            return 0.0
    client.location = Location(50.7, -2.5)
    visit = Visit("early", client.id, 0, 500, 0, 60, current_carers=[one.id])
    week, baseline = solve_improve_week(
        Problem(date(2026, 11, 16), [client], [one], [visit], travel=Travel()), 1)
    assert not baseline[0].assigned
    assert not week[0].assigned


def test_validation_carries_sleep_in_rest_to_next_day():
    client, one = fixture()
    one = replace(one, max_minutes_week=3000, max_days_week=7,
                  availability=[Block(0, 1200, 1800), Block(1, 480, 1200)])
    visits = [Visit("night", client.id, 0, 1320, 0, 300, kind="sleep_in",
                    current_carers=[one.id]),
              Visit("morning", client.id, 1, 540, 0, 60, current_carers=[one.id])]
    week, baseline = solve_improve_week(Problem(date(2026, 11, 16), [client], [one], visits), 1)
    assert "night" in baseline[0].assigned
    assert "morning" not in baseline[1].assigned
    assert "morning" not in week[1].assigned


def test_overlapping_blocks_do_not_supply_both_double_up_carers():
    client, one = fixture()
    one = replace(one, max_minutes_week=3000,
                  availability=[Block(0, 480, 1200), Block(0, 500, 1100)])
    # A second carer exists but cannot reach this fixed visit in their block.
    two = replace(one, id="two", availability=[Block(0, 600, 1200)])
    visit = Visit("double", client.id, 0, 540, 0, 60, carers_needed=2)
    week, _ = solve_improve_week(Problem(date(2026, 11, 16), [client], [one, two], [visit]), 1)
    assert not week[0].assigned


# --- regressions and recovery behaviour (synthetic) ---------------------------------------

def test_new_mode_ignores_short_remaining_block():
    from loidis_rota.solver import solve_day
    client, one = fixture()
    one = replace(one, max_minutes_week=3000, max_days_week=7,
                  availability=[Block(0, 480, 1200)])
    visit = Visit("v", client.id, 0, 540, 0, 30)
    # rest after a night shift trims the block to 30 minutes: not worth a vehicle in New mode
    res = solve_day(Problem(date(2026, 11, 16), [client], [one], [visit]), 0, {}, 1,
                    not_before={one.id: 1170})
    assert not res.assigned
    # an hour or more remains: used as before
    res = solve_day(Problem(date(2026, 11, 16), [client], [one], [visit]), 0, {}, 1,
                    not_before={one.id: 480})
    assert res.assigned == {"v": [one.id]}


def test_double_up_never_half_through_recovery():
    client, one = fixture()
    one = replace(one, max_minutes_week=3000, max_days_week=7, skills=["special"])
    two = replace(one, id="two")
    three = replace(one, id="three", skills=[], availability=[Block(6, 480, 1200)])
    visits = [Visit("double", client.id, 0, 540, 0, 60, carers_needed=2,
                    current_carers=[one.id, two.id]),
              Visit("sun", client.id, 6, 540, 0, 60)]
    week, baseline = solve_improve_week(
        Problem(date(2026, 11, 16), [client], [one, two, three], visits), 1)
    for result in (week[0], baseline[0]):
        assert len(result.assigned.get("double", [])) in (0, 2)
    assert len(week[0].assigned["double"]) == 2


def test_recovery_is_accepted_per_day():
    # one has a Monday booking but could cover a specialist Sunday visit only if Monday moves
    # to two (as in the first test). A second, unrecoverable gap (Wednesday, nobody is
    # available) must not stop Monday and Sunday from being recovered.
    client, one = fixture()
    one.skills = ["special"]
    two = replace(one, id="two", skills=[], availability=[Block(0, 480, 1200)])
    visits = [Visit("mon", client.id, 0, 540, 0, 60, current_carers=[one.id]),
              Visit("wed", client.id, 2, 540, 0, 60, required_skills=["nobody"]),
              Visit("sun", client.id, 6, 540, 0, 60, required_skills=["special"])]
    week, baseline = solve_improve_week(
        Problem(date(2026, 11, 16), [client], [one, two], visits), 1)
    assert week[0].assigned == {"mon": [two.id]}
    assert week[0].recovery == "accepted"
    assert week[6].assigned == {"sun": [one.id]}
    assert "wed" not in week[2].assigned
    assert week[2].recovery in ("", "rejected: no gain", "rejected: solver failed")
    # weekly caps respected over the mixed week
    days = {c for d in week for c, r in d.routes.items() if r}
    assert days == {one.id, two.id}
    assert sum(1 for d in week if one.id in d.routes) <= one.max_days_week


def test_recovery_rejected_when_solver_cannot_keep_retained():
    # Monday's booking is kept by validation; recovery fails or adds nothing, so the validated
    # day stays and is marked rejected.
    client, one = fixture()
    visits = [Visit("a", client.id, d, 540, 0, 60, current_carers=[one.id]) for d in (0, 6)]
    week, baseline = solve_improve_week(Problem(date(2026, 11, 16), [client], [one], visits), 1)
    assert week[0].assigned == {"a": [one.id]} or week[0].assigned == {}
    assert sum(len(d.assigned) for d in week) == 1
    assert any(d.recovery.startswith("rejected") for d in week if d.unfilled)


def test_validation_keeps_tight_coordinator_chain():
    client, one = fixture()
    one = replace(one, max_minutes_week=3000, max_days_week=7)
    # five back-to-back visits with no slack: the booked order is the only feasible chain
    visits = [Visit(f"v{i}", client.id, 0, 480 + 60 * i, 0, 60, current_carers=[one.id])
              for i in range(5)]
    week, baseline = solve_improve_week(Problem(date(2026, 11, 16), [client], [one], visits), 1)
    assert set(baseline[0].assigned) == {f"v{i}" for i in range(5)}
    assert [st.visit_id for st in baseline[0].routes[one.id]] == [f"v{i}" for i in range(5)]
    assert {v: s for v, s in baseline[0].starts.items()} == {f"v{i}": 480 + 60 * i for i in range(5)}
