import os
import shutil
import subprocess
import re
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from pathlib import Path
from vr_hotspotd.adapters.identity import usb_identity
from vr_hotspotd.adapters.radio import non_dfs_ap_options, recommend
from vr_hotspotd import host_probes
from vr_hotspotd.host_facts import HostFactsSnapshot


def _iw_bin() -> str:
    iw = shutil.which("iw")
    if iw:
        return iw
    for candidate in ("/usr/sbin/iw", "/usr/bin/iw"):
        if os.path.exists(candidate):
            return candidate
    raise RuntimeError("iw_not_found")


def _run(cmd: List[str]) -> str:
    result = host_probes.run_command(
        cmd,
        timeout_s=None,
        merge_stderr=True,
    )
    out = result.stdout or ""
    if result.exception is not None:
        raise result.exception
    if result.exit_status != 0:
        raise subprocess.CalledProcessError(
            result.exit_status,
            cmd,
            output=out,
        )
    return out


def _run_iw(args: List[str]) -> str:
    return _run([_iw_bin(), *args])


def _parse_iw_dev() -> List[Dict]:
    """
    Parse `iw dev` into a list of interfaces with their phy (phy0, phy1, ...).
    """
    return host_probes.parse_iw_dev_interfaces(_run_iw(["dev"]))


def _phy_supports_ap(phy: str) -> bool:
    """
    Parse `iw phy <phy> info` and look for 'Supported interface modes' containing '* AP'.
    """
    try:
        out = _run_iw(["phy", phy, "info"])
    except Exception:
        return False

    in_modes = False
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("Supported interface modes"):
            in_modes = True
            continue
        if in_modes:
            if s.startswith("*"):
                mode = s.lstrip("*").strip().upper()
                if mode == "AP" or mode.startswith("AP/") or mode.startswith("AP-"):
                    return True
            elif s and not s.startswith("*"):
                # Preserve inventory's legacy behavior: leave this block but
                # continue scanning in case a later modes block is present.
                in_modes = False
    return False


_VIRT_IFACE_RE = re.compile(r"^x\d+.+$")


def _he_iftypes_has_ap(iw_text: str) -> Optional[bool]:
    """
    Return True if HE Iftypes explicitly includes AP/AP-VLAN.
    Return False if HE Iftypes exists but does not include AP.
    Return None if HE Iftypes is not present in the output.
    """
    return host_probes.he_iftypes_has_ap(iw_text)


def _supports_wifi6_from_iw(iw_text: str) -> bool:
    return host_probes.supports_wifi6(iw_text)


@lru_cache(maxsize=64)
def _phy_supports_wifi6(phy: str) -> bool:
    """
    Parse `iw phy <phy> info` and look for HE (802.11ax) AP support markers.
    """
    try:
        out = _run_iw(["phy", phy, "info"])
    except Exception:
        return False

    return _supports_wifi6_from_iw(out)


@lru_cache(maxsize=64)
def _phy_supports_80mhz(phy: str) -> bool:
    """
    Parse `iw phy <phy> info` and look for VHT or HE capabilities implying 80MHz support.
    """
    try:
        out = _run_iw(["phy", phy, "info"])
    except Exception:
        return False
    
    return host_probes.supports_80mhz(out)


def _phy_band_support(phy: str) -> Dict[str, bool]:
    """
    Parse `iw phy <phy> info` and infer whether the phy supports 2.4/5/6 GHz.

    Heuristic:
      - Look at frequency lines inside each "Band X:" -> "Frequencies:" list.
      - If we find at least one *enabled* freq in the range, we mark support True.

    2.4 GHz: 2400-2500 MHz
    5 GHz:   4900-5900 MHz
    6 GHz:   5925-7125 MHz (covers 6E ranges; some outputs show 5955+)
    """
    try:
        out = _run_iw(["phy", phy, "info"])
    except Exception:
        return {
            "supports_2ghz": False,
            "supports_5ghz": False,
            "supports_6ghz": False,
        }
    return host_probes.parse_band_support(out)


def _phy_automatic_radio(phy: str):
    try:
        return recommend(non_dfs_ap_options(_run_iw(["phy", phy, "info"])))
    except Exception:
        return None


def _phy_supports_6ghz_ap(phy: str) -> Optional[bool]:
    try:
        return host_probes.supports_6ghz_ap(_run_iw(["phy", phy, "info"]))
    except Exception:
        return None


