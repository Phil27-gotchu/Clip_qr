"""Deterministic approval deadline and network-conflict regressions."""

import asyncio
import unittest
from unittest.mock import Mock, patch

from clipqr_receive.controller import Receiver


class ReceiveApprovalTests(unittest.IsolatedAsyncioTestCase):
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
        receiver._started = True
        receiver._approval_deadline = 130.0
        return receiver, events

    async def test_approval_before_deadline_is_single_use(self):
        receiver, _ = self.make_receiver()
        try:
            with patch("clipqr_receive.controller.time.monotonic", return_value=129.999):
                self.assertTrue(receiver.approve())
                self.assertFalse(receiver.approve())
            self.assertTrue(receiver.approved)
        finally:
            receiver._executor.shutdown(wait=True)

    async def test_approval_at_deadline_is_rejected_and_revoked(self):
        receiver, _ = self.make_receiver()
        try:
            with patch("clipqr_receive.controller.time.monotonic", return_value=130.0):
                self.assertFalse(receiver.approve())
            self.assertFalse(receiver.approved)
            self.assertTrue(receiver._revoked)
        finally:
            receiver._executor.shutdown(wait=True)

    async def test_network_route_conflict_revokes_before_approval(self):
        receiver, events = self.make_receiver()
        peer = Mock()
        peer.route_ok.return_value = False
        receiver._peer = peer
        try:
            await receiver._channel_open()
            self.assertTrue(receiver._revoked)
            self.assertFalse(receiver.approve())
            self.assertIn(
                ("ended", {"reason": "network", "message": "The network route changed."}),
                events,
            )
        finally:
            receiver._executor.shutdown(wait=True)


if __name__ == "__main__":
    unittest.main()
