/* extension.js
 *
 * Adapted from ClipQR by Adrien Delessert
 * https://github.com/drien/gnome-shell-extension-clipqr
 *
 * Changes for modern Fedora / GNOME Shell 45–51:
 * - Declares shell-version including 51 (upstream EGO v8 stops at 50)
 * - Disconnects menu signal and cleans temp QR files on disable
 * - On GNOME 51+, prefers the Shell-native QrCode widget when available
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
import St from 'gi://St';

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

function shellMajorVersion() {
  return Number.parseInt(Config.PACKAGE_VERSION, 10);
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

      const icon = new St.Icon({
        style_class: 'system-status-icon',
      });
      icon.gicon = Gio.icon_new_for_string(
        `${extensionInfo.path}/resources/qr-code-symbolic.svg`
      );
      this.add_child(icon);

      this._qrHost = new St.BoxLayout({
        style_class: 'clipqr-host',
        visible: false,
      });
      this.menu.box.add_child(this._qrHost);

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

    _resetViews() {
      this._qrHost.visible = false;
      this._emptyItem.visible = false;
      this._tooBigItem.visible = false;
      this._clearNativeQr();
      this._qrHost.set_style('');
    }

    _onMenuOpenChanged(open) {
      if (!open) {
        this._clearTempFile();
        this._clearNativeQr();
        return;
      }

      this._resetViews();
      this._clearTempFile();

      St.Clipboard.get_default().get_text(St.ClipboardType.CLIPBOARD, (_clipboard, text) => {
        if (!this.menu.isOpen)
          return;

        if (!text) {
          this._emptyItem.visible = true;
          return;
        }

        this._probeShellQrCode().then(ShellQrCode => {
          if (!this.menu.isOpen)
            return;

          if (ShellQrCode)
            this._showNativeQr(text, ShellQrCode);
          else
            this._showVendorQr(text);
        });
      });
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
