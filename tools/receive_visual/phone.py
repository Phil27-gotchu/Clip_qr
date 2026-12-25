"""Render and measure the eight real ClipQR phone receive states locally."""
from __future__ import annotations

import base64
import datetime
import hashlib
import http.server
import ipaddress
import json
import socket
import ssl
import sys
import tempfile
import threading
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from playwright.sync_api import sync_playwright

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
from receive_browser_qa import MOBILE, browser_path
from receive_mobile_states import FRAGMENT, ROOM, SECRET, check

OUT = TOOLS.parent / "build" / "receive-visual"
# Figma's 829px frame includes 63px top chrome and 20px native bottom area.
HEIGHT = 686

MOCK = r"""
(() => {
  const room = "__ROOM__", rawKey = Uint8Array.from(__KEY__);
  const b64u = bytes => {
    let s = ""; for (const b of bytes) s += String.fromCharCode(b);
    return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
  };
  window.__visual = {instances: [], hold: true, batch: null, finished: 0};
  class Channel {
    constructor() { this.label="clipqr-v2"; this.readyState="connecting"; this.bufferedAmount=0; }
    send(data) {
      if (typeof data !== "string") return;
      let m; try { m=JSON.parse(data); } catch { return; }
      const emit=o=>this.onmessage?.({data:JSON.stringify(o)});
      if (m.op==="batch") { window.__visual.batch=m; window.__visual.finished=0;
        if (!window.__visual.hold) setTimeout(()=>emit({op:"accept",id:m.files[0].id,offset:0}),0); }
      if (m.op==="finish") {
        window.__visual.finished++;
        setTimeout(()=> {
          emit({op:"saved",id:m.id});
          const b=window.__visual.batch;
          if (window.__visual.finished===b.files.length) setTimeout(()=>emit({op:"done",id:b.id}),0);
          else setTimeout(()=>emit({op:"accept",id:b.files[window.__visual.finished].id,offset:0}),0);
        },0);
      }
    }
    close() { this.readyState="closed"; this.onclose?.(); }
  }
  class Peer {
    constructor() { this.connectionState="new"; window.__visual.instances.push(this); }
    async setRemoteDescription(d) {
      this.channel=new Channel(); window.__visual.channel=this.channel;
      window.__visual.approve=()=>{window.__visual.ws.approve();this.ondatachannel?.({channel:this.channel});
        this.channel.readyState="open";this.connectionState="connected";
        this.channel.onopen?.();this.channel.onmessage?.({data:'{"op":"ready","link":"direct","recovered":false}'});this.onconnectionstatechange?.();};
    }
    async createAnswer() { return {type:"answer",sdp:"v=0\r\nsynthetic\r\n"}; }
    async setLocalDescription(d) { this.localDescription=d; this.iceGatheringState="complete"; }
    close() { this.connectionState="closed"; this.channel?.close(); }
  }
  class WebSocketMock {
    constructor(url) { this.url=url;this.readyState=0;window.__visual.ws=this;
      setTimeout(()=>{this.readyState=1;this.onopen?.();},0); }
    send(data) {
      const m=JSON.parse(data); if(m.op!=="join")return;
      for (const item of [
        {op:"ready",proto:2},{op:"peer",proto:2},
        {op:"hello",proto:2,features:["direct","recovery","relay"],
         versions:{protocol:"08354c0b3a249dc0685d6e54d0a5f780eecf1b22dac0644eb05d4e91fe16f19c",
                   client:"__CLIENT_HASH__"}}
      ]) this.onmessage?.({data:JSON.stringify(item)});
      crypto.subtle.importKey("raw",rawKey,"AES-GCM",false,["encrypt"]).then(async key=>{
        const iv=crypto.getRandomValues(new Uint8Array(12));
        const plain=new TextEncoder().encode("v=0\r\nsynthetic offer\r\n");
        const aad=new TextEncoder().encode(`ClipQR/2:${room}:offer`);
        const cipher=new Uint8Array(await crypto.subtle.encrypt({name:"AES-GCM",iv,additionalData:aad},key,plain));
        const box=new Uint8Array(iv.length+cipher.length);box.set(iv);box.set(cipher,iv.length);
        this.onmessage?.({data:JSON.stringify({op:"offer",proto:2,box:b64u(box)})});
      });
    }
    approve() { this.onmessage?.({data:'{"op":"approved","proto":2}'}); }
    close() { this.readyState=3; }
  }
  WebSocketMock.OPEN=1;
  window.RTCPeerConnection=Peer;window.WebSocket=WebSocketMock;
})();
""".replace("__ROOM__", ROOM).replace("__KEY__", str(list(SECRET))).replace(
    "__CLIENT_HASH__", hashlib.sha256((MOBILE / "app.js").read_bytes()).hexdigest())


