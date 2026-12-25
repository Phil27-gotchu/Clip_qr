"""Offline tests for the desktop widget's adapters and lifecycle contracts."""
import importlib.machinery
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("clipqr_gui_test", str(ROOT / "clipqr_gui.py"))
spec = importlib.util.spec_from_loader(loader.name, loader)
gui = importlib.util.module_from_spec(spec)
loader.exec_module(gui)


class LocalShareTests(unittest.TestCase):
    def test_start_validates_and_starts_server_on_daemon_worker(self):
        clipqr = Mock()
        path = Path("fixture.txt")
        resolved = Path("resolved.txt")
        clipqr.validate_share_file.return_value = (resolved, 3, "text/plain")
        clipqr.lan_ipv4.return_value = "192.168.1.10"
        server = clipqr.ShareServer.return_value
        server.share_url = "http://192.168.1.10:1234/token"
        server.serve_forever = Mock()
        share = gui.LocalShare(clipqr)

        with patch("clipqr_lan.verify_local_share"):
            result = share.start(path)

        self.assertEqual(result, server.share_url)
        clipqr.validate_share_file.assert_called_once_with(path)
        clipqr.ShareServer.assert_called_once_with("192.168.1.10", resolved, 3, "text/plain")
        self.assertTrue(share.thread.daemon)
        self.assertEqual(share.path, resolved)
        # Never execute a network-serving thread in an offline test.
        share.thread = None

    def test_no_lan_address_raises_and_does_not_create_server(self):
        clipqr = Mock()
        clipqr.validate_share_file.return_value = (Path("x"), 1, "x/test")
        clipqr.lan_ipv4.return_value = None
        clipqr.ClipQRError = RuntimeError
        with self.assertRaisesRegex(RuntimeError, "No local"):
            gui.LocalShare(clipqr).start("x")
        clipqr.ShareServer.assert_not_called()

    def test_stop_is_idempotent_and_closes_server(self):
        clipqr = Mock()
        share = gui.LocalShare(clipqr)
        server = Mock()
        thread = Mock()
        share.server, share.thread = server, thread
        share.stop()
        share.stop()
        server.shutdown.assert_called_once_with()
        server.server_close.assert_called_once_with()
        thread.join.assert_called_once_with(2)
        self.assertIsNone(share.url)


class WidgetBehaviorTests(unittest.TestCase):
    def bare_widget(self):
        widget = gui.ClipQRWidget.__new__(gui.ClipQRWidget)
        widget._ui_queue = gui.queue.SimpleQueue()
        return widget

    def test_worker_post_carries_kwargs_for_lan_render(self):
        widget = self.bare_widget()
        called = []
        def receiver(value, **_kwargs):
            called.append(value)
        widget._post(receiver, "ready", link="http://fixture.invalid/x", lan=True)
        callback, args, kwargs = widget._ui_queue.get_nowait()
        callback(*args, **kwargs)
        self.assertEqual(called, ["ready"])
        self.assertEqual(kwargs, {"link": "http://fixture.invalid/x", "lan": True})

    def test_copy_link_uses_displayed_link_not_hidden_lan_share(self):
        widget = self.bare_widget()
        widget.share = Mock(url="http://lan.invalid/file")
        widget._current_link = None
        widget.clipboard_clear = Mock()
        widget.clipboard_append = Mock()
        widget._status = Mock()
        widget.copy_link()
        widget.clipboard_clear.assert_not_called()
        widget.clipboard_append.assert_not_called()
        widget._current_link = "https://shown.invalid/result"
        widget.copy_link()
        widget.clipboard_append.assert_called_once_with("https://shown.invalid/result")

    def test_picker_flag_is_reset_and_tray_focus_restored(self):
        widget = self.bare_widget()
        widget.tray = True
        widget.winfo_viewable = Mock(return_value=True)
        widget.after_idle = Mock()
        widget.focus_force = Mock()
        with patch.object(gui.filedialog, "askopenfilename", side_effect=OSError("picker failed")):
            with self.assertRaises(OSError):
                widget._pick_file("fixture")
        self.assertFalse(widget.dialog_open)
        widget.after_idle.assert_called_once_with(widget.focus_force)

    def test_online_result_is_retained_and_copied(self):
        widget = self.bare_widget()
        widget._busy = True
        widget._set_actions_enabled = Mock()
        widget._render = Mock()
        widget._online_done("https://host.invalid/token", "Host", "7 days")
        self.assertFalse(widget._busy)
        self.assertEqual(widget._online_result, ("https://host.invalid/token", "Host", "7 days"))
        widget._render.assert_called_once_with(
            "https://host.invalid/token", "Uploaded via Host. Retention: 7 days",
            "https://host.invalid/token", link="https://host.invalid/token",
        )

    def test_hidden_render_updates_activity_without_touching_display(self):
        widget = self.bare_widget()
        widget._popup_hidden = True
        widget._closed = False
        widget._busy = False
        widget.share = Mock(url=None)
        widget.on_activity = Mock()

        widget._render("Hidden content", "must not display")
        widget.on_activity.assert_called_once_with(False)

        widget.share.url = "http://lan.invalid/share"
        widget._render("Hidden LAN", "must remain hidden")
        self.assertEqual(widget.on_activity.call_args_list[-1].args, (True,))

    def test_shutdown_releases_tk_variables_and_images_on_main_thread(self):
        import tkinter as tk

        from PIL import Image, ImageTk

        try:
            widget = gui.ClipQRWidget(clipqr=gui.load_clipqr(), tray=True)
        except tk.TclError as error:
            self.skipTest(f"Tk display is unavailable: {error}")
        link_var = widget.link_var
        wifi_var = tk.StringVar(master=widget, value="WPA")
        remember_var = tk.BooleanVar(master=widget, value=False)
        qr_img = ImageTk.PhotoImage(Image.new("RGB", (8, 8), "white"), master=widget)
        recv_img = ImageTk.PhotoImage(Image.new("RGB", (8, 8), "white"), master=widget)
        widget._wifi_security = wifi_var
        widget._receive_remember_var = remember_var
        widget._qr_image = qr_img
        widget._receive_qr = recv_img

        widget.shutdown()

        for var in (link_var, wifi_var, remember_var):
            self.assertIsNone(var._tk)
            self.assertIsNone(var._root)
        for img in (qr_img, recv_img):
            self.assertIsNone(getattr(img, "_PhotoImage__photo").name)
        self.assertIsNone(widget.link_var)
        self.assertIsNone(widget._wifi_security)
        self.assertIsNone(widget._receive_remember_var)
        self.assertIsNone(widget._qr_image)
        self.assertIsNone(widget._receive_qr)


if __name__ == "__main__":
    unittest.main()
