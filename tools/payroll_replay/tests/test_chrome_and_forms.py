"""Shared page chrome, CSP-safe assets, and forms that never lose what was typed. Synthetic data only."""
import re

from test_upload_phase_b import post, code  # noqa: F401
from test_upload_run import call, desk, files, upload  # noqa: F401
from upload_helpers import multipart

PAGES = ('/', '/final', '/validate', '/settings', '/export', '/review', '/carers', '/proposals', '/suggestions',
         '/mileage', '/travel', '/adjustments', '/upload')


def sidebar_of(page):
    return re.search(r'<aside class="sidebar".*?</aside>', page, re.S)[0]


def test_every_page_renders_the_sidebar_with_icons(desk):
    upload(desk, files())
    carer = code(desk, 'Test Carer A')
    for path in PAGES + ('/carer/' + carer,):
        status, page, _ = call(desk, 'GET', path)
        assert status == 200, path
        side = sidebar_of(page)
        assert side.count('<svg') >= 13, path                              # 8 steps + 5 tools (+ switch, ticks)
        assert 'aria-hidden="true"' in side and 'Memory-only session' in side
        assert 'href="http://localhost:3000/" target="_blank"' in side      # Rota opens in a new tab
        for label in ('Upload exports', 'Check files', 'Settings and rates', 'Calculate', 'Review carers', 'Approve corrections',
                      'Final review', 'Export', 'Carers', 'Shared journeys', 'Mileage', 'Adjustments', 'Travel time'):
            assert label in side, (path, label)
        assert 'class="topbar"' in page and 'Draft · nothing is paid' in page and 'class="head"' in page


def test_step_pages_show_their_step_and_back_next(desk):
    upload(desk, files())
    for path, step in (('/review', 5), ('/settings', 3), ('/validate', 2), ('/final', 7)):
        page = call(desk, 'GET', path)[1]
        assert 'Step %d of 8' % step in page and 'class="btn ghost"' in page
        assert re.search(r'<a class="nav current[^"]*" href="%s"' % path, page)


def test_no_external_urls_in_assets_and_no_inline_styles(desk):
    upload(desk, files())
    for path in PAGES:
        page = call(desk, 'GET', path)[1]
        assert not re.search(r'<(?:link|script|img)\b[^>]*\b(?:src|href)="https?:', page), path
        assert not re.search(r'<[a-z]+\b[^>]*\sstyle=', page), path      # the CSP forbids inline styles
        assert '<script>' not in page and ' onclick=' not in page
    css = call(desk, 'GET', '/static/app.css')[1]
    assert 'http' not in css and '@import' not in css and 'url(' not in css


def test_open_the_link_page_is_a_friendly_card():
    import http.client
    from test_upload_run import cli, ui
    import threading
    srv = ui.create_server(cli._parser().parse_args(['ui', '--port', '0']))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = http.client.HTTPConnection('127.0.0.1', srv.server_port)
        c.request('GET', '/', headers={'Host': '127.0.0.1:%d' % srv.server_port})
        r = c.getresponse()
        body = r.read().decode()
        assert r.status == 403 and 'plain-card' in body and 'link' in body and 'terminal' in body
        assert '/static/app.css' in body and 'Test Carer' not in body
    finally:
        srv.shutdown()
        srv.server_close()


RATE_FORM = {'mileage_rate': '0.55', 'waking_night_rate': '16.25', 'sleep_in_flat': '75', 'extra_mileage_rate': '0.45', 'on_call_per_day': '31'}


def test_failed_company_rate_save_keeps_every_value_and_focuses_the_field(desk):
    upload(desk, files())
    status, page, _ = post(desk, '/settings/rates', dict(RATE_FORM, changed_by=''))
    assert status == 400 and 'Nothing was saved' in page
    for name, value in RATE_FORM.items():
        assert re.search(r'name="%s" type="number"[^>]*value="%s"' % (name, re.escape(value)), page), name
    assert 'id="err-changed_by"' in page and "Enter your name in &#x27;Changed by&#x27;" in page
    assert re.search(r'name="changed_by"[^>]*aria-invalid="true"[^>]*autofocus', page)


def test_failed_carer_rate_save_keeps_typed_rates_and_new_carer(desk):
    upload(desk, files())
    ca = code(desk, 'Test Carer A')
    status, page, _ = post(desk, '/settings/carer-rates', {'rate_' + ca: '14.75', 'new_name': 'Sample Person Z', 'new_rate': '12.5', 'changed_by': ''})
    assert status == 400
    assert re.search(r'name="rate_%s"[^>]*value="14.75"' % ca, page)
    assert 'value="Sample Person Z"' in page and re.search(r'name="new_rate"[^>]*value="12.5"', page)
    assert 'id="err-changed_by"' in page
    # a bad rate: the message sits beside that rate and the field takes focus
    status, page, _ = post(desk, '/settings/carer-rates', {'rate_' + ca: 'abc', 'changed_by': 'Test Office'})
    assert status == 400 and 'id="err-rate_%s"' % ca in page
    assert re.search(r'name="rate_%s"[^>]*aria-invalid="true"[^>]*autofocus' % ca, page)
    assert re.search(r'name="rate_%s"[^>]*value="abc"' % ca, page)


