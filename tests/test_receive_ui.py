"""Real-Tk Receive flyout checks using only synthetic controller events."""
from __future__ import annotations

import os
import time
import tkinter as tk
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


def _text_controls(widget):
    result = []
    try:
        children = widget.winfo_children()
    except tk.TclError:
        return result
    for child in children:
        try:
            text = child.cget("text")
        except (tk.TclError, KeyError):
            text = None
        if text:
            result.append(str(text))
        result.extend(_text_controls(child))
    return result


def _controls(widget):
    result = []
    try:
        children = widget.winfo_children()
    except tk.TclError:
        return result
    for child in children:
        result.append(child)
        try:
            child.cget("text")
        except (tk.TclError, KeyError):
            pass
        result.extend(_controls(child))
    return result


class ReceiveUITests(unittest.TestCase):
    def setUp(self):
        backend = clipqr_gui.load_clipqr()
        backend.clipboard_payload = Mock(side_effect=AssertionError("clipboard access"))
        backend.windows_lan_choices = Mock(return_value=[("192.0.2.4", "Fixture LAN")])
        self.backend = backend
        self.errors = []
        try:
            self.widget = clipqr_gui.ClipQRWidget(clipqr=backend, tray=True)
        except tk.TclError as error:
            if _display_unavailable(error):
                self.skipTest(f"Tk display is unavailable: {error}")
            raise
        self.widget.report_callback_exception = lambda *args: self.errors.append(args)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            if self.widget.winfo_exists():
                self.widget.shutdown()
        except tk.TclError:
            pass

    def _show_state(self, state, **values):
        self.widget._receive_view = state
        for name, value in values.items():
            setattr(self.widget, name, value)
        self.widget._popup_hidden = False
        self.widget._display_receive_view()
        self.widget.update_idletasks()
        self.assertEqual(self.errors, [])

    def test_chooser_header_four_rows_and_reference_dimensions_at_dpi(self):
        w = self.widget
        for dpi in (96, 144, 192):
            with self.subTest(dpi=dpi):
                w.set_dpi(dpi)
                w.show_popup()
                w.update_idletasks()
                self.assertEqual(
                    [action["text"] for action in w.action_buttons],
                    ["Clipboard", "Local file", "Web link", "Wi-Fi network"],
                )
                self.assertEqual(w.winfo_width(), w.ui.px(300))
                self.assertLessEqual(abs(w.winfo_height() - w.ui.px(276)), 4)
                labels = _text_controls(w)
                self.assertIn("Receive", labels)
                self.assertIn("Choose what to share", labels)
        self.assertTrue(self.backend.clipboard_payload.called,
                        "only the injected clipboard mock may be probed")

    def test_receive_states_expiry_approval_and_recent_actions(self):
        w = self.widget
        w.set_dpi(96)
        expectations = {
            "preparing": (228, "Preparing secure connection…"),
            "connected": (315, "Ready to receive"),
            "progress": (328, "Cancel transfer"),
            "recent": (394, "Recently received"),
            "activity": (403, "Session activity"),
            "expired": (255, "This code has expired"),
            "interrupted": (239, "Connection interrupted"),
        }
        for state, (height, marker) in expectations.items():
            with self.subTest(state=state):
                self._show_state(state, _receive_expiry_text="Expires in 01:59",
                                 _receive_code="482 716",
                                 _receive_progress={"index": 2, "count": 3,
                                                    "name": "fixture.pdf",
                                                    "total": 100, "received": 68},
                                 _receive_items=[
                                     {"kind": "link", "value": "https://example.invalid"},
                                     {"kind": "file", "value": "synthetic/fixture.pdf"},
                                 ])
                self.assertEqual(w.minsize(), (w.ui.px(300), w.ui.px(height)))
                self.assertIn(marker, _text_controls(w))
                if state == "recent":
                    visible_actions = [getattr(control, "text", None)
                                       for control in _controls(w)]
                    for action in ("Copy", "Show", "View all", "Open folder",
                                   "Stop receiving"):
                        self.assertIn(action, visible_actions)
        w._receive_generation += 1
        generation = w._receive_generation
        w._receive_event(generation, "qr", {
            "url": "https://fixture.invalid/#synthetic-pairing-token",
            "expires": time.monotonic() + 119,
        })
        self.assertEqual(w._receive_view, "scan")
        self.assertIsNotNone(w._receive_qr)
        self.assertIn("Expires in 01:58", _text_controls(w))
        self.assertIsNotNone(w._receive_timer)
        self.assertTrue(w.tk.call("after", "info", w._receive_timer))
        with patch("clipqr_gui.time.monotonic", return_value=100):
            w._receive_event(generation, "confirm", {
                "code": "482 716", "expires": 129,
            })
            self.assertEqual(w._receive_view, "approve")
            approval_labels = _text_controls(w)
            self.assertIn("482 716", approval_labels)
            self.assertIn("Approval expires in 29 seconds", approval_labels)
            self.assertTrue(any(label.startswith("Phone ·") for label in approval_labels))
            self.assertFalse(any(term in "\n".join(approval_labels)
                                 for term in ("iPhone", "Safari")))
            self.assertIsNotNone(w._receive_timer)
            self.assertIn("Reject", _text_controls(w))
            connect = next(control for control in _controls(w)
                           if getattr(control, "text", None) == "Connect")
            w._receiver = Mock()
            connect.invoke()
            w._receiver.approve.assert_called_once_with()
        self.assertEqual(self.errors, [])

    def test_start_cancel_stale_callbacks_hide_show_and_cleanup(self):
        w = self.widget
        fake = Mock()
        guard = Mock()
        private_text = "private-fixture-text-7f1c-only"
        with patch.dict(os.environ, {"CLIPQR_RECEIVE_ORIGIN": "https://fixture.invalid"}), \
             patch.object(receive_windows, "network", return_value=("192.0.2.0/24", "fixture")), \
             patch.object(receive_windows, "guard", return_value=guard), \
             patch.object(receive_controller, "Receiver", return_value=fake):
            w.show_receive()
        fake.start.assert_called_once_with()
        self.assertTrue(w.receiving_active())
        old_generation = w._receive_generation
        w._receive_event(old_generation, "confirm", {
            "code": "123 456", "expires": time.monotonic() + 29,
        })
        self.assertEqual(w._receive_view, "approve")
        self.assertIn("123 456", _text_controls(w))
        self.assertIsNotNone(w._receive_timer)
        with patch.object(receive_windows, "notify"):
            w._receive_event(old_generation, "item",
                             {"kind": "text", "value": private_text})
        self.assertEqual(w._receive_items[0]["value"], private_text)

        w.close()
        self.assertFalse(w.winfo_viewable())
        self.assertTrue(w.receiving_active(), "hiding must not stop an active receive session")
        w.review_received()
        review_opened = bool(w.winfo_viewable())
        self.assertEqual(w._receive_view, "recent")
        history_text = "\n".join(_text_controls(w))
        self.assertNotIn(private_text, history_text,
                         "recent history must not expose raw received text")
        self.assertIn("Text message", history_text)
        private_label = next(
            control for control in _controls(w)
            if control.winfo_class() == "Label" and control.cget("text") == "Text message")
        private_label.focus_force()
        w.update()
        private_label.event_generate("<KeyPress-Return>", when="now")
        w.update()
        self.assertEqual(w._receive_view, "review_item")
        self.assertIn(private_text, _text_controls(w),
                      "raw text appears only after explicit keyboard Review")
        self.assertEqual(self.errors, [])
        prior = w._receive_view
        w._receive_event(old_generation - 1, "ended", {"message": "stale"})
        self.assertEqual(w._receive_view, prior)

        w.stop_receiving()
        fake.stop.assert_called_once_with()
        fake.join.assert_called_once_with(timeout=5)
        guard.assert_called_once_with()
        self.assertIsNone(w._receive_qr)
        self.assertEqual(w._receive_code, "")
        self.assertIsNone(w._receive_timer)
        self.assertFalse(w.receiving_active())
        self.assertEqual(w._receive_items, [])
        w._receive_event(old_generation, "item", {"kind": "text", "value": "late fixture"})
        self.assertEqual(w._receive_items, [])
        self.assertEqual(self.errors, [])
        self.assertTrue(review_opened, "Review action should show the hidden tray window")

    def test_activity_has_30_private_scrollable_rows_and_clear_invalidates_actions(self):
        w = self.widget
        items = [
            {"kind": "text", "value": f"private activity fixture {index:02d}"}
            for index in range(30)
        ]
        self._show_state("activity", _receive_items=items)
        labels = "\n".join(_text_controls(w))
        self.assertNotIn("private activity fixture", labels)
        self.assertIn("Text message", labels)
        self.assertIn("Clear activity", labels)
        self.assertIn("Open folder", labels)
        self.assertIn("Stop receiving", labels)
        self.assertEqual(w.minsize(), (w.ui.px(300), w.ui.px(403)))
        w.deiconify()
        w.update_idletasks()

        canvas = next(control for control in _controls(w)
                      if isinstance(control, tk.Canvas)
                      and bool(int(control.cget("takefocus")))
                      and control.cget("yscrollcommand"))
        rows = canvas.winfo_children()[0]
        row_frames = rows.winfo_children()
        self.assertEqual(len(row_frames), 30)
        self.assertGreater(float(canvas.cget("scrollregion").split()[3]),
                           canvas.winfo_height())
        canvas.yview_moveto(0)
        w.update_idletasks()
        top = canvas.yview()[0]
        canvas.yview_scroll(100, "units")
        w.update_idletasks()
        self.assertGreater(canvas.yview()[0], top,
                           "activity must scroll beyond its initial viewport")
        canvas.yview_moveto(1)
        w.update_idletasks()
        self.assertAlmostEqual(canvas.yview()[1], 1.0, places=2,
                               msg="the final activity row must be reachable")
        scroll_bottom = float(canvas.cget("scrollregion").split()[3])
        self.assertGreaterEqual(canvas.canvasy(canvas.winfo_height()), scroll_bottom - 2)
        self.assertIn("private activity fixture 29", items[-1]["value"])

        old_copy = next(control for control in _controls(w)
                        if getattr(control, "text", None) == "Copy")
        clear = next(control for control in _controls(w)
                     if getattr(control, "text", None) == "Clear activity")
        copy_effect = Mock()
        with patch.object(w, "_receive_copy", copy_effect):
            clear.invoke()
            self.assertEqual(w._receive_items, [])
            old_copy.invoke()
            copy_effect.assert_not_called()
        self.assertIn("Nothing received yet.", _text_controls(w))
        self.assertEqual(self.errors, [])

    def test_pairing_expiry_stops_session_and_clears_qr(self):
        w = self.widget
        receiver = Mock()
        guard = Mock()
        with patch.dict(os.environ, {"CLIPQR_RECEIVE_ORIGIN": "https://fixture.invalid"}), \
             patch.object(receive_windows, "network", return_value=("192.0.2.0/24", "fixture")), \
             patch.object(receive_windows, "guard", return_value=guard), \
             patch.object(receive_controller, "Receiver", return_value=receiver):
            w.show_receive()
        generation = w._receive_generation
        w._receive_event(generation, "qr", {
            "url": "https://fixture.invalid/#synthetic-expiry-fixture",
            "expires": time.monotonic() + 119,
        })
        self.assertEqual(w._receive_view, "scan")
        self.assertIsNotNone(w._receive_qr)
        self.assertIsNotNone(w._receive_timer)
        w._receive_deadline = 200
        with patch("clipqr_gui.time.monotonic", return_value=200):
            w._receive_tick()
        self.assertEqual(w._receive_view, "expired")
        self.assertIsNone(w._receive_qr)
        self.assertIsNone(w._receive_timer)
        self.assertFalse(w.receiving_active())
        receiver.stop.assert_called_once_with()
        receiver.join.assert_called_once_with(timeout=5)
        guard.assert_called_once_with()
        self.assertEqual(self.errors, [])

    def test_clipboard_probe_race_does_not_stall_receive_qr(self):
        w = self.widget
        w.show_popup()
        w.update_idletasks()
        stale_probe = w._probe_id
        with patch.dict(os.environ, {"CLIPQR_RECEIVE_ORIGIN": "https://fixture.invalid"}), \
             patch.object(receive_windows, "network", return_value=(24, "fixture")), \
             patch.object(receive_windows, "guard", return_value=Mock()), \
             patch.object(receive_controller, "Receiver", return_value=Mock()):
            w.show_receive()
        generation = w._receive_generation
        w._post(w._chooser_clipboard_done, stale_probe, ("text", "stale"))
        w._post(w._receive_event, generation, "qr", {
            "url": "https://fixture.invalid/#synthetic-race-test",
            "expires": time.monotonic() + 119,
        })
        w._drain_ui_queue()
        self.assertEqual(w._receive_view, "scan")
        self.assertIsNotNone(w._receive_qr)
        self.assertIsNotNone(w._queue_after)
        self.assertEqual(self.errors, [])

    def test_theme_following_screen_and_dark_network_changed_example(self):
        w = self.widget
        appearances = (
            ({"bg": "#f7f9fc", "fg": "#20242b", "muted": "#4d596c",
              "accent": "#005fb8", "card": "#ffffff", "border": "#d6dde8",
              "header_tile": "#e7f1fc", "error": "#b42318"}, False),
            ({"bg": "#222b39", "fg": "#f5f7fc", "muted": "#b8c3d3",
              "accent": "#9dc8ff", "card": "#2e394a", "border": "#445269",
              "header_tile": "#303f56", "error": "#ffb4ab"}, False),
        )
        for colors, contrast in appearances:
            with self.subTest(background=colors["bg"]), \
                 patch("clipqr_style._system_appearance", return_value=(colors, contrast)):
                w.ui.refresh(dpi=96)
                self._show_state("connected")
                self.assertEqual(w.panel.cget("bg"), colors["bg"])
                connected_labels = _text_controls(w)
                self.assertIn("Ready to receive", connected_labels)
                self.assertIn("Phone · Securely connected", connected_labels)
                self.assertFalse(any(term in "\n".join(connected_labels)
                                     for term in ("iPhone", "Safari")))
        dark = {
            "bg": "#222b39", "fg": "#f5f7fc", "muted": "#b8c3d3",
            "accent": "#9dc8ff", "card": "#2e394a", "border": "#445269",
            "header_tile": "#303f56", "error": "#ffb4ab",
        }
        with patch("clipqr_style._system_appearance",
                   return_value=(appearances[0][0], False)):
            self._show_state("network_changed", _receive_message="Network changed.")
        self.assertEqual(w.panel.cget("bg"), dark["bg"])
        self.assertIn("Connection stopped", _text_controls(w))
        self.assertIn("Network changed.", _text_controls(w))


if __name__ == "__main__":
    unittest.main()
