#!/usr/bin/env bash
set -euo pipefail

URL="https://clipqr-signal.grayfield-3920d90d.centralindia.azurecontainerapps.io"
COMMIT="86badd8596c03957b33001df49d355c47a80b871"
REPO="Phil27-gotchu/Clip_qr"
LOCAL_SOURCE_DIR=""
TIMEOUT=45

while [ "$#" -gt 0 ]; do
  case "$1" in
    --url)
      URL="$2"
      shift 2
      ;;
    --commit)
      COMMIT="$2"
      shift 2
      ;;
    --repo)
      REPO="$2"
      shift 2
      ;;
    --local-source-dir)
      LOCAL_SOURCE_DIR="$2"
      shift 2
      ;;
    --timeout)
      TIMEOUT="$2"
      shift 2
      ;;
    -h|--help)
      cat <<'EOF'
Usage: scripts/verify-site.sh [--url ORIGIN] [--commit SHA40] [--repo OWNER/REPO] [--local-source-dir DIR] [--timeout SEC]

Downloads /, /check, /app.js, /style.css, /hash.js, /check.js, and /version from
ORIGIN and compares each file's exact SHA-256 against the raw git blob bytes at
COMMIT (never working-tree line-ending conversions). Reproduces server.py's
in-memory SRI injection for / (index.html).
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

PYTHON_BIN=""
if command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="python3"
elif command -v python >/dev/null 2>&1; then
  PYTHON_BIN="python"
else
  echo "python3 (or python) is required." >&2
  exit 2
fi

exec "$PYTHON_BIN" - "$URL" "$COMMIT" "$REPO" "$LOCAL_SOURCE_DIR" "$TIMEOUT" <<'PY'
import base64
import hashlib
import json
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

base_url, commit, repo, local_source_dir, timeout_raw = sys.argv[1:6]
timeout = int(timeout_raw)

if not re.fullmatch(r"[0-9a-f]{40}", commit):
    raise SystemExit(f"Commit must be a pinned 40-character lowercase hex SHA (got {commit!r}).")

parsed = urllib.parse.urlsplit(base_url)
if parsed.scheme not in ("https", "http") or not parsed.netloc:
    raise SystemExit(f"Invalid URL: {base_url}")
if parsed.username or parsed.password or parsed.query or parsed.fragment:
    raise SystemExit("URL must be a bare origin without credentials, query, or fragment.")
is_loopback = parsed.hostname in ("127.0.0.1", "localhost", "::1")
if parsed.scheme != "https" and not is_loopback:
    raise SystemExit("URL must use https:// (plain http:// is allowed only for loopback testing).")
base_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))

