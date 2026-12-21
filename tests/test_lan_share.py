"""Offline tests for ClipQR local file-share tokens."""

import importlib.machinery
import importlib.util
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path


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
        self.addCleanup(self._stop_server)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()

    def request(self, path, method="GET"):
        url = f"http://127.0.0.1:{self.server.server_address[1]}{path}"
        req = urllib.request.Request(url, method=method)
        try:
            with urllib.request.urlopen(req, timeout=2) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def test_token_is_128_bit_hex_and_not_the_filename(self):
        self.assertRegex(self.server.share_path, r"^/[0-9a-f]{32}$")
        self.assertTrue(self.server.share_url.endswith(self.server.share_path))
        self.assertNotIn(self.path.name, self.server.share_url)
        other = clipqr.ShareServer("127.0.0.1", self.path, len(self.payload), "text/plain")
        self.addCleanup(other.server_close)
        self.assertNotEqual(other.share_path, self.server.share_path)

    def test_token_url_serves_the_file(self):
        status, body = self.request(self.server.share_path)
        self.assertEqual(status, 200)
        self.assertEqual(body, self.payload)
        head_status, head_body = self.request(self.server.share_path, method="HEAD")
        self.assertEqual(head_status, 200)
        self.assertEqual(head_body, b"")

    def test_root_filename_and_other_paths_are_not_found(self):
        blocked = (
            "/",
            "/index.html",
            f"/{self.path.name.replace(' ', '%20')}",
            "/download",
            f"{self.server.share_path}/",
            f"{self.server.share_path}/extra",
            f"{self.server.share_path}.txt",
            "/ffffffffffffffffffffffffffffffff",
        )
        for path in blocked:
            with self.subTest(path=path):
                status, body = self.request(path)
                self.assertEqual(status, 404)
                self.assertNotEqual(body, self.payload)
                self.assertNotIn(self.payload, body)


if __name__ == "__main__":
    unittest.main()
