# ClipQR

ClipQR shows a QR code of the current clipboard text so you can open a link on your phone. Copy or pick a single file, or share the Wi-Fi this device is using, and ClipQR makes a QR for that.



Repository: https://github.com/Phil27-gotchu/clip_qr

On GNOME, use the Shell extension. On Windows, use the tray app, standalone launchers, or CLI. On macOS, use the menu-bar app or the standalone `clipqr` command. On other Linux desktops, use the standalone `clipqr` command. By default, files are shared over the same Wi-Fi or LAN. Choose **Share over the internet…** or use `clipqr --online` to send a file across networks. On Linux, **Share Wi-Fi** and `clipqr --wifi` need NetworkManager (`nmcli`); the Windows GUI uses Windows WLAN, and the Mac panel detects the current network name and asks you to type the password.
[![Architecture diagram of phil27-gotchu/clip_qr](https://gitdiagram.com/phil27-gotchu/clip_qr/diagram.png)](https://gitdiagram.com/phil27-gotchu/clip_qr?utm_source=readme&utm_medium=picture)
ClipQR shares one regular file at a time. Local sharing supports up to 200 MiB. Internet sharing supports up to 2 GB, subject to the [upload hosts' limits](#internet-sharing).

## Quick install by platform

| Platform | Recommended install | Notes |
| --- | --- | --- |
| **Linux — Fedora / GNOME** | `gnome-extensions install --force ./clipqr@phil27-gotchu.shell-extension.zip` then `gnome-extensions enable clipqr@phil27-gotchu` | GNOME Shell 45–51; log out & back in on Wayland. Needs `nmcli` for Wi-Fi and `curl` for internet sharing. See [GNOME Shell extension](#gnome-shell-extension). |
| **Linux — Other desktops** (KDE, XFCE, Arch, Hyprland, Sway) | Install `python3`, `wl-clipboard` (Wayland) or `xclip` (X11), then run `python3 ./clipqr` or `install -m 755 ./clipqr ~/.local/bin/clipqr` | Terminal QR CLI; `nmcli` needed for `--wifi`. See [Other Linux desktops](#other-linux-desktops). |
| **Windows (10 / 11)** | `scoop bucket add clipqr https://github.com/Phil27-gotchu/scoop-clipqr && scoop install clipqr/clipqr`, or download `ClipQR-Setup-*-x64.exe` (or Portable/Standalone) from [Releases](https://github.com/Phil27-gotchu/clip_qr/releases/latest) | Tray app, standalone GUI, and CLI. See [Windows](#windows). |
| **macOS (Apple Silicon)** | `brew install --cask Phil27-gotchu/clipqr/clipqr`, or download [`ClipQR-1.2.2-arm64.dmg`](https://github.com/Phil27-gotchu/clip_qr/releases/download/v1.2.2/ClipQR-1.2.2-arm64.dmg) from [Releases](https://github.com/Phil27-gotchu/clip_qr/releases/latest) and drag **ClipQR** to Applications | Unsigned `.dmg` (run `xattr -cr /Applications/ClipQR.app` or Finder → **Open** on first launch). Running from source on Homebrew Python requires a `.venv`. See [macOS](#macos). |

## GNOME Shell extension

### Requirements

GNOME Shell 45–51 (recent Fedora). NetworkManager (`nmcli`) is required for **Share Wi-Fi**. The extension uses `curl` for **Share over the internet…**. Local sharing needs an inbound TCP connection; internet sharing only needs outbound HTTPS.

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

1. Copy a single regular file up to 200 MiB.
2. Click the QR icon in the top bar. ClipQR makes a QR the same way it does for clipboard text.
3. Scan the code with a phone on the same Wi-Fi. The link downloads the file with its original name. Close the popup to stop sharing.

Copying more than one file, or copying a folder, does not make a file QR.

Share a file:

1. Click the QR icon in the top bar.
2. Choose **Share a file…** and pick one regular file up to 200 MiB.
3. Scan the code with a phone on the same Wi-Fi. The link downloads the file with its original name. Close the popup to stop sharing.

Share a file over the internet:

1. Click the QR icon, choose **Share over the internet…**, and pick a file.
2. Wait for the upload. ClipQR tries the next eligible host if one fails.
3. Scan the QR code from either network. The link opens the file or the host's download page. Closing the popup after upload does not revoke the link.

Share Wi-Fi:

1. Connect this computer to Wi-Fi.
2. Click the QR icon and choose **Share Wi-Fi**.
3. Scan the code with a phone to join that network.

If this device is not on Wi-Fi, or the password cannot be read, ClipQR shows a short error instead of a QR.

The **Web link** picker is in the macOS menu-bar app and the Windows tray app, not in the GNOME extension. On GNOME, copy the address first — the QR icon makes a code from clipboard text. The CLI takes an address directly with `python3 ./clipqr --text "https://example.com"`.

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
python3 ./clipqr --online ./document.pdf
python3 ./clipqr --wifi
```

`python3 ./clipqr` with no arguments reads the clipboard. If the clipboard holds one copied file, it shares that file. Otherwise it makes a QR of the clipboard text.

If the argument is an existing file path, `clipqr` shares that file. Otherwise it treats the argument as text.

To share a file, leave the command running. Scan the terminal QR from a phone on the same Wi-Fi. The printed link downloads the file with its original name. Press Ctrl+C to stop.

For internet sharing, use `--online` with a file path, with `--file`, or by itself after copying one file. ClipQR prints the host, QR code and link, then exits. The standalone command uses Python's standard library and does not require `curl`.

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
2. Copy text, or copy one regular file up to 200 MiB.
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
2. Copy text, or copy one regular file up to 200 MiB.
3. Open a terminal and run `python3 ./clipqr` or `clipqr`.
4. Scan the terminal QR with a phone.

`clipqr` reads the X11 clipboard with `xclip -selection clipboard`. If `xclip` is missing, `xsel` can still read clipboard text, but not a copied file.

## Windows

Windows has a system-tray app, standalone GUI launchers, and the existing CLI. The GNOME Shell extension does not run on Windows.

### Install (Packaged App)

**Via Scoop (PowerShell):**

```powershell
scoop bucket add clipqr https://github.com/Phil27-gotchu/scoop-clipqr
scoop install clipqr/clipqr
```

To uninstall later (quit **ClipQR** from the system tray first):

```powershell
scoop uninstall clipqr
scoop bucket rm clipqr
```

**Or install manually from [Releases](https://github.com/Phil27-gotchu/clip_qr/releases/latest):**

Download `ClipQR-Setup-*-x64.exe` (installer), `ClipQR-Portable-*-x64.zip`, or `ClipQR-Standalone-*-x64.exe`.

### Requirements

- For source and CLI use, install Python 3 from https://www.python.org/downloads/ or with `winget install Python.Python.3.13`. During setup, enable **Add python.exe to PATH**. The packaged installer and portable build include Python.
- Windows 10 or 11. The GUI/tray clipboard access uses built-in Windows facilities.
- The Windows source GUI/tray also needs Pillow, installed by `requirements-windows.txt`.
- Windows PowerShell is included with Windows 10 and 11. The CLI clipboard reader uses its built-in `Get-Clipboard` command; no extra clipboard package is needed. Windows Terminal is recommended for readable CLI QR output.

### Tray app

Click the tray icon to open its 300-DIP flyout above the icon, including when the icon is in the hidden-icons overflow. Clipboard availability is checked when the flyout opens; nothing is uploaded automatically.

- Choose **Clipboard** to make a QR from copied text, or share one copied file.
- Choose **Local file** to open the native file picker, then choose **Local network** or **Internet** in the same flyout. Internet sharing requires explicit third-party upload confirmation.
- Choose **Web link** to enter an `http(s)` URL and make a QR for it.
- Choose **Wi-Fi network** to detect the current SSID and security with Windows WLAN. Enter the password manually when required; it is not retrieved automatically.

For local files, ClipQR checks Windows for active IPv4 addresses and prefers Wi-Fi, then Ethernet. If several connections are available, use **Change network** on the QR result to switch and generate a new link. If the address disappears, the tray app stops the share. Choose **Share again** once connected. If the other device still cannot open the link, check that the VPN permits local traffic, Windows Firewall allows ClipQR on the trusted network, and the router allows devices to communicate.

Use **Back** to return, or **Esc** to close. **Copy QR code** copies the QR as an image; **Save PNG** saves it as a PNG. A copied or saved Wi-Fi QR contains the network credentials. Hiding the flyout keeps sharing active. Use **Stop LAN sharing** to stop a local share, and **Quit** to exit; quitting cannot delete files already accepted by a remote host. The standalone GUI launchers and command-window CLI remain available; the CLI still automatically uses clipboard text or a single copied file when run without arguments.

From source, install the Windows dependencies first:

```powershell
python -m pip install -r requirements-windows.txt
python .\clipqr_tray.py
```

Standalone GUI launchers:

```powershell
python .\clipqr_gui.py
pythonw .\clipqr_gui.pyw
.\ClipQR.cmd
```

The installer offers an optional startup entry; startup is off unless selected during installation.

### Existing CLI

The command-line interface remains available in PowerShell or Windows Terminal:

```powershell
python .\clipqr
python .\clipqr --text "https://example.com"
python .\clipqr "https://example.com"
python .\clipqr --file .\document.pdf
python .\clipqr .\document.pdf
python .\clipqr --online .\document.pdf
```

With no arguments, the CLI reads the clipboard: one file copied in Explorer is shared as a file; otherwise it makes a QR from clipboard text. Leave local file sharing running and press Ctrl+C to stop. The CLI's `--wifi` is not supported on Windows; use the tray popup's Wi-Fi control instead.

If Windows Firewall asks about Python, allow private-network access for local sharing. Local file sharing is limited to 200 MiB and requires the phone to reach the PC on the same Wi-Fi/LAN; firewall or network isolation can block it. Internet sharing supports up to 2 GB, subject to provider limits, and uploads to a third-party host over HTTPS only after you choose it and confirm. Anyone with the resulting link may access the file; don't upload sensitive files to public sharing hosts.

### Build on Windows

On Windows x64, install the dependencies and build both targets (Inno Setup 6 is required for the installer):

```powershell
python -m pip install -r requirements-windows.txt
.\packaging\windows\build.ps1 -Target all -Version 1.2.3
```

Use `-Target portable` to skip Inno Setup. Build outputs are written to `dist`.

### Release artifacts

Pushing a `vX.Y.Z` tag runs the Windows tests and packaging workflow and publishes three files to [ClipQR Releases](https://github.com/Phil27-gotchu/clip_qr/releases):

- `ClipQR-Setup-<version>-x64.exe` — per-user Inno Setup installer with optional startup.
- `ClipQR-Standalone-<version>-x64.exe` — single executable with all dependencies embedded.
- `ClipQR-Portable-<version>-x64.zip` — extract the whole folder and run `ClipQR.exe`.

Ordinary merges, PR updates, and manual workflow runs do not publish releases.

## macOS

macOS has a menu-bar app and the standalone `clipqr` CLI. The GNOME Shell extension does not run on macOS. Initial packaged builds are unsigned Apple Silicon (`.dmg`) builds.

### Install (Packaged App)

**Via Homebrew (Apple Silicon):**

```bash
brew install --cask Phil27-gotchu/clipqr/clipqr
xattr -cr /Applications/ClipQR.app
```

*(Because the app is currently unsigned, `xattr -cr /Applications/ClipQR.app` clears the Gatekeeper quarantine flag; alternatively, right-click **ClipQR** in Applications and choose **Open** on first launch.)*

To uninstall later (quit **ClipQR** from the menu bar first):

```bash
brew uninstall --cask clipqr
brew untap Phil27-gotchu/clipqr
```

**Or install manually from the `.dmg`:**

1. Download [`ClipQR-1.2.2-arm64.dmg`](https://github.com/Phil27-gotchu/clip_qr/releases/download/v1.2.2/ClipQR-1.2.2-arm64.dmg) from [Releases](https://github.com/Phil27-gotchu/clip_qr/releases/latest) (or grab a newer CI build from [macOS workflow runs](https://github.com/Phil27-gotchu/clip_qr/actions/workflows/macos.yml)) and open it.
2. Drag **ClipQR** to **Applications**.
3. Open **ClipQR**. Because the first test builds are unsigned, if Gatekeeper warns you, right-click the app in Finder and choose **Open**, or go to **System Settings → Privacy & Security → Open Anyway**.
4. Click the QR icon in the top menu bar (there is no Dock icon).

### Install & Run from Source (Menu-bar App)

#### Requirements

- Python 3 with Tk: install from https://www.python.org/downloads/ or with Homebrew (`brew install python-tk`; Homebrew Python 3.12+ needs the matching `python-tk@3.x` formula if `import tkinter` fails).
- Built-in macOS tools: `pbpaste` (clipboard text) and `osascript` (copied files and copying QR images).
- Python packages from `requirements-macos.txt` (Pillow, `pystray`, PyInstaller, and `pyobjc-framework-Cocoa`).

Verify the prerequisites:

```bash
python3 --version
python3 -c "import tkinter; print(tkinter.TkVersion)"
which pbpaste osascript
```

#### Launch

- **python.org Python:**

  ```bash
  python3 -m pip install -r requirements-macos.txt
  python3 ./clipqr_tray.py
  ```

- **Homebrew Python** (requires a virtual environment due to `externally-managed-environment`):

  ```bash
  python3 -m venv .venv
  source .venv/bin/activate
  python3 -m pip install -r requirements-macos.txt
  python3 ./clipqr_tray.py
  ```

### Menu-bar Usage

Opening the menu-bar panel reads the clipboard and shows the QR immediately. Copy a single file in Finder (`Command-C`) to share it on the same Wi-Fi; close the panel to stop that local share.

- Choose **Local file** to pick one file, then **Local network** or **Internet**.
- Choose **Web link** to create a QR for an `http(s)` URL (auto-fills if one is already on your clipboard).
- Choose **Wi-Fi network** to detect the current SSID. ClipQR does not read Keychain; type the password yourself (with an optional **Remember password for this network** checkbox).
- Use **Copy QR code** to copy the QR as an image, or **Save PNG** to save it.

If a phone cannot open a local file link, allow incoming connections if macOS Firewall prompts, and keep both devices on the same Wi-Fi.

### Standalone CLI

The CLI works in Terminal without installing `requirements-macos.txt`:

```bash
python3 ./clipqr
python3 ./clipqr --text "https://example.com"
python3 ./clipqr "https://example.com"
python3 ./clipqr --file ./document.pdf
python3 ./clipqr ./document.pdf
python3 ./clipqr --online ./document.pdf
```

- With no arguments, `clipqr` reads the clipboard (a single copied file from Finder is shared locally; otherwise clipboard text becomes a QR).
- Leave the command running while sharing a file locally, and press `Ctrl+C` to stop.
- `python3 ./clipqr --wifi` requires NetworkManager (`nmcli`), which macOS does not include—use the menu-bar panel's Wi-Fi control instead.
- If macOS asks whether Terminal or Python can accept incoming connections, allow it for local sharing.

To install `clipqr` onto your `PATH`:

```bash
# Intel or python.org PATH:
install -m 755 ./clipqr /usr/local/bin/clipqr
# Apple Silicon Homebrew PATH:
install -m 755 ./clipqr /opt/homebrew/bin/clipqr
```

If clipboard reading fails, pass the text or file directly:

```bash
python3 ./clipqr --text "hello from Mac"
python3 ./clipqr --file ~/document.pdf
```

### Build `.app` and `.dmg` on Mac

On Apple Silicon (`arm64`), install the Mac dependencies (using a virtual environment on Homebrew Python) and run the build script:

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements-macos.txt
chmod +x packaging/macos/build.sh
./packaging/macos/build.sh 1.2.3
```

The unsigned `.app` and `.dmg` are written to `dist/`. Notarization, Intel builds, and public releases wait until the Mac checklist has been verified on a real Mac.

### Real Mac checklist

1. Open `ClipQR.app` and confirm the icon is in the top menu bar, with no Dock icon.
2. Copy text, open the panel, and scan the clipboard QR with a phone.
3. Share one file on the same Wi-Fi and open the link from the phone. Allow the firewall prompt if macOS asks.
4. Try a Wi-Fi QR by typing the password.
5. Close the panel and confirm the local file link stops working.

## Internet sharing

ClipQR tries larger-capacity hosts first, then smaller ones. The order within each size tier is based on small upload and download probes; speeds vary by network. ClipQR skips hosts whose size or file-type limits don't fit and stops at the first successful upload. A large file may have only one eligible host.

| Order | Host | Maximum used by ClipQR | Retention | QR opens |
| --- | --- | --- | --- | --- |
| 1 | [Frisk](https://frisk.page/) | 2 GB/file; 4 GB per 24 hours | First download within 24 hours; retention can extend after that | File |
| 2 | [Gofile](https://gofile.io/) | 1 GB | 10 days of inactivity | Download page |
| 3 | [Catbox](https://catbox.moe/) | 200 MB; GIFs 20 MB; excludes `.exe`, `.scr`, `.cpl`, `.doc*` and `.jar` | Two years of inactivity for anonymous uploads | File |
| 4 | [qu.ax](https://qu.ax/) | 256 MB; supported media formats, archives, PDF and TXT | About 30 days by default | Download page |
| 5 | [CYX](https://share.cyx.su/) | 125 MiB | Not stated | File |
| 6 | [Tmpfiles](https://tmpfiles.org/) | 100 MB | 24 hours | Download page |
| 7 | [Stow](https://stow.im/) | 110 MiB | Not stated | File |
| 8 | [616169.xyz](https://616169.xyz/) | 50 MB | Not stated | File |

Internet sharing sends your file over HTTPS to a third-party service. Anyone with the link can access the file. On GNOME, pressing Ctrl+C or closing the menu stops an upload in progress, but it cannot remove any copy a host has already accepted. On Windows, use **Cancel upload** or **Quit**; hiding the tray popup does not stop transfers. Use the local option for files you don't want to upload.

## Clipboard access and privacy

The GNOME Shell extension reads the clipboard when you open its menu:

- Copied text is shown as a QR code on your screen.
- If you copied a single file, or a `file:` link to one, opening the menu shares that file on your local network until you close the menu. If you open the file chooser from the menu, sharing continues while the chooser is open.
- Clipboard contents are never uploaded to the internet. **Share over the internet…** only sends a file you pick yourself.

The standalone `clipqr` command reads the clipboard only when you run it without text, a file or `--wifi`. A copied file is shared on your local network, or uploaded to a public host if you add `--online`.

The Windows tray chooser checks the clipboard when opened. Select **Clipboard** to generate a QR or serve a copied file locally. The standalone window reads the clipboard automatically on startup and when you press F5. The Mac menu-bar panel reads the clipboard as soon as it opens, matching the GNOME top bar, and stops a local share when the panel closes. Internet uploads require choosing a file and confirming the upload.

## Limits

- Wayland clipboard access needs `wl-paste` and a session with `WAYLAND_DISPLAY` set. Some compositors restrict clipboard tools.
- X11 clipboard access needs `xclip` or `xsel`.
- Windows clipboard access uses PowerShell `Get-Clipboard`. Copied files from Explorer need `Get-Clipboard -Format FileDropList`, which Windows 10 and later provide.
- Running the Windows GUI from source requires Python with Tk. The python.org installer includes Tk.
- macOS clipboard text uses `pbpaste`. Copied files use `osascript` to read the pasteboard. The Mac menu-bar app copies a QR image with `osascript` and AppKit.
- Running the Mac GUI from source requires Python with Tk. Homebrew Python also needs a virtual environment for `pip install`.
- Local file sharing works on the same Wi-Fi or LAN. A firewall that blocks the temporary TCP port will stop a local download. Internet sharing requires both devices to be able to reach the upload provider.
- Each local share uses a new random download link. Anyone with the link can download the file while sharing is active. Local links use HTTP, so the link and file are not encrypted in transit.
- The terminal QR needs a UTF-8 terminal with a font that can draw block characters. On Windows, use Windows Terminal.
- Very long clipboard text may be too large for a QR code. Pass a shorter string, or share a file instead.
- Copying more than one file, or copying a folder, does not make a file QR.
- On GNOME/Linux, **Share Wi-Fi** and `clipqr --wifi` need NetworkManager (`nmcli`). If the device is not on Wi-Fi, or the password cannot be read, ClipQR shows a short error instead of a QR. The Windows GUI uses Windows WLAN for network detection and asks for the password in the popup. The Mac panel detects the current Wi-Fi name and security, then asks for the password; it does not read Keychain secrets.

## Development tests

```bash
python3 -B -m unittest discover -s tests -v
node --experimental-vm-modules --test tests/test_gnome_online.mjs
```

The GUI test suite also requires Tk and Pillow. Use `py -3` in place of `python3` on Windows if needed. These tests run offline; the Node suite replaces GNOME APIs with test doubles.

The Windows workflow can also be run manually from GitHub Actions to build CI artifacts. This workflow run does not publish a GitHub Release.

The macOS workflow runs tests and builds an unsigned Apple Silicon `.dmg` artifact. It does not publish a GitHub Release.
