// Run with: node --experimental-vm-modules --test tests/test_gnome_online.mjs
// Exercises extension.js with GNOME APIs replaced at the module boundary.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const source = await readFile(new URL('../extension.js', import.meta.url), 'utf8');
const shell = 'resource:///org/gnome/shell';

async function loadExtension({clipboard, exports = ['Indicator'], mocks = {}} = {}) {
  const modules = {
    'gi://GObject': {default: {registerClass: klass => klass}},
    'gi://Gio': {default: {File: {new_for_uri: uri => ({uri})}}},
    'gi://GLib': {default: {timeout_add: () => {}}},
    'gi://St': {default: {
      ClipboardType: {CLIPBOARD: 1},
      Clipboard: {get_default: () => clipboard},
    }},
    'gi://Soup?version=3.0': {default: {}},
    [`${shell}/extensions/extension.js`]: {Extension: class {}, gettext: text => text},
    [`${shell}/misc/config.js`]: {},
    [`${shell}/ui/main.js`]: {},
    [`${shell}/ui/panelMenu.js`]: {Button: class { destroy() {} }},
    [`${shell}/ui/popupMenu.js`]: {},
    './vendor/qrcode.js': {default: {}},
    ...mocks,
  };
  const context = vm.createContext({console, TextDecoder, TextEncoder});
  // GNOME Shell adds String.format for localized status strings.
  vm.runInContext(`String.prototype.format = function (...values) {
    return this.replace(/%%|%[sd]/g, token => token === '%%' ? '%' : values.shift());
  };`, context);
  const extension = new vm.SourceTextModule(
    `${source}\nexport {${exports.join(', ')}};`,
    {context, identifier: 'extension.js'},
  );
  const link = async specifier => {
    assert.ok(Object.hasOwn(modules, specifier), `Unexpected import ${specifier}`);
    const bindings = Object.entries(modules[specifier]);
    return new vm.SyntheticModule(
      bindings.map(([name]) => name),
      function () {
        for (const [name, value] of bindings)
          this.setExport(name, value);
      },
      {context, identifier: specifier},
    );
  };
  await extension.link(link);
  await extension.evaluate();
  return extension.namespace;
}

test('opening the clipboard view sends a copied file to LAN sharing', async () => {
  const mime = 'x-special/gnome-copied-files';
  const uri = 'file:///tmp/copy%20sample.bin';
  const clipboard = {
    get_mimetypes: () => [mime],
    get_content: (_type, requestedMime, callback) => {
      assert.equal(requestedMime, mime);
      callback(clipboard, new TextEncoder().encode(`copy\n${uri}\n`));
    },
  };
  const {Indicator} = await loadExtension({clipboard});
  const indicator = new Indicator();
  indicator.menu = {isOpen: true};
  const shares = [];
  indicator._startShare = (...args) => shares.push(args);

  await indicator._showClipboardQr();

  assert.equal(shares.length, 1);
  assert.equal(shares[0][0].uri, uri);
  assert.ok(!shares[0][1], 'opening the clipboard must not opt in to an online upload');
});

test('destroy removes pending clipboard timeouts', async () => {
  const removed = [];
  const clipboard = {
    get_mimetypes: () => ['x-special/gnome-copied-files'],
    get_content: () => {},
  };
  const {Indicator} = await loadExtension({
    clipboard,
    mocks: {
      'gi://GLib': {default: {
        timeout_add: () => 42,
        Source: {remove: id => removed.push(id)},
      }},
    },
  });
  const indicator = new Indicator();
  indicator.menu = {isOpen: true};
  indicator._viewGeneration = 0;
  indicator._clipboardTimeouts = new Set();
  indicator._showClipboardQr();
  assert.deepEqual([...indicator._clipboardTimeouts], [42]);
  indicator.destroy();
  assert.deepEqual(removed, [42]);
  assert.equal(indicator._clipboardTimeouts.size, 0);
});

