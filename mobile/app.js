"use strict";
// ClipQR phone sender. Pair secrets are consumed from the URL fragment and never persisted.
(() => {
  const $ = id => document.getElementById(id);
  function openTrustDb(){return new Promise((resolve,reject)=>{if(!window.indexedDB)return reject(Error("IndexedDB unavailable"));const req=indexedDB.open("clipqr-trust",1);req.onupgradeneeded=()=>{req.result.createObjectStore("devices");};req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error);});}
  async function saveTrustRecord(rec){const db=await openTrustDb();try{return await new Promise((resolve,reject)=>{const tx=db.transaction("devices","readwrite");tx.objectStore("devices").put(rec,"primary");tx.oncomplete=()=>resolve();tx.onerror=()=>reject(tx.error);});}finally{db.close();}}
  async function getTrustRecord(){try{const db=await openTrustDb();try{return await new Promise((resolve)=>{const tx=db.transaction("devices","readonly");const r=tx.objectStore("devices").get("primary");r.onsuccess=()=>resolve(r.result||null);r.onerror=()=>resolve(null);});}finally{db.close();}}catch{return null;}}
  async function clearTrustRecord(){try{const db=await openTrustDb();try{return await new Promise((resolve)=>{const tx=db.transaction("devices","readwrite");tx.objectStore("devices").delete("primary");tx.oncomplete=()=>resolve();tx.onerror=()=>resolve();});}finally{db.close();}}catch{}}
  const stateIds=["pair","compose","screen-url","screen-review","screen-sending","screen-success","screen-reconnecting","screen-ended"];
  function screen(id){for(const key of stateIds){const el=$(key);if(el)el.hidden=key!==id;}document.body.classList.toggle("is-reconnecting",id==="screen-reconnecting");const pill=$("connection-pill"),pillText=$("connection-pill-text"),transport=$("transport-label");if(id==="screen-reconnecting"){pill.hidden=false;pill.classList.add("reconnecting");if(pillText)pillText.textContent="Reconnecting";}else if(confirmed&&id!=="screen-ended"){pill.hidden=false;pill.classList.remove("reconnecting");if(pillText)pillText.textContent=path==="relay"?"Encrypted via server":"Direct";}else{pill.hidden=true;pill.classList.remove("reconnecting");}if(transport)transport.lastChild.textContent=confirmed?(path==="relay"?" Encrypted via server":" End-to-end encrypted direct"):" Encrypted connection";$("disconnect").hidden=id==="screen-ended"||id==="screen-reconnecting";}
  const status = $("status"), connection = $("connection"), codePanel = $("code-panel");
  const compose = $("compose"), fileInput = $("files"), cameraInput = $("camera");
  const review = $("review"), textInput = $("text-input"), sendArea = $("send-area");
  const selected = [];
  let pc, channel, ws, relaySocket, relayCipher, pairSecret, room, batchId, path = "", active = false, wakeLock, confirmed = false;
  let pendingCode = "", reconnectTimer, reconnectUntil = 0, cumulative = 0;
  let sendingFiles = false, signalingComplete = false, currentFileId = null, currentFileSent = 0, currentFile = null;
  let cancelWait = null, cancelling = false, cancelProgress = 0, doneReceived = false, doneWait = null;
  let expectedFileIds = new Set(), savedFileIds = new Set(), earlyAccepts = new Map();
  let pairVersion = 2, pairApproved = false, peerRelay = false, helloSeen = false, helloSent = false, answerStarted = false, localClientHash = "";
  let offerBox = "", answerBox = "", pairEpoch = 0, linkEpoch = 0, incomingQueue = Promise.resolve();
  let relayBindTimer = null, relayRetryTimer = null, relayRetryCount = 0, relayChallenge = "";
  let relayCap = null, relayBytes = 0, relayLive = false, relayReconnectStarted = 0;
  let recoveryWait = null, recoveryDeadline = 0, interruptedTransfer = false;
  let heartbeatTimer = null, idleTimer = null, lastActivity = Date.now(), lastPeerActivity = Date.now();
  let pendingPingId = null, progressWake = null;
  let sessionStartedAt = 0, sessionDeadline = 0, idleDeadline = 0;
  let fallbackCause = "";
  let sessionReason = "NOT_CONNECTED", buildId = "unavailable";
  const reasonCodes = new Set(["FIREWALL_OR_ISOLATION","NETWORK_CHANGED","PHONE_LEFT","SERVER_UNREACHABLE","VERSION_MISMATCH","APPROVAL_TIMEOUT","QR_EXPIRED","IDLE_TIMEOUT","SESSION_TIMEOUT","REJECTED","STOPPED","FAILED","INTERRUPTED","EXPIRED","RELAY_CAP"]);
  const appProtocol = window.ClipQRMobileProtocol;
  const utf8 = new TextEncoder();
  const validId = /^[0-9a-f]{32}$/;
  const validHex64 = /^[0-9a-f]{64}$/;
  function show(message, kind="") { status.textContent = message; status.className = `status ${kind}`; }
  function randId(){const b=crypto.getRandomValues(new Uint8Array(16));return [...b].map(x=>x.toString(16).padStart(2,"0")).join("");}
  function b64u(bytes){let s="";for(const x of bytes)s+=String.fromCharCode(x);return btoa(s).replace(/\+/g,"-").replace(/\//g,"_").replace(/=+$/,"");}
  function unb64u(s){if(!/^[A-Za-z0-9_-]+$/.test(s)||s.length%4===1)throw Error("Invalid encrypted pairing data.");const raw=atob(s.replace(/-/g,"+").replace(/_/g,"/")+"=".repeat((4-s.length%4)%4));return Uint8Array.from(raw,c=>c.charCodeAt(0));}
  async function seal(op, s){const iv=crypto.getRandomValues(new Uint8Array(12)),key=await crypto.subtle.importKey("raw",pairSecret,"AES-GCM",false,["encrypt"]),aad=utf8.encode(`ClipQR/${pairVersion}:${room}:${op}`),plain=utf8.encode(s);if(plain.length>48000)throw Error("Pairing description is too large.");const cipher=new Uint8Array(await crypto.subtle.encrypt({name:"AES-GCM",iv,additionalData:aad},key,plain));const out=new Uint8Array(iv.length+cipher.length);out.set(iv);out.set(cipher,iv.length);return b64u(out);}
  async function openBox(op,s){const all=unb64u(s);if(all.length<28)throw Error("Invalid encrypted pairing data.");const key=await crypto.subtle.importKey("raw",pairSecret,"AES-GCM",false,["decrypt"]);return new TextDecoder("utf-8",{fatal:true}).decode(await crypto.subtle.decrypt({name:"AES-GCM",iv:all.slice(0,12),additionalData:utf8.encode(`ClipQR/${pairVersion}:${room}:${op}`)},key,all.slice(12)));}
  async function verifyCode(a,b){const d=new Uint8Array(await crypto.subtle.digest("SHA-256",utf8.encode(`ClipQR/${pairVersion}:${room}:${a}:${b}`)));return String((((d[0]*0x1000000+d[1]*0x10000+d[2]*0x100+d[3])>>>0)%1000000)).padStart(6,"0");}
  function parseFragment(){const f=location.hash;history.replaceState(null,"",location.pathname+location.search);const p=new URLSearchParams(f.startsWith("#")?f.slice(1):f);const r=p.get("r"),k=p.get("k");const version=p.get("v");if(!["1","2"].includes(version)||!r||!/^[0-9a-f]{32}$/.test(r)||!k||!/^[A-Za-z0-9_-]{43}$/.test(k))throw Error("This pairing link is invalid or incomplete.");pairVersion=Number(version);room=r;pairSecret=unb64u(k);if(pairSecret.length!==32)throw Error("This pairing link is invalid.");}
  function exactMessage(value,keys){return value&&typeof value==="object"&&!Array.isArray(value)&&Object.keys(value).length===keys.length&&keys.every(k=>Object.hasOwn(value,k));}
  async function verifyClientAssets(){if(!appProtocol)throw Error("This phone page is too old. Refresh it and scan again.");const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),5000);try{const response=await fetch("/version",{cache:"no-store",headers:{Accept:"application/json"},signal:controller.signal});if(!response.ok)throw Error("The phone page could not verify its version. Refresh and rescan.");const version=await response.json();if(!version||version.proto!==2||typeof version.build!=="string"||!version.files||typeof version.files!=="object")throw Error("The PC service and phone page use different protocol versions. Refresh and rescan.");buildId=/^[A-Za-z0-9._+-]{1,64}$/.test(version.build)?version.build:"unavailable";const names=["app.js","hash.js","style.css"];for(const name of names){if(!validHex64.test(version.files[name]||""))throw Error("The phone page could not verify its assets. Refresh and rescan.");}const assets=await Promise.all(names.map(async name=>{const asset=await fetch(`/${name}`,{cache:"no-store",signal:controller.signal});if(!asset.ok)throw Error("The phone page could not verify its assets. Refresh and rescan.");return [name,await appProtocol.digestHex(new Uint8Array(await asset.arrayBuffer()))];}));for(const [name,digest] of assets){if(digest!==version.files[name])throw Error("A phone app file is stale. Refresh this page and scan the current code again.");}for(const name of ["app.js","hash.js"]){const tag=[...document.scripts].find(el=>new URL(el.src,location.href).pathname===`/${name}`);const expected=version.files[name];const expectedSri=`sha256-${btoa(String.fromCharCode(...expected.match(/../g).map(x=>parseInt(x,16))))}`;if(tag?.integrity&&tag.integrity!==expectedSri)throw Error("This phone page is stale. Refresh it and scan again.");}localClientHash=version.files["app.js"];return version;}finally{clearTimeout(timer);}}
  function sendPair(obj){if(!ws||ws.readyState!==WebSocket.OPEN)throw Error("Pairing connection closed.");ws.send(JSON.stringify(obj));}
  async function connect(trustedRec = null){const token=++pairEpoch;helloSeen=false;helloSent=false;answerStarted=false;pairApproved=false;confirmed=false;ready=false;signalingComplete=false;peerRelay=false;sessionStartedAt=0;sessionDeadline=0;idleDeadline=0;recoveryDeadline=0;sessionReason="NOT_CONNECTED";buildId="unavailable";const box=$("trusted-reconnect");if(box)box.hidden=true;try{if(trustedRec){pairVersion=2;room=trustedRec.room;pairSecret=Uint8Array.from(atob(trustedRec.secret_b64),c=>c.charCodeAt(0));}else{parseFragment();}if(location.protocol!=="https:")throw Error("ClipQR requires a secure HTTPS connection.");if(pairVersion===2)await verifyClientAssets();if(token!==pairEpoch)return;ws=new WebSocket(`${location.origin.replace(/^https:/,"wss:")}/pair`);const socket=ws;socket.onopen=()=>{if(socket!==ws)return;socket.send(JSON.stringify(pairVersion===2?{op:"join",room,proto:2}:{op:"join",room}));};socket.onmessage=e=>{incomingQueue=incomingQueue.then(()=>handlePairMessage(e.data,token)).catch(fail);};socket.onerror=()=>{if(socket===ws&&!pairApproved)fail(Error("Could not reach the PC. Check the link and try again."));};socket.onclose=event=>{if(socket!==ws)return;if(!pairApproved&&!confirmed)fail(Error(event.code===1008?"Phone and PC versions do not match. Refresh and rescan.":"Pairing ended. Ask your PC for a new link."));};}catch(e){fail(e);}}
  async function handlePairMessage(data,token){if(token!==pairEpoch||!ws)return;const m=JSON.parse(data);if(!m||typeof m!=="object"||Array.isArray(m)||typeof m.op!=="string")throw Error("Unexpected pairing response.");if(pairVersion===2&&(m.proto!==2))throw Error("Phone and PC versions do not match. Refresh and rescan.");if(m.op==="ready"&&(pairVersion===2?exactMessage(m,["op","proto"]):exactMessage(m,["op"])))return;if(m.op==="peer"&&(pairVersion===2?exactMessage(m,["op","proto"]):exactMessage(m,["op"]))){connection.textContent="PC found · checking identity…";if(pairVersion===2&&!helloSent){helloSent=true;sendPair(appProtocol.makeHello(localClientHash));}return;}if(m.op==="hello"&&pairVersion===2){peerRelay=appProtocol.validateHello(m).relay;helloSeen=true;return;}if(m.op==="approved"&&(pairVersion===2?exactMessage(m,["op","proto"]):exactMessage(m,["op"]))){pairApproved=true;connection.textContent="Approved · connecting securely…";if(relayBindTimer)clearTimeout(relayBindTimer);relayBindTimer=setTimeout(()=>{relayBindTimer=null;if(!confirmed)openRelay("approval-timeout");},8000);return;}if(m.op==="rejected"&&(pairVersion===2?exactMessage(m,["op","proto"]):exactMessage(m,["op"]))){endSession("Your PC rejected this pairing.");return;}if(m.op==="ended"&&pairVersion===2&&exactMessage(m,["op","proto","reason"])&&typeof m.reason==="string"){endSession(`Session ended (${m.reason}).`);return;}if(m.op==="error"&&pairVersion===2&&exactMessage(m,["op","proto","reason"])&&typeof m.reason==="string")throw Error(m.reason==="VERSION_MISMATCH"?"Phone and PC versions do not match. Refresh and rescan.":"Pairing was rejected by the PC.");if(m.op==="error"&&pairVersion===1&&exactMessage(m,["op","message"])&&typeof m.message==="string"&&m.message.length<=512)throw Error(m.message);if(m.op!=="offer"||(pairVersion===2&&!helloSeen)||!exactMessage(m,pairVersion===2?["op","proto","box"]:["op","box"])||typeof m.box!=="string"||m.box.length>65536)throw Error("Unexpected pairing response.");offerBox=m.box;await answer(m.box,token);}
  async function answer(box,token){if(answerStarted)return;answerStarted=true;let offer=await openBox("offer",box);if(utf8.encode(offer).length>48000||offer&& !offer.startsWith("v=0"))throw Error("Invalid PC offer.");let answerSdp="";const epoch=++linkEpoch;try{if(offer){pc=new RTCPeerConnection({iceServers:[]});const activePc=pc;pc.ondatachannel=e=>{if(token!==pairEpoch||epoch!==linkEpoch||activePc!==pc)return;if(e.channel.label!==(pairVersion===2?"clipqr-v2":"clipqr-v1")||channel){e.channel.close();return;}attachDirectChannel(e.channel,epoch);};pc.onconnectionstatechange=()=>{if(token!==pairEpoch||epoch!==linkEpoch||activePc!==pc)return;if(activePc.connectionState==="disconnected"&&pairApproved)interrupt("direct");if(activePc.connectionState==="failed"&&pairApproved&&!confirmed)openRelay("direct-failed");};await pc.setRemoteDescription({type:"offer",sdp:offer});const localAnswer=await pc.createAnswer();await pc.setLocalDescription(localAnswer);await new Promise((resolve,reject)=>{if(pc.iceGatheringState==="complete")return resolve();let done=false,settle=null;const finish=()=>{if(done)return;done=true;clearTimeout(timer);clearTimeout(settle);resolve();};const timer=setTimeout(()=>reject(Error("Connection setup timed out.")),12000);pc.onicegatheringstatechange=()=>{if(pc.iceGatheringState==="complete")finish();};pc.onicecandidate=ev=>{if(!ev.candidate)finish();else if(!settle)settle=setTimeout(finish,1500);};});answerSdp=pc.localDescription?.sdp||"";if(answerSdp&&!answerSdp.startsWith("v=0"))answerSdp="";}}catch{answerSdp="";try{pc?.close();}catch{}pc=null;}const sealedAnswer=await seal("answer",answerSdp);if(token!==pairEpoch)return;answerBox=sealedAnswer;pendingCode=await verifyCode(box,sealedAnswer);$("code").textContent=`${pendingCode.slice(0,3)} ${pendingCode.slice(3)}`;codePanel.hidden=false;show("Nothing can be sent until you approve on your PC.");connection.textContent="Waiting for approval on your PC";sendPair(pairVersion===2?{op:"answer",proto:2,box:sealedAnswer}:{op:"answer",box:sealedAnswer});signalingComplete=true;setTimeout(()=>{if(token===pairEpoch&&!pairApproved)fail(Error("Approval timed out. Start a new pairing on your PC."));},30000);}
  function endSession(message = "", reason = "FAILED") {
    sessionReason = reasonCodes.has(reason) ? reason : "FAILED";
    clearTimeout(reconnectTimer);
    clearTimeout(relayBindTimer);
    clearTimeout(relayRetryTimer);
    clearLiveness();
    pairEpoch++;
    linkEpoch++;
    confirmed = pairApproved = ready = active = false;
    if (waiting?.reject) {
      const pending = waiting;
      waiting = null;
      pending.reject(Error("Session ended."));
    }
    for (const connection of [channel, relaySocket, ws, pc]) {
      try { connection?.close(); } catch {}
    }
    channel = relaySocket = ws = pc = null;
    relayCipher = pairSecret = null;
    offerBox = answerBox = room = pendingCode = "";
    $("code-panel").hidden = true;
    for (const item of selected) if (item.thumb) URL.revokeObjectURL(item.thumb);
    selected.splice(0);
    render();
    if (message) show(message, "error");
    $("ended-details").hidden = !message;
    $("ended-reason").textContent = message;
    screen("screen-ended");
  }
    function fail(err){const message=err?.message||"Unable to connect.";sessionReason=/version|stale/i.test(message)?"VERSION_MISMATCH":/approval timed out/i.test(message)?"APPROVAL_TIMEOUT":/relay.*limit/i.test(message)?"RELAY_CAP":/interrupted|recovery/i.test(message)?"INTERRUPTED":"FAILED";show(message,"error");connection.textContent="Connection needs attention";if(pairApproved||confirmed||signalingComplete)endSession(message,sessionReason);}
  const seenIds=new Set(); let ready=false, waiting=null;
     async function onData(data,epoch=linkEpoch) {
       if(epoch!==linkEpoch)return;
       if (typeof data !== "string") return fail(Error("Unexpected binary data from PC."));
       let m;
       try { m = JSON.parse(data); } catch { return fail(Error("Invalid message from PC.")); }
       if (!m || typeof m !== "object" || Array.isArray(m) || typeof m.op !== "string") {
         return fail(Error("Invalid message from PC."));
       }
       if (m.op === "trust_challenge" && pairVersion === 2 &&
          exactMessage(m, ["op", "nonce"]) && typeof m.nonce === "string" && validId.test(m.nonce)) {
        const rec = await getTrustRecord();
        if (!rec || !rec.keyPair) return fail(Error("Trusted device key missing. Scan a new QR code."));
        const msg = utf8.encode(`ClipQR/2:trust-auth:${rec.device_id}:${m.nonce}`);
        const sig = new Uint8Array(await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, rec.keyPair.privateKey, msg));
        const sigB64 = btoa(String.fromCharCode(...sig));
        await sendAppText(JSON.stringify({ op: "trust_proof", device_id: rec.device_id, sig: sigB64 }), true);
        return;
      }
      if (m.op === "trust_offer" && pairVersion === 2 &&
          exactMessage(m, ["op", "device_id", "room", "secret", "nonce"]) &&
          typeof m.device_id === "string" && validId.test(m.device_id) &&
          typeof m.room === "string" && validId.test(m.room) &&
          typeof m.secret === "string" && typeof m.nonce === "string" && validId.test(m.nonce)) {
        if (!ready) return fail(Error("PC sent trust offer before the connection was ready."));
        let rawSecret;
        try {
          rawSecret = Uint8Array.from(atob(m.secret), c => c.charCodeAt(0));
        } catch {
          return fail(Error("Invalid trusted device secret."));
        }
        if (rawSecret.length !== 32) return fail(Error("Invalid trusted device secret."));
        try {
          const kp = await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, false, ["sign", "verify"]);
          const spki = new Uint8Array(await crypto.subtle.exportKey("spki", kp.publicKey));
          const pubB64 = btoa(String.fromCharCode(...spki));
          const msg = utf8.encode(`ClipQR/2:trust-bind:${m.device_id}:${m.nonce}`);
          const sig = new Uint8Array(await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, kp.privateKey, msg));
          const sigB64 = btoa(String.fromCharCode(...sig));
          await saveTrustRecord({ device_id: m.device_id, room: m.room, secret_b64: m.secret, keyPair: kp });
          await sendAppText(JSON.stringify({ op: "trust_accept", device_id: m.device_id, pubkey: pubB64, sig: sigB64 }));
          show("This phone is remembered for 1-tap reconnect.");
        } catch {}
        return;
      }
      if (m.op === "ready") {
         await handleDirectReady(m);
         return;
       }
       if(pairVersion===2&&m.op==="ping"&&exactMessage(m,["op","id"])&&typeof m.id==="string"&&validId.test(m.id)){lastPeerActivity=Date.now();if(pairApproved&&(ready||relayLive))await sendAppText(JSON.stringify({op:"pong",id:m.id}),!ready);return;}
       if(pairVersion===2&&m.op==="pong"&&exactMessage(m,["op","id"])&&typeof m.id==="string"&&pendingPingId&&m.id===pendingPingId){pendingPingId=null;lastPeerActivity=Date.now();return;}
       if(!ready)return fail(Error("PC sent data before the connection was ready."));
       lastPeerActivity=Date.now();
       activity();
        if (m.op === "ended" && pairVersion === 2 &&
            exactMessage(m, ["op", "reason"]) && reasonCodes.has(m.reason)) {
          const messages = {
            NETWORK_CHANGED: "The network changed. Start a new pairing on your PC.",
            RELAY_CAP: "The encrypted relay reached its session limit.",
            STOPPED: "Receiving was stopped on your PC.",
            IDLE_TIMEOUT: "The receive session was idle too long.",
            SESSION_TIMEOUT: "The receive session reached its time limit.",
          };
          endSession(messages[m.reason] || "The connection ended. Start a new pairing on your PC.", m.reason);
          return;
        }
       if (m.op === "saved" && exactMessage(m, ["op", "id"]) && typeof m.id === "string" && validId.test(m.id)) {
         if (waiting?.id === m.id) {
           waiting.resolve();
          waiting = null;
           if (sendingFiles) savedFileIds.add(m.id);
           if (!sendingFiles) {
             active = false;
             $("send").hidden = false;
             $("send").disabled = !ready;
             $("success-summary").textContent = "Text saved on your PC";
             screen("screen-success");
           } else maybeComplete();
        }
        return;
      }
        if (m.op === "accept" && (exactMessage(m, ["op", "id", "offset"])||exactMessage(m,["op","id","offset","prefix_sha256"])) &&
            typeof m.id === "string" && validId.test(m.id) &&
            Number.isSafeInteger(m.offset) && m.offset >= 0 &&
            (pairVersion===2
              ? (waiting?.resume
                  ? exactMessage(m,["op","id","offset","prefix_sha256"])&&validHex64.test(m.prefix_sha256||"")
                  : m.offset===0&&(!Object.hasOwn(m,"prefix_sha256")||validHex64.test(m.prefix_sha256||"")))
              : m.offset===0&&!Object.hasOwn(m,"prefix_sha256"))) {
          if (waiting?.id === m.id) { waiting.resolve(m); return; }
          if(sendingFiles&&expectedFileIds.has(m.id)&&!earlyAccepts.has(m.id)){earlyAccepts.set(m.id,m);return;}
          return fail(Error("Unexpected file acceptance."));
       }
       if (m.op === "progress" && exactMessage(m, ["op", "id", "offset"]) &&
           typeof m.id === "string" && validId.test(m.id) &&
           Number.isSafeInteger(m.offset) && m.offset >= 0) {
         if(cancelling&&m.id===currentFileId&&expectedFileIds.has(m.id)&&m.offset>=cancelProgress&&m.offset<=currentFileSent){cancelProgress=m.offset;if(waiting?.id===m.id)waiting.progress=Math.max(waiting.progress,m.offset);return;}
         if (!active || !waiting || waiting.id !== m.id || m.id !== currentFileId ||
             m.offset < waiting.progress || m.offset > currentFileSent) {
          return fail(Error("Unexpected file progress from PC."));
        }
        waiting.progress = m.offset;
        if (progressWake) { const w = progressWake; progressWake = null; w(); }
        return;
      }
      if (m.op === "done" && exactMessage(m, ["op", "id"]) &&
          typeof m.id === "string" && m.id === batchId) {
        doneReceived = true;
        maybeComplete();
        return;
      }
      if (m.op === "cancel" && exactMessage(m, ["op", "id"]) &&
          typeof m.id === "string" && validId.test(m.id) && m.id === batchId) {
        if (cancelWait?.id === m.id) {
          clearTimeout(cancelWait.timer);
          cancelWait.resolve();
          cancelWait = null;
        } else if (active) {
          stopTransfer(Error("Transfer cancelled by your PC."));
          $("send").hidden = false;
          $("cancel").hidden = true;
          screen("screen-review");
        }
        return;
      }
       if (m.op === "error" && exactMessage(m, ["op", "id", "message"]) &&
          typeof m.id === "string" && validId.test(m.id) &&
          typeof m.message === "string" && m.message.length <= 512) {
        if (waiting?.reject) waiting.reject(Error(m.message));
        active = false;
        $("cancel").hidden = true;
        $("send").hidden = false;
        show(m.message, "error");
         return;
       }
       if(m.op==="resume")return fail(Error("Unexpected resume request from PC."));
       fail(Error("Unexpected message from PC."));
     }
    function maybeComplete() {
      if (!doneReceived || [...expectedFileIds].some(id => !savedFileIds.has(id))) return;
      doneWait?.resolve();
      doneWait = null;
      active = false;
      $("cancel").hidden = true;
      $("send").hidden = false;
      $("progress").value = 100;
      $("progress-label").textContent = "Sent successfully";
      $("progress-meta").textContent = "";
      $("sending-progress").value = 100;
      $("success-summary").textContent = `${expectedFileIds.size} file${expectedFileIds.size === 1 ? "" : "s"} saved on your PC`;
      screen("screen-success");
    }
     function stopTransfer(error) {
       active = false;
       if (waiting?.reject) {
         const pending = waiting;
         waiting = null;
         pending.reject(error);
       }
       show(error.message, "error");
     }
    function directOpen(){return pairVersion===1?channel?.readyState==="open":channel?.readyState==="open";}
    function attachDirectChannel(next,epoch){channel=next;channel.binaryType="arraybuffer";channel.bufferedAmountLowThreshold=524288;channel.onopen=()=>{if(epoch!==linkEpoch||channel!==next)return;if(reconnectTimer){clearTimeout(reconnectTimer);reconnectTimer=null;}};channel.onmessage=e=>{if(epoch===linkEpoch&&channel===next)enqueueAppData(e.data,epoch);};channel.onclose=()=>{if(epoch!==linkEpoch||channel!==next)return;if(pairApproved)interrupt("direct");else if(!active)endSession("Connection ended. Ask your PC to start a new pairing.");};channel.onerror=()=>{if(epoch===linkEpoch&&channel===next&&pairApproved)interrupt("direct");};}
    function enqueueAppData(data,epoch=linkEpoch){incomingQueue=incomingQueue.then(()=>{if(epoch===linkEpoch)return onData(data,epoch);}).catch(fail);}
    function uint8Data(data){if(data instanceof Uint8Array)return data;if(data instanceof ArrayBuffer)return new Uint8Array(data);if(ArrayBuffer.isView(data))return new Uint8Array(data.buffer,data.byteOffset,data.byteLength);throw Error("Invalid relay frame.");}
    async function handleRelayMessage(data,socket,epoch){if(socket!==relaySocket||epoch!==linkEpoch)return;if(typeof data==="string"){let m;try{m=JSON.parse(data);}catch{throw Error("Invalid relay response.");}if(!exactMessage(m,["op","proto","cap","challenge"])||m.op!=="relay_ready"||m.proto!==2||!Number.isSafeInteger(m.cap)||m.cap<1||m.cap>1073741824||!validHex64.test(m.challenge))throw Error("Invalid relay response.");if(relayCap===null)relayCap=m.cap;else if(relayCap!==m.cap)throw Error("Relay limit changed during recovery.");if(relayBytes>=relayCap){socket.close(4001,"cap");throw Error("The encrypted relay transfer limit was reached.");}const phoneChallenge=relayChallenge,pcChallenge=m.challenge;relayCipher=await appProtocol.createRelayCipher(pairSecret,room,offerBox,answerBox,pcChallenge,phoneChallenge,"phone");if(socket!==relaySocket||epoch!==linkEpoch)return;relayLive=true;relayRetryCount=0;lastPeerActivity=Date.now();if(!confirmed)path="relay";return;}const frame=uint8Data(data);relayBytes+=frame.byteLength;if(relayBytes>relayCap){socket.close(4001,"cap");throw Error("The encrypted relay transfer limit was reached.");}if(!relayCipher)throw Error("Relay data arrived before authentication.");const plain=await relayCipher.open(frame);if(socket!==relaySocket||epoch!==linkEpoch)return;if(plain.length<1)throw Error("Empty relay payload.");const kind=plain[0];if(kind===1){const text=new TextDecoder("utf-8",{fatal:true}).decode(plain.subarray(1));await onData(text,epoch);}else if(kind===2){await onData(plain.subarray(1),epoch);}else throw Error("Unknown relay payload type.");}
    function retryRelay(){if(relayRetryTimer||!pairApproved||!peerRelay)return;if(!confirmed&&!recoveryDeadline)recoveryDeadline=Date.now()+60000;if(recoveryDeadline&&Date.now()>=recoveryDeadline){endSession("Connection interrupted. Start a new pairing on your PC.");return;}const delay=Math.min(30000,1000*2**Math.min(relayRetryCount++,5));relayRetryTimer=setTimeout(()=>{relayRetryTimer=null;openRelay(fallbackCause||"recovery");},delay);}
    function openRelay(cause){if(pairVersion!==2||!pairApproved||!peerRelay||confirmed&&path==="direct"&&cause!=="recovery")return;if(relaySocket&&(relaySocket.readyState===WebSocket.CONNECTING||relaySocket.readyState===WebSocket.OPEN))return;if(!confirmed&&!recoveryDeadline)recoveryDeadline=Date.now()+60000;fallbackCause=cause;relayChallenge=randId()+randId();const token=linkEpoch;let target;try{target=new URL("/relay",location.href);target.protocol=target.protocol==="https:"?"wss:":"ws:";}catch{fail(Error("Could not open the encrypted relay."));return;}let socket;try{socket=new WebSocket(target.href);}catch{retryRelay();return;}relaySocket=socket;socket.binaryType="arraybuffer";socket.onopen=()=>{if(socket!==relaySocket||token!==linkEpoch)return;socket.send(JSON.stringify({op:"relay_bind",proto:2,room,side:"phone",challenge:relayChallenge}));};socket.onmessage=e=>{incomingQueue=incomingQueue.then(()=>handleRelayMessage(e.data,socket,token)).catch(error=>{if(socket===relaySocket)fail(error);});};socket.onerror=()=>{};socket.onclose=e=>{if(socket!==relaySocket||token!==linkEpoch)return;relayLive=false;relayCipher=null;relaySocket=null;if(e.code===4001){endSession("The encrypted relay reached its session limit.");return;}if(e.code===1013){show("Relay busy, retrying…");}if(pairApproved&&!confirmed){retryRelay();return;}if(pairApproved&&confirmed&&path==="relay")interrupt("relay");};}
    function clearLiveness(){clearInterval(heartbeatTimer);clearTimeout(idleTimer);heartbeatTimer=idleTimer=null;pendingPingId=null;}
    function activity(){lastActivity=Date.now();if(confirmed)armIdle();}
    function armIdle(){const now=Date.now();if(!sessionStartedAt){sessionStartedAt=now;sessionDeadline=now+2*60*60*1000;}idleDeadline=now+15*60*1000;clearTimeout(idleTimer);const deadline=Math.min(idleDeadline,sessionDeadline);idleTimer=setTimeout(()=>endSession(Date.now()>=sessionDeadline?"This receive session reached its maximum duration. Start a new pairing on your PC.":"This receive session was idle too long. Start a new pairing on your PC.",Date.now()>=sessionDeadline?"SESSION_TIMEOUT":"IDLE_TIMEOUT"),Math.max(0,deadline-now));}
    function startHeartbeat(){clearInterval(heartbeatTimer);heartbeatTimer=null;pendingPingId=null;if(!confirmed)return;armIdle();if(pairVersion!==2)return;heartbeatTimer=setInterval(()=>{if(!confirmed||!ready||active||pendingPingId)return;const id=randId();pendingPingId=id;sendPayload(utf8.encode(JSON.stringify({op:"ping",id})),1).catch(()=>{if(pendingPingId===id)pendingPingId=null;});},15000);}
    function interrupt(from){if(!pairApproved||reconnectTimer)return;pendingPingId=null;if(path==="direct"&&channel?.readyState==="open")try{channel.close();}catch{}if(relaySocket){const staleRelay=relaySocket;relaySocket=null;relayLive=false;relayCipher=null;try{staleRelay.close();}catch{}}confirmed=false;ready=false;interruptedTransfer=Boolean(active&&sendingFiles&&currentFile);const now=Date.now(),windowMs=interruptedTransfer?600000:30000;recoveryDeadline=Math.min(now+windowMs,idleDeadline||now+windowMs,sessionDeadline||now+windowMs);if(waiting?.id===currentFileId&&interruptedTransfer){const pending=waiting;waiting=null;pending.reject(Error("Link interrupted; resuming securely."));}linkEpoch++;screen("screen-reconnecting");fallbackCause=from||"recovery";const tick=()=>{const left=Math.max(0,Math.ceil((recoveryDeadline-Date.now())/1000));$("reconnect-clock").textContent=left>=60?`${Math.ceil(left/60)}m`: `${left}s`;if(left===0){endSession("Connection interrupted. Start a new pairing on your PC.");return;}if(pairVersion===2&&peerRelay&&!relaySocket)openRelay("recovery");reconnectTimer=setTimeout(tick,1000);};tick();}
    async function waitForRecoveredLink(){if(ready)return;if(!recoveryWait)recoveryWait=new Promise((resolve,reject)=>{const token=linkEpoch;const poll=()=>{if(ready){recoveryWait=null;resolve();return;}if(Date.now()>=recoveryDeadline){recoveryWait=null;reject(Error("Connection recovery timed out."));return;}if(token!==linkEpoch){recoveryWait=null;reject(Error("Connection changed during recovery."));return;}setTimeout(poll,100);};poll();});return recoveryWait;}
    function waitForDirectLow(){if(!ready||!channel||channel.readyState!=="open")return Promise.reject(Error("Connection to PC was lost."));if(channel.bufferedAmount<=2097152)return Promise.resolve();return new Promise((resolve,reject)=>{const ch=channel;const deadline=setTimeout(()=>{ch.onbufferedamountlow=null;reject(Error("The connection is not accepting data."));},30000);ch.onbufferedamountlow=()=>{ch.onbufferedamountlow=null;clearTimeout(deadline);resolve();};});}
    async function waitForSendCapacity(){const deadline=Date.now()+30000;while(true){if(ready){const amount=path==="relay"?relaySocket?.bufferedAmount||0:channel?.bufferedAmount||0;if(amount<=524288)return;}else if(pairApproved&&recoveryDeadline&&Date.now()<recoveryDeadline){await waitForRecoveredLink();}else throw Error("Connection to PC was lost.");if(Date.now()>deadline)throw Error("The connection is not accepting data.");await new Promise(resolve=>setTimeout(resolve,10));}}
    async function hashPrefixToHasher(file,length){const hasher=newHasher();for(let at=0;at<length;at+=262144){const bytes=new Uint8Array(await file.slice(at,Math.min(length,at+262144)).arrayBuffer());hasher.update(bytes);}return hasher;}
    function prefixHash(file,length){return hashPrefixToHasher(file,length).then(hasher=>{const digest=hasher.digest();return typeof digest==="string"?digest:[...digest].map(x=>x.toString(16).padStart(2,"0")).join("");});}
    async function sendPayload(bytes,kind,allowPreReady=false){const capturedEpoch=linkEpoch;const work=async()=>{const preReadyDirect=allowPreReady&&pairApproved&&directOpen();const preReadyRelay=allowPreReady&&pairApproved&&relayLive&&path==="relay";if(!ready&&!preReadyDirect&&!preReadyRelay)throw Error("Connection to PC was lost.");if(ready)await waitForSendCapacity();if(capturedEpoch!==linkEpoch)throw Error("Connection changed.");if(path==="direct"||preReadyDirect){if((!ready&&!preReadyDirect)||!channel||channel.readyState!=="open")throw Error("Connection to PC was lost.");channel.send(kind===1?new TextDecoder().decode(bytes):bytes.buffer.slice(bytes.byteOffset,bytes.byteOffset+bytes.byteLength));return;}if(path!=="relay"||!relayLive||!relaySocket||relaySocket.readyState!==WebSocket.OPEN||!relayCipher)throw Error("Encrypted relay is unavailable.");const framed=new Uint8Array(bytes.length+1);framed[0]=kind;framed.set(bytes,1);const frame=await relayCipher.seal(framed);if(capturedEpoch!==linkEpoch)throw Error("Connection changed.");if(relayBytes+frame.length>relayCap)throw Error("The encrypted relay transfer limit was reached.");if(ready)await waitForSendCapacity();if(capturedEpoch!==linkEpoch||!relaySocket||relaySocket.readyState!==WebSocket.OPEN)throw Error("Connection changed.");relayBytes+=frame.length;relaySocket.send(frame);};const result=sendChain.then(work);sendChain=result.catch(()=>{});return result;}
    let sendChain=Promise.resolve();
    async function sendAppText(text,allowPreReady=false){await sendPayload(utf8.encode(text),1,allowPreReady);activity();}
    async function sendAppBinary(buffer){await sendPayload(new Uint8Array(buffer),2);activity();}
    async function handleDirectReady(m){if(pairVersion===1){if(!exactMessage(m,["op"]))throw Error("Invalid PC ready message.");}else if(!exactMessage(m,["op","link","recovered"])||!["direct","relay"].includes(m.link)||typeof m.recovered!=="boolean")throw Error("Invalid PC ready message.");const link=pairVersion===1?"direct":m.link;if(link==="direct"&&!directOpen())throw Error("PC marked a closed direct link ready.");if(link==="relay"&&(!relayLive||!relayCipher))throw Error("PC marked an unauthenticated relay ready.");if(pairVersion===2&&link==="relay"&&!peerRelay)throw Error("Relay was not negotiated.");if(reconnectTimer){clearTimeout(reconnectTimer);reconnectTimer=null;}if(relayBindTimer){clearTimeout(relayBindTimer);relayBindTimer=null;}if(relayRetryTimer){clearTimeout(relayRetryTimer);relayRetryTimer=null;}pairApproved=true;confirmed=true;ready=true;recoveryDeadline=0;path=link;lastPeerActivity=Date.now();$("send").disabled=false;show(link==="relay"?"Connected · encrypted via your PC’s relay.":"Connected directly · encrypted end to end.");screen(active&&sendingFiles?"screen-sending":"compose");startHeartbeat();}
  function fileSize(n){if(n<1024)return `${n} B`;const u=["KB","MB","GB"];let i=-1;do{n/=1024;i++;}while(n>=1024&&i<u.length-1);return `${n.toFixed(n<10?1:0)} ${u[i]}`;}
   function render(){review.replaceChildren();const fileReview=$("file-review");if(fileReview)fileReview.replaceChildren();for(const item of selected){const row=document.createElement("div");row.className="item";if(item.kind==="file"&&item.file.type.startsWith("image/")){const img=document.createElement("img");img.className="thumb";img.alt="";if(!item.thumb)item.thumb=URL.createObjectURL(item.file);img.src=item.thumb;row.append(img);}else{const icon=document.createElement("div");icon.className="thumb file-icon";icon.textContent=item.kind==="text"?"T":"↗";row.append(icon);}const info=document.createElement("div");info.className="item-info";const name=document.createElement("div");name.className="item-name";name.textContent=item.name;const size=document.createElement("div");size.className="item-size";size.textContent=item.kind==="text"?`${utf8.encode(item.text).length} bytes · Text`:`${fileSize(item.file.size)} · File`;info.append(name,size);const remove=document.createElement("button");remove.type="button";remove.className="remove";remove.setAttribute("aria-label",`Remove ${item.name}`);remove.textContent="×";remove.onclick=()=>{if(item.thumb)URL.revokeObjectURL(item.thumb);selected.splice(selected.indexOf(item),1);render();};row.append(info,remove);review.append(row);if(fileReview&&item.kind==="file")fileReview.append(row.cloneNode(true));}sendArea.hidden=!selected.length;$("send").disabled=!ready;fileReview?.querySelectorAll(".remove").forEach((button,index)=>button.onclick=()=>{const files=selected.filter(x=>x.kind==="file"),item=files[index];if(item?.thumb)URL.revokeObjectURL(item.thumb);if(item)selected.splice(selected.indexOf(item),1);render();});}
  function addFiles(list){for(const file of list){if(selected.filter(x=>x.kind==="file").length>=50){show("Maximum 50 files per batch.","error");break;}if(file.size>2*1024**3){show(`${file.name} is larger than the 2 GiB file limit.`,"error");continue;}if(selected.some(x=>x.kind==="file"&&x.file===file))continue;selected.push({kind:"file",name:file.name,file});}render();if(selected.some(x=>x.kind==="file"))screen("screen-review");}
  fileInput.onchange=()=>{addFiles(fileInput.files);fileInput.value="";};cameraInput.onchange=()=>{addFiles(cameraInput.files);cameraInput.value="";};
   $("add-text").onclick=()=>{const value=textInput.value.trim();if(!value)return;const size=utf8.encode(value).length;if(size>65536){show("Text must be 64 KiB or less.","error");return;}if(/^(?:https?:\/\/|www\.)/i.test(value)){try{const u=new URL(/^www\./i.test(value)?`https://${value}`:value);if(!["http:","https:"].includes(u.protocol)||value.length>8192)throw Error();$("url-review").value=value;$("url-domain").textContent=u.hostname;screen("screen-url");return;}catch{show("That link is not valid or is over 8 KiB.","error");return;}}selected.push({kind:"text",text:value,name:value.slice(0,64)||"Text"});textInput.value="";render();};
  $("paste").onclick=async()=>{try{if(!navigator.clipboard?.readText)throw Error();textInput.value=await navigator.clipboard.readText();textInput.focus();}catch{show("Clipboard access is unavailable. Paste directly into the text box instead.","error");}};
  function sendJson(obj){return sendAppText(JSON.stringify(obj));}
   function waitFor(id,timeout=120000){return new Promise((resolve,reject)=>{const timer=setTimeout(()=>{if(waiting?.id===id)waiting=null;reject(Error("PC did not respond in time."));},timeout);waiting={id,resolve:v=>{clearTimeout(timer);resolve(v);},reject:e=>{clearTimeout(timer);reject(e);},progress:0,resume:false};if(earlyAccepts.has(id)){const value=earlyAccepts.get(id);earlyAccepts.delete(id);waiting.resolve(value);}});}
  // Maintained @noble/hashes SHA-256 stream adapter; never buffer a whole file for hashing.
  function newHasher(){if(!window.ClipQRHash||typeof window.ClipQRHash.create!=="function")throw Error("File sending is unavailable: the maintained incremental SHA-256 adapter is not bundled.");return window.ClipQRHash.create();}
   function waitForBuffer(){if(!ready)return Promise.reject(Error("Link interrupted; resuming securely."));return waitForSendCapacity();}
   function waitForOffset(id,offset){return new Promise((resolve,reject)=>{const deadline=Date.now()+30000;let timer=null;const done=(fn,val)=>{if(timer){clearTimeout(timer);timer=null;}if(progressWake===check)progressWake=null;fn(val);};const check=()=>{if(!active)return done(reject,Error("Transfer cancelled."));if(!ready)return done(resolve,false);if(!waiting||waiting.id!==id)return done(reject,Error("PC stopped acknowledging this file."));if(waiting.progress>=offset)return done(resolve,true);if(Date.now()>deadline)return done(reject,Error("PC did not confirm transfer progress."));progressWake=check;if(timer)clearTimeout(timer);timer=setTimeout(check,40);};check();});}
  async function requestFileResume(file, id, localOffset) {
    if (active && !cancelling) await waitForRecoveredLink();
    if (!active || cancelling || currentFileId !== id) {
      throw Error(cancelling ? "Transfer cancelled." : "Transfer cancelled by your PC.");
    }
    const response = waitFor(id, 30000);
    if (waiting) waiting.resume = true;
    await sendJson({op: "resume", id, offset: localOffset});
    const accepted = await response;
    if (!accepted) {
      if (savedFileIds.has(id)) return {saved: true, offset: file.size};
      throw Error("PC did not return a file resume point.");
    }
    if (!Number.isSafeInteger(accepted.offset) || accepted.offset < 0 ||
        accepted.offset > file.size || !validHex64.test(accepted.prefix_sha256 || "")) {
      throw Error("PC returned an invalid resume point.");
    }
    const actual = await prefixHash(file, accepted.offset);
    if (actual !== accepted.prefix_sha256) {
      throw Error("The saved file prefix did not match. The transfer was stopped for safety.");
    }
    currentFileSent = accepted.offset;
    return accepted;
  }
      async function sendFile(file,id,index,count,total){currentFileId=id;currentFile=file;currentFileSent=0;let offset=0,acked=0,lastTime=performance.now(),lastBytes=0,lastUi=0;const rows=[...$("batch-status").children];rows.forEach((r,i)=>{r.className=`batch-item ${i===index?"sending":i<index?"saved":"queued"}`;r.textContent=`${i===index?"Sending":i<index?"Saved":"Queued"} · ${selected.filter(x=>x.kind==="file")[i]?.name||""}`;});let accepted;try{accepted=await waitFor(id);}catch(error){if(pairVersion!==2||!pairApproved)throw error;accepted=await requestFileResume(file,id,0);}if(accepted&&!accepted.saved){if(!Number.isSafeInteger(accepted.offset)||accepted.offset<0||accepted.offset>file.size)throw Error("PC returned an invalid file offset.");if(pairVersion===2){if(accepted.offset!==0&&!validHex64.test(accepted.prefix_sha256||""))throw Error("PC returned an unverified file offset.");if(Object.hasOwn(accepted,"prefix_sha256")&&await prefixHash(file,accepted.offset)!==accepted.prefix_sha256)throw Error("The saved file prefix did not match. The transfer was stopped for safety.");}else if(accepted.offset!==0)throw Error("PC requested an unsupported file offset.");offset=accepted.offset;}else if(accepted?.saved)return;currentFileSent=offset;await sendChain;let hasher=offset>0?await hashPrefixToHasher(file,offset):newHasher();const updateUi=(force=false)=>{const now=performance.now();if(!force&&now-lastUi<200)return;lastUi=now;activity();const percent=total?Math.min(99,Math.round(cumulative/total*100)):99;$("progress").value=percent;$("sending-progress").value=percent;$("progress-label").textContent=`Sending ${file.name}`;$("sending-file").textContent=`File ${index+1} of ${count}`;$("sending-percent").textContent=`${fileSize(cumulative)} of ${fileSize(total)} · ${percent}%`;$("progress-meta").textContent=`${fileSize(cumulative)} of ${fileSize(total)}`;if(now-lastTime>700){const speed=(offset-lastBytes)/((now-lastTime)/1000),remain=speed>0?(total-cumulative)/speed:0;$("sending-eta").textContent=remain>1?`About ${Math.ceil(remain)} seconds left`:"";lastTime=now;lastBytes=offset;}};while(offset<file.size){if(!active)throw Error("Transfer cancelled.");if(!ready){accepted=await requestFileResume(file,id,offset);if(accepted.saved)return;offset=accepted.offset;acked=offset;hasher=offset>0?await hashPrefixToHasher(file,offset):newHasher();continue;}const block=new Uint8Array(await file.slice(offset,Math.min(offset+1048576,file.size)).arrayBuffer());let resumed=false;for(let at=0;at<block.length;at+=16384){if(!active)throw Error("Transfer cancelled.");if(!ready){accepted=await requestFileResume(file,id,offset);if(accepted.saved)return;offset=accepted.offset;acked=offset;hasher=offset>0?await hashPrefixToHasher(file,offset):newHasher();resumed=true;break;}if(offset-acked>=2097152){const next=Math.floor((offset-1048576)/262144)*262144;if(!await waitForOffset(id,next)){accepted=await requestFileResume(file,id,offset);if(accepted.saved)return;offset=accepted.offset;acked=offset;hasher=offset>0?await hashPrefixToHasher(file,offset):newHasher();resumed=true;break;}acked=next;}const chunk=block.subarray(at,Math.min(at+16384,block.length));try{if(path==="direct"){if(!channel||channel.readyState!=="open")throw Error("Connection to PC was lost.");if(channel.bufferedAmount>2097152)await waitForDirectLow();if(!active)throw Error("Transfer cancelled.");if(!ready){accepted=await requestFileResume(file,id,offset);if(accepted.saved)return;offset=accepted.offset;acked=offset;hasher=offset>0?await hashPrefixToHasher(file,offset):newHasher();resumed=true;break;}currentFileSent=offset+chunk.byteLength;channel.send(chunk);}else{await waitForBuffer();if(!active)throw Error("Transfer cancelled.");if(!ready){accepted=await requestFileResume(file,id,offset);if(accepted.saved)return;offset=accepted.offset;acked=offset;hasher=offset>0?await hashPrefixToHasher(file,offset):newHasher();resumed=true;break;}currentFileSent=offset+chunk.byteLength;await sendAppBinary(chunk);}}catch(error){currentFileSent=offset;if(!pairApproved||!recoveryDeadline||Date.now()>=recoveryDeadline)throw error;accepted=await requestFileResume(file,id,offset);if(accepted.saved)return;offset=accepted.offset;acked=offset;hasher=offset>0?await hashPrefixToHasher(file,offset):newHasher();resumed=true;break;}hasher.update(chunk);offset+=chunk.byteLength;currentFileSent=offset;cumulative+=chunk.byteLength;updateUi(false);}if(resumed)continue;}updateUi(true);
      const rawDigest=hasher.digest();const digest=typeof rawDigest==="string"?rawDigest:[...rawDigest].map(x=>x.toString(16).padStart(2,"0")).join("");
      try{await sendJson({op:"finish",id,sha256:digest});await waitFor(id);}catch(error){if(pairVersion!==2||!pairApproved||(!ready&&(!recoveryDeadline||Date.now()>=recoveryDeadline)))throw error;const resume=await requestFileResume(file,id,offset);if(resume.saved)return;if(resume.offset!==file.size)throw Error("PC reported an incomplete file after finish.");await sendJson({op:"finish",id,sha256:digest});await waitFor(id);}const statusRows=[...$("batch-status").children];if(statusRows[index]){statusRows[index].className="batch-item saved";statusRows[index].textContent=`Saved · ${file.name}`;}}
      async function transmit(){if(active||cancelling||!ready||!selected.length)return;active=true;batchId=null;cumulative=0;doneReceived=false;doneWait=null;expectedFileIds=new Set();savedFileIds=new Set();earlyAccepts=new Map();seenIds.clear();$("send").hidden=true;$("cancel").hidden=false;$("progress").value=0;$("progress-label").textContent="Preparing transfer…";$("progress-meta").textContent="";screen("screen-sending");const batchFiles=selected.filter(x=>x.kind==="file");$("batch-status").replaceChildren(...batchFiles.map((x,i)=>{const row=document.createElement("div");row.className="batch-item queued";row.textContent=`Queued · ${x.name}`;return row;}));$("sending-eta").textContent="";try{wakeLock=await navigator.wakeLock?.request("screen").catch(()=>null);const items=selected.slice(),files=items.filter(x=>x.kind==="file"),texts=items.filter(x=>x.kind==="text");sendingFiles=files.length>0;const total=files.reduce((a,x)=>a+x.file.size,0);if(files.length>50||total>5*1024**3)throw Error("This batch exceeds the transfer limit.");if(texts.some(x=>utf8.encode(x.text).length>65536))throw Error("Text exceeds the 64 KiB limit.");for(const item of texts){const id=randId();seenIds.add(id);await sendJson({op:"text",id,text:item.text});$("progress-label").textContent="Waiting for your PC…";await waitFor(id);}if(files.length){batchId=randId();const specs=files.map(x=>({id:randId(),name:x.file.name,size:x.file.size}));specs.forEach(x=>{seenIds.add(x.id);expectedFileIds.add(x.id);});if(specs.some(x=>x.id===batchId))throw Error("Could not create unique transfer IDs.");await sendJson({op:"batch",id:batchId,files:specs});for(let i=0;i<files.length;i++)await sendFile(files[i].file,specs[i].id,i,files.length,total);await new Promise((resolve,reject)=>{if(doneReceived&&[...expectedFileIds].every(id=>savedFileIds.has(id)))resolve();else{const timer=setTimeout(()=>{doneWait=null;reject(Error("PC did not confirm the completed batch."));},120000);doneWait={resolve:()=>{clearTimeout(timer);resolve();},reject};}});maybeComplete();}
      }catch(err){if(pairApproved&&!cancelling){show(err.message||"Transfer failed.","error");$("send").hidden=false;screen("screen-review");}}finally{active=false;if(!cancelling)$("cancel").hidden=true;if(wakeLock){await wakeLock.release().catch(()=>{});wakeLock=null;}}}
      $("send").onclick=transmit;$("cancel").onclick=$("screen-cancel").onclick=async()=>{if(!active||cancelling)return;if(!batchId){stopTransfer(Error("Transfer cancelled."));$("send").hidden=false;$("cancel").hidden=true;screen("screen-review");return;}cancelProgress=waiting?.id===currentFileId?waiting.progress:0;cancelling=true;active=false;$("send").disabled=true;$("cancel").disabled=true;const id=batchId;const ack=new Promise((resolve,reject)=>{const timer=setTimeout(()=>{if(cancelWait?.id===id)cancelWait=null;reject(Error("PC did not confirm cancellation. Start a new pairing before retrying."));},10000);cancelWait={id,timer,resolve,reject};});try{await sendJson({op:"cancel",id});if(waiting){const pending=waiting;waiting=null;pending.reject(Error("Transfer cancelled."));}await ack;$("progress-label").textContent="Cancelled";show("Transfer cancelled. You can try again.");screen("screen-review");$("send").hidden=false;$("send").disabled=false;}catch(error){endSession(error.message);}finally{cancelling=false;$("cancel").disabled=false;$("cancel").hidden=true;}};
    $("review-send").onclick=transmit;$("review-back").onclick=()=>screen("compose");$("add-more").onclick=()=>fileInput.click();$("disconnect").onclick=async()=>{try{if(ready)await sendJson({op:"bye"});}catch{}endSession();};$("again").onclick=()=>{for(const item of selected)if(item.thumb)URL.revokeObjectURL(item.thumb);selected.splice(0);textInput.value="";fileInput.value="";cameraInput.value="";$("url-review").value="";$("batch-status").replaceChildren();$("send").hidden=false;$("send").disabled=!ready;$("cancel").hidden=true;render();screen("compose");};$("url-back").onclick=()=>screen("compose");$("url-send").onclick=()=>{const value=$("url-review").value;selected.push({kind:"text",text:value,name:value.slice(0,64)||"Link"});render();screen("compose");};
  async function copyDetails(status) {
    const label = path === "relay" ? "Encrypted via server" :
      path === "direct" ? "Encrypted direct" : "Not connected";
    const text = `ClipQR phone connection\nReason: ${sessionReason}\nProtocol: ${pairVersion}\nTransport: ${label}\nBuild: ${buildId}`;
    status.textContent = "";
    try {
      await navigator.clipboard.writeText(text);
      status.textContent = "Connection details copied.";
    } catch {
      status.textContent = "Clipboard unavailable. No connection details were copied.";
    }
  }
  $("copy-details").onclick = () => copyDetails($("copy-details-status"));
  $("ended-copy-details").onclick = () => copyDetails($("ended-copy-status"));
  window.addEventListener("pagehide",()=>{try{if(ready)sendPayload(utf8.encode(JSON.stringify({op:"bye"})),1).catch(()=>{});}catch{}for(const c of [channel,relaySocket,ws,pc]){try{c?.close();}catch{}}});
    document.addEventListener("visibilitychange",async()=>{if(active&&document.visibilityState==="visible"&&!wakeLock&&navigator.wakeLock)wakeLock=await navigator.wakeLock.request("screen").catch(()=>null);if(document.visibilityState==="visible"&&confirmed){const viable=path==="relay"?relayLive&&relaySocket?.readyState===WebSocket.OPEN:channel?.readyState==="open";if(!viable)interrupt(path);}});
   $("reconnect-disconnect").onclick=$("disconnect").onclick;
  (async () => {
    if (location.hash) { connect(); return; }
    const rec = await getTrustRecord();
    if (rec && rec.room && rec.secret_b64 && rec.keyPair) {
      connection.textContent = "Saved PC ready";
      show("Tap Connect to reconnect without scanning a QR code.");
      const box = $("trusted-reconnect");
      if (box) box.hidden = false;
      $("trusted-connect").onclick = () => connect(rec);
      $("trusted-forget").onclick = async () => {
        await clearTrustRecord();
        if (box) box.hidden = true;
        show("Saved PC forgotten. Scan a new QR code to connect.");
      };
    } else {
      connect();
    }
  })();
})();
