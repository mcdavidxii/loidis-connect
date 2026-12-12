"""Bounded multipart uploads kept entirely in session memory."""
from decimal import Decimal
import hmac
import io
import re
import zipfile
from email import policy
from email.parser import BytesParser

from . import evidence, visit_times
from .memory_files import MemoryFile
from .mileage_report import read_mileage_report
from .model import Issues
from .rates_source import COMPANY_DEFAULTS
from .tables import read_table
from datetime import date
from .util import InputError, is_standard, period_bounds, period_label

MAX_UPLOAD = 20 * 1024 * 1024
MAX_EXPANDED = 80 * 1024 * 1024
MAX_PARTS = 32
RATE_FIELDS = ("mileage_rate", "extra_mileage_rate", "waking_night_rate", "sleep_in_flat", "on_call_per_day")


class UploadFile(MemoryFile):
    """Binary-capable MemoryFile; never interpreted as a disk path."""
    def __init__(self, name, content):
        super().__init__(name)
        self.content = content

    def read_bytes(self):
        return self.content


XLSX_FIELDS = {  # form field -> (paths key, stored name, label used in messages)
    'mileage': ('mileage_report', 'mileage_report.xlsx', 'Mileage report'),
    'visit_times': ('visit_times', 'visit_times.xlsx', 'Visit Times export'),
    'journal': ('journal', 'client_journal.xlsx', 'Client Journal'),
}


def _xlsx(file, field):
    label = XLSX_FIELDS[field][2]
    try:
        with zipfile.ZipFile(io.BytesIO(file.read_bytes())) as archive:
            members = archive.infolist()
            if len(members) > 1000 or sum(m.file_size for m in members) > MAX_EXPANDED:
                raise ValueError()
            if any(m.flag_bits & 1 or m.file_size > MAX_EXPANDED for m in members):
                raise ValueError()
            if '[Content_Types].xml' not in archive.namelist() or 'xl/workbook.xml' not in archive.namelist():
                raise ValueError()
            if any(m.filename.lower().endswith('vbaproject.bin') for m in members):
                raise ValueError()
    except Exception:
        raise InputError('Upload a supported, unencrypted XLSX file for the %s, within the size limit.' % label) from None
    if field == 'mileage':
        try:
            read_mileage_report(file, Issues())
        except Exception:
            raise InputError('Upload the CareLineLive Mileage report with its Mileage sheet and Booked, Payable and Paid columns.') from None
    elif field == 'visit_times':
        try:
            visit_times.read_visit_times(file)
        except InputError:
            raise
        except Exception:
            raise InputError('The Visit Times export could not be read. Use the CareLineLive Visit Times report (XLSX).') from None
    else:
        try:
            evidence.read_journal([file])
        except InputError:
            raise InputError('The Client Journal could not be read. Use the CareLineLive Client Journal report (XLSX) with its Author column.') from None
        except Exception:
            raise InputError('The Client Journal could not be read. Use the CareLineLive Client Journal report (XLSX).') from None