def measure(page, screen_id: str) -> dict:
    return page.evaluate("""screenId => {
      const visible = e => {
        const s=getComputedStyle(e), r=e.getBoundingClientRect();
        return !e.closest('[hidden]') && s.display!=='none' && s.visibility!=='hidden' &&
          r.width>0 && r.height>0;
      };
      const nodes=[];
      const walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
      while(walker.nextNode()) {
        const t=walker.currentNode, text=t.nodeValue.replace(/\\s+/g,' ').trim();
        if(!text || !visible(t.parentElement)) continue;
        const range=document.createRange();range.selectNodeContents(t);
        const rect=range.getBoundingClientRect();
        if(!rect.width || !rect.height) continue;
        nodes.push({text,x:+rect.x.toFixed(2),y:+rect.y.toFixed(2),w:+rect.width.toFixed(2),
          h:+rect.height.toFixed(2),size:+parseFloat(getComputedStyle(t.parentElement).fontSize).toFixed(2)});
      }
      for(const e of document.querySelectorAll('button,input,textarea,select,[role="button"]')) {
        if(!visible(e))continue;
        const r=e.getBoundingClientRect(), text=(e.innerText||e.value||e.getAttribute('aria-label')||'').trim();
        nodes.push({text,x:+r.x.toFixed(2),y:+r.y.toFixed(2),w:+r.width.toFixed(2),
          h:+r.height.toFixed(2),size:+parseFloat(getComputedStyle(e).fontSize).toFixed(2)});
      }
      return {width:innerWidth,height:innerHeight,nodes,
        overflow:{horizontal:document.documentElement.scrollWidth>innerWidth,
          vertical:document.documentElement.scrollHeight>innerHeight,
          documentWidth:document.documentElement.scrollWidth,
          documentHeight:document.documentElement.scrollHeight}};
    }""", screen_id)


def main() -> int:
    executable = browser_path()
    if not executable:
        raise RuntimeError("Phone visual capture needs installed Edge or Chrome.")
    OUT.mkdir(parents=True, exist_ok=True)

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(MOBILE), **kwargs)
        def log_message(self, *_args):
            pass
        def do_GET(self):
            if self.path == "/version":
                names = ("app.js", "hash.js", "style.css")
                body = json.dumps({
                    "proto": 2, "build": "synthetic-visual",
                    "files": {name: hashlib.sha256((MOBILE / name).read_bytes()).hexdigest()
                              for name in names},
                }, separators=(",", ":")).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()

    with tempfile.TemporaryDirectory(prefix="clipqr-phone-visual-") as tmp:
        temp = Path(tmp)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
        now = datetime.datetime.now(datetime.UTC)
        cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now-datetime.timedelta(minutes=1))
            .not_valid_after(now+datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
        cert_path, key_path = temp/"cert.pem", temp/"key.pem"
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        sock=socket.socket();sock.bind(("127.0.0.1",0));port=sock.getsockname()[1];sock.close()
        server=http.server.ThreadingHTTPServer(("127.0.0.1",port),Handler)
        tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);tls.load_cert_chain(cert_path,key_path)
        server.socket=tls.wrap_socket(server.socket,server_side=True)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            with sync_playwright() as p:
                browser=p.chromium.launch(headless=True,executable_path=executable,args=["--no-sandbox"])
                try:
                    context=browser.new_context(viewport={"width":390,"height":HEIGHT},
                        device_scale_factor=1,is_mobile=True,has_touch=True,ignore_https_errors=True)
                    page=context.new_page()
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.add_init_script(MOCK)
                    page.goto(f"https://127.0.0.1:{port}/{FRAGMENT}{base64.urlsafe_b64encode(SECRET).decode().rstrip('=')}")
                    try:
                        page.get_by_text("Waiting for approval on your PC").wait_for(timeout=5000)
                    except Exception as error:
                        raise AssertionError(
                            f"synthetic pairing failed: status={page.locator('#status').inner_text()!r}, "
                            f"connection={page.locator('#connection').inner_text()!r}, errors={errors}"
                        ) from error
                    captures={}
                    def capture(number):
                        key=f"phone-{number:02d}"
                        captures[key]=measure(page,key)
                        page.screenshot(path=str(OUT/f"{key}.png"),full_page=False)
                    capture(1)
                    page.evaluate("window.__visual.approve()")
                    page.locator("#compose").wait_for(state="visible")
                    capture(2)
                    page.locator("#text-input").fill("https://github.com/example/project")
                    page.locator("#add-text").click()
                    page.locator("#screen-url").wait_for(state="visible")
                    capture(3)
                    page.locator("#url-back").click()
                    page.locator("#files").set_input_files([
                        {"name":"IMG_2840.JPG","mimeType":"image/jpeg","buffer":b"synthetic image"},
                        {"name":"IMG_2841.MOV","mimeType":"video/quicktime","buffer":b"synthetic video"},
                        {"name":"Document.pdf","mimeType":"application/pdf","buffer":b"synthetic pdf"},
                    ])
                    page.locator("#screen-review").wait_for(state="visible")
                    capture(4)
                    page.locator("#review-send").click()
                    page.locator("#screen-sending").wait_for(state="visible")
                    page.wait_for_function("() => !!window.__visual.batch")
                    capture(5)
                    page.evaluate("""() => { const b=window.__visual.batch;
                      window.__visual.hold=false;
                      window.__visual.instances.at(-1).channel.onmessage(
                        {data:JSON.stringify({op:"accept",id:b.files[0].id,offset:0})}); }""")
                    page.locator("#screen-success").wait_for(timeout=10000)
                    capture(6)
                    page.evaluate("""() => { const pc=window.__visual.instances.at(-1);
                      pc.connectionState="disconnected";pc.onconnectionstatechange(); }""")
                    page.locator("#screen-reconnecting").wait_for()
                    capture(7)
                    page.locator("#reconnect-disconnect").click()
                    page.locator("#screen-ended").wait_for()
                    capture(8)
                    check(all(not value["overflow"]["horizontal"] for value in captures.values()),
                          "horizontal overflow detected")
                    (OUT/"phone.json").write_text(json.dumps(captures,indent=2)+"\n",encoding="utf-8")
                    print(f"PASS: captured {len(captures)} screens at 390×{HEIGHT}; "
                          f"JSON and PNGs: {OUT}")
                    print("Overflow by screen:", {k:v["overflow"] for k,v in captures.items()})
                finally:
                    browser.close()
        finally:
            server.shutdown();server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
