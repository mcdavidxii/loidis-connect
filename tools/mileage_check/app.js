'use strict';
const $ = (id) => document.getElementById(id);
let localResult = null;
let googleEnabled = false;
let localRevision = 0;
let publicRevision = 0;
const selectedClients = { origin: null, destination: null };
const number = (value) => new Intl.NumberFormat('en-GB', { maximumFractionDigits: 2 }).format(value);
const difference = (value) => `${value > 0 ? '+' : value < 0 ? '−' : ''}${number(Math.abs(value))} miles`;
function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}
function showError(scope, message = '') {
  const node = $(`${scope}-error`);
  node.textContent = message;
  node.hidden = !message;
}
async function request(path, payload) {
  const response = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload), cache: 'no-store' });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'The route could not be calculated. Check your locations and try again.');
  return result;
}
function routeCard(title, route, reference) {
  const card = element('div', 'route-card');
  card.append(element('h4', '', title));
  if (!route) { card.append(element('p', 'route-meta', 'No route available.')); return card; }
  const miles = element('div', 'miles', number(route.miles));
  miles.append(element('small', '', 'miles'));
  card.append(miles, element('p', 'route-meta', `${number(route.minutes)} minutes estimated`));
  if (reference !== null) {
    card.append(element('p', 'difference', `${difference(route.miles - reference)} vs CareLineLive`));
  }
  return card;
}
function appendPlaces(container, places) {
  if (!places) return;
  const locations = element('div', 'locations');
  for (const key of ['origin', 'destination']) {
    const place = places[key];
    if (place) locations.append(element('p', 'place', `${key === 'origin' ? 'Origin' : 'Destination'}: ${place.match || 'Matched location'} · ${place.coordinates || ''}`));
  }
  container.append(locations);
}
function renderLocal() {
  const container = $('local-results');
  container.replaceChildren();
  if (!localResult) return;
  const input = $('recorded-miles');
  const reference = input.value.trim() !== '' && input.validity.valid ? Number(input.value) : null;
  container.append(element('h3', '', 'Mileage comparison'));
  const grid = element('div', 'route-grid');
  grid.append(routeCard('Address pins', localResult.saved, reference));
  if (localResult.alternateRequested) grid.append(routeCard('Alternate pins', localResult.alternate, reference));
  container.append(grid);
  if (localResult.saved && localResult.alternate) {
    container.append(element('p', 'notice', `${difference(localResult.alternate.miles - localResult.saved.miles)} using alternate pins`));
  }
  appendPlaces(container, localResult.places);
  if (localResult.notice) container.append(element('p', 'notice', localResult.notice));
}
$('local-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  showError('local');
  localResult = null;
  renderLocal();
  const button = $('local-submit');
  button.disabled = true;
  button.textContent = 'Calculating…';
  const payload = {};
  const revision = ++localRevision;
  for (const key of ['origin', 'destination', 'originPin', 'destinationPin']) {
    const value = $('local-form').elements.namedItem(key).value.trim();
    if (value) payload[key] = value;
  }
  for (const key of ['origin', 'destination']) {
    if (selectedClients[key]) payload[`${key}ClientId`] = selectedClients[key];
  }
  try {
    const result = await request('/api/local/compare', payload);
    if (revision === localRevision) {
      localResult = { ...result, alternateRequested: Boolean(payload.originPin || payload.destinationPin) };
      renderLocal();
    }
  }
  catch (error) { if (revision === localRevision) showError('local', error.message || 'The local route service is unavailable.'); }
  finally { button.disabled = false; button.textContent = 'Compare mileage →'; }
});
$('recorded-miles').addEventListener('input', renderLocal);
for (const id of ['local-origin', 'local-destination', 'local-origin-pin', 'local-destination-pin']) {
  $(id).addEventListener('input', () => { localRevision++; localResult = null; renderLocal(); showError('local'); });
}
function setupClientPicker(key) {
  const input = $(`local-${key}`);
  const list = $(`${key}-clients`);
  const status = $(`${key}-client-status`);
  let clients = [];
  let active = -1;
  let revision = 0;
  let timer;
  function close() {
    clearTimeout(timer);
    revision++;
    list.hidden = true;
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
    active = -1;
  }
  function activate(index) {
    active = index;
    Array.from(list.children).forEach((option, i) => option.setAttribute('aria-selected', String(i === active)));
    input.setAttribute('aria-activedescendant', `${key}-client-${active}`);
    list.children[active]?.scrollIntoView({ block: 'nearest' });
  }
  function choose(index) {
    const client = clients[index];
    if (!client) return;
    input.value = client.label;
    selectedClients[key] = client.id;
    localRevision++;
    localResult = null;
    renderLocal();
    showError('local');
    close();
    status.textContent = 'Client selected. The saved pin will be used.';
  }
  function search() {
    if (selectedClients[key]) return;
    close();
    clients = [];
    list.replaceChildren();
    status.textContent = '';
    const query = input.value.trim();
    if (query.length < 2) return;
    const current = revision;
    timer = setTimeout(async () => {
      try {
        const result = await request('/api/local/clients', { query });
        if (current !== revision || document.activeElement !== input) return;
        clients = Array.isArray(result.clients) ? result.clients.filter((client) => typeof client.id === 'string' && typeof client.label === 'string').slice(0, 8) : [];
        list.replaceChildren();
        clients.forEach((client, index) => {
          const option = element('li', 'client-option');
          option.id = `${key}-client-${index}`;
          option.setAttribute('role', 'option');
          option.setAttribute('aria-selected', 'false');
          option.append(element('span', 'client-label', client.label));
          if (typeof client.detail === 'string' && client.detail) option.append(element('span', 'client-detail', client.detail));
          option.addEventListener('pointerdown', (event) => event.preventDefault());
          option.addEventListener('click', () => choose(index));
          list.append(option);
        });
        list.hidden = clients.length === 0;
        input.setAttribute('aria-expanded', String(clients.length > 0));
        status.textContent = clients.length ? `${clients.length} client suggestion${clients.length === 1 ? '' : 's'} available.` : 'No matching clients with saved pins. You can still enter a location manually.';
      } catch {
        if (current === revision) status.textContent = 'Client search is unavailable. You can still enter a location manually.';
      }
    }, 250);
  }
  input.addEventListener('input', () => { selectedClients[key] = null; search(); });
  input.addEventListener('focus', search);
  input.addEventListener('blur', close);
  input.addEventListener('keydown', (event) => {
    if (event.isComposing) return;
    if (event.key === 'Escape') { close(); if (!selectedClients[key]) status.textContent = ''; return; }
    if (clients.length && !selectedClients[key] && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
      event.preventDefault();
      list.hidden = false;
      input.setAttribute('aria-expanded', 'true');
      activate(event.key === 'ArrowDown' ? (active + 1) % clients.length : (active <= 0 ? clients.length - 1 : active - 1));
    } else if (event.key === 'Enter') {
      if (!list.hidden && active >= 0) { event.preventDefault(); choose(active); }
      else close();
    }
  });
}
setupClientPicker('origin');
setupClientPicker('destination');
for (const id of ['public-origin', 'public-destination', 'public-origin-pin', 'public-destination-pin']) {
  $(id).addEventListener('input', () => { publicRevision++; $('public-results').replaceChildren(); showError('public'); });
}
function publicAddresses() {
  return { origin: $('public-origin').value.trim(), destination: $('public-destination').value.trim() };
}
async function openPublicRoute(usePins) {
  showError('public');
  if (!$('public-form').reportValidity()) return;
  const addresses = publicAddresses();
  const origin = usePins ? $('public-origin-pin').value.trim() || addresses.origin : addresses.origin;
  const destination = usePins ? $('public-destination-pin').value.trim() || addresses.destination : addresses.destination;
  if (usePins && !$('public-origin-pin').value.trim() && !$('public-destination-pin').value.trim()) {
    showError('public', 'Enter at least one public pin to open a pin route.'); return;
  }
  const container = $('public-results');
  const revision = ++publicRevision;
  container.replaceChildren();
  try {
    const result = await request('/api/public/link', { origin, destination });
    if (revision !== publicRevision) return;
    const url = new URL(result.url);
    if (url.origin !== 'https://www.google.com' || url.pathname !== '/maps/dir/' || url.searchParams.get('origin') !== origin || url.searchParams.get('destination') !== destination) throw new Error('The route link could not be verified.');
    const link = element('a', 'route-link', `Continue to Google Maps: ${usePins ? 'pin' : 'address'} route ↗`);
    link.href = url.href;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.referrerPolicy = 'no-referrer';
    container.append(link, element('p', 'hint', 'The public locations have been checked. Continue to send them to Google Maps.'));
  } catch (error) { if (revision === publicRevision) showError('public', error.message || 'The public route could not be checked.'); }
}
$('public-form').addEventListener('submit', (event) => { event.preventDefault(); openPublicRoute(false); });
$('open-pins').addEventListener('click', () => openPublicRoute(true));
$('public-compare').addEventListener('click', async () => {
  if (!googleEnabled || !$('public-form').reportValidity()) return;
  showError('public');
  const button = $('public-compare');
  const container = $('public-results');
  const revision = ++publicRevision;
  container.replaceChildren();
  button.disabled = true;
  button.textContent = 'Comparing…';
  try {
    const payload = publicAddresses();
    for (const key of ['origin', 'destination']) {
      const pin = $(`public-${key}-pin`).value.trim();
      if (pin) payload[`${key}Pin`] = pin;
    }
    const result = await request('/api/public/compare', payload);
    if (revision !== publicRevision) return;
    if (!$('public-origin-pin').value.trim()) $('public-origin-pin').value = result.places?.origin?.coordinates || '';
    if (!$('public-destination-pin').value.trim()) $('public-destination-pin').value = result.places?.destination?.coordinates || '';
    container.append(element('h3', '', 'Google Maps route comparison'));
    const grid = element('div', 'route-grid');
    grid.append(routeCard('Address route', result.addressRoute, null), routeCard('Pin route', result.pinRoute, null));
    container.append(grid);
    appendPlaces(container, result.places);
  } catch (error) { if (revision === publicRevision) showError('public', error.message || 'The Google comparison is unavailable.'); }
  finally { button.disabled = false; button.textContent = 'Compare with Google'; }
});
fetch('/api/config', { cache: 'no-store' }).then((response) => {
  if (!response.ok) throw new Error('Configuration unavailable');
  return response.json();
}).then((config) => {
  googleEnabled = config.googleEnabled === true;
  $('public-compare').hidden = !googleEnabled;
  $('google-status').textContent = googleEnabled ? 'Compare with Google sends the public addresses and any public pins above to Google.' : 'Open public routes in Google Maps, or enable the optional API comparison at launch.';
}).catch(() => { $('google-status').textContent = 'Google API comparison is unavailable. You can still open public routes in Google Maps.'; });

// Hash navigation keeps the private and public forms in separate views.
function showView() {
  const view = window.location.hash === '#public' ? 'public' : 'local';
  $('local-view').hidden = view !== 'local';
  $('public-view').hidden = view !== 'public';
  document.querySelectorAll('.sidebar nav a').forEach((link) => {
    if (link.hash === `#${view}`) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
}
window.addEventListener('hashchange', showView);
showView();
