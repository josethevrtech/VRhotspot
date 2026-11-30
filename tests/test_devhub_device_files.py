from __future__ import annotations

import contextlib
from email.message import Message
import io
import json
from pathlib import Path
import subprocess

import pytest

import vr_hotspotd.devtools.devhub_api as devhub_api
from vr_hotspotd.devtools import adb_cli, device_files
from vr_hotspotd.devtools.adb_operations import execute_adb_operation
from vr_hotspotd.devtools.devhub_api import DevHubAPIHandler


ROOT = Path(__file__).resolve().parents[1]
TOOLS = {"adb": {"path": "/opt/vrhotspot/platform-tools/adb"}}
ADB = "/opt/vrhotspot/platform-tools/adb"
SERIAL = "192.168.68.24:5555"

LISTING = "\n".join(
    [
        "regular file|1048576|1764500000|/sdcard/Download/build log.txt",
        "directory|4096|1764400000|/sdcard/Download/Screenshots",
        "symbolic link|12|1764300000|/sdcard/Download/latest",
        "regular empty file|0|1764200000|/sdcard/Download/empty.dat",
        "garbage line",
        "regular file|10|notanumber|/sdcard/Download/bad.txt",
        "regular file|10|1764100000|/sdcard/Other/outside.txt",
    ]
)


def _completed(argv, *, stdout=b"", stderr=b"", returncode=0):
    return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr=stderr)


@pytest.mark.parametrize(
    "path",
    [
        "/sdcard",
        "/sdcard/Download",
        "/sdcard/Android/data/com.example.app/files",
        "/sdcard/My Files (1)/notes; draft.txt",
    ],
)
def test_valid_device_paths(path):
    assert device_files.valid_device_path(path) == path


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/",
        "/data/local/tmp",
        "/sdcardx",
        "/sdcard/../data",
        "/sdcard/./Download",
        "/sdcard//Download",
        "/sdcard/Download/",
        "sdcard/Download",
        "/sdcard/it's",
        "/sdcard/a\\b",
        "/sdcard/new\nline",
        None,
        42,
    ],
)
def test_invalid_device_paths(path):
    with pytest.raises(device_files.DeviceFileError):
        device_files.valid_device_path(path)


@pytest.mark.parametrize("name", ["", ".hidden", "a/b", "quote'd", "x" * 256, "tab\tname"])
def test_invalid_file_names(name):
    with pytest.raises(device_files.DeviceFileError):
        device_files.valid_file_name(name)


def test_parse_listing_keeps_direct_children_and_sorts_folders_first():
    entries, truncated = device_files.parse_listing(LISTING, "/sdcard/Download")
    assert truncated is False
    assert entries == [
        {"name": "Screenshots", "type": "directory", "size": None, "modified": 1764400000},
        {"name": "build log.txt", "type": "file", "size": 1048576, "modified": 1764500000},
        {"name": "empty.dat", "type": "file", "size": 0, "modified": 1764200000},
        {"name": "latest", "type": "link", "size": None, "modified": 1764300000},
    ]


def test_list_directory_runs_quoted_stat_commands():
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        assert kwargs["shell"] is False
        if argv[-1].startswith("stat -L -c '%F|%s' "):
            return _completed(argv, stdout=b"directory|4096\n")
        return _completed(argv, stdout=LISTING.encode())

    result = execute_adb_operation(
        "files_list",
        {"serial": SERIAL, "path": "/sdcard/Download"},
        tools_status=TOOLS,
        runner=runner,
    )

    assert calls == [
        [ADB, "-s", SERIAL, "shell", "stat -L -c '%F|%s' '/sdcard/Download'"],
        [ADB, "-s", SERIAL, "shell", "stat -L -c '%F|%s|%Y|%n' '/sdcard/Download'/* 2>/dev/null; true"],
    ]
    assert result["success"] is True
    assert result["data"]["path"] == "/sdcard/Download"
    assert result["data"]["parent"] == "/sdcard"
    assert [entry["name"] for entry in result["data"]["entries"]] == [
        "Screenshots",
        "build log.txt",
        "empty.dat",
        "latest",
    ]


def test_list_directory_reports_missing_folder_and_files():
    def missing(argv, **kwargs):
        return _completed(argv, returncode=1, stderr=b"No such file")

    result = execute_adb_operation(
        "files_list", {"serial": SERIAL, "path": "/sdcard/Nope"}, tools_status=TOOLS, runner=missing
    )
    assert result["result_code"] == "not_found"

    def is_file(argv, **kwargs):
        return _completed(argv, stdout=b"regular file|10\n")

    result = execute_adb_operation(
        "files_list", {"serial": SERIAL, "path": "/sdcard/a.txt"}, tools_status=TOOLS, runner=is_file
    )
    assert result["result_code"] == "not_a_directory"


