"""Privacy-preserving, bounded, rolling diagnostics for ClipQR Receive.

Only an explicit allowlist of structured fields is ever written. Free-form
messages, exception text, URLs, paths/names, secrets, and received content are
not accepted. Logging failures are swallowed so they can never break receive.
"""

from __future__ import annotations

import ipaddress
import json
import math
import os
import re
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

_DEFAULT_MAX_BYTES = 262144
_DEFAULT_BACKUPS = 2
_TAIL_BYTES = 16 * 1024
_MAX_TAIL_LIMIT = 1000
_MAX_COUNTER = 10**15
_MAX_CODE = 1_000_000
_MAX_DURATION = 86_400_000.0
_DROP = object()

_EVENT_RE = re.compile(r"[a-z][a-z0-9_-]{0,47}\Z")
_TIMESTAMP_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z\Z"
)
_RESERVED = frozenset({"timestamp", "event"})

_STATE_VALUES = frozenset({
    "idle", "starting", "started", "starting_session", "pairing", "waiting",
    "waiting_for_phone", "awaiting_phone", "approval", "awaiting_approval",
    "pending_approval", "approved", "denied", "rejected", "signaling",
    "negotiating", "connecting", "connected", "ready", "active", "transferring",
    "receiving", "sending", "verifying", "saving", "publishing", "completed",
    "complete", "done", "cancelling", "canceling", "cancelled", "canceled",
    "closing", "closed", "stopped", "stopping", "expired", "timed_out", "timeout",
    "failed", "error", "disconnected", "revoked", "recovering", "recovery",
    "recovered", "recovering_session", "terminated", "terminating", "suspended",
    "paused", "ended", "disposed", "cleanup", "rate_limited", "retrying",
    "restarting", "reconnecting", "degraded",
})

_REASON_VALUES = frozenset({
    "user", "user_action", "user_cancel", "user_cancelled", "user_canceled",
    "user_stopped", "user_stop", "user_quit", "quit", "shutdown", "signout",
    "sign_out", "lock", "sleep", "resume", "timeout", "idle_timeout",
    "max_duration", "session_timeout", "session_expired", "approval_timeout",
    "qr_expired", "recovery_timeout", "network", "network_change", "network_error",
    "network_lost", "interface_change", "route", "route_change", "no_route",
    "route_failed", "candidate_failed", "auth", "auth_failed",
    "authentication_failed", "authorization_failed", "unauthorized",
    "approval_denied", "denied", "rejected", "fingerprint", "fingerprint_mismatch",
    "identity_mismatch", "peer_unreachable", "peer_left", "peer_disconnected",
    "disconnected", "transport_error", "transport_failed", "signaling_error",
    "signaling_failed", "protocol", "protocol_error", "invalid_message",
    "invalid_frame", "integrity", "integrity_failed", "checksum_mismatch",
    "hash_mismatch", "signature_mismatch", "decryption_failed", "crypto_error",
    "rate_limit", "rate_limited", "limit", "limit_exceeded", "quota",
    "quota_exceeded", "disk_space", "insufficient_space", "reserve_failed",
    "storage_error", "unsupported", "unsupported_type", "unsupported_file",
    "content_rejected", "invalid_content", "invalid_name", "unsafe_path",
    "archive_rejected", "active_content", "too_large", "too_many_files",
    "batch_limit", "file_limit", "session_limit", "second_phone", "single_peer",
    "busy", "not_found", "already_exists", "duplicate", "cancelled", "canceled",
    "expired", "failed", "error", "unknown", "closed", "stopped", "revoked",
    "ok", "success", "complete", "completed", "started", "candidate", "selected",
    "ignored", "dropped", "malformed", "corrupt", "overflow", "underflow",
    "invalid_state", "state_error", "internal_error", "unavailable", "disabled",
    "missing", "timeout_error", "generic_error", "local_error", "remote_error",
    "user_approved", "user_rejected", "network_changed", "app_quit",
    "policy", "user_request", "cancelled_by_user", "stopped_by_user",
    "network_failure", "auth_error", "integrity_error", "unsupported_content",
    "invalid_file", "size_limit", "unexpected_error",
})

