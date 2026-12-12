const table = document.querySelector('table[data-sortable]');
if (table) {
  const body = table.tBodies[0];
  const headers = table.querySelectorAll('th[data-sort]');
  const collator = new Intl.Collator('en', { numeric: true, sensitivity: 'base' });
  headers.forEach((header, index) => {
    header.querySelector('button').addEventListener('click', () => {
      const ascending = header.getAttribute('aria-sort') !== 'ascending';
      headers.forEach(h => h.removeAttribute('aria-sort'));
      header.setAttribute('aria-sort', ascending ? 'ascending' : 'descending');
      const value = row => row.cells[index].dataset.v;
      Array.from(body.rows).sort((a, b) => {
        const order = header.classList.contains('n')
          ? Number(value(a)) - Number(value(b))
          : collator.compare(value(a), value(b));
        return ascending ? order : -order;
      }).forEach(row => body.appendChild(row));
    });
  });
  body.addEventListener('click', event => {
    const row = event.target.closest('tr[data-href]');
    if (row && !event.target.closest('a')) location.href = row.dataset.href;
  });
  const search = document.querySelector('#search');
  const flagged = document.querySelector('#flagged');
  function filter() {
    const term = search.value.trim().toLowerCase();
    let visible = 0;
    for (const row of body.rows) {
      const match = [0, 1].some(i => (row.cells[i].dataset.v || '').toLowerCase().includes(term));
      row.hidden = !match || (flagged.checked && !row.matches('.bad, .warn'));
      if (!row.hidden) visible++;
    }
    document.querySelector('#count').textContent = visible + ' of ' + body.rows.length + ' carers';
  }
  search.addEventListener('input', filter);
  flagged.addEventListener('change', filter);
  filter();
}

const dayPicker = document.querySelector('#jump-day');
if (dayPicker) {
  const showDay = () => {
    const target = document.getElementById(location.hash.slice(1));
    const day = target?.closest('.workday');
    if (!day) return;
    day.open = true;
    target.scrollIntoView({block: 'start'});
    dayPicker.value = day.id;
  };
  dayPicker.addEventListener('change', () => {
    if (dayPicker.value) {
      location.hash = dayPicker.value;
      showDay();
    }
  });
  window.addEventListener('hashchange', showDay);
  showDay();
}

// Navigation drawer on phones. Without JavaScript the sidebar stays a plain list at the top of the page (the `js` class
// is what turns it into an overlay). Esc closes it, focus moves into it on open and back to the menu button on close.
document.documentElement.classList.add('js');
const menuButton = document.querySelector('.menu-btn');
const sidebar = document.querySelector('#sidebar');
if (menuButton && sidebar) {
  menuButton.hidden = false;
  const scrim = document.createElement('div');
  scrim.className = 'scrim';
  scrim.hidden = true;
  document.body.appendChild(scrim);
  const phone = window.matchMedia('(max-width: 767px)');
  const focusable = () => Array.from(sidebar.querySelectorAll('a[href], button:not([disabled])'));
  const setOpen = open => {
    sidebar.classList.toggle('open', open);
    scrim.hidden = !open;
    menuButton.setAttribute('aria-expanded', String(open));
    menuButton.setAttribute('aria-label', open ? 'Close menu' : 'Open menu');
    if (open) {
      sidebar.setAttribute('role', 'dialog');
      sidebar.setAttribute('aria-modal', 'true');
      (sidebar.querySelector('a[aria-current]') || focusable()[0]).focus();
    } else {
      sidebar.removeAttribute('role');
      sidebar.removeAttribute('aria-modal');
    }
  };
  const isOpen = () => sidebar.classList.contains('open');
  menuButton.addEventListener('click', () => setOpen(!isOpen()));
  scrim.addEventListener('click', () => { setOpen(false); menuButton.focus(); });
  sidebar.addEventListener('click', event => { if (event.target.closest('a') && phone.matches) setOpen(false); });
  document.addEventListener('keydown', event => {
    if (!isOpen()) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      setOpen(false);
      menuButton.focus();
    } else if (event.key === 'Tab') {   // keep Tab inside the open drawer
      const items = focusable();
      const first = items[0], last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }
  });
  const widen = () => { if (!phone.matches && isOpen()) setOpen(false); };
  if (phone.addEventListener) phone.addEventListener('change', widen); else phone.addListener(widen);
}

