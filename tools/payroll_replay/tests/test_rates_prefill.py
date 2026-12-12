"""Pre-filled company rates and per-carer rates from an office rates file. Synthetic data only."""
import io
import re
import threading
import zipfile
from decimal import Decimal

import pytest
from test_upload_phase_b import RATES, files, post
from test_upload_run import ROWS, call, files as plain_files, upload  # noqa: F401
from upload_helpers import bookings_csv

from payroll_replay import cli, rates_source, ui


def start(monkeypatch, tmp_path, rates_text=None, flag=True, default=False):
    monkeypatch.setattr(cli, 'default_snapshot_dir', lambda: None)
    args = ['ui', '--port', '0', '--no-routing']
    path = tmp_path / 'office_rates.csv'
    if rates_text is not None:
        path.write_text(rates_text)
        if flag:
            args += ['--rates-file', str(path)]
        if default:
            monkeypatch.setattr(rates_source, 'default_rates_file', lambda root: path)
    srv = ui.create_server(cli._parser().parse_args(args))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def srv_factory(monkeypatch, tmp_path):
    made = []

    def make(**kw):
        s = start(monkeypatch, tmp_path, **kw)
        made.append(s)
        return s
    yield make
    for s in made:
        s.shutdown()
        s.server_close()


FILE = 'carer,effective_from,hourly_rate\nTest Carer A,2026-01-01,12\nTest Carer B,2026-01-01,13\nTest Carer Z,2026-01-01,99\n'
NIGHTS = [('N1', '27/10/2026', '22:00:00', '10:00', 'Sleeping Night', 'Test Carer A', 'no', 'Sample Client One'),
          ('N2', '28/10/2026', '22:00:00', '08:00', 'Waking Night', 'Test Carer B', 'no', 'Sample Client Two')]


def night_files(**over):
    from upload_helpers import mileage_xlsx, visit_times_xlsx
    rows = ROWS[:5] + NIGHTS
    base = {'bookings': ('bookings', 'b.csv', bookings_csv(rows)),
            'mileage': ('mileage', 'm.xlsx', mileage_xlsx([('Test Carer A', 10), ('Test Carer B', 5)])),
            'visit_times': ('visit_times', 'v.xlsx', visit_times_xlsx([]) if False else __import__('test_upload_run').visit_times_xlsx(__import__('test_upload_run').VISITS))}
    base.update(over)
    return [v for v in base.values() if v is not None]


def lines(srv):
    res = srv.state.res
    return {(res.names[l.key], l.bucket): l for l in res.lines}


def test_upload_screen_prefills_company_rates_and_says_so(srv_factory):
    srv = srv_factory()
    body = call(srv, 'GET', '/')[1]
    for name, value in (('sleep_in_flat', '60'), ('waking_night_rate', '14'), ('on_call_per_day', '30'), ('mileage_rate', '0.35'), ('extra_mileage_rate', '0.45')):
        assert re.search(r'name="%s"[^>]*value="%s"' % (name, value), body), name
    assert 'Pre-filled from the November 2026 payroll' in body and 'check before use' in body
    assert 'No office rates file was found' in body


def test_prefilled_rates_are_used_when_submitted_unchanged(srv_factory):
    srv = srv_factory()
    upload(srv, night_files(), {'sleep_in_flat': '60', 'waking_night_rate': '14', 'mileage_rate': '0.35', 'extra_mileage_rate': '0.45', 'on_call_per_day': '30'})
    by = lines(srv)
    assert by[('Test Carer A', 'sleep_in')].amount == Decimal('60.00')
    assert by[('Test Carer B', 'waking_night')].amount == Decimal('112.00')       # 8 h at 14, no hourly rate needed
    assert by[('Test Carer A', 'mileage')].amount == Decimal('3.50')                # 10 mi at 0.35
    assert srv.state.upload['rate_log'] == []                                       # nothing changed
    page = call(srv, 'GET', '/settings')[1]
    assert page.count('Pre-filled from the November 2026 payroll') >= 5


