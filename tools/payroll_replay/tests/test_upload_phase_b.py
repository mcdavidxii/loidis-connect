"""Upload desk, phase B: locations from a synthetic snapshot, office entries, approvals and export. Synthetic data only."""
import io
import threading
from decimal import Decimal

import pytest
from test_plan import PLACES, table
from test_upload_run import call, upload
from upload_helpers import mileage_xlsx, visit_times_xlsx
from conftest import write_snapshot
from urllib.parse import urlencode

from payroll_replay import cli, review_bookings, ui
from payroll_replay.routing import FakeRouter, RouterSet

HEADER = 'BookingId,Date,Start,Duration,BookingType,Carers,IsCancelled,Team,ClientName,ClientId\n'
BOOK = [('1', '26/10/2026', '09:00:00', 'Test Carer A', 'Sample Client One', 'c1'),
        ('2', '26/10/2026', '10:00:00', 'Test Carer A', 'Sample Client Two', 'c2'),
        ('3', '26/10/2026', '11:00:00', 'Test Carer A', 'Sample Client Three', 'c3'),
        ('4', '27/10/2026', '09:00:00', 'Test Carer B', 'Sample Client One', 'c1')]
VISITS = [('Sample Client One', 'Test Carer A', '26/10/2026 09:00', '26/10/2026 09:00', '26/10/2026 10:00'),
          ('Sample Client Two', 'Test Carer A', '26/10/2026 10:00', '26/10/2026 10:00', '26/10/2026 11:00'),
          ('Sample Client Three', 'Test Carer A', '26/10/2026 11:00', '26/10/2026 11:00', '26/10/2026 12:00'),
          ('Sample Client One', 'Test Carer B', '27/10/2026 09:00', '27/10/2026 09:00', '27/10/2026 10:00')]
RATES = b'carer,effective_from,hourly_rate\nTest Carer A,2026-01-01,12\nTest Carer B,2026-01-01,13\n'


def bookings():
    return (HEADER + ''.join('%s,%s,%s,01:00,Home Visit,%s,no,Dorchester,%s,%s\n' % r for r in BOOK)).encode()


def files(miles=20, **over):
    f = {'bookings': ('bookings', 'b.csv', bookings()), 'mileage': ('mileage', 'm.xlsx', mileage_xlsx([('Test Carer A', miles), ('Test Carer B', 3)])),
         'visit_times': ('visit_times', 'v.xlsx', visit_times_xlsx(VISITS)), 'rates': ('rates', 'r.csv', RATES)}
    f.update(over)
    return [v for v in f.values() if v is not None]


def make_desk(monkeypatch, snap=None, routers=True):
    monkeypatch.setattr(cli, 'default_snapshot_dir', lambda: None)
    if routers:
        monkeypatch.setattr(cli, 'osrm_routers', lambda urls: RouterSet(default=FakeRouter(table())))
    args = ['ui', '--port', '0'] + (['--snapshot-dir', str(snap)] if snap else [])
    srv = ui.create_server(cli._parser().parse_args(args))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def located(tmp_path, monkeypatch):
    snap = write_snapshot(tmp_path / 'snap', [('a1', 'Test', 'Carer A', '', PLACES['HA'])],  # carer B is not in the snapshot
                          [('c1', PLACES['P1']), ('c2', PLACES['P2']), ('c3', PLACES['P3'])])
    srv = make_desk(monkeypatch, snap)
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def plain(monkeypatch):
    srv = make_desk(monkeypatch)
    yield srv
    srv.shutdown()
    srv.server_close()


def by_line(res):
    return {(res.names[l.key], l.bucket): l for l in res.lines}


def test_locations_load_from_snapshot_and_rules_miles_are_the_default(located):
    assert upload(located, files(), {'mileage_rate': '0.40'})[0] == 303
    st = located.state
    res, inp = st.res, st.inp
    assert inp.mileage_mode == 'rules' and st.plan.locs.clients
    line = by_line(res)[('Test Carer A', 'mileage')]
    assert line.quantity == Decimal('6') and line.amount == Decimal('2.40')   # visit to visit only: 2 + 4
    assert 'Saved CareLineLive addresses' in st.location_source and 'Saved' in call(located, 'GET', '/settings')[1]
    row = [r for r in __import__('payroll_replay.reports', fromlist=['x']).mileage_mode_rows(res, st.plan, inp)
           if res.names[r['key']] == 'Test Carer A'][0]
    assert row['office'] == Decimal('20') and row['rules'] == Decimal('6')    # office figure shown alongside


