"""Windows-only helpers for receive-session lifecycle and explicit actions."""
from __future__ import annotations

import contextlib
import ctypes
import ipaddress
import os
import socket
import sys
import threading
import tkinter as tk
from pathlib import Path
from urllib.parse import urlsplit


def network(address: str) -> tuple[int, str]:
    """Return prefix and NLM network GUID for the exact active IP adapter."""
    if sys.platform != "win32":
        raise OSError("Receive requires Windows network identity.")
    try:
        ipaddress.IPv4Address(address)
    except ipaddress.AddressValueError as error:
        raise OSError("The selected adapter address is invalid.") from error

    # Reuse the project's SDK-accurate IP Helper structures, but retain the
    # adapter GUID that windows_lan_choices intentionally omits.
    import clipqr_gui
    backend = clipqr_gui.load_clipqr()
    query, Adapter = backend._windows_adapter_api()
    c = ctypes
    size = c.c_uint32(15360)
    for _ in range(3):
        buffer = c.create_string_buffer(size.value)
        result = query(2, 0x8E, None, buffer, c.byref(size))  # AF_INET
        if result != 111:
            break
    if result:
        raise OSError("Windows could not read the selected network adapter.")
    matches = []
    current = c.cast(buffer, c.POINTER(Adapter))
    while current:
        adapter = current.contents
        current = adapter.next
        if adapter.status != 1 or not adapter.id:
            continue
        entry = adapter.unicast
        while entry:
            unicast = entry.contents
            entry = unicast.next
            if (unicast.dad != 4 or not unicast.sockaddr.data or
                    unicast.sockaddr.size < 16):
                continue
            raw = c.string_at(unicast.sockaddr.data, 8)
            if int.from_bytes(raw[:2], "little") == 2 and socket.inet_ntoa(raw[4:8]) == address:
                matches.append((int(unicast.prefix),
                                c.string_at(adapter.id).decode("ascii", errors="strict")))
    if len(matches) != 1:
        raise OSError("The selected network adapter is no longer uniquely available.")
    prefix, adapter_guid = matches[0]
    network_guid = _network_list_guid(adapter_guid)
    return prefix, f"{adapter_guid.casefold()}|{network_guid}"


