"""Offline tests for ClipQR local file-share tokens."""

import http.client
import importlib.machinery
import importlib.util
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import quote


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "clipqr"
LOADER = importlib.machinery.SourceFileLoader("clipqr_lan_under_test", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
clipqr = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(clipqr)


class LanShareTokenTests(unittest.TestCase):
    payload = b"lan share fixture\n"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "secret sample.txt"
        self.path.write_bytes(self.payload)
        self.server = clipqr.ShareServer("127.0.0.1", self.path, len(self.payload), "text/plain")
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 2)
        self.addCleanup(self.server.shutdown)

    def request(self, path, method="GET"):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=2)
        try:
            conn.request(method, path)
            with conn.getresponse() as response:
                return response.status, response.headers, response.read()
        finally:
            conn.close()

    def test_token_is_128_bit_hex_and_not_the_filename(self):
        self.assertRegex(self.server.share_path, r"^/[0-9a-f]{32}$")
        self.assertTrue(self.server.share_url.endswith(self.server.share_path))
        self.assertNotIn(self.path.name, self.server.share_url)
        other = clipqr.ShareServer("127.0.0.1", self.path, len(self.payload), "text/plain")
        self.addCleanup(other.server_close)
        self.assertNotEqual(other.share_path, self.server.share_path)

    def test_token_url_serves_the_file(self):
        for path in (self.server.share_path, f"{self.server.share_path}?test=1"):
            with self.subTest(path=path):
                status, _, body = self.request(path)
                self.assertEqual(status, 200)
                self.assertEqual(body, self.payload)
        head_status, headers, head_body = self.request(self.server.share_path, method="HEAD")
        self.assertEqual(head_status, 200)
        self.assertEqual(headers["Content-Length"], str(len(self.payload)))
        self.assertEqual(head_body, b"")

    def test_root_filename_and_other_paths_are_not_found(self):
        blocked = (
            "/",
            "/index.html",
            f"/{quote(self.path.name)}",
            "/download",
            f"{self.server.share_path}/",
            f"{self.server.share_path}/extra",
            f"{self.server.share_path}.txt",
            "/ffffffffffffffffffffffffffffffff",
        )
        for path in blocked:
            with self.subTest(path=path):
                status, _, body = self.request(path)
                self.assertEqual(status, 404)
                self.assertNotIn(self.payload, body)

    def test_other_methods_cannot_download_the_file(self):
        for method in ("POST", "OPTIONS", "PATCH"):
            with self.subTest(method=method):
                status, _, body = self.request("/", method)
                self.assertEqual(status, 404)
                self.assertNotIn(self.payload, body)
                status, headers, body = self.request(self.server.share_path, method)
                self.assertEqual(status, 405)
                self.assertEqual(headers["Allow"], "GET, HEAD")
                self.assertNotIn(self.payload, body)


if __name__ == "__main__":
    unittest.main()
