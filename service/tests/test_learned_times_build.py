"""The build uses learned travel, slow-period and overrun figures (settings `learned_times`) and
the agency switch `use_learned_times`. Made-up data only."""
import pytest

from loidis_rota.travel import LearnedTravel
from loidis_service.bookings import parse_bookings
from loidis_service.build import build, peak_extra_for
from loidis_service.cll import fetch_api_data
from loidis_service.errors import ServiceError
from loidis_service.settings_file import DEFAULT_AGENCY, SettingsFile


def _build(files, learned, use=None):
    d = dict(files["settings_dict"])
    d["agency"] = dict(d["agency"])
    if use is not None:
        d["agency"]["use_learned_times"] = use
    if learned is not None:
        d["learned_times"] = learned
    rows = parse_bookings(files["bookings"])[0]
    return rows, build(rows, fetch_api_data(), SettingsFile.from_dict(d), "new", 0, {}, None)


def _figures(files):
    """Pick made-up ids from the fake week: two clients in one region, one booking."""
    rows, b = _build(files, None)
    rb = b.regions[0]
    v = rb.problem.visits[0]
    meta = rb.visit_meta[v.id].booking
    others = [c.id for c in rb.problem.clients if c.id != v.client_id]
    return rb, v, meta, others


def test_default_is_on_and_validated():
    assert DEFAULT_AGENCY["use_learned_times"] is True
    assert SettingsFile.from_dict({"version": 2}).agency["use_learned_times"] is True
    with pytest.raises(ServiceError):
        SettingsFile.from_dict({"version": 2, "agency": {"use_learned_times": "yes"}})


def test_peak_extra_only_inside_the_window_and_for_the_team():
    class B:  # a made-up booking
        def __init__(self, start, teams):
            self.start, self.teams = start, teams
    learned = {"peak_extra_basis": "travel_estimate",
               "peak_extra": [{"team": "Weymouth", "from": "07:00", "to": "09:00", "minutes": 4, "n": 9},
                              {"team": None, "from": "08:00", "to": "10:00", "minutes": 2, "n": 9}]}
    assert peak_extra_for(learned, B(7 * 60, ["Weymouth"])) == 4
    assert peak_extra_for(learned, B(8 * 60 + 30, ["Weymouth"])) == 4  # largest of the two
    assert peak_extra_for(learned, B(8 * 60 + 30, ["Leeds"])) == 2  # team null matches everyone
    assert peak_extra_for(learned, B(9 * 60, ["Weymouth"])) == 2  # 'to' is exclusive for the first
    assert peak_extra_for(learned, B(10 * 60, ["Weymouth"])) == 0
    assert peak_extra_for(learned, B(6 * 60, ["Weymouth"])) == 0
    informational = {**learned, "peak_extra_basis": "lateness_back_to_back"}
    assert peak_extra_for(informational, B(7 * 60, ["Weymouth"])) == 0  # lateness is not added to travel


def test_build_applies_buffer_peak_and_pairs_and_notices_them(files):
    rb, v, meta, others = _figures(files)
    a, c2 = rb.problem.clients[0], rb.problem.clients[1]
    h = f"{meta.start // 60:02d}:{meta.start % 60:02d}"
    learned = {
        "pair_travel": [{"from": a.id, "to": c2.id, "minutes": 90, "n": 5}],
        "peak_extra_basis": "travel_estimate",
        "peak_extra": [{"team": None, "from": h, "to": "23:59", "minutes": 3, "n": 9}],
        "overruns": [{"client_id": v.client_id, "booking_type": meta.booking_type, "minutes": 12, "n": 4}],
    }
    _, b = _build(files, learned)
    rb2 = next(r for r in b.regions if r.name == rb.name)
    got = rb2.problem.visit_by_id[v.id]
    assert got.buffer_after == 12 and got.duration == v.duration  # booked length untouched
    assert got.travel_extra == 3
    assert isinstance(rb2.problem.travel, LearnedTravel)
    assert rb2.problem.travel.minutes(a.location, c2.location, "car") == 90
    assert rb2.problem.travel.minutes(c2.location, a.location, "car") != 90 or a.location == c2.location
    (note,) = [n for n in b.notices if n["code"] == "learned_times_used"]
    assert "1 client-to-client" in note["message"]


def test_switch_off_or_no_figures_leaves_the_build_unchanged(files):
    rb, v, meta, _ = _figures(files)
    a, c2 = rb.problem.clients[0], rb.problem.clients[1]
    learned = {"pair_travel": [{"from": a.id, "to": c2.id, "minutes": 90, "n": 5}],
               "overruns": [{"client_id": v.client_id, "booking_type": meta.booking_type, "minutes": 12, "n": 4}]}
    for learned_, use in ((learned, False), (None, True), ({}, True)):
        _, b = _build(files, learned_, use)
        for r in b.regions:
            assert not isinstance(r.problem.travel, LearnedTravel)
            assert all(x.buffer_after == 0 and x.travel_extra == 0 for x in r.problem.visits)
        assert not [n for n in b.notices if n["code"] == "learned_times_used"]
