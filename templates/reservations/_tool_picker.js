// Scoped to the open modal. Keep the selection across searches and date changes.
const tools = new Map();
const search = form.querySelector('#new-reservation-search');
const results = form.querySelector('#new-reservation-results');
const selected = form.querySelector('#reserve-selected');
const count = form.querySelector('#reserve-count');
const message = form.querySelector('#reserve-scan-message');
const error = form.querySelector('#reserve-error');
const submit = form.querySelector('[type="submit"]');
const browse = form.querySelector('#reserve-browse');
let saving = false;
let ready = false;
let scanning = 0;
let revision = 0;
let checkTimer;
let searchTimer;
let queryId = 0;

function post(url, body) {
  return fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json',
               'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]').content },
    body: JSON.stringify(body),
  });
}

function selection() {
  const stamp = value => value.replace('T', ' ') + (value.length === 16 ? ':00' : '');
  return { asset_ids: [...tools.keys()], start_at: stamp(form.start_at.value), end_at: stamp(form.end_at.value) };
}

function updateSubmit() {
  submit.disabled = saving || scanning > 0 || !ready || !!search.value.trim();
}

function showAvailability(conflicts) {
  ready = conflicts.length === 0;
  const blocked = [...tools].filter(([id]) => conflicts.includes(id)).map(([, tool]) => tool);
  count.textContent = tools.size - blocked.length + ' of ' + tools.size + ' available';
  error.textContent = ready ? '' : 'Conflict with ' +
    blocked.slice(0, 2).map(tool => tool.name + ' (' + tool.asset_id + ')').join(', ') +
    (blocked.length > 2 ? ' and ' + (blocked.length - 2) + ' more' : '') + '. Change dates or remove these tools.';
  if (blocked.length) blocked[0].badge.closest('li').scrollIntoView({block: 'nearest'});
  for (const [id, tool] of tools) {
    const conflict = conflicts.includes(id);
    tool.badge.textContent = conflict ? 'Conflict' : 'Available';
    tool.badge.className = 'record-table-status ' +
      (conflict ? 'record-table-status-error' : 'record-table-status-success');
  }
  updateSubmit();
}

function checkWindow() {
  const version = ++revision;
  count.textContent = tools.size + (tools.size === 1 ? ' tool selected' : ' tools selected');
  clearTimeout(checkTimer);
  ready = false;
  updateSubmit();
  error.textContent = '';
  const valid = form.start_at.value && form.end_at.value;
  const ordered = form.start_at.value < form.end_at.value;
  if (valid && !ordered) error.textContent = 'End must be after start.';
  for (const tool of tools.values()) {
    tool.badge.className = 'record-table-status';
    tool.badge.textContent = valid && ordered ? 'Checking…' : 'Select dates';
  }
  if (!tools.size || !valid || !ordered) return;
  checkTimer = setTimeout(async () => {
    if (!form.isConnected) return;
    try {
      const res = await post('/api/v1/reservations/availability', selection());
      const data = await res.json();
      if (version !== revision) return;
      if (!res.ok) throw new Error('Availability unavailable');
      showAvailability(data.conflicts);
    } catch {
      if (version !== revision) return;
      for (const tool of tools.values()) tool.badge.textContent = 'Unchecked';
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.className = 'btn btn-xs btn-outline';
      retry.textContent = 'Retry';
      retry.onclick = checkWindow;
      error.replaceChildren('Availability check failed. ', retry);
    }
  }, 250);
}

function renderTools() {
  selected.replaceChildren();
  if (!tools.size) {
    const empty = document.createElement('li');
    empty.className = 'flex h-full items-center justify-center text-sm table-secondary';
    empty.textContent = 'Scan or browse to add tools here.';
    selected.append(empty);
  }
  for (const [id, tool] of tools) {
    const row = document.createElement('li');
    row.className = 'flex items-center gap-2 border-b border-base-200 text-sm';
    const name = document.createElement('span');
    name.className = 'flex-1 min-w-0 truncate';
    name.textContent = tool.name + ' · ' + tool.asset_id;
    name.title = name.textContent;
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'btn btn-ghost btn-xs';
    remove.textContent = 'Remove';
    remove.setAttribute('aria-label', 'Remove ' + name.textContent);
    remove.onclick = () => {
      tools.delete(id);
      message.textContent = '';
      results.replaceChildren();
      renderTools();
      search.focus();
    };
    row.append(name, tool.badge, remove);
    selected.append(row);
  }
  checkWindow();
}

