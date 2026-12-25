#!/usr/bin/env python3
"""Compact Tk interface for clipboard, LAN, internet, and manually entered Wi-Fi QR codes."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

try:
    import tkinter as tk
    from tkinter import filedialog, ttk
except ImportError as error:  # pragma: no cover
    raise SystemExit("ClipQR needs Python with Tk enabled.") from error

from PIL import Image, ImageDraw, ImageTk
from clipqr_assets import glyph
from clipqr_style import FlyoutStyle
from clipqr_receive.views import ReceiveViews

ROOT = Path(__file__).resolve().parent
CLIPQR_PATH = ROOT / "clipqr"

def load_clipqr() -> Any:
    loader = importlib.machinery.SourceFileLoader("clipqr_gui_runtime", str(CLIPQR_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {CLIPQR_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LocalShare:
    """Serialized LAN server owner; a replacement is validated/bound before swapping."""
    def __init__(self, clipqr: Any) -> None:
        self._clipqr = clipqr
        self._lock = threading.RLock()
        self._closed = False
        self.server = self.thread = self.url = self.path = None

    def start(self, path: Path | str, address=None) -> str:
        with self._lock:
            if self._closed:
                raise self._clipqr.ClipQRError("Sharing has been shut down.")
            share_path, size, mime = self._clipqr.validate_share_file(Path(path))
            if address is not None and address not in dict(self._clipqr.windows_lan_choices()):
                raise self._clipqr.ClipQRError("That network is no longer connected.")
            ip = address or self._clipqr.lan_ipv4()
            if not ip:
                raise self._clipqr.ClipQRError("No local Wi-Fi or LAN IPv4 address was found.")
            replacement = self._clipqr.ShareServer(ip, share_path, size, mime)
            thread = threading.Thread(target=replacement.serve_forever, daemon=True, name="ClipQR-LAN")
            try:
                thread.start()
            except BaseException:
                replacement.server_close()
                raise
            try:
                from clipqr_lan import verify_local_share
                verify_local_share(replacement.share_url, size)
            except BaseException:
                self._stop_pair(replacement, thread)
                raise
            previous = self.server, self.thread
            self.server, self.thread = replacement, thread
            self.url, self.path = replacement.share_url, share_path
            self._stop_pair(*previous)
            return self.url

    @staticmethod
    def _stop_pair(server: Any, thread: Any) -> None:
        if server is not None:
            try:
                try:
                    server.shutdown()
                except Exception:
                    pass
            finally:
                try:
                    server.server_close()
                except Exception:
                    pass
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(2)
            except Exception:
                pass

    def stop(self) -> None:
        with self._lock:
            server, thread = self.server, self.thread
            self.server = self.thread = self.url = self.path = None
            self._stop_pair(server, thread)

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            server, thread = self.server, self.thread
            self.server = self.thread = self.url = self.path = None
            self._stop_pair(server, thread)


DEFAULT_RECEIVE_ORIGIN = (
    "https://clipqr-signal.grayfield-3920d90d.centralindia.azurecontainerapps.io"
)


def receive_origin_from_env() -> str:
    """Return the configured bare HTTPS receive origin, or the built-in default."""
    raw = os.environ.get("CLIPQR_RECEIVE_ORIGIN")
    if raw is None:
        origin = DEFAULT_RECEIVE_ORIGIN
    else:
        origin = raw.strip()
        if not origin:
            raise ValueError(
                "CLIPQR_RECEIVE_ORIGIN is empty. Unset it to use the default "
                "server, or set it to a bare HTTPS origin."
            )
    if not _is_valid_receive_origin(origin):
        raise ValueError(
            "Receive is not configured. Set CLIPQR_RECEIVE_ORIGIN to a bare "
            "HTTPS origin and try again."
        )
    return origin


def _receive_expiry(data: dict) -> float:
    value = data.get("expires")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("expires must be a number")
    return float(value)


def _is_valid_receive_origin(origin: object) -> bool:
    if not isinstance(origin, str):
        return False
    try:
        parsed = urlsplit(origin)
        return (
            parsed.scheme == "https"
            and bool(parsed.netloc)
            and parsed.hostname is not None
            and parsed.username is None
            and parsed.password is None
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
            and parsed.port != 0
            and origin == f"https://{parsed.netloc}"
        )
    except ValueError:
        return False


def _release_tk_var(var: Any) -> None:
    """Unset a Tk Variable on the main thread so GC cannot call Tcl later."""
    if var is None:
        return
    tk_app = getattr(var, "_tk", None)
    if tk_app is not None:
        try:
            if tk_app.getboolean(tk_app.call("info", "exists", var._name)):
                tk_app.globalunsetvar(var._name)
            commands = getattr(var, "_tclCommands", None)
            if commands is not None:
                for cmd in commands:
                    tk_app.deletecommand(cmd)
                var._tclCommands = None
        except tk.TclError:
            pass
        var._tk = None
    var._root = None


def _release_photo_image(image: Any) -> None:
    """Delete a PhotoImage on the main thread so GC cannot call Tcl later."""
    if image is None:
        return
    photo = getattr(image, "_PhotoImage__photo", None)
    if photo is not None:
        name = getattr(photo, "name", None)
        if name:
            photo.name = None
            try:
                photo.tk.call("image", "delete", name)
            except (AttributeError, RuntimeError, tk.TclError):
                pass


def _release_widget_images(widget: Any) -> None:
    """Recursively release any `.image` PhotoImages attached to widgets."""
    try:
        children = widget.winfo_children()
    except tk.TclError:
        children = ()
    for child in children:
        _release_widget_images(child)
    if hasattr(widget, "image"):
        _release_photo_image(widget.image)
        widget.image = None


class ClipQRWidget(ReceiveViews, tk.Tk):

    def __init__(self, clipqr: Any | None = None, *, tray: bool = False,
                 on_activity: Callable[[bool], None] | None = None) -> None:
        super().__init__()
        self.clipqr = clipqr if clipqr is not None else load_clipqr()
        self.share = LocalShare(self.clipqr)
        self.tray, self.on_activity = tray, on_activity
        self._qr_image = None
        self._pil_qr = self._clipboard_payload_value = None
        self._probe_id = 0
        self._lan_choices = []
        self._network_after = None
        self._lost_share = None
        self._caption_text = self._status_text = ""
        self._upload_cancel: threading.Event | None = None
        self._busy = False
        self._upload_provider: str | None = None
        self._upload_percent = 0
        self._closed = False
        self._pending_action: str | None = None
        self._operation_id = 0
        self._shutdown_started = False
        self._popup_hidden = False
        self._current_link: str | None = None
        self._online_result: tuple[str, str, str] | None = None
        self._ui_queue: queue.SimpleQueue = queue.SimpleQueue()
        self.view = "chooser"
        self._dpi = None
        self._web_value = ""
        self._receiver = None
        self._receive_generation = 0
        self._receive_guard = None
        self._receive_view = "connected"
        self._receive_items = []
        self._receive_progress = {}
        self._receive_qr = None
        self._receive_timer = None
        self._receive_deadline = 0.0
        self._receive_message = ""
        self._wifi_values = ("", "WPA", "")
        self.dialog_open = False
        self.link_var = tk.StringVar(master=self, value="")
        self.title("ClipQR")
        self.resizable(False, False)
        self.minsize(300, 1)
        if not tray:
            self.attributes("-topmost", True)
        self.ui = FlyoutStyle(self)
        self._build()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<F5>", lambda _e: self.show_clipboard())
        self.bind("<Escape>", lambda _e: self.close())
        if tray:
            self.withdraw()
            self._popup_hidden = True
        else:
            self._initial_after = self.after(80, self._initial_clipboard)
        if tray:
            self._initial_after = None
        self._queue_after = self.after(40, self._drain_ui_queue)

    def _initial_clipboard(self) -> None:
        self._initial_after = None
        if not self._closed:
            self.show_clipboard()

    def _build(self) -> None:
        self.configure(bg=self.ui.colors["bg"])
        self.panel = tk.Frame(self, bg=self.ui.colors["bg"])
        self.panel.pack(fill="both", expand=True)
        self.result = self.panel
        self._display_view()

    def _button(self, parent, text, command, **kw):
        return self.ui.button(parent, text, command, **kw)

    def _label(self, parent, text, role="body"):
        return self.ui.label(parent, text, role)

    def set_dpi(self, dpi=None) -> None:
        self._dpi = dpi
        if self.ui:
            self.ui.refresh(dpi=dpi)
        if not self._popup_hidden:
            self._display_view()

    def _display_view(self):
        if self._closed or self._popup_hidden:
            return
        px = self.ui.px
        height = {"chooser": 276, "link": 246, "result": 317}.get(self.view, 160)
        self.minsize(px(300), px(height))
        self.maxsize(px(300), 32767)
        self.configure(highlightbackground=self.ui.colors["border"],
                       highlightcolor=self.ui.colors["border"], highlightthickness=1)
        self.panel.configure(bg=self.ui.colors["bg"])
        self.panel.pack_configure(padx=px(15)-1, pady=px(15)-1)
        for child in self.panel.winfo_children():
            _release_widget_images(child)
            child.destroy()
        self.action_buttons = []
        if self.view != "result":
            _release_photo_image(self._qr_image)
            self._qr_image = self._pil_qr = self._current_link = None
        frame = tk.Frame(self.panel, bg=self.ui.colors["bg"])
        frame.pack(fill="both", expand=True)
        self.ui.header(frame, self.go_back if self.view not in ("chooser", "upload", "pending") else None,
                       self.close, self.show_receive if self.view == "chooser" else None)
        self._content = tk.Frame(frame, bg=self.ui.colors["bg"])
        self._content.pack(fill="both", expand=True, pady=(self.ui.px(12), 0))
        body = self._content
        if self.view == "chooser":
            self._label(body, "Choose what to share", "title").pack(anchor="w")
            self._label(body, "Create a QR code for another device.", "muted").pack(anchor="w", pady=(self.ui.px(2), self.ui.px(10)))
            self.actions = tk.Frame(body, bg=self.ui.colors["bg"]); self.actions.pack(fill="x")
            entries = (("Clipboard", "clipboard", self._clipboard_action), ("Local file", "folder", self.choose_file),
                       ("Web link", "link", self.show_link), ("Wi-Fi network", "wifi", self.show_wifi))
            self.action_buttons = []
            for i, (text, icon, command) in enumerate(entries):
                row = self.ui.row(self.actions, text, icon, command,
                    detail=self._clipboard_detail() if text == "Clipboard" else "",
                    disabled=text == "Clipboard" and not self._clipboard_payload_value)
                row.pack(fill="x", pady=(0, px(5) if i < 3 else 0))
                self.action_buttons.append(row)
                if text == "Clipboard": self.clipboard_button = row
            if self.share.url:
                self._button(body, "Stop LAN sharing", self.stop_share).pack(fill="x", pady=(px(5), 0))
        elif self.view == "link":
            self._label(body, "Share a link", "title").pack(anchor="w")
            self._label(body, "Enter a web address to turn it into a QR code.", "muted").pack(anchor="w", pady=(self.ui.px(2), self.ui.px(10)))
            self._label(body, "Web address").pack(anchor="w", pady=(0, self.ui.px(4)))
            self._address_field(body)
            self._link_error = self._label(body, "Use an http:// or https:// address.", "muted")
            self._status = self._link_error
            self._link_error.configure(font=self.ui.font(11))
            self._link_error.pack(anchor="w", pady=(px(6), px(10)))
            row = tk.Frame(body, bg=self.ui.colors["bg"]); row.pack(side="bottom", fill="x")
            self._button(row, "Create QR code", self.create_link, primary=True).pack(side="right")
            self._button(row, "Cancel", self.go_back).pack(side="right", padx=(0, px(6)))
            self._web_entry.bind("<Return>", lambda _e: self.create_link()); self._web_entry.focus_set()
        elif self.view == "result":
            self._label(body, "QR code ready", "title").pack(anchor="w")
            self._label(body, "Scan this code with your phone camera.", "muted").pack(anchor="w")
            side = max(px(140), self._qr_image.width())
            self._qr_label = tk.Label(body, image=self._qr_image, bg="white", bd=0, width=side, height=side)
            self._qr_label.pack(pady=(px(7), px(3)))
            caption = " ".join(self._caption_text.split())
            if len(caption) > 64:
                caption = caption[:61] + "…"
            self._caption = self._label(body, caption, "caption")
            self._caption.configure(anchor="center", justify="center")
            self._caption.pack(fill="x", pady=(0, px(6)))
            self._status = self._label(body, self._status_text, "muted")
            if self._status_text: self._status.pack(fill="x", pady=self.ui.px(3))
            if self._current_link:
                if self._current_link == self.share.url and len(self._lan_choices) > 1:
                    self._button(body, "Change network", self._choose_network).pack(fill="x", pady=px(3))
                row = tk.Frame(body, bg=self.ui.colors["bg"])
                row.pack(side="bottom", fill="x", pady=(px(5), 0))
                self._button(row, "Copy link", self.copy_link, icon="copy").pack(side="left", fill="x", expand=True)
                if self.share.url:
                    self._button(row, "Stop LAN sharing", self.stop_share).pack(side="left", fill="x", expand=True)
            row = tk.Frame(body, bg=self.ui.colors["bg"])
            row.pack(side="bottom", fill="x")
            row.columnconfigure((0, 1), weight=1, uniform="actions")
            self._button(row, "Copy QR code", self.copy_qr, primary=True, icon="copy").grid(row=0, column=0, sticky="ew", padx=(0, px(3)))
            self._button(row, "Save PNG", self.save_png, icon="save").grid(row=0, column=1, sticky="ew", padx=(px(3), 0))
        else:
            self._build_form_view(body)
        self._set_activity()

    def _address_field(self, body):
        px, colors = self.ui.px, self.ui.colors
        w, h = px(300) - 2 * px(15), px(35)
        shell = tk.Canvas(body, width=w, height=h, bg=colors["bg"], bd=0, highlightthickness=0)
        shell.pack(fill="x")
        surface = Image.new("RGB", (w*3, h*3), colors["bg"])
        draw = ImageDraw.Draw(surface)
        draw.rounded_rectangle((0, 0, w*3-1, h*3-1), px(5)*3, fill=colors["card"],
                               outline=colors["muted"], width=3)
        surface = surface.resize((w, h), Image.Resampling.LANCZOS)
        surface.paste(colors["accent"], (px(2), h-px(2), w-px(2), h))
        icon = glyph("link", px(14), colors["muted"])
        surface.paste(icon, (px(10), (h-icon.height)//2), icon)
        shell.image = ImageTk.PhotoImage(surface, master=self)
        shell.create_image(0, 0, image=shell.image, anchor="nw")
        self._web_entry = tk.Entry(shell, textvariable=self.link_var, relief="flat", bd=0,
                                   bg=colors["card"], fg=colors["fg"], insertbackground=colors["fg"],
                                   font=self.ui.font(13), highlightthickness=0)
        self._web_entry.place(x=px(30), rely=.5, anchor="w", width=w-px(40))
        shell.bind("<Button-1>", lambda _: self._web_entry.focus_set())

    def _build_form_view(self, body):
        titles = {"file": "Share a file", "confirm": "Share over the internet?",
                  "upload": "Uploading…", "wifi": "Wi-Fi network", "pending": "Please wait",
                  "networks": "Choose a network", "disconnected": "Network changed"}
        self._label(body, titles.get(self.view, "ClipQR"), "title").pack(anchor="w")
        self._caption = self._label(body, getattr(self, "_caption_text", ""), "body")
        if getattr(self, "_caption_text", ""):
            self._caption.pack(anchor="w", pady=(self.ui.px(8), 0))
        self._status = self._label(body, getattr(self, "_status_text", ""), "muted")
        if getattr(self, "_status_text", ""):
            self._status.pack(anchor="w", pady=(self.ui.px(5), 0))
        self._form = tk.Frame(body, bg=self.ui.colors["bg"])
        self._form.pack(fill="x", pady=(self.ui.px(10), 0))
        if self.view == "networks":
            for ip, name in self._lan_choices:
                self.ui.row(self._form, name[:24], "wifi",
                            lambda address=ip: self._start_lan(self._picked_file, address),
                            detail=ip).pack(fill="x", pady=(0, self.ui.px(5)))
        elif self.view == "disconnected":
            self._button(self._form, "Share again", lambda: self._start_lan(self._lost_share),
                         primary=True).pack(fill="x")
        elif self.view == "file":
            self._label(self._form, self._picked_file.name, "muted").pack(anchor="w", pady=(0, self.ui.px(10)))
            row = tk.Frame(self._form, bg=self.ui.colors["bg"]); row.pack(fill="x")
            self._button(row, "Local network", lambda: self._start_lan(self._picked_file), primary=True).pack(side="left", fill="x", expand=True)
            self._button(row, "Internet", lambda: self.start_online(self._picked_file)).pack(side="left", fill="x", expand=True, padx=(self.ui.px(5), 0))
        elif self.view == "confirm":
            row = tk.Frame(self._form, bg=self.ui.colors["bg"]); row.pack(fill="x")
            self._button(row, "Cancel", self._cancel_confirmation).pack(side="right", padx=(0, self.ui.px(5)))
            self._button(row, "Upload", lambda: self.start_online(self._online_path, confirmed=True), primary=True).pack(side="right")
        elif self.view == "upload":
            self._progress = ttk.Progressbar(self._form, mode="determinate", maximum=100)
            self._progress.pack(fill="x", pady=self.ui.px(6)); self._progress["value"] = self._upload_percent
            self._button(self._form, "Cancel upload", self.cancel_upload).pack(fill="x")
        elif self.view == "wifi":
            _release_tk_var(getattr(self, "_wifi_security", None))
            self._wifi_security = tk.StringVar(master=self, value=self._wifi_values[1])
            self._label(self._form, "Network name (SSID)").pack(anchor="w")
            field = dict(bg=self.ui.colors["card"], fg=self.ui.colors["fg"],
                         insertbackground=self.ui.colors["fg"], font=self.ui.font(13),
                         relief="flat", highlightthickness=1, highlightbackground=self.ui.colors["border"],
                         highlightcolor=self.ui.colors["accent"])
            ssid = tk.Entry(self._form, **field)
            ssid.insert(0, self._wifi_values[0])
            ssid.pack(fill="x", ipady=self.ui.px(5))
            self._label(self._form, "Security").pack(anchor="w", pady=(self.ui.px(5), 0))
            colors = self.ui.colors
            security = tk.OptionMenu(self._form, self._wifi_security, "WPA", "WEP", "nopass")
            security.configure(bg=colors["card"], fg=colors["fg"], font=self.ui.font(13),
                               activebackground=colors["header_tile"], activeforeground=colors["fg"],
                               relief="flat", bd=0, takefocus=True, highlightthickness=1,
                               highlightbackground=colors["border"], highlightcolor=colors["accent"])
            security.pack(fill="x", ipady=self.ui.px(3))
            self._label(self._form, "Password").pack(anchor="w", pady=(self.ui.px(5), 0))
            password = tk.Entry(self._form, show="*", **field)
            password.insert(0, self._wifi_values[2])
            password.pack(fill="x", ipady=self.ui.px(5))
            self._wifi_entries = (ssid, password)
            row = tk.Frame(self._form, bg=self.ui.colors["bg"]); row.pack(fill="x", pady=(self.ui.px(7), 0))
            def make_qr():
                try:
                    from clipqr_wifi import wifi_payload
                    kind = self._wifi_security.get()
                    payload = wifi_payload(self.clipqr, ssid.get(), kind, password.get() if kind != "nopass" else None)
                    self._wifi_values = (ssid.get(), kind, "")
                    self._render(ssid.get(), f"Wi-Fi · {kind}", payload)
                except Exception as error:
                    self._status.configure(text=str(error))
            self._button(row, "Create QR code", make_qr, primary=True).pack(side="right")
            self._button(row, "Cancel", self.go_back).pack(side="right", padx=(0, self.ui.px(5)))
            ssid.bind("<Return>", lambda _e: make_qr())
            password.bind("<Return>", lambda _e: make_qr())

    def show_link(self):
        if self._receiver is not None:
            self._set_status("Stop the active Receive session before creating a link.")
            return
        self._online_result = None
        self.link_var.set(self._web_value)
        self.view = "link"
        self._display_view()

    def create_link(self):
        value = self.link_var.get().strip()
        self._web_value = value
        import clipqr_qr
        if not clipqr_qr.valid_web_link(value):
            self._link_error.configure(text="Use an http:// or https:// address.", fg=self.ui.colors["error"])
            return
        self._render(value, "", value, link=None)

    def copy_qr(self):
        import clipqr_qr
        if self._pil_qr:
            try:
                clipqr_qr.copy_qr_image(self._pil_qr, self.winfo_id())
                self._set_status("QR code copied.")
            except OSError as error:
                self._set_status(str(error))

    def save_qr(self):
        if not self._pil_qr: return
        self.dialog_open = True
        try:
            path = filedialog.asksaveasfilename(parent=self, defaultextension=".png",
                filetypes=[("PNG image", "*.png")])
            if path: self._pil_qr.save(path, format="PNG")
        except OSError as error:
            self._set_status(str(error))
        finally:
            self.dialog_open = False

    def save_png(self):
        return self.save_qr()

    def go_back(self):
        if self.view == "result" and getattr(self, "_result_kind", None) == "web":
            self.view = "link"
            self.link_var.set(self._web_value)
        elif self.view == "wifi":
            try:
                self._wifi_values = (self._wifi_entries[0].get(), self._wifi_security.get(),
                                     self._wifi_entries[1].get())
            except (AttributeError, tk.TclError):
                pass
            self.view = "chooser"
        elif self.view == "confirm":
            return self._cancel_confirmation()
        elif self.view == "networks" and self.share.url:
            return self._show_lan_result()
        else:
            if self.view == "disconnected":
                self._lost_share = None
            if self.view == "link": self._web_value = self.link_var.get()
            self.view = "chooser"
        if self.view == "chooser":
            self._clipboard_payload_value = None
            self._probe_clipboard()
        self._display_view()

    def _set_status(self, text):
        self._status_text = text
        try:
            status = getattr(self, "_status", None)
            if status and status.winfo_exists():
                status.configure(text=text)
                if not status.winfo_manager():
                    status.pack(fill="x", pady=self.ui.px(3))
        except tk.TclError:
            pass

    def _set_activity(self) -> None:
        if self.on_activity:
            try:
                self.on_activity(bool(self.share.url) or self._busy or
                                 self.__dict__.get("_receiver") is not None)
            except tk.TclError:
                if not self._closed:
                    raise

    def show_receive(self, force_qr: bool = False) -> None:
        """Start a one-phone receive session on the selected active LAN."""
        if self._closed or self._pending_action is not None or self._busy:
            return
        if self.share.url:
            self._set_status("Stop the active share before starting Receive.")
            return
        if self._receiver is not None:
            self._popup_hidden = False
            self._display_receive_view()
            return
        self._receive_failure_details = False
        try:
            origin = receive_origin_from_env()
        except ValueError as error:
            self._popup_hidden = False
            self._receive_view = "ended"
            self._receive_message = str(error)
            self._display_receive_view()
            return
        choices = list(self.clipqr.windows_lan_choices())
        if not choices:
            self._popup_hidden = False
            self._receive_view = "ended"
            self._receive_message = "Connect to Wi-Fi or Ethernet before receiving."
            self._display_receive_view()
            return
        # Match the existing LAN chooser's first active address, then pin both
        # route prefix and interface identity for the lifetime of the session.
        address = choices[0][0]
        from clipqr_receive.controller import Receiver
        from clipqr_receive import windows
        try:
            prefix, identity = windows.network(address)
        except Exception as error:
            self._popup_hidden = False
            self._receive_view = "ended"
            self._receive_message = f"Could not verify the active network: {error}"
            self._display_receive_view()
            return
        self._receive_generation += 1
        generation = self._receive_generation
        self._probe_id += 1
        self.view = "receive"
        self._receive_items.clear()
        self._receive_progress = {}
        self._popup_hidden = False
        self._receive_view = "preparing"
        self._receive_preparing_slow = False
        self._display_receive_view()
        self._cancel_receive_timer()
        self._receive_slow_timer = self.after(4000, self._mark_receive_slow)

        def network_ok():
            try:
                current = self.clipqr.windows_lan_choices()
                if address not in dict(current):
                    return False
                return windows.network(address) == (prefix, identity)
            except Exception:
                return False

        def emit(kind, data):
            self._post(self._receive_event, generation, kind, data)

        try:
            from clipqr_receive.trust import TrustStore

            trust_store = TrustStore()
            trusted_device = None if force_qr else trust_store.get_primary()
            try:
                receiver = Receiver(
                    origin,
                    address,
                    prefix,
                    emit,
                    network_ok,
                    require_transfer_approval=True,
                    trusted_device=trusted_device,
                    trust_store=trust_store,
                )
            except TypeError:
                receiver = Receiver(origin, address, prefix, emit, network_ok)
            self._receiver = receiver
            self._receive_guard = windows.guard(
                self, lambda: receiver.stop())
            receiver.start()
            self._set_activity()
        except Exception as error:
            self._receiver = None
            if self._receive_guard:
                self._receive_guard()
                self._receive_guard = None
            self._receive_view = "ended"
            self._receive_message = f"Could not start receiving: {error}"
            self._display_receive_view()

    def _cancel_receive_timer(self):
        for attr in ("_receive_timer", "_receive_slow_timer"):
            timer = getattr(self, attr, None)
            if timer:
                try:
                    self.after_cancel(timer)
                except tk.TclError:
                    pass
                setattr(self, attr, None)

    def _mark_receive_slow(self):
        self._receive_slow_timer = None
        if self._closed or self.view != "receive" or self._receive_view != "preparing":
            return
        self._receive_preparing_slow = True
        lbl = getattr(self, "_receive_preparing_label", None)
        if lbl is not None:
            try:
                if lbl.winfo_exists():
                    lbl.configure(
                        text="Starting the ClipQR server (this can take up to 30 seconds)…"
                    )
            except tk.TclError:
                pass

    def _receive_event(self, generation: int, kind: str, data: dict) -> None:
        from clipqr_receive.debug import trace

        if self._closed or generation != self._receive_generation:
            trace("ui", "receive_event_stale", generation=generation, current=self._receive_generation, kind=kind)
            return
        trace(
            "ui",
            "receive_event",
            generation=generation,
            kind=kind,
            view=self._receive_view,
            reason=data.get("reason"),
            link=data.get("link"),
        )
        if kind == "qr":
            # QR payload is deliberately display-only; no export/copy action.
            try:
                import clipqr_qr
                matrix = self.clipqr.qr_matrix(str(data["url"]))
                image = clipqr_qr.render_matrix(matrix, self.ui.px(128))
                _release_photo_image(self._receive_qr)
                self._receive_qr = ImageTk.PhotoImage(image, master=self)
                self._receive_deadline = _receive_expiry(data)
                self._receive_relay_available = bool(data.get("relay_available", True))
                self._receive_view = "scan"
                self._receive_tick()
            except Exception as error:
                self._receive_view = "ended"
                self._receive_message = f"Could not display pairing code: {error}"
        elif kind == "confirm":
            try:
                deadline = _receive_expiry(data)
            except TypeError as error:
                self._receive_view = "ended"
                self._receive_message = f"Could not display pairing code: {error}"
                return
            self._receive_code = str(data.get("code", ""))
            self._receive_deadline = deadline
            self._receive_view = "approve"
            self._receive_tick()
        elif kind == "trusted_wait":
            self._cancel_receive_timer()
            if data.get("url"):
                try:
                    import clipqr_qr

                    matrix = self.clipqr.qr_matrix(str(data["url"]))
                    image = clipqr_qr.render_matrix(matrix, self.ui.px(128))
                    _release_photo_image(self._receive_qr)
                    self._receive_qr = ImageTk.PhotoImage(image, master=self)
                except Exception:  # noqa: BLE001
                    self._receive_qr = None
            self._receive_view = "trusted_wait"
        elif kind == "transfer_request":
            self._cancel_receive_timer()
            self._receive_transfer_request = dict(data)
            self._receive_view = "transfer_request"
            self._popup_hidden = False
            self.deiconify()
            self.lift()
        elif kind == "trusted_saved":
            self._set_status("Phone remembered for 1-tap reconnect.")
            return
        elif kind == "trusted_save_failed":
            msg = str(
                data.get("message")
                or "Could not remember phone. Delete %LOCALAPPDATA%\\ClipQR\\trusted_devices.json and pair again."
            )
            self._receive_notice = msg
            self._set_status(msg)
            if self._receive_view == "connected":
                self._display_receive_view()
            return
        elif kind == "connected":
            self._cancel_receive_timer()
            self._receive_folder = str(data.get("folder", ""))
            self._receive_link = "relay" if data.get("link") == "relay" else "direct"
            self._receive_link_label = (
                "Encrypted via server"
                if self._receive_link == "relay"
                else "Encrypted direct transfer"
            )
            self._receive_recovered = data.get("recovered") is True
            self._receive_view = "connected"
            self._receive_cancel_transfer_id = None
            self._receive_last_progress_draw = 0.0
            self._receive_notice = ""
        elif kind == "item":
            self._cancel_receive_timer()
            item = dict(data)
            item["_received_at"] = time.monotonic()
            self._receive_items.insert(0, item)
            del self._receive_items[30:]
            try:
                from clipqr_receive import windows
                session_generation = generation
                windows.notify(self, str(data.get("kind", "item")), str(data.get("value", "")),
                               lambda: self._receive_copy_if_current(item, session_generation),
                               lambda: self._receive_review_if_current(item, session_generation))
            except Exception:
                pass
            if self._receive_view not in ("activity", "recent"):
                self._receive_view = "connected"
        elif kind == "progress":
            self._cancel_receive_timer()
            self._receive_progress = dict(data)
            now = time.monotonic()
            last_draw = getattr(self, "_receive_last_progress_draw", 0.0)
            received = data.get("received", 0)
            total = data.get("total", 1)
            if self._receive_view == "progress" and now - last_draw < 0.15 and received < total:
                return
            self._receive_last_progress_draw = now
            self._receive_view = "progress"
        elif kind == "idle":
            self._cancel_receive_timer()
            self._receive_view = "connected"
        elif kind in ("interrupted",):
            self._cancel_receive_timer()
            seconds = data.get("seconds", 30)
            self._receive_recovery_seconds = (
                seconds if type(seconds) is int and seconds > 0 else 30
            )
            self._receive_view = "interrupted"
            self._receive_message = "Network changed or the connection was interrupted."
        elif kind == "error":
            self._cancel_receive_timer()
            if (
                self._receiver is not None
                and self._receive_view
                in ("connected", "progress", "recent", "activity", "transfer_request")
            ):
                self._receive_notice = str(data.get("message") or "Transfer rejected.")
                self._receive_view = "connected"
            else:
                reason = data.get("reason")
                self._receive_failure_details = reason not in {"stopped", "phone_left", "rejected", "expired"}
                self._receive_view = "ended"
                self._receive_message = str(data.get("message", "The receive session has ended."))
                self._receive_finish()
        elif kind == "ended":
            self._cancel_receive_timer()
            reason = data.get("reason")
            self._receive_failure_details = reason not in {"stopped", "phone_left", "rejected", "expired"}
            self._receive_view = ("expired" if reason in {"expired", "qr_expired"} else
                                  "network_changed" if reason == "network" else "ended")
            self._receive_message = str(data.get(
                "message",
                "The encrypted relay reached its session limit."
                if reason == "relay_cap" else "The receive session has ended.",
            ))
            self._receive_finish()
        self._display_receive_view()

    def _receive_tick(self):
        from clipqr_receive.debug import trace

        self._cancel_receive_timer()
        if self._closed or self._receive_view not in ("scan", "approve"):
            trace("ui", "receive_tick_ignored", view=self._receive_view)
            return
        if (
            self._receive_view == "approve"
            and self._receiver is not None
            and self._receiver.approved is True
        ):
            trace("ui", "receive_tick_ignored_approved")
            return
        remaining = max(0, int(self._receive_deadline - time.monotonic()))
        self._receive_expiry_text = (f"Expires in {remaining // 60:02d}:{remaining % 60:02d}"
                                     if self._receive_view == "scan" else
                                     f"Approval expires in {remaining} seconds")
        if remaining <= 0:
            trace("ui", "receive_tick_expired", view=self._receive_view)
            expired = self._receive_view == "scan"
            self._receive_finish()
            self._receive_view = "expired" if expired else "ended"
            self._receive_message = ("Pairing code expired."
                                     if expired else "Phone approval timed out.")
            self._display_receive_view()
        else:
            self._display_receive_view()
            self._receive_timer = self.after(1000, self._receive_tick)

    def _receive_finish(self):
        from clipqr_receive.debug import trace

        trace(
            "ui",
            "receive_finish",
            generation=self._receive_generation,
            view=self._receive_view,
            has_receiver=self._receiver is not None,
        )
        self._receive_generation += 1
        _release_photo_image(self._receive_qr)
        self._receive_qr = None
        self._receive_code = ""
        self._receive_items.clear()
        self._receive_review_item = None
        self._receive_review_generation = -1
        self._cancel_receive_timer()
        if self._receive_guard:
            self._receive_guard()
            self._receive_guard = None
        receiver, self._receiver = self._receiver, None
        if receiver:
            receiver.stop()
            threading.Thread(target=receiver.join, kwargs={"timeout": 5},
                             daemon=True, name="ClipQR-receive-join").start()
        self._set_activity()

    def _receive_approve(self):
        from clipqr_receive.debug import trace

        if not self._receiver or self._receive_view != "approve":
            return
        remember_var = getattr(self, "_receive_remember_var", None)
        remember = bool(remember_var.get()) if remember_var is not None else False
        if remember:
            try:
                ok = self._receiver.approve(remember=True)
            except TypeError:
                ok = self._receiver.approve()
        else:
            ok = self._receiver.approve()
        if time.monotonic() >= self._receive_deadline or not ok:
            trace("ui", "receive_approve", ok=False)
            self._receive_view = "ended"
            self._receive_message = "Phone approval timed out. Start a new receive session."
            self._receive_finish()
            self._display_receive_view()
            return
        self._cancel_receive_timer()
        trace("ui", "receive_approve", ok=True, remember=remember)

    def _receive_accept_transfer(self):
        if self._receiver and hasattr(self._receiver, "accept_transfer"):
            self._receiver.accept_transfer()
        self._receive_view = "connected"
        self._display_receive_view()

    def _receive_decline_transfer(self):
        if self._receiver and hasattr(self._receiver, "decline_transfer"):
            self._receiver.decline_transfer()
        self._receive_view = "connected"
        self._display_receive_view()

    def start_qr_receive(self):
        self._receive_finish()
        self.show_receive(force_qr=True)

    def forget_trusted_phone(self):
        try:
            from clipqr_receive.trust import TrustStore

            TrustStore().clear()
        except Exception:  # noqa: BLE001,S110
            pass
        self._receive_finish()
        self.show_receive(force_qr=True)

    def _receive_reject(self):
        from clipqr_receive.debug import trace

        trace("ui", "receive_reject")
        if self._receiver:
            reject = getattr(self._receiver, "reject", None)
            if callable(reject) and reject():
                self._cancel_receive_timer()
                self._receive_view = "ended"
                self._receive_message = "The phone connection was rejected."
                self._display_receive_view()
                return
            self._receive_finish()
            self._receive_view = "ended"
            self._receive_message = "The phone connection was rejected."
            self._display_receive_view()

    def _receive_cancel_transfer(self):
        if self._receiver:
            self._receiver.cancel_transfer()

    def _receive_copy(self, item):
        value = str(item.get("value", ""))
        from clipqr_receive import windows
        if item.get("kind") == "file":
            try:
                windows.copy_file(self, value)
                self._set_status("File copied.")
            except (OSError, ValueError) as error:
                self._set_status(f"That received file is no longer available: {error}")
        elif item.get("kind") in ("text", "link"):
            self.clipboard_clear()
            self.clipboard_append(value)

    def _receive_show(self, item):
        from clipqr_receive import windows
        if item.get("kind") == "file":
            try:
                windows.open_folder(str(item.get("value", "")))
            except (OSError, ValueError) as error:
                self._set_status(f"That received file is no longer available: {error}")

    def _receive_item_is_current(self, item, generation):
        return (not self._closed and generation == self._receive_generation
                and any(candidate is item for candidate in self._receive_items))

    def _receive_copy_if_current(self, item, generation):
        if self._receive_item_is_current(item, generation):
            self._receive_copy(item)

    def _receive_show_if_current(self, item, generation):
        if self._receive_item_is_current(item, generation):
            self._receive_show(item)

    def _receive_review_if_current(self, item, generation):
        if self._receive_item_is_current(item, generation):
            self._popup_hidden = False
            if self.tray:
                self.deiconify()
                self.lift()
            self._receive_review_item = item
            self._receive_review_generation = generation
            self._receive_view = "review_item"
            self._display_receive_view()

    def _receive_show_activity(self):
        self._receive_view = "activity"
        self._display_receive_view()

    def _receive_clear(self):
        self._receive_items.clear()
        self._receive_view = "activity"
        self._display_receive_view()

    def review_received(self):
        self._popup_hidden = False
        if self.tray:
            self.deiconify()
            self.lift()
        self._receive_view = "recent"
        self._display_receive_view()

    def open_received_folder(self):
        from clipqr_receive import windows
        try:
            windows.open_folder(getattr(self, "_receive_folder", None))
        except (OSError, ValueError) as error:
            self._set_status(f"The received folder is no longer available: {error}")

    def stop_receiving(self):
        if self._receiver is not None:
            self._receive_view = "ended"
            self._receive_message = "Receiving stopped."
            self._receive_finish()
            self._display_receive_view()

    def receiving_active(self) -> bool:
        return self._receiver is not None

    def _render(self, caption: str, status: str = "", payload: str | None = None,
                *, link: str | None = None, lan: bool = False) -> None:
        if self._closed:
            return
        if self._popup_hidden:
            self._set_activity()
            return
        try:
            self._pil_qr = None
            if payload:
                import clipqr_qr
                matrix = self.clipqr.qr_matrix(payload)
                self._pil_qr = clipqr_qr.render_matrix(matrix, 512)
                display = clipqr_qr.render_matrix(matrix, self.ui.px(140))
                _release_photo_image(self._qr_image)
                self._qr_image = ImageTk.PhotoImage(display, master=self)
            else:
                _release_photo_image(self._qr_image)
                self._qr_image = None
        except Exception as error:
            _release_photo_image(self._qr_image)
            self._qr_image = None
            payload = None
            caption, status = "Could not create QR code", str(error)
        self._current_link = link
        self._caption_text, self._status_text = caption, status
        self._result_kind = "web" if self.view == "link" else "share"
        self.view = "result" if payload else "message"
        self._display_view()

    def _post(self, callback: Callable, *args: Any, **kwargs: Any) -> None:
        self._ui_queue.put((callback, args, kwargs))

    def _drain_ui_queue(self) -> None:
        if self._closed:
            return
        try:
            while True:
                try:
                    callback, args, kwargs = self._ui_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    callback(*args, **kwargs)
                except Exception:
                    self.report_callback_exception(*sys.exc_info())
        finally:
            if not self._closed:
                try:
                    self._queue_after = self.after(40, self._drain_ui_queue)
                except tk.TclError:
                    pass

    def _set_actions_enabled(self, enabled: bool) -> None:
        for button in self.action_buttons:
            button.configure(state="normal" if enabled else "disabled")

    def _cancel_pending_clipboard(self) -> None:
        if self._pending_action == "clipboard":
            self._operation_id += 1
            self._pending_action = None
            self._set_actions_enabled(True)

    def show_clipboard(self) -> None:
        if self._receiver is not None:
            self._set_status("Stop the active Receive session before sharing the clipboard.")
            return
        self._popup_hidden = False
        if self._busy or self._pending_action is not None or self.dialog_open:
            return
        self._online_result = None
        self._operation_id += 1
        operation_id = self._operation_id
        self._pending_action = "clipboard"
        self._set_actions_enabled(False)
        self._render("Reading clipboard…")
        def work() -> None:
            try:
                self._post(self._clipboard_done, operation_id, *self.clipqr.clipboard_payload())
            except Exception as error:
                self._post(self._clipboard_error, operation_id, str(error))
        threading.Thread(target=work, daemon=True, name="ClipQR-clipboard").start()

    def _clipboard_done(self, operation_id: int, kind: str, payload: Any) -> None:
        if self._closed or operation_id != self._operation_id:
            return
        self._pending_action = None
        self._set_actions_enabled(True)
        if kind == "file":
            self._clipboard_payload_value = ("file", Path(payload))
            self.share_file(payload)
        else:
            text = str(payload)
            self._clipboard_payload_value = ("text", text)
            self._render(text, "", text)

    def _clipboard_error(self, operation_id: int, message: str) -> None:
        if self._closed or operation_id != self._operation_id:
            return
        self._pending_action = None
        self._set_actions_enabled(True)
        self._render("Clipboard unavailable", message)

    def choose_file(self) -> None:
        self._cancel_pending_clipboard()
        if self._busy or self._pending_action is not None:
            return
        path = self._pick_file("Share a file")
        if path:
            self._picked_file = Path(path)
            self._show_file_options(self._picked_file)

    def _show_file_options(self, path: Path) -> None:
        self._caption_text = self._status_text = ""
        self.view = "file"
        self._picked_file = path
        self._display_view()

    def share_file(self, path: Path | str) -> None:
        if self._receiver is not None:
            self._set_status("Stop the active Receive session before sharing a file.")
            return
        self._start_lan(Path(path))

    def _start_lan(self, path: Path, address=None) -> None:
        self._popup_hidden = False
        if self._busy or self._pending_action is not None:
            return
        self._online_result = None
        self._lost_share = None
        self._operation_id += 1
        operation_id = self._operation_id
        self._pending_action = "lan"
        self._set_actions_enabled(False)
        self._caption_text = f"Preparing {path.name}…"
        self._status_text = "Checking the local link…"
        self.view = "pending"
        self._display_view()
        def work() -> None:
            try:
                url = self.share.start(path, address)
                self._post(self._lan_done, operation_id, path, url)
            except Exception as error:
                self._post(self._lan_error, operation_id, str(error))
        threading.Thread(target=work, daemon=True, name="ClipQR-LAN-start").start()

    def _lan_done(self, operation_id: int, path: Path, url: str) -> None:
        if self._closed or operation_id != self._operation_id:
            return
        self._pending_action = None
        self._set_actions_enabled(True)
        self._watch_network(refresh=False)
        if self._pending_action is None:
            self._show_lan_result()

    def _show_lan_result(self):
        url = self.share.url
        if not url:
            return
        ip = self.share.server.server_address[0]
        name = dict(self._lan_choices).get(ip, "LAN")
        self._render(self.share.path.name, f"{name} · {ip}\nScan on the same Wi-Fi or LAN.",
                     url, link=url, lan=True)

    def _choose_network(self):
        self._picked_file = self.share.path
        self._caption_text = "Switching networks replaces the current link."
        self._status_text = ""
        self.view = "networks"
        self._display_view()

    def _watch_network(self, refresh=True):
        """Retire unbound URLs; never silently expose the file on a different LAN."""
        if self._network_after:
            self.after_cancel(self._network_after)
            self._network_after = None
        server = self.share.server
        if self._closed or sys.platform != "win32" or not server:
            return
        ip = server.server_address[0]
        if ip.startswith("127."):
            return
        self._network_after = self.after(4000, self._watch_network)
        if self._pending_action or self.dialog_open:
            return
        try:
            choices = self.clipqr.windows_lan_choices()
        except OSError:
            return  # A transient query failure does not mean the network vanished.
        changed = self._lan_choices != choices
        self._lan_choices = choices
        if ip not in dict(choices):
            self._lost_share = self.share.path
            self.stop_share()
        elif refresh and changed and self.view == "networks":
            self._display_view()
        elif refresh and changed and self._current_link == self.share.url:
            self._show_lan_result()

    def _show_disconnected(self):
        self.view = "disconnected"
        self._caption_text = "The previous link stopped working."
        self._status_text = "Reconnect to Wi-Fi or Ethernet, then share again to create a new QR code."
        self._display_view()

    def _lan_error(self, operation_id: int, message: str) -> None:
        if self._closed or operation_id != self._operation_id:
            return
        self._pending_action = None
        self._set_actions_enabled(True)
        if self.share.url:
            self._render(self.share.path.name, f"New share failed: {message}",
                         self.share.url, link=self.share.url, lan=True)
        else:
            self._render("Could not share file", message)

    def _pick_file(self, title: str) -> str:
        self.dialog_open = True
        try:
            return filedialog.askopenfilename(parent=self, title=title)
        finally:
            self.dialog_open = False
            if self.tray:
                try:
                    if self.winfo_viewable():
                        self.after_idle(self.focus_force)
                except tk.TclError:
                    pass

    def start_online(self, path: Path | str, *, confirmed: bool = False) -> None:
        self._popup_hidden = False
        self._cancel_pending_clipboard()
        if self._busy or self._pending_action is not None:
            return
        path = Path(path)
        self._online_result = None
        if not confirmed:
            self._online_path = self._picked_file = path
            self._caption_text = (f"{path.name} will be uploaded to a third-party provider. Anyone with "
                                  "the resulting link can download it. Providers may retain files under their policies.")
            self._status_text = ""
            self.view = "confirm"
            self._display_view()
            return
        self._begin_upload(path)

    def _cancel_confirmation(self) -> None:
        self._show_file_options(self._picked_file)

    def _begin_upload(self, path: Path) -> None:
        if self._receiver is not None:
            self._set_status("Stop the active Receive session before uploading.")
            return
        cancel = threading.Event()
        self._upload_cancel, self._busy = cancel, True
        self._pending_action = "upload"
        self._upload_provider, self._upload_percent = None, 0
        self._online_result = None
        self._set_actions_enabled(False)
        self._caption_text, self._status_text = path.name, "Preparing upload."
        self.view = "upload"
        self._display_view()
        def progress(provider: str, percent: int) -> None:
            self._post(self._upload_progress, provider, percent)
        def work() -> None:
            try:
                result = self.clipqr.upload_online(path, progress, cancel)
                self._post(self._online_done, *result)
            except Exception as error:
                self._post(self._online_error, str(error))
        threading.Thread(target=work, daemon=True, name="ClipQR-upload").start()

    def _upload_progress(self, provider: str, percent: int) -> None:
        self._upload_provider = provider
        self._upload_percent = max(0, min(100, percent))
        if self._popup_hidden:
            return
        self._status_text = f"{provider} · {self._upload_percent}%"
        if self.view == "upload":
            self._progress["value"] = self._upload_percent
            self._status.configure(text=self._status_text)

    def _online_done(self, url: str, provider: str, retention: str) -> None:
        self._busy = False
        self._pending_action = None
        self._online_result = (url, provider, retention)
        self._set_actions_enabled(True)
        self._render(url, f"Uploaded via {provider}. Retention: {retention}", url, link=url)

    def _online_error(self, message: str) -> None:
        self._busy = False
        self._pending_action = None
        self._set_actions_enabled(True)
        self._render("Upload canceled" if self._upload_cancel and self._upload_cancel.is_set() else "Upload failed", message)

    def cancel_upload(self) -> None:
        if self._upload_cancel:
            self._upload_cancel.set()
            if not self._popup_hidden:
                self._set_status("Canceling upload…")

    def copy_link(self) -> None:
        value = self._current_link
        if value:
            self.clipboard_clear()
            self.clipboard_append(value)
            self._status.configure(text="Link copied.")

    def show_wifi(self) -> None:
        if self._receiver is not None:
            self._set_status("Stop the active Receive session before creating a Wi-Fi QR code.")
            return
        self._popup_hidden = False
        self._cancel_pending_clipboard()
        if self._busy or self._pending_action is not None:
            return
        self._online_result = None
        self.view = "wifi"
        self._caption_text = ""
        if self._wifi_values == ("", "WPA", ""):
            from clipqr_wifi import current_network
            try:
                ssid, security, _ = current_network()
                self._wifi_values = (ssid, security, "")
            except (ValueError, OSError, RuntimeError):
                self._caption_text = "Enter the network details manually."
        self._status_text = "Scanning shares this network’s credentials."
        self._display_view()

    def stop_share(self) -> None:
        if self._pending_action is not None:
            return
        self._operation_id += 1
        operation_id = self._operation_id
        self._pending_action = "stop"
        if not self._lost_share:
            self._online_result = None
        if self._network_after:
            self.after_cancel(self._network_after)
            self._network_after = None
        self._lan_choices = []
        self._set_actions_enabled(False)
        def work() -> None:
            try:
                self.share.stop()
                self._post(self._stop_done, operation_id, None)
            except Exception as error:
                self._post(self._stop_done, operation_id, str(error))
        threading.Thread(target=work, daemon=True, name="ClipQR-LAN-stop").start()

    def _stop_done(self, operation_id: int, error: str | None) -> None:
        if self._closed or operation_id != self._operation_id:
            return
        self._pending_action = None
        self._set_actions_enabled(True)
        if error:
            self._render("Could not stop share", error)
        elif self._lost_share:
            self._set_activity()
            if self.view in ("networks", "pending") or (self._current_link and not self._online_result):
                self._show_disconnected()
            elif self.view in ("chooser", "result") and not self._popup_hidden:
                self._display_view()
        else:
            self._render("Sharing stopped", "The local link is no longer available.")

    def show_popup(self) -> None:
        self._popup_hidden = False
        if hasattr(self, "ui") and self.ui:
            self.ui.refresh(dpi=self._dpi)
        if self._busy:
            status = (f"{self._upload_provider} · {self._upload_percent}%"
                      if self._upload_provider else "Upload in progress.")
            self._status_text = status
            self.view = "upload"
            self._display_view()
        elif self._pending_action is not None:
            self.view = "pending"
            self._display_view()
        elif self._online_result:
            url, provider, retention = self._online_result
            self._render(url, f"Uploaded via {provider}. Retention: {retention}", url, link=url)
        elif self.share.url:
            self._show_lan_result()
        elif self._lost_share:
            self._show_disconnected()
        else:
            self.view = "chooser"
            self._clipboard_payload_value = None
            self._display_view()
            self._probe_clipboard()
        self.deiconify()
        self.lift()

    def _clipboard_detail(self):
        if not self._clipboard_payload_value:
            return "Nothing copied yet."
        return "Copied file" if self._clipboard_payload_value[0] == "file" else "Copied text"

    def _probe_clipboard(self):
        self._probe_id += 1
        probe = self._probe_id
        def work():
            try:
                result = self.clipqr.clipboard_payload()
            except Exception:
                result = None
            self._post(self._chooser_clipboard_done, probe, result)
        threading.Thread(target=work, daemon=True, name="ClipQR-clipboard-probe").start()

    def _chooser_clipboard_done(self, probe, result):
        if self._closed or self._popup_hidden or self.view != "chooser" or probe != self._probe_id:
            return
        button = getattr(self, "clipboard_button", None)
        if button is None or not button.winfo_exists():
            return
        self._clipboard_payload_value = result
        button.configure(detail=self._clipboard_detail(), state="normal" if result else "disabled")

    def _clipboard_action(self):
        value = getattr(self, "_clipboard_payload_value", None)
        if not value: return
        kind, payload = value
        if kind == "file": self.share_file(payload)
        else: self._render(str(payload), "", str(payload))

    def close(self) -> None:
        if self.dialog_open or self._closed:
            return
        self._cancel_pending_clipboard()
        if self._receiver is not None and not self._receiver.approved:
            self._receive_finish()
        self._popup_hidden = True
        self._probe_id += 1
        self._clipboard_payload_value = None
        self._wifi_values = ("", "WPA", "")
        self._web_value = ""
        self.link_var.set("")
        self._qr_image = self._pil_qr = None
        self._current_link = None
        self._caption_text = self._status_text = ""
        self.action_buttons = []
        if self.tray:
            self.withdraw()
            for child in self.panel.winfo_children():
                _release_widget_images(child)
                child.destroy()
        else:
            self.shutdown()

    def _release_tk_resources(self) -> None:
        """Detach Tk Variables and PhotoImages on the main thread before destroy."""
        try:
            _release_widget_images(self.panel)
        except tk.TclError:
            pass
        for img_attr in ("_qr_image", "_receive_qr"):
            _release_photo_image(getattr(self, img_attr, None))
            setattr(self, img_attr, None)
        for var_attr in ("link_var", "_wifi_security", "_receive_remember_var"):
            _release_tk_var(getattr(self, var_attr, None))
            setattr(self, var_attr, None)

    def shutdown(self) -> None:
        if self._shutdown_started:
            return
        self._shutdown_started = True
        self._closed = True
        if self._receiver is not None:
            self._receive_finish()
        else:
            self._cancel_receive_timer()
        self.cancel_upload()
        for timer_name in ("_queue_after", "_initial_after", "_network_after"):
            timer = getattr(self, timer_name, None)
            if timer:
                try:
                    self.after_cancel(timer)
                except tk.TclError:
                    pass
                setattr(self, timer_name, None)
        self._release_tk_resources()
        try:
            self.share.shutdown()
        finally:
            try:
                if self.on_activity:
                    self.on_activity(False)
            except Exception:
                pass
            try:
                self.destroy()
            except tk.TclError:
                pass


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--debug",
        action="store_true",
        help="print detailed live debug logs to stderr",
    )
    args = parser.parse_args(argv)
    if args.debug:
        from clipqr_receive import debug

        debug.enable(True)
        debug.trace("gui", "debug_enabled")
    app = ClipQRWidget()
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
