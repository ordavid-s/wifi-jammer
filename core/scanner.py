"""Wi-Fi discovery backends for managed and existing monitor interfaces."""

from __future__ import annotations

import csv
from contextlib import suppress
from dataclasses import dataclass, replace
import io
import logging
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time
from typing import Callable, Iterable

from .models import AdapterInfo, WiFiNetwork, normalize_bssid


class ScannerError(RuntimeError):
    """A user-facing Wi-Fi discovery failure."""


CommandRunner = Callable[..., subprocess.CompletedProcess]


@dataclass(frozen=True, slots=True)
class ScanReport:
    networks: list[WiFiNetwork]
    backend: str
    fallback_from: str = ""


class NetworkScanner:
    def __init__(
        self,
        timeout_seconds: int = 15,
        *,
        runner: CommandRunner = subprocess.run,
        logger: logging.Logger | None = None,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self._runner = runner
        self._logger = logger or logging.getLogger(__name__)

    def scan_with_fallback(self, adapter: AdapterInfo) -> ScanReport:
        try:
            return ScanReport(self.scan(adapter), adapter.scan_backend)
        except ScannerError as first_error:
            if not adapter.fallback_backend:
                raise
            self._logger.info(
                "Trying %s after scan failure: %s", adapter.fallback_backend, first_error
            )
            alternate = replace(
                adapter, scan_backend=adapter.fallback_backend, fallback_backend=""
            )
            try:
                return ScanReport(
                    self.scan(alternate), alternate.scan_backend, adapter.scan_backend
                )
            except ScannerError as second_error:
                raise ScannerError(f"{first_error} Fallback: {second_error}") from second_error

    def scan(self, adapter: AdapterInfo) -> list[WiFiNetwork]:
        if not adapter.can_scan:
            raise ScannerError(adapter.explanation or "The Wi-Fi adapter is not ready.")
        if adapter.scan_backend in {"tshark", "airodump-ng"} and adapter.mode != "monitor":
            raise ScannerError("Passive capture requires an existing monitor-mode interface.")
        self._logger.info(
            "Starting scan on %s using %s", adapter.name, adapter.scan_backend
        )
        if adapter.scan_backend == "nmcli":
            networks = self._scan_nmcli(adapter.name)
        elif adapter.scan_backend == "tshark":
            networks = self._scan_tshark(adapter.name)
        elif adapter.scan_backend == "airodump-ng":
            networks = self._scan_airodump(adapter.name)
        elif adapter.scan_backend == "iw":
            networks = self._scan_iw(adapter.name)
        else:
            raise ScannerError(f"Unsupported scan backend: {adapter.scan_backend}")
        result = deduplicate_networks(networks)
        self._logger.info("Scan completed with %d unique access points", len(result))
        return result

    def _scan_nmcli(self, interface: str) -> list[WiFiNetwork]:
        command = [
            "nmcli",
            "--terse",
            "--escape",
            "yes",
            "--colors",
            "no",
            "--fields",
            "BSSID,SSID,CHAN,SIGNAL,SECURITY",
            "device",
            "wifi",
            "list",
            "ifname",
            interface,
            "--rescan",
            "yes",
        ]
        result = self._run(command, timeout=self.timeout_seconds + 5)
        if result.returncode != 0:
            detail = _safe_error(result.stderr)
            raise ScannerError(f"NetworkManager scan failed. {detail}")
        return parse_nmcli_output(result.stdout)

    def _scan_tshark(self, interface: str) -> list[WiFiNetwork]:
        command = [
            "tshark",
            "-n",
            "-i",
            interface,
            "-a",
            f"duration:{self.timeout_seconds}",
            "-f",
            "type mgt subtype beacon",
            "-T",
            "fields",
            "-E",
            "separator=/t",
            "-E",
            "quote=d",
            "-E",
            "occurrence=a",
            "-E",
            "aggregator=,",
            "-e",
            "frame.time_epoch",
            "-e",
            "wlan.bssid",
            "-e",
            "wlan.ssid",
            "-e",
            "wlan.ds.current_channel",
            "-e",
            "radiotap.channel.freq",
            "-e",
            "radiotap.dbm_antsignal",
            "-e",
            "wlan.fixed.capabilities.privacy",
            "-e",
            "wlan.rsn.version",
            "-e",
            "wlan.rsn.akms.type",
        ]
        result = self._run(command, timeout=self.timeout_seconds + 8)
        if result.returncode != 0:
            detail = _safe_error(result.stderr)
            reason = result.stderr.casefold()
            if "permission" in reason or "operation not permitted" in reason:
                detail += (
                    " Check your desktop user's Wireshark capture permissions."
                )
            raise ScannerError(f"Passive monitor scan failed. {detail}")
        return parse_tshark_output(result.stdout)

    def _scan_airodump(self, interface: str) -> list[WiFiNetwork]:
        with tempfile.TemporaryDirectory(prefix="wifi-lab-") as directory:
            prefix = Path(directory) / "scan"
            command = [
                "airodump-ng",
                "--write",
                str(prefix),
                "--output-format",
                "csv",
                "--band",
                "abg",
                "--write-interval",
                "1",
                interface,
            ]
            duration_reached = False
            try:
                process = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                    start_new_session=True,
                )
                try:
                    _, stderr = process.communicate(timeout=self.timeout_seconds)
                except subprocess.TimeoutExpired:
                    duration_reached = True
                    # The passive channel hopper can fork a helper. Signal only
                    # the process group started for this scan.
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGINT)
                    try:
                        _, stderr = process.communicate(timeout=3)
                    except subprocess.TimeoutExpired:
                        with suppress(ProcessLookupError):
                            os.killpg(process.pid, signal.SIGKILL)
                        _, stderr = process.communicate(timeout=2)
            except (OSError, subprocess.SubprocessError) as exc:
                raise ScannerError(f"Could not start passive monitor scan: {exc}") from exc

            csv_files = sorted(Path(directory).glob("scan-*.csv"))
            if not csv_files or (not duration_reached and process.returncode != 0):
                detail = _safe_error(stderr or "")
                if "permission" in detail.lower() or "root" in detail.lower():
                    detail += " Check capture permissions for your desktop user."
                raise ScannerError(f"Channel-hopping monitor scan failed. {detail}")
            try:
                content = csv_files[-1].read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                raise ScannerError(f"Could not read passive scan results: {exc}") from exc
            return parse_airodump_csv(content)

    def _scan_iw(self, interface: str) -> list[WiFiNetwork]:
        result = self._run(
            ["iw", "dev", interface, "scan", "passive"],
            timeout=self.timeout_seconds + 5,
        )
        if result.returncode != 0:
            detail = _safe_error(result.stderr)
            raise ScannerError(f"Linux wireless scan failed. {detail}")
        return parse_iw_scan(result.stdout)

    def _run(
        self, command: list[str], *, timeout: int
    ) -> subprocess.CompletedProcess[str]:
        try:
            return self._runner(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ScannerError(
                f"The scan did not finish within {self.timeout_seconds} seconds."
            ) from exc
        except OSError as exc:
            raise ScannerError(f"Could not run {command[0]}: {exc}") from exc


def _safe_error(stderr: str) -> str:
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    if not lines:
        return "Check that the interface is enabled and available."
    # Tool diagnostics can be extremely long; the UI only needs the final reason.
    return lines[-1][:300]


def _split_escaped(line: str, separator: str = ":") -> list[str]:
    values: list[str] = []
    current: list[str] = []
    escaped = False
    for character in line:
        if escaped:
            current.append(character)
            escaped = False
        elif character == "\\":
            escaped = True
        elif character == separator:
            values.append("".join(current))
            current = []
        else:
            current.append(character)
    if escaped:
        current.append("\\")
    values.append("".join(current))
    return values


def parse_nmcli_output(output: str) -> list[WiFiNetwork]:
    networks: list[WiFiNetwork] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        fields = _split_escaped(line)
        if len(fields) != 5:
            continue
        bssid, ssid, channel_text, signal_text, security_text = fields
        normalized = normalize_bssid(bssid)
        if not normalized:
            continue
        networks.append(
            WiFiNetwork.now(
                ssid=ssid,
                bssid=normalized,
                channel=_to_int(channel_text),
                signal_strength=_to_int(signal_text),
                security=_normalize_nmcli_security(security_text),
            )
        )
    return networks


def parse_tshark_output(output: str) -> list[WiFiNetwork]:
    networks: list[WiFiNetwork] = []
    reader = csv.reader(io.StringIO(output), delimiter="\t", quotechar='"')
    for row in reader:
        if len(row) < 9:
            continue
        (
            timestamp_text,
            bssid,
            ssid,
            channel_text,
            frequency_text,
            signal_text,
            privacy_text,
            rsn_text,
            akm_text,
        ) = row[:9]
        normalized = normalize_bssid(bssid)
        if not normalized:
            continue
        signal_dbm = _first_int(signal_text, default=-100)
        channel = _to_int(channel_text) or frequency_to_channel(
            _to_int(frequency_text)
        )
        security = _monitor_security(privacy_text, rsn_text, akm_text)
        timestamp = _to_float(timestamp_text, time.time())
        networks.append(
            WiFiNetwork(
                ssid=_decode_tshark_ssid(ssid),
                bssid=normalized,
                channel=channel,
                signal_strength=dbm_to_percent(signal_dbm),
                security=security,
                last_seen=timestamp,
                signal_dbm=signal_dbm,
            )
        )
    return networks


def parse_airodump_csv(output: str) -> list[WiFiNetwork]:
    networks: list[WiFiNetwork] = []
    reader = csv.reader(io.StringIO(output))
    in_access_points = False
    for row in reader:
        stripped = [value.strip() for value in row]
        if stripped and stripped[0] == "BSSID":
            in_access_points = True
            continue
        if stripped and stripped[0] == "Station MAC":
            break
        if not in_access_points or len(stripped) < 14:
            continue
        bssid = normalize_bssid(stripped[0])
        if not bssid:
            continue
        signal_dbm = _valid_dbm(_to_int(stripped[8], -100))
        privacy = stripped[5].upper()
        if privacy in {"", "OPN"}:
            security = "Open"
        elif "WPA3" in privacy:
            security = "WPA2/WPA3" if "WPA2" in privacy else "WPA3"
        elif "WPA2" in privacy:
            security = "WPA2"
        elif "WPA" in privacy:
            security = "WPA"
        elif "WEP" in privacy:
            security = "WEP"
        else:
            security = privacy
        networks.append(
            WiFiNetwork.now(
                ssid=stripped[13],
                bssid=bssid,
                channel=_to_int(stripped[3]),
                signal_strength=dbm_to_percent(signal_dbm),
                security=security,
                signal_dbm=signal_dbm,
            )
        )
    return networks


def parse_iw_scan(output: str) -> list[WiFiNetwork]:
    networks: list[WiFiNetwork] = []
    current: dict[str, object] | None = None

    def finish() -> None:
        if not current or not current.get("bssid"):
            return
        signal_dbm = int(float(str(current.get("signal", -100))))
        if current.get("rsn"):
            if current.get("sae"):
                security = "WPA2/WPA3" if current.get("psk") else "WPA3"
            else:
                security = "WPA2"
        elif current.get("wpa"):
            security = "WPA"
        elif current.get("privacy"):
            security = "WEP"
        else:
            security = "Open"
        channel = int(current.get("channel", 0))
        if not channel:
            channel = frequency_to_channel(int(current.get("frequency", 0)))
        networks.append(
            WiFiNetwork.now(
                ssid=str(current.get("ssid", "")),
                bssid=str(current["bssid"]),
                channel=channel,
                signal_strength=dbm_to_percent(signal_dbm),
                security=security,
                signal_dbm=signal_dbm,
            )
        )

    for raw_line in output.splitlines():
        line = raw_line.strip()
        match = re.match(r"BSS\s+([0-9A-Fa-f:]{17})", line)
        if match:
            finish()
            current = {"bssid": match.group(1)}
            continue
        if current is None:
            continue
        if line.startswith("SSID:"):
            current["ssid"] = line.partition(":")[2].strip()
        elif line.startswith("freq:"):
            current["frequency"] = _to_int(line.partition(":")[2])
        elif line.startswith("signal:"):
            current["signal"] = _to_float(line.partition(":")[2].split()[0], -100)
        elif line.startswith("DS Parameter set: channel"):
            current["channel"] = _to_int(line.rsplit(maxsplit=1)[-1])
        elif line.startswith("capability:") and "Privacy" in line:
            current["privacy"] = True
        elif line == "RSN:":
            current["rsn"] = True
        elif "Authentication suites:" in line:
            if "SAE" in line:
                current["sae"] = True
            if "PSK" in line:
                current["psk"] = True
        elif line.startswith("WPA:"):
            current["wpa"] = True
    finish()
    return networks


def deduplicate_networks(networks: Iterable[WiFiNetwork]) -> list[WiFiNetwork]:
    by_bssid: dict[str, WiFiNetwork] = {}
    for network in networks:
        if not network.bssid:
            continue
        existing = by_bssid.get(network.bssid)
        if existing is None or (
            network.signal_strength,
            network.last_seen,
        ) > (existing.signal_strength, existing.last_seen):
            by_bssid[network.bssid] = network
    return sorted(
        by_bssid.values(),
        key=lambda item: (-item.signal_strength, item.display_ssid.casefold(), item.bssid),
    )


def dbm_to_percent(dbm: int) -> int:
    return max(0, min(100, 2 * (int(dbm) + 100)))


def _valid_dbm(dbm: int) -> int:
    # Airodump uses -1 when the driver did not provide a real signal reading.
    return dbm if -100 <= dbm <= -10 else -100


def frequency_to_channel(frequency: int) -> int:
    if frequency == 2484:
        return 14
    if 2412 <= frequency <= 2472:
        return (frequency - 2407) // 5
    if 5000 <= frequency <= 5895:
        return (frequency - 5000) // 5
    if 5955 <= frequency <= 7115:
        return (frequency - 5950) // 5
    return 0


def _monitor_security(privacy: str, rsn: str, akm: str) -> str:
    akm_values = {value.strip() for value in re.split(r"[,;]", akm) if value.strip()}
    if "18" in akm_values:
        return "Enhanced Open"
    if "8" in akm_values or "9" in akm_values:
        return "WPA2/WPA3" if akm_values.intersection({"2", "6"}) else "WPA3"
    if rsn.strip():
        return "WPA2"
    if privacy.strip().lower() in {"1", "true", "yes", "set"}:
        return "WEP"
    return "Open"


def _normalize_nmcli_security(value: str) -> str:
    cleaned = " ".join(value.replace("--", "").split())
    if not cleaned:
        return "Open"
    cleaned = cleaned.replace("WPA1", "WPA")
    tokens = set(cleaned.split())
    if "WPA2" in tokens and "WPA3" in tokens:
        return "WPA2/WPA3"
    if "WPA" in tokens and "WPA2" in tokens:
        return "WPA/WPA2"
    return cleaned


def _decode_tshark_ssid(value: str) -> str:
    # The wlan.ssid byte field is printed as hex by TShark's fields output.
    first = value.split(",", 1)[0]
    if first in {"<none>", "<MISSING>"}:
        return ""
    try:
        data = bytes.fromhex(first)
    except ValueError:
        return first
    return data.decode("utf-8", errors="replace").strip("\x00")


def _first_int(value: str, default: int = 0) -> int:
    match = re.search(r"-?\d+", value)
    return int(match.group(0)) if match else default


def _to_int(value: object, default: int = 0) -> int:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def _to_float(value: object, default: float = 0.0) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default
