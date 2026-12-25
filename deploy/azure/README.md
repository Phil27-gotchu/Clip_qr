# Azure Container Apps signaling deployment (Phase 0 tooling)

This directory contains local tooling for building, verifying, and rolling the
`signaling` image to an existing Azure Container Apps app by immutable digest.
Nothing in this directory deploys, pushes, or logs in by itself. The GitHub
Actions workflow publishes images only; it never deploys to Azure.

## Prerequisites

- Git, Docker (Linux containers), `curl`, and PowerShell 5.1+ or PowerShell 7+.
- Azure CLI with the `containerapp` extension, an authenticated `az login`, and
  an existing resource group, Container Apps environment, and container app.
- An existing `docker login ghcr.io` with package write permission for the
  publish path, plus a container app configured to pull the GHCR package (make
  the package public or configure registry credentials separately).
- The deploy script never runs `docker login`, never reads Docker/Azure
  credential files, and never prints tokens or secret values. Authentication
  must already be available to the normal Docker and Azure CLI tools.

### One-time Azure setup (manual, not run by this tooling)

Follow the free-tier guidance in `signaling/README.md`: environment
`--logs-destination none`, external ingress on target port `8080`,
`--cpu 0.25`, `--memory 0.5Gi`, `--min-replicas 0`, `--max-replicas 1`, and
`CLIPQR_SIGNALING_ORIGIN=https://<ingress-fqdn>`. Keep at most one replica
because rooms and rate limits are in-process. Create the app after an image is
available in GHCR, or point it at a placeholder image first; the script only
updates an existing app.

## Required `/version` contract

The deploy script verifies the running image against local repository files at
`GET /version`. The endpoint must return JSON shaped like:

```json
{
  "proto": 2,
  "build": "<40-character lowercase git commit SHA>",
  "files": {
    "index.html": "<64-character SHA-256 hex>",
    "app.js": "<64-character SHA-256 hex>",
    "style.css": "<64-character SHA-256 hex>",
    "hash.js": "<64-character SHA-256 hex>",
    "check.html": "<64-character SHA-256 hex>",
    "check.js": "<64-character SHA-256 hex>"
  }
}
```

- `files` must include all six assets listed above. Every
  reported flat filename must exist in local `mobile/` and its SHA-256 must
  match the local file. Values may also be objects with a `sha256` string.
- `proto` must be 2 and `build` must match the resolved `git HEAD`.
- Missing endpoint (HTTP 404), non-200 status, invalid JSON, missing files, or
  any hash/revision mismatch is a hard failure.

## Usage

Dry run is the default (local build and loopback smoke only):

```powershell
pwsh ./deploy/azure/deploy.ps1 `
  -ResourceGroup clipqr-rg `
  -ContainerApp clipqr-signal `
  -ImageRepo ghcr.io/<owner>/clipqr-signal `
  -DryRun
```

Authorized update (explicit `-Deploy`):

```powershell
pwsh ./deploy/azure/deploy.ps1 `
  -ResourceGroup clipqr-rg `
  -ContainerApp clipqr-signal `
  -ImageRepo ghcr.io/<owner>/clipqr-signal `
  -Deploy
```

Parameters and behavior:

- `-Tag` defaults to the full 40-character `git HEAD` SHA. A supplied tag must
  be a valid Docker tag; an immutable commit tag is recommended.
- The working tree must be clean for image inputs (`.dockerignore`,
  `signaling/Dockerfile`, `signaling/requirements.txt`, `signaling/server.py`,
  `mobile/`). `-AllowDirty` is accepted only with `-DryRun` and never permits a
  push or update.
- Build: `docker build --pull=false --platform linux/amd64` with
  `GIT_SHA`/`VERSION` build args and OCI revision/version labels.
- Local smoke: runs the image detached on `127.0.0.1:<free-port>`, polls
  `/healthz`, checks `/version` against local `mobile/` hashes and `HEAD`, and
  hashes the served `app.js` and `hash.js` before removing the test container.
- `-Deploy` additionally requires authenticated Azure CLI plus an existing
  target app, pushes the tag, resolves `RepoDigests` via `docker image inspect`,
  and runs `az containerapp update --image <repo>@sha256:<digest>`. It then
  checks the app's configured image equals that digest.
- Live smoke: resolves the app FQDN and checks `/healthz`, `/version`, and the
  served `app.js` and `hash.js` bytes with unauthenticated GET requests. It
  retries until the build and hashes match or `-LiveTimeoutSeconds` expires.
  `-LiveUrl` overrides the URL;
  non-loopback URLs must be HTTPS and must not contain userinfo, query, or
  fragment.
- The script does not change replicas, environment variables, secrets, ingress,
  or the Container Apps environment; those remain separate Azure configuration.

## Workflow (`.github/workflows/signaling.yml`)

- Runs on pull requests, pushes to `main`, and `workflow_dispatch`.
- Runs signaling unit tests (isolated `uv` environment), Ruff lint, actionlint,
  mobile JS syntax/hash tests, and builds the local `linux/amd64` image. It
  verifies the image revision label, `/version` build and hashes, and the
  phone assets served by the local image before publishing.
- GHCR login and push run only on `workflow_dispatch` or pushes to `main` when
  a token is present; pull requests never log in or push.
- Tags: full commit SHA always; `latest` only on pushes to `main` (not on PR or
  dispatch). The pushed digest is emitted as a step output for optional
  provenance attestation.
- Optional build provenance attestation uses `actions/attest-build-provenance`
  with `id-token`/`attestations`/`packages` write permissions and runs only
  after a successful push.
- There is no automated Azure deployment job and no software composition
  analysis (SCA) step.

## Scope and limitations

- The base image `python:3.12-slim` is referenced by tag, not digest, and
  `aiohttp` is installed from a version range; `--pull=false`, commit tags and
  labels improve traceability but do not guarantee bit-for-bit reproducible
  builds across hosts. Pin the base digest and lock dependencies if strict
  reproducibility is required.
- The deploy script was parser-validated; Docker and Azure CLI were unavailable
  in the authoring environment, so the image build, local smoke, push, and
  Azure update paths were not executed.
- The workflow uses the repository `GITHUB_TOKEN` only in the publish/attest
  steps. No extra secrets are stored in the repository.
