from __future__ import annotations

import io
import json
import subprocess
from email.message import Message

import pytest

from vr_hotspotd import cli as base_cli
from vr_hotspotd.devtools import adb_cli
import vr_hotspotd.devtools.devhub_api as devhub_api
from vr_hotspotd.devtools import performance
from vr_hotspotd.devtools.devhub_api import DevHubAPIHandler


ADB = "/opt/vrhotspot/platform-tools/adb"
TOOLS = {"adb": {"path": ADB}}
SERIAL = "192.168.68.24:5555"
PACKAGE = "com.example.xrtraining"

# --- captured sample output -------------------------------------------------

PROC_STAT_1 = (
    "cpu  105000 2000 40000 800000 3000 0 1000 0 0 0\n"
    "cpu0 13000 250 5000 100000 400 0 120 0 0 0\n"
    "intr 123456\n"
)
PROC_STAT_2 = (
    "cpu  105600 2000 40300 800900 3100 0 1100 0 0 0\n"
    "cpu0 13100 250 5050 100100 410 0 125 0 0 0\n"
)
CPUINFO = (
    "Load: 3.71 / 3.62 / 3.58\n"
    "CPU usage from 61234ms to 1234ms ago (2025-11-30 16:00:00.000 to 2025-11-30 16:01:00.000):\n"
    "  21% 1234/com.example.xrtraining: 15% user + 6% kernel\n"
    "37% TOTAL: 24% user + 11% kernel + 0.4% iowait + 1.2% irq + 0.4% softirq\n"
)
PROC_MEMINFO = (
    "MemTotal:        7766112 kB\n"
    "MemFree:          402312 kB\n"
    "MemAvailable:    3106440 kB\n"
    "Buffers:            4312 kB\n"
)
APP_MEMINFO = (
    "Applications Memory Usage (in Kilobytes):\n"
    "Uptime: 1234567 Realtime: 1234567\n\n"
    "** MEMINFO in pid 1234 [com.example.xrtraining] **\n"
    "                   Pss  Private  Private  SwapPss      Rss     Heap     Heap     Heap\n"
    "                 Total    Dirty    Clean    Dirty    Total     Size    Alloc     Free\n"
    "                ------   ------   ------   ------   ------   ------   ------   ------\n"
    "  Native Heap   150234   150100        0       12   152000   180000   160000    20000\n"
    "        TOTAL   612345   580000    12000       40   702000   200000   170000    30000\n\n"
    " App Summary\n"
    "                       Pss(KB)                        Rss(KB)\n"
    "                        ------                         ------\n"
    "           Java Heap:    12000                          24000\n"
    "           TOTAL PSS:   612,345            TOTAL RSS:   702,000       TOTAL SWAP PSS:       40\n"
)
APP_MEMINFO_LEGACY = (
    "** MEMINFO in pid 1234 [com.example.xrtraining] **\n"
    "        TOTAL   401234   380000    12000       40\n"
)
THERMAL = (
    "IsStatusOverride: false\n"
    "ThermalEventListeners:\n"
    "\tcallbacks: 1\n"
    "Thermal Status: 1\n"
    "Cached temperatures:\n"
    "\tTemperature{mValue=30.0, mType=0, mName=cpu-stale, mStatus=0}\n"
    "HAL Ready: true\n"
    "Current temperatures from HAL:\n"
    "\tTemperature{mValue=41.5, mType=0, mName=cpu-0-0-usr, mStatus=0}\n"
    "\tTemperature{mValue=43.2, mType=0, mName=cpu-1-0-usr, mStatus=0}\n"
    "\tTemperature{mValue=39.8, mType=1, mName=gpuss-0-usr, mStatus=0}\n"
    "\tTemperature{mValue=33.4, mType=2, mName=battery, mStatus=0}\n"
    "\tTemperature{mValue=36.1, mType=3, mName=skin-therm, mStatus=1}\n"
    "Current cooling devices from HAL:\n"
    "\tCoolingDevice{mValue=0, mType=2, mName=cpu-cluster0}\n"
)
BATTERY = (
    "Current Battery Service state:\n"
    "  AC powered: false\n"
    "  USB powered: true\n"
    "  Wireless powered: false\n"
    "  status: 2\n"
    "  health: 2\n"
    "  present: true\n"
    "  level: 87\n"
    "  scale: 100\n"
    "  voltage: 4189\n"
    "  temperature: 312\n"
    "  technology: Li-ion\n"
)
DISPLAY_RENDER_RATE = (
    "DISPLAY MANAGER (dumpsys display)\n"
    "  mDisplayDeviceInfo=DisplayDeviceInfo{\"Built-in Screen\": uniqueId=\"local:0\", "
    "4128 x 2208, modeId 2, renderFrameRate 90.0, defaultModeId 1, "
    "supportedModes [{id=1, width=4128, height=2208, fps=72.0}, {id=2, width=4128, height=2208, fps=90.0}, "
    "{id=3, width=4128, height=2208, fps=120.0}]}\n"
)
DISPLAY_MODE_ID_ONLY = (
    "  DisplayDeviceInfo{\"Built-in Screen\": 3664 x 1920, modeId 1, defaultModeId 1, "
    "supportedModes [{id=1, width=3664, height=1920, fps=72.0}, {id=2, width=3664, height=1920, fps=90.0}]}\n"
)
VRAPI_MESSAGE = (
    "FPS=72/72,Prd=45ms,Tear=0,Early=0,Stale=2,Stale2/5/10/max=0/0/0/0,VSnc=1,Lat=-1,Fov=0,"
    "CPU4/GPU=4/3,1651/525MHz,OC=FF,TA=0/0/0,SP=N/N/N,Mem=1804MHz,Free=1906MB,PLS=0,"
    "Temp=37.0C/0.0C,TW=2.98ms,App=8.44ms,GD=0.00ms,CPU&GPU=11.51ms,LCnt=1,GPU%=0.71,"
    "CPU%=0.36(W0.42),DSF=1.00"
)


