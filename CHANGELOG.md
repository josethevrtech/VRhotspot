# Changelog

All notable VR Hotspot release planning and release notes are tracked here.

## v1.1.0-rc5 - Public testing

`v1.1.0-rc5` is the public test build for stable v1.1.0. Stable v1.1.0 ships
once every official distro has a passing test report or a documented known
issue (see the call for testers, #157). Remaining changes should be limited to
release-blocking fixes found during testing.

### Developer Hub

- **App details** (#161): version, version code, target SDK, installer, APK
  size, install/update times, and permissions for the selected app; package
  search; recent install/uninstall/clear-data activity; confirmation before
  Clear Data and Uninstall.
- **Headset logs** (#163): bounded logcat snapshots, a live view, level,
  package, and text filters, pause/copy/export, and a Crashes & ANRs view.
- **Screen capture** (#162): PNG screenshots and 1–30 second MP4 recordings
  downloaded through the Web Portal.
- **Performance** (#165): CPU, memory, thermal, battery, refresh rate, and
  VrApi FPS/frame time, a frame-budget table, and a recorder with CSV/JSON
  export. Unreadable metrics are reported as unavailable, never estimated.
- **Headset files** (#164): browse, download, and upload files in the
  headset's shared storage (`/sdcard`), with no delete and no arbitrary paths.
- New **Diagnostics** and **Files** views (#160) and matching
  `vr-hotspot-adb` commands for every new operation.
- In the desktop companion, captures and file transfers larger than about
  1 MB need the Web Portal in a browser.

### Connections and radio

- Headset-hosted 6 GHz/160 MHz connections use the existing adapter, status,
  and Connect/Disconnect controls; automatic VR radio settings are on by
  default with an 80 MHz minimum (#155).
- Streaming stability: watchdog, transmit power, startup channel, and width
  fixes; bounded passive streaming captures in the CLI, UI, and support
  bundles (#152).
- Adapters that list 6 GHz channels the driver has disabled now report
  **6 GHz blocked by driver** instead of "not supported", and no-IR-only
  channels report the regulatory cause (#6, #27, #158). Troubleshooting docs
  explain how to check this.

### Fixes

- The Balanced and Stability performance buttons apply their own QoS presets
  again (#156).
- On Bazzite and other rpm-ostree systems, the installer recognizes
  "already requested" errors and asks you to reboot and rerun it (#13).

### Installer

- The guided installer pairs the Flatpak desktop companion automatically after
  installing it. It pipes the daemon token through stdin only into
  `--pair-token-stdin --save`, stores it in the desktop wallet, and launches the
  tray. If pairing fails, it falls back to the manual Web UI URL and token
  instructions.
- Add `--no-companion-autopair` to install the companion without automatic
  pairing.

## v1.1.0-rc4 - Developer Hub

This is the release where VRhotspot stops being just a dedicated hotspot and
becomes a complete Linux VR development workflow.

### Automatic Quest wireless development

- Add automatic Quest Wi-Fi enrollment over authorized USB ADB.
- Invoke Horizon OS `cmd wifi connect-network` directly instead of trusting its
  incomplete help output or scan results.
- Treat `Connection initiated` only as acknowledgment and wait for real
  association, DHCP, SSID, subnet, gateway, interface, and route verification.
- Retry automatic enrollment once before falling back to manual setup.
- Enable `adb tcpip` and connect to the headset only after the dedicated
  VRhotspot network has been fully verified.
- Keep the existing manual Horizon OS flow as a fallback with privacy-aware
  credential assistance and automatic background rechecks.
- Abort safely if USB disconnects before verification.

### Developer Hub

- Replace permanent manual ADB forms with a guided five-stage workflow:
  Connect USB, Approve debugging, Join VRhotspot, Enable wireless, Complete.
- Add device discovery, device overview, APK upload, install, launch, stop,
  clear-data, and uninstall operations.
- Add managed Android Platform-Tools installation, repair, reinstall, and
  removal using the reviewed r37.0.0 pin.
- Detect system ADB ownership and allow guarded removal only on supported
  mutable hosts.
- Hide raw healthy ADB states and present useful user-facing status instead.
- Keep the browser out of hotspot secret handling during automatic enrollment.

### Desktop and portal experience

- Add the optional Flatpak desktop companion with the Web Portal built in.
- Add browser-session authentication shared by the window and tray surfaces.
- Add tray controls, automatic pairing, token handoff, app icon fixes, and
  install/uninstall cleanup.
- Rebuild Basic and Pro hotspot lifecycle presentation around one canonical
  state model: Starting, Running, Stopping, Stopped, Restarting, Repairing, and
  Needs attention.
- Add a local Wi-Fi state icon with reduced-motion support.

### Diagnostics and platform readiness

- Add Adapter Intelligence v2 readiness summaries and recommendations.
- Add canonical preflight diagnostics and platform-aware next steps.
- Add sanitized support-bundle generation and authenticated download.
- Add Wi-Fi 6E readiness reporting and safe fallback guidance.
- Add vendor provenance, checksum validation, deterministic SBOM generation,
  and support-bundle provenance data.

### Security and installer reliability

- Harden API authentication, browser sessions, input validation, secret
  redaction, subprocess argument construction, and wireless-ADB network policy.
- Keep wireless ADB fail-closed outside the active VRhotspot network.
- Exclude `node_modules`, virtual environments, caches, bytecode, and coverage
  output from backend deployment.
- Replace recursive application copying with a filtered tar sync.
- Restore previously active services when installation fails after shutdown.
- Add installer copy-safety, lifecycle DOM, wireless enrollment, secret
  confinement, and rollback regressions to CI.

### Validation

- Validated the full GUI workflow on a real Quest 3S connected to a CachyOS
  host: automatic Wi-Fi enrollment, DHCP, strict network verification,
  wireless ADB handoff, and continued operation after USB removal.
- Validated the portal remotely from SteamOS through an SSH tunnel.
- GitHub Actions covers Python 3.11, 3.12, and 3.13, full Pytest, Ruff,
  compileall, ShellCheck, vendor/SBOM validation, Platform-Tools pin validation,
  DOM integration, lifecycle regressions, and the installer matrix.

## v1.0.5 - SteamOS 3.8.12 Hotfix

- Update public SteamOS instructions to recommend guided interactive install by
  default, with non-interactive documented only for unattended automation and
  support workflows.
- Document SteamOS validation checks for the service, bundled vendor binaries,
  vendor-related environment settings, health endpoint, wireless interfaces,
  and client station association.
- Record the validated SteamOS result: bundled hostapd/dnsmasq/lnxrouter stack,
  AP interface `x0wlan1`, 5 GHz channel 36, 80 MHz width, confirmed client
  association and WPA handshake, and working internet plus streaming.
