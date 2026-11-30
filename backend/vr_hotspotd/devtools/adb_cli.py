"""Command-line client for VRhotspot Developer Hub operations."""

from __future__ import annotations

import argparse
import errno
import getpass
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Dict, Mapping, Optional, Sequence
from urllib.parse import quote, urlencode
from urllib.request import Request
import uuid

from vr_hotspotd import cli as base_cli


TOOLS_STATUS_PATH = "/v1/devbridge/tools/status"
TOOLS_INSTALL_PATH = "/v1/devbridge/tools/install"
TOOLS_REMOVE_PATH = "/v1/devbridge/tools/remove"
ADB_VERSION_PATH = "/v1/devbridge/adb/version"
ADB_DEVICES_PATH = "/v1/devbridge/adb/devices"
ADB_PAIR_PATH = "/v1/devbridge/adb/pair"
ADB_CONNECT_PATH = "/v1/devbridge/adb/connect"
ADB_DISCONNECT_PATH = "/v1/devbridge/adb/disconnect"
ADB_PACKAGES_PATH = "/v1/devbridge/adb/packages"
ADB_PACKAGE_DETAILS_PATH = "/v1/devbridge/adb/package-details"
ADB_HISTORY_PATH = "/v1/devbridge/adb/history"
ADB_INSTALL_PATH = "/v1/devbridge/adb/install"
ADB_LAUNCH_PATH = "/v1/devbridge/adb/launch"
ADB_STOP_PATH = "/v1/devbridge/adb/stop"
ADB_CLEAR_DATA_PATH = "/v1/devbridge/adb/clear-data"
ADB_UNINSTALL_PATH = "/v1/devbridge/adb/uninstall"
CAPTURE_SCREENSHOT_PATH = "/v1/devbridge/adb/capture/screenshot"
CAPTURE_RECORDING_PATH = "/v1/devbridge/adb/capture/recording"
CAPTURE_MAX_BYTES = 64 * 1024 * 1024
FILES_LIST_PATH = "/v1/devbridge/adb/files/list"
FILES_DOWNLOAD_PATH = "/v1/devbridge/adb/files/download"
FILES_UPLOAD_PATH = "/v1/devbridge/adb/files/upload"
FILES_DOWNLOAD_MAX_BYTES = 256 * 1024 * 1024
_CAPTURE_FILENAME_RE = re.compile(r'filename="(headset-[A-Za-z0-9-]+\.(?:png|mp4))"')
ADB_LOGCAT_PATH = "/v1/devbridge/adb/logcat"
ADB_LOGCAT_CRASHES_PATH = "/v1/devbridge/adb/logcat/crashes"
ADB_LOGCAT_CLEAR_PATH = "/v1/devbridge/adb/logcat/clear"
ADB_PERFORMANCE_PATH = "/v1/devbridge/adb/performance"
_LOGCAT_MAX_LINES = 1000
_LOGCAT_SINCE_RE = re.compile(r"^[0-9]{1,12}\.[0-9]{3}$")
ADB_DEFAULT_PORT = 5555
_PAIRING_CODE_RE = re.compile(r"^[0-9]{6}$")
_SERIAL_RE = re.compile(r"^[A-Za-z0-9._:-]{1,255}$")
_PACKAGE_NAME_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+$"
)


class ADBCLIError(base_cli.CLIError):
    """Expected Developer Hub CLI error suitable for terminal output."""


def _validated_port_argument(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer between 1 and 65535") from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("must be an integer between 1 and 65535")
    return port


def _validated_serial_argument(value: str) -> str:
    if not _SERIAL_RE.fullmatch(value or ""):
        raise argparse.ArgumentTypeError(
            "contains unsupported characters; expected an adb serial such as "
            "192.168.68.23:5555"
        )
    return value


def _validated_package_argument(value: str) -> str:
    if not _PACKAGE_NAME_RE.fullmatch(value or ""):
        raise argparse.ArgumentTypeError(
            "must be an Android package name such as com.example.application"
        )
    return value


def _validated_apk_path_argument(value: str) -> str:
    if not value or len(value) > 4096 or "\x00" in value:
        raise argparse.ArgumentTypeError("must be an absolute path ending in .apk")
    path = Path(value)
    if not path.is_absolute() or path.suffix.lower() != ".apk":
        raise argparse.ArgumentTypeError("must be an absolute path ending in .apk")
    return str(path)


def _validated_logcat_lines_argument(value: str) -> int:
    try:
        lines = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"must be an integer between 1 and {_LOGCAT_MAX_LINES}"
        ) from exc
    if not 1 <= lines <= _LOGCAT_MAX_LINES:
        raise argparse.ArgumentTypeError(f"must be an integer between 1 and {_LOGCAT_MAX_LINES}")
    return lines


