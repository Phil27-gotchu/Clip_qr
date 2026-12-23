"""Offline tests for the shared GUI/CLI online upload backend."""
import importlib.machinery
import importlib.util
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("clipqr_upload_gui", str(ROOT / "clipqr"))
spec = importlib.util.spec_from_loader(loader.name, loader)
clipqr = importlib.util.module_from_spec(spec)
loader.exec_module(clipqr)


class UploadBackendTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "upload.txt"
        self.path.write_bytes(b"fixture")

    def test_returns_provider_and_retention_and_reports_progress(self):
        old = clipqr.ONLINE_PROVIDERS
        self.addCleanup(setattr, clipqr, "ONLINE_PROVIDERS", old)
        def send(upload):
            upload.progress(upload.provider, 100)
            return "https://example.invalid/share"
        clipqr.ONLINE_PROVIDERS = (("Offline", 100, send, "temporary"),)
        updates = []
        self.assertEqual(clipqr.upload_online(self.path, lambda p, n: updates.append((p, n))),
                         ("https://example.invalid/share", "Offline", "temporary"))
        self.assertEqual(updates, [("Offline", 0), ("Offline", 100)])

    def test_cancel_during_connect_sends_no_request(self):
        event = threading.Event()
        class Connection:
            sock = object()
            def __init__(self, *args, **kwargs):
                pass
            def connect(self):
                event.set()
            def request(self, *args):
                raise AssertionError("request sent after cancellation")
            def close(self):
                pass
        with patch.object(clipqr, "HTTPSConnection", Connection):
            with self.assertRaises(clipqr.ClipQRError):
                clipqr.online_request("example.invalid", "/", cancel=event)

    def test_cancel_during_stream_stops_before_next_chunk(self):
        event = threading.Event()
        class Connection:
            sock = None
            def __init__(self, *args, **kwargs):
                pass
            def connect(self):
                self.sock = type("Socket", (), {"shutdown": lambda *_: None})()
            def request(self, method, path, body, headers):
                iterator = iter(body)
                next(iterator)  # multipart prefix
                next(iterator)  # first file chunk
                event.set()
                next(iterator)
            def close(self):
                pass
        with self.path.open("rb") as handle:
            original = handle and __import__("os").fstat(handle.fileno())
            upload = clipqr.OnlineUpload(handle, original, self.path.name, "text/plain", "Mock", cancel=event)
            with patch.object(clipqr, "HTTPSConnection", Connection):
                with self.assertRaises(clipqr.ClipQRError):
                    upload.post("example.invalid", "/")

    def test_cancellation_propagates_without_fallback(self):
        old = clipqr.ONLINE_PROVIDERS
        self.addCleanup(setattr, clipqr, "ONLINE_PROVIDERS", old)
        attempts = []
        event = threading.Event()
        def cancelled(upload):
            attempts.append("first")
            event.set()
            upload.check_file()
        def fallback(upload):
            attempts.append("fallback")
            return "https://example.invalid/"
        clipqr.ONLINE_PROVIDERS = (
            ("First", 100, cancelled, "x"),
            ("Second", 100, fallback, "y"),
        )
        with self.assertRaises(clipqr.ClipQRError):
            clipqr.upload_online(self.path, cancel=event)
        self.assertEqual(attempts, ["first"])


if __name__ == "__main__":
    unittest.main()
