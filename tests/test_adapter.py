from pathlib import Path
import subprocess

from core.adapter import AdapterManager


def _interface(sysfs: Path, name: str, link_type: int, phy: str) -> None:
    interface = sysfs / name
    interface.mkdir()
    (interface / "type").write_text(str(link_type))
    (interface / "flags").write_text("0x1")
    (interface / "phy80211").symlink_to(sysfs.parent / phy)


def _command_exists(name: str) -> str | None:
    return name if name in {"iw", "nmcli", "tshark", "airodump-ng"} else None


def test_prefers_sysfs_monitor_even_when_iw_only_lists_the_managed_adapter(tmp_path):
    sysfs = tmp_path / "net"
    sysfs.mkdir()
    _interface(sysfs, "wlan0", 1, "phy0")
    _interface(sysfs, "survey0", 803, "phy1")

    def runner(command, **kwargs):
        assert command == ["iw", "dev"]
        return subprocess.CompletedProcess(
            command, 0, "phy#0\n\tInterface wlan0\n\t\ttype managed\n", ""
        )

    manager = AdapterManager(
        preferred_interface="wlan0",
        runner=runner,
        command_exists=_command_exists,
        sys_class_net=sysfs,
    )

    adapter = manager.detect()

    assert adapter.name == "survey0"
    assert adapter.mode == "monitor"
    assert adapter.scan_backend == "airodump-ng"
    assert adapter.fallback_backend == "tshark"


def test_monitor_only_keeps_the_channel_when_the_radio_has_an_active_sibling(tmp_path):
    sysfs = tmp_path / "net"
    sysfs.mkdir()
    _interface(sysfs, "wlan0", 1, "phy0")
    _interface(sysfs, "survey0", 803, "phy0")

    def runner(command, **kwargs):
        assert command == ["iw", "dev"]
        return subprocess.CompletedProcess(
            command, 0, "phy#0\n\tInterface wlan0\n\t\ttype managed\n", ""
        )

    manager = AdapterManager(
        runner=runner,
        command_exists=_command_exists,
        sys_class_net=sysfs,
    )

    adapter = manager.detect(monitor_only=True)

    assert adapter.name == "survey0"
    assert adapter.scan_backend == "tshark"
    assert adapter.fallback_backend == ""

    (sysfs / "survey0" / "type").write_text("1")
    assert not manager.detect(monitor_only=True).can_scan
