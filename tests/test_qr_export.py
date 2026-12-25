import os
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

import clipqr_qr


class QRImageTests(unittest.TestCase):
    def test_quiet_zone_integer_scale_and_color(self):
        backend = SimpleNamespace(qr_matrix=lambda text: [[True, False], [False, True]])
        image = clipqr_qr.qr_image(backend, "x", min_size=35)
        self.assertEqual(image.mode, "RGB")
        self.assertEqual(image.size, (30, 30))  # 10 modules at scale 3
        self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))
        self.assertEqual(image.getpixel((12, 12)), (21, 27, 40))
        self.assertEqual(image.getpixel((29, 29)), (255, 255, 255))
        from io import BytesIO
        stream = BytesIO()
        image.save(stream, format="PNG")
        stream.seek(0)
        self.assertEqual(Image.open(stream).convert("RGB").tobytes(), image.tobytes())

    def test_valid_and_invalid_links(self):
        valid = [
            "https://example.com", "http://localhost:8080/a",
            "https://例え.テスト/path", "http://127.0.0.1:80", "https://[::1]/",
        ]
        invalid = [
            "", "example.com", "ftp://example.com", "http:///path",
            "https://", "https://user@example.com", "https://bad_domain.com",
            "https://-bad.example", "https://example.com:99999",
            "https://example.com:abc", "https://a..example", "https://foo",
            "https://example.com\\@evil.test", "https://example.com/a b",
            "https://example.com/\n",
            "http://999.1.2.3", "https://example.org:",
            "http://[::1]garbage/", "https://example.org..",
        ]
        valid.extend(["https://123.example.com", "https://例え.テスト"])
        for value in valid:
            self.assertTrue(clipqr_qr.valid_web_link(value), value)
        for value in invalid:
            self.assertFalse(clipqr_qr.valid_web_link(value), value)


class ClipboardTests(unittest.TestCase):
    def test_dib_header_and_bottom_up_pixels(self):
        dib = clipqr_qr._dib_bytes(Image.new("RGB", (1, 1), (1, 2, 3)))
        self.assertEqual(struct.unpack("<IiiHHIIiiII", dib[:40])[:7],
                         (40, 1, 1, 1, 24, 0, 4))
        self.assertEqual(dib[40:], bytes((3, 2, 1, 0)))

    @patch("clipqr_qr.os.name", "nt", create=True)
    def test_clipboard_transfers_ownership(self):
        import ctypes
        buffer = ctypes.create_string_buffer(1024)
        kernel = Mock()
        kernel.GlobalAlloc.return_value = 123
        kernel.GlobalLock.return_value = ctypes.addressof(buffer)
        user = Mock()
        user.OpenClipboard.return_value = 1
        user.EmptyClipboard.return_value = 1
        user.SetClipboardData.return_value = 123
        with patch.object(clipqr_qr.sys, "platform", "win32"), \
             patch.object(ctypes, "WinDLL", side_effect=[kernel, user], create=True):
            clipqr_qr.copy_qr_image(Image.new("RGB", (1, 1)), 55)
        user.SetClipboardData.assert_called_once_with(8, 123)
        kernel.GlobalFree.assert_not_called()
        user.CloseClipboard.assert_called_once()

    @patch("clipqr_qr.os.name", "nt", create=True)
    def test_failed_clipboard_open_frees_handle(self):
        import ctypes
        buffer = ctypes.create_string_buffer(1024)
        kernel, user = Mock(), Mock()
        kernel.GlobalAlloc.return_value = 123
        kernel.GlobalLock.return_value = ctypes.addressof(buffer)
        user.OpenClipboard.return_value = 0
        with patch.object(clipqr_qr.sys, "platform", "win32"), \
             patch.object(ctypes, "WinDLL", side_effect=[kernel, user], create=True), \
                patch("clipqr_qr.time.sleep"):
            with self.assertRaises(OSError):
                clipqr_qr.copy_qr_image(Image.new("RGB", (1, 1)), 55)
        kernel.GlobalFree.assert_called_once_with(123)


if __name__ == "__main__":
    unittest.main()
