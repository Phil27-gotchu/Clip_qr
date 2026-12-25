# Changelog

All notable changes on `mobile-to-pc-with-security-audit` relative to `main`.

## Phone-to-PC Receive Feature
- Added opt-in Windows **Receive** (`clipqr_receive/`), disabled unless `CLIPQR_RECEIVE_ORIGIN` points to a trusted HTTPS signaling service.
- Implemented encrypted v2 pairing & transfer protocol (`docs/receive-protocol-v2.md`): 256-bit QR fragment secret, AES-GCM encrypted signaling descriptions, 6-digit verification code, explicit PC approval, single-phone sessions, and immediate revocation on stop.
- Added direct WebRTC DataChannel transport with a bundled Go `pion/webrtc/v4` sidecar (`native/clipqr-rtc/`, compiled with Go `1.26.12` to `clipqr_receive/bin/clipqr-rtc.exe`) and encrypted fallback relay (`signaling/server.py`, `mobile/`).
- Added per-transfer PC **Accept / Decline** controls, optional **Remember this phone** (Windows DPAPI + ECDSA P-256), private staging with atomic commit and Windows Mark-of-the-Web (MOTW), 30-item memory-only session history, and privacy-preserving notifications.
- Added Windows 11 DWM chrome polish, custom connected tray menu, and `--debug` redacted diagnostics (`clipqr_receive/debug.py`).

## Other Features and Fixes
- Added Windows system-tray and standalone GUI launchers (`clipqr_tray.py`, `clipqr_gui.py`, `clipqr_gui.pyw`, `ClipQR.cmd`) with light/dark theme support and DPI-aware custom-drawn Tk controls.
- Updated `clipqr` CLI with adaptive physical Windows LAN adapter ranking, 128-bit share tokens, safe download headers (`Content-Disposition`, `X-Content-Type-Options: nosniff`), `404` on unsupported HTTP methods, and cancelable internet uploads.
- Added Windows packaging (`packaging/windows/`), bundled SVG/PNG UI glyphs (`resources/windows/`), and self-hosting Azure Container Apps deployment guide (`deploy/azure/`).
- Fixed cross-thread `Tcl_AsyncDelete` crash by clearing `Action <-> ImageTk.PhotoImage` reference cycles in `Action.destroy()` (`clipqr_style.py`) and collecting Tk references on the main thread in test teardown.
- Fixed `websockets` v14+ connection liveness detection (`RelayLink`), thread-safe `asyncio.Event` wakeups, stuck `_publication_blocked` / semaphore leak paths, and bounded 15 s ICE gathering in the native Go sidecar.

## Security Fixes
- **Signaling relay limits:** separated active `relay_rooms` from cumulative byte-cap accounting (`relay_usage`), tracked `owner_ip` across disconnects, added `RELAY_MAX_ROOMS_PER_IP = 8`, periodic background sweep, nested `try/finally` cleanup with `return_exceptions=True`, close code `1013` on capacity, and multi-header rightmost `X-Forwarded-For` handling when `trust_proxy_ip=True`.
- **File validation:** added PDF hex-escape name decoding, linear balanced-dictionary streaming `/ObjStm` inspection (`1024` streams, `4 MiB`/stream, `16 MiB` total, `50:1` ratio limit above `1 MiB` inflated), and expanded RTF `\fldinst` / `\objclass` / `\objocx` / `\template` checks.
- **Trust storage & mobile client:** added `threading.RLock()`, unique temp file + `flush()` + `os.fsync()` + `os.replace()`, strict corrupt-JSON guard on write paths with visible UI recovery notice, and gated mobile `trust_offer` on `ready === true` with a 32-byte decoded secret.
- **Go toolchain & dependencies:** upgraded `native/clipqr-rtc` to Go **`1.26.12`**, `golang.org/x/net v0.56.0`, `golang.org/x/crypto v0.53.0`, and `golang.org/x/sys v0.46.0` (passing `govulncheck@v1.1.4`).

## Performance and Memory
| Change | Before | After |
|---|---|---|
| Storage staging write buffer (`256 KiB`, `32 MiB` in `2,048 × 16 KiB`) | `79.5 ms` (`402.3 MB/s`) | **`53.8 ms` (`595.0 MB/s`)** (+47.9% MB/s) |
| SCTP inbound reassembly tracking (`500` fragmented chunks) | `13.33 ms` | **`0.13 ms`** (102× faster) |
| Go binary frame flush coalescing (`2,000 × 16 KiB` to `io.Discard`) | `1,180,260 ns/op` | **`1,096,118 ns/op`** (-7.1%; ~4× fewer pipe flushes) |
| PDF validation (`10 MiB × 5`, clean / invalid header) | `271.4 ms` / `286.1 ms` | **`71.6 ms` / `14.6 ms`** (3.8× / 19.6× faster) |
| Signaling `GET /` cached SRI-injected `index.html` (`500` reqs) | `682.7 ms` (`732 req/s`) | **`552.2 ms` (`906 req/s`)** (+23.8% req/s) |
| Signaling `100` concurrent paired relay rooms | — | RSS `43.3 MiB` → **`75.4 MiB` peak** (+32.1 MiB) |
| `30`-cycle transfer soak (15 OK, 8 cancel, 7 hash-mismatch) | — | Cycle 1: `26.7 MiB / 1 thr / 156 hdl` → Cycle 30: **`26.8 MiB / 1 thr / 156 hdl`** |

Also switched mobile `verifyClientAssets()` to concurrent `Promise.all`, shared a single `<Destroy>` dispatcher on `root` in `clipqr_receive/windows.py`, closed IndexedDB handles after transactions, added `pagehide` cleanup, retained background task refs, and closed handles/subprocesses on partial init errors.

## Behaviour Changes
- Signaling relay returns WebSocket close code **`1013`** on global or per-IP capacity; the mobile client displays *"Relay busy, retrying…"* and retries within its deadline.
- `TrustStore.save()` / `remove()` refuse to overwrite corrupted `trusted_devices.json` and raise `ValueError`; the Receive UI displays a recovery notice.
- Pre-confirmation mobile relay retries are bounded by a 60 s deadline.
- PDFs with `/ObjStm` streams exceeding the streaming limits or containing malformed deflate data are rejected with a clear user-facing message.

## Testing and NOT VERIFIED
- **Passed:** Root Python suite (**231+ / 231+**; 5/5 consecutive runs), signaling suite (**24 / 24**), mobile JS (**4 / 4**), GNOME JS (**7 / 7**), `ruff check clipqr_receive signaling`, bounded PDF fuzzer (**250 cases**, `0.019 s`, `0` unexpected exceptions), and GitHub Actions `Native RTC` (`go mod verify`, `go vet`, `go test -race`, `govulncheck@v1.1.4` all **success**).
- **NOT VERIFIED:**
  - Inno Setup `.iss` installer (`ISCC.exe` unavailable locally).
  - Physical iPhone Safari / Android Chrome transfers on real Wi-Fi, VPN, firewall, and guest-network setups.
  - External security review.