def test_blank_company_rate_still_means_rate_not_set(srv_factory):
    srv = srv_factory()
    upload(srv, night_files(), {'sleep_in_flat': ''})
    assert lines(srv)[('Test Carer A', 'sleep_in')].amount is None


def test_editing_a_company_rate_changes_the_amount_and_is_recorded(srv_factory):
    srv = srv_factory()
    upload(srv, night_files(), {'sleep_in_flat': '60', 'mileage_rate': '0.35'})
    form = {'mileage_rate': '0.35', 'extra_mileage_rate': '0.45', 'waking_night_rate': '14', 'sleep_in_flat': '70', 'on_call_per_day': '30'}
    s, body, _ = post(srv, '/settings/rates', form)
    assert s == 400 and 'Changed by' in body and lines(srv)[('Test Carer A', 'sleep_in')].amount == Decimal('60.00')   # name needed
    s, _b, _ = post(srv, '/settings/rates', dict(form, changed_by='Office One'))
    assert s == 303
    assert lines(srv)[('Test Carer A', 'sleep_in')].amount == Decimal('70.00')
    page = call(srv, 'GET', '/settings')[1]
    assert 'Changed in this session (was £60' in page and 'Office One' in page
    final = call(srv, 'GET', '/final')[1]
    assert 'Rates used' in final and 'Office One' in final and 'changed from £60' in final
    info = ui.finalise.classify(srv.state)
    s, _b, resp = post(srv, '/export', {'ack': 'yes', 'ack_count': str(len(info['warnings']))} if info['warnings'] else {})
    status = zipfile.ZipFile(io.BytesIO(resp.raw)).read('1_status.csv').decode('utf-8-sig')
    assert 'Rates used' in status and 'Office One' in status and 'November 2026 payroll' in status


def test_rates_file_prefills_the_per_carer_table(srv_factory):
    srv = srv_factory(rates_text=FILE)
    assert 'pre-filled from the office rates file' in call(srv, 'GET', '/')[1]
    upload(srv, night_files(), {})
    page = call(srv, 'GET', '/settings')[1]
    assert re.search(r'Test Carer A</b>.*?<input name="rate_C01"[^>]*value="12"', page, re.S)
    assert 'Office rates file, loaded' in page
    assert 'Test Carer Z' not in page and 'Test Carer Z' not in {n for n in srv.state.res.names.values()}   # unbooked carers are not added
    assert lines(srv)[('Test Carer A', 'base')].amount is not None


def test_default_path_is_used_when_no_flag(srv_factory):
    srv = srv_factory(rates_text=FILE, flag=False, default=True)
    upload(srv, night_files(), {})
    assert 'Office rates file, loaded' in call(srv, 'GET', '/settings')[1]


def test_uploaded_rates_file_overrides_the_office_file(srv_factory):
    srv = srv_factory(rates_text=FILE)
    mine = b'carer,effective_from,hourly_rate\nTest Carer A,2026-01-01,20\n'
    upload(srv, night_files(rates=('rates', 'r.csv', mine)), {})
    by = lines(srv)
    assert by[('Test Carer A', 'base')].rate == Decimal('20') and by[('Test Carer B', 'base')].rate is None
    assert 'uploaded rates file' in call(srv, 'GET', '/settings')[1].lower()


def test_missing_or_bad_rates_file_gives_empty_table_without_crashing(srv_factory, tmp_path):
    srv = srv_factory()                                               # nothing found
    assert upload(srv, night_files(), {})[0] == 303
    page = call(srv, 'GET', '/settings')[1]
    assert 'No rate' in page and 'rate_C01' in page and lines(srv)[('Test Carer A', 'base')].amount is None
    bad = srv_factory(rates_text='not,a,rates,file\n1,2,3,4\n')
    assert upload(bad, night_files(), {})[0] == 303 and 'could not be read' in call(bad, 'GET', '/settings')[1]