def probe_ap_managed_concurrency(phy: str) -> Optional[bool]:
    """Return informational STA+AP capability evidence for one wireless phy."""

    try:
        out = _run_iw(["phy", phy, "info"])
    except Exception:
        return None
    return host_probes.parse_ap_managed_concurrency(out)


def _parse_iw_reg_get() -> Dict:
    """
    Parse `iw reg get` to extract:
      - global country code
      - per-phy overrides (including 'self-managed' marker)
    Returns:
      {
        "global": {"country": "00", "raw_header": "country 00: ..."},
        "phys": {
          "phy0": {"country": "US", "source": "self-managed", "raw_header": "country US: ..."},
          "phy1": {"country": "00", "source": "global", "raw_header": None}
        }
      }
    """
    return host_probes.parse_regulatory_domains(_run_iw(["reg", "get"]))


def _score_adapter(
    *,
    ifname: str,
    supports_ap: bool,
    reg_country: str,
    reg_source: str,
    supports_5ghz: bool,
    supports_6ghz: bool,
    supports_80mhz: bool,
) -> Tuple[int, List[Dict], List[str]]:
    """
    Capability-based scoring (chipset-agnostic).
    Returns: (score, breakdown[], warnings[])
    """
    score = 0
    breakdown: List[Dict] = []
    warnings: List[str] = []

    if supports_ap:
        score += 50
        breakdown.append({"points": 50, "reason": "supports_ap_mode"})
    else:
        breakdown.append({"points": 0, "reason": "no_ap_mode"})
        warnings.append("no_ap_mode")

    # Prefer broader spectrum support (helps recommendation UX)
    if supports_6ghz:
        score += 15
        breakdown.append({"points": 15, "reason": "supports_6ghz"})
    if supports_5ghz:
        score += 10
        breakdown.append({"points": 10, "reason": "supports_5ghz"})
    
    if supports_80mhz:
        score += 20
        breakdown.append({"points": 20, "reason": "supports_80mhz_bandwidth"})
    elif supports_5ghz:
         # Penalize 5GHz adapters that don't support 80MHz (production readiness)
         warnings.append("adapter_lacks_80mhz_bandwidth_support")

    # Regulatory domain considerations
    if reg_source == "self-managed":
        score += 20
        breakdown.append({"points": 20, "reason": "phy_self_managed_regdom"})
    elif reg_source in ("kernel-managed", "unknown"):
        breakdown.append({"points": 0, "reason": "phy_not_self_managed"})

    if reg_country and reg_country != "00" and reg_country != "unknown":
        score += 10
        breakdown.append({"points": 10, "reason": "regdom_not_global_00"})
    else:
        breakdown.append({"points": 0, "reason": "regdom_global_or_unknown"})
        warnings.append("regdom_global_or_unknown_may_limit_ap_or_5ghz_or_6ghz")

    # Deprioritize wlan0 - known issues with AP mode on some systems (Intel AX200, NetworkManager conflicts)
    # Prefer wlan1+ which are typically USB adapters with better AP mode support
    if ifname == "wlan0":
        score -= 30
        breakdown.append({"points": -30, "reason": "wlan0_deprioritized_known_ap_mode_issues"})
        warnings.append("wlan0_has_known_ap_mode_issues_on_some_systems")

    return score, breakdown, warnings


def _detect_bus_type(ifname: str) -> str:
    """
    Detect if adapter is 'usb', 'pci', or 'unknown' via sysfs.
    """
    try:
        path = f"/sys/class/net/{ifname}/device"
        if not os.path.exists(path):
            return "unknown"
        real = os.path.realpath(path)
        if "/usb" in real:
            return "usb"
        if "/pci" in real:
            return "pci"
        if "/virtual" in real:
            return "virtual"
    except Exception:
        pass
    return "unknown"


def _legacy_inventory_bus(bus: str) -> str:
    """Keep the existing public bus vocabulary for snapshot projections."""

    return bus if bus in ("usb", "pci", "virtual") else "unknown"


def _snapshot_probe_failed(snapshot: HostFactsSnapshot, probe_id: str) -> bool:
    return any(error.probe_id == probe_id for error in snapshot.probe_errors)


