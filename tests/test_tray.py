import importlib.util
import contextlib
import ctypes
import io
from pathlib import Path
import queue
import sys
import types
import tkinter as tk
import unittest
from tk_pump import pump_tk
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("clipqr_tray_test", ROOT / "clipqr_tray.py")
tray = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tray)


class IconTests(unittest.TestCase):
    def test_icon_is_transparent_rgba_and_active_badge_changes_it(self):
        image = tray.icon_image(64)
        active = tray.icon_image(64, active=True)
        self.assertEqual(image.mode, "RGBA")
        self.assertEqual(image.size, (64, 64))
        self.assertNotEqual(image.tobytes(), active.tobytes())
        self.assertNotEqual(image.tobytes(), tray.icon_image(64, False).tobytes())


class TrayHostTests(unittest.TestCase):
    def setUp(self):
        self.root = Mock()
        self.widget = Mock()
        self.host = tray.TrayHost(self.widget, self.root)

    def test_callbacks_are_marshaled_to_tk_queue(self):
        self.host._show(None, None)
        self.host.set_active(True)
        with patch.object(tray, "_work_area", return_value=None), \
             patch.object(tray, "_round_windows_corners"):
            self.host._drain()
        self.widget.show_popup.assert_called_once_with()
        self.assertTrue(self.host._active)
        self.root.after.assert_called()

    def test_actual_tk_root_is_used_directly(self):
        try:
            widget = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display is unavailable: {error}")
        widget.withdraw()
        widget.show_popup = Mock()
        widget.shutdown = Mock()
        widget.close = Mock()
        widget.clipboard_get = Mock(return_value="offline clipboard fixture")
        host = tray.TrayHost(widget)
        self.addCleanup(widget.destroy)
        self.addCleanup(host.stop)
        self.assertIs(host.root, widget)
        self.assertTrue(widget.overrideredirect())
        host._show(None, None)
        with patch.object(tray, "_work_area", return_value=None), \
             patch.object(tray, "_round_windows_corners"):
            host._drain()
        widget.show_popup.assert_called_once_with()
        widget.clipboard_get.assert_not_called()

    def test_quit_shuts_down_widget_and_tray(self):
        self.host._icon = Mock()
        self.host._quit()
        self.host._drain()
        self.widget.shutdown.assert_called_once_with()
        self.host._icon.stop.assert_called_once_with()

    def test_darwin_start_runs_detached_on_the_calling_thread(self):
        icon = Mock()
        with patch.object(self.host, "_create_icon", return_value=icon), \
             patch.object(tray.sys, "platform", "darwin"), \
             patch.object(tray, "_macos_hide_dock") as hide, \
             patch.object(tray.threading, "Thread") as thread:
            self.host.start()
        icon.run_detached.assert_called_once()
        self.assertEqual(icon.run_detached.call_args.kwargs.get("setup")(icon), None)
        icon.run.assert_not_called()
        thread.assert_not_called()
        hide.assert_called()
        self.assertTrue(icon.visible)

    def test_non_darwin_start_keeps_the_background_tray_thread(self):
        icon = Mock()
        worker = Mock()
        with patch.object(self.host, "_create_icon", return_value=icon), \
             patch.object(tray.sys, "platform", "linux"), \
             patch.object(tray.threading, "Thread", return_value=worker) as thread:
            self.host.start()
        thread.assert_called_once()
        self.assertEqual(thread.call_args.kwargs.get("target"), icon.run)
        worker.start.assert_called_once_with()
        icon.run_detached.assert_not_called()

    def test_darwin_main_creates_tk_before_hiding_the_dock(self):
        order = []
        widget = Mock()
        host = Mock()
        gui = types.SimpleNamespace(ClipQRWidget=Mock(side_effect=lambda tray=True: order.append("tk") or widget))
        with patch.object(tray.sys, "platform", "darwin"), \
             patch.dict(sys.modules, {"clipqr_gui": gui}), \
             patch.object(tray, "_macos_hide_dock", side_effect=lambda: order.append("dock")), \
             patch.object(tray, "TrayHost", return_value=host):
            self.assertEqual(tray.main([]), 0)
        self.assertEqual(order[:2], ["tk", "dock"])
        host.start.assert_called_once_with()
        widget.mainloop.assert_called_once_with()
        host.stop.assert_called_once_with()

    def test_non_darwin_main_does_not_stop_the_tray_after_mainloop(self):
        widget = Mock()
        host = Mock()
        gui = types.SimpleNamespace(ClipQRWidget=Mock(return_value=widget))
        with patch.object(tray.sys, "platform", "win32"), \
             patch.dict(sys.modules, {"clipqr_gui": gui}), \
             patch.object(tray, "TrayHost", return_value=host):
            self.assertEqual(tray.main([]), 0)
        host.start.assert_called_once_with()
        widget.mainloop.assert_called_once_with()
        host.stop.assert_not_called()

    def test_resize_reanchors_only_for_changed_size_to_cached_area(self):
        self.host._work_area = (-1920, 0, 0, 1040)
        self.host._last_size = (240, 320)
        self.root.winfo_viewable.return_value = True
        with patch.object(self.host, "_position_popup") as position:
            self.host._on_configure(types.SimpleNamespace(widget=Mock(), width=240, height=999))
            position.assert_not_called()
            self.host._on_configure(types.SimpleNamespace(widget=self.root, width=240, height=320))
            position.assert_not_called()
            self.host._on_configure(types.SimpleNamespace(widget=self.root, width=240, height=360))
        position.assert_called_once_with((-1920, 0, 0, 1040), (240, 360))

    def test_position_uses_cached_negative_origin_area(self):
        self.root.winfo_width.return_value = 240
        self.root.winfo_height.return_value = 320
        with patch.object(tray.sys, "platform", "win32"):
            self.host._position_popup((-1920, 0, 0, 1040))
        self.root.geometry.assert_called_once_with("+-240+711")

    def test_native_notify_icon_rect_is_two_part_payload_and_queues_activation(self):
        icon = types.SimpleNamespace(_hwnd=123)
        def fill_rect(identifier_ptr, rect_ptr):
            identifier = ctypes.cast(
                identifier_ptr, ctypes.POINTER(tray.NOTIFYICONIDENTIFIER)).contents
            rect = ctypes.cast(rect_ptr, ctypes.POINTER(tray.RECT)).contents
            self.assertEqual(identifier.hWnd, 123)
            self.assertEqual(identifier.uID, ctypes.c_uint(id(icon)).value)
            rect.left, rect.top, rect.right, rect.bottom = -1800, 40, -1780, 60
            return 0
        shell = types.SimpleNamespace(Shell_NotifyIconGetRect=Mock(side_effect=fill_rect))
        with patch.object(tray, "sys", types.SimpleNamespace(platform="win32")), \
             patch.object(tray.ctypes, "windll", types.SimpleNamespace(shell32=shell,
                                                                        user32=Mock()),
                          create=True):
            self.host._show(icon, None)
        action, payload = self.host._actions.get_nowait()
        self.assertEqual(action, "show")
        self.assertEqual(payload, ((-1800, 40, -1780, 60), (-1790, 50)))

    def test_native_activation_fallback_decodes_signed_message_point_then_cursor(self):
        icon = types.SimpleNamespace(_hwnd=123)
        shell = types.SimpleNamespace(
            Shell_NotifyIconGetRect=Mock(return_value=1))
        user = Mock()
        packed = (0xFFF0 << 16) | 0xFFF8
        user.GetMessagePos.return_value = packed
        with patch.object(tray, "sys", types.SimpleNamespace(platform="win32")), \
             patch.object(tray.ctypes, "windll",
                          types.SimpleNamespace(shell32=shell, user32=user), create=True):
            self.assertEqual(tray._notify_icon_rect(icon), (None, (-8, -16)))
            user.GetMessagePos.return_value = 0
            def cursor(pointer):
                point = ctypes.cast(pointer, ctypes.POINTER(tray.POINT)).contents
                point.x, point.y = -1920, 640
                return 1
            user.GetCursorPos.side_effect = cursor
            self.assertEqual(tray._notify_icon_rect(icon), (None, (-1920, 640)))

    def test_rounding_ignores_non_integer_window_handles(self):
        user = Mock()
        with patch.object(tray, "sys", types.SimpleNamespace(platform="win32")), \
             patch.object(tray.ctypes, "windll", types.SimpleNamespace(user32=user),
                          create=True):
            tray._round_windows_corners(Mock(winfo_id=Mock(return_value=Mock())))
        user.GetAncestor.assert_not_called()

    def test_position_centers_above_icon_and_clamps_on_negative_monitor(self):
        self.root.winfo_width.return_value = 300
        self.root.winfo_height.return_value = 200
        self.host._dpi = 144
        self.host._icon_rect = (-1000, 300, -980, 320)
        with patch.object(tray.sys, "platform", "win32"):
            self.host._position_popup((-1200, 0, 0, 900))
        self.root.geometry.assert_called_once_with("+-1140+86")

    def test_position_fallback_uses_activation_point_and_reflows_on_height(self):
        self.root.winfo_width.return_value = 300
        self.root.winfo_height.return_value = 200
        self.host._dpi = 96
        self.host._event_point = (-120, 500)
        with patch.object(self.host, "_position_popup") as position:
            self.host._work_area = (-500, 0, 0, 700)
            self.root.winfo_viewable.return_value = True
            self.host._on_configure(types.SimpleNamespace(widget=self.root, width=300, height=250))
            position.assert_called_once_with((-500, 0, 0, 700), (300, 250))
        with patch.object(tray.sys, "platform", "win32"):
            self.host._position_popup((-500, 0, 0, 700), (300, 250))
        self.assertEqual(self.root.geometry.call_args.args[0], "+-300+241")

    def test_real_tk_height_changes_stay_above_synthetic_icon(self):
        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display is unavailable: {error}")
        root.withdraw()
        root.geometry("160x100")
        root.update_idletasks()
        host = tray.TrayHost(root)
        self.addCleanup(host.stop)
        self.addCleanup(root.destroy)
        area = (-1200, 0, 0, 900)
        host._work_area = area
        host._icon_rect = (-1000, 500, -980, 520)
        host._dpi = 192
        root.deiconify()
        root.update_idletasks()
        with patch.object(tray.sys, "platform", "win32"):
            host._position_popup(area, (160, 100))
            root.update_idletasks()
            short_y = root.winfo_rooty()
            self.assertGreaterEqual(short_y, area[1])
            self.assertLess(short_y + root.winfo_height(), 500)
            root.geometry("160x300")
            pump_tk(root)
            host._on_configure(types.SimpleNamespace(widget=root, width=160, height=300))
            pump_tk(root)
            tall_y = root.winfo_rooty()
            self.assertLess(tall_y, short_y, "taller popup must move up while remaining icon-anchored")
            self.assertLess(tall_y + root.winfo_height(), 500)

    def test_shutdown_ignores_late_tray_callbacks(self):
        scheduled = self.root.after.call_count
        self.host.stop()
        self.host._show(None, None)
        self.host.set_active(True)
        self.host._drain()
        self.widget.show_popup.assert_not_called()
        self.assertEqual(self.root.after.call_count, scheduled)

    def test_stop_cancels_drain_and_coalesced_focus_callbacks(self):
        self.host._drain_after = "drain-id"
        self.host._focus_out()
        self.host._focus_out()
        self.assertEqual(self.root.after.call_args_list[-1].args[0], 120)
        focus_id = self.host._focus_after
        self.host.stop()
        self.assertEqual(
            self.root.after_cancel.call_args_list,
            [unittest.mock.call("drain-id"), unittest.mock.call(focus_id)],
        )

    def test_create_icon_has_quit_only_visible_and_show_callback(self):
        def menu_item(text, action, **kwargs):
            kwargs.setdefault("visible", True)
            return types.SimpleNamespace(text=text, action=action, **kwargs)
        fake_pystray = types.SimpleNamespace(
            Menu=lambda *items: types.SimpleNamespace(items=items),
            MenuItem=menu_item,
            Icon=lambda name, image, title, menu: types.SimpleNamespace(
                name=name, image=image, title=title, menu=menu, run=Mock(), stop=Mock()),
        )
        with patch.dict(sys.modules, {"pystray": fake_pystray}), \
             patch.object(tray.sys, "platform", "win32"):
            icon = self.host._create_icon()
        visible = [item.text for item in icon.menu.items if item.visible]
        self.assertEqual(visible, ["Quit"])
        icon.menu.items[0].action(icon, icon.menu.items[0])
        self.assertEqual(self.host._actions.get_nowait(), ("show", (None, None)))

    @unittest.skipUnless(
        sys.platform == "win32" and importlib.util.find_spec("pystray") is not None,
        "real packaged tray smoke check requires Windows and pystray",
    )
    def test_windows_packaged_smoke_path(self):
        self.assertEqual(tray.main(["--smoke-test"]), 0)

    def test_smoke_failure_returns_nonzero_without_raising(self):
        backend = types.SimpleNamespace(qr_matrix=Mock(side_effect=RuntimeError("fixture failure")))
        gui = types.SimpleNamespace(load_clipqr=Mock(return_value=backend))
        stderr = io.StringIO()
        with patch.dict(sys.modules, {"clipqr_gui": gui}), contextlib.redirect_stderr(stderr):
            self.assertEqual(tray.main(["--smoke-test"]), 1)
        self.assertIn("fixture failure", stderr.getvalue())



if __name__ == "__main__":
    unittest.main()
