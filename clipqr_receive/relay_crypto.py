"""End-to-end encrypted relay framing for ClipQR receive protocol v2.

The self-hosted relay forwards opaque frames between the paired PC and phone.
Each direction has an independent HKDF-SHA256 key bound to the session
transcript. Frames are strict, ordered AES-256-GCM records and the relay never
holds a key. This module is pure: no network, storage, threading, or logging.
"""

from __future__ import annotations

import hashlib
import re
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

__all__ = [
    "DIRECTIONS",
    "MAX_FRAMES_PER_DIRECTION",
    "MAX_FRAME_BYTES",
    "MAX_PLAINTEXT_BYTES",
    "PC_TO_PHONE",
    "PHONE_TO_PC",
    "RelayCipher",
    "RelayCipherError",
]

PC_TO_PHONE = "pc_to_phone"
PHONE_TO_PC = "phone_to_pc"
DIRECTIONS = frozenset((PC_TO_PHONE, PHONE_TO_PC))
_OPPOSITE = {PC_TO_PHONE: PHONE_TO_PC, PHONE_TO_PC: PC_TO_PHONE}

_ROOM_RE = re.compile(r"[0-9a-f]{32}\Z")
_CHALLENGE_RE = re.compile(r"[0-9a-f]{64}\Z")
_SEQ_BYTES = 8
_NONCE_BYTES = 12
_TAG_BYTES = 16
_OVERHEAD_BYTES = _SEQ_BYTES + _NONCE_BYTES + _TAG_BYTES
_MAX_BOX_BYTES = 65_536
_NONCE_ATTEMPTS = 16

MAX_PLAINTEXT_BYTES = 81_920
MAX_FRAME_BYTES = _OVERHEAD_BYTES + MAX_PLAINTEXT_BYTES
# Random 96-bit nonces are bounded below the birthday limit; at 65,536 frames
# the collision probability is about 2^-65 and the tracking set stays small.
MAX_FRAMES_PER_DIRECTION = 65_536


class RelayCipherError(ValueError):
    """Malformed, out-of-order, exhausted, or unauthenticated relay frame."""


def _length_prefixed(value: bytes) -> bytes:
    if len(value) > _MAX_BOX_BYTES:
        raise ValueError("relay context value is too large")
    return len(value).to_bytes(4, "big") + value


def _text_bytes(name: str, value: str) -> bytes:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    if not value:
        raise ValueError(f"{name} must not be empty")
    encoded = value.encode("utf-8")
    if len(encoded) > _MAX_BOX_BYTES:
        raise ValueError(f"{name} exceeds {_MAX_BOX_BYTES} UTF-8 bytes")
    return encoded


