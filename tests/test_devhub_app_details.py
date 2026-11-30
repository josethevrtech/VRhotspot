from __future__ import annotations

import datetime as dt
import io
import json
from email.message import Message
import subprocess

import pytest

import vr_hotspotd.devtools.devhub_api as devhub_api
from vr_hotspotd.devtools import adb_cli
from vr_hotspotd.devtools.adb_operations import execute_adb_operation
from vr_hotspotd.devtools.app_details import (
    APP_HISTORY,
    AppHistory,
    parse_apk_paths,
    parse_package_details,
    parse_stat_sizes,
)
from vr_hotspotd.devtools.devhub_api import DevHubAPIHandler


TOOLS = {"adb": {"path": "/opt/vrhotspot/platform-tools/adb"}}
ADB = "/opt/vrhotspot/platform-tools/adb"
SERIAL = "192.168.68.24:5555"
PACKAGE = "com.example.xrtraining"

DUMPSYS = """Activity Resolver Table:
  Non-Data Actions:
      android.intent.action.MAIN:
        1a2b3c com.example.xrtraining/.MainActivity filter 4d5e6f

Packages:
  Package [com.example.xrtraining] (a1b2c3):
    userId=10123
    pkg=Package{d4e5f6 com.example.xrtraining}
    codePath=/data/app/~~AbC==/com.example.xrtraining-XyZ==
    versionCode=42 minSdk=29 targetSdk=32
    versionName=1.4.2
    installerPackageName=com.oculus.ocms
    firstInstallTime=2026-11-01 10:22:33
    lastUpdateTime=2026-11-20 08:12:01
    requested permissions:
      android.permission.INTERNET
      android.permission.RECORD_AUDIO
      com.oculus.permission.HAND_TRACKING
    install permissions:
      android.permission.INTERNET: granted=true
    User 0: ceDataInode=12345 installed=true hidden=false suspended=false
      runtime permissions:
        android.permission.RECORD_AUDIO: granted=false, flags=[ USER_SENSITIVE_WHEN_GRANTED ]

Hidden system packages:
  Package [com.example.xrtraining] (zzz):
    versionName=0.0.1
"""


def _completed(argv, *, stdout=b"", stderr=b"", returncode=0):
    return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr=stderr)


def test_parse_package_details_reads_version_installer_and_permissions():
    details = parse_package_details(DUMPSYS, PACKAGE)

    assert details["found"] is True
    assert details["version_name"] == "1.4.2"
    assert details["version_code"] == 42
    assert details["min_sdk"] == 29
    assert details["target_sdk"] == 32
    assert details["installer"] == "com.oculus.ocms"
    assert details["first_install_time"] == "2026-11-01 10:22:33"
    assert details["last_update_time"] == "2026-11-20 08:12:01"
    assert details["permissions_truncated"] is False
    by_name = {item["name"]: item for item in details["permissions"]}
    assert by_name["android.permission.INTERNET"] == {
        "name": "android.permission.INTERNET",
        "requested": True,
        "granted": True,
        "kind": "install",
    }
    assert by_name["android.permission.RECORD_AUDIO"]["kind"] == "runtime"
    assert by_name["android.permission.RECORD_AUDIO"]["granted"] is False
    assert by_name["com.oculus.permission.HAND_TRACKING"]["granted"] is None


def test_parse_package_details_reports_missing_package():
    assert parse_package_details("Packages:\n", PACKAGE) == {"found": False}


def test_parse_package_details_treats_null_installer_as_unknown():
    text = DUMPSYS.replace("installerPackageName=com.oculus.ocms", "installerPackageName=null")
    assert parse_package_details(text, PACKAGE)["installer"] is None


def test_apk_paths_are_allowlisted_before_stat():
    text = "\n".join(
        [
            "package:/data/app/~~AbC==/com.example.xrtraining-XyZ==/base.apk",
            "package:/data/app/~~AbC==/com.example.xrtraining-XyZ==/split_config.arm64_v8a.apk",
            "package:/data/app/x/../../etc/passwd.apk",
            "package:/data/app/x/base.apk;reboot",
            "package:/sdcard/Download/evil.apk",
            "garbage",
        ]
    )
    assert parse_apk_paths(text) == [
        "/data/app/~~AbC==/com.example.xrtraining-XyZ==/base.apk",
        "/data/app/~~AbC==/com.example.xrtraining-XyZ==/split_config.arm64_v8a.apk",
    ]