def test_changed_by_is_required_in_the_browser_and_navigation_still_reaches_it(desk):
    upload(desk, files())
    page = call(desk, 'GET', '/settings')[1]
    assert len(re.findall(r'name="changed_by" maxlength="100" required data-nav="after"', page)) == 2
    js = call(desk, 'GET', '/static/app.js')[1]
    assert "list[i + 1] || after" in js          # Enter on the last rate box moves to "Changed by"
    # Enter inside "Changed by" is not intercepted, so the browser's required check runs on submit
    assert "after.addEventListener('keydown'" not in js


def test_the_name_is_remembered_and_prefilled(desk):
    upload(desk, files())
    assert 'name="changed_by"' in call(desk, 'GET', '/settings')[1]
    assert 'value="Reviewer One"' not in call(desk, 'GET', '/settings')[1]
    assert post(desk, '/settings/rates', dict(RATE_FORM, changed_by='Reviewer One'))[0] == 303
    page = call(desk, 'GET', '/settings')[1]
    assert len(re.findall(r'name="changed_by"[^>]*value="Reviewer One"', page)) == 2
    assert 'name="approved_by" maxlength="300" required value="Reviewer One"' in page            # leave form
    assert 'value="Reviewer One"' in call(desk, 'GET', '/adjustments')[1]
    # and the other way: the checked-by name flows to the rate forms
    desk.state.reviewer = ''
    from payroll_replay import finalise
    iid = finalise.item_id(*finalise.classify(desk.state)['warnings'][0])
    assert post(desk, '/review/check', {'id': iid, 'action': 'check', 'reviewer': 'Reviewer Two'})[0] == 303
    assert re.search(r'name="changed_by"[^>]*value="Reviewer Two"', call(desk, 'GET', '/settings')[1])


def test_failed_adjustment_keeps_values_and_flags_the_field(desk):
    upload(desk, files())
    ca = code(desk, 'Test Carer A')
    status, page, _ = post(desk, '/adjust/hours_adjustments', {'carer': ca, 'date': '2026-11-02', 'minutes': 'ten', 'reason': 'Synthetic reason', 'approved_by': 'Test Office'})
    assert status == 400 and 'id="err-minutes"' in page
    assert 'value="ten"' in page and 'value="Synthetic reason"' in page and 'value="Test Office"' in page
    assert re.search(r'name="minutes"[^>]*aria-invalid="true"[^>]*autofocus', page)
    assert re.search(r'<option value="%s" selected>' % ca, page)


def test_failed_entry_keeps_values(desk):
    upload(desk, files())
    ca = code(desk, 'Test Carer A')
    status, page, _ = post(desk, '/entry/rota_paid', {'carer': ca, 'shifts': '4', 'hours_per_shift': 'x', 'hourly_rate': '11.5', 'on_call_days': '2'})
    assert status == 400 and 'id="err-hours_per_shift"' in page
    assert re.search(r'name="shifts"[^>]*value="4"', page) and re.search(r'name="hourly_rate"[^>]*value="11.5"', page)


def test_failed_check_names_the_field(desk):
    upload(desk, files())
    from payroll_replay import finalise
    iid = finalise.item_id(*finalise.classify(desk.state)['warnings'][0])
    status, page, _ = post(desk, '/review/check', {'id': iid, 'action': 'check', 'reviewer': ''})
    assert status == 400 and 'id="err-reviewer"' in page and 'autofocus' in page


def test_failed_upload_keeps_typed_text_and_shows_the_error_beside_the_field(desk):
    fields = {'csrf': desk.csrf, 'period_start': '2026-10-25', 'period_end': '2026-11-24', 'period_by': 'Reviewer One', 'mileage_rate': '0.61'}
    body = multipart([], fields, 'b1')
    status, page, _ = call(desk, 'POST', '/upload', body, 'multipart/form-data; boundary=b1')
    assert status == 400
    assert 'value="2026-10-25"' in page and 'value="2026-11-24"' in page and 'value="Reviewer One"' in page
    assert re.search(r'name="mileage_rate"[^>]*value="0.61"', page)
    assert 'role="alert"' in page and 'autofocus' in page
