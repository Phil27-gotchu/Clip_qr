# ClipQR

ClipQR shows a QR code of the current clipboard text so you can open a link on your phone.

This is based on the original ClipQR extension from https://github.com/drien/gnome-shell-extension-clipqr. It was downloaded from that repository and adapted so it works on Fedora with GNOME Shell 51, and it supports GNOME Shell 45–51.

Repository: https://github.com/Phil27-gotchu/clip_qr

## Requirements

GNOME Shell 45–51 (recent Fedora).

## Install

Install from a zip:

```bash
gnome-extensions install clipqr@drien.com.shell-extension.zip
```

Or copy the `clipqr@drien.com` folder into `~/.local/share/gnome-shell/extensions/`.

Enable the extension:

```bash
gnome-extensions enable clipqr@drien.com
```

On Wayland, log out and back in so the top-bar icon appears.

## Usage

1. Copy some text.
2. Click the QR icon in the top bar.
3. Scan the code with a phone.