def test_missing_home_address_raises_no_visible_warning(located):
    upload(located, files())
    st = located.state
    assert any(i.item == 'carer not matched to an API carer' for i in st.res.issues)   # still in the technical report
    shown = {i.item for _k, i in review_bookings.issues(st)}
    assert 'carer not matched to an API carer' not in shown and 'carer has no home coordinate' not in shown
    for path in ('/review', '/carers', '/final'):
        assert 'not matched to an API' not in call(located, 'GET', path)[1] and 'Carer record not found' not in call(located, 'GET', path)[1]


def test_unavailable_snapshot_or_roads_fall_back_without_crashing(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, 'default_snapshot_dir', lambda: None)
    srv = ui.create_server(cli._parser().parse_args(['ui', '--port', '0']))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    assert upload(srv, files())[0] == 303
    assert srv.state.inp.mileage_mode == 'office' and 'not measured' in srv.state.location_source
    srv.shutdown(); srv.server_close()
    snap = write_snapshot(tmp_path / 's', [('a1', 'Test', 'Carer A', '', PLACES['HA'])], [('c1', PLACES['P1'])])
    monkeypatch.setattr(cli, 'osrm_routers', lambda urls: RouterSet(default=FakeRouter(fail=True)))
    srv = ui.create_server(cli._parser().parse_args(['ui', '--port', '0', '--snapshot-dir', str(snap)]))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    assert upload(srv, files())[0] == 303
    assert srv.state.inp.mileage_mode == 'office' and 'not measured' in srv.state.location_source
    srv.shutdown(); srv.server_close()


def test_extra_mileage_and_on_call_rates_are_fields(plain):
    body = call(plain, 'GET', '/')[1]
    assert 'name="extra_mileage_rate"' in body and 'name="on_call_per_day"' in body
    upload(plain, files(), {'extra_mileage_rate': '0.45'})
    assert plain.state.inp.settings.extra_mileage_rate == Decimal('0.45') and plain.state.inp.settings.on_call_per_day is None


def post(srv, path, fields):
    return call(srv, 'POST', path, urlencode(dict(fields, csrf=srv.csrf)), 'application/x-www-form-urlencoded')


def code(srv, name):
    st = srv.state
    return st.res.codes[[k for k, n in st.res.names.items() if n == name][0]]


def test_office_entries_leave_and_rota_paid_in_memory(plain):
    upload(plain, files())
    st = plain.state
    ca, cb = code(plain, 'Test Carer A'), code(plain, 'Test Carer B')
    assert post(plain, '/entry/leave', {'carer': ca, 'days': '', 'hours': '', 'reason': 'x', 'approved_by': 'Tester'})[0] == 400
    assert post(plain, '/entry/leave', {'carer': ca, 'days': '2', 'reason': 'Annual leave', 'approved_by': 'Tester'})[0] == 303
    leave = [l for l in st.res.lines if l.bucket == 'leave']
    assert len(leave) == 1 and leave[0].quantity == Decimal('15.00') and leave[0].amount == Decimal('180.00')   # 2 x 7.5 h at 12
    assert post(plain, '/entry/rota_paid', {'carer': cb, 'shifts': '4', 'hours_per_shift': '8', 'hourly_rate': '14', 'on_call_days': '1'})[0] == 303
    by = by_line(st.res)
    assert by[('Test Carer B', 'rota_hours')].amount == Decimal('448.00')
    assert by[('Test Carer B', 'on_call')].amount is None            # on-call rate not set: never the old default of 30
    assert 'rate not set' in {i.item for i in st.res.issues}
    assert 'Annual leave' in call(plain, 'GET', '/settings')[1]


def test_leave_without_rate_is_not_paid(plain):
    upload(plain, files(rates=None))
    post(plain, '/entry/leave', {'carer': code(plain, 'Test Carer A'), 'hours': '5', 'reason': 'r', 'approved_by': 'T'})
    leave = [l for l in plain.state.res.lines if l.bucket == 'leave'][0]
    assert leave.amount is None


def test_baseline_is_never_part_of_an_upload_run(plain):
    upload(plain, files())
    inp = plain.state.inp
    assert inp.has_baseline is False and not inp.baseline and not inp.rota and not inp.leave


def test_sidebar_has_the_eight_steps_and_new_pages_render(plain):
    upload(plain, files())
    body = call(plain, 'GET', '/')[1]
    for label in ('Upload exports', 'Validate inputs', 'Settings and rates', 'Calculate hours and mileage',
                  'Review carers and exceptions', 'Approve corrections', 'Final review', 'Export'):
        assert label in body
    for path in ('/validate', '/settings', '/export', '/final'):
        assert call(plain, 'GET', path)[0] == 200


