"""Local office explanations for mileage checks. Keep technical reports unchanged."""
from collections import defaultdict
from html import escape
import re
from types import SimpleNamespace

from .itinerary import interval
from .util import parse_clock

EXPECTED = "no place for booking type"
REASONS = {
    EXPECTED: (
        "Excluded from mileage by your settings",
        "These booking types do not require a journey. If the type is correct, no action is needed. "
        "If someone travelled for this booking, check the booking type and mileage before using the draft."),
    "no client id": (
        "Check which client was visited",
        "The booking has no client link. Check the client on the original booking and use an updated bookings export."),
    "no client coordinate": (
        "Check the client’s map pin",
        "The local map has no usable location for this client. Check the saved address and pin in CareLineLive, "
        "then refresh the local location data."),
    "unknown team": (
        "Check the travel area",
        "The assigned team does not identify a single travel area. Check the team on the booking and its assigned area."),
}


def excluded(st):
    book = getattr(st.plan, "book", None)
    return book.skipped_ids if book else {}


def check_count(st):
    # Structured groups replace the engine's aggregate messages in the local UI only.
    groups = sum(bool(ids) for reason, ids in excluded(st).items() if reason != EXPECTED)
    return len(issues(st)) + len(st.cmp_review) + groups + int(bool(unassigned(st)))


def unassigned(st):
    """Actual unallocated bookings within the same scope as the payroll calculation."""
    inp = st.inp
    return sorted((b for b in inp.bookings
                   if not b.carers and inp.period_start <= b.day <= inp.period_end
                   and (not inp.teams or set(b.teams) & set(inp.teams))
                   and (not b.cancelled or inp.settings.include_cancelled)),
                  key=lambda b: (b.day, parse_clock(b.start) is None,
                                 parse_clock(b.start) or 0, b.booking_id))


def unassigned_count(st):
    return len(unassigned(st))


def _home_only(st, key, issue):
    if st.inp.settings.pay_home_legs:
        return False
    if issue.item in {"carer not matched to an API carer", "carer matches several API carers",
                      "carer has no home coordinate"}:
        return True  # These matching checks are used only to obtain the home location.
    if issue.item not in {"legs with unknown distance", "routing unavailable"}:
        return False
    book = getattr(st.plan, "book", None)
    if book is None:
        return False  # Do not suppress a problem when its route impact cannot be checked.
    unknown = [leg for (carer, _), day in book.days.items() if key is None or carer == key
               for leg in day.legs if leg.miles is None]
    return bool(unknown) and all(leg.home for leg in unknown)


def issues(st):
    """Visible issue pairs for flags and review tables; underlying engine issues stay intact."""
    has_groups = bool(excluded(st))
    return [(key, issue) for key, issue in zip(st.res.issue_keys, st.res.issues)
            if not _home_only(st, key, issue)
            and issue.item != "bookings with no carer"
            and not (has_groups and issue.item == "booking without a location")]


def _unassigned_section(st):
    bookings = unassigned(st)
    if not bookings:
        return ""
    count = f'{len(bookings)} {"booking" if len(bookings) == 1 else "bookings"}'
    block = ['<section class="panel mileage-check unassigned"><span class="badge draft">Needs attention</span>',
             f'<h2>Check who attended · {count}</h2>',
             '<p>These bookings have no carer assigned in the imported records. Their hours are not counted '
             'for any carer, and they are not included in a carer’s route.</p>',
             '<p>Check who attended. If a carer worked the visit, correct the source allocation and import an updated '
             'bookings export. If nobody attended, confirm the booking status with the office before reviewing pay. '
             'A booking without an assigned carer does not prove that nobody attended.</p>',
             '<div class="unassigned-controls"><label for="unassigned-search">Search unassigned bookings</label>'
             '<input type="search" id="unassigned-search" placeholder="Search client, date or booking type">'
             '<label for="unassigned-status">Booking status</label>'
             '<select id="unassigned-status"><option value="all">All statuses</option>'
             '<option value="active">Active</option><option value="cancelled">Cancelled</option></select>'
             f'<output id="unassigned-count" aria-live="polite">{count}</output></div>']
    for booking in bookings:
        name = st.client_names.get(booking.booking_id)
        label = escape(booking.btype or "Booking") + " · " + escape(name or "Client name unavailable")
        if booking.cancelled:
            label += " · Cancelled"
        when = booking.day.strftime("%a %d %b %Y") + " · " + interval(
            SimpleNamespace(start=parse_clock(booking.start), minutes=booking.minutes))
        status = "cancelled" if booking.cancelled else "active"
        source, separator, row = booking.source.rpartition("#")
        row_label = "Original row unavailable"
        if separator and re.fullmatch(r"[0-9]+", row):
            row_label = "Original row " + str(int(row))
            generic = re.fullmatch(r"bookings-([0-9]+)\.csv", source, re.IGNORECASE)
            if generic:
                row_label = "Original file " + str(int(generic.group(1))) + " · row " + str(int(row))
        block.append(f'<div class="review-visit" data-status="{status}"><div><strong>{label}</strong><small>{when}</small>'
                     '<details><summary>Find in original export</summary>'
                     f'<p>{row_label}. Row 1 is the header. Use the date, time and booking type to confirm the record.</p>'
                     '</details></div><div class="review-links">No carer assigned</div></div>')
    block.append('</section>')
    return "".join(block)


