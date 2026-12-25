"""Controller safety tests with local fakes and no external signaling."""

import asyncio
import unittest
from unittest.mock import Mock

from clipqr_receive.controller import Receiver


class ReceiverTests(unittest.IsolatedAsyncioTestCase):
    def make_receiver(self, network_ok=lambda: True):
        events = []
        receiver = Receiver("receive.invalid", "127.0.0.1", 32,
                            lambda event, data: events.append((event, data)), network_ok)
        receiver._loop = asyncio.get_running_loop()
        return receiver, events

    async def test_messages_and_disk_writes_are_blocked_before_approval(self):
        receiver, _ = self.make_receiver()
        transfer = Mock()
        receiver._transfer = transfer
        receiver._on_message('{"op":"text"}')
        await asyncio.sleep(0)
        transfer.handle.assert_not_called()
        receiver._executor.shutdown(wait=True)

    async def test_approval_precedes_store_and_ready(self):
        receiver, events = self.make_receiver()
        peer = Mock()
        peer.route_ok.return_value = True
        peer.channel.readyState = "open"
        receiver._peer = peer
        receiver._store = Mock(folder="local-test")
        receiver._transfer = object()
        receiver._approved = False
        await receiver._channel_open()
        peer.send.assert_not_called()
        self.assertNotIn("connected", [event for event, _ in events])
        receiver._approved = True
        await receiver._channel_open()
        await asyncio.sleep(0)
        peer.send.assert_called_once()
        self.assertIn("connected", [event for event, _ in events])
        receiver._executor.shutdown(wait=True)

    async def test_revocation_blocks_publish_before_commit(self):
        receiver, _ = self.make_receiver()
        commit = Mock(return_value="should-not-commit")
        receiver._revoked = True
        with self.assertRaises(PermissionError):
            receiver._publish(commit)
        commit.assert_not_called()
        receiver._executor.shutdown(wait=True)

    async def test_network_change_finishes_without_store_creation(self):
        receiver, events = self.make_receiver()
        peer = Mock()
        peer.route_ok.return_value = False
        receiver._peer = peer
        await receiver._channel_open()
        self.assertTrue(receiver._revoked)
        self.assertIn(("ended", {"reason": "network", "message": "The network route changed."}), events)
        self.assertIsNone(receiver._store)
        receiver._executor.shutdown(wait=True)

    async def test_un_nominated_ice_allowed_while_connecting_but_channel_open_requires_route_ok(self):
        receiver, events = self.make_receiver()
        peer = Mock()
        peer.route_safe_while_connecting.return_value = True
        peer.route_ok.return_value = False
        self.assertTrue(receiver._route_connecting_ok(peer))
        receiver._peer = peer
        await receiver._channel_open()
        self.assertTrue(receiver._revoked)
        self.assertIn(("ended", {"reason": "network", "message": "The network route changed."}), events)
        receiver._executor.shutdown(wait=True)

    async def test_approval_deadline_expiry_is_configurable(self):
        self.assertEqual(Receiver.APPROVAL_SECONDS, 30)
        self.assertGreater(Receiver.QR_SECONDS, Receiver.APPROVAL_SECONDS)
        self.assertGreater(Receiver.SESSION_SECONDS, Receiver.IDLE_SECONDS)


if __name__ == "__main__":
    unittest.main()
