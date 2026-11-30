from __future__ import annotations

import io
import json
import logging
import subprocess
from email.message import Message

import pytest

from vr_hotspotd import cli as base_cli
from vr_hotspotd.devtools import adb_cli
import vr_hotspotd.devtools.devhub_api as devhub_api
from vr_hotspotd.devtools.adb_operations import execute_adb_operation
from vr_hotspotd.devtools.devhub_api import DevHubAPIHandler
from vr_hotspotd.devtools.logcat import parse_logcat_lines


ADB = "/opt/vrhotspot/platform-tools/adb"
TOOLS = {"adb": {"path": ADB}}
SERIAL = "192.168.68.24:5555"
PACKAGE = "com.example.xrtraining"
LOGCAT_PREFIX = [ADB, "-s", SERIAL, "logcat", "-d", "-v", "epoch", "-v", "threadtime"]

# Captured from a Quest 3 (Horizon OS) with `logcat -d -v epoch -v threadtime`.
SAMPLE = (
    "--------- beginning of main\n"
    "  1764538000.101  1234  1250 I VrApi   : FPS=72/72,Prd=36ms,Tear=0,Early=0,Stale=0\n"
    "  1764538000.205  1234  1251 W Unity   : Shader fallback used for Lit\n"
    "--------- beginning of system\n"
    "  1764538001.010   987   999 E ActivityManager: ANR in com.example.xrtraining\n"
    "\tat com.example.Foo.bar(Foo.java:10)\n"
    "  1764538001.500  1234  1250 D OVRPlugin: frame submitted\n"
)


def _completed(argv, *, stdout=b"", stderr=b"", returncode=0):
    return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr=stderr)


class _Recorder:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append({"argv": argv, "kwargs": kwargs})
        stdout, returncode = self.responses.pop(0)
        return _completed(argv, stdout=stdout.encode("utf-8"), returncode=returncode)


# --- parser ---------------------------------------------------------------


def test_parser_extracts_threadtime_fields_and_keeps_unparsed_lines():
    entries = parse_logcat_lines(SAMPLE)

    assert entries[0] == {
        "ts": "1764538000.101",
        "pid": 1234,
        "tid": 1250,
        "level": "I",
        "tag": "VrApi",
        "message": "FPS=72/72,Prd=36ms,Tear=0,Early=0,Stale=0",
    }
    assert entries[2]["tag"] == "ActivityManager"
    assert entries[3] == {"raw": "\tat com.example.Foo.bar(Foo.java:10)"}
    assert len(entries) == 5
    assert all("beginning of" not in json.dumps(entry) for entry in entries)


# --- operations -----------------------------------------------------------


def test_snapshot_builds_bounded_dump_argv_and_returns_cursor():
    runner = _Recorder([(SAMPLE, 0)])

    result = execute_adb_operation(
        "logcat",
        {"serial": SERIAL, "lines": 300, "level": "d"},
        tools_status=TOOLS,
        runner=runner,
    )

    assert result["success"] is True
    assert runner.calls[0]["argv"] == [*LOGCAT_PREFIX, "-t", "300", "*:D"]
    assert runner.calls[0]["kwargs"]["shell"] is False
    data = result["data"]
    assert data["level"] == "D"
    assert data["cursor"] == "1764538001.500"
    assert len(data["entries"]) == 5
    assert result["stdout"] == ""


def test_snapshot_polls_incrementally_from_cursor():
    runner = _Recorder([(SAMPLE, 0)])

    result = execute_adb_operation(
        "logcat",
        {"serial": SERIAL, "since": "1764538000.101"},
        tools_status=TOOLS,
        runner=runner,
    )

    assert result["success"] is True
    assert runner.calls[0]["argv"] == [*LOGCAT_PREFIX, "-T", "1764538000.101", "*:V"]


def test_snapshot_resolves_package_to_pid_with_pidof():
    runner = _Recorder([("1234\n", 0), (SAMPLE, 0)])

    result = execute_adb_operation(
        "logcat",
        {"serial": SERIAL, "package": PACKAGE},
        tools_status=TOOLS,
        runner=runner,
    )

    assert runner.calls[0]["argv"] == [ADB, "-s", SERIAL, "shell", "pidof", PACKAGE]
    assert runner.calls[1]["argv"] == [*LOGCAT_PREFIX, "-t", "500", "--pid=1234", "*:V"]
    assert result["data"]["pid"] == 1234
    assert result["data"]["package_running"] is True