def affected(st):
    if not excluded(st):
        return set()
    return {key for (key, _), day in st.plan.book.days.items()
            if any(v.skip_reason and v.skip_reason != EXPECTED for v in day.visits)}


def sections(st):
    """Return separate markup for actionable checks and routine exclusions."""
    groups = excluded(st)
    if not groups:
        return _unassigned_section(st), ""
    book = st.plan.book
    links = defaultdict(list)
    for (key, day), cd in book.days.items():
        code = st.res.codes.get(key)
        if not code:
            continue
        for i, v in enumerate(cd.visits, 1):
            if v.skip_reason:
                url = f"/carer/{escape(code)}#day-{day.isoformat()}-{i}"
                name = escape(st.res.names.get(key, key))
                links[v.booking_id].append(f'<a href="{url}">{name} →</a>')
    checks, notes = [_unassigned_section(st)], []
    for reason, ids in sorted(groups.items()):
        if not ids:
            continue
        routine = reason == EXPECTED
        title, guidance = REASONS.get(reason, ("Check the journey", "Confirm the location and travel for these bookings."))
        count = f'{len(ids)} {"booking" if len(ids) == 1 else "bookings"}'
        status = "For information" if routine else "Needs attention"
        block = [f'<section class="panel mileage-check"><span class="badge{" draft" if not routine else ""}">{status}</span>',
                 f'<h2>{title} · {count}</h2><p>{guidance}</p>']
        if not routine:
            block.append('<p>The route calculation skips these stops, so mileage may be incomplete even when a total is shown.</p>')
        block.append('<p class="muted">Excluding a stop from the route does not remove its booked hours. '
                     'Office mileage still uses the imported miles and adjustments.</p>')
        visits = sorted((book.visit_template[bid] for bid in ids), key=lambda v: (v.day, v.start is None, v.start))
        for visit in visits:
            bid = visit.booking_id
            name = st.client_names.get(bid)
            label = escape(visit.btype or "Booking")
            if name:
                label += " · " + escape(name)
            elif not routine:
                label += " · Client name unavailable"
            if visit.cancelled:
                label += " · Cancelled"
            when = visit.day.strftime("%a %d %b %Y") + " · " + interval(visit)
            who = "".join(links[bid]) or "Carer unavailable"
            block.append(f'<div class="review-visit"><div><strong>{label}</strong><small>{when}</small></div>'
                         f'<div class="review-links">{who}</div></div>')
        block.append('</section>')
        (notes if routine else checks).extend(block)
    return "".join(checks), "".join(notes)


GENERIC = ("Check whether this changes any pay line for the carers concerned.",
           "Read the detail, correct the source export or add an adjustment, then run the calculation again.")
GUIDANCE = {  # item -> (effect on pay, what the office should do)
    "mileage report period": ("CareLineLive miles in the comparison may not match this pay period; pay is not changed.", "Export the Mileage report again for exactly the pay period dates, or confirm the dates are right."),
    "no rate": ("The amount for these hours is left blank.", "Add the carer's hourly rate (rates file) and upload again."),
    "rate not set": ("The amount for this pay type is left blank.", "Enter the rate on the upload screen and upload again."),
    "missing clocking": ("Pay is not changed; hours follow the booked times.", "Check the carer's attendance for the listed visits."),
    "missing check-in": ("Pay is not changed; hours follow the booked times.", "Confirm the carer was at the visit."),
    "missing check-out": ("Pay is not changed; hours follow the booked times.", "Confirm when the carer left."),
    "check-out far from booked": ("Pay is not changed; hours follow the booked times.", "Decide whether the booked time or the actual time is right."),
    "visits could not be checked against Visit Times": ("Pay is not changed.", "Include the start time and client name columns in the bookings export."),
    "Visit Times rows without a booking": ("Pay is not changed.", "Check the Visit Times export covers the same period and teams."),
    "journeys not measured": ("Mileage pay uses CareLineLive's booked miles; journeys between visits are not checked.",
                              "Make sure the saved address data and the local road maps are available, then upload again."),
    "mileage unknown": ("No mileage amount is given for this carer, and export is blocked.", "Fix the visits with a missing map pin or distance, then run again."),
    "legs with unknown distance": ("Calculated mileage is unavailable for this carer.", "Open the carer's day and check the route."),
    "booking without a location": ("Calculated mileage for these carers may be incomplete.", "Check the client's saved address and map pin in CareLineLive."),
    "visit order ambiguous": ("Journey order, and so miles, may be wrong on these days.", "Check the start times of the visits."),
    "unresolved carer name": ("This entry is not applied to any carer.", "Correct the name so it matches a carer."),
    "negative quantity": ("A figure is below zero and export is blocked.", "Check the adjustment or export that causes it."),
    "negative mileage": ("Miles are set to 0 and export is blocked.", "Check the mileage adjustments."),
    "conflicting duplicate BookingIds": ("Hours may follow the wrong version of the booking.", "Check which export version is correct."),
    "adjustment without reason or approver": ("The adjustment cannot be approved and export is blocked.", "Add the reason and approver."),
    "action needs review": ("The change has no mileage figure and export is blocked.", "Check the visits by hand and record a corrected action."),
    "mileage report carer without bookings": ("No pay is calculated from these miles.", "Check the carer and the period."),
    "mileage adjustment without report row": ("The adjustment is not applied.", "Check the carer is in the Mileage report."),
    "booking before first rate": ("These hours are paid at the carer's first rate.", "Check the rate start date."),
}


