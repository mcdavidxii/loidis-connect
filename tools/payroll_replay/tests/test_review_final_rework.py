"""Review (step 5) grouped by carer with shared 'checked' state, and the reworked final review (step 7). Synthetic data only."""
import io
import re
import zipfile

from test_pay_period import fl  # noqa: F401
from test_upload_phase_b import post
from test_upload_run import call, desk, files, upload  # noqa: F401
from upload_helpers import mileage_xlsx

from payroll_replay import finalise, review_bookings, ui


def warn_ids(srv):
    info = finalise.classify(srv.state)
    return [finalise.item_id(*w) for w in info['warnings']], info


def test_review_is_grouped_by_carer_with_severity_chips_and_plurals(desk):
    upload(desk, files())
    page = call(desk, 'GET', '/review')[1]
    assert 'class="chips"' in page and 'Must fix</span>' in page and 'Warnings</span>' in page and 'Info</span>' in page
    assert 'id="review-type"' in page and 'id="review-carer"' in page and 'Show checked' in page
    assert page.count('class="panel carer-card"') >= 2
    card_a = re.search(r'<section class="panel carer-card" data-carer="test carer a".*?</section>', page, re.S)[0]
    assert 'Test Carer A' in card_a and ' h · ' in card_a and ' mi · ' in card_a
    assert 'pill warn' in page and 'Mark as checked' in page
    assert 'visit(s)' not in page and re.search(r'\b1 visit affected|\b\d+ visits affected', page)
    assert '1 visits' not in page


def test_plural_helper():
    assert finalise.plural(1, 'visit') == '1 visit' and finalise.plural(2, 'visit') == '2 visits'
    assert finalise.plural(1, 'warning is', 'warnings are') == '1 warning is'


def test_checked_is_shared_between_review_final_and_export(desk):
    upload(desk, files())
    ids, info = warn_ids(desk)
    assert ids
    s, body, _ = post(desk, '/review/check', {'id': ids[0], 'action': 'check'})
    assert s == 400 and 'Enter your name' in body and not desk.state.checked
    s, _b, _ = post(desk, '/review/check', {'id': ids[0], 'action': 'check', 'reviewer': 'Reviewer One'})
    assert s == 303 and desk.state.reviewer == 'Reviewer One'
    page = call(desk, 'GET', '/review')[1]
    assert 'name="reviewer" value="Reviewer One"' in page            # the name is asked only once per session
    assert ('i-' + ids[0]) not in page                                # checked items are hidden by default
    shown = call(desk, 'GET', '/review?show=checked')[1]
    assert 'i-' + ids[0] in shown and 'Checked by Reviewer One' in shown
    final = call(desk, 'GET', '/final')[1]
    assert 'Warnings checked (1 of %d)' % len(ids) in final
    s, _b, _ = post(desk, '/review/check', {'id': ids[0], 'action': 'uncheck'})
    assert desk.state.checked == {} and s == 303
    post(desk, '/review/check', {'id': ids[0], 'action': 'check', 'reviewer': 'Reviewer One'})
    # export: only the still-unchecked warnings need the acknowledgement; the status CSV says who checked
    n = len(ids) - 1
    s, body, _ = post(desk, '/export', {'ack': 'yes', 'ack_count': str(len(ids))})
    assert s == 400
    s, _b, r = post(desk, '/export', {'ack': 'yes', 'ack_count': str(n)})
    assert s == 200
    z = zipfile.ZipFile(io.BytesIO(r.raw))
    items = z.read('4_open_items.csv').decode('utf-8-sig')
    assert 'Checked by' in items and 'Reviewer One' in items
    assert 'Warnings checked: 1 of %d' % len(ids) in z.read('1_status.csv').decode('utf-8-sig')


def test_must_fix_cannot_be_checked_and_shows_how_to_fix(desk):
    # a Mileage report row for a carer with no bookings is a blocking item
    upload(desk, files(mileage=('mileage', 'm.xlsx', mileage_xlsx([('Test Carer A', 12), ('Test Carer B', 5), ('Test Carer Nobody', 3)]))))
    info = finalise.classify(desk.state)
    assert info['errors']
    iid = finalise.item_id(*info['errors'][0])
    s, body, _ = post(desk, '/review/check', {'id': iid, 'action': 'check', 'reviewer': 'Reviewer One'})
    assert s == 400 and 'cannot be marked as checked' in body and not desk.state.checked
    page = call(desk, 'GET', '/review')[1]
    block = re.search(r'<details class="item" id="i-%s".*?</details>' % iid, page, re.S)[0]
    assert 'pill bad' in block and 'How to fix' in block and 'Mark as checked' not in block
    assert 'Not ready: 1 must fix' in call(desk, 'GET', '/final')[1] or 'Not ready:' in call(desk, 'GET', '/final')[1]


def test_readiness_states_and_checklist(desk):
    upload(desk, files())
    final = call(desk, 'GET', '/final')[1]
    ids, info = warn_ids(desk)
    assert re.search(r'%d warnings? to check' % len(ids), final) and 'Ready to export' not in final
    miss = sum(1 for r in finalise.carer_rows(desk.state) if r['no_rate'])
    for label in ('Files checked', 'Rates set (%d missing)' % miss, 'Corrections decided', 'Pay period: standard'):
        assert label in final
    assert 'href="/settings">Rates set' in final and 'href="/review">Warnings checked (0 of %d)' % len(ids) in final
    for i in ids:
        post(desk, '/review/check', {'id': i, 'action': 'check', 'reviewer': 'Reviewer One'})
    assert 'Ready to export' in call(desk, 'GET', '/final')[1]


def test_final_totals_two_decimal_miles_total_row_and_unpriced_badge(desk):
    upload(desk, files())
    final = call(desk, 'GET', '/final')[1]
    assert '<tr class="total-row"><td><strong>Total</strong>' in final
    assert not re.search(r'<td class="n">\d+\.\d{3,}</td>', final)          # no 3+ decimal figures in the table
    assert re.search(r'<td class="n">\d+\.\d\d</td>', final)
    assert 'pill neutral' in final and 'rate not set' in final                # Test Carer B has no hourly rate
    assert final.count('class="metrics"') == 1 and final.count('<strong>') >= 4
    stats = re.search(r'<div class="metrics">(.*?)</div>\s*<section', final, re.S)[1]
    assert len(re.findall(r'<strong>', stats)) == 4
    assert 'Approvals recorded' not in final and 'warning(s)' not in final


def test_final_lists_open_items_compactly_linking_to_review(desk):
    upload(desk, files())
    final = call(desk, 'GET', '/final')[1]
    ids, _ = warn_ids(desk)
    assert 'Open items (%d)' % len(ids) in final
    assert all('href="/review#i-%s"' % i in final for i in ids)
    assert 'Effect on pay' not in final and 'What to do' not in final
    assert 'Not checked' in final


def test_rate_entry_markup_supports_enter_navigation(desk):
    upload(desk, files())
    page = call(desk, 'GET', '/settings')[1]
    assert page.count('data-rate-form') == 2
    assert page.count('data-nav="rate"') >= 7 and page.count('data-nav="after"') == 2
    js = call(desk, 'GET', '/static/app.js')[1]
    assert "event.key" in js and "'Enter'" in js and 'ArrowDown' in js
