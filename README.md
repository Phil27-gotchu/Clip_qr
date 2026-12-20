# ClipQR

ClipQR shows a QR code of the current clipboard text so you can open a link on your phone. Copy a file the same way, and ClipQR makes a same-Wi-Fi download QR for that file.

This is based on the original ClipQR extension from https://github.com/drien/gnome-shell-extension-clipqr. It was downloaded from that repository and adapted so it works on Fedora with GNOME Shell 51, and it supports GNOME Shell 45–51.

Repository: https://github.com/Phil27-gotchu/clip_qr

## Requirements

GNOME Shell 45–51 (recent Fedora). File sharing needs the phone and this computer on the same Wi-Fi or LAN. A firewall that blocks inbound high TCP ports will stop the phone from downloading the file.

## Install

Install from a zip:

```bash
gnome-extensions install clipqr@phil27-gotchu.shell-extension.zip
```

Or copy the `clipqr@phil27-gotchu` folder into `~/.local/share/gnome-shell/extensions/`.

Enable the extension:

```bash
gnome-extensions enable clipqr@phil27-gotchu
```

On Wayland, log out and back in so the top-bar icon appears.

## Usage

Clipboard QR:

1. Copy some text, or copy a single file.
2. Click the QR icon in the top bar.
3. Scan the code with a phone. For a copied file, the phone opens the download link on the same Wi-Fi.

You can also choose **Share a file…** if you want to pick a file instead of copying it. Close the popup to stop sharing. The server also stops if the extension is disabled.
