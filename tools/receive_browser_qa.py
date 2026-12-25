"""Local-only Chromium smoke/layout QA for the ClipQR phone sender."""
from __future__ import annotations

import http.server
import datetime
import ipaddress
import os
from pathlib import Path
import socket
import ssl
import tempfile
import threading
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
MOBILE = ROOT / "mobile"


def browser_path() -> str | None:
    candidates = [
        os.environ.get("CLIPQR_BROWSER"),
        os.environ.get("PROGRAMFILES", r"C:\Program Files") + r"\Microsoft\Edge\Application\msedge.exe",
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)") + r"\Microsoft\Edge\Application\msedge.exe",
        os.environ.get("PROGRAMFILES", r"C:\Program Files") + r"\Google\Chrome\Application\chrome.exe",
        "/usr/bin/chromium", "/usr/bin/google-chrome", "/usr/bin/microsoft-edge",
    ]
    return next((p for p in candidates if p and Path(p).is_file()), None)


def main() -> int:
    executable = browser_path()
    if not executable:
        raise RuntimeError("Browser QA requires an installed Edge or Chrome executable.")
    with tempfile.TemporaryDirectory(prefix="clipqr-receive-qa-") as tmp:
        cert, key = Path(tmp) / "cert.pem", Path(tmp) / "key.pem"
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
        now = datetime.datetime.now(datetime.timezone.utc)
        certificate = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(private_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=1))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(
                x509.SubjectAlternativeName([
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                ]),
                critical=False,
            )
            .sign(private_key, hashes.SHA256())
        )
        cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        key.write_bytes(private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ))

        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(MOBILE), **kwargs)
            def log_message(self, *_args):
                pass

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True, executable_path=executable,
                                            args=["--no-sandbox"])
                try:
                    context = browser.new_context(
                        viewport={"width": 390, "height": 829},
                        device_scale_factor=1, is_mobile=True, has_touch=True,
                        ignore_https_errors=True,
                    )
                    page = context.new_page()
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    # Synthetic URL fragment only; no real credentials or external traffic.
                    page.goto(f"https://127.0.0.1:{port}/#v=1&r={'a' * 32}&k={'A' * 43}")
                    page.wait_for_timeout(150)
                    metrics = page.evaluate("""() => ({
                  viewport: innerWidth, doc: document.documentElement.scrollWidth,
                  shell: document.querySelector('.shell').getBoundingClientRect().width,
                  top: document.querySelector('.top').getBoundingClientRect().width,
                  heroHidden: getComputedStyle(document.querySelector('.hero')).display === 'none',
                  pair: document.querySelector('#pair').getBoundingClientRect().width,
                  hash: typeof window.ClipQRHash?.create,
                  status: document.querySelector('#status').textContent
                })""")
                    assert metrics["viewport"] == 390, metrics
                    assert metrics["doc"] <= 390, f"horizontal overflow: {metrics}"
                    assert metrics["shell"] == 390, metrics
                    assert metrics["heroHidden"], metrics
                    assert metrics["hash"] == "function", metrics
                    assert not errors, errors
                    print("Browser smoke passed; 390px measurements:", metrics)
                    print("Reference comparison: 390px frame / 344px content (Figma); "
                          f"observed shell={metrics['shell']}px, pair={metrics['pair']}px.")
                finally:
                    browser.close()
        finally:
            server.shutdown()
            server.server_close()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
