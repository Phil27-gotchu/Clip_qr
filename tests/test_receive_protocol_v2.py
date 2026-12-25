"""Protocol v2 pure primitives: state machine, relay frames, pairing hello."""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import subprocess
import unittest

from cryptography.exceptions import InvalidTag

from clipqr_receive.pairing import Hello, HelloError, Pairing, parse_hello
from clipqr_receive.relay_crypto import (
    MAX_FRAME_BYTES,
    MAX_PLAINTEXT_BYTES,
    PC_TO_PHONE,
    PHONE_TO_PC,
    RelayCipher,
    RelayCipherError,
)
from clipqr_receive.session import (
    APPROVAL_SECONDS,
    IDLE_SECONDS,
    QR_SECONDS,
    RECOVERY_NO_TRANSFER_SECONDS,
    RECOVERY_TRANSFER_SECONDS,
    SESSION_SECONDS,
    Event,
    InvalidTransition,
    ReasonCode,
    SessionState,
    StateMachine,
)

HEX_A = "1" * 64
HEX_B = "2" * 64
ROOM = "0123456789abcdef0123456789abcdef"
SECRET = bytes(range(32))


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class SessionStateMachineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.machine = StateMachine(self.clock)

    def linked(self):
        self.machine.transition(Event.QR_READY)
        self.machine.transition(Event.PHONE_JOINED)
        self.machine.transition(Event.SIGNALING_COMPLETE)
        self.machine.transition(Event.APPROVED)
        self.machine.transition(Event.LINKED)
        return self.machine.state

    def test_happy_path_and_absorbing_end(self):
        self.assertEqual(self.machine.state, SessionState.PREPARING)
        self.assertEqual(self.linked(), SessionState.READY)
        self.clock.advance(1)
        self.machine.transition(Event.TRANSFER_STARTED)
        self.assertEqual(self.machine.state, SessionState.TRANSFERRING)
        self.clock.advance(1)
        self.machine.transition(Event.TRANSFER_FINISHED)
        self.assertEqual(self.machine.state, SessionState.READY)
        self.machine.transition(Event.STOP)
        self.assertEqual(self.machine.state, SessionState.ENDED)
        self.assertEqual(self.machine.reason, ReasonCode.STOPPED)
        for event in (Event.FAIL, Event.STOP, Event.PHONE_LEFT):
            self.machine.transition(event)
        self.assertEqual(self.machine.reason, ReasonCode.STOPPED)
        self.assertTrue(self.machine.is_terminal)

    def test_deadlines_and_reason_codes(self):
        self.machine.transition(Event.QR_READY)
        self.clock.advance(QR_SECONDS)
        self.assertEqual(self.machine.expire_if_due(), SessionState.ENDED)
        self.assertEqual(self.machine.reason, ReasonCode.QR_EXPIRED)

        clock = FakeClock()
        machine = StateMachine(clock)
        machine.transition(Event.QR_READY)
        machine.transition(Event.PHONE_JOINED)
        machine.transition(Event.SIGNALING_COMPLETE)
        clock.advance(APPROVAL_SECONDS)
        self.assertEqual(machine.expire_if_due(), SessionState.ENDED)
        self.assertEqual(machine.reason, ReasonCode.APPROVAL_TIMEOUT)

        clock = FakeClock()
        machine = StateMachine(clock)
        self.machine = machine
        machine.transition(Event.QR_READY)
        machine.transition(Event.PHONE_JOINED)
        machine.transition(Event.SIGNALING_COMPLETE)
        machine.transition(Event.APPROVED)
        machine.transition(Event.LINKED)
        clock.advance(IDLE_SECONDS)
        self.assertEqual(machine.expire_if_due(), SessionState.ENDED)
        self.assertEqual(machine.reason, ReasonCode.IDLE_TIMEOUT)

        clock = FakeClock()
        machine = StateMachine(clock)
        machine.transition(Event.QR_READY)
        machine.transition(Event.PHONE_JOINED)
        machine.transition(Event.SIGNALING_COMPLETE)
        machine.transition(Event.APPROVED)
        machine.transition(Event.LINKED)
        clock.advance(100)
        machine.transition(Event.ACTIVITY)
        clock.advance(SESSION_SECONDS - 100)
        self.assertEqual(machine.expire_if_due(), SessionState.ENDED)
        self.assertEqual(machine.reason, ReasonCode.SESSION_TIMEOUT)

    def test_network_failures_are_debounced_into_recovery_not_end(self):
        self.linked()
        self.clock.advance(1)
        self.machine.transition(Event.NETWORK_FAILURE)
        self.clock.advance(1)
        self.assertEqual(self.machine.transition(Event.NETWORK_FAILURE), SessionState.READY)
        self.clock.advance(0.5)
        self.assertEqual(self.machine.transition(Event.NETWORK_FAILURE), SessionState.READY)
        self.clock.advance(2)
        self.assertEqual(self.machine.transition(Event.NETWORK_FAILURE), SessionState.RECOVERING)
        self.assertNotEqual(self.machine.state, SessionState.ENDED)
        self.assertEqual(self.machine.recovery_resume_state, SessionState.READY)
        self.assertEqual(
            self.machine.recovery_deadline,
            self.clock.now + RECOVERY_NO_TRANSFER_SECONDS,
        )
        self.clock.advance(RECOVERY_NO_TRANSFER_SECONDS)
        self.assertEqual(self.machine.expire_if_due(), SessionState.ENDED)
        self.assertEqual(self.machine.reason, ReasonCode.NETWORK_CHANGED)

    def test_network_failures_reset_on_network_ok(self):
        self.linked()
        self.machine.transition(Event.NETWORK_FAILURE)
        self.clock.advance(4)
        self.machine.transition(Event.NETWORK_OK)
        self.machine.transition(Event.NETWORK_FAILURE)
        self.assertEqual(self.machine.state, SessionState.READY)
        self.assertEqual(self.machine.network_failure_count, 1)

    def test_active_transfer_recovery_window_is_ten_minutes_then_restores(self):
        self.linked()
        self.machine.transition(Event.TRANSFER_STARTED)
        self.machine.transition(Event.DISCONNECTED)
        self.assertEqual(self.machine.state, SessionState.RECOVERING)
        self.assertEqual(
            self.machine.recovery_deadline,
            self.clock.now + RECOVERY_TRANSFER_SECONDS,
        )
        self.clock.advance(RECOVERY_TRANSFER_SECONDS - 1)
        self.assertEqual(self.machine.expire_if_due(), SessionState.RECOVERING)
        self.machine.transition(Event.RECOVERY_AUTHENTICATED)
        self.assertEqual(self.machine.state, SessionState.TRANSFERRING)
        self.assertIsNone(self.machine.recovery_deadline)
        self.assertGreaterEqual(self.machine.idle_deadline, self.clock.now + IDLE_SECONDS - 0.01)

        self.machine.transition(Event.TRANSFER_FINISHED)
        self.machine.transition(Event.DISCONNECTED)
        self.assertEqual(
            self.machine.recovery_deadline,
            self.clock.now + RECOVERY_NO_TRANSFER_SECONDS,
        )
        self.clock.advance(RECOVERY_NO_TRANSFER_SECONDS + 1)
        self.assertEqual(self.machine.expire_if_due(), SessionState.ENDED)
        self.assertEqual(self.machine.reason, ReasonCode.INTERRUPTED)

    def test_recovery_never_extends_idle_or_session_deadlines(self):
        self.linked()
        self.machine.transition(Event.TRANSFER_STARTED)
        self.clock.advance(IDLE_SECONDS - 5)
        self.machine.transition(Event.DISCONNECTED)
        self.assertEqual(
            self.machine.recovery_deadline,
            self.clock.now + 5,
        )
        self.clock.advance(5)
        self.assertEqual(self.machine.expire_if_due(), SessionState.ENDED)
        self.assertEqual(self.machine.reason, ReasonCode.IDLE_TIMEOUT)

        clock = FakeClock()
        machine = StateMachine(clock)
        self.machine = machine
        machine.transition(Event.QR_READY)
        machine.transition(Event.PHONE_JOINED)
        machine.transition(Event.SIGNALING_COMPLETE)
        machine.transition(Event.APPROVED)
        machine.transition(Event.LINKED)
        machine.transition(Event.TRANSFER_STARTED)
        for _ in range(8):
            clock.advance(890)
            machine.transition(Event.ACTIVITY)
        clock.advance(SESSION_SECONDS - 8 * 890 - 10)
        machine.transition(Event.DISCONNECTED)
        clock.advance(10)
        self.assertEqual(machine.expire_if_due(), SessionState.ENDED)
        self.assertEqual(machine.reason, ReasonCode.SESSION_TIMEOUT)

    def test_rejected_failed_and_invalid_transitions(self):
        self.machine.transition(Event.QR_READY)
        self.machine.transition(Event.PHONE_JOINED)
        self.machine.transition(Event.SIGNALING_COMPLETE)
        self.machine.transition(Event.REJECTED)
        self.assertEqual(self.machine.reason, ReasonCode.REJECTED)

        machine = StateMachine(FakeClock())
        machine.transition(Event.FAIL, reason=ReasonCode.VERSION_MISMATCH)
        self.assertEqual(machine.reason, ReasonCode.VERSION_MISMATCH)

        machine = StateMachine(FakeClock())
        with self.assertRaises(InvalidTransition):
            machine.transition(Event.APPROVED)
        with self.assertRaises(InvalidTransition):
            machine.transition("nonsense")
        with self.assertRaises(ValueError):
            machine.transition(Event.FAIL, reason="NOT_A_REASON")
        with self.assertRaises(ValueError):
            machine.transition(Event.STOP, reason=ReasonCode.FAILED)