def test_editing_and_adding_carer_rates_reruns_and_is_recorded(srv_factory):
    srv = srv_factory(rates_text=FILE)
    upload(srv, night_files(), {})
    ca = srv.state.res.codes[[k for k, n in srv.state.res.names.items() if n == 'Test Carer A'][0]]
    cb = srv.state.res.codes[[k for k, n in srv.state.res.names.items() if n == 'Test Carer B'][0]]
    before = lines(srv)[('Test Carer A', 'base')].amount
    s, body, _ = post(srv, '/settings/carer-rates', {'rate_' + ca: '15', 'rate_' + cb: '13'})
    assert s == 400 and 'Changed by' in body
    s, _b, _ = post(srv, '/settings/carer-rates', {'rate_' + ca: '15', 'rate_' + cb: '13', 'changed_by': 'Office Two'})
    assert s == 303
    assert lines(srv)[('Test Carer A', 'base')].amount > before and lines(srv)[('Test Carer A', 'base')].rate == Decimal('15')
    page = call(srv, 'GET', '/settings')[1]
    assert 'Changed in this session' in page and 'Office Two' in page and 'Hourly rate for Test Carer A' in page
    s, _b, _ = post(srv, '/settings/carer-rates', {'rate_' + ca: 'abc', 'changed_by': 'X'})
    assert s == 400
    s, _b, _ = post(srv, '/settings/carer-rates', {'new_name': 'Test Carer B', 'new_rate': '14', 'changed_by': 'Office Two'})
    assert s == 303 and lines(srv)[('Test Carer B', 'base')].rate == Decimal('14')


def test_only_the_rates_file_may_prefill_historical_payroll_files_are_never_read(srv_factory, tmp_path, monkeypatch):
    """R4: rates are the one allowed pre-fill. Bookings, mileage, baseline, leave, adjustments and a final sheet beside it are never opened."""
    import builtins
    from pathlib import Path
    from payroll_replay import outputs
    root = tmp_path / 'repo'
    folder = root / rates_source.DEFAULT_RATES_FILE.parent
    folder.mkdir(parents=True)
    rates_path = folder / 'rates.csv'
    rates_path.write_text(FILE)
    for name in ('bookings.csv', 'booked_baseline.csv', 'leave.csv', 'hours_adjustments.csv', 'rota_paid.csv', 'mileage_report.xlsx', 'final.xlsx', 'settings.json'):
        (folder / name).write_text('decoy,1\n')
    monkeypatch.setattr(outputs, 'repo_root', lambda: root)
    monkeypatch.setattr(rates_source, 'default_rates_file', lambda r: (r / rates_source.DEFAULT_RATES_FILE) if (r / rates_source.DEFAULT_RATES_FILE).is_file() else None)
    touched = []
    real_open, real_rb, real_rt = builtins.open, Path.read_bytes, Path.read_text

    def watch(p):
        if str(p).startswith(str(root)):
            touched.append(Path(str(p)).name)
    monkeypatch.setattr(builtins, 'open', lambda f, *a, **k: (watch(f), real_open(f, *a, **k))[1])
    monkeypatch.setattr(Path, 'read_bytes', lambda self: (watch(self), real_rb(self))[1])
    monkeypatch.setattr(Path, 'read_text', lambda self, *a, **k: (watch(self), real_rt(self, *a, **k))[1])
    srv = srv_factory()
    assert upload(srv, night_files(), {})[0] == 303
    assert set(touched) <= {'rates.csv'} and 'rates.csv' in touched
    st = srv.state
    assert not st.inp.has_baseline and not st.inp.leave and not st.inp.rota and not st.inp.hours_adj and not st.inp.mileage_adj
    assert 'Office rates file, loaded' in call(srv, 'GET', '/settings')[1]
