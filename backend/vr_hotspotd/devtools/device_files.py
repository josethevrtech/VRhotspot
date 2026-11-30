"""Scoped file browsing and transfer for the headset's shared storage.

Every device path must normalize to ``/sdcard`` or a descendant, may not
contain ``..``, control characters, single quotes, or backslashes, and is
passed to the device shell inside single quotes. Directory listings, file
reads, and pushes run fixed commands only; there is no free-form shell or
delete operation. Downloads are size-bounded and uploads stream to a private
staging file that is always removed.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import posixpath
import re
import subprocess
import tempfile
from typing import Any, BinaryIO, Callable, Dict, List, Mapping, Optional
from urllib.parse import unquote

from vr_hotspotd.devtools.adb_operations import (
    ADB_APP_OPERATION_TIMEOUT_S,
    ADBExecution,
    _device_argv,
    _effective_adb_path,
    _result,
    _run,
    _valid_serial,
)
from vr_hotspotd.devtools.capture import CaptureError, _run_binary


DEVICE_ROOT = "/sdcard"
MAX_PATH_LENGTH = 1024
MAX_LIST_ENTRIES = 1000
DOWNLOAD_MAX_BYTES = 256 * 1024 * 1024
UPLOAD_MAX_BYTES = 4 * 1024 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 1024 * 1024
UPLOAD_TIMEOUT_S = 900.0
FILE_UPLOAD_DIR = Path("/var/lib/vr-hotspot/uploads")
FILE_UPLOAD_PATH = "/v1/devbridge/adb/files/upload"

RESULT_NOT_FOUND = "not_found"
RESULT_NOT_A_DIRECTORY = "not_a_directory"
RESULT_NOT_A_FILE = "not_a_file"
RESULT_FILE_EXISTS = "file_exists"
RESULT_FILE_TOO_LARGE = "file_too_large"

_SEGMENT_RE = re.compile(r"^[^\x00-\x1f\x7f'/\\]{1,255}$")
_HEADER_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._ ()+,=@-]")


class DeviceFileError(CaptureError):
    """A device file request failed with a specific result code."""


@dataclass(frozen=True)
class DeviceFile:
    content: bytes
    content_type: str
    filename: str


def valid_device_path(value: Any) -> str:
    """Return ``value`` when it is a normalized path inside the shared storage."""

    if not isinstance(value, str) or not value or len(value) > MAX_PATH_LENGTH:
        raise DeviceFileError("invalid_request", "path must be a path under /sdcard")
    if value != posixpath.normpath(value) or value.startswith("//"):
        raise DeviceFileError("invalid_request", "path must be normalized (no '..', '.', or '//')")
    if value != DEVICE_ROOT and not value.startswith(DEVICE_ROOT + "/"):
        raise DeviceFileError("invalid_request", "path must be inside /sdcard")
    for segment in value[len(DEVICE_ROOT) :].split("/")[1:]:
        if segment in (".", "..") or not _SEGMENT_RE.fullmatch(segment):
            raise DeviceFileError(
                "invalid_request",
                "path contains unsupported characters (quotes, backslashes, or control characters)",
            )
    return value


def valid_file_name(value: Any) -> str:
    if not isinstance(value, str) or value.startswith(".") or not _SEGMENT_RE.fullmatch(value):
        raise DeviceFileError(
            "invalid_request",
            "file name must be 1-255 characters without slashes, quotes, control "
            "characters, or a leading dot",
        )
    return value


def _quoted(path: str) -> str:
    # valid_device_path() rejects single quotes, so this cannot be escaped.
    return f"'{path}'"


def _header_filename(name: str) -> str:
    cleaned = _HEADER_UNSAFE_RE.sub("_", name).strip() or "headset-file"
    return cleaned[:200]


def _stat(adb: str, serial: str, path: str, runner: Callable[..., Any]) -> Optional[tuple[str, int]]:
    execution = _run(
        _device_argv(adb, serial, "shell", f"stat -L -c '%F|%s' {_quoted(path)}"),
        timeout_s=ADB_APP_OPERATION_TIMEOUT_S,
        runner=runner,
    )
    if execution.returncode != 0:
        return None
    kind, _, size = execution.stdout.strip().partition("|")
    try:
        return kind.strip(), int(size)
    except ValueError:
        return None


def _entry_type(kind: str) -> str:
    if kind == "directory":
        return "directory"
    if kind.startswith("regular"):
        return "file"
    if kind == "symbolic link":
        return "link"
    return "other"


def parse_listing(text: str, directory: str) -> tuple[List[Dict[str, Any]], bool]:
    prefix = directory.rstrip("/") + "/"
    entries: List[Dict[str, Any]] = []
    for line in text.splitlines():
        parts = line.split("|", 3)
        if len(parts) != 4 or not parts[3].startswith(prefix):
            continue
        kind, size, modified, full_path = parts
        name = full_path[len(prefix) :]
        if not name or "/" in name or not _SEGMENT_RE.fullmatch(name):
            continue
        try:
            size_value, modified_value = int(size), int(modified)
        except ValueError:
            continue
        entry_type = _entry_type(kind.strip())
        entries.append(
            {
                "name": name,
                "type": entry_type,
                "size": size_value if entry_type == "file" else None,
                "modified": modified_value,
            }
        )
    entries.sort(key=lambda item: (item["type"] != "directory", item["name"].lower()))
    truncated = len(entries) > MAX_LIST_ENTRIES
    return entries[:MAX_LIST_ENTRIES], truncated


def list_directory(
    serial: Any,
    path: Any = DEVICE_ROOT,
    *,
    tools_status: Optional[Mapping[str, Any]] = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> Dict[str, Any]:
    adb = _effective_adb_path(tools_status)
    validated_serial = _valid_serial(serial)
    directory = valid_device_path(path or DEVICE_ROOT)
    info = _stat(adb, validated_serial, directory, runner)
    if info is None:
        raise DeviceFileError(RESULT_NOT_FOUND, "the folder does not exist on the headset")
    if info[0] != "directory":
        raise DeviceFileError(RESULT_NOT_A_DIRECTORY, "the path is not a folder")
    # The glob stays outside the quotes; an empty folder leaves it unmatched and
    # stat reports an error for the literal name, which parse_listing ignores.
    execution = _run(
        _device_argv(
            adb,
            validated_serial,
            "shell",
            f"stat -L -c '%F|%s|%Y|%n' {_quoted(directory)}/* 2>/dev/null; true",
        ),
        timeout_s=ADB_APP_OPERATION_TIMEOUT_S,
        runner=runner,
    )
    entries, truncated = parse_listing(execution.stdout, directory)
    parent = None if directory == DEVICE_ROOT else posixpath.dirname(directory)
    return _result(
        "files_list",
        ADBExecution(returncode=execution.returncode, stdout="", stderr=""),
        serial=validated_serial,
        path=directory,
        parent=parent,
        entries=entries,
        truncated=truncated,
    )


def download_file(
    serial: Any,
    path: Any,
    *,
    tools_status: Optional[Mapping[str, Any]] = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> DeviceFile:
    adb = _effective_adb_path(tools_status)
    validated_serial = _valid_serial(serial)
    file_path = valid_device_path(path)
    info = _stat(adb, validated_serial, file_path, runner)
    if info is None:
        raise DeviceFileError(RESULT_NOT_FOUND, "the file does not exist on the headset")
    if not info[0].startswith("regular"):
        raise DeviceFileError(RESULT_NOT_A_FILE, "only regular files can be downloaded")
    if info[1] > DOWNLOAD_MAX_BYTES:
        raise DeviceFileError(
            RESULT_FILE_TOO_LARGE,
            f"files larger than {DOWNLOAD_MAX_BYTES // (1024 * 1024)} MB cannot be downloaded here",
        )
    returncode, content, stderr = _run_binary(
        (adb, "-s", validated_serial, "exec-out", f"cat {_quoted(file_path)}"),
        timeout_s=300.0,
        max_bytes=DOWNLOAD_MAX_BYTES,
        runner=runner,
    )
    if returncode != 0:
        raise DeviceFileError("failed", stderr or "could not read the file")
    if len(content) != info[1]:
        raise DeviceFileError("failed", "the file changed while it was being read; try again")
    return DeviceFile(content, "application/octet-stream", _header_filename(posixpath.basename(file_path)))


def push_file(
    serial: Any,
    directory: Any,
    name: Any,
    source: Path,
    *,
    overwrite: bool = False,
    tools_status: Optional[Mapping[str, Any]] = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> Dict[str, Any]:
    adb = _effective_adb_path(tools_status)
    validated_serial = _valid_serial(serial)
    target_dir = valid_device_path(directory)
    file_name = valid_file_name(name)
    target = valid_device_path(posixpath.join(target_dir, file_name))
    info = _stat(adb, validated_serial, target_dir, runner)
    if info is None:
        raise DeviceFileError(RESULT_NOT_FOUND, "the destination folder does not exist")
    if info[0] != "directory":
        raise DeviceFileError(RESULT_NOT_A_DIRECTORY, "the destination is not a folder")
    existing = _stat(adb, validated_serial, target, runner)
    if existing is not None:
        if existing[0] == "directory":
            raise DeviceFileError(RESULT_FILE_EXISTS, "a folder with that name already exists")
        if not overwrite:
            raise DeviceFileError(RESULT_FILE_EXISTS, "a file with that name already exists")
    # adb push uses the sync protocol, so the target is not shell-interpreted.
    execution = _run(
        (adb, "-s", validated_serial, "push", str(source), target),
        timeout_s=UPLOAD_TIMEOUT_S,
        runner=runner,
    )
    return _result(
        "files_upload",
        ADBExecution(returncode=execution.returncode, stdout="", stderr=execution.stderr),
        serial=validated_serial,
        path=target,
        overwritten=existing is not None,
    )


def _header_bool(handler: Any, name: str) -> bool:
    return (handler.headers.get(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def _respond_error(handler: Any, cid: str, status: int, result_code: str, message: str) -> None:
    handler._respond(
        status,
        handler._envelope(
            correlation_id=cid,
            result_code=result_code,
            warnings=[],
            data={
                "schema_version": 1,
                "operation": "files_upload",
                "success": False,
                "result_code": result_code,
                "returncode": None,
                "stdout": "",
                "stderr": message,
                "data": {},
            },
        ),
    )


def _stream_body(handler: Any, length: int, target: BinaryIO) -> None:
    remaining = length
    while remaining:
        chunk = handler.rfile.read(min(UPLOAD_CHUNK_BYTES, remaining))
        if not chunk:
            raise OSError("upload ended before Content-Length bytes were received")
        target.write(chunk)
        remaining -= len(chunk)
    target.flush()
    os.fsync(target.fileno())


def handle_file_upload(
    handler: Any,
    cid: str,
    *,
    status_for: Callable[[str], int],
    failure: Callable[[str, BaseException], Dict[str, Any]],
) -> None:
    """Stream one authenticated upload to staging, push it, then remove it."""

    try:
        length = int(handler.headers.get("Content-Length", "0"))
    except (TypeError, ValueError):
        length = 0
    if length <= 0:
        _respond_error(handler, cid, 400, "invalid_request", "the uploaded file is empty")
        return
    if length > UPLOAD_MAX_BYTES:
        _respond_error(handler, cid, 413, RESULT_FILE_TOO_LARGE, "the file exceeds the 4 GB upload limit")
        return
    content_type = (handler.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if content_type != "application/octet-stream":
        _respond_error(handler, cid, 400, "invalid_request", "uploads must use application/octet-stream")
        return

    serial = (handler.headers.get("X-VRhotspot-Serial") or "").strip()
    directory = unquote((handler.headers.get("X-VRhotspot-Dir") or "").strip())
    name = unquote((handler.headers.get("X-VRhotspot-File-Name") or "").strip())
    overwrite = _header_bool(handler, "X-VRhotspot-Overwrite")
    try:
        _valid_serial(serial)
        valid_device_path(directory)
        valid_file_name(name)
    except Exception as exc:
        result = failure("files_upload", exc)
        _respond_error(handler, cid, 400, str(result["result_code"]), str(result["stderr"]))
        return

    try:
        FILE_UPLOAD_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(FILE_UPLOAD_DIR, 0o700)
        fd, staging_name = tempfile.mkstemp(prefix=".file-upload-", dir=FILE_UPLOAD_DIR)
    except OSError:
        _respond_error(handler, cid, 500, "failed", "could not prepare the upload")
        return
    staging = Path(staging_name)
    try:
        with os.fdopen(fd, "wb") as upload:
            _stream_body(handler, length, upload)
        try:
            result = push_file(serial, directory, name, staging, overwrite=overwrite)
        except Exception as exc:
            result = failure("files_upload", exc)
        result_code = str(result.get("result_code") or "failed")
        handler._respond(
            status_for(result_code),
            handler._envelope(correlation_id=cid, result_code=result_code, data=result, warnings=[]),
        )
    except OSError:
        _respond_error(handler, cid, 400, "invalid_request", "the upload could not be read")
    finally:
        try:
            staging.unlink()
        except OSError:
            pass
