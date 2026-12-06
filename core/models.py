"""Shared, GUI-independent data models used by WiFi Lab."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
import time


_BSSID_PATTERN = re.compile(r"^(?:[0-9A-F]{2}:){5}[0-9A-F]{2}$")


def normalize_bssid(value: str) -> str:
    """Return a canonical upper-case BSSID, or an empty string if invalid."""

    normalized = value.strip().replace("-", ":").upper()
    return normalized if _BSSID_PATTERN.fullmatch(normalized) else ""


def normalize_mac(value: str) -> str:
    """MAC addresses and BSSIDs use the same canonical representation."""

    return normalize_bssid(value)


class ApplicationState(str, Enum):
    STARTING = "starting"
    READY = "ready"
    SCANNING = "scanning"
    NETWORKS_FOUND = "networks_found"
    LAB_NETWORK_SELECTED = "lab_network_selected"
    DEMONSTRATION_RUNNING = "demonstration_running"
    ERROR = "error"


class DeviceStatus(str, Enum):
    CONNECTED = "Connected"
    DISCONNECTED = "Disconnected"
    CHECKING = "Checking…"
    UNKNOWN = "Unknown"


@dataclass(frozen=True, slots=True)
class AdapterInfo:
    name: str
    mode: str
    enabled: bool
    scan_backend: str = ""
    mac_address: str = ""
    phy: str = ""
    explanation: str = ""
    fallback_backend: str = ""

    @property
    def can_scan(self) -> bool:
        return self.enabled and bool(self.scan_backend)

    @property
    def status_title(self) -> str:
        if self.can_scan:
            return "Adapter ready"
        if self.name:
            return "Adapter unavailable"
        return "No adapter detected"


@dataclass(frozen=True, slots=True)
class WiFiNetwork:
    ssid: str
    bssid: str
    channel: int
    signal_strength: int
    security: str
    last_seen: float
    signal_dbm: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "ssid", self.ssid.strip())
        object.__setattr__(self, "bssid", normalize_bssid(self.bssid))
        object.__setattr__(self, "channel", max(0, int(self.channel)))
        object.__setattr__(
            self, "signal_strength", max(0, min(100, int(self.signal_strength)))
        )
        object.__setattr__(self, "security", self.security.strip() or "Unknown")

    @property
    def display_ssid(self) -> str:
        return self.ssid or "Hidden network"

    @property
    def signal_label(self) -> str:
        if self.signal_strength >= 75:
            return "Strong"
        if self.signal_strength >= 45:
            return "Good"
        if self.signal_strength >= 20:
            return "Fair"
        return "Weak"

    @property
    def signal_bars(self) -> str:
        if self.signal_strength >= 75:
            return "▂▄▆█"
        if self.signal_strength >= 50:
            return "▂▄▆"
        if self.signal_strength >= 25:
            return "▂▄"
        return "▂"

    @classmethod
    def now(
        cls,
        *,
        ssid: str,
        bssid: str,
        channel: int,
        signal_strength: int,
        security: str,
        signal_dbm: int | None = None,
    ) -> "WiFiNetwork":
        return cls(
            ssid=ssid,
            bssid=bssid,
            channel=channel,
            signal_strength=signal_strength,
            security=security,
            last_seen=time.time(),
            signal_dbm=signal_dbm,
        )


@dataclass(frozen=True, slots=True)
class LabOperationResult:
    success: bool
    message: str
    device_status: DeviceStatus

