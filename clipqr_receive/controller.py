"""Thread-safe desktop receive-session controller."""

from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import json
import os
import re
import secrets
import threading
import time
from collections.abc import Callable
from typing import Any, TypedDict

from .debug import trace
from .diaglog import Diagnostics
from .pairing import (
    PROTOCOL_HASH,
    Hello,
    HelloError,
    Pairing,
    desktop_client_hash,
    parse_hello,
)
from .session import Event, ReasonCode, SessionState, StateMachine

_END_REASONS = {
    "network": "network",
    "disconnected": "disconnected",
    "failed": "failed",
    "timeout": "timeout",
    "idle": "idle_timeout",
    "expired": "expired",
    "stopped": "stopped",
    "rejected": "rejected",
    "phone_left": "peer_left",
    "relay_cap": "limit_exceeded",
    "version_mismatch": "protocol_error",
    "interrupted": "peer_disconnected",
    "server_unreachable": "signaling_failed",
    "session_timeout": "expired",
    "firewall_or_isolation": "candidate_failed",
}
_ROUTE_FAILURE_REASONS = {
    "ice_failed": "candidate_failed",
    "off_subnet": "route_failed",
    "local_bind": "route_failed",
    "route_error": "route_failed",
}
_DIRECT_SECONDS = 8.0
_PEER_SILENCE_SECONDS = 45.0
_RELAY_RETRY_DELAYS = (1.0, 2.0, 4.0, 8.0)
_HEX_ID = re.compile(r"[0-9a-f]{32}\Z")


class ConnectedData(TypedDict):
    """Public, non-secret information needed to render a connected session."""

    folder: str
    link: str
    label: str
    recovered: bool


def _direct_only_from_env() -> bool:
    value = os.environ.get("CLIPQR_RECEIVE_DIRECT_ONLY", "").strip().lower()
    return value not in {"", "0", "false", "no", "off"}


def _protocol_message(value: Any, op: str, *, v2: bool) -> bool:
    if not isinstance(value, dict) or value.get("op") != op:
        return False
    if v2:
        return (
            set(value) == {"op", "proto"}
            and type(value.get("proto")) is int
            and value["proto"] == 2
        )
    if not v2 and "proto" in value:
        return type(value["proto"]) is int and value["proto"] in (1, 2)
    return True


def _check_signal_error(value: dict[str, Any], *, v2: bool) -> None:
    if value.get("op") not in {"error", "quit"}:
        return
    if v2 and (
        type(value.get("proto")) is not int
        or value["proto"] != 2
        or value.get("reason") == "VERSION_MISMATCH"
    ):
        raise _VersionMismatch
    raise ValueError("signaling rejected pairing")


class _VersionMismatch(RuntimeError):
    """Private fail-closed marker for a malformed or incompatible v2 peer."""