def _validated_logcat_since_argument(value: str) -> str:
    if not _LOGCAT_SINCE_RE.fullmatch(value or ""):
        raise argparse.ArgumentTypeError(
            "must be an epoch timestamp such as 1764538000.123 (a previous result's cursor)"
        )
    return value


def _validated_pid_argument(value: str) -> int:
    if not (value or "").isdigit() or int(value) <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return int(value)


def _read_pairing_code() -> str:
    try:
        if sys.stdin.isatty():
            code = getpass.getpass("Wireless Debugging pairing code: ", stream=sys.stderr)
        else:
            code = sys.stdin.readline(65).rstrip("\r\n")
    except (EOFError, OSError, UnicodeError) as exc:
        raise ADBCLIError("Unable to read the Wireless Debugging pairing code.") from exc
    if not _PAIRING_CODE_RE.fullmatch(code):
        raise ADBCLIError("Wireless Debugging pairing code must contain exactly six digits.")
    return code


def _redact_values(value: object, secrets: Sequence[str]) -> str:
    text = base_cli._redacted_error_text(value, "")
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


def _sanitized_cli_error(exc: Exception, secrets: Sequence[str]) -> ADBCLIError:
    return ADBCLIError(_redact_values(exc, secrets))


def _contains_any_secret(value: Any, secrets: Sequence[str]) -> bool:
    return any(secret and base_cli._contains_secret(value, secret) for secret in secrets)


