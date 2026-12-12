"""Synthetic upload files (made-up names only) shared by the upload tests."""
import io

from openpyxl import Workbook

BOOKING_COLS = 'BookingId,Date,Start,Duration,BookingType,Carers,IsCancelled,Team,ClientName\n'


def bookings_csv(rows):
    """rows: (id, date dd/mm/yyyy, start hh:mm:ss, duration hh:mm, type, carers, cancelled, client)"""
    return (BOOKING_COLS + ''.join('%s,%s,%s,%s,%s,"%s",%s,Test Team,%s\n' % r for r in rows)).encode()


def _save(wb):
    out = io.BytesIO()
    wb.save(out)
    wb.close()
    return out.getvalue()


def mileage_xlsx(rows=(('Test Carer A', 12),)):
    wb = Workbook()
    ws = wb.active
    ws.title = 'Mileage'
    ws.append(['Carer', 'Period', 'Booked Miles', 'Booked Travel Time', 'Payable Miles', 'Payable Travel Time', 'Paid Miles'])
    for name, miles in rows:
        ws.append([name, '2026-11', miles, 0, miles, 0, 0])
    return _save(wb)


def visit_times_xlsx(rows, header=None):
    """rows: (client, carer, start 'dd/mm/yyyy hh:mm', arrived or None, departed or None)"""
    wb = Workbook()
    ws = wb.active
    ws.title = 'Visit Times'
    ws.append(header or ['Client', 'Carer', 'Start', 'Arrived', 'Departed'])
    for r in rows:
        ws.append(list(r))
    return _save(wb)


def journal_xlsx(rows):
    """rows: (date dd/mm/yyyy, time hh:mm, client, type, author)"""
    wb = Workbook()
    ws = wb.active
    ws.title = 'Client Journal'
    ws.append(['Group', 'Date', 'Time', 'Client', 'Type', 'Categories', 'Attachments', 'Author', 'Content'])
    for d, t, c, ty, a in rows:
        ws.append(['G', d, t, c, ty, '', '', a, 'synthetic text'])
    return _save(wb)


def multipart(files=(), fields=None, boundary='test-boundary'):
    pieces = []
    for key, value in (fields or {}).items():
        pieces.append(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (boundary, key, value)).encode())
    for key, filename, content in files:
        pieces.append(('--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\nContent-Type: application/octet-stream\r\n\r\n' % (boundary, key, filename)).encode() + content + b'\r\n')
    return b''.join(pieces) + ('--%s--\r\n' % boundary).encode()