test('GNOME only starts an online share after accepting its upload chooser', async () => {
  let respond;
  const choices = [];
  const uri = 'file:///tmp/picked.txt';
  class Variant {
    constructor(_type, value) {
      this.value = value;
    }

    static new(type, value) {
      return new Variant(type, value);
    }
  }
  const {Indicator} = await loadExtension({
    mocks: {
      'gi://Gio': {default: {
        File: {new_for_uri: value => ({uri: value})},
        DBusSignalFlags: {NONE: 0},
        DBusCallFlags: {NONE: 0},
        DBus: {session: {
          get_unique_name: () => ':1.23',
          signal_subscribe(...args) {
            respond = args.at(-1);
            return 1;
          },
          signal_unsubscribe() {},
          call(...args) {
            assert.equal(args[3], 'OpenFile');
            const [, title, options] = args[4].value;
            choices.push([title, options.accept_label.value]);
          },
        }},
      }},
      'gi://GLib': {default: {
        uuid_string_random: () => 'fixture-token',
        Variant,
        VariantType: {new: value => value},
      }},
    },
  });
  const indicator = new Indicator();
  indicator.menu = {isOpen: true};
  indicator._viewGeneration = 0;
  indicator._qrRevision = 0;
  indicator._resetViews = () => {};
  indicator._showClipboardQr = () => {};
  const shares = [];
  indicator._startShare = file => shares.push(['LAN', file.uri]);
  indicator._startOnlineShare = file => shares.push(['online', file.uri]);

  for (const [online, response] of [[false, 0], [true, 1], [true, 0]]) {
    indicator._onShareFile(online);
    const earlierShares = shares.length;
    await new Promise(setImmediate);
    assert.equal(shares.length, earlierShares, 'opening the chooser cannot start an upload');
    respond(null, null, null, null, null, {deepUnpack: () => [response, {uris: [uri]}]});
    await new Promise(setImmediate);
  }

  assert.deepEqual(choices, [
    ['Share a file', 'Share'],
    ['Upload a file to a public file host', 'Upload'],
    ['Upload a file to a public file host', 'Upload'],
  ]);
  assert.deepEqual(shares, [['LAN', uri], ['online', uri]]);
});

test('GNOME provider order, limits and file filters', async () => {
  const {ONLINE_PROVIDERS, CYX_CHUNK_BYTES} = await loadExtension({
    exports: ['ONLINE_PROVIDERS', 'CYX_CHUNK_BYTES'],
  });
  assert.deepEqual(Array.from(ONLINE_PROVIDERS, ({name, maxBytes}) => [name, maxBytes]), [
    ['Frisk', 2_000_000_000],
    ['Gofile', 1_000_000_000],
    ['Catbox', 200_000_000],
    ['qu.ax', 256_000_000],
    ['CYX', 125 * 1024 * 1024],
    ['Tmpfiles', 100_000_000],
    ['Stow', 110 * 1024 * 1024],
    ['616169.xyz', 50_000_000],
  ]);
  assert.equal(CYX_CHUNK_BYTES, 50 * 1024 * 1024);
  const quax = ONLINE_PROVIDERS.find(({name}) => name === 'qu.ax');
  const catbox = ONLINE_PROVIDERS.find(({name}) => name === 'Catbox');
  assert.equal(quax.accepts(1, 'archive.tar.gz'), true);
  assert.equal(quax.accepts(0, 'sample.txt'), false);
  assert.equal(quax.accepts(1, 'sample.bin'), false);
  assert.equal(catbox.accepts(20_000_000, 'sample.gif'), true);
  assert.equal(catbox.accepts(20_000_001, 'sample.gif'), false);
  assert.equal(catbox.accepts(1, 'sample.exe'), false);
  assert.equal(catbox.path.test('/abc123'), true);
  assert.equal(catbox.path.test('/abc123.txt'), true);
  assert.equal(catbox.path.test('/abc123/extra'), false);
});

