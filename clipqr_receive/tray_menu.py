"""DPI-aware Tk implementation of the connected Windows tray menu."""

import sys
import tkinter as tk
from tkinter import font as tkfont

_ACTIONS = (
    "Open ClipQR",
    "Phone connected",
    "Open received files",
    "Stop receiving",
    "Quit",
)


def _is_dark_mode():
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            return not bool(winreg.QueryValueEx(key, "SystemUsesLightTheme")[0])
    except (ImportError, OSError):
        return False


class ConnectedMenu:
    """Borderless connected tray popup. Coordinates are physical screen pixels."""

    def __init__(self, root, *, on_open, on_folder, on_stop, on_quit):
        self.root = root
        self.callbacks = (on_open, None, on_folder, on_stop, on_quit)
        self._selected = 0
        self._dpi = 96
        self._bindings = []
        self.window = tk.Toplevel(root)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.transient(root)
        self.window.configure(bg="#D6DDE8")
        # Match the reference when Inter is available; keep the native Windows
        # UI font as a readable fallback on systems without the design font.
        families = {name.casefold() for name in tkfont.families(self.window)}
        self._font_family = "Inter" if "inter" in families else "Segoe UI"
        self._panel = tk.Frame(
            self.window, bg="#F7F9FC", highlightthickness=0, bd=0,
        )
        self._panel.pack(fill="both", expand=True, padx=1, pady=1)
        self._rows = []
        for index, label in enumerate(_ACTIONS):
            row = tk.Frame(self._panel, bg="#F7F9FC", height=31)
            row.pack(fill="x", padx=6, pady=(4 if index == 0 else 0, 0))
            row.pack_propagate(False)
            icon = tk.Canvas(row, width=16, height=16, bg="#F7F9FC",
                             bd=0, highlightthickness=0)
            icon.pack(side="left", padx=(2, 4) if index == 1 else (8, 5))
            color = "#17633F" if index == 1 else "#20242B"
            text = tk.Label(
                row, text=label, bg="#F7F9FC", fg=color, anchor="w",
                font=(self._font_family, 9), padx=0,
            )
            text.pack(side="left", fill="both", expand=True)
            self._rows.append((row, text))
            if self.callbacks[index] is not None:
                for widget in (row, icon, text):
                    widget.bind("<Button-1>", lambda event, n=index: self._activate(n))
                    widget.bind("<Enter>", lambda event, n=index: self._select(n))
        self._bottom_spacer = tk.Frame(self._panel, height=5, bg="#F7F9FC")
        self._bottom_spacer.pack(fill="x")
        self._rows[1][1].configure(font=(self._font_family, 9, "bold"))
        self._rows[1][0].configure(cursor="")
        self._rows[1][1].configure(cursor="")
        self.window.bind("<Up>", lambda _event: self._move(-1))
        self.window.bind("<Down>", lambda _event: self._move(1))
        self.window.bind("<Home>", lambda _event: self._select(0))
        self.window.bind("<End>", lambda _event: self._select(4))
        for key in ("<Return>", "<space>"):
            self.window.bind(key, lambda _event: self._activate(self._selected))
        self.window.bind("<Escape>", lambda _event: self.close())
        self.window.bind("<FocusOut>", self._focus_out, add="+")
        self.window.bind("<Button-1>", self._outside_click, add="+")
        self._set_theme(_is_dark_mode())
        self._select(0)

    @staticmethod
    def _draw_mark(canvas, color="#20242B"):
        mask = (
            "0000000000000000", "0111110010111110", "0111110100111110",
            "0110110010110110", "0111110110111110", "0111110110111110",
            "0000000000000000", "0101110111001110", "0010110101001100",
            "0000000111010100", "0111110100101000", "0111110001000010",
            "0110110110101110", "0111110110001100", "0111110101001010",
            "0000000000000000",
        )
        for y, line in enumerate(mask):
            for x, cell in enumerate(line):
                if cell == "1":
                    canvas.create_rectangle(x, y, x + 1, y + 1,
                                            fill=color, outline="")

    def _set_theme(self, dark):
        background = "#222B39" if dark else "#F7F9FC"
        foreground = "#F5F7FC" if dark else "#20242B"
        muted = "#69D89B" if dark else "#17633F"
        border = "#222B39" if dark else "#D6DDE8"
        self.window.configure(bg=border)
        self._panel.configure(bg=background)
        self._bottom_spacer.configure(bg=background)
        for index, (row, text) in enumerate(self._rows):
            row.configure(bg=background)
            text.configure(
                bg=background,
                fg=muted if index == 1 else foreground,
                activebackground=background,
            )
            for child in row.winfo_children():
                if isinstance(child, tk.Canvas):
                    child.configure(bg=background)
                    child.delete("all")
                    if index == 0:
                        self._draw_mark(child, color=foreground)
                    elif index == 1:
                        child.create_oval(5, 5, 11, 11, fill=muted, outline="")
                    elif index == 2:
                        child.create_line(1, 5, 5, 5, 6, 7, 12, 7, 12, 13, 1, 13, 1, 5,
                                          fill=foreground)
                    else:
                        child.create_line(3, 4, 11, 12, fill=foreground)
                        child.create_line(11, 4, 3, 12, fill=foreground)

    def _select(self, index):
        index = max(0, min(len(_ACTIONS) - 1, index))
        if self.callbacks[index] is None:
            return
        self._selected = index
        dark = _is_dark_mode()
        background = "#DCEBFA" if not dark else "#34465E"
        status = "#E7F1FC" if not dark else "#293D5B"
        panel = "#F7F9FC" if not dark else "#222B39"
        for i, (row, text) in enumerate(self._rows):
            color = background if i == self._selected else status if i == 1 else panel
            row.configure(bg=color)
            text.configure(bg=color)
            for child in row.winfo_children():
                if isinstance(child, (tk.Canvas, tk.Frame)):
                    child.configure(bg=color)

    def _move(self, step):
        index = self._selected
        for _ in range(len(_ACTIONS)):
            index = (index + step) % len(_ACTIONS)
            if self.callbacks[index] is not None:
                self._select(index)
                break
        return "break"

    def _activate(self, index):
        callback = self.callbacks[index]
        if callback is None:
            return "break"
        self.close()
        callback()
        return "break"

    def _focus_out(self, _event=None):
        self.window.after_idle(self._dismiss_if_unfocused)

    def _dismiss_if_unfocused(self):
        try:
            if self.window.winfo_exists() and self.window.focus_get() is None:
                self.close()
        except tk.TclError:
            pass

    def _outside_click(self, event):
        if event.widget is self.window:
            self.close()

    def show(self, x, y, dpi=96, anchor_above=False):
        self._dpi = max(48, int(dpi))
        scale = self._dpi / 96
        width, height = round(221 * scale), round(166 * scale)
        x, y = int(x), int(y)
        if anchor_above:
            y = y - height - round(8 * scale)
        x, y = self._clamp_to_work_area(x, y, width, height)
        self._set_theme(_is_dark_mode())
        self.window.geometry(f"{width}x{height}+{int(x)}+{int(y)}")
        self.window.deiconify()
        self.window.lift()
        self.window.focus_force()
        self._select(0)
        return self.window

    @staticmethod
    def _clamp_to_work_area(x, y, width, height):
        if sys.platform != "win32":
            return x, y
        try:
            import ctypes

            class Point(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

            class Rect(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                            ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

            class MonitorInfo(ctypes.Structure):
                _fields_ = [("size", ctypes.c_ulong), ("monitor", Rect),
                            ("work", Rect), ("flags", ctypes.c_ulong)]

            user32 = ctypes.windll.user32
            user32.MonitorFromPoint.argtypes = [Point, ctypes.c_ulong]
            user32.MonitorFromPoint.restype = ctypes.c_void_p
            user32.GetMonitorInfoW.argtypes = [
                ctypes.c_void_p, ctypes.POINTER(MonitorInfo),
            ]
            user32.GetMonitorInfoW.restype = ctypes.c_int
            monitor = user32.MonitorFromPoint(Point(x, y), 2)
            info = MonitorInfo()
            info.size = ctypes.sizeof(info)
            if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                area = info.work
                x = min(max(area.left, x), max(area.left, area.right - width))
                y = min(max(area.top, y), max(area.top, area.bottom - height))
        except (AttributeError, OSError, ctypes.ArgumentError):
            pass
        return x, y

    def close(self):
        try:
            if self.window.winfo_exists():
                self.window.withdraw()
        except tk.TclError:
            pass
