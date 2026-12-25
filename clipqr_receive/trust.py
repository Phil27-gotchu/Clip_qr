"""Windows DPAPI-protected trusted device store and ECDSA P-256 verification."""

from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import sys
import tempfile
import threading
from ctypes import wintypes
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.serialization import load_der_public_key

_HEX32_RE = re.compile(r"[0-9a-f]{32}\Z")
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi_protect(data: bytes) -> bytes:
    if sys.platform != "win32":
        raise OSError("Windows DPAPI is only available on Windows.")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    in_buf = ctypes.create_string_buffer(data, len(data))
    in_blob = _DATA_BLOB(len(data), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "ClipQR Trusted Device",
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "DPAPI CryptProtectData failed.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


def _dpapi_unprotect(blob: bytes) -> bytes:
    if sys.platform != "win32":
        raise OSError("Windows DPAPI is only available on Windows.")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    in_buf = ctypes.create_string_buffer(blob, len(blob))
    in_blob = _DATA_BLOB(len(blob), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "DPAPI CryptUnprotectData failed.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


def verify_p256_signature(
    pubkey_spki_b64: str,
    message: bytes,
    signature_b64: str,
) -> bool:
    """Verify a WebCrypto ECDSA P-256 SHA-256 signature (IEEE P1363 64-byte raw)."""
    if not isinstance(pubkey_spki_b64, str) or not isinstance(signature_b64, str):
        return False
    try:
        spki = base64.b64decode(pubkey_spki_b64, validate=True)
        raw_sig = base64.b64decode(signature_b64, validate=True)
        if len(raw_sig) != 64:
            return False
        pub = load_der_public_key(spki)
        if not isinstance(pub, ec.EllipticCurvePublicKey) or not isinstance(
            pub.curve, ec.SECP256R1
        ):
            return False
        r = int.from_bytes(raw_sig[:32], "big")
        s = int.from_bytes(raw_sig[32:], "big")
        der_sig = encode_dss_signature(r, s)
        pub.verify(der_sig, message, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


@dataclass(frozen=True)
class TrustedDevice:
    """A remembered phone paired via explicit user consent."""

    device_id: str
    label: str
    room: str
    secret: bytes
    pubkey_spki_b64: str
    created_at: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.device_id, str) or not _HEX32_RE.fullmatch(self.device_id):
            raise ValueError("device_id must be 32 lowercase hex chars")
        if not isinstance(self.room, str) or not _HEX32_RE.fullmatch(self.room):
            raise ValueError("room must be 32 lowercase hex chars")
        if not isinstance(self.secret, bytes) or len(self.secret) != 32:
            raise ValueError("secret must be 32 bytes")
        if not isinstance(self.pubkey_spki_b64, str) or not self.pubkey_spki_b64:
            raise ValueError("pubkey_spki_b64 is required")


def _default_trust_path() -> Path:
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return Path(local) / "ClipQR" / "trusted_devices.json"
    return Path.home() / "AppData" / "Local" / "ClipQR" / "trusted_devices.json"


class TrustStore:
    """Persist trusted phone records with DPAPI-encrypted pairing secrets."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path if path is not None else _default_trust_path()
        self._lock = threading.RLock()

    def _read_raw(self, *, strict: bool = False) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            if strict:
                raise ValueError("Trusted device store is corrupted.") from exc
            return []
        items = data.get("devices") if isinstance(data, dict) else None
        if not isinstance(items, list):
            if strict:
                raise ValueError("Trusted device store is corrupted.")
            return []
        return items

    def _write_raw(self, items: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"version": 1, "devices": items}, indent=2)
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f"{self.path.stem}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = tmp.name
                tmp.write(payload)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_path, self.path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def list_devices(self) -> list[TrustedDevice]:
        with self._lock:
            raw = self._read_raw(strict=False)
        devices: list[TrustedDevice] = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            try:
                blob = base64.b64decode(str(entry["secret_dpapi"]), validate=True)
                secret = _dpapi_unprotect(blob)
                devices.append(
                    TrustedDevice(
                        device_id=str(entry["device_id"]),
                        label=str(entry.get("label") or "Trusted phone"),
                        room=str(entry["room"]),
                        secret=secret,
                        pubkey_spki_b64=str(entry["pubkey_spki_b64"]),
                        created_at=str(entry.get("created_at") or ""),
                    )
                )
            except (KeyError, OSError, ValueError, TypeError):
                continue
        return devices

    def get_primary(self) -> TrustedDevice | None:
        devices = self.list_devices()
        return devices[0] if devices else None

    def get(self, device_id: str) -> TrustedDevice | None:
        for device in self.list_devices():
            if device.device_id == device_id:
                return device
        return None

    def save(self, device: TrustedDevice) -> None:
        with self._lock:
            encrypted = _dpapi_protect(device.secret)
            created = device.created_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            record = {
                "device_id": device.device_id,
                "label": device.label[:64] or "Trusted phone",
                "room": device.room,
                "secret_dpapi": base64.b64encode(encrypted).decode("ascii"),
                "pubkey_spki_b64": device.pubkey_spki_b64,
                "created_at": created,
            }
            existing = [
                entry
                for entry in self._read_raw(strict=True)
                if isinstance(entry, dict) and entry.get("device_id") != device.device_id
            ]
            existing.insert(0, record)
            self._write_raw(existing)

    def remove(self, device_id: str) -> bool:
        with self._lock:
            raw = self._read_raw(strict=True)
            kept = [
                entry
                for entry in raw
                if not (isinstance(entry, dict) and entry.get("device_id") == device_id)
            ]
            if len(kept) == len(raw):
                return False
            self._write_raw(kept)
            return True

    def clear(self) -> None:
        with self._lock:
            if self.path.exists():
                self.path.unlink(missing_ok=True)
