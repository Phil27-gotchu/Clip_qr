# ClipQR receive protocol v2

This is the wire contract for protocol version 2. It supersedes version 1 only
when both peers negotiate `proto=2`; v1 and v2 messages, keys, and URLs are
never mixed. JSON is UTF-8 with case-sensitive keys and string values. IDs,
batch IDs, file IDs, and rooms are 32 lowercase hexadecimal characters. The
pairing secret is 32 random bytes, encoded as unpadded base64url (43 ASCII
characters).

## Version negotiation and pairing

The desktop creates a room and secret and shows:

`https://<canonical-origin>/#v=2&r=<room>&k=<secret>`

The fragment stays local to the browser and is removed after consumption.
Only the self-hosted WSS service origin configured by
`CLIPQR_RECEIVE_ORIGIN` is used. Every `/pair` text message, including
`create`, `join`, `ready`, `peer`, `hello`, `offer`, `answer`, `approved`,
`rejected`, and `error`,
carries `"proto": 2`. A missing or other value is rejected; the client closes
the socket and ends with `VERSION_MISMATCH`. The server must enforce the same
rule and forward the field unchanged.

After both peers are present and the server sends `peer`, each peer sends one
feature hello before any SDP box is accepted:

```json
{"op":"hello","proto":2,
 "features":["direct","relay","recovery"],
 "versions":{"protocol":"<64 lowercase hex>","client":"<64 lowercase hex>"}}
```

`features` contains unique strings from exactly `direct`, `relay`, and
`recovery`. Both peers must advertise `direct` and `recovery`. `relay` is
negotiated only when both advertise it. `versions` has exactly the two
lowercase-hex SHA-256 fields: `protocol` hashes the UTF-8 compatibility
identifier `ClipQR/2:receive:2026-12-24`; `client` identifies the desktop or
mobile implementation. Change the identifier on an incompatible wire change.
Each peer validates the schema and requires the same `protocol` hash before
offer/answer. A mismatch ends pairing with `VERSION_MISMATCH`; refresh the phone
page and scan a new code after updating. The phone checks `/version` to detect
an unsupported server or stale web assets. The server publishes the commit build
identifier when deployed and SHA-256 hashes of the static source files;
integrity attributes on the served page bind its scripts to those bytes. Hashes
do not replace the six-digit comparison.

For either SDP operation, encode the exact SDP string as UTF-8 (at most 48,000
bytes, including DTLS fingerprints). Encrypt with AES-256-GCM using the raw
32-byte pairing secret, a fresh random 12-byte IV, and AAD
`ClipQR/2:<room>:<op>` (`<op>` is `offer` or `answer`). `box` is unpadded
canonical base64url of `IV || ciphertext || 16-byte tag`. The six-digit
verification code is the first four bytes of
`SHA-256(UTF8("ClipQR/2:<room>:<offer_box>:<answer_box>"))`, interpreted as
an unsigned big-endian integer modulo 1,000,000, left-padded with zeroes.
Both devices show the code. The user compares and explicitly approves on the
PC within 30 seconds; the phone never types a challenge. An authenticated
empty SDP string indicates that side cannot negotiate direct. Keep the v2
signaling socket until the desktop forwards `approved` or `rejected` (both
carry `proto:2`); forwarding `approved` does not authorize application data.
Pairing rooms and boxes are one-use and signaling must not carry file bytes.

## Path selection, labels, and limits

After approval, the PC enters `LINKING`. Direct is the preferred path: use one
reliable, ordered WebRTC data channel named `clipqr-v2`, with ICE restricted
to host candidates on the selected on-link IPv4 subnet and no TURN or STUN
servers. Allow up to eight seconds after approval for direct establishment.

If direct cannot connect, automatically fall back to the relay only when all
of these hold: both hellos advertised `relay`, relay is enabled in
configuration, and `direct_only` is false. With `direct_only` true the relay
is never opened and direct failure ends the session closed. `relay_cap`
defaults to and may never exceed 1 GiB (1,073,741,824 bytes) of raw relayed
frame bytes per session across both directions, including recovered relay
traffic; the server enforces the same cap. The cap is not extended by
recovery.

