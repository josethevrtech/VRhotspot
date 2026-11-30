(function addDeveloperHubLogcat() {
  'use strict';

  const SNAPSHOT_ENDPOINT = '/v1/devbridge/adb/logcat';
  const CRASHES_ENDPOINT = '/v1/devbridge/adb/logcat/crashes';
  const CLEAR_ENDPOINT = '/v1/devbridge/adb/logcat/clear';
  const POLL_MS = 2000;
  const VIEW_LIMIT = 2000;
  const PACKAGE_RE = /^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+$/;
  const EMPTY_SERIALS = new Set(['', '--', 'no device selected', 'no headset selected']);
  const GRID_SELECTOR = '#devhubWorkspace .devhub-workspace-panel[data-view="diagnostics"] .devhub-workspace-grid';

  // Nothing is collected until the user presses Start or Snapshot.
  const state = {
    live: false,
    loading: false,
    timer: null,
    serial: '',
    cursor: null,
    seenAtCursor: new Set(),
    entries: [],
    mode: 'logs',
  };
  let selectedObserver = null;

  function el(id) {
    return document.getElementById(id);
  }

  function selectedSerial() {
    const serial = String((el('devhubSelectedDevice') || {}).textContent || '').trim();
    return EMPTY_SERIALS.has(serial.toLowerCase()) ? '' : serial;
  }

  function hubIsVisible() {
    const tab = el('tab-devhub');
    return !!(tab && tab.classList.contains('active') && !document.hidden);
  }

  function node(tag, props = {}, children = []) {
    const item = document.createElement(tag);
    Object.assign(item, props);
    item.append(...children);
    return item;
  }

  function button(id, label, onClick, extraClass = '') {
    const item = node('button', {
      id,
      type: 'button',
      className: ['btn', 'sm', extraClass].filter(Boolean).join(' '),
      textContent: label,
    });
    item.addEventListener('click', onClick);
    return item;
  }

  function formatTimestamp(ts) {
    const seconds = Number(ts);
    if (!Number.isFinite(seconds)) return String(ts || '');
    const date = new Date(seconds * 1000);
    const pad = (value, size = 2) => String(value).padStart(size, '0');
    return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:`
      + `${pad(date.getMinutes())}:${pad(date.getSeconds())}.${pad(date.getMilliseconds(), 3)}`;
  }

  function formatEntry(entry) {
    if (!entry || typeof entry !== 'object') return '';
    if ('raw' in entry) return String(entry.raw);
    return `${formatTimestamp(entry.ts)} ${String(entry.pid).padStart(5)} ${String(entry.tid).padStart(5)} `
      + `${entry.level} ${entry.tag}: ${entry.message}`;
  }

  function entryKey(entry) {
    return JSON.stringify(entry);
  }

  function setStatus(text) {
    const status = el('devhubLogcatStatus');
    if (status) status.textContent = text;
  }

  function renderEntries() {
    const output = el('devhubLogcatOutput');
    if (!output) return;
    const stickToBottom = output.scrollHeight - output.scrollTop - output.clientHeight < 24;
    const fragment = document.createDocumentFragment();
    for (const entry of state.entries) {
      const level = entry && entry.level ? entry.level : '';
      fragment.appendChild(node('div', {
        className: `devhub-logcat-line${level ? ` level-${level}` : ''}`,
        textContent: formatEntry(entry),
      }));
    }
    output.replaceChildren(fragment);
    const empty = el('devhubLogcatEmpty');
    if (empty) empty.hidden = state.entries.length > 0;
    if (stickToBottom) output.scrollTop = output.scrollHeight;
  }

  function appendEntries(entries) {
    for (const entry of entries) {
      if (state.cursor !== null && entry.ts === state.cursor) {
        const key = entryKey(entry);
        if (state.seenAtCursor.has(key)) continue;
      }
      state.entries.push(entry);
    }
    if (state.entries.length > VIEW_LIMIT) {
      state.entries.splice(0, state.entries.length - VIEW_LIMIT);
    }
  }

  function rememberCursor(cursor, entries) {
    if (!cursor) return;
    if (cursor !== state.cursor) state.seenAtCursor = new Set();
    state.cursor = cursor;
    for (const entry of entries) {
      if (entry.ts === cursor) state.seenAtCursor.add(entryKey(entry));
    }
  }

  function filters() {
    const packageValue = String((el('devhubLogcatPackage') || {}).value || '').trim();
    const request = {
      level: (el('devhubLogcatLevel') || {}).value || 'V',
      lines: Number((el('devhubLogcatLines') || {}).value || 500),
    };
    const text = String((el('devhubLogcatText') || {}).value || '').trim();
    if (text) request.text = text.slice(0, 200);
    if (packageValue) {
      if (!PACKAGE_RE.test(packageValue)) return { error: 'Enter a package name such as com.example.app.' };
      request.package = packageValue;
    }
    return { request };
  }

  function responseCode(response) {
    if (response && response.json) {
      const result = response.json.data;
      if (result && result.stderr && result.result_code === 'invalid_request') return String(result.stderr);
      if (result && result.result_code) return String(result.result_code);
      if (response.json.result_code) return String(response.json.result_code);
    }
    return response ? `HTTP ${response.status}` : 'request_failed';
  }

  function operationData(response) {
    const operation = response && response.json && response.json.data ? response.json.data : {};
    return operation && operation.data && typeof operation.data === 'object' ? operation.data : {};
  }

  async function fetchSnapshot() {
    const serial = selectedSerial();
    if (!serial) {
      stopLive();
      setStatus('Select a connected headset to read its logs.');
      return;
    }
    if (state.loading || typeof api !== 'function') return;
    const { request, error } = filters();
    if (error) {
      stopLive();
      setStatus(error);
      return;
    }
    if (serial !== state.serial) resetView(serial);
    const body = Object.assign({ serial }, request);
    if (state.cursor) body.since = state.cursor;

    state.loading = true;
    try {
      const response = await api(SNAPSHOT_ENDPOINT, { method: 'POST', body: JSON.stringify(body) });
      if (serial !== selectedSerial()) return;
      if (!response.ok) {
        if (response.json && response.json.data && response.json.data.result_code === 'output_limit_exceeded') {
          // Too much arrived between polls; restart from a bounded tail.
          state.cursor = null;
          state.seenAtCursor = new Set();
          setStatus('Logs arrived faster than one poll can carry; resuming from the newest lines.');
          return;
        }
        stopLive();
        setStatus(`Logs unavailable: ${responseCode(response)}`);
        return;
      }
      const data = operationData(response);
      const entries = Array.isArray(data.entries) ? data.entries : [];
      if (data.package_running === false) {
        setStatus(`${request.package} is not running. Start it, then try again.`);
        return;
      }
      if (data.cursor_reset && state.entries.length) {
        state.entries.push({ raw: '--- Skipped older lines: more logs arrived than one poll can carry ---' });
      }
      appendEntries(entries);
      rememberCursor(data.cursor || null, entries);
      state.mode = 'logs';
      renderEntries();
      const suffix = data.cursor_reset
        ? ' (skipped older lines to catch up)'
        : (data.truncated ? ' (older lines were trimmed)' : '');
      setStatus(`${state.live ? 'Live' : 'Snapshot'} · ${state.entries.length} lines${suffix}`);
    } catch {
      stopLive();
      setStatus('Unable to read headset logs from the daemon.');
    } finally {
      state.loading = false;
    }
  }

  async function fetchCrashes() {
    const serial = selectedSerial();
    if (!serial || typeof api !== 'function') {
      setStatus('Select a connected headset to read its crash logs.');
      return;
    }
    stopLive();
    try {
      const query = new URLSearchParams({ serial });
      const response = await api(`${CRASHES_ENDPOINT}?${query.toString()}`);
      if (!response.ok) {
        setStatus(`Crash logs unavailable: ${responseCode(response)}`);
        return;
      }
      const data = operationData(response);
      const crashes = Array.isArray(data.crashes) ? data.crashes : [];
      const anrs = Array.isArray(data.anrs) ? data.anrs : [];
      state.serial = serial;
      state.cursor = null;
      state.seenAtCursor = new Set();
      state.mode = 'crashes';
      state.entries = [
        { raw: `--- Crash buffer (${crashes.length} lines) ---` },
        ...crashes,
        { raw: `--- ANR records (${anrs.length}) ---` },
        ...anrs,
      ];
      renderEntries();
      setStatus(crashes.length || anrs.length
        ? `${crashes.length} crash lines · ${anrs.length} ANR records`
        : 'No crashes or ANRs recorded since the buffers were last cleared.');
    } catch {
      setStatus('Unable to read crash logs from the daemon.');
    }
  }

  function scheduleNext() {
    if (state.timer) window.clearTimeout(state.timer);
    if (!state.live) return;
    state.timer = window.setTimeout(async () => {
      if (state.live && hubIsVisible()) await fetchSnapshot();
      scheduleNext();
    }, POLL_MS);
  }

  function updateLiveButton() {
    const toggle = el('devhubLogcatLive');
    if (!toggle) return;
    toggle.textContent = state.live ? 'Pause' : 'Start live';
    toggle.classList.toggle('primary', !state.live);
    toggle.setAttribute('aria-pressed', state.live ? 'true' : 'false');
  }

  function stopLive() {
    state.live = false;
    if (state.timer) window.clearTimeout(state.timer);
    state.timer = null;
    updateLiveButton();
  }

  async function toggleLive() {
    if (state.live) {
      stopLive();
      setStatus(`Paused · ${state.entries.length} lines`);
      return;
    }
    if (state.mode === 'crashes') resetView(selectedSerial());
    state.live = true;
    updateLiveButton();
    await fetchSnapshot();
    scheduleNext();
  }

  function resetView(serial = state.serial) {
    state.serial = serial;
    state.cursor = null;
    state.seenAtCursor = new Set();
    state.entries = [];
    state.mode = 'logs';
    renderEntries();
  }

  function exportText() {
    return state.entries.map(formatEntry).join('\n') + (state.entries.length ? '\n' : '');
  }

  async function copyView() {
    const text = exportText();
    if (!text) {
      setStatus('Nothing to copy yet.');
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      setStatus(`Copied ${state.entries.length} lines.`);
    } catch {
      setStatus('The clipboard is not available here; use Export instead.');
    }
  }

  function exportView() {
    const text = exportText();
    if (!text) {
      setStatus('Nothing to export yet.');
      return;
    }
    const stamp = new Date().toISOString().replace(/[:.]/g, '-');
    const link = node('a', {
      href: URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' })),
      download: `headset-${state.mode}-${stamp}.txt`,
    });
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }

  async function clearDeviceLogs() {
    const serial = selectedSerial();
    if (!serial || typeof api !== 'function') {
      setStatus('Select a connected headset first.');
      return;
    }
    const confirmed = window.confirm(
      'Clear the log buffers on the headset? This permanently deletes its current logs, including crash records.',
    );
    if (!confirmed) return;
    try {
      const response = await api(CLEAR_ENDPOINT, {
        method: 'POST',
        body: JSON.stringify({ serial, confirm: true }),
      });
      if (!response.ok) {
        setStatus(`Could not clear headset logs: ${responseCode(response)}`);
        return;
      }
      resetView(serial);
      setStatus('Headset log buffers cleared.');
    } catch {
      setStatus('Unable to reach the daemon to clear headset logs.');
    }
  }

  function select(id, label, options, value) {
    const control = node('select', { id, className: 'devhub-logcat-select' });
    for (const [optionValue, optionLabel] of options) {
      control.appendChild(node('option', { value: optionValue, textContent: optionLabel }));
    }
    control.value = value;
    return node('label', { className: 'devhub-logcat-field' }, [node('span', { textContent: label }), control]);
  }

  function input(id, label, placeholder, maxLength) {
    const control = node('input', { id, type: 'text', placeholder, maxLength, spellcheck: false, autocomplete: 'off' });
    return node('label', { className: 'devhub-logcat-field' }, [node('span', { textContent: label }), control]);
  }

  function buildCard() {
    const filtersRow = node('div', { className: 'devhub-logcat-filters' }, [
      select('devhubLogcatLevel', 'Level', [
        ['V', 'Verbose'], ['D', 'Debug'], ['I', 'Info'], ['W', 'Warning'], ['E', 'Error'], ['F', 'Fatal'],
      ], 'V'),
      input('devhubLogcatPackage', 'Package', 'com.example.app (optional)', 255),
      input('devhubLogcatText', 'Contains', 'Text filter (optional)', 200),
      select('devhubLogcatLines', 'Lines', [['200', '200'], ['500', '500'], ['1000', '1000']], '500'),
    ]);

    const actions = node('div', { className: 'devhub-logcat-actions' }, [
      button('devhubLogcatLive', 'Start live', () => void toggleLive(), 'primary'),
      button('devhubLogcatSnapshot', 'Snapshot', () => {
        stopLive();
        if (state.mode === 'crashes') resetView(selectedSerial());
        void fetchSnapshot();
      }),
      button('devhubLogcatCrashes', 'Crashes & ANRs', () => void fetchCrashes()),
      button('devhubLogcatCopy', 'Copy', () => void copyView()),
      button('devhubLogcatExport', 'Export .txt', exportView),
      button('devhubLogcatClearView', 'Clear view', () => {
        resetView();
        setStatus('View cleared. Headset logs were not changed.');
      }),
      button('devhubLogcatClearDevice', 'Clear headset logs…', () => void clearDeviceLogs(), 'danger'),
    ]);

    const empty = node('div', {
      id: 'devhubLogcatEmpty',
      className: 'devhub-logcat-empty',
      textContent: 'Logs are only read when you press Start live or Snapshot.',
    });
    const output = node('div', {
      id: 'devhubLogcatOutput',
      className: 'devhub-logcat-output',
      tabIndex: 0,
    });
    output.setAttribute('role', 'log');
    output.setAttribute('aria-live', 'off');
    const status = node('div', { id: 'devhubLogcatStatus', className: 'devhub-logcat-status', textContent: 'Idle' });

    const title = node('h2', { textContent: 'Headset Logs' });
    const header = node('div', { className: 'card-header' }, [title]);
    const body = node('div', { className: 'card-body devhub-logcat-body' }, [filtersRow, actions, status, empty, output]);
    const card = node('section', { id: 'devhubLogcatCard', className: 'card devhub-logcat-card' }, [header, body]);
    card.dataset.devhubModule = 'logcat';
    return card;
  }

  function wireSelectionObserver() {
    const selected = el('devhubSelectedDevice');
    if (!selected || selectedObserver) return;
    selectedObserver = new MutationObserver(() => {
      const serial = selectedSerial();
      if (serial === state.serial) return;
      stopLive();
      resetView(serial);
      setStatus(serial ? 'Idle' : 'Select a connected headset to read its logs.');
    });
    selectedObserver.observe(selected, { childList: true, subtree: true, characterData: true });
  }

  function inject() {
    if (el('devhubLogcatCard')) return true;
    const grid = document.querySelector(GRID_SELECTOR);
    if (!grid) return false;
    grid.appendChild(buildCard());
    wireSelectionObserver();
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && state.live) scheduleNext();
    });
    return true;
  }

  function start() {
    if (inject()) return;
    const onReady = () => {
      if (inject()) {
        document.removeEventListener('devhub:workspace-ready', onReady);
        observer.disconnect();
      }
    };
    const observer = new MutationObserver(onReady);
    document.addEventListener('devhub:workspace-ready', onReady);
    observer.observe(document.documentElement, { childList: true, subtree: true });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start, { once: true });
  } else {
    start();
  }
})();
