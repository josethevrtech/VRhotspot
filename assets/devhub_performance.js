(function addDeveloperHubPerformance() {
  'use strict';

  const ENDPOINT = '/v1/devbridge/adb/performance';
  const POLL_GAP_MS = 1500;
  const MAX_RECORD_MINUTES = 10;
  const MAX_SAMPLES = 600;
  const PACKAGE_RE = /^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+$/;
  const EMPTY_SERIALS = new Set(['', '--', 'no device selected', 'no headset selected']);
  const GRID_SELECTOR = '#devhubWorkspace .devhub-workspace-panel[data-view="diagnostics"] .devhub-workspace-grid';
  const BUDGET_HZ = [72, 80, 90, 120];
  const CSV_COLUMNS = [
    ['sampled_at', (s) => new Date(s.sampled_at * 1000).toISOString()],
    ['cpu_percent', (s) => pick(s, 'cpu', 'usage_percent')],
    ['memory_used_percent', (s) => pickPath(s, ['memory', 'system'], 'used_percent')],
    ['app_pss_kb', (s) => pickPath(s, ['memory', 'app'], 'pss_kb')],
    ['thermal_status', (s) => pick(s, 'thermal', 'status')],
    ['cpu_max_c', (s) => pickPath(s, ['thermal', 'max_celsius_by_type'], 'cpu')],
    ['gpu_max_c', (s) => pickPath(s, ['thermal', 'max_celsius_by_type'], 'gpu')],
    ['skin_max_c', (s) => pickPath(s, ['thermal', 'max_celsius_by_type'], 'skin')],
    ['battery_percent', (s) => pick(s, 'battery', 'percent')],
    ['battery_c', (s) => pick(s, 'battery', 'celsius')],
    ['display_hz', (s) => pick(s, 'display', 'hz')],
    ['fps', (s) => pick(s, 'vrapi', 'fps')],
    ['target_fps', (s) => pick(s, 'vrapi', 'target_fps')],
    ['app_gpu_ms', (s) => pick(s, 'vrapi', 'app_gpu_ms')],
    ['cpu_gpu_ms', (s) => pick(s, 'vrapi', 'cpu_gpu_ms')],
    ['stale_frames', (s) => pick(s, 'vrapi', 'stale_frames')],
  ];

  // Nothing is sampled until the user presses Sample now or Record.
  const state = {
    recording: false,
    loading: false,
    timer: null,
    stopAt: 0,
    serial: '',
    samples: [],
    last: null,
  };
  let selectedObserver = null;

  function el(id) {
    return document.getElementById(id);
  }

  function node(tag, props = {}, children = []) {
    const item = document.createElement(tag);
    Object.assign(item, props);
    item.append(...children);
    return item;
  }

  function selectedSerial() {
    const serial = String((el('devhubSelectedDevice') || {}).textContent || '').trim();
    return EMPTY_SERIALS.has(serial.toLowerCase()) ? '' : serial;
  }

  function metricOf(sample, name) {
    const metric = sample && sample.metrics ? sample.metrics[name] : null;
    return metric && typeof metric === 'object' ? metric : null;
  }

  function pick(sample, name, key) {
    const metric = metricOf(sample, name);
    if (!metric || metric.available === false) return null;
    const value = metric[key];
    return value === undefined ? null : value;
  }

  function pickPath(sample, path, key) {
    let current = metricOf(sample, path[0]);
    for (const part of path.slice(1)) {
      if (!current || current.available === false) return null;
      current = current[part];
    }
    if (!current || typeof current !== 'object' || current.available === false) return null;
    const value = current[key];
    return value === undefined ? null : value;
  }

  function setStatus(text) {
    const status = el('devhubPerfStatus');
    if (status) status.textContent = text;
  }

  function tile(id, label) {
    return node('div', { className: 'devhub-perf-tile' }, [
      node('div', { className: 'devhub-perf-label', textContent: label }),
      node('div', { id, className: 'devhub-perf-value', textContent: '--' }),
      node('div', { id: `${id}Detail`, className: 'devhub-perf-detail', textContent: '' }),
    ]);
  }

  function setTile(id, value, detail, reason) {
    const valueNode = el(id);
    const detailNode = el(`${id}Detail`);
    if (!valueNode || !detailNode) return;
    if (value === null || value === undefined) {
      valueNode.textContent = 'Unavailable';
      valueNode.classList.add('unavailable');
      detailNode.textContent = reason || '';
      return;
    }
    valueNode.textContent = String(value);
    valueNode.classList.remove('unavailable');
    detailNode.textContent = detail || '';
  }

  function reasonOf(sample, name) {
    const metric = metricOf(sample, name);
    return metric && metric.available === false ? String(metric.reason || 'Not reported') : '';
  }

  function fixed(value, digits = 1) {
    return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : null;
  }

  function render(sample) {
    const cpu = pick(sample, 'cpu', 'usage_percent');
    setTile('devhubPerfCpu', cpu === null ? null : `${fixed(cpu)}%`, pick(sample, 'cpu', 'source'), reasonOf(sample, 'cpu'));

    const memUsed = pickPath(sample, ['memory', 'system'], 'used_percent');
    const appPss = pickPath(sample, ['memory', 'app'], 'pss_kb');
    const appReason = (() => {
      const memory = metricOf(sample, 'memory');
      const app = memory && memory.app;
      return app && app.available === false ? `App: ${app.reason}` : '';
    })();
    setTile(
      'devhubPerfMemory',
      memUsed === null ? null : `${fixed(memUsed)}% used`,
      appPss === null ? appReason : `App PSS ${fixed(appPss / 1024, 0)} MB`,
      reasonOf(sample, 'memory'),
    );

    const maxTemps = pick(sample, 'thermal', 'max_celsius_by_type') || {};
    const tempParts = ['cpu', 'gpu', 'skin']
      .filter((type) => typeof maxTemps[type] === 'number')
      .map((type) => `${type.toUpperCase()} ${fixed(maxTemps[type])}°C`);
    const thermalStatus = pick(sample, 'thermal', 'status');
    setTile(
      'devhubPerfThermal',
      thermalStatus === null && !tempParts.length ? null : (thermalStatus || 'Reported'),
      tempParts.join(' · '),
      reasonOf(sample, 'thermal'),
    );

    const battery = pick(sample, 'battery', 'percent');
    const batteryC = pick(sample, 'battery', 'celsius');
    const batteryStatus = pick(sample, 'battery', 'status');
    setTile(
      'devhubPerfBattery',
      battery === null ? null : `${battery}%`,
      [batteryStatus, batteryC === null ? null : `${fixed(batteryC)}°C`].filter(Boolean).join(' · '),
      reasonOf(sample, 'battery'),
    );

    const hz = pick(sample, 'display', 'hz');
    setTile('devhubPerfDisplay', hz === null ? null : `${fixed(hz, 0)} Hz`, 'Android display mode', reasonOf(sample, 'display'));

    const fps = pick(sample, 'vrapi', 'fps');
    const target = pick(sample, 'vrapi', 'target_fps');
    const appMs = pick(sample, 'vrapi', 'app_gpu_ms');
    const frameMs = pick(sample, 'vrapi', 'cpu_gpu_ms');
    const stale = pick(sample, 'vrapi', 'stale_frames');
    setTile(
      'devhubPerfFps',
      fps === null ? null : `${fps}${target ? ` / ${target}` : ''} FPS`,
      [appMs === null ? null : `App GPU ${fixed(appMs, 2)} ms`, frameMs === null ? null : `CPU&GPU ${fixed(frameMs, 2)} ms`,
        stale === null ? null : `Stale ${stale}`].filter(Boolean).join(' · '),
      reasonOf(sample, 'vrapi'),
    );

    renderBudgets(target || (hz ? Math.round(hz) : null), frameMs === null ? appMs : frameMs);
  }

  function renderBudgets(targetHz, frameMs) {
    const body = el('devhubPerfBudgetRows');
    if (!body) return;
    const rows = BUDGET_HZ.map((hz) => {
      const budget = 1000 / hz;
      let verdict = '';
      if (typeof frameMs === 'number' && hz === targetHz) {
        verdict = frameMs <= budget
          ? `Last frame ${frameMs.toFixed(2)} ms fits`
          : `Last frame ${frameMs.toFixed(2)} ms is over by ${(frameMs - budget).toFixed(2)} ms`;
      }
      const row = node('tr', { className: hz === targetHz ? 'current' : '' }, [
        node('td', { textContent: `${hz} Hz` }),
        node('td', { textContent: `${budget.toFixed(2)} ms` }),
        node('td', { textContent: verdict }),
      ]);
      return row;
    });
    body.replaceChildren(...rows);
  }

  function responseCode(response) {
    if (response && response.json) {
      const result = response.json.data;
      if (result && result.stderr) return String(result.stderr);
      if (result && result.result_code) return String(result.result_code);
      if (response.json.result_code) return String(response.json.result_code);
    }
    return response ? `HTTP ${response.status}` : 'request_failed';
  }

  function packageValue() {
    const value = String((el('devhubPerfPackage') || {}).value || '').trim();
    if (value && !PACKAGE_RE.test(value)) return { error: 'Enter a package name such as com.example.app.' };
    return { value };
  }

  async function sampleOnce() {
    const serial = selectedSerial();
    if (!serial) {
      stopRecording();
      setStatus('Select a connected headset to measure performance.');
      return false;
    }
    if (state.loading || typeof api !== 'function') return false;
    const pkg = packageValue();
    if (pkg.error) {
      stopRecording();
      setStatus(pkg.error);
      return false;
    }
    if (serial !== state.serial) {
      state.serial = serial;
      state.samples = [];
    }
    const query = new URLSearchParams({ serial });
    if (pkg.value) query.set('package', pkg.value);
    state.loading = true;
    try {
      const response = await api(`${ENDPOINT}?${query.toString()}`);
      if (serial !== selectedSerial()) return false;
      if (!response.ok) {
        setStatus(`Performance data unavailable: ${responseCode(response)}`);
        return false;
      }
      const operation = response.json && response.json.data ? response.json.data : {};
      const sample = operation && operation.data && typeof operation.data === 'object' ? operation.data : null;
      if (!sample || !sample.metrics) {
        setStatus('The daemon returned no performance data.');
        return false;
      }
      state.last = sample;
      if (state.recording) {
        state.samples.push(sample);
        if (state.samples.length > MAX_SAMPLES) state.samples.shift();
      }
      render(sample);
      return true;
    } catch {
      setStatus('Unable to read performance data from the daemon.');
      return false;
    } finally {
      state.loading = false;
    }
  }

  function updateRecordButton() {
    const toggle = el('devhubPerfRecord');
    if (!toggle) return;
    toggle.textContent = state.recording ? 'Stop' : 'Record';
    toggle.classList.toggle('primary', !state.recording);
    toggle.setAttribute('aria-pressed', state.recording ? 'true' : 'false');
  }

  function stopRecording(message) {
    const wasRecording = state.recording;
    state.recording = false;
    if (state.timer) window.clearTimeout(state.timer);
    state.timer = null;
    updateRecordButton();
    if (wasRecording && message) setStatus(message);
  }

  async function recordLoop() {
    if (!state.recording) return;
    if (Date.now() >= state.stopAt) {
      stopRecording(`Recording finished · ${state.samples.length} samples. Export to keep them.`);
      return;
    }
    const ok = await sampleOnce();
    if (!state.recording) return;
    if (!ok && !state.samples.length) {
      stopRecording();
      return;
    }
    const remaining = Math.max(0, Math.ceil((state.stopAt - Date.now()) / 1000));
    setStatus(`Recording · ${state.samples.length} samples · ${remaining}s left`);
    state.timer = window.setTimeout(() => void recordLoop(), POLL_GAP_MS);
  }

  function toggleRecording() {
    if (state.recording) {
      stopRecording(`Recording stopped · ${state.samples.length} samples. Export to keep them.`);
      return;
    }
    const minutes = Math.min(MAX_RECORD_MINUTES, Number((el('devhubPerfDuration') || {}).value || 1));
    state.samples = [];
    state.serial = selectedSerial();
    state.stopAt = Date.now() + minutes * 60 * 1000;
    state.recording = true;
    updateRecordButton();
    void recordLoop();
  }

  function csvCell(value) {
    if (value === null || value === undefined) return '';
    const text = String(value);
    return /[",\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
  }

  function exportedSamples() {
    if (state.samples.length) return state.samples;
    return state.last ? [state.last] : [];
  }

  function download(text, type, extension) {
    const stamp = new Date().toISOString().replace(/[:.]/g, '-');
    const link = node('a', {
      href: URL.createObjectURL(new Blob([text], { type })),
      download: `headset-performance-${stamp}.${extension}`,
    });
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }

  function exportCsv() {
    const samples = exportedSamples();
    if (!samples.length) {
      setStatus('Nothing to export yet. Take a sample or record a session first.');
      return;
    }
    const header = CSV_COLUMNS.map(([name]) => name).join(',');
    const rows = samples.map((sample) => CSV_COLUMNS.map(([, read]) => csvCell(read(sample))).join(','));
    download(`${header}\n${rows.join('\n')}\n`, 'text/csv;charset=utf-8', 'csv');
  }

  function exportJson() {
    const samples = exportedSamples();
    if (!samples.length) {
      setStatus('Nothing to export yet. Take a sample or record a session first.');
      return;
    }
    const payload = {
      serial: state.serial,
      note: samples[0].disclaimer || '',
      frame_budgets: samples[0].frame_budgets || [],
      samples,
    };
    download(`${JSON.stringify(payload, null, 2)}\n`, 'application/json', 'json');
  }

  function buildCard() {
    const durationSelect = node('select', { id: 'devhubPerfDuration' });
    for (const minutes of [1, 2, 5, 10]) {
      durationSelect.appendChild(node('option', { value: String(minutes), textContent: `${minutes} min` }));
    }
    const controls = node('div', { className: 'devhub-perf-controls' }, [
      node('label', { className: 'devhub-perf-field' }, [
        node('span', { textContent: 'Package' }),
        node('input', {
          id: 'devhubPerfPackage',
          type: 'text',
          placeholder: 'com.example.app (optional)',
          maxLength: 255,
          spellcheck: false,
          autocomplete: 'off',
        }),
      ]),
      node('label', { className: 'devhub-perf-field' }, [node('span', { textContent: 'Record for' }), durationSelect]),
    ]);

    const sampleButton = node('button', { id: 'devhubPerfSample', type: 'button', className: 'btn sm', textContent: 'Sample now' });
    sampleButton.addEventListener('click', async () => {
      if (state.recording) return;
      if (await sampleOnce()) setStatus('Sampled once.');
    });
    const recordButton = node('button', { id: 'devhubPerfRecord', type: 'button', className: 'btn sm primary', textContent: 'Record' });
    recordButton.addEventListener('click', toggleRecording);
    const csvButton = node('button', { id: 'devhubPerfExportCsv', type: 'button', className: 'btn sm', textContent: 'Export CSV' });
    csvButton.addEventListener('click', exportCsv);
    const jsonButton = node('button', { id: 'devhubPerfExportJson', type: 'button', className: 'btn sm', textContent: 'Export JSON' });
    jsonButton.addEventListener('click', exportJson);
    const actions = node('div', { className: 'devhub-perf-actions' }, [sampleButton, recordButton, csvButton, jsonButton]);

    const tiles = node('div', { className: 'devhub-perf-tiles' }, [
      tile('devhubPerfFps', 'Frame rate (VrApi)'),
      tile('devhubPerfCpu', 'CPU'),
      tile('devhubPerfMemory', 'Memory'),
      tile('devhubPerfThermal', 'Thermal'),
      tile('devhubPerfBattery', 'Battery'),
      tile('devhubPerfDisplay', 'Display refresh'),
    ]);

    const budgetTable = node('table', { className: 'devhub-perf-budgets' }, [
      node('thead', {}, [node('tr', {}, [
        node('th', { textContent: 'Refresh' }),
        node('th', { textContent: 'Frame budget' }),
        node('th', { textContent: 'Last reading' }),
      ])]),
      node('tbody', { id: 'devhubPerfBudgetRows' }),
    ]);
    const budgets = node('section', { className: 'devhub-perf-budget-section' }, [
      node('h3', { textContent: 'Frame budget guidance' }),
      node('p', {
        className: 'devhub-perf-note',
        textContent: 'To hold a refresh rate, CPU and GPU work for each frame must finish within its budget. '
          + 'The highlighted row is the rate the headset is currently targeting.',
      }),
      budgetTable,
    ]);

    const disclaimer = node('p', {
      className: 'devhub-perf-note',
      textContent: 'Indicative readings from adb on the headset. They are not an authoritative VRC or certification result. '
        + 'Metrics the headset does not expose are shown as unavailable rather than estimated.',
    });

    const status = node('div', { id: 'devhubPerfStatus', className: 'devhub-perf-status', textContent: 'Idle' });
    const header = node('div', { className: 'card-header' }, [node('h2', { textContent: 'Performance' })]);
    const body = node('div', { className: 'card-body devhub-perf-body' }, [controls, actions, status, tiles, budgets, disclaimer]);
    const card = node('section', { id: 'devhubPerformanceCard', className: 'card devhub-perf-card' }, [header, body]);
    card.dataset.devhubModule = 'performance';
    return card;
  }

  function wireSelectionObserver() {
    const selected = el('devhubSelectedDevice');
    if (!selected || selectedObserver) return;
    selectedObserver = new MutationObserver(() => {
      const serial = selectedSerial();
      if (serial === state.serial) return;
      stopRecording(serial ? 'Headset changed; recording stopped.' : 'Headset disconnected; recording stopped.');
    });
    selectedObserver.observe(selected, { childList: true, subtree: true, characterData: true });
  }

  function inject() {
    if (el('devhubPerformanceCard')) return true;
    const grid = document.querySelector(GRID_SELECTOR);
    if (!grid) return false;
    grid.appendChild(buildCard());
    renderBudgets(null, null);
    wireSelectionObserver();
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
