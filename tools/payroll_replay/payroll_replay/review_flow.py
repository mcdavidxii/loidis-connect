"""Final review: readiness, totals per carer and a compact list of open items. Read-only guidance; nothing is approved here."""
from decimal import Decimal
from html import escape

from . import chrome
from .chrome import STEPS, pill as _pill  # noqa: F401  (STEPS is re-exported for older imports)
from .icons import icon


def _e(value):
    return escape(str(value), quote=True)


MARK = {"ok": "circle-check", "warn": "triangle-alert", "bad": "circle-x"}


def final_review(st, csrf=""):
    from . import finalise
    res = getattr(st, 'res', None)
    if res is None:
        return ('<section class="panel"><h2>No draft available</h2><p>Upload the exports first.</p>'
                + chrome.btn("Upload exports", "/upload", "primary", "upload") + '</section>')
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
    must, unchecked = len(info["errors"]), ready["unchecked"]
    body += ('<div class="stats">'
             + chrome.stat_card("pound-sterling", "Known amounts" if unpriced else "Draft total", f"£{known:,.2f}",
                                f"{unpriced} carer(s) without a rate" if unpriced else "Every carer has a rate")
             + chrome.stat_card("users", "Carers", str(len(rows)), "In this pay period", "info")
             + chrome.stat_card("circle-x", "Must fix", str(must), "Blocks the export until fixed", "bad", href="/review")
             + chrome.stat_card("triangle-alert", "Warnings to check", str(unchecked), "Not yet marked as checked", "warn", href="/review")
             + '</div>')
    checks = "".join(f'<li class="{t}">{icon(MARK[t], 17)}<a href="{_e(h)}">{_e(label)}</a></li>' for t, label, h in ready["checks"])
    done = sum(1 for t, _l, _h in ready["checks"] if t == "ok")
    total = len(ready["checks"])
    tone_pill = _pill(ready["tone"], {"ok": "Ready", "warn": "To check", "bad": "Not ready"}[ready["tone"]])
    body += chrome.card(ready["head"], f'<div class="ready-body">{chrome.progress(done, total)}<ul class="chk-list">{checks}</ul></div>',
                        tone_pill, "list-checks", "ready " + ready["tone"])
    tbl = '<table><tr><th>Carer</th><th>Status</th><th class="n">Hours</th><th class="n">Sleep-ins</th><th class="n">Miles</th><th class="n">Amount</th></tr>'
    th = tn = tm = Decimal('0')
    for r in rows:
        tone = {"must": "bad", "warn": "warn", "ok": "ok"}[status.get(r["key"], "ok")]
        label = {"bad": "Must fix", "warn": "Warning to check", "ok": "OK"}[tone]
        if r["no_rate"] and r["no_rate"] >= r["lines"]:
            amount = '<span class="pill neutral">rate not set</span>'
        elif r["no_rate"]:
            amount = f'£{r["total"]:,.2f} <span class="pill neutral">+ rate not set</span>'
        else:
            amount = f'£{r["total"]:,.2f}'
        th += r["hours"]; tn += r["nights"]; tm += r["miles"]
        tbl += (f'<tr><td>{chrome.who(r["name"], "/carer/" + r["code"])}</td><td>{_pill(tone, label)}</td>'
                f'<td class="n">{r["hours"]}</td><td class="n">{r["nights"]}</td><td class="n">{r["miles"]:,.2f}</td><td class="n">{amount}</td></tr>')
    total_amount = f'£{known:,.2f}' + (' <span class="pill neutral">+ rate not set</span>' if unpriced else '')
    tbl += (f'<tr class="total-row"><td><strong>Total</strong></td><td></td><td class="n"><strong>{th}</strong></td><td class="n"><strong>{tn}</strong></td>'
            f'<td class="n"><strong>{tm:,.2f}</strong></td><td class="n"><strong>{total_amount}</strong></td></tr></table>')
    body += chrome.card("Totals per carer", tbl, "", "users")
    items = [("bad", "Must fix", x) for x in info["errors"]] + [("warn", "Warning", x) for x in info["warnings"]]
    if items:
        lis = ''
        for tone, label, (key, item, detail) in items:
            who = res.names.get(key, "") if key else ""
            iid = finalise.item_id(key, item, detail)
            done_item = tone == "warn" and iid in ck
            state = _pill("ok", "Checked") if done_item else _pill(tone, "To fix" if tone == "bad" else "Not checked")
            lis += (f'<li><a href="/review#i-{_e(iid)}">{_e(item[:1].upper() + item[1:])}</a>'
                    f'{(" · " + _e(who)) if who else ""} {state}</li>')
        body += chrome.card(f"Open items ({len(items)})", f'<div class="ready-body"><ul class="open-items">{lis}</ul></div>', "", "triangle-alert")
    period = finalise.period_summary(st)
    body += chrome.card("Pay period", '<div class="ready-body"><ul>%s</ul></div>' % "".join(f"<li>{_e(x)}</li>" for x in period), "", "calendar", "compact")
    rates = finalise.rates_summary(st)
    if rates:
        body += ('<details class="panel compact"><summary>Rates used</summary><ul>%s</ul><p><a href="/settings">Settings and rates →</a></p></details>'
                 % "".join(f"<li>{_e(x)}</li>" for x in rates))
    if info["pending"]:
        body += (f'<section class="panel"><h2>Approvals</h2><p>{finalise.plural(len(info["pending"]), "proposed change")} not yet approved or rejected. '
                 f'<a href="/proposals">Approve corrections →</a></p></section>')
    body += '<div class="final-links">%s</div>' % chrome.btn("Continue to Export", "/export", "primary", "download")
    body += '<p class="muted final-note">Office review is still required before any figures are used for payroll. Nothing is paid or published from here.</p>'
    return body
