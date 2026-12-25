"""Loopback-only integration tests for the desktop WebRTC transport."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import aioice.ice
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription

from clipqr_receive.transport import DirectPeer


class DirectPeerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.states = []
        self.messages = []
        self.left = DirectPeer("127.0.0.1", 32, self.messages.append, self.states.append)
        self.right = RTCPeerConnection(RTCConfiguration(iceServers=[]))

    async def asyncTearDown(self):
        await asyncio.gather(self.left.close(), self.right.close(), return_exceptions=True)

    async def test_loopback_channel_and_route_guards(self):
        self.right_channel = self.right.createDataChannel("clipqr-v1", ordered=True)
        # This probe-style override applies only while the synthetic remote
        # peer gathers its offer. DirectPeer's production adapter guard is
        # exercised independently by its answer() path below.
        with patch.object(aioice.ice, "get_host_addresses", lambda **_: ["127.0.0.1"]):
            offer = await self.right.createOffer()
            await self.right.setLocalDescription(offer)
        remote_candidates = [
            line for line in self.right.localDescription.sdp.splitlines()
            if line.startswith("a=candidate:")
        ]
        self.assertTrue(remote_candidates)
        self.assertTrue(all(" 127.0.0.1 " in line for line in remote_candidates))
        await self.left.answer(self.right.localDescription.sdp)
        await self.right.setRemoteDescription(self.left.pc.localDescription)
        for _ in range(200):
            if (
                self.left.channel is not None
                and self.left.channel.readyState == "open"
                and self.right_channel.readyState == "open"
            ):
                break
            await asyncio.sleep(0.025)
        self.assertEqual(self.left.channel.label, "clipqr-v1")
        self.assertTrue(self.left.channel.ordered)
        self.assertEqual(
            self.left.channel.readyState, "open",
            f"pc={self.left.pc.connectionState}, remote={self.right.connectionState}, "
            f"states={self.states}, route={self.left.route_ok()}",
        )
        self.assertEqual(self.right_channel.readyState, "open")
        self.assertTrue(self.left.route_ok())
        self.right_channel.send('{"op":"test"}')
        for _ in range(50):
            if self.messages:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(self.messages, ['{"op":"test"}'])

        self.left._connection._nominated.clear()
        self.assertFalse(self.left.route_ok())
        with self.assertRaises(ConnectionError):
            self.left.send("blocked")

    async def test_desktop_initiator_loopback_round_trip(self):
        received_by_remote = []
        remote_channels = []
        self.right.on("datachannel", lambda channel: remote_channels.append(channel))

        offer = await self.left.offer()
        with patch.object(aioice.ice, "get_host_addresses", lambda **_: ["127.0.0.1"]):
            await self.right.setRemoteDescription(
                RTCSessionDescription(sdp=offer, type="offer")
            )
            answer = await self.right.createAnswer()
            await self.right.setLocalDescription(answer)
        candidates = [
            line for line in self.right.localDescription.sdp.splitlines()
            if line.startswith("a=candidate:")
        ]
        self.assertTrue(candidates)
        self.assertTrue(all(" 127.0.0.1 " in line for line in candidates))

        await self.left.answer(self.right.localDescription.sdp)
        await self.right.setRemoteDescription(self.left.pc.localDescription)
        for _ in range(200):
            if (
                remote_channels
                and remote_channels[0].readyState == "open"
                and self.left.channel.readyState == "open"
            ):
                break
            await asyncio.sleep(0.025)

        self.assertEqual(len(remote_channels), 1)
        remote_channel = remote_channels[0]
        self.assertEqual(remote_channel.label, "clipqr-v1")
        self.assertTrue(remote_channel.ordered)
        self.assertEqual(remote_channel.readyState, "open")
        self.assertTrue(self.left.route_ok())

        remote_channel.on("message", received_by_remote.append)
        self.left.send("desktop-to-remote")
        remote_channel.send("remote-to-desktop")
        for _ in range(50):
            if received_by_remote and self.messages:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(received_by_remote, ["desktop-to-remote"])
        self.assertEqual(self.messages, ["remote-to-desktop"])

    async def test_off_link_ice_pair_is_rejected(self):
        await self.left.offer()
        pair = SimpleNamespace(
            local_addr=("127.0.0.1", 40000),
            remote_addr=("192.0.2.1", 40001),
        )
        with self.assertRaisesRegex(ConnectionError, "outside selected on-link"):
            await self.left._connection._pair_request(pair, None)

    async def test_rejects_nonlocal_and_invalid_adapter(self):
        for address, prefix in (("0.0.0.0", 24), ("224.0.0.1", 24), ("127.0.0.1", 0)):
            with self.subTest(address=address, prefix=prefix), self.assertRaises(ValueError):
                DirectPeer(address, prefix, lambda _: None, lambda _: None)

    async def test_sdp_validation_rejects_non_application_sections(self):
        bad_peer = DirectPeer("127.0.0.1", 32, lambda _: None, lambda _: None)
        try:
            with self.assertRaises(ValueError):
                await bad_peer.answer("not SDP")
        finally:
            await bad_peer.close()


if __name__ == "__main__":
    unittest.main()
