"""Mobile sender UI acceptance using only loopback HTTPS and synthetic peers."""
from __future__ import annotations

import base64
import datetime
import hashlib
import http.server
import ipaddress
import json
import re
import shutil
import socket
import ssl
import tempfile
import threading
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from playwright.sync_api import sync_playwright
from receive_browser_qa import MOBILE, browser_path

ROOM = "a" * 32
SECRET = bytes(range(32))
FRAGMENT = f"#v=2&r={ROOM}&k="


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def main() -> int:
    executable = browser_path()
    if not executable:
        raise RuntimeError("Mobile state acceptance requires installed Edge or Chrome.")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(mobile_build), **kwargs)

        def log_message(self, *_args):
            pass

        def do_GET(self):
            if self.path == "/version":
                files = {
                    name: hashlib.sha256((mobile_build / name).read_bytes()).hexdigest()
                    for name in mobile_assets
                }
                body = json.dumps(
                    {"proto": 2, "build": "synthetic-e2e", "files": files},
                    separators=(",", ":"),
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()

    with tempfile.TemporaryDirectory(prefix="clipqr-mobile-states-") as tmp:
        tmp_path = Path(tmp)
        mobile_build = tmp_path / "mobile"
        mobile_build.mkdir()
        mobile_assets = ("index.html", "app.js", "hash.js", "style.css", "check.html", "check.js")
        for name in mobile_assets:
            shutil.copyfile(MOBILE / name, mobile_build / name)
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
        now = datetime.datetime.now(datetime.UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject).issuer_name(subject)
            .public_key(private_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=1))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([
                x509.DNSName("localhost"),
                x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
            ]), critical=False)
            .sign(private_key, hashes.SHA256())
        )
        cert_path, key_path = tmp_path / "cert.pem", tmp_path / "key.pem"
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ))
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert_path, key_path)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=True, executable_path=executable, args=["--no-sandbox"],
                )
                try:
                    context = browser.new_context(
                        viewport={"width": 390, "height": 829}, device_scale_factor=1,
                        is_mobile=True, has_touch=True, ignore_https_errors=True,
                    )
                    page = context.new_page()
                    errors = []
                    failures = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    console_messages = []
                    page.on("console", lambda message: console_messages.append(message.text))
                    failed_requests = []
                    page.on("requestfailed", lambda request: failed_requests.append(
                        f"{request.method} {request.url}: {request.failure}"
                    ))
                    page.add_init_script("""
                    (() => {
                      Object.defineProperty(navigator, "clipboard", {
                        configurable: true,
                        value: {
                          readText: async () => "https://example.invalid/fixture",
                          writeText: async text => { window.__copiedDetails = text; }
                        }
                      });
                      const nativeDecrypt = crypto.subtle.decrypt.bind(crypto.subtle);
                      crypto.subtle.decrypt = async (...args) => {
                        const value = await nativeDecrypt(...args);
                        window.__mockDecrypt = new TextDecoder().decode(value);
                        return value;
                      };
                    const room = "__ROOM__";
                      const rawKey = Uint8Array.from(__KEY__);
                      const b64u = bytes => {
                        let binary = "";
                        for (const b of bytes) binary += String.fromCharCode(b);
                        return btoa(binary).replace(/\\+/g, "-").replace(/\\//g, "_").replace(/=+$/g, "");
                      };
                      window.__mock = {
                        instances: [], messages: [], incoming: [], outgoing: [],
                         holdAccept: false, cancelDelay: 700
                      };
                      class FakeChannel {
                        constructor() { this.label = "clipqr-v2"; this.readyState = "connecting"; this.bufferedAmount = 0; }
                        send(data) {
                          window.__mock.messages.push(data);
                          if (typeof data !== "string") return;
                          let m;
                          try { m = JSON.parse(data); } catch { return; }
                          const emit = obj => this.onmessage?.({data: JSON.stringify(obj)});
                          if (m.op === "text") setTimeout(() => emit({op:"saved", id:m.id}), 0);
                          if (m.op === "cancel") setTimeout(
                            () => emit({op:"cancel", id:m.id}), window.__mock.cancelDelay
                          );
                          if (m.op === "batch") {
                            window.__mock.batch = m;
                            window.__mock.finished = 0;
                            if (!window.__mock.holdAccept)
                              setTimeout(() => emit({op:"accept",id:m.files[0].id,offset:0}), 0);
                          }
                          if (m.op === "finish") {
                            window.__mock.finished = (window.__mock.finished || 0) + 1;
                            setTimeout(() => {
                              emit({op:"saved",id:m.id});
                              const batch=window.__mock.batch;
                              if (batch) {
                                if (window.__mock.finished === batch.files.length)
                                  setTimeout(() => emit({op:"done",id:batch.id}), 10);
                                else setTimeout(() => emit({
                                  op:"accept",id:batch.files[window.__mock.finished].id,offset:0
                                }), 0);
                              }
                            }, 0);
                          }
                        }
                        close() { if (this.readyState === "closed") return; this.readyState = "closed"; this.onclose?.(); }
                      }
                      class FakePC {
                        constructor() { this.connectionState = "new"; window.__mock.instances.push(this); }
                        async setRemoteDescription(description) {
                          window.__mock.remote = description;
                          this.channel = new FakeChannel();
                           window.__mock.approve = () => {
                             window.__mock.ws.approve();
                             this.ondatachannel?.({channel:this.channel});
                             this.channel.readyState = "open"; this.connectionState = "connected";
                             this.channel.onopen?.();
                             this.channel.onmessage?.({
                               data:JSON.stringify({op:"ready",link:"direct",recovered:false})
                             });
                            this.onconnectionstatechange?.();
                          };
                        }
                        async createAnswer() { return {type:"answer",sdp:"v=0\\r\\nsynthetic answer\\r\\n"}; }
                        async setLocalDescription(d) { this.localDescription = d; this.iceGatheringState = "complete"; }
                        close() { this.connectionState = "closed"; this.channel?.close(); }
                      }
                      window.RTCPeerConnection = FakePC;
                       class FakeWS {
                        constructor(url) {
                          this.url=url; this.readyState=0; window.__mock.ws=this;
                          setTimeout(() => { this.readyState=1; this.onopen?.(); }, 0);
                        }
                         send(data) {
                           const m=JSON.parse(data);
                           window.__mock.outgoing.push(m);
                           if (m.op !== "join") return;
                          const ready={op:"ready",proto:2};
                          const peer={op:"peer",proto:2};
                          const hello={
                            op:"hello",proto:2,features:["direct","recovery","relay"],
                            versions:{
                              protocol:"__PROTOCOL_HASH__",
                              client:"__CLIENT_HASH__"
                            }
                          };
                          for (const message of [ready,peer,hello]) {
                            window.__mock.incoming.push(message);
                            this.onmessage?.({data:JSON.stringify(message)});
                          }
                          const keyPromise=crypto.subtle.importKey("raw",rawKey,"AES-GCM",false,["encrypt"]);
                          keyPromise.then(async key => {
                            const iv=crypto.getRandomValues(new Uint8Array(12));
                            const plain=new TextEncoder().encode("v=0\\r\\nsynthetic offer\\r\\n");
                            const aad=new TextEncoder().encode(`ClipQR/2:${room}:offer`);
                            const encrypted=new Uint8Array(await crypto.subtle.encrypt({name:"AES-GCM",iv,additionalData:aad},key,plain));
                            window.__mock.offerPlain = new TextDecoder().decode(plain);
                            const box=new Uint8Array(iv.length+encrypted.length); box.set(iv); box.set(encrypted,iv.length);
                            const offer={op:"offer",proto:2,box:b64u(box)};
                            window.__mock.incoming.push(offer);
                            this.onmessage?.({data:JSON.stringify(offer)});
                          });
                         }
                         approve() {
                           const approved={op:"approved",proto:2};
                           window.__mock.incoming.push(approved);
                           this.onmessage?.({data:JSON.stringify(approved)});
                         }
                         close() { this.readyState=3; }
                      }
                      FakeWS.OPEN = 1;
                      window.WebSocket = FakeWS;
                    })();
                    """.replace("__ROOM__", ROOM)
                    .replace("__KEY__", str(list(SECRET)))
                    .replace(
                        "__PROTOCOL_HASH__",
                        "08354c0b3a249dc0685d6e54d0a5f780eecf1b22dac0644eb05d4e91fe16f19c",
                    )
                    .replace("__CLIENT_HASH__", hashlib.sha256((mobile_build / "app.js").read_bytes()).hexdigest()))
                    pair_url = (
                        f"https://127.0.0.1:{port}/{FRAGMENT}{base64.urlsafe_b64encode(SECRET).decode().rstrip('=')}"
                    )
                    page.goto(pair_url)
                    try:
                        page.get_by_text("Waiting for approval on your PC").wait_for(timeout=5000)
                    except Exception as error:
                        raise AssertionError(
                            f"v2 synthetic pairing did not reach approval: "
                            f"status={page.locator('#status').inner_text()!r}, "
                            f"connection={page.locator('#connection').inner_text()!r}, "
                            f"errors={errors!r}, console={console_messages!r}, "
                            f"failed_requests={failed_requests!r}, "
                            f"mock={page.evaluate('window.__mock')!r}"
                        ) from error
                    check(page.locator("#pair").is_visible(), "approval screen missing")
                    check(page.locator("#code-panel").is_visible(), "verification code missing before approval")
                    code_text = page.locator("#code").inner_text().strip()
                    check(re.fullmatch(r"(?:\d{6}|\d{3} \d{3})", code_text) is not None,
                          f"unexpected verification code format: {code_text!r}")
                    reference_metrics = page.evaluate("""() => ({
                      viewport: innerWidth,
                      document: document.documentElement.scrollWidth,
                      shell: document.querySelector('.shell').getBoundingClientRect().width,
                      pair: document.querySelector('#pair').getBoundingClientRect().width,
                      hash: typeof window.ClipQRHash?.create
                    })""")
                    page.evaluate("window.__mock.approve()")
                    try:
                        page.locator("#compose").wait_for(state="visible", timeout=5000)
                    except Exception as error:
                        raise AssertionError(
                            f"synthetic handshake failed; status={page.locator('#status').inner_text()!r}, "
                            f"connection={page.locator('#connection').inner_text()!r}, "
                            f"remote={page.evaluate('window.__mock.remote')!r}, "
                            f"offer={page.evaluate('window.__mock.offerPlain')!r}, "
                            f"decrypted={page.evaluate('window.__mockDecrypt')!r}, errors={errors}"
                        ) from error
                    page.locator("#paste").click()
                    page.wait_for_function(
                        "() => document.querySelector('#text-input').value === "
                        "'https://example.invalid/fixture'"
                    )
                    page.locator("#add-text").click()
                    check(page.locator("#screen-url").is_visible(), "link review screen missing")
                    page.get_by_role("button", name="Send link").click()
                    page.locator("#compose").wait_for(state="visible")
                    check(page.locator("#url-review").input_value() == "https://example.invalid/fixture",
                          "link review content changed")
                    page.locator("#text-input").fill("synthetic fixture note")
                    page.locator("#add-text").click()
                    page.locator("#send").click()
                    try:
                        page.get_by_role("heading", name="Sent successfully").wait_for(timeout=5000)
                    except Exception as error:
                        raise AssertionError(
                            f"file transfer failed: status={page.locator('#status').inner_text()!r}, "
                            f"sending={page.locator('#screen-sending').inner_text()!r}, "
                            f"messages={page.evaluate('window.__mock.messages.map(x => typeof x === \"string\" ? x : \"binary\")')!r}"
                        ) from error
                    page.get_by_role("button", name="Send something else").click()

                    files = [
                        {"name": "fixture-a.txt", "mimeType": "text/plain", "buffer": b"synthetic A"},
                        {"name": "fixture-b.txt", "mimeType": "text/plain", "buffer": b"synthetic B"},
                    ]
                    page.locator("#files").set_input_files(files)
                    check(page.locator("#screen-review").is_visible(), "file review screen missing")
                    check("fixture-a.txt" in page.locator("#file-review").inner_text(), "first file absent")
                    check("fixture-b.txt" in page.locator("#file-review").inner_text(), "second file absent")

                    # Hold the synthetic peer's acceptance so cancellation happens while
                    # the real app is awaiting an ACK, not after a completed transfer.
                    page.evaluate("window.__mock.holdAccept = true")
                    page.get_by_role("button", name="Send files").click()
                    page.locator("#screen-sending").wait_for(state="visible")
                    page.wait_for_function("() => !!window.__mock.batch")
                    page.locator("#screen-cancel").click()
                    page.wait_for_timeout(100)
                    check(page.locator("#screen-sending").is_visible(),
                          "cancel completed before the desktop ACK")
                    cancel_count = page.evaluate(
                        "() => window.__mock.messages.filter(x => typeof x === 'string' && "
                        "JSON.parse(x).op === 'cancel').length"
                    )
                    check(cancel_count == 1, f"expected one cancel while ACK was delayed, got {cancel_count}")
                    try:
                        page.locator("#screen-review").wait_for(state="visible", timeout=3000)
                        check("Transfer cancelled" in page.locator("#status").inner_text(),
                              f"cancel status was not shown: {page.locator('#status').inner_text()!r}")
                    except Exception as error:
                        failures.append(f"cancel flow failed: {error}")
                        raise
                    page.evaluate("window.__mock.holdAccept = false")
                    page.evaluate("window.__mock.holdAccept = true")
                    page.evaluate("window.__mock.batch = null")
                    page.get_by_role("button", name="Send files").click()
                    page.locator("#screen-sending").wait_for(state="visible")
                    page.wait_for_function("() => !!window.__mock.batch")
                    page.evaluate("""() => {
                      const batch = window.__mock.batch;
                      const channel = window.__mock.instances.at(-1).channel;
                      channel.onmessage({data:JSON.stringify({op:"cancel",id:batch.id})});
                    }""")
                    page.locator("#screen-review").wait_for(state="visible")
                    check("Transfer cancelled by your PC." in page.locator("#status").inner_text(),
                          "unsolicited desktop cancellation was not reported")
                    page.evaluate("window.__mock.holdAccept = false")
                    page.get_by_role("button", name="Send files").click()
                    try:
                        page.get_by_role("heading", name="Sent successfully").wait_for(timeout=5000)
                    except Exception as error:
                        raise AssertionError(
                            f"file transfer failed: status={page.locator('#status').inner_text()!r}, "
                            f"sending={page.locator('#screen-sending').inner_text()!r}, "
                            f"messages={page.evaluate('window.__mock.messages.map(x => typeof x === \"string\" ? x : \"binary\")')!r}"
                        ) from error
                    summary = page.locator("#success-summary").inner_text()
                    if "2 files saved" not in summary:
                        failures.append(f"expected 2 files saved, observed {summary!r}")

                    # Trigger the real app's confirmed-peer interruption handler.
                    page.evaluate("""() => {
                      const pc = window.__mock.instances.at(-1);
                      pc.connectionState = "disconnected";
                      pc.onconnectionstatechange();
                    }""")
                    page.locator("#screen-reconnecting").wait_for(state="visible")
                    check("Connection interrupted" in page.locator("#screen-reconnecting").inner_text(),
                          "reconnecting state copy missing")
                    page.locator("#reconnect-disconnect").click()
                    page.locator("#screen-ended").wait_for(state="visible")
                    for marker in ("Session ended", "Saved files stay on your PC"):
                        check(marker in page.locator("#screen-ended").inner_text(), marker)

                    # In recovery there is no authenticated channel on which
                    # to send bye. Verify bye separately while the link is open.
                    page.goto(pair_url.replace("/#", "/?qa=disconnect#"))
                    page.locator("#code-panel").wait_for(state="visible", timeout=5000)
                    page.evaluate("window.__mock.approve()")
                    page.locator("#compose").wait_for(state="visible")
                    page.locator("#disconnect").click()
                    page.locator("#screen-ended").wait_for(state="visible")
                    check(page.evaluate("""() => window.__mock.messages.some(
                        message => typeof message === 'string' && JSON.parse(message).op === 'bye'
                    )"""), "disconnect did not send bye over the active link")

                    page.goto(pair_url.replace("/#", "/?qa=details#"))
                    page.locator("#code-panel").wait_for(state="visible", timeout=5000)
                    page.evaluate("window.__mock.approve()")
                    page.locator("#compose").wait_for(state="visible")
                    page.evaluate("""() => window.__mock.instances.at(-1).channel.onmessage({
                        data: JSON.stringify({op: 'ended', reason: 'NETWORK_CHANGED'})
                    })""")
                    page.locator("#ended-copy-details").click()
                    report = page.evaluate("window.__copiedDetails")
                    check("Reason: NETWORK_CHANGED" in report, "failure details lost the typed reason")
                    check(ROOM not in report and SECRET.hex() not in report and "127.0.0.1" not in report,
                          "failure details included pairing or network identifiers")
                    check(page.locator("#ended-details .diagnostic-link").get_attribute("href") == "/check",
                          "failure screen does not link to /check")

                    measurements = reference_metrics
                    check(measurements["viewport"] == 390, str(measurements))
                    check(measurements["document"] <= 390, f"overflow: {measurements}")
                    check(measurements["hash"] == "function", "bundled hash global missing")
                    check(not errors, f"uncaught browser errors: {errors}")
                    secret_text = base64.urlsafe_b64encode(SECRET).decode().rstrip("=")
                    check(not any(SECRET.hex() in text or secret_text in text for text in console_messages),
                          "session secret appeared in browser console output")
                    print("390px measurements vs Figma 344px content:", measurements)
                    if failures:
                        raise AssertionError("; ".join(failures))
                    print("PASS: synthetic AES/WebSocket/RTC handshake, approval, link review, "
                          "text ACK, two-file review/send, cancel, reconnect, disconnect/bye, ended.")
                    print("LIMITATION: RTC and signaling are in-page synthetic stubs; no real peer/network.")
                finally:
                    browser.close()
        finally:
            server.shutdown()
            server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
