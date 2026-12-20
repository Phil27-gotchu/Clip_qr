# ClipQR

ClipQR shows a QR code of the current clipboard text so you can open a link on your phone. Copy a single file the same way, and ClipQR makes a QR for that file.

This is based on the original ClipQR extension from https://github.com/drien/gnome-shell-extension-clipqr. It was downloaded from that repository and adapted so it works on Fedora with GNOME Shell 51, and it supports GNOME Shell 45–51.
<img width="1919" height="1129" alt="Pasted image" src="https://github.com/user-attachments/assets/d9ab510f-1a98-40f5-ae3f-49b7b999c900" />

Repository: https://github.com/Phil27-gotchu/clip_qr

On GNOME, use the Shell extension. On other Linux desktops, use the standalone `clipqr` command. Both paths need the phone and this computer on the same Wi-Fi or LAN when sharing a file.

Any regular file under 200 MB can be shared. Multiple files and folders are rejected.

## GNOME Shell extension

### Requirements

GNOME Shell 45–51 (recent Fedora). A firewall that blocks inbound high TCP ports will stop the phone from downloading the file.

### Install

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

### Usage

Clipboard text:

1. Copy some text.
2. Click the QR icon in the top bar.
3. Scan the code with a phone.

Copy a file:

1. Copy a single regular file under 200 MB.
2. Click the QR icon in the top bar. ClipQR makes a QR the same way it does for clipboard text.
3. Scan the code with a phone on the same Wi-Fi. The share link serves the file. There is no download button.

Copying more than one file, or copying a folder, does not make a file QR.

You can also choose **Share a file…** to pick a file instead of copying it. Close the popup to stop sharing. The server also stops if the extension is disabled.

## Other Linux desktops

Use the standalone `clipqr` command on KDE, XFCE, Arch, Hyprland, Sway, and other non-GNOME desktops. It does not need GNOME Shell. It prints a QR in the terminal.

### Requirements

- Python 3, which Fedora, Debian, Ubuntu, Arch, and most other distros already include
- For clipboard use on Wayland, including Hyprland and Sway: `wl-clipboard`, which provides `wl-paste`
- For clipboard use on X11: `xclip`

`xsel` can also read clipboard text on X11. Copied files on X11 need `xclip`.

You can skip the clipboard tools if you pass text or a file path on the command line.

Fedora:

```bash
sudo dnf install python3 wl-clipboard xclip
```

Debian/Ubuntu:

```bash
sudo apt install python3 wl-clipboard xclip
```

Arch, including Arch with Hyprland:

```bash
sudo pacman -S python wl-clipboard xclip
```

Hyprland is a Wayland compositor, so install `wl-clipboard`. `xclip` is only needed if you also run an X11 session.

Confirm the tools:

```bash
python3 --version
wl-paste --version    # Wayland, including Hyprland
xclip -version        # X11
```

### Run

From this repository:

```bash
python3 ./clipqr
python3 ./clipqr --text "https://example.com"
python3 ./clipqr "https://example.com"
python3 ./clipqr --file ./document.pdf
python3 ./clipqr ./document.pdf
```

`python3 ./clipqr` with no arguments reads the clipboard. If the clipboard holds one copied file, it shares that file. Otherwise it makes a QR of the clipboard text.

If the argument is an existing file path, `clipqr` shares that file. Otherwise it treats the argument as text.

To share a file, leave the command running. Scan the terminal QR from a phone on the same Wi-Fi. The printed link serves the file directly, with no download button. Press Ctrl+C to stop.

You can also copy `clipqr` onto your `PATH`:

```bash
install -m 755 ./clipqr ~/.local/bin/clipqr
clipqr
clipqr --file ~/document.pdf
```

### Wayland, including Hyprland

1. Install `wl-clipboard`.
2. Copy text, or copy one regular file under 200 MB.
3. Open a terminal and run `python3 ./clipqr` or `clipqr`.
4. Scan the terminal QR with a phone.

On Hyprland, run that command in a terminal such as kitty or Alacritty. Clipboard access uses `wl-paste` and needs `WAYLAND_DISPLAY` set, which a normal Hyprland session already has.

If clipboard reading fails, pass the text or file yourself:

```bash
python3 ./clipqr --text "hello from Hyprland"
python3 ./clipqr --file ~/document.pdf
```

### X11

1. Install `xclip`.
2. Copy text, or copy one regular file under 200 MB.
3. Open a terminal and run `python3 ./clipqr` or `clipqr`.
4. Scan the terminal QR with a phone.

`clipqr` reads the X11 clipboard with `xclip -selection clipboard`. If `xclip` is missing, `xsel` can still read clipboard text, but not a copied file.

### Limits

- Wayland clipboard access needs `wl-paste` and a session with `WAYLAND_DISPLAY` set. Some compositors restrict clipboard tools.
- X11 clipboard access needs `xclip` or `xsel`.
- File sharing only works on the same Wi-Fi or LAN. A firewall that blocks the temporary TCP port will stop the download.
- The terminal QR needs a UTF-8 terminal with a font that can draw block characters.
- Very long clipboard text may be too large for a QR code. Pass a shorter string, or share a file instead.
