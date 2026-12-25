"""Live, privacy-safe stderr tracing enabled via --debug or CLIPQR_DEBUG=1."""

from __future__ import annotations

import os
import sys
import threading
from datetime import datetime
from typing import Any

_enabled: bool = False
_lock = threading.Lock()
_REDACTED_KEYS = frozenset({
    "secret",
    "box",
    "offer_box",
    "answer_box",
    "sdp",
    "url",
    "value",
    "text",
    "payload",
    "data",
    "key",
    "token",
    "password",
    "cookie",
    "authorization",
})


def enable(value: bool = True) -> None:
    global _enabled
    _enabled = bool(value)


def is_enabled() -> bool:
    if _enabled:
        return True
    env = os.environ.get("CLIPQR_DEBUG", "").strip().lower()
    return env in {"1", "true", "yes", "on"}


def _format_value(key: str, value: Any) -> str:
    if key.lower() in _REDACTED_KEYS:
        if isinstance(value, (str, bytes, bytearray)):
            return f"<redacted len={len(value)}>"
        return "<redacted>"
    if isinstance(value, BaseException):
        text = f"{type(value).__name__}: {value}"
    elif isinstance(value, str):
        text = value
    else:
        text = repr(value)
    if len(text) > 200:
        text = text[:197] + "..."
    return text.replace("\r", "\\r").replace("\n", "\\n")


def trace(component: str, event: str, **fields: Any) -> None:
    if not is_enabled():
        return
    try:
        stream = sys.stderr
        if stream is None:
            return
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        parts = [f"[{ts}] [clipqr:{component}] {event}"]
        for key, value in fields.items():
            if value is None:
                continue
            parts.append(f"{key}={_format_value(key, value)}")
        line = " ".join(parts) + "\n"
        with _lock:
            stream.write(line)
            stream.flush()
    except Exception:  # noqa: BLE001,S110
        pass


def trace_exc(component: str, event: str, exc: BaseException, **fields: Any) -> None:
    trace(component, event, exc=exc, **fields)
