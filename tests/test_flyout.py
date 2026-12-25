"""Real-Tk tests for the chooser, link form, and QR actions."""
from pathlib import Path
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import clipqr_gui as gui
from tk_pump import pump_tk


def descendants_with_text(widget, *texts):
    """Find custom controls without depending on their concrete Tk class."""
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


class FlyoutTests(unittest.TestCase):
    def setUp(self):
        backend = gui.load_clipqr()
        backend.clipboard_payload = Mock(
            side_effect=backend.ClipQRError("The clipboard is empty.")
        )
        backend.lan_ipv4 = Mock(return_value="127.0.0.1")
        backend.upload_online = Mock(side_effect=AssertionError("no real uploads"))
        try:
            self.widget = gui.ClipQRWidget(clipqr=backend, tray=True)
        except tk.TclError as error:
            if is_display_error(error):
                self.skipTest(f"Tk display is unavailable: {error}")
            raise
        self.errors = []
        self.widget.report_callback_exception = lambda *args: self.errors.append(args)
        self.addCleanup(self._shutdown)
        # These cases cover the Windows/Linux chooser. Mac tray open shows the
        # clipboard QR immediately, which is covered by test_macos_panel.
        platform = patch.object(gui.sys, "platform", "win32")
        platform.start()
        self.addCleanup(platform.stop)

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
            time.sleep(.01)
        pump_tk(self.widget)
        self.assertEqual(self.errors, [])
        status = self.widget._status_text
        try:
            label = getattr(self.widget, "_status", None)
            if label is not None and label.winfo_exists():
                status = label.cget("text")
        except tk.TclError:
            pass
        self.fail(
            "condition did not become true before timeout; "
            f"share.url={self.widget.share.url!r}; view={self.widget.view!r}; status={status!r}"
        )

    def test_empty_clipboard_reason_and_refresh(self):
        self.widget.show_popup()
        self.assertEqual(self.widget.view, "chooser")
        self.pump_until(lambda: self.widget.clipboard_button.cget("state") == "disabled"
                        and self.widget.clipboard_button.cget("detail") == "Nothing copied yet.")
        self.assertIsNone(self.widget.share.url)
        self.widget.close()
        self.widget.clipqr.clipboard_payload.side_effect = None
        self.widget.clipqr.clipboard_payload.return_value = ("text", "offline")
        self.widget.show_popup()
        self.pump_until(lambda: self.widget.clipboard_button.cget("state") != "disabled")
        self.widget.clipboard_button.invoke()
        self.pump_until(lambda: self.widget.view == "result"
                        and self.widget._qr_image is not None)
        self.assertIsNone(self.widget.share.url)

    def test_design_dimensions_and_visible_actions_at_each_scale(self):
        w = self.widget
        for dpi in (96, 144, 192):
            with self.subTest(dpi=dpi):
                w.set_dpi(dpi)
                w.show_popup()
                pump_tk(w)
                self.assertEqual([a["text"] for a in w.action_buttons],
                                 ["Clipboard", "Local file", "Web link", "Wi-Fi network"])
                self.assertEqual(w.winfo_width(), w.ui.px(300))
                self.assertLessEqual(abs(w.winfo_height() - w.ui.px(276)), 4)
                w.show_link()
                pump_tk(w)
                self.assertLessEqual(abs(w.winfo_height() - w.ui.px(246)), 4)
                w.link_var.set("https://example.com/")
                w.create_link()
                pump_tk(w)
                self.assertLessEqual(abs(w.winfo_height() - w.ui.px(317)), 4)
                for label in ("Copy QR code", "Save PNG"):
                    action = descendants_with_text(w, label)[0]
                    self.assertTrue(action.winfo_viewable())
                    self.assertLessEqual(action.winfo_rooty() + action.winfo_height(),
                                         w.winfo_rooty() + w.winfo_height())
                w.close()
                self.assertEqual(w.link_var.get(), "")
                self.assertIsNone(w._pil_qr)

    def test_web_validation_and_back_preserves_typed_url(self):
        self.widget.show_popup()
        self.widget.show_link()
        self.assertEqual(self.widget.view, "link")
        self.widget.link_var.set("not a URL")
        create = descendants_with_text(self.widget, "Create QR code")[0]
        create.invoke()
        pump_tk(self.widget)
        self.assertEqual(self.widget.view, "link")
        self.assertIn("http://", self.widget._status.cget("text"))

        self.widget.go_back()
        self.assertEqual(self.widget.view, "chooser")
        self.widget.show_link()
        self.assertEqual(self.widget.link_var.get(), "not a URL")
        self.widget.link_var.set("https://example.invalid/qr-test")
        self.widget.create_link()
        self.pump_until(lambda: self.widget.view == "result"
                        and self.widget._qr_image is not None)
        self.widget.go_back()
        self.assertEqual(self.widget.view, "link")
        self.assertEqual(self.widget.link_var.get(), "https://example.invalid/qr-test")

    def test_qr_copy_and_png_save_cancel_have_no_external_side_effects(self):
        self.widget.show_popup()
        self.widget.show_link()
        self.widget.link_var.set("https://example.invalid/qr-test")
        self.widget.create_link()
        self.pump_until(lambda: self.widget._qr_image is not None)

        with patch("clipqr_qr.copy_qr_image") as copy_image:
            self.widget.copy_qr()
            copy_image.assert_called_once_with(self.widget._pil_qr, self.widget.winfo_id())
            self.assertIn("copied", self.widget._status.cget("text").lower())

        with patch.object(gui.filedialog, "asksaveasfilename", return_value="") as dialog:
            self.widget.save_png()
            dialog.assert_called_once()
            self.assertFalse(self.widget.dialog_open)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "code.png"
            with patch.object(
                gui.filedialog, "asksaveasfilename",
                side_effect=lambda **_kwargs: (
                    self.assertTrue(self.widget.dialog_open), str(path)
                )[1],
            ):
                self.widget.save_png()
            self.assertTrue(path.is_file())
            self.assertEqual(path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
            self.assertFalse(self.widget.dialog_open)
        self.assertEqual(self.errors, [])

    def test_local_file_is_only_shared_after_local_network_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "local fixture.txt"
            path.write_text("loopback-only local sharing fixture", encoding="utf-8")

            self.widget.show_popup()
            self.assertIsNone(self.widget.share.url)
            self.assertFalse(self.widget._busy)
            with patch.object(gui.filedialog, "askopenfilename", return_value=str(path)):
                # The chooser action opens a file picker, then presents a confirmation;
                # selecting Local network is the user action that starts serving.
                self.widget.choose_file()
            self.assertIsNone(self.widget.share.url)
            self.assertFalse(self.widget._busy)
            self.assertEqual(self.widget.clipqr.upload_online.call_count, 0)
            local_network = descendants_with_text(self.widget, "Local network")[0]
            local_network.invoke()
            self.pump_until(lambda: self.widget.share.url is not None
                            and self.widget._qr_image is not None)
            self.assertTrue(self.widget.share.url.startswith("http://127.0.0.1:"))
            self.assertEqual(self.widget.share.path.resolve(), path.resolve())
            self.assertEqual(self.widget.clipqr.upload_online.call_count, 0)
