"""Read-only performance snapshots for the VRhotspot Developer Hub.

Each snapshot runs a fixed set of typed, read-only adb commands and parses
their output. A metric that cannot be read is reported as unavailable with a
reason; nothing is estimated or filled in. These are indicative developer
readings, not an authoritative VRC or certification result.
"""

from __future__ import annotations

import re
import subprocess
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from vr_hotspotd.devtools.adb_operations import (
    ADBExecution,
    ADBOperationError,
    RESULT_FAILED,
    _device_argv,
    _effective_adb_path,
    _result,
    _run,
    _valid_package_name,
    _valid_serial,
)
from vr_hotspotd.devtools.logcat import _logcat_argv, parse_logcat_lines


PERFORMANCE_COMMAND_TIMEOUT_S = 8.0
CPU_SAMPLE_INTERVAL_S = 0.5
VRAPI_SCAN_LINES = 40
VRAPI_STALE_AFTER_S = 10.0
FRAME_BUDGETS_HZ = (72, 80, 90, 120)
DISCLAIMER = (
    "Indicative readings from adb on the headset. They are not an authoritative "
    "VRC or performance certification result."
)

_BATTERY_STATUS = {1: "unknown", 2: "charging", 3: "discharging", 4: "not_charging", 5: "full"}
_THERMAL_TYPES = {
    0: "cpu",
    1: "gpu",
    2: "battery",
    3: "skin",
    4: "usb_port",
    5: "power_amplifier",
    6: "bcl_voltage",
    7: "bcl_current",
    8: "bcl_percentage",
    9: "npu",
}
_THERMAL_STATUS = {
    0: "none",
    1: "light",
    2: "moderate",
    3: "severe",
    4: "critical",
    5: "emergency",
    6: "shutdown",
}
_TEMPERATURE_RE = re.compile(
    r"Temperature\{mValue=(?P<value>-?[0-9.]+), mType=(?P<type>-?[0-9]+), "
    r"mName=(?P<name>[^,]*), mStatus=(?P<status>-?[0-9]+)\}"
)
_NUMBER = r"([0-9]+(?:\.[0-9]+)?)"


def unavailable(reason: str) -> Dict[str, Any]:
    return {"available": False, "reason": reason}


def frame_budgets() -> List[Dict[str, Any]]:
    return [{"hz": hz, "frame_ms": round(1000.0 / hz, 2)} for hz in FRAME_BUDGETS_HZ]


# --- parsers --------------------------------------------------------------


def parse_proc_stat_cpu(text: str) -> Optional[Tuple[int, int]]:
    """Return ``(total, idle)`` jiffies from the aggregate ``cpu`` line."""

    for line in text.splitlines():
        parts = line.split()
        if parts and parts[0] == "cpu":
            try:
                values = [int(value) for value in parts[1:9]]
            except ValueError:
                return None
            if len(values) < 5:
                return None
            idle = values[3] + values[4]
            return sum(values), idle
    return None


def cpu_usage_from_samples(first: Tuple[int, int], second: Tuple[int, int]) -> Optional[float]:
    total_delta = second[0] - first[0]
    idle_delta = second[1] - first[1]
    if total_delta <= 0 or idle_delta < 0 or idle_delta > total_delta:
        return None
    return round(100.0 * (total_delta - idle_delta) / total_delta, 1)


def parse_cpuinfo_total(text: str) -> Optional[float]:
    match = re.search(r"^\s*" + _NUMBER + r"% TOTAL", text, re.MULTILINE)
    return float(match.group(1)) if match else None


def parse_proc_meminfo(text: str) -> Dict[str, Any]:
    values: Dict[str, int] = {}
    for line in text.splitlines():
        match = re.match(r"^(MemTotal|MemAvailable|MemFree):\s+([0-9]+) kB", line)
        if match:
            values[match.group(1)] = int(match.group(2))
    if "MemTotal" not in values or "MemAvailable" not in values:
        return unavailable("MemTotal or MemAvailable missing from /proc/meminfo")
    return {
        "available": True,
        "total_kb": values["MemTotal"],
        "available_kb": values["MemAvailable"],
        "used_percent": round(100.0 * (1 - values["MemAvailable"] / values["MemTotal"]), 1)
        if values["MemTotal"]
        else None,
    }