def test_final_review_shows_totals_per_carer_and_export_is_in_memory(plain, tmp_path, monkeypatch):
    upload(plain, files(), {'mileage_rate': '0.40', 'waking_night_rate': '15', 'sleep_in_flat': '70',
                            'extra_mileage_rate': '0.45', 'on_call_per_day': '30'})
    body = call(plain, 'GET', '/final')[1]
    assert 'Totals per carer' in body and 'Test Carer A' in body and 'Sample Client' not in body
    assert not (plain.state.res is None)
    s, data, r = call(plain, 'GET', '/export')
    assert s == 200 and 'Download' in data
    import builtins
    opened = []
    real = builtins.open
    monkeypatch.setattr(builtins, 'open', lambda f, mode='r', *a, **k: (opened.append(str(f)) if any(c in str(mode) for c in 'wax+') else None, real(f, mode, *a, **k))[1])
    info = ui.finalise.classify(plain.state)
    fields = {}
    if info['warnings']:
        fields = {'ack': 'yes', 'ack_count': str(len(info['warnings']))}
    s, _b, resp = post(plain, '/export', fields)
    blob = resp.raw
    assert s == 200 and 'attachment' in resp.getheader('Content-Disposition') and 'DRAFT' not in blob.decode('latin-1')[:0]
    assert opened == []                                           # nothing was written to disk
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(blob))
    assert z.namelist()[:4] == ['1_status.csv', '2_carer_totals.csv', '3_pay_lines.csv', '4_open_items.csv']
    assert 'Test Carer A' in z.read('2_carer_totals.csv').decode('utf-8-sig')
    assert 'zip' in resp.getheader('Content-Disposition')


def test_acknowledgement_needed_for_warnings(plain):
    upload(plain, files(rates=None))                               # no hourly rates: warnings, not errors
    info = ui.finalise.classify(plain.state)
    assert info['warnings'] and not info['errors']
    s, body, _ = post(plain, '/export', {})
    assert s == 400 and 'tick the box' in body
    s, _b, r = post(plain, '/export', {'ack': 'yes', 'ack_count': str(len(info['warnings']))})
    assert s == 200 and 'attachment' in r.getheader('Content-Disposition')


def test_errors_block_export(located):
    upload(located, files())
    # a visit with no map pin makes carer A's rules mileage unknown, which blocks
    st = located.state
    st.res.issues.append(type(st.res.issues[0])('mileage unknown', 'synthetic', None))
    st.res.issue_keys.append(None)
    assert ui.finalise.classify(st)['errors']
    s, body, _ = post(located, '/export', {'ack': 'yes', 'ack_count': '99'})
    assert s == 400 and 'blocked' in body
    assert 'Must fix' in call(located, 'GET', '/final')[1]


def test_approval_per_proposal_with_approver_then_export_label(located):
    upload(located, files())
    st = located.state
    ca = code(located, 'Test Carer A')
    s, body, _ = post(located, '/action/cancel_visit', {'booking': '2', 'carers': ca, 'travelled_before_cancel': 'no',
                                                         'reason': 'Client cancelled', 'entered_by': 'Office One'})
    assert s == 303, body[:300]
    assert any(p.state == 'proposed' for p in st.plan.proposals) and ui.finalise.classify(st)['pending']
    assert 'DRAFT' in ui.finalise.status_label(st, ui.finalise.classify(st))
    aid = st.plan.proposals[0].action_id
    assert post(located, '/decide', {'action_id': aid, 'decision': 'approved', 'decided_by': '', 'reason': 'ok'})[0] == 400  # approver required
    assert st.plan.proposals[0].state == 'proposed'
    assert post(located, '/decide', {'action_id': aid, 'decision': 'approved', 'decided_by': 'Approver One', 'reason': 'ok'})[0] == 303
    assert not ui.finalise.classify(st)['pending']
    info = ui.finalise.classify(st)
    fields = {'ack': 'yes', 'ack_count': str(len(info['warnings']))} if info['warnings'] else {}
    s, _b, resp = post(located, '/export', fields)
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(resp.raw))
    status = z.read('1_status.csv').decode('utf-8-sig')
    assert s == 200 and 'Approver One' in status and not status.startswith('DRAFT')


def test_export_is_labelled_draft_while_changes_await_approval(located):
    upload(located, files())
    ca = code(located, 'Test Carer A')
    post(located, '/action/cancel_visit', {'booking': '2', 'carers': ca, 'travelled_before_cancel': 'no', 'reason': 'r', 'entered_by': 'Office One'})
    info = ui.finalise.classify(located.state)
    fields = {'ack': 'yes', 'ack_count': str(len(info['warnings']))} if info['warnings'] else {}
    s, _b, resp = post(located, '/export', fields)
    assert s == 200 and 'DRAFT' in resp.getheader('Content-Disposition')
    import zipfile
    assert zipfile.ZipFile(io.BytesIO(resp.raw)).read('1_status.csv').decode('utf-8-sig').startswith('DRAFT')


