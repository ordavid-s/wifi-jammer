from __future__ import annotations

from core.models import WiFiNetwork
from core.scanner import (
    deduplicate_networks,
    frequency_to_channel,
    parse_airodump_csv,
    parse_iw_scan,
    parse_nmcli_output,
    parse_tshark_output,
)


def test_nmcli_parser_handles_escaped_separator_and_hidden_ssid() -> None:
    output = (
        "02\\:11\\:22\\:33\\:44\\:55:WiFi\\:Lab:6:87:WPA2 WPA3\n"
        "02\\:AA\\:BB\\:CC\\:DD\\:EE::11:32:--\n"
    )

    networks = parse_nmcli_output(output)

    assert len(networks) == 2
    assert networks[0].bssid == "02:11:22:33:44:55"
    assert networks[0].ssid == "WiFi:Lab"
    assert networks[0].security == "WPA2/WPA3"
    assert networks[1].display_ssid == "Hidden network"
    assert networks[1].security == "Open"


def test_deduplicate_uses_bssid_and_keeps_strongest_observation() -> None:
    weak = WiFiNetwork(
        "Shared name", "02:11:22:33:44:55", 1, 20, "WPA2", 10.0
    )
    strong = WiFiNetwork(
        "Shared name", "02:11:22:33:44:55", 1, 80, "WPA2", 11.0
    )
    other_ap = WiFiNetwork(
        "Shared name", "02:11:22:33:44:66", 6, 60, "WPA2", 11.0
    )

    result = deduplicate_networks([weak, other_ap, strong])

    assert [network.bssid for network in result] == [
        "02:11:22:33:44:55",
        "02:11:22:33:44:66",
    ]
    assert result[0].signal_strength == 80


def test_tshark_parser_recognizes_wpa3_and_dbm() -> None:
    output = (
        '"1700000000.25"\t"02:11:22:33:44:55"\t"576946692d4c6162"\t"6"\t'
        '"2437"\t"-48"\t"1"\t"1"\t"8"\n'
    )

    networks = parse_tshark_output(output)

    assert len(networks) == 1
    assert networks[0].ssid == "WiFi-Lab"
    assert networks[0].channel == 6
    assert networks[0].signal_dbm == -48
    assert networks[0].signal_strength == 100
    assert networks[0].security == "WPA3"


def test_airodump_parser_stops_before_station_rows() -> None:
    output = """BSSID, First time seen, Last time seen, channel, Speed, Privacy, Cipher, Authentication, Power, # beacons, # IV, LAN IP, ID-length, ESSID, Key
02:11:22:33:44:55, 2026-01-01 10:00:00, 2026-01-01 10:00:01, 6, 54, WPA2, CCMP, PSK, -60, 3, 0, 0.0.0.0, 8, WiFi-Lab,

Station MAC, First time seen, Last time seen, Power, # packets, BSSID, Probed ESSIDs
02:AA:BB:CC:DD:EE, 2026-01-01 10:00:00, 2026-01-01 10:00:01, -40, 2, 02:11:22:33:44:55,
"""

    networks = parse_airodump_csv(output)

    assert len(networks) == 1
    assert networks[0].ssid == "WiFi-Lab"
    assert networks[0].security == "WPA2"


def test_iw_parser_and_frequency_mapping() -> None:
    output = """BSS 02:11:22:33:44:55(on wlan0)
        freq: 5180
        signal: -67.00 dBm
        capability: ESS Privacy ShortSlotTime (0x0411)
        SSID: WiFi-Lab
        RSN:
            * Version: 1
            * Authentication suites: SAE
"""

    networks = parse_iw_scan(output)

    assert frequency_to_channel(2484) == 14
    assert frequency_to_channel(5180) == 36
    assert networks[0].channel == 36
    assert networks[0].security == "WPA3"

