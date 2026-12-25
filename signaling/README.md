# ClipQR signaling service

This directory contains the aiohttp HTTPS/WSS pairing and encrypted relay
service. It serves the phone sender and `/check` from `mobile/` (or
`--mobile-dir`). `/healthz` reports reachability; `/version` reports protocol,
build and source asset hashes. The sender page adds integrity attributes for
its scripts.

## Run locally

Install [uv](https://docs.astral.sh/uv/) and run:

```sh
uv run --no-project --isolated --with-requirements signaling/requirements.txt \
  python -B signaling/server.py --help
```

For an HTTPS deployment, provide a certificate whose name matches the origin:

```sh
uv run --no-project --isolated --with-requirements signaling/requirements.txt \
  python -B signaling/server.py --origin https://clip.example \
  --host 127.0.0.1 --port 8443 --cert /etc/clipqr/fullchain.pem \
  --key /etc/clipqr/privatekey.pem
```

Put a TLS-terminating reverse proxy in front if desired, but make the proxy
forward requests to this HTTPS listener (or terminate TLS in this process).
Only `--behind-tls-proxy` uses the last proxy-provided `X-Forwarded-For` address
for rate limiting. Restrict that listener to the ingress. Configure the proxy
for the same `Host`, both websocket routes, and externally
visible HTTPS origin; do not expose an HTTP listener to the network. The
certificate, private key, DNS, firewall, proxy, and service supervision are
deployment responsibilities. Do not enable proxy access logs that record
client IPs if the no-IP-logging requirement applies; the built-in aiohttp
access log is disabled.

`--dev-loopback` is for local-only testing and binds only to `127.0.0.1`,
`::1`, or `localhost`. It serves plain HTTP on that loopback socket; the
configured `--origin` is still a canonical HTTPS origin, which must be used
for browser `Origin` checks. Do not use this mode for LAN or public deployment.

## Protocol and limits

Clients connect to `wss://<configured-host>/pair`; desktop clients omit the
`Origin` header, while browser clients must send precisely the configured
`https://host[:port]` origin. A creator opens a 32-character lowercase hex
room; exactly one joiner may consume it. Both sides get `ready`, then `peer`.
Only the creator may send one base64url/no-padding `offer`; only the joiner may
send one `answer`. The server checks the JSON shape and base64url encoding, but
does not inspect or log the opaque box. In v1 the answer ends signaling; in v2
both peers exchange feature/version hellos first, then signaling ends at PC
approval/rejection. The room admits a phone for up to 120 seconds.

`/relay` pairs two v2 WebSockets and forwards opaque binary frames up to
81,956 bytes. Queues and write time are bounded. Disconnects close both sockets
so the clients can rebind with fresh challenges. The cap is tracked across
rebinds (default and hard maximum 1 GiB per room, `CLIPQR_RELAY_CAP_BYTES`);
close code 4001 means the cap was reached. `CLIPQR_RELAY_MAX_ROOMS` defaults to
64. Retained relay counters expire after 15 minutes idle or two hours total.
The server keeps no content history; rooms and counters are in-memory and
restart clears them. The clients keep their session budgets across restart.
There are up to 1000 live pairing rooms and 30 socket attempts per client IP
per 60 seconds across `/pair` and `/relay`.

For independent tests, import `create_app(origin, mobile_dir)` from
`signaling/server.py` and pass an isolated temporary directory containing the
mobile static files. For example, `create_app("https://test.example",
tmp_path)` provides a synthetic configured origin; it does not bind a socket
or require a real certificate.

## Deploy on Azure Container Apps

Azure Container Apps terminates TLS at its ingress and forwards HTTP/WebSocket
traffic to port `8080` inside the container. For a scale-to-zero setup:

- Use `--logs-destination none` on the environment (avoids Log Analytics charges
  and `ExpressAzureMonitorLogDestNotSupported` on express environments).
- Push the image to a free public registry such as **GitHub Container Registry
  (`ghcr.io`)** instead of using `az containerapp up --source .`, which creates
  a paid Azure Container Registry (~$5/month).
- Use `--cpu 0.25 --memory 0.5Gi --min-replicas 0 --max-replicas 1` so the
  container scales to zero when idle and never runs more than one replica
  (pairing rooms are stored in memory).

Relay traffic uses the container's network bandwidth. Azure charges depend on
the subscription, region and usage. See [digest-pinned updates](../deploy/azure/README.md)
for deployment and live version verification.

### Prerequisites

```powershell
winget install Microsoft.AzureCLI
az extension add --name containerapp
az login
```

### 1. Build and push the image digest

The signaling image is built and pushed manually (no CI workflow publishes or
attests it). Follow the manual build, push, and digest lookup steps in
[docs/verify.md](../docs/verify.md) to obtain
`ghcr.io/fenric-h0x/clipqr-signal@sha256:<digest>`. Configure registry access
for Azure to pull it, or make the package public if that is intended.

### 2. Create the resource group, environment, and app

```powershell
az group create --name clipqr-rg --location centralindia

az containerapp env create `
  --name clipqr-env `
  --resource-group clipqr-rg `
  --location centralindia `
  --logs-destination none

az containerapp create `
  --name clipqr-signal `
  --resource-group clipqr-rg `
  --environment clipqr-env `
  --image "ghcr.io/<owner>/clipqr-signal@sha256:<digest>" `
  --ingress external `
  --target-port 8080 `
  --cpu 0.25 `
  --memory 0.5Gi `
  --min-replicas 0 `
  --max-replicas 1 `
  --env-vars CLIPQR_SIGNALING_ORIGIN=https://placeholder.invalid

$FQDN = az containerapp show `
  --name clipqr-signal `
  --resource-group clipqr-rg `
  --query properties.configuration.ingress.fqdn -o tsv

az containerapp update `
  --name clipqr-signal `
  --resource-group clipqr-rg `
  --set-env-vars "CLIPQR_SIGNALING_ORIGIN=https://$FQDN"
```

### 3. Test on Windows

```powershell
$env:CLIPQR_RECEIVE_ORIGIN = "https://$FQDN"
.\dist\ClipQR\ClipQR.exe
```

## Security notes

Host and browser Origin are exact-match checked; forwarded headers do not
affect either check. Responses set restrictive CSP, no-store, no-referrer,
frame denial, HSTS, and clipboard-read/wake-lock permission policies. All
state is ephemeral and in-process; use a single server instance unless a
separate shared coordination design is introduced. In-memory rate limits can
be bypassed by distributed clients and are not a substitute for edge-level
abuse controls.
