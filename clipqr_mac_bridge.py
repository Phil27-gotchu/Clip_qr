"""JSON-line stdio bridge for the native macOS SwiftUI menu-bar UI.

Keeps all ClipQR business logic (clipboard reading, QR matrix encoding,
local HTTP file sharing, internet uploads, and Wi-Fi detection) in Python so
the SwiftUI app only handles native macOS presentation.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import ipaddress
import json
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

from clipqr_lan import verify_local_share
from clipqr_wifi import current_network as detect_wifi_network, wifi_payload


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


def _load_clipqr():
    root = Path(__file__).resolve().parent
    for candidate in (root / "clipqr_module.py", root / "clipqr"):
        if candidate.is_file():
            loader = importlib.machinery.SourceFileLoader("clipqr_backend", str(candidate))
            spec = importlib.util.spec_from_loader("clipqr_backend", loader)
            module = importlib.util.module_from_spec(spec)
            sys.modules["clipqr_backend"] = module
            loader.exec_module(module)
            return module
    raise RuntimeError("Could not locate clipqr backend module")


class MacBridge:
    def __init__(self, emit):
        self.backend = _load_clipqr()
        self._emit = emit
        self._lock = threading.Lock()
        self._server = None
        self._share_thread = None
        self._share_path: Path | None = None
        self._share_token: str | None = None
        self._share_port: int | None = None
        self._upload_cancel: threading.Event | None = None

    def stop_share(self) -> dict:
        with self._lock:
            server = self._server
            self._server = None
            self._share_thread = None
            self._share_path = None
            self._share_token = None
            self._share_port = None
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        return {"active": False}

    def _start_local_share(self, path: Path, preferred_ip: str | None = None) -> dict:
        self.stop_share()
        resolved, size, mime = self.backend.validate_share_file(path, online=False)
        choices = self.backend.lan_choices()
        ip = preferred_ip or self.backend.lan_ipv4()
        if not ip and choices:
            ip = choices[0][1]
        if not ip:
            raise self.backend.ClipQRError(
                "No active Wi-Fi or local network IPv4 address was found."
            )
        server = self.backend.ShareServer(ip, resolved, size, mime)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = server.share_url
        try:
            verify_local_share(url, size)
        except Exception:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
            raise
        with self._lock:
            self._server = server
            self._share_thread = thread
            self._share_path = resolved
            self._share_token = server.share_path
            self._share_port = server.server_address[1]
        return {
            "kind": "file",
            "payload": url,
            "caption": f"{resolved.name} ({_format_bytes(size)})",
            "filename": resolved.name,
            "size": size,
            "selected_ip": ip,
            "interfaces": [{"label": label, "ip": addr} for label, addr in choices],
            "matrix": self.backend.qr_matrix(url),
            "active_share": True,
        }

    def switch_lan_ip(self, ip: str) -> dict:
        with self._lock:
            path = self._share_path
        if path is None:
            raise self.backend.ClipQRError("No local share is currently active.")
        return self._start_local_share(path, preferred_ip=ip)

    def clipboard_status(self) -> dict:
        try:
            kind, value = self.backend.clipboard_payload()
        except Exception as err:
            return {"available": False, "subtitle": "Nothing copied yet.", "error": str(err)}
        if kind == "file":
            return {"available": True, "kind": "file", "subtitle": f"File: {Path(value).name}"}
        preview = " ".join(str(value).split())
        if len(preview) > 42:
            preview = preview[:39] + "..."
        return {"available": True, "kind": "text", "subtitle": preview or "Text copied"}

    def open_clipboard(self) -> dict:
        kind, value = self.backend.clipboard_payload()
        if kind == "file":
            return self._start_local_share(Path(value))
        text = str(value)
        return {
            "kind": "text",
            "payload": text,
            "caption": text if len(text) <= 80 else text[:77] + "...",
            "matrix": self.backend.qr_matrix(text),
            "active_share": False,
        }

    def qr_for_link(self, url: str) -> dict:
        cleaned = (url or "").strip()
        if not valid_web_link(cleaned):
            raise self.backend.ClipQRError("Enter a valid http:// or https:// address.")
        return {
            "kind": "link",
            "payload": cleaned,
            "caption": cleaned,
            "matrix": self.backend.qr_matrix(cleaned),
            "active_share": False,
        }

    def detect_wifi(self) -> dict:
        ssid, security, password = detect_wifi_network()
        return {
            "ssid": ssid,
            "security": security,
            "needs_password": security != "nopass",
            "password": password or "",
        }

    def qr_for_wifi(self, ssid: str, security: str, password: str | None) -> dict:
        payload = wifi_payload(self.backend, ssid, security, password)
        return {
            "kind": "wifi",
            "payload": payload,
            "caption": f"Wi-Fi: {ssid}",
            "matrix": self.backend.qr_matrix(payload),
            "active_share": False,
        }

    def start_upload_online(self, req_id: str, path_str: str) -> None:
        self.cancel_upload()
        cancel = threading.Event()
        self._upload_cancel = cancel
        path = Path(path_str)

        def run():
            try:
                def on_status(message):
                    self._emit({"event": "upload_status", "id": req_id, "message": str(message)})

                def on_progress(sent, total):
                    self._emit({
                        "event": "upload_progress",
                        "id": req_id,
                        "sent": int(sent),
                        "total": int(total),
                    })

                host, url = self.backend.upload_online(
                    path,
                    status=on_status,
                    progress=on_progress,
                    cancel=cancel,
                )
                self._emit({
                    "event": "upload_done",
                    "id": req_id,
                    "result": {
                        "kind": "online",
                        "payload": url,
                        "caption": f"{path.name} via {host}",
                        "host": host,
                        "matrix": self.backend.qr_matrix(url),
                        "active_share": False,
                    },
                })
            except Exception as err:
                self._emit({"event": "upload_error", "id": req_id, "error": str(err)})

        threading.Thread(target=run, daemon=True).start()

    def cancel_upload(self) -> dict:
        if self._upload_cancel is not None:
            self._upload_cancel.set()
        return {"cancelled": True}

    def handle(self, req: dict) -> dict | None:
        op = req.get("op")
        req_id = req.get("id")
        if op == "ping":
            return {"id": req_id, "ok": True, "result": {"pong": True}}
        if op == "clipboard_status":
            return {"id": req_id, "ok": True, "result": self.clipboard_status()}
        if op == "open_clipboard":
            return {"id": req_id, "ok": True, "result": self.open_clipboard()}
        if op == "qr_for_link":
            return {"id": req_id, "ok": True, "result": self.qr_for_link(req.get("url", ""))}
        if op == "share_file_local":
            res = self._start_local_share(Path(req["path"]), req.get("ip"))
            return {"id": req_id, "ok": True, "result": res}
        if op == "switch_lan_ip":
            return {"id": req_id, "ok": True, "result": self.switch_lan_ip(req["ip"])}
        if op == "stop_share":
            return {"id": req_id, "ok": True, "result": self.stop_share()}
        if op == "detect_wifi":
            return {"id": req_id, "ok": True, "result": self.detect_wifi()}
        if op == "qr_for_wifi":
            res = self.qr_for_wifi(req.get("ssid", ""), req.get("security", "WPA"), req.get("password"))
            return {"id": req_id, "ok": True, "result": res}
        if op == "start_upload_online":
            self.start_upload_online(str(req_id), req["path"])
            return {"id": req_id, "ok": True, "result": {"started": True}}
        if op == "cancel_upload":
            return {"id": req_id, "ok": True, "result": self.cancel_upload()}
        if op == "quit":
            self.cancel_upload()
            self.stop_share()
            return {"id": req_id, "ok": True, "result": {"quit": True}}
        raise ValueError(f"Unknown op: {op}")


def _format_bytes(size: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} GiB"


def main() -> int:
    write_lock = threading.Lock()

    def emit(obj: dict) -> None:
        line = json.dumps(obj, separators=(",", ":"))
        with write_lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    bridge = MacBridge(emit)
    try:
        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            req_id = None
            try:
                req = json.loads(raw)
                req_id = req.get("id")
                resp = bridge.handle(req)
                if resp is not None:
                    emit(resp)
                if req.get("op") == "quit":
                    break
            except Exception as err:
                emit({"id": req_id, "ok": False, "error": str(err)})
    finally:
        bridge.cancel_upload()
        bridge.stop_share()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