class Receiver:
    """Own a private signaling/WebRTC loop and serialize disk work."""

    QR_SECONDS = 120
    APPROVAL_SECONDS = 30
    IDLE_SECONDS = 15 * 60
    SESSION_SECONDS = 2 * 60 * 60
    INTERRUPT_SECONDS = 30

    def __init__(
        self,
        origin: str,
        address: str,
        prefix: int,
        emit: Callable[[str, dict], None],
        network_ok: Callable[[], bool],
        diag: Diagnostics | None = None,
        *,
        direct_only: bool | None = None,
        require_transfer_approval: bool = False,
        trusted_device: Any = None,
        trust_store: Any = None,
    ) -> None:
        if not callable(emit) or not callable(network_ok):
            raise TypeError("callbacks must be callable")
        self.origin = origin
        self.address = address
        self.prefix = prefix
        self._emit_callback = emit
        self._network_ok = network_ok
        self._lock = threading.RLock()
        self._send_context = threading.local()
        self._revoked = False
        self._started = False
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self._ready = threading.Event()
        self._done = threading.Event()
        self._message_slots = threading.BoundedSemaphore(256)
        self._approved = False
        self._reject_requested = False
        self._ready_sent = False
        self._approval_deadline: float | None = None
        self._finishing = False
        self._publication_blocked = False
        self._peer: Any = None
        self._link: Any = None
        self._direct: Any = None
        self._active_token: object | None = None
        self._direct_token: object | None = None
        self._direct_failed = False
        self._link_authenticated = False
        self._link_kind: str | None = None
        self._recovered = False
        self._recovering = False
        self._relay_pong_id: str | None = None
        self._relay_pong_event: asyncio.Event | None = None
        self._session = StateMachine()
        if direct_only is not None and type(direct_only) is not bool:
            raise TypeError("direct_only must be a bool or None")
        self._direct_only = _direct_only_from_env() if direct_only is None else direct_only
        self._require_transfer_approval = bool(require_transfer_approval)
        self._trusted_device = trusted_device
        self._trust_store = trust_store
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._remember_device = False
        self._trust_offer_state: dict[str, Any] | None = None
        self._trust_challenge_nonce: str | None = None
        self._trust_proof_event: asyncio.Event | None = None
        self._trust_proof_ok = False
        self._relay_negotiated = False
        self._relay_budget: Any = None
        self._pairing: Any = None
        self._offer_box: str | None = None
        self._answer_box: str | None = None
        self._socket: Any = None
        self._transfer: Any = None
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="clipqr-disk"
        )
        self._store: Any = None
        self._last_peer_message = 0.0
        self._diag = diag

    def _record(self, event: str, **fields: Any) -> None:
        with self._lock:
            diag = self._diag
        if diag is None:
            return
        try:
            diag.record(event, **fields)
        except Exception:  # noqa: BLE001,S110
            pass

    def _emit(self, event: str, data: dict) -> None:
        token = getattr(self._send_context, "token", None)
        with self._lock:
            if self._revoked and event != "ended":
                return
            if token is not None and token is not self._active_token:
                return
            callback = self._emit_callback
        try:
            callback(event, data)
        except Exception:  # noqa: BLE001,S110
            # UI callbacks are marshalled by the caller; they must not take down
            # the network/session worker.
            pass

    def _schedule(self, callback: Callable[..., Any], *args: Any) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            if inspect.iscoroutinefunction(callback):
                def _spawn() -> None:
                    task = asyncio.create_task(callback(*args))
                    self._background_tasks.add(task)
                    task.add_done_callback(self._background_tasks.discard)

                loop.call_soon_threadsafe(_spawn)
            else:
                loop.call_soon_threadsafe(callback, *args)

    async def _disk(self, callback: Callable[..., Any], *args: Any) -> Any:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, callback, *args)

    def _publish(self, rename: Callable[[], Any]) -> Any:
        with self._lock:
            if self._revoked or self._publication_blocked:
                raise PermissionError("Receive session has stopped.")
            return rename()

    def _send(self, message: dict) -> None:
        payload = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
        cancel_ack = message.get("op") == "cancel"
        token = getattr(self._send_context, "token", None)
        with self._lock:
            if self._revoked or (token is not None and token is not self._active_token):
                return
            loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self._send_payload, payload, token, cancel_ack)

    def _send_payload(
        self, payload: str, token: object | None = None, cancel_ack: bool = False
    ) -> None:
        with self._lock:
            if (
                self._revoked
                or not self._approved
                or (
                    not self._link_authenticated
                    and not (self._link is None and self._peer is not None)
                )
                or (self._publication_blocked and not cancel_ack)
                or (token is not None and token is not self._active_token)
            ):
                return
            link = self._link if self._link is not None else self._peer
        if link is not None:
            try:
                link.send(payload)
            except Exception:  # noqa: BLE001
                active_token = self._active_token
                if token is not None and token is not active_token:
                    return
                self._schedule(self._link_lost, active_token, "failed")

    def _on_message(self, message: str | bytes, token: object | None = None) -> None:
        cancel_message = False
        control: Any = None
        wake_event: asyncio.Event | None = None
        wake_loop: asyncio.AbstractEventLoop | None = None
        with self._lock:
            if (
                self._revoked
                or not self._approved
                or self._publication_blocked
                or (token is not None and token is not self._active_token)
            ):
                return
            if isinstance(message, str):
                try:
                    control = json.loads(message)
                except (ValueError, json.JSONDecodeError):
                    control = None
            if not self._link_authenticated:
                if not isinstance(message, str):
                    self._schedule(
                        self._finish, "failed", "The connection could not be authenticated."
                    )
                    return
                expected = self._relay_pong_id
                if (
                    isinstance(control, dict)
                    and control.get("op") == "trust_proof"
                    and self._trusted_device is not None
                    and self._trust_challenge_nonce is not None
                    and self._trust_proof_event is not None
                    and control.get("device_id") == self._trusted_device.device_id
                    and isinstance(control.get("sig"), str)
                ):
                    from .trust import verify_p256_signature

                    msg = (
                        f"ClipQR/2:trust-auth:{self._trusted_device.device_id}:{self._trust_challenge_nonce}"
                    ).encode()
                    if verify_p256_signature(
                        self._trusted_device.pubkey_spki_b64, msg, control["sig"]
                    ):
                        self._trust_proof_ok = True
                    wake_event = self._trust_proof_event
                    wake_loop = self._loop
                elif (
                    isinstance(control, dict)
                    and set(control) == {"op", "id"}
                    and control.get("op") == "pong"
                    and isinstance(control.get("id"), str)
                    and control["id"] == expected
                    and expected is not None
                    and self._relay_pong_event is not None
                ):
                    wake_event = self._relay_pong_event
                    wake_loop = self._loop
                elif (
                    isinstance(control, dict)
                    and set(control) == {"op", "id"}
                    and control.get("op") == "ping"
                    and isinstance(control.get("id"), str)
                    and _HEX_ID.fullmatch(control["id"])
                ):
                    link = self._link
                    if link is not None:
                        try:
                            link.send(json.dumps(
                                {"op": "pong", "id": control["id"]},
                                separators=(",", ":"),
                            ))
                        except Exception:  # noqa: BLE001,S110
                            pass
                    return
                if wake_event is None:
                    self._schedule(
                        self._finish, "failed", "The connection could not be authenticated."
                    )
                    return
            if isinstance(control, dict) and control.get("op") == "cancel":
                # The channel is already authenticated. Block publication
                # immediately, before the cancel reaches the disk worker.
                self._publication_blocked = True
                cancel_message = True
        if wake_event is not None:
            if wake_loop is not None and wake_loop.is_running():
                try:
                    wake_loop.call_soon_threadsafe(wake_event.set)
                except RuntimeError:
                    pass
            return
        self._last_peer_message = time.monotonic()
        if isinstance(control, dict):
            if control.get("op") == "ping":
                if (
                    set(control) == {"op", "id"}
                    and isinstance(control.get("id"), str)
                    and _HEX_ID.fullmatch(control["id"])
                ):
                    self._send({"op": "pong", "id": control["id"]})
                    return
                self._schedule(self._finish, "failed", "An invalid peer control message was received.")
                return
            if control.get("op") == "bye":
                if set(control) == {"op"}:
                    self._schedule(
                        self._finish, "phone_left", "The phone ended the receive session."
                    )
                    return
                self._schedule(self._finish, "failed", "An invalid peer control message was received.")
                return
            if control.get("op") == "ended":
                reason = control.get("reason")
                if set(control) == {"op", "reason"} and reason == "RELAY_CAP":
                    self._schedule(
                        self._finish,
                        "relay_cap",
                        "The encrypted relay reached its session limit.",
                    )
                else:
                    self._schedule(
                        self._finish, "phone_left", "The phone ended the receive session."
                    )
                return
            if control.get("op") == "trust_accept":
                offer_state = self._trust_offer_state
                if (
                    offer_state is not None
                    and self._trust_store is not None
                    and control.get("device_id") == offer_state["device_id"]
                    and isinstance(control.get("pubkey"), str)
                    and isinstance(control.get("sig"), str)
                ):
                    from .trust import TrustedDevice, verify_p256_signature

                    msg = (
                        f"ClipQR/2:trust-bind:{offer_state['device_id']}:{offer_state['nonce']}"
                    ).encode()
                    if verify_p256_signature(control["pubkey"], msg, control["sig"]):
                        self._trust_offer_state = None
                        device = TrustedDevice(
                            device_id=offer_state["device_id"],
                            label="Trusted phone",
                            room=offer_state["room"],
                            secret=offer_state["secret"],
                            pubkey_spki_b64=control["pubkey"],
                        )
                        try:
                            self._trust_store.save(device)
                            trace("controller", "trust_saved", device_id=device.device_id)
                            self._emit("trusted_saved", {"device_id": device.device_id})
                        except ValueError as exc:
                            trace("controller", "trust_save_failed", exc=exc)
                            self._emit(
                                "trusted_save_failed",
                                {
                                    "message": (
                                        "Could not remember phone: trusted_devices.json is "
                                        "corrupted. Delete %LOCALAPPDATA%\\ClipQR\\"
                                        "trusted_devices.json and pair again."
                                    )
                                },
                            )
                        except Exception as exc:  # noqa: BLE001
                            trace("controller", "trust_save_failed", exc=exc)
                    else:
                        trace("controller", "trust_accept_invalid_sig")
                return
            if control.get("op") in {"pong", "ready"}:
                # A pong without a live outstanding challenge or a second
                # ready message is never transfer data.
                self._schedule(self._finish, "failed", "An invalid peer control message was received.")
                return
        transfer = self._transfer
        if transfer is None:
            if cancel_message:
                with self._lock:
                    if not self._revoked:
                        self._publication_blocked = False
            return
        if not self._message_slots.acquire(blocking=False):
            if cancel_message:
                with self._lock:
                    if not self._revoked:
                        self._publication_blocked = False
            self._schedule(self._finish, "failed", "The receive queue is full.")
            return
        loop = self._loop
        if loop is None or not loop.is_running():
            self._message_slots.release()
            if cancel_message:
                with self._lock:
                    if not self._revoked:
                        self._publication_blocked = False
            return
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._handle_transfer(transfer, message, token), loop
            )
        except RuntimeError:
            self._message_slots.release()
            if cancel_message:
                with self._lock:
                    if not self._revoked:
                        self._publication_blocked = False
            return
        future.add_done_callback(
            lambda completed: self._message_done(completed, cancel_message=cancel_message)
        )

    def _message_done(
        self, future: concurrent.futures.Future[Any], *, cancel_message: bool = False
    ) -> None:
        self._message_slots.release()
        if cancel_message:
            with self._lock:
                if not self._revoked:
                    self._publication_blocked = False
        self._transfer_done(future)

    async def _handle_transfer(
        self, transfer: Any, message: str | bytes, token: object | None = None
    ) -> None:
        with self._lock:
            if (
                self._revoked
                or not self._approved
                or not self._link_authenticated
                or (token is not None and token is not self._active_token)
            ):
                return
        await self._disk(self._handle_transfer_sync, transfer, message, token)
        if self._link_authenticated and self._session.state in {
            SessionState.READY, SessionState.TRANSFERRING,
        }:
            self._session.transition(Event.ACTIVITY)
        if transfer.active and self._session.state is SessionState.READY:
            self._session.transition(Event.TRANSFER_STARTED)
        elif not transfer.active and self._session.state is SessionState.TRANSFERRING:
            self._session.transition(Event.TRANSFER_FINISHED)

    def _handle_transfer_sync(
        self, transfer: Any, message: str | bytes, token: object | None
    ) -> None:
        with self._lock:
            if (
                self._revoked
                or not self._approved
                or not self._link_authenticated
                or (token is not None and token is not self._active_token)
            ):
                return
        self._send_context.token = token
        try:
            transfer.handle(message)
        finally:
            try:
                del self._send_context.token
            except AttributeError:
                pass

    def _transfer_done(self, future: concurrent.futures.Future[Any]) -> None:
        try:
            future.result()
        except Exception:  # noqa: BLE001
            self._schedule(self._finish, "failed", "The transfer could not be completed.")

    def _on_transport(self, state: str, token: object | None = None) -> None:
        trace(
            "controller",
            "transport_state",
            state=state,
            approved=self._approved,
            active_match=(token is self._active_token) if token is not None else None,
        )
        if token is not None and token is self._direct_token and not self._approved:
            if state in {"failed", "closed", "disconnected"}:
                self._direct_failed = True
            return
        if token is not None and token is not self._active_token:
            return
        if state == "open":
            self._schedule(self._channel_open, token)
        elif state == "cap":
            self._schedule(
                self._finish,
                "relay_cap",
                "The encrypted relay reached its session limit.",
            )
        elif (
            state in {"disconnected", "failed", "closed"}
            and self._approved
            and not self._revoked
        ):
            self._schedule(self._link_lost, token, state)

    async def _channel_open(self, token: object | None = None) -> None:
        if token is not None and token is not self._active_token:
            return
        link = self._link if self._link is not None else self._peer
        if link is None or not self._route_ok(link):
            self._record(
                "route_failure",
                reason="no_route" if link is None else "route_failed",
            )
            await self._finish("network", "The network route changed.")
            return
        candidate_kind = getattr(link, "kind", None)
        if candidate_kind not in {"direct", "relay"}:
            candidate_kind = "direct"
        with self._lock:
            approved = (
                self._approved
                and not self._revoked
                and self._transfer is not None
                and not self._ready_sent
                and (
                    self._link_authenticated
                    or (candidate_kind == "direct" and self._trusted_device is None)
                )
            )
            if approved:
                self._ready_sent = True
        if not approved:
            return
        try:
            kind = getattr(link, "kind", None)
            if kind not in {"direct", "relay"}:
                kind = "direct"
            trace("controller", "channel_open", kind=kind, approved=approved, route_ok=True)
            label = (
                "Encrypted via server" if kind == "relay"
                else "Encrypted direct transfer"
            )
            self._send({
                "op": "ready",
                "link": kind,
                "recovered": bool(self._recovered),
            })
            if (
                not self._recovered
                and self._remember_device
                and self._trust_store is not None
                and self._trusted_device is None
                and self._trust_offer_state is None
            ):
                import base64

                device_id = secrets.token_hex(16)
                room = secrets.token_hex(16)
                secret = secrets.token_bytes(32)
                nonce = secrets.token_hex(16)
                self._trust_offer_state = {
                    "device_id": device_id,
                    "room": room,
                    "secret": secret,
                    "nonce": nonce,
                }
                self._send({
                    "op": "trust_offer",
                    "device_id": device_id,
                    "room": room,
                    "secret": base64.b64encode(secret).decode("ascii"),
                    "nonce": nonce,
                })
                trace("controller", "trust_offer_sent", device_id=device_id)
            self._emit(
                "connected",
                ConnectedData(
                    folder=str(self._store.folder),
                    link=kind,
                    label=label,
                    recovered=bool(self._recovered),
                ),
            )
            self._record("state", **{"from": "approved", "to": "connected"})
            if self._session.state is SessionState.LINKING:
                self._session.transition(Event.LINKED)
        except Exception:  # noqa: BLE001
            await self._finish("failed", "The receive session could not be started.")

    @staticmethod
    def _route_ok(peer: Any) -> bool:
        try:
            return bool(peer.route_ok())
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _route_connecting_ok(peer: Any) -> bool:
        if hasattr(peer, "route_safe_while_connecting"):
            try:
                return bool(peer.route_safe_while_connecting())
            except Exception:  # noqa: BLE001
                return False
        return Receiver._route_ok(peer)

    async def _link_lost(self, token: object | None, state: str) -> None:
        if self._revoked or (token is not None and token is not self._active_token):
            return
        if self._recovering:
            return
        try:
            if self._session.state in {SessionState.READY, SessionState.TRANSFERRING}:
                self._session.transition(Event.DISCONNECTED)
            elif self._session.state is not SessionState.RECOVERING:
                await self._finish("disconnected", "The connection was interrupted.")
                return
        except Exception:  # noqa: BLE001
            await self._finish("disconnected", "The connection was interrupted.")
            return
        self._recovering = True
        self._link_authenticated = False
        self._ready_sent = False
        recovery_deadline = self._session.recovery_deadline
        recovery_seconds = (
            max(0, int(recovery_deadline - time.monotonic()))
            if recovery_deadline is not None else self.INTERRUPT_SECONDS
        )
        self._emit(
            "interrupted",
            {"link": self._link_kind or "direct", "seconds": recovery_seconds},
        )
        old_link, self._link = self._link, None
        self._peer = None
        # Let a currently executing disk callback finish under its original
        # epoch. New work is already blocked by _link_authenticated=False.
        try:
            await self._disk(lambda: None)
        except Exception:  # noqa: BLE001,S110
            pass
        self._active_token = None
        if old_link is not None:
            try:
                await old_link.close()
            except Exception:  # noqa: BLE001,S110
                pass
        if self._direct_only or not self._relay_negotiated:
            self._record("route_failure", reason="peer_unreachable")
            trace("controller", "link_lost_no_relay", direct_only=self._direct_only, relay_negotiated=self._relay_negotiated)
            await self._finish("interrupted", "The connection was interrupted.")
            return

        deadline = self._session.recovery_deadline
        if deadline is None:
            await self._finish("interrupted", "The connection was interrupted.")
            return
        attempt = 0
        while not self._revoked and time.monotonic() < deadline:
            try:
                async with asyncio.timeout(max(0.0, deadline - time.monotonic())):
                    await self._bind_relay(recovered=True)
                self._recovering = False
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                attempt += 1
                delay = _RELAY_RETRY_DELAYS[min(attempt - 1, len(_RELAY_RETRY_DELAYS) - 1)]
                trace("controller", "relay_retry_failed", attempt=attempt, delay_s=delay, exc=exc)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                await asyncio.sleep(min(delay, remaining))
        self._recovering = False
        self._record("route_failure", reason="peer_unreachable", attempts=attempt)
        await self._finish("interrupted", "The connection was interrupted.")

    async def _prewarm(self) -> None:
        """Warm the configured self-hosted service without weakening TLS."""
        import urllib.request

        def request() -> None:
            with urllib.request.urlopen(
                f"{self.origin}/healthz", timeout=2.0
            ) as response:
                response.read(128)

        try:
            await asyncio.wait_for(asyncio.to_thread(request), timeout=2.5)
        except Exception:  # noqa: BLE001,S110
            pass

    def _make_direct(self) -> tuple[Any, object]:
        from .links.direct import DirectLink

        token = object()
        link = DirectLink(
            self.address,
            self.prefix,
            lambda message: self._on_message(message, token),
            lambda state: self._on_transport(state, token),
        )
        self._direct_token = token
        self._active_token = token
        self._direct_failed = False
        return link, token

    async def _wait_direct(self, link: Any, token: object) -> bool:
        deadline = time.monotonic() + _DIRECT_SECONDS
        while not self._revoked and time.monotonic() < deadline:
            if token is not self._active_token or link is not self._direct:
                return False
            if self._direct_failed:
                return False
            try:
                if link.is_open() and link.route_ok():
                    return True
                route_safe = link.route_safe_while_connecting()
            except Exception:  # noqa: BLE001
                route_safe = False
            if not route_safe:
                diagnostic = None
                try:
                    diagnostic = link.route_diagnostic()
                except Exception:  # noqa: BLE001,S110
                    pass
                if diagnostic in {"local_bind", "off_subnet", "route_error"}:
                    raise ConnectionError("direct route changed")
                if diagnostic == "ice_failed":
                    return False
            await asyncio.sleep(0.05)
        return False

    async def _ensure_transfer(self) -> None:
        if self._transfer is not None:
            return
        store = await self._disk(self._make_store)
        self._store = store
        import functools

        from .transfer import Transfer

        self._transfer = await self._disk(
            functools.partial(
                Transfer,
                store,
                self._publish,
                self._emit,
                self._send,
                require_approval=self._require_transfer_approval,
            )
        )

    async def _activate_link(
        self, link: Any, token: object, *, kind: str, recovered: bool
    ) -> None:
        self._link = link
        self._peer = link if kind == "direct" else None
        self._active_token = token
        self._link_kind = kind
        if self._trusted_device is not None and not recovered:
            self._link_authenticated = False
            nonce = secrets.token_hex(16)
            self._trust_challenge_nonce = nonce
            self._trust_proof_event = asyncio.Event()
            self._trust_proof_ok = False
            try:
                link.send(json.dumps(
                    {"op": "trust_challenge", "nonce": nonce},
                    separators=(",", ":"),
                ))
                async with asyncio.timeout(10.0):
                    await self._trust_proof_event.wait()
            except (TimeoutError, OSError, RuntimeError):
                self._trust_challenge_nonce = None
                self._trust_proof_event = None
                await self._finish("failed", "Trusted device authentication failed.")
                return
            self._trust_challenge_nonce = None
            self._trust_proof_event = None
            if not self._trust_proof_ok:
                await self._finish("failed", "Trusted device authentication failed.")
                return
            trace("controller", "trust_auth_ok", device_id=self._trusted_device.device_id)
        self._link_authenticated = True
        self._last_peer_message = time.monotonic()
        self._recovered = recovered
        self._ready_sent = False
        await self._ensure_transfer()
        await self._channel_open(token)

    async def _bind_relay(self, *, recovered: bool) -> None:
        from .links.relay import RelayBudget, RelayLink

        pairing = self._pairing
        offer_box = self._offer_box
        answer_box = self._answer_box
        if pairing is None or not offer_box or not answer_box:
            raise RuntimeError("relay transcript is unavailable")
        if self._relay_budget is None:
            self._relay_budget = RelayBudget()
        token = object()
        link = await RelayLink.bind(
            self.origin,
            pairing.room,
            "pc",
            lambda message: self._on_message(message, token),
            lambda state: self._on_transport(state, token),
            self._relay_budget,
            secret=pairing.secret,
            offer_box=offer_box,
            answer_box=answer_box,
            handshake_timeout=15.0,
        )
        if self._revoked:
            await link.close()
            raise ConnectionError("receive session has stopped")
        self._link = link
        self._peer = None
        self._active_token = token
        self._link_kind = "relay"
        self._link_authenticated = False
        self._ready_sent = False
        self._relay_pong_id = secrets.token_hex(16)
        self._relay_pong_event = asyncio.Event()
        link.start()
        try:
            link.send(json.dumps(
                {"op": "ping", "id": self._relay_pong_id},
                separators=(",", ":"),
            ))
            async with asyncio.timeout(5.0):
                await self._relay_pong_event.wait()
        except BaseException:
            self._link_authenticated = False
            if self._link is link:
                self._link = None
                self._active_token = None
            try:
                await link.close()
            except Exception:  # noqa: BLE001,S110
                pass
            raise
        self._relay_pong_id = None
        self._relay_pong_event = None
        if recovered:
            if self._session.state is SessionState.RECOVERING:
                self._session.transition(Event.RECOVERY_AUTHENTICATED)
        elif self._session.state is SessionState.LINKING:
            # LINKED is recorded by _channel_open after the authenticated
            # path and transfer object are both ready.
            pass
        await self._activate_link(link, token, kind="relay", recovered=recovered)

    async def _finish(self, reason: str, message: str) -> None:
        with self._lock:
            if self._done.is_set() or self._finishing:
                return
            self._finishing = True
            self._revoked = True
        reason_code = {
            "network": ReasonCode.NETWORK_CHANGED,
            "disconnected": ReasonCode.INTERRUPTED,
            "interrupted": ReasonCode.INTERRUPTED,
            "phone_left": ReasonCode.PHONE_LEFT,
            "relay_cap": ReasonCode.RELAY_CAP,
            "version_mismatch": ReasonCode.VERSION_MISMATCH,
            "timeout": ReasonCode.APPROVAL_TIMEOUT,
            "expired": ReasonCode.QR_EXPIRED,
            "idle": ReasonCode.IDLE_TIMEOUT,
            "stopped": ReasonCode.STOPPED,
            "rejected": ReasonCode.REJECTED,
            "server_unreachable": ReasonCode.SERVER_UNREACHABLE,
            "session_timeout": ReasonCode.SESSION_TIMEOUT,
            "firewall_or_isolation": ReasonCode.FIREWALL_OR_ISOLATION,
        }.get(reason, ReasonCode.FAILED)
        if reason == "stopped":
            self._session.transition(Event.STOP)
        else:
            self._session.transition(Event.FAIL, reason=reason_code)
        self._send_terminal_message(self._session.reason or reason_code)
        self._record("end", reason=_END_REASONS.get(reason, "unknown"))
        trace(
            "controller",
            "finish",
            reason=reason,
            message=message,
            session_state=self._session.state.value,
        )
        link, self._link = self._link, None
        peer, self._peer = self._peer, None
        active = link if link is not None else peer
        if active is not None:
            try:
                await active.close()
            except Exception:  # noqa: BLE001,S110
                pass
        direct, self._direct = self._direct, None
        if direct is not None and direct is not active:
            try:
                await direct.close()
            except Exception:  # noqa: BLE001,S110
                pass
        socket, self._socket = self._socket, None
        if socket is not None:
            try:
                await socket.close()
            except Exception:  # noqa: BLE001,S110
                pass
        transfer = self._transfer
        if transfer is not None:
            try:
                await self._disk(transfer.close)
            except Exception:  # noqa: BLE001,S110
                pass
        if self._store is not None:
            try:
                await self._disk(self._store.close)
            except Exception:  # noqa: BLE001,S110
                pass
        self._pairing = None
        self._offer_box = self._answer_box = None
        try:
            self._emit_callback("ended", {"reason": reason, "message": message})
        except Exception:  # noqa: BLE001,S110
            pass
        self._done.set()

    def _send_terminal_message(self, reason: ReasonCode) -> None:
        link = self._link if self._link is not None else self._peer
        if (
            not self._approved
            or not self._link_authenticated
            or link is None
        ):
            return
        try:
            link.send(json.dumps(
                {"op": "ended", "reason": reason.value},
                separators=(",", ":"),
            ))
        except Exception:  # noqa: BLE001,S110
            pass

    async def _run(self) -> None:
        self._record("preparing", **{"from": "starting", "to": "pairing"})
        import websockets

        if self._trusted_device is not None:
            pairing = Pairing(
                room=self._trusted_device.room,
                secret=self._trusted_device.secret,
                protocol=2,
            )
        else:
            pairing = Pairing.new(protocol=2)
        self._pairing = pairing
        # The v1 branch exists only for historical transport/test doubles. A
        # real Pairing instance always emits the strict v2 signaling contract.
        v2 = isinstance(pairing, Pairing) and pairing.protocol == 2
        expires = time.monotonic() + self.QR_SECONDS
        prewarm_task: asyncio.Task[None] | None = None
        server_ready = False
        try:
            if v2:
                prewarm_task = asyncio.create_task(self._prewarm())
            async with websockets.connect(
                f"wss://{self.origin.removeprefix('https://')}/pair",
                proxy=None, open_timeout=30, close_timeout=2,
                ping_interval=20, ping_timeout=10, max_size=64 * 1024,
                max_queue=8,
            ) as socket:
                self._socket = socket
                create: dict[str, object] = {"op": "create", "room": pairing.room}
                if v2:
                    create["proto"] = 2
                await socket.send(json.dumps(create, separators=(",", ":")))
                async with asyncio.timeout(30):
                    try:
                        raw = json.loads(await socket.recv())
                    except (ValueError, json.JSONDecodeError) as exc:
                        raise _VersionMismatch from exc
                    if not isinstance(raw, dict):
                        raise _VersionMismatch
                    _check_signal_error(raw, v2=v2)
                    if not _protocol_message(raw, "ready", v2=v2):
                        raise _VersionMismatch
                expires = time.monotonic() + self.QR_SECONDS
                server_ready = True
                self._session.transition(Event.QR_READY)
                if self._trusted_device is not None:
                    self._emit("trusted_wait", {
                        "label": self._trusted_device.label,
                        "device_id": self._trusted_device.device_id,
                        "url": pairing.url(self.origin),
                        "expires": expires,
                    })
                else:
                    self._emit("qr", {
                        "url": pairing.url(self.origin),
                        "expires": expires,
                        "relay_available": bool(not self._direct_only),
                    })
                async with asyncio.timeout(self.QR_SECONDS):
                    while True:
                        try:
                            raw = json.loads(await socket.recv())
                        except (ValueError, json.JSONDecodeError) as exc:
                            raise _VersionMismatch from exc
                        if not isinstance(raw, dict):
                            raise _VersionMismatch
                        if raw.get("op") == "peer":
                            if not _protocol_message(raw, "peer", v2=v2):
                                raise _VersionMismatch
                            break
                        _check_signal_error(raw, v2=v2)
                        raise _VersionMismatch
                self._session.transition(Event.PHONE_JOINED)
                if not self._network_ok():
                    self._record("route_failure", reason="network_change")
                    await self._finish("network", "The network changed.")
                    return

                if v2:
                    features = {"direct", "recovery"}
                    if not self._direct_only:
                        features.add("relay")
                    hello = Hello(
                        frozenset(features),
                        PROTOCOL_HASH,
                        desktop_client_hash(),
                    )
                    await socket.send(json.dumps(
                        hello.message(), separators=(",", ":")
                    ))
                    try:
                        remote_hello_raw = await asyncio.wait_for(socket.recv(), 10)
                        remote_hello = parse_hello(remote_hello_raw)
                    except (HelloError, TypeError, TimeoutError, ValueError) as exc:
                        raise _VersionMismatch from exc
                    if remote_hello.protocol_version != PROTOCOL_HASH:
                        raise _VersionMismatch
                    self._relay_negotiated = hello.relay_negotiated(remote_hello)

                direct: Any = None
                direct_token: object | None = None
                offer_sdp = ""
                try:
                    direct, direct_token = self._make_direct()
                    self._direct = direct
                    self._peer = direct
                    offer_sdp = await direct.offer()
                    if not isinstance(offer_sdp, str):
                        raise TypeError("direct offer was not SDP text")
                    if not offer_sdp:
                        raise ValueError("direct offer is empty")
                except Exception:  # noqa: BLE001
                    if direct is not None:
                        try:
                            await direct.close()
                        except Exception:  # noqa: BLE001,S110
                            pass
                    direct = None
                    direct_token = None
                    self._direct = None
                    self._peer = None
                    self._active_token = None
                    offer_sdp = ""
                offer_box = pairing.seal("offer", offer_sdp)
                self._offer_box = offer_box
                offer_message: dict[str, object] = {
                    "op": "offer",
                    "box": offer_box,
                }
                if v2:
                    offer_message["proto"] = 2
                await socket.send(json.dumps(offer_message, separators=(",", ":")))
                async with asyncio.timeout(35 if v2 else self.APPROVAL_SECONDS + self.QR_SECONDS):
                    while True:
                        try:
                            raw = json.loads(await socket.recv())
                        except (ValueError, json.JSONDecodeError) as exc:
                            raise _VersionMismatch from exc
                        if not isinstance(raw, dict):
                            raise _VersionMismatch
                        if raw.get("op") == "answer":
                            if (
                                v2
                                and (
                                    set(raw) != {"op", "proto", "box"}
                                    or type(raw.get("proto")) is not int
                                    or raw["proto"] != 2
                                )
                            ):
                                raise _VersionMismatch
                            if not isinstance(raw.get("box"), str):
                                raise _VersionMismatch
                            answer_box = raw["box"]
                            break
                        _check_signal_error(raw, v2=v2)
                        raise _VersionMismatch
                self._answer_box = answer_box
                answer_sdp = pairing.open("answer", answer_box)
                if not isinstance(answer_sdp, str):
                    raise _VersionMismatch
                if not offer_sdp and answer_sdp:
                    raise _VersionMismatch
                if offer_sdp and answer_sdp:
                    # A malformed or unauthenticated answer is not a reason to
                    # silently downgrade to relay.
                    await direct.answer(answer_sdp)
                elif direct is not None:
                    await direct.close()
                    direct = None
                    self._direct = None
                    self._peer = None
                    self._active_token = None
                code = pairing.code(offer_box, answer_box)
                self._session.transition(Event.SIGNALING_COMPLETE)
                if self._trusted_device is not None:
                    with self._lock:
                        self._approved = True
                    self._record("state", **{"from": "pairing", "to": "approved"})
                else:
                    approval_expires = self._session.approval_deadline
                    if approval_expires is None:
                        raise _VersionMismatch
                    with self._lock:
                        self._approval_deadline = approval_expires
                    self._emit("confirm", {"code": code, "expires": approval_expires})
                    self._record("state", **{"from": "pairing", "to": "approval"})
                last_net_check = 0.0
                while not self._approved and not self._reject_requested:
                    if self._revoked:
                        return
                    if time.monotonic() >= approval_expires:
                        await self._finish("timeout", "Approval timed out.")
                        return
                    now_check = time.monotonic()
                    if now_check - last_net_check >= 1.0:
                        last_net_check = now_check
                        net_valid = self._network_ok()
                    else:
                        net_valid = True
                    if not net_valid:
                        self._record("route_failure", reason="network_change")
                        await self._finish(
                            "network",
                            "The selected Wi-Fi or Ethernet network changed.",
                        )
                        return
                    if direct is not None and not self._route_connecting_ok(direct):
                        diag = direct.route_diagnostic() if hasattr(
                            direct, "route_diagnostic"
                        ) else None
                        failure_reason = (
                            _ROUTE_FAILURE_REASONS.get(diag, "route_failed")
                            if isinstance(diag, str)
                            else "route_failed"
                        )
                        self._record("route_failure", reason=failure_reason)
                        if diag == "ice_failed" and not v2:
                            await self._finish(
                                "disconnected",
                                "Direct LAN connection failed. Ensure phone and PC are on the same Wi-Fi without VPN or firewall blocking.",
                            )
                            return
                        if diag == "off_subnet":
                            await self._finish(
                                "network",
                                "The phone is on a different network or subnet. Connect both to the same Wi-Fi.",
                            )
                            return
                        if diag in {"local_bind", "off_subnet", "route_error"}:
                            await self._finish("network", "The network route changed.")
                            return
                        if not v2:
                            await self._finish("network", "The network route changed.")
                            return
                        self._direct_failed = True
                    await asyncio.sleep(0.1)
                if self._reject_requested:
                    return
                if v2:
                    await socket.send(json.dumps(
                        {"op": "approved", "proto": 2},
                        separators=(",", ":"),
                    ))
                    await socket.close()
                    self._socket = None
                self._session.transition(Event.APPROVED)
                active_direct = False
                if direct is not None and offer_sdp and answer_sdp and direct_token is not None:
                    try:
                        active_direct = await self._wait_direct(direct, direct_token)
                    except ConnectionError:
                        await self._finish("network", "The network route changed.")
                        return
                if active_direct and direct is not None and direct_token is not None:
                    await self._activate_link(
                        direct, direct_token, kind="direct", recovered=False
                    )
                elif self._relay_negotiated and not self._direct_only:
                    try:
                        await self._bind_relay(recovered=False)
                    except Exception:  # noqa: BLE001
                        await self._finish(
                            "server_unreachable",
                            "The encrypted relay could not be authenticated.",
                        )
                        return
                else:
                    await self._finish(
                        "firewall_or_isolation",
                        "Direct LAN connection failed and encrypted relay is unavailable.",
                    )
                    return

                last_net_check = 0.0
                while not self._revoked:
                    now = time.monotonic()
                    expired = self._session.expire_if_due()
                    if expired is SessionState.ENDED:
                        reason = {
                            ReasonCode.IDLE_TIMEOUT: "idle",
                            ReasonCode.SESSION_TIMEOUT: "session_timeout",
                            ReasonCode.NETWORK_CHANGED: "network",
                            ReasonCode.INTERRUPTED: "interrupted",
                        }.get(self._session.reason, "expired")
                        await self._finish(
                            reason,
                            "The receive session timed out.",
                        )
                        return
                    transfer = self._transfer
                    if transfer is not None:
                        if transfer.active and self._session.state is SessionState.READY:
                            self._session.transition(Event.TRANSFER_STARTED)
                        elif not transfer.active and self._session.state is SessionState.TRANSFERRING:
                            self._session.transition(Event.TRANSFER_FINISHED)
                    if (
                        self._link_authenticated and self._link_kind == "direct"
                        and now - last_net_check >= 1.0
                    ):
                        last_net_check = now
                        network_event = Event.NETWORK_OK if self._network_ok() else Event.NETWORK_FAILURE
                        if self._session.transition(network_event) is SessionState.RECOVERING:
                            self._record("route_failure", reason="network_change")
                            await self._link_lost(self._active_token, "network")
                            continue
                    link, token = self._link, self._active_token
                    if (
                        self._link_authenticated
                        and link is not None
                        and (
                            not self._route_ok(link)
                            or (v2 and now - self._last_peer_message >= _PEER_SILENCE_SECONDS)
                        )
                    ):
                        await self._link_lost(token, "disconnected")
                        continue
                    await asyncio.sleep(0.1)
        except TimeoutError:
            if not server_ready and not self._revoked:
                trace("controller", "server_connect_timeout")
                await self._finish(
                    "server_unreachable",
                    "The ClipQR server took too long to respond. It may be starting up or temporarily down. Wait a moment and try again.",
                )
            else:
                reason = "expired" if time.monotonic() >= expires else "timeout"
                trace("controller", "run_timeout", reason=reason)
                await self._finish(reason, "The receive session timed out.")
        except _VersionMismatch:
            trace("controller", "run_version_mismatch")
            await self._finish(
                "version_mismatch",
                "This phone uses an incompatible ClipQR Receive version. Refresh the phone page and scan a new code.",
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            trace("controller", "run_exception", exc=exc, revoked=self._revoked)
            if self._revoked:
                reason, message = "stopped", "Receive was stopped."
            elif not server_ready:
                reason = "server_unreachable"
                message = (
                    "Could not reach the ClipQR server. It may be starting up "
                    "or temporarily down. Wait a moment and try again."
                )
            else:
                reason, message = "failed", "The receive session could not be completed."
            await self._finish(reason, message)
        finally:
            if prewarm_task is not None and not prewarm_task.done():
                prewarm_task.cancel()

    @staticmethod
    def _make_store() -> Any:
        from .storage import Store

        return Store()

    def _worker(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        self._task = loop.create_task(self._run())
        self._ready.set()
        try:
            loop.run_until_complete(self._task)
        except asyncio.CancelledError:
            pass
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()
            self._executor.shutdown(wait=True, cancel_futures=True)
            self._done.set()

    def start(self) -> None:
        with self._lock:
            if self._started:
                raise RuntimeError("Receiver has already been started.")
            self._started = True
            if self._diag is None:
                try:
                    self._diag = Diagnostics()
                except Exception:  # noqa: BLE001
                    self._diag = None
            self._record("start", **{"from": "idle", "to": "starting"})
            self._thread = threading.Thread(target=self._worker, name="clipqr-receiver", daemon=True)
            self._thread.start()
        self._ready.wait()

    def approve(self, *, remember: bool = False) -> bool:
        with self._lock:
            if (self._revoked or not self._started or self._approved
                    or self._reject_requested or self._approval_deadline is None):
                return False
            if time.monotonic() >= self._approval_deadline:
                self._revoked = True
                loop = self._loop
                if loop is not None and loop.is_running():
                    loop.call_soon_threadsafe(
                        lambda: asyncio.create_task(
                            self._finish("timeout", "Approval timed out.")
                        )
                    )
                return False
            self._approved = True
            self._remember_device = bool(remember)
            approval_started = self._approval_deadline - self.APPROVAL_SECONDS
            approval_ms = int(max(0.0, time.monotonic() - approval_started) * 1000)
            self._record(
                "approved",
                **{"from": "approval", "to": "approved"},
                reason="user_approved",
                approval_ms=approval_ms,
            )
            return True

    def reject(self) -> bool:
        """Reject the pending phone and close the retained signaling socket."""
        with self._lock:
            if (
                self._revoked
                or not self._started
                or self._approved
                or self._reject_requested
                or self._approval_deadline is None
            ):
                return False
            self._reject_requested = True
            loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(
                lambda: asyncio.create_task(self._reject_pending())
            )
        return True

    async def _reject_pending(self) -> None:
        socket = self._socket
        if socket is not None:
            try:
                await socket.send(json.dumps(
                    {"op": "rejected", "proto": 2},
                    separators=(",", ":"),
                ))
            except Exception:  # noqa: BLE001,S110
                pass
            try:
                await socket.close()
            except Exception:  # noqa: BLE001,S110
                pass
        await self._finish("rejected", "The phone connection was rejected.")

    @property
    def approved(self) -> bool:
        with self._lock:
            return self._approved and not self._revoked

    def accept_transfer(self) -> None:
        loop = self._loop
        transfer = self._transfer
        if loop is None or not loop.is_running() or transfer is None:
            return
        asyncio.run_coroutine_threadsafe(
            self._disk(transfer.accept_pending), loop
        ).add_done_callback(self._transfer_done)

    def decline_transfer(self) -> None:
        loop = self._loop
        transfer = self._transfer
        if loop is None or not loop.is_running() or transfer is None:
            return
        asyncio.run_coroutine_threadsafe(
            self._disk(transfer.decline_pending), loop
        ).add_done_callback(self._transfer_done)

    def cancel_transfer(self) -> None:
        loop = self._loop
        if loop is None or not loop.is_running():
            return
        with self._lock:
            if self._revoked or self._publication_blocked:
                return
            self._publication_blocked = True

        async def drain_cancel() -> None:
            transfer = self._transfer
            if transfer is not None:
                await self._disk(transfer.cancel)
            with self._lock:
                if not self._revoked:
                    self._publication_blocked = False

        try:
            future = asyncio.run_coroutine_threadsafe(drain_cancel(), loop)
        except RuntimeError:
            with self._lock:
                if not self._revoked:
                    self._publication_blocked = False
            return
        future.add_done_callback(self._transfer_done)

    def stop(self) -> None:
        with self._lock:
            if self._revoked:
                return
            self._revoked = True
        self._record("stop", reason="stopped")
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self._request_stop)
        elif not self._started:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._done.set()
            self._record("end", reason="stopped")

    def _request_stop(self) -> None:
        asyncio.create_task(self._finish("stopped", "Receive was stopped."))
        socket = self._socket
        if socket is not None:
            asyncio.create_task(socket.close())

    def _cancel_worker(self) -> None:
        task = self._task
        if task is not None and not task.done():
            task.cancel()

    def join(self, timeout: float | None = 5) -> None:
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
