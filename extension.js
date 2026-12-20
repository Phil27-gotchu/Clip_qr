/* extension.js
 *
 * Adapted from ClipQR by Adrien Delessert
 * https://github.com/drien/gnome-shell-extension-clipqr
 *
 * Changes for modern Fedora / GNOME Shell 45–51:
 * - Declares shell-version including 51 (upstream EGO v8 stops at 50)
 * - Disconnects menu signal and cleans temp QR files on disable
 * - On GNOME 51+, prefers the Shell-native QrCode widget when available
 * - Shares a chosen file over HTTP on the LAN and puts the share URL in the QR
 * - Opening that URL shows a small download page; the Download button fetches the original file
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 2 of the License, or
 * (at your option) any later version.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
import GObject from 'gi://GObject';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import St from 'gi://St';
import Soup from 'gi://Soup?version=3.0';

import {
  Extension,
  gettext as _,
} from 'resource:///org/gnome/shell/extensions/extension.js';

import * as Config from 'resource:///org/gnome/shell/misc/config.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

import QRCode from './vendor/qrcode.js';

const QR_SIZE = 256;
const MAX_SHARE_BYTES = 200 * 1024 * 1024;
const SKIP_IFACE = /^(docker|br-|veth|virbr|tailscale|tun|wg|zt|cni|flannel)/;
const WIFI_IFACE = /^(wl|wlan|wlo|wlp)/;
const ETHER_IFACE = /^(en|eth|em|eno|ens|enp)/;

function shellMajorVersion() {
  return Number.parseInt(Config.PACKAGE_VERSION, 10);
}

function isPrivateLanIPv4(ip) {
  if (ip.startsWith('192.168.') || ip.startsWith('10.'))
    return true;

  const parts = ip.split('.').map(part => Number.parseInt(part, 10));
  return parts.length === 4 && parts[0] === 172 && parts[1] >= 16 && parts[1] <= 31;
}

function getLanIPv4() {
  const proc = Gio.Subprocess.new(
    ['ip', '-4', '-o', 'addr', 'show', 'scope', 'global'],
    Gio.SubprocessFlags.STDOUT_PIPE,
  );
  const [, stdout] = proc.communicate_utf8(null, null);
  if (!proc.get_successful() || !stdout)
    return null;

  const candidates = [];
  for (const line of stdout.split('\n')) {
    const match = line.match(/^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/);
    if (!match)
      continue;

    const iface = match[1];
    const ip = match[2];
    if (SKIP_IFACE.test(iface) || ip.startsWith('127.') || ip.startsWith('169.254.'))
      continue;
    if (ip.startsWith('100.')) {
      const second = Number.parseInt(ip.split('.')[1], 10);
      if (second >= 64 && second <= 127)
        continue;
    }

    let rank = 3;
    if (WIFI_IFACE.test(iface))
      rank = 0;
    else if (ETHER_IFACE.test(iface))
      rank = 1;
    else if (isPrivateLanIPv4(ip))
      rank = 2;

    candidates.push({iface, ip, rank});
  }

  candidates.sort((a, b) => a.rank - b.rank);
  return candidates[0]?.ip ?? null;
}

function randomToken() {
  return GLib.uuid_string_random().replaceAll('-', '').slice(0, 16);
}

function encodeFilename(name) {
  return encodeURIComponent(name).replaceAll("'", '%27');
}

function escapeHtml(text) {
  return String(text)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function formatByteSize(bytes) {
  const size = Number(bytes) || 0;
  if (size < 1024)
    return `${size} B`;
  if (size < 1024 * 1024) {
    const kb = size / 1024;
    return `${kb.toFixed(kb < 10 ? 1 : 0)} KB`;
  }
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

function isDownloadRequest(query) {
  return Boolean(query && Object.prototype.hasOwnProperty.call(query, 'download'));
}

function buildSharePageHtml(filename, size) {
  const safeName = escapeHtml(filename);
  const safeSize = escapeHtml(formatByteSize(size));
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Download ${safeName}</title>
<style>
  :root { color-scheme: light; }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
    background: #f3f4f6;
    color: #111827;
    font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  }
  main {
    width: min(22rem, calc(100% - 2rem));
    background: #fff;
    border-radius: 14px;
    padding: 1.35rem 1.4rem 1.45rem;
    box-shadow: 0 10px 30px rgba(17, 24, 39, 0.08);
  }
  h1 {
    margin: 0 0 0.45rem;
    font-size: 1.05rem;
    font-weight: 650;
  }
  .name {
    margin: 0;
    word-break: break-word;
  }
  .meta {
    margin: 0.3rem 0 1.15rem;
    color: #6b7280;
    font-size: 0.9rem;
  }
  a.download {
    display: inline-block;
    background: #2563eb;
    color: #fff;
    text-decoration: none;
    border-radius: 8px;
    padding: 0.55rem 1.05rem;
    font-weight: 600;
    font-size: 0.95rem;
  }
</style>
</head>
<body>
<main>
  <h1>Shared file</h1>
  <p class="name">${safeName}</p>
  <p class="meta">${safeSize}</p>
  <a class="download" href="?download=1" download="${safeName}">Download</a>
</main>
</body>
</html>
`;
}

function unpackPortalValue(value) {
  if (value && typeof value.deepUnpack === 'function')
    return value.deepUnpack();
  return value;
}

function pickFileWithPortal() {
  return new Promise((resolve, reject) => {
    const token = `clipqr_${randomToken()}`;
    const unique = Gio.DBus.session.get_unique_name() ?? '';
    const sender = unique.startsWith(':')
      ? unique.slice(1).replaceAll('.', '_')
      : unique.replaceAll('.', '_');
    const predictedPath = `/org/freedesktop/portal/desktop/request/${sender}/${token}`;
    const subscriptions = [];
    let settled = false;

    const finish = (result, error) => {
      if (settled)
        return;
      settled = true;
      for (const id of subscriptions)
        Gio.DBus.session.signal_unsubscribe(id);
      subscriptions.length = 0;
      if (error)
        reject(error);
      else
        resolve(result);
    };

    const onResponse = (_conn, _sender, _path, _iface, _signal, parameters) => {
      const [response, results] = parameters.deepUnpack();
      if (response !== 0) {
        finish(null);
        return;
      }

      const unpacked = unpackPortalValue(results) ?? {};
      const uris = unpackPortalValue(unpacked.uris) ?? [];
      finish(uris[0] ? Gio.File.new_for_uri(uris[0]) : null);
    };

    const subscribeHandle = path => {
      subscriptions.push(Gio.DBus.session.signal_subscribe(
        'org.freedesktop.portal.Desktop',
        'org.freedesktop.portal.Request',
        'Response',
        path,
        null,
        Gio.DBusSignalFlags.NONE,
        onResponse,
      ));
    };

    subscribeHandle(predictedPath);

    Gio.DBus.session.call(
      'org.freedesktop.portal.Desktop',
      '/org/freedesktop/portal/desktop',
      'org.freedesktop.portal.FileChooser',
      'OpenFile',
      new GLib.Variant('(ssa{sv})', [
        '',
        _('Share a file'),
        {
          handle_token: GLib.Variant.new('s', token),
          modal: GLib.Variant.new('b', true),
          multiple: GLib.Variant.new('b', false),
          accept_label: GLib.Variant.new('s', _('Share')),
        },
      ]),
      GLib.VariantType.new('(o)'),
      Gio.DBusCallFlags.NONE,
      -1,
      null,
      (conn, res) => {
        try {
          const reply = conn.call_finish(res);
          const [returnedPath] = reply.deepUnpack();
          if (returnedPath && returnedPath !== predictedPath)
            subscribeHandle(returnedPath);
        } catch (error) {
          finish(null, error);
        }
      },
    );
  });
}

const Indicator = GObject.registerClass(
  class Indicator extends PanelMenu.Button {
    _init(extensionInfo) {
      super._init(0.0, _('ClipQR'));

      this._extensionInfo = extensionInfo;
      this._ShellQrCode = null;
      this._shellQrProbe = null;
      this._tempFile = null;
      this._nativeQr = null;
      this._pickingFile = false;
      this._share = null;

      const icon = new St.Icon({
        style_class: 'system-status-icon',
      });
      icon.gicon = Gio.icon_new_for_string(
        `${extensionInfo.path}/resources/qr-code-symbolic.svg`
      );
      this.add_child(icon);

      this._shareItem = new PopupMenu.PopupMenuItem(_('Share a file…'));
      this._shareItem.connect('activate', () => {
        this._onShareFile();
      });
      this.menu.addMenuItem(this._shareItem);
      this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

      this._qrHost = new St.BoxLayout({
        style_class: 'clipqr-host',
        visible: false,
      });
      this.menu.box.add_child(this._qrHost);

      this._urlItem = new PopupMenu.PopupMenuItem('', {
        can_focus: false,
        hover: false,
        activate: false,
      });
      this._urlItem.label.clutter_text.line_wrap = true;
      this._urlItem.visible = false;
      this.menu.addMenuItem(this._urlItem);

      this._statusItem = new PopupMenu.PopupMenuItem('', {
        can_focus: false,
        hover: false,
        activate: false,
      });
      this._statusItem.label.clutter_text.line_wrap = true;
      this._statusItem.visible = false;
      this.menu.addMenuItem(this._statusItem);

      this._emptyItem = new PopupMenu.PopupMenuItem(_('The clipboard is empty.'), {
        can_focus: false,
        hover: false,
        activate: false,
      });
      this.menu.addMenuItem(this._emptyItem);

      this._tooBigItem = new PopupMenu.PopupMenuItem(
        _('The clipboard contents is too large to make into a QR Code.'),
        {
          can_focus: false,
          hover: false,
          activate: false,
        }
      );
      this.menu.addMenuItem(this._tooBigItem);

      this._openStateId = this.menu.connect('open-state-changed', (_menu, open) => {
        this._onMenuOpenChanged(open);
      });
    }

    _probeShellQrCode() {
      if (this._shellQrProbe)
        return this._shellQrProbe;

      if (shellMajorVersion() < 51) {
        this._shellQrProbe = Promise.resolve(null);
        return this._shellQrProbe;
      }

      this._shellQrProbe = import('resource:///org/gnome/shell/ui/qrCode.js')
        .then(mod => mod.QrCode ?? null)
        .catch(error => {
          console.debug('ClipQR: native QrCode unavailable, using vendor QR:', error);
          return null;
        })
        .then(QrCodeClass => {
          this._ShellQrCode = QrCodeClass;
          return QrCodeClass;
        });

      return this._shellQrProbe;
    }

    _clearTempFile() {
      if (!this._tempFile)
        return;

      try {
        this._tempFile.delete(null);
      } catch (error) {
        console.debug('ClipQR: temp file cleanup failed:', error);
      }
      this._tempFile = null;
    }

    _clearNativeQr() {
      if (this._nativeQr) {
        this._qrHost.remove_all_children();
        this._nativeQr.destroy();
        this._nativeQr = null;
      }
    }

    _setStatus(text) {
      this._statusItem.label.text = text ?? '';
      this._statusItem.visible = Boolean(text);
    }

    _setUrl(text) {
      this._urlItem.label.text = text ?? '';
      this._urlItem.visible = Boolean(text);
    }

    _resetViews() {
      this._qrHost.visible = false;
      this._emptyItem.visible = false;
      this._tooBigItem.visible = false;
      this._clearNativeQr();
      this._qrHost.set_style('');
      this._setUrl('');
      this._setStatus('');
    }

    _stopShare() {
      if (!this._share)
        return;

      try {
        this._share.server.disconnect();
      } catch (error) {
        console.debug('ClipQR: share server stop failed:', error);
      }
      this._share = null;
    }

    _showQrText(text) {
      this._probeShellQrCode().then(ShellQrCode => {
        if (!this.menu.isOpen)
          return;

        if (ShellQrCode)
          this._showNativeQr(text, ShellQrCode);
        else
          this._showVendorQr(text);
      });
    }

    _showShareView() {
      if (!this._share)
        return;

      this._resetViews();
      this._clearTempFile();
      this._setStatus(this._share.filename);
      this._setUrl(this._share.url);
      this._showQrText(this._share.url);
    }

    _onMenuOpenChanged(open) {
      if (!open) {
        if (this._pickingFile)
          return;

        this._stopShare();
        this._clearTempFile();
        this._clearNativeQr();
        return;
      }

      if (this._share) {
        this._showShareView();
        return;
      }

      this._resetViews();
      this._clearTempFile();

      St.Clipboard.get_default().get_text(St.ClipboardType.CLIPBOARD, (_clipboard, text) => {
        if (!this.menu.isOpen || this._share)
          return;

        if (!text) {
          this._emptyItem.visible = true;
          return;
        }

        this._showQrText(text);
      });
    }

    _onShareFile() {
      if (this._pickingFile)
        return;

      this._pickingFile = true;
      pickFileWithPortal()
        .then(file => {
          this._pickingFile = false;
          if (!file) {
            if (!this.menu.isOpen)
              this.menu.open();
            return;
          }
          return this._startShare(file);
        })
        .catch(error => {
          this._pickingFile = false;
          console.warn('ClipQR: file chooser failed:', error);
          if (!this.menu.isOpen)
            this.menu.open();
          this._resetViews();
          this._setStatus(_('Could not open the file chooser.'));
        });
    }

    async _startShare(file) {
      this._stopShare();

      let info;
      try {
        info = file.query_info(
          'standard::type,standard::size,standard::display-name,standard::content-type',
          Gio.FileQueryInfoFlags.NONE,
          null,
        );
      } catch (error) {
        console.warn('ClipQR: could not read file info:', error);
        if (!this.menu.isOpen)
          this.menu.open();
        this._resetViews();
        this._setStatus(_('Could not read the selected file.'));
        return;
      }

      if (info.get_file_type() !== Gio.FileType.REGULAR) {
        if (!this.menu.isOpen)
          this.menu.open();
        this._resetViews();
        this._setStatus(_('Choose a regular file to share.'));
        return;
      }

      const size = info.get_size();
      if (size > MAX_SHARE_BYTES) {
        if (!this.menu.isOpen)
          this.menu.open();
        this._resetViews();
        this._setStatus(_('That file is too large to share (200 MB limit).'));
        return;
      }

      const ip = getLanIPv4();
      if (!ip) {
        if (!this.menu.isOpen)
          this.menu.open();
        this._resetViews();
        this._setStatus(_('No local Wi-Fi or LAN IPv4 address was found.'));
        return;
      }

      const filename = info.get_display_name() || 'download';
      const mime = info.get_content_type() || 'application/octet-stream';
      const token = randomToken();
      const requestPath = `/${token}`;

      const server = new Soup.Server();
      server.add_handler('/', (_server, msg, path, query) => {
        this._handleShareRequest(msg, path, query);
      });

      try {
        const inet = Gio.InetAddress.new_from_string(ip);
        const addr = Gio.InetSocketAddress.new(inet, 0);
        server.listen(addr, 0);
      } catch (error) {
        console.warn('ClipQR: could not start share server:', error);
        try {
          server.disconnect();
        } catch (_e) {
          // ignore
        }
        if (!this.menu.isOpen)
          this.menu.open();
        this._resetViews();
        this._setStatus(_('Could not start the local file server.'));
        return;
      }

      const uris = server.get_uris();
      const port = uris[0]?.get_port();
      for (const uri of uris)
        uri.unref?.();

      if (!port) {
        server.disconnect();
        if (!this.menu.isOpen)
          this.menu.open();
        this._resetViews();
        this._setStatus(_('Could not start the local file server.'));
        return;
      }

      const url = `http://${ip}:${port}${requestPath}`;
      this._share = {
        server,
        file,
        filename,
        mime,
        size,
        requestPath,
        url,
      };

      if (!this.menu.isOpen)
        this.menu.open();
      else
        this._showShareView();
    }

    _handleShareRequest(msg, path, query) {
      const share = this._share;
      const method = msg.get_method();
      if (method !== 'GET' && method !== 'HEAD') {
        msg.set_status(Soup.Status.METHOD_NOT_ALLOWED, null);
        return;
      }

      if (!share || path !== share.requestPath) {
        msg.set_status(Soup.Status.NOT_FOUND, null);
        return;
      }

      if (isDownloadRequest(query))
        this._serveSharedFile(msg, share, method);
      else
        this._serveSharePage(msg, share, method);
    }

    _serveSharePage(msg, share, method) {
      const html = buildSharePageHtml(share.filename, share.size);
      const bytes = new TextEncoder().encode(html);
      const headers = msg.get_response_headers();
      headers.set_content_type('text/html', null);
      headers.append('Cache-Control', 'no-store');
      headers.set_content_length(bytes.length);

      if (method !== 'HEAD')
        msg.get_response_body().append(bytes);
      msg.set_status(Soup.Status.OK, null);
    }

    _serveSharedFile(msg, share, method) {
      const headers = msg.get_response_headers();
      headers.set_content_type(share.mime, null);
      headers.append(
        'Content-Disposition',
        `attachment; filename="${share.filename.replaceAll('"', '')}"; filename*=UTF-8''${encodeFilename(share.filename)}`,
      );
      headers.append('Cache-Control', 'no-store');

      if (method === 'HEAD') {
        headers.set_content_length(share.size);
        msg.set_status(Soup.Status.OK, null);
        return;
      }

      try {
        const [bytes] = share.file.load_bytes(null);
        msg.get_response_body().append_bytes(bytes);
        msg.set_status(Soup.Status.OK, null);
      } catch (error) {
        console.warn('ClipQR: failed to read shared file:', error);
        msg.set_status(Soup.Status.INTERNAL_SERVER_ERROR, null);
      }
    }

    _showNativeQr(text, ShellQrCode) {
      try {
        this._nativeQr = new ShellQrCode({
          width: QR_SIZE,
          height: QR_SIZE,
        });
        // Set after construct so notify::text runs _update().
        this._nativeQr.text = text;

        this._qrHost.add_child(this._nativeQr);
        this._qrHost.visible = true;
      } catch (error) {
        console.warn('ClipQR: native QR failed, falling back:', error);
        this._clearNativeQr();
        this._showVendorQr(text);
      }
    }

    _showVendorQr(text) {
      let qrCode;
      try {
        qrCode = new QRCode({
          content: text,
          padding: 1,
          width: QR_SIZE,
          height: QR_SIZE,
          color: '#000000',
          background: '#ffffff',
          ecl: 'M',
        });
      } catch (error) {
        console.warn('ClipQR: QR generation failed:', error);
        this._tooBigItem.visible = true;
        return;
      }

      const [file] = Gio.File.new_tmp('clipqrXXXXXX');
      this._tempFile = file;

      file.replace_contents(
        new TextEncoder().encode(qrCode.svg()),
        null,
        false,
        Gio.FileCreateFlags.REPLACE_DESTINATION,
        null,
      );

      this._qrHost.set_style(`
        background-image: url(${file.get_uri()});
        background-size: cover;
        width: ${QR_SIZE}px;
        height: ${QR_SIZE}px;
      `);
      this._qrHost.visible = true;
    }

    destroy() {
      if (this._openStateId) {
        this.menu.disconnect(this._openStateId);
        this._openStateId = 0;
      }
      this._stopShare();
      this._clearTempFile();
      this._clearNativeQr();
      super.destroy();
    }
  },
);

export default class ClipQRExtension extends Extension {
  enable() {
    this._indicator = new Indicator(this);
    Main.panel.addToStatusArea(this.uuid, this._indicator);
  }

  disable() {
    this._indicator?.destroy();
    this._indicator = null;
  }
}
