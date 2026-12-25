# ClipQR receive protocol (version 1)

This document describes legacy v1 pairing. Current clients use
[Receive protocol v2](receive-protocol-v2.md) for encrypted relay and recovery.
JSON object keys and values below are case-sensitive. Pairing room IDs
and transfer IDs are 32 lowercase hexadecimal characters. A transfer ID is
random and globally unique for the lifetime of a pairing.

## Pairing and signaling

The desktop generates a room ID from 16 random bytes and a 32-byte random
secret. Its QR/link URL is:

`https://<bare-origin>/#v=1&r=<room>&k=<secret>`

`room` and `secret` are lowercase hex (32 characters) and unpadded base64url
(43 characters), respectively. The fragment is local to the clients and is
not sent to the signaling service. Both clients connect to the service's
WebSocket endpoint `/pair` and send `{ "op": "create", "room": "<room>" }`
(desktop) or `{ "op": "join", "room": "<room>" }` (phone). After both are
ready, the service forwards `{ "op": "peer" }` to both. The desktop sends
`{ "op": "offer", "box": "<box>" }`; the phone replies with
`{ "op": "answer", "box": "<box>" }`. Signaling is consumed once the answer
has been delivered; implementations must not reuse a pairing for another
offer/answer exchange.

For either SDP operation, encode the exact SDP string as UTF-8, including its
DTLS fingerprints; its encoded size must not exceed 48,000 bytes. Encrypt with
AES-256-GCM using the raw 32-byte secret, a fresh random 12-byte IV, and UTF-8
AAD `ClipQR/1:<room>:<op>` where `<op>` is exactly `offer` or `answer`.
`box` is unpadded, canonical base64url of `IV || ciphertext || 16-byte tag`.
The six-digit human verification code is the first four bytes of
`SHA-256(UTF8("ClipQR/1:<room>:<offer_box>:<answer_box>"))`, interpreted as an
unsigned big-endian integer, modulo 1,000,000, left-padded with zeroes. Compare
the code on both clients before approving the connection.

## Data channel

After approval, use one reliable, ordered RTCDataChannel named `clipqr-v1`.
There are no application messages before PC approval. The PC (desktop
controller) then sends `{ "op": "ready" }`.

The phone sends clipboard text as `{ "op": "text", "id": "<id>",
"text": "<text>" }`, or starts a file batch with
`{ "op": "batch", "id": "<batch-id>", "files": [{ "id": "<file-id>",
"name": "<name>", "size": <integer> }] }`. IDs are lowercase random hex32;
all IDs, including batch and file IDs, are distinct within the pairing. File
sizes are non-negative byte counts.

The PC acknowledges text with `{ "op": "saved", "id": "<text-id>" }`. For
each file, the PC sends `{ "op": "accept", "id": "<file-id>", "offset": 0 }`.
The phone then sends raw binary channel messages of at most 16,384 bytes,
sequentially from that offset. The phone ends the file with
`{ "op": "finish", "id": "<file-id>", "sha256": "<lowercase-hex-sha256>" }`.
After verifying and saving each file, the PC sends `saved` for that file ID.
The PC reports `{ "op": "progress", "id": "<file-id>", "offset": <integer> }`
at each additional 256 KiB received. After all files are saved, the PC sends
`{ "op": "done", "id": "<batch-id>" }`.

Either peer can cancel a whole batch with `{ "op": "cancel",
"id": "<batch-id>" }`. The receiver aborts any staged file and echoes the same
packet as the cancellation acknowledgement. A sender must wait for that
matching acknowledgement before allowing a retry; if it does not arrive within
a bounded timeout, the sender must fail closed and require a new pairing. The
PC can terminate a request or batch with
`{ "op": "error", "id": "<request-or-batch-id>", "message": "<reason>" }`.
Either peer can close the session with `{ "op": "bye" }`. Resume and
reconnection are not supported: interruption of this data channel interrupts
the transfer; do not continue it on another channel or pairing.