def _request_api_data(
    api_url: str,
    path: str,
    *,
    method: str,
    token: str,
    timeout: float,
    correlation_prefix: str,
    payload_description: str,
    body: Optional[Mapping[str, Any]] = None,
    sensitive_values: Sequence[str] = (),
    raw_body: Any = None,
    raw_headers: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    endpoint = base_cli._validated_api_url(api_url) + path
    token = base_cli._validated_token(token)
    secrets = tuple(value for value in (token, *sensitive_values) if value)
    headers = {
        "Accept": "application/json",
        "User-Agent": "vr-hotspot-adb-cli",
        "X-Correlation-Id": f"{correlation_prefix}-{uuid.uuid4()}",
    }
    request_data = None
    if body is not None:
        request_data = json.dumps(dict(body), separators=(",", ":")).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif raw_body is not None:
        request_data = raw_body
        headers.update(dict(raw_headers or {}))
    if token:
        headers["X-Api-Token"] = token

    transport_exc: Optional[Exception] = None
    try:
        request = Request(endpoint, data=request_data, headers=headers, method=method)
        with base_cli._open_preflight_request(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
            raw = response.read()
    except base_cli.CLIError as exc:
        raise _sanitized_cli_error(exc, secrets) from None
    except Exception as exc:
        transport_exc = exc

    if transport_exc is not None:
        transport_error = base_cli._transport_cli_error(
            transport_exc,
            endpoint=endpoint,
            token=token,
        )
        transport_exc = None
        raise _sanitized_cli_error(transport_error, secrets) from None

    if 300 <= status < 400:
        raise _sanitized_cli_error(base_cli._redirect_error(status), secrets) from None
    if status != 200:
        error = base_cli._api_failure_cli_error(status, raw, token=token)
        raise _sanitized_cli_error(error, secrets) from None

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ADBCLIError("The VR Hotspot API returned invalid JSON.") from None
    if not isinstance(payload, Mapping):
        raise ADBCLIError("The VR Hotspot API returned an invalid response envelope.")

    result_code = payload.get("result_code")
    if result_code not in (None, "ok"):
        safe_code = _redact_values(result_code, secrets)
        raise ADBCLIError(f"The VR Hotspot API returned {safe_code}.")

    report = payload.get("data")
    if not isinstance(report, Mapping):
        raise ADBCLIError(
            f"The VR Hotspot API response did not contain {payload_description}."
        )
    if _contains_any_secret(report, secrets):
        raise ADBCLIError(
            "The VR Hotspot API returned a response containing a sensitive request "
            "value; refusing to print or export it."
        )
    return dict(report)


def _request_api_capture(
    api_url: str,
    path: str,
    *,
    token: str,
    timeout: float,
    body: Mapping[str, Any],
    expected_type: str,
    max_bytes: int = CAPTURE_MAX_BYTES,
    fallback_name: Optional[str] = None,
) -> tuple[bytes, str]:
    """POST one binary request and return (bytes, suggested filename)."""

    endpoint = base_cli._validated_api_url(api_url) + path
    token = base_cli._validated_token(token)
    secrets = (token,) if token else ()
    headers = {
        "Accept": f"{expected_type}, application/json",
        "Content-Type": "application/json",
        "User-Agent": "vr-hotspot-adb-cli",
        "X-Correlation-Id": f"cli-devhub-capture-{uuid.uuid4()}",
    }
    if token:
        headers["X-Api-Token"] = token
    request_data = json.dumps(dict(body), separators=(",", ":")).encode("utf-8")

    transport_exc: Optional[Exception] = None
    raw = b""
    status = 0
    content_type = ""
    disposition = ""
    try:
        request = Request(endpoint, data=request_data, headers=headers, method="POST")
        with base_cli._open_preflight_request(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
            content_type = str(response.headers.get("Content-Type") or "")
            disposition = str(response.headers.get("Content-Disposition") or "")
            raw = response.read(max_bytes + 1)
    except base_cli.CLIError as exc:
        raise _sanitized_cli_error(exc, secrets) from None
    except Exception as exc:
        transport_exc = exc

    if transport_exc is not None:
        transport_error = base_cli._transport_cli_error(
            transport_exc,
            endpoint=endpoint,
            token=token,
        )
        transport_exc = None
        raise _sanitized_cli_error(transport_error, secrets) from None
    if 300 <= status < 400:
        raise _sanitized_cli_error(base_cli._redirect_error(status), secrets) from None
    if status != 200:
        error = base_cli._api_failure_cli_error(status, raw, token=token)
        raise _sanitized_cli_error(error, secrets) from None
    if len(raw) > max_bytes:
        raise ADBCLIError("The download exceeded the client size limit.")
    if content_type.split(";")[0].strip().lower() != expected_type:
        raise ADBCLIError("The VR Hotspot API did not return the expected capture type.")
    if fallback_name is not None:
        return raw, fallback_name
    match = _CAPTURE_FILENAME_RE.search(disposition)
    extension = "png" if expected_type == "image/png" else "mp4"
    filename = match.group(1) if match else f"headset-capture.{extension}"
    return raw, filename


def _write_new_capture_file(path: Path, content: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as exc:
        if exc.errno in {errno.EEXIST, errno.ELOOP}:
            raise ADBCLIError(
                f"Output path already exists or is a symlink; refusing to overwrite it: {path}"
            ) from None
        raise ADBCLIError(f"Unable to write the capture to {path}: {exc.strerror}") from None
    with os.fdopen(descriptor, "wb") as output_file:
        output_file.write(content)


def _run_capture(args: argparse.Namespace) -> int:
    if args.operation == "screenshot":
        path, body, expected_type = (
            CAPTURE_SCREENSHOT_PATH,
            {"serial": args.serial},
            "image/png",
        )
    else:
        path, body, expected_type = (
            CAPTURE_RECORDING_PATH,
            {"serial": args.serial, "duration_s": args.duration},
            "video/mp4",
        )
    api_url, token = base_cli._resolve_client_settings(args)
    content, filename = _request_api_capture(
        api_url,
        path,
        token=token,
        timeout=args.timeout,
        body=body,
        expected_type=expected_type,
    )
    output = Path(filename) if args.output in (None, "", "-") else Path(args.output)
    _write_new_capture_file(output, content)
    sys.stderr.write(f"Saved {len(content)} bytes to {output}\n")
    return 0


def _validated_device_path_argument(value: str) -> str:
    if (
        not value
        or len(value) > 1024
        or not (value == "/sdcard" or value.startswith("/sdcard/"))
        or "'" in value
        or any(ord(char) < 32 for char in value)
    ):
        raise argparse.ArgumentTypeError("must be a path under /sdcard")
    return value


def _run_files_pull(args: argparse.Namespace) -> int:
    api_url, token = base_cli._resolve_client_settings(args)
    remote_name = Path(args.path).name or "headset-file"
    content, filename = _request_api_capture(
        api_url,
        FILES_DOWNLOAD_PATH,
        token=token,
        timeout=args.timeout,
        body={"serial": args.serial, "path": args.path},
        expected_type="application/octet-stream",
        max_bytes=FILES_DOWNLOAD_MAX_BYTES,
        fallback_name=remote_name,
    )
    output = Path(filename) if args.output in (None, "", "-") else Path(args.output)
    _write_new_capture_file(output, content)
    sys.stderr.write(f"Saved {len(content)} bytes to {output}\n")
    return 0


def _run_files_push(args: argparse.Namespace) -> int:
    local = Path(args.file)
    try:
        size = local.stat().st_size
        handle = local.open("rb")
    except OSError as exc:
        raise ADBCLIError(f"Unable to read {local}: {exc.strerror}") from None
    name = args.name or local.name
    api_url, token = base_cli._resolve_client_settings(args)
    with handle:
        result = _request_api_data(
            api_url,
            FILES_UPLOAD_PATH,
            method="POST",
            token=token,
            timeout=args.timeout,
            correlation_prefix="cli-devhub-files-push",
            payload_description="a file upload result",
            raw_body=handle,
            raw_headers={
                "Content-Type": "application/octet-stream",
                "Content-Length": str(size),
                "X-VRhotspot-Serial": args.serial,
                "X-VRhotspot-Dir": quote(args.dir, safe=""),
                "X-VRhotspot-File-Name": quote(name, safe=""),
                "X-VRhotspot-Overwrite": "1" if args.overwrite else "0",
            },
        )
    return base_cli._emit_json_result(
        args,
        result,
        token=token,
        description="a file upload result",
    )


def _validated_duration_argument(value: str) -> int:
    try:
        duration = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a whole number of seconds") from exc
    if not 1 <= duration <= 30:
        raise argparse.ArgumentTypeError("must be between 1 and 30 seconds")
    return duration


def _add_common_arguments(parser: argparse.ArgumentParser) -> None:
    base_cli._add_client_arguments(parser)


def _add_serial_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--serial",
        required=True,
        type=_validated_serial_argument,
        metavar="SERIAL",
        help="Exact adb device serial, usually IPV4:PORT.",
    )


def _add_package_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--package",
        required=True,
        type=_validated_package_argument,
        metavar="PACKAGE",
        help="Android application package name.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vr-hotspot-adb",
        description=(
            "Set up Android developer tools and control standalone XR headsets through "
            "the authenticated VRhotspot Developer Hub daemon."
        ),
    )
    commands = parser.add_subparsers(dest="operation", required=True)

    tools_parser = commands.add_parser(
        "tools",
        help="Inspect, install, or remove VRhotspot-managed Android Platform-Tools.",
    )
    tools_commands = tools_parser.add_subparsers(dest="tools_operation", required=True)
    tools_status_parser = tools_commands.add_parser(
        "status",
        help="Show the effective ADB source and managed-tools verification state.",
    )
    _add_common_arguments(tools_status_parser)
    tools_install_parser = tools_commands.add_parser(
        "install",
        help="Download and install the reviewed Android Platform-Tools pin.",
    )
    _add_common_arguments(tools_install_parser)
    tools_install_parser.set_defaults(timeout=180.0)
    tools_install_parser.add_argument(
        "--accept-license",
        action="store_true",
        help="Accept the Android SDK License Agreement for this download.",
    )
    tools_remove_parser = tools_commands.add_parser(
        "remove",
        help="Remove only the VRhotspot-managed Platform-Tools installation.",
    )
    _add_common_arguments(tools_remove_parser)

    version_parser = commands.add_parser("version", help="Show the effective adb version.")
    _add_common_arguments(version_parser)

    devices_parser = commands.add_parser(
        "devices",
        help="List devices reported by adb devices -l.",
    )
    _add_common_arguments(devices_parser)

    pair_parser = commands.add_parser(
        "pair",
        help=(
            "Pair with Android Wireless Debugging. The six-digit code is read from "
            "hidden input or stdin and is never accepted in argv."
        ),
    )
    _add_common_arguments(pair_parser)
    pair_parser.add_argument(
        "--ip",
        required=True,
        type=base_cli._validated_ipv4_argument,
        metavar="IPV4",
        help="Headset Wireless Debugging IPv4 address.",
    )
    pair_parser.add_argument(
        "--port",
        required=True,
        type=_validated_port_argument,
        metavar="PORT",
        help="Temporary Wireless Debugging pairing port shown by the headset.",
    )

    connect_parser = commands.add_parser(
        "connect",
        help="Connect adb to a previously paired headset.",
    )
    _add_common_arguments(connect_parser)
    connect_parser.add_argument(
        "--ip",
        required=True,
        type=base_cli._validated_ipv4_argument,
        metavar="IPV4",
        help="Headset IPv4 address.",
    )
    connect_parser.add_argument(
        "--port",
        default=ADB_DEFAULT_PORT,
        type=_validated_port_argument,
        metavar="PORT",
        help=f"ADB connection port (default: {ADB_DEFAULT_PORT}).",
    )

    disconnect_parser = commands.add_parser(
        "disconnect",
        help="Disconnect one adb serial without affecting other devices.",
    )
    _add_common_arguments(disconnect_parser)
    _add_serial_argument(disconnect_parser)

    packages_parser = commands.add_parser(
        "packages",
        help="List installed application packages on one headset.",
    )
    _add_common_arguments(packages_parser)
    _add_serial_argument(packages_parser)
    packages_parser.add_argument(
        "--all",
        action="store_true",
        help="Include system packages instead of listing third-party apps only.",
    )

    details_parser = commands.add_parser(
        "app-info",
        help="Show version, installer, size, and permissions for one application.",
    )
    _add_common_arguments(details_parser)
    _add_serial_argument(details_parser)
    _add_package_argument(details_parser)

    history_parser = commands.add_parser(
        "history",
        help="Show recent install, uninstall, and clear-data activity.",
    )
    _add_common_arguments(history_parser)
    history_parser.add_argument(
        "--serial",
        type=_validated_serial_argument,
        default=None,
        help="Only show activity for this adb serial.",
    )

    install_parser = commands.add_parser(
        "install",
        help="Install or update an APK on one headset.",
    )
    _add_common_arguments(install_parser)
    install_parser.set_defaults(timeout=300.0)
    _add_serial_argument(install_parser)
    install_parser.add_argument(
        "--apk",
        required=True,
        type=_validated_apk_path_argument,
        metavar="PATH",
        help="Absolute host path to the APK file.",
    )
    install_parser.add_argument(
        "--no-reinstall",
        action="store_true",
        help="Fail if the package is already installed instead of updating it.",
    )
    install_parser.add_argument(
        "--grant-permissions",
        action="store_true",
        help="Grant runtime permissions requested by the APK during installation.",
    )

    launch_parser = commands.add_parser("launch", help="Launch an installed application.")
    _add_common_arguments(launch_parser)
    _add_serial_argument(launch_parser)
    _add_package_argument(launch_parser)

    stop_parser = commands.add_parser("stop", help="Force-stop an installed application.")
    _add_common_arguments(stop_parser)
    _add_serial_argument(stop_parser)
    _add_package_argument(stop_parser)

    clear_parser = commands.add_parser(
        "clear-data",
        help="Clear an application's local data on the selected headset.",
    )
    _add_common_arguments(clear_parser)
    _add_serial_argument(clear_parser)
    _add_package_argument(clear_parser)

    uninstall_parser = commands.add_parser(
        "uninstall",
        help="Uninstall an application from one headset.",
    )
    _add_common_arguments(uninstall_parser)
    _add_serial_argument(uninstall_parser)
    _add_package_argument(uninstall_parser)
    uninstall_parser.add_argument(
        "--keep-data",
        action="store_true",
        help="Keep application data and cache directories during uninstall.",
    )

    files_parser = commands.add_parser(
        "files",
        help="Browse and transfer files in the headset's shared storage (/sdcard).",
    )
    files_commands = files_parser.add_subparsers(dest="files_operation", required=True)
    files_list_parser = files_commands.add_parser("list", help="List one /sdcard folder.")
    _add_common_arguments(files_list_parser)
    _add_serial_argument(files_list_parser)
    files_list_parser.add_argument(
        "--path",
        type=_validated_device_path_argument,
        default="/sdcard",
        help="Folder to list (default: /sdcard).",
    )
    files_pull_parser = files_commands.add_parser(
        "pull",
        help="Download one file to a new local file (at most 256 MB).",
    )
    _add_common_arguments(files_pull_parser)
    _add_serial_argument(files_pull_parser)
    files_pull_parser.add_argument(
        "--path",
        required=True,
        type=_validated_device_path_argument,
        help="File to download, for example /sdcard/Download/log.txt.",
    )
    files_pull_parser.set_defaults(timeout=300.0)
    files_push_parser = files_commands.add_parser(
        "push",
        help="Upload one local file into an /sdcard folder.",
    )
    _add_common_arguments(files_push_parser)
    _add_serial_argument(files_push_parser)
    files_push_parser.add_argument(
        "--dir",
        required=True,
        type=_validated_device_path_argument,
        help="Destination folder, for example /sdcard/Download.",
    )
    files_push_parser.add_argument("--file", required=True, help="Local file to upload.")
    files_push_parser.add_argument("--name", help="Name on the headset (default: the local name).")
    files_push_parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing file with the same name.",
    )
    files_push_parser.set_defaults(timeout=900.0)

    screenshot_parser = commands.add_parser(
        "screenshot",
        help="Save a PNG screenshot of the headset display.",
    )
    _add_common_arguments(screenshot_parser)
    _add_serial_argument(screenshot_parser)

    record_parser = commands.add_parser(
        "record",
        help="Record the headset display to an MP4 file (1-30 seconds).",
    )
    _add_common_arguments(record_parser)
    _add_serial_argument(record_parser)
    record_parser.add_argument(
        "--duration",
        type=_validated_duration_argument,
        default=10,
        metavar="SECONDS",
        help="Recording length in seconds (default: 10, maximum: 30).",
    )
    record_parser.set_defaults(timeout=120.0)
    screenshot_parser.set_defaults(timeout=60.0)
    for capture_parser in (screenshot_parser, record_parser):
        capture_parser.epilog = (
            "--output PATH saves the capture to a new mode-0600 file. Without it, the "
            "capture is saved in the current directory under a timestamped name. "
            "Existing files and symlinks are never overwritten."
        )
    # --- Developer Hub logcat (phase 4) ---
    logcat_parser = commands.add_parser(
        "logcat",
        help="Print one bounded logcat snapshot from a headset (no streaming).",
    )
    _add_common_arguments(logcat_parser)
    _add_serial_argument(logcat_parser)
    logcat_parser.add_argument(
        "--lines",
        type=_validated_logcat_lines_argument,
        default=None,
        metavar="N",
        help=f"Most recent entries to return (1-{_LOGCAT_MAX_LINES}, default 500).",
    )
    logcat_parser.add_argument(
        "--level",
        choices=("V", "D", "I", "W", "E", "F"),
        default="V",
        help="Minimum priority to include (default: V).",
    )
    logcat_target = logcat_parser.add_mutually_exclusive_group()
    logcat_target.add_argument(
        "--package",
        type=_validated_package_argument,
        metavar="PACKAGE",
        help="Only entries from this running application's process.",
    )
    logcat_target.add_argument(
        "--pid",
        type=_validated_pid_argument,
        metavar="PID",
        help="Only entries from this process ID.",
    )
    logcat_parser.add_argument(
        "--since",
        type=_validated_logcat_since_argument,
        metavar="CURSOR",
        help="Only entries at or after this cursor from a previous snapshot.",
    )
    logcat_parser.add_argument(
        "--grep",
        metavar="TEXT",
        help="Case-insensitive text filter on tag and message, applied by the daemon.",
    )

    crashes_parser = commands.add_parser(
        "logcat-crashes",
        help="Show the crash buffer and recent ANR records from a headset.",
    )
    _add_common_arguments(crashes_parser)
    _add_serial_argument(crashes_parser)
    crashes_parser.add_argument(
        "--lines",
        type=_validated_logcat_lines_argument,
        default=None,
        metavar="N",
        help="Most recent crash entries to return (default 200).",
    )

    clear_logs_parser = commands.add_parser(
        "logcat-clear",
        help="Clear the headset's log buffers. Requires --yes.",
    )
    _add_common_arguments(clear_logs_parser)
    _add_serial_argument(clear_logs_parser)
    clear_logs_parser.add_argument(
        "--yes",
        action="store_true",
        help="Confirm clearing the device log buffers.",
    )
    # --- end Developer Hub logcat ---

    # --- Developer Hub performance (phase 6) ---
    performance_parser = commands.add_parser(
        "performance",
        help="Read one indicative performance sample (CPU, memory, thermal, battery, refresh, FPS).",
    )
    _add_common_arguments(performance_parser)
    performance_parser.set_defaults(timeout=60.0)
    _add_serial_argument(performance_parser)
    performance_parser.add_argument(
        "--package",
        type=_validated_package_argument,
        metavar="PACKAGE",
        help="Also report this running application's memory use.",
    )
    # --- end Developer Hub performance ---

    return parser


def _operation_request(
    args: argparse.Namespace,
) -> tuple[str, str, str, Optional[Dict[str, Any]], tuple[str, ...]]:
    operation = args.operation
    if operation == "tools":
        tools_operation = args.tools_operation
        if tools_operation == "status":
            return TOOLS_STATUS_PATH, "GET", "a Developer Hub tools status", None, ()
        if tools_operation == "install":
            if not args.accept_license:
                raise ADBCLIError(
                    "tools install requires --accept-license after reviewing the "
                    "Android SDK License Agreement."
                )
            return (
                TOOLS_INSTALL_PATH,
                "POST",
                "a managed Platform-Tools installation result",
                {"license_accepted": True},
                (),
            )
        if tools_operation == "remove":
            return (
                TOOLS_REMOVE_PATH,
                "POST",
                "a managed Platform-Tools removal result",
                {},
                (),
            )
        raise ADBCLIError(f"unknown tools operation: {tools_operation}")
    if operation == "version":
        return ADB_VERSION_PATH, "GET", "an ADB version result", None, ()
    if operation == "devices":
        return ADB_DEVICES_PATH, "GET", "an ADB device result", None, ()
    if operation == "pair":
        if args.token_stdin:
            raise ADBCLIError(
                "pair cannot use --token-stdin because stdin is reserved for the "
                "six-digit pairing code; use the daemon env file, environment variable, "
                "or --token for API authentication."
            )
        pairing_code = _read_pairing_code()
        return (
            ADB_PAIR_PATH,
            "POST",
            "an ADB pairing result",
            {"ip": args.ip, "port": args.port, "pairing_code": pairing_code},
            (pairing_code,),
        )
    if operation == "connect":
        return (
            ADB_CONNECT_PATH,
            "POST",
            "an ADB connection result",
            {"ip": args.ip, "port": args.port},
            (),
        )
    if operation == "disconnect":
        return (
            ADB_DISCONNECT_PATH,
            "POST",
            "an ADB disconnection result",
            {"serial": args.serial},
            (),
        )
    if operation == "packages":
        query = urlencode(
            {
                "serial": args.serial,
                "third_party_only": "0" if args.all else "1",
            }
        )
        return (
            ADB_PACKAGES_PATH + "?" + query,
            "GET",
            "an installed package result",
            None,
            (),
        )
    if operation == "files":
        if args.files_operation != "list":
            raise ADBCLIError(f"unknown files operation: {args.files_operation}")
        return (
            FILES_LIST_PATH,
            "POST",
            "a folder listing",
            {"serial": args.serial, "path": args.path},
            (),
        )
    if operation == "app-info":
        query = urlencode({"serial": args.serial, "package": args.package})
        return (
            ADB_PACKAGE_DETAILS_PATH + "?" + query,
            "GET",
            "an application details result",
            None,
            (),
        )
    if operation == "history":
        path = ADB_HISTORY_PATH
        if args.serial:
            path += "?" + urlencode({"serial": args.serial})
        return path, "GET", "an application history result", None, ()
    if operation == "install":
        return (
            ADB_INSTALL_PATH,
            "POST",
            "an APK installation result",
            {
                "serial": args.serial,
                "apk_path": args.apk,
                "reinstall": not args.no_reinstall,
                "grant_permissions": args.grant_permissions,
            },
            (),
        )
    if operation == "launch":
        return (
            ADB_LAUNCH_PATH,
            "POST",
            "an application launch result",
            {"serial": args.serial, "package": args.package},
            (),
        )
    if operation == "stop":
        return (
            ADB_STOP_PATH,
            "POST",
            "an application stop result",
            {"serial": args.serial, "package": args.package},
            (),
        )
    if operation == "clear-data":
        return (
            ADB_CLEAR_DATA_PATH,
            "POST",
            "an application data-clear result",
            {"serial": args.serial, "package": args.package},
            (),
        )
    if operation == "uninstall":
        return (
            ADB_UNINSTALL_PATH,
            "POST",
            "an application uninstall result",
            {
                "serial": args.serial,
                "package": args.package,
                "keep_data": args.keep_data,
            },
            (),
        )
    # --- Developer Hub logcat (phase 4) ---
    if operation == "logcat":
        body: Dict[str, Any] = {"serial": args.serial, "level": args.level}
        if args.lines is not None:
            body["lines"] = args.lines
        if args.package:
            body["package"] = args.package
        if args.pid is not None:
            body["pid"] = args.pid
        if args.since:
            body["since"] = args.since
        if args.grep:
            body["text"] = args.grep
        return ADB_LOGCAT_PATH, "POST", "a logcat snapshot", body, ()
    if operation == "logcat-crashes":
        query_values: Dict[str, Any] = {"serial": args.serial}
        if args.lines is not None:
            query_values["lines"] = args.lines
        return (
            ADB_LOGCAT_CRASHES_PATH + "?" + urlencode(query_values),
            "GET",
            "a crash and ANR log result",
            None,
            (),
        )
    if operation == "logcat-clear":
        if not args.yes:
            raise ADBCLIError("logcat-clear permanently clears the headset log buffers; pass --yes to confirm.")
        return (
            ADB_LOGCAT_CLEAR_PATH,
            "POST",
            "a logcat clear result",
            {"serial": args.serial, "confirm": True},
            (),
        )
    # --- end Developer Hub logcat ---
    # --- Developer Hub performance (phase 6) ---
    if operation == "performance":
        query_values = {"serial": args.serial}
        if args.package:
            query_values["package"] = args.package
        return (
            ADB_PERFORMANCE_PATH + "?" + urlencode(query_values),
            "GET",
            "a performance sample",
            None,
            (),
        )
    # --- end Developer Hub performance ---
    raise ADBCLIError(f"unknown Developer Hub operation: {operation}")


def _run(args: argparse.Namespace) -> int:
    if args.operation in ("screenshot", "record"):
        return _run_capture(args)
    if args.operation == "files" and args.files_operation == "pull":
        return _run_files_pull(args)
    if args.operation == "files" and args.files_operation == "push":
        return _run_files_push(args)
    path, method, description, body, sensitive_values = _operation_request(args)
    api_url, token = base_cli._resolve_client_settings(args)
    result = _request_api_data(
        api_url,
        path,
        method=method,
        token=token,
        timeout=args.timeout,
        correlation_prefix=f"cli-devhub-{args.operation}",
        payload_description=description,
        body=body,
        sensitive_values=sensitive_values,
    )
    return base_cli._emit_json_result(
        args,
        result,
        token=token,
        description=description,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except base_cli.CLIError as exc:
        parser.exit(1, f"vr-hotspot-adb: error: {exc}\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
