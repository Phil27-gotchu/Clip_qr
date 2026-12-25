"""Capture all twelve Windows Receive reference states with real Tk widgets.

Run on a Windows desktop session with Tk and Pillow installed. All receive data
is synthetic; this harness never starts a receiver or accesses a clipboard.
"""
from __future__ import annotations

import json
import os
import sys
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from unittest.mock import Mock
from urllib.parse import urlsplit

from PIL import ImageGrab

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import clipqr_gui
import clipqr_style
from clipqr_receive import windows as receive_windows

OUT = Path(os.environ.get(
    "CLIPQR_RECEIVE_VISUAL_OUT", ROOT / "build" / "receive-visual"
)).resolve()
ITEMS = [
    {"kind": "link", "value": "https://github.com/example/project",
     "_received_at": 1e20},
    {"kind": "file", "value": "synthetic/Document.pdf", "size": 1_887_436,
     "_received_at": 1e20},
    {"kind": "file", "value": "synthetic/IMG_2841.MOV", "size": 503_000_000,
     "_received_at": 1e20},
    {"kind": "text", "value": "Synthetic fixture only", "_received_at": 1e20},
]
STATES = (
    ("chooser", "entry", 276),
    ("preparing", "preparing", 228),
    ("scan", "scan", 397),
    ("approve", "approve", 336),
    ("connected", "connected", 315),
    ("progress", "progress", 328),
    ("recent", "recent", 394),
    ("activity", "activity", 403),
    ("expired", "expired", 255),
    ("network_changed", "network_changed", 239),
)


def labels(parent, origin=None):
    """Return visible widgets whose real Tk widget has a nonempty text value."""
    origin = origin or parent
    found = []
    for child in parent.winfo_children():
        if isinstance(child, tk.Canvas):
            for item in child.find_all():
                if child.type(item) != "text":
                    continue
                text = str(child.itemcget(item, "text"))
                bounds = child.bbox(item)
                if not text or bounds is None:
                    continue
                try:
                    font_value = child.itemcget(item, "font")
                    size = abs(int(tkfont.Font(root=parent, font=font_value).actual("size")))
                except (tk.TclError, TypeError, ValueError):
                    size = 0
                found.append({
                    "text": text,
                    "x": child.winfo_rootx() - origin.winfo_rootx() + bounds[0],
                    "y": child.winfo_rooty() - origin.winfo_rooty() + bounds[1],
                    "w": bounds[2] - bounds[0], "h": bounds[3] - bounds[1],
                    "size": size,
                })
        try:
            text = str(child.cget("text"))
            visible = bool(text) and child.winfo_ismapped()
        except (tk.TclError, KeyError):
            text, visible = "", False
        if visible:
            x = child.winfo_rootx() - origin.winfo_rootx()
            y = child.winfo_rooty() - origin.winfo_rooty()
            width, height = child.winfo_width(), child.winfo_height()
            try:
                font_value = child.cget("font")
                actual = tkfont.Font(root=parent, font=font_value).actual("size")
                size = abs(int(actual))
                if actual > 0:
                    size = round(size * parent.winfo_fpixels("1i") / 72)
            except (tk.TclError, TypeError, ValueError):
                size = 0
            found.append({"text": text, "x": x, "y": y, "w": width,
                          "h": height, "size": size})
        found.extend(labels(child, origin))
    return found


def capture(window, panel, number, width, height, records, mismatches):
    window.update_idletasks()
    window.update()
    actual = (window.winfo_width(), window.winfo_height())
    if actual != (width, height):
        mismatches.append(
            f"windows-{number:02}: expected {width}x{height}, got "
            f"{actual[0]}x{actual[1]}")
    image = ImageGrab.grab(window=window.winfo_id())
    if image.size != actual:
        raise RuntimeError(
            f"windows-{number:02}: native screen capture returned {image.size}, "
            f"expected {actual}")
    image.save(OUT / f"windows-{number:02}.png")
    nodes = labels(window)
    clipped = [
        node for node in nodes
        if node["x"] < 0 or node["y"] < 0
        or node["x"] + node["w"] > window.winfo_width()
        or node["y"] + node["h"] > window.winfo_height()
    ]
    records[f"windows-{number:02}"] = {
        "width": actual[0], "height": actual[1],
        "nodes": nodes, "clipped": clipped,
    }
    if clipped:
        raise RuntimeError(f"windows-{number:02}: controls clipped: {clipped!r}")


