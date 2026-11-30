"""Typed application details and recent install history for Developer Hub.

Package details come from two fixed, read-only commands (``dumpsys package``
and ``pm path``) plus ``stat`` on APK paths the device reported and that pass
a strict path allowlist. Nothing here accepts a free-form command.

Install history is an in-memory, bounded record kept by the daemon so the
Web Portal, Flatpak shell, and CLI see the same recent activity. It never
stores host filesystem paths, only APK file names and package names.
"""

from __future__ import annotations

from collections import deque
import datetime as _dt
from pathlib import PurePosixPath
import re
import subprocess
import threading
from typing import Any, Callable, Deque, Dict, List, Mapping, Optional

from vr_hotspotd.devtools.adb_operations import (
    ADB_APP_OPERATION_TIMEOUT_S,
    ADBExecution,
    _device_argv,
    _effective_adb_path,
    _result,
    _run,
    _valid_package_name,
    _valid_serial,
)


MAX_PERMISSIONS = 400
MAX_APK_PATHS = 32
HISTORY_LIMIT = 100
HISTORY_OPERATIONS = frozenset({"install", "uninstall", "clear_data"})

# APK locations Android reports from ``pm path``. Anything else is ignored so a
# path can never smuggle shell syntax into the follow-up ``stat`` command.
_APK_PATH_RE = re.compile(
    r"^/(?:data/app|system|system_ext|product|vendor|apex)/[A-Za-z0-9._~=+,@/-]+\.apk$"
)
_PERMISSION_RE = re.compile(r"^[A-Za-z0-9_.]+$")
_GRANT_RE = re.compile(r"^([A-Za-z0-9_.]+): granted=(true|false)\b")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _package_block(text: str, package: str) -> Optional[List[str]]:
    """Return the lines of the first ``Package [name]`` block for ``package``."""

    lines = text.splitlines()
    marker = f"Package [{package}]"
    for index, line in enumerate(lines):
        if line.strip().startswith(marker):
            base = _indent(line)
            block: List[str] = []
            for follow in lines[index + 1 :]:
                if follow.strip() and _indent(follow) <= base:
                    break
                block.append(follow)
            return block
    return None


def _first(pattern: str, lines: List[str]) -> Optional[str]:
    compiled = re.compile(pattern)
    for line in lines:
        match = compiled.search(line)
        if match:
            return match.group(1)
    return None


def _int_or_none(value: Optional[str]) -> Optional[int]:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _installer(lines: List[str]) -> Optional[str]:
    for pattern in (
        r"\binstallerPackageName=(\S+)",
        r"\binstallInitiatingPackageName=(\S+)",
    ):
        value = _first(pattern, lines)
        if value and value != "null":
            return value
    return None


def _permissions(lines: List[str]) -> tuple[List[Dict[str, Any]], bool]:
    """Merge requested, install, and runtime permission sections."""

    by_name: Dict[str, Dict[str, Any]] = {}
    section = ""
    section_indent = -1
    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            continue
        lowered = stripped.lower()
        if lowered in (
            "requested permissions:",
            "install permissions:",
            "runtime permissions:",
        ):
            section = lowered.split()[0]
            section_indent = _indent(raw)
            continue
        if section and _indent(raw) <= section_indent:
            section = ""
        if not section:
            continue
        grant = _GRANT_RE.match(stripped)
        if grant:
            name, granted = grant.group(1), grant.group(2) == "true"
        elif section == "requested" and _PERMISSION_RE.fullmatch(stripped):
            name, granted = stripped, None
        else:
            continue
        entry = by_name.setdefault(
            name,
            {"name": name, "requested": False, "granted": None, "kind": None},
        )
        if section == "requested":
            entry["requested"] = True
        else:
            entry["kind"] = section
            entry["granted"] = granted
    permissions = sorted(by_name.values(), key=lambda item: item["name"])
    truncated = len(permissions) > MAX_PERMISSIONS
    return permissions[:MAX_PERMISSIONS], truncated


def parse_package_details(text: str, package: str) -> Dict[str, Any]:
    """Parse one package's details from ``dumpsys package <name>`` output."""

    block = _package_block(text, package)
    if block is None:
        return {"found": False}
    permissions, truncated = _permissions(block)
    return {
        "found": True,
        "version_name": _first(r"\bversionName=(\S+)", block),
        "version_code": _int_or_none(_first(r"\bversionCode=(\d+)", block)),
        "min_sdk": _int_or_none(_first(r"\bminSdk=(\d+)", block)),
        "target_sdk": _int_or_none(_first(r"\btargetSdk=(\d+)", block)),
        "installer": _installer(block),
        "first_install_time": _first(r"\bfirstInstallTime=(.+?)\s*$", block),
        "last_update_time": _first(r"\blastUpdateTime=(.+?)\s*$", block),
        "permissions": permissions,
        "permissions_truncated": truncated,
    }


