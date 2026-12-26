/* extension.js
 *
 * Adapted from ClipQR by Adrien Delessert
 * https://github.com/drien/gnome-shell-extension-clipqr
 *
 * Changes for modern Fedora / GNOME Shell 45–51:
 * - Declares shell-version including 51 (upstream EGO v8 stops at 50)
 * - Disconnects menu signal and cleans temp QR files on disable
 * - On GNOME 51+, prefers the Shell-native QrCode widget when available
 * - Shares a copied or chosen file over HTTP on the LAN and puts the download URL in the QR
 * - Uploads explicitly chosen files to a public file host for internet sharing
 * - Shares the current Wi-Fi as a WIFI: QR built from NetworkManager (nmcli)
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
// GNOME Shell 51's QrCode widget uses GnomeQR.EccLevel.LOW. 2953 bytes is
// the version 40 byte-mode capacity at ECC L.
const NATIVE_QR_MAX_BYTES = 2953;
const MAX_SHARE_BYTES = 200 * 1024 * 1024;
const MAX_ONLINE_BYTES = 2_000_000_000;
const MAX_UPLOAD_RESPONSE = 64 * 1024;
const CYX_CHUNK_BYTES = 50 * 1024 * 1024;
const STOW_CHUNK_BYTES = 25 * 1024 * 1024;
const SHARE_TOKEN_BYTES = 16;
const SHARE_FILE_PATH = /^\/[a-z0-9_-]{1,128}(?:\.[a-z0-9_-]{1,32})*$/i;
const UPLOAD_FILE_ATTRIBUTES = [
  'standard::type', 'standard::size', 'standard::display-name', 'access::can-read', 'id::file',
  'time::modified', 'time::modified-usec', 'time::changed', 'time::changed-usec',
].join(',');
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
  return new Promise(resolve => {
    let proc;
    try {
      proc = Gio.Subprocess.new(
        ['ip', '-4', '-o', 'addr', 'show', 'scope', 'global'],
        Gio.SubprocessFlags.STDOUT_PIPE,
      );
    } catch (_error) {
      resolve(null);
      return;
    }

    try {
      proc.communicate_utf8_async(null, null, (subprocess, result) => {
        let stdout;
        try {
          [, stdout] = subprocess.communicate_utf8_finish(result);
        } catch (_error) {
          resolve(null);
          return;
        }
        if (!subprocess.get_successful() || !stdout) {
          resolve(null);
          return;
        }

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
        resolve(candidates[0]?.ip ?? null);
      });
    } catch (_error) {
      resolve(null);
    }
  });
}

function randomToken() {
  return GLib.uuid_string_random().replaceAll('-', '').slice(0, 16);
}

function shareToken() {
  return new Promise((resolve, reject) => {
    const bytes = new Uint8Array(SHARE_TOKEN_BYTES);
    let offset = 0;
    let stream;
    try {
      stream = Gio.File.new_for_path('/dev/urandom').read(null);
    } catch (error) {
      reject(error);
      return;
    }

    let settled = false;
    const finish = error => {
      if (settled)
        return;
      settled = true;
      try {
        stream.close(null);
      } catch (_closeError) {
        // ignore
      }
      if (error)
        reject(error);
      else
        resolve(Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join(''));
    };

    const readNext = () => {
      try {
        stream.read_bytes_async(SHARE_TOKEN_BYTES - offset, GLib.PRIORITY_DEFAULT, null, (source, result) => {
          let chunk;
          try {
            chunk = source.read_bytes_finish(result);
          } catch (error) {
            finish(error);
            return;
          }
          const size = chunk.get_size();
          if (!size) {
            finish(new Error('Could not generate a share token.'));
            return;
          }
          bytes.set(chunk.get_data().subarray(0, size), offset);
          offset += size;
          if (offset < SHARE_TOKEN_BYTES) {
            readNext();
            return;
          }
          finish(null);
        });
      } catch (error) {
        finish(error);
      }
    };

    readNext();
  });
}

function encodeFilename(name) {
  return encodeURIComponent(name).replace(/[!'()*]/g, ch =>
    `%${ch.charCodeAt(0).toString(16).toUpperCase()}`);
}

function sanitizeShareFilename(name) {
  const cleaned = String(name || '').replace(/["\\\u0000-\u001f\u007f]/g, '_').trim();
  return cleaned || 'download';
}

function asciiShareFilename(name) {
  const ascii = sanitizeShareFilename(name).replace(/[^\x20-\x7e]/g, '_');
  return ascii || 'download';
}

function shareMimeType(contentType) {
  if (!contentType)
    return 'application/octet-stream';
  return Gio.content_type_get_mime_type(contentType) || 'application/octet-stream';
}

function shareContentDisposition(name) {
  const safe = sanitizeShareFilename(name);
  return `attachment; filename="${asciiShareFilename(safe)}"; filename*=UTF-8''${encodeFilename(safe)}`;
}

class UploadFileError extends Error {}

function queryFileInfo(file, attributes, cancellable) {
  return new Promise((resolve, reject) => {
    file.query_info_async(
      attributes, Gio.FileQueryInfoFlags.NONE, GLib.PRIORITY_DEFAULT, cancellable,
      (source, result) => {
        try {
          resolve(source.query_info_finish(result));
        } catch (error) {
          reject(error);
        }
      },
    );
  });
}

function queryUploadInfo(file, cancellable) {
  return queryFileInfo(file, UPLOAD_FILE_ATTRIBUTES, cancellable);
}

async function checkUploadFile(file, original, cancellable) {
  let info;
  try {
    info = await queryUploadInfo(file, cancellable);
  } catch (_error) {
    throw new UploadFileError(_('Could not read the selected file.'));
  }
  if (info.has_attribute('access::can-read') && !info.get_attribute_boolean('access::can-read'))
    throw new UploadFileError(_('Could not read the selected file.'));
  const attributes = ['id::file', 'time::modified', 'time::modified-usec', 'time::changed', 'time::changed-usec'];
  if (info.get_file_type() !== Gio.FileType.REGULAR || info.get_size() !== original.get_size() ||
      attributes.some(attr => info.get_attribute_as_string(attr) !== original.get_attribute_as_string(attr)))
    throw new UploadFileError(_('The selected file changed during the upload. Choose it again to retry.'));
}

function readStreamBytes(stream, count, cancellable) {
  return new Promise((resolve, reject) => {
    stream.read_bytes_async(count, GLib.PRIORITY_DEFAULT, cancellable, (source, result) => {
      try {
        resolve(source.read_bytes_finish(result));
      } catch (error) {
        reject(error);
      }
    });
  });
}

async function readUploadResponse(stream, cancellable) {
  const response = new Uint8Array(MAX_UPLOAD_RESPONSE + 5); // HTTP status trailer plus one byte.
  let length = 0;
  while (length < response.length) {
    const bytes = await readStreamBytes(stream, response.length - length, cancellable);
    if (!bytes.get_size())
      return new TextDecoder().decode(response.subarray(0, length));
    response.set(bytes.get_data(), length);
    length += bytes.get_size();
  }
  throw new Error('Upload response exceeded the size limit');
}

async function readUploadProgress(stream, cancellable, onProgress) {
  const decoder = new TextDecoder();
  let remainder = '';
  while (true) {
    const bytes = await readStreamBytes(stream, 1024, cancellable);
    if (!bytes.get_size())
      return;
    const lines = (remainder + decoder.decode(bytes.get_data())).split(/[\r\n]/);
    remainder = lines.pop().slice(-128);
    const progress = lines.join('\n').match(/(\d{1,3}(?:\.\d+)?)%[ \t]*(?=\n|$)/g)?.at(-1);
    if (progress)
      onProgress(Math.min(100, Number.parseFloat(progress)));
  }
}

function throwIfCancelled(cancellable) {
  if (cancellable.is_cancelled())
    throw new Error('Upload cancelled');
}

function uploadTimeout(size) {
  return 120 + size / (256 * 1024);
}

async function curlRequest(curl, url, cancellable, {form = [], onProgress, seconds = 30} = {}) {
  throwIfCancelled(cancellable);
  const flags = Gio.SubprocessFlags.STDOUT_PIPE | (onProgress
    ? Gio.SubprocessFlags.STDERR_PIPE
    : Gio.SubprocessFlags.STDERR_SILENCE);
  const process = Gio.Subprocess.new([
    curl, '--disable', '--globoff', '--proto', '=https', '--connect-timeout', '10',
    '--max-time', String(seconds), '--speed-time', '30', '--speed-limit', '1024',
    '--max-filesize', String(MAX_UPLOAD_RESPONSE), '--write-out', '\n%{http_code}',
    onProgress ? '--progress-bar' : '--silent', ...form, '--url', url,
  ], flags);
  // Cancelling a Gio wait or read alone does not terminate the subprocess.
  const cancelId = cancellable.connect(() => process.force_exit());
  let active = true;
  try {
    const [response] = await Promise.all([
      readUploadResponse(process.get_stdout_pipe(), cancellable),
      onProgress ? readUploadProgress(process.get_stderr_pipe(), cancellable, percent => {
        if (active)
          onProgress(percent);
      }) : null,
      new Promise((resolve, reject) => {
        process.wait_async(cancellable, (source, result) => {
          try {
            source.wait_finish(result);
            if (!source.get_if_exited())
              throw new Error('Upload subprocess stopped');
            const status = source.get_exit_status();
            if (status === 26) // CURLE_READ_ERROR: curl could not open or read the form file.
              throw new UploadFileError(_('Could not read the selected file.'));
            if (status !== 0)
              throw new Error(`Upload subprocess failed (${status})`);
            resolve();
          } catch (error) {
            reject(error);
          }
        });
      }),
    ]);
    if (!/\n2\d\d$/.test(response))
      throw new Error('Unexpected upload HTTP status');
    return response.slice(0, -4);
  } catch (error) {
    process.force_exit();
    throw error;
  } finally {
    active = false;
    if (cancelId)
      cancellable.disconnect(cancelId);
  }
}

function curlFormFile(field, path, name) {
  // curl parses these independently of argv quoting. Quote both values for its form parser.
  const quote = value => `"${value.replace(/[\\"]/g, '\\$&')}"`;
  return ['--form', `${field}=@${quote(path)};filename=${quote(name)}`];
}

function checkedShareUrl(value, host, pathPattern = SHARE_FILE_PATH) {
  if (typeof value !== 'string' || value.length > 2048 || /[\s\\\u0000-\u001f\u007f]/u.test(value))
    throw new Error('Invalid share URL');
  const uri = GLib.Uri.parse(value, GLib.UriFlags.ENCODED);
  if (uri.get_scheme() !== 'https' || uri.get_host() !== host || uri.get_userinfo() !== null ||
      uri.get_port() !== -1 || uri.get_query() !== null || uri.get_fragment() !== null ||
      !pathPattern.test(uri.get_path()))
    throw new Error('Unexpected share URL');
  return uri.to_string();
}

function uploadDelay(milliseconds, cancellable) {
  return new Promise(resolve => {
    const timerId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, milliseconds, () => {
      if (cancelId)
        cancellable.disconnect(cancelId);
      resolve();
      return GLib.SOURCE_REMOVE;
    });
    const cancelId = cancellable.connect(() => {
      GLib.Source.remove(timerId);
      resolve();
    });
  });
}

async function uploadFrisk({request, post, progress, size, cancellable}) {
  let reply = JSON.parse(await post('https://frisk.page/api/files/upload', 'file', [
    '--header', 'Origin: https://frisk.page',
  ]));
  if (reply.job_id) {
    const jobId = reply.job_id;
    if (typeof jobId !== 'string' || !/^[a-z0-9_-]{1,128}$/i.test(jobId))
      throw new Error('Invalid Frisk upload job');
    const job = `https://frisk.page/api/files/upload-jobs/${jobId}`;
    const deadline = GLib.get_monotonic_time() + (120 + size / (4 * 1024 * 1024)) * GLib.USEC_PER_SEC;
    while (true) {
      if (reply.job_id !== jobId)
        throw new Error('Unexpected Frisk upload job');
      if (reply.status === 'completed')
        return reply.upload?.file_url;
      if (!['queued', 'pending', 'processing', 'compressing'].includes(reply.status))
        throw new Error('Frisk processing failed');
      progress(reply.progress, true);
      const remaining = deadline - GLib.get_monotonic_time();
      if (remaining <= GLib.USEC_PER_SEC)
        throw new Error('Frisk processing timed out');
      await uploadDelay(1000, cancellable);
      const seconds = Math.min(10, Math.max(0.001, (deadline - GLib.get_monotonic_time()) / GLib.USEC_PER_SEC));
      reply = JSON.parse(await request(job, {seconds}));
    }
  }
  return reply.file_url;
}

async function uploadGofile({request, post}) {
  const discovery = JSON.parse(await request('https://api.gofile.io/servers', {seconds: 10}));
  const server = discovery.status === 'ok' && Array.isArray(discovery.data?.servers) &&
    discovery.data.servers.find(server => typeof server?.name === 'string' &&
      server.name.length <= 63 && /^store(?:\d+|-[a-z0-9-]+)$/.test(server.name));
  if (!server)
    throw new Error('No Gofile upload server was returned');
  const reply = JSON.parse(await post(`https://${server.name}.gofile.io/uploadfile`));
  if (reply.status !== 'ok')
    throw new Error('Gofile upload failed');
  return reply.data?.downloadPage;
}

async function copyUploadChunk(input, output, length, cancellable) {
  let remaining = length;
  while (remaining) {
    let bytes;
    try {
      bytes = await readStreamBytes(input, Math.min(remaining, 256 * 1024), cancellable);
    } catch (_error) {
      throw new UploadFileError(_('Could not read the selected file.'));
    }
    if (!bytes.get_size())
      throw new UploadFileError(_('The selected file changed during the upload. Choose it again to retry.'));
    await new Promise((resolve, reject) => {
      output.write_bytes_async(bytes, GLib.PRIORITY_DEFAULT, cancellable, (stream, result) => {
        try {
          if (stream.write_bytes_finish(result) !== bytes.get_size())
            throw new Error('Could not write upload chunk');
          resolve();
        } catch (_error) {
          reject(new UploadFileError(_('Could not write a temporary upload chunk.')));
        }
      });
    });
    remaining -= bytes.get_size();
  }
}

async function uploadChunks({file, path, name, size, cancellable, request, progress, checkFile}, protocol) {
  const total = Math.max(1, Math.ceil(size / protocol.chunkBytes));
  const uploadId = GLib.uuid_string_random().replaceAll('-', '');
  let input;
  if (total > 1) {
    try {
      input = file.read(cancellable);
    } catch (_error) {
      throw new UploadFileError(_('Could not read the selected file.'));
    }
  }
  try {
    for (let index = 0; index < total; index++) {
      const offset = index * protocol.chunkBytes;
      const length = Math.min(size - offset, protocol.chunkBytes);
      let chunk;
      let chunkPath = path;
      try {
        if (input) {
          let io;
          try {
            [chunk, io] = Gio.File.new_tmp('clipqr-upload-XXXXXX');
          } catch (_error) {
            throw new UploadFileError(_('Could not create a temporary upload chunk.'));
          }
          try {
            await copyUploadChunk(input, io.get_output_stream(), length, cancellable);
          } finally {
            try {
              io.close(null);
            } catch (_error) {
              throw new UploadFileError(_('Could not write a temporary upload chunk.'));
            }
          }
          chunkPath = chunk.get_path();
        }
        const form = [
          ...curlFormFile('file', chunkPath, name), '--header', 'Accept: application/json',
          '--form-string', `upload_id=${uploadId}`, '--form-string', `chunk_index=${index}`,
          '--form-string', `total_chunks=${total}`, ...protocol.fields(name),
        ];
        await checkFile();
        const reply = JSON.parse(await request(protocol.url, {
          form,
          seconds: uploadTimeout(length),
          onProgress: percent => progress(size ? (offset + length * percent / 100) / size * 100 : percent),
        }));
        if (index === total - 1)
          return protocol.resultUrl(reply);
        if (!protocol.receivedChunk(reply))
          throw new Error('Host rejected the upload chunk');
      } finally {
        try {
          chunk?.delete(null);
        } catch (_error) {
          console.debug('ClipQR: could not remove temporary upload chunk');
        }
      }
    }
  } finally {
    input?.close(null);
  }
}

function tmpfilesLandingUrl(value) {
  if (typeof value !== 'string')
    throw new Error('Invalid Tmpfiles URL');
  const match = /^https?:\/\/tmpfiles\.org\/(?:dl\/)?([a-zA-Z0-9_-]{1,128})\/(.+)$/u.exec(value);
  if (!match)
    throw new Error('Unexpected Tmpfiles URL');
  // Older API responses can use HTTP. Use HTTPS and the stable landing page rather than /dl/.
  const name = match[2].replace(/%[0-9a-f]{2}|[^%]+|%/gi, part =>
    /^%[0-9a-f]{2}$/i.test(part) ? part : encodeFilename(part));
  const decoded = decodeURIComponent(name);
  if (decoded === '.' || decoded === '..' || /[\/\\\u0000-\u001f\u007f]/.test(decoded))
    throw new Error('Unexpected Tmpfiles filename');
  return `https://tmpfiles.org/${match[1]}/${name}`;
}

function formattedUploadUrl(reply) {
  if (reply.success === true && reply.results?.length === 1 && reply.results[0]?.success === true)
    return reply.results[0].url;
  return null;
}

const QUAX_EXTENSIONS = [
  '.jpg', '.jpeg', '.png', '.gif', '.webp', '.avif', '.svg',
  '.mp4', '.mov', '.wmv', '.mpeg', '.mpg', '.webm',
  '.zip', '.rar', '.7z', '.tar', '.gz', '.tar.gz', '.tar.bz2', '.pdf', '.txt',
];

const ONLINE_PROVIDERS = [
  {
    name: 'Frisk', maxBytes: MAX_ONLINE_BYTES, host: 'frisk.page', path: /^\/f\/[a-z0-9_-]{1,128}$/i,
    retention: () => _('First download within 24 hours; then kept for at least 14 days.'),
    upload: uploadFrisk,
  },
  {
    name: 'Gofile', maxBytes: 1_000_000_000, host: 'gofile.io', path: /^\/d\/[a-z0-9_-]{1,128}$/i,
    retention: () => _('Kept for 10 days of inactivity on Gofile.'),
    upload: uploadGofile,
  },
  {
    name: 'Catbox', maxBytes: 200_000_000, host: 'files.catbox.moe',
    path: /^\/[a-z0-9]{6}(?:\.[a-z0-9_-]{1,32})?$/i,
    accepts: (size, filename) => !/\.(?:exe|scr|cpl|doc[^.]*|jar)$/.test(filename) &&
      (!filename.endsWith('.gif') || size <= 20_000_000),
    retention: () => _('Kept for two years of inactivity on Catbox.'),
    upload: async ({post}) =>
      (await post('https://catbox.moe/user/api.php', 'fileToUpload', ['--form-string', 'reqtype=fileupload'])).trim(),
  },
  {
    name: 'qu.ax', maxBytes: 256_000_000, host: 'qu.ax',
    accepts: (size, filename) => size > 0 && QUAX_EXTENSIONS.some(extension => filename.endsWith(extension)),
    retention: () => _('Kept for 30 days on qu.ax.'),
    upload: async ({post}) => {
      const reply = JSON.parse(await post('https://qu.ax/upload', 'files[]', ['--form-string', 'expiry=30']));
      return reply.success === true && reply.files?.length === 1 ? reply.files[0]?.url : null;
    },
  },
  {
    name: 'CYX', maxBytes: 125 * 1024 * 1024, host: 'share.cyx.su',
    upload: context => uploadChunks(context, {
      chunkBytes: CYX_CHUNK_BYTES,
      url: 'https://share.cyx.su/',
      fields: name => ['--form-string', `original_name=${name}`],
      receivedChunk: reply => reply.status === 'chunk_ok',
      resultUrl: reply => reply.status === 'success' ? reply.url : null,
    }),
  },
  {
    name: 'Tmpfiles', maxBytes: 100_000_000, host: 'tmpfiles.org', path: /^\/[a-z0-9_-]{1,128}\/[^/]+$/i,
    retention: () => _('Expires after 24 hours.'),
    upload: async ({post}) => {
      const reply = JSON.parse(await post('https://tmpfiles.org/api/v1/upload', 'file', ['--form-string', 'expire=86400']));
      return tmpfilesLandingUrl(reply.status === 'success' ? reply.data?.url : null);
    },
  },
  {
    name: 'Stow', maxBytes: 110 * 1024 * 1024, host: 'stow.im',
    upload: context => uploadChunks(context, {
      chunkBytes: STOW_CHUNK_BYTES,
      url: 'https://stow.im/',
      fields: name => [
        '--form-string', `filename=${name}`, '--form-string', 'chunked=true',
        '--form-string', 'keep_filename=false', '--form-string', 'formatted=true',
      ],
      receivedChunk: reply => reply.chunk_received === true,
      resultUrl: formattedUploadUrl,
    }),
  },
  {
    name: '616169.xyz', maxBytes: 50_000_000, host: '616169.xyz',
    upload: async ({post}) =>
      formattedUploadUrl(JSON.parse(await post('https://616169.xyz/', 'file', ['--form-string', 'formatted=true']))),
  },
];

async function uploadOnline(file, path, info, curl, cancellable, updateStatus) {
  const size = info.get_size();
  const name = (file.get_basename() || 'download').replace(/[\u0000-\u001f\u007f]/g, '_');
  const lowerName = name.toLowerCase();
  const request = (url, options) => curlRequest(curl, url, cancellable, options);
  const checkFile = () => checkUploadFile(file, info, cancellable);
  const showProgress = message => updateStatus(size > 1_000_000_000
    ? `${message}\n${_('Only Frisk supports files over 1 GB.')}`
    : message);
  const attempted = [];
  for (const provider of ONLINE_PROVIDERS) {
    throwIfCancelled(cancellable);
    if (size > provider.maxBytes || provider.accepts?.(size, lowerName) === false)
      continue;
    await checkFile();
    attempted.push(provider.name);
    const progress = (percent, processing = false) => {
      if (processing) {
        const value = Number.isFinite(percent) ? Math.max(0, Math.min(100, Math.floor(percent))) : 0;
        showProgress(_('Processing on %s… %d%%').format(provider.name, value));
      } else if (percent >= 100) {
        showProgress(_('Waiting for %s…').format(provider.name));
      } else {
        showProgress(_('Uploading to %s… %d%%').format(provider.name, Math.floor(percent)));
      }
    };
    const post = async (url, field = 'file', fields = []) => {
      await checkFile();
      return request(url, {
        form: [...curlFormFile(field, path, name), ...fields],
        seconds: uploadTimeout(size),
        onProgress: progress,
      });
    };
    showProgress(_('Uploading to %s…').format(provider.name));
    try {
      const url = await provider.upload({request, post, progress, cancellable, file, path, name, size, checkFile});
      await checkFile();
      return {
        url: checkedShareUrl(url, provider.host, provider.path),
        status: _('%s — %s').format(provider.name, provider.retention?.() ?? _('The host does not publish a fixed expiry.')),
      };
    } catch (error) {
      if (error instanceof UploadFileError)
        throw error;
      throwIfCancelled(cancellable);
      await checkFile();
      // Never expose a provider response or a local path in the status area.
    }
  }
  throwIfCancelled(cancellable);
  throw new Error(_('Online sharing failed. Tried: %s.').format(attempted.join(', ')));
}

const NMCLI = '/usr/bin/nmcli';

function stripOneTrailingNewline(text) {
  if (text.endsWith('\n'))
    return text.slice(0, -1);
  return text;
}

function runNmcli(args) {
  return new Promise((resolve, reject) => {
    let proc;
    try {
      proc = Gio.Subprocess.new(
        [NMCLI, '--escape', 'no', ...args],
        Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE,
      );
    } catch (error) {
      reject(error);
      return;
    }

    proc.communicate_utf8_async(null, null, (subprocess, result) => {
      try {
        const [, stdout] = subprocess.communicate_utf8_finish(result);
        if (!subprocess.get_successful()) {
          resolve(null);
          return;
        }
        resolve(stdout ?? '');
      } catch (error) {
        reject(error);
      }
    });
  });
}

function escapeWifiQrValue(value) {
  return String(value).replace(/[\\;,:\"]/g, '\\$&');
}

function formatWifiQrValue(value) {
  if (/^[0-9A-Fa-f]+$/.test(value))
    return `"${value}"`;
  return escapeWifiQrValue(value);
}

function wifiQrType(keyMgmt) {
  const value = String(keyMgmt ?? '').trim().toLowerCase();
  if (!value || value === 'none' || value === 'owe')
    return 'nopass';
  if (value === 'wep' || value.includes('wep'))
    return 'WEP';
  if (value.includes('psk') || value.includes('sae'))
    return 'WPA';
  return null;
}

async function nmcliGet(uuid, field, secrets) {
  const args = [];
  if (secrets)
    args.push('--show-secrets');
  args.push('-g', field, 'connection', 'show', uuid);
  const stdout = await runNmcli(args);
  if (stdout === null)
    return null;
  return stripOneTrailingNewline(stdout);
}

async function currentWifiQr() {
  if (!GLib.file_test(NMCLI, GLib.FileTest.IS_EXECUTABLE))
    throw new Error(_('Could not read the current Wi-Fi connection.'));

  const active = await runNmcli(['-t', '-f', 'UUID,TYPE', 'connection', 'show', '--active']);
  if (active === null)
    throw new Error(_('Could not read the current Wi-Fi connection.'));

  let uuid = null;
  for (const line of active.split('\n')) {
    if (!line)
      continue;
    const split = line.lastIndexOf(':');
    if (split < 0)
      continue;
    if (line.slice(split + 1) === '802-11-wireless') {
      uuid = line.slice(0, split);
      break;
    }
  }

  if (!uuid)
    throw new Error(_('This device is not connected to Wi-Fi.'));

  const ssid = await nmcliGet(uuid, '802-11-wireless.ssid', false);
  if (!ssid)
    throw new Error(_('This device is not connected to Wi-Fi.'));

  const keyMgmt = await nmcliGet(uuid, '802-11-wireless-security.key-mgmt', false);
  const type = wifiQrType(keyMgmt);
  if (!type)
    throw new Error(_('The Wi-Fi password could not be read.'));

  const hidden = await nmcliGet(uuid, '802-11-wireless.hidden', false);
  const hiddenField = hidden === 'yes' ? 'H:true;' : '';

  if (type === 'nopass')
    return {ssid, payload: `WIFI:T:nopass;S:${formatWifiQrValue(ssid)};${hiddenField};`};

  const secretField = type === 'WEP'
    ? '802-11-wireless-security.wep-key0'
    : '802-11-wireless-security.psk';
  const password = await nmcliGet(uuid, secretField, true);
  if (!password)
    throw new Error(_('The Wi-Fi password could not be read.'));

  return {
    ssid,
    payload: `WIFI:T:${type};S:${formatWifiQrValue(ssid)};P:${formatWifiQrValue(password)};${hiddenField};`,
  };
}

function clipboardBytesToText(bytes) {
  if (!bytes)
    return '';
  if (typeof bytes.get_dataAsString === 'function') {
    try {
      return bytes.get_dataAsString() ?? '';
    } catch (_error) {
      // Fall through to raw bytes.
    }
  }
  const data = typeof bytes.toArray === 'function' ? bytes.toArray() : bytes;
  return new TextDecoder().decode(data);
}

function parseClipboardFileUris(mime, text) {
  const lines = String(text ?? '')
    .split(/\r?\n/)
    .map(line => line.trim())
    .filter(line => line && !line.startsWith('#'));
  if (!lines.length)
    return [];

  let uris = lines;
  if (mime === 'x-special/gnome-copied-files' && (lines[0] === 'copy' || lines[0] === 'cut'))
    uris = lines.slice(1);

  return uris.filter(uri => uri.startsWith('file:'));
}

function readClipboardContent(mime, timeouts) {
  return new Promise(resolve => {
    let settled = false;
    let timeoutId = 0;
    const finish = text => {
      if (settled)
        return;
      settled = true;
      if (timeoutId) {
        GLib.Source.remove(timeoutId);
        timeouts?.delete(timeoutId);
        timeoutId = 0;
      }
      resolve(text ?? '');
    };

    try {
      St.Clipboard.get_default().get_content(
        St.ClipboardType.CLIPBOARD,
        mime,
        (_clipboard, bytes) => {
          // The GBytes argument is only valid for the duration of this
          // callback. Copy it to a JS string before resolving the promise.
          let text = '';
          if (bytes) {
            try {
              text = clipboardBytesToText(bytes);
            } catch (error) {
              console.debug('ClipQR: clipboard read failed:', error);
            }
          }
          finish(text);
        },
      );
    } catch (_error) {
      finish('');
      return;
    }

    if (!settled) {
      timeoutId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 400, () => {
        timeouts?.delete(timeoutId);
        timeoutId = 0;
        finish('');
        return GLib.SOURCE_REMOVE;
      });
      timeouts?.add(timeoutId);
    }
  });
}

async function readCopiedFileUris(timeouts) {
  const clipboard = St.Clipboard.get_default();
  let offered = [];
  try {
    offered = Array.from(clipboard.get_mimetypes(St.ClipboardType.CLIPBOARD) ?? []);
  } catch (_error) {
    offered = [];
  }

  const wanted = ['x-special/gnome-copied-files', 'text/uri-list']
    .filter(mime => offered.includes(mime));

  for (const mime of wanted) {
    const text = await readClipboardContent(mime, timeouts);
    const uris = parseClipboardFileUris(mime, text);
    if (uris.length)
      return uris;
  }

  return [];
}

function unpackPortalValue(value) {
  if (value && typeof value.deepUnpack === 'function')
    return value.deepUnpack();
  return value;
}

function pickFileWithPortal(online) {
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
        online ? _('Upload a file to a public file host') : _('Share a file'),
        {
          handle_token: GLib.Variant.new('s', token),
          modal: GLib.Variant.new('b', true),
          multiple: GLib.Variant.new('b', false),
          accept_label: GLib.Variant.new('s', online ? _('Upload') : _('Share')),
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
          if (!settled && returnedPath && returnedPath !== predictedPath)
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
      this._tempWriteCancellable = null;
      this._clipboardTimeouts = new Set();
      this._nativeQr = null;
      this._pickingFile = false;
      this._pickerAutoClose = false;
      this._share = null;
      this._online = null;
      this._viewGeneration = 0;
      this._qrRevision = 0;
      this._destroyed = false;
      this._wifiBusy = false;
      this._wifi = null;
      this._wifiFailed = '';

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

      this._onlineItem = new PopupMenu.PopupMenuItem(_('Share over the internet…'));
      this._onlineItem.connect('activate', () => {
        this._onShareFile(true);
      });
      this.menu.addMenuItem(this._onlineItem);

      this._wifiItem = new PopupMenu.PopupMenuItem(_('Share Wi-Fi'));
      this._wifiItem.connect('activate', () => {
        this._onShareWifi();
      });
      this.menu.addMenuItem(this._wifiItem);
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
      this._tempWriteCancellable?.cancel();
      this._tempWriteCancellable = null;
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
      this._qrRevision++;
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
      const revision = ++this._qrRevision;
      this._probeShellQrCode().then(ShellQrCode => {
        if (this._destroyed || !this.menu.isOpen || revision !== this._qrRevision)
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

    _showWifiView() {
      if (!this._wifi)
        return;

      this._resetViews();
      this._clearTempFile();
      this._setStatus(this._wifi.ssid);
      this._showQrText(this._wifi.payload);
    }

    _showWifiError(message) {
      this._wifi = null;
      this._wifiFailed = message;
      if (!this.menu.isOpen)
        this.menu.open();
      else {
        this._resetViews();
        this._setStatus(message);
      }
    }

    _onMenuOpenChanged(open) {
      if (!open) {
        this._stopOnlineShare();
        this._qrRevision++;
        if (this._pickingFile && this._pickerAutoClose) {
          this._pickerAutoClose = false;
          return;
        }
        if (this._wifiBusy)
          return;

        this._pickingFile = false;
        this._viewGeneration++;
        this._stopShare();
        this._wifi = null;
        this._wifiFailed = '';
        this._clearTempFile();
        this._clearNativeQr();
        return;
      }

      if (this._share) {
        this._showShareView();
        return;
      }

      if (this._online || this._pickingFile)
        return;

      if (this._wifi) {
        this._showWifiView();
        return;
      }

      if (this._wifiFailed) {
        this._resetViews();
        this._setStatus(this._wifiFailed);
        return;
      }

      if (this._wifiBusy)
        return;

      this._resetViews();
      this._clearTempFile();
      this._showClipboardQr();
    }

    async _showClipboardQr() {
      const generation = this._viewGeneration;
      const current = () => !this._destroyed && this.menu.isOpen &&
        generation === this._viewGeneration && !this._share && !this._online &&
        !this._pickingFile && !this._wifi && !this._wifiBusy && !this._wifiFailed;
      const uris = await readCopiedFileUris(this._clipboardTimeouts);
      if (!current())
        return;

      if (uris.length === 1) {
        await this._startShare(Gio.File.new_for_uri(uris[0]));
        return;
      }

      if (uris.length > 1) {
        this._resetViews();
        this._setStatus(_('Copy a single file to make a QR code.'));
        return;
      }

      St.Clipboard.get_default().get_text(St.ClipboardType.CLIPBOARD, (_clipboard, text) => {
        if (!current())
          return;

        const trimmed = text?.trim() ?? '';
        if (trimmed.startsWith('file:') && !trimmed.includes('\n')) {
          this._startShare(Gio.File.new_for_uri(trimmed));
          return;
        }

        if (!text) {
          this._emptyItem.visible = true;
          return;
        }

        this._showQrText(text);
      });
    }

    _onShareWifi() {
      if (this._wifiBusy)
        return;

      const generation = ++this._viewGeneration;
      this._pickingFile = false;
      this._stopOnlineShare();
      this._resetViews();
      this._clearTempFile();
      this._wifiBusy = true;
      this._wifi = null;
      this._wifiFailed = '';
      this._stopShare();
      currentWifiQr()
        .then(wifi => {
          if (this._destroyed || generation !== this._viewGeneration)
            return;
          this._wifiBusy = false;
          this._wifi = wifi;
          if (!this.menu.isOpen)
            this.menu.open();
          else
            this._showWifiView();
        })
        .catch(error => {
          if (this._destroyed || generation !== this._viewGeneration)
            return;
          this._wifiBusy = false;
          const message = error?.message || _('The Wi-Fi password could not be read.');
          console.debug('ClipQR: Wi-Fi share failed');
          this._showWifiError(message);
        });
    }

    _onShareFile(online = false) {
      if (this._pickingFile)
        return;

      const generation = ++this._viewGeneration;
      this._stopOnlineShare();
      this._resetViews();
      this._clearTempFile();
      this._wifiBusy = false;
      this._wifi = null;
      this._wifiFailed = '';
      this._pickingFile = true;
      this._pickerAutoClose = this.menu.isOpen;
      pickFileWithPortal(online)
        .then(file => {
          if (this._destroyed || generation !== this._viewGeneration)
            return;
          this._pickingFile = false;
          this._pickerAutoClose = false;
          if (!file) {
            if (!this.menu.isOpen)
              this.menu.open();
            else
              this._onMenuOpenChanged(true);
            return;
          }
          return online ? this._startOnlineShare(file) : this._startShare(file);
        })
        .catch(error => {
          if (this._destroyed || generation !== this._viewGeneration)
            return;
          this._pickingFile = false;
          this._pickerAutoClose = false;
          this._showFileError(_('Could not open the file chooser.'));
        });
    }

    _showFileError(message) {
      if (!this.menu.isOpen)
        this.menu.open();
      this._viewGeneration++;
      this._resetViews();
      this._setStatus(message);
    }

    _stopOnlineShare() {
      const online = this._online;
      this._online = null;
      online?.cancellable.cancel();
    }

    async _startOnlineShare(file) {
      this._stopShare();
      const cancellable = new Gio.Cancellable();
      const online = {cancellable};
      this._online = online;
      const current = () => !this._destroyed && this.menu.isOpen && this._online === online;
      const updateStatus = text => {
        if (current())
          this._setStatus(text);
      };
      if (!this.menu.isOpen)
        this.menu.open();
      this._resetViews();
      this._clearTempFile();
      updateStatus(_('Preparing online share…'));

      const path = file.get_path();
      if (!path) {
        updateStatus(_('Choose a local file to share over the internet.'));
        return;
      }
      const curl = GLib.find_program_in_path('curl');
      if (!curl) {
        updateStatus(_('Could not find curl. Install curl to share over the internet.'));
        return;
      }
      let info;
      try {
        info = await queryUploadInfo(file, cancellable);
      } catch (_error) {
        updateStatus(_('Could not read the selected file.'));
        return;
      }
      if (!current())
        return;
      if (info.get_file_type() !== Gio.FileType.REGULAR) {
        updateStatus(_('Choose a regular file to share.'));
        return;
      }
      const size = info.get_size();
      if (size > MAX_ONLINE_BYTES) {
        updateStatus(_('That file is too large to share over the internet (2 GB limit).'));
        return;
      }

      try {
        const {url, status} = await uploadOnline(file, path, info, curl, cancellable, updateStatus);
        if (!current())
          return;
        const filename = info.get_display_name() || _('File');
        this._setStatus(`${filename}\n${status}`);
        this._setUrl(url);
        this._showQrText(url);
      } catch (error) {
        updateStatus(error.message);
      }
    }

    async _startShare(file) {
      if (this._wifiBusy || this._wifi || this._wifiFailed)
        return;

      const generation = this._viewGeneration;
      const current = () => !this._destroyed && generation === this._viewGeneration;

      this._stopShare();

      let info;
      try {
        info = await queryFileInfo(
          file,
          'standard::type,standard::size,standard::display-name,standard::content-type',
          null,
        );
      } catch (_error) {
        if (current())
          this._showFileError(_('Could not read the selected file.'));
        return;
      }
      if (!current())
        return;

      if (info.get_file_type() !== Gio.FileType.REGULAR) {
        this._showFileError(_('Choose a regular file to share.'));
        return;
      }

      const size = info.get_size();
      if (size > MAX_SHARE_BYTES) {
        this._showFileError(_('That file is too large to share (200 MB limit).'));
        return;
      }

      const ip = await getLanIPv4();
      if (!current())
        return;
      if (!ip) {
        this._showFileError(_('No local Wi-Fi or LAN IPv4 address was found.'));
        return;
      }

      const filename = info.get_display_name() || 'download';
      const contentType = info.get_content_type();
      let token;
      try {
        token = await shareToken();
      } catch (_error) {
        if (current())
          this._showFileError(_('Could not start the local file server.'));
        return;
      }
      if (!current())
        return;
      const requestPath = `/${token}`;

      const server = new Soup.Server();
      server.add_handler('/', (_server, msg, path) => {
        this._handleShareRequest(msg, path);
      });

      try {
        const inet = Gio.InetAddress.new_from_string(ip);
        const addr = Gio.InetSocketAddress.new(inet, 0);
        server.listen(addr, 0);
      } catch (_error) {
        try {
          server.disconnect();
        } catch (_e) {
          // ignore
        }
        this._showFileError(_('Could not start the local file server.'));
        return;
      }

      const uris = server.get_uris();
      const port = uris[0]?.get_port();
      for (const uri of uris)
        uri.unref?.();

      if (!port) {
        server.disconnect();
        this._showFileError(_('Could not start the local file server.'));
        return;
      }

      const url = `http://${ip}:${port}${requestPath}`;
      this._share = {
        server,
        file,
        filename,
        contentType,
        size,
        requestPath,
        url,
      };

      if (!this.menu.isOpen)
        this.menu.open();
      else
        this._showShareView();
    }

    _handleShareRequest(msg, path) {
      const share = this._share;
      const requestPath = String(path ?? '').split('?', 1)[0];
      if (!share || requestPath !== share.requestPath) {
        msg.set_status(Soup.Status.NOT_FOUND, null);
        return;
      }

      const method = msg.get_method();
      if (method !== 'GET' && method !== 'HEAD') {
        msg.get_response_headers().append('Allow', 'GET, HEAD');
        msg.set_status(Soup.Status.METHOD_NOT_ALLOWED, null);
        return;
      }

      const headers = msg.get_response_headers();
      headers.set_content_type(shareMimeType(share.contentType), null);
      headers.append('Content-Disposition', shareContentDisposition(share.filename));
      headers.append('X-Content-Type-Options', 'nosniff');
      headers.append('Cache-Control', 'no-store');
      headers.set_content_length(share.size);

      if (method === 'HEAD') {
        msg.set_status(Soup.Status.OK, null);
        return;
      }

      msg.pause();
      try {
        share.file.load_bytes_async(null, (source, result) => {
          try {
            const [bytes] = source.load_bytes_finish(result);
            msg.get_response_body().append_bytes(bytes);
            msg.set_status(Soup.Status.OK, null);
          } catch (_error) {
            msg.set_status(Soup.Status.INTERNAL_SERVER_ERROR, null);
          }
          msg.unpause();
        });
      } catch (_error) {
        msg.set_status(Soup.Status.INTERNAL_SERVER_ERROR, null);
        msg.unpause();
      }
    }

    _showNativeQr(text, ShellQrCode) {
      // Keep input within the native ECC L capacity so oversized clipboard
      // text does not make GNOME Shell log it and show an empty QR box when
      // asynchronous generation fails.
      if (new TextEncoder().encode(text).length > NATIVE_QR_MAX_BYTES) {
        this._tooBigItem.visible = true;
        return;
      }

      try {
        this._nativeQr = new ShellQrCode({
          width: QR_SIZE,
          height: QR_SIZE,
        });
        // Set after construct so notify::text runs _update().
        this._nativeQr.text = text;

        this._qrHost.add_child(this._nativeQr);
        this._qrHost.visible = true;
      } catch (_error) {
        this._clearNativeQr();
        this._showVendorQr(text);
      }
    }

    async _showVendorQr(text) {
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
      } catch (_error) {
        this._tooBigItem.visible = true;
        return;
      }

      // new_tmp creates a private 0600 file and opens it for writing.
      // Close that stream, then overwrite in place without
      // REPLACE_DESTINATION, which would recreate the file as 0644.
      const [file, stream] = Gio.File.new_tmp('clipqrXXXXXX');
      stream.close(null);
      this._tempFile = file;
      const cancellable = new Gio.Cancellable();
      this._tempWriteCancellable = cancellable;
      const revision = this._qrRevision;

      try {
        await new Promise((resolve, reject) => {
          file.replace_contents_async(
            new TextEncoder().encode(qrCode.svg()),
            null,
            false,
            Gio.FileCreateFlags.NONE,
            cancellable,
            (source, result) => {
              try {
                source.replace_contents_finish(result);
                resolve();
              } catch (error) {
                reject(error);
              }
            },
          );
        });
      } catch (_error) {
        const cancelled = cancellable.is_cancelled();
        if (this._tempFile === file)
          this._clearTempFile();
        if (!cancelled && !this._destroyed && revision === this._qrRevision)
          this._tooBigItem.visible = true;
        return;
      } finally {
        if (this._tempWriteCancellable === cancellable)
          this._tempWriteCancellable = null;
      }

      if (this._destroyed || revision !== this._qrRevision || this._tempFile !== file)
        return;

      this._qrHost.set_style(`
        background-image: url(${file.get_uri()});
        background-size: cover;
        width: ${QR_SIZE}px;
        height: ${QR_SIZE}px;
      `);
      this._qrHost.visible = true;
    }

    destroy() {
      this._destroyed = true;
      this._viewGeneration++;
      if (this._openStateId) {
        this.menu.disconnect(this._openStateId);
        this._openStateId = 0;
      }
      this._stopShare();
      this._stopOnlineShare();
      for (const id of this._clipboardTimeouts)
        GLib.Source.remove(id);
      this._clipboardTimeouts.clear();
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