FILES = [
    ("index.html", "/"),
    ("check.html", "/check"),
    ("app.js", "/app.js"),
    ("style.css", "/style.css"),
    ("hash.js", "/hash.js"),
    ("check.js", "/check.js"),
]
EXPECTED_SET = {name for name, _ in FILES}


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def download(url: str) -> tuple[bool, str, bytes]:
    req = urllib.request.Request(url, headers={"Cache-Control": "no-store"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False, str(resp.status), b""
            return True, str(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        return False, str(exc.code), b""
    except Exception as exc:
        return False, type(exc).__name__, b""


repo_root = None
if not local_source_dir:
    try:
        top = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        if top:
            exists = subprocess.run(
                ["git", "-C", top, "cat-file", "-e", f"{commit}^{{commit}}"],
                capture_output=True,
            )
            if exists.returncode == 0:
                repo_root = top
    except Exception:
        repo_root = None


def expected_bytes(name: str) -> bytes:
    if local_source_dir:
        path = Path(local_source_dir) / name
        if not path.is_file():
            raise SystemExit(f"Missing local expected file: {path}")
        return path.read_bytes()
    if repo_root is not None:
        res = subprocess.run(
            ["git", "-C", repo_root, "show", f"{commit}:mobile/{name}"],
            check=True,
            capture_output=True,
        )
        return res.stdout
    raw_url = f"https://raw.githubusercontent.com/{repo}/{commit}/mobile/{name}"
    ok, status, data = download(raw_url)
    if not ok:
        raise SystemExit(f"Could not download reference file {raw_url} ({status}).")
    return data


print(f"Target: {base_url}")
print(f"Pinned commit: {commit}")
if local_source_dir:
    print(f"Reference source: local directory ({local_source_dir})")
elif repo_root is not None:
    print("Reference source: local git object database")
else:
    print(f"Reference source: https://raw.githubusercontent.com/{repo}/{commit}/mobile/")
print()

raw_expected = {name: expected_bytes(name) for name, _ in FILES}
hex_expected = {name: sha256_hex(data) for name, data in raw_expected.items()}

# Reproduce server.py's in-memory SRI injection for / (index.html).
index_text = raw_expected["index.html"].decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
for script in ("app.js", "hash.js"):
    b64 = base64.b64encode(hashlib.sha256(raw_expected[script]).digest()).decode("ascii")
    src = f'src="/{script}"'
    index_text = index_text.replace(src, f'{src} integrity="sha256-{b64}"')
expected_served_index_hash = sha256_hex(index_text.encode("utf-8"))

failures = 0
for name, route in FILES:
    ok, status, data = download(f"{base_url}{route}")
    if not ok:
        print(f"MISSING   {route:<12} ({name}) {status}")
        failures += 1
        continue
    actual = sha256_hex(data)
    exp = expected_served_index_hash if name == "index.html" else hex_expected[name]
    note = " (with SRI attributes)" if name == "index.html" else ""
    if actual == exp:
        print(f"MATCH     {route:<12} ({name}){note} {actual}")
    else:
        print(f"MISMATCH  {route:<12} ({name}){note}")
        print(f"          expected: {exp}")
        print(f"          actual:   {actual}")
        failures += 1

print()
print("Checking /version (self-reported by the server):")
ok, status, data = download(f"{base_url}/version")
if not ok:
    print(f"MISSING   /version {status}")
    failures += 1
else:
    try:
        ver = json.loads(data.decode("utf-8"))
    except Exception:
        print("MISMATCH  /version invalid JSON")
        failures += 1
        ver = None
    if not isinstance(ver, dict):
        if ver is not None:
            print("MISMATCH  /version response is not a JSON object")
            failures += 1
    else:
        if ver.get("proto") == 2 and type(ver.get("proto")) is int:
            print("MATCH     /version proto = 2")
        else:
            print(f"MISMATCH  /version proto expected=2 actual={ver.get('proto')!r}")
            failures += 1
        if ver.get("build") == commit:
            print(f"MATCH     /version build = {commit}")
        else:
            print(f"MISMATCH  /version build expected={commit} actual={ver.get('build')!r}")
            failures += 1
        reported = ver.get("files")
        if not isinstance(reported, dict):
            print("MISMATCH  /version files object missing or invalid")
            failures += 1
        else:
            for name, _ in FILES:
                if name not in reported:
                    print(f"MISSING   /version files.{name}")
                    failures += 1
                    continue
                val = reported[name]
                if isinstance(val, str) and val.lower() == hex_expected[name]:
                    print(f"MATCH     /version files.{name:<10} {val.lower()}")
                else:
                    print(f"MISMATCH  /version files.{name:<10} expected={hex_expected[name]} actual={val!r}")
                    failures += 1
            for name in sorted(reported):
                if name not in EXPECTED_SET:
                    print(f"UNEXPECTED /version files.{name}")
                    failures += 1

print()
if failures:
    print(f"FAILED: {failures} check(s) did not match.")
    sys.exit(1)

print(f"PASSED: all served web files and /version entries match commit {commit}.")
print("Note: this only covers the bytes received during this check. It does not prove")
print("what server code is running or that other visitors receive the same files.")
PY
