#!/usr/bin/env python3
"""ClipQR widget: a small Windows window for clipboard QR codes and file sharing.

Reuses the standalone clipqr encoder, clipboard readers, and LAN share server.
The clipqr command is unchanged. This is a desktop window, not a GNOME panel.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import sys
import threading
from pathlib import Path
from typing import Any

try:
    import tkinter as tk
    from tkinter import filedialog, ttk
except ImportError as error:  # pragma: no cover - depends on the Python install
    raise SystemExit(
        "ClipQR widget needs Python with Tk. On Windows, reinstall Python from "
        "https://www.python.org/downloads/ and leave Tcl/Tk enabled."
    ) from error

ROOT = Path(__file__).resolve().parent
CLIPQR_PATH = ROOT / "clipqr"
QR_SIZE = 256
WINDOW_WIDTH = 320
PAD = 16


def load_clipqr() -> Any:
    loader = importlib.machinery.SourceFileLoader("clipqr_gui_runtime", str(CLIPQR_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {CLIPQR_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare_windows_process() -> None:
    if sys.platform != "win32":
        return
    try:
        from ctypes import windll

        windll.shell32.SetCurrentProcessExplicitAppUserModelID("ClipQR.Widget")
    except Exception:
        pass
    try:
        from ctypes import windll

        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            from ctypes import windll

            windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def ui_font(root: tk.Misc, size: int, weight: str = "normal") -> tuple[str, int, str]:
    families = set(root.tk.call("font", "families"))
    for name in ("Segoe UI", "Calibri", "Tahoma"):
        if name in families:
            return (name, size, weight)
    return ("TkDefaultFont", size, weight)


def qr_photoimage(clipqr: Any, text: str, size: int = QR_SIZE) -> tk.PhotoImage:
    matrix = clipqr.qr_matrix(text)
    quiet = 2
    modules = len(matrix) + quiet * 2
    scale = max(1, size // modules)
    raw = tk.PhotoImage(width=modules, height=modules)
    raw.put("#ffffff", to=(0, 0, modules, modules))
    for row_index, row in enumerate(matrix):
        for col_index, dark in enumerate(row):
            if dark:
                raw.put("#000000", to=(col_index + quiet, row_index + quiet))
    if scale != 1:
        return raw.zoom(scale)
    return raw


class LocalShare:
    """One LAN file share, using clipqr.ShareServer."""

    def __init__(self, clipqr: Any) -> None:
        self._clipqr = clipqr
        self.server: Any = None
        self.thread: threading.Thread | None = None
        self.url: str | None = None
        self.path: Path | None = None

    def start(self, path: Path | str) -> str:
        self.stop()
        share_path, size, mime = self._clipqr.validate_share_file(Path(path))
        ip = self._clipqr.lan_ipv4()
        if not ip:
            raise self._clipqr.ClipQRError("No local Wi-Fi or LAN IPv4 address was found.")
        server = self._clipqr.ShareServer(ip, share_path, size, mime)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.server = server
        self.thread = thread
        self.url = server.share_url
        self.path = share_path
        return self.url

    def stop(self) -> None:
        server = self.server
        thread = self.thread
        self.server = None
        self.thread = None
        self.url = None
        self.path = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None:
            thread.join(2)


class ClipQRWidget(tk.Tk):
    def __init__(self, clipqr: Any | None = None) -> None:
        prepare_windows_process()
        super().__init__()
        self.clipqr = clipqr if clipqr is not None else load_clipqr()
        self.share = LocalShare(self.clipqr)
        self._qr_image: tk.PhotoImage | None = None

        self.title("ClipQR")
        self.resizable(False, False)
        self.minsize(WINDOW_WIDTH, 1)
        self._keep_on_top = tk.BooleanVar(value=True)
        self._apply_topmost()
        self._apply_windows_theme()

        self._font = ui_font(self, 10)
        self._font_title = ui_font(self, 12, "bold")
        self.option_add("*Font", self._font)

        outer = ttk.Frame(self, padding=PAD)
        outer.pack(fill="both", expand=True)

        ttk.Label(outer, text="ClipQR", font=self._font_title).pack(anchor="w")
        ttk.Label(outer, text="Scan the code with a phone.").pack(anchor="w", pady=(2, 10))

        buttons = ttk.Frame(outer)
        buttons.pack(fill="x", pady=(0, 12))
        ttk.Button(buttons, text="Clipboard", command=self.show_clipboard).pack(
            side="left", expand=True, fill="x", padx=(0, 6)
        )
        ttk.Button(buttons, text="Share a file…", command=self.choose_file).pack(
            side="left", expand=True, fill="x", padx=(6, 0)
        )

        qr_frame = tk.Frame(outer, width=QR_SIZE, height=QR_SIZE, bg="#ffffff", bd=1, relief="solid")
        qr_frame.pack(pady=(0, 10))
        qr_frame.pack_propagate(False)
        self._qr_label = tk.Label(qr_frame, bg="#ffffff", bd=0, highlightthickness=0)
        self._qr_label.place(relx=0.5, rely=0.5, anchor="center")

        self._caption = ttk.Label(
            outer,
            text="",
            wraplength=WINDOW_WIDTH - PAD * 2,
            justify="center",
            anchor="center",
        )
        self._caption.pack(fill="x")

        self._status = ttk.Label(
            outer,
            text="",
            wraplength=WINDOW_WIDTH - PAD * 2,
            justify="center",
            anchor="center",
        )
        self._status.pack(fill="x", pady=(6, 10))

        ttk.Checkbutton(
            outer,
            text="Keep on top",
            variable=self._keep_on_top,
            command=self._apply_topmost,
        ).pack(anchor="w")

        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<F5>", lambda _event: self.show_clipboard())
        self.bind("<Escape>", lambda _event: self.close())
        self.after(50, self.show_clipboard)

    def _apply_windows_theme(self) -> None:
        style = ttk.Style(self)
        if sys.platform == "win32":
            for theme in ("vista", "xpnative", "winnative"):
                if theme in style.theme_names():
                    style.theme_use(theme)
                    break

    def _apply_topmost(self) -> None:
        try:
            self.attributes("-topmost", bool(self._keep_on_top.get()))
        except tk.TclError:
            pass

    def _set_qr(self, text: str | None) -> None:
        if not text:
            self._qr_image = None
            self._qr_label.configure(image="", bg="#f3f3f3")
            return
        image = qr_photoimage(self.clipqr, text)
        self._qr_image = image
        self._qr_label.configure(image=image, bg="#ffffff")

    def _show_message(self, caption: str, status: str = "", qr_text: str | None = None) -> None:
        try:
            self._set_qr(qr_text)
        except self.clipqr.ClipQRError:
            self._set_qr(None)
            caption = "That text is too long to make into a QR code."
            status = ""
        self._caption.configure(text=caption)
        self._status.configure(text=status)
        self.update_idletasks()
        width = max(WINDOW_WIDTH, self.winfo_reqwidth())
        self.geometry(f"{width}x{self.winfo_reqheight()}")

    def show_clipboard(self) -> None:
        self.share.stop()
        try:
            kind, payload = self.clipqr.clipboard_payload()
        except self.clipqr.ClipQRError as error:
            self._show_message(str(error))
            return
        if kind == "file":
            self._start_share(Path(payload))
            return
        text = str(payload)
        preview = text if len(text) <= 120 else text[:117] + "…"
        self._show_message(preview, "Clipboard text", qr_text=text)

    def choose_file(self) -> None:
        path = filedialog.askopenfilename(parent=self, title="Share a file")
        if not path:
            return
        self._start_share(Path(path))

    def share_file(self, path: Path | str) -> None:
        """Start a chosen-file share. Used by the file picker and by tests."""
        self._start_share(Path(path))

    def _start_share(self, path: Path) -> None:
        try:
            url = self.share.start(path)
        except self.clipqr.ClipQRError as error:
            self.share.stop()
            self._show_message(str(error))
            return
        name = self.share.path.name if self.share.path is not None else path.name
        self._show_message(
            name,
            "Scan on the same Wi-Fi. Close this window to stop sharing.",
            qr_text=url,
        )

    def close(self) -> None:
        self.share.stop()
        try:
            self.destroy()
        except tk.TclError:
            pass


def main() -> int:
    app = ClipQRWidget()
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
