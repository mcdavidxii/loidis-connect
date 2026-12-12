from types import SimpleNamespace

from test_plan import Env, bk
from payroll_replay import review_bookings, ui
from payroll_replay.client_names import client_display_names
from payroll_replay.model import Issue
from payroll_replay.routing import FakeRouter
from test_plan import table


def state(tmp_path, rows):
    env = Env(tmp_path)
    env.bookings = rows
    env.run()
    return SimpleNamespace(plan=env.plan, res=env.res, inp=env.inp, cmp_review=[], error=None,
                           by_code={code: key for key, code in env.res.codes.items()},
                           client_names=client_display_names(env.inp.bookings, env.plan.locs),
                           a=SimpleNamespace(period="2026-11"), file_mode=False)


def test_routine_exclusion_is_explained_without_adding_a_flag(tmp_path):
    st = state(tmp_path, [bk("internal-1", "", "09:00:00", "Test Carer A", btype="Office"),
                          bk("internal-2", "", "10:00:00", "Test Carer A", btype="Office")])
    page = ui.render_review(st)
    assert "Excluded from mileage by your settings · 2 bookings" in page
    assert "no action is needed" in page and "does not remove its booked hours" in page
    assert "Test Carer A" in page and "Office" in page and "09:00 – 10:00" in page
    assert "#day-2026-10-26-2" in page
    assert not any(word in page for word in ("internal-", "not about one carer", "skipped from legs", "Booking ids"))
    assert review_bookings.check_count(st) == len(st.res.issues) - 1
    assert not review_bookings.affected(st)


def test_missing_data_is_actionable_and_shared_visit_is_listed_once(tmp_path):
    st = state(tmp_path, [bk("one", "unknown", "09:00:00", "Test Carer A, Test Carer B"),
                          bk("two", "", "11:00:00", "Test Carer A"),
                          bk("three", "c1", "12:00:00", "Test Carer B", team="unmapped")])
    st.client_names["one"] = "Demo <client>"
    page = ui.render_review(st)
    assert page.count("Demo &lt;client&gt;") == 1 and "Demo <client>" not in page
    assert page.count("#day-2026-10-26-1") == 2
    assert "Check the client’s map pin" in page and "Check which client was visited" in page
    assert "Check the travel area" in page and "mileage may be incomplete" in page
    assert "For information" not in page
    assert len(review_bookings.affected(st)) == 2
    assert review_bookings.check_count(st) == len(st.res.issues)
    assert "Check the affected visits" in ui.render_mileage(st)


def test_unassigned_bookings_show_actual_scope_names_time_and_next_step(tmp_path):
    st = state(tmp_path, [bk("unassigned", "c1", "09:30:00", ""),
                          bk("cancelled", "c2", "11:00:00", "", cancelled="Yes"),
                          bk("other-team", "c3", "12:00:00", "", team="Leeds"),
                          bk("outside", "c4", "13:00:00", "", day="24/11/2026"),
                          bk("allocated", "c1", "14:00:00", "Test Carer A")])
    st.inp.teams = ["dorchester"]
    st.inp.settings.include_cancelled = False
    st.client_names["unassigned"] = "Demo <client>"
    checks, notes = review_bookings.sections(st)
    assert [b.booking_id for b in review_bookings.unassigned(st)] == ["unassigned"]
    assert "Check who attended · 1 booking" in checks
    assert "Demo &lt;client&gt;" in checks and "Demo <client>" not in checks
    assert "Home Visit" in checks and "Mon 26 Oct 2026 · 09:30 – 10:30" in checks
    assert "hours are not counted" in checks and "correct the source allocation" in checks
    assert "does not prove that nobody attended" in checks
    assert 'data-status="cancelled"' not in checks and "12:00" not in checks and "13:00" not in checks
    assert 'class="panel mileage-check unassigned"' in checks
    assert all(f'id="{control}"' in checks for control in ("unassigned-search", "unassigned-count", "unassigned-status"))
    assert review_bookings.unassigned_count(st) == 1
    assert not notes
    assert not any(i.item == "bookings with no carer" for _, i in review_bookings.issues(st))
    assert review_bookings.check_count(st) == len(review_bookings.issues(st)) + 1
    st.inp.settings.include_cancelled = True
    assert len(review_bookings.unassigned(st)) == 2
    assert 'data-status="cancelled"' in review_bookings.sections(st)[0]


