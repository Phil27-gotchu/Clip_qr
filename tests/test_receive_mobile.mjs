import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { createHash, webcrypto } from "node:crypto";

const source = readFileSync(new URL("../mobile/hash.js", import.meta.url), "utf8");

test("browser hash bundle exposes incremental SHA-256 matching Node crypto", () => {
  const context = vm.createContext({
    Uint8Array, Uint32Array, ArrayBuffer, DataView, BigInt, TextEncoder, TextDecoder,
    Math, Number, Object, String, Error, Array, Date,
  });
  vm.runInContext(source, context, { filename: "mobile/hash.js" });
  assert.equal(typeof context.ClipQRHash?.create, "function", "ClipQRHash.create must be bundled");

  const payload = Uint8Array.from({ length: 1024 * 1024 + 137 }, (_, i) => (i * 31 + 9) % 251);
  for (const length of [0, 1, 63, 64, 65, 16384, 1024 * 1024 + 137]) {
    const input = payload.subarray(0, length);
    const hasher = context.ClipQRHash.create();
    for (let offset = 0; offset < input.length; offset += 16 * 1024) {
      hasher.update(input.subarray(offset, Math.min(offset + 16 * 1024, input.length)));
    }
    const actual = [...hasher.digest()].map(x => x.toString(16).padStart(2, "0")).join("");
    const expected = createHash("sha256").update(input).digest("hex");
    assert.equal(actual, expected, `SHA-256 mismatch for ${length} bytes`);
  }
});

test("phone v2 hello pins the protocol literal and validates unique features", async () => {
  const context = vm.createContext({
    Uint8Array, Uint32Array, ArrayBuffer, DataView, BigInt, TextEncoder, TextDecoder,
    Math, Number, Object, String, Error, Array, Date, crypto: webcrypto,
  });
  vm.runInContext(source, context, { filename: "mobile/hash.js" });
  const protocol = context.ClipQRMobileProtocol;
  const expected = createHash("sha256").update("ClipQR/2:receive:2026-12-24", "utf8").digest("hex");
  assert.equal(protocol.protocolHash, expected);
  const client = "a".repeat(64);
  const hello = JSON.parse(JSON.stringify(protocol.makeHello(client)));
  assert.deepEqual(hello, {
    op: "hello",
    proto: 2,
    features: ["direct", "recovery", "relay"],
    versions: { protocol: expected, client },
  });
  assert.deepEqual(JSON.parse(JSON.stringify(protocol.validateHello(hello))), { relay: true, client });
  assert.deepEqual(
    JSON.parse(JSON.stringify(protocol.validateHello({ ...hello, features: ["direct", "recovery"] }))),
    { relay: false, client },
  );
  for (const bad of [
    { ...hello, proto: 1 },
    { ...hello, features: ["direct", "recovery", "relay", "relay"] },
    { ...hello, features: ["direct", "relay"] },
    { ...hello, versions: { protocol: "b".repeat(64), client } },
    { ...hello, versions: { ...hello.versions, extra: "no" } },
  ]) {
    assert.throws(() => protocol.validateHello(bad));
  }
});

test("WebCrypto relay cipher binds both fresh challenges and interops both directions", async () => {
  const context = vm.createContext({
    Uint8Array, Uint32Array, ArrayBuffer, DataView, BigInt, TextEncoder, TextDecoder,
    Math, Number, Object, String, Error, Array, Date, crypto: webcrypto,
  });
  vm.runInContext(source, context, { filename: "mobile/hash.js" });
  const create = context.ClipQRMobileProtocol.createRelayCipher;
  const secret = Uint8Array.from({ length: 32 }, (_, i) => i);
  const room = "00112233445566778899aabbccddeeff";
  const offer = "offer-box";
  const answer = "answer-box";
  const pcChallenge = "1".repeat(64);
  const phoneChallenge = "2".repeat(64);
  const [phone, pc] = await Promise.all([
    create(secret, room, offer, answer, pcChallenge, phoneChallenge, "phone"),
    create(secret, room, offer, answer, pcChallenge, phoneChallenge, "pc"),
  ]);
  const sent = await phone.seal(new TextEncoder().encode("phone → PC"));
  assert.equal(new TextDecoder().decode(await pc.open(sent)), "phone → PC");
  const reply = await pc.seal(new TextEncoder().encode("PC → phone"));
  assert.equal(new TextDecoder().decode(await phone.open(reply)), "PC → phone");

  const changedChallenge = await create(
    secret, room, offer, answer, "3".repeat(64), phoneChallenge, "pc",
  );
  await assert.rejects(changedChallenge.open(sent));
  await assert.rejects(pc.open(sent), /sequence/);
  const tampered = await phone.seal(new TextEncoder().encode("tamper me"));
  tampered[tampered.length - 1] ^= 1;
  const before = pc.receiveSeq;
  await assert.rejects(pc.open(tampered));
  assert.equal(pc.receiveSeq, before, "failed authentication must not advance sequence");
});