_CANDIDATE_TYPES = frozenset({
    "host", "srflx", "prflx", "relay", "direct", "lan", "local", "mdns", "stun",
    "public", "private", "unknown", "none", "peer_reflexive", "server_reflexive",
})

_LINK_KINDS = frozenset({
    "wifi", "wlan", "wireless", "wi_fi", "ethernet", "eth", "wired", "lan",
    "local", "direct", "vpn", "cellular", "mobile", "loopback", "other",
    "unknown", "none", "internet",
})

_STATE_FIELDS = frozenset({"from", "to", "from_state", "to_state"})
_REASON_FIELDS = frozenset({"reason"})
_CODE_FIELDS = frozenset({"code", "reason_code", "error_code"})
_BOOL_FIELDS = frozenset({
    "ok", "success", "retry", "retryable", "secure", "verified", "approved",
    "authenticated", "encrypted", "recovering",
})
_COUNTER_FIELDS = frozenset({
    "count", "total", "counter", "attempts", "retries", "files", "items",
    "chunks", "candidates", "connections", "messages", "frames", "packets",
    "errors", "drops", "dropped", "rejected", "sent", "received", "segments",
})
_DURATION_FIELDS = frozenset({
    "duration", "duration_ms", "elapsed", "elapsed_ms", "latency", "latency_ms",
    "timeout_ms", "idle_ms", "total_ms", "age_ms", "rtt_ms", "connect_ms",
    "handshake_ms", "setup_ms", "approval_ms",
})
_BYTE_FIELDS = frozenset({
    "bytes", "byte_count", "size_bytes", "file_bytes", "batch_bytes",
    "session_bytes", "chunk_bytes", "expected_bytes", "actual_bytes",
    "total_bytes", "sent_bytes", "received_bytes", "in_bytes", "out_bytes",
    "bytes_sent", "bytes_received", "uploaded_bytes", "downloaded_bytes",
    "payload_bytes", "wire_bytes",
})
_CANDIDATE_TYPE_FIELDS = frozenset({"type", "candidate_type"})
_CANDIDATE_IPV4_FIELDS = frozenset({
    "ipv4", "candidate_ipv4", "subnet", "candidate_subnet",
})
_LINK_KIND_FIELDS = frozenset({"kind", "link_kind", "link"})


def _default_path() -> Path | None:
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        base = Path(local)
        if base.is_absolute():
            return base / "ClipQR" / "receive.log"
    try:
        home = Path.home()
    except (OSError, RuntimeError):
        return None
    if home.is_absolute():
        return home / "AppData" / "Local" / "ClipQR" / "receive.log"
    return None


def _valid_event(value: Any) -> bool:
    return isinstance(value, str) and _EVENT_RE.match(value) is not None


def _valid_timestamp(value: Any) -> bool:
    if not isinstance(value, str) or _TIMESTAMP_RE.match(value) is None:
        return False
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.utcoffset() == timedelta(0)


def _safe_int(value: Any, minimum: int, maximum: int) -> Any:
    if isinstance(value, bool) or not isinstance(value, int):
        return _DROP
    if minimum <= value <= maximum:
        return value
    return _DROP


