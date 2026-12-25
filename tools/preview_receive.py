"""Capture real Tk Receive flyout previews at requested DPI/theme combinations."""
from __future__ import annotations

import argparse
import importlib
import sys
import tempfile
import tkinter as tk
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import ImageGrab, ImageStat

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
clipqr_gui = importlib.import_module("clipqr_gui")
clipqr_qr = importlib.import_module("clipqr_qr")


THEMES = {
    "light": ({"bg": "#f7f9fc", "fg": "#20242b", "muted": "#4d596c",
              "accent": "#005fb8", "card": "#ffffff", "border": "#d6dde8",
              "header_tile": "#e7f1fc", "error": "#b42318"}, False),
    "dark": ({"bg": "#222b39", "fg": "#f5f7fc", "muted": "#b8c3d3",
              "accent": "#9dc8ff", "card": "#2e394a", "border": "#445269",
              "header_tile": "#303f56", "error": "#ffb4ab"}, False),
}
STATES = {
    "qr": ("scan", 397),
    "approval": ("approve", 336),
    "recent": ("recent", 394),
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(tempfile.gettempdir()) / "opencode" / "clipqr-receive-preview",
        help="output directory (default: approved OpenCode temp)",
    )
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    backend = clipqr_gui.load_clipqr()
    backend.clipboard_payload = Mock(side_effect=AssertionError("clipboard access"))
    widget = None
    outputs = []
    brightness = {}
    try:
        with patch("clipqr_style._system_appearance",
                   return_value=THEMES["light"]):
            widget = clipqr_gui.ClipQRWidget(clipqr=backend, tray=True)
        widget.report_callback_exception = lambda *args: (_ for _ in ()).throw(
            RuntimeError(f"Tk callback exception: {args!r}"))
        for theme, appearance in THEMES.items():
            for dpi in (96, 144, 192):
                for preview, (state, height) in STATES.items():
                    widget._dpi = dpi
                    widget.ui.refresh(dpi=dpi)
                    widget._receive_view = state
                    widget._receive_items = [
                        {"kind": "link", "value": "https://example.invalid"},
                        {"kind": "file", "value": "synthetic/fixture.pdf"},
                        {"kind": "file", "value": "synthetic/fixture.mp4"},
                    ]
                    widget._receive_code = "482 716"
                    widget._receive_expiry_text = (
                        "Expires in 01:58" if state == "scan"
                        else "Approval expires in 29 seconds")
                    widget._popup_hidden = False
                    if state == "scan":
                        matrix = backend.qr_matrix(
                            "https://fixture.invalid/#preview-only-synthetic-token")
                        qr = clipqr_qr.render_matrix(matrix, widget.ui.px(128))
                        widget._receive_qr = clipqr_gui.ImageTk.PhotoImage(qr, master=widget)
                    else:
                        widget._receive_qr = None
                    with patch("clipqr_style._system_appearance", return_value=appearance):
                        widget.ui.refresh(dpi=dpi)
                        widget._display_receive_view()
                    widget.update_idletasks()
                    expected = (widget.ui.px(300), widget.ui.px(height))
                    widget.geometry(f"{expected[0]}x{expected[1]}")
                    widget.deiconify()
                    widget.update()
                    size = (widget.winfo_width(), widget.winfo_height())
                    if size != expected:
                        raise RuntimeError(
                            f"{theme} {dpi} DPI {preview}: got {size}, expected {expected}")
                    image = ImageGrab.grab(window=widget.winfo_id())
                    if image.size != size:
                        raise RuntimeError(
                            f"{theme} {dpi} DPI {preview} capture {image.size}, expected {size}")
                    rgb = image.convert("RGB")
                    bg = tuple(int(appearance[0]["bg"][index:index + 2], 16)
                               for index in (1, 3, 5))
                    color_counts = rgb.getcolors(maxcolors=1_000_000)
                    bg_pixels = {color: count for count, color in (color_counts or [])}.get(bg, 0)
                    if bg_pixels < size[0] * size[1] // 12:
                        dominant = sorted(color_counts or [], reverse=True)[:8]
                        raise RuntimeError(
                            f"{theme} {dpi} DPI {preview}: only {bg_pixels} pixels "
                            f"match expected panel background {appearance[0]['bg']}; "
                            f"dominant pixels={dominant}; viewable={widget.winfo_viewable()} "
                            f"bg={widget.cget('bg')}")
                    key = (preview, dpi)
                    brightness[(theme, key)] = sum(ImageStat.Stat(rgb).mean) / 3
                    path = args.out / f"receive-{preview}-{theme}-{dpi}.png"
                    image.save(path)
                    outputs.append((path, size, bg_pixels))
                    widget.withdraw()
        for preview in STATES:
            for dpi in (96, 144, 192):
                light = brightness[("light", (preview, dpi))]
                dark = brightness[("dark", (preview, dpi))]
                if light - dark < 20:
                    raise RuntimeError(
                        f"{preview} {dpi} DPI theme pixel means are not distinct: "
                        f"light={light:.1f}, dark={dark:.1f}")
        if backend.clipboard_payload.call_count:
            raise RuntimeError("Preview unexpectedly accessed clipboard")
    finally:
        if widget is not None:
            try:
                widget.shutdown()
            except tk.TclError:
                pass
    for path, size, bg_pixels in outputs:
        print(f"{path} {size[0]}x{size[1]} bg_pixels={bg_pixels}")
    print(f"Rendered {len(outputs)} previews in {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
