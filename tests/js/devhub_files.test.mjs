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
async function settle(window, times = 6) {
  for (let i = 0; i < times; i += 1) await tick(window);
}

const listing = {
  '/sdcard': [
    { name: 'Download', type: 'directory', size: null, modified: 1764400000 },
    { name: 'notes.txt', type: 'file', size: 2048, modified: 1764500000 },
  ],
  '/sdcard/Download': [
    { name: 'build.log', type: 'file', size: 10, modified: 1764500000 },
  ],
};

async function boot({ companion = false, uploadResults = [], confirmAnswer = true } = {}) {
  const dom = new JSDOM(fixture(), {
    runScripts: 'outside-only',
    pretendToBeVisual: true,
    url: 'http://127.0.0.1:8732/ui',
  });
  const { window } = dom;
  const calls = [];
  const downloads = [];
  const confirms = [];
  window.confirm = (message) => {
    confirms.push(message);
    return confirmAnswer;
  };
  window.companionAuthBridgeAvailable = () => companion;
  window.downloadDiagnosticBlob = (blob, filename) => downloads.push(filename);
  window.apiBlob = async (path, options) => {
    calls.push({ path, options });
    return { ok: true, status: 200, blob: new window.Blob(['x']), headers: new window.Headers() };
  };
  window.api = async (path, options = {}) => {
    const route = String(path).split('?')[0];
    calls.push({ path: route, options });
    if (route === '/v1/devbridge/tools/status') {
      return { ok: true, status: 200, json: { data: { adb: { path: '/usr/bin/adb', source: 'system' } } } };
    }
    if (route === '/v1/devbridge/adb/devices') {
      return { ok: true, status: 200, json: { data: { result_code: 'ok', data: { devices: [{ serial: SERIAL, state: 'device' }] } } } };
    }
    if (route === '/v1/devbridge/adb/files/list') {
      const body = JSON.parse(options.body);
      return {
        ok: true,
        status: 200,
        json: { data: { result_code: 'ok', data: { path: body.path, entries: listing[body.path] || [], truncated: false } } },
      };
    }
    if (route === '/v1/devbridge/adb/files/upload') {
      return uploadResults.shift();
    }
    return { ok: true, status: 200, json: { data: { result_code: 'ok', data: { devices: [] } } } };
  };

  window.eval(await readAsset('assets/devhub.js'));
  window.document.getElementById('tab-devhub').classList.add('active');
  window.eval(await readAsset('assets/devhub_workspace.js'));
  window.eval(await readAsset('assets/devhub_files.js'));
  window.document.getElementById('devhubRefresh').click();
  await settle(window);
  return { dom, window, document: window.document, calls, downloads, confirms };
}

const names = (document) => Array.from(document.querySelectorAll('#devhubFilesList .devhub-files-name'))
  .map((node) => node.textContent);

test('files card lists shared storage for the selected headset and reveals the Files tab', async () => {
  const { dom, window, document, calls } = await boot();
  try {
    assert.ok(document.querySelector('.devhub-workspace-panel[data-view="files"] #devhubFilesCard'));
    await tick(window);
    assert.equal(document.querySelector('.devhub-workspace-tab[data-view="files"]').hidden, false);
    const list = calls.find((call) => call.path === '/v1/devbridge/adb/files/list');
    assert.equal(list.options.method, 'POST');
    assert.deepEqual(JSON.parse(list.options.body), { serial: SERIAL, path: '/sdcard' });
    assert.deepEqual(names(document), ['Download/', 'notes.txt']);
    assert.equal(document.getElementById('devhubFilesUp').disabled, true);
  } finally {
    dom.window.close();
  }
});

test('opening a folder navigates, and Up returns to the parent', async () => {
  const { dom, window, document } = await boot();
  try {
    const open = Array.from(document.querySelectorAll('#devhubFilesList .devhub-files-entry'))
      .find((row) => row.dataset.type === 'directory').querySelector('button');
    open.click();
    await settle(window);
    assert.deepEqual(names(document), ['build.log']);
    assert.equal(document.getElementById('devhubFilesBreadcrumb').textContent, 'sdcard/Download');
    document.getElementById('devhubFilesUp').click();
    await settle(window);
    assert.deepEqual(names(document), ['Download/', 'notes.txt']);
  } finally {
    dom.window.close();
  }
});

test('download posts the full device path and saves under the file name', async () => {
  const { dom, window, document, calls, downloads } = await boot();
  try {
    const row = Array.from(document.querySelectorAll('#devhubFilesList .devhub-files-entry'))
      .find((item) => item.dataset.type === 'file');
    row.querySelector('button').click();
    await settle(window);
    const download = calls.find((call) => call.path === '/v1/devbridge/adb/files/download');
    assert.deepEqual(JSON.parse(download.options.body), { serial: SERIAL, path: '/sdcard/notes.txt' });
    assert.deepEqual(downloads, ['notes.txt']);
  } finally {
    dom.window.close();
  }
});

function chooseFile(window, document, name) {
  const input = document.getElementById('devhubFilesUploadInput');
  const file = new window.File(['data'], name, { type: 'text/plain' });
  Object.defineProperty(input, 'files', { value: [file], configurable: true });
  input.dispatchEvent(new window.Event('change'));
}

test('upload asks before replacing an existing file', async () => {
  const conflict = { ok: false, status: 409, json: { data: { result_code: 'file_exists', stderr: 'a file with that name already exists' } } };
  const ok = { ok: true, status: 200, json: { data: { result_code: 'ok', data: {} } } };
  const { dom, window, document, calls, confirms } = await boot({ uploadResults: [conflict, ok] });
  try {
    chooseFile(window, document, 'notes.txt');
    await settle(window, 8);
    const uploads = calls.filter((call) => call.path === '/v1/devbridge/adb/files/upload');
    assert.equal(uploads.length, 2);
    assert.equal(uploads[0].options.headers['X-VRhotspot-Overwrite'], '0');
    assert.equal(uploads[1].options.headers['X-VRhotspot-Overwrite'], '1');
    assert.equal(uploads[0].options.headers['X-VRhotspot-Dir'], '%2Fsdcard');
    assert.equal(uploads[0].options.headers['X-VRhotspot-File-Name'], 'notes.txt');
    assert.equal(confirms.length, 1);
    assert.match(document.getElementById('devhubFilesStatus').textContent, /item\(s\) in \/sdcard/);
  } finally {
    dom.window.close();
  }
});

test('declining the replace prompt keeps the existing file', async () => {
  const conflict = { ok: false, status: 409, json: { data: { result_code: 'file_exists' } } };
  const { dom, window, document, calls } = await boot({ uploadResults: [conflict], confirmAnswer: false });
  try {
    chooseFile(window, document, 'notes.txt');
    await settle(window, 8);
    assert.equal(calls.filter((call) => call.path === '/v1/devbridge/adb/files/upload').length, 1);
  } finally {
    dom.window.close();
  }
});

test('the desktop companion explains that uploads need the browser', async () => {
  const { dom, window, document, calls } = await boot({ companion: true });
  try {
    chooseFile(window, document, 'notes.txt');
    await settle(window);
    assert.equal(calls.filter((call) => call.path === '/v1/devbridge/adb/files/upload').length, 0);
    assert.match(document.getElementById('devhubFilesStatus').textContent, /browser Web Portal/);
  } finally {
    dom.window.close();
  }
});