const schedule = document.querySelector('.schedule');
if (schedule) {
  const panel = schedule.closest('.roster-panel');
  const start = Number(schedule.dataset.start);
  const span = Number(schedule.dataset.end) - start;
  const zoom = panel.querySelectorAll('[data-zoom]');
  const blocks = schedule.querySelectorAll('.visit-block');
  const detail = panel.querySelector('.selection');
  function resize(hour) {
    schedule.style.setProperty('--hour', hour + 'px');
    schedule.style.setProperty('--track', span * hour + 'px');
    schedule.querySelectorAll('[data-minute]').forEach(item => {
      const {minute, duration, lane} = item.dataset;
      item.style.left = (Number(minute) / 60 - start) * hour + 'px';
      if (duration) item.style.width = Number(duration) / 60 * hour + 'px';
      if (lane !== undefined) item.style.top = (Number(lane) * 44 + (duration ? 4 : 14)) + 'px';
    });
    zoom.forEach(button => button.setAttribute('aria-pressed', Number(button.dataset.zoom) === hour));
    const selected = schedule.querySelector('.visit-block[aria-current]');
    const focusTime = selected ? Number(selected.dataset.minute) / 60 - 0.5
      : Math.min(6.5, Number(blocks[0].dataset.minute) / 60 - 0.5);
    schedule.scrollLeft = Math.max(0, focusTime - start) * hour;
  }
  panel.hidden = false;
  schedule.querySelectorAll('[data-rows]').forEach(track => {
    track.style.height = Number(track.dataset.rows) * 44 + 'px';
  });
  zoom.forEach(button => button.addEventListener('click', () => resize(Number(button.dataset.zoom))));
  resize(96);
  blocks.forEach(block => {
    block.addEventListener('click', event => {
      if (event.detail === 0 || event.detail > 1 || event.metaKey || event.ctrlKey) return;
      event.preventDefault();
      blocks.forEach(other => other.removeAttribute('aria-current'));
      block.setAttribute('aria-current', 'true');
      const link = document.createElement('a');
      link.href = block.hash;
      link.textContent = 'Open visit →';
      detail.replaceChildren(document.createTextNode(block.title), link);
    });
  });
}

const period = document.querySelector('#period');
if (period) {
  const startBox = document.querySelector('#period_start'), endBox = document.querySelector('#period_end');
  const iso = (y, m, d) => String(y).padStart(4, '0') + '-' + String(m).padStart(2, '0') + '-' + String(d).padStart(2, '0');
  const show = () => {
    const format = v => v ? new Date(v + 'T00:00:00').toLocaleDateString('en-GB', {day:'numeric',month:'short',year:'numeric'}) : '';
    document.querySelector('#period-range').textContent = startBox.value && endBox.value ? format(startBox.value) + ' – ' + format(endBox.value) : '';
  };
  period.addEventListener('input', () => {
    const [year, month] = period.value.split('-').map(Number);
    if (!year || !month) return;
    const prev = month === 1 ? [year - 1, 12] : [year, month - 1];
    startBox.value = iso(prev[0], prev[1], 24);
    endBox.value = iso(year, month, 23);
    show();
  });
  startBox.addEventListener('input', show);
  endBox.addEventListener('input', show);
}
const missingSearch = document.querySelector('#unassigned-search');
if (missingSearch) {
  const status = document.querySelector('#unassigned-status');
  const visits = document.querySelectorAll('.unassigned .review-visit');
  function filterMissing() {
    const term = missingSearch.value.trim().toLowerCase();
    let count = 0;
    for (const visit of visits) {
      visit.hidden = (status.value !== 'all' && visit.dataset.status !== status.value)
        || !visit.textContent.toLowerCase().includes(term);
      if (!visit.hidden) count++;
    }
    document.querySelector('#unassigned-count').textContent = count + ' of ' + visits.length + ' bookings';
  }
  missingSearch.addEventListener('input', filterMissing);
  status.addEventListener('change', filterMissing);
  filterMissing();
}

document.querySelectorAll('input[data-filter-rows]').forEach(input => {
  input.addEventListener('input', () => {
    const term = input.value.trim().toLowerCase();
    const table = input.parentElement.querySelector('table');
    if (!table) return;
    Array.from(table.rows).slice(1).forEach(row => { row.hidden = !row.textContent.toLowerCase().includes(term); });
  });
});

// Rate entry: Enter moves to the next rate box (Shift+Enter the previous), Arrow Up/Down move between rows.
// Without this script the forms still submit with their button.
document.querySelectorAll('form[data-rate-form]').forEach(form => {
  const rates = Array.from(form.querySelectorAll('input[data-nav="rate"]'));
  const adds = Array.from(form.querySelectorAll('input[data-nav="add"]'));
  const after = form.querySelector('input[data-nav="after"]');
  const go = (el) => { if (el) { el.focus(); if (el.select) el.select(); } };
  const chain = [rates, adds];
  chain.forEach(list => list.forEach((input, i) => {
    input.addEventListener('keydown', event => {
      if (event.isComposing) return;
      const key = event.key;
      if (key === 'Enter') {
        event.preventDefault();
        go(event.shiftKey ? list[i - 1] : (list[i + 1] || after));
      } else if ((key === 'ArrowDown' || key === 'ArrowUp') && list === rates) {
        event.preventDefault();
        go(rates[i + (key === 'ArrowDown' ? 1 : -1)]);
      }
    });
  }));
});

// Review page: filter items by type and carer; hide empty cards.
const reviewType = document.querySelector('#review-type');
const reviewCarer = document.querySelector('#review-carer');
if (reviewType && reviewCarer) {
  const apply = () => {
    const type = reviewType.value, term = reviewCarer.value.trim().toLowerCase();
    document.querySelectorAll('.carer-card').forEach(card => {
      const nameOk = !term || (card.dataset.carer || '').includes(term);
      let shown = 0;
      card.querySelectorAll('details.item[data-type]').forEach(item => {
        const ok = nameOk && (!type || item.dataset.type === type);
        item.hidden = !ok;
        if (ok) shown++;
      });
      card.hidden = !nameOk || (card.querySelector('details.item[data-type]') !== null && shown === 0);
    });
  };
  reviewType.addEventListener('change', apply);
  reviewCarer.addEventListener('input', apply);
}
