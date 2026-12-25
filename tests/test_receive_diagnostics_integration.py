"""Diagnostics lifecycle integration tests using temp paths and local fakes only."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from clipqr_receive.controller import Receiver
from clipqr_receive.diaglog import Diagnostics


class ReceiverDiagnosticsIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.tmp = Path(self._temp.name)
        self.log = self.tmp / "receive.log"
        self.diag = Diagnostics(self.log)

    def make_receiver(self, *, diag=None, network_ok=lambda: True):
        events = []
        receiver = Receiver(
            "https://receive.invalid",
            "127.0.0.1",
            32,
            lambda event, data: events.append((event, data)),
            network_ok,
            diag if diag is not None else self.diag,
        )
        receiver._loop = asyncio.get_running_loop()
        self.addCleanup(receiver._executor.shutdown, wait=True)
        return receiver, events

    def entries(self, diag=None):
        return (diag if diag is not None else self.diag).tail(100)

    async def test_start_records_once_and_preserves_duplicate_start_guard(self):
        receiver, events = self.make_receiver()

        def fake_worker():
            receiver._ready.set()

        receiver._worker = fake_worker
        receiver.start()
        receiver.join(1)
        with self.assertRaises(RuntimeError):
            receiver.start()

        starts = [entry for entry in self.entries() if entry["event"] == "start"]
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]["from"], "idle")
        self.assertEqual(starts[0]["to"], "starting")
        self.assertEqual(events, [])
        self.assertTrue(self.log.is_file())
        raw = self.log.read_text(encoding="utf-8")
        self.assertNotIn(str(self.tmp), raw)
        self.assertNotIn("receive.invalid", raw)

    async def test_preparing_and_failed_end_never_log_exception_text(self):
        marker = "SECRET_EXCEPTION_MARKER"
        receiver, events = self.make_receiver()

        class FailingWebsockets:
            @staticmethod
            def connect(*args, **kwargs):
                raise OSError(f"{marker} /secret/path token=abc")

        with patch.dict(sys.modules, {"websockets": FailingWebsockets}):
            await receiver._run()

        self.assertTrue(receiver._revoked)
        self.assertIn(
            (
                "ended",
                {
                    "reason": "server_unreachable",
                    "message": (
                        "Could not reach the ClipQR server. It may be starting up "
                        "or temporarily down. Wait a moment and try again."
                    ),
                },
            ),
            events,
        )
        entries = self.entries()
        preparing = [entry for entry in entries if entry["event"] == "preparing"]
        self.assertEqual(len(preparing), 1)
        self.assertEqual(preparing[0]["from"], "starting")
        self.assertEqual(preparing[0]["to"], "pairing")
        ends = [entry for entry in entries if entry["event"] == "end"]
        self.assertEqual([entry["reason"] for entry in ends], ["signaling_failed"])
        raw = self.log.read_text(encoding="utf-8")
        for secret in (marker, "/secret/path", "token=abc", str(self.tmp)):
            self.assertNotIn(secret, raw)

    async def test_approved_records_reason_and_latency_once(self):
        receiver, events = self.make_receiver()
        receiver._started = True
        receiver._approval_deadline = 130.0

        with patch("clipqr_receive.controller.time.monotonic", return_value=129.0):
            self.assertTrue(receiver.approve())
            self.assertFalse(receiver.approve())

        self.assertTrue(receiver.approved)
        self.assertEqual(events, [])
        approved = [entry for entry in self.entries() if entry["event"] == "approved"]
        self.assertEqual(len(approved), 1)
        self.assertEqual(approved[0]["from"], "approval")
        self.assertEqual(approved[0]["to"], "approved")
        self.assertEqual(approved[0]["reason"], "user_approved")
        self.assertEqual(approved[0]["approval_ms"], 29000)

    async def test_stop_before_start_records_stop_and_end_without_new_events(self):
        receiver, events = self.make_receiver()
        receiver._loop = None
        receiver.stop()
        receiver.stop()

        self.assertTrue(receiver._revoked)
        self.assertTrue(receiver._done.is_set())
        self.assertEqual(events, [])
        entries = self.entries()
        stops = [entry for entry in entries if entry["event"] == "stop"]
        ends = [entry for entry in entries if entry["event"] == "end"]
        self.assertEqual([entry["reason"] for entry in stops], ["stopped"])
        self.assertEqual([entry["reason"] for entry in ends], ["stopped"])

    async def test_stop_during_session_logs_stop_then_ended_reason(self):
        receiver, events = self.make_receiver()
        receiver._started = True
        receiver.stop()
        for _ in range(10):
            await asyncio.sleep(0)
            if receiver._done.is_set():
                break

        self.assertTrue(receiver._done.is_set())
        self.assertIn(
            ("ended", {"reason": "stopped", "message": "Receive was stopped."}),
            events,
        )
        entries = self.entries()
        self.assertEqual(
            [entry["event"] for entry in entries],
            ["stop", "end"],
        )
        self.assertEqual(entries[0]["reason"], "stopped")
        self.assertEqual(entries[1]["reason"], "stopped")

    async def test_channel_open_records_connected_without_folder_path_leak(self):
        receiver, events = self.make_receiver()
        peer = Mock()
        peer.route_ok.return_value = True
        peer.channel.readyState = "open"
        receiver._peer = peer
        secret_folder = str(self.tmp / "Secret Person" / "PrivateDocs")
        receiver._store = Mock(folder=secret_folder)
        receiver._transfer = object()
        receiver._approved = False

        await receiver._channel_open()
        peer.send.assert_not_called()
        self.assertEqual(self.entries(), [])

        receiver._approved = True
        await receiver._channel_open()
        await asyncio.sleep(0)
        peer.send.assert_called_once()
        self.assertIn(
            ("connected", {
                "folder": secret_folder,
                "link": "direct",
                "label": "Encrypted direct transfer",
                "recovered": False,
            }),
            events,
        )
        states = [entry for entry in self.entries() if entry["event"] == "state"]
        self.assertEqual(len(states), 1)
        self.assertEqual(states[0]["from"], "approved")
        self.assertEqual(states[0]["to"], "connected")
        raw = self.log.read_text(encoding="utf-8")
        for secret in (str(self.tmp), "Secret Person", secret_folder):
            self.assertNotIn(secret, raw)

    async def test_channel_open_route_failures_log_safe_reasons(self):
        receiver, events = self.make_receiver()
        peer = Mock()
        peer.route_ok.return_value = False
        receiver._peer = peer
        await receiver._channel_open()

        self.assertTrue(receiver._revoked)
        self.assertIn(
            ("ended", {"reason": "network", "message": "The network route changed."}),
            events,
        )
        entries = self.entries()
        failures = [entry for entry in entries if entry["event"] == "route_failure"]
        self.assertEqual([entry["reason"] for entry in failures], ["route_failed"])
        ends = [entry for entry in entries if entry["event"] == "end"]
        self.assertEqual([entry["reason"] for entry in ends], ["network"])

        second, second_events = self.make_receiver()
        await second._channel_open()
        self.assertTrue(second._revoked)
        self.assertIn(
            ("ended", {"reason": "network", "message": "The network route changed."}),
            second_events,
        )
        entries = self.entries()
        failures = [entry for entry in entries if entry["event"] == "route_failure"]
        self.assertEqual(
            [entry["reason"] for entry in failures],
            ["route_failed", "no_route"],
        )
        raw = self.log.read_text(encoding="utf-8")
        self.assertNotIn(str(self.tmp), raw)

    async def test_connect_route_failures_map_diagnostic_without_raw_leaks(self):
        marker = "SECRET_ROUTE_DIAGNOSTIC"

        class FakePairing:
            room = "a" * 32

            def url(self, origin):
                return "https://receive.invalid/#secret-qr-token"

            def seal(self, op, sdp):
                return "sealed-secret"

            def open(self, op, box):
                return "answer-sdp"

            def code(self, offer_box, answer_box):
                return "654321"

        class FakeSocket:
            def __init__(self):
                self.responses = iter([
                    json.dumps({"op": "ready"}),
                    json.dumps({"op": "peer"}),
                    json.dumps({"op": "answer", "box": "secret-box"}),
                ])
                self.sent = []

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def send(self, payload):
                self.sent.append(payload)

            async def recv(self):
                return next(self.responses)

            async def close(self):
                pass

        class FakeWebsockets:
            @staticmethod
            def connect(*args, **kwargs):
                return FakeSocket()

        def make_peer(diag_value):
            class FakePeer:
                channel = None

                def __init__(self, address, prefix, on_message, on_state):
                    self.closed = False

                async def offer(self):
                    return "offer-secret-sdp"

                async def answer(self, sdp):
                    pass

                def route_safe_while_connecting(self):
                    return False

                def route_ok(self):
                    return False

                def route_diagnostic(self):
                    return diag_value

                async def close(self):
                    self.closed = True

            return FakePeer

        def direct_factory(receiver, diagnostic, peers):
            def make_direct():
                token = object()
                peer = make_peer(diagnostic)(
                    receiver.address,
                    receiver.prefix,
                    lambda message: receiver._on_message(message, token),
                    lambda state: receiver._on_transport(state, token),
                )
                peers.append(peer)
                receiver._direct_token = token
                receiver._active_token = token
                return peer, token

            return make_direct

        cases = [
            (
                "ice_failed",
                "candidate_failed",
                "disconnected",
                "Direct LAN connection failed. Ensure phone and PC are on the same Wi-Fi without VPN or firewall blocking.",
            ),
            (
                "off_subnet",
                "route_failed",
                "network",
                "The phone is on a different network or subnet. Connect both to the same Wi-Fi.",
            ),
            ("local_bind", "route_failed", "network", "The network route changed."),
            ("route_error", "route_failed", "network", "The network route changed."),
            (marker, "route_failed", "network", "The network route changed."),
            (None, "route_failed", "network", "The network route changed."),
        ]
        for index, (raw_diag, expected_reason, end_reason, end_message) in enumerate(cases):
            path = self.tmp / f"route-{index}.log"
            diag = Diagnostics(path)
            receiver, events = self.make_receiver(diag=diag)
            peers = []

            with (
                patch.dict(sys.modules, {"websockets": FakeWebsockets}),
                patch("clipqr_receive.pairing.Pairing.new", return_value=FakePairing()),
                patch.object(
                    receiver,
                    "_make_direct",
                    side_effect=direct_factory(receiver, raw_diag, peers),
                ),
            ):
                await receiver._run()

            self.assertTrue(receiver._revoked)
            self.assertIsNone(receiver._store)
            self.assertEqual(len(peers), 1)
            self.assertTrue(peers[0].closed)
            self.assertIsNone(receiver._peer)
            self.assertIn(("ended", {"reason": end_reason, "message": end_message}), events)
            entries = self.entries(diag)
            self.assertEqual(
                [entry["event"] for entry in entries],
                ["preparing", "state", "route_failure", "end"],
            )
            self.assertEqual(entries[1]["from"], "pairing")
            self.assertEqual(entries[1]["to"], "approval")
            self.assertEqual(entries[2]["reason"], expected_reason)
            self.assertEqual(entries[3]["reason"], end_reason)
            raw = path.read_text(encoding="utf-8")
            leaked = [
                marker, "offer-secret-sdp", "654321", "secret-box",
                "secret-qr-token", "answer-sdp", "sealed-secret", str(self.tmp),
            ]
            for value in leaked:
                self.assertNotIn(value, raw)


if __name__ == "__main__":
    unittest.main()
