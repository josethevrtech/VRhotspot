import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { JSDOM } from 'jsdom';

const ROOT = new URL('../../', import.meta.url);
const readAsset = (path) => readFile(new URL(path, ROOT), 'utf8');

const SERIAL = '192.168.68.24:5555';
const APP = 'com.example.xrtraining';
const OTHER = 'com.vendor.utility';

const ok = (data, extra = {}) => ({
  ok: true,
  status: 200,
  json: { data: { result_code: 'ok', success: true, data, ...extra } },
  raw: '',
});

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

async function boot({ history = [], confirmAnswer = true } = {}) {
  const dom = new JSDOM(fixture(), {
    runScripts: 'outside-only',
    pretendToBeVisual: true,
    url: 'http://127.0.0.1:8732/ui',
  });
  const { window } = dom;
  const calls = [];
  const confirms = [];
  window.confirm = (message) => {
    confirms.push(message);
    return confirmAnswer;
  };
  const routes = {
    '/v1/devbridge/tools/status': () => ok({ adb: { path: '/usr/bin/adb', source: 'system' } }),
    '/v1/devbridge/devices': () => ok({ devices: [] }),
    '/v1/devbridge/adb/version': () => ok({}, { stdout: 'Android Debug Bridge version 1.0.41' }),
    '/v1/devbridge/adb/devices': () => ok({ devices: [{ serial: SERIAL, state: 'device' }] }),
    '/v1/devbridge/adb/packages': () => ok({ packages: [APP, OTHER] }),
    '/v1/devbridge/adb/package-details': () => ok({
      found: true,
      version_name: '1.4.2',
      version_code: 42,
      target_sdk: 32,
      installer: null,
      apk_size_bytes: 52428800,
      first_install_time: '2026-11-01 10:22:33',
      last_update_time: '2026-11-20 08:12:01',
      permissions: [
        { name: 'android.permission.INTERNET', requested: true, granted: true, kind: 'install' },
        { name: 'android.permission.RECORD_AUDIO', requested: true, granted: false, kind: 'runtime' },
      ],
      permissions_truncated: false,
    }),
    '/v1/devbridge/adb/history': () => ok({ entries: history }),
    '/v1/devbridge/adb/uninstall': () => ok({ serial: SERIAL, package: APP }),
  };
  window.api = async (path, options = {}) => {
    const route = String(path).split('?')[0];
    calls.push({ route, path: String(path), method: options.method || 'GET' });
    const handler = routes[route];
    if (!handler) throw new Error(`Unexpected request: ${route}`);
    return handler();
  };

  window.eval(await readAsset('assets/devhub.js'));
  window.document.getElementById('tab-devhub').classList.add('active');
  window.eval(await readAsset('assets/devhub_workspace.js'));
  window.eval(await readAsset('assets/devhub_app_details.js'));
  window.document.getElementById('devhubRefresh').click();
  await settle(window);
  return { dom, window, document: window.document, calls, confirms };
}

async function loadAndSelect(window, document, pkg = APP) {
  document.getElementById('devhubLoadPackages').click();
  await settle(window);
  const row = Array.from(document.querySelectorAll('#devhubPackageList .devhub-list-item'))
    .find((item) => item.querySelector('.devhub-list-title').textContent === pkg);
  row.querySelector('button').click();
  await settle(window);
}

test('app details card shows version, size, installer, and permissions for the selected app', async () => {
  const { dom, window, document, calls } = await boot();
  try {
    const appsGrid = document.querySelector('.devhub-workspace-panel[data-view="apps"] .devhub-workspace-grid');
    assert.ok(appsGrid.querySelector('#devhubAppDetailsCard'), 'details card in Apps view');
    assert.ok(appsGrid.querySelector('#devhubAppHistoryCard'), 'history card in Apps view');

    await loadAndSelect(window, document);

    const detailCall = calls.find((call) => call.route === '/v1/devbridge/adb/package-details');
    assert.ok(detailCall, 'details requested');
    const query = new URL(detailCall.path, 'http://x').searchParams;
    assert.equal(query.get('serial'), SERIAL);
    assert.equal(query.get('package'), APP);

    assert.equal(document.getElementById('devhubAppDetailsGrid').hidden, false);
    assert.equal(document.getElementById('devhubAppVersion').textContent, '1.4.2');
    assert.equal(document.getElementById('devhubAppVersionCode').textContent, '42');
    assert.equal(document.getElementById('devhubAppInstaller').textContent, 'Sideloaded or unknown');
    assert.equal(document.getElementById('devhubAppSize').textContent, '50.0 MB');
    assert.equal(
      document.getElementById('devhubAppPermissionsSummary').textContent,
      'Permissions: 2 requested, 1 granted, 1 denied',
    );
  } finally {
    dom.window.close();
  }
});

