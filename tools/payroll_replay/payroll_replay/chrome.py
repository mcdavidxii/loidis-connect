"""Shared page chrome and small components: sidebar, top bar, page header, pills, stat cards.

Follows docs/design/UI_DIRECTION.md. Pure string building; nothing here reads a file or the network."""

from __future__ import annotations

from html import escape

from .icons import icon

ROTA_URL = "http://localhost:3000/"   # the rota app (a different local server); opened in a new tab

# (href, active key used by the renderers, sidebar label, icon, one-line context shown under the page title)
STEPS = (
    ("/upload", "Upload", "Upload exports", "upload", "Choose the CareLineLive exports for the pay period. Uploading again replaces the current draft."),
    ("/validate", "Validate", "Check files", "file-check", "Check what was read from each export and how well the files match each other."),
    ("/settings", "Settings", "Settings and rates", "sliders-horizontal", "Check the rates in use. A rate that is not set leaves its amounts blank."),
    ("/", "Overview", "Calculate", "calculator", "Hours and mileage are calculated. Check the flagged carers next."),
    ("/review", "Review items", "Review carers", "users", "Check anything flagged first, then each carer, shared journeys and mileage."),
    ("/proposals", "Proposals", "Approve corrections", "clipboard-check", "Review recorded actions and their mileage proposals. Each needs an approver's name."),
    ("/final", "Final review", "Final review", "list-checks", "Bring the checks together. This summary does not approve payroll or record that checks are complete."),
    ("/export", "Export", "Export", "download", "Download the draft for the office. It is marked as a draft until every proposed change is approved or rejected."),
)
TOOLS = (
    ("/carers", "Carers", "Carers", "user"),
    ("/suggestions", "Suggestions", "Shared journeys", "car"),
    ("/mileage", "Mileage", "Mileage", "route"),
    ("/adjustments", "Adjustments", "Adjustments", "hand-coins"),
    ("/travel", "Travel time", "Travel time", "clock"),
)
# Page title (or the `active` value a renderer passes) -> sidebar item.
TITLE_HREF = {
    "Start a payroll check": "/upload", "Upload": "/upload", "Validate": "/validate", "Settings and rates": "/settings", "Settings": "/settings",
    "Overview": "/", "Review carers and exceptions": "/review", "Review items": "/review", "Proposals": "/proposals",
    "Final review": "/final", "Export": "/export", "Carers": "/carers", "Suggestions": "/suggestions", "Mileage": "/mileage",
    "Adjustments": "/adjustments", "Travel time": "/travel",
}
STEP_INDEX = {s[0]: i for i, s in enumerate(STEPS)}


def e(value) -> str:
    return escape("" if value is None else str(value), quote=True)


# --------------------------------------------------------------------------- field errors

class Err(str):
    """A validation message that also knows which form field it is about (so the page can show it next to the field)."""

    def __new__(cls, text, field=""):
        obj = str.__new__(cls, text)
        obj.field = field
        return obj


def field_of(error) -> str:
    return getattr(error, "field", "") or ""


def first_error_field(errors) -> str:
    return next((field_of(x) for x in errors or [] if field_of(x)), "")


def field_error(errors, name: str) -> str:
    """The inline message for one field, or ''. It sits right under the input."""
    msgs = [str(x) for x in errors or [] if field_of(x) == name]
    if not msgs:
        return ""
    return '<p class="field-err" id="err-%s" role="alert">%s</p>' % (e(name), e(" ".join(msgs)))


def field_attrs(errors, name: str, focus_name: str = "") -> str:
    """aria-invalid / aria-describedby for a field with an error, and autofocus for the first one."""
    if not any(field_of(x) == name for x in errors or []):
        return ""
    focus = " autofocus" if (focus_name or first_error_field(errors)) == name else ""
    return ' aria-invalid="true" aria-describedby="err-%s"%s' % (e(name), focus)


# --------------------------------------------------------------------------- components

PILL_ICON = {"ok": "circle-check", "warn": "triangle-alert", "bad": "circle-x", "info": "info", "neutral": ""}