def test_list_directory_rejects_escape_without_running_commands():
    def runner(argv, **kwargs):
        raise AssertionError("no command may run for an invalid path")

    for path in ("/sdcard/'; reboot; '", "/sdcard/../../data", "/system"):
        result = execute_adb_operation(
            "files_list", {"serial": SERIAL, "path": path}, tools_status=TOOLS, runner=runner
        )
        assert result["result_code"] == "invalid_request"


def test_download_reads_exact_file_with_exec_out_cat():
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        if argv[3] == "shell":
            return _completed(argv, stdout=b"regular file|5\n")
        return _completed(argv, stdout=b"hello")

    media = device_files.download_file(
        SERIAL, "/sdcard/Download/build log.txt", tools_status=TOOLS, runner=runner
    )

    assert calls[1] == [ADB, "-s", SERIAL, "exec-out", "cat '/sdcard/Download/build log.txt'"]
    assert media.content == b"hello"
    assert media.content_type == "application/octet-stream"
    assert media.filename == "build log.txt"


def test_download_refuses_folders_large_files_and_short_reads(monkeypatch):
    def folder(argv, **kwargs):
        return _completed(argv, stdout=b"directory|4096\n")

    with pytest.raises(device_files.DeviceFileError) as excinfo:
        device_files.download_file(SERIAL, "/sdcard/Download", tools_status=TOOLS, runner=folder)
    assert excinfo.value.result_code == "not_a_file"

    monkeypatch.setattr(device_files, "DOWNLOAD_MAX_BYTES", 4)

    def big(argv, **kwargs):
        return _completed(argv, stdout=b"regular file|5\n")

    with pytest.raises(device_files.DeviceFileError) as excinfo:
        device_files.download_file(SERIAL, "/sdcard/a.bin", tools_status=TOOLS, runner=big)
    assert excinfo.value.result_code == "file_too_large"

    monkeypatch.setattr(device_files, "DOWNLOAD_MAX_BYTES", 1024)

    def short(argv, **kwargs):
        if argv[3] == "shell":
            return _completed(argv, stdout=b"regular file|5\n")
        return _completed(argv, stdout=b"hel")

    with pytest.raises(device_files.DeviceFileError):
        device_files.download_file(SERIAL, "/sdcard/a.bin", tools_status=TOOLS, runner=short)


def test_header_filenames_are_sanitized():
    assert device_files._header_filename('evil"\r\nX-Header: 1.txt') == "evil___X-Header_ 1.txt"
    assert device_files._header_filename("café.png") == "caf_.png"


def _push_runner(existing: dict, calls: list):
    def runner(argv, **kwargs):
        calls.append(argv)
        if argv[3] == "shell":
            path = argv[4].rsplit("'", 2)[1]
            if path in existing:
                return _completed(argv, stdout=existing[path].encode())
            return _completed(argv, returncode=1, stderr=b"No such file")
        return _completed(argv, stdout=b"1 file pushed")

    return runner


def test_push_refuses_existing_file_without_overwrite(tmp_path):
    source = tmp_path / "upload.bin"
    source.write_bytes(b"data")
    existing = {"/sdcard/Download": "directory|4096", "/sdcard/Download/a.txt": "regular file|3"}
    calls = []

    with pytest.raises(device_files.DeviceFileError) as excinfo:
        device_files.push_file(
            SERIAL, "/sdcard/Download", "a.txt", source,
            tools_status=TOOLS, runner=_push_runner(existing, calls),
        )
    assert excinfo.value.result_code == "file_exists"
    assert not any(argv[3] == "push" for argv in calls)

    calls.clear()
    result = device_files.push_file(
        SERIAL, "/sdcard/Download", "a.txt", source, overwrite=True,
        tools_status=TOOLS, runner=_push_runner(existing, calls),
    )
    assert calls[-1] == [ADB, "-s", SERIAL, "push", str(source), "/sdcard/Download/a.txt"]
    assert result["success"] is True
    assert result["data"]["overwritten"] is True


def test_push_never_replaces_a_folder(tmp_path):
    source = tmp_path / "upload.bin"
    source.write_bytes(b"data")
    existing = {"/sdcard": "directory|4096", "/sdcard/Download": "directory|4096"}
    with pytest.raises(device_files.DeviceFileError) as excinfo:
        device_files.push_file(
            SERIAL, "/sdcard", "Download", source, overwrite=True,
            tools_status=TOOLS, runner=_push_runner(existing, []),
        )
    assert excinfo.value.result_code == "file_exists"


