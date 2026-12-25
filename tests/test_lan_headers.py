"""Offline tests for safe LAN download headers, including Unicode names."""
import importlib.machinery
import importlib.util
import os
import tempfile
import threading
import unittest
from pathlib import Path
import http.client

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("clipqr_headers", str(ROOT / "clipqr"))
spec = importlib.util.spec_from_loader(loader.name, loader)
clipqr = importlib.util.module_from_spec(spec)
loader.exec_module(clipqr)


class LanHeaderTests(unittest.TestCase):
    def test_unicode_filename_parameters_are_safe(self):
        value = clipqr.share_content_disposition("café \"final\".pdf")
        self.assertEqual(value, 'attachment; filename="caf_ _final_.pdf"; filename*=UTF-8\'\'caf%C3%A9%20_final_.pdf')
        self.assertEqual(clipqr.share_content_disposition('a"b\\c\nd.txt'),
                         'attachment; filename="a_b_c_d.txt"; filename*=UTF-8\'\'a_b_c_d.txt')

    def test_download_headers_for_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Avoid characters forbidden by Windows while still testing Unicode.
            name = "café report.pdf"
            path = Path(tmp) / name
            path.write_bytes(b"%PDF test")
            server = clipqr.ShareServer("127.0.0.1", path, 9, "application/pdf")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                conn = http.client.HTTPConnection(*server.server_address, timeout=2)
                conn.request("GET", server.share_path)
                response = conn.getresponse()
                self.assertEqual(response.read(), b"%PDF test")
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                self.assertIn("filename*=UTF-8''caf%C3%A9%20report.pdf",
                              response.headers["Content-Disposition"])
                self.assertTrue(response.headers["Content-Disposition"].startswith("attachment;"))
                conn.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(2)


if __name__ == "__main__":
    unittest.main()