async function assertChunkUpload({name, url, chunkSize, pending, completed, expectedFields}) {
  const chunks = [];
  const input = {
    closed: false,
    read_bytes_async(count, _priority, _cancel, callback) {
      callback(this, {get_size: () => count});
    },
    read_bytes_finish: bytes => bytes,
    close() { this.closed = true; },
  };
  const {ONLINE_PROVIDERS} = await loadExtension({
    exports: ['ONLINE_PROVIDERS'],
    mocks: {
      'gi://Gio': {default: {
        File: {
          new_tmp() {
            assert.ok(chunks.every(chunk => chunk.deleted), 'previous staging file was leaked');
            const chunk = {size: 0, deleted: false, closed: false};
            chunks.push(chunk);
            const output = {
              write_bytes_async(bytes, _priority, _cancel, callback) {
                chunk.size += bytes.get_size();
                callback(this, bytes.get_size());
              },
              write_bytes_finish: size => size,
            };
            return [{
              get_path: () => '/tmp/staged-chunk',
              delete: () => { chunk.deleted = true; },
            }, {
              get_output_stream: () => output,
              close: () => { chunk.closed = true; },
            }];
          },
        },
      }},
      'gi://GLib': {default: {uuid_string_random: () => 'fixture-upload-id'}},
    },
  });
  const forms = [];
  const provider = ONLINE_PROVIDERS.find(entry => entry.name === name);

  const result = await provider.upload({
    file: {read: () => input},
    name: 'archive.zip',
    size: chunkSize + 13,
    checkFile: async () => {},
    request: async (destination, {form}) => {
      assert.equal(destination, url);
      assert.ok(chunks.at(-1).closed, 'staged file must be closed before curl reads it');
      forms.push(form);
      return JSON.stringify(forms.length === 1 ? pending : completed);
    },
  });

  assert.equal(result, `${url}test.zip`);
  assert.deepEqual(chunks.map(chunk => chunk.size), [chunkSize, 13]);
  assert.equal(forms.length, 2);
  for (const [index, form] of forms.entries()) {
    const fields = Array.from(form).flatMap((value, position) =>
      value === '--form-string' ? [form[position + 1]] : []);
    assert.deepEqual(fields.sort(), [
      'upload_id=fixtureuploadid', `chunk_index=${index}`, 'total_chunks=2', ...expectedFields,
    ].sort());
  }
  assert.ok(chunks.every(chunk => chunk.deleted));
  assert.ok(input.closed);
}

test('GNOME CYX stages 50 MiB chunks one at a time and removes temporary files', async () => {
  await assertChunkUpload({
    name: 'CYX',
    url: 'https://share.cyx.su/',
    chunkSize: 50 * 1024 * 1024,
    pending: {status: 'chunk_ok'},
    completed: {status: 'success', url: 'https://share.cyx.su/test.zip'},
    expectedFields: ['original_name=archive.zip'],
  });
});

test('GNOME Stow sends the published 25 MiB multipart chunks and removes temporary files', async () => {
  await assertChunkUpload({
    name: 'Stow',
    url: 'https://stow.im/',
    chunkSize: 25 * 1024 * 1024,
    pending: {chunk_received: true},
    completed: {success: true, results: [{success: true, url: 'https://stow.im/test.zip'}]},
    expectedFields: ['filename=archive.zip', 'chunked=true', 'keep_filename=false', 'formatted=true'],
  });
});

function fakeStream(text) {
  let pending = new TextEncoder().encode(text);
  return {
    read_bytes_async(count, _priority, _cancel, callback) {
      const bytes = pending.slice(0, count);
      pending = pending.slice(bytes.length);
      callback(this, bytes);
    },
    read_bytes_finish(bytes) {
      return {get_size: () => bytes.length, get_data: () => bytes};
    },
  };
}

function curlMocks(replies, attempts) {
  return {
    'gi://Gio': {default: {
      SubprocessFlags: {STDOUT_PIPE: 1, STDERR_PIPE: 2, STDERR_SILENCE: 4},
      FileType: {REGULAR: 1},
      FileQueryInfoFlags: {NONE: 0},
      Subprocess: {
        new(args) {
          const url = args.at(-1);
          attempts.push(url);
          assert.ok(replies.has(url), `Unexpected curl request ${url}`);
          const stdout = fakeStream(replies.get(url));
          const stderr = fakeStream('');
          return {
            get_stdout_pipe: () => stdout,
            get_stderr_pipe: () => stderr,
            wait_async(_cancel, callback) { callback(this, true); },
            wait_finish: done => done,
            get_if_exited: () => true,
            get_exit_status: () => 0,
            force_exit() {},
          };
        },
      },
    }},
    'gi://GLib': {default: {
      uuid_string_random: () => 'fixture-upload-id',
      UriFlags: {ENCODED: 1},
      Uri: {
        parse(value) {
          const parsed = new URL(value);
          return {
            get_scheme: () => parsed.protocol.slice(0, -1),
            get_host: () => parsed.hostname,
            get_userinfo: () => parsed.username || parsed.password || null,
            get_port: () => parsed.port ? Number(parsed.port) : -1,
            get_query: () => parsed.search || null,
            get_fragment: () => parsed.hash || null,
            get_path: () => parsed.pathname,
            to_string: () => parsed.href,
          };
        },
      },
    }},
  };
}

