"""Tests for DPAPI TrustStore, P-256 verification, and per-transfer Accept/Decline."""

from __future__ import annotations

import base64
import secrets
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from clipqr_receive.transfer import Transfer
from clipqr_receive.trust import TrustedDevice, TrustStore, verify_p256_signature


def _make_p256_keypair():
    priv = ec.generate_private_key(ec.SECP256R1())
    spki = priv.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return priv, base64.b64encode(spki).decode("ascii")


def _sign_p1363(priv, message: bytes) -> str:
    der = priv.sign(message, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return base64.b64encode(raw).decode("ascii")


class TrustCryptoTests(unittest.TestCase):
    def test_verify_p256_signature_accepts_valid_and_rejects_tampered(self) -> None:
        priv, spki_b64 = _make_p256_keypair()
        msg = b"ClipQR/2:trust-auth:deadbeef:nonce123"
        sig_b64 = _sign_p1363(priv, msg)
        self.assertTrue(verify_p256_signature(spki_b64, msg, sig_b64))
        self.assertFalse(verify_p256_signature(spki_b64, msg + b"x", sig_b64))
        self.assertFalse(verify_p256_signature(spki_b64, msg, "AAAA"))

    @unittest.skipUnless(sys.platform == "win32", "DPAPI is Windows-only")
    def test_trust_store_round_trip_and_remove(self) -> None:
        _, spki_b64 = _make_p256_keypair()
        dev = TrustedDevice(
            device_id=secrets.token_hex(16),
            label="Phone",
            room=secrets.token_hex(16),
            secret=secrets.token_bytes(32),
            pubkey_spki_b64=spki_b64,
        )
        with tempfile.TemporaryDirectory() as td:
            store = TrustStore(Path(td) / "trusted.json")
            self.assertIsNone(store.get_primary())
            store.save(dev)
            loaded = store.get_primary()
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded.device_id, dev.device_id)
            self.assertEqual(loaded.room, dev.room)
            self.assertEqual(loaded.secret, dev.secret)
            self.assertEqual(loaded.pubkey_spki_b64, dev.pubkey_spki_b64)
            self.assertNotIn(
                base64.b64encode(dev.secret).decode("ascii"),
                store.path.read_text(encoding="utf-8"),
            )
            self.assertTrue(store.remove(dev.device_id))
            self.assertIsNone(store.get_primary())

    @unittest.skipUnless(sys.platform == "win32", "DPAPI is Windows-only")
    def test_trust_store_refuses_silent_overwrite_on_corrupt_json(self) -> None:
        _, spki_b64 = _make_p256_keypair()
        dev = TrustedDevice(
            device_id=secrets.token_hex(16),
            label="Phone",
            room=secrets.token_hex(16),
            secret=secrets.token_bytes(32),
            pubkey_spki_b64=spki_b64,
        )
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "trusted.json"
            path.write_text("{corrupt", encoding="utf-8")
            store = TrustStore(path)
            self.assertEqual(store.list_devices(), [])
            with self.assertRaises(ValueError):
                store.save(dev)
            with self.assertRaises(ValueError):
                store.remove(dev.device_id)
            self.assertEqual(path.read_text(encoding="utf-8"), "{corrupt")

    @unittest.skipUnless(sys.platform == "win32", "DPAPI is Windows-only")
    def test_trust_store_concurrent_saves_preserve_all_devices(self) -> None:
        import threading

        _, spki_b64 = _make_p256_keypair()
        devices = [
            TrustedDevice(
                device_id=secrets.token_hex(16),
                label=f"Phone {i}",
                room=secrets.token_hex(16),
                secret=secrets.token_bytes(32),
                pubkey_spki_b64=spki_b64,
            )
            for i in range(6)
        ]
        errors: list[Exception] = []
        with tempfile.TemporaryDirectory() as td:
            store = TrustStore(Path(td) / "trusted.json")

            def worker(dev: TrustedDevice) -> None:
                try:
                    store.save(dev)
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(d,)) for d in devices]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)
            self.assertEqual(errors, [])
            saved_ids = {d.device_id for d in store.list_devices()}
            self.assertEqual(saved_ids, {d.device_id for d in devices})

    def test_gui_handles_trusted_save_failed_without_crashing(self) -> None:
        from clipqr_gui import ClipQRWidget

        fake = type(
            "FakeApp",
            (),
            {
                "_status_text": "",
                "_status": None,
                "_receive_generation": 0,
                "_closed": False,
                "_receive_view": "connected",
            },
        )()
        fake._set_status = lambda text: ClipQRWidget._set_status(fake, text)
        msg = "Could not remember phone: trusted_devices.json is corrupted."
        fake._display_receive_view = lambda: None
        ClipQRWidget._receive_event(fake, 0, "trusted_save_failed", {"message": msg})
        self.assertEqual(fake._status_text, msg)
        self.assertEqual(fake._receive_notice, msg)

    @unittest.skipUnless(sys.platform == "win32", "DPAPI is Windows-only")
    def test_forget_trusted_phone_clears_corrupt_store_and_allows_save(self) -> None:
        _, spki_b64 = _make_p256_keypair()
        dev = TrustedDevice(
            device_id=secrets.token_hex(16),
            label="Phone",
            room=secrets.token_hex(16),
            secret=secrets.token_bytes(32),
            pubkey_spki_b64=spki_b64,
        )
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "trusted.json"
            path.write_text("{corrupt", encoding="utf-8")
            store = TrustStore(path)
            store.clear()
            self.assertFalse(path.exists())
            store.save(dev)
            loaded = store.get_primary()
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded.device_id, dev.device_id)


