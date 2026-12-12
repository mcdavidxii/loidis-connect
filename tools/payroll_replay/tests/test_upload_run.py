"""Upload-driven run end to end: synthetic files only, no real data, no disk inputs."""
import builtins
import http.client
import threading
from decimal import Decimal
from pathlib import Path

import pytest
from upload_helpers import (bookings_csv, journal_xlsx, mileage_xlsx, multipart, visit_times_xlsx)

from payroll_replay import cli, outputs, ui, plan as planner
from payroll_replay.util import InputError

BOUNDARY = 'test-boundary'
ROWS = [
    ('B1', '25/10/2026', '09:00:00', '01:00', 'Home Visit', 'Test Carer A', 'no', 'Sample Client One'),
    ('B2', '25/10/2026', '11:00:00', '01:00', 'Home Visit', 'Test Carer A', 'no', 'Sample Client Two'),
    ('B3', '25/10/2026', '14:00:00', '01:00', 'Home Visit', 'Test Carer A', 'no', 'Sample Client Three'),
    ('B4', '26/10/2026', '09:00:00', '01:00', 'Home Visit', 'Test Carer B', 'no', 'Sample Client One'),
    ('B5', '26/10/2026', '11:00:00', '01:00', 'Home Visit', 'Test Carer B', 'no', 'Sample Client Two'),
    ('B6', '27/10/2026', '22:00:00', '10:00', 'Sleeping Night', 'Test Carer A', 'no', 'Sample Client One'),
    ('B7', '28/10/2026', '22:00:00', '08:00', 'Waking Night', 'Test Carer B', 'no', 'Sample Client Two'),
]
VISITS = [
    ('Sample Client One', 'Test Carer A', '25/10/2026 09:00', '25/10/2026 09:00', '25/10/2026 10:00'),   # fine
    ('Sample Client Two', 'Test Carer A', '25/10/2026 11:00', '25/10/2026 11:02', '25/10/2026 12:05'),   # fine
    # B3: no row at all
    ('Sample Client One', 'Test Carer B', '26/10/2026 09:00', '26/10/2026 09:00', None),                 # no check-out
    ('Sample Client Two', 'Test Carer B', '26/10/2026 11:00', '26/10/2026 11:00', '26/10/2026 13:00'),   # an hour late out
]
RATES = b'carer,effective_from,hourly_rate\nTest Carer A,2026-01-01,12\n'  # no rate for Test Carer B


def files(**over):
    f = {'bookings': ('bookings', 'b.csv', bookings_csv(ROWS)),
         'mileage': ('mileage', 'm.xlsx', mileage_xlsx([('Test Carer A', 12), ('Test Carer B', 5)])),
         'visit_times': ('visit_times', 'vt.xlsx', visit_times_xlsx(VISITS)),
         'rates': ('rates', 'r.csv', RATES)}
    f.update(over)
    return [v for v in f.values() if v is not None]


@pytest.fixture
def desk(monkeypatch):
    monkeypatch.setattr(cli, 'default_snapshot_dir', lambda: None)  # these tests do not use location data
    a = cli._parser().parse_args(['ui', '--port', '0'])
    srv = ui.create_server(a)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def call(srv, method, path, body=None, ctype=None):
    c = http.client.HTTPConnection('127.0.0.1', srv.server_port)
    h = {'Host': '127.0.0.1:%d' % srv.server_port, 'Cookie': '%s=%s' % (ui.COOKIE, srv.token)}
    if ctype:
        h['Content-Type'] = ctype
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    raw = r.read()
    data = raw.decode('utf-8', errors='replace')
    r.raw = raw
    c.close()
    return r.status, data, r


def upload(srv, flist, fields=None):
    f = {'csrf': srv.csrf, 'period': '2026-11'}
    f.update(fields or {})
    if any(k.endswith(('_rate', '_flat', '_per_day')) for k in f):
        f.setdefault('rates_by', 'Test Office')
    return call(srv, 'POST', '/upload', multipart(flist, f, BOUNDARY), 'multipart/form-data; boundary=' + BOUNDARY)


def test_blank_start_shows_required_upload_screen(desk):
    status, body, _ = call(desk, 'GET', '/')
    assert status == 200 and desk.state.res is None
    assert 'name="mileage"' in body and 'name="visit_times"' in body and 'name="journal"' in body
    assert 'Optional</small></label>\n<p>Use the Mileage' not in body
    import re
    for field in ('mileage', 'visit_times'):
        tag = re.search(r'<input[^>]*name="%s"[^>]*>' % field, body).group(0)
        assert ' required' in tag
    assert 'recommended' in body and 'fewer visits' in body
    assert 'Visit Financials' in body and 'sample' in body


