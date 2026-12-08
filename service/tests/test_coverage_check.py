from datetime import date
from types import SimpleNamespace

from loidis_rota.models import Block, Carer, Client, Location, Problem, Visit
from loidis_rota.solver import DayResult, Stop

from loidis_service.build import Build, RegionBuild, VisitMeta
from loidis_service.coverage import coverage_check
from loidis_service.scoring import score_current


def _fixture():
    monday = date(2026, 11, 23)
    home = Location(50.6, -2.4)
    expiry = date(2030, 1, 1)
    carer = Carer("A", "Region", home, "car", [], "female", 0, 600, expiry, expiry, [Block(0, 480, 780)])
    client = Client("C", "Region", home, 90, "private")
    visits = [
        Visit("booked", client.id, 0, 540, 0, 30, current_carers=["A"]),
        Visit("repaired", client.id, 0, 570, 15, 30, current_carers=["A"]),
        Visit("review", client.id, 0, 900, 0, 30, current_carers=["A"]),
        Visit("gap", client.id, 0, 645, 0, 30),
    ]
    problem = Problem(monday, [client], [carer], visits)
    meta = {v.id: VisitMeta(SimpleNamespace(day=monday, team="Branch"), False, None) for v in visits}
    region = RegionBuild("Region", problem, meta, {}, {}, {v.id: v.current_carers for v in visits}, set(), {})
    plan = Build(monday, [region], [], 1, "improve")
    baseline = [DayResult(day) for day in range(7)]
    baseline[0].assigned = {"booked": ["A"], "repaired": ["A"]}
    baseline[0].starts = {"booked": 540, "repaired": 580}
    baseline[0].routes = {"A": [Stop("booked", 540, 570, 0, 0), Stop("repaired", 580, 610, 0, 0)]}
    _, current = score_current(region)
    return plan, baseline, current


def test_coverage_check_accounts_for_repairs_and_excluded_bookings():
    build, baseline, current = _fixture()
    improved = [DayResult(day) for day in range(7)]
    improved[0].assigned = {**baseline[0].assigned, "gap": ["A"]}
    improved[0].routes = {"A": [*baseline[0].routes["A"], Stop("gap", 645, 675, 0, 0)]}
    outside = SimpleNamespace(booking_id="outside", day=build.week_start, team="", start=660)

    audit = coverage_check(
        build, {"Region": improved}, {"Region": baseline}, {"Region": current}, [outside],
    )

    assert (audit["originally_covered"], audit["as_booked"], audit["with_repair"], audit["needs_review"]) == (4, 1, 1, 2)
    assert audit["recovered_gaps"] == 1
    assert audit["common_travel"]["visits"] == 2
    assert {
        item["booking_id"]: item["validated_start"]
        for item in audit["bookings"] if item["validated_start"]
    } == {"booked": "09:00", "repaired": "09:40"}
    assert all(item["reason"] for item in audit["bookings"] if item["status"] == "needs_review")


def test_lost_coverage_falls_back_to_the_validated_week_with_a_warning():
    from loidis_service.coverage import fall_back_to_validated

    build, baseline, current = _fixture()
    missing = [DayResult(day) for day in range(7)]

    weeks, warnings = fall_back_to_validated(build, {"Region": missing}, {"Region": baseline})

    assert weeks["Region"] is baseline
    assert [w["code"] for w in warnings] == ["improve_fell_back_to_validated"]
    assert "booked" in warnings[0]["message"] and "repaired" in warnings[0]["message"]
    assert "2 booking(s)" in warnings[0]["message"]
    # the coverage check then runs on the validated week without failing
    audit = coverage_check(build, weeks, {"Region": baseline}, {"Region": current}, [])
    assert audit["protected_covered"] == 2


def test_no_fallback_when_validated_coverage_is_kept():
    from loidis_service.coverage import fall_back_to_validated

    build, baseline, _ = _fixture()
    weeks, warnings = fall_back_to_validated(build, {"Region": baseline}, {"Region": baseline})
    assert weeks["Region"] is baseline and warnings == []


def test_recovery_by_day_in_plain_words_and_fallback():
    build, baseline, current = _fixture()
    improved = [DayResult(day) for day in range(7)]
    improved[0].assigned, improved[0].routes = baseline[0].assigned, baseline[0].routes
    improved[0].recovery = "accepted"
    improved[1].recovery = "rejected: no gain"
    improved[2].recovery = "rejected: solver failed"
    audit = coverage_check(build, {"Region": improved}, {"Region": baseline}, {"Region": current}, [])
    assert [(d["day"], d["date"], d["status"]) for d in audit["recovery_by_day"]] == [
        (0, "2026-11-23", "recovered gaps"), (1, "2026-11-24", "no gaps recovered"),
        (2, "2026-11-25", "recovery could not keep every covered booking, kept the validated day")]
    assert set(audit["recovery_by_day"][0]) == {"region", "day", "date", "status"}  # no names
    fell = coverage_check(build, {"Region": improved}, {"Region": baseline}, {"Region": current}, [], {"Region"})
    assert {d["status"] for d in fell["recovery_by_day"]} == {"fell back to validated rota"}


def test_result_notice_counts_visits_given_an_off_grid_time():
    from loidis_service.result import off_grid_notice

    build, baseline, _ = _fixture()
    build.regions[0].problem.settings.time_step_minutes = 15
    assert off_grid_notice(build, {"Region": baseline}) is None
    baseline[0].off_grid = {"repaired"}
    note = off_grid_notice(build, {"Region": baseline})
    assert note["code"] == "off_grid_times"
    assert note["message"] == "1 visit uses a time off the 15-minute steps so it could be covered."
    baseline[1].off_grid = {"a", "b"}
    assert off_grid_notice(build, {"Region": baseline})["message"].startswith("3 visits use a time off")