def parse_app_meminfo(text: str) -> Dict[str, Any]:
    if "No process found" in text:
        return unavailable("package_not_running")
    pss = re.search(r"TOTAL PSS:\s*([0-9,]+)", text)
    if pss is None:
        pss = re.search(r"^\s*TOTAL\s+([0-9,]+)", text, re.MULTILINE)
    if pss is None:
        return unavailable("no TOTAL row in dumpsys meminfo output")
    result: Dict[str, Any] = {"available": True, "pss_kb": int(pss.group(1).replace(",", ""))}
    rss = re.search(r"TOTAL RSS:\s*([0-9,]+)", text)
    if rss is not None:
        result["rss_kb"] = int(rss.group(1).replace(",", ""))
    return result


def parse_thermalservice(text: str) -> Dict[str, Any]:
    status_match = re.search(r"^Thermal Status:\s*([0-9]+)", text, re.MULTILINE)
    section = text
    marker = text.find("Current temperatures from HAL:")
    if marker >= 0:
        section = text[marker:]
        end = section.find("Current cooling devices")
        if end >= 0:
            section = section[:end]
    sensors = []
    for match in _TEMPERATURE_RE.finditer(section):
        sensor_type = int(match.group("type"))
        sensors.append(
            {
                "name": match.group("name"),
                "type": _THERMAL_TYPES.get(sensor_type, str(sensor_type)),
                "celsius": float(match.group("value")),
                "status": int(match.group("status")),
            }
        )
    if status_match is None and not sensors:
        return unavailable("no thermal status or temperatures in dumpsys thermalservice")
    hottest: Dict[str, float] = {}
    for sensor in sensors:
        current = hottest.get(sensor["type"])
        if current is None or sensor["celsius"] > current:
            hottest[sensor["type"]] = sensor["celsius"]
    status_code = int(status_match.group(1)) if status_match else None
    return {
        "available": True,
        "status_code": status_code,
        "status": _THERMAL_STATUS.get(status_code) if status_code is not None else None,
        "max_celsius_by_type": hottest,
        "sensors": sensors,
    }


def parse_battery(text: str) -> Dict[str, Any]:
    fields: Dict[str, str] = {}
    for line in text.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
    try:
        level = int(fields["level"])
        scale = int(fields.get("scale", "100")) or 100
    except (KeyError, ValueError):
        return unavailable("no battery level in dumpsys battery output")
    result: Dict[str, Any] = {"available": True, "percent": round(100.0 * level / scale)}
    try:
        status = int(fields["status"])
        result["status"] = _BATTERY_STATUS.get(status, str(status))
    except (KeyError, ValueError):
        result["status"] = None
    try:
        result["celsius"] = int(fields["temperature"]) / 10.0
    except (KeyError, ValueError):
        result["celsius"] = None
    try:
        result["voltage_mv"] = int(fields["voltage"])
    except (KeyError, ValueError):
        result["voltage_mv"] = None
    result["powered"] = any(
        fields.get(source, "").lower() == "true"
        for source in ("AC powered", "USB powered", "Wireless powered", "Dock powered")
    )
    return result


def parse_display_refresh(text: str) -> Dict[str, Any]:
    supported = sorted(
        {float(value) for value in re.findall(r"\bfps=" + _NUMBER, text)}
        | {float(value) for value in re.findall(r"\brefreshRate=" + _NUMBER, text)}
    )
    for pattern in (
        r"\brenderFrameRate " + _NUMBER,
        r"mActiveSfDisplayMode=[^\n]*?\brefreshRate=" + _NUMBER,
        r"\bmRefreshRate=" + _NUMBER,
    ):
        match = re.search(pattern, text)
        if match:
            return {"available": True, "hz": float(match.group(1)), "supported_hz": supported}
    active = re.search(r"\bmodeId ([0-9]+)", text)
    if active:
        mode = re.search(r"\{id=" + active.group(1) + r", [^}]*?\bfps=" + _NUMBER, text)
        if mode:
            return {"available": True, "hz": float(mode.group(1)), "supported_hz": supported}
    return unavailable("no active refresh rate in dumpsys display output")