The relay is the self-hosted service from `CLIPQR_RECEIVE_ORIGIN`; there is no
TURN, third-party relay, or cloud content storage. Relay traffic is always
labeled **`Encrypted via server`** in the UI and session status. A relayed
session is never labeled direct or `Encrypted direct transfer`. The direct
path uses the direct label. The server sees connection metadata, timing, and
frame lengths, but only opaque ciphertext.

### RelayCipher v2

Directions are exactly `pc_to_phone` and `phone_to_pc`. An endpoint creates
`RelayCipher(secret, room, offer_box, answer_box, send_direction)`; its
receive direction is the opposite direction's key. Let `LP(x)` be
`uint32_be(len(x)) || x`:

```text
transcript = UTF8("ClipQR/2:relay:transcript:") || LP(room) || LP(offer_box) || LP(answer_box)
             || LP(pc_challenge) || LP(phone_challenge)
salt       = SHA-256(transcript)                         # 32 bytes
key(d)     = HKDF-SHA256(ikm=secret, salt=salt, info=UTF8("ClipQR/2:relay:key:" || d), length=32)
AAD(d,seq) = UTF8("ClipQR/2:relay:frame:" || room || ":" || d || ":") || uint64_be(seq)
frame      = uint64_be(seq) || nonce[12] || AES-256-GCM(key(d), nonce, plaintext, AAD(d,seq))
```

`d` is the sender's direction (`pc_to_phone` for PC-to-phone frames and
`phone_to_pc` for phone-to-PC frames); the receiver decrypts with that same
`d` and its receive key. `nonce` is random 12 bytes. The plaintext must be at
most 81,920 UTF-8/raw bytes; a frame is 36..81,956 bytes. Empty plaintext is
valid. Each direction permits at most 65,536 frames; the sender counts from
sequence 0 and refuses to seal after that, tracking used nonces in memory,
drawing fresh nonces on collision, and failing closed if 16 attempts cannot
produce an unused nonce. The receiver accepts strictly sequence 0,
1, 2, ... with no gaps, duplicates, or replay; it rejects duplicate nonces,
checks sequence before decryption, and advances state only after successful
authentication. Any wrong key, direction, transcript box, AAD, sequence,
length, or tag fails closed and leaves receive state unchanged. The sender
must never reuse a `(key, nonce)` pair or reset a direction's sequence under
an existing key. Each fresh bind uses separate keys derived with both peers'
fresh random challenges; each sequence starts at zero under those new keys.

Relay wire: each endpoint opens WSS `/relay` on the same origin with
`{"op":"relay_bind","proto":2,"room":"<room>","side":"pc"|"phone","challenge":"<64 lowercase hex>"}`
as its first text message. The challenge is 32 fresh random bytes encoded as
lowercase hex; use that ASCII encoding in the transcript. Pairing one PC and one
phone, the server sends each
`{"op":"relay_ready","proto":2,"cap":1073741824,"challenge":"<other endpoint's challenge>"}`,
then forwards each binary WebSocket message verbatim. One binary message is
one RelayCipher frame. The server uses bounded forwarding queues and does not
retain or log frame content. A malformed bind, additional peer, application
text, over-limit frame, or slow recipient closes the affected connection.
Once relaying, a socket drop closes both endpoints; both can bind again with
fresh challenges. Close code `4001` means the byte cap was reached. The server
keeps cap counters for the room's lifetime; clients also keep their counters
across service restarts. Routing, approval notifications, and challenges from
the server do not authenticate either peer; an encrypted ping/pong proves
possession of the current relay keys.

A relayed application payload starts with one kind byte: `0x01` followed by
UTF-8 JSON control text, or `0x02` followed by a raw binary file chunk. The
kind byte plus payload must fit the 81,920-byte plaintext cap. Direct-channel
messages remain native WebRTC text and binary messages. Unknown kind bytes
fail closed.

### Application messages

The PC sends `{"op":"ready","link":"direct"|"relay","recovered":false|true}`
only over an authenticated path after approval. Either peer can send
`{"op":"ping","id":"<32 lowercase hex>"}` and answer with the same ID in
`pong`. Pings keep track of liveness without resetting the application idle
deadline. A phone `bye` ends the session; the PC can send
`{"op":"ended","reason":"<reason code>"}` before closing.