class RelayCipherTests(unittest.TestCase):
    def make_pair(self, *, secret=SECRET):
        offer = base64.urlsafe_b64encode(b"offer-box").rstrip(b"=").decode()
        answer = base64.urlsafe_b64encode(b"answer-box").rstrip(b"=").decode()
        pc = RelayCipher(secret, ROOM, offer, answer, PC_TO_PHONE)
        phone = RelayCipher(secret, ROOM, offer, answer, PHONE_TO_PC)
        return pc, phone, offer, answer

    def test_direction_separated_round_trip_and_strict_order(self):
        pc, phone, _, _ = self.make_pair()
        for index in range(5):
            frame = pc.seal(f"control-{index}")
            self.assertEqual(phone.open(frame), f"control-{index}".encode())
        for index in range(3):
            frame = phone.seal(bytes([index]) * index)
            self.assertEqual(pc.open(frame), bytes([index]) * index)
        self.assertEqual(pc.send_sequence, 5)
        self.assertEqual(pc.receive_sequence, 3)

        first = pc.seal("one")
        second = pc.seal("two")
        with self.assertRaises(RelayCipherError):
            phone.open(second)
        self.assertEqual(phone.receive_sequence, 5)
        self.assertEqual(phone.open(first), b"one")
        self.assertEqual(phone.open(second), b"two")
        with self.assertRaises(RelayCipherError):
            phone.open(first)

    def test_tamper_replay_wrong_key_direction_and_transcript_fail_closed(self):
        pc, phone, offer, answer = self.make_pair()
        frame = pc.seal("secret")
        tampered = bytearray(frame)
        tampered[-1] ^= 1
        with self.assertRaises(RelayCipherError):
            phone.open(tampered)
        self.assertEqual(phone.receive_sequence, 0)

        wrong_key = RelayCipher(bytes(32), ROOM, offer, answer, PHONE_TO_PC)
        with self.assertRaises(RelayCipherError):
            wrong_key.open(frame)
        wrong_transcript = RelayCipher(
            SECRET, ROOM, offer, base64.urlsafe_b64encode(b"other").rstrip(b"=").decode(),
            PHONE_TO_PC,
        )
        with self.assertRaises(RelayCipherError):
            wrong_transcript.open(frame)
        with self.assertRaises(RelayCipherError):
            pc.open(frame)
        self.assertEqual(phone.open(frame), b"secret")
        with self.assertRaises(RelayCipherError):
            phone.open(frame)
        frame2 = pc.seal("next")
        with self.assertRaises(RelayCipherError):
            phone.open(frame2[:-36] + bytes(36))
        self.assertEqual(phone.receive_sequence, 1)
        self.assertEqual(phone.open(frame2), b"next")

    def test_bounds_and_empty_payload(self):
        pc, phone, _, _ = self.make_pair()
        empty = pc.seal(b"")
        self.assertEqual(len(empty), 36)
        self.assertEqual(phone.open(empty), b"")
        max_frame = pc.seal(b"x" * MAX_PLAINTEXT_BYTES)
        self.assertEqual(len(max_frame), MAX_FRAME_BYTES)
        with self.assertRaises(RelayCipherError):
            pc.seal(b"x" * (MAX_PLAINTEXT_BYTES + 1))
        with self.assertRaises(RelayCipherError):
            phone.open(b"x" * (MAX_FRAME_BYTES + 1))
        with self.assertRaises(RelayCipherError):
            phone.open(b"x" * 35)
        with self.assertRaises(ValueError):
            RelayCipher(b"short", ROOM, "offer", "answer", PC_TO_PHONE)
        with self.assertRaises(ValueError):
            RelayCipher(SECRET, "BAD", "offer", "answer", PC_TO_PHONE)

    def test_bind_challenges_create_a_fresh_authenticated_epoch(self):
        pc_challenge = "a" * 64
        phone_challenge = "b" * 64
        pc = RelayCipher(
            SECRET, ROOM, "offer", "answer", PC_TO_PHONE,
            pc_challenge=pc_challenge, phone_challenge=phone_challenge,
        )
        phone = RelayCipher(
            SECRET, ROOM, "offer", "answer", PHONE_TO_PC,
            pc_challenge=pc_challenge, phone_challenge=phone_challenge,
        )
        frame = pc.seal(b"\x01authenticated")
        self.assertEqual(phone.open(frame), b"\x01authenticated")

        other_epoch = RelayCipher(
            SECRET, ROOM, "offer", "answer", PHONE_TO_PC,
            pc_challenge="c" * 64, phone_challenge=phone_challenge,
        )
        with self.assertRaises(RelayCipherError):
            other_epoch.open(frame)
        self.assertEqual(other_epoch.receive_sequence, 0)
        with self.assertRaises(ValueError):
            RelayCipher(
                SECRET, ROOM, "offer", "answer", PC_TO_PHONE,
                pc_challenge=pc_challenge,
            )

    @unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
    def test_webcrypto_relay_cipher_interoperability(self):
        pc, _phone, offer, answer = self.make_pair()
        frame = pc.seal("hello-from-python")
        script = r"""
const { webcrypto } = require('node:crypto');
const { subtle } = webcrypto;
const enc = new TextEncoder();
function lp(bytes) {
  const out = new Uint8Array(4 + bytes.length);
  new DataView(out.buffer).setUint32(0, bytes.length);
  out.set(bytes, 4);
  return out;
}
function concat(...parts) {
  const total = parts.reduce((n, p) => n + p.length, 0);
  const out = new Uint8Array(total);
  let offset = 0;
  for (const part of parts) { out.set(part, offset); offset += part.length; }
  return out;
}
async function keyFor(secret, salt, direction) {
  const base = await subtle.importKey('raw', secret, 'HKDF', false, ['deriveBits']);
  const bits = await subtle.deriveBits({
    name: 'HKDF', hash: 'SHA-256', salt,
    info: enc.encode(`ClipQR/2:relay:key:${direction}`)
  }, base, 256);
  return subtle.importKey('raw', bits, 'AES-GCM', false, ['encrypt', 'decrypt']);
}
(async () => {
  const [secretHex, room, offer, answer, frameB64] = process.argv.slice(1);
  const secret = Buffer.from(secretHex, 'hex');
  const transcript = concat(
    enc.encode('ClipQR/2:relay:transcript:'),
    lp(Buffer.from(room, 'ascii')), lp(Buffer.from(offer, 'ascii')), lp(Buffer.from(answer, 'ascii'))
  );
  const salt = new Uint8Array(await subtle.digest('SHA-256', transcript));
  const receiveKey = await keyFor(secret, salt, 'pc_to_phone');
  const sendKey = await keyFor(secret, salt, 'phone_to_pc');
  const raw = Buffer.from(frameB64, 'base64url');
  const seq = raw.subarray(0, 8);
  const aad = concat(enc.encode(`ClipQR/2:relay:frame:${room}:pc_to_phone:`), seq);
  const plain = await subtle.decrypt({name: 'AES-GCM', iv: raw.subarray(8, 20), additionalData: aad}, receiveKey, raw.subarray(20));
  process.stdout.write(Buffer.from(plain).toString('utf8') + '\n');
  const outSeq = new Uint8Array(8);
  const iv = new Uint8Array(12); iv.set(Buffer.from('1234567890ab', 'ascii'));
  const ct = new Uint8Array(await subtle.encrypt({
    name: 'AES-GCM', iv,
    additionalData: concat(enc.encode(`ClipQR/2:relay:frame:${room}:phone_to_pc:`), outSeq)
  }, sendKey, enc.encode('reply')));
  const reply = concat(outSeq, iv, ct);
  process.stdout.write(Buffer.from(reply).toString('base64url'));
})().catch(e => { console.error(e); process.exit(1); });
"""
        result = subprocess.run(
            [
                "node", "-e", script,
                SECRET.hex(), ROOM, offer, answer,
                base64.urlsafe_b64encode(frame).rstrip(b"=").decode(),
            ],
            capture_output=True, check=True, timeout=15,
        )
        lines = result.stdout.decode().splitlines()
        self.assertEqual(lines[0], "hello-from-python")
        reply = base64.urlsafe_b64decode(lines[1] + "=" * (-len(lines[1]) % 4))
        pc2 = RelayCipher(SECRET, ROOM, offer, answer, PC_TO_PHONE)
        self.assertEqual(pc2.open(reply), b"reply")


