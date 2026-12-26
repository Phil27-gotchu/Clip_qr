"""Mac Liquid Glass layout checks. Windows flyout tests pin platform to win32."""
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import clipqr_gui as gui
import clipqr_mac_ui as mac
from tk_pump import pump_tk


def is_display_error(error):
    message = str(error).lower()
    return any(part in message for part in (
        "no display name", "couldn't connect to display", "cannot open display",
        "failed to connect to", "application initialization failed",
    ))


class MacThemeTests(unittest.TestCase):
    def test_light_and_dark_accents_match_the_design_tokens(self):
        light = mac.mac_palette(True)
        dark = mac.mac_palette(False)
        self.assertEqual(light["accent"], "#007aff")
        self.assertEqual(dark["accent"], "#0a84ff")
        self.assertEqual(light["fg"], "#1d1d1f")
        self.assertEqual(dark["fg"], "#f5f5f7")
        self.assertNotEqual(light["bg"], dark["bg"])


class MacLayoutTests(unittest.TestCase):
    def setUp(self):
        backend = gui.load_clipqr()
        backend.clipboard_payload = Mock(return_value=("text", "https://example.invalid/mac"))
        backend.lan_ipv4 = Mock(return_value="127.0.0.1")
        backend.upload_online = Mock(side_effect=AssertionError("no real uploads"))
        try:
            self.widget = gui.ClipQRWidget(clipqr=backend, tray=True)
        except tk.TclError as error:
            if is_display_error(error):
                self.skipTest(f"Tk display is unavailable: {error}")
            raise
        self.addCleanup(self._shutdown)
        self.platform = patch.object(gui.sys, "platform", "darwin")
        self.platform.start()
        self.addCleanup(self.platform.stop)

    def _shutdown(self):
        try:
            if self.widget.winfo_exists():
                self.widget.shutdown()
        except tk.TclError:
            pass

    def test_mac_chooser_link_and_result_fit_the_panel(self):
        widget = self.widget
        widget.deiconify()
        widget._popup_hidden = False
        widget.view = "chooser"
        widget._clipboard_payload_value = ("text", "https://example.invalid/mac")
        widget._display_view()
        pump_tk(widget)
        self.assertEqual([row.cget("text") for row in widget.action_buttons],
                         ["Clipboard", "Local file", "Web link", "Wi-Fi network"])
        self.assertEqual(widget.winfo_width(), widget.ui.px(mac.PANEL_WIDTH))
        self.assertGreater(widget.winfo_height(), widget.ui.px(220))
        widget.show_link()
        pump_tk(widget)
        self.assertEqual(widget.view, "link")
        self.assertTrue(widget._web_entry.winfo_viewable())
        widget.link_var.set("https://example.invalid/mac-link")
        widget.create_link()
        pump_tk(widget)
        self.assertEqual(widget.view, "result")
        self.assertIsNotNone(widget._qr_image)
        self.assertLessEqual(widget._caption.winfo_rooty() + widget._caption.winfo_height(),
                             widget.winfo_rooty() + widget.winfo_height() + 2)
        for label in ("Copy QR code", "Save PNG"):
            found = []

            def walk(node):
                try:
                    if node.cget("text") == label:
                        found.append(node)
                except (tk.TclError, KeyError):
                    pass
                for child in node.winfo_children():
                    walk(child)

            walk(widget)
            self.assertTrue(found, label)
            action = found[0]
            self.assertTrue(action.winfo_viewable())
            self.assertLessEqual(action.winfo_rooty() + action.winfo_height(),
                                 widget.winfo_rooty() + widget.winfo_height() + 2)


if __name__ == "__main__":
    unittest.main()
