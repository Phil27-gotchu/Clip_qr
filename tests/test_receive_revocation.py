"""Deterministic revocation and transport-limit regression tests."""

import asyncio
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from clipqr_receive.controller import Receiver
from clipqr_receive.transport import DirectPeer


class ReceiveRevocationTests(unittest.IsolatedAsyncioTestCase):
    def make_receiver(self, network_ok=lambda: True):
        events = []
        receiver = Receiver(
            "receive.invalid",
            "127.0.0.1",
            32,
            lambda event, data: events.append((event, data)),
            network_ok,
        )
        receiver._loop = asyncio.get_running_loop()
        return receiver, events

    async def asyncTearDown(self):
        # Receivers created by each test own an executor, which each test
        # shuts down explicitly after all deterministic barriers are released.
        pass

    async def test_cancel_blocks_queued_publication_before_disk_worker_drains(self):
        receiver, _ = self.make_receiver()
        entered = threading.Event()
        release = threading.Event()
        blocker = receiver._executor.submit(lambda: (entered.set(), release.wait()))
        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
        try:
            transfer = Mock()
            receiver._transfer = transfer
            receiver._approved = True
            receiver._link_authenticated = True
            receiver._on_message('{"op":"cancel","id":"x"}')
            self.assertTrue(receiver._publication_blocked)

            rename = Mock(return_value="published")
            with self.assertRaises(PermissionError):
                receiver._publish(rename)
            rename.assert_not_called()
            transfer.handle.assert_not_called()
        finally:
            release.set()
            await asyncio.wrap_future(blocker)
            receiver._executor.shutdown(wait=True)

    async def test_stop_linearizes_against_publication_and_stale_actions(self):
        receiver, events = self.make_receiver()
        receiver._started = True
        receiver._approved = True
        receiver._transfer = Mock()
        receiver.stop()

        publish = Mock(return_value="published")
        with self.assertRaises(PermissionError):
            receiver._publish(publish)
        publish.assert_not_called()
        receiver.approve()
        receiver.cancel_transfer()
        receiver._emit("item", {"kind": "text"})
        self.assertTrue(receiver._approved)
        self.assertEqual(events, [])
        receiver._executor.shutdown(wait=True, cancel_futures=True)

    async def test_cancel_ack_can_leave_while_publication_remains_blocked(self):
        receiver, _ = self.make_receiver()
        receiver._link = Mock()
        receiver._approved = True
        receiver._link_authenticated = True
        receiver._publication_blocked = True
        identifier = "a" * 32
        self.addCleanup(receiver._executor.shutdown)

        receiver._send({"op": "progress", "id": identifier, "offset": 16})
        receiver._send({"op": "cancel", "id": identifier})
        await asyncio.sleep(0)

        receiver._link.send.assert_called_once_with(f'{{"op":"cancel","id":"{identifier}"}}')
        self.assertTrue(receiver._publication_blocked)

    async def test_network_loss_revokes_session_and_suppresses_late_item(self):
        receiver, events = self.make_receiver(lambda: False)
        peer = Mock()
        peer.route_ok.return_value = False
        receiver._peer = peer
        await receiver._channel_open()
        self.assertTrue(receiver._revoked)
        receiver._emit("item", {"kind": "text"})
        self.assertIn(("ended", {"reason": "network", "message": "The network route changed."}), events)
        self.assertNotIn(("item", {"kind": "text"}), events)
        receiver._executor.shutdown(wait=True)


class ReceiveTransportLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_oversized_sctp_binary_fragment_fails_without_peer_traffic(self):
        states = []
        peer = DirectPeer("127.0.0.1", 32, lambda _message: None, states.append)
        try:
            peer.channel = peer.pc.createDataChannel("clipqr-v1", ordered=True)
            peer._install_ice_guards()
            sctp = peer._sctp
            sctp._last_received_tsn = None
            sctp._sack_misordered = set()
            sctp._inbound_streams = {}
            for protocol in (50, 53):
                with self.subTest(protocol=protocol):
                    chunk = SimpleNamespace(
                        stream_id=0,
                        stream_seq=0,
                        flags=3,
                        protocol=protocol,
                        user_data=b"x" * (16 * 1024 + 1),
                        tsn=1,
                    )
                    await sctp._receive_data_chunk(chunk)
                    self.assertIn("failed", states)
                    self.assertIsNotNone(peer._close_task)
                    await peer._close_task
        finally:
            await peer.close()


if __name__ == "__main__":
    unittest.main()
