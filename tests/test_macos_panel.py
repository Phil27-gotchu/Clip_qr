"""Real-Tk tests for the Mac menu-bar panel behavior, mocked on other platforms."""
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import inspect

import clipqr_gui as gui
import clipqr_tray as tray
from tk_pump import pump_tk


def is_display_error(error):
    message = str(error).lower()
    return any(part in message for part in (
        "no display name", "couldn't connect to display", "cannot open display",
        "failed to connect to", "application initialization failed",
    ))


class MacPanelTests(unittest.TestCase):
    def setUp(self):
        backend = gui.load_clipqr()
        backend.clipboard_payload = Mock(return_value=("text", "https://example.invalid/mac"))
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

    def _shutdown(self):
        try:
            if self.widget.winfo_exists():
                self.widget.shutdown()
        except tk.TclError:
            pass

    def pump_until(self, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            pump_tk(self.widget)
            if predicate():
                self.assertEqual(self.errors, [])
                return
            time.sleep(0.01)
        pump_tk(self.widget)
        self.assertEqual(self.errors, [])
        self.fail("condition did not become true before timeout")

    def test_opening_mac_panel_shows_clipboard_qr_immediately(self):
        with patch.object(gui.sys, "platform", "darwin"):
            self.widget.show_popup()
            self.pump_until(lambda: self.widget._qr_image is not None
                            and self.widget.view == "result")
        self.assertEqual(self.widget.clipqr.clipboard_payload.call_count, 1)
        self.assertIsNone(self.widget.share.url)

    def test_closing_mac_panel_stops_local_share(self):
        path = Path(__file__).resolve()
        self.widget.share.url = "http://127.0.0.1:9/test"
        self.widget.share.path = path
        self.widget.share.server = Mock(server_address=("127.0.0.1", 9))
        with patch.object(gui.sys, "platform", "darwin"), \
             patch.object(self.widget.share, "stop") as stop:
            self.widget.show_popup()
            self.widget.close()
        stop.assert_called_once_with()
        self.assertFalse(self.widget.winfo_viewable())

    def test_windows_close_still_keeps_share_when_not_darwin(self):
        self.widget.share.url = "http://127.0.0.1:9/test"
        with patch.object(gui.sys, "platform", "linux"), \
             patch.object(self.widget.share, "stop") as stop:
            self.widget.close()
        stop.assert_not_called()
        self.assertEqual(self.widget.share.url, "http://127.0.0.1:9/test")


class MacTrayPositionTests(unittest.TestCase):
    def test_mac_panel_opens_below_menu_bar_icon(self):
        root = Mock()
        root.winfo_width.return_value = 300
        root.winfo_height.return_value = 200
        host = tray.TrayHost.__new__(tray.TrayHost)
        host.root = root
        host._dpi = 96
        host._icon_rect = (900, 0, 922, 24)
        host._event_point = None
        host._work_area = (0, 28, 1440, 900)
        with patch.object(tray.sys, "platform", "darwin"):
            host._position_popup(host._work_area)
        root.geometry.assert_called_once_with("+761+33")

    def test_mac_fallback_opens_under_top_right_of_menu_bar(self):
        root = Mock()
        root.winfo_width.return_value = 300
        root.winfo_height.return_value = 200
        host = tray.TrayHost.__new__(tray.TrayHost)
        host.root = root
        host._dpi = 96
        host._icon_rect = None
        host._event_point = None
        host._work_area = (0, 28, 1440, 900)
        with patch.object(tray.sys, "platform", "darwin"):
            host._position_popup(host._work_area)
        root.geometry.assert_called_once_with("+1131+37")


class MacLaunchOrderTests(unittest.TestCase):
    def test_spike_creates_tk_before_hiding_the_dock(self):
        source = Path(__file__).resolve().parents[1] / "packaging" / "macos" / "spike.py"
        text = source.read_text(encoding="utf-8")
        tk_at = text.index("root = tk.Tk()")
        hide_at = text.index("clipqr_tray._macos_hide_dock()")
        self.assertLess(tk_at, hide_at)
        self.assertIn("run_detached(setup=lambda _icon: None)", text)
        self.assertNotIn("threading.Thread(target=icon.run", text)

    def test_tray_main_source_creates_widget_before_hiding_the_dock(self):
        source = inspect.getsource(tray.main)
        widget_at = source.index("widget = ClipQRWidget(tray=True)")
        hide_at = source.index("_macos_hide_dock()")
        self.assertLess(widget_at, hide_at)


if __name__ == "__main__":
    unittest.main()