def _safe_code(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    return _safe_int(value, -_MAX_CODE, _MAX_CODE)


def _safe_duration(value: Any) -> Any:
    if isinstance(value, bool):
        return _DROP
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0 or value > _MAX_DURATION:
            return _DROP
        return value
    return _safe_int(value, 0, int(_MAX_DURATION))


def _safe_enum(value: Any, allowed: frozenset[str]) -> Any:
    return value if isinstance(value, str) and value in allowed else _DROP


def _safe_reason(value: Any) -> Any:
    if isinstance(value, str):
        return value if value in _REASON_VALUES else _DROP
    if isinstance(value, (bool, int)):
        return _safe_code(value)
    return _DROP


def _safe_ipv4_subnet(value: Any) -> Any:
    if not isinstance(value, str):
        return _DROP
    raw = value.strip()
    if not raw or len(raw) > 64 or "://" in raw:
        return _DROP
    try:
        network = ipaddress.ip_network(raw, strict=False)
        if network.version != 4:
            return _DROP
        address = ipaddress.IPv4Address(raw.split("/", 1)[0])
        subnet = ipaddress.IPv4Network(
            (int(address) & 0xFFFFFF00, 24), strict=False
        )
    except ValueError:
        return _DROP
    return str(subnet)


def _normalize_field(key: str, value: Any) -> Any:
    try:
        if key in _STATE_FIELDS:
            return _safe_enum(value, _STATE_VALUES)
        if key in _REASON_FIELDS:
            return _safe_reason(value)
        if key in _CODE_FIELDS:
            return _safe_code(value)
        if key in _BOOL_FIELDS:
            return value if isinstance(value, bool) else _DROP
        if key in _COUNTER_FIELDS or key in _BYTE_FIELDS:
            return _safe_int(value, 0, _MAX_COUNTER)
        if key in _DURATION_FIELDS:
            return _safe_duration(value)
        if key in _CANDIDATE_TYPE_FIELDS:
            return _safe_enum(value, _CANDIDATE_TYPES)
        if key in _CANDIDATE_IPV4_FIELDS:
            return _safe_ipv4_subnet(value)
        if key in _LINK_KIND_FIELDS:
            return _safe_enum(value, _LINK_KINDS)
    except Exception:  # noqa: BLE001
        return _DROP
    return _DROP


def _sanitize_fields(fields: dict[str, Any]) -> dict[str, Any]:
    safe: dict[str, Any] = {}
    for key, value in fields.items():
        if not isinstance(key, str) or key in _RESERVED:
            continue
        normalized = _normalize_field(key, value)
        if normalized is not _DROP:
            safe[key] = normalized
    return safe


def _parse_entry(raw: bytes) -> dict[str, Any] | None:
    try:
        if not raw or len(raw) > _TAIL_BYTES:
            return None
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict):
            return None
        timestamp = obj.get("timestamp")
        event = obj.get("event")
        if not _valid_timestamp(timestamp) or not _valid_event(event):
            return None
        entry: dict[str, Any] = {"timestamp": timestamp, "event": event}
        for key, value in obj.items():
            if key in _RESERVED or not isinstance(key, str):
                continue
            normalized = _normalize_field(key, value)
            if normalized is not _DROP:
                entry[key] = normalized
        return entry
    except Exception:  # noqa: BLE001
        return None


