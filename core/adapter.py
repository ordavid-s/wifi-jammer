"""Wireless adapter discovery without changing interface state or mode."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import re
import shutil
import subprocess
from typing import Callable

from .models import AdapterInfo


CommandRunner = Callable[..., subprocess.CompletedProcess]


class AdapterManager:
    """Find an existing Wi-Fi interface and a compatible read-only scanner."""

    def __init__(
        self,
        preferred_interface: str = "wlan0mon",
        preferred_monitor_backend: str = "airodump-ng",
        *,
        runner: CommandRunner = subprocess.run,
        command_exists: Callable[[str], str | None] = shutil.which,
        sys_class_net: Path = Path("/sys/class/net"),
        logger: logging.Logger | None = None,
    ) -> None:
        self.preferred_interface = preferred_interface
        self.preferred_monitor_backend = preferred_monitor_backend
        self._runner = runner
        self._command_exists = command_exists
        self._sys_class_net = sys_class_net
        self._logger = logger or logging.getLogger(__name__)

    def detect(self) -> AdapterInfo:
        interfaces = self._from_iw()
        if not interfaces:
            interfaces = self._from_sysfs()
        if not interfaces:
            return AdapterInfo(
                name="",
                mode="unknown",
                enabled=False,
                explanation="No wireless interface was reported by Linux.",
            )

        candidates: list[AdapterInfo] = []
        for name, mode, phy, iw_mac in interfaces:
            enabled = self._is_enabled(name)
            backend = self._choose_backend(mode) if enabled else ""
            if not enabled:
                explanation = f"{name} exists but is down. Enable it before scanning."
            elif backend:
                explanation = self._backend_explanation(name, mode, backend)
            elif mode == "monitor":
                explanation = (
                    f"{name} is in monitor mode, but neither tshark nor "
                    "airodump-ng is installed or available."
                )
            else:
                explanation = (
                    f"{name} is available, but no supported scanner (nmcli or iw) "
                    "was found."
                )
            candidates.append(
                AdapterInfo(
                    name=name,
                    mode=mode,
                    enabled=enabled,
                    scan_backend=backend,
                    mac_address=iw_mac or self._read_mac(name),
                    phy=phy,
                    explanation=explanation,
                )
            )

        # Prefer the explicitly configured adapter when usable; otherwise keep the
        # application functional by choosing any other usable Wi-Fi interface.
        usable = [item for item in candidates if item.can_scan]
        for item in usable:
            if item.name == self.preferred_interface:
                return item
        if usable:
            managed = next((item for item in usable if item.mode == "managed"), None)
            return managed or usable[0]
        preferred = next(
            (item for item in candidates if item.name == self.preferred_interface), None
        )
        return preferred or candidates[0]

    def _from_iw(self) -> list[tuple[str, str, str, str]]:
        if not self._command_exists("iw"):
            return []
        try:
            result = self._runner(
                ["iw", "dev"],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            self._logger.debug("Could not query iw: %s", exc)
            return []
        if result.returncode != 0:
            self._logger.debug("iw dev failed: %s", result.stderr.strip())
            return []
        return parse_iw_interfaces(result.stdout)

    def _from_sysfs(self) -> list[tuple[str, str, str, str]]:
        try:
            paths = sorted(self._sys_class_net.iterdir(), key=lambda path: path.name)
        except OSError as exc:
            self._logger.debug("Could not inspect sysfs adapters: %s", exc)
            return []
        interfaces: list[tuple[str, str, str, str]] = []
        for path in paths:
            if (path / "wireless").exists() or (path / "phy80211").exists():
                interfaces.append((path.name, "unknown", "", self._read_mac(path.name)))
        return interfaces

    def _is_enabled(self, name: str) -> bool:
        if self._command_exists("ip"):
            try:
                result = self._runner(
                    ["ip", "-json", "link", "show", "dev", name],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                if result.returncode == 0:
                    data = json.loads(result.stdout)
                    if data:
                        flags = {str(flag).upper() for flag in data[0].get("flags", [])}
                        return "UP" in flags
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                self._logger.debug("Could not inspect link state for %s: %s", name, exc)
        try:
            state = (self._sys_class_net / name / "operstate").read_text().strip()
            return state.lower() not in {"down", "notpresent", "lowerlayerdown"}
        except OSError:
            return False

    def _read_mac(self, name: str) -> str:
        try:
            return (self._sys_class_net / name / "address").read_text().strip().upper()
        except OSError:
            return ""

    def _choose_backend(self, mode: str) -> str:
        if mode == "monitor":
            preferred = self.preferred_monitor_backend
            fallback = "tshark" if preferred == "airodump-ng" else "airodump-ng"
            if self._command_exists(preferred):
                return preferred
            if self._command_exists(fallback):
                return fallback
            return ""
        if self._command_exists("nmcli"):
            return "nmcli"
        if self._command_exists("iw"):
            return "iw"
        return ""

    @staticmethod
    def _backend_explanation(name: str, mode: str, backend: str) -> str:
        if mode == "monitor":
            return f"{name} is ready for passive discovery with {backend}."
        return f"{name} is ready for Wi-Fi discovery with {backend}."


def parse_iw_interfaces(output: str) -> list[tuple[str, str, str, str]]:
    """Parse ``iw dev`` output into name/mode/phy/MAC tuples."""

    interfaces: list[dict[str, str]] = []
    current_phy = ""
    current: dict[str, str] | None = None
    for raw_line in output.splitlines():
        line = raw_line.strip()
        phy_match = re.fullmatch(r"phy#(\d+)", line)
        if phy_match:
            current_phy = f"phy{phy_match.group(1)}"
            continue
        if line.startswith("Interface "):
            if current:
                interfaces.append(current)
            current = {
                "name": line.split(maxsplit=1)[1],
                "mode": "unknown",
                "phy": current_phy,
                "mac": "",
            }
            continue
        if current is None:
            continue
        if line.startswith("type "):
            current["mode"] = line.split(maxsplit=1)[1].lower()
        elif line.startswith("addr "):
            current["mac"] = line.split(maxsplit=1)[1].upper()
    if current:
        interfaces.append(current)
    return [
        (item["name"], item["mode"], item["phy"], item["mac"])
        for item in interfaces
    ]