class RelayCipher:
    """Seal/open one direction of a strict ordered relay frame stream.

    ``send_direction`` is the direction this endpoint sends. Received frames
    must use the opposite direction key.
    """

    def __init__(
        self,
        secret: bytes,
        room: str,
        offer_box: str,
        answer_box: str,
        send_direction: str,
        *,
        pc_challenge: str | None = None,
        phone_challenge: str | None = None,
    ) -> None:
        if not isinstance(secret, (bytes, bytearray, memoryview)):
            raise TypeError("secret must be bytes-like")
        raw_secret = bytes(secret)
        if len(raw_secret) != 32:
            raise ValueError("secret must be exactly 32 bytes")
        if not isinstance(room, str) or not _ROOM_RE.fullmatch(room):
            raise ValueError("room must be 32 lowercase hexadecimal characters")
        if not isinstance(send_direction, str) or send_direction not in DIRECTIONS:
            raise ValueError(f"send_direction must be one of {sorted(DIRECTIONS)}")
        room_bytes = room.encode("ascii")
        offer_bytes = _text_bytes("offer_box", offer_box)
        answer_bytes = _text_bytes("answer_box", answer_box)
        if (pc_challenge is None) != (phone_challenge is None):
            raise ValueError("both relay challenges must be provided together")
        challenge_bytes: tuple[bytes, bytes] | None = None
        if pc_challenge is not None and phone_challenge is not None:
            if not _CHALLENGE_RE.fullmatch(pc_challenge) or not _CHALLENGE_RE.fullmatch(
                phone_challenge
            ):
                raise ValueError("relay challenges must be 32-byte lowercase hex")
            challenge_bytes = (
                pc_challenge.encode("ascii"),
                phone_challenge.encode("ascii"),
            )

        transcript = (
            b"ClipQR/2:relay:transcript:"
            + _length_prefixed(room_bytes)
            + _length_prefixed(offer_bytes)
            + _length_prefixed(answer_bytes)
        )
        if challenge_bytes is not None:
            transcript += b"".join(_length_prefixed(value) for value in challenge_bytes)
        salt = hashlib.sha256(transcript).digest()
        self._room_bytes = room_bytes
        self.send_direction = send_direction
        self.receive_direction = _OPPOSITE[send_direction]
        self._send_aead = AESGCM(self._derive(raw_secret, salt, send_direction))
        self._recv_aead = AESGCM(self._derive(raw_secret, salt, self.receive_direction))
        self._send_seq = 0
        self._recv_seq = 0
        self._send_nonces: set[bytes] = set()
        self._recv_nonces: set[bytes] = set()

    @staticmethod
    def _derive(secret: bytes, salt: bytes, direction: str) -> bytes:
        info = b"ClipQR/2:relay:key:" + direction.encode("ascii")
        return HKDF(
            algorithm=hashes.SHA256(), length=32, salt=salt, info=info
        ).derive(secret)

    def _aad(self, direction: str, seq: int) -> bytes:
        return (
            b"ClipQR/2:relay:frame:"
            + self._room_bytes
            + b":"
            + direction.encode("ascii")
            + b":"
            + seq.to_bytes(_SEQ_BYTES, "big")
        )

    @property
    def send_sequence(self) -> int:
        return self._send_seq

    @property
    def receive_sequence(self) -> int:
        return self._recv_seq

    def __repr__(self) -> str:
        return (
            f"RelayCipher(send_direction={self.send_direction!r}, "
            f"send_sequence={self._send_seq}, receive_sequence={self._recv_seq})"
        )

    def seal(self, plaintext: bytes | str) -> bytes:
        """Encrypt one frame; str input is UTF-8. Returns seq||nonce||ct||tag."""
        if isinstance(plaintext, str):
            data = plaintext.encode("utf-8")
        elif isinstance(plaintext, (bytes, bytearray, memoryview)):
            data = bytes(plaintext)
        else:
            raise TypeError("plaintext must be bytes-like or str")
        if len(data) > MAX_PLAINTEXT_BYTES:
            raise RelayCipherError(
                f"plaintext exceeds {MAX_PLAINTEXT_BYTES} UTF-8 bytes"
            )
        if self._send_seq >= MAX_FRAMES_PER_DIRECTION:
            raise RelayCipherError("relay send key frame limit exhausted")
        seq = self._send_seq
        seq_bytes = seq.to_bytes(_SEQ_BYTES, "big")
        nonce = b""
        for _ in range(_NONCE_ATTEMPTS):
            candidate = secrets.token_bytes(_NONCE_BYTES)
            if candidate not in self._send_nonces:
                nonce = candidate
                break
        if not nonce:
            raise RelayCipherError("could not generate a unique relay nonce")
        ciphertext = self._send_aead.encrypt(
            nonce, data, self._aad(self.send_direction, seq)
        )
        self._send_nonces.add(nonce)
        self._send_seq = seq + 1
        return seq_bytes + nonce + ciphertext

    def open(self, frame: bytes | bytearray | memoryview) -> bytes:
        """Authenticate and decrypt exactly the next frame, returning bytes."""
        if not isinstance(frame, (bytes, bytearray, memoryview)):
            raise TypeError("relay frame must be bytes-like")
        raw = bytes(frame)
        if len(raw) < _OVERHEAD_BYTES or len(raw) > MAX_FRAME_BYTES:
            raise RelayCipherError("invalid relay frame length")
        if self._recv_seq >= MAX_FRAMES_PER_DIRECTION:
            raise RelayCipherError("relay receive key frame limit exhausted")
        seq = int.from_bytes(raw[:_SEQ_BYTES], "big")
        if seq != self._recv_seq:
            raise RelayCipherError("unexpected relay sequence")
        nonce = raw[_SEQ_BYTES : _SEQ_BYTES + _NONCE_BYTES]
        if nonce in self._recv_nonces:
            raise RelayCipherError("duplicate relay nonce")
        try:
            plaintext = self._recv_aead.decrypt(
                nonce,
                raw[_SEQ_BYTES + _NONCE_BYTES :],
                self._aad(self.receive_direction, seq),
            )
        except InvalidTag:
            raise RelayCipherError("relay frame authentication failed") from None
        if len(plaintext) > MAX_PLAINTEXT_BYTES:
            raise RelayCipherError("relay plaintext exceeds limit")
        self._recv_nonces.add(nonce)
        self._recv_seq = seq + 1
        return plaintext
