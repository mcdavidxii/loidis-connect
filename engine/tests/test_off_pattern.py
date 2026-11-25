"""Working days as a preference: a block marked off_pattern costs Settings.off_pattern_day_pence
to use, never outweighs filling a visit, and the days-a-week limit still holds (made-up data)."""

from dataclasses import replace
from datetime import date

from loidis_rota.models import Block, Carer, Client, Location, Problem, Settings, Visit
from loidis_rota.solver import solve_week

WEEK = date(2026, 11, 16)  # a Monday
HOME = Location(50.61, -2.45)
CLIENT = Client(id="C1", area="Weymouth", location=Location(50.612, -2.452),
                commissioned_minutes_week=0, funder="council")


def _carer(cid, blocks, max_days=7, max_minutes=3000):
    return Carer(
        id=cid, area="Weymouth", home=HOME, travel_mode="car", skills=[], gender="female",
        contracted_minutes_week=0, max_minutes_week=max_minutes,
        dbs_expiry=date(2028, 1, 1), training_expiry=date(2028, 1, 1),
        availability=blocks, max_days_week=max_days,
    )


def _worked(week, cid):
    return {res.day for res in week if res.routes.get(cid)}


def test_off_pattern_cost_prefers_the_carer_on_a_saved_day():
    # K2 is the familiar carer (continuity favours them) but Monday is not one of their days
    client = replace(CLIENT, recent_carers=["K2"])
    saved = _carer("K1", [Block(0, 420, 1200)])
    off = _carer("K2", [Block(0, 420, 1200, off_pattern=True)])
    visit = Visit("V1", client.id, 0, 600, 0, 60)
    free = Problem(WEEK, [client], [saved, off], [visit], settings=Settings(off_pattern_day_pence=0))
    assert solve_week(free, seconds_per_day=1)[0].assigned == {"V1": ["K2"]}
    costed = Problem(WEEK, [client], [saved, off], [visit], settings=Settings(off_pattern_day_pence=1500))
    assert solve_week(costed, seconds_per_day=1)[0].assigned == {"V1": ["K1"]}


def test_a_visit_is_filled_on_an_off_pattern_day_when_nobody_else_can():
    off = _carer("K2", [Block(0, 420, 1200, off_pattern=True)])
    visit = Visit("V1", CLIENT.id, 0, 600, 0, 60)
    problem = Problem(WEEK, [CLIENT], [off], [visit], settings=Settings(off_pattern_day_pence=500_000))
    week = solve_week(problem, seconds_per_day=1)
    assert week[0].assigned == {"V1": ["K2"]} and not week[0].unfilled


def test_days_cap_of_six_holds_when_every_day_is_off_pattern():
    carer = _carer("K1", [Block(d, 420, 1200, off_pattern=d >= 5) for d in range(7)], max_days=6)
    visits = [Visit(f"V{d}", CLIENT.id, d, 600, 30, 60) for d in range(7)]
    problem = Problem(WEEK, [CLIENT], [carer], visits, settings=Settings(off_pattern_day_pence=1500))
    week = solve_week(problem, seconds_per_day=1)
    assert len(_worked(week, "K1")) == 6
    assert sum(len(res.unfilled) for res in week) == 1


def test_leave_still_blocks_an_off_pattern_day():
    from loidis_rota.models import Absence

    off = _carer("K1", [Block(0, 420, 1200, off_pattern=True)])
    visit = Visit("V1", CLIENT.id, 0, 600, 0, 60)
    problem = Problem(WEEK, [CLIENT], [off], [visit], absences=[Absence("K1", 0, "annual_leave")],
                      settings=Settings(off_pattern_day_pence=1500))
    assert "V1" in solve_week(problem, seconds_per_day=1)[0].unfilled


def test_weekend_is_not_starved_when_carers_are_capped_at_five_and_demand_is_even():
    # 10 carers, each at most 5 of 7 days; 6 simultaneous visits every day need 6 carers a day:
    # 42 carer-days wanted out of 50 available, so a plan can cover every day
    carers = [_carer(f"K{i}", [Block(d, 0, 1440) for d in range(7)], max_days=5) for i in range(10)]
    visits = [Visit(f"V{d}-{i}", CLIENT.id, d, 600, 0, 60) for d in range(7) for i in range(6)]
    problem = Problem(WEEK, [CLIENT], carers, visits, settings=Settings(off_pattern_day_pence=1500, day_spread_pence=100))
    week = solve_week(problem, seconds_per_day=2)
    weekend = len(week[5].assigned) + len(week[6].assigned)
    total = sum(len(res.assigned) for res in week)
    print("filled", total, "of", len(visits), "weekend", weekend, "of 12")
    assert weekend >= 10  # the weekend keeps most of its cover


