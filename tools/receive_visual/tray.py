"""Capture the production tray menu as an isolated native Windows popup.

Run with ``uv run --isolated --with-requirements requirements-windows.txt
python -B tools/receive_visual/tray.py`` from the repository root.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import sys
import tkinter as tk
from ctypes import wintypes
from pathlib import Path

from PIL import ImageGrab

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "build" / "receive-visual"


def _item_value(value, item):
    return value(item) if callable(value) else value


def native_clone_main():
    if sys.platform != "win32":
        raise OSError("Native tray-menu capture requires Windows")

    sys.path.insert(0, str(ROOT))
    import clipqr_gui
    from clipqr_tray import TrayHost

    # Construct the production menu without starting pystray or registering
    # anything with Explorer. These callbacks are never invoked.
    widget = clipqr_gui.ClipQRWidget(tray=True, clipqr=clipqr_gui.load_clipqr())
    host = None
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT,
                                   ctypes.c_size_t, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.TrackPopupMenuEx.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int,
                                        ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
    user32.TrackPopupMenuEx.restype = wintypes.UINT
    gdi32.GetStockObject.argtypes = [ctypes.c_int]
    gdi32.GetStockObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.GetTextExtentPoint32W.argtypes = [
        wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.SIZE)
    ]
    gdi32.GetTextExtentPoint32W.restype = wintypes.BOOL
    hwnd = menu = None
    timer_callback = None
    captured = {}
    try:
        host = TrayHost(widget)
        icon = host._create_icon()
        # Capture the connected-state production menu; _create_icon's default
        # inactive state intentionally exposes only Quit.
        host._receive_active = True
        entries = []
        for item in icon.menu.items:
            if _item_value(item.visible, item):
                entries.append((str(item.text), bool(_item_value(item.enabled, item))))

        OUT.mkdir(parents=True, exist_ok=True)
        menu = user32.CreatePopupMenu()
        if not menu:
            raise ctypes.WinError(ctypes.get_last_error())
        for index, (text, enabled) in enumerate(entries):
            flags = 0x0000 | (0x0002 if not enabled else 0)  # MF_STRING / MF_GRAYED
            if not user32.AppendMenuW(menu, flags, index + 1, text):
                raise ctypes.WinError(ctypes.get_last_error())

        # A private, hidden owner window; no tray icon, Explorer, or global
        # input injection. The cloned menu carries no production callbacks.
        hwnd = user32.CreateWindowExW(
            0, "STATIC", "ClipQR isolated menu capture", 0,
            0, 0, 1, 1, None, None, None, None,
        )
        if not hwnd:
            raise ctypes.WinError(ctypes.get_last_error())

        user32.GetMenuItemCount.restype = ctypes.c_int
        user32.GetMenuItemRect.argtypes = [wintypes.HWND, wintypes.HMENU,
                                           wintypes.UINT, ctypes.POINTER(wintypes.RECT)]
        user32.GetMenuItemRect.restype = wintypes.BOOL

        def capture_and_close(_hwnd, _msg, _timer, _time):
            rows = []
            for i, (text, _enabled) in enumerate(entries):
                row = wintypes.RECT()
                if user32.GetMenuItemRect(hwnd, menu, i, ctypes.byref(row)):
                    rows.append((text, row))
            if rows:
                box = (min(row.left for _, row in rows), min(row.top for _, row in rows),
                       max(row.right for _, row in rows), max(row.bottom for _, row in rows))
                for text, row in rows:
                    # Native system menu font (measurement is approximate).
                    hdc = user32.GetDC(hwnd)
                    old = gdi32.SelectObject(hdc, gdi32.GetStockObject(17))  # DEFAULT_GUI_FONT
                    size = wintypes.SIZE()
                    gdi32.GetTextExtentPoint32W(hdc, text, len(text), ctypes.byref(size))
                    gdi32.SelectObject(hdc, old)
                    user32.ReleaseDC(hwnd, hdc)
                    nodes.append({
                        "text": text, "x": row.left - box[0], "y": row.top - box[1],
                        "w": row.right - row.left, "h": row.bottom - row.top,
                        "size": size.cy,
                    })
                image = ImageGrab.grab(bbox=box, all_screens=True)
                image.save(OUT / "tray.png")
                captured.update(width=box[2] - box[0], height=box[3] - box[1],
                                nodes=nodes, visual="native cloned Win32 popup")
            user32.PostMessageW(hwnd, 0x001F, 0, 0)  # WM_CANCELMODE, own HWND only

        nodes = []
        timer_callback = ctypes.WINFUNCTYPE(
            None, wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.DWORD
        )(capture_and_close)
        user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT,
                                    ctypes.c_void_p]
        user32.SetTimer(hwnd, 1, 700, timer_callback)
        user32.TrackPopupMenuEx(menu, 0x0100, 40, 40, hwnd, None)  # TPM_RETURNCMD
        if not captured:
            raise RuntimeError("Native popup closed before its own capture timer ran")

        (OUT / "tray.json").write_text(json.dumps(
            {"windows-11": {
                **captured,
                "menuEvidence": [
                    {"text": text, "enabled": enabled} for text, enabled in entries
                ],
                "visualVerification": (
                    "Native Win32 popup clone of active production pystray labels; "
                    "not a direct screenshot of pystray's menu."
                ),
            }}, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
        print(f"Captured isolated native menu to {OUT}")
        return 0
    finally:
        if hwnd:
            user32.KillTimer(hwnd, 1)
        if menu:
            user32.DestroyMenu(menu)
        if hwnd:
            user32.DestroyWindow(hwnd)
        if host:
            host.stop()
        widget.shutdown()


def main():
    """Capture the real connected-state menu rendered by the production Tk module."""
    if sys.platform != "win32":
        raise OSError("Native tray-menu capture requires Windows")
    sys.path.insert(0, str(ROOT))
    from clipqr_receive.tray_menu import ConnectedMenu
    root = tk.Tk()
    root.attributes("-alpha", 0)
    root.deiconify()
    menu = None
    try:
        menu = ConnectedMenu(
            root, on_open=lambda: None, on_folder=lambda: None,
            on_stop=lambda: None, on_quit=lambda: None,
        )
        menu.show(40, 40, dpi=96)
        root.update_idletasks()
        root.update()
        window = menu.window
        width, height = window.winfo_width(), window.winfo_height()
        if (width, height) != (221, 166):
            raise RuntimeError(f"Expected 221x166 menu at 96 DPI, got {width}x{height}")
        labels = []
        for child in window.winfo_children():
            _collect_labels(child, window, labels)
        OUT.mkdir(parents=True, exist_ok=True)
        ImageGrab.grab(window=window.winfo_id()).save(OUT / "tray.png")
        (OUT / "tray.json").write_text(json.dumps({
            "windows-11": {
                "width": width, "height": height, "nodes": labels,
                "menuEvidence": [
                    {"text": text, "enabled": text != "Phone connected"}
                    for text in ("Open ClipQR", "Phone connected", "Open received files",
                                 "Stop receiving", "Quit")
                ],
                "visual": "direct screenshot of production ConnectedMenu",
            },
        }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Captured production connected menu to {OUT}")
        return 0
    finally:
        if menu is not None:
            menu.close()
        root.destroy()


def _collect_labels(parent, origin, output):
    from tkinter import font as tkfont
    for child in parent.winfo_children():
        try:
            text = str(child.cget("text"))
        except (tk.TclError, KeyError):
            text = ""
        if text and child.winfo_ismapped():
            try:
                font = tkfont.Font(root=origin, font=child.cget("font"))
                points = int(font.actual("size"))
                size = abs(points) if points < 0 else round(origin.winfo_fpixels(f"{points}p"), 2)
                width, height = font.measure(text), font.metrics("linespace")
            except (tk.TclError, TypeError, ValueError):
                size = 0
                width, height = child.winfo_width(), child.winfo_height()
            output.append({
                "text": text, "x": child.winfo_rootx() - origin.winfo_rootx(),
                "y": child.winfo_rooty() - origin.winfo_rooty() + (child.winfo_height() - height) / 2,
                "w": width, "h": height, "size": size,
            })
        _collect_labels(child, origin, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native-clone-audit", action="store_true",
                        help="run the legacy cloned Win32 popup audit instead")
    parser.add_argument("--light", action="store_true",
                        help="render the production menu with the light palette for the Figma frame")
    args = parser.parse_args()
    if args.native_clone_audit:
        raise SystemExit(native_clone_main())
    if args.light:
        from unittest.mock import patch

        sys.path.insert(0, str(ROOT))
        with patch("clipqr_receive.tray_menu._is_dark_mode", return_value=False):
            raise SystemExit(main())
    raise SystemExit(main())
