"""Offline tests for the ClipQR Windows window helpers and local share session."""

import importlib.machinery
import importlib.util
import tempfile
import tkinter as tk
import unittest
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
GUI = ROOT / "clipqr_gui.py"
LOADER = importlib.machinery.SourceFileLoader("clipqr_gui_under_test", str(GUI))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
clipqr_gui = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(clipqr_gui)


class WidgetHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.clipqr = clipqr_gui.load_clipqr()

    def test_load_clipqr_exposes_share_and_qr(self):
        self.assertTrue(hasattr(self.clipqr, "qr_matrix"))
        self.assertTrue(hasattr(self.clipqr, "ShareServer"))
        self.assertTrue(hasattr(self.clipqr, "validate_share_file"))
        self.assertTrue(hasattr(self.clipqr, "clipboard_payload"))

    def test_qr_photoimage_matches_clipqr_matrix(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        text = "https://example.com"
        image = clipqr_gui.qr_photoimage(self.clipqr, text)
        matrix = self.clipqr.qr_matrix(text)
        quiet = 2
        modules = len(matrix) + quiet * 2
        scale = max(1, clipqr_gui.QR_SIZE // modules)
        self.assertEqual(image.width(), modules * scale)
        self.assertEqual(image.height(), modules * scale)
        dark = image.get(quiet * scale, quiet * scale)
        self.assertIn(dark, ("#000000", (0, 0, 0)))

    def test_local_share_serves_and_stops(self):
        payload = b"widget share fixture\n"
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "widget sample.txt"
        path.write_bytes(payload)
        share = clipqr_gui.LocalShare(self.clipqr)
        self.addCleanup(share.stop)
        url = share.start(path)
        self.assertTrue(url.startswith("http://"))
        self.assertEqual(share.path, path.resolve())
        with urllib.request.urlopen(url, timeout=2) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.read(), payload)
        share.stop()
        with self.assertRaises(Exception):
            urllib.request.urlopen(url, timeout=1)

    def test_local_share_rejects_a_folder(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        share = clipqr_gui.LocalShare(self.clipqr)
        self.addCleanup(share.stop)
        with self.assertRaises(self.clipqr.ClipQRError):
            share.start(directory.name)

    def test_window_shows_clipboard_text_and_shares_a_file(self):
        clipqr = self.clipqr

        class FakeClipQR:
            ClipQRError = clipqr.ClipQRError
            qr_matrix = staticmethod(clipqr.qr_matrix)
            validate_share_file = staticmethod(clipqr.validate_share_file)
            lan_ipv4 = staticmethod(lambda: "127.0.0.1")
            ShareServer = clipqr.ShareServer

            @staticmethod
            def clipboard_payload():
                return "text", "https://example.com/window"

        app = clipqr_gui.ClipQRWidget(FakeClipQR)
        self.addCleanup(app.close)
        app.update()
        app.show_clipboard()
        app.update()
        self.assertEqual(app._caption.cget("text"), "https://example.com/window")
        self.assertEqual(app._status.cget("text"), "Clipboard text")
        self.assertIsNotNone(app._qr_image)

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "window-share.txt"
        path.write_text("window share\n", encoding="utf-8")
        app.share_file(path)
        app.update()
        self.assertEqual(app._caption.cget("text"), "window-share.txt")
        self.assertTrue(app.share.url)
        with urllib.request.urlopen(app.share.url, timeout=2) as response:
            self.assertEqual(response.read(), b"window share\n")
        app.close()
        self.assertIsNone(app.share.url)


if __name__ == "__main__":
    unittest.main()