def test_stat_sizes_sum_or_reject_non_numeric_output():
    assert parse_stat_sizes("1000\n234\n") == 1234
    assert parse_stat_sizes("") is None
    assert parse_stat_sizes("1000\nstat: denied\n") is None


def test_package_details_runs_only_typed_commands_and_omits_raw_dump():
    calls = []
    base = "/data/app/~~AbC==/com.example.xrtraining-XyZ==/base.apk"

    def runner(argv, **kwargs):
        calls.append(argv)
        assert kwargs["shell"] is False
        if argv[4:6] == ["dumpsys", "package"]:
            return _completed(argv, stdout=DUMPSYS.encode())
        if argv[4:6] == ["pm", "path"]:
            return _completed(argv, stdout=f"package:{base}\n".encode())
        if argv[4] == "stat":
            return _completed(argv, stdout=b"52428800\n")
        raise AssertionError(argv)

    result = execute_adb_operation(
        "package_details",
        {"serial": SERIAL, "package": PACKAGE},
        tools_status=TOOLS,
        runner=runner,
    )

    assert calls == [
        [ADB, "-s", SERIAL, "shell", "dumpsys", "package", PACKAGE],
        [ADB, "-s", SERIAL, "shell", "pm", "path", PACKAGE],
        [ADB, "-s", SERIAL, "shell", "stat", "-c", "%s", base],
    ]
    assert result["success"] is True
    assert result["operation"] == "package_details"
    assert result["stdout"] == ""
    data = result["data"]
    assert data["version_name"] == "1.4.2"
    assert data["apk_size_bytes"] == 52428800
    assert data["apk_count"] == 1


def test_package_details_reports_not_installed_without_size_probe():
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        return _completed(argv, stdout=b"Packages:\n")

    result = execute_adb_operation(
        "package_details",
        {"serial": SERIAL, "package": PACKAGE},
        tools_status=TOOLS,
        runner=runner,
    )

    assert len(calls) == 1
    assert result["success"] is False
    assert result["result_code"] == "failed"
    assert result["data"]["found"] is False
    assert "not installed" in result["stderr"]


@pytest.mark.parametrize("package", ["com.example;reboot", "x", "../etc"])
def test_package_details_rejects_invalid_package_names(package):
    def runner(argv, **kwargs):
        raise AssertionError("no command may run for an invalid package")

    result = execute_adb_operation(
        "package_details",
        {"serial": SERIAL, "package": package},
        tools_status=TOOLS,
        runner=runner,
    )
    assert result["result_code"] == "invalid_request"


def _result(operation, success=True, **data):
    return {
        "operation": operation,
        "success": success,
        "result_code": "ok" if success else "failed",
        "data": data,
    }


def test_history_records_only_app_changes_and_never_host_paths():
    history = AppHistory(limit=3)
    moment = dt.datetime(2026, 11, 30, 12, 0, tzinfo=dt.timezone.utc)

    assert history.record(_result("launch", serial=SERIAL, package=PACKAGE)) is None
    history.record(
        _result("install", serial=SERIAL, apk_path="/home/user/builds/game.apk"),
        now=moment,
    )
    history.record(_result("uninstall", False, serial="other:5555", package=PACKAGE), now=moment)

    entries = history.entries()
    assert [entry["operation"] for entry in entries] == ["uninstall", "install"]
    install = entries[1]
    assert install == {
        "timestamp": "2026-11-30T12:00:00+00:00",
        "operation": "install",
        "serial": SERIAL,
        "package": None,
        "apk_name": "game.apk",
        "success": True,
        "result_code": "ok",
    }
    assert "/home/user" not in json.dumps(entries)
    assert [entry["serial"] for entry in history.entries(SERIAL)] == [SERIAL]


def test_history_is_bounded():
    history = AppHistory(limit=2)
    for index in range(5):
        history.record(_result("clear_data", serial=SERIAL, package=f"com.example.app{index}"))
    assert [entry["package"] for entry in history.entries()] == [
        "com.example.app4",
        "com.example.app3",
    ]


def _make_handler(path: str, *, method: str = "GET", body=None):
    raw = b"" if body is None else json.dumps(body).encode("utf-8")
    handler = DevHubAPIHandler.__new__(DevHubAPIHandler)
    handler.rfile = io.BytesIO(raw)
    handler.wfile = io.BytesIO()
    handler.headers = Message()
    if raw:
        handler.headers["Content-Length"] = str(len(raw))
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


