"""Start a review from original exports. No historical payroll workbook is needed."""
from datetime import date, timedelta
from html import escape

from .rates_source import COMPANY_DEFAULTS, PREFILL_NOTE
from .util import period_bounds


def form(csrf, current=None, error=None, rates_note="", inp=None):
    today = date.today()
    last_closed = today if today.day > 23 else today.replace(day=1) - timedelta(days=1)
    period = last_closed.strftime("%Y-%m")
    start, end = (inp.period_start, inp.period_end) if inp is not None else period_bounds(period)
    if inp is not None:
        period = end.strftime("%Y-%m")
    message = f'<p role="alert" class="msg err">{escape(error)}</p>' if error else ""
    replace = ""
    if current:
        replace = ('<div class="flow-warning"><label><input type="checkbox" name="replace" value="yes" required> '
                   'Replace the current draft and discard all its edits if the new files pass validation.</label>'
                   '<a href="/">Keep my current draft</a></div>')
    return f'''<p class="muted">Download the original reports from CareLineLive for the same period and teams.
Choose them here to check visits, hours and journeys on this computer.</p>
{message}<form method="post" action="/upload" enctype="multipart/form-data" class="import-form">
{csrf}
<section class="panel">
<h2>1. Choose the pay period</h2>
<p class="muted">The usual pay period runs from the 24th to the 23rd. Pick the closing month to fill both dates, then change either date if this period is different.</p>
<div class="period-choice"><label for="period">Closing month (quick picker)</label>
<input type="month" id="period" value="{period}">
<label for="period_start">Pay period start</label>
<input type="date" id="period_start" name="period_start" value="{start.isoformat()}" required>
<label for="period_end">Pay period end (included)</label>
<input type="date" id="period_end" name="period_end" value="{end.isoformat()}" required>
<label for="period_by">Period set by (your name, needed if the dates are not the 24th to 23rd)</label>
<input id="period_by" name="period_by" maxlength="100">
<output id="period-range" for="period_start period_end">{start:%d %b %Y} – {end:%d %b %Y}</output></div>
</section>
<section class="panel">
<h2>2. Add CareLineLive exports</h2>
<div class="file-grid">
<div><label for="bookings">Optimised Bookings · CSV</label>
<p>Required. Use the export taken after the period closed. Select multiple files if needed.</p>
<input type="file" id="bookings" name="bookings" accept=".csv" multiple required></div>
<div><label for="mileage">Mileage report · XLSX <small>Required</small></label>
<p>Required. Use the Mileage sheet for this same period. The tool checks its own miles against these CareLineLive totals.</p>
<input type="file" id="mileage" name="mileage" accept=".xlsx" required></div>
<div><label for="visit_times">Visit Times · XLSX <small>Required</small></label>
<p>Required. The export of actual check-in and check-out times for the same period. It is used to flag missing clockings and check-outs far from the booked finish. It does not change pay hours.</p>
<input type="file" id="visit_times" name="visit_times" accept=".xlsx" required></div>
<div><label for="journal">Client Journal · XLSX <small>Optional, recommended</small></label>
<p>Shows who wrote the visit notes, which is the first clue for who was the passenger on a shared journey. Without it, passenger suggestions fall back to the carer with fewer visits that day, then to earlier pair history.</p>
<input type="file" id="journal" name="journal" accept=".xlsx" multiple></div>
</div>
<p class="muted">Visit Financials (per-visit mileage) will be supported when a sample export is available.</p>
<p class="muted">Leave completed payroll spreadsheets and manual adjustments out of this step. Combined upload limit is 20 MiB.</p>
</section>
<details class="panel"><summary>3. Office pay rates <small>Pre-filled, editable</small></summary>
<p>{PREFILL_NOTE}. Change any value if it is wrong: the draft records who changed it. A rate left blank is shown as "rate not set" and its amounts stay blank.</p>
<p class="muted">{escape(rates_note)}</p>
<label for="rates">Hourly rates · CSV</label>
<p class="muted">Columns required are carer, effective_from and hourly_rate. Use YYYY-MM-DD for dates.</p>
<input type="file" id="rates" name="rates" accept=".csv">
<div class="file-grid">
<label>Rates changed by (your name, needed if you change a value)<input name="rates_by" maxlength="100"></label>
<label>Mileage (£ per mile)<input name="mileage_rate" type="number" min="0" max="9999.99" step="0.01" value="{COMPANY_DEFAULTS["mileage_rate"]}"></label>
<label>Waking night (£ per hour)<input name="waking_night_rate" type="number" min="0" max="9999.99" step="0.01" value="{COMPANY_DEFAULTS["waking_night_rate"]}"></label>
<label>Sleep-in (£ per night)<input name="sleep_in_flat" type="number" min="0" max="9999.99" step="0.01" value="{COMPANY_DEFAULTS["sleep_in_flat"]}"></label>
<label>Extra authorised mileage (£ per mile)<input name="extra_mileage_rate" type="number" min="0" max="9999.99" step="0.01" value="{COMPANY_DEFAULTS["extra_mileage_rate"]}"></label>
<label>On-call (£ per day)<input name="on_call_per_day" type="number" min="0" max="9999.99" step="0.01" value="{COMPANY_DEFAULTS["on_call_per_day"]}"></label>
</div></details>
{replace}
<div class="import-submit"><p>Checks use booked times, the Visit Times export and the Mileage report. Journeys between visits are measured with the saved CareLineLive address data and the local road maps when they are available; if not, the tool says so. No earlier payroll files are read. Travel from home to the first visit and back home after the last visit is not paid.</p>
<button type="submit">Check bookings and mileage →</button></div>
</form>'''
