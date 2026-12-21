# ClipQR

ClipQR shows a QR code of the current clipboard text so you can open a link on your phone. Copy or pick a single file, or share the Wi-Fi this device is using, and ClipQR makes a QR for that.

This is based on the original ClipQR extension from https://github.com/drien/gnome-shell-extension-clipqr. It was downloaded from that repository and adapted so it works on Fedora with GNOME Shell 51, and it supports GNOME Shell 45–51.
<img width="1919" height="1129" alt="Pasted image" src="https://github.com/user-attachments/assets/d9ab510f-1a98-40f5-ae3f-49b7b999c900" />

Repository: https://github.com/Phil27-gotchu/clip_qr

On GNOME, use the Shell extension. On other Linux desktops, Windows, and macOS, use the standalone `clipqr` command. The GNOME Shell extension runs only on GNOME. File sharing needs the phone and this computer on the same Wi-Fi or LAN. **Share Wi-Fi** and `clipqr --wifi` need NetworkManager (`nmcli`).

Any regular file under 200 MB can be shared. Multiple files and folders are rejected.

## GNOME Shell extension

### Requirements

GNOME Shell 45–51 (recent Fedora). NetworkManager (`nmcli`) is required for **Share Wi-Fi**. A firewall that blocks inbound high TCP ports will stop the phone from downloading a shared file.

### Install

The extension files in this repository are `metadata.json`, `extension.js`, `resources/qr-code-symbolic.svg`, and `vendor/qrcode.js`. The UUID is `clipqr@phil27-gotchu`.

Install from the zip in this repository. From the folder that contains `clipqr@phil27-gotchu.shell-extension.zip`:

```bash
gnome-extensions install --force ./clipqr@phil27-gotchu.shell-extension.zip
```

If you cloned this repository and the zip is missing, pack the extension files, then install. From the repository root:

```bash
gnome-extensions pack --force --extra-source=vendor --extra-source=resources .
gnome-extensions install --force ./clipqr@phil27-gotchu.shell-extension.zip
```

You can also copy the repository files into the GNOME extensions directory. From the repository root:

```bash
mkdir -p ~/.local/share/gnome-shell/extensions/clipqr@phil27-gotchu
cp metadata.json extension.js ~/.local/share/gnome-shell/extensions/clipqr@phil27-gotchu/
cp -a resources vendor ~/.local/share/gnome-shell/extensions/clipqr@phil27-gotchu/
```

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

Share a file:

1. Click the QR icon in the top bar.
2. Choose **Share a file…** and pick one regular file under 200 MB.
3. Scan the code with a phone on the same Wi-Fi. Close the popup to stop sharing.

Share Wi-Fi:

1. Connect this computer to Wi-Fi.
2. Click the QR icon and choose **Share Wi-Fi**.
3. Scan the code with a phone to join that network.

If this device is not on Wi-Fi, or the password cannot be read, ClipQR shows a short error instead of a QR.

## Other Linux desktops

Use the standalone `clipqr` command on KDE, XFCE, Arch, Hyprland, Sway, and other non-GNOME desktops. It does not need GNOME Shell. It prints a QR in the terminal.

### Requirements

- Python 3, which Fedora, Debian, Ubuntu, Arch, and most other distros already include
- For clipboard use on Wayland, including Hyprland and Sway: `wl-clipboard`, which provides `wl-paste`
- For clipboard use on X11: `xclip`

`xsel` can also read clipboard text on X11. Copied files on X11 need `xclip`.

You can skip the clipboard tools if you pass text or a file path on the command line. `clipqr --wifi` needs NetworkManager (`nmcli`), which Fedora and many other Linux desktops already include.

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
python3 ./clipqr --wifi
```

`python3 ./clipqr` with no arguments reads the clipboard. If the clipboard holds one copied file, it shares that file. Otherwise it makes a QR of the clipboard text.

If the argument is an existing file path, `clipqr` shares that file. Otherwise it treats the argument as text.

To share a file, leave the command running. Scan the terminal QR from a phone on the same Wi-Fi. The printed link serves the file directly, with no download button. Press Ctrl+C to stop.

`python3 ./clipqr --wifi` shows a QR for the Wi-Fi this device is using. If it is not on Wi-Fi, or the password cannot be read, `clipqr` prints a short error instead of a QR.

You can also copy `clipqr` onto your `PATH`:

```bash
install -m 755 ./clipqr ~/.local/bin/clipqr
clipqr
clipqr --file ~/document.pdf
clipqr --wifi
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

## Windows

Use the standalone `clipqr` command in PowerShell or Windows Terminal. The GNOME Shell extension does not run on Windows.

### Requirements

