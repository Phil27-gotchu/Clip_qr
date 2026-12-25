"""Focused tests for the ClipQR receive pairing wire primitives."""

import base64
import hashlib
import shutil
import subprocess
import unittest

from cryptography.exceptions import InvalidTag

from clipqr_receive.pairing import Pairing


class PairingTests(unittest.TestCase):
    def setUp(self):
        self.pairing = Pairing("0123456789abcdef0123456789abcdef", bytes(range(32)))

    def test_url_has_secret_only_in_fragment_and_round_trips(self):
        url = self.pairing.url("https://clip.example:8443")
        self.assertEqual(
            url,
            "https://clip.example:8443/#v=1&r=0123456789abcdef0123456789abcdef&k="
            + base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode(),
        )
        self.assertNotIn("k=", url.split("/", 3)[2])

    def test_seal_open_round_trip_and_fresh_iv(self):
        one = self.pairing.seal("offer", "v=0\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel")
        two = self.pairing.seal("offer", "v=0\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel")
        self.assertNotEqual(one, two)
        self.assertEqual(self.pairing.open("offer", one), "v=0\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel")

    def test_rejects_tampering_wrong_operation_and_wrong_pairing(self):
        box = self.pairing.seal("offer", "sdp")
        payload = bytearray(base64.urlsafe_b64decode(box + "=="))
        payload[-1] ^= 1
        tampered = base64.urlsafe_b64encode(payload).rstrip(b"=").decode()
        for operation, value in (("offer", tampered), ("answer", box)):
            with self.subTest(operation=operation), self.assertRaises((ValueError, InvalidTag)):
                self.pairing.open(operation, value)
        with self.assertRaises((ValueError, InvalidTag)):
            Pairing("fedcba9876543210fedcba9876543210", bytes(range(32))).open("offer", box)

    def test_enforces_sdp_utf8_byte_limit(self):
        with self.assertRaises(ValueError):
            self.pairing.seal("offer", "é" * 24_001)
        with self.assertRaises(ValueError):
            self.pairing.open("offer", self.pairing.seal("offer", "x" * 48_000) + "=")

    def test_rejects_noncanonical_boxes_and_invalid_inputs(self):
        for box in ("", "a", "ab=", "!!!!", "A" * 27):
            with self.subTest(box=box), self.assertRaises(ValueError):
                self.pairing.open("offer", box)
        for origin in ("http://clip.example", "https://clip.example/path", "https://user@clip.example"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                self.pairing.url(origin)

    def test_comparison_code_matches_protocol_hash(self):
        offer, answer = self.pairing.seal("offer", "offer sdp"), self.pairing.seal("answer", "answer sdp")
        material = f"ClipQR/1:{self.pairing.room}:{offer}:{answer}".encode()
        expected = f"{int.from_bytes(hashlib.sha256(material).digest()[:4], 'big') % 1_000_000:06d}"
        self.assertEqual(self.pairing.code(offer, answer), expected)

    @unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
    def test_webcrypto_interoperability(self):
        box = self.pairing.seal("offer", "v=0\r\nfingerprint")
        script = """
const { webcrypto } = require('node:crypto');
(async () => {
 const [secret, room, box] = process.argv.slice(1);
 const bytes = Buffer.from(box.replace(/-/g,'+').replace(/_/g,'/'), 'base64');
 const key = await webcrypto.subtle.importKey('raw', Buffer.from(secret,'hex'), 'AES-GCM', false, ['decrypt']);
 const plain = await webcrypto.subtle.decrypt({name:'AES-GCM',iv:bytes.subarray(0,12),additionalData:Buffer.from(`ClipQR/1:${room}:offer`),tagLength:128},key,bytes.subarray(12));
 process.stdout.write(Buffer.from(plain).toString('utf8'));
})().catch(e => { console.error(e); process.exit(1); });
"""
        result = subprocess.run(
            ["node", "-e", script, self.pairing.secret.hex(), self.pairing.room, box],
            capture_output=True, check=True, timeout=10,
        )
        self.assertEqual(result.stdout.decode(), "v=0\r\nfingerprint")


if __name__ == "__main__":
    unittest.main()