def parse_vrapi_message(message: str) -> Optional[Dict[str, Any]]:
    """Parse one VrApi performance line such as ``FPS=72/72,Prd=36ms,...``."""

    fields: Dict[str, str] = {}
    for part in message.split(","):
        if "=" in part:
            key, value = part.split("=", 1)
            fields[key.strip()] = value.strip()
    fps = re.fullmatch(r"([0-9]+)/([0-9]+)", fields.get("FPS", ""))
    if fps is None:
        return None
    reading: Dict[str, Any] = {"fps": int(fps.group(1)), "target_fps": int(fps.group(2))}

    def milliseconds(key: str) -> Optional[float]:
        match = re.fullmatch(_NUMBER + r"ms", fields.get(key, ""))
        return float(match.group(1)) if match else None

    def fraction_percent(key: str) -> Optional[float]:
        match = re.match(_NUMBER, fields.get(key, ""))
        return round(float(match.group(1)) * 100.0, 1) if match else None

    def integer(key: str) -> Optional[int]:
        value = fields.get(key, "")
        return int(value) if value.isdigit() else None

    reading.update(
        {
            "app_gpu_ms": milliseconds("App"),
            "cpu_gpu_ms": milliseconds("CPU&GPU"),
            "timewarp_ms": milliseconds("TW"),
            "gpu_percent": fraction_percent("GPU%"),
            "cpu_percent": fraction_percent("CPU%"),
            "stale_frames": integer("Stale"),
            "tears": integer("Tear"),
        }
    )
    levels = re.fullmatch(r"([0-9]+)/([0-9]+)", fields.get("CPU4/GPU", fields.get("CPU/GPU", "")))
    if levels:
        reading["cpu_level"] = int(levels.group(1))
        reading["gpu_level"] = int(levels.group(2))
    return reading


# --- collectors -----------------------------------------------------------


def _shell(
    adb: str,
    serial: str,
    runner: Callable[..., subprocess.CompletedProcess[bytes]],
    *arguments: str,
) -> ADBExecution:
    return _run(
        _device_argv(adb, serial, "shell", *arguments),
        timeout_s=PERFORMANCE_COMMAND_TIMEOUT_S,
        runner=runner,
    )


