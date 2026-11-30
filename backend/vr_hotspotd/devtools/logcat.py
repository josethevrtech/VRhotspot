"""Bounded logcat snapshots for the VRhotspot Developer Hub.

The daemon serves HTTP with ``BaseHTTPRequestHandler``, so logcat is never held
open as a stream. Every call is one ``logcat -d`` dump with a hard line cap;
live views poll with ``-T <epoch>`` from the newest entry they have seen.

All argv is built from validated values. Text filtering happens here in Python
and is never passed to adb or the device shell. Log contents are returned to
the caller only and are never written to the daemon's own log.
"""

from __future__ import annotations

import re
import subprocess
from typing import Any, Callable, Dict, List, Mapping, Optional

from vr_hotspotd.devtools.adb_operations import (
    ADB_APP_OPERATION_TIMEOUT_S,
    ADBExecution,
    ADBOperationError,
    _device_argv,
    _effective_adb_path,
    _result,
    _run,
    _valid_bool,
    _valid_package_name,
    _valid_serial,
)


LOGCAT_DEFAULT_LINES = 500
LOGCAT_MAX_LINES = 1000
LOGCAT_CRASH_DEFAULT_LINES = 200
LOGCAT_ANR_SCAN_LINES = 1000
LOGCAT_TEXT_FILTER_MAX = 200
LOGCAT_LEVELS = ("V", "D", "I", "W", "E", "F")
_OUTPUT_LIMIT_MESSAGE = "ADB output exceeded the configured limit"

# ``-v epoch`` keeps timestamps free of spaces so they round-trip through
# ``-T`` unchanged: seconds since the epoch with millisecond precision.
_SINCE_RE = re.compile(r"^[0-9]{1,12}\.[0-9]{3}$")
_PID_RE = re.compile(r"^[0-9]{1,10}$")
_LINE_RE = re.compile(
    r"^\s*(?P<ts>[0-9]+\.[0-9]+)\s+(?P<pid>[0-9]+)\s+(?P<tid>[0-9]+)\s+"
    r"(?P<level>[VDIWEFAS])\s+(?P<tag>.*?)\s*: (?P<message>.*)$"
)
_BUFFER_MARKER = "--------- beginning of "