def parse_apk_paths(text: str) -> List[str]:
    """Return allowlisted APK paths from ``pm path`` output."""

    paths: List[str] = []
    for line in text.splitlines():
        value = line.strip()
        if not value.startswith("package:"):
            continue
        path = value[len("package:") :]
        if ".." in PurePosixPath(path).parts or not _APK_PATH_RE.fullmatch(path):
            continue
        paths.append(path)
    return paths[:MAX_APK_PATHS]


def parse_stat_sizes(text: str) -> Optional[int]:
    total = 0
    seen = False
    for line in text.splitlines():
        value = line.strip()
        if not value:
            continue
        if not value.isdigit():
            return None
        total += int(value)
        seen = True
    return total if seen else None


def adb_package_details(
    serial: Any,
    package: Any,
    *,
    tools_status: Optional[Mapping[str, Any]] = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> Dict[str, Any]:
    adb = _effective_adb_path(tools_status)
    validated_serial = _valid_serial(serial)
    validated_package = _valid_package_name(package)

    dump = _run(
        _device_argv(adb, validated_serial, "shell", "dumpsys", "package", validated_package),
        timeout_s=ADB_APP_OPERATION_TIMEOUT_S,
        runner=runner,
    )
    details: Dict[str, Any] = {"found": False}
    if dump.returncode == 0:
        details = parse_package_details(dump.stdout, validated_package)

    apk_size_bytes: Optional[int] = None
    apk_count = 0
    if details.get("found"):
        paths_run = _run(
            _device_argv(adb, validated_serial, "shell", "pm", "path", validated_package),
            timeout_s=ADB_APP_OPERATION_TIMEOUT_S,
            runner=runner,
        )
        paths = parse_apk_paths(paths_run.stdout) if paths_run.returncode == 0 else []
        apk_count = len(paths)
        if paths:
            stat_run = _run(
                _device_argv(adb, validated_serial, "shell", "stat", "-c", "%s", *paths),
                timeout_s=ADB_APP_OPERATION_TIMEOUT_S,
                runner=runner,
            )
            if stat_run.returncode == 0:
                apk_size_bytes = parse_stat_sizes(stat_run.stdout)

    # The raw dumpsys text is large and includes unrelated device state, so the
    # public result carries only the parsed fields.
    if dump.returncode != 0:
        execution = ADBExecution(returncode=dump.returncode, stdout="", stderr=dump.stderr)
    elif not details.get("found"):
        execution = ADBExecution(
            returncode=1,
            stdout="",
            stderr="package is not installed for the current user",
        )
    else:
        execution = ADBExecution(returncode=0, stdout="", stderr="")
    return _result(
        "package_details",
        execution,
        serial=validated_serial,
        package=validated_package,
        apk_size_bytes=apk_size_bytes,
        apk_count=apk_count,
        **details,
    )


class AppHistory:
    """Thread-safe, bounded record of recent app install activity."""

    def __init__(self, limit: int = HISTORY_LIMIT) -> None:
        self._entries: Deque[Dict[str, Any]] = deque(maxlen=limit)
        self._lock = threading.Lock()

    def record(
        self,
        result: Mapping[str, Any],
        *,
        apk_name: Optional[str] = None,
        package: Optional[str] = None,
        now: Optional[_dt.datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        operation = str(result.get("operation") or "")
        if operation not in HISTORY_OPERATIONS:
            return None
        data = result.get("data") if isinstance(result.get("data"), Mapping) else {}
        serial = data.get("serial")
        resolved_package = package or data.get("package")
        if not apk_name and isinstance(data.get("apk_path"), str):
            apk_name = PurePosixPath(data["apk_path"]).name
        moment = now or _dt.datetime.now(_dt.timezone.utc)
        entry = {
            "timestamp": moment.astimezone(_dt.timezone.utc).isoformat(timespec="seconds"),
            "operation": operation,
            "serial": serial if isinstance(serial, str) else None,
            "package": resolved_package if isinstance(resolved_package, str) else None,
            "apk_name": apk_name if isinstance(apk_name, str) else None,
            "success": bool(result.get("success")),
            "result_code": str(result.get("result_code") or ""),
        }
        with self._lock:
            self._entries.append(entry)
        return entry

    def entries(self, serial: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._entries)
        if serial:
            items = [item for item in items if item.get("serial") == serial]
        return list(reversed(items))

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


APP_HISTORY = AppHistory()


def app_history_result(serial: Any = None) -> Dict[str, Any]:
    """Return recent activity, optionally limited to one validated serial."""

    selected = _valid_serial(serial) if serial not in (None, "") else None
    return {
        "schema_version": 1,
        "operation": "history",
        "success": True,
        "result_code": "ok",
        "returncode": 0,
        "stdout": "",
        "stderr": "",
        "data": {"serial": selected, "entries": APP_HISTORY.entries(selected)},
    }