def test_snapshot_reports_package_not_running_without_dumping_logs():
    runner = _Recorder([("", 1)])

    result = execute_adb_operation(
        "logcat",
        {"serial": SERIAL, "package": PACKAGE},
        tools_status=TOOLS,
        runner=runner,
    )

    assert result["success"] is True
    assert result["data"]["package_running"] is False
    assert result["data"]["entries"] == []
    assert len(runner.calls) == 1


def test_text_filter_is_applied_in_python_never_in_argv():
    runner = _Recorder([(SAMPLE, 0)])
    needle = "shader; rm -rf / $(reboot)"

    result = execute_adb_operation(
        "logcat",
        {"serial": SERIAL, "text": "SHADER"},
        tools_status=TOOLS,
        runner=runner,
    )
    assert [entry["tag"] for entry in result["data"]["entries"]] == ["Unity"]

    runner = _Recorder([(SAMPLE, 0)])
    execute_adb_operation("logcat", {"serial": SERIAL, "text": needle}, tools_status=TOOLS, runner=runner)
    assert all(needle not in part for part in runner.calls[0]["argv"])


def test_snapshot_keeps_only_the_newest_entries_up_to_the_cap():
    runner = _Recorder([(SAMPLE, 0)])

    result = execute_adb_operation(
        "logcat",
        {"serial": SERIAL, "since": "1764538000.000", "lines": 2},
        tools_status=TOOLS,
        runner=runner,
    )

    assert result["data"]["truncated"] is True
    assert [entry.get("tag") for entry in result["data"]["entries"]] == [None, "OVRPlugin"]


@pytest.mark.parametrize(
    "request_values",
    (
        {"lines": 0},
        {"lines": 5000},
        {"lines": True},
        {"level": "X"},
        {"since": "11-30 16:45:01.123"},
        {"since": "1764538000"},
        {"pid": "12; reboot"},
        {"package": "not a package"},
        {"package": PACKAGE, "pid": 5},
        {"text": "x" * 201},
    ),
)
def test_snapshot_rejects_invalid_requests_without_running_adb(request_values):
    runner = _Recorder([])

    result = execute_adb_operation(
        "logcat",
        {"serial": SERIAL, **request_values},
        tools_status=TOOLS,
        runner=runner,
    )

    assert result["result_code"] == "invalid_request"
    assert runner.calls == []


def test_crashes_reads_crash_buffer_and_anr_events():
    crash_dump = (
        "  1764538002.000  2222  2222 E AndroidRuntime: FATAL EXCEPTION: main\n"
        "  1764538002.001  2222  2222 E AndroidRuntime: java.lang.IllegalStateException\n"
    )
    events_dump = (
        "  1764538003.000  1000  1100 I am_anr  : [0,2222,com.example.xrtraining,"
        "952745541,Input dispatching timed out]\n"
    )
    runner = _Recorder([(crash_dump, 0), (events_dump, 0)])

    result = execute_adb_operation(
        "logcat_crashes",
        {"serial": SERIAL},
        tools_status=TOOLS,
        runner=runner,
    )

    assert runner.calls[0]["argv"] == [*LOGCAT_PREFIX, "-b", "crash", "-t", "200"]
    assert runner.calls[1]["argv"] == [
        *LOGCAT_PREFIX,
        "-b",
        "events",
        "-t",
        "1000",
        "am_anr:I",
        "*:S",
    ]
    assert len(result["data"]["crashes"]) == 2
    assert result["data"]["anrs"][0]["tag"] == "am_anr"


def test_clear_requires_explicit_confirmation():
    runner = _Recorder([("", 0)])

    refused = execute_adb_operation("logcat_clear", {"serial": SERIAL}, tools_status=TOOLS, runner=runner)
    assert refused["result_code"] == "invalid_request"
    assert runner.calls == []

    cleared = execute_adb_operation(
        "logcat_clear",
        {"serial": SERIAL, "confirm": True},
        tools_status=TOOLS,
        runner=runner,
    )
    assert cleared["success"] is True
    assert runner.calls[0]["argv"] == [ADB, "-s", SERIAL, "logcat", "-c"]


