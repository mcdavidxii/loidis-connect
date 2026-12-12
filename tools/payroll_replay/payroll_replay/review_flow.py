"""Read-only guidance around the existing payroll review screens."""
from decimal import Decimal
from html import escape

from .review_bookings import check_count

# Original labels remain the active-page keys used by the existing renderers.
STEPS = (
    ("/upload", "Upload", "Upload exports", "Choose the CareLineLive exports for the pay period. Uploading again replaces the current draft."),
    ("/validate", "Validate", "Validate inputs", "Check what was read from each export and how well the files match each other."),
    ("/settings", "Settings", "Settings and rates", "Check the rates in use. A rate that is not set leaves its amounts blank."),
    ("/", "Overview", "Calculate hours and mileage", "Check the pay period, inputs and draft totals before reviewing individual items."),
    ("/review", "Review items", "Review carers and exceptions", "Check anything flagged first, then each carer, shared journeys and mileage."),
    ("/proposals", "Proposals", "Approve corrections", "Review recorded actions and their mileage proposals. Each needs an approver's name. Approvals affect rules mileage only."),
    ("/final", "Final review", "Final review", "Bring the checks together. This summary does not approve payroll or record that checks are complete."),
    ("/export", "Export", "Export", "Download the draft for the office. It is marked as a draft until every proposed change is approved or rejected."),
)
UTILITIES = (("/carers", "Carers", "Carers"), ("/suggestions", "Suggestions", "Shared journeys"), ("/mileage", "Mileage", "Mileage"),
             ("/adjustments", "Adjustments", "Adjustments"), ("/travel", "Travel time", "Travel time"))


def _e(value):
    return escape(str(value), quote=True)


def _link(href, label, icon, current=False):
    marker = ' aria-current="page"' if current else ''
    return (f'<a href="{_e(href)}"{marker}><svg aria-hidden="true" viewBox="0 0 24 24" '
            f'fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" '
            f'stroke-linejoin="round"><path d="{_e(icon)}"/></svg>{label}</a>')


def navigation(nav, active, st):
    """Return inner nav markup; preserve the renderer's original active labels."""
    icons = {href: icon for href, _label, icon in nav}
    result = '<span class="flow-nav-label">Payroll review</span>'
    for index, (href, key, label, _context) in enumerate(STEPS, 1):
        icon = icons.get(href, 'M5 4h14v16H5z M8 9h8 M8 13h8 M8 17h5')
        result += _link(href, f'<span><small class="flow-step-number">{index}.</small> {_e(label)}</span>', icon, active in (key, href))
    result += '<span class="flow-nav-label flow-tools-label">Tools</span>'
    for href, key, label in UTILITIES:
        result += _link(href, _e(label), icons.get(href, ''), active in (key, href))
    return result


def guide(active, st):
    """Context and navigation only; never assert progress or completion."""
    for index, (href, key, label, context) in enumerate(STEPS):
        if active not in (key, href):
            continue
        previous = STEPS[index - 1] if index else None
        following = STEPS[index + 1] if index + 1 < len(STEPS) else None
        links = ''
        if previous:
            links += f'<a href="{previous[0]}">← {_e(previous[2])}</a>'
        if following:
            links += f'<a href="{following[0]}">Next · {_e(following[2])} →</a>'
        else:
            links += '<a href="/">Return to period overview →</a>'
        return (f'<section class="flow-guide" aria-label="Payroll review guidance"><div>'
                f'<span class="flow-kicker">Step {index + 1} of {len(STEPS)} · suggested order</span>'
                f'<p>{_e(context)}</p></div><nav aria-label="Review steps">{links}</nav></section>')
    return ('<aside class="flow-guide"><div><span class="flow-kicker">Review tool</span>'
            '<p>Use this detail when needed, then return to the payroll review.</p></div>'
            '<a href="/final">Return to draft summary →</a></aside>')


