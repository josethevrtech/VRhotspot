"""Headset screen capture through fixed, typed ADB commands.

Screenshots stream PNG bytes from ``exec-out screencap -p``. Recordings run
``screenrecord`` into one fixed scratch file under ``/data/local/tmp``, copy it
back with ``exec-out cat``, and always remove it. Durations, sizes, and output
are bounded, and nothing is written to the daemon host's filesystem.
"""

from __future__ import annotations

from dataclasses import dataclass
import datetime as _dt
import subprocess
import threading
from typing import Any, Callable, Dict, Mapping, Optional, Sequence

from vr_hotspotd.devtools.adb_operations import (
    RESULT_FAILED,
    RESULT_INVALID_REQUEST,
    RESULT_OK,
    RESULT_OUTPUT_LIMIT,
    RESULT_TIMEOUT,
    RESULT_TOOLS_UNAVAILABLE,
    ADBOperationError,
    _device_argv,
    _effective_adb_path,
    _valid_serial,
)


SCREENSHOT_TIMEOUT_S = 30.0
SCREENSHOT_MAX_BYTES = 32 * 1024 * 1024
RECORDING_MIN_S = 1
RECORDING_MAX_S = 30
RECORDING_DEFAULT_S = 10
RECORDING_BIT_RATE = 8_000_000
RECORDING_MAX_BYTES = 64 * 1024 * 1024
RECORDING_DEVICE_PATH = "/data/local/tmp/vrhotspot-capture.mp4"
RESULT_BUSY = "capture_busy"
RESULT_INVALID_MEDIA = "invalid_media"

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

_RECORDING_LOCK = threading.Lock()


class CaptureError(ADBOperationError):
    """A capture failed in a way that maps to a specific result code."""

    def __init__(self, result_code: str, message: str) -> None:
        super().__init__(message)
        self.result_code = result_code


@dataclass(frozen=True)
class CaptureMedia:
    content: bytes
    content_type: str
    filename: str


def _decode_error(value: bytes) -> str:
    return value[:4096].decode("utf-8", errors="replace").strip()


def _run_binary(
    argv: Sequence[str],
    *,
    timeout_s: float,
    max_bytes: int,
    runner: Callable[..., subprocess.CompletedProcess[bytes]],
) -> tuple[int, bytes, str]:
    completed = runner(
        list(argv),
        input=None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout_s,
        check=False,
        shell=False,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"},
    )
    stdout = completed.stdout or b""
    if len(stdout) > max_bytes:
        raise CaptureError(RESULT_OUTPUT_LIMIT, "capture exceeded the configured size limit")
    return int(completed.returncode), stdout, _decode_error(completed.stderr or b"")


def _valid_duration(value: Any) -> int:
    if value in (None, ""):
        return RECORDING_DEFAULT_S
    if isinstance(value, bool):
        raise ADBOperationError("duration_s must be an integer")
    try:
        duration = int(value)
    except (TypeError, ValueError) as exc:
        raise ADBOperationError("duration_s must be an integer") from exc
    if str(duration) != str(value).strip() and not isinstance(value, int):
        raise ADBOperationError("duration_s must be an integer")
    if not RECORDING_MIN_S <= duration <= RECORDING_MAX_S:
        raise ADBOperationError(
            f"duration_s must be between {RECORDING_MIN_S} and {RECORDING_MAX_S} seconds"
        )
    return duration


def _filename(prefix: str, extension: str, now: Optional[_dt.datetime]) -> str:
    moment = now or _dt.datetime.now()
    return f"{prefix}-{moment.strftime('%Y%m%d-%H%M%S')}.{extension}"


