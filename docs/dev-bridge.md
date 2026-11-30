# Developer Hub and ADB Dev Bridge

Developer Hub provides a typed, authenticated Linux workflow for standalone XR
headsets. It discovers ADB devices, guides USB authorization, establishes a
wireless development transport over VRhotspot, deploys APK files, and exposes
allowlisted application actions.

The dedicated VRhotspot network is the trust and transport boundary for guided
wireless ADB. Developer Hub must not enable wireless ADB through an arbitrary
home, office, public, or third-party hotspot network.

## VRhotspot-only wireless policy

Guided wireless setup may execute `adb tcpip` and `adb connect` only after the
daemon verifies all of the following:

1. VRhotspot is running.
2. The active hotspot configuration is complete.
3. The headset is connected to the active VRhotspot SSID, or the daemon has
   explicitly requested that exact SSID through the typed Android Wi-Fi shell
   operation.
4. The headset IPv4 address belongs to the active VRhotspot subnet.
5. The headset default route uses `wlan0` and is consistent with the active
   VRhotspot gateway.

The sequence fails closed. A missing or mismatched SSID, an address outside the
hotspot subnet, a stale route, or a gateway mismatch prevents both `adb tcpip`
and `adb connect`.

## Guided headset setup

When the hotspot is stopped, Developer Hub first presents **Start VRhotspot
first**. Starting delegates to the existing hotspot lifecycle and validation
workflow; Developer Hub does not own a second start implementation.

After the hotspot is confirmed running, the wizard uses five stages:

1. Connect USB
2. Approve debugging
3. Join VRhotspot
4. Enable wireless
5. Complete

The browser submits only the selected USB ADB serial and the fixed wireless ADB
port. It never receives or submits the hotspot passphrase.

The daemon reads the active SSID, security mode, passphrase, AP interface,
gateway, and subnet from its authoritative configuration and runtime state.
Those credentials are not included in API results, logs, exceptions, support
bundles, or browser state.

## Wi-Fi capability and fallback

The daemon inspects the headset through fixed, allowlisted ADB argument arrays
with `shell=False`:

- USB authorization state
- product model
- `wlan0` IPv4 state
- default route
- Android Wi-Fi status
- Android Wi-Fi command capabilities

When supported, Developer Hub requests the exact active VRhotspot SSID through
Android's typed Wi-Fi shell command and waits for network verification before
enabling wireless ADB.

Horizon OS versions may restrict that operation. In that case, Developer Hub
asks the user to select the displayed VRhotspot SSID inside the headset. It
does not ask for an IP address and does not enable wireless ADB while waiting.
The USB connection remains the control channel until verification succeeds.

## Developer Tools

`GET /v1/devbridge/tools/status` reports the effective ADB source and the
managed installation state.

Developer Hub presents management controls according to ownership:

- **Missing ADB:** Install Managed ADB
- **System ADB:** System ADB ready; no install or removal controls
- **Verified managed ADB:** Reinstall Managed ADB and Remove Managed ADB
- **Invalid managed installation:** Repair Managed ADB and Remove Managed ADB

VRhotspot never removes a system-owned ADB executable.

## Device and application workflow

Healthy ADB state is presented as connected context rather than the raw ADB
term `device`. Exceptional states use user-facing language such as **Approve
USB debugging**, **Offline**, and **Recovery mode**.

The normal application workflow uses:

- a browser file chooser
- drag and drop where supported
- the currently selected headset
- optional controlled install settings
- Install or update app

Daemon-host filesystem paths and editable target serials are not part of the
normal Developer Hub interface. The typed install-by-path backend operation is
retained for CLI and automation compatibility.

The desktop companion must use a safe native file-portal handoff before it can
upload APK bytes. Until that transport is available, it reports that deployment
is unavailable in the companion and directs the user to the authenticated Web
Portal; it does not expose a daemon path field.

## App details and recent activity

Selecting an installed app in the **Apps** view loads its version, version
code, target SDK, installer, first-install and last-update times, total APK
size, and requested, install-time, and runtime permissions. A search box
filters the installed-app list. **Clear Data** and **Uninstall** ask for
confirmation first.

