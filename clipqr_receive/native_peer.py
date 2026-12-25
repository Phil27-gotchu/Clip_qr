"""Native Go/Pion WebRTC DataChannel peer adapter for full Wi-Fi speed."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import struct
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .debug import trace
from .transport import _MAX_BINARY_BYTES, _MAX_SDP_BYTES, _MAX_TEXT_BYTES, _validate_sdp

_FRAME_CONTROL = 1
_FRAME_TEXT = 2
_FRAME_BINARY = 3
_HEADER = struct.Struct(">BI")
_MAX_CONTROL_BYTES = 256 * 1024
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def native_binary_path() -> Path | None:
    """Return path to bundled clipqr-rtc.exe if present and enabled."""
    flag = os.environ.get("CLIPQR_RECEIVE_NATIVE_RTC", "").strip().lower()
    if flag in {"0", "false", "no", "off"}:
        return None
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "clipqr_receive" / "bin" / "clipqr-rtc.exe")
    candidates.append(Path(__file__).resolve().parent / "bin" / "clipqr-rtc.exe")
    for path in candidates:
        if path.is_file():
            return path
    return None


class NativeDirectPeer:
    """Direct on-link WebRTC DataChannel backed by the Go Pion sidecar."""

    def __init__(
        self,
        address: str,
        prefix: int,
        on_message: Callable[[str | bytes], None],
        on_state: Callable[[str], None],
        *,
        channel_label: str = "clipqr-v2",
        binary_path: Path | None = None,
    ) -> None:
        if not callable(on_message) or not callable(on_state):
            raise TypeError("callbacks must be callable")
        if channel_label not in {"clipqr-v1", "clipqr-v2"}:
            raise ValueError("unsupported data-channel label")
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise ValueError("address must be a numeric IPv4 address") from exc
        if not isinstance(ip, ipaddress.IPv4Address) or ip.is_unspecified or ip.is_multicast:
            raise ValueError("address must be a usable IPv4 unicast address")
        if isinstance(prefix, bool) or not isinstance(prefix, int) or not 1 <= prefix <= 32:
            raise ValueError("prefix must be between 1 and 32")
        self.address = str(ip)
        self.prefix = prefix
        self.network = ipaddress.ip_network(f"{self.address}/{prefix}", strict=False)
        self.on_message = on_message
        self.on_state = on_state
        self.channel_label = channel_label
        self._binary = binary_path if binary_path is not None else native_binary_path()
        if self._binary is None or not self._binary.is_file():
            raise FileNotFoundError("clipqr-rtc.exe is not available")
        self.channel: Any | None = None
        self.pc: Any | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._offer_future: asyncio.Future[str] | None = None
        self._answer_future: asyncio.Future[None] | None = None
        self._open = False
        self._closed = False
        self._local_bound = False
        self._nominated_local: str | None = None
        self._nominated_remote: str | None = None
        self._diagnostic: str | None = None
        self._sent_state: str | None = None

    def _emit(self, state: str) -> None:
        if self._sent_state == state:
            return
        self._sent_state = state
        self.on_state(state)

    def _write_frame(self, kind: int, payload: bytes) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdin.is_closing():
            raise ConnectionError("native rtc sidecar is not running")
        proc.stdin.write(_HEADER.pack(kind, len(payload)))
        if payload:
            proc.stdin.write(payload)

    def _write_control(self, message: dict[str, Any]) -> None:
        payload = json.dumps(message, separators=(",", ":")).encode("utf-8")
        if len(payload) > _MAX_CONTROL_BYTES:
            raise ValueError("control message exceeds limit")
        self._write_frame(_FRAME_CONTROL, payload)

    async def _read_exact(self, stream: asyncio.StreamReader, n: int) -> bytes:
        return await stream.readexactly(n)

    async def _reader(self) -> None:
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        stdout = proc.stdout
        try:
            while not self._closed:
                hdr = await self._read_exact(stdout, _HEADER.size)
                kind, length = _HEADER.unpack(hdr)
                if kind == _FRAME_CONTROL:
                    if length > _MAX_CONTROL_BYTES:
                        self._diagnostic = "route_error"
                        self._emit("failed")
                        break
                    raw = await self._read_exact(stdout, length)
                    self._handle_control(json.loads(raw.decode("utf-8")))
                elif kind == _FRAME_TEXT:
                    if length > _MAX_TEXT_BYTES:
                        self._diagnostic = "route_error"
                        self._emit("failed")
                        break
                    raw = await self._read_exact(stdout, length)
                    self.on_message(raw.decode("utf-8"))
                elif kind == _FRAME_BINARY:
                    if length > _MAX_BINARY_BYTES:
                        self._diagnostic = "route_error"
                        self._emit("failed")
                        break
                    raw = await self._read_exact(stdout, length)
                    self.on_message(raw)
                else:
                    self._diagnostic = "route_error"
                    self._emit("failed")
                    break
        except (asyncio.IncompleteReadError, asyncio.CancelledError):
            pass
        except Exception as exc:  # noqa: BLE001
            trace("native_rtc", "reader_error", exc=exc)
            if not self._closed:
                self._diagnostic = "route_error"
                self._emit("failed")
        finally:
            self._open = False
            if self._offer_future is not None and not self._offer_future.done():
                self._offer_future.set_exception(ConnectionError("native rtc exited"))
            if self._answer_future is not None and not self._answer_future.done():
                self._answer_future.set_exception(ConnectionError("native rtc exited"))
            if not self._closed:
                self._emit("closed")

    def _handle_control(self, msg: dict[str, Any]) -> None:
        op = msg.get("op")
        if op == "offer":
            sdp = msg.get("sdp")
            if self._offer_future is not None and not self._offer_future.done():
                if isinstance(sdp, str) and sdp:
                    self._offer_future.set_result(sdp)
                else:
                    self._offer_future.set_exception(ValueError("empty native offer"))
        elif op == "answer_ok":
            if self._answer_future is not None and not self._answer_future.done():
                self._answer_future.set_result(None)
        elif op == "error":
            err = RuntimeError(str(msg.get("message") or "native rtc error"))
            if self._offer_future is not None and not self._offer_future.done():
                self._offer_future.set_exception(err)
            elif self._answer_future is not None and not self._answer_future.done():
                self._answer_future.set_exception(err)
            else:
                self._diagnostic = "route_error"
                self._emit("failed")
        elif op == "state":
            state = msg.get("state")
            if state == "open":
                local = msg.get("local")
                remote = msg.get("remote")
                self._nominated_local = local if isinstance(local, str) else None
                self._nominated_remote = remote if isinstance(remote, str) else None
                self._open = self._pair_ok()
                if self._open:
                    trace("native_rtc", "open", local=local, remote=remote)
                    self._emit("open")
                else:
                    self._diagnostic = "off_subnet"
                    self._emit("failed")
            elif state in {"disconnected", "failed", "closed"}:
                self._open = False
                diag = msg.get("diagnostic")
                if isinstance(diag, str) and diag:
                    self._diagnostic = diag
                elif state == "failed" and self._diagnostic is None:
                    self._diagnostic = "ice_failed"
                trace("native_rtc", "state", state=state, diagnostic=self._diagnostic)
                self._emit(state)

    def _pair_ok(self) -> bool:
        if not self._local_bound or not self._nominated_local or not self._nominated_remote:
            return False
        try:
            local = ipaddress.ip_address(self._nominated_local)
            remote = ipaddress.ip_address(self._nominated_remote)
        except ValueError:
            return False
        return (
            local == ipaddress.ip_address(self.address)
            and remote.version == 4
            and remote in self.network
        )

    async def offer(self) -> str:
        if self._proc is not None:
            raise RuntimeError("native offer already started")
        kwargs: dict[str, Any] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.DEVNULL,
            "limit": 1024 * 1024,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = _CREATE_NO_WINDOW
        assert self._binary is not None
        trace("native_rtc", "spawn", binary=self._binary.name, address=self.address, prefix=self.prefix)
        self._proc = await asyncio.create_subprocess_exec(str(self._binary), **kwargs)
        try:
            loop = asyncio.get_running_loop()
            self._offer_future = loop.create_future()
            self._reader_task = loop.create_task(self._reader())
            self._write_control({
                "op": "init",
                "address": self.address,
                "prefix": self.prefix,
                "label": self.channel_label,
            })
            assert self._proc.stdin is not None
            await self._proc.stdin.drain()
            sdp = await asyncio.wait_for(self._offer_future, timeout=15.0)
            if len(sdp.encode("utf-8")) > _MAX_SDP_BYTES:
                raise ValueError("local native offer is oversized")
            self._local_bound = True
            trace("native_rtc", "offer_ready", bytes=len(sdp))
            return sdp
        except BaseException:
            await self.close()
            raise

    async def answer(self, sdp: str) -> None:
        if self._proc is None or self._closed:
            raise RuntimeError("native peer is not open")
        remote = _validate_sdp(sdp, "answer", self.network)
        loop = asyncio.get_running_loop()
        self._answer_future = loop.create_future()
        self._write_control({"op": "answer", "sdp": remote})
        assert self._proc.stdin is not None
        await self._proc.stdin.drain()
        await asyncio.wait_for(self._answer_future, timeout=10.0)
        trace("native_rtc", "answer_applied")

    def send(self, data: str | bytes) -> None:
        if not isinstance(data, (str, bytes)):
            raise TypeError("data must be str or bytes")
        if isinstance(data, str):
            payload = data.encode("utf-8")
            if len(payload) > _MAX_TEXT_BYTES:
                raise ValueError(f"data exceeds {_MAX_TEXT_BYTES} bytes")
            kind = _FRAME_TEXT
        else:
            payload = data
            if len(payload) > _MAX_BINARY_BYTES:
                raise ValueError(f"data exceeds {_MAX_BINARY_BYTES} bytes")
            kind = _FRAME_BINARY
        if not self.is_open():
            raise ConnectionError("native data channel is not open on the selected route")
        self._write_frame(kind, payload)

    def is_open(self) -> bool:
        return bool(not self._closed and self._open and self._pair_ok())

    def route_diagnostic(self) -> str | None:
        if self._diagnostic is not None:
            return self._diagnostic
        if self._proc is not None and not self._local_bound:
            return "local_bind"
        return None

    def route_safe_while_connecting(self) -> bool:
        if self._closed or self._diagnostic in {"local_bind", "off_subnet", "route_error", "ice_failed"}:
            return False
        if self._nominated_local and self._nominated_remote:
            return self._pair_ok()
        return True

    def route_ok(self) -> bool:
        if self._closed:
            return False
        if self._nominated_local and self._nominated_remote:
            return self._pair_ok()
        return False

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._open = False
        proc = self._proc
        if proc is not None:
            try:
                if proc.stdin is not None and not proc.stdin.is_closing():
                    self._write_control({"op": "close"})
                    proc.stdin.close()
            except Exception:  # noqa: BLE001,S110
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001,S110
                    pass
        if self._reader_task is not None and not self._reader_task.done():
            self._reader_task.cancel()
        if proc is not None:
            transport = getattr(proc, "_transport", None)
            if transport is not None:
                try:
                    transport.close()
                except Exception:  # noqa: BLE001,S110
                    pass
        trace("native_rtc", "closed", diagnostic=self._diagnostic)
        self._emit("closed")
