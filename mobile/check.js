"use strict";
// On-device ClipQR diagnostic. Never reads URL query/fragment pairing data.
(() => {
  const $ = id => document.getElementById(id);
  const checksList = $("checks");
  const summary = $("summary");
  const reportField = $("report");
  const copyStatus = $("copy-status");
  const rerunButton = $("rerun");
  const probeButton = $("probe");
  const copyButton = $("copy");

  const CHECK_TIMEOUT_MS = 4000;
  const ICE_TIMEOUT_MS = 2500;
  let current = null;
  let runToken = 0;
  let running = false;
  let probing = false;

  function increment(counts, key) {
    counts[key] = (counts[key] || 0) + 1;
  }

  function sortedCounts(counts) {
    const out = {};
    for (const key of Object.keys(counts).sort()) out[key] = counts[key];
    return out;
  }

  function formatCounts(counts) {
    return Object.keys(counts).map(key => `${key} ${counts[key]}`).join(", ");
  }

  function sanitizeFiles(files) {
    const safe = {};
    if (!files || typeof files !== "object" || Array.isArray(files)) return safe;
    for (const key of Object.keys(files).sort()) {
      const value = files[key];
      if (/^[A-Za-z0-9._-]{1,64}$/.test(key) && typeof value === "string" && /^[0-9a-f]{64}$/.test(value)) {
        safe[key] = value;
      }
    }
    return safe;
  }

  async function fetchVersion() {
    if (typeof fetch !== "function") return { ok: false, code: "unsupported" };
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), CHECK_TIMEOUT_MS);
    try {
      const response = await fetch("/version", {
        cache: "no-store",
        headers: { Accept: "application/json" },
        signal: controller.signal,
      });
      if (!response.ok) return { ok: false, code: `http_${response.status}` };
      let data;
      try {
        data = await response.json();
      } catch {
        return { ok: false, code: "invalid_response" };
      }
      if (!data || typeof data !== "object" || data.proto !== 2 || typeof data.build !== "string") {
        return { ok: false, code: "invalid_response" };
      }
      const build = data.build.replace(/[\u0000-\u001f\u007f]/g, "").slice(0, 256);
      if (!build) return { ok: false, code: "invalid_response" };
      const files = sanitizeFiles(data.files);
      if (!Object.keys(files).length) return { ok: false, code: "invalid_response" };
      return { ok: true, status: response.status, proto: 2, build, files };
    } catch (error) {
      return { ok: false, code: error?.name === "AbortError" ? "timeout" : "network_error" };
    } finally {
      clearTimeout(timer);
    }
  }

  function checkWss() {
    return new Promise(resolve => {
      if (typeof WebSocket !== "function") {
        resolve({ ok: false, code: "unsupported" });
        return;
      }
      let target;
      try {
        target = new URL("/pair", location.href);
        target.protocol = target.protocol === "https:" ? "wss:" : "ws:";
      } catch {
        resolve({ ok: false, code: "invalid_location" });
        return;
      }
      const started = performance.now();
      const elapsed = () => Math.max(0, Math.round(performance.now() - started));
      let settled = false;
      let socket;
      let timer = null;
      const finish = result => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        try { socket?.close(); } catch {}
        resolve(result);
      };
      timer = setTimeout(() => finish({ ok: false, code: "timeout", ms: elapsed() }), CHECK_TIMEOUT_MS);
      try {
        socket = new WebSocket(target.href);
      } catch {
        finish({ ok: false, code: "network_error", ms: elapsed() });
        return;
      }
      socket.onopen = () => finish({ ok: true, ms: elapsed() });
      socket.onerror = () => finish({ ok: false, code: "network_error", ms: elapsed() });
      socket.onclose = event => finish({
        ok: false,
        code: event.code === 1008 ? "rejected" : "closed",
        ms: elapsed(),
      });
    });
  }

  function checkApis() {
    const apis = {
      secureContext: Boolean(window.isSecureContext),
      rtcPeerConnection: typeof RTCPeerConnection === "function",
      webSocket: typeof WebSocket === "function",
      webCrypto: Boolean(globalThis.crypto && crypto.subtle && typeof crypto.subtle.encrypt === "function"),
      textEncoder: typeof TextEncoder === "function",
    };
    apis.ok = apis.secureContext && apis.rtcPeerConnection && apis.webSocket && apis.webCrypto && apis.textEncoder;
    return apis;
  }

  function classifyAddress(address) {
    if (typeof address !== "string" || !address) return "unknown";
    if (/\.local\.?$/i.test(address)) return "mdns";
    if (address.includes(":")) {
      const lower = address.toLowerCase();
      if (lower === "::1") return "loopback";
      if (/^::ffff:\d+\.\d+\.\d+\.\d+$/.test(lower)) return classifyAddress(lower.slice(7));
      if (/^fe[89ab][0-9a-f]:/.test(lower)) return "link_local";
      if (/^f[cd][0-9a-f]{2}:/.test(lower)) return "private";
      return "public";
    }
    const parts = address.split(".");
    if (parts.length !== 4 || parts.some(part => !/^\d{1,3}$/.test(part) || Number(part) > 255)) return "unknown";
    const [a, b] = parts.map(Number);
    if (a === 127) return "loopback";
    if (a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) || (a === 100 && b >= 64 && b <= 127)) {
      return "private";
    }
    if (a === 169 && b === 254) return "link_local";
    if (a === 0) return "unknown";
    return "public";
  }

  function parseCandidate(candidate) {
    if (typeof candidate !== "string" || !candidate.startsWith("candidate:")) return null;
    const parts = candidate.slice("candidate:".length).trim().split(/\s+/);
    if (parts.length < 8) return null;
    const protocol = parts[2].toLowerCase();
    const address = parts[4];
    const typeIndex = parts.indexOf("typ");
    if (typeIndex < 0 || typeIndex + 1 >= parts.length) return null;
    const rawType = parts[typeIndex + 1].toLowerCase();
    if (!/^[a-z0-9_-]{1,24}$/.test(rawType)) return null;
    const type = ["host", "srflx", "prflx", "relay"].includes(rawType) ? rawType : "other";
    const family = /\.local\.?$/i.test(address)
      ? "mdns"
      : address.includes(":")
        ? "ipv6"
        : /^\d{1,3}(?:\.\d{1,3}){3}$/.test(address) ? "ipv4" : "unknown";
    return {
      type,
      protocol: ["udp", "tcp"].includes(protocol) ? protocol : "other",
      family,
      addressKind: classifyAddress(address),
    };
  }

  function summarizeCandidates(candidates) {
    const types = {};
    const protocols = {};
    const families = {};
    const addressKinds = {};
    for (const item of candidates) {
      increment(types, item.type);
      increment(protocols, item.protocol);
      increment(families, item.family);
      increment(addressKinds, item.addressKind);
    }
    return {
      total: candidates.length,
      types: sortedCounts(types),
      protocols: sortedCounts(protocols),
      families: sortedCounts(families),
      addressKinds: sortedCounts(addressKinds),
    };
  }

  async function runIceProbe() {
    if (typeof RTCPeerConnection !== "function") return { ran: true, ok: false, code: "unsupported" };
    const started = performance.now();
    const elapsed = () => Math.max(0, Math.round(performance.now() - started));
    let pc = null;
    let timedOut = false;
    try {
      pc = new RTCPeerConnection({ iceServers: [] });
      pc.createDataChannel("probe");
      const candidates = [];
      pc.onicecandidate = event => {
        if (event.candidate && typeof event.candidate.candidate === "string") {
          const parsed = parseCandidate(event.candidate.candidate);
          if (parsed) candidates.push(parsed);
        }
      };
      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);
      await new Promise(resolve => {
        if (pc.iceGatheringState === "complete") {
          resolve();
          return;
        }
        let done = false;
        let timer = null;
        const finish = () => {
          if (done) return;
          done = true;
          clearTimeout(timer);
          pc.removeEventListener("icegatheringstatechange", onState);
          pc.removeEventListener("icecandidate", onCandidate);
          resolve();
        };
        const onState = () => {
          if (pc.iceGatheringState === "complete") finish();
        };
        const onCandidate = event => {
          if (!event.candidate) finish();
        };
        timer = setTimeout(() => {
          timedOut = true;
          finish();
        }, ICE_TIMEOUT_MS);
        pc.addEventListener("icegatheringstatechange", onState);
        pc.addEventListener("icecandidate", onCandidate);
      });
      const gatheringState = ["new", "gathering", "complete"].includes(pc.iceGatheringState)
        ? pc.iceGatheringState
        : "unknown";
      return {
        ran: true,
        ok: true,
        ms: elapsed(),
        timedOut,
        gatheringState,
        ...summarizeCandidates(candidates),
      };
    } catch (error) {
      const name = typeof error?.name === "string" && /^[A-Za-z]{1,40}$/.test(error.name)
        ? error.name
        : "probe_failed";
      return { ran: true, ok: false, code: name, ms: elapsed() };
    } finally {
      try { pc?.close(); } catch {}
    }
  }

  function friendly(code) {
    if (code === "timeout") return "timed out";
    if (code === "network_error") return "network error";
    if (code === "unsupported") return "not supported by this browser";
    if (code === "invalid_response") return "unexpected server response";
    if (code === "invalid_location") return "page address unavailable";
    if (code === "rejected") return "server rejected the connection";
    if (code === "closed") return "connection closed";
    if (typeof code === "string" && /^http_\d{3}$/.test(code)) return `HTTP ${code.slice(5)}`;
    return "unavailable";
  }

  function addRow(label, detail) {
    const row = document.createElement("li");
    row.className = "item";
    const info = document.createElement("div");
    info.className = "item-info";
    const name = document.createElement("div");
    name.className = "item-name";
    name.textContent = label;
    const note = document.createElement("div");
    note.className = "item-size";
    note.textContent = detail;
    info.append(name, note);
    row.append(info);
    checksList.append(row);
  }

  function renderRows() {
    checksList.replaceChildren();
    if (!current) return;
    const { server, wss, apis, ice } = current;
    if (server.ok) {
      const assets = Object.keys(server.files).length;
      addRow("Server /version", `Pass · reachable · proto ${server.proto} · build ${server.build} · ${assets} asset${assets === 1 ? "" : "s"}`);
    } else {
      addRow("Server /version", `Fail · ${friendly(server.code)}`);
    }
    if (wss.ok) {
      addRow("Pairing socket /pair", `Pass · WebSocket upgrade succeeded in ${wss.ms} ms`);
    } else {
      addRow("Pairing socket /pair", `Fail · ${friendly(wss.code)}`);
    }
    const missing = [];
    if (!apis.secureContext) missing.push("secure HTTPS context");
    if (!apis.rtcPeerConnection) missing.push("WebRTC");
    if (!apis.webSocket) missing.push("WebSocket");
    if (!apis.webCrypto) missing.push("Web Crypto");
    if (!apis.textEncoder) missing.push("TextEncoder");
    addRow("Browser APIs", apis.ok ? "Pass · WebRTC, WebSocket and Web Crypto available" : `Fail · missing ${missing.join(", ")}`);
    if (!ice || !ice.ran) {
      addRow("ICE probe", "Not run · optional local candidate summary");
    } else if (!ice.ok) {
      addRow("ICE probe", `Fail · ${friendly(ice.code)}`);
    } else {
      const parts = [`Pass · ${ice.total} candidate${ice.total === 1 ? "" : "s"} gathered`];
      if (ice.timedOut) parts.push("gathering timed out");
      if (Object.keys(ice.types).length) parts.push(`types: ${formatCounts(ice.types)}`);
      if (Object.keys(ice.families).length) parts.push(`families: ${formatCounts(ice.families)}`);
      if (Object.keys(ice.addressKinds).length) parts.push(`address kinds: ${formatCounts(ice.addressKinds)}`);
      addRow("ICE probe", parts.join(" · "));
    }
    addRow("Actual PC route", "Not assessed · this standalone page is not paired, so it cannot determine whether this phone can reach your PC.");
  }

  function buildReport() {
    if (!current) return "";
    const { server, wss, apis, ice } = current;
    return JSON.stringify({
      kind: "clipqr-connection-check",
      version: 1,
      result: server.ok && wss.ok && apis.ok ? "pass" : "fail",
      server,
      pairSocket: wss,
      apis,
      iceProbe: ice && ice.ran ? ice : { ran: false },
      actualPcRoute: { assessed: false, reason: "standalone_unpaired_page" },
    }, null, 2);
  }

  function updateControls() {
    const busy = running || probing;
    rerunButton.disabled = busy;
    copyButton.disabled = busy || !current;
    probeButton.disabled = busy || !current || !current.apis.rtcPeerConnection;
    probeButton.textContent = probing ? "Running ICE probe…" : "Run ICE probe";
  }

  function render() {
    renderRows();
    updateControls();
    reportField.value = buildReport();
    if (!current) return;
    const passed = current.server.ok && current.wss.ok && current.apis.ok;
    summary.className = `status ${passed ? "success" : "error"}`;
    summary.textContent = passed
      ? "All required checks passed. This device is ready to pair."
      : "One or more required checks failed. Review the details and try again.";
  }

  async function runChecks() {
    if (running || probing) return;
    running = true;
    const token = ++runToken;
    current = null;
    summary.className = "status";
    summary.textContent = "Running local checks…";
    copyStatus.textContent = "";
    renderRows();
    updateControls();
    probeButton.disabled = true;
    const [server, wss, apis] = await Promise.all([fetchVersion(), checkWss(), Promise.resolve(checkApis())]);
    if (token !== runToken) return;
    current = { server, wss, apis, ice: { ran: false } };
    running = false;
    render();
  }

  async function probeIce() {
    if (running || probing || !current) return;
    probing = true;
    const token = runToken;
    copyStatus.textContent = "";
    updateControls();
    const result = await runIceProbe();
    if (token !== runToken) return;
    current = { ...current, ice: result };
    probing = false;
    render();
  }

  async function copyReport() {
    const text = reportField.value;
    if (!text) return;
    copyStatus.textContent = "";
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(text);
        copyStatus.textContent = "Redacted report copied to clipboard.";
        return;
      }
    } catch {}
    try {
      reportField.focus();
      reportField.select();
      if (document.execCommand("copy")) {
        copyStatus.textContent = "Redacted report copied to clipboard.";
        return;
      }
    } catch {}
    copyStatus.textContent = "Clipboard unavailable. Select the report text and copy it manually.";
  }

  rerunButton.addEventListener("click", () => { void runChecks(); });
  probeButton.addEventListener("click", () => { void probeIce(); });
  copyButton.addEventListener("click", () => { void copyReport(); });
  void runChecks();
})();
