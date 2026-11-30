(function addDeveloperHubFiles() {
  'use strict';

  const LIST_PATH = '/v1/devbridge/adb/files/list';
  const DOWNLOAD_PATH = '/v1/devbridge/adb/files/download';
  const UPLOAD_PATH = '/v1/devbridge/adb/files/upload';
  const ROOT = '/sdcard';
  const SHORTCUTS = [
    ['Shared storage', '/sdcard'],
    ['Downloads', '/sdcard/Download'],
    ['Quest captures', '/sdcard/Oculus'],
    ['App data', '/sdcard/Android/data'],
  ];
  const EMPTY_SERIALS = new Set(['', '--', 'no device selected', 'no headset selected']);
  const UPLOAD_MAX_BYTES = 4 * 1024 * 1024 * 1024;

  let currentPath = ROOT;
  let currentSerial = '';
  let listToken = 0;
  let busy = false;

  function el(id) {
    const doc = window.document;
    return doc ? doc.getElementById(id) : null;
  }

  function selectedSerial() {
    const serial = String((el('devhubSelectedDevice') || {}).textContent || '').trim();
    return EMPTY_SERIALS.has(serial.toLowerCase()) ? '' : serial;
  }

  function companionActive() {
    try {
      return typeof window.companionAuthBridgeAvailable === 'function'
        && !!window.companionAuthBridgeAvailable();
    } catch {
      return false;
    }
  }

  function setStatus(message, state = 'idle') {
    const node = el('devhubFilesStatus');
    if (!node) return;
    node.textContent = message;
    node.dataset.state = state;
  }

  function resultEnvelope(response) {
    return (response && response.json && response.json.data) || {};
  }

  function failureText(response, fallback) {
    const result = resultEnvelope(response);
    if (result.stderr) return String(result.stderr);
    if (result.result_code) return String(result.result_code);
    return response ? `${fallback} (HTTP ${response.status})` : fallback;
  }

  function formatBytes(bytes) {
    if (typeof bytes !== 'number' || bytes < 0) return '';
    const units = ['B', 'KB', 'MB', 'GB'];
    let value = bytes;
    let unit = 0;
    while (value >= 1024 && unit < units.length - 1) {
      value /= 1024;
      unit += 1;
    }
    return `${value.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`;
  }

  function join(dir, name) {
    return dir === '/' ? `/${name}` : `${dir}/${name}`;
  }

  function renderBreadcrumb(path) {
    const crumbs = el('devhubFilesBreadcrumb');
    if (!crumbs) return;
    const fragment = document.createDocumentFragment();
    const parts = path.split('/').filter(Boolean);
    let built = '';
    parts.forEach((part, index) => {
      built += `/${part}`;
      const target = built;
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'devhub-files-crumb';
      button.textContent = part;
      button.addEventListener('click', () => listFolder(target));
      fragment.appendChild(button);
      if (index < parts.length - 1) {
        const sep = document.createElement('span');
        sep.className = 'devhub-files-sep';
        sep.textContent = '/';
        fragment.appendChild(sep);
      }
    });
    crumbs.replaceChildren(fragment);
  }

  function renderEntries(entries, truncated, emptyText = 'This folder is empty.') {
    const list = el('devhubFilesList');
    if (!list) return;
    if (!entries.length) {
      const empty = document.createElement('div');
      empty.className = 'devhub-empty';
      empty.textContent = emptyText;
      list.replaceChildren(empty);
      return;
    }
    const fragment = document.createDocumentFragment();
    for (const entry of entries) {
      const row = document.createElement('div');
      row.className = 'devhub-list-item devhub-files-entry';
      row.dataset.type = entry.type;
      const main = document.createElement('div');
      main.className = 'devhub-list-main';
      const title = document.createElement('div');
      title.className = 'devhub-list-title devhub-files-name';
      title.textContent = entry.type === 'directory' ? `${entry.name}/` : entry.name;
      const meta = document.createElement('div');
      meta.className = 'devhub-list-meta';
      const when = entry.modified ? new Date(entry.modified * 1000).toLocaleString() : '';
      meta.textContent = [entry.type === 'file' ? formatBytes(entry.size) : 'Folder', when]
        .filter(Boolean)
        .join(' · ');
      main.append(title, meta);
      const action = document.createElement('button');
      action.type = 'button';
      action.className = 'btn sm secondary';
      if (entry.type === 'directory' || entry.type === 'link') {
        action.textContent = 'Open';
        action.addEventListener('click', () => listFolder(join(currentPath, entry.name)));
      } else if (entry.type === 'file') {
        action.textContent = 'Download';
        action.addEventListener('click', () => downloadFile(join(currentPath, entry.name), entry.name));
      } else {
        action.textContent = 'Unavailable';
        action.disabled = true;
      }
      row.append(main, action);
      fragment.appendChild(row);
    }
    if (truncated) {
      const note = document.createElement('div');
      note.className = 'devhub-empty';
      note.textContent = 'Only the first 1,000 items are shown.';
      fragment.appendChild(note);
    }
    list.replaceChildren(fragment);
  }

  async function listFolder(path = currentPath) {
    const serial = selectedSerial();
    currentSerial = serial;
    if (!serial) {
      setStatus('Select a connected headset to browse its files.');
      renderEntries([], false, 'No headset selected.');
      return;
    }
    if (typeof window.api !== 'function') return;
    const token = ++listToken;
    setStatus('Loading folder...', 'loading');
    let response;
    try {
      response = await window.api(LIST_PATH, {
        method: 'POST',
        body: JSON.stringify({ serial, path }),
      });
    } catch {
      response = null;
    }
    if (token !== listToken) return;
    if (!response || !response.ok) {
      setStatus(`Could not open ${path}: ${failureText(response, 'request failed')}`, 'error');
      return;
    }
    const data = resultEnvelope(response).data || {};
    currentPath = typeof data.path === 'string' ? data.path : path;
    renderBreadcrumb(currentPath);
    const up = el('devhubFilesUp');
    if (up) up.disabled = currentPath === ROOT;
    renderEntries(Array.isArray(data.entries) ? data.entries : [], !!data.truncated);
    setStatus(`${(data.entries || []).length} item(s) in ${currentPath}.`, 'success');
  }

  async function downloadFile(path, name) {
    if (busy || typeof window.apiBlob !== 'function') return;
    busy = true;
    setStatus(`Downloading ${name}...`, 'loading');
    try {
      const response = await window.apiBlob(DOWNLOAD_PATH, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ serial: currentSerial, path }),
      });
      if (!response || !response.ok || !response.blob) {
        const status = response ? response.status : 0;
        if (status === 502 && companionActive()) {
          setStatus('This file is too large for the desktop companion. Open the Web Portal in a browser to download it.', 'error');
        } else if (status === 413) {
          setStatus('Files larger than 256 MB cannot be downloaded here. Use vr-hotspot-adb or adb pull instead.', 'error');
        } else {
          setStatus(`Download failed (HTTP ${status || 'unavailable'}).`, 'error');
        }
        return;
      }
      if (typeof window.downloadDiagnosticBlob === 'function') {
        window.downloadDiagnosticBlob(response.blob, name);
      }
      setStatus(`Downloaded ${name}.`, 'success');
    } catch {
      setStatus('Download failed. Check the daemon connection and try again.', 'error');
    } finally {
      busy = false;
    }
  }

  async function sendUpload(file, overwrite) {
    return window.api(UPLOAD_PATH, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/octet-stream',
        'X-VRhotspot-Serial': currentSerial,
        'X-VRhotspot-Dir': encodeURIComponent(currentPath),
        'X-VRhotspot-File-Name': encodeURIComponent(file.name),
        'X-VRhotspot-Overwrite': overwrite ? '1' : '0',
      },
      body: file,
    });
  }

  async function uploadFile(file) {
    if (!file || busy) return;
    if (!currentSerial) {
      setStatus('Select a connected headset first.', 'error');
      return;
    }
    if (companionActive()) {
      setStatus('Uploading files is available in the browser Web Portal.', 'error');
      return;
    }
    if (file.size <= 0 || file.size > UPLOAD_MAX_BYTES) {
      setStatus('The file is empty or larger than 4 GB.', 'error');
      return;
    }
    busy = true;
    setStatus(`Uploading ${file.name} to ${currentPath}...`, 'loading');
    try {
      let response = await sendUpload(file, false);
      if (!response.ok && resultEnvelope(response).result_code === 'file_exists') {
        const replace = typeof window.confirm === 'function'
          && window.confirm(`${file.name} already exists in ${currentPath}. Replace it?`);
        if (!replace) {
          setStatus('Upload cancelled; the existing file was kept.');
          return;
        }
        response = await sendUpload(file, true);
      }
      if (!response.ok) {
        setStatus(`Upload failed: ${failureText(response, 'request failed')}`, 'error');
        return;
      }
      setStatus(`Uploaded ${file.name}.`, 'success');
    } catch {
      setStatus('Upload could not reach the VRhotspot daemon.', 'error');
    } finally {
      busy = false;
      const input = el('devhubFilesUploadInput');
      if (input) input.value = '';
    }
    await listFolder(currentPath);
  }

  function buildCard() {
    const section = document.createElement('section');
    section.className = 'card devhub-files-card';
    section.id = 'devhubFilesCard';
    const header = document.createElement('div');
    header.className = 'card-header';
    const title = document.createElement('h2');
    title.textContent = 'Headset Files';
    header.appendChild(title);

    const body = document.createElement('div');
    body.className = 'card-body';

    const shortcuts = document.createElement('div');
    shortcuts.className = 'devhub-actions devhub-files-shortcuts';
    for (const [label, path] of SHORTCUTS) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'btn sm secondary';
      button.textContent = label;
      button.dataset.path = path;
      button.addEventListener('click', () => listFolder(path));
      shortcuts.appendChild(button);
    }

    const nav = document.createElement('div');
    nav.className = 'devhub-files-nav mt-12';
    const up = document.createElement('button');
    up.type = 'button';
    up.className = 'btn sm secondary';
    up.id = 'devhubFilesUp';
    up.textContent = 'Up';
    up.disabled = true;
    up.addEventListener('click', () => {
      const parent = currentPath.slice(0, currentPath.lastIndexOf('/')) || ROOT;
      listFolder(parent.length < ROOT.length ? ROOT : parent);
    });
    const crumbs = document.createElement('div');
    crumbs.id = 'devhubFilesBreadcrumb';
    crumbs.className = 'devhub-files-breadcrumb';
    const refresh = document.createElement('button');
    refresh.type = 'button';
    refresh.className = 'btn sm secondary';
    refresh.id = 'devhubFilesRefresh';
    refresh.textContent = 'Refresh';
    refresh.addEventListener('click', () => listFolder(currentPath));
    nav.append(up, crumbs, refresh);

    const list = document.createElement('div');
    list.id = 'devhubFilesList';
    list.className = 'devhub-list mt-12';

    const upload = document.createElement('div');
    upload.className = 'devhub-files-upload mt-12';
    const input = document.createElement('input');
    input.type = 'file';
    input.id = 'devhubFilesUploadInput';
    input.hidden = true;
    input.addEventListener('change', () => uploadFile(input.files && input.files[0]));
    const choose = document.createElement('button');
    choose.type = 'button';
    choose.className = 'btn primary';
    choose.id = 'devhubFilesUpload';
    choose.textContent = 'Upload File Here';
    choose.addEventListener('click', () => input.click());
    upload.append(choose, input);

    const status = document.createElement('div');
    status.id = 'devhubFilesStatus';
    status.className = 'small muted mt-12';
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    status.textContent = 'Browse the headset\'s shared storage. Files are never deleted from here.';

    body.append(shortcuts, nav, list, upload, status);
    section.append(header, body);
    renderBreadcrumb(ROOT);
    return section;
  }

  function watchDevice() {
    const node = el('devhubSelectedDevice');
    if (!node) return;
    new MutationObserver(() => {
      const serial = selectedSerial();
      if (serial !== currentSerial) {
        currentPath = ROOT;
        void listFolder(ROOT);
      }
    }).observe(node, { childList: true, characterData: true, subtree: true });
  }

  function inject() {
    if (el('devhubFilesCard')) return true;
    const grid = document.querySelector(
      '#devhubWorkspace .devhub-workspace-panel[data-view="files"] .devhub-workspace-grid',
    );
    if (!grid) return false;
    grid.appendChild(buildCard());
    watchDevice();
    const tab = document.querySelector('#devhubWorkspace .devhub-workspace-tab[data-view="files"]');
    if (tab) tab.addEventListener('click', () => listFolder(currentPath));
    return true;
  }

  function start() {
    if (inject()) return;
    const observer = new MutationObserver(() => {
      if (inject()) {
        observer.disconnect();
        document.removeEventListener('devhub:workspace-ready', onReady);
      }
    });
    function onReady() {
      if (inject()) {
        observer.disconnect();
        document.removeEventListener('devhub:workspace-ready', onReady);
      }
    }
    observer.observe(document.documentElement, { childList: true, subtree: true });
    document.addEventListener('devhub:workspace-ready', onReady);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start, { once: true });
  } else {
    start();
  }
})();
