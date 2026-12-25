#!/usr/bin/env python3
"""Prove the risky Mac pieces before packaging: menu-bar icon, downward panel,
QR pasteboard copy, and a LAN share a phone can open after the firewall prompt.

Run this on a real Mac. This Fedora/Linux development machine cannot complete it.
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def main() -> int:
    if sys.platform != "darwin":
        print("This spike must run on a real Mac. Current platform:", sys.platform)
        return 2

    import tkinter as tk
    import clipqr_gui
    import clipqr_qr
    import clipqr_tray

    backend = clipqr_gui.load_clipqr()

    image = clipqr_qr.render_matrix(backend.qr_matrix("ClipQR Mac spike"), 256)
    clipqr_qr.copy_macos_qr_image(image)
    print("Copied a QR image to the Mac pasteboard. Paste it into Preview to confirm.")

    ip = backend.lan_ipv4()
    if not ip:
        print("No LAN IPv4 address was found.")
        return 1
    fixture = ROOT / "LICENSE"
    path, size, mime = backend.validate_share_file(fixture)
    server = backend.ShareServer(ip, path, size, mime)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print("LAN share URL (open from a phone on the same Wi-Fi):")
    print(server.share_url)
    print("If macOS asks about incoming connections, allow ClipQR/Python.")

    root = tk.Tk()
    clipqr_tray._macos_hide_dock()
    root.title("ClipQR spike")
    root.overrideredirect(True)
    width, height = 300, 180
    work = clipqr_tray._macos_work_area(root)
    host = clipqr_tray.TrayHost.__new__(clipqr_tray.TrayHost)
    host.root = root
    host._dpi = 96
    host._icon_rect = None
    host._event_point = None
    host._work_area = work
    label = tk.Label(
        root,
        text="ClipQR spike panel\nThis should open under the menu bar.\nClose this window after checking.",
        justify="center",
    )
    label.pack(expand=True, fill="both")
    root.geometry(f"{width}x{height}")
    host._position_popup(work, (width, height))
    root.after(20000, root.destroy)

    icon = None
    try:
        import pystray
        icon = pystray.Icon("ClipQR", clipqr_tray.icon_image(64), "ClipQR spike")
        icon.run_detached(setup=lambda _icon: None)
        icon.visible = True
        clipqr_tray._macos_hide_dock()
        print("Menu-bar icon started. Confirm there is no Dock icon.")
    except Exception as error:
        print("pystray menu-bar icon could not start:", error)
        print("The Tk panel and pasteboard copy can still be checked.")

    try:
        root.mainloop()
    finally:
        server.shutdown()
        server.server_close()
        try:
            if icon is not None:
                icon.stop()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