def pill(tone: str, text: str) -> str:
    glyph = icon(PILL_ICON.get(tone, ""), 14) if PILL_ICON.get(tone) else ""
    return '<span class="pill %s">%s%s</span>' % (e(tone), glyph, e(text))


def initials(name: str) -> str:
    words = [w for w in "".join(c if c.isalnum() else " " for c in str(name)).split() if w]
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[-1][0]).upper()


def who(name: str, href: str = "", sub: str = "") -> str:
    label = '<a href="%s">%s</a>' % (e(href), e(name)) if href else "<b>%s</b>" % e(name)
    return ('<div class="who"><span class="av" aria-hidden="true">%s</span><span>%s%s</span></div>'
            % (e(initials(name)), label, ("<small>%s</small>" % e(sub)) if sub else ""))


def stat_card(icon_name: str, label: str, value: str, foot: str = "", tone: str = "", href: str = "", foot_html: bool = False) -> str:
    tile = "tile" + (" " + tone if tone else "")
    inner = ('<div class="t"><span class="%s">%s</span>%s</div><div class="v">%s</div><div class="f">%s</div>'
             % (tile, icon(icon_name, 18), e(label), value, foot if foot_html else e(foot)))
    if href:
        return '<a class="card stat" href="%s">%s</a>' % (e(href), inner)
    return '<div class="card stat">%s</div>' % inner


def btn(label: str, href: str, kind: str = "ghost", icon_name: str = "", trailing: bool = False) -> str:
    glyph = icon(icon_name, 14) if icon_name else ""
    inner = (e(label) + glyph) if trailing else (glyph + e(label))
    return '<a class="btn %s" href="%s">%s</a>' % (kind, e(href), inner)


# --------------------------------------------------------------------------- chrome

def active_href(title: str, active: str = "") -> str:
    return TITLE_HREF.get(active) or TITLE_HREF.get(title) or ""


def done_steps(st) -> set:
    """Steps that can honestly be called finished from the data alone. Final review and Export are never marked:
    they need a person."""
    out: set = set()
    if getattr(st, "res", None) is None or getattr(st, "inp", None) is None:
        return out
    try:
        from . import finalise
        info = finalise.classify(st)
        rows = finalise.carer_rows(st)
        out |= {"/upload", "/validate", "/"}
        if not any(r["no_rate"] for r in rows):
            out.add("/settings")
        if not info["errors"] and not finalise.unchecked_warnings(st, info):
            out.add("/review")
        if not info["pending"]:
            out.add("/proposals")
    except Exception:
        return set()
    return out


def _nav_link(href, label, icon_name, current, done=False):
    cls = "nav" + (" current" if current else "") + (" done" if done else "")
    marker = ' aria-current="page"' if current else ""
    tick = ('<span class="sr">, done</span>' + icon("circle-check", 15, "s")) if done else ""
    return ('<a class="%s" href="%s" title="%s"%s>%s<span class="lbl">%s</span>%s</a>'
            % (cls, e(href), e(label), marker, icon(icon_name, 18), e(label), tick))


def sidebar(st, current: str) -> str:
    done = done_steps(st)
    nav = '<div class="grp">Payroll run</div>'
    for href, _key, label, ic, _ctx in STEPS:
        nav += _nav_link(href, label, ic, href == current, href in done)
    nav += '<div class="grp">Tools</div>'
    for href, _key, label, ic in TOOLS:
        nav += _nav_link(href, label, ic, href == current)
    foot = ("<b>Local files</b>Reports and submitted changes are saved on this computer."
            if getattr(st, "file_mode", False) else
            "<b>Memory-only session</b>Nothing is saved or sent. Closing the tool clears this draft.")
    return ('<aside class="sidebar" id="sidebar" aria-label="Payroll">'
            '<div class="brand"><span class="mark" aria-hidden="true">LC</span>'
            '<span class="brand-text"><b>Loidis Connect</b><small>Care management</small></span></div>'
            '<div class="switch" role="group" aria-label="Switch app">'
            '<a href="%s" target="_blank" rel="noopener" title="Rota (opens in a new tab)" aria-label="Rota (opens in a new tab)">%s<span class="lbl">Rota</span></a>'
            '<a class="on" href="/" title="Payroll" aria-label="Payroll">%s<span class="lbl">Payroll</span></a></div>'
            '<nav id="review-nav" aria-label="Payroll pages">%s</nav>'
            '<div class="side-foot">%s</div></aside>'
            % (ROTA_URL, icon("calendar", 14), icon("wallet", 14), nav, foot))


