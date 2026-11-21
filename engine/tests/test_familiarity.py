"""Client.familiarity: the continuity penalty is weighted by how often a carer went."""

from datetime import date

from loidis_rota.models import Block, Carer, Client, Location, Problem, Settings, Visit
from loidis_rota.solver import solve_week


def _carer(cid):
    return Carer(
        id=cid, area="Weymouth", home=Location(50.612, -2.452), travel_mode="car", skills=[],
        gender="female", contracted_minutes_week=0, max_minutes_week=3000,
        dbs_expiry=date(2028, 1, 1), training_expiry=date(2028, 1, 1),
        availability=[Block(0, 7 * 60, 20 * 60)],
    )


def _problem(familiarity, recent=()):
    client = Client(
        id="C001", area="Weymouth", location=Location(50.612, -2.452),
        commissioned_minutes_week=0, funder="council", recent_carers=list(recent),
        familiarity=familiarity,
    )
    visit = Visit(id="V1", client_id="C001", day=0, start=10 * 60, window=0, duration=60)
    return Problem(date(2026, 11, 16), [client], [_carer("K001"), _carer("K002")], [visit],
                   settings=Settings(continuity_penalty_pence=1000))


def _who(problem):
    return solve_week(problem, seconds_per_day=2)[0].assigned["V1"]


def test_frequent_carer_preferred_over_occasional():
    assert _who(_problem({"K001": 0.1, "K002": 0.6})) == ["K002"]
    assert _who(_problem({"K001": 0.6, "K002": 0.1})) == ["K001"]


def test_empty_familiarity_uses_recent_carers():
    assert _who(_problem({}, recent=["K002"])) == ["K002"]


def test_familiarity_round_trips():
    p = _problem({"K002": 0.6})
    assert Problem.from_dict(p.to_dict()).clients[0].familiarity == {"K002": 0.6}
