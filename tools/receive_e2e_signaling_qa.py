"""Optional TLS-loopback protocol-v2 signaling/relay QA.

Run with the Windows and signaling requirements installed, or with
``uv run --isolated --no-project --python 3.12 --with-requirements requirements-windows.txt
--with-requirements signaling/requirements.txt python -B tools/receive_e2e_signaling_qa.py``.
The suite is outside root discovery so signaling remains an isolated dependency.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import ipaddress
import json
import secrets
import socket
import ssl
import sys
import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosedError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from signaling.server import create_app

MOBILE = ROOT / "mobile"
ROOM = "1234567890abcdef1234567890abcdef"
PROTOCOL_HASH = hashlib.sha256(b"synthetic protocol version").hexdigest()
CLIENT_HASH = hashlib.sha256(b"synthetic client version").hexdigest()
FEATURES = ["direct", "recovery", "relay"]


def _certificate(folder: Path) -> tuple[Path, Path]:
    key_path, cert_path = folder / "key.pem", folder / "cert.pem"
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName([
                x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                x509.DNSName("localhost"),
            ]),
            critical=False,
        )
        .sign(private_key, hashes.SHA256())
    )
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    return cert_path, key_path


def _challenge() -> str:
    return secrets.token_hex(32)


class ReceiveV2SignalingE2ETests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="clipqr-v2-e2e-")
        cert, key = _certificate(Path(self.temp.name))
        self.server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.server_ssl.load_cert_chain(cert, key)
        self.client_ssl = ssl.create_default_context(cafile=str(cert))
        self.port = self._free_port()
        self.runner: web.AppRunner | None = None
        await self._start_server()

    async def asyncTearDown(self):
        if self.runner is not None:
            await self.runner.cleanup()
        self.temp.cleanup()

    @staticmethod
    def _free_port() -> int:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    async def _start_server(self):
        origin = f"https://127.0.0.1:{self.port}"
        self.runner = web.AppRunner(create_app(origin, MOBILE), access_log=None)
        await self.runner.setup()
        self.site = web.TCPSite(
            self.runner, "127.0.0.1", self.port, ssl_context=self.server_ssl
        )
        await self.site.start()

    async def _connect(self, path: str):
        return await connect(
            f"wss://127.0.0.1:{self.port}{path}",
            ssl=self.client_ssl,
            proxy=None,
            open_timeout=3,
            close_timeout=1,
        )

    @staticmethod
    async def _json(ws) -> dict:
        value = json.loads(await ws.recv())
        if not isinstance(value, dict):
            raise TypeError(f"expected JSON object, got {value!r}")
        return value

    @staticmethod
    def _hello() -> dict:
        return {
            "op": "hello",
            "proto": 2,
            "features": FEATURES,
            "versions": {"protocol": PROTOCOL_HASH, "client": CLIENT_HASH},
        }

    async def test_v2_pair_stays_open_through_approval_and_rejects_version_mismatch(self):
        creator = await self._connect("/pair")
        joiner = None
        try:
            await creator.send(json.dumps({"op": "create", "room": ROOM, "proto": 2}))
            self.assertEqual(await self._json(creator), {"op": "ready", "proto": 2})

            joiner = await self._connect("/pair")
            await joiner.send(json.dumps({"op": "join", "room": ROOM, "proto": 2}))
            self.assertEqual(await self._json(joiner), {"op": "ready", "proto": 2})
            self.assertEqual(await self._json(joiner), {"op": "peer", "proto": 2})
            self.assertEqual(await self._json(creator), {"op": "peer", "proto": 2})

            await creator.send(json.dumps(self._hello()))
            await joiner.send(json.dumps(self._hello()))
            self.assertEqual(await self._json(creator), self._hello())
            self.assertEqual(await self._json(joiner), self._hello())

            offer = "AQID"
            answer = "BAUG"
            await creator.send(json.dumps({"op": "offer", "box": offer, "proto": 2}))
            self.assertEqual(
                await self._json(joiner),
                {"op": "offer", "box": offer, "proto": 2},
            )
            await joiner.send(json.dumps({"op": "answer", "box": answer, "proto": 2}))
            self.assertEqual(
                await self._json(creator),
                {"op": "answer", "box": answer, "proto": 2},
            )

            # SDP exchange is not approval: the creator's signaling socket must
            # remain usable while the desktop presents its comparison code.
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(creator.recv(), timeout=0.1)
            self.assertEqual(creator.state.name, "OPEN")
            await creator.send(json.dumps({"op": "approved", "proto": 2}))
            self.assertEqual(
                await self._json(joiner), {"op": "approved", "proto": 2}
            )
            await asyncio.wait_for(creator.wait_closed(), timeout=2)
            await asyncio.wait_for(joiner.wait_closed(), timeout=2)
        finally:
            await creator.close()
            if joiner is not None:
                await joiner.close()

        # A v1 client cannot join a v2 room, even though both use /pair.
        creator = await self._connect("/pair")
        joiner = None
        mismatch_room = "abcdef0123456789abcdef0123456789"
        try:
            await creator.send(json.dumps({
                "op": "create", "room": mismatch_room, "proto": 2,
            }))
            await self._json(creator)
            joiner = await self._connect("/pair")
            await joiner.send(json.dumps({"op": "join", "room": mismatch_room}))
            with self.assertRaises(ConnectionClosedError) as closed:
                await asyncio.wait_for(joiner.recv(), timeout=2)
            self.assertEqual(closed.exception.rcvd.code, 1008)
        finally:
            await creator.close()
            if joiner is not None:
                await joiner.close()

    async def test_relay_is_binary_only_closes_both_and_accepts_fresh_rebind(self):
        first_pc = await self._connect("/relay")
        first_phone = None
        next_pc = next_phone = None
        room = "fedcba0987654321fedcba0987654321"
        first_pc_challenge = _challenge()
        first_phone_challenge = _challenge()
        second_pc_challenge = _challenge()
        second_phone_challenge = _challenge()
        self.assertEqual(len({
            first_pc_challenge, first_phone_challenge,
            second_pc_challenge, second_phone_challenge,
        }), 4)
        try:
            await first_pc.send(json.dumps({
                "op": "relay_bind", "proto": 2, "room": room, "side": "pc",
                "challenge": first_pc_challenge,
            }))
            first_phone = await self._connect("/relay")
            await first_phone.send(json.dumps({
                "op": "relay_bind", "proto": 2, "room": room, "side": "phone",
                "challenge": first_phone_challenge,
            }))
            pc_ready = await self._json(first_pc)
            phone_ready = await self._json(first_phone)
            self.assertEqual(pc_ready["op"], "relay_ready")
            self.assertEqual(phone_ready["op"], "relay_ready")
            self.assertEqual(pc_ready["challenge"], first_phone_challenge)
            self.assertEqual(phone_ready["challenge"], first_pc_challenge)

            frame = bytes(range(36))
            await first_pc.send(frame)
            self.assertEqual(await first_phone.recv(), frame)
            # Any text frame after relay_ready violates the binary-only relay.
            await first_phone.send('{"op":"not-a-frame"}')
            await asyncio.wait_for(first_pc.wait_closed(), timeout=2)
            await asyncio.wait_for(first_phone.wait_closed(), timeout=2)

            next_pc = await self._connect("/relay")
            await next_pc.send(json.dumps({
                "op": "relay_bind", "proto": 2, "room": room, "side": "pc",
                "challenge": second_pc_challenge,
            }))
            next_phone = await self._connect("/relay")
            await next_phone.send(json.dumps({
                "op": "relay_bind", "proto": 2, "room": room, "side": "phone",
                "challenge": second_phone_challenge,
            }))
            pc_ready = await self._json(next_pc)
            phone_ready = await self._json(next_phone)
            self.assertEqual(pc_ready["challenge"], second_phone_challenge)
            self.assertEqual(phone_ready["challenge"], second_pc_challenge)
            self.assertNotEqual(pc_ready["challenge"], first_phone_challenge)
            self.assertNotEqual(phone_ready["challenge"], first_pc_challenge)

            # A drop is shared: the remaining endpoint cannot stay bound.
            await next_phone.close()
            await asyncio.wait_for(next_pc.wait_closed(), timeout=2)
        finally:
            for ws in (first_pc, first_phone, next_pc, next_phone):
                if ws is not None:
                    await ws.close()

    async def test_relay_server_restart_discards_old_bind_and_allows_new_session(self):
        room = "0123456789abcdef0123456789abcdef"
        before_pc_challenge = _challenge()
        before_phone_challenge = _challenge()
        after_pc_challenge = _challenge()
        after_phone_challenge = _challenge()
        pc = await self._connect("/relay")
        phone = None
        restarted_pc = restarted_phone = None
        try:
            await pc.send(json.dumps({
                "op": "relay_bind", "proto": 2, "room": room, "side": "pc",
                "challenge": before_pc_challenge,
            }))
            phone = await self._connect("/relay")
            await phone.send(json.dumps({
                "op": "relay_bind", "proto": 2, "room": room, "side": "phone",
                "challenge": before_phone_challenge,
            }))
            await self._json(pc)
            await self._json(phone)

            await self.runner.cleanup()
            self.runner = None
            await asyncio.wait_for(pc.wait_closed(), timeout=3)
            await asyncio.wait_for(phone.wait_closed(), timeout=3)

            await self._start_server()
            restarted_pc = await self._connect("/relay")
            await restarted_pc.send(json.dumps({
                "op": "relay_bind", "proto": 2, "room": room, "side": "pc",
                "challenge": after_pc_challenge,
            }))
            restarted_phone = await self._connect("/relay")
            await restarted_phone.send(json.dumps({
                "op": "relay_bind", "proto": 2, "room": room, "side": "phone",
                "challenge": after_phone_challenge,
            }))
            pc_ready = await self._json(restarted_pc)
            phone_ready = await self._json(restarted_phone)
            self.assertEqual(pc_ready["challenge"], after_phone_challenge)
            self.assertEqual(phone_ready["challenge"], after_pc_challenge)
            self.assertNotEqual(pc_ready["challenge"], before_phone_challenge)
            self.assertNotEqual(phone_ready["challenge"], before_pc_challenge)
        finally:
            for ws in (pc, phone, restarted_pc, restarted_phone):
                if ws is not None:
                    await ws.close()


if __name__ == "__main__":
    unittest.main()