def main():
    if sys.platform != "win32":
        raise OSError(f"Windows visual capture requires Windows; got {sys.platform!r}")
    OUT.mkdir(parents=True, exist_ok=True)
    # The supplied Windows reference states use the light app palette, regardless
    # of the capture machine's personal Windows appearance setting.
    clipqr_style._system_appearance = lambda: (dict(clipqr_style._LIGHT), False)
    backend = clipqr_gui.load_clipqr()
    backend.clipboard_payload = Mock(side_effect=AssertionError("clipboard access"))
    backend.windows_lan_choices = Mock(return_value=[])
    widget = clipqr_gui.ClipQRWidget(clipqr=backend, tray=True)
    widget.report_callback_exception = lambda *args: (_ for _ in ()).throw(
        RuntimeError(f"Tk callback exception: {args!r}"))
    records = {}
    mismatches = []
    limitations = []
    try:
        widget._dpi = 96
        widget.ui.refresh(dpi=96)
        for number, (view, _name, height) in enumerate(STATES, 1):
            if view == "chooser":
                widget.view = "chooser"
                widget._popup_hidden = False
                widget._display_view()
            else:
                widget._receive_view = view
                widget._receive_items = [dict(item) for item in ITEMS]
                widget._receive_code = "482 716"
                widget._receive_expiry_text = (
                    "Expires in 01:58" if view == "scan"
                    else "Approval expires in 29 seconds")
                widget._receive_message = "The network changed."
                widget._receive_progress = {
                    "index": 2, "count": 3, "name": "IMG_2841.MOV",
                    "total": 503_000_000, "received": 342_040_000,
                    "speed": "38 MB/s", "eta": "About 4 seconds left",
                }
                widget._popup_hidden = False
                if view == "scan":
                    matrix = backend.qr_matrix(
                        "https://fixture.invalid/#synthetic-visual-only")
                    import clipqr_qr
                    widget._receive_qr = clipqr_gui.ImageTk.PhotoImage(
                        clipqr_qr.render_matrix(matrix, 128), master=widget)
                else:
                    widget._receive_qr = None
                widget._display_receive_view()
            widget.geometry(f"300x{height}")
            widget.deiconify()
            widget.update_idletasks()
            panel = widget.panel
            capture(widget, panel, number, 300, height, records, mismatches)
            widget.withdraw()

        # A native Tk context menu, using synthetic menu state (no tray API).
        menu = tk.Toplevel(widget)
        menu.withdraw()
        menu.overrideredirect(True)
        menu.geometry("221x166+40+40")
        menu_panel = tk.Frame(menu, bg="#f7f9fc", highlightthickness=1,
                              highlightbackground="#d6dde8")
        menu_panel.pack(fill="both", expand=True)
        for text in ("Open ClipQR", "Phone connected", "Open received files",
                     "Stop receiving", "Quit"):
            tk.Label(menu_panel, text=text, anchor="w", bg="#f7f9fc",
                     fg="#20242b", padx=12, height=1).pack(fill="x", expand=True)
        menu.deiconify()
        capture(menu, menu_panel, 11, 221, 166, records, mismatches)
        menu.destroy()
        limitations.append(
            "Screen 11 uses a Tk menu mock; the production system-tray context menu "
            "is not exposed by the app's Tk UI.")

        # Exercise the real app notification code with a synthetic link.
        synthetic_link = "https://github.com/example/project"
        hostname = urlsplit(synthetic_link).hostname
        if hostname != "github.com":
            raise RuntimeError("Synthetic notification host fixture is invalid.")
        toast_close = receive_windows.notify(
            widget, "link", synthetic_link,
            lambda: None, lambda: None)
        toast = next(child for child in widget.winfo_children()
                     if isinstance(child, tk.Toplevel))
        toast.update_idletasks()
        toast.update()
        toast_panel = toast.winfo_children()[0]
        capture(toast, toast_panel, 12, 300, 202, records, mismatches)
        toast_nodes = labels(toast_panel)
        if any(synthetic_link in node["text"] for node in toast_nodes):
            mismatches.append("windows-12: notification exposed the URL path.")
        if not any(node["text"] == hostname for node in toast_nodes):
            mismatches.append(
                "windows-12: expected hostname-only github.com label is absent.")
        toast_close()
    finally:
        try:
            widget.shutdown()
        except tk.TclError:
            pass
    (OUT / "windows.json").write_text(
        json.dumps(records, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Captured {len(records)} Windows states in {OUT}")
    print(
        "LIMITATION: Screen 11 uses a Tk menu mock; the production system-tray "
        "context menu is not exposed by the app's Tk UI.")
    for item in mismatches:
        print(f"PRODUCT MISMATCH: {item}")
    if mismatches:
        raise RuntimeError("; ".join(mismatches))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