def _flex_carers(n, cap, saved_days=(0, 1, 2, 3, 4), off_days=(5, 6)):
    """Carers with `saved_days` saved and the rest off-pattern, all day."""
    return [_carer(f"K{i}", [Block(d, 420, 1200, off_pattern=d not in saved_days) for d in range(7)],
                   max_days=cap) for i in range(n)]


def _day_visits(days, per_day):
    return [Visit(f"V{d}-{i}", CLIENT.id, d, 600, 0, 60) for d in days for i in range(per_day)]


def test_off_pattern_days_use_only_spare_capacity_when_cap_equals_saved_days():
    # E carers are saved Mon-Fri, L carers Tue-Sun; everyone is capped at 5 days. Monday has
    # twice the usual demand, which tempts L onto Monday (off-pattern) and starves Sunday.
    early = [_carer(f"E{i}", [Block(d, 420, 1200, off_pattern=d > 4) for d in range(7)], max_days=5)
             for i in range(4)]
    late = [_carer(f"L{i}", [Block(d, 420, 1200, off_pattern=d == 0) for d in range(7)], max_days=5)
            for i in range(4)]
    visits = _day_visits(range(7), 4) + [Visit(f"X{i}", CLIENT.id, 0, 600, 0, 60) for i in range(4)]
    problem = Problem(WEEK, [CLIENT], early + late, visits, settings=Settings(off_pattern_day_pence=1))
    week = solve_week(problem, seconds_per_day=2)
    assert not week[6].unfilled  # Sunday keeps its saved-day carers
    assert len(week[0].unfilled) == 4  # Monday's extra demand is not met from off-pattern days
    for c in early + late:
        off = {5, 6} if c.id.startswith("E") else {0}
        assert not (_worked(week, c.id) & off)


def test_cap_six_gives_one_flexible_day_that_never_costs_a_saved_day():
    carers = _flex_carers(3, cap=6)
    visits = _day_visits(range(7), 3)
    problem = Problem(WEEK, [CLIENT], carers, visits, settings=Settings(off_pattern_day_pence=1500))
    week = solve_week(problem, seconds_per_day=2)
    for c in carers:
        worked = _worked(week, c.id)
        off = worked & {5, 6}
        assert len(off) <= 1 and len(worked) <= 6
        assert {0, 1, 2, 3, 4} <= worked  # every saved day is still worked (demand is there)


def test_leave_on_a_later_saved_day_frees_it_as_spare_for_an_earlier_off_pattern_day():
    from loidis_rota.models import Absence
    from loidis_rota.solver import solve_day

    # saved Tue-Sat (days 1-5), cap 5, off-pattern Monday. On leave on Saturday: Monday is spare.
    blocks = [Block(d, 420, 1200, off_pattern=(d in (0, 6))) for d in range(7)]
    visit = Visit("V0", CLIENT.id, 0, 600, 0, 60)
    carer = _carer("K1", blocks, max_days=5)
    base = Problem(WEEK, [CLIENT], [carer], [visit], settings=Settings(off_pattern_day_pence=1500))
    assert solve_day(base, 0, {}, 1, days_worked={}).unfilled  # no spare: Monday not offered
    leave = replace(base, absences=[Absence("K1", 5, "annual_leave")])
    assert solve_day(leave, 0, {}, 1, days_worked={}).assigned == {"V0": ["K1"]}


def test_fixed_mode_has_no_off_pattern_blocks_and_is_unaffected():
    carer = _carer("K1", [Block(d, 420, 1200) for d in (0, 1, 2, 3, 4)], max_days=5)
    visits = _day_visits(range(5), 1)
    problem = Problem(WEEK, [CLIENT], [carer], visits, settings=Settings(off_pattern_day_pence=1500))
    week = solve_week(problem, seconds_per_day=1)
    assert sum(len(r.unfilled) for r in week) == 0 and len(_worked(week, "K1")) == 5