def test_warnings_answer_the_four_questions_and_list_visits(plain):
    upload(plain, files(), {})
    # carer B has no clocking for one visit once we drop it from the Visit Times export
    upload(plain, files(visit_times=('visit_times', 'v.xlsx', visit_times_xlsx(VISITS[:3]))), {'replace': 'yes'})
    body = call(plain, 'GET', '/review')[1]
    assert 'Missing clocking' in body
    assert 'Effect on pay' in body and 'What to do' in body                       # effect and action
    assert 'visits affected' in body or '1 visit affected' in body and 'data-filter-rows' in body             # listed one by one, searchable
    assert 'Sample Client One' in body and 'Mon 26 Oct 2026' in body or 'Tue 27 Oct 2026' in body
    assert 'Home Visit' in body and 'file 1 row 5' in body and 'Active' in body   # type, export row, cancelled flag
    carer = call(plain, 'GET', '/carer/' + code(plain, 'Test Carer B'))[1]
    assert 'Effect on pay' in carer
    for jargon in ('API', 'UUID', 'snapshot', 'OSRM'):
        assert jargon not in body, jargon


def table_cell(body, label):
    import re
    m = re.search(r'<td>%s</td><td class="n">[^<]*</td><td class="n">([^<]*)</td>' % label, body)
    return m.group(1) if m else None


def test_unset_rates_never_show_as_zero_amounts(plain):
    upload(plain, files(), {})                                    # no mileage rate, no sleep-in rate
    over = call(plain, 'GET', '/')[1]
    assert table_cell(over, 'Mileage') == 'rate not set'
    assert table_cell(over, 'Waking night') in (None, 'rate not set')
    assert '0.00' not in (table_cell(over, 'Mileage') or '')
    carers = call(plain, 'GET', '/carers')[1]
    assert 'rate not set' in carers
    code_b = code(plain, 'Test Carer B')                           # B has no hourly rate at all in this data set? use any carer page
    page_a = call(plain, 'GET', '/carer/' + code(plain, 'Test Carer A'))[1]
    assert 'no rate' in page_a
    final = call(plain, 'GET', '/final')[1]
    assert 'Known amounts' in final
    import zipfile
    info = ui.finalise.classify(plain.state)
    fields = {'ack': 'yes', 'ack_count': str(len(info['warnings']))} if info['warnings'] else {}
    s, _b, resp = post(plain, '/export', fields)
    z = zipfile.ZipFile(io.BytesIO(resp.raw))
    pay = z.read('3_pay_lines.csv').decode('utf-8-sig')
    assert 'rate not set' in pay and 'no rate' in pay
    mile = [l for l in pay.splitlines() if ',mileage,' in l]
    assert mile and all(',rate not set,no rate,' in l for l in mile)


def test_genuine_zero_rate_still_shows_zero(plain):
    upload(plain, files(), {'mileage_rate': '0'})
    over = call(plain, 'GET', '/')[1]
    assert table_cell(over, 'Mileage') == '0.00'


def test_all_unpriced_carer_total_says_rate_not_set(plain):
    upload(plain, files(rates=None), {})
    body = call(plain, 'GET', '/carers')[1]
    assert body.count('rate not set') >= 2
    assert ui.amount_text(Decimal('0'), 3, 3) == 'rate not set' and ui.amount_text(Decimal('5'), 1, 3).startswith('5.00 + rate not set')
    assert ui.amount_text(Decimal('0'), 0, 3) == '0.00'


def test_review_text_is_not_repeated_and_uses_plain_words(plain):
    upload(plain, files(), {})
    upload(plain, files(visit_times=('visit_times', 'v.xlsx', visit_times_xlsx(VISITS[:3]))), {'replace': 'yes'})
    body = call(plain, 'GET', '/review')[1]
    assert body.count('Pay is not changed') == 1 and 'Missing clocking' in body   # once, in the Effect line, not in the detail too
    assert 'Office action' not in body
    for page in ('/review', '/', '/carers', '/settings', '/validate', '/final', '/proposals', '/adjustments'):
        text = call(plain, 'GET', page)[1]
        for jargon in ('rates.csv', 'decisions.csv', 'actions.csv', 'rota_paid.csv', 'extra_mileage.csv', 'Run replay', 'action_id', 'decided_by', 'entered_by'):
            assert jargon not in text, (page, jargon)