**Recent App Activity** lists install, uninstall, and clear-data results since
the daemon started. The history is held in daemon memory (the latest 100
entries), is shared by the Web Portal, desktop companion, and CLI, and stores
APK file names only, never paths on the daemon host. Privacy Mode masks app
names in this list and in confirmation prompts.

## Screen capture

The **Diagnostics** view can take a PNG screenshot of the headset display or
record a 5–30 second MP4 clip. Captures download straight to the computer
running the browser.

- Screenshots use `adb exec-out screencap -p` and must be valid PNG data.
- Recordings run `screenrecord` into one fixed scratch file under
  `/data/local/tmp`, copy it back, and always delete it afterwards. Only one
  recording runs at a time.
- Screenshots are limited to 32 MB and recordings to 64 MB (8 Mbit/s).
- Some headsets restrict screen capture of protected content or return a
  black frame; VRhotspot reports a clear error when no usable image or video
  comes back.
- The desktop companion's local bridge carries at most about 1 MB per
  response, which is smaller than most captures. In the companion, open the
  Web Portal in a browser to download screenshots and recordings.
- Privacy Mode hides the in-page screenshot preview.

## Logcat

Logcat is collected only when you ask for it. Each request is one bounded
`logcat -d` dump of at most 1,000 entries, never a held-open stream. A live
view polls with the previous result's `cursor` (an epoch timestamp passed to
`logcat -T`), so it only fetches new lines. If more lines arrived than one
response can carry, the daemon skips ahead to the newest lines and the view
marks the gap.

- Filter by package (resolved to its process with `pidof`) or by process ID,
  by minimum level (V, D, I, W, E, F), and by text. The daemon applies the text
  filter itself; it is never passed to adb or the headset shell.
- The crash view reads the `crash` buffer and `am_anr` records from the
  `events` buffer.
- Clearing the headset's log buffers (`logcat -c`) needs explicit confirmation.
- Log contents are returned to the caller only and are never written to the
  daemon's journal.

## Performance

The Performance card and `vr-hotspot-adb performance` take read-only samples
on request: CPU use (from `/proc/stat`, or `dumpsys cpuinfo` as a fallback),
system and optional per-app memory, thermal status and sensor temperatures,
battery, the Android display refresh rate, and, on Quest, frame rate and frame
timing from the most recent VrApi log line. VrApi statistics appear only while
an immersive app is running.

A metric the headset does not expose is reported as unavailable with a reason;
nothing is estimated. Recording polls about every 1.5 s for at most 10 minutes
and exports CSV or JSON in the browser. The card lists frame budgets for 72,
80, 90 and 120 Hz. These are indicative developer readings, not an
authoritative VRC or certification result.

## Headset files

The **Files** view browses the headset's shared storage (`/sdcard`), the area
Android exposes to developers over ADB. Shortcuts open Downloads, the Quest
capture folder (`/sdcard/Oculus`), and app data (`/sdcard/Android/data`).

- **Download** saves a file to the computer running the browser (up to 256 MB).
- **Upload File Here** streams a file (up to 4 GB) into the open folder. If a
  file with the same name exists, Developer Hub asks before replacing it; a
  folder is never replaced.
- There is no delete, rename, or arbitrary path entry, and nothing outside
  `/sdcard` can be reached. Paths are normalized, `..` is rejected, and paths
  with quotes, backslashes, or control characters are refused.
- Uploads are staged in a private daemon directory and always removed after
  the push.
- Privacy Mode masks file names in the list.
- In the desktop companion, uploads and downloads larger than about 1 MB need
  the Web Portal in a browser; browsing works in both.

## Typed API operations

All routes require the same authentication as other `/v1` endpoints.

Read operations include:

- `GET /v1/devbridge/status`
- `GET /v1/devbridge/devices`
- `GET /v1/devbridge/readiness`
- `GET /v1/devbridge/tools/status`
- `GET /v1/devbridge/adb/version`
- `GET /v1/devbridge/adb/devices`
- `GET /v1/devbridge/adb/packages`
- `GET /v1/devbridge/adb/device-overview`
- `GET /v1/devbridge/adb/package-details?serial=&package=`
- `GET /v1/devbridge/adb/history[?serial=]`
- `GET /v1/devbridge/adb/logcat/crashes`
- `GET /v1/devbridge/adb/performance`
- `POST /v1/devbridge/adb/logcat` (read-only; filters travel in the body)

