# WiFi Lab

WiFi Lab is a one-screen Kali Linux desktop application for a controlled school
demonstration:

**Open → scan → select the authorized lab access point → temporarily disconnect
one configured test device → restore it automatically.**

It can display nearby networks, but it cannot send forged deauthentication
frames. The only state-changing path uses the authenticated management channel
of your own access point, checks the exact configured SSID/BSSID and device MAC,
pins the router's SSH host key, and requires an exact router identity response.
The access point must enforce the same allowlist independently.

The checked-in [`config.json`](config.json) has the controller disabled. Scanning
works after the system dependencies are installed, but **Disconnect remains
disabled until you deliberately configure the lab equipment**.

## What is implemented

- Display-aware window sizing with a scrollable layout for small screens
- Automatic adapter detection on each scan, with preference for existing monitor interfaces
- Passive monitor discovery with channel hopping on a dedicated radio when available
- Managed-mode discovery through NetworkManager (`nmcli`) with an `iw` fallback
- BSSID-based deduplication, hidden SSIDs, channel/signal/security display, and
  strongest-signal sorting
- Tkinter desktop UI with background scanning and router operations
- Exact lab-network selection, SSH host-key checking, AP identity verification,
  and test-device status verification
- Ten-second configurable demonstration countdown, manual Restore, automatic
  Restore, and a restore-before-close guard
- Rotating logs in `logs/application.log` (credentials are never logged)
- Kali desktop launcher and hardware-free parser/controller tests

## Kali Raspberry Pi installation

The app needs Python 3.10 or newer and Tkinter. For a current Kali installation,
use system Python with the `python3-tk` package. The desktop shortcut assumes
the project is at `/home/kali/wifi-lab`.

```bash
sudo apt update
sudo apt install python3-tk iw
```

Run from a terminal on the Pi's desktop as your regular user.

```bash
cd /home/kali/wifi-lab
./launch.sh
```

### Portable Python on older 32-bit Kali

