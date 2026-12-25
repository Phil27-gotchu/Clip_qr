"""Mocked tests for Mac ClipQR helpers; no AppKit, Keychain, or real Wi-Fi."""
import importlib.machinery
import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

from PIL import Image

import clipqr_qr
import clipqr_style
import clipqr_wifi as wifi


ROOT = Path(__file__).resolve().parents[1]
LOADER = importlib.machinery.SourceFileLoader("clipqr_macos_backend", str(ROOT / "clipqr"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
clipqr = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(clipqr)


HARDWARE = """
Hardware Port: Wi-Fi
Device: en0
Ethernet Address: aa:bb:cc:dd:ee:ff

Hardware Port: Thunderbolt Ethernet
Device: en5
Ethernet Address: 11:22:33:44:55:66

Hardware Port: VPN
Device: utun2
"""

IFCONFIG = """
lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
	inet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
	inet 192.168.1.20 netmask 0xffffff00 broadcast 192.168.1.255
en5: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
	inet 10.0.0.8 netmask 0xffffff00 broadcast 10.0.0.255
utun2: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380
	inet 10.8.0.2 --> 10.8.0.2 netmask 0xffffffff
awdl0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
	inet 169.254.12.4 netmask 0xffff0000
bridge0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
	inet 192.168.64.1 netmask 0xffffff00
"""


class MacQrCopyTests(unittest.TestCase):
    def test_linux_copy_still_requires_windows_or_mac(self):
        with patch.object(clipqr_qr.sys, "platform", "linux"), \
             patch.object(clipqr_qr.os, "name", "posix"):
            with self.assertRaisesRegex(OSError, "Windows and macOS"):
                clipqr_qr.copy_qr_image(Image.new("RGB", (1, 1)), 1)

    def test_macos_copy_writes_png_and_runs_jxa(self):
        image = Image.new("RGB", (8, 8), "white")
        completed = subprocess.CompletedProcess(["osascript"], 0, stdout=b"ok", stderr=b"")
        with patch.object(clipqr_qr.sys, "platform", "darwin"), \
             patch.object(clipqr_qr.shutil, "which", return_value="/usr/bin/osascript"), \
             patch.object(clipqr_qr.subprocess, "run", return_value=completed) as run:
            clipqr_qr.copy_macos_qr_image(image)
        command = run.call_args.args[0]
        self.assertEqual(command[:4], ["osascript", "-l", "JavaScript", "-e"])
        self.assertIn("NSPasteboard.generalPasteboard", command[4])
        self.assertIn("NSImage", command[4])
        self.assertNotIn("Keychain", command[4])

    def test_macos_copy_reports_osascript_failure(self):
        completed = subprocess.CompletedProcess(["osascript"], 1, stdout=b"", stderr=b"denied")
        with patch.object(clipqr_qr.sys, "platform", "darwin"), \
             patch.object(clipqr_qr.shutil, "which", return_value="/usr/bin/osascript"), \
             patch.object(clipqr_qr.subprocess, "run", return_value=completed):
            with self.assertRaisesRegex(OSError, "denied"):
                clipqr_qr.copy_macos_qr_image(Image.new("RGB", (2, 2)))


class MacClipboardFileTests(unittest.TestCase):
    def test_copied_url_is_not_treated_as_a_missing_file(self):
        calls = []

        def fake_capture(command):
            calls.append(command)
            if command[:3] == ["osascript", "-l", "JavaScript"]:
                return ""
            return "/https/::example.com/clipqr-mac"

        with patch.object(clipqr.shutil, "which", return_value="/usr/bin/osascript"), \
             patch.object(clipqr, "run_capture", side_effect=fake_capture), \
             patch.object(clipqr.Path, "exists", return_value=False):
            self.assertEqual(clipqr.macos_clipboard_files(), [])
        self.assertEqual(len(calls), 2)
        self.assertIn("«class furl»", " ".join(calls[1]))

    def test_jxa_file_paths_are_kept(self):
        with patch.object(clipqr.shutil, "which", return_value="/usr/bin/osascript"), \
             patch.object(clipqr, "run_capture", return_value="/tmp/pass-share.txt\n"):
            self.assertEqual(
                clipqr.macos_clipboard_files(),
                [clipqr.Path("/tmp/pass-share.txt")],
            )

    def test_long_clipboard_text_is_not_treated_as_a_file(self):
        # A 400-character paragraph has no slash, so AppleScript turns it into
        # one long POSIX path component. On Python 3.12 and 3.13, Path.exists()
        # raises OSError (file name too long) instead of returning False.
        text = ("plain ClipQR paragraph with no colon " * 20)[:400]
        self.assertEqual(len(text), 400)
        self.assertNotIn(":", text)
        fake_path = "/" + text

        def fake_capture(command):
            if command[:3] == ["osascript", "-l", "JavaScript"]:
                return ""
            return fake_path

        with patch.object(clipqr.shutil, "which", return_value="/usr/bin/osascript"), \
             patch.object(clipqr, "run_capture", side_effect=fake_capture):
            self.assertEqual(clipqr.macos_clipboard_files(), [])

    def test_furl_fallback_keeps_an_existing_copied_file(self):
        def fake_capture(command):
            if command[:3] == ["osascript", "-l", "JavaScript"]:
                return ""
            return "/tmp/pass-share.txt"

        with patch.object(clipqr.shutil, "which", return_value="/usr/bin/osascript"), \
             patch.object(clipqr, "run_capture", side_effect=fake_capture), \
             patch.object(clipqr.Path, "exists", return_value=True):
            self.assertEqual(
                clipqr.macos_clipboard_files(),
                [clipqr.Path("/tmp/pass-share.txt")],
            )

    def test_clipboard_payload_uses_text_when_url_is_not_a_file(self):
        with patch.object(clipqr.sys, "platform", "darwin"), \
             patch.object(clipqr, "macos_clipboard_files", return_value=[]), \
             patch.object(clipqr, "macos_clipboard_text",
                          return_value="https://example.com/clipqr"):
            self.assertEqual(
                clipqr.clipboard_payload(),
                ("text", "https://example.com/clipqr"),
            )

    def test_clipboard_payload_still_prefers_a_copied_file(self):
        path = clipqr.Path("/tmp/pass-share.txt")
        with patch.object(clipqr.sys, "platform", "darwin"), \
             patch.object(clipqr, "macos_clipboard_files", return_value=[path]):
            self.assertEqual(clipqr.clipboard_payload(), ("file", path))


class MacLanTests(unittest.TestCase):
    def test_wifi_precedes_ethernet_and_skips_vpn_and_virtual(self):
        choices = clipqr.macos_lan_choices(HARDWARE, IFCONFIG)
        self.assertEqual(choices[0], ("192.168.1.20", "Wi-Fi"))
        self.assertIn(("10.0.0.8", "Thunderbolt Ethernet"), choices)
        ips = [ip for ip, _name in choices]
        self.assertNotIn("10.8.0.2", ips)
        self.assertNotIn("169.254.12.4", ips)
        self.assertNotIn("192.168.64.1", ips)
        self.assertNotIn("127.0.0.1", ips)

    def test_en0_ethernet_is_not_treated_as_wifi_when_ports_are_known(self):
        hardware = """
Hardware Port: Ethernet
Device: en0
"""
        ifconfig = """
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
	inet 192.168.1.40 netmask 0xffffff00 broadcast 192.168.1.255
"""
        self.assertEqual(
            clipqr.macos_lan_choices(hardware, ifconfig),
            [("192.168.1.40", "Ethernet")],
        )

    def test_lan_ipv4_uses_mac_ranking_on_darwin(self):
        with patch.object(clipqr.sys, "platform", "darwin"), \
             patch.object(clipqr, "macos_lan_choices",
                          return_value=[("192.168.1.20", "Wi-Fi")]):
            self.assertEqual(clipqr.lan_ipv4(), "192.168.1.20")


class MacWifiTests(unittest.TestCase):
    def test_corewlan_personal_open_and_enterprise(self):
        self.assertEqual(wifi._macos_connection("Cafe\t4"), ("Cafe", "WPA"))
        self.assertEqual(wifi._macos_connection("Guest\t0"), ("Guest", "nopass"))
        self.assertEqual(wifi._macos_connection("Legacy\t1"), ("Legacy", "WEP"))
        with self.assertRaisesRegex(ValueError, "Enterprise"):
            wifi._macos_connection("Corp\t9")

    def test_networksetup_fallback_asks_for_password_without_keychain(self):
        ssid, security = wifi._macos_connection(
            corewlan_output="",
            hardware_text=HARDWARE,
            airport_text="Current Wi-Fi Network: Lab",
        )
        self.assertEqual((ssid, security), ("Lab", "WPA"))

    def test_disconnected_mac_wifi_requires_manual_details(self):
        with self.assertRaisesRegex(ValueError, "not connected"):
            wifi._macos_connection(
                corewlan_output="",
                hardware_text=HARDWARE,
                airport_text="You are not associated with an AirPort network.",
            )

    def test_current_network_on_darwin_never_returns_a_password(self):
        with patch.object(wifi.sys, "platform", "darwin"), \
             patch.object(wifi, "_macos_connection", return_value=("Lab", "WPA")):
            self.assertEqual(wifi.current_network(), ("Lab", "WPA", None))


class MacAppearanceTests(unittest.TestCase):
    def test_dark_and_light_defaults(self):
        self.assertFalse(clipqr_style._macos_light_appearance("Dark\n"))
        self.assertTrue(clipqr_style._macos_light_appearance(""))
        self.assertTrue(clipqr_style._macos_light_appearance("Light"))

    def test_darwin_appearance_uses_defaults_helper(self):
        with patch.object(clipqr_style.sys, "platform", "darwin"), \
             patch.object(clipqr_style, "_macos_light_appearance", return_value=False):
            colors, contrast = clipqr_style._system_appearance()
        self.assertEqual(colors, clipqr_style._DARK)
        self.assertFalse(contrast)


if __name__ == "__main__":
    unittest.main()
