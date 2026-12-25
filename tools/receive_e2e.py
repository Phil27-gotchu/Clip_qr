"""Local end-to-end QA for the phone sender and Windows receive controller.

All network traffic is confined to loopback. The generated certificate is used
only by this process/browser profile; this script never modifies a trust store.
Use --relay to prevent ICE candidate exchange and drop a relay socket during
a transfer, or --switch to drop a direct link and resume over the relay.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime
import hashlib
import ipaddress
import os
import queue
import shutil
import socket
import ssl
import sys
import tempfile
import threading
import time
from pathlib import Path

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
MOBILE = ROOT / "mobile"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def browser_path() -> str | None:
    candidates = [
        os.environ.get("CLIPQR_BROWSER"),
        os.environ.get("PROGRAMFILES", r"C:\Program Files") + r"\Microsoft\Edge\Application\msedge.exe",
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)") + r"\Microsoft\Edge\Application\msedge.exe",
        os.environ.get("PROGRAMFILES", r"C:\Program Files") + r"\Google\Chrome\Application\chrome.exe",
        "/usr/bin/chromium", "/usr/bin/google-chrome", "/usr/bin/microsoft-edge",
    ]
    return next((path for path in candidates if path and Path(path).is_file()), None)


def certificate_files(folder: Path) -> tuple[Path, Path]:
    cert, key = folder / "loopback-cert.pem", folder / "loopback-key.pem"
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")]))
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
    cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key.write_bytes(private_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    return cert, key


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--relay", action="store_true", help="omit ICE candidates and rebind a dropped relay")
    mode.add_argument("--switch", action="store_true", help="drop a direct link and resume over relay")
    args = parser.parse_args()
    test_recovery = args.relay or args.switch
    executable = browser_path()
    if executable is None:
        raise RuntimeError("E2E prerequisites missing: install Edge/Chrome or set CLIPQR_BROWSER.")
    if os.name != "nt":
        raise RuntimeError("E2E requires Windows for the real desktop Store/Receiver.")

    from clipqr_receive import controller, storage, transfer, transport
    from clipqr_receive.diaglog import Diagnostics
    from clipqr_receive.pairing import Pairing
    from signaling.server import STATIC_FILES, create_app

    with tempfile.TemporaryDirectory(prefix="clipqr-receive-e2e-") as temporary:
        temp = Path(temporary)
        mobile_build = temp / "mobile"
        mobile_build.mkdir()
        for name in STATIC_FILES:
            shutil.copyfile(MOBILE / name, mobile_build / name)
        downloads = temp / "Downloads"
        downloads.mkdir()
        # Patch only this disposable process's destination resolver.
        storage._known_downloads = lambda: downloads
        cert, key = certificate_files(temp)
        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_context.load_cert_chain(cert, key)

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        origin = f"https://127.0.0.1:{port}"
        loop = asyncio.new_event_loop()
        started = threading.Event()
        shutdown_event: list[asyncio.Event] = []
        server_error: list[BaseException] = []
        relay_sockets: list[web.WebSocketResponse] = []

        async def serve() -> None:
            app = create_app(origin, mobile_build)

            async def track_relay(request, response):
                if request.path == "/relay" and isinstance(response, web.WebSocketResponse):
                    relay_sockets.append(response)

            app.on_response_prepare.append(track_relay)
            runner = web.AppRunner(app, access_log=None)
            await runner.setup()
            site = web.SockSite(runner, sock, ssl_context=ssl_context)
            await site.start()
            shutdown_event.append(asyncio.Event())
            started.set()
            try:
                await shutdown_event[0].wait()
            finally:
                await runner.cleanup()

        def server_thread() -> None:
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(serve())
            except (OSError, RuntimeError, ValueError) as error:
                server_error.append(error)
                started.set()

        thread = threading.Thread(target=server_thread, daemon=True)
        thread.start()
        started.wait(10)
        if server_error:
            raise RuntimeError(f"Local TLS signaling server failed: {server_error[0]}")

        # Controller's production websocket call has no custom-CA argument.
        # Add trust only to its loopback connection, without touching OS trust.
        trust = ssl.create_default_context(cafile=str(cert))
        original_connect = None
        receiver_events: queue.Queue[tuple[str, dict]] = queue.Queue()
        history: list[tuple[str, dict]] = []
        diagnostics: list[str] = []
        pairing_url: list[str] = []
        recovery_fixture = "synthetic-recover.txt"
        dropped = threading.Event()
        resumed = []

        async def drop_relay() -> None:
            live = next((ws for ws in relay_sockets if not ws.closed), None)
            if live is not None:
                await live.close(code=1001)

        async def drop_direct() -> None:
            if receiver._peer is not None:
                await receiver._peer.close()

        def record(event: str, data: dict) -> None:
            safe_data = dict(data)
            if event == "qr" and isinstance(data.get("url"), str):
                pairing_url.append(data["url"])
                safe_data["url"] = "<redacted synthetic pairing fragment>"
            history.append((event, safe_data))
            receiver_events.put((event, safe_data))
            if (test_recovery and event == "progress" and data.get("name") == recovery_fixture
                    and not dropped.is_set()):
                dropped.set()
                if args.relay:
                    loop.call_soon_threadsafe(lambda: asyncio.create_task(drop_relay()))
                else:
                    receiver._loop.call_soon_threadsafe(lambda: asyncio.create_task(drop_direct()))
        receive_log = temp / "receive.log"
        receiver = controller.Receiver(
            origin, "127.0.0.1", 8,
            record,
            lambda: True,
            diag=Diagnostics(receive_log),
        )
        old_start_batch = transfer.Transfer._start_batch
        old_validate_name = transfer.validate_name
        old_store_check = storage.Store.check
        old_store_begin = storage.Store.begin
        old_route_ok = transport.DirectPeer.route_ok
        old_controller_route_ok = controller.Receiver._route_ok
        old_answer = transport.DirectPeer.answer
        old_offer = transport.DirectPeer.offer
        old_resume = transfer.Transfer._resume
        old_write = transfer.Transfer._write
        slow_cancel = threading.Event()
        slow_cancel.set()

        def slow_cancellation_fixture(instance, data):
            if slow_cancel.is_set() and instance._file["name"] == "synthetic-cancel.txt":
                time.sleep(0.025)
            return old_write(instance, data)

        transfer.Transfer._write = slow_cancellation_fixture

        if args.relay:
            def without_candidates(sdp):
                return "\r\n".join(
                    line for line in sdp.splitlines()
                    if not line.startswith("a=candidate:") and line != "a=end-of-candidates"
                ) + "\r\n"

            async def offer_without_candidates(peer):
                return without_candidates(await old_offer(peer))

            async def answer_without_candidates(peer, sdp):
                return await old_answer(peer, without_candidates(sdp))

            transport.DirectPeer.offer = offer_without_candidates
            transport.DirectPeer.answer = answer_without_candidates
        if test_recovery:
            def observe_resume(instance, message):
                file = instance._file
                if file is not None and file["name"] == recovery_fixture:
                    resumed.append((file["received"], file["stage"].path))
                return old_resume(instance, message)

            transfer.Transfer._resume = observe_resume

        def diagnostic_start_batch(instance, message):
            try:
                return old_start_batch(instance, message)
            except Exception as error:
                files = message.get("files") if isinstance(message, dict) else None
                if isinstance(files, list):
                    details = [
                        {"name": item.get("name"), "size": item.get("size"),
                         "size_type": type(item.get("size")).__name__}
                        for item in files if isinstance(item, dict)
                    ]
                else:
                    details = type(files).__name__
                diagnostics.append(
                    f"Transfer._start_batch rejected {details!r}: "
                    f"{type(error).__name__}: {error}"
                )
                raise

        def diagnostic_validate_name(name):
            try:
                return old_validate_name(name)
            except Exception as error:
                diagnostics.append(
                    f"validate_name rejected synthetic name={name!r}: "
                    f"{type(error).__name__}: {error}"
                )
                raise

        def diagnostic_store_call(label, original):
            def call(instance, *args, **kwargs):
                try:
                    return original(instance, *args, **kwargs)
                except Exception as error:
                    diagnostics.append(
                        f"Store.{label} failed: {type(error).__name__}: {error}"
                    )
                    raise
            return call

        transfer.Transfer._start_batch = diagnostic_start_batch
        transfer.validate_name = diagnostic_validate_name
        storage.Store.check = diagnostic_store_call("check", old_store_check)
        storage.Store.begin = diagnostic_store_call("begin", old_store_begin)

        def diagnostic_route_ok(peer):
            result = old_route_ok(peer)
            if not result:
                connection = getattr(peer, "_connection", None)
                nominated = list(getattr(connection, "_nominated", {}).values())
                local = [getattr(candidate, "host", None)
                         for candidate in getattr(connection, "_local_candidates", [])]
                pairs = [
                    (getattr(pair, "local_addr", (None,))[0],
                     getattr(pair, "remote_addr", (None,))[0])
                    for pair in nominated
                ]
                diagnostics.append(
                    f"loopback route not nominated: local_candidates={local!r}, "
                    f"nominated_pairs={pairs!r}, channel="
                    f"{getattr(getattr(peer, 'channel', None), 'readyState', None)!r}, "
                    f"connection={getattr(getattr(peer, 'pc', None), 'connectionState', None)!r}"
                )
            return result

        transport.DirectPeer.route_ok = diagnostic_route_ok

        def controller_route_ok_during_ice(peer):
            if old_controller_route_ok(peer):
                return True
            # ICE is asynchronous after SDP answer. Avoid treating "not nominated
            # yet" as an off-route failure; never relax the route once connected.
            connection_state = getattr(getattr(peer, "pc", None), "connectionState", None)
            channel_state = getattr(getattr(peer, "channel", None), "readyState", None)
            return bool(connection_state in {"new", "connecting"} and channel_state != "open")

        controller.Receiver._route_ok = staticmethod(controller_route_ok_during_ice)
        import websockets
        original_connect = websockets.connect

        def local_connect(uri: str, *args, **kwargs):
            if uri in (f"wss://127.0.0.1:{port}/pair", f"wss://127.0.0.1:{port}/relay"):
                kwargs["ssl"] = trust
            return original_connect(uri, *args, **kwargs)

        websockets.connect = local_connect
        traced: list[str] = []
        def trace_receiver(frame, event, arg):
            if (event == "exception" and frame.f_code.co_name == "_run"
                    and arg[0] not in (StopIteration, GeneratorExit)):
                traced.append(
                    f"{frame.f_code.co_filename}:{frame.f_lineno}: "
                    f"{arg[0].__name__}"
                )
            return trace_receiver
        threading.settrace(trace_receiver)
        browser = None
        errors: list[str] = []
        console_errors: list[str] = []
        try:
            receiver.start()
            wait_events(receiver_events, "qr")
            qr = pairing_url[0] if pairing_url else None
            if not qr:
                raise AssertionError("Receiver did not produce a pairing URL.")
            with sync_playwright() as playwright:
                browser_args = ["--no-sandbox"]
                if args.relay:
                    browser_args.append("--force-webrtc-ip-handling-policy=disable_non_proxied_udp")
                browser = playwright.chromium.launch(headless=True, executable_path=executable, args=browser_args)
                context = browser.new_context(ignore_https_errors=True, accept_downloads=True)
                if not args.relay:
                    stale = context.new_page()

                    def stale_version(route):
                        response = route.fetch()
                        version = response.json()
                        version["files"]["app.js"] = "0" * 64
                        route.fulfill(response=response, json=version)

                    stale.route("**/version", stale_version)
                    stale.goto(Pairing.new(protocol=2).url(origin))
                    stale.wait_for_function(
                        """() => [...document.querySelectorAll('[role="status"]')].some(
                            el => /refresh/i.test(el.textContent) && el.getClientRects().length
                        )""",
                        timeout=10_000,
                    )
                    stale.close()
                    check_page = context.new_page()
                    check_page.goto(origin + "/check")
                    check_page.wait_for_function(
                        """() => {
                          const report = document.querySelector("#report").value;
                          return report && JSON.parse(report).result === "pass";
                        }""",
                        timeout=10_000,
                    )
                    check_page.close()
                    print("PASS: stale phone asset detected; standalone /check passed.")
                page = context.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
                page.goto(qr, wait_until="networkidle")
                confirm_events = wait_events(receiver_events, "confirm", timeout=25)
                if not confirm_events:
                    raise AssertionError(
                        f"No desktop approval event; events={history!r}; JS={errors!r}; "
                        f"status={page.locator('#status').text_content()!r}; "
                        f"ended={page.locator('#screen-ended').text_content()!r}; "
                        f"console={console_errors!r}; "
                        f"receiver exceptions={traced!r}"
                    )
                code = confirm_events[0][1]["code"]
                try:
                    page.wait_for_function(
                        "() => document.querySelector('#code-panel').hidden === false",
                        timeout=40_000,
                    )
                except Exception as error:
                    raise AssertionError(
                        f"RTC data channel did not open after desktop approval; "
                        f"status={page.locator('#status').inner_text()!r}; "
                        f"events={history!r}; diagnostics={diagnostics!r}; "
                        f"JS={errors!r}; receiver exceptions={traced!r}"
                    ) from error
                shown_code = page.locator("#code").inner_text()
                if "".join(shown_code.split()) != "".join(code.split()):
                    raise AssertionError(f"Approval code mismatch: desktop={code}, mobile={shown_code}")
                if not receiver.approve():
                    raise AssertionError(f"Desktop rejected the approval action: {history!r}")
                try:
                    page.locator("#compose").wait_for(state="visible", timeout=35_000)
                except PlaywrightError as error:
                    raise AssertionError(
                        f"No usable link after approval; events={history!r}; "
                        f"status={page.locator('#status').text_content()!r}; "
                        f"diagnostics={diagnostics[-6:]!r}; JS={errors!r}; "
                        f"receiver exceptions={traced!r}; log={receive_log.read_text()!r}"
                    ) from error
                connected = wait_events(receiver_events, "connected")
                expected_link = "relay" if args.relay else "direct"
                if not connected or connected[0][1].get("link") != expected_link:
                    raise AssertionError(f"Expected {expected_link} desktop link, got {connected!r}")
                label = "Encrypted via server" if args.relay else "Direct"
                if label.casefold() not in page.locator("footer").inner_text().casefold():
                    raise AssertionError(f"Expected visible {label!r} phone link label.")
                page.locator("#text-input").fill("E2E synthetic note")
                page.locator("#add-text").click()
                page.wait_for_function("() => document.querySelector('#send').disabled === false", timeout=20000)
                page.locator("#send").click()
                page.wait_for_function(
                    "() => !document.querySelector('#screen-success').hidden && "
                    "document.querySelector('#success-summary').textContent.includes('saved')",
                    timeout=20000,
                )
                if not any(event == "item" and data.get("value") == "E2E synthetic note"
                           for event, data in drain_events(receiver_events)):
                    raise AssertionError("Desktop did not record the mobile text item.")
                page.locator("#again").click()
                link = "https://example.invalid/receive-e2e"
                page.locator("#text-input").fill(link)
                page.locator("#add-text").click()
                page.locator("#url-review").wait_for(state="visible", timeout=10_000)
                if page.locator("#url-review").input_value() != link:
                    raise AssertionError("Mobile link review changed the synthetic URL.")
                page.locator("#url-send").click()
                page.locator("#send").click()
                page.wait_for_function(
                    "() => !document.querySelector('#screen-success').hidden && "
                    "document.querySelector('#success-summary').textContent.includes('saved')",
                    timeout=20_000,
                )
                link_items = [
                    data for event, data in drain_events(receiver_events)
                    if event == "item" and data.get("value") == link
                ]
                if len(link_items) != 1 or link_items[0].get("kind") != "link":
                    raise AssertionError(
                        f"Desktop did not classify the synthetic URL as a link: {link_items!r}"
                    )

                page.locator("#again").click()
                first = text_fixture(37_111, 17, 3)
                second = text_fixture(91_337, 29, 11)
                first_path, second_path = temp / "synthetic-one.txt", temp / "synthetic-two.txt"
                first_path.write_bytes(first)
                second_path.write_bytes(second)
                page.locator("#files").set_input_files([str(first_path), str(second_path)])
                page.locator("#review-send").click()
                page.wait_for_function(
                    "() => document.querySelector('#success-summary').textContent.includes('2 files')",
                    timeout=45_000,
                )
                received = [data for event, data in drain_events(receiver_events)
                            if event == "item" and data.get("kind") == "file"]
                if len(received) != 2:
                    raise AssertionError(
                        f"Expected two desktop file ACKs, got {received!r}; "
                        f"transfer diagnostics={diagnostics!r}; events={history!r}"
                    )
                verify_saved(received, {first_path.name: first, second_path.name: second})

                # Exercise the full supported batch count as well as the
                # two-file byte/hash check above. Keep payloads small so this
                # remains a deterministic loopback UI test.
                page.locator("#again").click()
                batch_paths = []
                batch_expected = {}
                for index in range(50):
                    payload = text_fixture(97 + index, index + 3, index * 7)
                    path = temp / f"synthetic-batch-{index:02d}.txt"
                    path.write_bytes(payload)
                    batch_paths.append(path)
                    batch_expected[path.name] = payload
                page.locator("#files").set_input_files([str(path) for path in batch_paths])
                page.locator("#review-send").click()
                page.wait_for_function(
                    "() => document.querySelector('#success-summary').textContent.includes('50 files')",
                    timeout=60_000,
                )
                batch_received = [
                    data for event, data in drain_events(receiver_events)
                    if event == "item" and data.get("kind") == "file"
                ]
                if len(batch_received) != 50:
                    raise AssertionError(
                        f"Expected 50 desktop file ACKs, got {len(batch_received)}; "
                        f"diagnostics={diagnostics!r}"
                    )
                verify_saved(batch_received, batch_expected)

                # Cancel a real multi-chunk transfer after the receiver reports progress.
                page.locator("#again").click()
                cancel_path = temp / "synthetic-cancel.txt"
                cancel_bytes = text_fixture(3 * 1024 * 1024, 7, 19)
                cancel_path.write_bytes(cancel_bytes)
                page.locator("#files").set_input_files(str(cancel_path))
                page.locator("#review-send").click()
                progress = wait_matching_event(
                    receiver_events,
                    lambda event: event[0] == "progress"
                    and event[1].get("name") == cancel_path.name,
                    timeout=20,
                )
                if progress is None:
                    raise AssertionError(
                        f"Cancellation fixture never reached multi-chunk progress; "
                        f"events={history!r}; diagnostics={diagnostics!r}"
                    )
                try:
                    page.locator("#screen-cancel").click(timeout=5_000)
                except PlaywrightError as error:
                    raise AssertionError(
                        f"Cancellation control disappeared before the click: "
                        f"status={page.locator('#status').text_content()!r}; "
                        f"events={history[-8:]!r}; exceptions={traced!r}"
                    ) from error
                finally:
                    slow_cancel.clear()
                try:
                    page.locator("#screen-review").wait_for(state="visible", timeout=12_000)
                    if not page.locator("#status").text_content().startswith("Transfer cancelled"):
                        raise AssertionError("The phone entered review without confirming cancellation.")
                except Exception as error:
                    raise AssertionError(
                        f"Mobile cancellation did not complete: status={page.locator('#status').inner_text()!r}, "
                        f"events={history[-8:]!r}, diagnostics={diagnostics!r}"
                    ) from error
                saved_root = downloads / "ClipQR"
                if any(saved_root.rglob(f"*-{cancel_path.name}")):
                    raise AssertionError("Cancelled synthetic file unexpectedly reached the Downloads folder.")
                if any(saved_root.rglob("*.part")):
                    raise AssertionError("Cancelled synthetic file left a staging file.")

                # Retry the same selection after the receiver acknowledges
                # cancellation, then verify the published bytes and digest.
                page.locator("#review-send").click()
                page.wait_for_function(
                    "() => document.querySelector('#success-summary').textContent.includes('1 file')",
                    timeout=45_000,
                )
                retry_items = [
                    data for event, data in drain_events(receiver_events)
                    if event == "item" and data.get("kind") == "file"
                    and str(data.get("value", "")).endswith(f"-{cancel_path.name}")
                ]
                if len(retry_items) != 1:
                    raise AssertionError(f"Retry did not publish exactly one file: {retry_items!r}")
                verify_saved(retry_items, {cancel_path.name: cancel_bytes})

                if test_recovery:
                    page.locator("#again").click()
                    recovery_bytes = text_fixture(4 * 1024 * 1024 + 313, 17, 2)
                    recovery_path = temp / recovery_fixture
                    recovery_path.write_bytes(recovery_bytes)
                    page.locator("#files").set_input_files(str(recovery_path))
                    page.locator("#review-send").click()
                    page.locator("#screen-success").wait_for(state="visible", timeout=90_000)
                    recovery_events = drain_events(receiver_events)
                    recovered = [
                        data for event, data in recovery_events
                        if event == "item" and data["kind"] == "file"
                        and data["value"].endswith(f"-{recovery_fixture}")
                    ]
                    if not dropped.is_set() or not resumed or resumed[0][0] <= 0:
                        raise AssertionError("The drop did not resume from a nonzero staged offset.")
                    if not any(event == "connected" and data.get("link") == "relay"
                               and data.get("recovered") for event, data in recovery_events):
                        raise AssertionError("Desktop never authenticated the replacement relay link.")
                    if len(recovered) != 1:
                        raise AssertionError(f"Recovery must publish exactly once: {recovered!r}")
                    verify_saved(recovered, {recovery_fixture: recovery_bytes})
                    if any(path.exists() for _, path in resumed):
                        raise AssertionError("A resumed staging file remained after publication.")
                    print(f"PASS: {expected_link} drop resumed over relay at {resumed[0][0]:,} bytes; SHA-256 matched.")
                if errors:
                    raise AssertionError(f"Mobile JavaScript errors: {errors}")
                try:
                    old_validate_name("synthetic-refusal.bin")
                except ValueError:
                    pass
                else:
                    raise AssertionError(
                        "Receiver unexpectedly accepted the intentionally excluded .bin extension."
                    )
                print(f"PASS: real mobile app + WSS + loopback {expected_link} + desktop approval;")
                print("      text/link ACK + link classification, two-file and 50-file batches with byte/SHA-256 checks,")
                print("      multi-chunk cancellation, and acknowledged cancel/retry with byte/SHA-256 verification.")
                print("All signaling and ICE traffic remained on 127.0.0.1; no clipboard was accessed.")
                context.close()
                browser.close()
                browser = None
        finally:
            receiver.stop()
            receiver.join(timeout=10)
            threading.settrace(None)
            websockets.connect = original_connect
            transfer.Transfer._start_batch = old_start_batch
            transfer.validate_name = old_validate_name
            storage.Store.check = old_store_check
            storage.Store.begin = old_store_begin
            transport.DirectPeer.route_ok = old_route_ok
            transport.DirectPeer.answer = old_answer
            transport.DirectPeer.offer = old_offer
            transfer.Transfer._resume = old_resume
            transfer.Transfer._write = old_write
            controller.Receiver._route_ok = staticmethod(old_controller_route_ok)
            if browser is not None:
                try:
                    browser.close()
                except PlaywrightError as error:
                    diagnostics.append(f"Browser cleanup after failure: {error}")
            if shutdown_event:
                loop.call_soon_threadsafe(shutdown_event[0].set)
            thread.join(timeout=5)
    return 0


def wait_events(events: queue.Queue[tuple[str, dict]], wanted: str, timeout: float = 12) -> list[tuple[str, dict]]:
    deadline = time.monotonic() + timeout
    found = []
    while time.monotonic() < deadline:
        try:
            event = events.get(timeout=min(0.25, max(0.01, deadline - time.monotonic())))
        except queue.Empty:
            continue
        if event[0] == wanted:
            found.append(event)
            return found
    return found


def wait_matching_event(
    events: queue.Queue[tuple[str, dict]],
    predicate,
    timeout: float = 12,
) -> tuple[str, dict] | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            event = events.get(timeout=min(0.25, max(0.01, deadline - time.monotonic())))
        except queue.Empty:
            continue
        if predicate(event):
            return event
    return None


def drain_events(events: queue.Queue[tuple[str, dict]]) -> list[tuple[str, dict]]:
    result = []
    while True:
        try:
            result.append(events.get_nowait())
        except queue.Empty:
            return result


def text_fixture(size: int, multiplier: int, offset: int) -> bytes:
    """Return exact-size deterministic UTF-8 text accepted by content validation."""
    return bytes(65 + ((index * multiplier + offset) % 26) for index in range(size))


def verify_saved(items: list[dict], expected: dict[str, bytes]) -> None:
    remaining = expected.copy()
    for item in items:
        saved = Path(item["value"])
        name = next((name for name in remaining if saved.name.endswith(f"-{name}")), None)
        if name is None:
            raise AssertionError(f"Unexpected or duplicate published file: {saved.name}")
        original = remaining.pop(name)
        actual = saved.read_bytes()
        if actual != original or hashlib.sha256(actual).digest() != hashlib.sha256(original).digest():
            raise AssertionError(f"Published bytes or SHA-256 differ: {name}")
    if remaining:
        raise AssertionError(f"Files were not published: {list(remaining)}")


if __name__ == "__main__":
    raise SystemExit(main())
