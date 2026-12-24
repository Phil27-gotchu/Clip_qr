"""Real-Tk popup lifecycle tests; all sharing stays on loopback."""
import http.client
from pathlib import Path
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
import clipqr_gui as gui
from tk_pump import pump_tk


def descendants_with_text(widget, *texts):
    found = []
    try:
        children = widget.winfo_children()
    except tk.TclError:
        return found
    for child in children:
        try:
            text = child.cget("text")
        except (tk.TclError, KeyError):
            text = None
        if text in texts:
            found.append(child)
        found.extend(descendants_with_text(child, *texts))
    return found


def is_display_error(error):
    message = str(error).lower()
    return any(part in message for part in (
        "no display name", "couldn't connect to display", "cannot open display",
        "failed to connect to", "application initialization failed",
    ))


class PopupIntegrationTests(unittest.TestCase):
    def setUp(self):
        backend = gui.load_clipqr()
        backend.clipboard_payload = Mock(return_value=("text", "offline"))
        backend.lan_ipv4 = Mock(return_value="127.0.0.1")
        backend.upload_online = Mock(side_effect=AssertionError("no real uploads"))
        try:
            self.widget = gui.ClipQRWidget(clipqr=backend, tray=True, on_activity=Mock())
        except tk.TclError as error:
            if is_display_error(error):
                self.skipTest(f"Tk display is unavailable: {error}")
            raise
        self.errors = []
        self.widget.report_callback_exception = lambda *args: self.errors.append(args)
        self.addCleanup(self._shutdown)
        # Chooser-first popup behavior is the Windows/Linux tray path.
        platform = patch.object(gui.sys, "platform", "win32")
        platform.start()
        self.addCleanup(platform.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "shared file.txt"
        self.path.write_bytes(b"popup integration fixture")

    def _shutdown(self):
        if self.widget.winfo_exists():
            self.widget.shutdown()

    def pump_until(self, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            pump_tk(self.widget)
            if predicate():
                self.assertEqual(self.errors, [], "Tk callback raised an exception")
                return
            time.sleep(0.01)
        pump_tk(self.widget)
        self.assertEqual(self.errors, [], "Tk callback raised an exception")
        self.fail("condition did not become true before timeout")

    def test_loopback_share_qr_survives_hide_and_reopen_then_stops(self):
        backend = self.widget.clipqr
        backend.clipboard_payload.return_value = ("file", str(self.path))

        self.widget.show_popup()
        self.assertEqual(self.widget.view, "chooser")
        self.pump_until(lambda: self.widget.clipboard_button.cget("state") == "normal")
        self.assertIsNone(self.widget.share.url,
                          "clipboard probe must not start a LAN share on its own")
        self.widget.clipboard_button.invoke()
        self.pump_until(lambda: self.widget.share.url is not None
                        and self.widget._current_link == self.widget.share.url
                        and self.widget._qr_image is not None)
        url = self.widget.share.url
        conn = http.client.HTTPConnection("127.0.0.1", self.widget.share.server.server_port, timeout=2)
        try:
            conn.request("GET", self.widget.share.server.share_path)
            response = conn.getresponse()
            self.assertEqual(response.read(), self.path.read_bytes())
            self.assertEqual(response.status, 200)
        finally:
            conn.close()
        self.assertIsNotNone(self.widget._qr_image)
        self.assertTrue(self.widget._qr_label.cget("image"))

        self.widget.close()
        pump_tk(self.widget)
        self.assertFalse(self.widget.winfo_viewable())
        self.assertEqual(self.widget.share.url, url)
        self.widget.show_popup()
        self.pump_until(lambda: self.widget.winfo_viewable()
                        and self.widget._current_link == url
                        and self.widget._qr_image is not None)
        self.assertEqual(self.widget.share.url, url)

        self.widget.stop_share()
        self.pump_until(lambda: self.widget.share.url is None
                        and self.widget._caption.cget("text") == "Sharing stopped")
        self.assertEqual(self.errors, [])

    def test_copied_file_does_not_start_lan_until_clipboard_selected(self):
        backend = self.widget.clipqr
        backend.clipboard_payload.return_value = ("file", str(self.path))

        self.widget.show_popup()
        self.pump_until(lambda: self.widget.view == "chooser")
        self.pump_until(lambda: self.widget.clipboard_button.cget("state") == "normal")
        self.assertIsNone(self.widget.share.url)
        self.assertEqual(backend.lan_ipv4.call_count, 0,
                         "merely opening the chooser must not start a LAN share")

        self.widget.clipboard_button.invoke()
        self.pump_until(lambda: self.widget.share.url is not None
                        and self.widget._current_link == self.widget.share.url
                        and self.widget._qr_image is not None)
        self.assertEqual(backend.clipboard_payload.call_count, 1)
        self.assertEqual(self.widget.share.path.resolve(), self.path.resolve())

    def test_windows_network_switch_and_lost_address_need_user_action(self):
        w = self.widget
        w.share.server = Mock(server_address=("192.168.1.7", 8000))
        w.share.url = "http://192.168.1.7:8000/test"
        w.share.path = self.path
        w.clipqr.windows_lan_choices = Mock(return_value=[
            ("192.168.1.7", "Wi-Fi"), ("10.0.0.10", "Ethernet")])
        with patch.object(gui.sys, "platform", "win32"):
            w.show_popup()
            w._watch_network()
            descendants_with_text(w, "Change network")[0].invoke()
            self.assertEqual(w.view, "networks")
            with patch.object(w, "_start_lan") as start:
                descendants_with_text(w, "Ethernet")[0].invoke()
                start.assert_called_once_with(self.path, "10.0.0.10")
            w.go_back()
            w.clipqr.windows_lan_choices.return_value = [("10.0.0.10", "Ethernet")]
            w._watch_network()
            self.pump_until(lambda: w.view == "disconnected")
            self.assertIsNone(w.share.url)
            self.assertIsNone(w._qr_image)
            w.clipqr.lan_ipv4.assert_not_called()
            with patch.object(w, "_start_lan") as retry:
                descendants_with_text(w, "Share again")[0].invoke()
                retry.assert_called_once_with(self.path)

    def test_online_upload_copy_prefers_online_url_while_lan_is_active(self):
        backend = self.widget.clipqr
        self.widget.share_file(self.path)
        self.pump_until(lambda: self.widget.share.url is not None
                        and self.widget._current_link == self.widget.share.url
                        and self.widget._qr_image is not None)
        lan_url = self.widget.share.url

        entered = threading.Event()
        release = threading.Event()
        online_url = "https://example.invalid/offline-fixture"

        def upload(path, progress, cancel):
            self.assertEqual(Path(path), self.path)
            progress("Offline provider", 100)
            entered.set()
            self.assertTrue(release.wait(3))
            return online_url, "Offline provider", "test retention"

        backend.upload_online = Mock(side_effect=upload)
        self.widget.start_online(self.path)
        self.assertEqual(backend.upload_online.call_count, 0)
        upload_button = descendants_with_text(self.widget, "Upload")[0]
        upload_button.invoke()
        self.pump_until(entered.is_set)
        self.assertEqual(backend.upload_online.call_count, 1)
        release.set()
        self.pump_until(lambda: not self.widget._busy)
        clear, append = Mock(), Mock()
        self.widget.clipboard_clear = clear
        self.widget.clipboard_append = append
        self.widget.copy_link()
        clear.assert_called_once_with()
        append.assert_called_once_with(online_url)
        self.assertNotEqual(online_url, lan_url)
        self.widget.close()
        self.widget.show_popup()
        self.pump_until(lambda: self.widget._current_link == online_url)
        self.assertEqual(self.widget.share.url, lan_url)

    def test_wifi_form_masks_password_builds_payload_and_replaces_forms(self):
        import clipqr_wifi

        backend = self.widget.clipqr
        expected_payload = "WIFI:T:WPA;S:Lab;P:secret1234;;"
        backend.qr_matrix = Mock(wraps=backend.qr_matrix)
        current_network = Mock(return_value=("Lab", "WPA", None))
        make_payload = Mock(wraps=clipqr_wifi.wifi_payload)
        with (patch.object(clipqr_wifi, "current_network", current_network),
              patch.object(clipqr_wifi, "wifi_payload", make_payload)):
            self.widget.show_wifi()
            pump_tk(self.widget)
            entries = [child for child in self.widget._form.winfo_children()
                       if isinstance(child, tk.Entry) or isinstance(child, gui.ttk.Entry)]
            password = next(entry for entry in entries if entry.cget("show") == "*")
            ssid = next(entry for entry in entries if entry is not password)
            self.assertEqual(ssid.get(), "Lab")
            self.assertEqual(password.get(), "")
            self.assertEqual(password.cget("show"), "*")

            self.widget.show_wifi()
            pump_tk(self.widget)
            entries = [child for child in self.widget._form.winfo_children()
                       if isinstance(child, tk.Entry) or isinstance(child, gui.ttk.Entry)]
            self.assertEqual(len(entries), 2)
            password = next(entry for entry in entries if entry.cget("show") == "*")
            ssid = next(entry for entry in entries if entry is not password)
            ssid.delete(0, "end")
            ssid.insert(0, "Lab")
            password.insert(0, "secret1234")
            create = descendants_with_text(self.widget, "Create QR code")[0]
            create.invoke()
            self.pump_until(lambda: self.widget._qr_image is not None
                            and self.widget._caption.cget("text") == "Lab")
            make_payload.assert_called_once_with(backend, "Lab", "WPA", "secret1234")
            backend.qr_matrix.assert_called_once_with(expected_payload)
            self.assertFalse(password.winfo_exists())
            self.assertNotIn("secret1234", self.widget._caption.cget("text"))
            self.assertFalse(self.widget._form.winfo_exists())
            current_network.assert_called()
            self.widget.close()
            self.assertIsNone(self.widget._qr_image)
            self.assertFalse(self.widget._qr_label.winfo_exists())
            self.assertIsNone(self.widget._pil_qr)
        self.assertEqual(self.errors, [])

    def test_cancel_upload_sets_backend_cancel_event(self):
        backend = self.widget.clipqr
        started, finished = threading.Event(), threading.Event()

        def upload(_path, _progress, cancel):
            started.set()
            self.assertTrue(cancel.wait(3))
            finished.set()
            raise RuntimeError("canceled by test")

        backend.upload_online = upload
        self.widget.start_online(self.path, confirmed=True)
        self.pump_until(started.is_set)
        self.widget.cancel_upload()
        self.pump_until(lambda: not self.widget._busy)
        self.assertTrue(finished.is_set())
        self.assertTrue(self.widget._upload_cancel.is_set())
        self.assertEqual(self.widget._caption.cget("text"), "Upload canceled")
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
