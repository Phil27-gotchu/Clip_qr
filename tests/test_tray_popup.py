"""Real Tk integration coverage for the tray-hosted ClipQR popup."""
from pathlib import Path
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import clipqr_gui
import clipqr_tray
from tk_pump import pump_tk


def _is_display_initialization_error(error):
    message = str(error).lower()
    return any(part in message for part in (
        "no display name", "couldn't connect to display", "cannot open display",
        "failed to connect to", "application initialization failed",
    ))


class TrayPopupIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.callback_errors = []
        self.backend = clipqr_gui.load_clipqr()
        self.clipboard_read = Mock(return_value=("text", "https://example.invalid/hello"))
        self.backend.clipboard_payload = self.clipboard_read
        self.widget = None
        self.host = None

    def _make_tray_widget(self):
        try:
            self.widget = clipqr_gui.ClipQRWidget(clipqr=self.backend, tray=True)
        except tk.TclError as error:
            if _is_display_initialization_error(error):
                self.skipTest(f"Tk display is unavailable: {error}")
            raise
        self.widget.report_callback_exception = lambda *args: self.callback_errors.append(args)
        self.addCleanup(self._cleanup_widget)
        self.host = clipqr_tray.TrayHost(self.widget)
        self.addCleanup(self.host.stop)
        self.widget.on_activity = self.host.set_active
        # This integration path expects the Windows/Linux chooser on tray open.
        gui_platform = patch.object(clipqr_gui.sys, "platform", "win32")
        tray_platform = patch.object(clipqr_tray.sys, "platform", "win32")
        gui_platform.start()
        tray_platform.start()
        self.addCleanup(gui_platform.stop)
        self.addCleanup(tray_platform.stop)

    def _cleanup_widget(self):
        try:
            if self._exists(self.widget):
                self.widget.shutdown()
        except tk.TclError:
            pass

    def _assert_no_callback_errors(self, where):
        self.assertEqual(self.callback_errors, [], f"Tk callback exception {where}")

    def _pump_until(self, predicate, message, timeout=5, allow_destroyed=False):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self._exists(self.widget):
                self.fail(f"{message}: Tk root was destroyed before condition")
            pump_tk(self.widget)
            self._assert_no_callback_errors(f"while {message}")
            if predicate():
                return
            if not self._exists(self.widget):
                if allow_destroyed:
                    return
                self.fail(f"{message}: Tk root was destroyed before condition")
            time.sleep(0.01)
        self.fail(f"{message}: timed out after {timeout}s")

    @staticmethod
    def _exists(widget):
        try:
            return bool(widget.winfo_exists())
        except tk.TclError as error:
            if "application has been destroyed" in str(error).lower():
                return False
            raise

    def test_tray_show_close_show_and_quit_use_real_widget(self):
        self._make_tray_widget()
        area = (100, 80, 1100, 780)
        with patch.object(clipqr_tray, "_work_area", return_value=area):
            self.assertFalse(self.widget.winfo_viewable(), "tray widget must start withdrawn")
            self.clipboard_read.assert_not_called()

            self.host._show(None, None)
            self._pump_until(lambda: self.widget.winfo_viewable(),
                             "first tray show to open chooser")
            self.assertEqual(self.widget.view, "chooser")
            self.assertIsNone(self.widget._qr_image)
            self.assertEqual(self.clipboard_read.call_count, 1,
                             "tray chooser should probe clipboard availability without rendering")
            self.assertTrue(self.widget.winfo_viewable(), "tray popup should be visible")
            self.assertTrue(self.widget.overrideredirect(), "tray popup should be borderless")
            self.widget.update_idletasks()
            x, y = self.widget.winfo_rootx(), self.widget.winfo_rooty()
            width, height = self.widget.winfo_width(), self.widget.winfo_height()
            # Tk/window managers can adjust geometry slightly; the requested origin
            # must still keep the popup inside the supplied work area.
            self.assertGreaterEqual(x, area[0] - 2)
            self.assertGreaterEqual(y, area[1] - 2)
            self.assertLessEqual(x + width, area[2] + 2,
                                 "popup should fit horizontally in requested work area")
            self.assertLessEqual(y + height, area[3] + 2,
                                 "popup should fit vertically in requested work area")

            self.widget.close()
            pump_tk(self.widget)
            self.assertFalse(self.widget.winfo_viewable(), "close should hide tray popup")
            self.host._show(None, None)
            self._pump_until(lambda: self.widget.winfo_viewable() and
                             self.clipboard_read.call_count == 2 and
                             str(self.widget.clipboard_button.cget("state")) == "normal",
                             "second tray show to reopen chooser")
            self.assertEqual(self.widget.view, "chooser")
            self.assertEqual(self.clipboard_read.call_count, 2,
                             "each tray open should refresh clipboard availability")
            self.widget.clipboard_button.invoke()
            self._pump_until(lambda: self.widget._qr_image is not None,
                             "explicit clipboard selection to render QR")
            self.assertEqual(self.clipboard_read.call_count, 2,
                             "selecting the enabled clipboard action should use the fresh probe")
            self.assertEqual(len(self.widget.winfo_children()) > 0, True,
                             "reopening must reuse the existing widget")

            self.widget.dialog_open = True
            with patch.object(self.widget, "focus_get", return_value=None):
                self.host._hide_if_unfocused()
            self.assertTrue(self.widget.winfo_viewable(),
                            "open dialog should prevent focus-loss hide")
            self.widget.dialog_open = False
            with patch.object(self.widget, "focus_get", return_value=None):
                self.host._hide_if_unfocused()
            self.assertFalse(self.widget.winfo_viewable(),
                             "focus loss without a dialog should hide popup")

            self.host._quit()
            self._pump_until(lambda: not self._exists(self.widget),
                             "tray quit to shut down widget", allow_destroyed=True)
            self._assert_no_callback_errors("during tray quit")

    def test_standalone_widget_keeps_on_top_and_close_shuts_down(self):
        backend = Mock()
        backend.ClipQRError = type("ClipQRError", (Exception,), {})
        backend.qr_matrix.return_value = [[True, False], [False, True]]
        backend.clipboard_payload = Mock(return_value=("text", "standalone fixture"))
        try:
            widget = clipqr_gui.ClipQRWidget(clipqr=backend, tray=False)
        except tk.TclError as error:
            if _is_display_initialization_error(error):
                self.skipTest(f"Tk display is unavailable: {error}")
            raise
        errors = []
        widget.report_callback_exception = lambda *args: errors.append(args)
        self.addCleanup(lambda: widget.shutdown() if self._exists(widget) else None)
        self._pump_widget_until(widget, lambda: widget._qr_image is not None,
                                errors, "standalone clipboard QR")
        self.assertEqual(backend.clipboard_payload.call_count, 1,
                         "standalone popup should automatically read clipboard once")
        self.assertTrue(widget.attributes("-topmost"),
                        "standalone widget should remain keep-on-top")
        widget.close()
        self.assertFalse(self._exists(widget), "standalone close should destroy widget")
        self.assertEqual(errors, [], "Tk callback exception in standalone widget")

    @staticmethod
    def _pump_widget_until(widget, predicate, errors, message, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not TrayPopupIntegrationTests._exists(widget):
                raise AssertionError(f"{message}: Tk root destroyed early")
            pump_tk(widget)
            if errors:
                raise AssertionError(f"{message}: Tk callback exception: {errors!r}")
            if predicate():
                return
            if not TrayPopupIntegrationTests._exists(widget):
                raise AssertionError(f"{message}: Tk root destroyed before condition")
            time.sleep(0.01)
        raise AssertionError(f"{message}: timed out after {timeout}s")


if __name__ == "__main__":
    unittest.main()
