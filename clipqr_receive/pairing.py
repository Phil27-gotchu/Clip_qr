"""Cryptographic primitives for a ClipQR receive pairing."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_ROOM_RE = re.compile(r"[0-9a-f]{32}\Z")
_OPS = frozenset(("offer", "answer"))
_SDP_MAX_BYTES = 48_000
_HEX64_RE = re.compile(r"[0-9a-f]{64}\Z")
_PROTOCOLS = frozenset((1, 2))
_ALLOWED_FEATURES = frozenset(("direct", "relay", "recovery"))
_REQUIRED_FEATURES = frozenset(("direct", "recovery"))
_HELLO_KEYS = frozenset(("op", "proto", "features", "versions"))
_VERSION_KEYS = frozenset(("protocol", "client"))
_FEATURES_MAX = 3
PROTOCOL_HASH = hashlib.sha256(b"ClipQR/2:receive:2026-12-24").hexdigest()
_CLIENT_SOURCE_FILES = (
    "controller.py",
    "diaglog.py",
    "pairing.py",
    "relay_crypto.py",
    "session.py",
    "transfer.py",
    "transport.py",
)


def desktop_client_hash() -> str:
    """Hash the desktop receive implementation shipped with this client.

    The value is public compatibility metadata, not authentication. Source
    distributions get a deterministic digest of the receive implementation;
    frozen builds without source files still get a stable build identity.
    """
    package = Path(__file__).resolve().parent
    digest = hashlib.sha256(b"ClipQR/2:desktop-receive:build\0")
    found_source = False
    for name in _CLIENT_SOURCE_FILES:
        try:
            content = (package / name).read_bytes()
        except OSError:
            continue
        found_source = True
        encoded_name = name.encode("ascii")
        digest.update(len(encoded_name).to_bytes(2, "big"))
        digest.update(encoded_name)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    if not found_source:
        digest.update(b"ClipQR Windows Receive protocol implementation v2")
    return digest.hexdigest()


class HelloError(ValueError):
    """Malformed or incompatible protocol-v2 feature hello or version."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise HelloError("duplicate JSON key")
        result[key] = value
    return result


def _strict_text(data: str) -> str:
    if not isinstance(data, str):
        raise TypeError("hello must be JSON text")
    try:
        size = len(data.encode("utf-8"))
    except UnicodeError as exc:
        raise HelloError("hello is not valid UTF-8 text") from exc
    if size > 4096:
        raise HelloError("hello is too large")
    return data


def parse_hello(data: str) -> Hello:
    """Parse and strictly validate one protocol-v2 hello message."""
    raw = _strict_text(data)
    try:
        value = json.loads(raw, object_pairs_hook=_unique_object)
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise HelloError("hello is not valid JSON") from exc
    if not isinstance(value, dict) or frozenset(value) != _HELLO_KEYS:
        raise HelloError("hello has unexpected fields")
    if value.get("op") != "hello" or type(value.get("proto")) is not int or value["proto"] != 2:
        raise HelloError("hello protocol mismatch")
    features = value.get("features")
    if (
        not isinstance(features, list)
        or not 1 <= len(features) <= _FEATURES_MAX
        or any(not isinstance(item, str) or item not in _ALLOWED_FEATURES for item in features)
        or len(set(features)) != len(features)
    ):
        raise HelloError("hello features are invalid")
    versions = value.get("versions")
    if not isinstance(versions, dict) or frozenset(versions) != _VERSION_KEYS:
        raise HelloError("hello versions are invalid")
    for key in _VERSION_KEYS:
        item = versions.get(key)
        if not isinstance(item, str) or not _HEX64_RE.fullmatch(item):
            raise HelloError(f"hello {key} version is invalid")
    return Hello(
        features=frozenset(features),
        protocol_version=versions["protocol"],
        client_version=versions["client"],
    )


