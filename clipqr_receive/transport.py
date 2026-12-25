"""Direct, on-link WebRTC DataChannel transport for the Windows receiver.

The adapter binding and packet checks use pinned aioice internals. Keep the
version guard in sync with requirements-windows.txt and re-audit on upgrades.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
from collections.abc import Callable
from types import MethodType
from typing import Any

import aioice
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.rtcsctptransport import (
    SCTP_DATA_UNORDERED,
    RTCSctpCapabilities,
    uint32_gte,
)
from aiortc.sdp import SessionDescription

_AIORTC_VERSION = "1.18.0"
_AIOICE_VERSION = "0.15.1"
_MAX_SDP_BYTES = 48_000
_MAX_BINARY_BYTES = 16 * 1024
_MAX_TEXT_BYTES = 512 * 1024
_MAX_INBOUND_REASSEMBLY_BYTES = 512 * 1024
_WEBRTC_PPIDS = frozenset((50, 51, 53, 56, 57))
_CANDIDATE_FIELDS = re.compile(
    r"^a=candidate:\S+\s+(\d+)\s+(\S+)\s+\d+\s+(\S+)\s+(\d+)\s+typ\s+(\S+)(?:\s|$)",
    re.IGNORECASE,
)


def _check_versions() -> None:
    import aiortc

    if aiortc.__version__ != _AIORTC_VERSION or aioice.__version__ != _AIOICE_VERSION:
        raise RuntimeError(
            f"unsupported ICE internals: aiortc={aiortc.__version__}, "
            f"aioice={aioice.__version__}"
        )


def _validate_sdp(value: str, expected_type: str, network: ipaddress.IPv4Network) -> str:
    if not isinstance(value, str):
        raise TypeError("SDP must be text")
    encoded = value.encode("utf-8")
    if not encoded or len(encoded) > _MAX_SDP_BYTES or "\x00" in value:
        raise ValueError("invalid or oversized SDP")
    kept_candidates: list[str] = []
    end_of_candidates = False
    other_lines: list[str] = []
    for line in value.splitlines():
        if line.lower() == "a=end-of-candidates":
            end_of_candidates = True
            continue
        if line.lower().startswith("a=candidate:"):
            match = _CANDIDATE_FIELDS.match(line)
            if match is None:
                continue
            component, transport, raw_address, raw_port, candidate_type = match.groups()
            try:
                candidate_address = ipaddress.ip_address(raw_address)
                candidate_port = int(raw_port)
            except ValueError:
                continue
            if (
                component == "1"
                and transport.lower() == "udp"
                and candidate_type.lower() == "host"
                and candidate_address.version == 4
                and candidate_address in network
                and 1 <= candidate_port <= 65535
            ):
                kept_candidates.append(line)
            continue
        other_lines.append(line)
    # Keep EOC only when at least one validated host candidate remains. With no
    # usable candidate, leave ICE open to inbound peer-reflexive discovery.
    if end_of_candidates and kept_candidates:
        other_lines.append("a=end-of-candidates")
    sanitized = "\r\n".join(other_lines + kept_candidates) + "\r\n"
    parsed = SessionDescription.parse(sanitized)
    if len(parsed.media) != 1 or parsed.media[0].kind != "application":
        raise ValueError("only one application data-channel section is allowed")
    media = parsed.media[0]
    if media.port == 0 or media.sctp_port is None:
        raise ValueError("SDP has no usable SCTP data channel")
    if media.dtls is None or not media.dtls.fingerprints:
        raise ValueError("SDP is missing a DTLS fingerprint")
    expected_roles = {"auto"} if expected_type == "offer" else {"client", "server"}
    if media.dtls.role not in expected_roles:
        raise ValueError(f"SDP has an invalid DTLS role for an {expected_type}")
    return sanitized


class DirectPeer:
    """A single reliable ordered data channel bound to one IPv4 adapter."""

    def __init__(
        self,
        address: str,
        prefix: int,
        on_message: Callable[[str | bytes], None],
        on_state: Callable[[str], None],
        *,
        channel_label: str = "clipqr-v1",
    ) -> None:
        _check_versions()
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
        self.network = ipaddress.ip_network(f"{self.address}/{prefix}", strict=False)
        self.on_message = on_message
        self.on_state = on_state
        self.channel_label = channel_label
        self.pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.channel: Any | None = None
        self._closed = False
        self._guards_installed = False
        self._close_task: asyncio.Task[None] | None = None
        self._sent_state: str | None = None
        self.pc.on("datachannel", self._on_remote_channel)
        self.pc.on("connectionstatechange", self._on_connection_state)

    def _install_ice_guards(self) -> None:
        """Constrain per-connection aioice methods; no module globals changed."""
        if self._guards_installed:
            return
        transport = self.pc.sctp.transport
        gatherer = transport.transport
        connection = gatherer._connection
        sctp = self.pc.sctp
        original_component = connection.get_component_candidates
        original_pair_request = connection._pair_request
        original_receive_chunk = sctp._receive_data_chunk
        network = self.network
        address = self.address

        async def get_component_candidates(
            _self: Any, component: int, addresses: list[str], timeout: int = 5
        ) -> list[Any]:
            if addresses != [address]:
                raise RuntimeError("aioice attempted to gather an unexpected address")
            candidates = await original_component(component, [address], timeout)
            for protocol in connection._protocols:
                if getattr(protocol, "_clipqr_filtered", False):
                    continue
                original_receive = protocol.datagram_received

                def filtered_receive(
                    _protocol: Any,
                    data: bytes,
                    peer: tuple[Any, ...],
                    _receive: Any = original_receive,
                ) -> None:
                    try:
                        remote = ipaddress.ip_address(peer[0])
                    except (ValueError, TypeError):
                        return
                    if remote.version == 4 and remote in network:
                        _receive(data, peer)

                protocol.datagram_received = MethodType(filtered_receive, protocol)
                protocol._clipqr_filtered = True
            return candidates

        async def gather_candidates(_self: Any) -> None:
            if connection._local_candidates_start:
                return
            connection._local_candidates_start = True
            components = sorted(connection._components)
            gathered = await asyncio.gather(
                *(connection.get_component_candidates(component, [address]) for component in components)
            )
            connection._local_candidates = [candidate for batch in gathered for candidate in batch]
            if not connection._local_candidates or any(
                candidate.host != address for candidate in connection._local_candidates
            ):
                raise RuntimeError("ICE did not bind exclusively to the selected IPv4 address")
            connection._local_candidates_end = True

        async def pair_request(
            _self: Any, pair: Any, request: Any, consent: bool = False
        ) -> Any:
            try:
                local = ipaddress.ip_address(pair.local_addr[0])
                remote = ipaddress.ip_address(pair.remote_addr[0])
            except (ValueError, TypeError, IndexError) as exc:
                raise ConnectionError("ICE pair has invalid address") from exc
            if local != ipaddress.ip_address(address) or remote.version != 4 or remote not in network:
                raise ConnectionError("ICE check blocked outside selected on-link IPv4 subnet")
            return await original_pair_request(pair, request, consent)

        stream_bytes: dict[int, int] = {}
        stream_counts: dict[int, int] = {}
        pending_total = 0

        async def receive_data_chunk(_sctp: Any, chunk: Any) -> None:
            nonlocal pending_total
            stream_id = chunk.stream_id
            protocol = chunk.protocol
            payload_size = len(chunk.user_data)
            if protocol not in _WEBRTC_PPIDS:
                self._fail_transport()
                return
            if protocol in {56, 57} and payload_size:
                self._fail_transport()
                return

            # Skip known duplicate TSNs: aioice would discard them before
            # reassembly, so counting them here could cause a false rejection.
            last_tsn = sctp._last_received_tsn
            if last_tsn is not None and (
                uint32_gte(last_tsn, chunk.tsn) or chunk.tsn in sctp._sack_misordered
            ):
                await original_receive_chunk(chunk)
                return

            inbound = sctp._inbound_streams.get(stream_id)
            stream_reassembly = inbound.reassembly if inbound is not None else ()
            if stream_counts.get(stream_id) != len(stream_reassembly):
                old_bytes = stream_bytes.get(stream_id, 0)
                new_bytes = sum(len(item.user_data) for item in stream_reassembly)
                pending_total += new_bytes - old_bytes
                stream_bytes[stream_id] = new_bytes
                stream_counts[stream_id] = len(stream_reassembly)

            projected_total = pending_total + payload_size
            ordered_sizes: dict[int, tuple[int, bool]] = {}
            unordered_size = 0
            unordered_has_binary = False
            for item in (*stream_reassembly, chunk):
                size, has_binary = ordered_sizes.get(item.stream_seq, (0, False))
                if item.flags & SCTP_DATA_UNORDERED:
                    unordered_size += len(item.user_data)
                    unordered_has_binary = unordered_has_binary or item.protocol in {50, 53, 57}
                else:
                    ordered_sizes[item.stream_seq] = (
                        size + len(item.user_data),
                        has_binary or item.protocol in {50, 53, 57},
                    )
            too_large_ordered = any(
                size > (_MAX_BINARY_BYTES if has_binary else _MAX_TEXT_BYTES)
                for size, has_binary in ordered_sizes.values()
            )
            too_large_unordered = unordered_size > (
                _MAX_BINARY_BYTES if unordered_has_binary else _MAX_TEXT_BYTES
            )
            if projected_total > _MAX_INBOUND_REASSEMBLY_BYTES:
                # Reconcile all live streams once before failing so out-of-band
                # stream resets or FORWARD-TSN pruning cannot cause false rejections.
                stream_bytes.clear()
                stream_counts.clear()
                pending_total = 0
                for sid, live in sctp._inbound_streams.items():
                    sb = sum(len(item.user_data) for item in live.reassembly)
                    stream_bytes[sid] = sb
                    stream_counts[sid] = len(live.reassembly)
                    pending_total += sb
                projected_total = pending_total + payload_size
            if projected_total > _MAX_INBOUND_REASSEMBLY_BYTES or too_large_ordered or too_large_unordered:
                self._fail_transport()
                return
            await original_receive_chunk(chunk)
            after_inbound = sctp._inbound_streams.get(stream_id)
            after_reassembly = after_inbound.reassembly if after_inbound is not None else ()
            if stream_counts.get(stream_id) != len(after_reassembly):
                old_bytes = stream_bytes.get(stream_id, 0)
                new_bytes = sum(len(item.user_data) for item in after_reassembly)
                pending_total += new_bytes - old_bytes
                stream_bytes[stream_id] = new_bytes
                stream_counts[stream_id] = len(after_reassembly)

        # aioice 0.15.1 exposes no adapter selector; these hooks intentionally
        # stay on this connection instance and are guarded by exact versions.
        connection.get_component_candidates = MethodType(get_component_candidates, connection)
        connection.gather_candidates = MethodType(gather_candidates, connection)
        connection._pair_request = MethodType(pair_request, connection)
        sctp._receive_data_chunk = MethodType(receive_data_chunk, sctp)
        sctp.getCapabilities = MethodType(
            lambda _sctp: RTCSctpCapabilities(maxMessageSize=_MAX_TEXT_BYTES), sctp
        )
        self._connection = connection
        self._sctp = sctp
        self._guards_installed = True

    def _local_bind_ok(self) -> bool:
        return bool(
            self._guards_installed
            and self._connection._local_candidates
            and all(candidate.host == self.address for candidate in self._connection._local_candidates)
        )

    def _emit(self, state: str) -> None:
        if self._sent_state == state:
            return
        self._sent_state = state
        self.on_state(state)

    def _fail_transport(self) -> None:
        if not self._closed and (self._close_task is None or self._close_task.done()):
            self._close_task = asyncio.get_running_loop().create_task(self.close())
        self._emit("failed")

    def _bind_channel(self, channel: Any) -> None:
        if channel.label != self.channel_label or channel.ordered is not True:
            channel.close()
            self._emit("failed")
            return
        if channel is not self.channel and self.channel is not None:
            channel.close()
            self._emit("failed")
            return

        @channel.on("open")
        def on_open() -> None:
            if self.route_ok():
                self._emit("open")
            else:
                self._emit("failed")
                channel.close()

        @channel.on("message")
        def on_message(message: str | bytes) -> None:
            size = len(message.encode("utf-8")) if isinstance(message, str) else len(message)
            limit = _MAX_TEXT_BYTES if isinstance(message, str) else _MAX_BINARY_BYTES
            if size > limit:
                self._fail_transport()
                return
            self.on_message(message)

        @channel.on("close")
        def on_close() -> None:
            self._emit("closed")

    def _on_remote_channel(self, channel: Any) -> None:
        if self.channel is None:
            self.channel = channel
            self._bind_channel(channel)
        elif channel is not self.channel:
            channel.close()
            self._emit("failed")

    def _on_connection_state(self) -> None:
        state = self.pc.connectionState
        if state in {"failed", "disconnected", "closed"}:
            self._emit(state)
        elif state == "connected" and self.channel and self.channel.readyState == "open":
            self._emit("open" if self.route_ok() else "failed")

    async def offer(self) -> str:
        if self.channel is None:
            channel = self.pc.createDataChannel(self.channel_label, ordered=True)
            self.channel = channel
            self._bind_channel(channel)
        self._install_ice_guards()
        offer = await self.pc.createOffer()
        await self.pc.setLocalDescription(offer)
        if not self._local_bind_ok():
            raise ConnectionError("local ICE candidates escaped selected adapter")
        local = self.pc.localDescription
        if local is None or len(local.sdp.encode("utf-8")) > _MAX_SDP_BYTES:
            raise ValueError("local offer is missing or oversized")
        return local.sdp

    async def answer(self, sdp: str) -> None:
        if self.pc.signalingState == "have-local-offer":
            if self.channel is None or not self._guards_installed:
                raise RuntimeError("local offer was not created by this DirectPeer")
            remote = _validate_sdp(sdp, "answer", self.network)
            await self.pc.setRemoteDescription(RTCSessionDescription(sdp=remote, type="answer"))
        elif self.pc.signalingState == "stable":
            remote = _validate_sdp(sdp, "offer", self.network)
            await self.pc.setRemoteDescription(RTCSessionDescription(sdp=remote, type="offer"))
            self._install_ice_guards()
            answer = await self.pc.createAnswer()
            await self.pc.setLocalDescription(answer)
        else:
            raise RuntimeError(f"cannot apply SDP in signaling state {self.pc.signalingState!r}")
        if not self._local_bind_ok():
            self._fail_transport()
            raise ConnectionError("local ICE candidates escaped selected adapter")

    def send(self, data: str | bytes) -> None:
        if not isinstance(data, (str, bytes)):
            raise TypeError("data must be str or bytes")
        size = len(data.encode("utf-8")) if isinstance(data, str) else len(data)
        limit = _MAX_TEXT_BYTES if isinstance(data, str) else _MAX_BINARY_BYTES
        if size > limit:
            raise ValueError(f"data exceeds {limit} bytes")
        if self.channel is None or self.channel.readyState != "open" or not self.route_ok():
            raise ConnectionError("data channel is not open on the selected route")
        self.channel.send(data)

    def route_diagnostic(self) -> str | None:
        try:
            if not self._local_bind_ok():
                return "local_bind"
            if self.pc.connectionState in {"failed", "closed"}:
                return "ice_failed"
            nominated = list(self._connection._nominated.values())
            if nominated and not all(
                ipaddress.ip_address(pair.local_addr[0]) == ipaddress.ip_address(self.address)
                and ipaddress.ip_address(pair.remote_addr[0]) in self.network
                for pair in nominated
            ):
                return "off_subnet"
            return None
        except (AttributeError, ValueError, TypeError, IndexError):
            return "route_error"

    def route_safe_while_connecting(self) -> bool:
        try:
            if not self._local_bind_ok():
                return False
            if self.pc.connectionState in {"failed", "closed"}:
                return False
            if self._connection._nominated:
                return self.route_ok()
            return True
        except (AttributeError, ValueError, TypeError, IndexError):
            return False

    def route_ok(self) -> bool:
        try:
            if not self._local_bind_ok():
                return False
            nominated = list(self._connection._nominated.values())
            return bool(nominated) and all(
                ipaddress.ip_address(pair.local_addr[0]) == ipaddress.ip_address(self.address)
                and ipaddress.ip_address(pair.remote_addr[0]) in self.network
                for pair in nominated
            )
        except (AttributeError, ValueError, TypeError, IndexError):
            return False

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            await self.pc.close()
        self._emit("closed")
