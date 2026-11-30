from __future__ import annotations

import contextlib
import datetime as dt
from email.message import Message
import io
import json
from pathlib import Path
import subprocess
import threading

import pytest

import vr_hotspotd.devtools.devhub_api as devhub_api
from vr_hotspotd.devtools import adb_cli, capture
from vr_hotspotd.devtools.devhub_api import DevHubAPIHandler


ROOT = Path(__file__).resolve().parents[1]
TOOLS = {"adb": {"path": "/opt/vrhotspot/platform-tools/adb"}}
ADB = "/opt/vrhotspot/platform-tools/adb"
SERIAL = "192.168.68.24:5555"
PNG = capture.PNG_SIGNATURE + b"\x00\x00\x00\rIHDR" + b"\x00" * 32
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
NOW = dt.datetime(2026, 11, 30, 14, 5, 9)


def _completed(argv, *, stdout=b"", stderr=b"", returncode=0):
    return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr=stderr)


def test_screenshot_uses_exec_out_screencap_and_validates_png():
    calls = []

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        return _completed(argv, stdout=PNG)

    media = capture.take_screenshot(SERIAL, tools_status=TOOLS, runner=runner, now=NOW)

    assert calls[0][0] == [ADB, "-s", SERIAL, "exec-out", "screencap", "-p"]
    assert calls[0][1]["shell"] is False
    assert media.content == PNG
    assert media.content_type == "image/png"
    assert media.filename == "headset-screenshot-20261130-140509.png"


def test_screenshot_rejects_non_png_output():
    def runner(argv, **kwargs):
        return _completed(argv, stdout=b"screencap: permission denied")

    with pytest.raises(capture.CaptureError) as excinfo:
        capture.take_screenshot(SERIAL, tools_status=TOOLS, runner=runner)
    assert excinfo.value.result_code == capture.RESULT_INVALID_MEDIA


def test_screenshot_enforces_size_limit(monkeypatch):
    monkeypatch.setattr(capture, "SCREENSHOT_MAX_BYTES", 16)

    def runner(argv, **kwargs):
        return _completed(argv, stdout=PNG)

    with pytest.raises(capture.CaptureError) as excinfo:
        capture.take_screenshot(SERIAL, tools_status=TOOLS, runner=runner)
    assert excinfo.value.result_code == "output_limit_exceeded"


def test_recording_runs_fixed_commands_and_always_cleans_up():
    calls = []

    def runner(argv, **kwargs):
        calls.append((argv, kwargs["timeout"]))
        if "cat" in argv:
            return _completed(argv, stdout=MP4)
        return _completed(argv)

    media = capture.record_screen(SERIAL, "12", tools_status=TOOLS, runner=runner, now=NOW)

    device_path = capture.RECORDING_DEVICE_PATH
    assert [argv for argv, _timeout in calls] == [
        [ADB, "-s", SERIAL, "shell", "screenrecord", "--time-limit", "12",
         "--bit-rate", "8000000", device_path],
        [ADB, "-s", SERIAL, "exec-out", "cat", device_path],
        [ADB, "-s", SERIAL, "shell", "rm", "-f", device_path],
    ]
    assert calls[0][1] == 32.0
    assert media.content == MP4
    assert media.filename == "headset-recording-20261130-140509.mp4"


def test_recording_failure_still_removes_scratch_file():
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        if "screenrecord" in argv:
            return _completed(argv, returncode=1, stderr=b"screenrecord unsupported")
        return _completed(argv)

    with pytest.raises(capture.CaptureError) as excinfo:
        capture.record_screen(SERIAL, 5, tools_status=TOOLS, runner=runner)
    assert "unsupported" in str(excinfo.value)
    assert calls[-1][-3:] == ["rm", "-f", capture.RECORDING_DEVICE_PATH]


def test_recording_rejects_non_mp4_output():
    def runner(argv, **kwargs):
        return _completed(argv, stdout=b"not a video" if "cat" in argv else b"")

    with pytest.raises(capture.CaptureError) as excinfo:
        capture.record_screen(SERIAL, 5, tools_status=TOOLS, runner=runner)
    assert excinfo.value.result_code == capture.RESULT_INVALID_MEDIA


