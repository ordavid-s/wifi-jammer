import json
from unittest.mock import Mock

import main
from main import MainWindow, WiFiNetwork


def test_selection_loads_details_and_repeated_saves_append_to_one_file(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(main, "PROJECT_ROOT", tmp_path)
    monkeypatch.chdir(tmp_path.parent)
    output = tmp_path / "tmp" / "networks.jsonl"
    network = WiFiNetwork(
        "Café Wi-Fi", "02:11:22:33:44:55", 6, 84, "WPA3", 1700000000.25, -58
    )

    window = MainWindow.__new__(MainWindow)
    window._busy = False
    window._closing = False
    window._selected = None
    window._networks = {network.bssid: network}
    window._stations = {}
    window._table = Mock()
    window._station_table = Mock()
    window._scan_button = Mock()
    window._save_button = Mock()
    window._log_new_button = Mock()
    window._progress = Mock()
    window._selected_label = Mock()
    window._status_label = Mock()
    window._logger = Mock()

    window._render_controls()
    window._save_button.configure.assert_called_with(state="disabled")
    window._save()
    assert not output.exists()

    window._table.selection.return_value = (network.bssid,)
    window._select_network(None)
    window._save_button.configure.assert_called_with(state="normal")
    window._selected_label.configure.assert_called_with(
        text="Café Wi-Fi · 02:11:22:33:44:55\nChannel 6 · 84% (-58 dBm) · WPA3"
    )
    assert not output.exists()

    window._save()
    window._save()

    window._status_label.configure.assert_called_with(text="Saved to tmp/networks.jsonl.")
    assert [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()] == [
        {
            "ssid": "Café Wi-Fi",
            "bssid": "02:11:22:33:44:55",
            "channel": 6,
            "signal_strength": 84,
            "security": "WPA3",
            "last_seen": 1700000000.25,
            "signal_dbm": -58,
        },
    ] * 2
