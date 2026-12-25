"""Decode the real Tk receive-view QR at common Windows DPI scales."""
from __future__ import annotations

import sys
import time
import tkinter as tk
from pathlib import Path

import zxingcpp
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import clipqr_gui

PAIRING_URL = "https://connect.clipqr.example"


def photo_as_image(photo: tk.PhotoImage) -> Image.Image:
    image = Image.new("RGB", (photo.width(), photo.height()))
    pixels = image.load()
    for y in range(photo.height()):
        for x in range(photo.width()):
            color = photo.tk.call(str(photo), "get", x, y)
            if isinstance(color, str):
                channels = tuple(int(component) for component in color.split())
            else:
                channels = tuple(color)
            pixels[x, y] = channels[:3]
    return image


def main() -> int:
    widget = clipqr_gui.ClipQRWidget(clipqr=clipqr_gui.load_clipqr(), tray=True)
    try:
        widget._popup_hidden = False
        widget.deiconify()
        widget.update_idletasks()
        for dpi in (96, 144, 192):
            widget.set_dpi(dpi)
            widget._receive_view = "scan"
            widget._popup_hidden = False
            widget._receive_event(widget._receive_generation, "qr", {
                "url": PAIRING_URL,
                "expires": time.monotonic() + 300,
            })
            widget.update()
            assert widget._receive_view == "scan", f"Tk QR generation failed at {dpi} DPI"
            photo = widget._receive_qr
            assert photo is not None, f"Tk QR image missing at {dpi} DPI"
            decoded = zxingcpp.read_barcode(photo_as_image(photo))
            assert decoded is not None, f"QR did not decode at {dpi} DPI"
            assert decoded.text == PAIRING_URL, f"QR payload mismatch at {dpi} DPI"

            qr_label = next(
                child for child in descendants(widget.panel)
                if isinstance(child, tk.Label) and child.cget("image")
            )
            quiet = qr_label.master
            padding = (
                (quiet.winfo_width() - photo.width()) // 2,
                (quiet.winfo_height() - photo.height()) // 2,
            )
            assert min(padding) >= widget.ui.px(20), (
                f"QR quiet-zone frame clips/undersizes at {dpi} DPI: "
                f"frame={quiet.winfo_width()}x{quiet.winfo_height()}, "
                f"image={photo.width()}x{photo.height()}, padding={padding}"
            )
            print(f"PASS {dpi} DPI: decoded, image={photo.width()}x{photo.height()}, "
                  f"quiet-frame padding={padding}")
        return 0
    finally:
        widget.shutdown()


def descendants(widget: tk.Misc) -> list[tk.Misc]:
    children = widget.winfo_children()
    return children + [descendant for child in children for descendant in descendants(child)]


if __name__ == "__main__":
    raise SystemExit(main())