@pytest.mark.parametrize("duration", [0, 31, "10.5", 10.5, True, "ten", "5; reboot"])
def test_recording_rejects_invalid_durations(duration):
    def runner(argv, **kwargs):
        raise AssertionError("nothing may run for an invalid duration")

    with pytest.raises(capture.ADBOperationError):
        capture.record_screen(SERIAL, duration, tools_status=TOOLS, runner=runner)


def test_only_one_recording_runs_at_a_time():
    started = threading.Event()
    release = threading.Event()

    def slow_runner(argv, **kwargs):
        if "screenrecord" in argv:
            started.set()
            release.wait(5)
        return _completed(argv, stdout=MP4 if "cat" in argv else b"")

    worker = threading.Thread(
        target=capture.record_screen,
        args=(SERIAL, 1),
        kwargs={"tools_status": TOOLS, "runner": slow_runner},
    )
    worker.start()
    assert started.wait(5)
    try:
        with pytest.raises(capture.CaptureError) as excinfo:
            capture.record_screen(SERIAL, 1, tools_status=TOOLS, runner=slow_runner)
        assert excinfo.value.result_code == capture.RESULT_BUSY
    finally:
        release.set()
        worker.join(5)


def test_capture_failure_maps_codes():
    assert capture.capture_failure("screenshot", subprocess.TimeoutExpired("adb", 1))[
        "result_code"
    ] == "timeout"
    assert capture.capture_failure(
        "screenshot", capture.ADBOperationError("ADB is not installed")
    )["result_code"] == "tools_unavailable"
    assert capture.capture_failure(
        "screenshot", capture.ADBOperationError("serial contains unsupported characters")
    )["result_code"] == "invalid_request"


def _make_handler(path, body):
    raw = json.dumps(body).encode("utf-8")
    handler = DevHubAPIHandler.__new__(DevHubAPIHandler)
    handler.rfile = io.BytesIO(raw)
    handler.wfile = io.BytesIO()
    handler.headers = Message()
    handler.headers["Content-Length"] = str(len(raw))
    handler.command = "POST"
    handler.request_version = "HTTP/1.1"
    handler.requestline = f"POST {path} HTTP/1.1"
    handler.path = path
    handler._last_code = None
    handler._sent_headers = {}

    def send_response(code, _message=None):
        handler._last_code = code

    handler.send_response = send_response
    handler.send_header = lambda key, value: handler._sent_headers.__setitem__(key, value)
    handler.end_headers = lambda: None
    return handler


def _authorized(monkeypatch, handler):
    monkeypatch.setenv("VR_HOTSPOTD_API_TOKEN", "secret")
    handler.headers["X-Api-Token"] = "secret"
    return handler


def test_screenshot_endpoint_returns_png_attachment(monkeypatch):
    seen = {}

    def fake_screenshot(serial):
        seen["serial"] = serial
        return capture.CaptureMedia(PNG, "image/png", "headset-screenshot-20261130-140509.png")

    monkeypatch.setattr(devhub_api, "take_screenshot", fake_screenshot)
    handler = _authorized(
        monkeypatch,
        _make_handler("/v1/devbridge/adb/capture/screenshot", {"serial": SERIAL}),
    )
    handler.do_POST()

    assert handler._last_code == 200
    assert seen == {"serial": SERIAL}
    assert handler.wfile.getvalue() == PNG
    assert handler._sent_headers["Content-Type"].startswith("image/png")
    assert handler._sent_headers["Content-Disposition"] == (
        'attachment; filename="headset-screenshot-20261130-140509.png"'
    )


def test_recording_endpoint_passes_duration_and_maps_busy(monkeypatch):
    seen = {}

    def fake_record(serial, duration):
        seen.update(serial=serial, duration=duration)
        raise capture.CaptureError(capture.RESULT_BUSY, "another screen recording is already in progress")

    monkeypatch.setattr(devhub_api, "record_screen", fake_record)
    handler = _authorized(
        monkeypatch,
        _make_handler(
            "/v1/devbridge/adb/capture/recording",
            {"serial": SERIAL, "duration_s": 20},
        ),
    )
    handler.do_POST()

    payload = json.loads(handler.wfile.getvalue())
    assert handler._last_code == 409
    assert seen == {"serial": SERIAL, "duration": 20}
    assert payload["result_code"] == "capture_busy"