def search_box(value: str = "") -> str:
    """The default top-bar search: it opens the carer list filtered by the typed text."""
    return ('<form class="search" role="search" action="/carers" method="get">%s'
            '<input type="search" name="q" value="%s" placeholder="Search carers" aria-label="Search carers" autocomplete="off"></form>'
            % (icon("search", 18), e(value)))


def topbar(st, search: str = "") -> str:
    has_run = getattr(st, "res", None) is not None and getattr(st, "inp", None) is not None
    chips = ""
    if has_run:
        from .util import period_text
        chips += '<span class="chip period">%s<span>%s</span></span>' % (icon("calendar", 18), e(period_text(st.inp.period_start, st.inp.period_end)))
    chips += '<span class="chip draft">%s<span>Draft · nothing is paid</span></span>' % icon("triangle-alert", 14)
    export = ('<a class="btn primary" href="/export">%s<span>Export</span></a>' % icon("download", 14)) if has_run else ""
    return ('<header class="topbar"><button class="menu-btn" type="button" hidden aria-controls="sidebar" aria-expanded="false" aria-label="Open menu">%s</button>'
            '%s<span class="sp"></span><div class="chips-top">%s</div>%s</header>'
            % (icon("menu", 20), (search if has_run else ""), chips, export))


def page_head(title: str, current: str, subtitle: str = "", extra: str = "", with_actions: bool = True) -> str:
    """Title, one-line subtitle and Back / Next actions. A step page shows 'Step N of 8'."""
    idx = STEP_INDEX.get(current)
    actions = ""
    sub = subtitle
    if idx is not None:
        ctx = STEPS[idx][4]
        sub = "Step %d of %d · %s" % (idx + 1, len(STEPS), subtitle or ctx)
        if with_actions and idx > 0:
            actions += btn("Back", STEPS[idx - 1][0], "ghost", "chevron-left")
        if with_actions and idx + 1 < len(STEPS):
            actions += btn(STEPS[idx + 1][2], STEPS[idx + 1][0], "primary", "chevron-right", trailing=True)
    elif current and with_actions:
        actions += btn("Final review", "/final", "ghost", "list-checks")
    return ('<div class="head"><div><h1>%s</h1>%s</div><span class="sp"></span><div class="head-actions">%s%s</div></div>'
            % (e(title), ('<p class="sub">%s</p>' % e(sub)) if sub else "", extra, actions))


def card(title: str, body: str, right: str = "", icon_name: str = "", cls: str = "") -> str:
    glyph = icon(icon_name, 18) if icon_name else ""
    return ('<section class="card %s"><div class="ch">%s<h2>%s</h2><span class="sp"></span>%s</div>%s</section>'
            % (e(cls), glyph, e(title), right, body))


def progress(done: int, total: int, label: str = "Checks done") -> str:
    """A progress bar drawn as SVG (the page policy forbids inline style attributes)."""
    pct = round(100 * done / total) if total else 0
    return ('<svg class="prog" role="progressbar" aria-valuemin="0" aria-valuemax="%d" aria-valuenow="%d" aria-label="%s" width="100%%" height="8">'
            '<rect class="bg" width="100%%" height="8" rx="4"/><rect class="fg" width="%d%%" height="8" rx="4"/></svg>' % (total, done, e(label), pct))


def bar_pair(ours: float, other=None) -> str:
    """Two thin horizontal bars (ours in brand teal, the comparison in grey); widths are percentages of the largest value."""
    rects = '<rect class="ours" y="0" width="%.1f%%" height="8" rx="4"/>' % ours
    if other is not None:
        rects += '<rect class="cll" y="10" width="%.1f%%" height="8" rx="4"/>' % other
    return '<svg class="track" width="100%%" height="18" aria-hidden="true">%s</svg>' % rects
