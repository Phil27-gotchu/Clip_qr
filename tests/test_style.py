"""Real-Tk smoke tests for FlyoutStyle; no clipboard or network access."""
import tkinter as tk
import unittest
from unittest.mock import patch

from clipqr_style import (FlyoutStyle, _DARK, _LIGHT, _contrast_accent,
                          _contrast_ratio)
from tk_pump import pump_tk


def display_missing(error):
    text = str(error).lower()
    return any(s in text for s in ("display", "application initialization failed"))


class FlyoutStyleTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            if display_missing(error):
                self.skipTest(f"Tk display unavailable: {error}")
            raise
        self.root.geometry("400x240")
        self.root.tk.call("tk", "scaling", 1.0)
        self.addCleanup(self.root.destroy)

    def test_scale_theme_and_component_contract(self):
        with patch("clipqr_style._system_appearance", return_value=(dict(_LIGHT), False)):
            ui = FlyoutStyle(self.root)
            for dpi in (96, 144, 192):
                ui.refresh(dpi)
                self.assertEqual(ui.px(10), round(10 * dpi / 96))
                self.root.geometry(f"{ui.px(300)}x{ui.px(200)}")
                self.assertEqual(ui.colors["bg"], _LIGHT["bg"])
                self.assertLess(ui.font(13)[1], 0)
                frame = tk.Frame(self.root, width=ui.px(270), height=ui.px(180))
                frame.pack_propagate(False)
                header = ui.header(frame, None, lambda: None)
                header.pack(fill="x")
                label = ui.label(frame, "Title", "title")
                label.pack(fill="x")
                button = ui.button(frame, "Continue", lambda: None, primary=True)
                button.pack(fill="x")
                row = ui.row(frame, "Copy link", "copy", lambda: None, "Ready")
                row.pack(fill="x")
                frame.pack()
                pump_tk(self.root)
                self.assertEqual(button.cget("text"), "Continue")
                self.assertEqual(int(float(header.cget("height"))), ui.px(26))
                self.assertEqual(row.winfo_width(), ui.px(270))
                button._enter(None)
                self.assertTrue(button.hover)
                self.assertGreaterEqual(int(float(row.cget("height"))), ui.px(43))
                frame.destroy()

    def test_dark_and_high_contrast_palette_refresh(self):
        ui = FlyoutStyle(self.root)
        with patch("clipqr_style._system_appearance", return_value=(dict(_DARK), False)):
            ui.refresh(144)
            self.assertEqual(ui.colors, _DARK)
            self.assertEqual(ui.dpi, 144)
        contrast = dict(_DARK, bg="#000000", fg="#ffffff", card="#000000")
        with patch("clipqr_style._system_appearance", return_value=(contrast, True)):
            ui.refresh(192)
            self.assertTrue(ui.high_contrast)
            self.assertEqual(ui.colors["fg"], "#ffffff")

    def test_keyboard_invocation_and_disabled_row(self):
        ui = FlyoutStyle(self.root)
        calls = []
        button = ui.button(self.root, "Run", lambda: calls.append("button"))
        row = ui.row(self.root, "Enabled", None, lambda: calls.append("row"))
        disabled = ui.row(self.root, "Disabled", None, lambda: calls.append("bad"), disabled=True)
        for widget in (button, row, disabled):
            widget.pack()
        pump_tk(self.root)
        button.invoke()
        row.focus_force()
        pump_tk(self.root)
        row.event_generate("<Return>")
        disabled.focus_force()
        pump_tk(self.root)
        disabled.event_generate("<Return>")
        pump_tk(self.root)
        self.assertEqual(calls, ["button", "row"])

    def test_action_state_detail_mouse_and_fixed_geometry(self):
        ui = FlyoutStyle(self.root)
        calls = []
        row = ui.row(self.root, "Clipboard", "clipboard",
                     lambda: calls.append("row"))
        row.pack(fill="x")
        pump_tk(self.root)
        self.assertEqual(row.cget("text"), "Clipboard")
        self.assertEqual(row.cget("detail"), "")
        self.assertEqual(row.winfo_height(), ui.px(32))
        row.configure(detail="Copied")
        pump_tk(self.root)
        self.assertEqual(row["detail"], "Copied")
        self.assertEqual(row.winfo_height(), ui.px(43))
        row.event_generate("<Button-1>", x=ui.px(8), y=ui.px(21))
        self.assertEqual(calls, ["row"], "clicking blank surface should invoke")
        row.configure(state="disabled")
        self.assertEqual(row.cget("state"), "disabled")
        row.invoke()
        self.assertEqual(calls, ["row"])
        before = row.winfo_height()
        row.focus_force()
        pump_tk(self.root)
        self.assertEqual(row.winfo_height(), before, "focus ring must not resize action")
        button = ui.button(self.root, "Save", lambda: None, icon="save")
        button.pack()
        pump_tk(self.root)
        self.assertEqual(button.winfo_height(), ui.px(33))
        self.assertGreater(button.winfo_width(), ui.px(20))

    def test_header_badge_width_and_redraw_releases_glyph_images(self):
        ui = FlyoutStyle(self.root)
        container = tk.Frame(self.root, width=ui.px(300), height=ui.px(80))
        container.pack()
        container.pack_propagate(False)
        header = ui.header(container, lambda: None, lambda: None)
        pump_tk(self.root)
        badge = header.winfo_children()[0]
        self.assertEqual(int(float(badge.cget("width"))), ui.px(26))
        badge._draw()
        first_count = len(badge._glyph_refs)
        badge._draw()
        self.assertEqual(len(badge._glyph_refs), first_count)
        closer = header.winfo_children()[-1]
        self.assertEqual(int(float(closer.cget("width"))), ui.px(24))

    def test_accent_extremes_are_adjusted_to_readable_contrast(self):
        for background, foreground, accent in (
            ("#ffffff", "#000000", "#ffffff"),
            ("#000000", "#ffffff", "#000000"),
        ):
            adjusted = _contrast_accent(accent, background, foreground)
            self.assertGreaterEqual(_contrast_ratio(adjusted, background), 4.5)
            self.assertNotEqual(adjusted, accent)

    def test_primary_focus_and_reenabled_row(self):
        ui = FlyoutStyle(self.root)
        primary = ui.button(self.root, "Continue", lambda: None, primary=True)
        row = ui.row(self.root, "Clipboard", "clipboard", lambda: None,
                     disabled=True)
        primary.pack()
        row.pack()
        pump_tk(self.root)
        height = primary.winfo_height()
        primary.focus_force()
        pump_tk(self.root)
        self.assertTrue(primary.focused)
        self.assertEqual(primary.winfo_height(), height)
        self.assertEqual(row.cget("takefocus"), "0")
        row.configure(state="normal")
        pump_tk(self.root)
        self.assertEqual(row.cget("takefocus"), "1")
        self.assertEqual(row.base_fill, ui.colors["card"])
        row.focus_force()
        pump_tk(self.root)
        self.assertTrue(row.focused)


if __name__ == "__main__":
    unittest.main()