# --- API ------------------------------------------------------------------


def _make_handler(path, *, method="GET", body=None):
    raw = b"" if body is None else json.dumps(body).encode("utf-8")
    handler = DevHubAPIHandler.__new__(DevHubAPIHandler)
    handler.rfile = io.BytesIO(raw)
    handler.wfile = io.BytesIO()
    handler.headers = Message()
    if raw:
        handler.headers["Content-Length"] = str(len(raw))
        handler.headers["Content-Type"] = "application/json"
    handler.command = method
    handler.request_version = "HTTP/1.1"
    handler.requestline = f"{method} {path} HTTP/1.1"
    handler.path = path
    handler._last_code = None

    def send_response(code, _message=None):
        handler._last_code = code

    handler.send_response = send_response
    handler.send_header = lambda _key, _value: None
    handler.end_headers = lambda: None
    return handler


def _authorize(monkeypatch, handler):
    monkeypatch.setenv("VR_HOTSPOTD_API_TOKEN", "secret")
    handler.headers["X-Api-Token"] = "secret"
    return handler


def _ok(operation, **data):
    return {
        "schema_version": 1,
        "operation": operation,
        "success": True,
        "result_code": "ok",
        "returncode": 0,
        "stdout": "",
        "stderr": "",
        "data": data,
    }


def test_logcat_endpoint_takes_filters_from_post_body_and_never_logs_them(monkeypatch, caplog):
    seen = {}

    def fake_execute(operation, request=None):
        seen["operation"] = operation
        seen["request"] = dict(request or {})
        return _ok(operation, entries=[{"raw": "private log line"}])

    monkeypatch.setattr(devhub_api, "execute_adb_operation", fake_execute)
    body = {"serial": SERIAL, "text": "secret-filter", "level": "W"}
    handler = _authorize(monkeypatch, _make_handler("/v1/devbridge/adb/logcat", method="POST", body=body))

    with caplog.at_level(logging.DEBUG):
        handler.do_POST()

    assert handler._last_code == 200
    assert seen == {"operation": "logcat", "request": body}
    logged = " ".join(record.getMessage() + json.dumps(record.__dict__, default=str) for record in caplog.records)
    assert "secret-filter" not in logged
    assert "private log line" not in logged


def test_crashes_endpoint_passes_serial_and_lines_from_query(monkeypatch):
    seen = {}

    def fake_execute(operation, request=None):
        seen["operation"] = operation
        seen["request"] = dict(request or {})
        return _ok(operation, crashes=[], anrs=[])

    monkeypatch.setattr(devhub_api, "execute_adb_operation", fake_execute)
    handler = _authorize(
        monkeypatch,
        _make_handler("/v1/devbridge/adb/logcat/crashes?serial=192.168.68.24%3A5555&lines=50"),
    )

    handler.do_GET()

    assert handler._last_code == 200
    assert seen == {"operation": "logcat_crashes", "request": {"serial": SERIAL, "lines": "50"}}


def test_logcat_endpoints_require_authentication(monkeypatch):
    monkeypatch.setenv("VR_HOTSPOTD_API_TOKEN", "secret")
    monkeypatch.setattr(
        devhub_api,
        "execute_adb_operation",
        lambda *_args, **_kwargs: pytest.fail("unauthenticated request reached adb"),
    )
    handler = _make_handler("/v1/devbridge/adb/logcat/clear", method="POST", body={"serial": SERIAL, "confirm": True})

    handler.do_POST()

    assert handler._last_code == 401


# --- CLI ------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, data):
        self.status = 200
        self._raw = json.dumps(
            {"correlation_id": "cid", "result_code": "ok", "warnings": [], "data": data}
        ).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self):
        return self._raw


@pytest.fixture
def cli(monkeypatch, tmp_path):
    for key in (*base_cli._ENV_KEYS, "VR_HOTSPOTD_ENV_FILE"):
        monkeypatch.delenv(key, raising=False)
    seen = {}

    def open_request(request, *, timeout):
        seen["method"] = request.get_method()
        seen["url"] = request.full_url
        seen["body"] = None if request.data is None else json.loads(request.data.decode("utf-8"))
        return _FakeResponse({"operation": "logcat", "success": True})

    monkeypatch.setattr(base_cli, "_open_preflight_request", open_request)

    def run(argv):
        return adb_cli.main(
            [*argv, "--api-url", "http://127.0.0.1:9900", "--env-file", str(tmp_path / "missing")]
        ), seen

    return run


