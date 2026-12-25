# Platform setup and usage

Detailed setup and command reference for each platform supported by ClipQR.

---

## GNOME Shell extension (GNOME 45–51)

### Requirements

- GNOME Shell 45–51.
- NetworkManager (`nmcli`) for **Share Wi-Fi**.
- `curl` for **Share over the internet…**.
- Inbound TCP access on your LAN for local file sharing; outbound HTTPS only for
  internet sharing.

### Install from a release zip

Download `clipqr@phil27-gotchu.shell-extension.zip` (and `SHA256SUMS`) from
[GitHub Releases](https://github.com/Phil27-gotchu/Clip_qr/releases), then run:

```bash
gnome-extensions install --force ./clipqr@phil27-gotchu.shell-extension.zip
gnome-extensions enable clipqr@phil27-gotchu
```

On Wayland, log out and back in so the top-bar icon appears.

### Install from source

From the repository root:

```bash
gnome-extensions pack --force --extra-source=vendor --extra-source=resources .
gnome-extensions install --force ./clipqr@phil27-gotchu.shell-extension.zip
gnome-extensions enable clipqr@phil27-gotchu
```

Or copy the files directly:

```bash
mkdir -p ~/.local/share/gnome-shell/extensions/clipqr@phil27-gotchu
cp metadata.json extension.js ~/.local/share/gnome-shell/extensions/clipqr@phil27-gotchu/
cp -a resources vendor ~/.local/share/gnome-shell/extensions/clipqr@phil27-gotchu/
gnome-extensions enable clipqr@phil27-gotchu
```

### Usage

- **Clipboard text:** copy text, click the top-bar QR icon, scan with a phone.
- **Copied file:** copy a single regular file (up to 200 MiB), click the QR
  icon, scan from the same Wi-Fi. Closing the popup stops sharing. Copying
  multiple files or a folder does not create a file QR.
- **Share a file…:** pick a single regular file (up to 200 MiB) to share on the
  local network.
- **Share over the internet…:** pick a file to upload over HTTPS to the first
  eligible third-party host. Closing the popup after upload does not delete the
  remote file. See [internet-sharing.md](internet-sharing.md).
- **Share Wi-Fi:** creates a QR for the active Wi-Fi network (requires `nmcli`
  and permission to read the password).

---

## Other Linux desktops (KDE, XFCE, Arch, Hyprland, Sway)

Use the standalone `clipqr` Python script (no GNOME Shell required).

### Requirements

- Python 3
- Wayland (including Hyprland and Sway): `wl-clipboard` (`wl-paste`), with
  `WAYLAND_DISPLAY` set
- X11: `xclip` (`xsel` can read clipboard text only, not copied files)
- Optional: NetworkManager (`nmcli`) for `--wifi`

```bash
# Fedora
sudo dnf install python3 wl-clipboard xclip

# Debian / Ubuntu
sudo apt install python3 wl-clipboard xclip

# Arch (including Hyprland)
sudo pacman -S python wl-clipboard xclip
```

### Run

```bash
python3 ./clipqr
python3 ./clipqr --text "https://example.com"
python3 ./clipqr "https://example.com"
python3 ./clipqr --file ./document.pdf
python3 ./clipqr ./document.pdf
python3 ./clipqr --online ./document.pdf
python3 ./clipqr --wifi
```

- With no arguments, `clipqr` reads the clipboard (one copied file is shared
  locally; otherwise it encodes clipboard text).
- If a positional argument is an existing file path, `clipqr` shares that file;
  otherwise it treats it as text.
- Local sharing stays running until Ctrl+C.
- `--online` uses Python's standard library (no `curl`), prints the host, QR,
  and link, then exits.

Optional install onto `PATH`:

```bash
install -m 755 ./clipqr ~/.local/bin/clipqr
```

---

## Windows (10 / 11)

Windows includes a system-tray app, standalone GUI launchers, and the `clipqr`
CLI.

### Packaged releases

Download from [GitHub Releases](https://github.com/Phil27-gotchu/Clip_qr/releases):

- `ClipQR-Setup-<version>-x64.exe` — per-user Inno Setup installer with
  optional startup entry (off by default).
- `ClipQR-Standalone-<version>-x64.exe` — single-file executable.
- `ClipQR-Portable-<version>-x64.zip` — extract the whole folder and run
  `ClipQR.exe`.

Windows binaries are **unsigned**; Windows SmartScreen may show a warning.
Verify downloads against `SHA256SUMS` from the same release.

### Tray app

Click the tray icon to open the flyout (clipboard availability is checked on
open; nothing is uploaded automatically):

- **Clipboard** — QR for copied text, or local share for one copied file.
- **Local file** — native file picker, then **Local network** or **Internet**
  (requires explicit upload confirmation).
- **Web link** — enter an `http(s)` URL to create a QR.
- **Wi-Fi network** — detects SSID/security via Windows WLAN; enter the password
  manually when required.
- **Receive from phone** — uses the built-in default signaling server unless
  `CLIPQR_RECEIVE_ORIGIN` is set. See [verify.md](verify.md) and
  [receive-security.md](receive-security.md).

Hiding the flyout keeps active shares running. Use **Stop LAN sharing** to stop
a local share and **Quit** to exit. Use **Change network** on a local QR if
multiple adapters are active. If a phone cannot reach a local share, check VPN
local-traffic settings, Windows Firewall (private network), and router client
isolation.

### Source launchers & CLI

```powershell
python -m pip install -r requirements-windows.txt
python .\clipqr_tray.py

# Standalone GUI launchers
python .\clipqr_gui.py
pythonw .\clipqr_gui.pyw
.\ClipQR.cmd

# CLI (uses PowerShell Get-Clipboard; use Windows Terminal for UTF-8 QR blocks)
python .\clipqr
python .\clipqr --text "https://example.com"
python .\clipqr --file .\document.pdf
python .\clipqr --online .\document.pdf
```

`clipqr --wifi` is not supported on Windows; use the tray popup's Wi-Fi control.

---

## macOS

Use the standalone `clipqr` command in Terminal. Clipboard text uses `pbpaste`
and copied files use `osascript` (both built in).

```bash
python3 ./clipqr
python3 ./clipqr --text "https://example.com"
python3 ./clipqr --file ./document.pdf
python3 ./clipqr --online ./document.pdf
```

Optional install onto `PATH`:

```bash
install -m 755 ./clipqr /usr/local/bin/clipqr     # Intel Mac
install -m 755 ./clipqr /opt/homebrew/bin/clipqr  # Apple Silicon Homebrew
```

`clipqr --wifi` requires NetworkManager (`nmcli`) and is not available on macOS.
If macOS asks whether Terminal or Python can accept incoming connections, allow
it for local sharing.
