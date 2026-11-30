import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { JSDOM } from 'jsdom';

const ROOT = new URL('../../', import.meta.url);
const readAsset = (path) => readFile(new URL(path, ROOT), 'utf8');

function fixture() {
  return `<!doctype html>
<html><head></head><body>
  <nav><ul class="nav-list"><li class="nav-item" data-tab="logs">Logs</li></ul></nav>
  <main class="content-area"><div id="tab-logs" class="tab-pane"></div></main>
</body></html>`;
}

async function bootWorkspace({ savedView = null } = {}) {
  const dom = new JSDOM(fixture(), {
    runScripts: 'outside-only',
    pretendToBeVisual: true,
    url: 'http://127.0.0.1:8732/ui',
  });
  const { window } = dom;
  if (savedView) window.sessionStorage.setItem('vrhs_devhub_workspace_view', savedView);
  window.api = async () => ({ ok: false, status: 503, json: { data: {} }, raw: '' });
  const events = [];
  window.document.addEventListener('devhub:workspace-ready', () => events.push('ready'));
  window.eval(await readAsset('assets/devhub.js'));
  window.document.getElementById('tab-devhub').classList.add('active');
  window.eval(await readAsset('assets/devhub_workspace.js'));
  assert.ok(window.document.getElementById('devhubWorkspace'), 'workspace injected');
  return { dom, window, document: window.document, events };
}

const tick = (window, ms = 10) => new Promise((resolve) => window.setTimeout(resolve, ms));
const tab = (document, view) => document.querySelector(`.devhub-workspace-tab[data-view="${view}"]`);
const quick = (document, view) => document.querySelector(`.devhub-quick-action[data-view="${view}"]`);
const grid = (document, view) => document.querySelector(
  `.devhub-workspace-panel[data-view="${view}"] .devhub-workspace-grid`,
);

test('extension views stay hidden until a module contributes a card', async () => {
  const { dom, window, document, events } = await bootWorkspace();
  try {
    assert.deepEqual(events, ['ready']);
    for (const view of ['diagnostics', 'files']) {
      assert.ok(grid(document, view), `${view} panel exists`);
      assert.equal(tab(document, view).hidden, true, `${view} tab hidden while empty`);
      assert.equal(quick(document, view).hidden, true, `${view} quick action hidden while empty`);
    }
    for (const view of ['device', 'apps', 'connection', 'tools']) {
      assert.equal(tab(document, view).hidden, false, `${view} tab visible`);
    }

    const card = document.createElement('section');
    card.className = 'card';
    grid(document, 'diagnostics').appendChild(card);
    await tick(window);

    assert.equal(tab(document, 'diagnostics').hidden, false);
    assert.equal(quick(document, 'diagnostics').hidden, false);
    assert.equal(tab(document, 'files').hidden, true, 'files stays hidden');

    tab(document, 'diagnostics').click();
    const panel = document.querySelector('.devhub-workspace-panel[data-view="diagnostics"]');
    assert.equal(panel.hidden, false);
    assert.equal(tab(document, 'diagnostics').getAttribute('aria-selected'), 'true');
  } finally {
    dom.window.close();
  }
});

test('a saved empty extension view falls back to the device view', async () => {
  const { dom, document } = await bootWorkspace({ savedView: 'files' });
  try {
    assert.ok(tab(document, 'device').classList.contains('active'));
    assert.equal(
      document.querySelector('.devhub-workspace-panel[data-view="device"]').hidden,
      false,
    );
    assert.equal(document.querySelector('.devhub-workspace-panel[data-view="files"]').hidden, true);
  } finally {
    dom.window.close();
  }
});
