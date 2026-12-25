"""Small, optional system-tray host for the ClipQR Tk window."""

import argparse
import ctypes
import queue
import sys
import threading


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", RECT),
                ("rcWork", RECT), ("dwFlags", ctypes.c_ulong)]


class NOTIFYICONIDENTIFIER(ctypes.Structure):
    # Windows SDK layout: DWORD, HWND, UINT, GUID. ctypes applies native
    # pointer alignment (including the 8-byte alignment on Win64).
    _fields_ = [("cbSize", ctypes.c_ulong), ("hWnd", ctypes.c_void_p),
                ("uID", ctypes.c_uint), ("guidItem", ctypes.c_byte * 16)]


class _Visibility:
    """pystray predicate that remains false in legacy static menu probes."""
    def __init__(self, host, expected):
        self.host, self.expected = host, expected

    def __bool__(self):
        return False

    def __call__(self, _item=None):
        return self.host._receive_active is self.expected


# 16x16 raster of resources/qr-code-symbolic.svg (filled cells).
_MASK = (
    "0000000000000000", "0111110010111110", "0111110100111110",
    "0110110010110110", "0111110110111110", "0111110110111110",
    "0000000000000000", "0101110111001110", "0010110101001100",
    "0000000111010100", "0111110100101000", "0111110001000010",
    "0110110110101110", "0111110110001100", "0111110101001010",
    "0000000000000000",
)

def _light_taskbar():
    if sys.platform != "win32":
        return True
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return bool(winreg.QueryValueEx(key, "SystemUsesLightTheme")[0])
    except (OSError, ImportError):
        return True


def _work_area(root, icon_rect=None, event_point=None):
    """Windows work area for the monitor containing the tray icon/activation."""
    if sys.platform != "win32":
        return None
    point = POINT()
    user32 = ctypes.windll.user32
    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.GetCursorPos.restype = ctypes.c_int
    user32.MonitorFromPoint.argtypes = [POINT, ctypes.c_ulong]
    user32.MonitorFromPoint.restype = ctypes.c_void_p
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MONITORINFO)]
    user32.GetMonitorInfoW.restype = ctypes.c_int
    if icon_rect:
        point.x = (icon_rect[0] + icon_rect[2]) // 2
        point.y = (icon_rect[1] + icon_rect[3]) // 2
    elif event_point:
        point.x, point.y = event_point
    elif not user32.GetCursorPos(ctypes.byref(point)):
        return None
    monitor = user32.MonitorFromPoint(point, 2)
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(info)
    if not monitor or not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return None
    r = info.rcWork
    return r.left, r.top, r.right, r.bottom


def _monitor_dpi(icon_rect=None, event_point=None):
    if sys.platform != "win32":
        return 96
    try:
        point = POINT()
        if icon_rect:
            point.x = (icon_rect[0] + icon_rect[2]) // 2
            point.y = (icon_rect[1] + icon_rect[3]) // 2
        elif event_point:
            point.x, point.y = event_point
        else:
            return 96
        user32 = ctypes.windll.user32
        user32.MonitorFromPoint.argtypes = [POINT, ctypes.c_ulong]
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        monitor = user32.MonitorFromPoint(point, 2)
        if not monitor:
            return 96
        shcore = ctypes.windll.shcore
        shcore.GetDpiForMonitor.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint)]
        shcore.GetDpiForMonitor.restype = ctypes.c_long
        xdpi, ydpi = ctypes.c_uint(), ctypes.c_uint()
        if shcore.GetDpiForMonitor(monitor, 0, ctypes.byref(xdpi),
                                   ctypes.byref(ydpi)) == 0:
            return xdpi.value
    except (AttributeError, OSError, ctypes.ArgumentError):
        pass
    return 96


def _enable_per_monitor_dpi():
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except (AttributeError, OSError, ctypes.ArgumentError):
            pass


def _round_windows_corners(root):
    if sys.platform == "win32":
        try:
            raw_hwnd = root.winfo_id()
            if not isinstance(raw_hwnd, int) or not raw_hwnd:
                return
            user32 = ctypes.windll.user32
            user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            user32.GetAncestor.restype = ctypes.c_void_p
            hwnd = user32.GetAncestor(ctypes.c_void_p(raw_hwnd), 2)
            if not hwnd:
                return
            preference = ctypes.c_int(2)  # DWMWCP_ROUND
            set_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute
            set_attribute.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                      ctypes.c_void_p, ctypes.c_uint]
            set_attribute.restype = ctypes.c_long
            set_attribute(hwnd, 33, ctypes.byref(preference), ctypes.sizeof(preference))
        except (AttributeError, OSError, ctypes.ArgumentError):
            pass


