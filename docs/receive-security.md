# Receive: self-hosting and security

Windows **Receive** uses the built-in default signaling server
(`https://clipqr-signal.grayfield-3920d90d.centralindia.azurecontainerapps.io`)
unless you set `CLIPQR_RECEIVE_ORIGIN` to a canonical HTTPS origin for a
service you operate. See [docs/verify.md](verify.md) for what the default
server handles, how to verify its served web files, and its limitations. Do not
point the override at an untrusted service.

## Configure one self-hosted endpoint

The signaling server serves the phone sender, `/check`, and WSS rendezvous
endpoint from the same process. `/relay` on that origin provides the v2
encrypted fallback; it is not TURN and stores no content. Use one instance:
pairing rooms and rate counters are in memory, so multiple instances do not
share state. Keep the process, service account, DNS, firewall, certificate,
and private key under your control.

Install Python and `uv`, then run from the repository root (or use an
equivalent supervised service command):

```sh
uv run --no-project --isolated --with-requirements signaling/requirements.txt \
  python -B signaling/server.py --origin https://clip.example \
  --host 0.0.0.0 --port 8443 \
  --cert /etc/clipqr/fullchain.pem --key /etc/clipqr/privatekey.pem
```

Replace the example hostname and certificate paths with your own. The
certificate must be valid for the exact public origin. The origin must be
canonical `https://host[:port]`, without a path, query, or fragment. Keep this
HTTPS listener reachable by the phone and desktop; do not expose a separate
plain-HTTP listener. If TLS terminates at a reverse proxy, configure it to
forward WebSocket upgrades, the exact `Host`, and `/relay` to the server's
HTTPS listener; the service does not trust forwarded headers. Avoid proxy logs
that retain client IPs if that matters to your privacy requirements.

Set `CLIPQR_RECEIVE_ORIGIN` to precisely the same origin on the Windows machine
before launching ClipQR, for example in PowerShell:

```powershell
$env:CLIPQR_RECEIVE_ORIGIN = "https://clip.example"
.\ClipQR.exe
```

For a packaged app, configure the environment in the launching user's
environment and restart the app. A different hostname, port, noncanonical URL,
or invalid TLS certificate will prevent setup/pairing. Do not use
`--dev-loopback` for LAN/public use; it is only for local testing. There is no
default public origin.

## Trust and privacy boundaries

- The signaling server serves the phone UI and forwards feature/version
  announcements, approval status, and encrypted offer/answer boxes.
  Signaling carries no file contents. Its
  process holds ephemeral room/rate-limit state in memory; restart drops
  active rooms.
- **Direct is preferred.** File/text transfer normally goes directly between
  the approved phone and PC over WebRTC on the selected on-link IPv4 subnet.
  No TURN, third-party relay, or cloud content storage is used.
- **Encrypted relay is an approved v2 fallback.** If direct cannot connect,
  relay is enabled, both peers negotiated the `relay` feature, and
  `direct_only` is not set, both peers use the same self-hosted origin's
  `/relay` WSS path. Relay carries only RelayCipher v2 frames: independent
  HKDF-SHA256 keys per direction, strict ordered AES-256-GCM, and transcript
  binding. The server forwards opaque frames verbatim, has no content keys,
  and stores/logs no content. It can still observe connection metadata such
  as IPs, timing, frame lengths, rooms, and version hashes.
  Set `CLIPQR_RECEIVE_DIRECT_ONLY=1` on Windows to disable relay.
  `CLIPQR_RELAY_CAP_BYTES` lowers the server's default ceiling of 1 GiB of raw relayed frame
  bytes per session across both directions (including recovery).
- **The server is a trusted availability and client-code source.** A
  compromised host could serve modified phone code, deny pairing/relay, or
  observe metadata. HTTPS protects transport to the host; RelayCipher protects
  relay content confidentiality/integrity, not availability or the phone UI.
  Do not mistake an encrypted relay for a direct route or for protection from
  a compromised PC, phone, browser, or operator.