def _make_handler(path, *, body=b"", headers=None, method="POST"):
    handler = DevHubAPIHandler.__new__(DevHubAPIHandler)
    handler.rfile = io.BytesIO(body)
    handler.wfile = io.BytesIO()
    handler.headers = Message()
    handler.headers["Content-Length"] = str(len(body))
    for key, value in (headers or {}).items():
        handler.headers[key] = value
    handler.command = method
    handler.request_version = "HTTP/1.1"
    handler.requestline = f"{method} {path} HTTP/1.1"
    handler.path = path
    handler._last_code = None
    handler._sent_headers = {}

    def send_response(code, _message=None):
        handler._last_code = code

    handler.send_response = send_response
    handler.send_header = lambda key, value: handler._sent_headers.__setitem__(key, value)
    handler.end_headers = lambda: None
    return handler


def _auth(monkeypatch, handler):
    monkeypatch.setenv("VR_HOTSPOTD_API_TOKEN", "secret")
    handler.headers["X-Api-Token"] = "secret"
    return handler


def test_list_endpoint_uses_post_body(monkeypatch):
    seen = {}

    def fake_execute(operation, request=None):
        seen.update(operation=operation, request=dict(request or {}))
        return {"operation": operation, "success": True, "result_code": "ok", "data": {"entries": []}}

    monkeypatch.setattr(devhub_api, "execute_adb_operation", fake_execute)
    body = json.dumps({"serial": SERIAL, "path": "/sdcard/Download"}).encode()
    handler = _auth(monkeypatch, _make_handler("/v1/devbridge/adb/files/list", body=body))
    handler.do_POST()
    assert handler._last_code == 200
    assert seen == {"operation": "files_list", "request": {"serial": SERIAL, "path": "/sdcard/Download"}}


def test_download_endpoint_returns_sanitized_attachment(monkeypatch):
    def fake_download(serial, path):
        assert (serial, path) == (SERIAL, "/sdcard/a.txt")
        return device_files.DeviceFile(b"abc", "application/octet-stream", "a.txt")

    monkeypatch.setattr(devhub_api, "download_file", fake_download)
    body = json.dumps({"serial": SERIAL, "path": "/sdcard/a.txt"}).encode()
    handler = _auth(monkeypatch, _make_handler("/v1/devbridge/adb/files/download", body=body))
    handler.do_POST()
    assert handler._last_code == 200
    assert handler.wfile.getvalue() == b"abc"
    assert handler._sent_headers["Content-Disposition"] == 'attachment; filename="a.txt"'


def test_download_endpoint_maps_not_found(monkeypatch):
    def fake_download(serial, path):
        raise device_files.DeviceFileError("not_found", "the file does not exist on the headset")

    monkeypatch.setattr(devhub_api, "download_file", fake_download)
    body = json.dumps({"serial": SERIAL, "path": "/sdcard/a.txt"}).encode()
    handler = _auth(monkeypatch, _make_handler("/v1/devbridge/adb/files/download", body=body))
    handler.do_POST()
    assert handler._last_code == 404
    assert json.loads(handler.wfile.getvalue())["result_code"] == "not_found"


def _upload_headers(**overrides):
    headers = {
        "Content-Type": "application/octet-stream",
        "X-VRhotspot-Serial": SERIAL,
        "X-VRhotspot-Dir": "%2Fsdcard%2FDownload",
        "X-VRhotspot-File-Name": "notes%20v2.txt",
    }
    headers.update(overrides)
    return headers


def test_upload_streams_to_private_staging_and_cleans_up(monkeypatch, tmp_path):
    staging = tmp_path / "uploads"
    monkeypatch.setattr(device_files, "FILE_UPLOAD_DIR", staging)
    seen = {}

    def fake_push(serial, directory, name, source, *, overwrite=False):
        seen.update(
            serial=serial, directory=directory, name=name, overwrite=overwrite,
            content=Path(source).read_bytes(), mode=Path(source).parent.stat().st_mode & 0o777,
        )
        return {"operation": "files_upload", "success": True, "result_code": "ok", "data": {}}

    monkeypatch.setattr(device_files, "push_file", fake_push)
    handler = _auth(
        monkeypatch,
        _make_handler("/v1/devbridge/adb/files/upload", body=b"payload", headers=_upload_headers()),
    )
    handler.do_POST()

    assert handler._last_code == 200
    assert seen == {
        "serial": SERIAL,
        "directory": "/sdcard/Download",
        "name": "notes v2.txt",
        "overwrite": False,
        "content": b"payload",
        "mode": 0o700,
    }
    assert list(staging.iterdir()) == []


def test_upload_rejects_bad_destination_before_reading_body(monkeypatch, tmp_path):
    monkeypatch.setattr(device_files, "FILE_UPLOAD_DIR", tmp_path / "uploads")

    def forbidden(*args, **kwargs):
        raise AssertionError("push must not run")

    monkeypatch.setattr(device_files, "push_file", forbidden)
    for headers in (
        _upload_headers(**{"X-VRhotspot-Dir": "%2Fdata%2Flocal%2Ftmp"}),
        _upload_headers(**{"X-VRhotspot-File-Name": "..%2Fescape"}),
        _upload_headers(**{"Content-Type": "text/plain"}),
    ):
        handler = _auth(
            monkeypatch,
            _make_handler("/v1/devbridge/adb/files/upload", body=b"x", headers=headers),
        )
        handler.do_POST()
        assert handler._last_code == 400
    assert not (tmp_path / "uploads").exists()