def _notify_icon_rect(icon):
    """Return (icon_rect, event_point) in physical screen pixels, if available."""
    if sys.platform != "win32" or not getattr(icon, "_hwnd", None):
        return None, None
    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    identifier = NOTIFYICONIDENTIFIER()
    identifier.cbSize = ctypes.sizeof(identifier)
    identifier.hWnd = icon._hwnd
    identifier.uID = id(icon)  # pystray._win32.Icon._message uses hID=id(self)
    rect = RECT()
    shell32.Shell_NotifyIconGetRect.argtypes = [ctypes.POINTER(NOTIFYICONIDENTIFIER),
                                                ctypes.POINTER(RECT)]
    shell32.Shell_NotifyIconGetRect.restype = ctypes.c_long
    if shell32.Shell_NotifyIconGetRect(ctypes.byref(identifier), ctypes.byref(rect)) == 0:
        event = (rect.left, rect.top, rect.right, rect.bottom)
        return event, ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
    # WM_LBUTTONUP callback executes on pystray's window thread. GetMessagePos
    # retrieves the message position even when Explorer's overflow is involved.
    pos = user32.GetMessagePos()
    x, y = pos & 0xffff, (pos >> 16) & 0xffff
    if x >= 0x8000: x -= 0x10000
    if y >= 0x8000: y -= 0x10000
    point = (x, y)
    if not pos:
        p = POINT()
        if user32.GetCursorPos(ctypes.byref(p)):
            point = (p.x, p.y)
    return None, point


