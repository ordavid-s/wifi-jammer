# WiFi Lab

WiFi Lab is a Kali Linux desktop app for passive Wi-Fi access-point discovery.

1. Click **Scan Wi-Fi** to survey nearby access points.
2. Select a network to load its SSID, BSSID, channel, signal, and security details.
3. Click **Save** to append that observation to `tmp/networks.jsonl` inside the repo.

The first save creates the folder and file. Each save appends one UTF-8 JSON
line to the same file, including repeated saves of a network. The record
includes signal strength as a percentage, signal in dBm when available, and
`last_seen` in Unix seconds. The `tmp/` folder is ignored by Git.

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
back to `python3` on your PATH. Install any missing scan tools as described below.

### Monitor-mode scanning

Use an existing, enabled monitor-mode Wi-Fi interface such as `wlan0mon`.
The app checks for one each time you click **Scan Wi-Fi**.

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

| Setting | Meaning |
| --- | --- |
| `preferred_monitor_interface` | Preferred existing monitor interface |
| `preferred_monitor_backend` | `auto` or `airodump-ng` allows channel hopping on a dedicated monitor radio. `tshark` surveys the current channel. |
| `scan_timeout_seconds` | Passive scan timeout, 3–120 seconds |

## Tests

The tests cover adapter selection, passive scan parsing, and the save flow
without Wi-Fi hardware.

```bash
sudo apt install python3-pytest
/usr/bin/python3 -m pytest -q
```

## Project layout

All executable application logic is intentionally kept in `main.py`; the
remaining files are configuration, assets, launchers, documentation, or tests.

```text
main.py                    complete application
config.json                scan and display settings
tmp/networks.jsonl         saved observations (created on first save)
launch.sh                  portable or system Python launcher
assets/icon.png            desktop/application icon
tests/                     hardware-free unit tests
WiFiLab.desktop            Kali desktop launcher
```