def test_cli_logcat_posts_filters(cli, capsys):
    result, seen = cli(
        [
            "logcat",
            "--serial",
            SERIAL,
            "--lines",
            "200",
            "--level",
            "W",
            "--package",
            PACKAGE,
            "--grep",
            "shader",
        ]
    )

    assert result == 0
    assert seen["method"] == "POST"
    assert seen["url"] == "http://127.0.0.1:9900/v1/devbridge/adb/logcat"
    assert seen["body"] == {
        "serial": SERIAL,
        "level": "W",
        "lines": 200,
        "package": PACKAGE,
        "text": "shader",
    }
    capsys.readouterr()


def test_cli_logcat_crashes_uses_get(cli, capsys):
    result, seen = cli(["logcat-crashes", "--serial", SERIAL, "--lines", "50"])

    assert result == 0
    assert seen["method"] == "GET"
    assert seen["url"] == (
        "http://127.0.0.1:9900/v1/devbridge/adb/logcat/crashes?serial=192.168.68.24%3A5555&lines=50"
    )
    capsys.readouterr()


def test_cli_logcat_clear_requires_yes(cli, capsys):
    with pytest.raises(SystemExit) as refused:
        cli(["logcat-clear", "--serial", SERIAL])
    assert refused.value.code == 1
    assert "--yes" in capsys.readouterr().err

    result, seen = cli(["logcat-clear", "--serial", SERIAL, "--yes"])
    assert result == 0
    assert seen["body"] == {"serial": SERIAL, "confirm": True}
    capsys.readouterr()


@pytest.mark.parametrize(
    "argv",
    (
        ["logcat", "--serial", SERIAL, "--lines", "0"],
        ["logcat", "--serial", SERIAL, "--level", "X"],
        ["logcat", "--serial", SERIAL, "--since", "yesterday"],
        ["logcat", "--serial", SERIAL, "--package", PACKAGE, "--pid", "5"],
    ),
)
def test_cli_logcat_rejects_invalid_arguments(cli, argv, capsys):
    with pytest.raises(SystemExit) as rejected:
        cli(argv)
    assert rejected.value.code == 2
    capsys.readouterr()


def test_cursor_poll_over_output_limit_resumes_from_bounded_tail(monkeypatch):
    import vr_hotspotd.devtools.adb_operations as adb_operations

    monkeypatch.setattr(adb_operations, "ADB_OUTPUT_LIMIT_BYTES", 64)
    backlog = "  1764538000.101  1234  1250 I Chatty  : " + "x" * 200 + "\n"
    tail = "  1764538009.000  1234  1250 I Chatty  : newest\n"
    runner = _Recorder([(backlog, 0), (tail, 0)])

    result = execute_adb_operation(
        "logcat",
        {"serial": SERIAL, "since": "1764538000.000", "lines": 50},
        tools_status=TOOLS,
        runner=runner,
    )

    assert result["success"] is True
    assert runner.calls[0]["argv"] == [*LOGCAT_PREFIX, "-T", "1764538000.000", "*:V"]
    assert runner.calls[1]["argv"] == [*LOGCAT_PREFIX, "-t", "50", "*:V"]
    assert result["data"]["cursor_reset"] is True
    assert result["data"]["truncated"] is True
    assert result["data"]["cursor"] == "1764538009.000"
    assert [entry["message"] for entry in result["data"]["entries"]] == ["newest"]


def test_tail_snapshot_over_output_limit_still_reports_the_limit(monkeypatch):
    import vr_hotspotd.devtools.adb_operations as adb_operations

    monkeypatch.setattr(adb_operations, "ADB_OUTPUT_LIMIT_BYTES", 64)
    runner = _Recorder([("x" * 200, 0)])

    result = execute_adb_operation("logcat", {"serial": SERIAL}, tools_status=TOOLS, runner=runner)

    assert result["result_code"] == "output_limit_exceeded"
    assert len(runner.calls) == 1
