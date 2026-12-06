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

# Linux wireless link types used by existing monitor interfaces.
_MONITOR_LINK_TYPES = {801, 802, 803}


class AdapterManager:
    """Find an existing Wi-Fi interface and a compatible read-only scanner."""

    def __init__(
        self,
        preferred_interface: str = "wlan0mon",
        preferred_monitor_backend: str = "auto",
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

    def detect(self, *, monitor_only: bool = False) -> AdapterInfo:
        interfaces = {row[0]: row for row in self._from_sysfs()}
        interfaces.update((row[0], row) for row in self._from_iw())
        visible = [
            row for row in interfaces.values() if not monitor_only or row[1] == "monitor"
        ]
        if not visible:
            return AdapterInfo(
                name="",
                mode="unknown",
                enabled=False,
                explanation=(
                    "No monitor-mode Wi-Fi interface found. Scan again once a monitor adapter is ready."
                    if monitor_only
                    else "No wireless interface was reported by Linux."
                ),
            )

        enabled_interfaces = {name: self._is_enabled(name) for name in interfaces}
        # Use all visible interfaces here, even when detection is monitor-only.
        # A channel-hopping survey could retune an active sibling on the same radio.
        active_peer_phys = [
            phy for name, mode, phy, _ in interfaces.values()
            if mode != "monitor" and enabled_interfaces[name]
        ]
        candidates: list[AdapterInfo] = []
        for name, mode, phy, iw_mac in visible:
            enabled = enabled_interfaces[name]
            shared_radio = mode == "monitor" and any(
                not phy or not peer_phy or peer_phy == phy for peer_phy in active_peer_phys
            )
            backends = self._choose_backends(mode, shared_radio) if enabled else []
            backend = backends[0] if backends else ""
            if not enabled:
                explanation = f"{name} exists but is down. Enable it before scanning."
            elif backend:
                explanation = self._backend_explanation(name, mode, backend)
            elif mode == "monitor":
                if shared_radio:
                    explanation = (
                        f"{name} shares its radio with another active interface. "
                        "Install tshark for a current-channel scan."
                    )
                else:
                    explanation = (
                        f"{name} is in monitor mode. Install tshark or make airodump-ng available."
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
                    fallback_backend=backends[1] if len(backends) > 1 else "",
                )
            )

        # Scan an existing monitor interface first. The preferred name breaks ties
        # between interfaces in the same mode.
        usable = [item for item in candidates if item.can_scan]
        if usable:
            return min(
                usable,
                key=lambda item: (
                    item.mode != "monitor", item.name != self.preferred_interface
                ),
            )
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
            try:
                link_type = int((path / "type").read_text().strip())
            except (OSError, ValueError):
                link_type = 0
            monitor = link_type in _MONITOR_LINK_TYPES
            phy_link = path / "phy80211"
            if monitor or (path / "wireless").exists() or phy_link.exists():
                phy = phy_link.resolve().name if phy_link.is_symlink() else ""
                mode = "monitor" if monitor else "unknown"
                interfaces.append((path.name, mode, phy, self._read_mac(path.name)))
        return interfaces

    def _is_enabled(self, name: str) -> bool:
        try:
            flags = (self._sys_class_net / name / "flags").read_text().strip()
            return bool(int(flags, 16) & 1)  # IFF_UP, even without carrier.
        except (OSError, ValueError):
            pass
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

    def _choose_backends(self, mode: str, shared_radio: bool) -> list[str]:
        if mode == "monitor":
            if shared_radio or self.preferred_monitor_backend == "tshark":
                choices = ("tshark",)
            else:
                choices = ("airodump-ng", "tshark")
        elif mode in {"managed", "unknown"}:
            choices = ("nmcli", "iw")
        else:
            return []
        return [name for name in choices if self._command_exists(name)]

    @staticmethod
    def _backend_explanation(name: str, mode: str, backend: str) -> str:
        if mode == "monitor":
            if backend == "tshark":
                return f"{name} is ready for passive discovery on its current channel."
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