def final_review(st, csrf=""):
    """Totals per carer and the items that block or warn. Read-only: nothing is approved or published here."""
    from . import finalise
    res = getattr(st, 'res', None)
    if res is None:
        return '<section class="panel"><h2>No draft available</h2><p>Upload the exports first.</p><a href="/upload">Upload exports →</a></section>'
    info = finalise.classify(st)
    rows = finalise.carer_rows(st)
    known = sum((r["total"] for r in rows), Decimal('0'))
    body = '<section class="panel"><h2>Current draft</h2>'
    if getattr(st, 'error', None):
        body += '<p class="flow-warning">The latest run failed. These figures belong to the previous successful run.</p>'
    body += (f'<p><strong>{_e(finalise.status_label(st, info))}</strong></p>'
             '<dl class="flow-summary">'
             f'<div><dt>{"Known amounts" if any(r["no_rate"] for r in rows) else "Draft total"}</dt><dd>£{known:,.2f}</dd></div>'
             f'<div><dt>Carers</dt><dd>{len(rows)}</dd></div>'
             f'<div><dt>Must fix before export</dt><dd>{len(info["errors"])}</dd></div>'
             f'<div><dt>Warnings</dt><dd>{len(info["warnings"])}</dd></div>'
             f'<div><dt>Changes awaiting approval</dt><dd>{len(info["pending"])}</dd></div></dl></section>')
    body += '<section class="panel"><h2>Totals per carer</h2><table><tr><th>Carer</th><th class="n">Hours</th><th class="n">Sleep-in nights</th><th class="n">Miles</th><th class="n">Known amount</th><th class="n">Lines with no rate</th></tr>'
    for r in rows:
        body += (f'<tr><td><a href="/carer/{_e(r["code"])}">{_e(r["name"])}</a></td><td class="n">{r["hours"]}</td><td class="n">{r["nights"]}</td>'
                 f'<td class="n">{r["miles"]}</td><td class="n">{"rate not set" if r["no_rate"] and r["no_rate"] >= r["lines"] else "£{:,.2f}".format(r["total"])}</td><td class="n">{r["no_rate"] or ""}</td></tr>')
    body += '</table></section>'
    for title, level, items in (("Must fix before export", "error", info["errors"]), ("Warnings", "warning", info["warnings"])):
        if not items:
            continue
        body += f'<section class="panel"><h2>{title} ({len(items)})</h2><ul class="flow-checks">'
        for key, item, detail in items:
            who = res.names.get(key, "") if key else ""
            effect, todo = finalise.EFFECT.get(item, ("", ""))
            if item in finalise.BLOCKING:
                effect = effect or "The figure for this carer is wrong or unknown until it is fixed."
                todo = todo or "Fix the cause and run the calculation again."
            body += (f'<li><strong>{_e(item[:1].upper() + item[1:])}</strong>{(" · " + _e(who)) if who else ""}<p>{_e(detail)}</p>'
                     f'{"<p><em>Effect on pay:</em> " + _e(effect) + "</p>" if effect else ""}'
                     f'{"<p><em>What to do:</em> " + _e(todo) + "</p>" if todo else ""}</li>')
        body += '</ul></section>'
    period = finalise.period_summary(st)
    if any(x.startswith(("Non-standard", "Warning")) for x in period):
        body += '<section class="panel"><h2>Pay period</h2><ul>%s</ul></section>' % "".join(f"<li>{_e(x)}</li>" for x in period)
    rates = finalise.rates_summary(st)
    if rates:
        body += '<section class="panel"><h2>Rates used</h2><ul>%s</ul><p><a href="/settings">Settings and rates →</a></p></section>' % "".join(f"<li>{_e(x)}</li>" for x in rates)
    if info["pending"]:
        body += f'<section class="panel"><h2>Approvals</h2><p>{len(info["pending"])} proposed change(s) are neither approved nor rejected. <a href="/proposals">Approve corrections →</a></p></section>'
    body += '<p><a href="/export">Continue to Export →</a></p>'
    body += '<p class="muted">Office review is still required before any figures are used for payroll. Nothing is paid or published from here.</p>'
    return body