def take_screenshot(
    serial: Any,
    *,
    tools_status: Optional[Mapping[str, Any]] = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    now: Optional[_dt.datetime] = None,
) -> CaptureMedia:
    adb = _effective_adb_path(tools_status)
    validated_serial = _valid_serial(serial)
    returncode, content, stderr = _run_binary(
        (adb, "-s", validated_serial, "exec-out", "screencap", "-p"),
        timeout_s=SCREENSHOT_TIMEOUT_S,
        max_bytes=SCREENSHOT_MAX_BYTES,
        runner=runner,
    )
    if returncode != 0:
        raise CaptureError(RESULT_FAILED, stderr or "screencap failed")
    if not content.startswith(PNG_SIGNATURE):
        raise CaptureError(
            RESULT_INVALID_MEDIA,
            "the headset did not return a PNG image; screen capture may be unavailable",
        )
    return CaptureMedia(content, "image/png", _filename("headset-screenshot", "png", now))


def record_screen(
    serial: Any,
    duration_s: Any = RECORDING_DEFAULT_S,
    *,
    tools_status: Optional[Mapping[str, Any]] = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    now: Optional[_dt.datetime] = None,
) -> CaptureMedia:
    adb = _effective_adb_path(tools_status)
    validated_serial = _valid_serial(serial)
    duration = _valid_duration(duration_s)
    if not _RECORDING_LOCK.acquire(blocking=False):
        raise CaptureError(RESULT_BUSY, "another screen recording is already in progress")
    try:
        record_rc, _out, record_err = _run_binary(
            _device_argv(
                adb,
                validated_serial,
                "shell",
                "screenrecord",
                "--time-limit",
                str(duration),
                "--bit-rate",
                str(RECORDING_BIT_RATE),
                RECORDING_DEVICE_PATH,
            ),
            timeout_s=duration + 20.0,
            max_bytes=64 * 1024,
            runner=runner,
        )
        if record_rc != 0:
            raise CaptureError(RESULT_FAILED, record_err or "screenrecord failed")
        read_rc, content, read_err = _run_binary(
            (adb, "-s", validated_serial, "exec-out", "cat", RECORDING_DEVICE_PATH),
            timeout_s=60.0,
            max_bytes=RECORDING_MAX_BYTES,
            runner=runner,
        )
        if read_rc != 0:
            raise CaptureError(RESULT_FAILED, read_err or "could not read the recording")
        if len(content) < 12 or content[4:8] != b"ftyp":
            raise CaptureError(
                RESULT_INVALID_MEDIA,
                "the headset did not produce an MP4 recording; screen recording may be unavailable",
            )
        return CaptureMedia(content, "video/mp4", _filename("headset-recording", "mp4", now))
    finally:
        try:
            _run_binary(
                _device_argv(adb, validated_serial, "shell", "rm", "-f", RECORDING_DEVICE_PATH),
                timeout_s=15.0,
                max_bytes=64 * 1024,
                runner=runner,
            )
        except Exception:
            pass
        _RECORDING_LOCK.release()


def capture_failure(operation: str, exc: BaseException) -> Dict[str, Any]:
    """Map a capture exception to the standard Developer Hub result envelope."""

    if isinstance(exc, subprocess.TimeoutExpired):
        result_code, message = RESULT_TIMEOUT, "capture timed out"
    elif isinstance(exc, CaptureError):
        result_code, message = exc.result_code, str(exc)
    elif isinstance(exc, ADBOperationError):
        message = str(exc)
        if message in ("ADB is not installed", "ADB tools status is unavailable"):
            result_code = RESULT_TOOLS_UNAVAILABLE
        else:
            result_code = RESULT_INVALID_REQUEST
    else:
        result_code, message = RESULT_FAILED, "capture failed"
    return {
        "schema_version": 1,
        "operation": operation,
        "success": False,
        "result_code": result_code,
        "returncode": None,
        "stdout": "",
        "stderr": message,
        "data": {},
    }


__all__ = [
    "CaptureMedia",
    "RECORDING_MAX_S",
    "RESULT_BUSY",
    "RESULT_INVALID_MEDIA",
    "RESULT_OK",
    "capture_failure",
    "record_screen",
    "take_screenshot",
]