Transfer controls retain v1 shapes (`text`, `batch`, `saved`, `accept`,
`finish`, `progress`, `done`, `cancel`, `error`) and 16,384-byte chunks.
Cancel requires a matching acknowledgment before retry. On an authenticated
recovery, the phone sends `{"op":"resume","id":"<file ID>","offset":<sent bytes>}`.
The PC replies with `accept` containing that ID, the committed `offset` and
`prefix_sha256`. The phone verifies the hash against the original file prefix
before sending from that offset. For a file already published, the PC replays
the matching `saved`, and `done` if its batch is complete. Neither publishes
an item twice nor treats an incomplete file as complete. Cancel, rejection,
and terminal session end abort staged data; recoverable disconnection keeps
the current part only during the bounded recovery window.

## Session state policy

`clipqr_receive/session.py` implements this pure state machine with an
injected monotonic clock. States are `PREPARING`, `WAITING_FOR_PHONE`,
`SIGNALING`, `AWAITING_APPROVAL`, `LINKING`, `READY`, `TRANSFERRING`,
`RECOVERING`, and terminal `ENDED`. `ENDED` is absorbing: later events keep
the first reason. Clock readings that move backwards are clamped to the last
reading and never extend a deadline.

| Event | From -> To / result |
|---|---|
| `QR_READY` | `PREPARING -> WAITING_FOR_PHONE`, QR deadline +120 s |
| `PHONE_JOINED` | `WAITING_FOR_PHONE -> SIGNALING` |
| `SIGNALING_COMPLETE` | `SIGNALING -> AWAITING_APPROVAL`, approval deadline +30 s |
| `APPROVED` | `AWAITING_APPROVAL -> LINKING` (only before deadline) |
| `REJECTED` | `AWAITING_APPROVAL -> ENDED(REJECTED)` |
| `LINKED` | `LINKING -> READY`, idle deadline +15 min |
| `TRANSFER_STARTED` | `READY -> TRANSFERRING`, idle deadline +15 min |
| `TRANSFER_FINISHED` | `TRANSFERRING -> READY`, idle deadline +15 min |
| `DISCONNECTED` | `READY -> RECOVERING` (30 s) or `TRANSFERRING -> RECOVERING` (10 min); repeated while recovering never extends the deadline |
| `RECOVERY_AUTHENTICATED` | `RECOVERING ->` interrupted state, idle deadline reset; caller must authenticate first |
| `RECOVERY_FAILED` | `RECOVERING -> ENDED(INTERRUPTED)` |
| `ACTIVITY` | `READY`/`TRANSFERRING` only; resets idle deadline |
| `NETWORK_FAILURE` | records a failure; stays unless debounce fires |
| `NETWORK_OK` | clears network failures; stays |
| `PHONE_LEFT` | any nonterminal -> `ENDED(PHONE_LEFT)` |
| `FAIL` | any nonterminal -> `ENDED(reason)`, default `FAILED` |
| `STOP` | any nonterminal -> `ENDED(STOPPED)` |

Deadlines are checked before each event and by `check_timeouts()`: session
hard maximum 2 hours from start (`SESSION_TIMEOUT`, always applied first);
QR 120 seconds in `WAITING_FOR_PHONE` (`QR_EXPIRED`); approval 30 seconds in
`AWAITING_APPROVAL` (`APPROVAL_TIMEOUT`); idle 15 minutes in `READY` or
`TRANSFERRING` (`IDLE_TIMEOUT`). Network failures must reach at least 3
failures since the last `NETWORK_OK`/successful link/recovery with at least
3.0 seconds between the first and latest failure. An established session then
enters recovery with `NETWORK_CHANGED` as the default expiry reason. A
sustained change before linking ends the attempt; three quick failures do not.