def test_missing_required_files_show_plain_english_error(desk):
    status, body, _ = upload(desk, files(mileage=None))
    assert status == 400 and 'Mileage report' in body and 'required' in body
    status, body, _ = upload(desk, files(visit_times=None))
    assert status == 400 and 'Visit Times' in body
    assert desk.state.res is None


def test_upload_needs_csrf(desk):
    status, _b, _ = upload(desk, files(), {'csrf': 'wrong'})
    assert status == 403 and desk.state.res is None


def test_upload_runs_engine_and_lands_on_review(desk):
    status, _b, r = upload(desk, files())
    assert status == 303 and r.getheader('Location') == '/'
    st = desk.state
    assert st.res is not None and st.a.period == '2026-11'
    assert call(desk, 'GET', '/')[0] == 200
    for path in ('/review', '/carers', '/mileage', '/suggestions', '/final', '/proposals', '/travel', '/adjustments', '/upload'):
        assert call(desk, 'GET', path)[0] == 200, path
    _s, body, _ = call(desk, 'GET', '/review')
    assert 'missing check-out' in body.lower() and 'missing clocking' in body.lower() and 'rate not set' in body.lower()


def test_visit_times_raise_review_items_but_never_change_hours(desk):
    upload(desk, files())
    res = desk.state.res
    items = {(i.item, i.name) for i in res.issues}
    assert ('missing clocking', 'Test Carer A') in items          # B3 has no Visit Times row
    assert ('missing check-out', 'Test Carer B') in items         # B4 arrived, never left
    assert ('check-out far from booked', 'Test Carer B') in items  # B5 left two hours after the booked finish
    detail = ' '.join(i.detail for i in res.issues if i.item == 'check-out far from booked')
    assert 'row 6' in detail and 'B5' not in detail and 'Pay is not changed' not in detail and 'Office action' not in detail and 'Sample Client' not in detail
    far = [i for i in res.issues if i.item == 'check-out far from booked'][0]
    assert far.refs == ('B5',)
    # pay basis stays the booked hours: A has B1+B2+B3 = 3 h base regardless of clockings
    key_a = [k for k, n in res.names.items() if n == 'Test Carer A'][0]
    base = [l for l in res.lines if l.key == key_a and l.bucket == 'base']
    assert sum(l.quantity for l in base) == Decimal('3.00')


def test_rows_for_a_carer_present_in_visit_times_make_no_item(desk):
    ok = [v for v in VISITS if v[1] == 'Test Carer A'] + [('Sample Client Three', 'Test Carer A', '25/10/2026 14:00', '25/10/2026 14:00', '25/10/2026 15:00')]
    ok += [('Sample Client One', 'Test Carer A', '27/10/2026 22:00', '27/10/2026 22:00', '28/10/2026 08:00'),
           ('Sample Client Two', 'Test Carer B', '28/10/2026 22:00', '28/10/2026 22:00', '29/10/2026 06:00')]
    ok += [('Sample Client One', 'Test Carer B', '26/10/2026 09:00', '26/10/2026 09:00', '26/10/2026 10:00'),
           ('Sample Client Two', 'Test Carer B', '26/10/2026 11:00', '26/10/2026 11:00', '26/10/2026 12:00')]
    upload(desk, files(visit_times=('visit_times', 'vt.xlsx', visit_times_xlsx(ok))))
    kinds = {i.item for i in desk.state.res.issues}
    assert not kinds & {'missing clocking', 'missing check-in', 'missing check-out', 'check-out far from booked'}


def test_journal_optional_and_on_screen_fallback_note(desk):
    upload(desk, files())
    st = desk.state
    assert st.plan.have_journal is False
    _s, body, _ = call(desk, 'GET', '/suggestions')
    assert 'No journal given' in body
    j = journal_xlsx([('25/10/2026', '09:30', 'Sample Client One', 'Visit Note', 'Test Carer A')])
    status, _b, _ = upload(desk, files(journal=('journal', 'j.xlsx', j)), {'replace': 'yes'})
    assert status == 303 and st.plan.have_journal is True
    assert st.plan.evidence_stats['journal_note_entries'] == 1


def test_second_upload_needs_replace_and_failed_run_keeps_draft(desk, monkeypatch):
    upload(desk, files())
    st = desk.state
    first = st.res
    status, body, _ = upload(desk, files())
    assert status == 400 and 'Tick the box' in body and st.res is first
    from payroll_replay import visit_times

    def fail(*a, **k):
        raise ValueError('synthetic failure')
    monkeypatch.setattr(visit_times, 'check_clockings', fail)
    status, body, _ = upload(desk, files(), {'replace': 'yes'})
    assert status == 400 and 'The run failed' in body
    assert st.res is first and st.a.period == '2026-11' and call(desk, 'GET', '/')[0] == 200
    monkeypatch.undo()
    assert upload(desk, files(), {'replace': 'yes'})[0] == 303 and st.res is not first


