"""Small, reusable visual layer for the ClipQR Tk flyout."""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import tkinter as tk
from tkinter import font as tkfont
from PIL import Image, ImageDraw, ImageTk


_LIGHT = dict(bg="#f7f9fc", fg="#20242b", muted="#4d596c", accent="#005fb8",
              card="#ffffff", border="#d6dde8", header_tile="#e7f1fc", error="#b42318")
_DARK = dict(bg="#222b39", fg="#f5f7fc", muted="#b8c3d3", accent="#93c5fd",
             card="#2e394a", border="#445269", header_tile="#303f56", error="#ffb4ab")


def _macos_light_appearance(style_text=None):
    """Return True when Mac appearance is light. Dark mode is AppleInterfaceStyle=Dark."""
    if style_text is None:
        try:
            proc = subprocess.run(
                ["defaults", "read", "-g", "AppleInterfaceStyle"],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=4,
                text=True,
            )
            style_text = proc.stdout if proc.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            style_text = ""
    return "dark" not in (style_text or "").strip().lower()


def _system_appearance():
    light, accent, contrast = True, None, False
    if sys.platform == "darwin":
        light = _macos_light_appearance()
    elif os.name == "nt":
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                 r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
            light = bool(winreg.QueryValueEx(key, "AppsUseLightTheme")[0])
            winreg.CloseKey(key)
        except (OSError, ImportError):
            pass
        try:
            class HIGHCONTRAST(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("dwFlags", ctypes.c_uint),
                            ("lpszDefaultScheme", ctypes.c_wchar_p)]
            hc = HIGHCONTRAST(ctypes.sizeof(HIGHCONTRAST), 0, None)
            ctypes.windll.user32.SystemParametersInfoW(0x0042, hc.cbSize,
                                                        ctypes.byref(hc), 0)
            contrast = bool(hc.dwFlags & 1)
            if contrast:
                # System colors remain legible in user-selected contrast themes.
                color = lambda i: "#%02x%02x%02x" % tuple(
                    (ctypes.windll.user32.GetSysColor(i) >> n) & 255 for n in (0, 8, 16))
                return dict(bg=color(5), fg=color(8), muted=color(8), accent=color(13),
                            card=color(5), border=color(8), header_tile=color(5),
                            error=color(12), highlighted_text=color(14)), True
        except (AttributeError, OSError):
            pass
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                 r"Software\Microsoft\Windows\DWM")
            raw = winreg.QueryValueEx(key, "AccentColor")[0]
            winreg.CloseKey(key)
            accent = "#%02x%02x%02x" % (raw & 255, (raw >> 8) & 255, (raw >> 16) & 255)
            accent = _contrast_accent(accent, _LIGHT["bg"] if light else _DARK["bg"],
                                      _LIGHT["fg"] if light else _DARK["fg"])
        except (OSError, ImportError):
            pass
    colors = dict(_LIGHT if light else _DARK)
    if accent:
        colors["accent"] = accent
    return colors, False


def _luminance(color):
    channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    channels = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
                for v in channels]
    return sum(v * w for v, w in zip(channels, (0.2126, 0.7152, 0.0722)))


def _contrast_ratio(a, b):
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _contrast_accent(accent, background, foreground):
    """Preserve the OS accent where possible; mix toward readable foreground."""
    if _contrast_ratio(accent, background) >= 4.5:
        return accent
    a = [int(accent[i:i + 2], 16) for i in (1, 3, 5)]
    f = [int(foreground[i:i + 2], 16) for i in (1, 3, 5)]
    for step in range(1, 101):
        amount = step / 100
        mixed = "#%02x%02x%02x" % tuple(round(x + (y - x) * amount)
                                        for x, y in zip(a, f))
        if _contrast_ratio(mixed, background) >= 4.5:
            return mixed
    return foreground