test('GNOME falls through failed and unsafe replies, then stops at the first valid URL', async () => {
  const replies = new Map([
    ['https://frisk.page/api/files/upload', '{"file_url":"https://wrong.invalid/f/bad"}\n200'],
    ['https://api.gofile.io/servers', '{"status":"ok","data":{"servers":[{"name":"store1"}]}}\n200'],
    ['https://store1.gofile.io/uploadfile', '{"status":"error"}\n200'],
    ['https://catbox.moe/user/api.php', 'unavailable\n503'],
    ['https://qu.ax/upload', 'unavailable\n503'],
    ['https://share.cyx.su/', '{"status":"failure"}\n200'],
    ['https://tmpfiles.org/api/v1/upload', '{"status":"success","data":{"url":"http://tmpfiles.org/dl/123/sample file.txt"}}\n200'],
  ]);
  const attempts = [];
  const {uploadOnline} = await loadExtension({
    exports: ['uploadOnline'],
    mocks: curlMocks(replies, attempts),
  });
  const info = {
    get_size: () => 23,
    get_file_type: () => 1,
    has_attribute: () => false,
    get_attribute_as_string: () => 'unchanged',
  };
  const file = {
    get_basename: () => 'sample file.txt',
    query_info_async(_attrs, _flags, _priority, _cancellable, callback) {
      callback(this, info);
    },
    query_info_finish: result => result,
  };
  const cancellation = {is_cancelled: () => false, connect: () => 1, disconnect() {}};
  const status = [];

  const result = await uploadOnline(file, '/tmp/sample file.txt', info, 'fake curl', cancellation,
    message => status.push(message));

  assert.deepEqual(attempts, Array.from(replies.keys()));
  assert.equal(result.url, 'https://tmpfiles.org/123/sample%20file.txt');
  assert.match(result.status, /Tmpfiles/);
  assert.match(status.at(-1), /Tmpfiles/);
});

test('closing the GNOME menu cancels the active upload and terminates curl', async () => {
  let cancelled = false;
  let onCancel;
  let exited = false;
  const cancellable = {
    is_cancelled: () => cancelled,
    connect(handler) { onCancel = handler; return 1; },
    disconnect() { onCancel = undefined; },
    cancel() { cancelled = true; onCancel?.(); },
  };
  const {Indicator, curlRequest} = await loadExtension({
    exports: ['Indicator', 'curlRequest'],
    mocks: {
      'gi://Gio': {default: {
        SubprocessFlags: {STDOUT_PIPE: 1, STDERR_PIPE: 2, STDERR_SILENCE: 4},
        Subprocess: {
          new() {
            return {
              get_stdout_pipe: () => fakeStream(''),
              wait_async(_cancellable, callback) {
                indicator._onMenuOpenChanged(false);
                callback(this);
              },
              wait_finish() { throw new Error('Cancelled'); },
              force_exit() { exited = true; },
            };
          },
        },
      }},
    },
  });
  const indicator = new Indicator();
  indicator._online = {cancellable};
  indicator._qrRevision = 0;
  indicator._viewGeneration = 0;
  indicator._clearTempFile = () => {};
  indicator._clearNativeQr = () => {};

  await assert.rejects(curlRequest('fake curl', 'https://frisk.page/', cancellable), /Cancelled/);
  assert.equal(indicator._online, null);
  assert.ok(cancelled);
  assert.ok(exited);
  assert.equal(onCancel, undefined);
});

