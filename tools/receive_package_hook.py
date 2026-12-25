"""Opt-in packaged Receive import and dependency-pin smoke check."""

import os

if os.environ.get("CLIPQR_RECEIVE_PACKAGE_SMOKE") == "1":
    from importlib import import_module

    for name in (
        "clipqr_receive.controller",
        "clipqr_receive.links",
        "clipqr_receive.pairing",
        "clipqr_receive.relay_crypto",
        "clipqr_receive.session",
        "clipqr_receive.storage",
        "clipqr_receive.transfer",
        "clipqr_receive.transport",
        "clipqr_receive.validation",
        "clipqr_receive.windows",
    ):
        import_module(name)

    from clipqr_receive.pairing import (
        PROTOCOL_HASH,
        Hello,
        Pairing,
        desktop_client_hash,
    )
    from clipqr_receive.relay_crypto import PC_TO_PHONE, PHONE_TO_PC, RelayCipher
    from clipqr_receive.transport import _check_versions

    _check_versions()
    Hello(frozenset(("direct", "recovery", "relay")), PROTOCOL_HASH, desktop_client_hash())
    pairing = Pairing.new(protocol=2)
    offer = pairing.seal("offer", "offline smoke test")
    answer = pairing.seal("answer", "offline smoke test")
    transcript = (pairing.secret, pairing.room, offer, answer)
    challenges = {"pc_challenge": "1" * 64, "phone_challenge": "2" * 64}
    pc = RelayCipher(*transcript, PC_TO_PHONE, **challenges)
    phone = RelayCipher(*transcript, PHONE_TO_PC, **challenges)
    if phone.open(pc.seal(b"packaged relay")) != b"packaged relay":
        raise RuntimeError("Packaged Receive relay framing failed")
