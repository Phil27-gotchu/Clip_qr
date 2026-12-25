# ClipQR

Share clipboard text, a single file, or Wi-Fi credentials with a phone via QR
code. Windows also supports phone-to-PC **Receive** over WebRTC (direct LAN
preferred, encrypted relay fallback).

Based on [gnome-shell-extension-clipqr](https://github.com/drien/gnome-shell-extension-clipqr),
adapted for GNOME Shell 45–51 and extended with a cross-platform CLI and
Windows tray app.

![ClipQR screenshot](https://github.com/user-attachments/assets/d9ab510f-1a98-40f5-ae3f-49b7b999c900)

## Download

Download release files and `SHA256SUMS` from
[Phil27-gotchu/Clip_qr Releases](https://github.com/Phil27-gotchu/Clip_qr/releases):

- `ClipQR-Setup-<version>-x64.exe` — Windows per-user installer (optional startup, off by default)
- `ClipQR-Standalone-<version>-x64.exe` — Windows single-file executable
- `ClipQR-Portable-<version>-x64.zip` — Windows portable archive (extract all, run `ClipQR.exe`)
- `clipqr@phil27-gotchu.shell-extension.zip` — GNOME Shell 45–51 extension
- `SHA256SUMS` — SHA-256 checksums for all release files

> **Unsigned builds:** Windows installers and executables are not code-signed.
> Windows SmartScreen may show a warning. Check `SHA256SUMS` after downloading.

## Quick start

**GNOME Shell (45–51):**

```bash
gnome-extensions install --force ./clipqr@phil27-gotchu.shell-extension.zip
gnome-extensions enable clipqr@phil27-gotchu
```

**Windows (10/11):** run `ClipQR.exe` (or the installer), then click the tray
icon. From source:

```powershell
python -m pip install -r requirements-windows.txt
python .\clipqr_tray.py
```

**Linux / macOS / Windows CLI:**

```bash
python3 ./clipqr                              # clipboard text or single copied file
python3 ./clipqr --text "https://example.com" # explicit text
python3 ./clipqr --file ./document.pdf        # local LAN share (up to 200 MiB)
python3 ./clipqr --online ./document.pdf      # third-party HTTPS upload (up to 2 GB)
python3 ./clipqr --wifi                       # active Wi-Fi QR (Linux + nmcli only)
```

Full platform notes (Wayland, X11, macOS, Windows launchers, firewall tips) are
in [docs/usage.md](docs/usage.md).

## Privacy and verification

- **Clipboard:** read only when you open the GNOME menu, click **Clipboard** in
  the Windows tray, open the standalone window / press F5, or run `clipqr` with
  no arguments. Never uploaded automatically.
- **Local sharing:** serves one random HTTP link on your LAN (up to 200 MiB).
  Traffic is **unencrypted**; anyone with the link can download while sharing.
- **Internet sharing:** opt-in only. Uploads over HTTPS to a third-party host;
  anyone with the link can download it, and quitting cannot delete already
  accepted files. See [docs/internet-sharing.md](docs/internet-sharing.md).
- **Windows Receive (default server):** uses
  `https://clipqr-signal.grayfield-3920d90d.centralindia.azurecontainerapps.io`
  unless overridden with `CLIPQR_RECEIVE_ORIGIN`. Direct WebRTC is preferred;
  fallback `/relay` uses end-to-end **RelayCipher v2** (labelled
  `Encrypted via server`). Set `CLIPQR_RECEIVE_DIRECT_ONLY=1` to disable relay.
- **What the server sees & limits:** client IPs are held in memory for rate
  limiting and relay room caps (no disk writes, `access_log=None`), and opaque
  encrypted signaling/relay frames are forwarded. Because the server image at
  `ghcr.io/fenric-h0x/clipqr-signal` is built manually with **no provenance
  attestation**, and `/version` is self-reported, users cannot verify what
  server code runs. To check the served web files against commit
  `86badd8596c03957b33001df49d355c47a80b871`:

```powershell
.\scripts\verify-site.ps1
```

```bash
./scripts/verify-site.sh
```

The default pinned commit in both scripts changes with every server deploy (pass
`-Commit` / `--commit` to check another commit). See
[docs/verify.md](docs/verify.md) for what a match does and does **not**
prove, manual verification commands, and self-hosting.

**Default server cost safeguard:** the built-in Azure Container Apps instance
scales to zero (`--min-replicas 0`, `--max-replicas 1`), so cold starts can take
up to 30 seconds. For ongoing hosting, configure an Azure Cost Management budget
alert alongside the server's `CLIPQR_RELAY_CAP_BYTES` and
`CLIPQR_RELAY_MAX_ROOMS` limits.

## Supported platforms

| Platform | Interface | Clipboard tools | Wi-Fi QR | Receive |
| --- | --- | --- | --- | --- |
| GNOME Shell 45–51 | Shell extension | Built in | `nmcli` | — |
| Linux (KDE, XFCE, Hyprland, Sway, etc.) | `clipqr` CLI | `wl-clipboard` (Wayland) / `xclip` (X11) | `nmcli` | — |
| Windows 10 / 11 (x64) | Tray app, GUI, CLI | Built in (`Get-Clipboard` for CLI) | Windows WLAN (GUI) | Yes |
| macOS | `clipqr` CLI | `pbpaste` / `osascript` (built in) | — | — |

## Limits

- Shares one regular file at a time (multiple files or folders do not create a
  file QR). Local limit: 200 MiB; internet limit: up to 2 GB (varies by host).
- Terminal QR output needs a UTF-8 terminal with block-character support (e.g.
  Windows Terminal).
- Very long clipboard text may exceed QR capacity.
- Local sharing and direct Receive require both devices to reach each other on
  the same LAN (firewalls, VPNs, or router isolation may block connections).

## Build from source

**Windows packages** (x64, Inno Setup 6 required for installer):

```powershell
python -m pip install -r requirements-windows.txt
.\packaging\windows\build.ps1 -Target all -Version 1.2.3
```

Outputs are written to `dist/`. Use `-Target portable` to skip Inno Setup.
Release builds in CI also compile `native/clipqr-rtc` with Go `1.26.12` from
source before packaging (`clipqr_receive/bin/clipqr-rtc.exe` remains committed
for local source runs and tests).

**GNOME Shell extension zip:**

```bash
gnome-extensions pack --force --extra-source=vendor --extra-source=resources .
```

**Tests:**

```bash
python3 -B -m unittest discover -s tests -v
node --experimental-vm-modules --test tests/test_gnome_online.mjs
node --test tests/test_receive_mobile.mjs
uv run --no-project --isolated --with-requirements signaling/requirements.txt \
  python -B -m unittest discover -s signaling/tests -v
```

Use `py -3` instead of `python3` on Windows if needed. All tests run offline
and do not contact the live Receive server.

## Documentation

- [docs/usage.md](docs/usage.md) — detailed platform setup and usage
- [docs/internet-sharing.md](docs/internet-sharing.md) — upload hosts, limits, and retention
- [docs/verify.md](docs/verify.md) — server privacy audit, file verification, image status, and manual deploy
- [docs/receive-security.md](docs/receive-security.md) — Receive self-hosting, threat model, and troubleshooting
- [docs/receive-protocol-v2.md](docs/receive-protocol-v2.md) — Receive v2 wire contract and RelayCipher spec
- [signaling/README.md](signaling/README.md) — running the signaling/relay server
- [deploy/azure/README.md](deploy/azure/README.md) — digest-pinned Azure Container Apps updates
- [CHANGELOG.md](CHANGELOG.md) — summary of recent Receive, security, and performance changes
- [LICENSE](LICENSE) — project license