function urandomFile(bytes, maxRead = bytes.length, onClose = () => {}) {
  let offset = 0;
  return {
    read() {
      return {
        read_bytes_async(count, _priority, _cancellable, callback) {
          const slice = bytes.slice(offset, offset + Math.min(count, maxRead));
          offset += slice.length;
          callback(this, {
            get_size: () => slice.length,
            get_data: () => slice,
          });
        },
        read_bytes_finish(result) {
          return result;
        },
        close: onClose,
      };
    },
  };
}

function fakeIpSubprocess(stdout) {
  return {
    communicate_utf8_async(_cancellable, _callback, callback) {
      callback(this, null);
    },
    communicate_utf8_finish() {
      return [true, stdout];
    },
    get_successful: () => true,
  };
}

function fakeShareMessage(method) {
  const headers = {
    contentType: null,
    length: null,
    appended: [],
    set_content_type(value) { this.contentType = value; },
    set_content_length(value) { this.length = value; },
    append(name, value) { this.appended.push([name, value]); },
  };
  const body = {chunks: [], append_bytes(bytes) { this.chunks.push(bytes); }};
  return {
    status: null,
    headers,
    body,
    paused: false,
    get_method: () => method,
    set_status(code) { this.status = code; },
    get_response_headers: () => headers,
    get_response_body: () => body,
    pause() { this.paused = true; },
    unpause() { this.paused = false; },
  };
}

test('GNOME shareToken reads 16 urandom bytes as lowercase hex, including short reads', async () => {
  const fixture = Uint8Array.from({length: 16}, (_, index) => index);
  let closed = false;
  const {shareToken} = await loadExtension({
    exports: ['shareToken'],
    mocks: {
      'gi://Gio': {default: {
        File: {
          new_for_uri: uri => ({uri}),
          new_for_path(path) {
            assert.equal(path, '/dev/urandom');
            return urandomFile(fixture, 5, () => { closed = true; });
          },
        },
      }},
    },
  });
  assert.equal(await shareToken(), '000102030405060708090a0b0c0d0e0f');
  assert.equal(closed, true);
});

test('GNOME shareToken closes the random stream and fails if it cannot read enough bytes', async () => {
  let closed = false;
  const {shareToken} = await loadExtension({
    exports: ['shareToken'],
    mocks: {
      'gi://Gio': {default: {
        File: {
          new_for_uri: uri => ({uri}),
          new_for_path: () => urandomFile(Uint8Array.of(1), 1, () => { closed = true; }),
        },
      }},
    },
  });
  await assert.rejects(shareToken(), /Could not generate a share token/);
  assert.equal(closed, true);
});

