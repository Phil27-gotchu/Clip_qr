"""Offline tests for ClipQR local file-share download headers."""

import importlib.machinery
import importlib.util
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "clipqr"
LOADER = importlib.machinery.SourceFileLoader("clipqr_headers_under_test", str(SCRIPT))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
clipqr = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(clipqr)


class LanShareHeaderTests(unittest.TestCase):
    payload = b"%PDF-lan share fixture\n"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        # Quotes are valid in POSIX filenames but not on Windows.
        self.filename = 'report "final".pdf' if os.name != "nt" else "report final.pdf"
        self.path = Path(directory.name) / self.filename
        self.path.write_bytes(self.payload)
        self.server = clipqr.ShareServer(
            "127.0.0.1", self.path, len(self.payload), "application/pdf"
        )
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
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            try:
                return error.code, error.headers, error.read()
            finally:
                error.close()

    def test_token_url_forces_download_with_real_filename(self):
        self.assertRegex(self.server.share_path, r"^/[0-9a-f]{32}$")
        status, headers, body = self.request(self.server.share_path)
        self.assertEqual(status, 200)
        self.assertEqual(body, self.payload)
        self.assertEqual(headers.get_content_type(), "application/pdf")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Content-Length"], str(len(self.payload)))
        disposition = headers["Content-Disposition"]
        self.assertTrue(disposition.startswith("attachment;"))
        if os.name != "nt":
            self.assertIn('filename="report _final_.pdf"', disposition)
            self.assertIn("filename*=UTF-8''report%20_final_.pdf", disposition)
        else:
            self.assertIn('filename="report final.pdf"', disposition)
            self.assertIn("filename*=UTF-8''report%20final.pdf", disposition)
        self.assertNotIn(self.server.share_path.lstrip("/"), disposition)
        self.assertNotIn("inline", disposition)

        head_status, head_headers, head_body = self.request(self.server.share_path, method="HEAD")
        self.assertEqual(head_status, 200)
        self.assertEqual(head_body, b"")
        self.assertEqual(head_headers["Content-Disposition"], disposition)
        self.assertEqual(head_headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(head_headers["Content-Length"], str(len(self.payload)))

    def test_missing_mime_falls_back_to_octet_stream(self):
        self.server.file_mime = ""
        status, headers, body = self.request(self.server.share_path)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), "application/octet-stream")
        self.assertEqual(body, self.payload)

    def test_filename_sanitizes_quotes_backslashes_and_newlines(self):
        self.assertEqual(
            clipqr.share_content_disposition('a"b\\c\nd\re.txt'),
            'attachment; filename="a_b_c_d_e.txt"; filename*=UTF-8\'\'a_b_c_d_e.txt',
        )
        self.assertEqual(
            clipqr.share_content_disposition("a\tb\x01c.txt"),
            'attachment; filename="a_b_c.txt"; filename*=UTF-8\'\'a_b_c.txt',
        )
        self.assertEqual(
            clipqr.share_content_disposition("   "),
            'attachment; filename="download"; filename*=UTF-8\'\'download',
        )
        self.assertEqual(
            clipqr.share_content_disposition("file (1)*!.txt"),
            'attachment; filename="file (1)*!.txt"; '
            "filename*=UTF-8''file%20%281%29%2A%21.txt",
        )
        self.assertEqual(
            clipqr.ascii_share_filename("café.txt"),
            "caf_.txt",
        )

    def test_unknown_paths_stay_not_found(self):
        for path in ("/", "/index.html", "/" + urllib.parse.quote(self.filename, safe="")):
            with self.subTest(path=path):
                status, _headers, body = self.request(path)
                self.assertEqual(status, 404)
                self.assertNotIn(self.payload, body)


if __name__ == "__main__":
    unittest.main()
