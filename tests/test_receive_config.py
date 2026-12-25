"""Focused Receive configuration and expiry validation checks."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tkinter as tk
import types
import unittest
from unittest.mock import Mock, patch

import clipqr_gui
import clipqr_receive.controller as receive_controller
import clipqr_receive.windows as receive_windows


def _display_unavailable(error):
    message = str(error).lower()
    return any(part in message for part in (
        "no display name", "couldn't connect to display", "cannot open display",
        "failed to connect to", "application initialization failed",
    ))


class ReceiveOriginConfigTests(unittest.TestCase):
    def test_hardcoded_default_origin_is_removed(self):
        self.assertFalse(hasattr(clipqr_gui, "DEFAULT_RECEIVE_ORIGIN"))

    def test_absent_origin_requires_explicit_configuration(self):
        with patch.dict(os.environ, {}, clear=True), \
             self.assertRaises(ValueError) as raised:
            clipqr_gui.receive_origin_from_env()
        self.assertIn("CLIPQR_RECEIVE_ORIGIN", str(raised.exception))

    def test_blank_origin_is_rejected(self):
        with patch.dict(os.environ, {"CLIPQR_RECEIVE_ORIGIN": "   "}), \
             self.assertRaises(ValueError):
            clipqr_gui.receive_origin_from_env()

    def test_malformed_origins_are_rejected(self):
        malformed = (
            "fixture.invalid",
            "http://fixture.invalid",
            "https://",
            "https://fixture.invalid/",
            "https://fixture.invalid/path",
            "https://fixture.invalid?query=1",
            "https://fixture.invalid#fragment",
            "https://user@fixture.invalid",
            "https://user:pass@fixture.invalid",
            "https://fixture.invalid:0",
            "https://fixture.invalid:notaport",
        )
        for origin in malformed:
            with self.subTest(origin=origin):
                self.assertFalse(clipqr_gui._is_valid_receive_origin(origin))
                with patch.dict(os.environ, {"CLIPQR_RECEIVE_ORIGIN": origin}), \
                     self.assertRaises(ValueError):
                    clipqr_gui.receive_origin_from_env()

    def test_wrong_origin_types_are_rejected(self):
        for origin in (None, 123, b"https://fixture.invalid", ["https://fixture.invalid"]):
            with self.subTest(origin=origin):
                self.assertFalse(clipqr_gui._is_valid_receive_origin(origin))

    def test_valid_bare_https_origin_is_accepted(self):
        origin = " https://fixture.invalid "
        with patch.dict(os.environ, {"CLIPQR_RECEIVE_ORIGIN": origin}):
            self.assertEqual(
                clipqr_gui.receive_origin_from_env(), "https://fixture.invalid"
            )

    def test_expiry_rejects_wrong_types(self):
        for value in (None, True, "129", [], {}):
            with self.subTest(value=value), self.assertRaises(TypeError):
                clipqr_gui._receive_expiry({"expires": value})


class ReceiveControllerConfigTests(unittest.TestCase):
    pass


class ReceiveControllerDeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_qr_deadline_starts_only_after_server_ready(self):
        events = []
        qr_seen = asyncio.Event()

        class FakePairing:
            room = "0" * 32

            def url(self, origin):
                return f"{origin}/#fixture"

        class FakeSocket:
            def __init__(self):
                self.incoming = asyncio.Queue()
                self.sent = []

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def send(self, value):
                self.sent.append(value)

            async def recv(self):
                return await self.incoming.get()

            async def close(self):
                pass

        socket = FakeSocket()
        web_module = types.SimpleNamespace(connect=lambda *_args, **_kwargs: socket)

        def emit(event, data):
            events.append((event, data))
            if event == "qr":
                qr_seen.set()

        receiver = receive_controller.Receiver(
            "https://fixture.invalid", "192.0.2.4", 24, emit, lambda: True
        )
        receiver._loop = asyncio.get_running_loop()
        with (
            patch.dict(sys.modules, {"websockets": web_module}),
            patch("clipqr_receive.controller.Pairing.new", return_value=FakePairing()),
        ):
            task = asyncio.create_task(receiver._run())
            try:
                await asyncio.sleep(0)
                self.assertEqual(receiver._session.qr_deadline, None)
                self.assertEqual(receiver._session.state.value, "PREPARING")
                await socket.incoming.put(json.dumps({"op": "ready"}))
                await asyncio.wait_for(qr_seen.wait(), timeout=1)
                self.assertEqual(receiver._session.state.value, "WAITING_FOR_PHONE")
                self.assertGreater(receiver._session.qr_deadline, 0)
                self.assertIn("qr", [event for event, _ in events])
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                receiver._executor.shutdown(wait=True, cancel_futures=True)


class ReceiveShowConfigTests(unittest.TestCase):
    def setUp(self):
        backend = clipqr_gui.load_clipqr()
        backend.clipboard_payload = Mock(side_effect=AssertionError("clipboard access"))
        backend.windows_lan_choices = Mock(return_value=[("192.0.2.4", "Fixture LAN")])
        self.backend = backend
        try:
            self.widget = clipqr_gui.ClipQRWidget(clipqr=backend, tray=True)
        except tk.TclError as error:
            if _display_unavailable(error):
                self.skipTest(f"Tk display is unavailable: {error}")
            raise
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            if self.widget.winfo_exists():
                self.widget.shutdown()
        except tk.TclError:
            pass

    def test_show_receive_rejects_absent_and_malformed_origin_before_starting(self):
        for env, expected in (
            ({}, "Set CLIPQR_RECEIVE_ORIGIN"),
            ({"CLIPQR_RECEIVE_ORIGIN": "http://fixture.invalid"}, "bare HTTPS origin"),
        ):
            with self.subTest(env=env):
                receiver = Mock()
                network = Mock(return_value=("192.0.2.0/24", "fixture"))
                with patch.dict(os.environ, env, clear=True), \
                     patch.object(receive_windows, "network", network), \
                     patch.object(receive_windows, "guard", return_value=Mock()), \
                     patch.object(receive_controller, "Receiver", receiver):
                    self.widget.show_receive()
                self.assertEqual(self.widget._receive_view, "ended")
                self.assertIn(expected, self.widget._receive_message)
                receiver.assert_not_called()
                network.assert_not_called()


if __name__ == "__main__":
    unittest.main()
