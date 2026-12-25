"""Offline tests for LAN-share token and download behavior."""
import http.client
import importlib.machinery
import importlib.util
import tempfile
import threading
import unittest
from unittest.mock import patch
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("clipqr_lan", str(ROOT / "clipqr"))
spec = importlib.util.spec_from_loader(loader.name, loader)
clipqr = importlib.util.module_from_spec(spec)
loader.exec_module(clipqr)


class WindowsLanAddressTests(unittest.TestCase):
    def test_prefers_wifi_even_with_vpn_default_route(self):
        with (patch.object(clipqr.sys, "platform", "win32"),
              patch.object(clipqr, "windows_lan_choices", return_value=[("192.168.29.58", "WiFi")]),
              patch.object(clipqr.socket, "socket") as sock):
            self.assertEqual(clipqr.lan_ipv4(), "192.168.29.58")
            sock.assert_not_called()

    def test_ethernet_fallback_and_no_virtual_route(self):
        with (patch.object(clipqr.sys, "platform", "win32"),
              patch.object(clipqr, "windows_lan_choices", side_effect=[[("172.16.0.2", "Ethernet")], []])):
            self.assertEqual(clipqr.lan_ipv4(), "172.16.0.2")
            self.assertIsNone(clipqr.lan_ipv4())


class LanShareTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "secret sample.txt"
        self.path.write_bytes(b"offline fixture")
        self.server = clipqr.ShareServer("127.0.0.1", self.path, 15, "text/plain")
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)

    def request(self, path, method="GET"):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=2)
        try:
            conn.request(method, path)
            with conn.getresponse() as response:
                return response.status, response.headers, response.read()
        finally:
            conn.close()

    def test_random_token_serves_file_and_head(self):
        self.assertRegex(self.server.share_path, r"^/[0-9a-f]{32}$")
        status, _, body = self.request(self.server.share_path)
        self.assertEqual((status, body), (200, b"offline fixture"))
        status, headers, body = self.request(self.server.share_path, "HEAD")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")
        self.assertEqual(headers["Content-Length"], "15")

    def test_filename_and_other_routes_not_exposed(self):
        for path in ("/", f"/{quote(self.path.name)}", self.server.share_path + "/more"):
            self.assertEqual(self.request(path)[0], 404)

    def test_other_methods_cannot_download_file(self):
        for method in ("POST", "OPTIONS", "PATCH", "PUT", "DELETE", "TRACE", "CONNECT"):
            with self.subTest(method=method):
                status, _, body = self.request("/", method)
                self.assertEqual(status, 404)
                self.assertNotIn(b"offline fixture", body)
                status, headers, body = self.request(self.server.share_path, method)
                self.assertEqual(status, 405)
                self.assertEqual(headers["Allow"], "GET, HEAD")
                self.assertNotIn(b"offline fixture", body)


if __name__ == "__main__":
    unittest.main()