# --- parsers ----------------------------------------------------------------


def test_proc_stat_cpu_usage_from_two_samples():
    first = performance.parse_proc_stat_cpu(PROC_STAT_1)
    second = performance.parse_proc_stat_cpu(PROC_STAT_2)

    assert first == (951000, 803000)
    # 2000 jiffies elapsed, 1000 of them idle (idle + iowait).
    assert performance.cpu_usage_from_samples(first, second) == 50.0
    assert performance.cpu_usage_from_samples(second, first) is None
    assert performance.parse_proc_stat_cpu("intr 1\n") is None


def test_cpuinfo_total_fallback():
    assert performance.parse_cpuinfo_total(CPUINFO) == 37.0
    assert performance.parse_cpuinfo_total("Load: 1 / 1 / 1\n") is None


def test_proc_meminfo():
    parsed = performance.parse_proc_meminfo(PROC_MEMINFO)

    assert parsed == {
        "available": True,
        "total_kb": 7766112,
        "available_kb": 3106440,
        "used_percent": 60.0,
    }
    assert performance.parse_proc_meminfo("MemFree: 1 kB\n")["available"] is False


def test_app_meminfo_summary_and_legacy_total_row():
    assert performance.parse_app_meminfo(APP_MEMINFO) == {
        "available": True,
        "pss_kb": 612345,
        "rss_kb": 702000,
    }
    assert performance.parse_app_meminfo(APP_MEMINFO_LEGACY) == {"available": True, "pss_kb": 401234}
    assert performance.parse_app_meminfo("No process found for: com.example.xrtraining\n") == {
        "available": False,
        "reason": "package_not_running",
    }


def test_thermalservice_uses_current_hal_temperatures():
    parsed = performance.parse_thermalservice(THERMAL)

    assert parsed["status"] == "light"
    assert parsed["max_celsius_by_type"] == {"cpu": 43.2, "gpu": 39.8, "battery": 33.4, "skin": 36.1}
    assert "cpu-stale" not in [sensor["name"] for sensor in parsed["sensors"]]
    assert performance.parse_thermalservice("nothing useful\n")["available"] is False


def test_battery():
    assert performance.parse_battery(BATTERY) == {
        "available": True,
        "percent": 87,
        "status": "charging",
        "celsius": 31.2,
        "voltage_mv": 4189,
        "powered": True,
    }
    assert performance.parse_battery("present: true\n")["available"] is False


def test_display_refresh_rate_sources():
    parsed = performance.parse_display_refresh(DISPLAY_RENDER_RATE)
    assert parsed == {"available": True, "hz": 90.0, "supported_hz": [72.0, 90.0, 120.0]}

    by_mode = performance.parse_display_refresh(DISPLAY_MODE_ID_ONLY)
    assert by_mode["hz"] == 72.0

    legacy = performance.parse_display_refresh("  mRefreshRate=60.0\n")
    assert legacy["hz"] == 60.0
    assert performance.parse_display_refresh("no display\n")["available"] is False


def test_vrapi_frame_statistics():
    reading = performance.parse_vrapi_message(VRAPI_MESSAGE)

    assert reading == {
        "fps": 72,
        "target_fps": 72,
        "app_gpu_ms": 8.44,
        "cpu_gpu_ms": 11.51,
        "timewarp_ms": 2.98,
        "gpu_percent": 71.0,
        "cpu_percent": 36.0,
        "stale_frames": 2,
        "tears": 0,
        "cpu_level": 4,
        "gpu_level": 3,
    }
    assert performance.parse_vrapi_message("Some other VrApi message") is None