test('search filters the installed app list', async () => {
  const { dom, window, document } = await boot();
  try {
    document.getElementById('devhubLoadPackages').click();
    await settle(window);
    const search = document.getElementById('devhubPackageSearch');
    assert.ok(search, 'search field injected');

    search.value = 'vendor';
    search.dispatchEvent(new window.Event('input'));
    const visible = () => Array.from(document.querySelectorAll('#devhubPackageList .devhub-list-item'))
      .filter((item) => !item.hidden)
      .map((item) => item.querySelector('.devhub-list-title').textContent);
    assert.deepEqual(visible(), [OTHER]);

    search.value = 'nothing-matches';
    search.dispatchEvent(new window.Event('input'));
    assert.deepEqual(visible(), []);
    assert.ok(document.getElementById('devhubPackageSearchEmpty'));

    search.value = '';
    search.dispatchEvent(new window.Event('input'));
    assert.deepEqual(visible(), [APP, OTHER]);
    assert.equal(document.getElementById('devhubPackageSearchEmpty'), null);
  } finally {
    dom.window.close();
  }
});

test('uninstall asks for confirmation and a cancel sends nothing', async () => {
  const { dom, window, document, calls, confirms } = await boot({ confirmAnswer: false });
  try {
    await loadAndSelect(window, document);
    document.getElementById('devhubUninstall').click();
    await settle(window);
    assert.equal(confirms.length, 1);
    assert.match(confirms[0], /Uninstall com\.example\.xrtraining/);
    assert.ok(!calls.some((call) => call.route === '/v1/devbridge/adb/uninstall'));
  } finally {
    dom.window.close();
  }
});

test('confirmed uninstall proceeds and refreshes recent activity', async () => {
  const history = [];
  const { dom, window, document, calls, confirms } = await boot({ history });
  try {
    await loadAndSelect(window, document);
    const before = calls.filter((call) => call.route === '/v1/devbridge/adb/history').length;
    history.push({
      timestamp: '2026-11-30T12:00:00+00:00',
      operation: 'uninstall',
      serial: SERIAL,
      package: APP,
      apk_name: null,
      success: true,
      result_code: 'ok',
    });
    document.getElementById('devhubUninstall').click();
    await settle(window, 8);
    assert.equal(confirms.length, 1);
    assert.ok(calls.some((call) => call.route === '/v1/devbridge/adb/uninstall' && call.method === 'POST'));
    assert.ok(calls.filter((call) => call.route === '/v1/devbridge/adb/history').length > before);
    const subject = document.querySelector('#devhubAppHistoryList .devhub-app-history-subject');
    assert.equal(subject.textContent, APP);
    assert.match(
      document.querySelector('#devhubAppHistoryList .devhub-list-meta').textContent,
      /^Uninstalled · /,
    );
  } finally {
    dom.window.close();
  }
});

test('privacy mode keeps the app name out of the confirmation text', async () => {
  const { dom, window, document, confirms } = await boot({ confirmAnswer: false });
  try {
    await loadAndSelect(window, document);
    document.documentElement.classList.add('devhub-privacy-active');
    document.getElementById('devhubClearData').click();
    await settle(window);
    assert.equal(confirms.length, 1);
    assert.ok(!confirms[0].includes(APP), confirms[0]);
    assert.match(confirms[0], /Clear all data for this app\?/);
  } finally {
    dom.window.close();
  }
});