def test_upload_reports_existing_file_as_conflict(monkeypatch, tmp_path):
    monkeypatch.setattr(device_files, "FILE_UPLOAD_DIR", tmp_path / "uploads")

    def exists(*args, **kwargs):
        raise device_files.DeviceFileError("file_exists", "a file with that name already exists")

    monkeypatch.setattr(device_files, "push_file", exists)
    handler = _auth(
        monkeypatch,
        _make_handler("/v1/devbridge/adb/files/upload", body=b"x", headers=_upload_headers()),
    )
    handler.do_POST()
    assert handler._last_code == 409
    assert json.loads(handler.wfile.getvalue())["result_code"] == "file_exists"


def test_file_endpoints_require_authentication(monkeypatch, tmp_path):
    monkeypatch.setenv("VR_HOTSPOTD_API_TOKEN", "secret")
    monkeypatch.setattr(device_files, "FILE_UPLOAD_DIR", tmp_path / "uploads")
    for path in (
        "/v1/devbridge/adb/files/list",
        "/v1/devbridge/adb/files/download",
        "/v1/devbridge/adb/files/upload",
    ):
        handler = _make_handler(path, body=b"{}", headers=_upload_headers())
        handler.do_POST()
        assert handler._last_code == 401


class _FakeResponse:
    def __init__(self, status, body, headers):
        self.status = status
        self._body = body
        self.headers = headers

    def read(self, limit=-1):
        return self._body if limit < 0 else self._body[:limit]


def _opener(status, body, headers, seen):
    @contextlib.contextmanager
    def opener(request, timeout):
        seen["url"] = request.full_url
        seen["headers"] = {key.lower(): value for key, value in request.header_items()}
        data = request.data
        seen["data"] = data.read() if hasattr(data, "read") else data
        yield _FakeResponse(status, body, headers)

    return opener


def test_cli_files_pull_saves_remote_basename(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(
        adb_cli.base_cli,
        "_open_preflight_request",
        _opener(200, b"abc", {"Content-Type": "application/octet-stream"}, seen),
    )
    monkeypatch.chdir(tmp_path)
    code = adb_cli.main(
        ["files", "pull", "--serial", SERIAL, "--path", "/sdcard/Download/log.txt", "--token", "secret"]
    )
    assert code == 0
    assert (tmp_path / "log.txt").read_bytes() == b"abc"
    assert json.loads(seen["data"]) == {"serial": SERIAL, "path": "/sdcard/Download/log.txt"}


def test_cli_files_push_streams_file_with_typed_headers(monkeypatch, tmp_path, capsys):
    local = tmp_path / "my notes.txt"
    local.write_bytes(b"hello")
    seen = {}
    envelope = json.dumps(
        {"result_code": "ok", "data": {"operation": "files_upload", "success": True}}
    ).encode()
    monkeypatch.setattr(
        adb_cli.base_cli,
        "_open_preflight_request",
        _opener(200, envelope, {"Content-Type": "application/json"}, seen),
    )
    code = adb_cli.main(
        [
            "files", "push", "--serial", SERIAL, "--dir", "/sdcard/Download",
            "--file", str(local), "--overwrite", "--token", "secret",
        ]
    )
    assert code == 0
    assert seen["url"].endswith("/v1/devbridge/adb/files/upload")
    assert seen["data"] == b"hello"
    assert seen["headers"]["content-type"] == "application/octet-stream"
    assert seen["headers"]["content-length"] == "5"
    assert seen["headers"]["x-vrhotspot-dir"] == "%2Fsdcard%2FDownload"
    assert seen["headers"]["x-vrhotspot-file-name"] == "my%20notes.txt"
    assert seen["headers"]["x-vrhotspot-overwrite"] == "1"
    assert '"success": true' in capsys.readouterr().out


def test_cli_files_rejects_paths_outside_shared_storage():
    parser = adb_cli.build_parser()
    for argv in (
        ["files", "list", "--serial", SERIAL, "--path", "/data"],
        ["files", "pull", "--serial", SERIAL, "--path", "/sdcard/it's"],
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(argv)


def test_files_assets_are_loaded_served_and_tested_in_ci():
    loader = (ROOT / "assets" / "field_visibility.js").read_text(encoding="utf-8")
    for asset in ("/assets/devhub_files.js", "/assets/devhub_files.css"):
        assert f"'{asset}'" in loader
        assert asset in devhub_api._DEVHUB_ASSET_TYPES
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "tests/js/devhub_files.test.mjs" in ci
