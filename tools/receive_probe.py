"""Loopback-only aiortc DataChannel feasibility and route probe."""

import asyncio
import hashlib
import ipaddress
import time

import aioice
import aioice.ice
from aiortc import RTCPeerConnection


SIZE = 1024 * 1024
CHUNK = 16 * 1024


async def main() -> None:
    # aioice normally enumerates every host address. Constrain this prototype
    # to loopback so it cannot probe a physical adapter.
    aioice.ice.get_host_addresses = lambda **_kwargs: ["127.0.0.1"]
    left = RTCPeerConnection()
    right = RTCPeerConnection()
    channel = left.createDataChannel("probe")
    received = bytearray()
    complete = asyncio.Event()

    @right.on("datachannel")
    def on_datachannel(remote_channel):
        @remote_channel.on("message")
        def on_message(message):
            if isinstance(message, bytes):
                received.extend(message)
                if len(received) >= SIZE:
                    complete.set()

    try:
        offer = await left.createOffer()
        await left.setLocalDescription(offer)
        await right.setRemoteDescription(left.localDescription)
        answer = await right.createAnswer()
        await right.setLocalDescription(answer)
        await left.setRemoteDescription(right.localDescription)

        deadline = asyncio.get_running_loop().time() + 15
        while channel.readyState != "open":
            if asyncio.get_running_loop().time() > deadline:
                raise TimeoutError("DataChannel did not open on loopback")
            await asyncio.sleep(0.01)

        payload = bytes((i % 251 for i in range(SIZE)))
        started = time.perf_counter()
        for offset in range(0, SIZE, CHUNK):
            channel.send(payload[offset : offset + CHUNK])
        await asyncio.wait_for(complete.wait(), timeout=15)
        elapsed = time.perf_counter() - started
        actual = bytes(received)
        if len(actual) != SIZE or hashlib.sha256(actual).digest() != hashlib.sha256(payload).digest():
            raise AssertionError("received payload length or SHA-256 mismatch")

        # Inspect aioice's nominated ICE pair: this is evidence for this test,
        # not a supported public enforcement API.
        ice = left.sctp.transport.transport
        nominated = list(ice._connection._nominated.values())
        if not nominated:
            raise AssertionError("no nominated ICE pair found")
        pair = nominated[0]
        local_ip = ipaddress.ip_address(pair.local_addr[0])
        remote_ip = ipaddress.ip_address(pair.remote_addr[0])
        if not local_ip.is_loopback or not remote_ip.is_loopback:
            raise AssertionError(f"non-loopback pair selected: {pair}")

        print(f"aiortc={__import__('aiortc').__version__} aioice={aioice.__version__}")
        print(f"bytes={len(actual)} chunk={CHUNK} seconds={elapsed:.4f} MiB/s={len(actual)/elapsed/1048576:.2f}")
        print(f"sha256={hashlib.sha256(actual).hexdigest()} match=yes")
        print(f"selected_pair=local:{pair.local_addr} remote:{pair.remote_addr} loopback=yes")
    finally:
        await left.close()
        await right.close()


if __name__ == "__main__":
    asyncio.run(main())
