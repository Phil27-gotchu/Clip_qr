"""Tk rendering helpers for the Windows Receive flyout."""
from __future__ import annotations

import json
import os
import time
import tkinter as tk
from tkinter import ttk
from urllib.parse import urlsplit


class ReceiveViews:
    """Render Receive states using the host flyout's measured style primitives."""

    def _receive_label(self, parent, text, role="body"):
        return self.ui.label(parent, text, role)

    def _receive_button(self, parent, text, command, *, primary=False):
        return self.ui.button(parent, text, command, primary=primary)

    def _receive_copy_details(self):
        from .diaglog import Diagnostics

        report = {"kind": "clipqr-receive", "events": Diagnostics().tail(30)}
        self.clipboard_clear()
        self.clipboard_append(json.dumps(report, indent=2))

    def _try_inplace_receive_update(self, view: str, previous_view: str | None) -> bool:
        if view != previous_view:
            return False
        if view == "scan":
            expiry = getattr(self, "_receive_expiry_label", None)
            if (
                expiry is not None
                and expiry.winfo_exists()
                and getattr(self, "_receive_qr_obj", None) is getattr(self, "_receive_qr", None)
            ):
                expiry.configure(text=getattr(self, "_receive_expiry_text", "Expires in 02:00"))
                return True
        elif view == "approve":
            expiry = getattr(self, "_receive_expiry_label", None)
            if (
                expiry is not None
                and expiry.winfo_exists()
                and getattr(self, "_receive_approve_code", None)
                == getattr(self, "_receive_code", "")
            ):
                expiry.configure(
                    text=getattr(self, "_receive_expiry_text", "Approval expires in 30 seconds")
                )
                return True
        elif view == "progress":
            widgets = getattr(self, "_receive_progress_widgets", None)
            if widgets is not None and widgets["track"].winfo_exists():
                def _fmt_bytes(value):
                    if value >= 1024 * 1024 * 1024:
                        return f"{value / (1024 * 1024 * 1024):.1f} GB"
                    if value >= 1024 * 1024:
                        return f"{value / (1024 * 1024):.1f} MB"
                    if value >= 1024:
                        return f"{value / 1024:.0f} KB"
                    return f"{value} B"

                progress = self._receive_progress
                fname = str(progress.get("name", "Receiving file"))
                ext = os.path.splitext(fname)[1].lstrip(".").upper() or "File"
                received = max(0, int(progress.get("received", 0) or 0))
                total_raw = max(0, int(progress.get("total", 0) or 0))
                pct = min(100, round(100 * received / max(1, total_raw)))
                raw_speed = progress.get("speed", 0)
                if isinstance(raw_speed, (int, float)):
                    speed_text = f"{_fmt_bytes(raw_speed)}/s" if raw_speed > 0 else "0 B/s"
                else:
                    speed_text = str(raw_speed)
                raw_eta = progress.get("eta", "Calculating time left")
                if isinstance(raw_eta, (int, float)):
                    secs = max(1, round(raw_eta))
                    eta_text = (
                        f"About {secs // 60} min left" if secs >= 90
                        else f"About {secs} second{'s' if secs != 1 else ''} left"
                    )
                else:
                    eta_text = str(raw_eta)
                widgets["count"].configure(
                    text=f"File {progress.get('index', 1)} of {progress.get('count', 1)}"
                )
                widgets["name"].configure(text=fname)
                widgets["ext"].configure(text=ext)
                widgets["pct"].configure(text=f"{pct}%")
                widgets["bytes"].configure(
                    text=f"{_fmt_bytes(received)} of {_fmt_bytes(total_raw)}"
                )
                widgets["eta"].configure(text=f"{speed_text} · {eta_text}")
                widgets["state"]["pct"] = pct
                widgets["draw_track"]()
                return True
        return False

    def _display_receive_view(self):
        if self._closed or self._popup_hidden:
            return
        px = self.ui.px
        view = self._receive_view
        previous_view = getattr(self, "_receive_rendered_view", None)
        if self._try_inplace_receive_update(view, previous_view):
            return
        self._receive_expiry_label = None
        self._receive_qr_obj = None
        self._receive_approve_code = None
        self._receive_progress_widgets = None
        focused_text = None
        if previous_view == "approve":
            focused = self.focus_get()
            if focused is not None:
                try:
                    if str(focused).startswith(str(self.panel)):
                        focused_text = getattr(focused, "text", None)
                except tk.TclError:
                    pass
        self.ui.refresh(dpi=self._dpi)
        if view in ("interrupted", "network_changed"):
            self.ui.colors = {
                "bg": "#222b39", "fg": "#f5f7fc", "muted": "#b8c3d3",
                "accent": "#9dc8ff", "card": "#2e394a", "border": "#445269",
                "header_tile": "#303f56", "error": "#ffb4ab",
            }
        self.configure(bg=self.ui.colors["bg"])
        heights = {
            "preparing": 228, "scan": 397, "approve": 362, "connected": 315,
            "progress": 328, "recent": 394, "activity": 403, "expired": 255,
            "interrupted": 239, "network_changed": 239, "ended": 255,
            "trusted_wait": 408, "transfer_request": 286,
        }
        show_details = getattr(self, "_receive_failure_details", False) and view in {
            "ended", "network_changed",
        }
        self.minsize(px(300), px(heights.get(view, 315) + (37 if show_details else 0)))
        self.maxsize(px(300), 32767)
        for child in self.panel.winfo_children():
            child.destroy()
        self.panel.configure(bg=self.ui.colors["bg"])
        self.panel.pack_configure(padx=px(15)-1, pady=px(15)-1)
        body = tk.Frame(self.panel, bg=self.ui.colors["bg"])
        body.pack(fill="both", expand=True)
        title = {
            "preparing": "Receive from phone", "scan": "Receive from phone",
            "approve": "Connect this phone?", "connected": "Receive from phone",
            "progress": "Receiving from phone", "recent": "Recently received",
            "activity": "Session activity", "expired": "This code has expired",
            "interrupted": "Connection interrupted", "network_changed": "Connection stopped",
            "ended": "Session ended",
            "trusted_wait": "Receive from phone",
            "transfer_request": "Accept incoming transfer?",
        }.get(view, "Receive from phone")
        self.ui.header(body, None, self.close)
        content = tk.Frame(body, bg=self.ui.colors["bg"])
        content.pack(fill="both", expand=True, pady=(px(12), 0))
        self._receive_controls = []

        def label(text, role="body", **pack):
            item = self._receive_label(content, text, role)
            item.pack(anchor=pack.pop("anchor", "w"), **pack)
            return item

        def button(text, callback, primary=False, **pack):
            item = self._receive_button(content, text, callback, primary=primary)
            item.pack(fill="x", **pack)
            self._receive_controls.append(item)
            return item

        label(title, "title") if view not in ("recent", "activity", "expired", "network_changed") else None
        if view == "preparing":
            tile = tk.Frame(content, bg=self.ui.colors["header_tile"],
                            width=px(42), height=px(42))
            tile.pack(anchor="center", pady=(px(8), px(4)))
            tile.pack_propagate(False)
            tk.Label(tile, text="◌", bg=self.ui.colors["header_tile"],
                     fg=self.ui.colors["accent"], font=self.ui.font(24, True)).pack(expand=True)
            prep_text = (
                "Starting the ClipQR server (this can take up to 30 seconds)…"
                if getattr(self, "_receive_preparing_slow", False)
                else "Preparing secure connection…"
            )
            self._receive_preparing_label = label(
                prep_text, "muted", anchor="center", pady=(px(10), px(12))
            )
            button("Cancel", self.stop_receiving)
        elif view == "scan":
            label("Scan with your phone camera.", "muted", pady=(px(2), px(8)))
            if getattr(self, "_receive_qr", None):
                quiet = tk.Frame(content, bg="#ffffff", width=px(168), height=px(168))
                quiet.pack(anchor="center", pady=px(4))
                quiet.pack_propagate(False)
                qr = tk.Label(quiet, image=self._receive_qr, bg="#ffffff", bd=0)
                qr.pack(expand=True)
            self._receive_expiry_label = label(
                getattr(self, "_receive_expiry_text", "Expires in 02:00"),
                "muted", anchor="center", pady=(px(2), px(3)),
            )
            self._receive_qr_obj = getattr(self, "_receive_qr", None)
            label(
                "Direct preferred · encrypted relay fallback"
                if getattr(self, "_receive_relay_available", True)
                else "Encrypted direct transfer only",
                "body",
                pady=(px(4), 0),
            )
            label("Your phone must be on the same Wi-Fi or LAN.",
                  "muted", pady=(px(3), px(8)))
            button("Cancel", self.stop_receiving)
        elif view == "approve":
            label("Review the code on your phone before connecting.",
                  "muted", pady=(px(2), px(7)))
            phone = tk.Frame(content, bg=self.ui.colors["card"],
                             highlightbackground=self.ui.colors["border"],
                             highlightthickness=1, height=px(51))
            phone.pack(fill="x", pady=(0, px(7)))
            phone.pack_propagate(False)
            p_tile = tk.Frame(phone, bg=self.ui.colors["header_tile"],
                              width=px(30), height=px(30))
            p_tile.pack(side="left", padx=(px(8), px(8)))
            p_tile.pack_propagate(False)
            tk.Label(p_tile, text="▯", bg=self.ui.colors["header_tile"],
                     fg=self.ui.colors["accent"], font=self.ui.font(16, True)).pack(expand=True)
            tk.Label(phone, text="Phone · Verify the code below", bg=self.ui.colors["card"],
                     fg=self.ui.colors["fg"], anchor="w",
                     font=self.ui.font(13, True)).pack(side="left", fill="both", expand=True)
            code = tk.Frame(content, bg=self.ui.colors["header_tile"],
                            height=px(75))
            code.pack(fill="x", pady=(0, px(7)))
            code.pack_propagate(False)
            tk.Label(code, text=getattr(self, "_receive_code", "------"),
                     bg=self.ui.colors["header_tile"], fg=self.ui.colors["accent"],
                     font=self.ui.font(28, True)).pack(pady=(px(8), 0))
            self._receive_expiry_label = tk.Label(
                code, text=getattr(self, "_receive_expiry_text", "Approval expires in 30 seconds"),
                bg=self.ui.colors["header_tile"], fg=self.ui.colors["muted"],
                font=self.ui.font(11),
            )
            self._receive_expiry_label.pack(pady=(0, px(6)))
            self._receive_approve_code = getattr(self, "_receive_code", "")
            label("This phone can send files, links and text to this PC during this session.",
                  "muted", pady=(0, px(5)))
            if not hasattr(self, "_receive_remember_var") or self._receive_remember_var is None:
                self._receive_remember_var = tk.BooleanVar(master=self, value=False)
            remember_cb = tk.Checkbutton(
                content,
                text="Remember this phone for 1-tap reconnect",
                variable=self._receive_remember_var,
                bg=self.ui.colors["bg"],
                fg=self.ui.colors["fg"],
                activebackground=self.ui.colors["bg"],
                activeforeground=self.ui.colors["fg"],
                selectcolor=self.ui.colors["card"],
                font=self.ui.font(11),
                anchor="w",
                cursor="hand2",
            )
            remember_cb.pack(fill="x", pady=(0, px(6)))
            row = tk.Frame(content, bg=self.ui.colors["bg"])
            row.pack(fill="x")
            reject = self._receive_button(row, "Reject", self._receive_reject)
            reject.pack(side="left", fill="x", expand=True, padx=(0, px(4)))
            connect = self._receive_button(row, "Connect", self._receive_approve,
                                           primary=True)
            connect.pack(side="left", fill="x", expand=True, padx=(px(4), 0))
            self._receive_controls.extend((reject, connect))
            # Reject is the safe default for keyboard users. Re-rendered
            # countdowns preserve an in-panel action without moving focus.
            focus_target = next(
                (control for control in (reject, connect)
                 if getattr(control, "text", None) == focused_text),
                reject if previous_view != "approve" else None,
            )
            if focus_target is not None:
                focus_target.focus_set()
        elif view == "connected":
            phone = tk.Frame(
                content, bg=self.ui.colors["card"],
                highlightbackground=self.ui.colors["border"],
                highlightthickness=1, height=px(51),
            )
            phone.pack(fill="x", pady=(px(12), px(8)))
            phone.pack_propagate(False)
            tile = tk.Frame(
                phone, bg=self.ui.colors["header_tile"],
                width=px(30), height=px(30),
            )
            tile.pack(side="left", padx=(px(6), px(7)))
            tile.pack_propagate(False)
            tk.Label(
                tile, text="▯", bg=self.ui.colors["header_tile"],
                fg=self.ui.colors["accent"], font=self.ui.font(16, True),
            ).pack(expand=True)
            phone_text = tk.Frame(phone, bg=self.ui.colors["card"])
            phone_text.pack(side="left", fill="both", expand=True)
            tk.Label(
                phone_text, text="Phone · Securely connected",
                bg=self.ui.colors["card"],
                fg=self.ui.colors["fg"], anchor="w",
                font=self.ui.font(12, True),
            ).pack(fill="x", pady=(px(7), 0))
            tk.Label(
                phone_text,
                text=getattr(
                    self, "_receive_link_label", "Encrypted direct transfer"),
                bg=self.ui.colors["card"],
                fg=self.ui.colors["muted"], anchor="w",
                font=self.ui.font(11),
            ).pack(fill="x")
            label("Ready to receive", "title", pady=(0, px(2)))
            label("Send something from your phone.", "muted",
                  pady=(0, px(8)))
            notice = getattr(self, "_receive_notice", "")
            if notice:
                label(notice, "error", pady=(0, px(8)))
            if getattr(self, "_receive_recovered", False):
                label("Connection securely recovered.", "muted", pady=(0, px(5)))
            folder = getattr(self, "_receive_folder", "") or r"Downloads\ClipQR"
            button(folder, self.open_received_folder, pady=(0, px(7)))
            label("Disconnects after 15 minutes idle.",
                  "muted", pady=(0, px(8)))
            button("Stop receiving", self.stop_receiving)
        elif view == "progress":
            count_lbl = label(f"File {self._receive_progress.get('index', 1)} of "
                              f"{self._receive_progress.get('count', 1)}", "muted",
                              pady=(px(2), px(8)))
            file_card = tk.Frame(
                content, bg=self.ui.colors["card"],
                highlightbackground=self.ui.colors["border"],
                highlightthickness=1, height=px(51),
            )
            file_card.pack(fill="x", pady=(0, px(8)))
            file_card.pack_propagate(False)
            f_tile = tk.Frame(file_card, bg=self.ui.colors["header_tile"],
                              width=px(30), height=px(30))
            f_tile.pack(side="left", padx=(px(8), px(8)))
            f_tile.pack_propagate(False)
            tk.Label(f_tile, text="▧", bg=self.ui.colors["header_tile"],
                     fg=self.ui.colors["accent"], font=self.ui.font(14, True)).pack(expand=True)
            f_text = tk.Frame(file_card, bg=self.ui.colors["card"])
            f_text.pack(side="left", fill="both", expand=True)
            fname = str(self._receive_progress.get("name", "Receiving file"))
            name_lbl = tk.Label(f_text, text=fname, bg=self.ui.colors["card"],
                                fg=self.ui.colors["fg"], anchor="w",
                                font=self.ui.font(12, True))
            name_lbl.pack(fill="x", pady=(px(7), 0))
            ext = os.path.splitext(fname)[1].lstrip(".").upper() or "File"
            ext_lbl = tk.Label(f_text, text=ext, bg=self.ui.colors["card"],
                               fg=self.ui.colors["muted"], anchor="w",
                               font=self.ui.font(11))
            ext_lbl.pack(fill="x")
            received = max(0, int(self._receive_progress.get("received", 0) or 0))
            total_raw = max(0, int(self._receive_progress.get("total", 0) or 0))
            pct = min(100, round(100 * received / max(1, total_raw)))
            bar_state = {"pct": pct}
            bar_row = tk.Frame(content, bg=self.ui.colors["bg"])
            bar_row.pack(fill="x", pady=px(5))
            pct_lbl = tk.Label(bar_row, text=f"{pct}%", bg=self.ui.colors["bg"],
                               fg=self.ui.colors["fg"], font=self.ui.font(12, True))
            pct_lbl.pack(side="right")
            track = tk.Canvas(bar_row, height=px(6), bg=self.ui.colors["bg"],
                              bd=0, highlightthickness=0)
            track.pack(side="left", fill="x", expand=True, padx=(0, px(8)))

            def _draw_track(_event=None):
                w = max(1, track.winfo_width())
                h = max(1, track.winfo_height())
                track.delete("all")
                track.create_rectangle(0, 0, w, h, fill=self.ui.colors["border"], outline="")
                fill_w = round(w * bar_state["pct"] / 100)
                if fill_w > 0:
                    track.create_rectangle(0, 0, fill_w, h,
                                           fill=self.ui.colors["accent"], outline="")

            track.bind("<Configure>", _draw_track)

            def _fmt_bytes(value):
                if value >= 1024 * 1024 * 1024:
                    return f"{value / (1024 * 1024 * 1024):.1f} GB"
                if value >= 1024 * 1024:
                    return f"{value / (1024 * 1024):.1f} MB"
                if value >= 1024:
                    return f"{value / 1024:.0f} KB"
                return f"{value} B"

            bytes_lbl = label(f"{_fmt_bytes(received)} of {_fmt_bytes(total_raw)}",
                              "body", pady=(px(4), px(6)))
            raw_speed = self._receive_progress.get("speed", 0)
            if isinstance(raw_speed, (int, float)):
                speed_text = f"{_fmt_bytes(raw_speed)}/s" if raw_speed > 0 else "0 B/s"
            else:
                speed_text = str(raw_speed)
            raw_eta = self._receive_progress.get("eta", "Calculating time left")
            if isinstance(raw_eta, (int, float)):
                secs = max(1, round(raw_eta))
                eta_text = (
                    f"About {secs // 60} min left" if secs >= 90
                    else f"About {secs} second{'s' if secs != 1 else ''} left"
                )
            else:
                eta_text = str(raw_eta)
            eta_lbl = label(f"{speed_text} · {eta_text}", "muted", pady=(0, px(6)))
            self._receive_progress_widgets = {
                "count": count_lbl, "name": name_lbl, "ext": ext_lbl,
                "pct": pct_lbl, "bytes": bytes_lbl, "eta": eta_lbl,
                "track": track, "state": bar_state, "draw_track": _draw_track,
            }
            button("Cancel transfer", self._receive_cancel_transfer)
            button("Stop receiving", self.stop_receiving, pady=(px(4), 0))
        elif view == "trusted_wait":
            label("Tap Connect on your saved phone, or scan this code.",
                  "muted", pady=(px(2), px(6)))
            if getattr(self, "_receive_qr", None):
                quiet = tk.Frame(content, bg="#ffffff", width=px(168), height=px(168))
                quiet.pack(anchor="center", pady=px(4))
                quiet.pack_propagate(False)
                qr = tk.Label(quiet, image=self._receive_qr, bg="#ffffff", bd=0)
                qr.pack(expand=True)
            button("Pair a new phone (QR)", self.start_qr_receive, primary=True, pady=(px(8), px(5)))
            button("Forget trusted phone", self.forget_trusted_phone, pady=(0, px(5)))
            button("Cancel", self.stop_receiving)
        elif view == "transfer_request":
            req = getattr(self, "_receive_transfer_request", None) or {}
            req_kind = str(req.get("kind", "item"))
            card = tk.Frame(
                content, bg=self.ui.colors["card"],
                highlightbackground=self.ui.colors["border"],
                highlightthickness=1,
            )
            card.pack(fill="x", pady=(px(6), px(8)))
            if req_kind == "batch":
                files = req.get("files") or []
                total = int(req.get("total", 0) or 0)
                shown = files[:3]
                summary = "\n".join(str(f.get("name", "file")) for f in shown)
                if len(files) > 3:
                    summary += f"\n+ {len(files) - 3} more"
                mb = total / (1024 * 1024)
                size_txt = f"{mb:.1f} MB" if mb >= 1 else f"{max(1, total // 1024)} KB"
                tk.Label(
                    card, text=summary, bg=self.ui.colors["card"],
                    fg=self.ui.colors["fg"], anchor="w", justify="left",
                    wraplength=px(246), font=self.ui.font(12, True),
                ).pack(fill="x", padx=px(10), pady=(px(8), px(2)))
                tk.Label(
                    card, text=f"{len(files)} file{'s' if len(files) != 1 else ''} · {size_txt}",
                    bg=self.ui.colors["card"], fg=self.ui.colors["muted"],
                    anchor="w", font=self.ui.font(11),
                ).pack(fill="x", padx=px(10), pady=(0, px(8)))
            elif req_kind == "link":
                host = str(req.get("host") or "Web link")
                tk.Label(
                    card, text=f"Link · {host}", bg=self.ui.colors["card"],
                    fg=self.ui.colors["fg"], anchor="w",
                    font=self.ui.font(12, True),
                ).pack(fill="x", padx=px(10), pady=px(12))
            else:
                size = int(req.get("size", 0) or 0)
                tk.Label(
                    card, text=f"Text message · {size} bytes",
                    bg=self.ui.colors["card"], fg=self.ui.colors["fg"],
                    anchor="w", font=self.ui.font(12, True),
                ).pack(fill="x", padx=px(10), pady=px(12))
            label("Files are scanned before saving. Nothing is auto-opened.",
                  "muted", pady=(0, px(10)))
            row = tk.Frame(content, bg=self.ui.colors["bg"])
            row.pack(fill="x")
            decline_btn = self._receive_button(row, "Decline", self._receive_decline_transfer)
            decline_btn.pack(side="left", fill="x", expand=True, padx=(0, px(4)))
            accept_btn = self._receive_button(row, "Accept", self._receive_accept_transfer, primary=True)
            accept_btn.pack(side="left", fill="x", expand=True, padx=(px(4), 0))
            self._receive_controls.extend((decline_btn, accept_btn))
            decline_btn.focus_set()
        elif view in ("recent", "activity"):
            status_row = tk.Frame(content, bg=self.ui.colors["bg"])
            status_row.pack(fill="x", pady=(0, px(3)))
            dot = tk.Canvas(status_row, width=px(10), height=px(10),
                            bg=self.ui.colors["bg"], bd=0, highlightthickness=0,
                            takefocus=0)
            dot.pack(side="left", padx=(0, px(5)))
            dot.create_oval(1, 1, px(9), px(9), fill="#17633F", outline="")
            tk.Label(status_row, text="Phone · Connected",
                     bg=self.ui.colors["bg"], fg="#17633F", anchor="w",
                     font=self.ui.font(12, True)).pack(side="left")
            label(title, "title", pady=(0, px(6)))
            entries = list(self._receive_items)
            if view == "recent":
                entries = entries[:3]
            footer = tk.Frame(content, bg=self.ui.colors["bg"])
            footer.pack(side="bottom", fill="x", pady=(px(4), 0))
            action_row = tk.Frame(footer, bg=self.ui.colors["bg"])
            action_row.pack(fill="x")
            if view == "recent":
                self._receive_button(action_row, "View all",
                                     self._receive_show_activity).pack(
                                         side="left", fill="x", expand=True, padx=(0, px(4)))
            else:
                self._receive_button(action_row, "Clear activity",
                                     self._receive_clear).pack(
                                         side="left", fill="x", expand=True, padx=(0, px(4)))
            self._receive_button(action_row, "Open folder",
                                 self.open_received_folder).pack(
                                     side="left", fill="x", expand=True, padx=(px(4), 0))
            note = ("Clearing activity doesn’t delete saved files."
                    if view == "activity" else
                    "Links and text disappear when the session ends.")
            self._receive_label(footer, note, "muted").pack(
                anchor="w", fill="x", pady=(px(4), px(6)))
            self._receive_button(footer, "Stop receiving",
                                 self.stop_receiving).pack(fill="x")

            list_host = tk.Frame(content, bg=self.ui.colors["bg"])
            list_host.pack(fill="both", expand=True)
            if not entries:
                self._receive_label(list_host, "Nothing received yet.", "muted").pack(
                    anchor="w", pady=(px(8), px(10)))
            elif view == "activity":
                canvas = tk.Canvas(list_host, bg=self.ui.colors["bg"], bd=0,
                                   highlightthickness=0, takefocus=True)
                scrollbar = ttk.Scrollbar(list_host, orient="vertical",
                                          command=canvas.yview)
                canvas.configure(yscrollcommand=scrollbar.set)
                canvas.pack(side="left", fill="both", expand=True)
                scrollbar.pack(side="right", fill="y")
                rows = tk.Frame(canvas, bg=self.ui.colors["bg"])
                window_id = canvas.create_window((0, 0), window=rows, anchor="nw")
                rows.bind("<Configure>", lambda _event:
                          canvas.configure(scrollregion=canvas.bbox("all")))
                canvas.bind("<Configure>", lambda event:
                            canvas.itemconfigure(window_id, width=event.width))

                def scroll(event):
                    if getattr(event, "delta", 0):
                        canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
                    elif getattr(event, "num", None) in (4, 5):
                        canvas.yview_scroll(-1 if event.num == 4 else 1, "units")
                    elif getattr(event, "keysym", "") in ("Up", "Down", "Prior", "Next"):
                        amount = {"Up": -1, "Down": 1, "Prior": -5, "Next": 5}[event.keysym]
                        canvas.yview_scroll(amount, "units")
                    return "break"

                for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>",
                                 "<Up>", "<Down>", "<Prior>", "<Next>"):
                    canvas.bind(sequence, scroll)
                    rows.bind(sequence, scroll)
                canvas.bind("<FocusIn>", lambda _event: rows.winfo_children() and
                            rows.winfo_children()[0].focus_set())
                list_parent = rows
            else:
                list_parent = list_host

            for entry in entries:
                self._receive_history_row(list_parent, entry, activity=view == "activity")
        elif view == "review_item":
            entry = getattr(self, "_receive_review_item", {})
            kind = str(entry.get("kind", "item")).title()
            value = str(entry.get("value", ""))
            label(f"Review {kind.lower()}", "muted", pady=(px(3), px(5)))
            card = tk.Frame(content, bg=self.ui.colors["card"],
                            highlightbackground=self.ui.colors["border"],
                            highlightthickness=1)
            card.pack(fill="x", pady=(0, px(8)))
            tk.Label(card, text=value, bg=self.ui.colors["card"],
                     fg=self.ui.colors["fg"], anchor="w", justify="left",
                     wraplength=px(250), font=self.ui.font(12)).pack(
                         fill="x", padx=px(8), pady=px(8))
            label("ClipQR will not open or preview this content.",
                  "muted", pady=(0, px(8)))
            button("Copy", lambda: self._receive_copy_if_current(
                entry, getattr(self, "_receive_review_generation", -1)),
                   primary=True)
            button("Back to received items", self.review_received, pady=(px(5), 0))
        elif view == "interrupted":
            # The interrupted reference is intentionally dark, independent of
            # the Windows app theme.
            self._receive_dark_surface(body, content)
            label("Return to this page and stay on the same network.",
                  "muted", pady=(px(3), px(12)))
            label("Trying to reconnect…", "body", pady=(0, px(5)))
            seconds = getattr(self, "_receive_recovery_seconds", 30)
            label(f"Your PC keeps the session open for up to {seconds} seconds.",
                  "muted", pady=(0, px(12)))
            button("Disconnect", self.stop_receiving)
        elif view == "network_changed":
            self._receive_dark_surface(body, content)
            n_tile = tk.Frame(content, bg=self.ui.colors["header_tile"],
                              width=px(38), height=px(38))
            n_tile.pack(anchor="w", pady=(0, px(8)))
            n_tile.pack_propagate(False)
            tk.Label(n_tile, text="!", bg=self.ui.colors["header_tile"],
                     fg=self.ui.colors["accent"], font=self.ui.font(18, True)).pack(expand=True)
            label(title, "title")
            label(getattr(self, "_receive_message", "") or
                  "The network changed.",
                  "muted", pady=(px(3), px(8)))
            label("Saved files stay on your PC.", "muted",
                  pady=(0, px(10)))
            if show_details:
                button("Copy details", self._receive_copy_details, pady=(0, px(5)))
            button("Connect again", self.show_receive, primary=True)
        elif view == "expired":
            e_tile = tk.Frame(content, bg=self.ui.colors["header_tile"],
                              width=px(38), height=px(38))
            e_tile.pack(anchor="w", pady=(0, px(6)))
            e_tile.pack_propagate(False)
            tk.Label(e_tile, text="⏱", bg=self.ui.colors["header_tile"],
                     fg=self.ui.colors["accent"], font=self.ui.font(16, True)).pack(expand=True)
            label(title, "title")
            label("Pairing codes can only be used once and are valid for two minutes.",
                  "muted", pady=(px(2), px(8)))
            button("Refresh code", self.show_receive, primary=True, pady=(0, px(4)))
            button("Cancel", self.stop_receiving)
        else:
            reason = getattr(self, "_receive_message",
                             "The network changed. The session was stopped for your safety.")
            label(reason, "muted", pady=(px(4), px(10)))
            label("Saved files stay in your ClipQR folder.", "muted",
                  pady=(0, px(10)))
            label("Links and text from this session are cleared.",
                  "muted", pady=(0, px(8)))
            if show_details:
                button("Copy details", self._receive_copy_details, pady=(0, px(5)))
            button("Connect again", self.show_receive, primary=True)
            button("Close", self.close, pady=(px(5), 0))
        self._set_activity()
        self._receive_rendered_view = view

    def _receive_history_row(self, parent, item, *, activity):
        px = self.ui.px
        colors = self.ui.colors
        kind = str(item.get("kind", "item")).lower()
        value = str(item.get("value", ""))
        if kind == "link":
            try:
                title = urlsplit(value).hostname or "Web link"
            except ValueError:
                title = "Web link"
            subtitle = "Link"
            icon = "↗"
        elif kind == "text":
            title = "Text message"
            subtitle = f"Text · {len(value):,} characters"
            icon = "T"
        else:
            name = os.path.basename(value.replace("\\", "/")) or "Received file"
            title = name
            extension = os.path.splitext(name)[1].lstrip(".").upper()
            size = int(item.get("size", 0) or 0)
            size_label = (f"{size / (1024 * 1024):.1f} MB" if size >= 1024 * 1024
                          else f"{size / 1024:.0f} KB" if size >= 1024 else f"{size} B")
            subtitle = " · ".join(part for part in (extension or "File", size_label) if part)
            icon = "▧"
        age_seconds = max(0, int(time.monotonic() - item.get("_received_at", time.monotonic())))
        age = ("just now" if age_seconds < 60 else
               f"{age_seconds // 60}m ago" if age_seconds < 3600 else
               f"{age_seconds // 3600}h ago")
        subtitle = f"{subtitle} · {age}"
        row_height = 43 if activity else 51
        frame = tk.Frame(parent, bg=colors["card"],
                         highlightbackground=colors["border"], highlightthickness=1,
                         height=px(row_height))
        frame.pack(fill="x", pady=(0, px(4 if not activity else 2)))
        frame.pack_propagate(False)
        tile = tk.Frame(frame, bg=colors["header_tile"], width=px(30), height=px(30))
        tile.pack(side="left", padx=(px(6), px(7)))
        tile.pack_propagate(False)
        tk.Label(tile, text=icon, bg=colors["header_tile"], fg=colors["accent"],
                 font=self.ui.font(13, True)).pack(expand=True)
        text_area = tk.Frame(frame, bg=colors["card"])
        text_area.pack(side="left", fill="both", expand=True)
        generation = self._receive_generation
        clickable = kind in ("text", "link")
        title_label = tk.Label(text_area, text=title, bg=colors["card"],
                               fg=colors["fg"], anchor="w",
                               font=self.ui.font(12, True),
                               cursor="hand2" if clickable else "",
                               highlightthickness=px(1) if clickable else 0,
                               highlightbackground=colors["card"],
                               highlightcolor=colors["accent"])
        title_label.pack(fill="x", pady=(px(4), 0))
        sub_label = tk.Label(text_area, text=subtitle, bg=colors["card"],
                             fg=colors["muted"], anchor="w", font=self.ui.font(10))
        sub_label.pack(fill="x")
        if clickable:
            command = lambda _event=None, item=item, gen=generation: (
                self._receive_review_if_current(item, gen))
            for widget in (title_label, sub_label):
                widget.configure(takefocus=True)
                widget.bind("<Button-1>", command)
                widget.bind("<Return>", command)
                widget.bind("<space>", command)
        def forward_wheel(event):
            parent.event_generate("<MouseWheel>", delta=getattr(event, "delta", 0))
            return "break"

        for widget in (frame, tile, text_area, title_label, sub_label):
            widget.bind("<MouseWheel>", forward_wheel)
        action = ("Copy" if clickable else "Show")
        callback = (lambda item=item, gen=generation:
                    self._receive_copy_if_current(item, gen)) if clickable else (
                    lambda item=item, gen=generation:
                    self._receive_show_if_current(item, gen))
        self._receive_button(frame, action, callback).pack(
            side="right", padx=px(5))

    def _receive_dark_surface(self, body, content):
        palette = {
            "bg": "#222b39", "fg": "#f5f7fc", "muted": "#b8c3d3",
            "accent": "#9dc8ff", "card": "#2e394a", "border": "#445269",
            "header_tile": "#303f56", "error": "#ffb4ab",
        }
        self.ui.colors = palette
        self.configure(bg=palette["bg"])
        self.panel.configure(bg=palette["bg"])
        body.configure(bg=palette["bg"])
        content.configure(bg=palette["bg"])
