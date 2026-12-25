"""End-to-end encrypted relay link over the self-hosted /relay WebSocket."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from collections.abc import Callable
from typing import Any

from ..relay_crypto import MAX_FRAME_BYTES, MAX_PLAINTEXT_BYTES, RelayCipher
from .base import LinkError

RELAY_CAP_MAX = 1024**3
RELAY_SIDES = frozenset(("pc", "phone"))
_ROOM_RE = re.compile(r"[0-9a-f]{32}\Z")
_CHALLENGE_RE = re.compile(r"[0-9a-f]{64}\Z")


class RelayBudget:
    """Session-wide raw relay byte budget shared across reconnects."""

    def __init__(self, limit: int = RELAY_CAP_MAX) -> None:
        if type(limit) is not int or not 0 < limit <= RELAY_CAP_MAX:
            raise ValueError("relay budget must be between 1 and 1 GiB")
        self.limit = limit
        self.used = 0

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)

    def charge(self, amount: int) -> bool:
        if type(amount) is not int or amount < 0:
            raise ValueError("invalid relay byte count")
        if amount > self.remaining:
            return False
        self.used += amount
        return True

    def cap_from_server(self, reported: object) -> None:
        if type(reported) is not int or not 0 < reported <= RELAY_CAP_MAX:
            raise LinkError("invalid relay cap")
        if reported < self.used:
            raise LinkError("relay cap already exceeded")
        self.limit = min(self.limit, reported)


def _ws_is_open(ws: Any) -> bool:
    if ws is None:
        return False
    state = getattr(ws, "state", None)
    if state is not None:
        return getattr(state, "name", None) == "OPEN"
    return not getattr(ws, "closed", False)


class RelayLink:
    """One authenticated relay epoch with fresh challenge-bound cipher keys."""

    kind = "relay"
    label = "Encrypted via server"

    def __init__(
        self,
        ws: Any,
        cipher: RelayCipher,
        on_message: Callable[[str | bytes], None],
        on_state: Callable[[str], None],
        budget: RelayBudget,
        *,
        challenge: str,
        remote_challenge: str,
        handshake: dict[str, Any],
    ) -> None:
        if not isinstance(cipher, RelayCipher):
            raise TypeError("cipher must be a RelayCipher")
        if not callable(on_message) or not callable(on_state):
            raise TypeError("callbacks must be callable")
        if not isinstance(budget, RelayBudget):
            raise TypeError("budget must be a RelayBudget")
        self._ws = ws
        self._cipher = cipher
        self._on_message = on_message
        self._on_state = on_state
        self._budget = budget
        self.challenge = challenge
        self.remote_challenge = remote_challenge
        self.handshake = dict(handshake)
        self._peer_present = True
        self._closed = False
        self._sent_state: str | None = None
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=64)
        self._reader_task: asyncio.Task[None] | None = None
        self._writer_task: asyncio.Task[None] | None = None
        self._bg_tasks: set[asyncio.Task[None]] = set()
        self.frames_sent = 0
        self.frames_received = 0
        self.bytes_sent = 0
        self.bytes_received = 0

    @classmethod
    async def bind(
        cls,
        origin: str,
        room: str,
        side: str,
        on_message: Callable[[str | bytes], None],
        on_state: Callable[[str], None],
        budget: RelayBudget,
        *,
        secret: bytes,
        offer_box: str,
        answer_box: str,
        connect: Callable[..., Any] | None = None,
        handshake_timeout: float = 20.0,
    ) -> RelayLink:
        if side not in RELAY_SIDES:
            raise ValueError("side must be 'pc' or 'phone'")
        if not isinstance(room, str) or not _ROOM_RE.fullmatch(room):
            raise ValueError("room must be 32 lowercase hexadecimal characters")
        if type(secret) is not bytes or len(secret) != 32:
            raise ValueError("secret must be exactly 32 bytes")
        if not isinstance(budget, RelayBudget):
            raise TypeError("budget must be a RelayBudget")
        if connect is None:
            import websockets

            connect = websockets.connect
        uri = origin.rstrip("/").replace("https://", "wss://", 1) + "/relay"
        connection = connect(
            uri,
            proxy=None,
            open_timeout=15,
            close_timeout=2,
            ping_interval=20,
            ping_timeout=10,
            max_size=MAX_FRAME_BYTES + 1024,
            max_queue=16,
        )
        ws = await connection if hasattr(connection, "__await__") else connection
        challenge = secrets.token_hex(32)
        try:
            await ws.send(json.dumps({
                "op": "relay_bind",
                "proto": 2,
                "room": room,
                "side": side,
                "challenge": challenge,
            }, separators=(",", ":")))
            raw = await asyncio.wait_for(ws.recv(), timeout=handshake_timeout)
            if not isinstance(raw, str):
                raise LinkError("relay handshake was not text")
            try:
                ready = json.loads(raw)
            except (ValueError, json.JSONDecodeError) as exc:
                raise LinkError("relay handshake was not JSON") from exc
            if (
                not isinstance(ready, dict)
                or set(ready) != {"op", "proto", "cap", "challenge"}
                or ready.get("op") != "relay_ready"
                or type(ready.get("proto")) is not int
                or ready["proto"] != 2
                or not isinstance(ready.get("challenge"), str)
                or not _CHALLENGE_RE.fullmatch(ready["challenge"])
            ):
                raise LinkError("relay handshake was rejected")
            remote_challenge = ready["challenge"]
            if remote_challenge == challenge:
                raise LinkError("relay challenge was not peer-specific")
            budget.cap_from_server(ready.get("cap"))
            pc_challenge, phone_challenge = (
                (challenge, remote_challenge) if side == "pc"
                else (remote_challenge, challenge)
            )
            direction = "pc_to_phone" if side == "pc" else "phone_to_pc"
            cipher = RelayCipher(
                secret,
                room,
                offer_box,
                answer_box,
                direction,
                pc_challenge=pc_challenge,
                phone_challenge=phone_challenge,
            )
        except BaseException:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001,S110
                pass
            raise
        return cls(
            ws,
            cipher,
            on_message,
            on_state,
            budget,
            challenge=challenge,
            remote_challenge=remote_challenge,
            handshake=ready,
        )

    def start(self) -> None:
        if self._reader_task is not None or self._closed:
            return
        self._reader_task = asyncio.get_running_loop().create_task(self._reader())
        self._writer_task = asyncio.get_running_loop().create_task(self._writer())
        self._emit("open")

    @property
    def socket_alive(self) -> bool:
        return not self._closed and _ws_is_open(self._ws)

    @property
    def waiting_for_peer(self) -> bool:
        return self.socket_alive and not self._peer_present

    def _emit(self, state: str) -> None:
        if self._closed and state not in {"closed", "failed", "cap"}:
            return
        if self._sent_state == state:
            return
        self._sent_state = state
        try:
            self._on_state(state)
        except Exception:  # noqa: BLE001,S110
            pass

    def is_open(self) -> bool:
        return not self._closed and self._peer_present and _ws_is_open(self._ws)

    def route_ok(self) -> bool:
        return self.is_open()

    def send(self, data: str | bytes) -> None:
        if not self.is_open():
            raise ConnectionError("relay link is not open")
        if isinstance(data, str):
            payload = b"\x01" + data.encode("utf-8")
        elif isinstance(data, (bytes, bytearray, memoryview)):
            payload = b"\x02" + bytes(data)
        else:
            raise TypeError("data must be str or bytes")
        if len(payload) > MAX_PLAINTEXT_BYTES:
            raise ValueError("relay payload exceeds limit")
        frame = self._cipher.seal(payload)
        if len(frame) > MAX_FRAME_BYTES:
            raise ValueError("relay frame exceeds limit")
        if self._budget.used + len(frame) > self._budget.limit:
            self._fail_with_cap()
            raise LinkError("relay session cap reached")
        try:
            self._queue.put_nowait(frame)
        except asyncio.QueueFull as exc:
            self._fail("failed")
            raise LinkError("relay send queue is full") from exc
        if not self._budget.charge(len(frame)):
            self._fail_with_cap()
            raise LinkError("relay session cap reached")

    def _fail_with_cap(self) -> None:
        self._closed = True
        self._emit("cap")
        self._abort_tasks()

    def _fail(self, state: str = "failed") -> None:
        if self._closed:
            return
        self._closed = True
        self._emit(state)
        self._abort_tasks()

    def _abort_tasks(self) -> None:
        current = asyncio.current_task()
        for task in (self._reader_task, self._writer_task):
            if task is not None and task is not current and not task.done():
                task.cancel()
        if self._ws is not None:
            try:
                task = asyncio.get_running_loop().create_task(self._close_ws(self._ws))
                self._bg_tasks.add(task)
                task.add_done_callback(self._bg_tasks.discard)
            except RuntimeError:
                pass

    @staticmethod
    async def _close_ws(ws: Any) -> None:
        try:
            await asyncio.wait_for(ws.close(), timeout=2)
        except Exception:  # noqa: BLE001,S110
            pass

    async def _writer(self) -> None:
        try:
            while not self._closed:
                frame = await self._queue.get()
                if frame is None or self._closed:
                    return
                await asyncio.wait_for(self._ws.send(frame), timeout=10)
                self.frames_sent += 1
                self.bytes_sent += len(frame)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            self._fail("failed")

    async def _reader(self) -> None:
        close_code: int | None = None
        try:
            async for raw in self._ws:
                if self._closed:
                    return
                if isinstance(raw, (bytes, bytearray, memoryview)):
                    frame = bytes(raw)
                    if len(frame) > MAX_FRAME_BYTES:
                        self._fail("failed")
                        return
                    if not self._budget.charge(len(frame)):
                        self._fail_with_cap()
                        return
                    try:
                        plaintext = self._cipher.open(frame)
                    except Exception:  # noqa: BLE001
                        self._fail("failed")
                        return
                    if not plaintext:
                        self._fail("failed")
                        return
                    kind, payload = plaintext[0], plaintext[1:]
                    self.frames_received += 1
                    self.bytes_received += len(frame)
                    if kind == 1:
                        try:
                            text = payload.decode("utf-8")
                        except UnicodeError:
                            self._fail("failed")
                            return
                        self._on_message(text)
                    elif kind == 2:
                        self._on_message(payload)
                    else:
                        self._fail("failed")
                        return
                    continue
                if not isinstance(raw, str):
                    self._fail("failed")
                    return
                # The server contract forwards binary frames only after ready.
                self._fail("failed")
                return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            close_code = getattr(exc, "code", None)
            if close_code is None:
                close_code = getattr(getattr(exc, "rcvd", None), "code", None)
        if not self._closed:
            if close_code == 4001:
                self._fail_with_cap()
            else:
                self._fail("closed")

    async def close(self) -> None:
        self._closed = True
        tasks = [task for task in (self._reader_task, self._writer_task)
                 if task is not None and task is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._emit("closed")
        await self._close_ws(self._ws)