function addTool(asset) {
  if (tools.has(asset.id)) {
    message.textContent = asset.name + ' is already selected.';
    return;
  }
  if (tools.size >= 100) {
    message.textContent = 'Up to 100 tools per reservation.';
    return;
  }
  tools.set(asset.id, { ...asset, badge: document.createElement('span') });
  message.textContent = 'Added ' + asset.name + ' · ' + asset.asset_id;
  renderTools();
  selected.scrollTop = selected.scrollHeight;
}

const picker = form.querySelector('#reserve-picker');
const popup = form.querySelector('#reserve-tool-popup');
const resultsMessage = form.querySelector('#reserve-results-message');

function closePicker() {
  clearTimeout(searchTimer);
  queryId++;
  popup.classList.add('hidden');
  browse.setAttribute('aria-expanded', 'false');
  results.replaceChildren();
}

function openPicker() {
  // Fit the list inside the scrollable modal, even on short laptop screens.
  const box = form.closest('.modal-box').getBoundingClientRect();
  const field = picker.getBoundingClientRect();
  const below = box.bottom - field.bottom;
  const above = field.top - box.top;
  const up = below < 220 && above > below;
  popup.style.top = up ? 'auto' : 'calc(100% + .25rem)';
  popup.style.bottom = up ? 'calc(100% + .25rem)' : 'auto';
  popup.style.maxHeight = Math.max(0, Math.min(240, (up ? above : below) - 12)) + 'px';
  popup.classList.remove('hidden');
  browse.setAttribute('aria-expanded', 'true');
  popup.scrollTop = 0;
}

picker.addEventListener('keydown', event => {
  if (event.key === 'Escape' && !popup.classList.contains('hidden')) {
    event.preventDefault();
    event.stopPropagation();
    closePicker();
    search.value = '';
    updateSubmit();
    search.focus();
  } else if (event.key === 'ArrowDown' && !results.contains(event.target)) {
    results.querySelector('button:enabled')?.focus();
  }
});
form.closest('.modal').addEventListener('pointerdown', event => {
  if (!picker.contains(event.target)) closePicker();
});
picker.addEventListener('focusout', event => {
  if (event.relatedTarget && !picker.contains(event.relatedTarget)) closePicker();
});

async function findTools(q, scan) {
  const current = ++queryId;
  results.replaceChildren();
  const feedback = scan ? message : resultsMessage;
  feedback.textContent = scan ? 'Reading scan…' : 'Searching…';
  if (!scan) openPicker();
  if (scan) scanning++;
  updateSubmit();
  try {
    const res = await fetch('/api/v1/reservations/browse-assets?' +
      new URLSearchParams({ q, scan: scan ? '1' : '0' }));
    const data = await res.json();
    if (!form.isConnected || (!scan && current !== queryId)) return;
    if (!res.ok) {
      feedback.textContent = data.error || 'Could not load tools.';
      return;
    }
    if (scan) {
      if (data.assets.length === 1) addTool(data.assets[0]);
      else message.textContent = data.assets.length ? 'Multiple matches. Search by name to select the tool.' : 'No reservable tool matches this scan.';
      return;
    }
    feedback.textContent = data.assets.length ? '' : 'No matching tools.';
    for (const asset of data.assets) {
      const item = document.createElement('li');
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'btn btn-ghost btn-sm w-full justify-start text-left';
      button.disabled = tools.has(asset.id);
      button.textContent = (button.disabled ? 'Selected · ' : '+ ') + asset.name + ' · ' + asset.asset_id;
      button.onclick = () => {
        search.value = '';
        closePicker();
        addTool(asset);
        search.focus();
      };
      item.append(button);
      results.append(item);
    }
  } catch {
    if (scan || current === queryId) feedback.textContent = 'Search failed. Try again.';
  } finally {
    if (scan) scanning--;
    updateSubmit();
  }
}

form.start_at.oninput = form.end_at.oninput = checkWindow;
search.oninput = () => {
  closePicker();
  message.textContent = '';
  updateSubmit();
  if (search.value.trim()) searchTimer = setTimeout(() => findTools(search.value.trim(), false), 250);
};
search.onkeydown = event => {
  if (event.key !== 'Enter') return;
  event.preventDefault();
  clearTimeout(searchTimer);
  const code = search.value.trim();
  if (!code) return;
  closePicker();
  search.value = '';
  findTools(code, true);
};
browse.onclick = () => {
  clearTimeout(searchTimer);
  if (!popup.classList.contains('hidden')) {
    closePicker();
    search.value = '';
    updateSubmit();
  } else {
    findTools(search.value.trim(), false);
  }
};

{% if asset %}
addTool({ id: {{ asset.id|tojson }}, name: {{ asset.name|tojson }}, asset_id: {{ asset.asset_id|tojson }} });
{% else %}
renderTools();
{% endif %}