On an `armhf` Pi with an older system Python, use the
[portable Python 3.12.16 build](https://github.com/astral-sh/python-build-standalone/releases/download/20261201/cpython-3.12.16%2B20261201-armv7-unknown-linux-gnueabihf-install_only_stripped.tar.gz).
It includes Tkinter. Download the archive to your Pi's home directory as
`python-3.12-armhf.tar.gz`. If you download it on another computer, copy it to
that location on the Pi.

Check the archive with `sha256sum ~/python-3.12-armhf.tar.gz`. The expected SHA-256
is `70d524286ae352aa5708bb5b550eb82c60cb6b521b237113c0b624f00103ea16`.

```bash
mkdir -p "$HOME/wifi-lab-python"
tar -xzf "$HOME/python-3.12-armhf.tar.gz" -C "$HOME/wifi-lab-python"
cd /home/kali/wifi-lab
./launch.sh
```

The launcher uses `~/wifi-lab-python/python/bin/python3` when present and falls
back to `/usr/bin/python3`. Install any missing scan tools as described below.

### Managed-mode scanning

With **Monitor only** cleared, the app can use an available managed interface
when there is no usable monitor interface. An interface managed by NetworkManager
can scan using `nmcli device wifi list`. Install `network-manager` if it is missing.

### Monitor-mode scanning

An already enabled monitor interface such as `wlan0mon` takes priority. Check
**Monitor only** to require monitor mode for the scan. The app uses existing
interface modes.

The default `auto` backend can use `airodump-ng` for a passive 2.4 GHz and 5 GHz
survey when it is available to your user and the monitor adapter has no active
sibling on the same radio. TShark is the current-channel option when hopping is
unavailable, or when the preferred monitor backend is explicitly set to
`tshark`. The window shows the method used.

Install TShark and enable capture for your desktop account.

```bash
sudo apt install tshark
sudo dpkg-reconfigure wireshark-common
sudo usermod -aG wireshark "$USER"
```

Answer **Yes** when asked about non-root capture, then sign out and back in.
Launch the app from the desktop and use **Scan Wi-Fi**.

## Configure the authorized demonstration

The router implementation is intentionally not hard-coded because router APIs
differ. WiFi Lab's SSH backend expects a small, allowlisted command on the access
point. Start from [`config.ssh-example.json`](config.ssh-example.json) and copy
the completed values into `config.json`.

The example calls a router-side command named `wifi-lab-control`. Its contract
is:

```text
wifi-lab-control verify
    prints exactly the configured expected_verification_output

wifi-lab-control status DEVICE_MAC
    prints either WIFI_LAB_STATE=CONNECTED or WIFI_LAB_STATE=DISCONNECTED

wifi-lab-control disconnect DEVICE_MAC MAX_SECONDS
    uses the router's administrative client/ACL controls to temporarily block
    only the pre-authorized device, with a router-enforced expiry

wifi-lab-control restore DEVICE_MAC
    removes that temporary block and is safe to run repeatedly
```

Build that wrapper for your own AP's supported management interface. On the AP,
the wrapper should reject every MAC except the demo phone, reject every unknown
action, bound `MAX_SECONDS` to a small safe value, automatically remove the block
when that limit expires, and never accept arbitrary shell text. The AP-side
expiry is a fail-safe if the Pi loses power while the GUI countdown is running.
A restricted SSH account or a forced command in `authorized_keys` gives a second
enforcement layer even if the Pi's JSON file is changed.

Controller command values are arrays of tokens, not shell snippets. The only
accepted substitutions are:

- `{device_mac}`
- `{device_name}`
- `{ssid}`
- `{bssid}`

All remote tokens are shell-quoted before being passed to SSH. The application
does not support passwords in JSON. Use a dedicated key, preferably loaded into
`ssh-agent`, and keep its filesystem permissions restrictive:

```bash
chmod 600 /home/kali/.ssh/wifi_lab_router
```

Before enabling the controller, verify the AP's SSH fingerprint through a
trusted route or its physical/admin interface, then place that exact host key in
the configured `known_hosts_file`. `StrictHostKeyChecking=yes` is always used;
WiFi Lab will not silently trust a changed router key.

Required lab values:

1. Exact SSID and BSSID of the AP you own
2. Exact test-device MAC (disable private/random MAC for this one lab network, or
   use the private address displayed for that network)
3. Router address, restricted SSH username/key, and pinned known-hosts file
4. Verification, status, disconnect, and restore command tokens
5. Two unique status markers that are not substrings of one another

When the authorized AP row is selected, WiFi Lab verifies the management
endpoint and checks the device state before enabling Disconnect. If a disconnect
cannot be confirmed, it sends the restore command immediately. During a normal
demonstration, access is restored automatically after the configured duration.

## Desktop shortcut

If the project is installed somewhere other than `/home/kali/wifi-lab`, edit the
three absolute paths in [`WiFiLab.desktop`](WiFiLab.desktop). Install or refresh
the desktop copy from the project directory.

```bash
install -Dm755 WiFiLab.desktop "$HOME/Desktop/WiFiLab.desktop"
```

Depending on the Kali desktop, right-click the icon and choose **Allow
Launching** the first time.

## Configuration reference

Top-level values:

| Setting | Meaning |
| --- | --- |
| `preferred_monitor_interface` | Preferred existing interface among available interfaces of the same mode |
| `preferred_monitor_backend` | `auto` or `airodump-ng` allows channel hopping on a dedicated monitor radio. `tshark` surveys the current channel. |
| `scan_timeout_seconds` | Capture/scan timeout, 3–120 seconds |
| `demonstration_duration_seconds` | Automatic restore delay, 3–300 seconds |
| `lab_network` | Exact authorized AP and device identifiers |
| `controller.backend` | `disabled` or `ssh` |
| `settle_seconds` | Delay before checking router state after a control command |
| `confirmation_timeout_seconds` | Time allowed for the AP/device state to reach the expected result |
| `poll_interval_seconds` | Delay between state checks during that confirmation window |

Each entry under `verification_commands`, `status_commands`,
`disconnect_commands`, and `restore_commands` is a token list. Multiple token
lists run sequentially and must all exit with code zero.

## Tests

The tests use fixed scanner output and a simulated router command runner.

```bash
sudo apt install python3-pytest
/usr/bin/python3 -m pytest -q
```

For the final fair setup, also verify: adapter missing/down, no scan results,
duplicate SSIDs, hidden networks, wrong router identity, disconnected test phone,
SSH failure, automatic restoration, manual restoration, repeated demos, and
closing the window during a demo.

## Project layout

```text
main.py                    application startup and logging
launch.sh                  portable or system Python launcher
core/adapter.py            adapter/mode/backend detection
core/scanner.py            NetworkManager and passive scan backends
core/lab_controller.py     authenticated AP verification and control
core/configuration.py      strict JSON configuration validation
core/models.py             shared data structures
gui/main_window.py         Tkinter interface, background jobs, and countdown
assets/icon.png            desktop/application icon
tests/                     hardware-free unit tests
WiFiLab.desktop            Kali desktop launcher
```

