import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { JSDOM } from 'jsdom';

const ROOT = new URL('../../', import.meta.url);
const SERIAL = '192.168.68.24:5555';

function sample(overrides = {}) {
  return {
    sampled_at: 1764538000.5,
    disclaimer: 'Indicative readings from adb on the headset. They are not an authoritative VRC or performance certification result.',
    frame_budgets: [{ hz: 72, frame_ms: 13.89 }],
    metrics: {
      cpu: { available: true, usage_percent: 50, source: '/proc/stat' },
      memory: { available: true, system: { available: true, used_percent: 60 }, app: { available: true, pss_kb: 512000 } },
      thermal: { available: true, status: 'light', max_celsius_by_type: { cpu: 43.2, gpu: 39.8, skin: 36.1 } },
      battery: { available: true, percent: 87, status: 'charging', celsius: 31.2 },
      display: { available: false, reason: 'no active refresh rate in dumpsys display output' },
      vrapi: { available: true, fps: 72, target_fps: 72, app_gpu_ms: 8.44, cpu_gpu_ms: 15.1, stale_frames: 2 },
      ...overrides,
    },
  };
}

function okResponse(data) {
  return { ok: true, status: 200, json: { result_code: 'ok', data: { result_code: 'ok', data } }, raw: '' };
}

async function boot({ responses = [] } = {}) {
  const dom = new JSDOM(`<!doctype html><html><head></head><body>
    <div id="tab-devhub" class="tab-pane active">
      <span id="devhubSelectedDevice">${SERIAL}</span>
      <div id="devhubWorkspace">
        <div class="devhub-workspace-panel" data-view="diagnostics"><div class="devhub-workspace-grid"></div></div>
      </div>
    </div></body></html>`, {
    runScripts: 'outside-only',
    pretendToBeVisual: true,
    url: 'http://127.0.0.1:8732/ui',
  });
  const { window } = dom;
  const calls = [];
  const queue = [...responses];
  window.api = async (path) => {
    calls.push(path);
    return queue.length ? queue.shift() : okResponse(sample());
  };
  const downloads = [];
  window.URL.createObjectURL = (blob) => {
    downloads.push(blob);
    return `blob:test-${downloads.length}`;
  };
  window.URL.revokeObjectURL = () => {};
  window.HTMLAnchorElement.prototype.click = function click() {
    downloads[downloads.length - 1].filename = this.download;
  };
  window.eval(await readFile(new URL('assets/devhub_performance.js', ROOT), 'utf8'));
  return { dom, window, document: window.document, calls, downloads };
}

const blobText = (window, blob) => new Promise((resolve, reject) => {
  const reader = new window.FileReader();
  reader.onload = () => resolve(reader.result);
  reader.onerror = () => reject(reader.error);
  reader.readAsText(blob);
});
const tick = (window, ms = 10) => new Promise((resolve) => window.setTimeout(resolve, ms));
const text = (document, id) => document.getElementById(id).textContent;

test('adds the performance card to diagnostics and samples nothing until asked', async () => {
  const { dom, window, document, calls } = await boot();
  try {
    await tick(window, 30);
    assert.ok(document.querySelector('[data-view="diagnostics"] #devhubPerformanceCard'));
    assert.equal(calls.length, 0);
    assert.equal(document.querySelectorAll('#devhubPerfBudgetRows tr').length, 4);
  } finally {
    dom.window.close();
  }
});

test('sample now renders metrics and shows unavailable metrics without guessing', async () => {
  const { dom, window, document, calls } = await boot();
  try {
    document.getElementById('devhubPerfPackage').value = 'com.example.xrtraining';
    document.getElementById('devhubPerfSample').click();
    await tick(window);

    assert.equal(calls[0], `/v1/devbridge/adb/performance?serial=${encodeURIComponent(SERIAL)}&package=com.example.xrtraining`);
    assert.equal(text(document, 'devhubPerfFps'), '72 / 72 FPS');
    assert.equal(text(document, 'devhubPerfCpu'), '50.0%');
    assert.match(text(document, 'devhubPerfMemoryDetail'), /App PSS 500 MB/);
    assert.equal(text(document, 'devhubPerfDisplay'), 'Unavailable');
    assert.match(text(document, 'devhubPerfDisplayDetail'), /no active refresh rate/);

    const current = document.querySelector('#devhubPerfBudgetRows tr.current');
    assert.match(current.textContent, /72 Hz/);
    assert.match(current.textContent, /15\.10 ms is over by 1\.21 ms/);
  } finally {
    dom.window.close();
  }
});

test('records a bounded session and exports CSV and JSON as browser downloads', async () => {
  const { dom, window, document, calls, downloads } = await boot();
  try {
    document.getElementById('devhubPerfRecord').click();
    await tick(window, 1700);
    assert.equal(text(document, 'devhubPerfRecord'), 'Stop');
    document.getElementById('devhubPerfRecord').click();
    const callCount = calls.length;
    assert.ok(callCount >= 2, 'polled at least twice while recording');
    await tick(window, 1700);
    assert.equal(calls.length, callCount, 'stopped recording does not poll');

    document.getElementById('devhubPerfExportCsv').click();
    const csv = await blobText(window, downloads[0]);
    const [header, firstRow] = csv.trim().split('\n');
    assert.match(header, /^sampled_at,cpu_percent,memory_used_percent,app_pss_kb/);
    assert.match(firstRow, /^2025-11-30T21:26:40\.500Z,50,60,512000,light/);
    assert.match(firstRow, /,,72,72,8\.44,15\.1,2$/, 'unavailable display_hz is an empty cell');
    assert.match(downloads[0].filename, /^headset-performance-.*\.csv$/);

    document.getElementById('devhubPerfExportJson').click();
    const json = JSON.parse(await blobText(window, downloads[1]));
    assert.equal(json.samples.length, callCount);
    assert.match(json.note, /not an authoritative/);
  } finally {
    dom.window.close();
  }
});

test('invalid package names are rejected before any request', async () => {
  const { dom, window, document, calls } = await boot();
  try {
    document.getElementById('devhubPerfPackage').value = 'bad package';
    document.getElementById('devhubPerfSample').click();
    await tick(window);
    assert.equal(calls.length, 0);
    assert.match(text(document, 'devhubPerfStatus'), /package name/);
  } finally {
    dom.window.close();
  }
});
