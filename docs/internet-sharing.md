# Internet sharing hosts and limits

Internet sharing (`--online` / **Share over the internet…** / Windows **Internet**)
uploads a single file over HTTPS to a third-party host. ClipQR tries
larger-capacity hosts first, skips hosts whose size or file-type limits do not
fit, and stops at the first successful upload. A large file may have only one
eligible host.

| Order | Host | Maximum used by ClipQR | Retention | QR opens |
| --- | --- | --- | --- | --- |
| 1 | [Frisk](https://frisk.page/) | 2 GB/file; 4 GB per 24 hours | First download within 24 hours; retention can extend after that | File |
| 2 | [Gofile](https://gofile.io/) | 1 GB | 10 days of inactivity | Download page |
| 3 | [Catbox](https://catbox.moe/) | 200 MB; GIFs 20 MB; excludes `.exe`, `.scr`, `.cpl`, `.doc*`, `.jar` | Two years of inactivity for anonymous uploads | File |
| 4 | [qu.ax](https://qu.ax/) | 256 MB; supported media formats, archives, PDF, TXT | About 30 days by default | Download page |
| 5 | [CYX](https://share.cyx.su/) | 125 MiB | Not stated | File |
| 6 | [Tmpfiles](https://tmpfiles.org/) | 100 MB | 24 hours | Download page |
| 7 | [Stow](https://stow.im/) | 110 MiB | Not stated | File |
| 8 | [616169.xyz](https://616169.xyz/) | 50 MB | Not stated | File |

## Privacy and limitations

- Anyone with the resulting link can download the file. Do not upload sensitive
  files to public hosts.
- Clipboard contents are never uploaded automatically. Internet uploads only
  send a file you explicitly choose (with `--online`, **Share over the
  internet…**, or Windows confirmation).
- Stopping/closing stops an upload in progress, but cannot delete a copy that a
  remote host has already accepted.
- Both devices must be able to reach the upload provider.
