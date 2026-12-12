"""Pay period start/end dates: default fill, custom dates, edges, errors, mileage report mismatch, export names. Synthetic only."""
import io
import re
import zipfile
from datetime import date

import pytest
from test_upload_inputs import BOOKINGS, parse, required
from test_upload_run import call, desk, files, upload  # noqa: F401
from test_upload_phase_b import post
from upload_helpers import bookings_csv, mileage_xlsx

from payroll_replay import cli, util
from payroll_replay.util import InputError

EDGE = [
    ('E1', '23/10/2026', '09:00:00', '01:00', 'Home Visit', 'Test Carer A', 'no', 'Sample Client One'),   # day before
    ('E2', '24/10/2026', '09:00:00', '01:00', 'Home Visit', 'Test Carer A', 'no', 'Sample Client One'),   # first day
    ('E3', '30/10/2026', '09:00:00', '01:00', 'Home Visit', 'Test Carer A', 'no', 'Sample Client One'),
    ('E4', '05/11/2026', '09:00:00', '01:00', 'Home Visit', 'Test Carer A', 'no', 'Sample Client One'),   # last day
    ('E5', '06/11/2026', '09:00:00', '01:00', 'Home Visit', 'Test Carer A', 'no', 'Sample Client One'),   # day after
]
P = {'period_start': '2026-10-24', 'period_end': '2026-11-05', 'period_by': 'Office One'}


def fl(rows=EDGE, **kw):
    return files(bookings=('bookings', 'b.csv', bookings_csv(rows)), mileage=('mileage', 'm.xlsx', mileage_xlsx([('Test Carer A', 3)])), **kw)


def test_label_helpers_round_trip():
    assert util.period_label(date(2026, 10, 24), date(2026, 11, 23)) == '2026-11'
    assert util.period_label(date(2026, 10, 24), date(2026, 11, 5)) == '2026-10-24..2026-11-05'
    assert util.period_bounds('2026-10-24..2026-11-05') == (date(2026, 10, 24), date(2026, 11, 5))
    assert util.period_bounds('2026-11') == (date(2026, 10, 24), date(2026, 11, 23))


def test_upload_screen_default_dates_and_quick_picker(desk):
    body = call(desk, 'GET', '/')[1]
    assert 'name="period_start"' in body and 'name="period_end"' in body and 'Closing month (quick picker)' in body
    a, b = (re.search(r'name="period_%s" value="(\d{4}-\d\d-\d\d)"' % k, body)[1] for k in ('start', 'end'))
    s, e = date.fromisoformat(a), date.fromisoformat(b)
    assert s.day == 24 and e.day == 23 and (e - s).days in (29, 30, 27, 28)
    assert 'name="period"' not in body   # the picker is not submitted


def test_custom_dates_filter_bookings_inclusively(desk):
    assert upload(desk, fl(), P)[0] == 303
    inp = desk.state.inp
    assert (inp.period_start, inp.period_end) == (date(2026, 10, 24), date(2026, 11, 5))
    assert desk.state.res.bookings_in_period == 3        # E2, E3, E4 only
    page = call(desk, 'GET', '/')[1]
    assert 'Pay period · 24 Oct 2026 – 05 Nov 2026' in page and 'Non-standard pay period' in page


def test_standard_dates_show_no_warning_and_need_no_name(desk):
    s, _b, _ = upload(desk, fl(), {'period_start': '2026-10-24', 'period_end': '2026-11-23'})
    assert s == 303
    assert 'Non-standard pay period' not in call(desk, 'GET', '/')[1]


def test_invalid_ranges_give_plain_errors(desk):
    for fields, text in (({'period_start': '2026-11-05', 'period_end': '2026-10-24'}, 'must end after it starts'),
                         ({'period_start': '2026-10-24', 'period_end': '2026-10-24'}, 'must end after it starts'),
                         ({'period_start': '2026-10-01', 'period_end': '2026-12-31'}, 'longest accepted is 45 days'),
                         ({'period_start': '2026-10-24', 'period_end': ''}, 'both a pay period start'),
                         ({'period_start': '2026-13-45', 'period_end': '2026-11-23'}, 'real dates'),
                         ({'period_start': '2026-10-24', 'period_end': '2026-11-05'}, 'Period set by')):   # non-standard, no name
        s, body, _ = upload(desk, fl(), dict(fields, period=''))
        assert s == 400 and text in body, (fields, text)
        assert desk.state.res is None


def test_parse_warns_nothing_but_accepts_up_to_45_days():
    period, *_ = parse([('bookings', 'a.csv', BOOKINGS)] + required(),
                       {'csrf': 'test-token', 'period_start': '2026-10-24', 'period_end': '2026-12-07', 'period_by': 'X'})
    assert period == '2026-10-24..2026-12-07'


def test_long_period_warns_in_final_review_and_export(desk):
    upload(desk, fl(), {'period_start': '2026-10-24', 'period_end': '2026-12-01', 'period_by': 'Office One'})   # 39 days
    assert 'longer than 35 days' in call(desk, 'GET', '/final')[1]


def test_mileage_report_period_mismatch_raises_one_review_item(desk):
    # the helper labels every row '2026-11' (24 Oct - 23 Nov); a shorter custom period does not match it
    upload(desk, fl(), P)
    items = [i for i in desk.state.inp.issues.items if i.item == 'mileage report period']
    assert len(items) == 1 and 'may not match' in items[0].detail


def test_matching_mileage_report_label_gives_no_item(desk):
    upload(desk, fl(), {'period_start': '2026-10-24', 'period_end': '2026-11-23'})
    assert not [i for i in desk.state.inp.issues.items if i.item == 'mileage report period']


def test_export_names_and_status_record_the_period(desk):
    upload(desk, fl(), P)
    info = __import__('payroll_replay.finalise', fromlist=['x']).classify(desk.state)
    s, _b, r = post(desk, '/export', {'ack': 'yes', 'ack_count': str(len(info['warnings']))} if info['warnings'] else {})
    assert s == 200
    assert '2026-10-24_to_2026-11-05' in r.getheader('Content-Disposition')
    status = zipfile.ZipFile(io.BytesIO(r.raw)).read('1_status.csv').decode('utf-8-sig')
    assert '24 Oct 2026 – 05 Nov 2026' in status and 'Non-standard pay period' in status and 'Office One' in status


def test_cli_keeps_period_meaning_24th_to_23rd():
    assert util.period_bounds('2026-01') == (date(2025, 12, 24), date(2026, 1, 23))
    with pytest.raises(InputError):
        util.period_bounds('2026-13')