def inventory_from_host_facts_snapshot(
    snapshot: HostFactsSnapshot,
) -> Dict[str, Any]:
    """Project immutable adapter facts into the existing inventory response."""

    if not isinstance(snapshot, HostFactsSnapshot):
        raise TypeError("host_facts_snapshot must be a HostFactsSnapshot")

    iw_dev_failed = _snapshot_probe_failed(snapshot, "iw.dev")
    if iw_dev_failed and not snapshot.adapters:
        return {
            "error": "snapshot_iw_dev_unavailable",
            "adapters": [],
            "recommended": None,
            "global_regdom": None,
        }

    regulatory_failed = _snapshot_probe_failed(snapshot, "iw.regulatory")
    global_country = (
        snapshot.regulatory.global_country
        if not regulatory_failed and snapshot.regulatory.global_country
        else "unknown"
    )
    global_raw_header = (
        snapshot.regulatory.global_raw_header if not regulatory_failed else None
    )
    regulatory_by_phy = (
        {item.phy: item for item in snapshot.regulatory.phys}
        if not regulatory_failed
        else {}
    )
    phys_by_name = {item.phy: item for item in snapshot.iw_phys}

    enriched: List[Dict] = []
    recommended: Optional[str] = None
    best_score: Optional[int] = None

    for facts in snapshot.adapters:
        ifname = facts.ifname
        if _VIRT_IFACE_RE.match(ifname):
            continue

        bus_type = _legacy_inventory_bus(facts.bus)
        if bus_type == "virtual":
            continue

        phy = facts.phy
        phy_facts_available = bool(
            phy
            and phy in phys_by_name
            and not _snapshot_probe_failed(snapshot, f"iw.phy.{phy}")
        )
        supports_ap = facts.supports_ap if phy_facts_available else None
        supports_wifi6 = facts.supports_wifi6 if phy_facts_available else None
        supports_2ghz = facts.supports_2ghz if phy_facts_available else None
        supports_5ghz = facts.supports_5ghz if phy_facts_available else None
        supports_6ghz = facts.supports_6ghz if phy_facts_available else None
        supports_80mhz = facts.supports_80mhz if phy_facts_available else None

        phy_reg = regulatory_by_phy.get(phy or "")
        reg_country = (
            facts.regulatory_country
            if not regulatory_failed and facts.regulatory_country
            else global_country
        )
        reg_source = (
            facts.regulatory_source
            if not regulatory_failed and facts.regulatory_source
            else ("global" if global_country != "unknown" else "unknown")
        )

        score, breakdown, warnings = _score_adapter(
            ifname=ifname,
            supports_ap=supports_ap is True,
            reg_country=reg_country,
            reg_source=reg_source,
            supports_5ghz=supports_5ghz is True,
            supports_6ghz=supports_6ghz is True,
            supports_80mhz=supports_80mhz is True,
        )

        item = {
            "id": ifname,
            "ifname": ifname,
            "phy": phy,
            "bus": bus_type,
            "supports_ap": supports_ap,
            "supports_wifi6": supports_wifi6,
            "supports_2ghz": supports_2ghz,
            "supports_5ghz": supports_5ghz,
            "supports_6ghz": supports_6ghz,
            "supports_6ghz_ap": phys_by_name[phy].supports_6ghz_ap if phy_facts_available else None,
            "supports_80mhz": supports_80mhz,
            "regdom": {
                "country": reg_country,
                "source": reg_source,
                "global_country": global_country,
                "raw_phy": phy_reg.raw_header if phy_reg is not None else None,
                "raw_global": global_raw_header,
            },
            "score": score,
            "score_breakdown": breakdown,
            "warnings": warnings,
        }
        item.update(usb_id=facts.usb_id, display_name=facts.display_name,
                    automatic_radio=recommend(phys_by_name[phy].non_dfs_ap_options) if phy_facts_available else None)
        six_ghz_freqs = [f for f in phys_by_name[phy].frequencies if f.band == "6ghz"] if phy_facts_available else []
        if six_ghz_freqs:
            item["has_6ghz_frequencies"] = True
            # Channels the regulatory layer lists but forbids initiating on (no IR),
            # as opposed to channels the driver/firmware disabled outright.
            if not any(not f.disabled and not f.no_ir for f in six_ghz_freqs) and any(
                not f.disabled and f.no_ir for f in six_ghz_freqs
            ):
                item["six_ghz_no_ir_only"] = True
        enriched.append(item)

        if supports_ap is True:
            if best_score is None or score > best_score:
                best_score = score
                recommended = ifname

    projected: Dict[str, Any] = {
        "global_regdom": {"country": global_country, "raw": global_raw_header},
        "recommended": recommended,
        "adapters": enriched,
        "notes": [
            "Selection is capability-based (AP mode + band support + regulatory context), not chipset-based.",
            "supports_6ghz is inferred from enabled 6 GHz frequencies in `iw phy <phy> info`.",
        ],
    }
    if iw_dev_failed:
        projected["error"] = "snapshot_iw_dev_unavailable"
    return projected


