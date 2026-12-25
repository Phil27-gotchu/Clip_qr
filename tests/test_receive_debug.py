"""Tests for live --debug tracing and the approval-timer cancellation fix."""

from __future__ import annotations

import io
import os
import time
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

import clipqr_gui
from clipqr_receive import debug


class ReceiveDebugTests(unittest.TestCase):
    def tearDown(self) -> None:
        debug.enable(False)

    def test_trace_redacts_sensitive_keys_and_formats_timestamp(self) -> None:
        buf = io.StringIO()
        debug.enable(True)
        with redirect_stderr(buf):
            debug.trace(
                "test",
                "event_name",
                secret="super-secret",
                payload="private text",
                value="https://example.com/private",
                url="https://example.com/#frag",
                reason="ok",
            )
        out = buf.getvalue()
        self.assertIn("[clipqr:test] event_name", out)
        self.assertIn("reason=ok", out)
        self.assertIn("secret=<redacted len=12>", out)
        self.assertIn("payload=<redacted len=12>", out)
        self.assertIn("value=<redacted len=27>", out)
        self.assertIn("url=<redacted len=25>", out)
        self.assertNotIn("super-secret", out)
        self.assertNotIn("private text", out)
        self.assertNotIn("example.com", out)

    def test_trace_noop_when_disabled(self) -> None:
        buf = io.StringIO()
        debug.enable(False)
        with patch.dict(os.environ, {"CLIPQR_DEBUG": ""}, clear=False), redirect_stderr(buf):
            debug.trace("test", "hidden", reason="ok")
        self.assertEqual(buf.getvalue(), "")


class ApprovalTimerRegressionTests(unittest.TestCase):
    def test_connected_session_cancels_and_ignores_approval_timer(self) -> None:
        w = clipqr_gui.ClipQRWidget(tray=True)
        self.addCleanup(w.shutdown)
        receiver = Mock()
        receiver.approved = False
        receiver.approve.side_effect = lambda: setattr(receiver, "approved", True) or True
        w._receiver = receiver
        w._receive_generation = 1
        w._receive_view = "approve"
        w._receive_deadline = time.monotonic() + 30
        w._receive_timer = w.after(60_000, lambda: None)

        w._receive_approve()
        self.assertTrue(receiver.approved)
        self.assertIsNone(w._receive_timer)

        w._receive_event(1, "connected", {"folder": "C:\\Temp", "link": "direct"})
        self.assertEqual(w._receive_view, "connected")
        self.assertIsNone(w._receive_timer)

        # Even if a stale deadline fires while connected, it must not stop the session.
        w._receive_deadline = time.monotonic() - 5
        w._receive_tick()
        self.assertEqual(w._receive_view, "connected")
        receiver.stop.assert_not_called()


if __name__ == "__main__":
    unittest.main()
