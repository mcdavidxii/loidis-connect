"""Presentation of booked visits only. No calculation or approval changes."""

from html import escape
from .days import HOME


def clock(minutes):
    day, minute = divmod(minutes, 1440)
    return "%02d:%02d" % divmod(minute, 60) + (" (+%dd)" % day if day else "")


def duration(minutes):
    hours, rest = divmod(minutes, 60)
    return " ".join(part for part in (f"{hours}h" if hours else "", f"{rest}m" if rest else "") if part) or "0m"


def interval(visit):
    if visit.start is None or not 0 <= visit.start < 1440:
        return "Time unavailable"
    return clock(visit.start) + " – " + clock(visit.start + visit.minutes)


def visit_label(visit, names):
    return names.get(visit.booking_id) or ("No client required" if visit.skip_reason == "no place for booking type"
                                           else "Client name unavailable")


# Match the rota's rosterShared.typeKey, including its order of precedence.
TYPES = ("morning", "lunch", "tea", "bed", "domestic", "respite", "night", "other")


def type_key(label):
    return next((key for key in TYPES if key in label.lower()), "other")


def timed(v):
    return v.start is not None and 0 <= v.start < 1440 and v.minutes > 0


def track(cd, names, bookings):
    """One working day. Travel markers compare estimates with the actual booked gap."""
    anchor = "day-" + cd.day.isoformat()
    bars, lanes = [], []
    legs = {(l.frm, l.to): l for l in cd.legs if not l.home}
    prev = None
    for i, v in enumerate(cd.visits, 1):
        if not timed(v):
            continue
        lane = next((j for j, until in enumerate(lanes) if until <= v.start), len(lanes))
        if lane == len(lanes):
            lanes.append(0)
        lanes[lane] = v.start + v.minutes
        name = escape(visit_label(v, names))
        count = len(bookings[v.booking_id].carers)
        status = " · Cancelled" if v.cancelled else ""
        if count > 1:
            status += f" · {count} carers"
        label = f"{name} · {escape(v.btype)} · {interval(v)} · {duration(v.minutes)}{status}"
        cls = " cancelled" if v.cancelled else ""
        shared = f'<b class="shared" aria-hidden="true">×{count}</b>' if count > 1 else ""
        bars.append(f'<a href="#{anchor}-{i}" class="visit-block bt-{type_key(v.btype)}{cls}" '
                    f'data-minute="{v.start}" data-duration="{v.minutes}" data-lane="{lane}" '
                    f'aria-label="{label}" title="{label}">{shared}<strong>{name}</strong>'
                    f'<span>{clock(v.start)} ({duration(v.minutes)})</span></a>')
        leg = legs.get((prev.booking_id, v.booking_id)) if prev else None
        if leg and leg.minutes is not None and leg.minutes > 0 and not cd.ambiguous:
            end = prev.start + prev.minutes
            gap = v.start - end
            fits = gap >= leg.minutes
            note = f"Estimated travel {leg.minutes:.1f} min · {gap} min gap · " + ("Fits" if fits else "Short gap")
            bars.append(f'<span class="drive {"fits" if fits else "tight"}" role="img" title="{note}" '
                        f'aria-label="{note}" data-minute="{end + max(0, gap)/2}" data-lane="{lane}">'
                        '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" '
                        'stroke-width="2" aria-hidden="true"><path d="M3 17v-5l2-2 3-6h8l3 6 2 2v5H3ZM5 10h14M6 17v3m12-3v3M6 14h2m8 0h2"/></svg></span>')
        prev = v
    if not bars:
        bars.append('<span class="muted">No timed visits</span>')
    total = duration(sum(v.minutes for v in cd.visits))
    return (f'<div class="track-row"><a class="gutter" href="#{anchor}"><span>{cd.day.strftime("%a %d %b")}'
            f'<small>{len(cd.visits)} booked</small></span><b>{total}</b></a>'
            f'<div class="track" data-rows="{max(1, len(lanes))}">{"".join(bars)}</div></div>')


