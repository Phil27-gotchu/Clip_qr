"""Integration tests for the real connected-state receive tray menu."""
import gc
import sys
import tkinter as tk
import unittest
from unittest.mock import Mock


def _labels(widget):
    found = []
    for child in widget.winfo_children():
        try:
            text = str(child.cget("text"))
        except (tk.TclError, KeyError):
            text = ""
        if text and child.winfo_ismapped():
            found.append(text)
        found.extend(_labels(child))
    return found


class ReceiveTrayMenuTests(unittest.TestCase):
    def setUp(self):
        if sys.platform != "win32":
            self.skipTest("ConnectedMenu integration tests require Windows")
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display is unavailable: {error}")
        self.root.attributes("-alpha", 0)
        self.root.deiconify()
        from clipqr_receive.tray_menu import ConnectedMenu
        self.callbacks = {name: Mock() for name in ("open", "folder", "stop", "quit")}
        self.menu = ConnectedMenu(
            self.root,
            on_open=self.callbacks["open"],
            on_folder=self.callbacks["folder"],
            on_stop=self.callbacks["stop"],
            on_quit=self.callbacks["quit"],
        )

    def tearDown(self):
        if getattr(self, "menu", None) is not None:
            self.menu.close()
            self.menu = None
        if getattr(self, "root", None) is not None:
            try:
                self.root.destroy()
            except tk.TclError:
                pass
            self.root = None
        gc.collect()

    def test_controls_scale_and_keyboard_are_inert(self):
        expected = ("Open ClipQR", "Phone connected", "Open received files",
                    "Stop receiving", "Quit")
        for dpi, dimensions in ((96, (221, 166)), (144, (332, 249)),
                                (192, (442, 332))):
            self.menu.show(40, 40, dpi=dpi)
            self.root.update_idletasks()
            self.root.update()
            self.assertEqual((self.menu.window.winfo_width(),
                              self.menu.window.winfo_height()), dimensions)
            controls = _labels(self.menu.window)
            self.assertEqual(tuple(controls), expected)
            self.assertIsNone(self.menu.callbacks[1], "Phone connected must be inert")
            self.menu.window.event_generate("<Escape>")
            self.root.update()
            for callback in self.callbacks.values():
                callback.assert_not_called()

    def test_focus_out_closes_without_invoking_callbacks(self):
        self.menu.show(40, 40, dpi=96)
        self.root.update()
        self.menu.window.event_generate("<FocusOut>")
        self.root.update()
        for callback in self.callbacks.values():
            callback.assert_not_called()

    def test_keyboard_navigation_skips_inert_status_row(self):
        self.menu.show(40, 40, dpi=96)
        self.root.update()
        self.assertEqual(self.menu._selected, 0)
        self.menu.window.event_generate("<Down>")
        self.root.update()
        self.assertEqual(self.menu._selected, 2)
        self.menu.window.event_generate("<Up>")
        self.root.update()
        self.assertEqual(self.menu._selected, 0)
        self.menu.window.event_generate("<Down>")
        self.root.update()
        self.menu.window.event_generate("<Return>")
        self.root.update()
        self.callbacks["folder"].assert_called_once_with()
        self.callbacks["open"].assert_not_called()
        self.callbacks["stop"].assert_not_called()
        self.callbacks["quit"].assert_not_called()

    def test_tray_host_right_click_routes_to_connected_menu(self):
        from unittest.mock import patch

        import clipqr_tray
        host = clipqr_tray.TrayHost(self.root)
        self.addCleanup(host.stop)
        host._receive_active = True
        with patch.object(clipqr_tray, "_notify_icon_rect", return_value=(None, (100, 500))):
            icon = host._create_icon()
            icon._on_notify(0, 0x0205)
        action, payload = host._actions.get_nowait()
        self.assertEqual(action, "connected_menu")
        self.assertEqual(payload, (None, (100, 500)))
        host._actions.put((action, payload))
        host._drain()
        self.root.update_idletasks()
        self.root.update()
        self.assertIsNotNone(host._connected_menu)
        self.assertTrue(host._connected_menu.window.winfo_ismapped())
        host._connected_menu.close()

        host._receive_active = False
        called = []
        icon_base = type(icon).__mro__[1]
        with patch.object(icon_base, "_on_notify", lambda self_i, w, l: called.append((w, l))):
            icon._on_notify(0, 0x0205)
        self.assertEqual(called, [(0, 0x0205)])


if __name__ == "__main__":
    unittest.main()
