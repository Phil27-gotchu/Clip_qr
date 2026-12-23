"""QR image rendering, clipboard export, and link validation helpers."""
from __future__ import annotations

import ctypes
import ipaddress
from io import BytesIO
import os
import time
from ctypes import wintypes
from urllib.parse import urlsplit

from PIL import Image, ImageDraw


INK = "#151b28"


def qr_image(backend, text, min_size=512) -> Image.Image:
    """Render a QR matrix to a crisp RGB image with a four-module quiet zone."""
    return render_matrix(backend.qr_matrix(text), min_size)


def render_matrix(matrix, min_size):
    """Render an already encoded payload, e.g. for preview and export."""
    if not matrix or any(len(row) != len(matrix) for row in matrix):
        raise ValueError("QR matrix must be a non-empty square")
    if not isinstance(min_size, int) or min_size <= 0:
        raise ValueError("min_size must be a positive integer")
    modules = len(matrix) + 8
    scale = max(1, min_size // modules)
    side = modules * scale
    image = Image.new("RGB", (side, side), "white")
    draw = ImageDraw.Draw(image)
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            if dark:
                x0, y0 = (x + 4) * scale, (y + 4) * scale
                draw.rectangle((x0, y0, x0 + scale - 1, y0 + scale - 1), fill=INK)
    return image


def _dib_bytes(image: Image.Image) -> bytes:
    stream = BytesIO()
    image.convert("RGB").save(stream, format="BMP")
    # Windows CF_DIB expects the DIB header and pixel array, not the 14-byte
    # BITMAPFILEHEADER prefix emitted by Pillow's BMP writer.
    return stream.getvalue()[14:]


def _windows_last_error() -> int:
    """Windows ctypes last-error; Linux ctypes has no get_last_error."""
    getter = getattr(ctypes, "get_last_error", None)
    return int(getter()) if getter else 0


def copy_qr_image(image: Image.Image, hwnd) -> None:
    """Place a CF_DIB on the Windows clipboard; clipboard owns transferred memory."""
    if os.name != "nt":
        raise OSError("QR image clipboard export is only supported on Windows")
    data = _dib_bytes(image)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
    kernel.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel.GlobalLock.argtypes = (wintypes.HGLOBAL,)
    kernel.GlobalLock.restype = ctypes.c_void_p
    kernel.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
    kernel.GlobalUnlock.restype = wintypes.BOOL
    kernel.GlobalFree.argtypes = (wintypes.HGLOBAL,)
    kernel.GlobalFree.restype = wintypes.HGLOBAL
    user.OpenClipboard.argtypes = (wintypes.HWND,)
    user.OpenClipboard.restype = wintypes.BOOL
    user.EmptyClipboard.argtypes = ()
    user.EmptyClipboard.restype = wintypes.BOOL
    user.SetClipboardData.argtypes = (wintypes.UINT, wintypes.HANDLE)
    user.SetClipboardData.restype = wintypes.HANDLE
    user.CloseClipboard.argtypes = ()
    user.CloseClipboard.restype = wintypes.BOOL

    handle = kernel.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
    if not handle:
        raise OSError(_windows_last_error(), "GlobalAlloc failed")
    locked = False
    opened = False
    transferred = False
    try:
        ptr = kernel.GlobalLock(handle)
        if not ptr:
            raise OSError(_windows_last_error(), "GlobalLock failed")
        locked = True
        ctypes.memmove(ptr, data, len(data))
        kernel.GlobalUnlock(handle)
        locked = False
        for attempt in range(10):
            if user.OpenClipboard(hwnd):
                opened = True
                break
            if attempt < 9:
                time.sleep(0.02)
        if not opened:
            raise OSError(_windows_last_error(), "OpenClipboard failed")
        if not user.EmptyClipboard():
            raise OSError(_windows_last_error(), "EmptyClipboard failed")
        if not user.SetClipboardData(8, handle):  # CF_DIB
            raise OSError(_windows_last_error(), "SetClipboardData failed")
        transferred = True
    finally:
        if locked:
            kernel.GlobalUnlock(handle)
        if opened:
            user.CloseClipboard()
        if not transferred:
            kernel.GlobalFree(handle)


def valid_web_link(text: str) -> bool:
    """Return whether text is a syntactically valid absolute HTTP(S) URL."""
    if not isinstance(text, str) or not text or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in text):
        return False
    if "\\" in text:
        return False
    try:
        parsed = urlsplit(text)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            return False
        if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
            return False
        authority = parsed.netloc
        if authority.startswith("["):
            close = authority.find("]")
            if close < 0 or authority[close + 1:] not in ("",) and not authority[close + 1:].startswith(":"):
                return False
            suffix = authority[close + 1:]
            if suffix == ":" or (suffix and not suffix[1:].isdigit()):
                return False
        else:
            if authority.count(":") > 1:
                return False
            if ":" in authority:
                port_text = authority.rsplit(":", 1)[1]
                if not port_text or not port_text.isdigit():
                    return False
        host = parsed.hostname
        if not host:
            return False
        port = parsed.port
        if port is not None and not 1 <= port <= 65535:
            return False
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            pass
        # Reject IPv4-looking numeric hosts that fail strict IPv4 parsing rather
        # than accepting them as ordinary DNS names.
        if all(c in "0123456789." for c in host) and "." in host:
            return False
        if host.lower() == "localhost":
            return True
        if host.endswith(".."):
            return False
        domain = host[:-1] if host.endswith(".") else host
        labels = domain.split(".")
        if not domain or len(labels) < 2:
            return False
        for label in labels:
            ascii_label = label.encode("idna").decode("ascii")
            if (not ascii_label or len(ascii_label) > 63 or ascii_label.startswith("-")
                    or ascii_label.endswith("-")
                    or any(not (c.isalnum() or c == "-") for c in ascii_label)):
                return False
        return len(domain.encode("idna")) <= 253
    except (ValueError, UnicodeError):
        return False