def test_capture_endpoints_require_authentication(monkeypatch):
    monkeypatch.setenv("VR_HOTSPOTD_API_TOKEN", "secret")

    def forbidden(*args, **kwargs):
        raise AssertionError("capture must not run without authentication")

    monkeypatch.setattr(devhub_api, "take_screenshot", forbidden)
    monkeypatch.setattr(devhub_api, "record_screen", forbidden)
    for path in ("/v1/devbridge/adb/capture/screenshot", "/v1/devbridge/adb/capture/recording"):
        handler = _make_handler(path, {"serial": SERIAL})
        handler.do_POST()
        assert handler._last_code == 401


class _FakeResponse:
    def __init__(self, status, body, headers):
        self.status = status
        self._body = body
        self.headers = headers

    def read(self, limit=-1):
        return self._body if limit < 0 else self._body[:limit]


def _fake_open(status, body, headers, seen):
    @contextlib.contextmanager
    def opener(request, timeout):
        seen["url"] = request.full_url
        seen["method"] = request.get_method()
        seen["body"] = json.loads(request.data)
        seen["token"] = request.get_header("X-api-token")
        yield _FakeResponse(status, body, headers)

    return opener


def test_cli_screenshot_saves_new_private_file(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(
        adb_cli.base_cli,
        "_open_preflight_request",
        _fake_open(
            200,
            PNG,
            {
                "Content-Type": "image/png",
                "Content-Disposition": 'attachment; filename="headset-screenshot-20261130-140509.png"',
            },
            seen,
        ),
    )
    monkeypatch.chdir(tmp_path)

    code = adb_cli.main(["screenshot", "--serial", SERIAL, "--token", "secret"])

    saved = tmp_path / "headset-screenshot-20261130-140509.png"
    assert code == 0
    assert saved.read_bytes() == PNG
    assert (saved.stat().st_mode & 0o777) == 0o600
    assert seen["url"].endswith("/v1/devbridge/adb/capture/screenshot")
    assert seen["method"] == "POST"
    assert seen["body"] == {"serial": SERIAL}

    with pytest.raises(SystemExit):
        adb_cli.main(["screenshot", "--serial", SERIAL, "--token", "secret"])
    assert saved.read_bytes() == PNG


def test_cli_record_sends_duration_and_honors_output(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(
        adb_cli.base_cli,
        "_open_preflight_request",
        _fake_open(200, MP4, {"Content-Type": "video/mp4"}, seen),
    )
    output = tmp_path / "clip.mp4"

    code = adb_cli.main(
        ["record", "--serial", SERIAL, "--duration", "20", "--output", str(output), "--token", "secret"]
    )

    assert code == 0
    assert output.read_bytes() == MP4
    assert seen["body"] == {"serial": SERIAL, "duration_s": 20}


def test_cli_record_rejects_out_of_range_duration():
    with pytest.raises(SystemExit):
        adb_cli.build_parser().parse_args(["record", "--serial", SERIAL, "--duration", "45"])


def test_cli_refuses_unexpected_content_type(monkeypatch, tmp_path):
    monkeypatch.setattr(
        adb_cli.base_cli,
        "_open_preflight_request",
        _fake_open(200, b"<html>", {"Content-Type": "text/html"}, {}),
    )
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):
        adb_cli.main(["screenshot", "--serial", SERIAL, "--token", "secret"])
    assert list(tmp_path.iterdir()) == []


def test_capture_assets_are_loaded_served_and_tested_in_ci():
    loader = (ROOT / "assets" / "field_visibility.js").read_text(encoding="utf-8")
    for asset in ("/assets/devhub_capture.js", "/assets/devhub_capture.css"):
        assert f"'{asset}'" in loader
        assert asset in devhub_api._DEVHUB_ASSET_TYPES
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "tests/js/devhub_capture.test.mjs" in ci