test('GNOME local share puts the 128-bit token in the URL and QR', async () => {
  const fixture = Uint8Array.from({length: 16}, (_, index) => 0xa0 + index);
  const token = 'a0a1a2a3a4a5a6a7a8a9aaabacadaeaf';
  const handlers = [];
  const {Indicator} = await loadExtension({
    mocks: {
      'gi://Gio': {default: {
        FileQueryInfoFlags: {NONE: 0},
        FileType: {REGULAR: 1},
        SubprocessFlags: {STDOUT_PIPE: 1},
        File: {
          new_for_uri: uri => ({uri}),
          new_for_path(path) {
            assert.equal(path, '/dev/urandom');
            return urandomFile(fixture);
          },
        },
        content_type_get_mime_type: value => value === 'text/plain' ? 'text/plain' : null,
        Subprocess: {
          new: () => fakeIpSubprocess('2: wlan0    inet 192.168.1.20/24 brd 192.168.1.255 scope global wlan0\n'),
        },
        InetAddress: {new_from_string: ip => ip},
        InetSocketAddress: {new: (inet, port) => ({inet, port})},
      }},
      'gi://Soup?version=3.0': {default: {
        Server: class {
          add_handler(path, handler) { handlers.push([path, handler]); }
          listen() {}
          get_uris() { return [{get_port: () => 34567, unref() {}}]; }
          disconnect() {}
        },
        Status: {OK: 200, NOT_FOUND: 404, METHOD_NOT_ALLOWED: 405, INTERNAL_SERVER_ERROR: 500},
      }},
    },
  });
  const indicator = new Indicator();
  indicator.menu = {isOpen: true};
  indicator._qrRevision = 0;
  indicator._resetViews = () => {};
  const shown = [];
  indicator._setStatus = text => shown.push(['status', text]);
  indicator._setUrl = text => shown.push(['url', text]);
  indicator._showQrText = text => shown.push(['qr', text]);
  const info = {
    get_file_type: () => 1,
    get_size: () => 12,
    get_display_name: () => 'secret sample.txt',
    get_content_type: () => 'text/plain',
  };
  const file = {
    query_info_async(_attrs, _flags, _priority, _cancellable, callback) {
      callback(this, info);
    },
    query_info_finish: result => result,
    load_bytes_async(_cancellable, callback) {
      callback(this, null);
    },
    load_bytes_finish() {
      return [{payload: true}];
    },
  };

  await indicator._startShare(file);

  const url = 'http://192.168.1.20:34567/' + token;
  assert.equal(indicator._share.url, url);
  assert.equal(indicator._share.requestPath, `/${token}`);
  assert.deepEqual(shown, [
    ['status', 'secret sample.txt'],
    ['url', url],
    ['qr', url],
  ]);
  assert.equal(handlers.length, 1);
  assert.equal(handlers[0][0], '/');

  const serve = (path, method = 'GET') => {
    const msg = fakeShareMessage(method);
    handlers[0][1](null, msg, path);
    return msg;
  };
  const get = serve(`/${token}`);
  assert.equal(get.status, 200);
  assert.deepEqual(get.body.chunks, [{payload: true}]);
  const head = serve(`/${token}`, 'HEAD');
  assert.equal(head.status, 200);
  assert.equal(head.headers.length, 12);
  assert.deepEqual(head.body.chunks, []);

  for (const path of ['/', '/index.html', '/secret sample.txt', '/secret%20sample.txt', `/${token}/`, `/${token}.txt`, '/ffffffffffffffffffffffffffffffff'])
    assert.equal(serve(path).status, 404, path);

  for (const method of ['POST', 'OPTIONS', 'PATCH']) {
    assert.equal(serve('/', method).status, 404, method);
    const denied = serve(`/${token}`, method);
    assert.equal(denied.status, 405, method);
    assert.deepEqual(denied.headers.appended, [['Allow', 'GET, HEAD']]);
    assert.deepEqual(denied.body.chunks, []);
  }
});

test('GNOME online share keeps the provider URL without adding a local token', async () => {
  const replies = new Map([
    ['https://frisk.page/api/files/upload', '{"file_url":"https://frisk.page/f/test123"}\n200'],
  ]);
  const attempts = [];
  const {uploadOnline} = await loadExtension({
    exports: ['uploadOnline'],
    mocks: curlMocks(replies, attempts),
  });
  const info = {
    get_size: () => 23,
    get_file_type: () => 1,
    has_attribute: () => false,
    get_attribute_as_string: () => 'unchanged',
  };
  const file = {
    get_basename: () => 'sample.txt',
    query_info_async(_attrs, _flags, _priority, _cancellable, callback) {
      callback(this, info);
    },
    query_info_finish: result => result,
  };
  const cancellation = {
    is_cancelled: () => false,
    connect: () => 1,
    disconnect() {},
  };
  const result = await uploadOnline(file, '/tmp/sample.txt', info, 'fake curl', cancellation, () => {});
  assert.equal(result.url, 'https://frisk.page/f/test123');
});