def _authorized(monkeypatch, handler):
    monkeypatch.setenv("VR_HOTSPOTD_API_TOKEN", "secret")
    handler.headers["X-Api-Token"] = "secret"
    return handler


def _payload(handler):
    return json.loads(handler.wfile.getvalue().decode("utf-8"))


def test_package_details_endpoint_passes_serial_and_package(monkeypatch):
    seen = {}

    def fake_execute(operation, request=None):
        seen.update(operation=operation, request=dict(request or {}))
        return {**_result(operation, version_name="1.4.2"), "result_code": "ok"}

    monkeypatch.setattr(devhub_api, "execute_adb_operation", fake_execute)
    handler = _authorized(
        monkeypatch,
        _make_handler(
            "/v1/devbridge/adb/package-details?serial=192.168.68.24%3A5555"
            "&package=com.example.xrtraining"
        ),
    )
    handler.do_GET()

    assert handler._last_code == 200
    assert seen == {
        "operation": "package_details",
        "request": {"serial": SERIAL, "package": PACKAGE},
    }
    assert _payload(handler)["data"]["data"]["version_name"] == "1.4.2"


def test_app_endpoints_require_authentication(monkeypatch):
    monkeypatch.setenv("VR_HOTSPOTD_API_TOKEN", "secret")
    for path in (
        "/v1/devbridge/adb/package-details?serial=x&package=com.example.app",
        "/v1/devbridge/adb/history",
    ):
        handler = _make_handler(path)
        handler.do_GET()
        assert handler._last_code == 401


def test_uninstall_through_api_appears_in_history_endpoint(monkeypatch):
    APP_HISTORY.clear()

    def fake_execute(operation, request=None):
        if operation == "history":
            return execute_adb_operation("history", request)
        return _result(operation, serial=SERIAL, package=PACKAGE, keep_data=False)

    monkeypatch.setattr(devhub_api, "execute_adb_operation", fake_execute)
    post = _authorized(
        monkeypatch,
        _make_handler(
            "/v1/devbridge/adb/uninstall",
            method="POST",
            body={"serial": SERIAL, "package": PACKAGE},
        ),
    )
    post.do_POST()
    assert post._last_code == 200

    get = _authorized(
        monkeypatch,
        _make_handler("/v1/devbridge/adb/history?serial=192.168.68.24%3A5555"),
    )
    get.do_GET()
    entries = _payload(get)["data"]["data"]["entries"]
    assert [(entry["operation"], entry["package"]) for entry in entries] == [
        ("uninstall", PACKAGE)
    ]
    APP_HISTORY.clear()


def test_history_rejects_invalid_serial():
    result = execute_adb_operation("history", {"serial": "bad serial;"})
    assert result["result_code"] == "invalid_request"


def test_cli_app_info_and_history_build_typed_requests():
    parser = adb_cli.build_parser()

    info = parser.parse_args(["app-info", "--serial", SERIAL, "--package", PACKAGE])
    path, method, _description, body, _secrets = adb_cli._operation_request(info)
    assert method == "GET" and body is None
    assert path == (
        "/v1/devbridge/adb/package-details?serial=192.168.68.24%3A5555"
        "&package=com.example.xrtraining"
    )

    history = parser.parse_args(["history"])
    assert adb_cli._operation_request(history)[0] == "/v1/devbridge/adb/history"
    scoped = parser.parse_args(["history", "--serial", SERIAL])
    assert adb_cli._operation_request(scoped)[0] == (
        "/v1/devbridge/adb/history?serial=192.168.68.24%3A5555"
    )

    with pytest.raises(SystemExit):
        parser.parse_args(["app-info", "--serial", SERIAL, "--package", "bad;name"])


def test_app_details_assets_are_loaded_and_served():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    loader = (root / "assets" / "field_visibility.js").read_text(encoding="utf-8")
    for asset in ("/assets/devhub_app_details.js", "/assets/devhub_app_details.css"):
        assert f"'{asset}'" in loader
        assert asset in devhub_api._DEVHUB_ASSET_TYPES
    dom_test = (root / "tests" / "js" / "devhub_app_details.test.mjs").read_text(encoding="utf-8")
    assert "uninstall asks for confirmation and a cancel sends nothing" in dom_test
    ci = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "tests/js/devhub_app_details.test.mjs" in ci