def icon_image(size=256, light_taskbar=True, active=False):
    """Return the tray/ICO artwork without importing Tk or pystray."""
    from PIL import Image, ImageDraw

    size = max(16, int(size))
    # Dark pixels are used on a light taskbar; invert for dark taskbars.
    fg = (32, 32, 32, 255) if light_taskbar else (245, 245, 245, 255)
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    cell = size / 16
    for y, row in enumerate(_MASK):
        for x, value in enumerate(row):
            if value == "1":
                draw.rectangle((round(x * cell), round(y * cell),
                                round((x + 1) * cell) - 1,
                                round((y + 1) * cell) - 1), fill=fg)
    if active:
        radius = max(2, size // 16)
        draw.ellipse((size - 3 * radius, size - 3 * radius,
                      size - radius, size - radius), fill=(40, 190, 80, 255))
    return image


class TrayHost:
    """Run pystray on its own thread and marshal all Tk work to Tk's thread."""

    def __init__(self, widget, root=None):
        self.widget = widget
        self.root = widget if root is None else root
        self._actions = queue.Queue()
        self._active = False
        self._receive_active = False
        self._stopping = False
        self._icon = None
        self._connected_menu = None
        self._thread = None
        self._work_area = None
        self._icon_rect = None
        self._event_point = None
        self._dpi = 96
        self._last_size = None
        self._drain_after = None
        self._focus_after = None
        if self.root is None:
            raise ValueError("TrayHost requires the widget's Tk root")
        self.root.overrideredirect(True)
        self.root.bind("<FocusOut>", self._focus_out, add="+")
        self.root.bind("<Configure>", self._on_configure, add="+")
        self._drain_after = self.root.after(40, self._drain)

    def _focus_out(self, _event=None):
        # Defer until Tk has assigned focus to an owned file/confirmation dialog.
        if not self._stopping and self._focus_after is None:
            self._focus_after = self.root.after(120, self._hide_if_unfocused)

    def _hide_if_unfocused(self):
        self._focus_after = None
        if self._stopping:
            return
        if getattr(self.widget, "dialog_open", False):
            return
        receiver = getattr(self.widget, "receiving_active", None)
        if receiver and receiver() and getattr(self.widget, "_receive_view", "") in (
            "preparing", "scan", "approve"
        ):
            return
        try:
            focus = self.root.focus_get()
        except __import__("tkinter").TclError:
            self.widget.close()
            return
        if focus is None:
            self.widget.close()
        # Any other focused toplevel is a native/owned dialog; leave it alone.

    def _position_popup(self, area=None, size=None):
        width, height = size or (self.root.winfo_width(), self.root.winfo_height())
        area = area or self._work_area
        if area:
            left, top, right, bottom = area
            gap = max(1, round(9 * self._dpi / 96))
            if self._icon_rect:
                il, it, ir, ib = self._icon_rect
                x = (il + ir - width) // 2
                y = it - gap - height
                if y < top:
                    y = min(max(top, ib + gap), bottom - height)
            else:
                px, py = self._event_point or (right, bottom)
                x = px - width // 2
                y = py - gap - height
                if y < top:
                    y = py + gap
            x = min(max(left, x), max(left, right - width))
            y = min(max(top, y), max(top, bottom - height))
            self.root.geometry(f"+{x}+{y}")

    def _on_configure(self, event):
        if event.widget is not self.root:
            return
        size = (event.width, event.height)
        if size == self._last_size:
            return
        self._last_size = size
        if self._work_area is not None and self.root.winfo_viewable():
            self._position_popup(self._work_area, size)

    def start(self):
        self._icon = self._create_icon()
        self._thread = threading.Thread(target=self._icon.run, daemon=True)
        self._thread.start()

    def _create_icon(self):
        """Create the pystray icon without starting its event loop."""
        import pystray
        def queued(action):
            return lambda icon=None, item=None: self._actions.put((action, None))
        menu = pystray.Menu(
            pystray.MenuItem("Show", self._show, default=True, visible=False),
            pystray.MenuItem("Open ClipQR", queued("open"), default=True,
                             visible=_Visibility(self, True)),
            pystray.MenuItem("Phone connected", lambda *_: None,
                             enabled=False, visible=_Visibility(self, True)),
            pystray.MenuItem("Open received files", queued("folder"),
                             visible=_Visibility(self, True)),
            pystray.MenuItem("Stop receiving", queued("stop"),
                             visible=_Visibility(self, True)),
            pystray.MenuItem("Quit", self._quit),
        )
        icon_cls = pystray.Icon
        if sys.platform == "win32" and isinstance(icon_cls, type) and hasattr(icon_cls, "_on_notify"):
            host = self

            class _ConnectedAwareIcon(icon_cls):
                def _on_notify(self, wparam, lparam):
                    if lparam == 0x0205 and host._receive_active and not host._stopping:
                        rect, point = _notify_icon_rect(self)
                        host._actions.put(("connected_menu", (rect, point)))
                        return
                    return super()._on_notify(wparam, lparam)

            icon_cls = _ConnectedAwareIcon
        return icon_cls("ClipQR", icon_image(64, _light_taskbar()), "ClipQR", menu)

    def _quit(self, icon=None, item=None):
        self._actions.put(("quit", None))

    def _show(self, icon=None, item=None):
        if not self._stopping and getattr(self.widget, "dialog_open", False) is not True:
            rect, point = _notify_icon_rect(icon) if icon is not None else (None, None)
            self._actions.put(("show", (rect, point)))

    def set_active(self, active):
        if not self._stopping:
            self._actions.put(("active", bool(active)))

    def _drain(self):
        self._drain_after = None
        if self._stopping:
            return
        while True:
            try:
                action, value = self._actions.get_nowait()
            except queue.Empty:
                break
            if self._stopping:
                break
            if action == "show":
                if getattr(self.widget, "dialog_open", False) is True:
                    continue
                self._icon_rect, self._event_point = value or (None, None)
                self._work_area = _work_area(self.root, self._icon_rect, self._event_point)
                self._dpi = _monitor_dpi(self._icon_rect, self._event_point)
                setter = getattr(self.widget, "set_dpi", None)
                if setter:
                    setter(self._dpi)
                try:
                    self.root.attributes("-topmost", True)
                except __import__("tkinter").TclError:
                    pass
                try:
                    self.root.attributes("-alpha", 0.0)
                except __import__("tkinter").TclError:
                    pass
                from clipqr_receive.win11_polish import (
                    apply_win11_chrome,
                    fade_in,
                    is_dark_color,
                )
                self.widget.show_popup()
                self.root.update_idletasks()
                colors = getattr(getattr(self.widget, "ui", None), "colors", None)
                if not isinstance(colors, dict):
                    colors = {}
                bg = colors.get("bg", "#f7f9fc")
                apply_win11_chrome(
                    self.root,
                    dark=is_dark_color(bg),
                    border_hex=colors.get("border"),
                )
                self._position_popup(self._work_area)
                fade_in(self.root, duration_ms=110)
                self.root.focus_force()
            elif action == "connected_menu":
                if not self._receive_active or getattr(self.widget, "dialog_open", False) is True:
                    continue
                icon_rect, event_point = value or (None, None)
                dpi = _monitor_dpi(icon_rect, event_point)
                if icon_rect:
                    ax = (icon_rect[0] + icon_rect[2]) // 2
                    ay = icon_rect[1]
                elif event_point:
                    ax, ay = event_point
                else:
                    area = _work_area(self.root)
                    ax, ay = (area[2] - 24, area[3] - 8) if area else (40, 40)
                try:
                    if self._connected_menu is None:
                        from clipqr_receive.tray_menu import ConnectedMenu
                        self._connected_menu = ConnectedMenu(
                            self.root,
                            on_open=lambda: self._actions.put(("open", None)),
                            on_folder=lambda: self._actions.put(("folder", None)),
                            on_stop=lambda: self._actions.put(("stop", None)),
                            on_quit=self._quit,
                        )
                    self._connected_menu.show(ax, ay, dpi=dpi, anchor_above=True)
                except Exception:
                    pass
            elif action == "active":
                if value == self._active:
                    continue
                self._active = value
                if self._icon is not None:
                    receiver = getattr(self.widget, "receiving_active", None)
                    self._receive_active = bool(receiver and receiver())
                    if not self._receive_active and self._connected_menu is not None:
                        self._connected_menu.close()
                    self._icon.title = ("ClipQR — phone connected" if self._receive_active
                                        else "ClipQR — sharing" if value else "ClipQR")
                    self._icon.icon = icon_image(64, _light_taskbar(), active=value)
            elif action == "open":
                if self._receive_active:
                    self.widget._popup_hidden = False
                    self.widget._receive_view = "recent" if self.widget._receive_items else "connected"
                    self.widget._display_receive_view()
                    self.widget.deiconify()
                    self.root.focus_force()
                else:
                    self.widget.show_popup()
            elif action == "folder":
                from clipqr_receive.windows import open_folder
                open_folder(getattr(self.widget, "_receive_folder", None))
            elif action == "stop":
                self.widget.stop_receiving()
            elif action == "quit":
                self.stop()
                self.widget.shutdown()
                return
        if not self._stopping:
            self._drain_after = self.root.after(40, self._drain)

    def stop(self):
        self._stopping = True
        import tkinter
        for attr in ("_drain_after", "_focus_after"):
            after_id = getattr(self, attr)
            setattr(self, attr, None)
            if after_id is not None:
                try:
                    self.root.after_cancel(after_id)
                except tkinter.TclError:
                    pass
        while True:
            try:
                self._actions.get_nowait()
            except queue.Empty:
                break
        if self._connected_menu is not None:
            self._connected_menu.close()
        if self._icon is not None:
            self._icon.stop()


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke-test", action="store_true",
                        help="check packaged imports and QR/icon generation offline")
    parser.add_argument("--debug", action="store_true",
                        help="print detailed live debug logs to stderr")
    args = parser.parse_args(argv)
    if args.debug:
        from clipqr_receive import debug

        debug.enable(True)
        debug.trace("tray", "debug_enabled")
    if args.smoke_test:
        try:
            import clipqr_gui
            backend = clipqr_gui.load_clipqr()
            matrix = backend.qr_matrix("test")
            if not matrix:
                raise RuntimeError("ClipQR QR backend returned an empty matrix")
            from clipqr_wifi import wifi_payload
            from clipqr_assets import glyph
            wifi_payload(backend, "ClipQR smoke", "nopass", None)
            for name in ("qr", "back", "close", "clipboard", "folder", "link", "wifi", "chevron", "copy", "save"):
                if not glyph(name, 16, "#005fb8").getbbox():
                    raise RuntimeError(f"Empty flyout glyph: {name}")
            widget = clipqr_gui.ClipQRWidget(tray=True, clipqr=backend)
            host = None
            try:
                host = TrayHost(widget)
                widget.on_activity = host.set_active
                icon = host._create_icon()
                if widget.winfo_viewable():
                    raise RuntimeError("Tray widget unexpectedly became visible")
                visible_items = []
                for item in icon.menu.items:
                    shown = item.visible(icon) if callable(item.visible) else item.visible
                    if shown:
                        visible_items.append(item.text)
                if visible_items != ["Quit"]:
                    raise RuntimeError(f"Unexpected visible tray menu entries: {visible_items!r}")
                icon()
                if host._actions.get_nowait() != ("show", (None, None)):
                    raise RuntimeError("Tray icon did not queue the Show action")
            finally:
                if host is not None:
                    host.stop()
                widget.shutdown()
            return 0
        except Exception:
            if sys.stderr is not None:
                import traceback
                traceback.print_exc(file=sys.stderr)
            return 1
    _enable_per_monitor_dpi()
    from clipqr_gui import ClipQRWidget
    widget = ClipQRWidget(tray=True)
    host = TrayHost(widget)
    widget.on_activity = host.set_active
    host.start()
    widget.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
