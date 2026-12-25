# Privacy and verification

This document explains what the ClipQR signaling/relay server handles, how to
check that the web files served by the live site match a specific commit in
[`Phil27-gotchu/Clip_qr`](https://github.com/Phil27-gotchu/Clip_qr), and what
that check does and does not prove.

- **Default Receive server:** `https://clipqr-signal.grayfield-3920d90d.centralindia.azurecontainerapps.io`
- **Currently deployed commit:** `86badd8596c03957b33001df49d355c47a80b871`
- **Server container image:** `ghcr.io/fenric-h0x/clipqr-signal` (built and pushed manually by the operator; no CI build/push/attestation)

---

## Direct vs. relay paths and encryption

Windows **Receive** uses the signaling server to pair your PC and phone:

1. **Pairing (`/pair`):** Your PC creates a random 32-hex room and generates a
   QR code URL containing `#v=2&r=<room>&k=<secret>`. The secret stays in the
   URL fragment (`#...`), which browsers do not send to the server in HTTP
   requests. WebRTC offers and answers are encrypted with AES-256-GCM using that
   secret before passing through `/pair`. You compare a six-digit verification
   code and explicitly approve on your PC.
2. **Direct transfer (preferred):** Files, links, and text go straight between
   phone and PC over WebRTC on the same Wi-Fi/LAN subnet. No file contents or
   filenames pass through the server.
3. **Encrypted relay fallback (`/relay`):** If a direct route fails and
   `CLIPQR_RECEIVE_DIRECT_ONLY` is not enabled, both peers connect to `/relay`
   on the same origin. Frames are end-to-end encrypted with **RelayCipher v2**
   (per-direction HKDF-SHA256 keys, AES-256-GCM, strict sequence numbering,
   transcript binding). The UI always labels this path
   **`Encrypted via server`**, never direct. Set
   `CLIPQR_RECEIVE_DIRECT_ONLY=1` on Windows to disallow relay.

---

## What the server can and cannot see (code audit of `signaling/server.py`)

| Category | What `signaling/server.py` actually does |
| --- | --- |
| **In memory** | **Pairing rooms** (max 1,000, 120 s TTL; 30 s after join / 35 s after answer in v2): room ID, protocol version, timestamps, peer WebSockets, hello/forward flags.<br>**Relay rooms** (default 64, max 1,024): room ID, `owner_ip` (client IP or rightmost `X-Forwarded-For` with `--behind-tls-proxy`), peer sockets, 64-hex challenges, bounded outbound queue of opaque encrypted binary frames (up to 64 frames / 512 KiB per peer while draining), byte counts, deadlines.<br>**Post-disconnect relay accounting** (`relay_usage`, up to `16 × max_relay_rooms`): room ID, bytes used, timestamps until 15 min idle or 2 h total.<br>**Rate limits & per-IP caps**: client IP → recent `/pair` & `/relay` timestamps (up to 4,096 IPs, 30 attempts / 60 s) and IP → active relay room IDs (max 8/IP).<br>**Static cache**: SHA-256 hashes of the 6 `mobile/` files and the SRI-injected `index.html`. |
| **Written to disk** | **Nothing** during normal operation. No database, upload folder, temp files, or log files. The Docker image runs Python with `-B` and `PYTHONDONTWRITEBYTECODE=1`. |
| **Logged by `server.py`** | `access_log=None` is passed to `web.run_app(...)` in all modes. `server.py` has no request, IP, room, filename, or payload logging (only a single startup print in `--dev-loopback` mode). |
| **Cannot see** | The QR fragment secret (`k`), decrypted WebRTC offer/answer SDP, decrypted relay payloads, file contents, or filenames (filenames are sent inside the encrypted channel). |
| **Can see (metadata)** | Client IP addresses (in memory for rate limiting / relay cap), connection timing, room IDs, protocol version hashes, and relay frame lengths / total relayed byte counts. Reverse proxies or hosting ingress can also log IPs unless disabled (see Azure setup using `--logs-destination none`). |

---

## Check the web files served by the live site

### Automated scripts

The scripts download all six served routes (`/`, `/check`, `/app.js`,
`/style.css`, `/hash.js`, `/check.js`) plus `/version`, read the exact git blob
bytes at the pinned commit (avoiding CRLF checkout mismatches — note that
`mobile/app.js` contains mixed LF/CRLF line endings), reproduce `server.py`'s
in-memory SRI injection for `/` (`index.html`), print `MATCH` or `MISMATCH` per
file, and fail on any missing, mismatched, or unexpected file.

PowerShell:

```powershell
.\scripts\verify-site.ps1 `
  -Url https://clipqr-signal.grayfield-3920d90d.centralindia.azurecontainerapps.io `
  -Commit 86badd8596c03957b33001df49d355c47a80b871
```

Bash / macOS / Linux:

```bash
./scripts/verify-site.sh \
  --url https://clipqr-signal.grayfield-3920d90d.centralindia.azurecontainerapps.io \
  --commit 86badd8596c03957b33001df49d355c47a80b871
```

Both scripts default to the live URL and deployed commit listed above, and
require a pinned 40-character commit SHA (never a floating branch name).
Whenever the server is deployed to a new commit, update the default commit SHA
in `scripts/verify-site.ps1`, `scripts/verify-site.sh`, `docs/verify.md`, and
`README.md` (or pass `-Commit` / `--commit` explicitly).

### Manual verification commands

If you prefer not to run the scripts:

```bash
SITE="https://clipqr-signal.grayfield-3920d90d.centralindia.azurecontainerapps.io"
COMMIT="86badd8596c03957b33001df49d355c47a80b871"

# 1. Inspect /version (self-reported by the server).
curl -fsS "$SITE/version"

# 2. Compare the 5 verbatim files against the exact git blobs at $COMMIT.
for pair in "check:check.html" "app.js:app.js" "style.css:style.css" "hash.js:hash.js" "check.js:check.js"; do
  route="${pair%%:*}"
  file="${pair##*:}"
  live=$(curl -fsS "$SITE/$route" | sha256sum | awk '{print $1}')
  repo=$(curl -fsS "https://raw.githubusercontent.com/Phil27-gotchu/Clip_qr/$COMMIT/mobile/$file" | sha256sum | awk '{print $1}')
  echo "$route: live=$live repo=$repo"
done
```

For `/` (`index.html`), `signaling/server.py` injects
`integrity="sha256-<base64>"` into `src="/app.js"` and `src="/hash.js"` in
memory, where `<base64>` is the base64-encoded binary SHA-256 of `mobile/app.js`
and `mobile/hash.js`. Its `/version` entry reports the hash of the unmodified
source `mobile/index.html`.

PowerShell equivalent for comparing one file:

```powershell
$site = "https://clipqr-signal.grayfield-3920d90d.centralindia.azurecontainerapps.io"
$commit = "86badd8596c03957b33001df49d355c47a80b871"
curl.exe -fsS "$site/app.js" -o live-app.js
curl.exe -fsS "https://raw.githubusercontent.com/Phil27-gotchu/Clip_qr/$commit/mobile/app.js" -o repo-app.js
Get-FileHash live-app.js, repo-app.js -Algorithm SHA256
```

*(Use `curl.exe` to save raw bytes; avoid piping PowerShell text decoding, which
can alter encoding or line endings.)*

---

## What a match does NOT prove

- A match proves **only** that the exact bytes you downloaded during that check
  matched the referenced commit.
- It does **not** prove what server code is running behind the URL or what the
  server stores in memory or logs.
- A dishonest server (or proxy/CDN) could serve genuine files to a verifier and
  modified files to a phone, or to you later.
- **Relay encryption depends on the served page being genuine.** If the server
  delivers tampered JavaScript to your phone, it could steal keys or content
  before encryption.
- `/version` is **self-reported** by the server. A compromised server can print
  any commit SHA and file hashes it wants.

---

## Container image status (no provenance attestation)

The live image at `ghcr.io/fenric-h0x/clipqr-signal` is built and pushed
**manually** by the operator. No CI/CD workflow builds, pushes, or attests it.

- There is **no** GitHub Actions build provenance attestation on the image.
- Even if an image had an attestation, it would not prove that the live server
  is actually running that image.
- Users cannot independently verify which Python code the live server runs.

If you want full control over the server code and image, **self-host it**.

---

## Manual build, push, and deploy-by-digest (operator steps)

Run these locally without storing registry tokens in the repo or CI. Authenticate
using your normal `docker login ghcr.io` and `az login` sessions first.

```powershell
# 1. Confirm clean commit and resolve its full 40-char SHA.
$sha = (git rev-parse HEAD).Trim().ToLowerInvariant()
$repo = "ghcr.io/fenric-h0x/clipqr-signal"

# 2. Build linux/amd64 image labelled with the exact source commit.
docker build --pull=false --platform linux/amd64 `
  -f signaling/Dockerfile `
  --build-arg "GIT_SHA=$sha" `
  --build-arg "VERSION=$sha" `
  -t "${repo}:${sha}" `
  .

# 3. Run local smoke check (optional helper: deploy/azure/deploy.ps1 -DryRun).
# Verify /healthz and /version match $sha and mobile/* hashes before pushing.

# 4. Push the commit-tagged image (uses your existing docker login session).
docker push "${repo}:${sha}"

# 5. Read the immutable pushed digest.
$digest = docker image inspect --format '{{json .RepoDigests}}' "${repo}:${sha}" |
  ConvertFrom-Json |
  Where-Object { $_ -like "${repo}@sha256:*" } |
  Select-Object -First 1

# 6. Deploy by immutable digest (never by floating :latest tag).
az containerapp update `
  --name clipqr-signal `
  --resource-group <your-resource-group> `
  --image $digest
```

See also [deploy/azure/README.md](../deploy/azure/README.md) for the scripted
`deploy.ps1` wrapper.

---

## Self-hosting

To avoid trusting the built-in server, run `signaling/server.py` yourself (one
instance, canonical HTTPS origin with a valid certificate, proxy access logging
disabled if you do not want IP logs). Full instructions are in:

- [signaling/README.md](../signaling/README.md) — local / VPS / reverse-proxy and Azure Container Apps setup.
- [deploy/azure/README.md](../deploy/azure/README.md) — digest-pinned Azure updates.
- [docs/receive-security.md](receive-security.md) — threat boundaries and operating limits.

Then point the Windows app at your own server:

```powershell
$env:CLIPQR_RECEIVE_ORIGIN = "https://clip.example"
.\ClipQR.exe
```

Unset `CLIPQR_RECEIVE_ORIGIN` to go back to the built-in default server.
