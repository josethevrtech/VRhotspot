import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { JSDOM } from 'jsdom';

const ROOT = new URL('../../', import.meta.url);
const SERIAL = '192.168.68.24:5555';

function fixture({ withWorkspace = true } = {}) {
  const workspace = withWorkspace
    ? `<div id="devhubWorkspace">
         <div class="devhub-workspace-panel" data-view="diagnostics"><div class="devhub-workspace-grid"></div></div>
       </div>`
    : '';
  return `<!doctype html><html><head></head><body>
    <div id="tab-devhub" class="tab-pane active">
      <span id="devhubSelectedDevice">${SERIAL}</span>
      ${workspace}
    </div>
  </body></html>`;
}

function okResponse(data) {
  return { ok: true, status: 200, json: { result_code: 'ok', data: { result_code: 'ok', data } }, raw: '' };
}

async function boot({ withWorkspace = true, responses = [] } = {}) {
  const dom = new JSDOM(fixture({ withWorkspace }), {
    runScripts: 'outside-only',
    pretendToBeVisual: true,
    url: 'http://127.0.0.1:8732/ui',
  });
  const { window } = dom;
  const calls = [];
  const queue = [...responses];
  window.api = async (path, opts = {}) => {
    calls.push({ path, opts, body: opts.body ? JSON.parse(opts.body) : null });
    return queue.length ? queue.shift() : okResponse({ entries: [], cursor: null });
  };
  window.confirmAnswers = [];
  window.confirm = () => (window.confirmAnswers.length ? window.confirmAnswers.shift() : false);
  window.eval(await readFile(new URL('assets/devhub_logcat.js', ROOT), 'utf8'));
  return { dom, window, document: window.document, calls };
}

const tick = (window, ms = 10) => new Promise((resolve) => window.setTimeout(resolve, ms));
const click = (document, id) => document.getElementById(id).click();
const lines = (document) => Array.from(document.querySelectorAll('#devhubLogcatOutput .devhub-logcat-line'))
  .map((node) => node.textContent);

test('adds the card to the diagnostics grid and collects nothing until asked', async () => {
  const { dom, window, document, calls } = await boot();
  try {
    await tick(window, 50);
    const card = document.querySelector('.devhub-workspace-panel[data-view="diagnostics"] #devhubLogcatCard');
    assert.ok(card, 'logcat card appended into the diagnostics grid');
    assert.equal(calls.length, 0, 'no logcat request without a user action');
  } finally {
    dom.window.close();
  }
});

test('waits for the workspace-ready event when loaded before the workspace', async () => {
  const { dom, window, document } = await boot({ withWorkspace: false });
  try {
    assert.equal(document.getElementById('devhubLogcatCard'), null);
    const workspace = document.createElement('div');
    workspace.id = 'devhubWorkspace';
    workspace.innerHTML = '<div class="devhub-workspace-panel" data-view="diagnostics"><div class="devhub-workspace-grid"></div></div>';
    document.getElementById('tab-devhub').appendChild(workspace);
    document.dispatchEvent(new window.CustomEvent('devhub:workspace-ready'));
    await tick(window);
    assert.ok(document.querySelector('[data-view="diagnostics"] #devhubLogcatCard'));
  } finally {
    dom.window.close();
  }
});

test('snapshot posts filters in the body and renders entries as text', async () => {
  const { dom, window, document, calls } = await boot({
    responses: [okResponse({
      entries: [
        { ts: '1764538000.101', pid: 1234, tid: 1250, level: 'W', tag: 'Unity', message: '<img src=x onerror=alert(1)>' },
        { raw: '\tat com.example.Foo.bar(Foo.java:10)' },
      ],
      cursor: '1764538000.101',
    })],
  });
  try {
    document.getElementById('devhubLogcatLevel').value = 'W';
    document.getElementById('devhubLogcatText').value = 'unity';
    click(document, 'devhubLogcatSnapshot');
    await tick(window);

    assert.equal(calls[0].path, '/v1/devbridge/adb/logcat');
    assert.equal(calls[0].opts.method, 'POST');
    assert.deepEqual(calls[0].body, { serial: SERIAL, level: 'W', lines: 500, text: 'unity' });
    const rendered = lines(document);
    assert.equal(rendered.length, 2);
    assert.match(rendered[0], /W Unity: <img src=x onerror=alert\(1\)>$/);
    assert.equal(document.querySelector('#devhubLogcatOutput img'), null, 'log text never becomes markup');
  } finally {
    dom.window.close();
  }
});