- Python 3. Install it from https://www.python.org/downloads/ or with `winget install Python.Python.3.13`. During setup, enable **Add python.exe to PATH**.
- Windows PowerShell, which Windows 10 and Windows 11 already include. Clipboard access uses the built-in `Get-Clipboard` command. Do not install extra clipboard packages.
- Windows Terminal is recommended so the QR block characters display correctly. The older Command Prompt window often cannot draw them.

Confirm Python and PowerShell:

```powershell
python --version
powershell -NoProfile -Command "Get-Command Get-Clipboard"
```

If `python` is not found, try `py -3 --version`.

### Run

Open PowerShell, go to this repository, and run:

```powershell
python .\clipqr
python .\clipqr --text "https://example.com"
python .\clipqr "https://example.com"
python .\clipqr --file .\document.pdf
python .\clipqr .\document.pdf
python .\clipqr --wifi
```

If `python` is not on PATH:

```powershell
py -3 .\clipqr
```

`python .\clipqr` with no arguments reads the clipboard. If Explorer copied one file, ClipQR shares that file. Otherwise it makes a QR of the clipboard text.

`python .\clipqr --wifi` needs NetworkManager (`nmcli`). Windows does not include `nmcli`, so use `--wifi` on Linux.

To copy a file, select it in File Explorer and press Ctrl+C. Then run `python .\clipqr`. Leave the command running, scan the terminal QR from a phone on the same Wi-Fi, and press Ctrl+C to stop sharing. The printed link serves the file directly, with no download button.

If Windows Firewall asks about Python, allow access on private networks so the phone can download the file.

You can also copy `clipqr` to a folder on PATH and run `python clipqr`.

If clipboard reading fails, pass the text or file yourself:

```powershell
python .\clipqr --text "hello from Windows"
python .\clipqr --file $HOME\document.pdf
```

## macOS

Use the standalone `clipqr` command in Terminal. The GNOME Shell extension does not run on macOS.

### Requirements

- Python 3. Recent macOS versions include `python3`. You can also install it from https://www.python.org/downloads/ or with Homebrew: `brew install python`.
- Clipboard text uses the built-in `pbpaste` command.
- A copied file uses the built-in `osascript` pasteboard tools.

Confirm the tools:

```bash
python3 --version
which pbpaste osascript
```

### Run

Open Terminal, go to this repository, and run:

```bash
python3 ./clipqr
python3 ./clipqr --text "https://example.com"
python3 ./clipqr "https://example.com"
python3 ./clipqr --file ./document.pdf
python3 ./clipqr ./document.pdf
python3 ./clipqr --wifi
```

`python3 ./clipqr` with no arguments reads the clipboard. If Finder copied one file, ClipQR shares that file. Otherwise it makes a QR of the clipboard text.

`python3 ./clipqr --wifi` needs NetworkManager (`nmcli`). macOS does not include `nmcli`, so use `--wifi` on Linux.

To copy a file, select it in Finder and press Command-C. Then run `python3 ./clipqr`. Leave the command running, scan the terminal QR from a phone on the same Wi-Fi, and press Ctrl+C to stop sharing. The printed link serves the file directly, with no download button.

If macOS asks whether Terminal or Python can accept incoming connections, allow it so the phone can download the file.

You can also copy `clipqr` onto your `PATH`:

```bash
install -m 755 ./clipqr /usr/local/bin/clipqr
clipqr
clipqr --file ~/document.pdf
clipqr --wifi
```

On Apple Silicon with Homebrew, `/opt/homebrew/bin` is the usual PATH folder instead of `/usr/local/bin`.

If clipboard reading fails, pass the text or file yourself:

```bash
python3 ./clipqr --text "hello from Mac"
python3 ./clipqr --file ~/document.pdf
```

### Limits

- Wayland clipboard access needs `wl-paste` and a session with `WAYLAND_DISPLAY` set. Some compositors restrict clipboard tools.
- X11 clipboard access needs `xclip` or `xsel`.
- Windows clipboard access uses PowerShell `Get-Clipboard`. Copied files from Explorer need `Get-Clipboard -Format FileDropList`, which Windows 10 and later provide.
- macOS clipboard text uses `pbpaste`. Copied files use `osascript` to read the pasteboard.
- File sharing only works on the same Wi-Fi or LAN. A firewall that blocks the temporary TCP port will stop the download.
- The terminal QR needs a UTF-8 terminal with a font that can draw block characters. On Windows, use Windows Terminal.
- Very long clipboard text may be too large for a QR code. Pass a shorter string, or share a file instead.
- Copying more than one file, or copying a folder, does not make a file QR. The 200 MB file size limit still applies.
- **Share Wi-Fi** and `clipqr --wifi` need NetworkManager (`nmcli`). If this device is not on Wi-Fi, or the password cannot be read, ClipQR shows a short error instead of a QR.
