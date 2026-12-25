"""Desktop v2 signaling and approval gates with synthetic local sockets."""

from __future__ import annotations

import asyncio
import json
import sys
import types
import unittest
from unittest.mock import patch

from clipqr_receive.controller import Receiver
from clipqr_receive.pairing import PROTOCOL_HASH, Pairing

ROOM = "0123456789abcdef0123456789abcdef"
CLIENT = "1" * 64


class FakePairSocket:
    def __init__(self, messages):
        self.incoming = asyncio.Queue()
        for message in messages:
            self.incoming.put_nowait(json.dumps(message))
        self.sent: list[str] = []
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def send(self, value):
        self.sent.append(value)

    async def recv(self):
        return await self.incoming.get()

    async def close(self):
        self.closed = True


class ReceiveControllerV2Tests(unittest.IsolatedAsyncioTestCase):
    def make_receiver(self, events):
        receiver = Receiver(
            "https://receive.invalid",
            "192.0.2.4",
            24,
            lambda event, data: events.append((event, data)),
            lambda: True,
            direct_only=True,
        )
        receiver._loop = asyncio.get_running_loop()
        receiver._started = True
        return receiver

    async def wait_event(self, events, event):
        async def ready():
            while event not in [kind for kind, _ in events]:
                await asyncio.sleep(0)

        await asyncio.wait_for(ready(), timeout=2)

    async def test_empty_direct_offer_is_boxed_and_approval_is_forwarded_later(self):
        events = []
        pairing = Pairing(ROOM, bytes(range(32)), protocol=2)
        answer_box = pairing.seal("answer", "")
        socket = FakePairSocket([
            {"op": "ready", "proto": 2},
            {"op": "peer", "proto": 2},
            {
                "op": "hello",
                "proto": 2,
                "features": ["direct", "recovery"],
                "versions": {"protocol": PROTOCOL_HASH, "client": CLIENT},
            },
            {"op": "answer", "proto": 2, "box": answer_box},
        ])
        websockets = types.SimpleNamespace(
            connect=lambda *_args, **_kwargs: socket
        )
        receiver = self.make_receiver(events)
        with (
            patch.dict(sys.modules, {"websockets": websockets}),
            patch("clipqr_receive.controller.Pairing.new", return_value=pairing),
            patch.object(receiver, "_make_direct", side_effect=RuntimeError("no direct SDP")),
        ):
            task = asyncio.create_task(receiver._run())
            try:
                await self.wait_event(events, "confirm")
                sent = [json.loads(message) for message in socket.sent]
                create = next(message for message in sent if message["op"] == "create")
                hello = next(message for message in sent if message["op"] == "hello")
                offer = next(message for message in sent if message["op"] == "offer")
                self.assertEqual(create, {"op": "create", "room": ROOM, "proto": 2})
                self.assertEqual(hello["proto"], 2)
                self.assertEqual(hello["versions"]["protocol"], PROTOCOL_HASH)
                self.assertRegex(hello["versions"]["client"], r"^[0-9a-f]{64}$")
                self.assertEqual(pairing.open("offer", offer["box"]), "")
                self.assertFalse(socket.closed)
                self.assertNotIn("approved", [message["op"] for message in sent])

                self.assertTrue(receiver.approve())
                await self.wait_event(events, "ended")
                sent = [json.loads(message) for message in socket.sent]
                self.assertIn({"op": "approved", "proto": 2}, sent)
                self.assertTrue(socket.closed)
                self.assertFalse(receiver._store)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                receiver._executor.shutdown(wait=True, cancel_futures=True)

    async def test_protocol_hash_mismatch_fails_before_offer_and_approval(self):
        events = []
        pairing = Pairing(ROOM, bytes(range(32)), protocol=2)
        socket = FakePairSocket([
            {"op": "ready", "proto": 2},
            {"op": "peer", "proto": 2},
            {
                "op": "hello",
                "proto": 2,
                "features": ["direct", "recovery"],
                "versions": {"protocol": "f" * 64, "client": CLIENT},
            },
        ])
        websockets = types.SimpleNamespace(
            connect=lambda *_args, **_kwargs: socket
        )
        receiver = self.make_receiver(events)
        with (
            patch.dict(sys.modules, {"websockets": websockets}),
            patch("clipqr_receive.controller.Pairing.new", return_value=pairing),
        ):
            await receiver._run()

        sent = [json.loads(message) for message in socket.sent]
        self.assertIn("hello", [message["op"] for message in sent])
        self.assertNotIn("offer", [message["op"] for message in sent])
        self.assertNotIn("approved", [message["op"] for message in sent])
        self.assertIn(
            ("ended", {
                "reason": "version_mismatch",
                "message": (
                    "This phone uses an incompatible ClipQR Receive version. "
                    "Refresh the phone page and scan a new code."
                ),
            }),
            events,
        )
        self.assertIsNone(receiver._store)
        receiver._executor.shutdown(wait=True, cancel_futures=True)

    async def test_pong_from_worker_thread_wakes_event_via_loop(self):
        import threading

        events = []
        receiver = self.make_receiver(events)
        pong_event = asyncio.Event()
        receiver._approved = True
        receiver._link_authenticated = False
        receiver._relay_pong_id = "0123456789abcdef0123456789abcdef"
        receiver._relay_pong_event = pong_event

        payload = json.dumps({"op": "pong", "id": receiver._relay_pong_id})
        worker = threading.Thread(target=receiver._on_message, args=(payload,))
        worker.start()
        worker.join(timeout=2)
        await asyncio.wait_for(pong_event.wait(), timeout=2)
        receiver._executor.shutdown(wait=True, cancel_futures=True)

    async def test_cancel_without_transfer_or_running_loop_clears_publication_block(self):
        events = []
        receiver = self.make_receiver(events)
        receiver._approved = True
        receiver._link_authenticated = True
        receiver._transfer = None
        receiver._on_message(json.dumps({"op": "cancel"}))
        self.assertFalse(receiver._publication_blocked)

        receiver._loop = None
        receiver.cancel_transfer()
        self.assertFalse(receiver._publication_blocked)
        receiver._executor.shutdown(wait=True, cancel_futures=True)

    async def test_schedule_tracks_and_discards_background_tasks(self):
        events = []
        receiver = self.make_receiver(events)
        done = asyncio.Event()

        async def bg():
            await asyncio.sleep(0)
            done.set()

        receiver._schedule(bg)
        await asyncio.wait_for(done.wait(), timeout=2)
        await asyncio.sleep(0.05)
        self.assertEqual(receiver._background_tasks, set())
        receiver._executor.shutdown(wait=True, cancel_futures=True)


if __name__ == "__main__":
    unittest.main()