test('live polling sends the cursor and drops duplicates at the cursor timestamp', async () => {
  const first = { ts: '1764538000.101', pid: 1, tid: 1, level: 'I', tag: 'A', message: 'one' };
  const second = { ts: '1764538000.205', pid: 1, tid: 1, level: 'I', tag: 'A', message: 'two' };
  const { dom, window, document, calls } = await boot({
    responses: [
      okResponse({ entries: [first], cursor: first.ts }),
      okResponse({ entries: [first, second], cursor: second.ts }),
    ],
  });
  try {
    click(document, 'devhubLogcatLive');
    await tick(window);
    assert.equal(document.getElementById('devhubLogcatLive').textContent, 'Pause');
    await tick(window, 2100);

    assert.equal(calls[1].body.since, first.ts);
    assert.equal(lines(document).length, 2, 'repeated entry at the cursor is not shown twice');

    click(document, 'devhubLogcatLive');
    const callCount = calls.length;
    await tick(window, 2100);
    assert.equal(calls.length, callCount, 'paused view stops polling');
  } finally {
    dom.window.close();
  }
});

test('invalid package names are rejected before any request', async () => {
  const { dom, window, document, calls } = await boot();
  try {
    document.getElementById('devhubLogcatPackage').value = 'not a package';
    click(document, 'devhubLogcatSnapshot');
    await tick(window);
    assert.equal(calls.length, 0);
    assert.match(document.getElementById('devhubLogcatStatus').textContent, /package name/);
  } finally {
    dom.window.close();
  }
});

test('clearing headset logs requires confirmation and sends confirm=true', async () => {
  const { dom, window, document, calls } = await boot();
  try {
    window.confirmAnswers.push(false);
    click(document, 'devhubLogcatClearDevice');
    await tick(window);
    assert.equal(calls.length, 0, 'declined confirmation sends nothing');

    window.confirmAnswers.push(true);
    click(document, 'devhubLogcatClearDevice');
    await tick(window);
    assert.equal(calls[0].path, '/v1/devbridge/adb/logcat/clear');
    assert.deepEqual(calls[0].body, { serial: SERIAL, confirm: true });
  } finally {
    dom.window.close();
  }
});

test('crash view lists crash buffer and ANR records', async () => {
  const { dom, window, document, calls } = await boot({
    responses: [okResponse({
      crashes: [{ ts: '1764538002.000', pid: 2, tid: 2, level: 'E', tag: 'AndroidRuntime', message: 'FATAL EXCEPTION: main' }],
      anrs: [{ ts: '1764538003.000', pid: 1000, tid: 1100, level: 'I', tag: 'am_anr', message: '[0,2222,com.example.app]' }],
    })],
  });
  try {
    click(document, 'devhubLogcatCrashes');
    await tick(window);
    assert.equal(calls[0].path, `/v1/devbridge/adb/logcat/crashes?serial=${encodeURIComponent(SERIAL)}`);
    const rendered = lines(document).join('\n');
    assert.match(rendered, /FATAL EXCEPTION/);
    assert.match(rendered, /am_anr/);
  } finally {
    dom.window.close();
  }
});

test('a cursor reset adds a skipped-lines marker and status note', async () => {
  const older = { ts: '1764538000.101', pid: 1, tid: 1, level: 'I', tag: 'A', message: 'older' };
  const newest = { ts: '1764538099.000', pid: 1, tid: 1, level: 'I', tag: 'A', message: 'newest' };
  const { dom, window, document, calls } = await boot({
    responses: [
      okResponse({ entries: [older], cursor: older.ts }),
      okResponse({ entries: [newest], cursor: newest.ts, truncated: true, cursor_reset: true }),
    ],
  });
  try {
    click(document, 'devhubLogcatSnapshot');
    await tick(window);
    click(document, 'devhubLogcatSnapshot');
    await tick(window);

    assert.equal(calls[1].body.since, older.ts);
    const rendered = lines(document);
    assert.equal(rendered.length, 3);
    assert.match(rendered[1], /Skipped older lines/);
    assert.match(rendered[2], /newest$/);
    assert.match(document.getElementById('devhubLogcatStatus').textContent, /skipped older lines/);
  } finally {
    dom.window.close();
  }
});