- The pairing secret is in the QR URL fragment, and the user must compare the
  six-digit code and explicitly approve on the PC. Treat the QR and code as
  sensitive; only approve a phone you expect. Protocol v2 uses `proto=2`, a
  pre-offer feature `hello`, and SHA-256 version hashes; missing, malformed,
  or rejected negotiation fails closed with `VERSION_MISMATCH`. Pairing is
  one-use and one-phone. v1 and v2 messages/keys are never mixed.
- When the relay path is used, UI and status are always labeled
  **`Encrypted via server`**, never direct. Direct sessions use the direct
  label. Relay is still end-to-end encrypted; it is not direct.
- Received items are not automatically opened or copied to the clipboard.
  Review and explicitly use the available actions. Local transfer is not a
  public file-hosting feature.
- Self-hosting exposes a network-facing service, and optional relay consumes
  its bandwidth. Restrict reachability where practical, protect the TLS key,
  keep the host and dependencies updated, enforce the relay cap server-side,
  and do not mistake in-memory rate limits for strong abuse protection.
- No analytics, third-party upload host, TURN service, cloud content storage,
  or third-party relay is part of this receive path.

## Implemented policy and limits

The v2 wire contract, state table, RelayCipher specification, WebCrypto
pseudocode, and test vector are in
[receive-protocol-v2.md](receive-protocol-v2.md).

Pure v2 primitives now in the repository:

- `clipqr_receive/relay_crypto.py` — `RelayCipher` derives per-direction keys
  with HKDF-SHA256 from the 32-byte secret and the length-prefixed room/offer/
  answer transcript. A frame is `seq(8, big-endian) || nonce(12, random) ||
  AES-256-GCM ciphertext+tag`, with AAD binding room, sender direction, and
  sequence. Plaintext is at most 81,920 bytes (frame 36..81,956 bytes); empty
  plaintext is valid. Each direction has at most 65,536 frames, tracks nonces
  in memory to avoid reuse, and the receiver accepts strictly sequence
  0,1,2,... with no gaps, duplicates, or replay. Wrong direction, key,
  transcript boxes, sequence, length, or tag fails closed without advancing
  receive state. No secrets appear in `repr` or exceptions.
- `clipqr_receive/session.py` — pure `StateMachine(clock)` over `PREPARING`,
  `WAITING_FOR_PHONE`, `SIGNALING`, `AWAITING_APPROVAL`, `LINKING`, `READY`,
  `TRANSFERRING`, `RECOVERING`, and terminal `ENDED`. QR lifetime 120 s,
  approval 30 s, idle 15 min, session maximum 2 hours. Clock readings are
  monotonic-clamped and never extend a deadline. Network failure is debounced:
  at least 3 failures with at least 3 s between first and latest, reset by
  `NETWORK_OK`, a successful link, or authenticated recovery. An established
  session enters recovery on a sustained network failure. Interruption of `READY` allows at most 30 s
  of authenticated recovery; interruption of `TRANSFERRING` allows at most
  10 minutes and resumes only `TRANSFERRING`. Both are capped by remaining idle
  and session deadlines. Other states fail closed. `ENDED` is absorbing and
  keeps its first reason code from the closed set: `FIREWALL_OR_ISOLATION`,
  `NETWORK_CHANGED`, `PHONE_LEFT`, `SERVER_UNREACHABLE`, `VERSION_MISMATCH`,
  `APPROVAL_TIMEOUT`, `QR_EXPIRED`, `IDLE_TIMEOUT`, `SESSION_TIMEOUT`,
  `REJECTED`, `STOPPED`, `FAILED`, `INTERRUPTED`, `RELAY_CAP`, `EXPIRED`.

