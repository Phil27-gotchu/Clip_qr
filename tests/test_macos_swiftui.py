"""Functional and non-functional tests for the macOS SwiftUI UI & Python bridge."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import clipqr_mac_bridge as bridge_mod

ROOT = Path(__file__).resolve().parents[1]
SWIFT_DIR = ROOT / "packaging" / "macos" / "ClipQRMacUI"
BRIDGE_SCRIPT = ROOT / "clipqr_mac_bridge.py"


def _run_bridge(requests: list[dict], timeout: float = 5.0) -> tuple[int, list[dict], float]:
    """Run clipqr_tray.py --mac-bridge with JSON-line requests and return (rc, responses, elapsed)."""
    stdin_data = "\n".join(json.dumps(r) for r in requests) + "\n"
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, str(ROOT / "clipqr_tray.py"), "--mac-bridge"],
        input=stdin_data,
        text=True,
        capture_output=True,
        timeout=timeout,
    )
    elapsed = time.monotonic() - t0
    responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    return proc.returncode, responses, elapsed


class MacBridgeFunctionalTests(unittest.TestCase):
    def test_ping_unknown_op_and_quit_lifecycle(self):
        rc, resps, _ = _run_bridge([
            {"id": "1", "op": "ping"},
            {"id": "2", "op": "nonexistent_op"},
            {"id": "3", "op": "quit"},
        ])
        self.assertEqual(rc, 0)
        self.assertEqual(len(resps), 3)
        self.assertTrue(resps[0]["ok"])
        self.assertEqual(resps[0]["result"], {"pong": True})
        self.assertFalse(resps[1]["ok"])
        self.assertIn("Unknown op", resps[1]["error"])
        self.assertTrue(resps[2]["ok"])
        self.assertEqual(resps[2]["result"], {"quit": True})

    def test_web_link_valid_and_invalid_urls(self):
        rc, resps, _ = _run_bridge([
            {"id": "1", "op": "qr_for_link", "url": "  https://example.com/path?q=1  "},
            {"id": "2", "op": "qr_for_link", "url": "http://192.168.1.10:8080/file"},
            {"id": "3", "op": "qr_for_link", "url": "ftp://example.com"},
            {"id": "4", "op": "qr_for_link", "url": "not a url"},
            {"id": "5", "op": "qr_for_link", "url": ""},
            {"id": "6", "op": "qr_for_link", "url": "https://user:pass@example.com"},
            {"id": "7", "op": "quit"},
        ])
        self.assertEqual(rc, 0)
        self.assertTrue(resps[0]["ok"])
        r0 = resps[0]["result"]
        self.assertEqual(r0["kind"], "link")
        self.assertEqual(r0["payload"], "https://example.com/path?q=1")
        self.assertFalse(r0["active_share"])
        matrix = r0["matrix"]
        self.assertTrue(len(matrix) >= 21)
        self.assertTrue(all(len(row) == len(matrix) for row in matrix))

        self.assertTrue(resps[1]["ok"])
        for bad in resps[2:6]:
            self.assertFalse(bad["ok"])
            self.assertIn("http://", bad["error"])

    def test_clipboard_status_and_open_clipboard_text_and_file(self):
        bridge = bridge_mod.MacBridge(lambda _: None)

        long_text = "https://example.com/" + ("a" * 60)
        with patch.object(bridge.backend, "clipboard_payload", return_value=("text", long_text)):
            status = bridge.clipboard_status()
            self.assertTrue(status["available"])
            self.assertEqual(status["kind"], "text")
            self.assertLessEqual(len(status["subtitle"]), 42)
            self.assertTrue(status["subtitle"].endswith("..."))

            opened = bridge.open_clipboard()
            self.assertEqual(opened["kind"], "text")
            self.assertEqual(opened["payload"], long_text)
            self.assertFalse(opened["active_share"])
            self.assertTrue(opened["matrix"])

        sample_file = ROOT / "README.md"
        with patch.object(bridge.backend, "clipboard_payload", return_value=("file", sample_file)):
            status = bridge.clipboard_status()
            self.assertTrue(status["available"])
            self.assertEqual(status["kind"], "file")
            self.assertEqual(status["subtitle"], "File: README.md")

        with patch.object(bridge.backend, "clipboard_payload", side_effect=RuntimeError("empty")):
            status = bridge.clipboard_status()
            self.assertFalse(status["available"])
            self.assertEqual(status["subtitle"], "Nothing copied yet.")

    def test_local_file_share_interface_switch_and_stop(self):
        bridge = bridge_mod.MacBridge(lambda _: None)
        sample_file = ROOT / "README.md"
        try:
            with patch.object(bridge_mod, "verify_local_share") as verify_mock, \
                 patch.object(bridge.backend, "lan_ipv4", return_value="127.0.0.1"), \
                 patch.object(
                     bridge.backend,
                     "lan_choices",
                     return_value=[("Wi-Fi", "127.0.0.1"), ("Ethernet", "127.0.0.1")],
                 ):
                res = bridge._start_local_share(sample_file)
                self.assertEqual(res["kind"], "file")
                self.assertEqual(res["filename"], "README.md")
                self.assertTrue(res["active_share"])
                self.assertTrue(res["payload"].startswith("http://127.0.0.1:"))
                self.assertEqual(len(res["interfaces"]), 2)
                self.assertTrue(res["matrix"])
                self.assertIsNotNone(bridge._server)
                verify_mock.assert_called_once()

                switched = bridge.switch_lan_ip("127.0.0.1")
                self.assertTrue(switched["payload"].startswith("http://127.0.0.1:"))
                self.assertNotEqual(switched["payload"], res["payload"])
                self.assertTrue(switched["matrix"])
        finally:
            stopped = bridge.stop_share()
            self.assertEqual(stopped, {"active": False})
            self.assertIsNone(bridge._server)

    def test_local_file_share_rejects_missing_or_directory(self):
        bridge = bridge_mod.MacBridge(lambda _: None)
        with self.assertRaises(Exception):
            bridge._start_local_share(ROOT / "does-not-exist-12345.txt")
        with self.assertRaises(Exception):
            bridge._start_local_share(ROOT / "tests")

    def test_wifi_detection_and_qr_payload(self):
        bridge = bridge_mod.MacBridge(lambda _: None)
        with patch.object(bridge_mod, "detect_wifi_network", return_value=("HomeNet", "WPA", None)):
            info = bridge.detect_wifi()
            self.assertEqual(info["ssid"], "HomeNet")
            self.assertEqual(info["security"], "WPA")
            self.assertTrue(info["needs_password"])

        qr_wpa = bridge.qr_for_wifi("HomeNet", "WPA", "secret123")
        self.assertEqual(qr_wpa["kind"], "wifi")
        self.assertIn("WIFI:T:WPA;S:HomeNet;P:secret123", qr_wpa["payload"])
        self.assertTrue(qr_wpa["matrix"])

        qr_open = bridge.qr_for_wifi("GuestNet", "nopass", None)
        self.assertIn("WIFI:T:nopass;S:GuestNet", qr_open["payload"])

    def test_cancel_upload_sets_event(self):
        bridge = bridge_mod.MacBridge(lambda _: None)
        import threading
        ev = threading.Event()
        bridge._upload_cancel = ev
        res = bridge.cancel_upload()
        self.assertEqual(res, {"cancelled": True})
        self.assertTrue(ev.is_set())


class MacUINonFunctionalTests(unittest.TestCase):
    def test_bridge_cold_start_and_qr_latency_under_budget(self):
        requests = [{"id": "0", "op": "ping"}]
        for i in range(1, 11):
            requests.append({"id": str(i), "op": "qr_for_link", "url": f"https://example.com/{i}"})
        requests.append({"id": "11", "op": "quit"})

        rc, resps, elapsed = _run_bridge(requests, timeout=5.0)
        self.assertEqual(rc, 0)
        self.assertEqual(len(resps), 12)
        self.assertTrue(all(r["ok"] for r in resps))
        self.assertLess(elapsed, 2.5, f"10 QR requests + startup took {elapsed:.2f}s")

    def test_bridge_requires_no_third_party_packages(self):
        proc = subprocess.run(
            [sys.executable, "-S", str(BRIDGE_SCRIPT)],
            input='{"id":"1","op":"ping"}\n{"id":"2","op":"quit"}\n',
            text=True,
            capture_output=True,
            timeout=5,
        )
        # -S skips site-packages; confirms pure-stdlib compatibility.
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = [json.loads(l) for l in proc.stdout.splitlines() if l.strip()]
        self.assertEqual(lines[0]["result"], {"pong": True})

    @unittest.skipUnless(
        sys.platform == "darwin" and shutil.which("swiftc"),
        "macOS Swift compiler required",
    )
    def test_swift_ui_compiles_cleanly(self):
        swift_files = sorted(SWIFT_DIR.glob("*.swift"))
        self.assertGreaterEqual(len(swift_files), 3)
        with tempfile.TemporaryDirectory() as tmp:
            out_bin = Path(tmp) / "ClipQRMacUI"
            cache_dir = Path(tmp) / "swift-cache"
            cache_dir.mkdir()
            proc = subprocess.run(
                [
                    "swiftc",
                    "-module-cache-path", str(cache_dir),
                    "-O",
                    "-framework", "AppKit",
                    "-framework", "SwiftUI",
                    "-framework", "UniformTypeIdentifiers",
                    *[str(f) for f in swift_files],
                    "-o", str(out_bin),
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(out_bin.is_file())
            self.assertGreater(out_bin.stat().st_size, 50_000)

    def test_swift_ui_adapts_to_system_appearance_and_glass_settings(self):
        views_src = (SWIFT_DIR / "ClipQRViews.swift").read_text(encoding="utf-8")
        main_src = (SWIFT_DIR / "main.swift").read_text(encoding="utf-8")

        # Must support Liquid Glass + Material fallback + system accent tint
        self.assertIn(".glassEffect(.regular", views_src)
        self.assertIn(".regularMaterial", views_src)
        self.assertIn(".buttonStyle(.glass)", views_src)
        self.assertIn(".buttonStyle(.glassProminent)", views_src)
        self.assertIn(".tint(.accentColor)", views_src)
        # Must NOT force Light or Dark mode
        self.assertNotIn("preferredColorScheme(", views_src)
        self.assertNotIn("NSAppearance(named:", main_src)

        # Must run as menu-bar accessory (no Dock icon) with transparent panel
        self.assertIn(".accessory", main_src)
        self.assertIn("panel.backgroundColor = .clear", main_src)
        self.assertIn("panel.isOpaque = false", main_src)
        self.assertIn("img.isTemplate = true", main_src)
        # Must register Edit menu so Cmd+V paste works in TextField/SecureField
        self.assertIn("installEditMenu()", main_src)
        self.assertIn("NSText.paste(_:)", main_src)
        # Web link screen autofills copied http/https URL
        self.assertIn("NSPasteboard.general.string(forType: .string)", views_src)


class MacPackagingAndEjectTests(unittest.TestCase):
    def test_build_script_syntax_and_dmg_layout_contract(self):
        build_sh = ROOT / "packaging" / "macos" / "build.sh"
        if sys.platform == "darwin":
            proc = subprocess.run(["bash", "-n", str(build_sh)], capture_output=True, text=True, timeout=5)
            self.assertEqual(proc.returncode, 0, proc.stderr)

        src = build_sh.read_text(encoding="utf-8")
        self.assertIn("codesign --force --deep --sign -", src)
        self.assertIn('ln -s /Applications "$dmg_stage/Applications"', src)
        self.assertIn(".background/background.png", src)
        # ClipQR.app on the left (x=145), Applications on the right (x=395)
        self.assertIn('set position of item "ClipQR.app" of container window to {145, 155}', src)
        self.assertIn('set position of item "Applications" of container window to {395, 155}', src)
        # Headless CI guard: AppleScript must not fail the build when Finder is unavailable
        self.assertIn("osascript >/dev/null 2>&1 <<OSA || true", src)

    def test_move_to_applications_and_self_eject_contract(self):
        main_src = (SWIFT_DIR / "main.swift").read_text(encoding="utf-8")
        self.assertIn("offerMoveToApplicationsIfOnDiskImage()", main_src)
        self.assertIn("offerEjectMountedInstallerIfPresent()", main_src)
        self.assertIn("promptToEjectDiskImage(", main_src)
        self.assertIn("--eject-volume", main_src)
        self.assertIn("unmountAndEjectDevice(at:", main_src)


if __name__ == "__main__":
    unittest.main()