class Diagnostics:
    """Thread-safe JSON-lines diagnostics with a strict safe-field allowlist."""

    def __init__(
        self,
        path: Path | str | None = None,
        max_bytes: int = _DEFAULT_MAX_BYTES,
        backups: int = _DEFAULT_BACKUPS,
    ) -> None:
        self._lock = threading.RLock()
        if path is None:
            self.path: Path | None = _default_path()
        else:
            try:
                self.path = Path(path)
            except (TypeError, ValueError):
                self.path = None

        if isinstance(max_bytes, bool):
            self.max_bytes = _DEFAULT_MAX_BYTES
        else:
            try:
                self.max_bytes = max(1, int(max_bytes))
            except (TypeError, ValueError, OverflowError):
                self.max_bytes = _DEFAULT_MAX_BYTES
        if isinstance(backups, bool):
            self.backups = _DEFAULT_BACKUPS
        else:
            try:
                self.backups = min(64, max(0, int(backups)))
            except (TypeError, ValueError, OverflowError):
                self.backups = _DEFAULT_BACKUPS

        try:
            with self._lock:
                self._prepare_parent()
        except Exception:  # noqa: BLE001,S110
            pass

    def _prepare_parent(self) -> None:
        if self.path is None:
            return
        parent = self.path.parent
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass

    def _backup_path(self, index: int) -> Path:
        assert self.path is not None
        return Path(f"{self.path}.{index}")

    def _rotate(self) -> None:
        assert self.path is not None
        target = self.path
        if self.backups == 0:
            try:
                target.unlink()
            except FileNotFoundError:
                pass
            return
        oldest = self._backup_path(self.backups)
        try:
            oldest.unlink()
        except FileNotFoundError:
            pass
        for index in range(self.backups - 1, 0, -1):
            source = self._backup_path(index)
            if source.exists():
                os.replace(source, self._backup_path(index + 1))
        if target.exists():
            os.replace(target, self._backup_path(1))

    def _append(self, line: bytes) -> bool:
        if self.path is None or len(line) > self.max_bytes:
            return False
        target = self.path
        if target.is_symlink():
            return False
        self._prepare_parent()
        try:
            size = target.stat().st_size
        except FileNotFoundError:
            size = 0
        if size and size + len(line) > self.max_bytes:
            self._rotate()
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        flags |= getattr(os, "O_BINARY", 0)
        descriptor = os.open(
            os.fspath(target),
            flags,
            0o600,
        )
        try:
            view = memoryview(line)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("short diagnostics write")
                view = view[written:]
        finally:
            os.close(descriptor)
        return True

    def record(self, event: str, **fields: Any) -> bool:
        """Append one safe JSON line; return False on rejection or any failure."""
        try:
            if not _valid_event(event):
                return False
            safe = _sanitize_fields(fields)
            timestamp = (
                datetime.now(UTC)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z")
            )
            entry: dict[str, Any] = {"timestamp": timestamp, "event": event}
            entry.update(safe)
            line = (
                json.dumps(
                    entry,
                    ensure_ascii=True,
                    allow_nan=False,
                    separators=(",", ":"),
                    sort_keys=True,
                )
                + "\n"
            ).encode("utf-8")
            with self._lock:
                return self._append(line)
        except Exception:  # noqa: BLE001
            return False

    def _read_lines(self, path: Path, budget: int) -> tuple[list[dict[str, Any]], int]:
        try:
            if budget <= 0 or path.is_symlink() or not path.is_file():
                return [], 0
            size = path.stat().st_size
            if size <= 0:
                return [], 0
            amount = min(size, budget)
            with path.open("rb") as handle:
                handle.seek(size - amount)
                data = handle.read(amount)
        except (OSError, ValueError):
            return [], 0
        if amount < size:
            newline = data.find(b"\n")
            if newline < 0:
                return [], amount
            data = data[newline + 1:]
        entries = []
        for raw in data.splitlines():
            entry = _parse_entry(raw)
            if entry is not None:
                entries.append(entry)
        return entries, amount

    def tail(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return up to ``limit`` recent safe entries, newest last, <=16 KiB."""
        try:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
                return []
            limit = min(limit, _MAX_TAIL_LIMIT)
            with self._lock:
                if self.path is None:
                    return []
                candidates = [self.path]
                candidates.extend(
                    self._backup_path(index)
                    for index in range(1, self.backups + 1)
                )
                chunks: list[list[dict[str, Any]]] = []
                budget = _TAIL_BYTES
                found = 0
                for candidate in candidates:
                    if budget <= 0:
                        break
                    entries, used = self._read_lines(candidate, budget)
                    budget -= used
                    if entries:
                        chunks.append(entries)
                        found += len(entries)
                        if found >= limit:
                            break
                ordered: list[dict[str, Any]] = []
                for chunk in reversed(chunks):
                    ordered.extend(chunk)
                return ordered[-limit:]
        except Exception:  # noqa: BLE001
            return []