def get_adapters(
    host_facts_snapshot: Optional[HostFactsSnapshot] = None,
) -> Dict[str, Any]:
    """
    Returns:
      - adapters: inventory with AP support + band support + regdom + score + explanation
      - recommended: best AP-capable adapter by score
      - global_regdom: global country

    Passing a snapshot selects the read-only compatibility projection and never
    invokes the legacy direct probes. The no-argument path intentionally remains
    available for lifecycle until its separately planned cutover.
    """
    if host_facts_snapshot is not None:
        return inventory_from_host_facts_snapshot(host_facts_snapshot)

    try:
        devs = _parse_iw_dev()
    except Exception as e:
        return {"error": str(e), "adapters": [], "recommended": None, "global_regdom": None}

    try:
        reg = _parse_iw_reg_get()
    except Exception:
        reg = {"global": {"country": "unknown", "raw_header": None}, "phys": {}}

    global_country = reg.get("global", {}).get("country", "unknown")
    per_phy = reg.get("phys", {})

    enriched: List[Dict] = []
    recommended: Optional[str] = None
    best_score: Optional[int] = None

    for d in devs:
        phy = d.get("phy")
        ifname = d.get("ifname")
        if ifname and _VIRT_IFACE_RE.match(ifname):
            # Skip virtual AP interfaces like x0wlan1; inventory should be physical adapters.
            continue

        supports_ap = _phy_supports_ap(phy) if phy else False
        supports_wifi6 = _phy_supports_wifi6(phy) if phy else False
        supports_80mhz = _phy_supports_80mhz(phy) if phy else False
        band_caps = _phy_band_support(phy) if phy else {"supports_2ghz": False, "supports_5ghz": False, "supports_6ghz": False}
        bus_type = _detect_bus_type(ifname) if ifname else "unknown"
        if bus_type == "virtual":
            continue

        phy_reg = per_phy.get(phy, {})
        reg_country = phy_reg.get("country") or global_country or "unknown"
        reg_source = phy_reg.get("source") or "global"

        score, breakdown, warnings = _score_adapter(
            ifname=ifname,
            supports_ap=supports_ap,
            reg_country=reg_country,
            reg_source=reg_source,
            supports_5ghz=bool(band_caps.get("supports_5ghz")),
            supports_6ghz=bool(band_caps.get("supports_6ghz")),
            supports_80mhz=supports_80mhz,
        )

        item = {
            "id": ifname,
            "ifname": ifname,
            "phy": phy,
            "bus": bus_type,
            "supports_ap": supports_ap,
            "supports_wifi6": supports_wifi6,
            "supports_2ghz": bool(band_caps.get("supports_2ghz")),
            "supports_5ghz": bool(band_caps.get("supports_5ghz")),
            "supports_6ghz": bool(band_caps.get("supports_6ghz")),
            "supports_6ghz_ap": _phy_supports_6ghz_ap(phy) if phy else None,
            "automatic_radio": _phy_automatic_radio(phy) if phy else None,
            "supports_80mhz": supports_80mhz,
            "regdom": {
                "country": reg_country,
                "source": reg_source,
                "global_country": global_country,
                "raw_phy": phy_reg.get("raw_header"),
                "raw_global": reg.get("global", {}).get("raw_header"),
            },
            "score": score,
            "score_breakdown": breakdown,
            "warnings": warnings,
        }
        if bus_type == "usb" and ifname:
            item.update(usb_identity(Path(f"/sys/class/net/{ifname}/device").resolve()))
        enriched.append(item)

        if supports_ap:
            if best_score is None or score > best_score:
                best_score = score
                recommended = ifname

    return {
        "global_regdom": {"country": global_country, "raw": reg.get("global", {}).get("raw_header")},
        "recommended": recommended,
        "adapters": enriched,
        "notes": [
            "Selection is capability-based (AP mode + band support + regulatory context), not chipset-based.",
            "supports_6ghz is inferred from enabled 6 GHz frequencies in `iw phy <phy> info`.",
        ],
    }