def guidance(item):
    return GUIDANCE.get(item, GENERIC)


def visits_html(st, refs, uid):
    """The visits behind an item, one per row, with a search box. Client names are shown on screen only when the booking carries one."""
    index = {b.booking_id: b for b in st.inp.bookings}
    rows = []
    for ref in dict.fromkeys(refs):
        b = index.get(ref)
        if b is None:
            continue
        source, _sep, row = b.source.rpartition("#")
        m = re.fullmatch(r"bookings_0*([0-9]+)\.csv", source)
        where = ("file %s " % m.group(1) if m else "") + ("row %s" % row if row.isdigit() else "row unknown")
        when = b.day.strftime("%a %d %b %Y") + " " + (b.start[:5] if parse_clock(b.start) is not None else "no start time")
        name = st.client_names.get(b.booking_id) or b.client_name or "Client name unavailable"
        rows.append("<tr><td>%s</td><td>%s</td><td>%s</td><td class=\"n\">%d min</td><td>%s</td><td>%s</td></tr>" % (
            escape(name), escape(when), escape(b.btype or "Booking"), b.minutes, "Cancelled" if b.cancelled else "Active", escape(where)))
    if not rows:
        return ""
    return ('<details class="visit-list"><summary>%s affected</summary><label for="%s">Search these visits</label>'
            '<input type="search" id="%s" data-filter-rows placeholder="Client, date, type or row">'
            '<table><tr><th>Client</th><th>Date and time</th><th>Type</th><th class="n">Length</th><th>Status</th><th>Export row</th></tr>%s</table></details>'
            % ("1 visit" if len(rows) == 1 else "%d visits" % len(rows), uid, uid, "".join(rows)))


def rich(st, issue, explanation, uid="v0", show_text=True):
    """Detail plus effect on pay, what to do and the affected visits, as escaped HTML."""
    effect, todo = guidance(issue.item)
    text = explanation.split(" Visits: ")[0] if issue.refs else explanation
    return ("%s<p><em>Effect on pay:</em> %s</p><p><em>What to do:</em> %s</p>%s" %
            (("<p>%s</p>" % escape(text)) if show_text else "", escape(effect), escape(todo), visits_html(st, issue.refs, uid) if issue.refs else ""))


def explain(st, key, issue):
    """Office wording for the other location checks that accompany a skipped stop."""
    if issue.item == "legs with unknown distance" and st.plan and key in st.plan.miles:
        book = getattr(st.plan, "book", None)
        missing = [leg for (carer, _), day in book.days.items() if carer == key
                   for leg in day.legs if leg.miles is None
                   and (st.inp.settings.pay_home_legs or not leg.home)] if book else []
        n = len(missing) if book else st.plan.miles[key].unknown_legs
        impact = ("Rules mileage is unavailable." if key in st.inp.rules_unknown else
                  "Check whether the missing distance affects a payable journey.")
        missing_label = "1 journey has" if n == 1 else f"{n} journeys have"
        return "Missing journey distances", f"{missing_label} no distance. {impact} Open the carer’s day and check the route."
    if issue.item == "conflicting duplicate BookingIds":
        return ("Different versions of the same booking",
                f"Bookings with conflicting details: {st.inp.conflicts}. The last imported version was used. "
                "Check the original exports and confirm which version is correct.")
    explanations = {
        "carer not matched to an API carer": ("Carer record not found", "Check the carer’s name against CareLineLive. Travel to and from home could not be measured."),
        "carer matches several API carers": ("More than one matching carer", "Confirm the correct carer record before checking travel to and from home."),
        "carer has no home coordinate": ("Missing home location", "Check the carer’s saved home pin if home journeys need to be measured."),
        "routing unavailable": ("Road distances unavailable", "Check the local road map service and run the calculation again before relying on route estimates."),
        "journeys not measured": ("Journeys between visits are not measured", issue.detail),
        "mileage unknown": ("Mileage could not be worked out", issue.detail),
        "rate not set": ("Rate not set", issue.detail),
        "no rate": ("No hourly rate", issue.detail),
        "rules mileage not calculated": ("Route comparison unavailable", "Check that local maps and booking locations are available and routing is enabled, then run the calculation again."),
    }
    return explanations.get(issue.item, (issue.item, issue.detail))