def test_out_of_scope_unassigned_aggregate_is_not_a_false_flag(tmp_path):
    st = state(tmp_path, [bk("other-team", "c1", "09:00:00", "", team="Leeds")])
    st.inp.teams = ["dorchester"]
    assert any(i.item == "bookings with no carer" for i in st.res.issues)
    assert not review_bookings.unassigned(st)
    assert review_bookings.sections(st) == ("", "")
    assert review_bookings.check_count(st) == len(review_bookings.issues(st))


def test_unpaid_home_location_flags_are_hidden_without_changing_engine_issues(tmp_path):
    env = Env(tmp_path)
    env.bookings = [bk("one", "c1", "09:00:00", "Test Carer A"),
                    bk("two", "c2", "10:00:00", "Test Carer A")]
    env.carers = []
    env.run()
    st = SimpleNamespace(plan=env.plan, res=env.res, inp=env.inp, cmp_review=[])
    original = list(st.res.issues)
    assert any(i.item == "carer not matched to an API carer" for i in original)
    assert any(i.item == "legs with unknown distance" for i in original)
    visible = [i.item for _, i in review_bookings.issues(st)]
    assert "carer not matched to an API carer" not in visible
    assert "legs with unknown distance" not in visible
    assert st.res.issues == original
    st.inp.settings.pay_home_legs = True
    visible = [i.item for _, i in review_bookings.issues(st)]
    assert "carer not matched to an API carer" in visible
    assert "legs with unknown distance" in visible


def test_missing_intervisit_distance_stays_actionable(tmp_path):
    env = Env(tmp_path)
    env.bookings = [bk("one", "c1", "09:00:00", "Test Carer A"),
                    bk("two", "c2", "10:00:00", "Test Carer A")]
    env.router = FakeRouter(table(missing=[("P1", "P2")]))
    env.carers = []
    env.run()
    st = SimpleNamespace(plan=env.plan, res=env.res, inp=env.inp, cmp_review=[])
    visible = review_bookings.issues(st)
    assert any(i.item == "legs with unknown distance" for _, i in visible)
    key, issue = next((k, i) for k, i in visible if i.item == "legs with unknown distance")
    title, message = review_bookings.explain(st, key, issue)
    assert title == "Missing journey distances" and "1 journey has" in message
    assert "Rules mileage is unavailable" in message


def test_router_warning_hidden_only_with_evidence_of_home_only_missing_legs(tmp_path):
    st = state(tmp_path, [bk("one", "c1", "09:00:00", "Test Carer A")])
    day = next(iter(st.plan.book.days.values()))
    for leg in day.legs:
        leg.miles = None
    issue = Issue("routing unavailable", "Synthetic routing failure")
    st.res.issues.append(issue)
    st.res.issue_keys.append(None)
    assert issue not in [i for _, i in review_bookings.issues(st)]
    st.plan.book = None
    assert issue in [i for _, i in review_bookings.issues(st)]


def test_unassigned_source_details_show_only_safe_row_and_generic_file_number(tmp_path):
    st = state(tmp_path, [bk("one", "c1", "09:00:00", ""), bk("two", "c2", "10:00:00", "")])
    st.inp.bookings[0].source = "bookings-3.csv#47"
    st.inp.bookings[1].source = "SyntheticConfidentialFilename.csv#91"
    checks, _ = review_bookings.sections(st)
    assert "Original file 3 · row 47" in checks
    assert "Original row 91" in checks
    assert "Row 1 is the header" in checks
    assert "SyntheticConfidentialFilename" not in checks and "bookings-3.csv" not in checks