class PairingV2Tests(unittest.TestCase):
    def test_v2_url_aad_and_comparison_code(self):
        pairing = Pairing(ROOM, SECRET, protocol=2)
        url = pairing.url("https://clip.example")
        self.assertTrue(url.startswith("https://clip.example/#v=2&r="))
        self.assertNotIn("k=", url.split("/", 3)[2])
        box = pairing.seal("offer", "v=0\r\nfingerprint")
        self.assertEqual(pairing.open("offer", box), "v=0\r\nfingerprint")
        with self.assertRaises((InvalidTag, ValueError)):
            Pairing(ROOM, SECRET, protocol=1).open("offer", box)
        offer, answer = pairing.seal("offer", "a"), pairing.seal("answer", "b")
        material = f"ClipQR/2:{ROOM}:{offer}:{answer}".encode()
        expected = f"{int.from_bytes(hashlib.sha256(material).digest()[:4], 'big') % 1_000_000:06d}"
        self.assertEqual(pairing.code(offer, answer), expected)

    def test_hello_validation_and_relay_negotiation(self):
        hello = Hello(frozenset(("direct", "relay", "recovery")), HEX_A, HEX_B)
        message = hello.message()
        self.assertEqual(parse_hello(json.dumps(message)), hello)
        self.assertTrue(hello.relay_negotiated(hello))
        no_relay = Hello(frozenset(("direct", "recovery")), HEX_A, HEX_B)
        self.assertFalse(hello.relay_negotiated(no_relay))

        bad_messages = [
            "not json",
            "[]",
            json.dumps({**message, "extra": 1}),
            json.dumps({**message, "proto": 1}),
            json.dumps({**message, "proto": True}),
            json.dumps({**message, "op": "ready"}),
            json.dumps({**message, "features": []}),
            json.dumps({**message, "features": ["direct"]}),
            json.dumps({**message, "features": ["direct", "recovery", "relay", "relay"]}),
            json.dumps({**message, "features": ["direct", "recovery", "turn"]}),
            json.dumps({**message, "versions": {"protocol": HEX_A}}),
            json.dumps({**message, "versions": {"protocol": "A" * 64, "client": HEX_B}}),
            json.dumps({**message, "versions": {"protocol": HEX_A, "client": "short"}}),
            '{"op":"hello","op":"hello","proto":2,"features":["direct","recovery"],"versions":{"protocol":"'
            + HEX_A + '","client":"' + HEX_B + '"}}',
        ]
        for raw in bad_messages:
            with self.subTest(raw=raw), self.assertRaises(HelloError):
                parse_hello(raw)
        with self.assertRaises(HelloError):
            Hello(frozenset(("direct",)), HEX_A, HEX_B)
        with self.assertRaises(HelloError):
            Hello(frozenset(("direct", "recovery")), "short", HEX_B)


if __name__ == "__main__":
    unittest.main()