class TransferApprovalTests(unittest.TestCase):
    def test_text_requires_accept_or_decline(self) -> None:
        events: list[tuple[str, dict]] = []
        sent: list[dict] = []
        tr = Transfer(
            Mock(),
            lambda fn: fn(),
            lambda ev, data: events.append((ev, data)),
            sent.append,
            require_approval=True,
        )
        tid = "a" * 32
        tr.handle(f'{{"op":"text","id":"{tid}","text":"https://example.com/hello"}}')
        self.assertTrue(tr.active)
        self.assertEqual(events[0][0], "transfer_request")
        self.assertEqual(events[0][1]["kind"], "link")
        self.assertEqual(events[0][1]["host"], "example.com")
        self.assertEqual(sent, [])

        self.assertTrue(tr.accept_pending())
        self.assertFalse(tr.active)
        self.assertEqual(events[-1][0], "item")
        self.assertEqual(sent, [{"op": "saved", "id": tid}])

    def test_text_decline_sends_error(self) -> None:
        events: list[tuple[str, dict]] = []
        sent: list[dict] = []
        tr = Transfer(
            Mock(),
            lambda fn: fn(),
            lambda ev, data: events.append((ev, data)),
            sent.append,
            require_approval=True,
        )
        tid = "b" * 32
        tr.handle(f'{{"op":"text","id":"{tid}","text":"secret note"}}')
        self.assertTrue(tr.decline_pending())
        self.assertFalse(tr.active)
        self.assertEqual(sent, [{"op": "error", "id": tid, "message": "Declined on your PC."}])
        self.assertEqual(events[-1][0], "idle")

    def test_batch_accept_opens_stage_and_decline_rejects(self) -> None:
        events: list[tuple[str, dict]] = []
        sent: list[dict] = []
        store = Mock()
        store.begin.return_value = Mock()
        tr = Transfer(
            store,
            lambda fn: fn(),
            lambda ev, data: events.append((ev, data)),
            sent.append,
            require_approval=True,
        )
        bid, fid = "c" * 32, "d" * 32
        tr.handle(
            f'{{"op":"batch","id":"{bid}","files":[{{"id":"{fid}","name":"note.txt","size":12}}]}}'
        )
        self.assertTrue(tr.active)
        store.begin.assert_not_called()
        self.assertEqual(events[0][0], "transfer_request")
        self.assertEqual(events[0][1]["kind"], "batch")
        self.assertTrue(tr.accept_pending())
        store.begin.assert_called_once_with("note.txt", 12)
        self.assertEqual(sent, [{"op": "accept", "id": fid, "offset": 0}])


if __name__ == "__main__":
    unittest.main()