def test_frame_budgets():
    assert performance.frame_budgets() == [
        {"hz": 72, "frame_ms": 13.89},
        {"hz": 80, "frame_ms": 12.5},
        {"hz": 90, "frame_ms": 11.11},
        {"hz": 120, "frame_ms": 8.33},
    ]


# --- snapshot ---------------------------------------------------------------


def _completed(argv, stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(argv, returncode, stdout=stdout.encode(), stderr=stderr.encode())


class _Device:
    """Fake adb that answers by command, recording every argv."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []
        self.stat_reads = 0

    def __call__(self, argv, **kwargs):
        assert kwargs["shell"] is False
        self.calls.append(list(argv))
        tail = tuple(argv[3:])
        if tail == ("shell", "cat", "/proc/stat"):
            self.stat_reads += 1
            key = f"stat{self.stat_reads}"
        elif tail[:1] == ("logcat",):
            key = "vrapi"
        else:
            key = " ".join(tail[1:])
        stdout, returncode = self.responses.get(key, ("", 1))
        return _completed(argv, stdout, returncode, "" if returncode == 0 else "error: not available")


def _full_device():
    return _Device(
        {
            "stat1": (PROC_STAT_1, 0),
            "stat2": (PROC_STAT_2, 0),
            "cat /proc/meminfo": (PROC_MEMINFO, 0),
            f"dumpsys meminfo {PACKAGE}": (APP_MEMINFO, 0),
            "dumpsys thermalservice": (THERMAL, 0),
            "dumpsys battery": (BATTERY, 0),
            "dumpsys display": (DISPLAY_RENDER_RATE, 0),
            "vrapi": (f"  1764538000.500  1234  1250 I VrApi   : {VRAPI_MESSAGE}\n", 0),
        }
    )


def test_snapshot_collects_every_metric_with_typed_read_only_argv():
    device = _full_device()
    slept = []

    result = performance.performance_snapshot(
        SERIAL,
        package=PACKAGE,
        tools_status=TOOLS,
        runner=device,
        sleep=slept.append,
        now=lambda: 1764538002.0,
    )

    assert result["success"] is True
    metrics = result["data"]["metrics"]
    assert metrics["cpu"] == {"available": True, "usage_percent": 50.0, "source": "/proc/stat"}
    assert metrics["memory"]["system"]["used_percent"] == 60.0
    assert metrics["memory"]["app"]["pss_kb"] == 612345
    assert metrics["thermal"]["status"] == "light"
    assert metrics["battery"]["percent"] == 87
    assert metrics["display"]["hz"] == 90.0
    assert metrics["vrapi"]["fps"] == 72
    assert metrics["vrapi"]["age_s"] == 1.5
    assert slept == [performance.CPU_SAMPLE_INTERVAL_S]
    assert "not an authoritative" in result["data"]["disclaimer"]
    allowed = {
        ("shell", "cat", "/proc/stat"),
        ("shell", "cat", "/proc/meminfo"),
        ("shell", "dumpsys", "meminfo", PACKAGE),
        ("shell", "dumpsys", "thermalservice"),
        ("shell", "dumpsys", "battery"),
        ("shell", "dumpsys", "display"),
        ("logcat", "-d", "-v", "epoch", "-v", "threadtime", "-t", "40", "VrApi:I", "*:S"),
    }
    for argv in device.calls:
        assert argv[:3] == [ADB, "-s", SERIAL]
        assert tuple(argv[3:]) in allowed


def test_unreadable_metrics_are_unavailable_not_guessed():
    device = _Device(
        {
            "stat1": ("", 1),
            "dumpsys cpuinfo": ("Permission Denial: can't dump cpuinfo\n", 0),
            "cat /proc/meminfo": (PROC_MEMINFO, 0),
            "dumpsys battery": (BATTERY, 0),
            "vrapi": ("", 0),
        }
    )

    result = performance.performance_snapshot(
        SERIAL, tools_status=TOOLS, runner=device, sleep=lambda _s: None, now=lambda: 0.0
    )

    metrics = result["data"]["metrics"]
    assert result["success"] is True
    assert metrics["cpu"]["available"] is False
    assert metrics["thermal"] == {"available": False, "reason": "dumpsys thermalservice failed: error: not available"}
    assert metrics["display"]["available"] is False
    assert metrics["vrapi"]["available"] is False
    assert "immersive VR app" in metrics["vrapi"]["reason"]
    assert "app" not in metrics["memory"]
    for metric in metrics.values():
        if not metric["available"]:
            assert set(metric) == {"available", "reason"}


def test_stale_vrapi_line_is_not_reported_as_current_fps():
    device = _full_device()

    result = performance.performance_snapshot(
        SERIAL,
        tools_status=TOOLS,
        runner=device,
        sleep=lambda _s: None,
        now=lambda: 1764538000.5 + 600,
    )

    assert result["data"]["metrics"]["vrapi"]["available"] is False


def test_snapshot_fails_when_nothing_can_be_read():
    result = performance.performance_snapshot(
        SERIAL, tools_status=TOOLS, runner=_Device({}), sleep=lambda _s: None, now=lambda: 0.0
    )

    assert result["success"] is False
    assert result["result_code"] == "failed"


def test_dispatcher_validates_before_running_adb():
    calls = []

    def runner(argv, **_kwargs):
        calls.append(argv)
        return _completed(argv)

    from vr_hotspotd.devtools.adb_operations import execute_adb_operation

    bad_serial = execute_adb_operation("performance", {"serial": "x; reboot"}, tools_status=TOOLS, runner=runner)
    bad_package = execute_adb_operation(
        "performance", {"serial": SERIAL, "package": "not a package"}, tools_status=TOOLS, runner=runner
    )

    assert bad_serial["result_code"] == "invalid_request"
    assert bad_package["result_code"] == "invalid_request"
    assert calls == []


# --- API and CLI --------------------------------------------------------------


def _make_handler(path):
    handler = DevHubAPIHandler.__new__(DevHubAPIHandler)
    handler.rfile = io.BytesIO(b"")
    handler.wfile = io.BytesIO()
    handler.headers = Message()
    handler.command = "GET"
    handler.request_version = "HTTP/1.1"
    handler.requestline = f"GET {path} HTTP/1.1"
    handler.path = path
    handler._last_code = None

    def send_response(code, _message=None):
        handler._last_code = code

    handler.send_response = send_response
    handler.send_header = lambda _key, _value: None
    handler.end_headers = lambda: None
    return handler


def test_performance_endpoint_passes_serial_and_package(monkeypatch):
    seen = {}

    def fake_execute(operation, request=None):
        seen["operation"] = operation
        seen["request"] = dict(request or {})
        return {"schema_version": 1, "operation": operation, "success": True, "result_code": "ok", "data": {}}

    monkeypatch.setattr(devhub_api, "execute_adb_operation", fake_execute)
    monkeypatch.setenv("VR_HOTSPOTD_API_TOKEN", "secret")
    handler = _make_handler(
        "/v1/devbridge/adb/performance?serial=192.168.68.24%3A5555&package=com.example.xrtraining"
    )
    handler.headers["X-Api-Token"] = "secret"

    handler.do_GET()

    assert handler._last_code == 200
    assert seen == {"operation": "performance", "request": {"serial": SERIAL, "package": PACKAGE}}


def test_performance_endpoint_requires_authentication(monkeypatch):
    monkeypatch.setenv("VR_HOTSPOTD_API_TOKEN", "secret")
    monkeypatch.setattr(
        devhub_api, "execute_adb_operation", lambda *_a, **_k: pytest.fail("unauthenticated request reached adb")
    )
    handler = _make_handler("/v1/devbridge/adb/performance?serial=192.168.68.24%3A5555")

    handler.do_GET()

    assert handler._last_code == 401


class _FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self):
        return json.dumps({"result_code": "ok", "data": {"operation": "performance"}}).encode()


def test_cli_performance_uses_get_with_long_timeout(monkeypatch, tmp_path, capsys):
    for key in (*base_cli._ENV_KEYS, "VR_HOTSPOTD_ENV_FILE"):
        monkeypatch.delenv(key, raising=False)
    seen = {}

    def open_request(request, *, timeout):
        seen.update(method=request.get_method(), url=request.full_url, timeout=timeout)
        return _FakeResponse()

    monkeypatch.setattr(base_cli, "_open_preflight_request", open_request)

    result = adb_cli.main(
        [
            "performance",
            "--serial",
            SERIAL,
            "--package",
            PACKAGE,
            "--api-url",
            "http://127.0.0.1:9900",
            "--env-file",
            str(tmp_path / "missing"),
        ]
    )

    assert result == 0
    assert seen["method"] == "GET"
    assert seen["url"] == (
        "http://127.0.0.1:9900/v1/devbridge/adb/performance?"
        "serial=192.168.68.24%3A5555&package=com.example.xrtraining"
    )
    assert seen["timeout"] == 60.0
    capsys.readouterr()