class Action(tk.Canvas):
    """Rounded, keyboard-operable action surface shared by rows and buttons."""
    def __init__(self, style, parent, kind, text, command, *, icon=None, detail="",
                 state="normal", height=32, width=None, primary=False,
                 fill=None, foreground=None):
        self.style, self.kind, self.text, self.detail = style, kind, text, detail
        self.command, self.icon, self.primary = command, icon, primary
        self.action_state = state
        self.fixed_width = width
        self.dip_height = height
        self.base_fill = fill or style.colors["card"]
        self._enabled_fill = self.base_fill
        if kind == "row" and state == "disabled":
            self.base_fill = style.colors["bg"]
        self.base_fg = foreground or style.colors["fg"]
        self.hover = self.focused = False
        super().__init__(parent, width=style.px(width) if width else style.px(120),
                         height=style.px(height), bg=parent.cget("bg") if kind == "header"
                         else style.colors["bg"], bd=0, highlightthickness=0,
                         takefocus=(state != "disabled" and
                                    (kind != "header" or command is not None)))
        self._image = None
        self.bind("<Configure>", self._draw, add="+")
        self.bind("<Enter>", self._enter, add="+")
        self.bind("<Leave>", self._leave, add="+")
        self.bind("<FocusIn>", self._focus_in, add="+")
        self.bind("<FocusOut>", self._focus_out, add="+")
        self.bind("<Button-1>", self._click, add="+")
        self.bind("<space>", self._activate, add="+")
        self.bind("<Return>", self._activate, add="+")
        self.configure(cursor="hand2" if state == "normal" and command else "")
        self._size_to_text()

    def _size_to_text(self):
        if self.fixed_width:
            self.configure(width=self.style.px(self.fixed_width))
        elif self.kind == "button":
            f = tkfont.Font(root=self, font=self.style.font(12, True))
            width = f.measure(self.text) + self.style.px(20)
            if self.icon:
                width += self.style.px(20)  # glyph plus gap
            self.configure(width=max(self.style.px(45), width))
        elif self.kind == "row":
            self.configure(width=self.style.px(270))

    def _draw(self, _event=None):
        try:
            width, height = max(1, self.winfo_width()), self.style.px(self.dip_height)
            self.configure(height=height)
            if width < 3 or height < 3:
                return
            self._glyph_refs = []
            scale = 3
            image = Image.new("RGBA", (width * scale, height * scale), (0, 0, 0, 0))
            draw = ImageDraw.Draw(image)
            s = self.style.px(5) * scale
            border = self.style.colors["accent"] if self.focused else self.style.colors["border"]
            fill = self.base_fill
            if self.hover and self.action_state == "normal":
                fill = self._hover_color(fill)
            if self.kind == "header" or (self.kind == "button" and self.primary):
                border = fill if not self.focused else self.style.colors["accent"]
            if self.action_state == "disabled":
                border = self.style.colors["border"]
                fill = self.base_fill
            inset = 0 if self.kind == "row" else scale
            draw.rounded_rectangle((inset, inset, width * scale - 1 - inset,
                                    height * scale - 1 - inset), radius=s, fill=fill,
                                   outline=border, width=scale)
            if self.kind == "button" and self.primary and self.focused:
                ring_inset = self.style.px(2) * scale
                draw.rounded_rectangle((ring_inset, ring_inset,
                                        width * scale - 1 - ring_inset,
                                        height * scale - 1 - ring_inset),
                                       radius=max(1, s - ring_inset),
                                       outline=self.style.colors.get(
                                           "highlighted_text", "#ffffff"), width=scale)
            image = image.resize((width, height), Image.Resampling.LANCZOS)
            self._image = ImageTk.PhotoImage(image, master=self)
            self.delete("all")
            self.create_image(0, 0, image=self._image, anchor="nw")
            fg = self.style.colors["muted"] if self.action_state == "disabled" else self.base_fg
            if self.kind == "button" and self.primary:
                fg = self.style.colors.get("highlighted_text", self.base_fg)
            self._draw_content(width, height, fg)
        except (tk.TclError, ValueError):
            return

    def _draw_content(self, width, height, fg):
        p = self.style.px
        image_name = self.icon
        if self.kind == "row":
            if image_name:
                self._put_glyph(image_name, 16, p(18), height // 2,
                                self.style.colors["muted"] if self.action_state == "disabled"
                                else self.style.colors["accent"])
            x = p(36) if image_name else p(10)
            if self.detail:
                self.create_text(x, height // 2 - p(7), text=self.text, anchor="w",
                                 fill=fg, font=self.style.font(
                                     13, self.action_state != "disabled"))
                self.create_text(x, height // 2 + p(9), text=self.detail, anchor="w",
                                 fill=self.style.colors["muted"], font=self.style.font(11))
            else:
                self.create_text(x, height // 2, text=self.text, anchor="w", fill=fg,
                                 font=self.style.font(13, self.action_state != "disabled"))
            if self.action_state != "disabled":
                self._put_glyph("chevron", 8, width - p(14), height // 2,
                                self.style.colors["muted"])
        elif self.kind == "button":
            glyph_px = p(14) if self.icon else 0
            text_width = tkfont.Font(root=self, font=self.style.font(12, True)).measure(self.text)
            content_width = text_width + glyph_px + (p(6) if self.icon else 0)
            x = (width - content_width) // 2
            if self.icon:
                self._put_glyph(self.icon, 14, x + glyph_px // 2, height // 2, fg)
                x += glyph_px + p(6)
            self.create_text(x, height // 2, text=self.text, anchor="w",
                             fill=fg, font=self.style.font(12, True))
        elif image_name:
            self._put_glyph(image_name, 16 if image_name != "close" else 12,
                            width // 2, height // 2, fg)
        elif self.kind == "header":
            self.create_text(width // 2, height // 2, text="×" if self.command else "▦",
                             fill=fg, font=self.style.font(15, True))

    def _put_glyph(self, name, size, x, y, color):
        try:
            from clipqr_assets import glyph
            image = ImageTk.PhotoImage(glyph(name, self.style.px(size), color), master=self)
            self._glyph_refs.append(image)
            self.create_image(x, y, image=image)
        except (ImportError, AttributeError, RuntimeError, tk.TclError):
            pass

    def _enter(self, _event):
        self.hover = self.action_state == "normal" and self.command is not None
        if self.hover:
            self.configure(cursor="hand2")
        self._draw()

    def _leave(self, _event):
        self.hover = False
        self._draw()

    def _focus_in(self, _event):
        self.focused = True
        self._draw()

    def _focus_out(self, _event):
        self.focused = False
        self._draw()

    def _click(self, _event):
        self.focus_set()
        self.invoke()
        return "break"

    def _activate(self, _event):
        self.invoke()
        return "break"

    @staticmethod
    def _mix(color, target, amount):
        values = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
        goals = [int(target[i:i + 2], 16) for i in (1, 3, 5)]
        return "#%02x%02x%02x" % tuple(
            round(a + (b - a) * amount) for a, b in zip(values, goals))

    def _hover_color(self, color):
        if self.kind == "button" and self.primary:
            target = "#000000" if _luminance(self.base_fg) > 0.5 else "#ffffff"
            return self._mix(color, target, 0.08)
        return self._mix(color, self.style.colors["fg"], 0.035)

    def invoke(self):
        if self.action_state == "normal" and self.command:
            return self.command()

    def configure(self, cnf=None, **kwargs):
        if isinstance(cnf, dict):
            kwargs = {**cnf, **kwargs}
            cnf = None
        rerender = False
        if "state" in kwargs:
            self.action_state = kwargs.pop("state")
            kwargs["cursor"] = "hand2" if self.action_state == "normal" and self.command else ""
            kwargs["takefocus"] = (self.action_state != "disabled" and
                                   (self.kind != "header" or self.command is not None))
            if self.kind == "row":
                self.base_fill = (self.style.colors["bg"] if self.action_state == "disabled"
                                  else self._enabled_fill)
            rerender = True
        if "text" in kwargs:
            self.text = kwargs.pop("text")
            rerender = True
        if "detail" in kwargs:
            self.detail = kwargs.pop("detail")
            if self.kind == "row":
                self.dip_height = 43 if self.detail else 32
                kwargs["height"] = self.style.px(self.dip_height)
            rerender = True
        result = super().configure(cnf, **kwargs)
        if rerender:
            self._size_to_text()
            self._draw()
        return result

    config = configure

    def cget(self, key):
        if key == "text":
            return self.text
        if key == "detail":
            return self.detail
        if key == "state":
            return self.action_state
        return super().cget(key)

    def __getitem__(self, key):
        return self.cget(key)


class FlyoutStyle:
    def __init__(self, root):
        self.root = root
        self.dpi = 96
        self.colors = {}
        self.high_contrast = False
        self._font_family = None
        self._font_bold_family = None
        self.refresh()

    def px(self, dip):
        return max(1, round(float(dip) * self.dpi / 96))

    def refresh(self, dpi=None):
        if dpi is None:
            try:
                dpi = round(float(self.root.winfo_fpixels("1i")))
            except (tk.TclError, TypeError, ValueError):
                dpi = 96
        self.dpi = max(48, int(dpi))
        self.colors, self.high_contrast = _system_appearance()
        try:
            self.root.configure(bg=self.colors["bg"])
        except tk.TclError:
            pass

    def font(self, size, bold=False):
        # Tk font sizes are points; negative values are pixel sizes, matching
        # the caller's DIP sizing and avoiding a second OS scaling pass.
        if self._font_family is None:
            if sys.platform == "darwin":
                family = ".AppleSystemUIFont"
                bold_family = ".AppleSystemUIFont"
            else:
                family = "Segoe UI Variable Text"
                bold_family = "Segoe UI Variable Text Semibold"
            try:
                families = tkfont.families(self.root)
                if family not in families:
                    family = "Helvetica Neue" if sys.platform == "darwin" else "Segoe UI"
                    if family not in families:
                        family = "Segoe UI" if sys.platform != "darwin" else "Helvetica"
                if bold_family not in families:
                    bold_family = family
            except tk.TclError:
                if sys.platform == "darwin":
                    family, bold_family = "Helvetica Neue", "Helvetica Neue"
                else:
                    family, bold_family = "Segoe UI", "Segoe UI"
            self._font_family = family
            self._font_bold_family = bold_family
        family = self._font_bold_family if bold else self._font_family
        return (family, -self.px(size), "normal")

    def label(self, parent, text, role="body"):
        sizes = {"title": 19, "body": 13, "muted": 12, "caption": 12, "error": 12}
        color = {"title": "fg", "body": "fg", "muted": "muted",
                 "caption": "muted", "error": "error"}.get(role, "fg")
        return tk.Label(parent, text=text, bg=self.colors["bg"], fg=self.colors[color],
                        font=self.font(sizes.get(role, 13), role == "title"),
                        anchor="w", justify="left", wraplength=self.px(270),
                        padx=0, pady=0, bd=0, highlightthickness=0)

    def button(self, parent, text, command, *, primary=False, icon=None):
        bg = self.colors["accent"] if primary else self.colors["card"]
        fg = self.colors["bg"] if primary else self.colors["fg"]
        return Action(self, parent, "button", text, command, primary=primary,
                      icon=icon, height=33, fill=bg, foreground=fg)

    def row(self, parent, text, icon, command, detail="", disabled=False):
        return Action(self, parent, "row", text, command, icon=icon, detail=detail,
                      state="disabled" if disabled else "normal",
                      height=43 if detail else 32, fill=self.colors["card"],
                      foreground=self.colors["fg"])

    def header(self, parent, back, close):
        frame = tk.Frame(parent, bg=self.colors["bg"], height=self.px(26))
        frame.pack_propagate(False)
        if back is None:
            badge = Action(self, frame, "header", "", None, icon="qr",
                           height=26, width=26,
                           fill=self.colors.get("header_tile", self.colors["accent"]),
                           foreground=self.colors["accent"], state="normal")
        else:
            badge = Action(self, frame, "header", "", back, icon="back",
                           height=26, width=26,
                           fill=self.colors.get("header_tile", self.colors["accent"]),
                           foreground=self.colors["accent"])
        badge.pack(side="left")
        tk.Label(frame, text="ClipQR", bg=self.colors["bg"], fg=self.colors["fg"],
                 font=self.font(16, True)).pack(side="left", padx=self.px(8))
        closer = Action(self, frame, "header", "", close, icon="close",
                        height=24, width=24, fill=self.colors["bg"],
                        foreground=self.colors["muted"])
        closer.pack(side="right")
        frame.pack(fill="x")
        return frame
