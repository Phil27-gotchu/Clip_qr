"""Bounded, synchronous orchestration for the ClipQR receive data channel."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from .debug import trace
from .validation import validate_name

_CHUNK = 16 * 1024
_MAX_TEXT = 64 * 1024
_MAX_URL = 8 * 1024
_MAX_FILE = 2 * 1024**3
_MAX_BATCH_FILES = 50
_MAX_BATCH_BYTES = 5 * 1024**3
_MAX_SESSION_FILES = 200
_MAX_SESSION_BYTES = 10 * 1024**3
_MAX_IDS = 1024
_MAX_ID_ATTEMPTS = 4096
_ID = re.compile(r"[0-9a-f]{32}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _json(data: str) -> dict[str, object]:
    if len(data.encode("utf-8")) > _MAX_TEXT + 4096:
        raise ValueError("oversized message")
    value = json.loads(data, object_pairs_hook=_pairs)
    if not isinstance(value, dict):
        raise TypeError("message must be an object")
    return value


def _strict_url(value: str) -> bool:
    if not value or len(value.encode("utf-8")) > _MAX_URL or any(
        char.isspace() or ord(char) < 32 for char in value
    ):
        return False
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
        if not hostname or "%" in hostname or "\\" in parts.netloc:
            return False
        try:
            ipaddress.ip_address(hostname)
            valid_host = True
        except ValueError:
            valid_host = bool(
                "." in hostname
                and all(
                    label
                    and len(label) <= 63
                    and label[0].isalnum()
                    and label[-1].isalnum()
                    and all(char.isascii() and (char.isalnum() or char == "-") for char in label)
                    for label in hostname.rstrip(".").split(".")
                )
            )
        return bool(
            parts.scheme in {"http", "https"}
            and parts.netloc
            and valid_host
            and parts.username is None
            and parts.password is None
            and (parts.port is None or 1 <= parts.port <= 65535)
        )
    except ValueError:
        return False


_ERROR_MESSAGES = {
    "Unsupported filename.": (
        "This file type is not supported. Supported: photos, videos, audio, "
        "PDF, Office docs (docx/xlsx/pptx), RTF, and text (txt/csv/md/json)."
    ),
    "Ambiguous filename.": (
        "Filename is not allowed. Rename it to use a single extension without special characters."
    ),
    "Invalid filename.": (
        "Filename is not allowed. Rename it to use a single extension without special characters."
    ),
    "File content does not match its filename.": (
        "File content does not match its extension and was blocked for safety."
    ),
    "Active PDF content is not accepted.": (
        "This PDF contains scripts or active content and was blocked for safety."
    ),
    "Invalid document.": (
        "This document is invalid or contains macros or embedded objects."
    ),
    "Invalid text file.": (
        "This text file contains binary or HTML/script content and was blocked."
    ),
    "Active RTF content is not accepted.": (
        "This RTF document contains embedded objects and was blocked for safety."
    ),
    "digest mismatch": "File integrity check failed. Please try sending again.",
    "quota exceeded": "This file or batch exceeds the transfer size limit.",
    "invalid file size": "This file or batch exceeds the transfer size limit.",
}


def _user_error_message(exc: BaseException) -> str:
    return _ERROR_MESSAGES.get(str(exc), "Transfer rejected.")


class Transfer:
    """Handle channel messages serially on one bounded disk executor."""

    def __init__(
        self,
        store: object,
        publish: Callable[[Callable[[], Path]], Path],
        emit: Callable[[str, dict[str, object]], None],
        send: Callable[[dict[str, object]], None],
        *,
        require_approval: bool = False,
    ) -> None:
        if not all(callable(item) for item in (publish, emit, send)):
            raise TypeError("callbacks must be callable")
        self.store = store
        self.publish = publish
        self.emit = emit
        self.send = send
        self._require_approval = bool(require_approval)
        self._ids: set[str] = set()
        self._id_attempts = 0
        self._session_files = 0
        self._session_bytes = 0
        self._batch: dict[str, object] | None = None
        self._pending_batch: dict[str, object] | None = None
        self._pending_text: dict[str, object] | None = None
        self._file: dict[str, object] | None = None
        self._saved_files: set[str] = set()
        self._file_batches: dict[str, str] = {}
        self._completed_batches: set[str] = set()
        self._closed = False

    @property
    def active(self) -> bool:
        return (
            self._batch is not None
            or self._pending_batch is not None
            or self._pending_text is not None
        ) and not self._closed

    def _error(self, identifier: str | None = None, message: str = "Transfer rejected.") -> None:
        payload: dict[str, object] = {"op": "error", "message": message}
        if identifier is not None:
            payload["id"] = identifier
        self.send(payload)
        self.emit("error", {"message": message})

    def _take_id(self, value: object) -> str:
        self._id_attempts += 1
        if self._id_attempts > _MAX_ID_ATTEMPTS or len(self._ids) >= _MAX_IDS:
            raise ValueError("session identifier limit exceeded")
        if not isinstance(value, str) or not _ID.fullmatch(value) or value in self._ids:
            raise ValueError("invalid or repeated id")
        self._ids.add(value)
        return value

    def handle(self, data: str | bytes) -> None:
        if self._closed:
            raise ValueError("transfer is closed")
        try:
            if isinstance(data, bytes):
                if self._file is None or not data or len(data) > _CHUNK:
                    raise ValueError("invalid binary chunk")
                self._write(data)
                return
            if not isinstance(data, str):
                raise TypeError("invalid message")
            message = _json(data)
            op = message.get("op")
            if op == "text":
                self._text(message)
            elif op == "batch":
                self._start_batch(message)
            elif op == "finish":
                self._finish(message)
            elif op == "resume":
                self._resume(message)
            elif op == "cancel":
                self._cancel_message(message)
            elif op == "bye":
                if set(message) != {"op"}:
                    raise ValueError("invalid bye")
                self.close()
            else:
                raise ValueError("unknown operation")
        except (TypeError, ValueError, OSError, UnicodeError, json.JSONDecodeError) as exc:
            trace(
                "transfer",
                "rejected",
                exc=exc,
                msg_type=type(data).__name__,
                msg_len=len(data),
                received=self._file["received"] if self._file is not None else None,
                declared=self._file["size"] if self._file is not None else None,
            )
            self._fail(_user_error_message(exc))

    def _text(self, message: dict[str, object]) -> None:
        if set(message) != {"op", "id", "text"} or self.active:
            raise ValueError("invalid text message")
        identifier = self._take_id(message["id"])
        text = message["text"]
        if not isinstance(text, str):
            raise TypeError("invalid text")
        size = len(text.encode("utf-8"))
        if size == 0 or size > _MAX_TEXT:
            raise ValueError("text size")
        kind = "link" if _strict_url(text) else "text"
        if self._require_approval:
            host = ""
            if kind == "link":
                try:
                    host = urlsplit(text).hostname or ""
                except ValueError:
                    host = ""
            self._pending_text = {"id": identifier, "kind": kind, "text": text, "size": size}
            trace("transfer", "request_text", kind=kind, size=size)
            self.emit("transfer_request", {"kind": kind, "id": identifier, "size": size, "host": host})
            return
        trace("transfer", "text_saved", kind=kind, size=size)
        self.emit("item", {"kind": kind, "value": text, "size": size})
        self.send({"op": "saved", "id": identifier})

    def _start_batch(self, message: dict[str, object]) -> None:
        if set(message) != {"op", "id", "files"} or self.active:
            raise ValueError("invalid batch")
        batch_id = self._take_id(message["id"])
        files = message["files"]
        if not isinstance(files, list) or not files or len(files) > _MAX_BATCH_FILES:
            raise ValueError("invalid file list")
        entries: list[dict[str, object]] = []
        batch_bytes = 0
        projected_files = self._session_files + len(files)
        projected_bytes = self._session_bytes
        for raw in files:
            if not isinstance(raw, dict) or set(raw) != {"id", "name", "size"}:
                raise ValueError("invalid file declaration")
            file_id = self._take_id(raw["id"])
            name = validate_name(raw["name"])  # type: ignore[arg-type]
            size = raw["size"]
            if type(size) is not int or not 0 < size <= _MAX_FILE:
                raise ValueError("invalid file size")
            batch_bytes += size
            projected_bytes += size
            entries.append({"id": file_id, "name": name, "size": size})
        if (
            batch_bytes > _MAX_BATCH_BYTES
            or projected_files > _MAX_SESSION_FILES
            or projected_bytes > _MAX_SESSION_BYTES
        ):
            raise ValueError("quota exceeded")
        self.store.check(batch_bytes)
        if self._require_approval:
            self._pending_batch = {
                "id": batch_id,
                "files": entries,
                "total_bytes": batch_bytes,
                "projected_files": projected_files,
                "projected_bytes": projected_bytes,
            }
            trace("transfer", "request_batch", count=len(entries), total_bytes=batch_bytes)
            self.emit("transfer_request", {
                "kind": "batch",
                "id": batch_id,
                "count": len(entries),
                "total": batch_bytes,
                "files": [{"name": e["name"], "size": e["size"]} for e in entries],
            })
            return
        self._session_files = projected_files
        self._session_bytes = projected_bytes
        self._batch = {"id": batch_id, "files": entries, "index": 0, "count": len(entries)}
        trace("transfer", "batch_start", count=len(entries), total_bytes=batch_bytes)
        for entry in entries:
            self._file_batches[entry["id"]] = batch_id
        self._open_next()

    def accept_pending(self) -> bool:
        if self._closed:
            return False
        if self._pending_batch is not None:
            pending = self._pending_batch
            self._pending_batch = None
            entries = pending["files"]
            assert isinstance(entries, list)
            batch_id = str(pending["id"])
            self._session_files = int(pending["projected_files"])  # type: ignore[arg-type]
            self._session_bytes = int(pending["projected_bytes"])  # type: ignore[arg-type]
            self._batch = {"id": batch_id, "files": entries, "index": 0, "count": len(entries)}
            for entry in entries:
                self._file_batches[entry["id"]] = batch_id
            trace("transfer", "accepted", kind="batch", count=len(entries))
            self._open_next()
            return True
        if self._pending_text is not None:
            pending = self._pending_text
            self._pending_text = None
            trace("transfer", "accepted", kind=pending["kind"], size=pending["size"])
            self.emit("item", {"kind": pending["kind"], "value": pending["text"], "size": pending["size"]})
            self.send({"op": "saved", "id": pending["id"]})
            return True
        return False

    def decline_pending(self) -> bool:
        if self._closed:
            return False
        if self._pending_batch is not None:
            pending = self._pending_batch
            self._pending_batch = None
            trace("transfer", "declined", kind="batch")
            self.send({"op": "error", "id": pending["id"], "message": "Declined on your PC."})
            self.emit("idle", {})
            return True
        if self._pending_text is not None:
            pending = self._pending_text
            self._pending_text = None
            trace("transfer", "declined", kind=pending["kind"])
            self.send({"op": "error", "id": pending["id"], "message": "Declined on your PC."})
            self.emit("idle", {})
            return True
        return False

    def _open_next(self) -> None:
        assert self._batch is not None
        index = self._batch["index"]
        files = self._batch["files"]
        assert isinstance(index, int) and isinstance(files, list)
        if index >= len(files):
            batch_id = self._batch["id"]
            assert isinstance(batch_id, str)
            self._completed_batches.add(batch_id)
            self._batch = None
            trace("transfer", "batch_done")
            self.send({"op": "done", "id": batch_id})
            self.emit("idle", {})
            return
        entry = files[index]
        assert isinstance(entry, dict)
        ext = str(entry["name"]).rsplit(".", 1)[-1].lower() if "." in str(entry["name"]) else ""
        trace("transfer", "file_open", index=index + 1, count=len(files), ext=ext, size=entry["size"])
        stage = self.store.begin(entry["name"], entry["size"])
        self._file = {
            **entry, "stage": stage, "hash": hashlib.sha256(), "received": 0,
            "last_progress": 0, "started": time.monotonic(),
        }
        self.send({"op": "accept", "id": entry["id"], "offset": 0})

    def _write(self, data: bytes) -> None:
        assert self._file is not None
        file = self._file
        received = file["received"]
        total = file["size"]
        assert isinstance(received, int) and isinstance(total, int)
        if received + len(data) > total:
            raise ValueError("declared length exceeded")
        file["stage"].write(data)
        file["hash"].update(data)
        received += len(data)
        file["received"] = received
        threshold = file["last_progress"] + 256 * 1024
        if received >= threshold:
            file["last_progress"] = received
            elapsed = max(time.monotonic() - file["started"], 0.001)
            speed = received / elapsed
            batch = self._batch
            assert batch is not None
            trace(
                "transfer",
                "progress",
                received=received,
                total=total,
                speed_kbs=round(speed / 1024, 1),
            )
            self.emit("progress", {
                "name": file["name"], "index": batch["index"] + 1,
                "count": batch["count"], "received": received, "total": total,
                "speed": speed, "eta": max(0.0, (total - received) / speed),
            })
            self.send({"op": "progress", "id": file["id"], "offset": received})

    def _finish(self, message: dict[str, object]) -> None:
        if set(message) != {"op", "id", "sha256"} or self._file is None:
            raise ValueError("invalid finish")
        file = self._file
        trace(
            "transfer",
            "finish_received",
            received=file["received"],
            declared=file["size"],
        )
        if message["id"] != file["id"] or not isinstance(message["sha256"], str):
            raise ValueError("finish id mismatch")
        digest = message["sha256"]
        if not _SHA256.fullmatch(digest) or file["received"] != file["size"]:
            raise ValueError("invalid digest or length")
        if not hmac.compare_digest(file["hash"].hexdigest(), digest):
            trace(
                "transfer",
                "digest_mismatch",
                received=file["received"],
                declared=file["size"],
            )
            raise ValueError("digest mismatch")
        path = file["stage"].commit(self.publish)
        trace("transfer", "saved", size=file["size"])
        self._saved_files.add(file["id"])
        self.emit("item", {"kind": "file", "value": str(path), "size": file["size"]})
        self.send({"op": "saved", "id": file["id"]})
        self._file = None
        assert self._batch is not None
        self._batch["index"] += 1
        self._open_next()

    def _resume(self, message: dict[str, object]) -> None:
        """Re-acknowledge a file after a link change without losing progress.

        The PC's staged bytes are authoritative: the phone proposes its sent
        offset, which must cover the bytes already on disk, and receives back
        the committed offset plus the SHA-256 of that prefix for verification.
        """
        if set(message) != {"op", "id", "offset"}:
            raise ValueError("invalid resume")
        identifier = message["id"]
        offset = message["offset"]
        if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
            raise ValueError("invalid resume id")
        if type(offset) is not int or offset < 0:
            raise ValueError("invalid resume offset")
        if identifier in self._saved_files:
            batch_id = self._file_batches.get(identifier)
            if batch_id is None:
                raise ValueError("unknown saved file")
            self.send({"op": "saved", "id": identifier})
            if batch_id in self._completed_batches:
                self.send({"op": "done", "id": batch_id})
            return
        file = self._file
        batch = self._batch
        if file is None or batch is None or file["id"] != identifier:
            raise ValueError("resume does not match the active file")
        received = file["received"]
        total = file["size"]
        assert isinstance(received, int) and isinstance(total, int)
        if offset < received or offset > total:
            raise ValueError("resume offset is inconsistent")
        self.send({
            "op": "accept",
            "id": identifier,
            "offset": received,
            "prefix_sha256": file["hash"].hexdigest(),
        })

    def _cancel_message(self, message: dict[str, object]) -> None:
        if set(message) != {"op", "id"} or self._batch is None:
            raise ValueError("invalid cancel")
        if message["id"] != self._batch["id"]:
            raise ValueError("cancel id mismatch")
        # A cancel packet is also the acknowledgement for a phone-originated
        # cancellation. Echoing its batch ID gives the sender a safe retry gate.
        self.cancel()

    def _fail(self, message: str = "Transfer rejected.") -> None:
        identifier = self._batch["id"] if self._batch else (
            self._pending_batch["id"] if self._pending_batch else None
        )
        self._pending_batch = None
        self._pending_text = None
        self._abort_file()
        self._batch = None
        self._error(identifier if isinstance(identifier, str) else None, message)

    def _abort_file(self) -> None:
        if self._file is not None:
            self._file["stage"].abort()
            self._file = None

    def cancel(self, *, notify: bool = True) -> None:
        if self._closed:
            return
        self._pending_batch = None
        self._pending_text = None
        identifier = self._batch["id"] if self._batch else None
        self._abort_file()
        self._batch = None
        if isinstance(identifier, str):
            trace("transfer", "cancelled", notify=notify)
            if notify:
                self.send({"op": "cancel", "id": identifier})
            else:
                self.send({"op": "error", "id": identifier, "message": "Transfer cancelled."})
        self.emit("idle", {})

    def close(self) -> None:
        if self._closed:
            return
        self.cancel(notify=False)
        self._closed = True