def roster(days, names, bookings):
    visits = [v for _, cd in days for v in cd.visits if timed(v)]
    if not visits:
        return ""
    start = min(4, min(v.start for v in visits) // 60)
    end = max(24, max((v.start + v.minutes + 59) // 60 for v in visits))
    hours = "".join(f'<span data-minute="{h*60}">{h%24:02d}</span>' for h in range(start, end+1))
    used = {type_key(v.btype) for v in visits}
    legend = "".join(f'<span class="bt-{key}">{"Waking night" if key == "night" else key.title()}</span>'
                     for key in TYPES if key in used)
    zoom = "".join(f'<button type="button" data-zoom="{size}" aria-pressed="{"true" if size == 96 else "false"}">{label}</button>'
                   for size, label in ((64, "S"), (96, "M"), (128, "L")))
    rows = "".join(track(cd, names, bookings) for _, cd in days)
    return (f'<section class="roster-panel" hidden aria-label="Booked visit timeline">'
            f'<div class="roster-tools"><div class="key">{legend}<span class="cancel-key">Cancelled</span></div>'
            f'<div class="zoom" role="group" aria-label="Zoom">{zoom}</div></div>'
            f'<div class="schedule" tabindex="0" data-start="{start}" data-end="{end}">'
            f'<div class="track-row ruler"><span class="gutter">Working day</span><div class="track">{hours}</div></div>'
            f'{rows}</div><div class="selection" aria-live="polite">Select a visit to see its details. Double-click or press Enter to open it.</div></section>')


def journey(leg, stops):
    def endpoint(ref):
        return "Home" if ref == HOME else stops.get(ref, "Unknown stop")
    if leg.paid:
        distance = "Distance unknown" if leg.miles is None else f"{leg.miles:.2f} mi"
        estimate = "" if leg.minutes is None else f" · {leg.minutes:.0f} min estimated"
        summary = f"{distance}{estimate} · Paid (between visits)"
    else:
        summary = "Home journey · not paid"
    return (f'<div class="journey"><span>{escape(endpoint(leg.frm))} → {escape(endpoint(leg.to))}</span>'
            f'<span>{summary}</span></div>')


def day_panel(cd, names, controls, driver_form, pair, expanded=False):
    date = cd.day.isoformat()
    anchor = "day-" + date
    stops = {v.booking_id: f"{i}. {visit_label(v, names)}" for i, v in enumerate(cd.visits, 1)}
    inbound = {leg.to: leg for leg in cd.legs}
    cancelled = sum(v.cancelled for v in cd.visits)
    warnings = []
    if cd.ambiguous:
        warnings.append("Check visit order")
    if cancelled:
        warnings.append(f"{cancelled} cancelled")
    if any(v.start is None or not 0 <= v.start < 1440 or v.minutes <= 0 for v in cd.visits):
        warnings.append("Some bookings have no usable time or duration")
    if any(l.miles is None for l in cd.legs):
        warnings.append("Missing distance")
    n = len(cd.visits)
    total = duration(sum(v.minutes for v in cd.visits))
    opened = " open" if expanded else ""
    badge = f'<span class="flag">{escape(" · ".join(warnings))}</span>' if warnings else ""
    title = cd.day.strftime("%A %d %b")
    parts = [f'<details class="workday" id="{anchor}"{opened}><summary>'
             f'<time datetime="{date}">{title}</time><span>{n} {"visit" if n == 1 else "visits"} · {total} booked</span>'
             f'{badge}</summary><div class="itinerary">',
             '<div class="day-tools"><span class="muted">Gaps may include travel. Estimated journeys use the original bookings.</span>'
             + driver_form + '</div>']
    if pair:
        parts.append(f'<p class="muted">Shared visits with {escape(pair)}. Confirm who drove before recording a change.</p>')
    latest_end = None
    for i, v in enumerate(cd.visits, 1):
        if v.booking_id in inbound:
            parts.append(journey(inbound[v.booking_id], stops))
        timing = ""
        if v.start is not None and 0 <= v.start < 1440 and v.minutes > 0:
            if latest_end is not None:
                gap = v.start - latest_end
                if gap < 0:
                    timing = '<span class="flag">Overlapping booking</span>'
                elif gap:
                    timing = f'<span class="muted">{duration(gap)} gap before visit</span>'
            latest_end = max(latest_end or 0, v.start + v.minutes)
        status = '<span class="flag">Cancelled</span>' if v.cancelled else ""
        reason = {"no client id": "No linked client", "no client coordinate": "Location missing",
                  "no place for booking type": "No journey required", "unknown team": "Routing area unknown"}
        note = f' · {escape(reason.get(v.skip_reason, v.skip_reason))}' if v.skip_reason else ""
        parts.append(f'<article id="{anchor}-{i}" tabindex="-1" class="stop">'
                     f'<div class="when"><strong>{interval(v)}</strong><small>{duration(v.minutes)}</small>{timing}</div>'
                     f'<div><strong>{escape(stops[v.booking_id])}</strong> {status}'
                     f'<small>{escape(v.btype or "Visit")}{note}</small>'
                     f'<details class="refs"><summary>References</summary>Booking ID {escape(v.booking_id)}'
                     f' · Client ID {escape(v.client_id or "Unavailable")}</details></div>'
                     f'<div class="stop-actions">{controls(v)}</div></article>')
    if HOME in inbound:
        parts.append(journey(inbound[HOME], stops))
    parts.append("</div></details>")
    return "".join(parts)
