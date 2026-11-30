import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { JSDOM } from 'jsdom';

const ROOT = new URL('../../', import.meta.url);
const readAsset = (path) => readFile(new URL(path, ROOT), 'utf8');
const SERIAL = '192.168.68.24:5555';

function fixture() {
  return `<!doctype html>
<html><head></head><body>
  <nav><ul class="nav-list"><li class="nav-item" data-tab="logs">Logs</li></ul></nav>
  <main class="content-area"><div id="tab-logs" class="tab-pane"></div></main>
</body></html>`;
}

const tick = (window, ms = 20) => new Promise((resolve) => window.setTimeout(resolve, ms));
async function settle(window, times = 5) {
  for (let i = 0; i < times; i += 1) await tick(window);
}

async function boot({ blobResponse, companion = false } = {}) {
  const dom = new JSDOM(fixture(), {
    runScripts: 'outside-only',
    pretendToBeVisual: true,
    url: 'http://127.0.0.1:8732/ui',
  });
  const { window } = dom;
  const blobCalls = [];
  const downloads = [];
  window.URL.createObjectURL = () => 'blob:preview';
  window.URL.revokeObjectURL = () => {};
  window.companionAuthBridgeAvailable = () => companion;
  window.downloadDiagnosticBlob = (blob, filename) => downloads.push({ blob, filename });
  window.apiBlob = async (path, options) => {
    blobCalls.push({ path, options });
    return blobResponse(path, options, window);
  };
  window.api = async (path) => {
    const route = String(path).split('?')[0];
    if (route === '/v1/devbridge/tools/status') {
      return { ok: true, status: 200, json: { data: { adb: { path: '/usr/bin/adb', source: 'system' } } } };
    }
    if (route === '/v1/devbridge/adb/devices') {
      return { ok: true, status: 200, json: { data: { result_code: 'ok', data: { devices: [{ serial: SERIAL, state: 'device' }] } } } };
    }
    return { ok: true, status: 200, json: { data: { result_code: 'ok', data: { devices: [] } } } };
  };

  window.eval(await readAsset('assets/devhub.js'));
  window.document.getElementById('tab-devhub').classList.add('active');
  window.eval(await readAsset('assets/devhub_workspace.js'));
  window.eval(await readAsset('assets/devhub_capture.js'));
  window.document.getElementById('devhubRefresh').click();
  await settle(window);
  return { dom, window, document: window.document, blobCalls, downloads };
}

const okBlob = (type, filename) => (path, options, window) => ({
  ok: true,
  status: 200,
  blob: new window.Blob(['media'], { type }),
  headers: new window.Headers({ 'Content-Disposition': `attachment; filename="${filename}"` }),
});

test('capture card appears in the Diagnostics view and reveals its tab', async () => {
  const { dom, document } = await boot({ blobResponse: okBlob('image/png', 'x.png') });
  try {
    const grid = document.querySelector('.devhub-workspace-panel[data-view="diagnostics"] .devhub-workspace-grid');
    assert.ok(grid.querySelector('#devhubCaptureCard'));
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.equal(document.querySelector('.devhub-workspace-tab[data-view="diagnostics"]').hidden, false);
  } finally {
    dom.window.close();
  }
});

test('screenshot posts the selected serial and downloads the PNG', async () => {
  const { dom, window, document, blobCalls, downloads } = await boot({
    blobResponse: okBlob('image/png', 'headset-screenshot-20261130-140509.png'),
  });
  try {
    document.getElementById('devhubCaptureScreenshot').click();
    await settle(window);
    assert.equal(blobCalls.length, 1);
    assert.equal(blobCalls[0].path, '/v1/devbridge/adb/capture/screenshot');
    assert.equal(blobCalls[0].options.method, 'POST');
    assert.deepEqual(JSON.parse(blobCalls[0].options.body), { serial: SERIAL });
    assert.equal(downloads.length, 1);
    assert.equal(downloads[0].filename, 'headset-screenshot-20261130-140509.png');
    assert.equal(document.getElementById('devhubCapturePreview').hidden, false);
    assert.equal(document.getElementById('devhubCaptureStatus').dataset.state, 'success');
  } finally {
    dom.window.close();
  }
});

test('recording sends the chosen duration and ignores unexpected filenames', async () => {
  const { dom, window, document, blobCalls, downloads } = await boot({
    blobResponse: okBlob('video/mp4', '../../etc/passwd'),
  });
  try {
    document.getElementById('devhubCaptureDuration').value = '20';
    document.getElementById('devhubCaptureRecord').click();
    await settle(window);
    assert.equal(blobCalls[0].path, '/v1/devbridge/adb/capture/recording');
    assert.deepEqual(JSON.parse(blobCalls[0].options.body), { serial: SERIAL, duration_s: 20 });
    assert.equal(downloads[0].filename, 'headset-recording.mp4');
  } finally {
    dom.window.close();
  }
});

test('oversized captures in the desktop companion explain the browser fallback', async () => {
  const { dom, window, document, downloads } = await boot({
    companion: true,
    blobResponse: () => ({ ok: false, status: 502, blob: null, headers: null }),
  });
  try {
    document.getElementById('devhubCaptureScreenshot').click();
    await settle(window);
    assert.equal(downloads.length, 0);
    const status = document.getElementById('devhubCaptureStatus');
    assert.equal(status.dataset.state, 'error');
    assert.match(status.textContent, /Open the Web Portal in a browser/);
    assert.equal(document.getElementById('devhubCaptureScreenshot').disabled, false);
  } finally {
    dom.window.close();
  }
});