class _GUID(ctypes.Structure):
    _fields_ = [("data1", ctypes.c_uint32), ("data2", ctypes.c_uint16),
                ("data3", ctypes.c_uint16), ("data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, value):
        raw = __import__("uuid").UUID(value).bytes_le
        return cls.from_buffer_copy(raw)

    def text(self):
        return str(__import__("uuid").UUID(bytes_le=bytes(self)))


def _network_list_guid(adapter_guid: str) -> str:
    """Get the active NLM network GUID mapped to an adapter GUID via COM."""
    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    ole32.CoInitializeEx.restype = ctypes.c_long
    initialized = ole32.CoInitializeEx(None, 0x2)  # apartment-threaded, per caller
    rpc_e_changed_mode = -2147417850  # 0x80010106: already initialized as MTA
    if initialized < 0 and initialized != rpc_e_changed_mode:
        raise OSError("Windows Network List Manager could not initialize on this thread.")
    manager = ctypes.c_void_p()
    manager_clsid = _GUID.parse("DCB00C01-570F-4A9B-8D69-199FDBA5723B")
    manager_iid = _GUID.parse("DCB00000-570F-4A9B-8D69-199FDBA5723B")

    def method(interface, index, restype, *argtypes):
        table = ctypes.cast(interface, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(table[index])

    def release(interface):
        if interface:
            method(interface, 2, ctypes.c_ulong)(interface)

    try:
        hr = ole32.CoCreateInstance(ctypes.byref(manager_clsid), None, 23,
                                    ctypes.byref(manager_iid), ctypes.byref(manager))
        if hr < 0 or not manager:
            raise OSError("Windows Network List Manager is unavailable.")
        connections = ctypes.c_void_p()
        # INetworkListManager derives from IDispatch: GetNetworkConnections
        # is the tenth vtable slot (IUnknown + IDispatch + six methods).
        hr = method(manager, 9, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
            manager, ctypes.byref(connections))
        if hr < 0 or not connections:
            raise OSError("Windows has no active network connections.")
        try:
            expected = adapter_guid.casefold().strip("{}")
            enumerated = 0
            while True:
                item = ctypes.c_void_p()
                fetched = ctypes.c_ulong()
                hr = method(connections, 8, ctypes.c_long, ctypes.c_ulong,
                            ctypes.POINTER(ctypes.c_void_p),
                            ctypes.POINTER(ctypes.c_ulong))(
                                connections, 1, ctypes.byref(item), ctypes.byref(fetched))
                if hr < 0:
                    raise OSError("Windows could not enumerate active networks.")
                if not fetched.value:
                    break
                enumerated += 1
                try:
                    adapter = _GUID()
                    network_id = _GUID()
                    # INetworkConnection::GetAdapterId is slot 12. Its
                    # GetNetwork returns an INetwork whose ID is slot 11.
                    get_adapter = method(item, 12, ctypes.c_long, ctypes.POINTER(_GUID))
                    network = ctypes.c_void_p()
                    get_network = method(item, 7, ctypes.c_long,
                                         ctypes.POINTER(ctypes.c_void_p))
                    if get_adapter(item, ctypes.byref(adapter)) < 0 or \
                            get_network(item, ctypes.byref(network)) < 0 or not network:
                        raise OSError("Windows could not identify the active network.")
                    try:
                        get_network_id = method(network, 11, ctypes.c_long,
                                                ctypes.POINTER(_GUID))
                        if get_network_id(network, ctypes.byref(network_id)) < 0:
                            raise OSError("Windows could not read the active network GUID.")
                    finally:
                        release(network)
                    if adapter.text().casefold().strip("{}") == expected:
                        return network_id.text()
                finally:
                    release(item)
        finally:
            release(connections)
        raise OSError(
            "Windows did not map the selected adapter to an active network GUID "
            f"(connections={enumerated}).")
    finally:
        release(manager)
        if initialized in (0, 1):
            ole32.CoUninitialize()


def _bind_root_destroy(root, callback):
    callbacks = getattr(root, "_clipqr_destroy_callbacks", None)
    if callbacks is None:
        callbacks = set()
        root._clipqr_destroy_callbacks = callbacks

        def _dispatch(event):
            if event.widget is not root:
                return
            for cb in tuple(callbacks):
                with contextlib.suppress(Exception):
                    cb()

        root.bind("<Destroy>", _dispatch, add="+")
    callbacks.add(callback)

    def _unbind():
        callbacks.discard(callback)

    return _unbind


def guard(root, on_revoke):
    """Install Windows power/session guards; return idempotent uninstaller."""
    if sys.platform != "win32":
        return lambda: None
    lock = threading.Lock()
    active = True
    def revoke(*_args):
        nonlocal active
        with lock:
            if not active:
                return
            active = False
        for dismiss in tuple(getattr(root, "_clipqr_toasts", ())):
            dismiss()
        on_revoke()

    old = root.wm_protocol("WM_DELETE_WINDOW")
    unbind_destroy = _bind_root_destroy(root, revoke)
    # Subclass the Tk HWND to catch lock, suspend and session-end messages.
    hwnd = root.winfo_id()
    user32 = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p,
                                       ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t)
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                       ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
    user32.CallWindowProcW.restype = ctypes.c_ssize_t
    def dispatch(handle, message, wparam, lparam):
        if message in (0x0010, 0x0016, 0x0218, 0x02B1):
            with contextlib.suppress(Exception):
                revoke()
        return user32.CallWindowProcW(previous, handle, message, wparam, lparam)
    callback = callback_type(dispatch)
    set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
    set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
    set_long.restype = ctypes.c_void_p
    previous = set_long(hwnd, -4, ctypes.cast(callback, ctypes.c_void_p))
    root._clipqr_guard_callback = callback
    try:
        registered = ctypes.windll.wtsapi32.WTSRegisterSessionNotification(hwnd, 0)
        if not registered:
            raise OSError("Windows session notifications could not be registered.")
    except (AttributeError, OSError):
        set_long(hwnd, -4, previous)
        root._clipqr_guard_callback = None
        raise OSError("Windows session lifecycle notifications are unavailable.")

    def cleanup():
        nonlocal active
        with lock:
            active = False
        unbind_destroy()
        for dismiss in tuple(getattr(root, "_clipqr_toasts", ())):
            dismiss()
        try:
            ctypes.windll.wtsapi32.WTSUnRegisterSessionNotification(hwnd)
            set_long(hwnd, -4, previous)
        except (OSError, ctypes.ArgumentError):
            pass
        root._clipqr_guard_callback = None
        if old:
            root.wm_protocol("WM_DELETE_WINDOW", old)
    return cleanup


def notify(root, kind, value, on_copy, on_review):
    """Show private, actionable in-app notification; never preview content."""
    if not root.winfo_exists():
        return lambda: None
    from .win11_polish import (
        apply_win11_chrome,
        fade_in,
        fade_out,
        is_dark_color,
        work_area_rect,
    )

    colors = getattr(getattr(root, "ui", None), "colors", None)
    if not isinstance(colors, dict):
        try:
            from clipqr_style import _system_appearance

            colors = _system_appearance()[0]
        except Exception:  # noqa: BLE001
            colors = {
                "bg": "#F7F9FC", "fg": "#20242B", "muted": "#4D596C",
                "accent": "#005FB8", "card": "#FFFFFF", "border": "#D6DDE8",
                "header_tile": "#E7F1FC",
            }
    bg = colors.get("bg", "#F7F9FC")
    fg = colors.get("fg", "#20242B")
    muted = colors.get("muted", "#4D596C")
    accent = colors.get("accent", "#005FB8")
    card = colors.get("card", "#FFFFFF")
    border = colors.get("border", "#D6DDE8")
    header_tile = colors.get("header_tile", "#E7F1FC")
    dark = is_dark_color(bg)
    accent_fg = "#111827" if is_dark_color(accent) is False and dark else "#FFFFFF"
    accent_hover = "#7EB8F7" if dark else "#004C93"
    card_hover = "#38465A" if dark else "#EEF2F9"

    alive = True
    animate = bool(getattr(root, "tray", False))
    toast = tk.Toplevel(root)
    toast.withdraw()
    toast.overrideredirect(True)
    toast.configure(bg=border)
    try:
        toast.attributes("-topmost", True)
        if animate:
            toast.attributes("-alpha", 0.0)
    except tk.TclError:
        pass

    panel = tk.Frame(toast, bg=bg, width=298, height=200)
    panel.pack(padx=1, pady=1)
    panel.pack_propagate(False)
    content = tk.Frame(panel, bg=bg, width=270)
    content.pack(fill="both", expand=True, padx=14, pady=12)
    content.pack_propagate(False)

    header = tk.Frame(content, bg=bg, height=26)
    header.pack(fill="x")
    header.pack_propagate(False)
    tile = tk.Frame(header, bg=header_tile, width=24, height=24)
    tile.pack(side="left", padx=(0, 8), pady=1)
    tile.pack_propagate(False)
    glyph_img = None
    icon_lbl = None
    try:
        from PIL import ImageTk

        from clipqr_assets import glyph

        glyph_img = ImageTk.PhotoImage(glyph("qr", 14, accent), master=toast)
        icon_lbl = tk.Label(tile, image=glyph_img, bg=header_tile, bd=0)
        icon_lbl.image = glyph_img
        icon_lbl.pack(expand=True)
    except Exception:  # noqa: BLE001
        tk.Label(tile, text="▦", bg=header_tile, fg=accent,
                 font=("Segoe UI", -14, "bold")).pack(expand=True)
    tk.Label(header, text="ClipQR", bg=bg, fg=fg,
             font=("Segoe UI", -15, "bold")).pack(side="left")

    dismiss_after = None

    def _cancel_dismiss():
        nonlocal dismiss_after
        if dismiss_after is not None:
            with contextlib.suppress(tk.TclError):
                toast.after_cancel(dismiss_after)
            dismiss_after = None

    def _destroy_now():
        nonlocal alive, glyph_img, icon_lbl
        alive = False
        _cancel_dismiss()
        if icon_lbl is not None:
            icon_lbl.image = None
            icon_lbl = None
        if glyph_img is not None:
            photo = getattr(glyph_img, "_PhotoImage__photo", None)
            if photo is not None and getattr(photo, "name", None):
                name = photo.name
                photo.name = None
                with contextlib.suppress(tk.TclError, RuntimeError, AttributeError):
                    photo.tk.call("image", "delete", name)
            glyph_img = None
        getattr(root, "_clipqr_toasts", set()).discard(close)
        with contextlib.suppress(tk.TclError):
            toast.destroy()

    def close(instant=False):
        nonlocal alive
        if not alive:
            return
        alive = False
        _cancel_dismiss()
        getattr(root, "_clipqr_toasts", set()).discard(close)
        if animate and not instant:
            fade_out(toast, duration_ms=80, on_done=_destroy_now)
        else:
            with contextlib.suppress(tk.TclError):
                toast.destroy()

    close_btn = tk.Label(
        header, text="×", bg=bg, fg=muted,
        font=("Segoe UI", -16), width=2, cursor="hand2",
    )
    close_btn.pack(side="right")
    close_btn.bind("<Enter>", lambda _e: close_btn.configure(fg=fg, bg=card_hover))
    close_btn.bind("<Leave>", lambda _e: close_btn.configure(fg=muted, bg=bg))
    close_btn.bind("<Button-1>", lambda _e: close())

    title = {"link": "Link", "text": "Text", "file": "File"}.get(
        str(kind).lower(), "Item")
    tk.Label(content, text=f"{title} received from your phone",
             bg=bg, fg=fg, font=("Segoe UI", -18, "bold"),
             anchor="w", wraplength=270, justify="left").pack(
                 anchor="w", fill="x", pady=(8, 0))
    if str(kind).lower() == "link":
        try:
            parsed = urlsplit(str(value))
            hostname = parsed.hostname if parsed.scheme.lower() in ("http", "https") else None
        except ValueError:
            hostname = None
        if hostname:
            domain_row = tk.Frame(content, bg=bg, height=16)
            domain_row.pack(fill="x", pady=(8, 0))
            domain_row.pack_propagate(False)
            tk.Label(domain_row, text="↗", bg=bg, fg=muted,
                     font=("Segoe UI", -12), width=2).pack(side="left")
            tk.Label(domain_row, text=hostname, bg=bg, fg=muted,
                     font=("Segoe UI", -11), anchor="w").pack(
                         side="left", fill="x")
    tk.Label(content, text="Nothing was copied to your clipboard.",
             bg=bg, fg=muted, font=("Segoe UI", -11),
             anchor="w").pack(anchor="w", fill="x", pady=(8, 0))

    buttons = tk.Frame(content, bg=bg)
    buttons.pack(anchor="w", side="bottom", fill="x", pady=(0, 2))

    def act(callback):
        def invoke():
            if alive and root.winfo_exists():
                callback()
            close(instant=True)
        return invoke

    copy_btn = tk.Button(
        buttons, text="Copy", command=act(on_copy),
        bg=accent, fg=accent_fg, activebackground=accent_hover,
        activeforeground=accent_fg, relief="flat", bd=0,
        font=("Segoe UI", -12, "bold"), pady=5, cursor="hand2", takefocus=True,
    )
    copy_btn.pack(side="left", fill="x", expand=True, padx=(0, 8))
    copy_btn.bind("<Enter>", lambda _e: copy_btn.configure(bg=accent_hover))
    copy_btn.bind("<Leave>", lambda _e: copy_btn.configure(bg=accent))
    copy_btn.bind("<Return>", lambda _e: act(on_copy)())
    copy_btn.bind("<space>", lambda _e: act(on_copy)())

    review_btn = tk.Button(
        buttons, text="Review", command=act(on_review),
        bg=card, fg=fg, activebackground=card_hover,
        activeforeground=fg, relief="solid", bd=1,
        highlightbackground=border,
        font=("Segoe UI", -12, "bold"), pady=4, cursor="hand2", takefocus=True,
    )
    review_btn.pack(side="left", fill="x", expand=True)
    review_btn.bind("<Enter>", lambda _e: review_btn.configure(bg=card_hover))
    review_btn.bind("<Leave>", lambda _e: review_btn.configure(bg=card))
    review_btn.bind("<Return>", lambda _e: act(on_review)())
    review_btn.bind("<space>", lambda _e: act(on_review)())

    if not hasattr(root, "_clipqr_toasts"):
        root._clipqr_toasts = set()
    stack_index = len(root._clipqr_toasts)
    root._clipqr_toasts.add(close)

    toast.geometry("300x202")
    toast.update_idletasks()
    area = work_area_rect()
    if area is not None:
        _, top, right, bottom = area
    else:
        top = 0
        right = root.winfo_screenwidth()
        bottom = root.winfo_screenheight() - 48
    x = max(0, right - 300 - 16)
    y = max(top + 8, bottom - 202 - 16 - stack_index * (202 + 12))
    toast.geometry(f"300x202+{x}+{y}")
    apply_win11_chrome(toast, dark=dark, border_hex=border)
    toast.deiconify()
    if animate:
        fade_in(toast, duration_ms=130, slide_px=10, target_xy=(x, y))

    def _schedule_dismiss(delay_ms=9000):
        nonlocal dismiss_after
        _cancel_dismiss()
        if alive:
            dismiss_after = toast.after(delay_ms, close)

    toast.bind("<Enter>", lambda _e: _cancel_dismiss())
    toast.bind("<Leave>", lambda _e: _schedule_dismiss(3000))
    _schedule_dismiss(9000)
    unbind_destroy = _bind_root_destroy(root, lambda: close(instant=True))
    def _close_wrapper(instant=False):
        unbind_destroy()
        close(instant=instant)
    return _close_wrapper


def copy_file(root, path: str):
    """Explicitly place a single existing file on the Windows CF_HDROP."""
    if sys.platform != "win32":
        raise OSError("File clipboard is only available on Windows.")
    file_path = Path(path).resolve(strict=True)
    if not file_path.is_file():
        raise OSError("The received file is no longer available.")
    import win32clipboard
    import win32con
    win32clipboard.OpenClipboard(root.winfo_id())
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_HDROP, [str(file_path)])
    finally:
        win32clipboard.CloseClipboard()


def open_folder(path: str | None = None):
    """Open a known ClipQR destination or safely reveal a received file."""
    if sys.platform != "win32":
        raise OSError("Received folders are only available on Windows.")
    import subprocess
    if path:
        target = Path(path).resolve(strict=True)
        if target.is_file():
            subprocess.Popen(["explorer.exe", f"/select,{target}"])
            return
        if not target.is_dir():
            raise OSError("The received location is unavailable.")
    else:
        target = Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Downloads" / "ClipQR"
    target.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(["explorer.exe", str(target)])