Server policy includes one-use rooms admitting a join for 120 seconds, at
most 1,000 live rooms, at most 30 connection attempts per direct client IP
per 60 seconds, and bounded WebSocket messages. Server limits are
process-local. Clients require explicit approval and use encrypted signaling
payloads. File chunks are capped at 16 KiB and SHA-256 is checked at
completion. The receive plan also calls for disk reservation, file/type
validation, partial-file cleanup, and content-safe staging. Treat those as
intended policy unless tests and release gates cover them; local unit checks
are not an external security audit.

## Deployment authorization

No live deployment is performed or authorized by this documentation or the
primitives implementation. Deploying a signaling/relay service, changing
live server configuration, publishing, or releasing requires separate
explicit user authorization. Do not deploy, handle real secrets, or use paid
services from this repository without that approval.

## Troubleshooting

- **“CLIPQR_RECEIVE_ORIGIN is empty” / invalid origin**: unset
  `CLIPQR_RECEIVE_ORIGIN` to use the built-in default server, or set it to
  an exact canonical `https://host[:port]` origin and restart ClipQR.
- **Phone page does not load / certificate warning**: confirm DNS, firewall,
  certificate hostname and chain, and that the phone can reach the configured
  HTTPS port. Do not bypass certificate validation.
- **Pairing does not complete**: open `/check` on the phone to verify the HTTPS
  endpoint, WSS upgrade, and browser capabilities. Ensure both devices can reach the same service
  for `/pair`, the proxy forwards WSS upgrades with the correct Host, and the
  service process is running. Check both peers support `proto=2` with required
  features; for `VERSION_MISMATCH`, update the mismatched software, refresh
  the phone page, and scan a new code.
- **Connection failure details**: use **Copy details** on the phone or Windows
  failure screen. Windows copies the latest redacted local events; the phone
  copies a reason code, build, protocol and transport. These actions do not
  include a comparison code, QR fragment or received contents.
  A service restart or expired/consumed QR requires a fresh pairing.
- **Transfer cannot start or stops**: keep the phone page open, check that PC
  and phone remain on the same physical LAN, and check Windows
  firewall/VPN/network isolation. Direct is tried first. If direct is
  unavailable, relay works only when configured, negotiated, and
  `direct_only` is false; verify the same origin serves `/relay`. Relay
  sessions must display **Encrypted via server**. Reaching the 1 GiB/session
  relay cap ends relay transfer; start a new session.
- **Unexpected code or phone**: reject the request and start a new pairing.
  Never approve based only on a QR scan.

## Validation and release gates

CI runs the root Python suite, isolated signaling tests, GNOME and mobile
Node tests, hash bundle checks, and scoped lint. The Windows build verifier
checks the onedir executable, standalone executable and extracted portable
ZIP. The signaling workflow verifies the image's `/version` manifest and served
assets on loopback before publishing. See `PROGRESS.md` for observed results.

For physical verification after the local gates pass and a matching server
build has been deployed:

1. On iOS Safari and Android Chrome, scan a new code on the same Wi-Fi, compare
   the digits, approve on Windows, and confirm the direct label. Send a link,
   a note and files; verify the files' hashes and that the PC only copies or
   opens a folder when its explicit actions are used.
2. With relay enabled, pair while the phone uses cellular data or an isolated
   guest network. Confirm **Encrypted via server** appears on both ends.
   Repeat with direct-only mode and confirm a clear direct-path failure.
3. During a file transfer, change the phone's network or background the sender
   for at least 30 seconds, then return. Confirm transfer recovery and compare
   the saved file's hash with the original. Repeat with cancel and check that a
   partial file is neither published nor left behind.
4. Stop from the tray and try again after locking or suspending Windows.
   Verify the old session is revoked and the next session needs a fresh code.
5. Open `/check` on both phone browsers and inspect the copied report for
   redaction. Test an incompatible phone page, verify refresh guidance, then
   open a fresh page and pair successfully.

Physical firewall/VPN routing, screen-reader use, sustained relay load, and
external security review are separate release gates.
