"""Offline tests for Windows LAN address selection."""
import importlib.machinery
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("clipqr_windows_lan", str(ROOT / "clipqr"))
spec = importlib.util.spec_from_loader(loader.name, loader)
clipqr = importlib.util.module_from_spec(spec)
loader.exec_module(clipqr)


def adapter(if_type, name, ip, *, description="", prefix=24, gateway=False, metric=10):
    return (if_type, name, description, ip, prefix, gateway, metric)


class WindowsLanChoicesTests(unittest.TestCase):
    def choices(self, rows):
        with patch.object(clipqr, "_windows_adapters", return_value=iter(rows)):
            return clipqr.windows_lan_choices()

    def test_virtual_adapters_do_not_beat_physical_wifi(self):
        rows = [
            adapter(131, "WARP", "172.16.0.2", description="Cloudflare WARP"),
            adapter(6, "VMware Network Adapter VMnet8", "192.168.233.1",
                    description="host-only"),
            adapter(6, "vEthernet (WSL)", "172.28.64.1", description="Hyper-V"),
            adapter(24, "Loopback Pseudo-Interface 1", "127.0.0.1"),
            adapter(71, "Wi-Fi", "192.168.1.71"),
            adapter(71, "Point-to-point", "192.168.1.72", prefix=32),
            adapter(71, "Link-local Wi-Fi", "169.254.1.2"),
        ]
        self.assertEqual(self.choices(rows), [("192.168.1.71", "Wi-Fi")])

    def test_tunneled_vpn_alone_returns_no_choices(self):
        rows = [
            adapter(131, "WARP", "172.16.0.2"),
            adapter(131, "VPN", "10.8.0.2", description="TAP tunnel"),
        ]
        self.assertEqual(self.choices(rows), [])

    def test_wifi_precedes_ethernet(self):
        rows = [
            adapter(6, "Ethernet", "10.0.0.6", gateway=True),
            adapter(71, "Wi-Fi", "192.168.1.71"),
        ]
        choices = self.choices(rows)
        self.assertEqual(choices[0], ("192.168.1.71", "Wi-Fi"))

    def test_ethernet_works_alone(self):
        self.assertEqual(
            self.choices([adapter(6, "Ethernet", "10.0.0.6")]),
            [("10.0.0.6", "Ethernet")],
        )

    def test_gateway_ethernet_precedes_virtual_host_only(self):
        rows = [
            adapter(6, "VMware VMnet8", "192.168.233.1", description="host-only"),
            adapter(6, "Ethernet", "10.0.0.6", gateway=True),
        ]
        self.assertEqual(self.choices(rows)[0], ("10.0.0.6", "Ethernet"))

    def test_legitimate_wifi_address_in_tunnel_range_is_kept(self):
        self.assertEqual(
            self.choices([adapter(71, "Wi-Fi", "172.16.0.2")]),
            [("172.16.0.2", "Wi-Fi")],
        )

    def test_active_ip_is_refreshed_between_calls(self):
        active = [adapter(71, "Wi-Fi", "192.168.1.10")]
        with patch.object(clipqr, "_windows_adapters", side_effect=lambda: iter(active)):
            self.assertEqual(clipqr.windows_lan_choices(), [("192.168.1.10", "Wi-Fi")])
            active[:] = [adapter(71, "Wi-Fi", "192.168.1.11")]
            self.assertEqual(clipqr.windows_lan_choices(), [("192.168.1.11", "Wi-Fi")])

    def test_non_english_interface_name_is_preserved(self):
        self.assertEqual(
            self.choices([adapter(71, "Беспроводная сеть", "192.168.1.71")]),
            [("192.168.1.71", "Беспроводная сеть")],
        )

    def test_lower_metric_wins_within_interface_type(self):
        rows = [
            adapter(71, "Wi-Fi slow", "192.168.1.20", metric=40),
            adapter(71, "Wi-Fi fast", "192.168.1.21", metric=5),
        ]
        self.assertEqual(self.choices(rows)[0], ("192.168.1.21", "Wi-Fi fast"))

    def test_duplicate_ip_is_returned_once(self):
        rows = [
            adapter(71, "Wi-Fi", "192.168.1.71"),
            adapter(71, "Wi-Fi secondary", "192.168.1.71", metric=20),
        ]
        choices = self.choices(rows)
        self.assertEqual(sum(ip == "192.168.1.71" for ip, _ in choices), 1)


if __name__ == "__main__":
    unittest.main()
