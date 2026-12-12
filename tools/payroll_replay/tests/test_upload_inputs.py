"""Synthetic uploads only; no server, filesystem inputs or network."""
import io
import zipfile
from decimal import Decimal

import pytest
from openpyxl import Workbook

from payroll_replay.upload_inputs import parse_upload, MAX_UPLOAD
from payroll_replay.util import InputError
from payroll_replay.inputs import load_bookings
from payroll_replay.model import Inputs, Issues, Resolver, Settings
from payroll_replay.mileage_report import read_mileage_report
from datetime import date

from upload_helpers import visit_times_xlsx, journal_xlsx

BOOKINGS = b'BookingId,Date,Duration,BookingType,Carers,IsCancelled\nB1,25/10/2026,01:00,Visit,Test Carer,no\n'


def multipart(files=(), fields=None):
    pieces = []
    for key, value in (fields or {'csrf': 'test-token', 'period': '2026-11'}).items():
        pieces.append(('--test-boundary\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (key, value)).encode())
    for key, filename, content in files:
        pieces.append(('--test-boundary\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\nContent-Type: application/octet-stream\r\n\r\n' % (key, filename)).encode() + content + b'\r\n')
    return b''.join(pieces) + b'--test-boundary--\r\n'


def parse(files=(), fields=None):
    return parse_upload('multipart/form-data; boundary=test-boundary', multipart(files, fields), 'test-token')


def workbook(sheet='Mileage', header=None):
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(header or ['Carer', 'Period', 'Booked Miles', 'Booked Travel Time', 'Payable Miles', 'Payable Travel Time', 'Paid Miles'])
    ws.append(['Test Carer', '2026-11', 12, 0, 10, 0, 0])
    out = io.BytesIO()
    wb.save(out)
    wb.close()
    return out.getvalue()


VT = visit_times_xlsx([('Test Client', 'Test Carer', '25/10/2026 09:00', '25/10/2026 09:00', '25/10/2026 10:00')])


def required(*extra):
    """The two required XLSX exports, plus anything else."""
    return [('mileage', 'report.xlsx', workbook()), ('visit_times', 'vt.xlsx', VT)] + list(extra)


def test_bookings_memory_adapter_and_generic_names():
    period, paths, rates, replace = parse([('bookings', '../../sensitive.csv', BOOKINGS)] + required())
    assert period == '2026-11' and rates == {'changed_by': '', 'period_by': ''} and replace is False
    assert paths['bookings'][0].name == 'bookings_01.csv'
    inp = Inputs(date(2026, 10, 24), date(2026, 11, 23), Settings(), Resolver(), Issues())
    load_bookings(paths['bookings'], inp)
    assert len(inp.bookings) == 1
    assert inp.bookings[0].source == 'bookings_01.csv#2'


def test_multiple_bookings_and_optional_rates():
    _, paths, rates, replace = parse([('bookings', 'a.csv', BOOKINGS), ('bookings', 'b.csv', BOOKINGS), ('rates', 'r.csv', b'carer,effective_from,hourly_rate\nTest Carer,2026-01-01,12\n')] + required(), {'csrf':'test-token','period':'2026-11','mileage_rate':'0.35','sleep_in_flat':'0','replace':'yes','rates_by':'Test Office'})
    assert len(paths['bookings']) == 2 and paths['rates'].name == 'rates.csv'
    assert rates == {'mileage_rate': Decimal('0.35'), 'sleep_in_flat': Decimal('0'), 'changed_by': 'Test Office', 'period_by': ''}
    assert replace


def test_mileage_binary_round_trip():
    _, paths, _, _ = parse([('bookings', 'a.csv', BOOKINGS)] + required())
    rows = read_mileage_report(paths['mileage_report'], Issues())
    assert len(rows) == 1 and rows[0].booked == Decimal('12')


@pytest.mark.parametrize('sheet,header', [('Payroll', None), ('Mileage', ['Name', 'Hours', 'Rate'])])
def test_manual_or_invalid_workbook_rejected(sheet, header):
    with pytest.raises(InputError):
        parse([('bookings','a.csv',BOOKINGS),('mileage','report.xlsx',workbook(sheet,header))])


@pytest.mark.parametrize('value', ['-1', '10000', 'NaN', 'Infinity', '0.001', '1e2'])
def test_bad_currency_rejected(value):
    with pytest.raises(InputError):
        parse([('bookings','a.csv',BOOKINGS)], {'csrf':'test-token','period':'2026-11','mileage_rate':value})


def test_csrf_is_permission_error():
    with pytest.raises(PermissionError):
        parse([('bookings','a.csv',BOOKINGS)], {'csrf':'wrong','period':'2026-11'})


@pytest.mark.parametrize('files', [[], [('bookings','manual.xlsx',b'abc')], [('bookings','bad.csv',b'name,hours\nTest,1')], [('bookings','a.csv',BOOKINGS),('journal','notes.xlsx',b'abc')]])
def test_unsupported_or_missing_inputs(files):
    with pytest.raises(InputError):
        parse(files)


def test_size_and_malformed_multipart():
    with pytest.raises(InputError):
        parse_upload('multipart/form-data; boundary=x', b'x' * (MAX_UPLOAD + 1), 'test-token')
    with pytest.raises(InputError):
        parse_upload('multipart/form-data; boundary=x', b'broken', 'test-token')


def test_duplicate_singleton_and_bad_period():
    with pytest.raises(InputError):
        parse([('bookings','a.csv',BOOKINGS)], {'csrf':'test-token','period':'2026-13'})
    rates = ('rates','r.csv',b'carer,effective_from,hourly_rate\nTest,2026-01-01,12\n')
    with pytest.raises(InputError):
        parse([('bookings','a.csv',BOOKINGS),rates,rates])


def test_zip_expansion_guard(monkeypatch):
    from payroll_replay import upload_inputs
    monkeypatch.setattr(upload_inputs, 'MAX_EXPANDED', 64)
    with pytest.raises(InputError):
        parse([('bookings','a.csv',BOOKINGS),('mileage','report.xlsx',workbook())])


def test_mileage_report_is_required():
    with pytest.raises(InputError) as e:
        parse([('bookings', 'a.csv', BOOKINGS), ('visit_times', 'vt.xlsx', VT)])
    assert 'Mileage report' in str(e.value) and 'required' in str(e.value)


def test_visit_times_is_required():
    with pytest.raises(InputError) as e:
        parse([('bookings', 'a.csv', BOOKINGS), ('mileage', 'report.xlsx', workbook())])
    assert 'Visit Times' in str(e.value) and 'required' in str(e.value)


def test_visit_times_wrong_columns_rejected_in_plain_english():
    bad = visit_times_xlsx([('Test Client', 'Test Carer', 'x')], header=['Client', 'Carer', 'Notes'])
    with pytest.raises(InputError) as e:
        parse([('bookings', 'a.csv', BOOKINGS), ('mileage', 'report.xlsx', workbook()), ('visit_times', 'vt.xlsx', bad)])
    assert 'Arrived' in str(e.value)


def test_journal_is_optional_and_read_from_memory():
    _, paths, _, _ = parse([('bookings', 'a.csv', BOOKINGS)] + required())
    assert 'journal' not in paths
    j = journal_xlsx([('25/10/2026', '09:30', 'Test Client', 'Visit Note', 'Test Carer A')])
    _, paths, _, _ = parse([('bookings', 'a.csv', BOOKINGS)] + required(('journal', 'j.xlsx', j)))
    assert len(paths['journal']) == 1


def test_journal_without_author_column_rejected():
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.title = 'Client Journal'
    wb.active.append(['Date', 'Time', 'Client'])
    out = io.BytesIO()
    wb.save(out)
    with pytest.raises(InputError):
        parse([('bookings', 'a.csv', BOOKINGS)] + required(('journal', 'j.xlsx', out.getvalue())))


def test_changing_a_prefilled_company_rate_needs_a_name():
    with pytest.raises(InputError) as e:
        parse([('bookings', 'a.csv', BOOKINGS)] + required(), {'csrf': 'test-token', 'period': '2026-11', 'sleep_in_flat': '70'})
    assert 'Rates changed by' in str(e.value)
    # an unchanged pre-filled value, or a cleared one, needs no name
    _, _, rates, _ = parse([('bookings', 'a.csv', BOOKINGS)] + required(), {'csrf': 'test-token', 'period': '2026-11', 'sleep_in_flat': '60'})
    assert rates['sleep_in_flat'] == Decimal('60')