Typed, user-triggered operations include:

- `POST /v1/devbridge/adb/enable-wireless`
- `POST /v1/devbridge/adb/install-upload`
- `POST /v1/devbridge/adb/install`
- `POST /v1/devbridge/adb/launch`
- `POST /v1/devbridge/adb/stop`
- `POST /v1/devbridge/adb/clear-data`
- `POST /v1/devbridge/adb/uninstall`
- `POST /v1/devbridge/adb/disconnect`
- `POST /v1/devbridge/adb/capture/screenshot` (returns `image/png`)
- `POST /v1/devbridge/adb/capture/recording` with `duration_s` 1–30 (returns `video/mp4`)
- `POST /v1/devbridge/adb/logcat/clear` (requires `"confirm": true`)
- `POST /v1/devbridge/adb/files/list` with `serial` and `path` (POST keeps paths out of request logs)
- `POST /v1/devbridge/adb/files/download` with `serial` and `path` (returns the file)
- `POST /v1/devbridge/adb/files/upload` (raw body; `X-VRhotspot-Serial`, `X-VRhotspot-Dir`, `X-VRhotspot-File-Name`, optional `X-VRhotspot-Overwrite`)
- `POST /v1/devbridge/tools/install`
- `POST /v1/devbridge/tools/remove`

The lower-level typed pair/connect operations remain available for CLI,
automation, tests, and internal guided workflows. Developer Hub does not expose
permanent manual pairing-code, IP-address, or ADB-port forms.

## Safety constraints

- No arbitrary ADB command surface.
- No client-supplied shell fragments or arbitrary ADB arguments.
- No `shell=True` subprocesses.
- No passphrase in public results or diagnostic artifacts.
- No wireless ADB mutation before VRhotspot network verification.
- Bounded polling, connection retries, output size, and subprocess timeouts.
- No automatic logcat collection; logcat runs only on a user action.

## CLI foundation

The existing read-oriented CLI surfaces remain available:

```sh
vr-hotspot devbridge status
vr-hotspot devbridge scan
vr-hotspot devbridge scan --no-probe
vr-hotspot devbridge adb-command --ip 192.168.68.23
vr-hotspot devbridge logcat-command --ip 192.168.68.23
vr-hotspot devbridge tools status
```

The Developer Hub CLI covers the same app, capture, logcat and performance operations:

```sh
vr-hotspot-adb app-info --serial 192.168.68.23:5555 --package com.example.app
vr-hotspot-adb history --serial 192.168.68.23:5555
vr-hotspot-adb screenshot --serial 192.168.68.23:5555
vr-hotspot-adb record --serial 192.168.68.23:5555 --duration 15 --output clip.mp4
vr-hotspot-adb logcat --serial 192.168.68.23:5555 --level W --package com.example.app
vr-hotspot-adb logcat --serial 192.168.68.23:5555 --since 1764538001.500
vr-hotspot-adb logcat-crashes --serial 192.168.68.23:5555
vr-hotspot-adb logcat-clear --serial 192.168.68.23:5555 --yes
vr-hotspot-adb files list --serial 192.168.68.23:5555 --path /sdcard/Download
vr-hotspot-adb files pull --serial 192.168.68.23:5555 --path /sdcard/Download/log.txt
vr-hotspot-adb files push --serial 192.168.68.23:5555 --dir /sdcard/Download --file ./config.json
vr-hotspot-adb performance --serial 192.168.68.23:5555 --package com.example.app
```

Captures and pulled files are written to new mode-0600 files; existing files and symlinks are
never overwritten.

They share the daemon's typed models and authentication contract. Developer Hub
does not replace Quest Link, SteamVR, ALVR, Virtual Desktop, or any VR runtime.


### Removing ADB from Development Tools

Development Tools now follows the detected ADB source. VRhotspot-managed ADB can be
reinstalled or removed. A system ADB installation exposes an **Uninstall System
ADB** action with an explicit confirmation; the daemon verifies that the detected
`adb` executable is owned by a known Android-tools package before invoking a fixed,
non-shell package-manager command. Immutable SteamOS and Bazzite hosts refuse system
package removal. When no ADB is detected, the UI offers the reviewed managed ADB
installation.

