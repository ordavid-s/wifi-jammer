"""Load and validate WiFi Lab's JSON configuration."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
from typing import Any

from .models import WiFiNetwork, normalize_bssid, normalize_mac


class ConfigurationError(ValueError):
    """Raised when config.json is missing a required or safe value."""


def _integer(
    source: dict[str, Any], name: str, default: int, minimum: int, maximum: int
) -> int:
    value = source.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigurationError(f"'{name}' must be an integer.")
    if not minimum <= value <= maximum:
        raise ConfigurationError(
            f"'{name}' must be between {minimum} and {maximum}."
        )
    return value


def _number(
    source: dict[str, Any], name: str, default: float, minimum: float, maximum: float
) -> float:
    value = source.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigurationError(f"'{name}' must be a number.")
    value = float(value)
    if not minimum <= value <= maximum:
        raise ConfigurationError(
            f"'{name}' must be between {minimum} and {maximum}."
        )
    return value


def _string(source: dict[str, Any], name: str, default: str = "") -> str:
    value = source.get(name, default)
    if not isinstance(value, str):
        raise ConfigurationError(f"'{name}' must be a string.")
    return value.strip()


def _command_sequence(value: Any, name: str) -> tuple[tuple[str, ...], ...]:
    if not isinstance(value, list) or not value:
        raise ConfigurationError(f"'{name}' must be a non-empty list of commands.")

    # One token list is accepted as shorthand for a one-command sequence.
    if all(isinstance(token, str) for token in value):
        value = [value]

    commands: list[tuple[str, ...]] = []
    for command in value:
        if (
            not isinstance(command, list)
            or not command
            or not all(isinstance(token, str) and token for token in command)
        ):
            raise ConfigurationError(
                f"Every entry in '{name}' must be a non-empty list of string tokens."
            )
        commands.append(tuple(command))
    return tuple(commands)


@dataclass(frozen=True, slots=True)
class LabNetworkConfig:
    ssid: str
    bssid: str
    device_name: str
    device_mac: str

    @property
    def is_identified(self) -> bool:
        return bool(self.ssid and self.bssid)

    def matches(self, network: WiFiNetwork) -> bool:
        return (
            self.is_identified
            and network.bssid == self.bssid
            and network.ssid == self.ssid
        )


@dataclass(frozen=True, slots=True)
class SshControllerConfig:
    backend: str = "disabled"
    host: str = ""
    port: int = 22
    username: str = ""
    identity_file: str = ""
    known_hosts_file: str = ""
    connect_timeout_seconds: int = 5
    command_timeout_seconds: int = 8
    verification_commands: tuple[tuple[str, ...], ...] = field(default_factory=tuple)
    expected_verification_output: str = ""
    status_commands: tuple[tuple[str, ...], ...] = field(default_factory=tuple)
    connected_marker: str = ""
    disconnected_marker: str = ""
    disconnect_commands: tuple[tuple[str, ...], ...] = field(default_factory=tuple)
    restore_commands: tuple[tuple[str, ...], ...] = field(default_factory=tuple)
    settle_seconds: float = 1.0
    confirmation_timeout_seconds: float = 8.0
    poll_interval_seconds: float = 0.75

    @property
    def enabled(self) -> bool:
        return self.backend == "ssh"


@dataclass(frozen=True, slots=True)
class AppConfig:
    application_name: str
    window_width: int
    window_height: int
    preferred_monitor_interface: str
    preferred_monitor_backend: str
    scan_timeout_seconds: int
    demonstration_duration_seconds: int
    lab_network: LabNetworkConfig
    controller: SshControllerConfig
    theme: str = "dark"


_HOST_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.:-]{0,251}[A-Za-z0-9])?$")
_USER_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def _parse_lab_network(data: dict[str, Any]) -> LabNetworkConfig:
    bssid_value = _string(data, "bssid")
    device_mac_value = _string(data, "device_mac")
    bssid = normalize_bssid(bssid_value) if bssid_value else ""
    device_mac = normalize_mac(device_mac_value) if device_mac_value else ""
    if bssid_value and not bssid:
        raise ConfigurationError("'lab_network.bssid' is not a valid BSSID.")
    if device_mac_value and not device_mac:
        raise ConfigurationError("'lab_network.device_mac' is not a valid MAC address.")
    return LabNetworkConfig(
        ssid=_string(data, "ssid"),
        bssid=bssid,
        device_name=_string(data, "device_name", "Test device") or "Test device",
        device_mac=device_mac,
    )


def _parse_controller(data: dict[str, Any]) -> SshControllerConfig:
    backend = _string(data, "backend", "disabled").lower()
    if backend not in {"disabled", "ssh"}:
        raise ConfigurationError("'controller.backend' must be 'disabled' or 'ssh'.")
    if backend == "disabled":
        return SshControllerConfig()

    host = _string(data, "host")
    username = _string(data, "username")
    if not _HOST_PATTERN.fullmatch(host) or host.startswith("-"):
        raise ConfigurationError("'controller.host' is not a valid host or IP address.")
    if not _USER_PATTERN.fullmatch(username):
        raise ConfigurationError("'controller.username' is not a valid SSH username.")

    identity_file = os.path.expandvars(os.path.expanduser(_string(data, "identity_file")))
    known_hosts_file = os.path.expandvars(
        os.path.expanduser(_string(data, "known_hosts_file"))
    )
    if not known_hosts_file:
        raise ConfigurationError(
            "'controller.known_hosts_file' is required so host-key checking stays enabled."
        )

    expected_output = _string(data, "expected_verification_output")
    if not expected_output:
        raise ConfigurationError(
            "'controller.expected_verification_output' must be a non-empty lab identity marker."
        )

    connected_marker = _string(data, "connected_marker")
    disconnected_marker = _string(data, "disconnected_marker")
    if not connected_marker or not disconnected_marker:
        raise ConfigurationError(
            "Both 'connected_marker' and 'disconnected_marker' are required."
        )
    if (
        connected_marker == disconnected_marker
        or connected_marker in disconnected_marker
        or disconnected_marker in connected_marker
    ):
        raise ConfigurationError(
            "Connection status markers must be distinct and must not contain each other."
        )

    return SshControllerConfig(
        backend="ssh",
        host=host,
        port=_integer(data, "port", 22, 1, 65535),
        username=username,
        identity_file=identity_file,
        known_hosts_file=known_hosts_file,
        connect_timeout_seconds=_integer(
            data, "connect_timeout_seconds", 5, 1, 30
        ),
        command_timeout_seconds=_integer(
            data, "command_timeout_seconds", 8, 1, 60
        ),
        verification_commands=_command_sequence(
            data.get("verification_commands"), "controller.verification_commands"
        ),
        expected_verification_output=expected_output,
        status_commands=_command_sequence(
            data.get("status_commands"), "controller.status_commands"
        ),
        connected_marker=connected_marker,
        disconnected_marker=disconnected_marker,
        disconnect_commands=_command_sequence(
            data.get("disconnect_commands"), "controller.disconnect_commands"
        ),
        restore_commands=_command_sequence(
            data.get("restore_commands"), "controller.restore_commands"
        ),
        settle_seconds=_number(data, "settle_seconds", 1.0, 0.0, 10.0),
        confirmation_timeout_seconds=_number(
            data, "confirmation_timeout_seconds", 8.0, 0.0, 30.0
        ),
        poll_interval_seconds=_number(
            data, "poll_interval_seconds", 0.75, 0.1, 5.0
        ),
    )


def load_config(path: str | Path) -> AppConfig:
    config_path = Path(path)
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigurationError(f"Configuration file not found: {config_path}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigurationError(
            f"Invalid JSON in {config_path.name} at line {exc.lineno}: {exc.msg}"
        ) from exc
    except OSError as exc:
        raise ConfigurationError(f"Could not read {config_path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigurationError("The configuration root must be a JSON object.")
    lab_data = raw.get("lab_network", {})
    controller_data = raw.get("controller", {})
    if not isinstance(lab_data, dict) or not isinstance(controller_data, dict):
        raise ConfigurationError("'lab_network' and 'controller' must be JSON objects.")

    monitor_backend = _string(
        raw, "preferred_monitor_backend", "auto"
    ).lower()
    if monitor_backend not in {"auto", "airodump-ng", "tshark"}:
        raise ConfigurationError(
            "'preferred_monitor_backend' must be 'auto', 'airodump-ng', or 'tshark'."
        )

    return AppConfig(
        application_name=_string(raw, "application_name", "WiFi Lab") or "WiFi Lab",
        window_width=_integer(raw, "window_width", 800, 680, 1920),
        window_height=_integer(raw, "window_height", 720, 600, 1200),
        preferred_monitor_interface=_string(
            raw, "preferred_monitor_interface", "wlan0mon"
        ),
        preferred_monitor_backend=monitor_backend,
        scan_timeout_seconds=_integer(raw, "scan_timeout_seconds", 15, 3, 120),
        demonstration_duration_seconds=_integer(
            raw, "demonstration_duration_seconds", 10, 3, 300
        ),
        lab_network=_parse_lab_network(lab_data),
        controller=_parse_controller(controller_data),
        theme=_string(raw, "theme", "dark").lower(),
    )
