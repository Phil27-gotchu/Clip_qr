"""macOS Liquid Glass panel for the ClipQR menu-bar drop-down.

Windows and Linux keep the compact flyout in clipqr_gui. This module is used
only when sys.platform == "darwin". AppKit is imported only after the Tk root
already exists.
"""
from __future__ import annotations

import sys
import tkinter as tk

from PIL import Image, ImageDraw, ImageTk

from clipqr_assets import glyph


PANEL_WIDTH = 340
CORNER = 22
TITLEBAR = 40
BUTTON_HEIGHT = 32


def _blend(foreground, background, alpha):
    fg = [int(foreground[i:i + 2], 16) for i in (1, 3, 5)]
    bg = [int(background[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(
        round(a * alpha + b * (1 - alpha)) for a, b in zip(fg, bg))


def mac_palette(light):
    """Opaque Tk colors approximating THEMES.light / THEMES.dark from the design plugin."""
    if light:
        wallpaper, glass, glass_alpha = "#e8ecf5", "#ffffff", 0.52
        ink, ink2 = "#1d1d1f", "#3c3c43"
        accent, field, qr = "#007aff", "#ffffff", "#ffffff"
        row_alpha, rule_alpha = 0.60, 0.10
        edge = "#ffffff"
        return dict(
            bg=_blend(glass, wallpaper, glass_alpha),
            fg=ink,
            muted=_blend(ink2, _blend(glass, wallpaper, glass_alpha), 0.70),
            caption=_blend(ink2, _blend(glass, wallpaper, glass_alpha), 0.50),
            accent=accent,
            card=_blend("#ffffff", _blend(glass, wallpaper, glass_alpha), row_alpha),
            border=_blend(edge, _blend(glass, wallpaper, glass_alpha), 0.60),
            rule=_blend(ink2, _blend(glass, wallpaper, glass_alpha), rule_alpha),
            header_tile="#5eb0ff",
            error="#b42318",
            field=field,
            field_border="#c7c7cc",
            qr=qr,
            fill=_blend("#787880", _blend(glass, wallpaper, glass_alpha), 0.14),
            pill=_blend("#787880", _blend(glass, wallpaper, glass_alpha), 0.14),
            primary_fg="#ffffff",
            light=True,
        )
    wallpaper, glass, glass_alpha = "#0e1222", "#2c3042", 0.50
    ink, ink2 = "#f5f5f7", "#ebebf5"
    accent, field, qr = "#0a84ff", "#000000", "#ffffff"
    panel = _blend(glass, wallpaper, glass_alpha)
    return dict(
        bg=panel,
        fg=ink,
        muted=_blend(ink2, panel, 0.70),
        caption=_blend(ink2, panel, 0.50),
        accent=accent,
        card=_blend("#ffffff", panel, 0.06),
        border=_blend("#ffffff", panel, 0.16),
        rule=_blend("#ffffff", panel, 0.10),
        header_tile="#0a84ff",
        error="#ffb4ab",
        field=_blend(field, panel, 0.28),
        field_border="#636366",
        qr=qr,
        fill=_blend("#787880", panel, 0.22),
        pill=_blend("#787880", panel, 0.22),
        primary_fg="#ffffff",
        light=False,
    )


def apply_mac_palette(ui):
    from clipqr_style import _macos_light_appearance
    ui.colors = mac_palette(_macos_light_appearance())
    ui.high_contrast = False
    try:
        ui.root.configure(bg=ui.colors["bg"])
    except tk.TclError:
        pass


def mac_font(ui, size, bold=False):
    family = ui.font(size)[0]
    return (family, -ui.px(size), "bold" if bold else "normal")


def _photo(image, master):
    return ImageTk.PhotoImage(image, master=master)


def _pil_font(ui, size, bold=False):
    from PIL import ImageFont
    px_size = ui.px(size)
    for path in ("/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/Helvetica.ttc"):
        try:
            return ImageFont.truetype(path, px_size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=px_size)
    except TypeError:
        return ImageFont.load_default()


def _draw_centered_label(image, text, fill, ui):
    draw = ImageDraw.Draw(image)
    font = _pil_font(ui, 13, True)
    bbox = draw.textbbox((0, 0), text, font=font)
    text_w, text_h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x = (image.width - text_w) / 2 - bbox[0]
    y = (image.height - text_h) / 2 - bbox[1]
    draw.text((x, y), text, font=font, fill=fill)


def _rounded(width, height, radius, fill, outline=None, outline_width=1):
    scale = 3
    image = Image.new("RGBA", (max(1, width) * scale, max(1, height) * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    inset = 0 if not outline else scale // 2
    draw.rounded_rectangle(
        (inset, inset, width * scale - 1 - inset, height * scale - 1 - inset),
        radius=max(1, radius * scale), fill=fill,
        outline=outline, width=(outline_width * scale if outline else 0))
    return image.resize((max(1, width), max(1, height)), Image.Resampling.LANCZOS)


class MacAction(tk.Canvas):
    """Keyboard-operable Mac control that keeps the flyout cget/invoke contract."""

    def __init__(self, ui, parent, kind, text, command, *, detail="", state="normal",
                 primary=False, width=None, height=BUTTON_HEIGHT):
        self.ui, self.kind, self.text, self.detail = ui, kind, text, detail
        self.command, self.primary = command, primary
        self.action_state = state
        self.fixed_width = width
        self.dip_height = height
        self.hover = self.focused = False
        self._image = None
        self._icon = None
        super().__init__(
            parent, width=ui.px(width or 80), height=ui.px(height),
            bg=parent.cget("bg"), bd=0, highlightthickness=0,
            takefocus=(state != "disabled" and command is not None),
            cursor="hand2" if state == "normal" and command else "")
        self.bind("<Configure>", self._draw, add="+")
        self.bind("<Enter>", lambda _e: self._set_hover(True), add="+")
        self.bind("<Leave>", lambda _e: self._set_hover(False), add="+")
        self.bind("<FocusIn>", lambda _e: self._set_focus(True), add="+")
        self.bind("<FocusOut>", lambda _e: self._set_focus(False), add="+")
        self.bind("<Button-1>", self._click, add="+")
        self.bind("<space>", self._activate, add="+")
        self.bind("<Return>", self._activate, add="+")

    def _set_hover(self, value):
        self.hover = bool(value) and self.action_state == "normal" and self.command
        self._draw()

    def _set_focus(self, value):
        self.focused = bool(value)
        self._draw()

    def _click(self, _event):
        self.focus_set()
        self.invoke()
        return "break"

    def _activate(self, _event):
        self.invoke()
        return "break"

    def invoke(self):
        if self.action_state == "normal" and self.command:
            return self.command()

    def configure(self, cnf=None, **kwargs):
        if isinstance(cnf, dict):
            kwargs = {**cnf, **kwargs}
            cnf = None
        redraw = False
        if "state" in kwargs:
            self.action_state = kwargs.pop("state")
            kwargs["cursor"] = "hand2" if self.action_state == "normal" and self.command else ""
            kwargs["takefocus"] = self.action_state != "disabled" and self.command is not None
            redraw = True
        if "text" in kwargs:
            self.text = kwargs.pop("text")
            redraw = True
        if "detail" in kwargs:
            self.detail = kwargs.pop("detail")
            redraw = True
        result = super().configure(cnf, **kwargs)
        if redraw:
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

    def _draw(self, _event=None):
        try:
            width = max(1, self.winfo_width())
            height = self.ui.px(self.dip_height)
            self.configure(height=height)
            if width < 4:
                return
            colors = self.ui.colors
            fill = colors["accent"] if self.primary else colors["fill"]
            fg = colors["primary_fg"] if self.primary else colors["fg"]
            if self.action_state == "disabled":
                fill, fg = colors["card"], colors["muted"]
            elif self.hover:
                fill = _blend("#000000" if colors.get("light") else "#ffffff", fill, 0.08)
            outline = colors["accent"] if self.focused else None
            image = _rounded(width, height, self.ui.px(7), fill, outline, 2 if outline else 0)
            _draw_centered_label(image, self.text, fg, self.ui)
            self._image = _photo(image, self)
            self.delete("all")
            self.create_image(0, 0, image=self._image, anchor="nw")
        except (tk.TclError, ValueError):
            return


class MacRow(tk.Canvas):
    def __init__(self, ui, parent, text, icon, command, *, detail="", state="normal", last=False):
        self.ui, self.text, self.detail, self.icon = ui, text, detail, icon
        self.command, self.action_state, self.last = command, state, last
        self.hover = self.focused = False
        self._image = self._badge = None
        height = 54 if detail else 42
        self.dip_height = height
        super().__init__(parent, height=ui.px(height), bg=parent.cget("bg"), bd=0,
                         highlightthickness=0, takefocus=state != "disabled",
                         cursor="hand2" if state == "normal" and command else "")
        self.bind("<Configure>", self._draw, add="+")
        self.bind("<Enter>", lambda _e: self._hover(True), add="+")
        self.bind("<Leave>", lambda _e: self._hover(False), add="+")
        self.bind("<FocusIn>", lambda _e: self._focus(True), add="+")
        self.bind("<FocusOut>", lambda _e: self._focus(False), add="+")
        self.bind("<Button-1>", self._click, add="+")
        self.bind("<space>", self._activate, add="+")
        self.bind("<Return>", self._activate, add="+")

    def _hover(self, value):
        self.hover = bool(value) and self.action_state == "normal" and bool(self.command)
        self._draw()

    def _focus(self, value):
        self.focused = bool(value)
        self._draw()

    def _click(self, _event):
        self.focus_set()
        self.invoke()
        return "break"

    def _activate(self, _event):
        self.invoke()
        return "break"

    def invoke(self):
        if self.action_state == "normal" and self.command:
            return self.command()

    def configure(self, cnf=None, **kwargs):
        if isinstance(cnf, dict):
            kwargs = {**cnf, **kwargs}
            cnf = None
        redraw = False
        if "state" in kwargs:
            self.action_state = kwargs.pop("state")
            kwargs["cursor"] = "hand2" if self.action_state == "normal" and self.command else ""
            kwargs["takefocus"] = self.action_state != "disabled"
            redraw = True
        if "text" in kwargs:
            self.text = kwargs.pop("text")
            redraw = True
        if "detail" in kwargs:
            self.detail = kwargs.pop("detail")
            self.dip_height = 54 if self.detail else 42
            kwargs["height"] = self.ui.px(self.dip_height)
            redraw = True
        result = super().configure(cnf, **kwargs)
        if redraw:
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

    def _draw(self, _event=None):
        try:
            width = max(1, self.winfo_width())
            height = self.ui.px(self.dip_height)
            if width < 8:
                return
            colors = self.ui.colors
            if "rule" not in colors:
                apply_mac_palette(self.ui)
                colors = self.ui.colors
            fill = colors["card"]
            if self.hover or self.focused:
                fill = _blend(colors["accent"], fill, 0.10 if colors.get("light") else 0.18)
            if self.action_state == "disabled":
                fill = colors["card"]
            image = Image.new("RGBA", (width, height), fill)
            draw = ImageDraw.Draw(image)
            badge = self.ui.px(26)
            badge_image = _rounded(badge, badge, self.ui.px(7),
                                   _blend(colors["accent"], colors["card"], 0.16))
            icon = glyph(self.icon, self.ui.px(14), colors["accent"] if self.action_state != "disabled"
                         else colors["muted"])
            badge_image.paste(icon, ((badge - icon.width) // 2, (badge - icon.height) // 2), icon)
            image.paste(badge_image, (self.ui.px(12), (height - badge) // 2), badge_image)
            if not self.last:
                draw.line((self.ui.px(48), height - 1, width - self.ui.px(12), height - 1),
                          fill=colors["rule"])
            self._image = _photo(image, self)
            self._badge = None
            self.delete("all")
            self.create_image(0, 0, image=self._image, anchor="nw")
            fg = colors["muted"] if self.action_state == "disabled" else colors["fg"]
            x = self.ui.px(48)
            if self.detail:
                self.create_text(x, height // 2 - self.ui.px(8), text=self.text, anchor="w",
                                 fill=fg, font=mac_font(self.ui, 14))
                self.create_text(x, height // 2 + self.ui.px(9), text=self.detail, anchor="w",
                                 fill=colors["caption"], font=mac_font(self.ui, 12))
            else:
                self.create_text(x, height // 2, text=self.text, anchor="w", fill=fg,
                                 font=mac_font(self.ui, 14))
            if self.action_state != "disabled":
                self.create_text(width - self.ui.px(16), height // 2, text="›",
                                 fill=colors["caption"], font=mac_font(self.ui, 16))
        except (tk.TclError, ValueError):
            return


def _label(ui, parent, text, size, bold=False, color="fg", anchor="w"):
    return tk.Label(parent, text=text, bg=parent.cget("bg"), fg=ui.colors[color],
                    font=mac_font(ui, size, bold), anchor=anchor, justify="left",
                    wraplength=ui.px(PANEL_WIDTH - 44), bd=0, highlightthickness=0)


def _titlebar(widget, frame):
    ui = widget.ui
    bar = tk.Canvas(frame, height=ui.px(TITLEBAR), bg=ui.colors["bg"], bd=0,
                    highlightthickness=0)
    bar.pack(fill="x")
    def draw(_event=None):
        try:
            width = max(1, bar.winfo_width())
            height = ui.px(TITLEBAR)
            bar.delete("all")
            y = height // 2
            bar.create_text(width // 2, y, text="ClipQR", fill=ui.colors["muted"],
                            font=mac_font(ui, 13, True))
        except tk.TclError:
            return
    bar.bind("<Configure>", draw, add="+")
    return bar


def _back_pill(widget, parent):
    ui = widget.ui
    pill = tk.Canvas(parent, width=ui.px(28), height=ui.px(22), bg=parent.cget("bg"),
                     bd=0, highlightthickness=0, takefocus=1, cursor="hand2")
    image = _rounded(ui.px(28), ui.px(22), ui.px(6), ui.colors["pill"])
    pill.image = _photo(image, pill)
    pill.create_image(0, 0, image=pill.image, anchor="nw")
    pill.create_text(ui.px(14), ui.px(11), text="‹", fill=ui.colors["fg"],
                     font=mac_font(ui, 16))
    pill.bind("<Button-1>", lambda _e: widget.go_back())
    pill.bind("<Return>", lambda _e: widget.go_back())
    pill.bind("<space>", lambda _e: widget.go_back())
    return pill


def _field_shell(widget, parent, entry):
    """Rounded field with a macOS blue focus ring."""
    ui = widget.ui
    colors = ui.colors
    height = ui.px(36)
    shell = tk.Canvas(parent, height=height, bg=parent.cget("bg"), bd=0, highlightthickness=0)
    shell.pack(fill="x", pady=(0, ui.px(2)))
    entry.configure(relief="flat", bd=0, highlightthickness=0, bg=colors["field"],
                    fg=colors["fg"], insertbackground=colors["fg"], font=mac_font(ui, 13))

    def paint(focused):
        width = max(ui.px(120), shell.winfo_width())
        ring = colors["accent"] if focused else colors["field_border"]
        image = _rounded(width, height, ui.px(10), colors["field"], ring, 2 if focused else 1)
        shell.image = _photo(image, shell)
        shell.delete("all")
        shell.create_image(0, 0, image=shell.image, anchor="nw")
        inset = ui.px(3)
        entry.place(x=ui.px(12), y=inset, width=max(1, width - ui.px(24)),
                    height=max(1, height - inset * 2))
        entry.lift()

    shell.bind("<Configure>", lambda _e: paint(entry.focus_get() is entry), add="+")
    entry.bind("<FocusIn>", lambda _e: paint(True), add="+")
    entry.bind("<FocusOut>", lambda _e: paint(False), add="+")
    shell.bind("<Button-1>", lambda _e: entry.focus_set(), add="+")
    entry.place(in_=shell)
    return shell


def _actions(widget, parent, primary_text, primary, secondary_text="Cancel", secondary=None):
    ui = widget.ui
    row = tk.Frame(parent, bg=parent.cget("bg"))
    row.pack(fill="x", pady=(ui.px(12), 0))
    MacAction(ui, row, "button", primary_text, primary, primary=True,
              width=136, height=BUTTON_HEIGHT).pack(side="right")
    if secondary_text:
        MacAction(ui, row, "button", secondary_text, secondary or widget.go_back,
                  width=88, height=BUTTON_HEIGHT).pack(side="right", padx=(0, ui.px(8)))
    return row


def display_mac_view(widget):
    ui = widget.ui
    apply_mac_palette(ui)
    px = ui.px
    width = px(PANEL_WIDTH)
    widget.minsize(width, 1)
    widget.maxsize(width, 32767)
    widget.configure(bg=ui.colors["bg"], highlightthickness=0)
    widget.panel.configure(bg=ui.colors["bg"])
    widget.panel.pack_configure(padx=px(20), pady=(0, px(20)))
    for child in widget.panel.winfo_children():
        child.destroy()
    widget.action_buttons = []
    if widget.view != "result":
        widget._qr_image = widget._pil_qr = widget._current_link = None
    frame = tk.Frame(widget.panel, bg=ui.colors["bg"])
    frame.pack(fill="both", expand=True)
    _titlebar(widget, frame)
    body = tk.Frame(frame, bg=ui.colors["bg"])
    body.pack(fill="both", expand=True, pady=(px(4), 0))
    widget._content = body
    if widget.view == "chooser":
        _chooser(widget, body)
    elif widget.view == "link":
        _link(widget, body)
    elif widget.view == "result":
        _result(widget, body)
    else:
        _form(widget, body)
    widget.update_idletasks()
    height = _mac_window_height(widget, width)
    widget.geometry(f"{width}x{height}")
    widget.update_idletasks()
    height = max(height, _mac_window_height(widget, width))
    widget.geometry(f"{width}x{height}")
    widget._set_activity()
    round_mac_window(widget)


def _mac_window_height(widget, width):
    """Use the laid-out request so bottom buttons are not compressed."""
    widget.update_idletasks()
    requested = max(widget.winfo_reqheight(),
                    widget.panel.winfo_reqheight() + widget.ui.px(20))
    return max(widget.ui.px(220), requested)


def _chooser(widget, body):
    ui = widget.ui
    px = ui.px
    badge = tk.Canvas(body, width=px(34), height=px(34), bg=body.cget("bg"),
                      bd=0, highlightthickness=0)
    badge.pack(anchor="w", pady=(px(4), px(10)))
    image = Image.new("RGBA", (px(34) * 3, px(34) * 3), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    # Vertical blue gradient badge, matching the design icon.
    for y in range(image.height):
        amount = y / max(1, image.height - 1)
        color = _blend("#0a64e0", "#5eb0ff", amount)
        draw.line((0, y, image.width, y), fill=color)
    mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, image.width - 1, image.height - 1),
                                           radius=px(9) * 3, fill=255)
    image.putalpha(mask)
    icon = glyph("qr", px(18), "#ffffff")
    fitted = image.resize((px(34), px(34)), Image.Resampling.LANCZOS)
    fitted.paste(icon, ((px(34) - icon.width) // 2, (px(34) - icon.height) // 2), icon)
    badge.image = _photo(fitted, badge)
    badge.create_image(0, 0, image=badge.image, anchor="nw")
    _label(ui, body, "Choose what to share", 24, True, anchor="w").pack(fill="x")
    _label(ui, body, "Create a QR code for another device.", 13, color="muted",
           anchor="w").pack(fill="x", pady=(px(2), px(12)))
    card = tk.Frame(body, bg=ui.colors["card"], highlightthickness=1,
                    highlightbackground=ui.colors["border"], highlightcolor=ui.colors["border"])
    card.pack(fill="x")
    widget.actions = card
    entries = (("Clipboard", "clipboard", widget._clipboard_action),
               ("Local file", "folder", widget.choose_file),
               ("Web link", "link", widget.show_link),
               ("Wi-Fi network", "wifi", widget.show_wifi))
    for index, (text, icon_name, command) in enumerate(entries):
        row = MacRow(ui, card, text, icon_name, command,
                     detail=widget._clipboard_detail() if text == "Clipboard" else "",
                     state="disabled" if text == "Clipboard" and not widget._clipboard_payload_value
                     else "normal",
                     last=index == len(entries) - 1)
        row.pack(fill="x")
        widget.action_buttons.append(row)
        if text == "Clipboard":
            widget.clipboard_button = row
    if widget.share.url:
        MacAction(ui, body, "button", "Stop LAN sharing", widget.stop_share,
                  width=180, height=BUTTON_HEIGHT).pack(pady=(px(10), 0))


def _link(widget, body):
    ui = widget.ui
    px = ui.px
    _back_pill(widget, body).pack(anchor="w", pady=(px(2), px(8)))
    _label(ui, body, "Share a link", 22, True).pack(fill="x")
    _label(ui, body, "Enter a web address to turn it into a QR code.", 13,
           color="muted").pack(fill="x", pady=(px(2), px(12)))
    _label(ui, body, "Web address", 12, color="muted").pack(fill="x", pady=(0, px(4)))
    widget._web_entry = tk.Entry(body, textvariable=widget.link_var)
    _field_shell(widget, body, widget._web_entry)
    widget._link_error = _label(ui, body, "Use an http:// or https:// address.", 12, color="muted")
    widget._status = widget._link_error
    widget._link_error.pack(fill="x", pady=(px(6), 0))
    _actions(widget, body, "Create QR code", widget.create_link)
    widget._web_entry.bind("<Return>", lambda _e: widget.create_link())
    widget._web_entry.focus_set()


def _qr_card(widget):
    ui = widget.ui
    qr = widget._pil_qr
    side = ui.px(168)
    if qr is not None:
        shown = qr.resize((side, side), Image.Resampling.NEAREST).convert("RGB")
    else:
        shown = Image.new("RGB", (side, side), "white")
    pad = ui.px(16)
    card_w, card_h = side + pad * 2, side + pad * 2
    shadow = Image.new("RGBA", (card_w + ui.px(12), card_h + ui.px(12)), (0, 0, 0, 0))
    shade = _rounded(card_w, card_h, ui.px(14), (0, 0, 0, 36 if ui.colors.get("light") else 90))
    shadow.paste(shade, (ui.px(2), ui.px(4)), shade)
    card = _rounded(card_w, card_h, ui.px(14), "#ffffff")
    card.paste(shown, (pad, pad))
    shadow.paste(card, (0, 0), card)
    return shadow


def _result(widget, body):
    ui = widget.ui
    px = ui.px
    if widget.view == "result" and widget._current_link is None:
        _back_pill(widget, body).pack(anchor="w", pady=(px(2), px(8)))
    elif widget.view == "result":
        _back_pill(widget, body).pack(anchor="w", pady=(px(2), px(8)))
    _label(ui, body, "QR code ready" if widget._qr_image else "ClipQR", 22, True,
           anchor="w").pack(fill="x")
    _label(ui, body, "Scan this code with your phone camera.", 13, color="muted",
           anchor="w").pack(fill="x", pady=(px(2), px(8)))
    card = _qr_card(widget)
    widget._mac_qr_card = _photo(card, widget)
    label = tk.Label(body, image=widget._mac_qr_card, bg=ui.colors["bg"], bd=0)
    label.pack()
    caption = " ".join(widget._caption_text.split())
    if len(caption) > 64:
        caption = caption[:61] + "…"
    widget._caption = _label(ui, body, caption, 12, color="caption", anchor="center")
    widget._caption.configure(justify="center")
    widget._caption.pack(fill="x", pady=(px(8), 0))
    widget._status = _label(ui, body, widget._status_text, 12, color="muted", anchor="center")
    if widget._status_text:
        widget._status.pack(fill="x", pady=(px(4), 0))
    if widget._current_link:
        if widget._current_link == widget.share.url and len(widget._lan_choices) > 1:
            MacAction(ui, body, "button", "Change network", widget._choose_network,
                      width=160, height=BUTTON_HEIGHT).pack(pady=(px(8), 0))
        extra = tk.Frame(body, bg=ui.colors["bg"])
        extra.pack(fill="x", pady=(px(8), 0))
        MacAction(ui, extra, "button", "Copy link", widget.copy_link, width=140,
                  height=BUTTON_HEIGHT).pack(side="left", expand=True)
        if widget.share.url:
            MacAction(ui, extra, "button", "Stop LAN sharing", widget.stop_share,
                      width=150, height=BUTTON_HEIGHT).pack(side="right", expand=True)
    row = tk.Frame(body, bg=ui.colors["bg"])
    row.pack(fill="x", pady=(px(14), 0))
    row.columnconfigure((0, 1), weight=1, uniform="mac-actions")
    MacAction(ui, row, "button", "Copy QR code", widget.copy_qr, primary=True,
              height=BUTTON_HEIGHT).grid(row=0, column=0, sticky="ew", padx=(0, px(4)))
    MacAction(ui, row, "button", "Save PNG", widget.save_png,
              height=BUTTON_HEIGHT).grid(row=0, column=1, sticky="ew", padx=(px(4), 0))


def _form(widget, body):
    ui = widget.ui
    px = ui.px
    titles = {"file": "Share a file", "confirm": "Share over the internet?",
              "upload": "Uploading…", "wifi": "Wi-Fi network", "pending": "Please wait",
              "networks": "Choose a network", "disconnected": "Network changed",
              "message": "ClipQR"}
    subtitles = {
        "file": "Choose how this file should be shared.",
        "confirm": "The file will be uploaded for a temporary link.",
        "upload": "You can cancel this upload.",
        "wifi": "Enter the network details for a Wi-Fi QR code.",
        "networks": "Pick the address other devices should use.",
        "disconnected": "The local link is no longer available.",
    }
    if widget.view not in ("upload", "pending"):
        _back_pill(widget, body).pack(anchor="w", pady=(px(2), px(8)))
    _label(ui, body, titles.get(widget.view, "ClipQR"), 22, True).pack(fill="x")
    subtitle = subtitles.get(widget.view, "")
    if subtitle:
        _label(ui, body, subtitle, 13, color="muted").pack(fill="x", pady=(px(2), px(8)))
    widget._caption = _label(ui, body, getattr(widget, "_caption_text", ""), 13)
    if getattr(widget, "_caption_text", ""):
        widget._caption.pack(fill="x", pady=(px(4), 0))
    widget._status = _label(ui, body, getattr(widget, "_status_text", ""), 12, color="muted")
    if getattr(widget, "_status_text", ""):
        widget._status.pack(fill="x", pady=(px(4), 0))
    form = tk.Frame(body, bg=ui.colors["bg"])
    form.pack(fill="x", pady=(px(10), 0))
    widget._form = form
    if widget.view == "networks":
        for ip, name in widget._lan_choices:
            MacRow(ui, form, name[:24], "wifi",
                   lambda address=ip: widget._start_lan(widget._picked_file, address),
                   detail=ip).pack(fill="x", pady=(0, px(4)))
    elif widget.view == "disconnected":
        MacAction(ui, form, "button", "Share again",
                  lambda: widget._start_lan(widget._lost_share), primary=True,
                  width=140, height=BUTTON_HEIGHT).pack(anchor="e")
    elif widget.view == "file":
        _label(ui, form, widget._picked_file.name, 13, color="muted").pack(fill="x", pady=(0, px(10)))
        row = tk.Frame(form, bg=ui.colors["bg"])
        row.pack(fill="x")
        MacAction(ui, row, "button", "Local network",
                  lambda: widget._start_lan(widget._picked_file), primary=True,
                  height=BUTTON_HEIGHT).pack(side="left", fill="x", expand=True, padx=(0, px(4)))
        MacAction(ui, row, "button", "Internet",
                  lambda: widget.start_online(widget._picked_file),
                  height=BUTTON_HEIGHT).pack(side="left", fill="x", expand=True, padx=(px(4), 0))
    elif widget.view == "confirm":
        _actions(widget, form, "Upload",
                 lambda: widget.start_online(widget._online_path, confirmed=True),
                 secondary=widget._cancel_confirmation)
    elif widget.view == "upload":
        from tkinter import ttk
        widget._progress = ttk.Progressbar(form, mode="determinate", maximum=100)
        widget._progress.pack(fill="x", pady=px(6))
        widget._progress["value"] = widget._upload_percent
        MacAction(ui, form, "button", "Cancel upload", widget.cancel_upload,
                  width=140, height=BUTTON_HEIGHT).pack(anchor="e", pady=(px(8), 0))
    elif widget.view == "wifi":
        widget._wifi_security = tk.StringVar(value=widget._wifi_values[1])
        _label(ui, form, "Network name (SSID)", 12, color="muted").pack(fill="x")
        ssid = tk.Entry(form)
        ssid.insert(0, widget._wifi_values[0])
        _field_shell(widget, form, ssid)
        _label(ui, form, "Security", 12, color="muted").pack(fill="x", pady=(px(6), 0))
        security = tk.OptionMenu(form, widget._wifi_security, "WPA", "WEP", "nopass")
        security.configure(bg=ui.colors["field"], fg=ui.colors["fg"], font=mac_font(ui, 13),
                           activebackground=ui.colors["card"], activeforeground=ui.colors["fg"],
                           relief="flat", bd=0, highlightthickness=1,
                           highlightbackground=ui.colors["field_border"],
                           highlightcolor=ui.colors["accent"])
        security.pack(fill="x", pady=(px(4), 0))
        _label(ui, form, "Password", 12, color="muted").pack(fill="x", pady=(px(6), 0))
        password = tk.Entry(form, show="*")
        password.insert(0, widget._wifi_values[2])
        _field_shell(widget, form, password)
        widget._wifi_entries = (ssid, password)

        def make_qr():
            try:
                from clipqr_wifi import wifi_payload
                kind = widget._wifi_security.get()
                payload = wifi_payload(widget.clipqr, ssid.get(), kind,
                                       password.get() if kind != "nopass" else None)
                widget._wifi_values = (ssid.get(), kind, "")
                widget._render(ssid.get(), f"Wi-Fi · {kind}", payload)
            except Exception as error:
                widget._status.configure(text=str(error))
                if not widget._status.winfo_manager():
                    widget._status.pack(fill="x", pady=(px(4), 0))

        _actions(widget, form, "Create QR code", make_qr)
        ssid.bind("<Return>", lambda _e: make_qr())
        password.bind("<Return>", lambda _e: make_qr())


def round_mac_window(widget):
    """Round the Tk NSWindow after Tk created it. Failures leave a square panel."""
    if sys.platform != "darwin":
        return
    try:
        widget.update_idletasks()
        from AppKit import NSApp, NSColor
        target = None
        number = int(widget.winfo_id())
        for window in list(NSApp.windows() or []):
            try:
                if int(window.windowNumber()) == number:
                    target = window
                    break
            except Exception:
                continue
        if target is None:
            # Tk's winfo_id is the content view, not always the window number.
            for window in list(NSApp.windows() or []):
                try:
                    if window.isVisible() and window.contentView() is not None:
                        frame = window.frame()
                        if abs(frame.size.width - widget.winfo_width()) < 3:
                            target = window
                            break
                except Exception:
                    continue
        if target is None:
            return
        target.setOpaque_(False)
        target.setBackgroundColor_(NSColor.clearColor())
        target.setHasShadow_(True)
        view = target.contentView()
        view.setWantsLayer_(True)
        layer = view.layer()
        if layer is not None:
            layer.setCornerRadius_(float(widget.ui.px(CORNER)))
            layer.setMasksToBounds_(True)
            layer.setBorderWidth_(0.5)
    except Exception:
        return