def _valid_lines(value: Any, *, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise ADBOperationError(f"lines must be an integer between 1 and {LOGCAT_MAX_LINES}")
    try:
        lines = int(value)
    except (TypeError, ValueError) as exc:
        raise ADBOperationError(
            f"lines must be an integer between 1 and {LOGCAT_MAX_LINES}"
        ) from exc
    if not 1 <= lines <= LOGCAT_MAX_LINES:
        raise ADBOperationError(f"lines must be an integer between 1 and {LOGCAT_MAX_LINES}")
    return lines


def _valid_level(value: Any) -> str:
    if value is None or value == "":
        return "V"
    if not isinstance(value, str) or value.upper() not in LOGCAT_LEVELS:
        raise ADBOperationError("level must be one of V, D, I, W, E, F")
    return value.upper()


def _valid_since(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _SINCE_RE.fullmatch(value):
        raise ADBOperationError("since must be an epoch timestamp such as 1764538000.123")
    return value


def _valid_pid(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ADBOperationError("pid must be a positive integer")
    text = str(value)
    if not _PID_RE.fullmatch(text) or int(text) <= 0:
        raise ADBOperationError("pid must be a positive integer")
    return int(text)


def _valid_text_filter(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > LOGCAT_TEXT_FILTER_MAX or "\x00" in value:
        raise ADBOperationError(
            f"text must be a string of at most {LOGCAT_TEXT_FILTER_MAX} characters"
        )
    return value.strip()


def parse_logcat_lines(text: str) -> List[Dict[str, Any]]:
    """Parse ``logcat -v epoch -v threadtime`` output into entries.

    Lines that do not match the format (wrapped native traces, vendor noise)
    are kept as ``{"raw": line}`` instead of being guessed at or dropped.
    """

    entries: List[Dict[str, Any]] = []
    for line in text.splitlines():
        if not line.strip() or line.startswith(_BUFFER_MARKER):
            continue
        match = _LINE_RE.match(line)
        if match is None:
            entries.append({"raw": line})
            continue
        entries.append(
            {
                "ts": match.group("ts"),
                "pid": int(match.group("pid")),
                "tid": int(match.group("tid")),
                "level": match.group("level"),
                "tag": match.group("tag"),
                "message": match.group("message"),
            }
        )
    return entries


def _matches_text(entry: Mapping[str, Any], needle: str) -> bool:
    if not needle:
        return True
    lowered = needle.lower()
    if "raw" in entry:
        return lowered in str(entry["raw"]).lower()
    return lowered in str(entry.get("tag", "")).lower() or lowered in str(
        entry.get("message", "")
    ).lower()


def _logcat_argv(adb: str, serial: str, *arguments: str) -> List[str]:
    return list(_device_argv(adb, serial, "logcat", "-d", "-v", "epoch", "-v", "threadtime", *arguments))


def _without_stdout(execution: ADBExecution) -> ADBExecution:
    # Parsed entries are returned in ``data``; repeating the raw dump in
    # ``stdout`` would double every response.
    return ADBExecution(returncode=execution.returncode, stdout="", stderr=execution.stderr)


def _resolve_package_pids(
    adb: str,
    serial: str,
    package: str,
    runner: Callable[..., subprocess.CompletedProcess[bytes]],
) -> List[int]:
    execution = _run(
        _device_argv(adb, serial, "shell", "pidof", package),
        timeout_s=ADB_APP_OPERATION_TIMEOUT_S,
        runner=runner,
    )
    if execution.returncode != 0:
        return []
    return [int(token) for token in execution.stdout.split() if _PID_RE.fullmatch(token)]


def logcat_snapshot(
    serial: Any,
    *,
    lines: Any = None,
    level: Any = None,
    package: Any = None,
    pid: Any = None,
    since: Any = None,
    text: Any = None,
    tools_status: Optional[Mapping[str, Any]] = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> Dict[str, Any]:
    """Return one bounded dump of the main/system/crash buffers."""

    adb = _effective_adb_path(tools_status)
    validated_serial = _valid_serial(serial)
    line_cap = _valid_lines(lines, default=LOGCAT_DEFAULT_LINES)
    min_level = _valid_level(level)
    validated_package = None if package in (None, "") else _valid_package_name(package)
    validated_pid = _valid_pid(pid)
    validated_since = _valid_since(since)
    needle = _valid_text_filter(text)
    if validated_package is not None and validated_pid is not None:
        raise ADBOperationError("use either package or pid, not both")

    filters = {
        "serial": validated_serial,
        "lines": line_cap,
        "level": min_level,
        "package": validated_package,
        "pid": validated_pid,
        "since": validated_since,
        "text": needle,
    }

    if validated_package is not None:
        pids = _resolve_package_pids(adb, validated_serial, validated_package, runner)
        if not pids:
            return _result(
                "logcat",
                ADBExecution(returncode=0, stdout="", stderr=""),
                **filters,
                package_running=False,
                entries=[],
                truncated=False,
                cursor_reset=False,
                cursor=validated_since,
            )
        validated_pid = pids[0]
        filters["pid"] = validated_pid

    def dump(window: List[str]) -> ADBExecution:
        arguments = list(window)
        if validated_pid is not None:
            arguments.append(f"--pid={validated_pid}")
        arguments.append(f"*:{min_level}")
        return _run(
            _logcat_argv(adb, validated_serial, *arguments),
            timeout_s=ADB_APP_OPERATION_TIMEOUT_S,
            runner=runner,
        )

    tail_window = ["-t", str(line_cap)]
    cursor_reset = False
    if validated_since is None:
        execution = dump(tail_window)
    else:
        try:
            execution = dump(["-T", validated_since])
        except ADBOperationError as exc:
            # ``-T`` is not line-capped. After a long pause or on a chatty
            # headset the backlog can exceed the output limit, and the cursor
            # would never advance. Skip the backlog and resume from the tail.
            if str(exc) != _OUTPUT_LIMIT_MESSAGE:
                raise
            execution = dump(tail_window)
            cursor_reset = True
    entries: List[Dict[str, Any]] = []
    truncated = cursor_reset
    if execution.returncode == 0:
        entries = [entry for entry in parse_logcat_lines(execution.stdout) if _matches_text(entry, needle)]
        if len(entries) > line_cap:
            truncated = True
            entries = entries[-line_cap:]
    cursor = validated_since
    for entry in reversed(entries):
        if "ts" in entry:
            cursor = entry["ts"]
            break
    return _result(
        "logcat",
        _without_stdout(execution),
        **filters,
        package_running=None if validated_package is None else True,
        entries=entries,
        truncated=truncated,
        cursor_reset=cursor_reset,
        cursor=cursor,
    )


def _anr_entries(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [entry for entry in entries if entry.get("tag") == "am_anr"]


def logcat_crashes(
    serial: Any,
    *,
    lines: Any = None,
    tools_status: Optional[Mapping[str, Any]] = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> Dict[str, Any]:
    """Return the crash buffer plus ``am_anr`` records from the events buffer."""

    adb = _effective_adb_path(tools_status)
    validated_serial = _valid_serial(serial)
    line_cap = _valid_lines(lines, default=LOGCAT_CRASH_DEFAULT_LINES)

    crash_execution = _run(
        _logcat_argv(adb, validated_serial, "-b", "crash", "-t", str(line_cap)),
        timeout_s=ADB_APP_OPERATION_TIMEOUT_S,
        runner=runner,
    )
    crashes = parse_logcat_lines(crash_execution.stdout) if crash_execution.returncode == 0 else []

    anr_execution = _run(
        _logcat_argv(
            adb,
            validated_serial,
            "-b",
            "events",
            "-t",
            str(LOGCAT_ANR_SCAN_LINES),
            "am_anr:I",
            "*:S",
        ),
        timeout_s=ADB_APP_OPERATION_TIMEOUT_S,
        runner=runner,
    )
    anrs = _anr_entries(parse_logcat_lines(anr_execution.stdout)) if anr_execution.returncode == 0 else []

    combined = ADBExecution(
        returncode=crash_execution.returncode or anr_execution.returncode,
        stdout="",
        stderr="\n".join(part for part in (crash_execution.stderr, anr_execution.stderr) if part),
    )
    return _result(
        "logcat_crashes",
        combined,
        serial=validated_serial,
        lines=line_cap,
        crashes=crashes[-line_cap:],
        anrs=anrs[-line_cap:],
    )


def logcat_clear(
    serial: Any,
    *,
    confirm: Any = None,
    tools_status: Optional[Mapping[str, Any]] = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> Dict[str, Any]:
    """Clear the device's default log buffers. Requires ``confirm: true``."""

    adb = _effective_adb_path(tools_status)
    validated_serial = _valid_serial(serial)
    if _valid_bool(confirm, name="confirm", default=False) is not True:
        raise ADBOperationError("clearing device logs requires confirm=true")
    execution = _run(
        _device_argv(adb, validated_serial, "logcat", "-c"),
        timeout_s=ADB_APP_OPERATION_TIMEOUT_S,
        runner=runner,
    )
    return _result("logcat_clear", execution, serial=validated_serial)
