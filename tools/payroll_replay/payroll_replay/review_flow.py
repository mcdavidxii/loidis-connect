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


def _pill(tone, text):
    return f'<span class="pill {tone}">{_e(text)}</span>'


ICON = {"ok": ("ok", "✓"), "warn": ("warn", "!"), "bad": ("bad", "✕")}


def final_review(st, csrf=""):
    """Readiness, totals per carer and a compact list of open items. Read-only: nothing is approved or published here."""
    from . import finalise
    res = getattr(st, 'res', None)
    if res is None:
        return '<section class="panel"><h2>No draft available</h2><p>Upload the exports first.</p><a href="/upload">Upload exports →</a></section>'
    info = finalise.classify(st)
    rows = finalise.carer_rows(st)
    ready = finalise.readiness(st, info)
    status = finalise.carer_status(st, info)
    ck = finalise.checked_map(st)
    known = sum((r["total"] for r in rows), Decimal('0'))
    unpriced = sum(1 for r in rows if r["no_rate"])
    body = ''
    if getattr(st, 'error', None):
        body += '<p class="flow-warning">The latest run failed. These figures belong to the previous successful run.</p>'
    mark = {"ok": "✓", "warn": "!", "bad": "✕"}
    body += (f'<section class="panel ready {ready["tone"]}"><h2>{_e(ready["head"])}</h2><ul class="checklist">'
             + "".join(f'<li class="{t}"><span class="mark" aria-hidden="true">{mark[t]}</span> <a href="{_e(h)}">{_e(label)}</a></li>' for t, label, h in ready["checks"])
             + '</ul></section>')
    must, unchecked = len(info["errors"]), ready["unchecked"]
    body += ('<div class="metrics">'
             f'<div>{"Known amounts" if unpriced else "Draft total"}<strong>£{known:,.2f}</strong></div>'
             f'<div>Carers<strong>{len(rows)}</strong></div>'
             f'<a href="/review">Must fix<strong>{must}</strong></a>'
             f'<a href="/review">Warnings to check<strong>{unchecked}</strong></a></div>')
    body += '<section class="panel"><h2>Totals per carer</h2><div class="table-wrap"><table><tr><th>Carer</th><th class="n">Hours</th><th class="n">Sleep-ins</th><th class="n">Miles</th><th class="n">Amount</th></tr>'
    th = tn = tm = Decimal('0')
    for r in rows:
        tone = {"must": "bad", "warn": "warn", "ok": "ok"}[status.get(r["key"], "ok")]
        label = {"bad": "Must fix", "warn": "Warning to check", "ok": "OK"}[tone]
        sym = ICON[tone][1]
        if r["no_rate"] and r["no_rate"] >= r["lines"]:
            amount = '<span class="pill neutral">rate not set</span>'
        elif r["no_rate"]:
            amount = f'£{r["total"]:,.2f} <span class="pill neutral">+ rate not set</span>'
        else:
            amount = f'£{r["total"]:,.2f}'
        th += r["hours"]; tn += r["nights"]; tm += r["miles"]
        body += (f'<tr><td><span class="status-icon {tone}" role="img" aria-label="{label}">{sym}</span> <a href="/carer/{_e(r["code"])}">{_e(r["name"])}</a></td>'
                 f'<td class="n">{r["hours"]}</td><td class="n">{r["nights"]}</td><td class="n">{r["miles"]:,.2f}</td><td class="n">{amount}</td></tr>')
    total_amount = f'£{known:,.2f}' + (' <span class="pill neutral">+ rate not set</span>' if unpriced else '')
    body += (f'<tr class="total-row"><td><strong>Total</strong></td><td class="n"><strong>{th}</strong></td><td class="n"><strong>{tn}</strong></td>'
             f'<td class="n"><strong>{tm:,.2f}</strong></td><td class="n"><strong>{total_amount}</strong></td></tr></table></div></section>')
    items = [("bad", "Must fix", x) for x in info["errors"]] + [("warn", "Warning", x) for x in info["warnings"]]
    if items:
        body += f'<section class="panel"><h2>Open items ({len(items)})</h2><ul class="open-items">'
        for tone, label, (key, item, detail) in items:
            who = res.names.get(key, "") if key else ""
            iid = finalise.item_id(key, item, detail)
            done = tone == "warn" and iid in ck
            state = _pill("ok", "Checked") if done else _pill(tone, "To fix" if tone == "bad" else "Not checked")
            body += (f'<li><a href="/review#i-{_e(iid)}">{_e(item[:1].upper() + item[1:])}</a>'
                     f'{(" · " + _e(who)) if who else ""} {state}</li>')
        body += '</ul></section>'
    period = finalise.period_summary(st)
    body += '<section class="panel compact"><h2>Pay period</h2><ul>%s</ul></section>' % "".join(f"<li>{_e(x)}</li>" for x in period)
    rates = finalise.rates_summary(st)
    if rates:
        body += '<details class="panel compact"><summary>Rates used</summary><ul>%s</ul><p><a href="/settings">Settings and rates →</a></p></details>' % "".join(f"<li>{_e(x)}</li>" for x in rates)
    if info["pending"]:
        body += f'<section class="panel"><h2>Approvals</h2><p>{finalise.plural(len(info["pending"]), "proposed change")} not yet approved or rejected. <a href="/proposals">Approve corrections →</a></p></section>'
    body += '<p><a href="/export">Continue to Export →</a></p>'
    body += '<p class="muted">Office review is still required before any figures are used for payroll. Nothing is paid or published from here.</p>'
    return body