def parse_upload(content_type, body, expected_csrf):
    """Return (period, local memory inputs, supplied Decimal rates, replace flag); reject before any calculation or writes."""
    if not isinstance(body, bytes) or not body or len(body) > MAX_UPLOAD:
        raise InputError('Upload must be no larger than 20 MiB.')
    if not isinstance(content_type, str) or '\r' in content_type or '\n' in content_type or len(content_type) > 300:
        raise InputError('Use the payroll upload form.')
    try:
        message = BytesParser(policy=policy.default).parsebytes(
            ('Content-Type: ' + content_type + '\r\nMIME-Version: 1.0\r\n\r\n').encode('ascii') + body)
        if message.get_content_type() != 'multipart/form-data' or not message.is_multipart() or message.defects:
            raise ValueError()
        parts = list(message.iter_parts())
        if len(parts) > MAX_PARTS or any(p.is_multipart() or p.defects for p in parts):
            raise ValueError()
    except Exception:
        raise InputError('The upload form could not be read.') from None
    fields, files = {}, []
    for part in parts:
        if part.get_content_disposition() != 'form-data':
            raise InputError('The upload form could not be read.')
        key = part.get_param('name', header='content-disposition')
        filename = part.get_filename()
        raw = part.get_payload(decode=True)
        if not isinstance(raw, bytes):
            raise InputError('The upload form could not be read.')
        if filename is None:
            if key not in ('csrf', 'period', 'period_start', 'period_end', 'period_by', 'replace', 'rates_by') + RATE_FIELDS or key in fields or len(raw) > 256:
                raise InputError('The upload form contains unsupported fields.')
            try:
                fields[key] = raw.decode('utf-8')
            except UnicodeDecodeError:
                raise InputError('The upload form could not be read.') from None
        elif filename or raw:
            files.append((key, filename or '', raw))
    supplied = fields.get('csrf', '')
    if not supplied or not isinstance(expected_csrf, str) or not hmac.compare_digest(supplied.encode(), expected_csrf.encode()):
        raise PermissionError('The upload session could not be verified.')
    ps, pe = fields.get('period_start', '').strip(), fields.get('period_end', '').strip()
    if ps or pe:
        if not (ps and pe):
            raise InputError('Enter both a pay period start date and a pay period end date.')
        try:
            start, end = date.fromisoformat(ps), date.fromisoformat(pe)
        except ValueError:
            raise InputError('Enter the pay period dates as real dates (day, month and year).') from None
        if start.year < 2000 or end.year > 2100:
            raise InputError('Enter the pay period dates as real dates (day, month and year).')
        if end <= start:
            raise InputError('The pay period must end after it starts. Check the start and end dates.')
        days = (end - start).days + 1
        if days > 45:
            raise InputError('That pay period is %d days long. Pay periods are about a month; check the dates (the longest accepted is 45 days).' % days)
        period = period_label(start, end)
    else:
        period = fields.get('period', '')
        if not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', period) or period.startswith('0000'):
            raise InputError('Choose the pay period start and end dates.')
        start, end = period_bounds(period)
    period_by = ' '.join(fields.get('period_by', '').split())[:100]
    if not is_standard(start, end) and not period_by:
        raise InputError('This is not the usual 24th to 23rd pay period. Enter your name in "Period set by" so the draft records who chose these dates.')
    rates = {}
    for key in RATE_FIELDS:
        value = fields.get(key, '').strip()
        if not value:
            continue
        if not re.fullmatch(r'\d{1,4}(?:\.\d{1,2})?', value):
            raise InputError('Enter rates as currency values from 0 to 9999.99.')
        rates[key] = Decimal(value)
    by = ' '.join(fields.get('rates_by', '').split())[:100]
    changed = [k for k, v in rates.items() if v != COMPANY_DEFAULTS.get(k)]
    if changed and not by:
        raise InputError('You changed a company rate from its pre-filled value. Enter your name in "Rates changed by" so the draft records who changed it.')
    rates['changed_by'] = by
    rates['period_by'] = period_by
    if fields.get('replace', '') not in ('', 'yes'):
        raise InputError('Choose whether to replace the current draft.')
    replace = fields.get('replace') == 'yes'
    paths = {'bookings': [], 'journal': []}
    for key, filename, raw in files:
        if key not in ('bookings', 'rates') + tuple(XLSX_FIELDS):
            raise InputError('This report type is not supported by the upload form.')
        extension = '.xlsx' if key in XLSX_FIELDS else '.csv'
        if not filename.lower().endswith(extension) or not raw:
            raise InputError('Bookings and office rates must be CSV; the Mileage report, Visit Times export and Client Journal must be XLSX.')
        target = XLSX_FIELDS[key][0] if key in XLSX_FIELDS else key
        if key in ('mileage', 'visit_times', 'rates') and target in paths:
            raise InputError('Upload only one Mileage report, one Visit Times export and one office rates file.')
        if key == 'bookings':
            name = 'bookings_%02d.csv' % (len(paths['bookings']) + 1)
        elif key == 'journal':
            name = 'client_journal_%02d.xlsx' % (len(paths['journal']) + 1)
        else:
            name = 'rates.csv' if key == 'rates' else XLSX_FIELDS[key][1]
        file = UploadFile(name, raw)
        if key in XLSX_FIELDS:
            _xlsx(file, key)
        else:
            required = ['BookingId', 'Date', 'Duration', 'BookingType', 'Carers', 'IsCancelled'] if key == 'bookings' else ['carer', 'effective_from', 'hourly_rate']
            try:
                rows = read_table(file, required)
                if not rows:
                    raise ValueError()
            except Exception:
                raise InputError('The %s CSV is empty or is missing required columns.' % ('bookings' if key == 'bookings' else 'office rates')) from None
        if key in ('bookings', 'journal'):
            paths[key].append(file)
        else:
            paths[target] = file
    if not paths['bookings']:
        raise InputError('Upload at least one CareLineLive bookings CSV.')
    if 'mileage_report' not in paths:
        raise InputError('Add the CareLineLive Mileage report (XLSX) for this period. It is required: the tool checks its calculated miles against CareLineLive\'s own totals.')
    if 'visit_times' not in paths:
        raise InputError('Add the CareLineLive Visit Times export (XLSX) for this period. It is required: it shows when carers actually checked in and out.')
    if not paths['journal']:
        del paths['journal']
    return period, paths, rates, replace


_FIELD_HINTS = (("Period set by", "period_by"), ("Rates changed by", "rates_by"), ("start date", "period_start"), ("end date", "period_end"),
                ("pay period", "period_start"), ("Choose the pay period", "period_start"), ("rates as currency", "mileage_rate"),
                ("rates CSV", "rates"), ("office rates", "rates"), ("Mileage report", "mileage"), ("Visit Times", "visit_times"),
                ("Client Journal", "journal"), ("bookings", "bookings"), ("Bookings", "bookings"), ("replace", "replace"))


def field_for_error(message: str) -> str:
    """Which form field an upload message is about (so the page can show it beside that field and focus it)."""
    text = str(message)
    for needle, field in _FIELD_HINTS:
        if needle in text:
            return field
    return ""


def text_fields(content_type, body) -> dict:
    """Best effort: the plain text fields of a refused upload (never the files), so the form can show what was typed."""
    keep = ('period', 'period_start', 'period_end', 'period_by', 'replace', 'rates_by') + RATE_FIELDS
    try:
        message = BytesParser(policy=policy.default).parsebytes(
            ('Content-Type: ' + str(content_type)[:300].replace('\r', '').replace('\n', '') + '\r\nMIME-Version: 1.0\r\n\r\n').encode('ascii', 'replace') + body)
        out = {}
        for part in message.iter_parts():
            key = part.get_param('name', header='content-disposition')
            if part.get_filename() is None and key in keep:
                out[key] = (part.get_payload(decode=True) or b'').decode('utf-8', 'replace')[:100]
        return out
    except Exception:
        return {}