def _collect(label: str, collector: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    try:
        return collector()
    except subprocess.TimeoutExpired:
        return unavailable(f"{label} timed out")
    except ADBOperationError as exc:
        return unavailable(str(exc))


def _failure_reason(execution: ADBExecution, command: str) -> str:
    detail = (execution.stderr or execution.stdout or "").strip().splitlines()
    return f"{command} failed: {detail[-1][:160]}" if detail else f"{command} failed"


def _collect_cpu(adb, serial, runner, sleep) -> Dict[str, Any]:
    first = _shell(adb, serial, runner, "cat", "/proc/stat")
    first_sample = parse_proc_stat_cpu(first.stdout) if first.returncode == 0 else None
    if first_sample is not None:
        sleep(CPU_SAMPLE_INTERVAL_S)
        second = _shell(adb, serial, runner, "cat", "/proc/stat")
        second_sample = parse_proc_stat_cpu(second.stdout) if second.returncode == 0 else None
        if second_sample is not None:
            usage = cpu_usage_from_samples(first_sample, second_sample)
            if usage is not None:
                return {"available": True, "usage_percent": usage, "source": "/proc/stat"}
    cpuinfo = _shell(adb, serial, runner, "dumpsys", "cpuinfo")
    if cpuinfo.returncode == 0:
        total = parse_cpuinfo_total(cpuinfo.stdout)
        if total is not None:
            return {"available": True, "usage_percent": total, "source": "dumpsys cpuinfo"}
    return unavailable("neither /proc/stat nor dumpsys cpuinfo reported CPU usage")


def _collect_memory(adb, serial, runner, package) -> Dict[str, Any]:
    execution = _shell(adb, serial, runner, "cat", "/proc/meminfo")
    system = (
        parse_proc_meminfo(execution.stdout)
        if execution.returncode == 0
        else unavailable(_failure_reason(execution, "cat /proc/meminfo"))
    )
    result: Dict[str, Any] = {"available": system["available"], "system": system}
    if package is not None:
        app = _shell(adb, serial, runner, "dumpsys", "meminfo", package)
        result["app"] = (
            parse_app_meminfo(app.stdout)
            if app.returncode == 0
            else unavailable(_failure_reason(app, "dumpsys meminfo"))
        )
        result["app"]["package"] = package
    return result


def _collect_parsed(adb, serial, runner, parser, *arguments) -> Dict[str, Any]:
    execution = _shell(adb, serial, runner, *arguments)
    if execution.returncode != 0:
        return unavailable(_failure_reason(execution, " ".join(arguments)))
    return parser(execution.stdout)


def _collect_vrapi(adb, serial, runner, now) -> Dict[str, Any]:
    execution = _run(
        _logcat_argv(adb, serial, "-t", str(VRAPI_SCAN_LINES), "VrApi:I", "*:S"),
        timeout_s=PERFORMANCE_COMMAND_TIMEOUT_S,
        runner=runner,
    )
    if execution.returncode != 0:
        return unavailable(_failure_reason(execution, "logcat VrApi"))
    for entry in reversed(parse_logcat_lines(execution.stdout)):
        if entry.get("tag") != "VrApi":
            continue
        reading = parse_vrapi_message(str(entry.get("message", "")))
        if reading is None:
            continue
        try:
            age = round(now() - float(entry["ts"]), 1)
        except (KeyError, TypeError, ValueError):
            age = None
        if age is not None and age > VRAPI_STALE_AFTER_S:
            return unavailable(
                "no recent VrApi frame statistics; start an immersive VR app to report FPS"
            )
        reading.update({"available": True, "ts": entry["ts"], "age_s": age})
        return reading
    return unavailable("no VrApi frame statistics; these are reported only while an immersive VR app runs")


def performance_snapshot(
    serial: Any,
    *,
    package: Any = None,
    tools_status: Optional[Mapping[str, Any]] = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.time,
) -> Dict[str, Any]:
    """Collect one read-only performance sample from the selected headset."""

    adb = _effective_adb_path(tools_status)
    validated_serial = _valid_serial(serial)
    validated_package = None if package in (None, "") else _valid_package_name(package)

    metrics = {
        "cpu": _collect("cpu", lambda: _collect_cpu(adb, validated_serial, runner, sleep)),
        "memory": _collect(
            "memory", lambda: _collect_memory(adb, validated_serial, runner, validated_package)
        ),
        "thermal": _collect(
            "thermal",
            lambda: _collect_parsed(adb, validated_serial, runner, parse_thermalservice, "dumpsys", "thermalservice"),
        ),
        "battery": _collect(
            "battery",
            lambda: _collect_parsed(adb, validated_serial, runner, parse_battery, "dumpsys", "battery"),
        ),
        "display": _collect(
            "display",
            lambda: _collect_parsed(adb, validated_serial, runner, parse_display_refresh, "dumpsys", "display"),
        ),
        "vrapi": _collect("vrapi", lambda: _collect_vrapi(adb, validated_serial, runner, now)),
    }
    any_available = any(metric.get("available") for metric in metrics.values())
    result = _result(
        "performance",
        ADBExecution(returncode=0 if any_available else 1, stdout="", stderr=""),
        serial=validated_serial,
        package=validated_package,
        sampled_at=round(now(), 3),
        metrics=metrics,
        frame_budgets=frame_budgets(),
        disclaimer=DISCLAIMER,
    )
    if not any_available:
        result["result_code"] = RESULT_FAILED
        result["stderr"] = "No performance metric could be read from the headset."
    return result