@dataclass(frozen=True)
class Hello:
    """Validated, non-secret protocol-v2 compatibility announcement."""

    features: frozenset[str]
    protocol_version: str
    client_version: str

    def __post_init__(self) -> None:
        if not isinstance(self.features, frozenset):
            raise TypeError("features must be a frozenset")
        if (
            not self.features
            or not self.features <= _ALLOWED_FEATURES
            or not _REQUIRED_FEATURES <= self.features
        ):
            raise HelloError("hello must include direct and recovery features")
        for name, value in (
            ("protocol_version", self.protocol_version),
            ("client_version", self.client_version),
        ):
            if not isinstance(value, str) or not _HEX64_RE.fullmatch(value):
                raise HelloError(f"{name} must be 64 lowercase hex characters")

    def message(self) -> dict[str, Any]:
        return {
            "op": "hello",
            "proto": 2,
            "features": sorted(self.features),
            "versions": {
                "protocol": self.protocol_version,
                "client": self.client_version,
            },
        }

    def relay_negotiated(self, other: Hello) -> bool:
        if not isinstance(other, Hello):
            raise TypeError("other must be a Hello")
        return "relay" in self.features and "relay" in other.features


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _decode(value: str) -> bytes:
    if not isinstance(value, str) or not value or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("box must be unpadded base64url")
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (ValueError, base64.binascii.Error) as exc:
        raise ValueError("invalid base64url box") from exc
    if _encode(decoded) != value:
        raise ValueError("box is not canonical base64url")
    return decoded


@dataclass(frozen=True)
class Pairing:
    room: str
    secret: bytes = field(repr=False)
    protocol: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.room, str) or not _ROOM_RE.fullmatch(self.room):
            raise ValueError("room must be 32 lowercase hexadecimal characters")
        if not isinstance(self.secret, bytes) or len(self.secret) != 32:
            raise ValueError("secret must be exactly 32 bytes")
        if type(self.protocol) is not int or self.protocol not in _PROTOCOLS:
            raise ValueError("protocol must be 1 or 2")

    @classmethod
    def new(cls, protocol: int = 1) -> Pairing:
        return cls(secrets.token_hex(16), secrets.token_bytes(32), protocol)

    @property
    def _prefix(self) -> str:
        return f"ClipQR/{self.protocol}"

    def url(self, origin: str) -> str:
        if not isinstance(origin, str):
            raise TypeError("origin must be a string")
        parsed = urlsplit(origin)
        try:
            valid = (
                parsed.scheme == "https"
                and bool(parsed.netloc)
                and parsed.hostname is not None
                and parsed.username is None
                and parsed.password is None
                and not parsed.path
                and not parsed.query
                and not parsed.fragment
                and parsed.port != 0
                and origin == f"https://{parsed.netloc}"
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("origin must be a bare HTTPS origin")
        return f"{origin}/#v={self.protocol}&r={self.room}&k={_encode(self.secret)}"

    def seal(self, op: str, sdp: str) -> str:
        if op not in _OPS:
            raise ValueError("op must be 'offer' or 'answer'")
        if not isinstance(sdp, str):
            raise TypeError("SDP must be text")
        plaintext = sdp.encode("utf-8")
        if len(plaintext) > _SDP_MAX_BYTES:
            raise ValueError("SDP exceeds 48000 UTF-8 bytes")
        iv = secrets.token_bytes(12)
        aad = f"{self._prefix}:{self.room}:{op}".encode()
        return _encode(iv + AESGCM(self.secret).encrypt(iv, plaintext, aad))

    def open(self, op: str, box: str) -> str:
        if op not in _OPS:
            raise ValueError("op must be 'offer' or 'answer'")
        payload = _decode(box)
        if len(payload) < 12 + 16:
            raise ValueError("box is too short")
        iv, ciphertext = payload[:12], payload[12:]
        aad = f"{self._prefix}:{self.room}:{op}".encode()
        plaintext = AESGCM(self.secret).decrypt(iv, ciphertext, aad)
        if len(plaintext) > _SDP_MAX_BYTES:
            raise ValueError("SDP exceeds 48000 UTF-8 bytes")
        return plaintext.decode("utf-8")

    def code(self, offer_box: str, answer_box: str) -> str:
        material = f"{self._prefix}:{self.room}:{offer_box}:{answer_box}".encode()
        value = int.from_bytes(hashlib.sha256(material).digest()[:4], "big") % 1_000_000
        return f"{value:06d}"
