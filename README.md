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

- Automatic adapter detection without changing adapter mode
- Managed-mode discovery through NetworkManager (`nmcli`) with an `iw` fallback
- Passive discovery on an existing monitor interface through channel-hopping
  `airodump-ng`, with a `tshark` current-channel fallback
- BSSID-based deduplication, hidden SSIDs, channel/signal/security display, and
  strongest-signal sorting
- Responsive PySide6 UI using worker threads for every blocking operation
- Exact lab-network selection, SSH host-key checking, AP identity verification,
  and test-device status verification
- Ten-second configurable demonstration countdown, manual Restore, automatic
  Restore, and a restore-before-close guard
- Rotating logs in `logs/application.log` (credentials are never logged)
- Kali desktop launcher and hardware-free parser/controller tests

## Kali Raspberry Pi installation

From the final install directory (the supplied launcher assumes
`/home/kali/wifi-lab`):

```bash
sudo apt update
sudo apt install python3-venv network-manager iw aircrack-ng tshark openssh-client libcap2-bin
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

Kali normally includes `aircrack-ng`. PySide6 wheels are available for common
64-bit Pi installations. If your Kali image deliberately disables PyPI wheels,
install the matching Qt for Python packages from Kali instead and create the
virtual environment with `--system-site-packages`.

Launch once from the project directory while configuring:

```bash
.venv/bin/python main.py
```

The application itself should run as the regular `kali` user. Do not run the
whole GUI as root.

### Managed-mode scanning

Set `preferred_monitor_interface` to the managed interface, commonly `wlan0`.
The interface must be up and managed by NetworkManager. WiFi Lab will use
`nmcli device wifi list` and will not change the interface's connection or mode.

### Monitor-mode scanning

If `wlan0mon` already exists and is up, leave it as the preferred interface.
The default `preferred_monitor_backend` is `airodump-ng`, which passively hops
channels and is the better fair-time discovery backend. Configure its capture
permissions during setup for your dedicated Pi; the GUI itself should still run
as the regular user. On a dedicated, trusted-user fair appliance, one setup is:

```bash
sudo setcap cap_net_admin,cap_net_raw=eip "$(command -v airodump-ng)"
getcap "$(command -v airodump-ng)"
```

This grants those capabilities to the scanner binary, so do not use it on a
shared multi-user machine. Remove them later with `sudo setcap -r` followed by
the same binary path. If you select `tshark` instead, it observes the monitor
interface's current channel only. Give the desktop user normal Wireshark capture
permission using Kali's packaged setup:

```bash
sudo dpkg-reconfigure wireshark-common
sudo usermod -aG wireshark kali
```

Select the option allowing non-root capture, then log out and back in so the new
group membership takes effect. This grants capture access to `dumpcap`; it does
not grant root privileges to WiFi Lab. Whichever monitor backend you select must
have permission to capture from and, for channel hopping, control `wlan0mon`.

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
three absolute paths in [`WiFiLab.desktop`](WiFiLab.desktop). Then:

```bash
cp WiFiLab.desktop /home/kali/Desktop/
chmod +x /home/kali/Desktop/WiFiLab.desktop
```

Depending on the Kali desktop, right-click the icon and choose **Allow
Launching** the first time.

## Configuration reference

Top-level values:

| Setting | Meaning |
| --- | --- |
| `preferred_monitor_interface` | Preferred existing interface; another usable interface is selected as a fallback |
| `preferred_monitor_backend` | `airodump-ng` for channel hopping or `tshark` for the current channel |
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

The tests do not touch Wi-Fi hardware or make network connections. After
installing development dependencies, run them on the Pi when you are ready:

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -q
```

For the final fair setup, also verify: adapter missing/down, no scan results,
duplicate SSIDs, hidden networks, wrong router identity, disconnected test phone,
SSH failure, automatic restoration, manual restoration, repeated demos, and
closing the window during a demo.

## Project layout

```text
main.py                    application startup and logging
core/adapter.py            adapter/mode/backend detection
core/scanner.py            NetworkManager and passive scan backends
core/lab_controller.py     authenticated AP verification and control
core/configuration.py      strict JSON configuration validation
core/models.py             shared data structures
gui/main_window.py         single-screen stateful GUI
gui/workers.py             QThread worker object
assets/style.qss           dark theme
assets/icon.png            desktop/application icon
tests/                     hardware-free unit tests
WiFiLab.desktop            Kali desktop launcher
```