def test_missing_rates_show_no_invented_money(desk):
    upload(desk, files())
    res = desk.state.res
    by = {}
    for l in res.lines:
        by.setdefault((res.names[l.key], l.bucket), l)
    assert by[('Test Carer A', 'base')].amount == Decimal('36.00')           # 3 h at the typed 12
    assert by[('Test Carer B', 'base')].amount is None and by[('Test Carer B', 'base')].rate is None
    for key in (('Test Carer A', 'sleep_in'), ('Test Carer B', 'waking_night'),
                ('Test Carer A', 'mileage'), ('Test Carer B', 'mileage')):
        assert by[key].amount is None and by[key].rate is None, key
    assert by[('Test Carer A', 'mileage')].quantity == Decimal('12')
    assert Decimal('60') not in [l.rate for l in res.lines] and Decimal('14') not in [l.rate for l in res.lines]
    assert Decimal('0.35') not in [l.rate for l in res.lines]
    items = {i.item for i in res.issues}
    assert 'rate not set' in items and 'no rate' in items
    code = res.codes[[k for k, n in res.names.items() if n == 'Test Carer B'][0]]
    _s, body, _ = call(desk, 'GET', '/carer/' + code)
    assert 'no rate' in body


def test_typed_rates_are_used(desk):
    upload(desk, files(), {'mileage_rate': '0.40', 'waking_night_rate': '15', 'sleep_in_flat': '70'})
    res = desk.state.res
    by = {(res.names[l.key], l.bucket): l for l in res.lines}
    assert by[('Test Carer A', 'mileage')].amount == Decimal('4.80')
    assert by[('Test Carer A', 'sleep_in')].amount == Decimal('70.00')
    assert by[('Test Carer B', 'waking_night')].amount == Decimal('120.00')
    assert 'rate not set' not in {i.item for i in res.issues}


def test_replay_defaults_unchanged_outside_upload_mode():
    from payroll_replay.model import Settings
    s = Settings()
    assert (s.sleep_in_flat, s.waking_night_rate, s.mileage_rate) == (Decimal('60'), Decimal('14'), Decimal('0.35'))


def test_upload_run_reads_no_default_or_historical_files(tmp_path, monkeypatch, desk):
    """Decoy historical PAYROLL files at every default location: none may be opened, and none may reach the result.
    (Address data from the CareLineLive snapshot is not payroll data and is covered by its own test.)"""
    decoy_root = tmp_path / 'repo'
    snap = decoy_root / 'data' / 'private' / 'trial' / 'api_raw'
    snap.mkdir(parents=True)
    (snap / 'clients.json').write_text('{"decoy": true}')
    (decoy_root / 'data' / 'private' / 'rates.csv').write_text('carer,effective_from,hourly_rate\nDecoy Person,2026-01-01,99\n')
    cwd = tmp_path / 'cwd'
    cwd.mkdir()
    for name in ('rates.csv', 'bookings1.csv', 'settings.json', 'leave.csv', 'booked_baseline.csv', 'rota_paid.csv', 'hours_adjustments.csv'):
        (cwd / name).write_text('carer,effective_from,hourly_rate\nDecoy Person,2026-01-01,99\n')
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(outputs, 'repo_root', lambda: decoy_root)

    def boom(*a, **k):
        raise AssertionError('period-folder file resolution used in upload mode')
    monkeypatch.setattr(cli, '_resolve_paths', boom)

    touched = []
    real_open, real_rb, real_rt, real_popen = builtins.open, Path.read_bytes, Path.read_text, Path.open

    def watch(p):
        if str(p).startswith(str(tmp_path)):
            touched.append(str(p))

    def spy_open(f, *a, **k):
        watch(f)
        return real_open(f, *a, **k)

    def spy_rb(self):
        watch(self)
        return real_rb(self)

    def spy_rt(self, *a, **k):
        watch(self)
        return real_rt(self, *a, **k)

    def spy_popen(self, *a, **k):
        watch(self)
        return real_popen(self, *a, **k)
    monkeypatch.setattr(builtins, 'open', spy_open)
    monkeypatch.setattr(Path, 'read_bytes', spy_rb)
    monkeypatch.setattr(Path, 'read_text', spy_rt)
    monkeypatch.setattr(Path, 'open', spy_popen)

    status, _b, _ = upload(desk, files())
    assert status == 303 and desk.state.res is not None
    assert touched == []
    names = set(desk.state.res.names.values())
    assert names == {'Test Carer A', 'Test Carer B'}
    assert not any(l.rate == Decimal('99') for l in desk.state.res.lines)
    assert not any('Decoy' in str(i.detail) for i in desk.state.res.issues)


def test_file_mode_without_period_is_refused():
    a = cli._parser().parse_args(['ui', '--file-mode', '--port', '0'])
    with pytest.raises(InputError):
        ui.create_server(a)
