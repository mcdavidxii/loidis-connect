"""Start a review from original exports. No historical payroll workbook is needed."""
from datetime import date, timedelta
from html import escape

from . import chrome
from .icons import icon
from .rates_source import COMPANY_DEFAULTS, PREFILL_NOTE
from .util import period_bounds

FILE_FIELDS = ("bookings", "mileage", "visit_times", "journal", "rates")


def _step(n, title, icon_name=""):
    return f'<h2><span class="step-num">{n}</span>{escape(title)}</h2>'


def form(csrf, current=None, error=None, rates_note="", inp=None, values=None, error_field="", name=""):
    """`values` are the text fields from a refused upload, kept so nothing typed is lost (files cannot be kept by a browser).
    `error_field` is the field the message is about: the message shows beside it and it takes focus. `name` pre-fills the name boxes."""
    values = values or {}
    today = date.today()
    last_closed = today if today.day > 23 else today.replace(day=1) - timedelta(days=1)
    period = values.get("period") or last_closed.strftime("%Y-%m")
    start, end = (inp.period_start, inp.period_end) if inp is not None else period_bounds(period)
    if inp is not None and not values.get("period"):
        period = end.strftime("%Y-%m")
    s_val, e_val = values.get("period_start", start.isoformat()), values.get("period_end", end.isoformat())
    esc = lambda k, d="": escape(values.get(k, d), quote=True)
    focus = lambda field: ' aria-invalid="true" aria-describedby="upload-error" autofocus' if error and error_field == field else ""
    inline = (lambda field: f'<p class="field-err" id="upload-error" role="alert">{escape(error)}</p>' if error and error_field == field else "")
    message = ""
    if error:
        extra = " Choose the files again: a browser cannot keep them." if any(k in values for k in ("period_start", "period")) else ""
        message = f'<p role="alert" class="msg err">{escape(error)}{extra}</p>' if not error_field else (
            f'<p role="alert" class="msg err">{escape(error)}{extra}</p>')
    replace = ""
    if current:
        checked = " checked" if values.get("replace") == "yes" else ""
        replace = ('<div class="flow-warning"><label><input type="checkbox" name="replace" value="yes" required%s> '
                   'Replace the current draft and discard all its edits if the new files pass validation.</label>'
                   '<a href="/">Keep my current draft</a></div>' % checked)

    def rate(key, label):
        v = values.get(key, str(COMPANY_DEFAULTS[key]))
        return (f'<label>{label}<input name="{key}" type="number" min="0" max="9999.99" step="0.01" value="{escape(v, quote=True)}"{focus(key)}></label>')

    def tile(icon_name):
        return f'<span class="tile">{icon(icon_name, 16)}</span>'
    ph = lambda key: (' aria-invalid="true" aria-describedby="upload-error"' if error and error_field == key else "")
    return f'''<p class="muted">Download the original reports from CareLineLive for the same period and teams.
Choose them here to check visits, hours and journeys on this computer.</p>
{message}<form method="post" action="/upload" enctype="multipart/form-data" class="import-form">
{csrf}
<section class="panel">
{_step(1, "Choose the pay period")}
<p class="muted">The usual pay period runs from the 24th to the 23rd. Pick the closing month to fill both dates, then change either date if this period is different.</p>
<div class="period-choice"><label for="period">Closing month (quick picker)</label>
<input type="month" id="period" value="{escape(period, quote=True)}">
<label for="period_start">Pay period start</label>
<input type="date" id="period_start" name="period_start" value="{escape(s_val, quote=True)}" required{focus("period_start")}>
<label for="period_end">Pay period end (included)</label>
<input type="date" id="period_end" name="period_end" value="{escape(e_val, quote=True)}" required{focus("period_end")}>
<output id="period-range" for="period_start period_end">{start:%d %b %Y} – {end:%d %b %Y}</output></div>
{inline("period_start")}{inline("period_end")}
<label for="period_by">Period set by (your name, needed if the dates are not the 24th to 23rd)</label>
<input id="period_by" name="period_by" maxlength="100" value="{esc("period_by", name)}" autocomplete="name"{focus("period_by")}>{inline("period_by")}
</section>
<section class="panel">
{_step(2, "Add CareLineLive exports")}
<div class="file-grid">
<div><label class="file-title" for="bookings">{tile("file-spreadsheet")}Optimised Bookings · CSV</label>
<p>Required. Use the export taken after the period closed. Select multiple files if needed.</p>
<input type="file" id="bookings" name="bookings" accept=".csv" multiple required{ph("bookings")}>{inline("bookings")}</div>
<div><label class="file-title" for="mileage">{tile("route")}Mileage report · XLSX <small>Required</small></label>
<p>Required. Use the Mileage sheet for this same period. The tool checks its own miles against these CareLineLive totals.</p>
<input type="file" id="mileage" name="mileage" accept=".xlsx" required{ph("mileage")}>{inline("mileage")}</div>
<div><label class="file-title" for="visit_times">{tile("clock")}Visit Times · XLSX <small>Required</small></label>
<p>Required. The export of actual check-in and check-out times for the same period. It is used to flag missing clockings and check-outs far from the booked finish. It does not change pay hours.</p>
<input type="file" id="visit_times" name="visit_times" accept=".xlsx" required{ph("visit_times")}>{inline("visit_times")}</div>
<div><label class="file-title" for="journal">{tile("file-check")}Client Journal · XLSX <small>Optional, recommended</small></label>
<p>Shows who wrote the visit notes, which is the first clue for who was the passenger on a shared journey. Without it, passenger suggestions fall back to the carer with fewer visits that day, then to earlier pair history.</p>
<input type="file" id="journal" name="journal" accept=".xlsx" multiple{ph("journal")}>{inline("journal")}</div>
</div>
<p class="muted">Visit Financials (per-visit mileage) will be supported when a sample export is available.</p>
<p class="muted">Leave completed payroll spreadsheets and manual adjustments out of this step. Combined upload limit is 20 MiB.</p>
</section>
<details class="panel"{" open" if error_field in ("rates_by", "rates") or any(k in values for k in ("mileage_rate",)) and error_field.endswith("_rate") else ""}><summary>3. Office pay rates <small>Pre-filled, editable</small></summary>
<p>{PREFILL_NOTE}. Change any value if it is wrong: the draft records who changed it. A rate left blank is shown as "rate not set" and its amounts stay blank.</p>
<p class="muted">{escape(rates_note)}</p>
<label for="rates">Hourly rates · CSV</label>
<p class="muted">Columns required are carer, effective_from and hourly_rate. Use YYYY-MM-DD for dates.</p>
<input type="file" id="rates" name="rates" accept=".csv"{ph("rates")}>{inline("rates")}
<div class="file-grid">
<label>Rates changed by (your name, needed if you change a value)<input name="rates_by" maxlength="100" value="{esc("rates_by", name)}" autocomplete="name"{focus("rates_by")}></label>
{rate("mileage_rate", "Mileage (£ per mile)")}
{rate("waking_night_rate", "Waking night (£ per hour)")}
{rate("sleep_in_flat", "Sleep-in (£ per night)")}
{rate("extra_mileage_rate", "Extra authorised mileage (£ per mile)")}
{rate("on_call_per_day", "On-call (£ per day)")}
</div>{inline("rates_by")}</details>
{replace}
<div class="import-submit"><p>Checks use booked times, the Visit Times export and the Mileage report. Journeys between visits are measured with the saved CareLineLive address data and the local road maps when they are available; if not, the tool says so. No earlier payroll files are read. Travel from home to the first visit and back home after the last visit is not paid.</p>
<button type="submit">{icon("check", 14)}Check bookings and mileage</button></div>
</form>'''