test('GNOME local share forces a download with the real filename', async () => {
  const fixture = Uint8Array.from({length: 16}, (_, index) => index);
  const {Indicator} = await loadExtension({
    mocks: {
      'gi://Gio': {default: {
        FileQueryInfoFlags: {NONE: 0},
        FileType: {REGULAR: 1},
        SubprocessFlags: {STDOUT_PIPE: 1},
        File: {
          new_for_uri: uri => ({uri}),
          new_for_path(path) {
            assert.equal(path, '/dev/urandom');
            return urandomFile(fixture);
          },
        },
        content_type_get_mime_type: value => value === 'application/pdf' ? 'application/pdf' : null,
        Subprocess: {
          new: () => fakeIpSubprocess('2: wlan0    inet 192.168.1.20/24 brd 192.168.1.255 scope global wlan0\n'),
        },
        InetAddress: {new_from_string: ip => ip},
        InetSocketAddress: {new: (inet, port) => ({inet, port})},
      }},
      'gi://Soup?version=3.0': {default: {
        Server: class {
          add_handler() {}
          listen() {}
          get_uris() { return [{get_port: () => 34567, unref() {}}]; }
          disconnect() {}
        },
        Status: {OK: 200, NOT_FOUND: 404, METHOD_NOT_ALLOWED: 405, INTERNAL_SERVER_ERROR: 500},
      }},
    },
  });
  const indicator = new Indicator();
  indicator.menu = {isOpen: true};
  indicator._qrRevision = 0;
  indicator._resetViews = () => {};
  indicator._setStatus = () => {};
  indicator._setUrl = () => {};
  indicator._showQrText = () => {};
  const info = {
    get_file_type: () => 1,
    get_size: () => 24,
    get_display_name: () => 'report "final".pdf',
    get_content_type: () => 'application/pdf',
  };
  const file = {
    query_info_async(_attrs, _flags, _priority, _cancellable, callback) {
      callback(this, info);
    },
    query_info_finish: result => result,
    load_bytes_async(_cancellable, callback) {
      callback(this, null);
    },
    load_bytes_finish() {
      return [{payload: true}];
    },
  };

  await indicator._startShare(file);

  const tokenPath = indicator._share.requestPath;
  assert.equal(tokenPath, '/000102030405060708090a0b0c0d0e0f');
  assert.equal(indicator._share.url.endsWith(tokenPath), true);
  assert.equal(indicator._share.url.includes('report'), false);

  const msg = fakeShareMessage('GET');
  indicator._handleShareRequest(msg, tokenPath);
  assert.equal(msg.status, 200);
  assert.equal(msg.headers.contentType, 'application/pdf');
  assert.equal(msg.headers.length, 24);
  assert.deepEqual(msg.headers.appended, [
    ['Content-Disposition', 'attachment; filename="report _final_.pdf"; filename*=UTF-8\'\'report%20_final_.pdf'],
    ['X-Content-Type-Options', 'nosniff'],
    ['Cache-Control', 'no-store'],
  ]);
  assert.deepEqual(msg.body.chunks, [{payload: true}]);

  const head = fakeShareMessage('HEAD');
  indicator._handleShareRequest(head, tokenPath);
  assert.equal(head.status, 200);
  assert.equal(head.headers.length, 24);
  assert.equal(head.body.chunks.length, 0);

  for (const path of ['/', '/index.html', '/report "final".pdf']) {
    const missing = fakeShareMessage('GET');
    indicator._handleShareRequest(missing, path);
    assert.equal(missing.status, 404, path);
  }
});

test('GNOME share MIME falls back to application/octet-stream', async () => {
  const {shareMimeType, shareContentDisposition} = await loadExtension({
    exports: ['shareMimeType', 'shareContentDisposition'],
    mocks: {
      'gi://Gio': {default: {
        File: {new_for_uri: uri => ({uri})},
        content_type_get_mime_type: () => null,
      }},
    },
  });
  assert.equal(shareMimeType(null), 'application/octet-stream');
  assert.equal(shareMimeType('unknown/type'), 'application/octet-stream');
  assert.equal(
    shareContentDisposition('café\\notes.txt'),
    'attachment; filename="caf__notes.txt"; filename*=UTF-8\'\'caf%C3%A9_notes.txt',
  );
  assert.equal(
    shareContentDisposition('file (1)*!.txt'),
    'attachment; filename="file (1)*!.txt"; filename*=UTF-8\'\'file%20%281%29%2A%21.txt',
  );
  assert.equal(
    shareContentDisposition('   '),
    'attachment; filename="download"; filename*=UTF-8\'\'download',
  );
  assert.equal(
    shareContentDisposition('a\u0001b\tc.txt'),
    'attachment; filename="a_b_c.txt"; filename*=UTF-8\'\'a_b_c.txt',
  );
});
