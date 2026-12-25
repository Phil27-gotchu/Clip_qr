"""Direct on-link WebRTC link adapter."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

from .. import transport
from ..debug import trace
from ..native_peer import NativeDirectPeer, native_binary_path
from .base import LinkError

_DEFAULT_DIRECT_PEER = transport.DirectPeer


class DirectLink:
    """Adapter around the native Pion sidecar or :class:`clipqr_receive.transport.DirectPeer`.

    When ``clipqr-rtc.exe`` is present and ``transport.DirectPeer`` has not been
    monkeypatched by tests, DirectLink uses the native Go/Pion WebRTC backend
    for full Wi-Fi speed. Otherwise it falls back cleanly to aiortc.
    """

    kind = "direct"
    label = "Encrypted direct transfer"

    def __init__(
        self,
        address: str,
        prefix: int,
        on_message: Callable[[str | bytes], None],
        on_state: Callable[[str], None],
    ) -> None:
        self.address = address
        self.prefix = prefix
        peer_type = transport.DirectPeer
        if (
            peer_type is _DEFAULT_DIRECT_PEER
            and native_binary_path() is not None
        ):
            trace("direct", "init", backend="native", address=address, prefix=prefix)
            self._peer: Any = NativeDirectPeer(
                address, prefix, on_message, on_state, channel_label="clipqr-v2"
            )
            return
        trace("direct", "init", backend="aiortc", address=address, prefix=prefix)
        try:
            supports_label = "channel_label" in inspect.signature(peer_type).parameters
        except (TypeError, ValueError):
            supports_label = True
        if supports_label:
            self._peer = peer_type(
                address, prefix, on_message, on_state, channel_label="clipqr-v2"
            )
        else:  # Small protocol-v1 test doubles retain their historical signature.
            self._peer = peer_type(address, prefix, on_message, on_state)

    @property
    def channel(self) -> Any:
        return getattr(self._peer, "channel", None)

    @property
    def pc(self) -> Any:
        return getattr(self._peer, "pc", None)

    async def offer(self) -> str:
        return await self._peer.offer()

    async def answer(self, sdp: str) -> None:
        await self._peer.answer(sdp)

    def send(self, data: str | bytes) -> None:
        try:
            self._peer.send(data)
        except Exception as exc:
            raise LinkError("direct link is not available") from exc

    def route_ok(self) -> bool:
        return bool(self._peer.route_ok())

    def route_safe_while_connecting(self) -> bool:
        return bool(self._peer.route_safe_while_connecting())

    def route_diagnostic(self) -> str | None:
        return self._peer.route_diagnostic()

    def is_open(self) -> bool:
        if hasattr(self._peer, "is_open"):
            return bool(self._peer.is_open())
        channel = self.channel
        return bool(
            channel is not None
            and getattr(channel, "readyState", None) == "open"
            and self.route_ok()
        )

    async def close(self) -> None:
        await self._peer.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._peer, name)