Recovery is allowed only after an established session was interrupted.
`READY` interruption gets 30 seconds (no active transfer); `TRANSFERRING`
interruption gets 10 minutes, and only that state may resume into
`TRANSFERRING`. Either window is capped by the remaining idle and 2-hour
session deadlines; expiry ends with `IDLE_TIMEOUT` or `SESSION_TIMEOUT` when
those caps bind, otherwise `INTERRUPTED`. Interruption in other states fails
closed. Recovery never extends the session cap or the 1 GiB relay cap and
never resets a sequence under the same relay key. Reason codes include
`FIREWALL_OR_ISOLATION`, `NETWORK_CHANGED`, `PHONE_LEFT`,
`SERVER_UNREACHABLE`, `VERSION_MISMATCH`, `APPROVAL_TIMEOUT`, `QR_EXPIRED`,
`IDLE_TIMEOUT`, `SESSION_TIMEOUT`, `REJECTED`, `STOPPED`, `FAILED`,
`INTERRUPTED`, `RELAY_CAP`, and `EXPIRED`.

## WebCrypto relay pseudocode and vector

Browser WebCrypto performs the same HKDF extract/expand and AES-GCM:

```js
const enc = new TextEncoder();
const join = (...parts) => {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0; for (const p of parts) { out.set(p, at); at += p.length; }
  return out;
};
const lp = b => {
  const h = new Uint8Array(4); new DataView(h.buffer).setUint32(0, b.length);
  return join(h, b);
};
const be64 = n => {
  const b = new Uint8Array(8); new DataView(b.buffer).setBigUint64(0, BigInt(n));
  return b;
};
const transcript = join(enc.encode("ClipQR/2:relay:transcript:"),
  lp(enc.encode(room)), lp(enc.encode(offerBox)), lp(enc.encode(answerBox)),
  lp(enc.encode(pcChallenge)), lp(enc.encode(phoneChallenge)));
const salt = new Uint8Array(await crypto.subtle.digest("SHA-256", transcript));
const base = await crypto.subtle.importKey("raw", secret, "HKDF", false, ["deriveKey"]);
async function keyFor(d) {
  return crypto.subtle.deriveKey(
    {name:"HKDF", hash:"SHA-256", salt, info:enc.encode("ClipQR/2:relay:key:" + d)},
    base, {name:"AES-GCM", length:256}, false, ["encrypt", "decrypt"]);
}
// seq is a Number 0..65535; nonce is 12 random bytes; aad = prefix bytes || 8-byte BE seq
const prefix = enc.encode("ClipQR/2:relay:frame:" + room + ":" + senderDirection + ":");
const aad = join(prefix, be64(seq));
const ct = await crypto.subtle.encrypt(
  {name:"AES-GCM", iv:nonce, additionalData:aad, tagLength:128}, key, plaintext);
// frame = join(be64(seq), nonce, new Uint8Array(ct)); receive with the key for the
// sender's direction, require seq === nextReceiveSeq, AAD/decrypt success, then
// nextReceiveSeq++ (never increment on failure).
```

Base framing vector (synthetic values, without per-connection challenges): `secret` =
`000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f`,
`room` = `00112233445566778899aabbccddeeff`, `offer_box` = `b2ZmZXItYm94`,
`answer_box` = `YW5zd2VyLWJveA`; sequence 0, nonce
`000102030405060708090a0b`, plaintext UTF-8 `ClipQR relay v2 test vector`,
sender direction `pc_to_phone`; `salt` =
`bf86f99439bf8ddb86f332235d19d8fc5cadf22790b2dc8fc37834904c7ab0b0`;
`key(pc_to_phone)` =
`beeba67357e81d01dceee60cfe7cc113cbefb92fee169da843089fa5ccf9f0ec`;
`key(phone_to_pc)` =
`effa51522d4b9889ef9f3293b92a4b1fe8c85acad2111b3082f99bbdccf9e557`;
AAD hex =
`436c697051522f323a72656c61793a6672616d653a30303131323233333434353536363737383839396161626263636464656566663a70635f746f5f70686f6e653a0000000000000000`;
frame hex =
`0000000000000000000102030405060708090a0bbbce66ca05fe41268847b0feae3dd704453a37e27c639c9078b378ab1ab0330c9eadda48890700898a20bb`.
Node WebCrypto derives `key(pc_to_phone)` and decrypts this frame to the exact
plaintext; the phone endpoint's receive key is `key(pc_to_phone)`.

