"""Windows 11 DWM polish helpers: rounded corners, shadows, dark mode, smooth motion."""

from __future__ import annotations

import ctypes
import os
import sys
import time
import tkinter as tk
from collections.abc import Callable


class _MARGINS(ctypes.Structure):
    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMWA_BORDER_COLOR = 34
_DWMWCP_ROUND = 2
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_APPWINDOW = 0x00040000
_SPI_GETWORKAREA = 0x0030
_SPI_GETCLIENTAREAANIMATION = 0x1042


def _hex_to_colorref(hex_color: str) -> int:
    text = hex_color.strip().lstrip("#")
    if len(text) != 6:
        return 0
    r = int(text[0:2], 16)
    g = int(text[2:4], 16)
    b = int(text[4:6], 16)
    return r | (g << 8) | (b << 16)


def is_dark_color(hex_color: str) -> bool:
    text = hex_color.strip().lstrip("#")
    if len(text) != 6:
        return False
    r, g, b = int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) < 128.0


def animations_enabled() -> bool:
    flag = os.environ.get("CLIPQR_DISABLE_ANIMATIONS", "").strip().lower()
    if flag in {"1", "true", "yes", "on"}:
        return False
    if sys.platform != "win32":
        return False
    try:
        enabled = ctypes.c_int(1)
        ok = ctypes.windll.user32.SystemParametersInfoW(
            _SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(enabled), 0
        )
        if ok:
            return bool(enabled.value)
    except (AttributeError, OSError, ctypes.ArgumentError):
        pass
    return True


def work_area_rect() -> tuple[int, int, int, int] | None:
    if sys.platform != "win32":
        return None
    try:
        rect = _RECT()
        ok = ctypes.windll.user32.SystemParametersInfoW(
            _SPI_GETWORKAREA, 0, ctypes.byref(rect), 0
        )
        if ok:
            return (rect.left, rect.top, rect.right, rect.bottom)
    except (AttributeError, OSError, ctypes.ArgumentError):
        pass
    return None


def apply_win11_chrome(
    window: tk.Misc,
    *,
    dark: bool,
    border_hex: str | None = None,
    toolwindow: bool = True,
) -> None:
    """Apply native Windows 11 rounded corners, border tint, dark mode, and shadow."""
    if sys.platform != "win32":
        return
    try:
        raw_hwnd = window.winfo_id()
        if not isinstance(raw_hwnd, int) or not raw_hwnd:
            return
        user32 = ctypes.windll.user32
        user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        user32.GetAncestor.restype = ctypes.c_void_p
        hwnd = user32.GetAncestor(ctypes.c_void_p(raw_hwnd), 2)
        if not hwnd:
            return

        dwmapi = ctypes.windll.dwmapi
        dwmapi.DwmSetWindowAttribute.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_uint,
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

        dark_val = ctypes.c_int(1 if dark else 0)
        dwmapi.DwmSetWindowAttribute(
            hwnd,
            _DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(dark_val),
            ctypes.sizeof(dark_val),
        )

        corner = ctypes.c_int(_DWMWCP_ROUND)
        dwmapi.DwmSetWindowAttribute(
            hwnd,
            _DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(corner),
            ctypes.sizeof(corner),
        )

        if border_hex:
            border_val = ctypes.c_uint(_hex_to_colorref(border_hex))
            dwmapi.DwmSetWindowAttribute(
                hwnd,
                _DWMWA_BORDER_COLOR,
                ctypes.byref(border_val),
                ctypes.sizeof(border_val),
            )

        margins = _MARGINS(1, 1, 1, 1)
        dwmapi.DwmExtendFrameIntoClientArea.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_MARGINS),
        ]
        dwmapi.DwmExtendFrameIntoClientArea.restype = ctypes.c_long
        dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))

        if toolwindow:
            get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
            get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
            get_long.restype = ctypes.c_ssize_t
            set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
            set_long.restype = ctypes.c_ssize_t
            style = get_long(hwnd, _GWL_EXSTYLE)
            updated = (style | _WS_EX_TOOLWINDOW) & ~_WS_EX_APPWINDOW
            if updated != style:
                set_long(hwnd, _GWL_EXSTYLE, updated)
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError, tk.TclError):
        pass


def _cancel_anim(window: tk.Misc) -> None:
    after_id = getattr(window, "_clipqr_anim_after", None)
    if after_id is not None:
        try:
            window.after_cancel(after_id)
        except tk.TclError:
            pass
        window._clipqr_anim_after = None


def fade_in(
    window: tk.Misc,
    *,
    duration_ms: int = 120,
    slide_px: int = 0,
    target_xy: tuple[int, int] | None = None,
    on_done: Callable[[], None] | None = None,
) -> None:
    """Smooth ease-out cubic fade/slide reveal respecting Windows animation settings."""
    _cancel_anim(window)
    if not animations_enabled() or duration_ms <= 0:
        try:
            if target_xy is not None:
                window.geometry(f"+{target_xy[0]}+{target_xy[1]}")
            window.attributes("-alpha", 1.0)
        except tk.TclError:
            pass
        if on_done is not None:
            on_done()
        return

    start = time.monotonic()
    duration_s = duration_ms / 1000.0
    try:
        if target_xy is not None and slide_px:
            window.geometry(f"+{target_xy[0]}+{target_xy[1] + slide_px}")
        elif target_xy is not None:
            window.geometry(f"+{target_xy[0]}+{target_xy[1]}")
        window.attributes("-alpha", 0.0)
    except tk.TclError:
        return

    def step() -> None:
        window._clipqr_anim_after = None
        try:
            if not window.winfo_exists():
                return
            t = min(1.0, (time.monotonic() - start) / duration_s)
            eased = 1.0 - (1.0 - t) ** 3
            window.attributes("-alpha", eased)
            if target_xy is not None and slide_px:
                cur_y = target_xy[1] + round(slide_px * (1.0 - eased))
                window.geometry(f"+{target_xy[0]}+{cur_y}")
            if t < 1.0:
                window._clipqr_anim_after = window.after(16, step)
            else:
                if target_xy is not None:
                    window.geometry(f"+{target_xy[0]}+{target_xy[1]}")
                window.attributes("-alpha", 1.0)
                if on_done is not None:
                    on_done()
        except tk.TclError:
            pass

    try:
        window._clipqr_anim_after = window.after(16, step)
    except tk.TclError:
        pass


def fade_out(
    window: tk.Misc,
    *,
    duration_ms: int = 80,
    on_done: Callable[[], None] | None = None,
) -> None:
    """Smooth fade-out honoring Windows animation settings."""
    _cancel_anim(window)
    if not animations_enabled() or duration_ms <= 0:
        if on_done is not None:
            on_done()
        return
    try:
        start_alpha = float(window.attributes("-alpha"))
    except (tk.TclError, ValueError, TypeError):
        start_alpha = 1.0
    if start_alpha <= 0.05:
        if on_done is not None:
            on_done()
        return
    start = time.monotonic()
    duration_s = duration_ms / 1000.0

    def step() -> None:
        window._clipqr_anim_after = None
        try:
            if not window.winfo_exists():
                return
            t = min(1.0, (time.monotonic() - start) / duration_s)
            window.attributes("-alpha", max(0.0, start_alpha * (1.0 - t)))
            if t < 1.0:
                window._clipqr_anim_after = window.after(16, step)
            elif on_done is not None:
                on_done()
        except tk.TclError:
            pass

    try:
        window._clipqr_anim_after = window.after(16, step)
    except tk.TclError:
        if on_done is not None:
            on_done()
