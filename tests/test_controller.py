from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
import subprocess

import pytest

from core.configuration import LabNetworkConfig, SshControllerConfig
from core.lab_controller import LabController, LabControllerError, RestoreRequired
from core.models import DeviceStatus, WiFiNetwork


def completed(stdout: str = "", stderr: str = "", code: int = 0):
    return subprocess.CompletedProcess([], code, stdout=stdout, stderr=stderr)


def build_controller(
    tmp_path: Path,
    responses: Iterable[subprocess.CompletedProcess[str]],
):
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text("router ssh-ed25519 test-key\n", encoding="utf-8")
    settings = SshControllerConfig(
        backend="ssh",
        host="192.168.50.1",
        port=22,
        username="wifi-lab",
        identity_file="",
        known_hosts_file=str(known_hosts),
        connect_timeout_seconds=3,
        command_timeout_seconds=4,
        verification_commands=(("labctl", "verify"),),
        expected_verification_output="authorized-lab-v1",
        status_commands=(("labctl", "status", "{device_mac}"),),
        connected_marker="STATE=CONNECTED",
        disconnected_marker="STATE=DISCONNECTED",
        disconnect_commands=(("labctl", "disconnect", "{device_mac}"),),
        restore_commands=(("labctl", "restore", "{device_mac}"),),
        settle_seconds=0,
        confirmation_timeout_seconds=0,
        poll_interval_seconds=0.1,
    )
    lab = LabNetworkConfig(
        ssid="WiFi-Lab",
        bssid="02:11:22:33:44:55",
        device_name="Demo phone",
        device_mac="02:AA:BB:CC:DD:EE",
    )
    queued = list(responses)
    calls: list[list[str]] = []

    def runner(command: list[str], **_: object):
        calls.append(command)
        if not queued:
            raise AssertionError("Unexpected SSH command")
        return queued.pop(0)

    controller = LabController(
        lab,
        settings,
        runner=runner,
        sleep=lambda _: None,
        command_exists=lambda _: "/usr/bin/ssh",
    )
    return controller, calls


def selected_lab_network() -> WiFiNetwork:
    return WiFiNetwork(
        "WiFi-Lab", "02:11:22:33:44:55", 6, 90, "WPA2", 1.0
    )


def test_status_requires_router_verification_and_strict_host_key(tmp_path: Path) -> None:
    controller, calls = build_controller(
        tmp_path,
        [completed("authorized-lab-v1\n"), completed("STATE=CONNECTED\n")],
    )

    result = controller.get_device_status(selected_lab_network())

    assert result.device_status is DeviceStatus.CONNECTED
    assert len(calls) == 2
    assert "StrictHostKeyChecking=yes" in calls[0]
    assert "PasswordAuthentication=no" in calls[0]


def test_disconnect_is_limited_to_exact_selected_bssid(tmp_path: Path) -> None:
    controller, calls = build_controller(tmp_path, [])
    other = WiFiNetwork(
        "WiFi-Lab", "02:11:22:33:44:66", 6, 90, "WPA2", 1.0
    )

    with pytest.raises(LabControllerError, match="not the exact"):
        controller.disconnect(other)

    assert calls == []


def test_disconnect_checks_status_and_confirms_result(tmp_path: Path) -> None:
    controller, calls = build_controller(
        tmp_path,
        [
            completed("authorized-lab-v1\n"),
            completed("STATE=CONNECTED\n"),
            completed(),
            completed("STATE=DISCONNECTED\n"),
        ],
    )

    result = controller.disconnect(selected_lab_network())

    assert result.device_status is DeviceStatus.DISCONNECTED
    assert len(calls) == 4
    assert "02:AA:BB:CC:DD:EE" in calls[2][-1]


def test_failed_confirmation_sends_fail_safe_restore(tmp_path: Path) -> None:
    controller, calls = build_controller(
        tmp_path,
        [
            completed("authorized-lab-v1\n"),
            completed("STATE=CONNECTED\n"),
            completed(),
            completed("STATE=CONNECTED\n"),
            completed(),
        ],
    )

    with pytest.raises(LabControllerError, match="restoration command was sent"):
        controller.disconnect(selected_lab_network())

    assert len(calls) == 5
    assert "restore" in calls[-1][-1]


def test_wrong_router_identity_prevents_control_command(tmp_path: Path) -> None:
    controller, calls = build_controller(
        tmp_path,
        [completed("some-other-router\n")],
    )

    with pytest.raises(LabControllerError, match="verification failed"):
        controller.disconnect(selected_lab_network())

    assert len(calls) == 1


def test_failed_rollback_requires_manual_restore(tmp_path: Path) -> None:
    controller, calls = build_controller(
        tmp_path,
        [
            completed("authorized-lab-v1\n"),
            completed("STATE=CONNECTED\n"),
            completed(stderr="Disconnect result unknown", code=1),
            completed(stderr="Connection lost", code=1),
        ],
    )

    with pytest.raises(RestoreRequired):
        controller.disconnect(selected_lab_network())

    assert "restore" in calls[-1][-1]


def test_restore_confirms_reconnection(tmp_path: Path) -> None:
    controller, calls = build_controller(
        tmp_path,
        [
            completed("authorized-lab-v1\n"),
            completed(),
            completed("STATE=CONNECTED\n"),
        ],
    )

    result = controller.restore(selected_lab_network())

    assert result.device_status is DeviceStatus.CONNECTED
    assert len(calls) == 3

