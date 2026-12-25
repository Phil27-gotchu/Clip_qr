"""Local synthetic-client tests for the ephemeral signaling service."""

import asyncio
import hashlib
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import ClientSession, WSMsgType
from aiohttp.client_exceptions import WSServerHandshakeError
from aiohttp.test_utils import TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server

ROOM = "0123456789abcdef0123456789abcdef"
ORIGIN = "https://clip.example"
BOX = "AAECAwQFBgcICQoLDA0ODw"


class SignalingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        mobile_dir = Path(__file__).resolve().parents[2] / "mobile"
        for name in ("index.html", "app.js", "style.css", "hash.js", "check.html", "check.js"):
            shutil.copyfile(mobile_dir / name, Path(self.tmp.name, name))
        self.test_server = TestServer(server.create_app(ORIGIN, self.tmp.name))
        await self.test_server.start_server()
        self.session = ClientSession()

    async def asyncTearDown(self):
        await self.session.close()
        await self.test_server.close()
        self.tmp.cleanup()

    async def ws(self, **kwargs):
        kwargs.setdefault("headers", {})["Host"] = "clip.example"
        return await self.session.ws_connect(self.test_server.make_url("/pair"), **kwargs)

    async def bind_relay(self, side, challenge, room=ROOM):
        ws = await self.session.ws_connect(
            self.test_server.make_url("/relay"), headers={"Host": "clip.example"}, origin=ORIGIN
        )
        await ws.send_json({
            "op": "relay_bind", "proto": 2, "room": room, "side": side, "challenge": challenge,
        })
        return ws

    async def test_v2_hello_boxes_and_explicit_approval(self):
        creator = await self.ws(origin=ORIGIN)
        await creator.send_json({"op": "create", "room": ROOM, "proto": 2})
        self.assertEqual(await creator.receive_json(), {"op": "ready", "proto": 2})
        legacy = await self.ws(origin=ORIGIN)
        await legacy.send_json({"op": "join", "room": ROOM})
        self.assertEqual((await legacy.receive(timeout=1)).type, WSMsgType.CLOSE)
        joiner = await self.ws(origin=ORIGIN)
        await joiner.send_json({"op": "join", "room": ROOM, "proto": 2})
        self.assertEqual(await joiner.receive_json(), {"op": "ready", "proto": 2})
        self.assertEqual(await creator.receive_json(), {"op": "peer", "proto": 2})
        self.assertEqual(await joiner.receive_json(), {"op": "peer", "proto": 2})
        hello = {
            "op": "hello", "proto": 2, "features": ["direct", "recovery", "relay"],
            "versions": {"protocol": "a" * 64, "client": "b" * 64},
        }
        for source, target in ((creator, joiner), (joiner, creator)):
            await source.send_json(hello)
            self.assertEqual(await target.receive_json(), hello)
        for op, source, target in (("offer", creator, joiner), ("answer", joiner, creator)):
            box = {"op": op, "proto": 2, "box": BOX}
            await source.send_json(box)
            self.assertEqual(await target.receive_json(), box)
        approved = {"op": "approved", "proto": 2}
        await creator.send_json(approved)
        self.assertEqual(await joiner.receive_json(), approved)
        self.assertEqual((await creator.receive(timeout=1)).type, WSMsgType.CLOSE)
        self.assertEqual((await joiner.receive(timeout=1)).type, WSMsgType.CLOSE)

    async def test_v2_offer_requires_both_version_hellos(self):
        creator = await self.ws(origin=ORIGIN)
        await creator.send_json({"op": "create", "room": ROOM, "proto": 2})
        await creator.receive_json()
        joiner = await self.ws(origin=ORIGIN)
        await joiner.send_json({"op": "join", "room": ROOM, "proto": 2})
        await joiner.receive_json()
        await creator.receive_json()
        await joiner.receive_json()
        await creator.send_json({"op": "offer", "box": BOX, "proto": 2})
        failure = {"op": "error", "proto": 2, "reason": "VERSION_MISMATCH"}
        for endpoint in (creator, joiner):
            self.assertEqual(await endpoint.receive_json(timeout=1), failure)
            self.assertEqual((await endpoint.receive(timeout=1)).type, WSMsgType.CLOSE)

    async def test_relay_reconnect_preserves_cap_and_exchanges_new_challenges(self):
        with patch.dict(os.environ, {"CLIPQR_RELAY_CAP_BYTES": "100"}):
            limited = TestServer(server.create_app(ORIGIN, self.tmp.name))
        await limited.start_server()
        original, self.test_server = self.test_server, limited
        try:
            pc = await self.bind_relay("pc", "a" * 64)
            phone = await self.bind_relay("phone", "b" * 64)
            for endpoint, challenge in ((pc, "b"), (phone, "a")):
                self.assertEqual(await endpoint.receive_json(timeout=1), {
                    "op": "relay_ready", "proto": 2, "challenge": challenge * 64, "cap": 100,
                })
            extra = await self.bind_relay("phone", "f" * 64)
            self.assertEqual((await extra.receive(timeout=1)).type, WSMsgType.CLOSE)
            await pc.send_bytes(b"p" * 40)
            self.assertEqual(await phone.receive_bytes(timeout=1), b"p" * 40)
            await phone.close()
            self.assertEqual((await pc.receive(timeout=1)).type, WSMsgType.CLOSE)
            pc = await self.bind_relay("pc", "c" * 64)
            phone = await self.bind_relay("phone", "d" * 64)
            self.assertEqual((await pc.receive_json(timeout=1))["challenge"], "d" * 64)
            self.assertEqual((await phone.receive_json(timeout=1))["challenge"], "c" * 64)
            await phone.send_bytes(b"q" * 60)
            self.assertEqual(await pc.receive_bytes(timeout=1), b"q" * 60)
            await pc.send_bytes(b"r" * 36)
            for endpoint in (pc, phone):
                closed = await endpoint.receive(timeout=1)
                self.assertEqual((closed.type, closed.data), (WSMsgType.CLOSE, 4001))
        finally:
            self.test_server = original
            await limited.close()

    async def test_relay_rejects_text_after_binding(self):
        pc = await self.bind_relay("pc", "a" * 64)
        phone = await self.bind_relay("phone", "b" * 64)
        await pc.receive_json(timeout=1)
        await phone.receive_json(timeout=1)
        await phone.send_str("unexpected text")
        for endpoint in (pc, phone):
            closed = await endpoint.receive(timeout=1)
            self.assertEqual((closed.type, closed.data), (WSMsgType.CLOSE, 1008))

    async def test_relay_queue_limit_closes_both_endpoints(self):
        pc = await self.bind_relay("pc", "a" * 64)
        phone = await self.bind_relay("phone", "b" * 64)
        await pc.receive_json(timeout=1)
        await phone.receive_json(timeout=1)
        with patch.object(server, "RELAY_QUEUE_BYTES", 40):
            await phone.send_bytes(b"x" * 41)
            for endpoint in (phone, pc):
                closed = await endpoint.receive(timeout=1)
                self.assertEqual((closed.type, closed.data), (WSMsgType.CLOSE, 1013))

    async def test_relay_rejects_oversize_frames(self):
        pc = await self.bind_relay("pc", "a" * 64)
        phone = await self.bind_relay("phone", "b" * 64)
        await pc.receive_json(timeout=1)
        await phone.receive_json(timeout=1)
        await phone.send_bytes(b"x" * (server.RELAY_FRAME_MAX + 1))
        for endpoint in (phone, pc):
            closed = await endpoint.receive(timeout=1)
            self.assertEqual(closed.type, WSMsgType.CLOSE)

    async def test_create_join_offer_answer_single_use_and_cleanup(self):
        creator, joiner = await self.ws(origin=ORIGIN), None
        await creator.send_json({"op": "create", "room": ROOM})
        self.assertEqual((await creator.receive_json())["op"], "ready")
        joiner = await self.ws(origin=ORIGIN)
        await joiner.send_json({"op": "join", "room": ROOM})
        self.assertEqual((await joiner.receive_json())["op"], "ready")
        self.assertEqual((await creator.receive_json())["op"], "peer")
        self.assertEqual((await joiner.receive_json())["op"], "peer")
        await creator.send_json({"op": "offer", "box": BOX})
        self.assertEqual(await joiner.receive_json(), {"op": "offer", "box": BOX})
        await creator.send_json({"op": "offer", "box": BOX})
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(joiner.receive(), 0.05)
        await joiner.send_json({"op": "answer", "box": BOX})
        self.assertEqual(await creator.receive_json(), {"op": "answer", "box": BOX})
        self.assertEqual((await creator.receive()).type, WSMsgType.CLOSE)
        self.assertEqual((await joiner.receive()).type, WSMsgType.CLOSE)
        self.assertNotIn(ROOM, self.test_server.app["rooms"])

    async def test_rejects_bad_origins_and_host(self):
        response = await self.session.get(self.test_server.make_url("/"), headers={"Host": "evil.example"})
        self.assertEqual(response.status, 400)
        response.close()
        with self.assertRaises(WSServerHandshakeError):
            await self.ws(origin="https://evil.example")

    async def test_handshake_rejects_duplicate_room_and_malformed_message(self):
        first = await self.ws(origin=ORIGIN)
        await first.send_json({"op": "create", "room": ROOM})
        await first.receive_json()
        duplicate = await self.ws(origin=ORIGIN)
        await duplicate.send_json({"op": "create", "room": ROOM})
        self.assertEqual((await duplicate.receive()).type, WSMsgType.CLOSE)
        malformed = await self.ws(origin=ORIGIN)
        await malformed.send_json({"op": "join", "room": "bad"})
        self.assertEqual((await malformed.receive()).type, WSMsgType.CLOSE)
        await first.close()

    async def test_room_expiry_closes_socket_and_removes_state(self):
        with patch.object(server, "ROOM_TTL", 0):
            creator = await self.ws(origin=ORIGIN)
            await creator.send_json({"op": "create", "room": ROOM})
            await creator.receive_json()
            self.assertEqual((await asyncio.wait_for(creator.receive(), 1)).type, WSMsgType.CLOSE)
            self.assertNotIn(ROOM, self.test_server.app["rooms"])

    async def test_static_headers_and_mobile_response_are_hardened(self):
        response = await self.session.get(self.test_server.make_url("/"), headers={"Host": "clip.example"})
        self.assertEqual(response.status, 200)
        page = await response.text()
        self.assertIn('src="/hash.js"', page)
        self.assertIn('src="/app.js"', page)
        self.assertEqual(page.count('integrity="sha256-'), 2)
        self.assertIn('href="/style.css"', page)
        self.assertIn("default-src 'none'", response.headers["Content-Security-Policy"])
        self.assertIn("script-src 'self'", response.headers["Content-Security-Policy"])
        self.assertIn("style-src 'self'", response.headers["Content-Security-Policy"])
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("clipboard-read=(self)", response.headers["Permissions-Policy"])
        self.assertEqual(response.headers["Strict-Transport-Security"], "max-age=31536000")

        for asset, content_type in (
            ("hash.js", "javascript"),
            ("app.js", "javascript"),
            ("check.js", "javascript"),
            ("style.css", "text/css"),
        ):
            asset_response = await self.session.get(
                self.test_server.make_url(f"/{asset}"), headers={"Host": "clip.example"}
            )
            self.assertEqual(asset_response.status, 200, asset)
            self.assertIn(content_type, asset_response.headers["Content-Type"], asset)
            self.assertIn("default-src 'none'", asset_response.headers["Content-Security-Policy"], asset)
            self.assertNotIn("'unsafe-inline'", asset_response.headers["Content-Security-Policy"], asset)
            await asset_response.read()

    async def test_version_reports_proto_build_and_asset_hashes(self):
        default_env = {key: value for key, value in os.environ.items() if key != "CLIPQR_BUILD"}
        with patch.dict(os.environ, default_env, clear=True):
            default_server = TestServer(server.create_app(ORIGIN, self.tmp.name))
        await default_server.start_server()
        try:
            response = await self.session.get(
                default_server.make_url("/version"), headers={"Host": "clip.example"}
            )
            self.assertEqual(response.status, 200)
            self.assertIn("application/json", response.headers["Content-Type"])
            self.assertIn("default-src 'none'", response.headers["Content-Security-Policy"])
            version = await response.json()
            self.assertEqual(version["proto"], 2)
            self.assertEqual(version["build"], "dev")
            expected_names = {"index.html", "app.js", "style.css", "hash.js", "check.html", "check.js"}
            self.assertEqual(set(version["files"]), expected_names)
            for name, digest in version["files"].items():
                expected = hashlib.sha256(Path(self.tmp.name, name).read_bytes()).hexdigest()
                self.assertEqual(digest, expected, name)
            repeated = await self.session.get(
                default_server.make_url("/version"), headers={"Host": "clip.example"}
            )
            self.assertEqual(await repeated.json(), version)
        finally:
            await default_server.close()

    async def test_version_build_comes_from_environment_at_app_creation(self):
        with patch.dict(os.environ, {"CLIPQR_BUILD": "build-42"}):
            app = server.create_app(ORIGIN, self.tmp.name)
        build_server = TestServer(app)
        await build_server.start_server()
        try:
            response = await self.session.get(
                build_server.make_url("/version"), headers={"Host": "clip.example"}
            )
            self.assertEqual(response.status, 200)
            self.assertEqual((await response.json())["build"], "build-42")
        finally:
            await build_server.close()
        with patch.dict(os.environ, {"CLIPQR_BUILD": ""}):
            empty_app = server.create_app(ORIGIN, self.tmp.name)
        self.assertEqual(empty_app["version"]["build"], "dev")

    async def test_check_page_and_script_are_hardened_and_self_hosted(self):
        response = await self.session.get(
            self.test_server.make_url("/check"), headers={"Host": "clip.example"}
        )
        self.assertEqual(response.status, 200)
        self.assertIn("text/html", response.headers["Content-Type"])
        page = await response.text()
        csp = response.headers["Content-Security-Policy"]
        self.assertIn("default-src 'none'", csp)
        self.assertIn("script-src 'self'", csp)
        self.assertIn("style-src 'self'", csp)
        self.assertIn(f"wss://{server._authority(ORIGIN)}", csp)
        self.assertNotIn("'unsafe-inline'", csp)
        self.assertNotIn("'unsafe-eval'", csp)
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("clipboard-write=(self)", response.headers["Permissions-Policy"])
        self.assertEqual(response.headers["Strict-Transport-Security"], "max-age=31536000")
        self.assertIn('src="/check.js"', page)
        self.assertIn('href="/style.css"', page)
        self.assertNotIn("<script>", page)
        self.assertNotIn("onclick=", page)
        self.assertNotIn("onload=", page)
        self.assertNotIn("style=", page)
        for forbidden in ("http://", "https://"):
            self.assertNotIn(forbidden, page)

        script = await self.session.get(
            self.test_server.make_url("/check.js"), headers={"Host": "clip.example"}
        )
        self.assertEqual(script.status, 200)
        self.assertIn("javascript", script.headers["Content-Type"])
        self.assertIn("default-src 'none'", script.headers["Content-Security-Policy"])
        self.assertNotIn("'unsafe-inline'", script.headers["Content-Security-Policy"])
        source = await script.text()
        self.assertIn("/version", source)
        self.assertIn("/pair", source)
        self.assertIn("Copy report", page)
        for forbidden in ("http://", "https://", "iceServers: [{", "?d="):
            self.assertNotIn(forbidden, source)
        self.assertIn("iceServers: []", source)

    async def test_pair_lifecycle_has_no_ten_second_read_timeout(self):
        original_wait_for = asyncio.wait_for
        server_timeouts = []

        async def recording_wait_for(awaitable, timeout):
            server_timeouts.append(timeout)
            return await original_wait_for(awaitable, timeout)

        with patch.object(server.asyncio, "wait_for", recording_wait_for):
            creator = await self.ws(origin=ORIGIN)
            await creator.send_json({"op": "create", "room": ROOM})
            self.assertEqual((await creator.receive_json())["op"], "ready")
            joiner = await self.ws(origin=ORIGIN)
            await joiner.send_json({"op": "join", "room": ROOM})
            self.assertEqual((await joiner.receive_json())["op"], "ready")
            self.assertEqual((await creator.receive_json())["op"], "peer")
            self.assertEqual((await joiner.receive_json())["op"], "peer")
            await creator.send_json({"op": "offer", "box": BOX})
            self.assertEqual(await joiner.receive_json(), {"op": "offer", "box": BOX})
            self.assertTrue(any(timeout > 10 for timeout in server_timeouts))
            await joiner.send_json({"op": "answer", "box": BOX})
            self.assertEqual(await creator.receive_json(), {"op": "answer", "box": BOX})
            self.assertEqual((await creator.receive()).type, WSMsgType.CLOSE)
            self.assertEqual((await joiner.receive()).type, WSMsgType.CLOSE)
            self.assertNotIn(ROOM, self.test_server.app["rooms"])

    async def test_rate_limit_applies_before_websocket_upgrade(self):
        app = self.test_server.app
        app["attempts"]["127.0.0.1"].extend([time.monotonic()] * server.RATE_LIMIT)
        response = await self.session.get(
            self.test_server.make_url("/pair"),
            headers={"Origin": ORIGIN, "Host": "clip.example"},
        )
        self.assertEqual(response.status, 429)
        response.close()

    async def test_room_capacity_quota_rejects_new_creator(self):
        with patch.object(server, "MAX_ROOMS", 0):
            creator = await self.ws(origin=ORIGIN)
            await creator.send_json({"op": "create", "room": ROOM})
            self.assertEqual((await creator.receive()).type, WSMsgType.CLOSE)
            self.assertEqual(self.test_server.app["rooms"], {})

    async def test_healthz_allows_probe_host_while_static_still_rejects_bad_host(self):
        health = await self.session.get(
            self.test_server.make_url("/healthz"), headers={"Host": "10.0.0.5:8080"}
        )
        self.assertEqual(health.status, 200)
        self.assertEqual(await health.text(), "ok")
        static = await self.session.get(
            self.test_server.make_url("/"), headers={"Host": "10.0.0.5:8080"}
        )
        self.assertEqual(static.status, 400)
        static.close()

    async def test_trust_proxy_ip_rate_limits_on_rightmost_forwarded_ip(self):
        proxy_server = TestServer(
            server.create_app(ORIGIN, self.tmp.name, trust_proxy_ip=True)
        )
        await proxy_server.start_server()
        try:
            proxy_server.app["attempts"]["198.51.100.7"].extend(
                [time.monotonic()] * server.RATE_LIMIT
            )
            blocked = await self.session.get(
                proxy_server.make_url("/pair"),
                headers={
                    "Origin": ORIGIN,
                    "Host": "clip.example",
                    "X-Forwarded-For": "203.0.113.1, 198.51.100.7",
                },
            )
            self.assertEqual(blocked.status, 429)
            blocked.close()

            direct_app_response = await self.session.get(
                self.test_server.make_url("/pair"),
                headers={
                    "Origin": ORIGIN,
                    "Host": "clip.example",
                    "X-Forwarded-For": "198.51.100.7",
                },
            )
            self.assertNotEqual(direct_app_response.status, 429)
            direct_app_response.close()
        finally:
            await proxy_server.close()

    async def test_closed_relay_room_frees_active_slot_while_keeping_byte_cap(self):
        pc = await self.bind_relay("pc", "a" * 64)
        phone = await self.bind_relay("phone", "b" * 64)
        await pc.receive_json(timeout=1)
        await phone.receive_json(timeout=1)
        await pc.send_bytes(b"p" * 40)
        self.assertEqual(await phone.receive_bytes(timeout=1), b"p" * 40)
        await pc.close()
        await phone.receive(timeout=1)
        await asyncio.sleep(0.05)
        self.assertNotIn(ROOM, self.test_server.app["relay_rooms"])
        self.assertIn(ROOM, self.test_server.app["relay_usage"])
        self.assertEqual(self.test_server.app["relay_usage"][ROOM][0], 40)

    async def test_relay_per_ip_active_room_cap(self):
        with patch.object(server, "RELAY_MAX_ROOMS_PER_IP", 2):
            room1 = "1" * 32
            room2 = "2" * 32
            room3 = "3" * 32
            r1 = await self.bind_relay("pc", "a" * 64, room=room1)
            r2 = await self.bind_relay("pc", "b" * 64, room=room2)
            r3 = await self.bind_relay("pc", "c" * 64, room=room3)
            closed = await r3.receive(timeout=1)
            self.assertEqual((closed.type, closed.data), (WSMsgType.CLOSE, 1008))
            await r1.close()
            await r2.close()

    async def test_relay_cleanup_survives_partner_close_error(self):
        pc = await self.bind_relay("pc", "a" * 64)
        phone = await self.bind_relay("phone", "b" * 64)
        await pc.receive_json(timeout=1)
        await phone.receive_json(timeout=1)
        relay_room = self.test_server.app["relay_rooms"][ROOM]
        partner_ws = relay_room.peers["phone"].ws
        orig_close = partner_ws.close

        async def failing_close(**kwargs):
            await orig_close(**kwargs)
            raise RuntimeError("boom on close")

        with patch.object(partner_ws, "close", side_effect=failing_close):
            await pc.close()
            closed = await phone.receive(timeout=1)
            self.assertEqual(closed.type, WSMsgType.CLOSE)
        await asyncio.sleep(0.05)
        self.assertNotIn(ROOM, self.test_server.app["relay_rooms"])

    async def test_relay_per_ip_uses_rightmost_xff_and_blocks_forged_prefix(self):
        proxy_server = TestServer(
            server.create_app(ORIGIN, self.tmp.name, trust_proxy_ip=True)
        )
        await proxy_server.start_server()
        try:
            async def bind_xff(room, side, xff):
                ws = await self.session.ws_connect(
                    proxy_server.make_url("/relay"),
                    headers={"Host": "clip.example", "X-Forwarded-For": xff},
                    origin=ORIGIN,
                )
                await ws.send_json({
                    "op": "relay_bind", "proto": 2, "room": room,
                    "side": side, "challenge": "a" * 64,
                })
                return ws

            with patch.object(server, "RELAY_MAX_ROOMS_PER_IP", 2):
                a1 = await bind_xff("a" * 32, "pc", "203.0.113.1, 198.51.100.7")
                a2 = await bind_xff("b" * 32, "pc", "203.0.113.2, 198.51.100.7")
                # Forged leftmost IP with same rightmost ACA ingress IP must be rejected.
                a3 = await bind_xff("c" * 32, "pc", "203.0.113.3, 198.51.100.7")
                closed = await a3.receive(timeout=1)
                self.assertEqual((closed.type, closed.data), (WSMsgType.CLOSE, 1008))
                # A different rightmost IP gets its own separate quota.
                b1 = await bind_xff("d" * 32, "pc", "198.51.100.8")
                b2 = await bind_xff("e" * 32, "pc", "198.51.100.8")
                for sock in (a1, a2, b1, b2):
                    self.assertFalse(sock.closed)
                    await sock.close()
        finally:
            await proxy_server.close()

    async def test_relay_usage_preserves_exhausted_cap_without_active_slot(self):
        with patch.dict(os.environ, {"CLIPQR_RELAY_CAP_BYTES": "100"}):
            limited = TestServer(server.create_app(ORIGIN, self.tmp.name))
        await limited.start_server()
        original, self.test_server = self.test_server, limited
        try:
            pc = await self.bind_relay("pc", "a" * 64)
            phone = await self.bind_relay("phone", "b" * 64)
            await pc.receive_json(timeout=1)
            await phone.receive_json(timeout=1)
            await pc.send_bytes(b"x" * 60)
            await phone.receive_bytes(timeout=1)
            await phone.send_bytes(b"y" * 50)
            closed = await phone.receive(timeout=1)
            self.assertEqual((closed.type, closed.data), (WSMsgType.CLOSE, 4001))
            await pc.receive(timeout=1)
            await asyncio.sleep(0.05)
            # Exhausted room must not occupy an active slot, and reconnecting stays 4001.
            self.assertNotIn(ROOM, limited.app["relay_rooms"])
            self.assertIn(ROOM, limited.app["relay_usage"])
            retry = await self.bind_relay("pc", "c" * 64)
            retry_closed = await retry.receive(timeout=1)
            self.assertEqual((retry_closed.type, retry_closed.data), (WSMsgType.CLOSE, 4001))
            self.assertNotIn(ROOM, limited.app["relay_rooms"])
        finally:
            self.test_server = original
            await limited.close()


if __name__ == "__main__":
    unittest.main()
