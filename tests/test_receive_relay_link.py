"""Desktop relay-bind contract checks with a local WebSocket fake."""

from __future__ import annotations

import json
import re
import unittest

from clipqr_receive.links.base import LinkError
from clipqr_receive.links.relay import RelayBudget, RelayLink

ROOM = "0123456789abcdef0123456789abcdef"
SECRET = bytes(range(32))


class FakeSocket:
    def __init__(self, ready_factory):
        self.ready_factory = ready_factory
        self.sent = []
        self.closed = False

    async def send(self, value):
        self.sent.append(value)

    async def recv(self):
        bind = json.loads(self.sent[0])
        return json.dumps(self.ready_factory(bind))

    async def close(self):
        self.closed = True


class RelayBindTests(unittest.IsolatedAsyncioTestCase):
    async def test_bind_is_exact_challenged_v2_and_preserves_cumulative_budget(self):
        phone_challenge = "f" * 64
        socket = FakeSocket(lambda bind: {
            "op": "relay_ready",
            "proto": 2,
            "cap": 1_000_000,
            "challenge": phone_challenge,
        })
        budget = RelayBudget(2_000_000)
        self.assertTrue(budget.charge(100))
        link = await RelayLink.bind(
            "https://receive.invalid",
            ROOM,
            "pc",
            lambda _message: None,
            lambda _state: None,
            budget,
            secret=SECRET,
            offer_box="offer-box",
            answer_box="answer-box",
            connect=lambda *_args, **_kwargs: socket,
        )

        self.assertEqual(len(socket.sent), 1)
        bind = json.loads(socket.sent[0])
        self.assertEqual(set(bind), {"op", "proto", "room", "side", "challenge"})
        self.assertEqual(
            {key: bind[key] for key in ("op", "proto", "room", "side")},
            {"op": "relay_bind", "proto": 2, "room": ROOM, "side": "pc"},
        )
        self.assertRegex(bind["challenge"], re.compile(r"^[0-9a-f]{64}$"))
        self.assertNotEqual(bind["challenge"], phone_challenge)
        self.assertEqual(link.remote_challenge, phone_challenge)
        self.assertEqual(link._budget.limit, 1_000_000)
        self.assertEqual(link._budget.used, 100)
        self.assertFalse(socket.closed)
        await link.close()
        self.assertTrue(socket.closed)

    async def test_rejects_noncanonical_or_resume_token_handshake(self):
        bad_ready = (
            {"op": "relay_ready", "proto": 2, "cap": 1000, "challenge": "a" * 64,
             "resume": "b" * 64},
            {"op": "relay_ready", "proto": True, "cap": 1000, "challenge": "a" * 64},
            {"op": "relay_ready", "proto": 2, "cap": True, "challenge": "a" * 64},
            {"op": "relay_ready", "proto": 2, "cap": 1000, "challenge": "A" * 64},
        )
        for ready in bad_ready:
            socket = FakeSocket(lambda _bind, ready=ready: ready)
            with self.subTest(ready=ready), self.assertRaises(LinkError):
                await RelayLink.bind(
                    "https://receive.invalid",
                    ROOM,
                    "pc",
                    lambda _message: None,
                    lambda _state: None,
                    RelayBudget(),
                    secret=SECRET,
                    offer_box="offer-box",
                    answer_box="answer-box",
                    connect=lambda *_args, socket=socket, **_kwargs: socket,
                )
            self.assertTrue(socket.closed)

    async def test_websockets_v14_state_enum_detects_closed(self):
        import types

        socket = FakeSocket(lambda _bind: {
            "op": "relay_ready",
            "proto": 2,
            "cap": 1_000_000,
            "challenge": "f" * 64,
        })
        link = await RelayLink.bind(
            "https://receive.invalid",
            ROOM,
            "pc",
            lambda _message: None,
            lambda _state: None,
            RelayBudget(),
            secret=SECRET,
            offer_box="offer-box",
            answer_box="answer-box",
            connect=lambda *_args, **_kwargs: socket,
        )
        delattr(socket, "closed")
        socket.state = types.SimpleNamespace(name="OPEN")
        self.assertTrue(link.socket_alive)
        self.assertTrue(link.is_open())

        socket.state = types.SimpleNamespace(name="CLOSED")
        self.assertFalse(link.socket_alive)
        self.assertFalse(link.is_open())
        with self.assertRaises(ConnectionError):
            link.send("hello")
        await link.close()

    async def test_queue_full_does_not_charge_budget(self):
        socket = FakeSocket(lambda _bind: {
            "op": "relay_ready",
            "proto": 2,
            "cap": 1_000_000,
            "challenge": "f" * 64,
        })
        budget = RelayBudget(1_000_000)
        link = await RelayLink.bind(
            "https://receive.invalid",
            ROOM,
            "pc",
            lambda _message: None,
            lambda _state: None,
            budget,
            secret=SECRET,
            offer_box="offer-box",
            answer_box="answer-box",
            connect=lambda *_args, **_kwargs: socket,
        )
        while not link._queue.full():
            link._queue.put_nowait(b"x")
        before = budget.used
        with self.assertRaises(LinkError):
            link.send("hello")
        self.assertEqual(budget.used, before)
        await link.close()


if __name__ == "__main__":
    unittest.main()
