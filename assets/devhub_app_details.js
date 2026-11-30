(function addDeveloperHubAppDetails() {
  'use strict';

  const DETAILS_PATH = '/v1/devbridge/adb/package-details';
  const HISTORY_PATH = '/v1/devbridge/adb/history';
  const EMPTY_SERIALS = new Set(['', '--', 'no device selected', 'no headset selected']);
  const EMPTY_PACKAGES = new Set(['', '--', 'no package selected']);
  const CONFIRMATIONS = {
    devhubClearData: (pkg) => `Clear all data for ${pkg}? Saved progress, settings, and caches on the headset are deleted. This cannot be undone.`,
    devhubUninstall: (pkg) => `Uninstall ${pkg} from the headset?`,
  };
  const OPERATION_LABELS = {
    install: 'Installed',
    uninstall: 'Uninstalled',
    clear_data: 'Cleared data',
  };

  let detailsKey = '';
  let detailsToken = 0;
  let historySerial = null;
  let historyToken = 0;

  function el(id) {
    // Observers can still fire while a page or test window is being torn down.
    const doc = window.document;
    return doc ? doc.getElementById(id) : null;
  }

  function selectedSerial() {
    const serial = String((el('devhubSelectedDevice') || {}).textContent || '').trim();
    return EMPTY_SERIALS.has(serial.toLowerCase()) ? '' : serial;
  }

  function selectedPackage() {
    const value = String((el('devhubSelectedPackage') || {}).textContent || '').trim();
    return EMPTY_PACKAGES.has(value.toLowerCase()) ? '' : value;
  }

  async function request(path) {
    if (typeof window.api !== 'function') return { ok: false, status: 503, json: null };
    try {
      return await window.api(path);
    } catch {
      return { ok: false, status: 0, json: null };
    }
  }

  function resultData(response) {
    const result = response && response.json && response.json.data;
    return result && result.data && typeof result.data === 'object' ? result.data : {};
  }

  function formatBytes(bytes) {
    if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return 'Unavailable';
    const units = ['B', 'KB', 'MB', 'GB'];
    let value = bytes;
    let unit = 0;
    while (value >= 1024 && unit < units.length - 1) {
      value /= 1024;
      unit += 1;
    }
    return `${value.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`;
  }

  function formatTime(iso) {
    const date = new Date(iso);
    return Number.isNaN(date.getTime()) ? String(iso || '') : date.toLocaleString();
  }

  function card(id, title) {
    const section = document.createElement('section');
    section.className = 'card';
    section.id = id;
    const header = document.createElement('div');
    header.className = 'card-header';
    const heading = document.createElement('h2');
    heading.textContent = title;
    header.appendChild(heading);
    const body = document.createElement('div');
    body.className = 'card-body';
    section.append(header, body);
    return { section, header, body };
  }

  function row(label, id) {
    const item = document.createElement('div');
    item.className = 'devhub-app-detail';
    const name = document.createElement('div');
    name.className = 'devhub-app-detail-label';
    name.textContent = label;
    const value = document.createElement('div');
    value.className = 'devhub-app-detail-value';
    value.id = id;
    value.textContent = '--';
    item.append(name, value);
    return item;
  }

  function setText(id, value) {
    const node = el(id);
    if (node) node.textContent = value === null || value === undefined || value === '' ? 'Unavailable' : String(value);
  }

  function buildDetailsCard() {
    const { section, body } = card('devhubAppDetailsCard', 'App Details');
    const status = document.createElement('div');
    status.id = 'devhubAppDetailsStatus';
    status.className = 'small muted';
    status.textContent = 'Select an installed app to see its details.';

    const grid = document.createElement('div');
    grid.id = 'devhubAppDetailsGrid';
    grid.className = 'devhub-app-details-grid mt-12';
    grid.hidden = true;
    grid.append(
      row('Version', 'devhubAppVersion'),
      row('Version code', 'devhubAppVersionCode'),
      row('Target SDK', 'devhubAppTargetSdk'),
      row('Installed from', 'devhubAppInstaller'),
      row('APK size', 'devhubAppSize'),
      row('First installed', 'devhubAppFirstInstall'),
      row('Last updated', 'devhubAppLastUpdate'),
    );

    const permissions = document.createElement('details');
    permissions.id = 'devhubAppPermissions';
    permissions.className = 'devhub-app-permissions mt-12';
    permissions.hidden = true;
    const summary = document.createElement('summary');
    summary.id = 'devhubAppPermissionsSummary';
    summary.textContent = 'Permissions';
    const list = document.createElement('ul');
    list.id = 'devhubAppPermissionsList';
    list.className = 'devhub-app-permission-list';
    permissions.append(summary, list);

    body.append(status, grid, permissions);
    return section;
  }

  function buildHistoryCard() {
    const { section, header, body } = card('devhubAppHistoryCard', 'Recent App Activity');
    const refresh = document.createElement('button');
    refresh.type = 'button';
    refresh.className = 'btn sm secondary';
    refresh.id = 'devhubAppHistoryRefresh';
    refresh.textContent = 'Refresh';
    refresh.addEventListener('click', () => loadHistory(true));
    header.appendChild(refresh);
    const list = document.createElement('div');
    list.id = 'devhubAppHistoryList';
    list.className = 'devhub-list';
    body.appendChild(list);
    return section;
  }

  function renderPermissions(permissions, truncated) {
    const wrapper = el('devhubAppPermissions');
    const list = el('devhubAppPermissionsList');
    if (!wrapper || !list) return;
    const items = Array.isArray(permissions) ? permissions : [];
    const granted = items.filter((item) => item.granted === true).length;
    const denied = items.filter((item) => item.granted === false).length;
    el('devhubAppPermissionsSummary').textContent =
      `Permissions: ${items.length}${truncated ? '+' : ''} requested, ${granted} granted, ${denied} denied`;
    const fragment = document.createDocumentFragment();
    for (const item of items) {
      const li = document.createElement('li');
      const name = document.createElement('span');
      name.textContent = String(item.name || '');
      const state = document.createElement('span');
      state.className = 'devhub-app-permission-state';
      if (item.granted === true) {
        state.textContent = 'Granted';
        state.dataset.state = 'granted';
      } else if (item.granted === false) {
        state.textContent = 'Denied';
        state.dataset.state = 'denied';
      } else {
        state.textContent = 'Requested';
        state.dataset.state = 'requested';
      }
      li.append(name, state);
      fragment.appendChild(li);
    }
    list.replaceChildren(fragment);
    wrapper.hidden = items.length === 0;
  }

  async function loadDetails(force = false) {
    const serial = selectedSerial();
    const pkg = selectedPackage();
    const key = serial && pkg ? `${serial}\n${pkg}` : '';
    if (!force && key === detailsKey) return;
    detailsKey = key;
    const token = ++detailsToken;
    const status = el('devhubAppDetailsStatus');
    const grid = el('devhubAppDetailsGrid');
    if (!status || !grid) return;
    if (!key) {
      status.textContent = 'Select an installed app to see its details.';
      grid.hidden = true;
      renderPermissions([], false);
      return;
    }
    status.textContent = 'Loading app details...';
    const query = new URLSearchParams({ serial, package: pkg });
    const response = await request(`${DETAILS_PATH}?${query.toString()}`);
    if (token !== detailsToken) return;
    const data = resultData(response);
    if (!response.ok || !data.found) {
      status.textContent = data.found === false
        ? 'This app is not installed for the current headset user.'
        : 'App details are unavailable right now.';
      grid.hidden = true;
      renderPermissions([], false);
      return;
    }
    status.textContent = '';
    grid.hidden = false;
    setText('devhubAppVersion', data.version_name);
    setText('devhubAppVersionCode', data.version_code);
    setText('devhubAppTargetSdk', data.target_sdk);
    setText('devhubAppInstaller', data.installer || 'Sideloaded or unknown');
    setText('devhubAppSize', formatBytes(data.apk_size_bytes));
    setText('devhubAppFirstInstall', data.first_install_time);
    setText('devhubAppLastUpdate', data.last_update_time);
    renderPermissions(data.permissions, !!data.permissions_truncated);
  }

  function renderHistory(entries) {
    const list = el('devhubAppHistoryList');
    if (!list) return;
    if (!entries.length) {
      const empty = document.createElement('div');
      empty.className = 'devhub-empty';
      empty.textContent = 'No app changes since VRhotspot started.';
      list.replaceChildren(empty);
      return;
    }
    const fragment = document.createDocumentFragment();
    for (const entry of entries) {
      const item = document.createElement('div');
      item.className = 'devhub-list-item devhub-app-history-item';
      item.dataset.success = entry.success ? 'true' : 'false';
      const main = document.createElement('div');
      main.className = 'devhub-list-main';
      const title = document.createElement('div');
      title.className = 'devhub-list-title devhub-app-history-subject';
      title.textContent = entry.package || entry.apk_name || 'Unknown app';
      const meta = document.createElement('div');
      meta.className = 'devhub-list-meta';
      const label = OPERATION_LABELS[entry.operation] || entry.operation;
      meta.textContent = `${entry.success ? label : `${label} (failed: ${entry.result_code})`} · ${formatTime(entry.timestamp)}`;
      main.append(title, meta);
      item.appendChild(main);
      fragment.appendChild(item);
    }
    list.replaceChildren(fragment);
  }

  async function loadHistory(force = false) {
    const serial = selectedSerial();
    if (!force && serial === historySerial) return;
    historySerial = serial;
    const token = ++historyToken;
    const path = serial ? `${HISTORY_PATH}?${new URLSearchParams({ serial }).toString()}` : HISTORY_PATH;
    const response = await request(path);
    if (token !== historyToken) return;
    renderHistory(response.ok && Array.isArray(resultData(response).entries) ? resultData(response).entries : []);
  }

  function addSearch() {
    const list = el('devhubPackageList');
    if (!list || el('devhubPackageSearch')) return;
    const field = document.createElement('div');
    field.className = 'devhub-field devhub-package-search mt-12';
    const label = document.createElement('label');
    label.htmlFor = 'devhubPackageSearch';
    label.textContent = 'Search apps';
    const input = document.createElement('input');
    input.id = 'devhubPackageSearch';
    input.type = 'search';
    input.placeholder = 'Filter by package name';
    input.autocomplete = 'off';
    input.addEventListener('input', applySearch);
    field.append(label, input);
    list.parentNode.insertBefore(field, list);
    new MutationObserver(applySearch).observe(list, { childList: true });
  }

  function applySearch() {
    const input = el('devhubPackageSearch');
    const list = el('devhubPackageList');
    if (!input || !list) return;
    const query = input.value.trim().toLowerCase();
    let shown = 0;
    let total = 0;
    list.querySelectorAll('.devhub-list-item').forEach((item) => {
      const title = item.querySelector('.devhub-list-title');
      const name = title ? title.textContent.toLowerCase() : '';
      const match = !query || name.includes(query);
      item.hidden = !match;
      total += 1;
      if (match) shown += 1;
    });
    let note = el('devhubPackageSearchEmpty');
    if (query && total && !shown) {
      if (!note) {
        note = document.createElement('div');
        note.id = 'devhubPackageSearchEmpty';
        note.className = 'devhub-empty';
        note.textContent = 'No installed apps match this search.';
        list.appendChild(note);
      }
    } else if (note) {
      note.remove();
    }
  }

  function confirmDestructive(event) {
    const target = event.target && event.target.closest
      ? event.target.closest('#devhubClearData, #devhubUninstall')
      : null;
    if (!target) return;
    const pkg = String((el('devhubPackageName') || {}).value || selectedPackage()).trim();
    if (!pkg) return;
    const privacy = document.documentElement.classList.contains('devhub-privacy-active');
    const message = CONFIRMATIONS[target.id](privacy ? 'this app' : pkg);
    if (typeof window.confirm === 'function' && window.confirm(message)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
  }

  function watchSources() {
    const sync = () => {
      void loadDetails();
      void loadHistory();
    };
    for (const id of ['devhubSelectedDevice', 'devhubSelectedPackage']) {
      const node = el(id);
      if (node) new MutationObserver(sync).observe(node, { childList: true, characterData: true, subtree: true });
    }
    const feedback = el('devhubFeedback');
    if (feedback) {
      new MutationObserver(() => {
        if (feedback.dataset.state === 'success' || feedback.dataset.state === 'error') {
          void loadHistory(true);
          if (/install|uninstall|clear/i.test(feedback.textContent || '')) void loadDetails(true);
        }
      }).observe(feedback, { attributes: true, attributeFilter: ['data-state'], childList: true, characterData: true, subtree: true });
    }
    sync();
  }

  function inject() {
    if (el('devhubAppDetailsCard')) return true;
    const grid = document.querySelector(
      '#devhubWorkspace .devhub-workspace-panel[data-view="apps"] .devhub-workspace-grid',
    );
    if (!grid || !el('devhubPackageList')) return false;
    addSearch();
    grid.append(buildDetailsCard(), buildHistoryCard());
    document.addEventListener('click', confirmDestructive, true);
    watchSources();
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
    observer.observe(document.documentElement, { childList: true, subtree: true });
    document.addEventListener('devhub:workspace-ready', onReady);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start, { once: true });
  } else {
    start();
  }
})();
