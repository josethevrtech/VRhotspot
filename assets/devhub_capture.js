(function addDeveloperHubCapture() {
  'use strict';

  const SCREENSHOT_PATH = '/v1/devbridge/adb/capture/screenshot';
  const RECORDING_PATH = '/v1/devbridge/adb/capture/recording';
  const EMPTY_SERIALS = new Set(['', '--', 'no device selected', 'no headset selected']);
  const DURATIONS = [5, 10, 20, 30];
  const FILENAME_RE = /filename="(headset-[A-Za-z0-9-]+\.(?:png|mp4))"/;
  const STATUS_MESSAGES = {
    400: 'The capture request was rejected. Select a connected headset and try again.',
    409: 'The headset could not capture right now, or another recording is still running.',
    502: 'The headset did not return a usable capture. Screen capture may be unavailable on this headset.',
    503: 'ADB is not available. Install the managed ADB tools from the Tools view.',
    504: 'The capture timed out. Check the headset connection and try again.',
  };

  let busy = false;
  let previewUrl = '';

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
    const node = el('devhubCaptureStatus');
    if (!node) return;
    node.textContent = message;
    node.dataset.state = state;
  }

  function setBusy(value) {
    busy = value;
    for (const id of ['devhubCaptureScreenshot', 'devhubCaptureRecord', 'devhubCaptureDuration']) {
      const node = el(id);
      if (node) node.disabled = value;
    }
  }

  function failureMessage(status) {
    if (status === 502 && companionActive()) {
      return 'This capture is too large to pass through the desktop companion. '
        + 'Open the Web Portal in a browser to download screenshots and recordings.';
    }
    if (status === 401 || status === 403) return 'Sign in again to capture the headset screen.';
    return STATUS_MESSAGES[status] || `Capture failed (HTTP ${status || 'unavailable'}).`;
  }

  function filenameFrom(headers, fallback) {
    const header = headers && typeof headers.get === 'function'
      ? headers.get('Content-Disposition') || ''
      : '';
    const match = FILENAME_RE.exec(header);
    return match ? match[1] : fallback;
  }

  function saveBlob(blob, filename) {
    if (typeof window.downloadDiagnosticBlob === 'function') {
      window.downloadDiagnosticBlob(blob, filename);
      return;
    }
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  }

  function showPreview(blob) {
    const image = el('devhubCapturePreview');
    if (!image || typeof URL.createObjectURL !== 'function') return;
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = URL.createObjectURL(blob);
    image.src = previewUrl;
    image.hidden = false;
  }

  async function capture(kind) {
    if (busy) return;
    const serial = selectedSerial();
    if (!serial) {
      setStatus('Select a connected headset first.', 'error');
      return;
    }
    if (typeof window.apiBlob !== 'function') {
      setStatus('Capture is unavailable in this view.', 'error');
      return;
    }
    const duration = Number((el('devhubCaptureDuration') || {}).value || 10);
    const body = kind === 'screenshot' ? { serial } : { serial, duration_s: duration };
    setBusy(true);
    setStatus(
      kind === 'screenshot'
        ? 'Capturing a screenshot...'
        : `Recording for ${duration} seconds. Keep the headset on and awake...`,
      'loading',
    );
    try {
      const response = await window.apiBlob(
        kind === 'screenshot' ? SCREENSHOT_PATH : RECORDING_PATH,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        },
      );
      if (!response || !response.ok || !response.blob) {
        setStatus(failureMessage(response ? response.status : 0), 'error');
        return;
      }
      const filename = filenameFrom(
        response.headers,
        kind === 'screenshot' ? 'headset-screenshot.png' : 'headset-recording.mp4',
      );
      saveBlob(response.blob, filename);
      if (kind === 'screenshot') showPreview(response.blob);
      setStatus(`Saved ${filename}.`, 'success');
    } catch {
      setStatus('Capture failed. Check the daemon connection and try again.', 'error');
    } finally {
      setBusy(false);
    }
  }

  function buildCard() {
    const section = document.createElement('section');
    section.className = 'card';
    section.id = 'devhubCaptureCard';
    const header = document.createElement('div');
    header.className = 'card-header';
    const title = document.createElement('h2');
    title.textContent = 'Screen Capture';
    header.appendChild(title);

    const body = document.createElement('div');
    body.className = 'card-body';
    const actions = document.createElement('div');
    actions.className = 'devhub-actions devhub-capture-actions';

    const screenshot = document.createElement('button');
    screenshot.type = 'button';
    screenshot.className = 'btn primary';
    screenshot.id = 'devhubCaptureScreenshot';
    screenshot.textContent = 'Take Screenshot';
    screenshot.addEventListener('click', () => capture('screenshot'));

    const durationLabel = document.createElement('label');
    durationLabel.className = 'devhub-capture-duration';
    durationLabel.htmlFor = 'devhubCaptureDuration';
    durationLabel.textContent = 'Length';
    const duration = document.createElement('select');
    duration.id = 'devhubCaptureDuration';
    for (const seconds of DURATIONS) {
      const option = document.createElement('option');
      option.value = String(seconds);
      option.textContent = `${seconds} seconds`;
      if (seconds === 10) option.selected = true;
      duration.appendChild(option);
    }
    durationLabel.appendChild(duration);

    const record = document.createElement('button');
    record.type = 'button';
    record.className = 'btn secondary';
    record.id = 'devhubCaptureRecord';
    record.textContent = 'Record Video';
    record.addEventListener('click', () => capture('recording'));

    actions.append(screenshot, durationLabel, record);

    const status = document.createElement('div');
    status.id = 'devhubCaptureStatus';
    status.className = 'small muted mt-12';
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    status.textContent = 'Captures download to this computer. Nothing is kept on the headset.';

    const preview = document.createElement('img');
    preview.id = 'devhubCapturePreview';
    preview.className = 'devhub-capture-preview mt-12';
    preview.alt = 'Latest headset screenshot';
    preview.hidden = true;

    body.append(actions, status, preview);
    section.append(header, body);
    return section;
  }

  function inject() {
    if (el('devhubCaptureCard')) return true;
    const grid = document.querySelector(
      '#devhubWorkspace .devhub-workspace-panel[data-view="diagnostics"] .devhub-workspace-grid',
    );
    if (!grid) return false;
    grid.appendChild(buildCard());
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
