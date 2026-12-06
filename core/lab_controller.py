"""Authenticated, allowlisted control of the user's demonstration access point."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import math
from pathlib import Path
import shlex
import shutil
import string
import subprocess
import time
from typing import Callable, Iterable

from .configuration import LabNetworkConfig, SshControllerConfig
from .models import DeviceStatus, LabOperationResult, WiFiNetwork


class LabControllerError(RuntimeError):
    """A safe, user-facing failure from the lab controller."""


class RestoreRequired(LabControllerError):
    """A device might still be disconnected after an unsuccessful rollback."""


CommandRunner = Callable[..., subprocess.CompletedProcess]


@dataclass(frozen=True, slots=True)
class _CommandOutput:
    stdout: str
    stderr: str


class LabController:
    """
    Run preconfigured commands only on an authenticated lab access point.

    Local SSID/BSSID matching is the first guard. Every status-changing action
    additionally connects with strict SSH host-key checking and requires an exact
    verification response from the access point before it proceeds.
    """

    _ALLOWED_FIELDS = {"device_mac", "device_name", "ssid", "bssid"}

    def __init__(
        self,
        lab_network: LabNetworkConfig,
        settings: SshControllerConfig,
        *,
        runner: CommandRunner = subprocess.run,
        sleep: Callable[[float], None] = time.sleep,
        command_exists: Callable[[str], str | None] = shutil.which,
        logger: logging.Logger | None = None,
    ) -> None:
        self.lab_network = lab_network
        self.settings = settings
        self._runner = runner
        self._sleep = sleep
        self._command_exists = command_exists
        self._logger = logger or logging.getLogger(__name__)
        if settings.enabled:
            self._validate_runtime_configuration()

    @property
    def enabled(self) -> bool:
        return self.settings.enabled

    @property
    def availability_explanation(self) -> str:
        if not self.settings.enabled:
            return "Demonstration controls are disabled in config.json."
        if not self.lab_network.is_identified or not self.lab_network.device_mac:
            return "The authorized lab BSSID and test-device MAC are not configured."
        if not self._command_exists("ssh"):
            return "The OpenSSH client is not installed."
        if self.settings.identity_file and not Path(self.settings.identity_file).is_file():
            return "The configured SSH identity file does not exist."
        if not Path(self.settings.known_hosts_file).is_file():
            return "The configured SSH known-hosts file does not exist."
        return ""

    @property
    def is_available(self) -> bool:
        return not self.availability_explanation

    def get_device_status(self, selected_network: WiFiNetwork) -> LabOperationResult:
        self._require_selected_lab_network(selected_network)
        self._require_available()
        self._verify_access_point()
        status = self._read_status()
        return LabOperationResult(
            success=True,
            message=f"{self.lab_network.device_name} is {status.value.lower()}.",
            device_status=status,
        )

    def disconnect(self, selected_network: WiFiNetwork) -> LabOperationResult:
        self._require_selected_lab_network(selected_network)
        self._require_available()
        self._verify_access_point()
        before = self._read_status()
        if before is not DeviceStatus.CONNECTED:
            raise LabControllerError(
                f"{self.lab_network.device_name} is not currently connected to the lab access point."
            )

        self._logger.info("Starting authorized temporary disconnect")
        try:
            self._run_sequence(self.settings.disconnect_commands, "disconnect")
            self._sleep(self.settings.settle_seconds)
            if not self._wait_for_status(DeviceStatus.DISCONNECTED):
                raise LabControllerError(
                    "The access point did not confirm that the test device disconnected."
                )
        except Exception as exc:
            if not self._best_effort_restore():
                raise RestoreRequired(
                    "The demonstration failed and the automatic rollback could not be sent. "
                    "Check the lab access point and use Restore."
                ) from exc
            if isinstance(exc, LabControllerError):
                raise LabControllerError(f"{exc} A restoration command was sent.") from exc
            raise

        self._logger.info("Authorized test device disconnected")
        return LabOperationResult(
            success=True,
            message=f"{self.lab_network.device_name} disconnected temporarily.",
            device_status=DeviceStatus.DISCONNECTED,
        )

    def restore(self, selected_network: WiFiNetwork) -> LabOperationResult:
        self._require_selected_lab_network(selected_network)
        self._require_available()
        self._verify_access_point()
        self._logger.info("Restoring authorized test device")
        self._run_sequence(self.settings.restore_commands, "restore")
        self._sleep(self.settings.settle_seconds)
        if not self._wait_for_status(DeviceStatus.CONNECTED):
            raise LabControllerError(
                "The restore command completed, but the access point has not yet confirmed "
                "that the test device reconnected. Use Restore again after the device joins."
            )
        self._logger.info("Authorized test device restored")
        return LabOperationResult(
            success=True,
            message=f"{self.lab_network.device_name} access restored.",
            device_status=DeviceStatus.CONNECTED,
        )

    def _validate_runtime_configuration(self) -> None:
        if not self.lab_network.is_identified:
            raise LabControllerError(
                "An enabled controller requires the exact lab SSID and BSSID."
            )
        if not self.lab_network.device_mac:
            raise LabControllerError(
                "An enabled controller requires the test device's MAC address."
            )
        for sequence in (
            self.settings.verification_commands,
            self.settings.status_commands,
            self.settings.disconnect_commands,
            self.settings.restore_commands,
        ):
            for command in sequence:
                self._validate_placeholders(command)

    def _require_selected_lab_network(self, selected_network: WiFiNetwork) -> None:
        if not self.lab_network.matches(selected_network):
            raise LabControllerError(
                "The selected access point is not the exact configured lab network."
            )

    def _require_available(self) -> None:
        explanation = self.availability_explanation
        if explanation:
            raise LabControllerError(explanation)

    def _verify_access_point(self) -> None:
        outputs = self._run_sequence(
            self.settings.verification_commands, "verify access point"
        )
        actual = outputs[-1].stdout.strip() if outputs else ""
        if actual != self.settings.expected_verification_output:
            self._logger.warning("Access-point verification response did not match")
            raise LabControllerError(
                "Access-point authorization verification failed; no control command was run."
            )

    def _read_status(self) -> DeviceStatus:
        outputs = self._run_sequence(self.settings.status_commands, "check device")
        response = outputs[-1].stdout if outputs else ""
        connected = self.settings.connected_marker in response
        disconnected = self.settings.disconnected_marker in response
        if connected == disconnected:
            raise LabControllerError(
                "The access point returned an unrecognized test-device status."
            )
        return DeviceStatus.CONNECTED if connected else DeviceStatus.DISCONNECTED

    def _best_effort_restore(self) -> bool:
        try:
            self._run_sequence(self.settings.restore_commands, "fail-safe restore")
            self._logger.warning("Fail-safe restoration command sent")
            return True
        except Exception:
            self._logger.exception("Fail-safe restoration command failed")
            return False

    def _wait_for_status(self, expected: DeviceStatus) -> bool:
        interval = self.settings.poll_interval_seconds
        attempts = max(
            1,
            math.floor(self.settings.confirmation_timeout_seconds / interval) + 1,
        )
        for attempt in range(attempts):
            if self._read_status() is expected:
                return True
            if attempt + 1 < attempts:
                self._sleep(interval)
        return False

    def _run_sequence(
        self, commands: Iterable[tuple[str, ...]], action: str
    ) -> list[_CommandOutput]:
        outputs: list[_CommandOutput] = []
        for command in commands:
            expanded = self._expand_command(command)
            ssh_command = self._ssh_command(expanded)
            try:
                result = self._runner(
                    ssh_command,
                    capture_output=True,
                    text=True,
                    timeout=self.settings.command_timeout_seconds,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise LabControllerError(
                    f"The access point timed out while trying to {action}."
                ) from exc
            except OSError as exc:
                raise LabControllerError(f"Could not start SSH: {exc}") from exc
            if result.returncode != 0:
                detail = self._safe_remote_error(result.stderr)
                raise LabControllerError(f"Could not {action}: {detail}")
            outputs.append(_CommandOutput(result.stdout, result.stderr))
        return outputs

    def _ssh_command(self, remote_tokens: tuple[str, ...]) -> list[str]:
        command = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "PasswordAuthentication=no",
            "-o",
            "KbdInteractiveAuthentication=no",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            f"UserKnownHostsFile={self.settings.known_hosts_file}",
            "-o",
            f"ConnectTimeout={self.settings.connect_timeout_seconds}",
            "-p",
            str(self.settings.port),
        ]
        if self.settings.identity_file:
            command.extend(
                ["-o", "IdentitiesOnly=yes", "-i", self.settings.identity_file]
            )
        command.extend(
            [
                f"{self.settings.username}@{self.settings.host}",
                shlex.join(remote_tokens),
            ]
        )
        return command

    def _expand_command(self, command: tuple[str, ...]) -> tuple[str, ...]:
        values = {
            "device_mac": self.lab_network.device_mac,
            "device_name": self.lab_network.device_name,
            "ssid": self.lab_network.ssid,
            "bssid": self.lab_network.bssid,
        }
        return tuple(token.format_map(values) for token in command)

    def _validate_placeholders(self, command: tuple[str, ...]) -> None:
        formatter = string.Formatter()
        for token in command:
            try:
                parsed = formatter.parse(token)
                for _, field_name, format_spec, conversion in parsed:
                    if field_name is None:
                        continue
                    if (
                        field_name not in self._ALLOWED_FIELDS
                        or format_spec
                        or conversion
                    ):
                        raise LabControllerError(
                            f"Unsupported command placeholder '{{{field_name}}}'."
                        )
            except ValueError as exc:
                raise LabControllerError(
                    "A controller command contains invalid placeholder braces."
                ) from exc

    @staticmethod
    def _safe_remote_error(stderr: str) -> str:
        lines = [line.strip() for line in stderr.splitlines() if line.strip()]
        return lines[-1][:300] if lines else "the remote command returned an error"