test("phone app keeps strict v2 signaling, relay binding and freshness checks", () => {
  const app = readFileSync(new URL("../mobile/app.js", import.meta.url), "utf8");
  assert.match(app, /op:"join",room,proto:2/);
  assert.match(app, /makeHello\(localClientHash\)/);
  assert.match(app, /op:"relay_bind",proto:2,room,side:"phone",challenge:relayChallenge/);
  assert.match(app, /fetch\("\/version",\{cache:"no-store"/);
  assert.match(app, /version\.files\["app\.js"\]/);
  assert.match(app, /"clipqr-v2"/);
  assert.match(app, /op:\s*"resume",\s*id,\s*offset:\s*localOffset/);
  assert.match(app, /Encrypted via server/);
  assert.match(app, /recoveryDeadline=Math\.min\(now\+windowMs,idleDeadline\|\|now\+windowMs,sessionDeadline\|\|now\+windowMs\)/);
  assert.match(app, /Transport: \$\{label\}/);
  assert.doesNotMatch(app, /Pairing code: \$\{pendingCode/);
  assert.match(app, /if\(cancelling&&m\.id===currentFileId&&expectedFileIds\.has\(m\.id\)&&m\.offset>=cancelProgress&&m\.offset<=currentFileSent\)/);
  assert.match(app, /catch\(error\)\{if\(pairVersion!==2\|\|!pairApproved\)throw error;accepted=await requestFileResume\(file,id,0\);\}/,
    "a missing initial accept/final saved ack is recovered by querying the PC's authoritative offset");
  assert.match(app, /document\.addEventListener\("visibilitychange"/,
    "visibility restoration must revalidate the active link and permit ping/pong liveness");
  assert.match(app, /interruptedTransfer\?600000:30000/,
    "active file recovery gets ten minutes; otherwise recovery is capped at thirty seconds");
  assert.match(app, /if\(!confirmed&&!recoveryDeadline\)recoveryDeadline=Date\.now\(\)\+60000;/,
    "pre-confirmation relay retries must be bounded by a 60s deadline");
  assert.match(app, /if \(!ready\) return fail\(Error\("PC sent trust offer before the connection was ready\."\)\);/,
    "trust_offer must be gated on ready === true");
  assert.match(app, /if \(rawSecret\.length !== 32\) return fail\(Error\("Invalid trusted device secret\."\)\);/,
    "trust_offer secret must decode to exactly 32 bytes");
  assert.match(app, /finally\{db\.close\(\);\}/,
    "IndexedDB handles must be closed after transactions");
  assert.match(app, /if\(e\.code===1013\)\{show\("Relay busy, retrying…"\);\}/,
    "phone client must surface 1013 retry status without aborting");
  assert.match(app, /window\.addEventListener\("pagehide"/,
    "pagehide must notify bye and close active sockets");
  assert.match(app, /screen\("screen-review"\);\$\("send"\)\.hidden=false;\$\("send"\)\.disabled=false;/,
    "a confirmed cancel returns to a visible, retryable review");
  assert.match(app, /let pc, channel, ws, relaySocket, relayCipher, pairSecret, room, batchId, path = ""/);
  const waitForStart = app.indexOf("function waitFor(id");
  const waiterState = app.indexOf("waiting={id", waitForStart);
  const bufferedAccept = app.indexOf("earlyAccepts.has(id)", waitForStart);
  assert.ok(waitForStart >= 0 && waiterState > waitForStart && bufferedAccept > waiterState,
    "buffered initial accept must retain a progress-tracking waiter");
});
