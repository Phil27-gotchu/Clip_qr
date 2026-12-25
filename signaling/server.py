"""Small, ephemeral WebSocket rendezvous service for ClipQR."""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import hashlib
import json
import os
import re
import ssl
import time
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

ROOM_RE = re.compile(r"^[0-9a-f]{32}$")
TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")
BOX_RE = re.compile(r"^[A-Za-z0-9_-]+$")
MAX_BOX = 65536
STATIC_FILES = ("app.js", "hash.js", "style.css", "index.html", "check.html", "check.js")
ROOM_TTL = 120.0
SIGNALING_TTL = 30.0
APPROVAL_TTL = 35.0
MAX_ROOMS = 1000
MAX_MESSAGE = MAX_BOX + 256
RELAY_FRAME_MAX = 81956
RELAY_BIND_MAX = 4096
RELAY_QUEUE_FRAMES = 64
RELAY_QUEUE_BYTES = 512 * 1024
RELAY_CAP_DEFAULT = 1 << 30
RELAY_CAP_MAX = 1 << 30
RELAY_ROOMS_DEFAULT = 64
RELAY_ROOMS_MAX = 1024
RELAY_MAX_ROOMS_PER_IP = 8
RELAY_IDLE_TTL = 900.0
RELAY_ABSOLUTE_TTL = 7200.0
RELAY_SWEEP_INTERVAL = 60.0
RATE_WINDOW = 60.0
RATE_LIMIT = 30
_RELAY_SIDES = ("pc", "phone")
_HELLO_FEATURES = frozenset(("direct", "relay", "recovery"))
_HELLO_REQUIRED = frozenset(("direct", "recovery"))


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields: dict[str, object] = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("duplicate JSON key")
        fields[key] = value
    return fields


def _env_limit(name: str, default: int, maximum: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw.strip(), 10)
    except ValueError:
        return default
    if value <= 0:
        return default
    return min(value, maximum)


class Room:
    def __init__(self, proto: int = 1) -> None:
        self.created = time.monotonic()
        self.deadline = self.created + ROOM_TTL
        self.proto = proto
        self.creator: web.WebSocketResponse | None = None
        self.joiner: web.WebSocketResponse | None = None
        self.lock = asyncio.Lock()
        self.offer_forwarded = False
        self.answer_forwarded = False
        self.hellos: set[str] = set()


class RelayPeer:
    def __init__(self, ws: web.WebSocketResponse, challenge: str) -> None:
        self.ws = ws
        self.challenge = challenge
        self.out: asyncio.Queue = asyncio.Queue(maxsize=RELAY_QUEUE_FRAMES)
        self.out_bytes = 0


class RelayRoom:
    def __init__(
        self,
        *,
        owner_ip: str = "unknown",
        used_bytes: int = 0,
        last_activity: float | None = None,
        absolute_deadline: float | None = None,
    ) -> None:
        now = time.monotonic()
        self.owner_ip = owner_ip
        self.peers: dict[str, RelayPeer] = {}
        self.last_activity = now if last_activity is None else last_activity
        self.absolute_deadline = (
            now + RELAY_ABSOLUTE_TTL if absolute_deadline is None else absolute_deadline
        )
        self.used_bytes = used_bytes
        self.ready = False

    def remaining_time(self) -> float:
        return min(self.absolute_deadline, self.last_activity + RELAY_IDLE_TTL) - time.monotonic()


def _authority(origin: str) -> str:
    parsed = urlsplit(origin)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("origin must be an https:// origin")
    if parsed.path or parsed.query or parsed.fragment:
        raise ValueError("origin must not contain a path, query, or fragment")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid origin port") from exc
    host = parsed.hostname.encode("idna").decode("ascii").lower()
    if ":" in host:
        host = f"[{host}]"
    return host + (f":{port}" if port is not None else "")


def create_app(
    origin: str,
    mobile_dir: str | Path,
    *,
    trust_proxy_ip: bool = False,
) -> web.Application:
    """Create an app for production or isolated tests using a synthetic origin."""
    authority = _authority(origin)
    if origin != f"https://{authority}":
        raise ValueError("origin must be canonical: https://host[:port]")
    root = Path(mobile_dir).resolve()
    rooms: dict[str, Room] = {}
    relay_rooms: dict[str, RelayRoom] = {}
    relay_usage: dict[str, tuple[int, float, float]] = {}
    relay_ip_rooms: dict[str, set[str]] = defaultdict(set)
    attempts: dict[str, deque[float]] = defaultdict(deque)
    asset_hashes: dict[str, str] = {}
    for name in STATIC_FILES:
        path = (root / name).resolve()
        if path.parent == root and path.is_file():
            asset_hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    version = {
        "proto": 2,
        "build": os.environ.get("CLIPQR_BUILD") or "dev",
        "files": asset_hashes,
    }
    app = web.Application(client_max_size=MAX_MESSAGE)
    app["origin"] = origin
    app["authority"] = authority
    app["version"] = version
    app["mobile_dir"] = root
    app["rooms"] = rooms
    app["attempts"] = attempts
    app["room_lock"] = asyncio.Lock()
    app["relay_rooms"] = relay_rooms
    app["relay_usage"] = relay_usage
    relay_cap = _env_limit(
        "CLIPQR_RELAY_CAP_BYTES", RELAY_CAP_DEFAULT, RELAY_CAP_MAX
    )
    max_relay_rooms = _env_limit(
        "CLIPQR_RELAY_MAX_ROOMS", RELAY_ROOMS_DEFAULT, RELAY_ROOMS_MAX
    )

    def _sweep_relay() -> None:
        now = time.monotonic()
        for key, (_used, last_activity, absolute_deadline) in list(relay_usage.items()):
            if min(absolute_deadline, last_activity + RELAY_IDLE_TTL) - now <= 0:
                del relay_usage[key]
        for key, existing in list(relay_rooms.items()):
            if not existing.peers and existing.remaining_time() <= 0:
                del relay_rooms[key]
                for ip_set in list(relay_ip_rooms.values()):
                    ip_set.discard(key)
        for ip, ip_set in list(relay_ip_rooms.items()):
            if not ip_set:
                del relay_ip_rooms[ip]

    @web.middleware
    async def headers(request: web.Request, handler):
        if request.path != "/healthz" and request.host.lower() != authority:
            raise web.HTTPBadRequest(text="invalid Host")
        response = await handler(request)
        response.headers.update({
            "Content-Security-Policy": f"default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self' wss://{authority}; img-src 'self' blob: data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
            "Permissions-Policy": "clipboard-read=(self), clipboard-write=(self), wake-lock=(self)",
            "Strict-Transport-Security": "max-age=31536000",
        })
        return response

    app.middlewares.append(headers)

    cached_index_html: bytes | None = None
    index_path = (root / "index.html").resolve()
    if (
        index_path.parent == root
        and index_path.is_file()
        and {"app.js", "hash.js"} <= asset_hashes.keys()
    ):
        # Bind both executable resources to this server build. The HTML
        # asset in /version is the source file before these attributes.
        html = index_path.read_text(encoding="utf-8")
        for script in ("app.js", "hash.js"):
            digest = base64.b64encode(bytes.fromhex(asset_hashes[script])).decode("ascii")
            src = f'src="/{script}"'
            html = html.replace(src, f'{src} integrity="sha256-{digest}"')
        cached_index_html = html.encode("utf-8")

    async def static_file(request: web.Request) -> web.StreamResponse:
        name = {
            "": "index.html",
            "check": "check.html",
            "app.js": "app.js",
            "style.css": "style.css",
            "hash.js": "hash.js",
            "check.js": "check.js",
        }[request.match_info.get("name", "")]
        path = (root / name).resolve()
        if path.parent != root or not path.is_file():
            raise web.HTTPNotFound()
        if name == "index.html" and cached_index_html is not None:
            return web.Response(body=cached_index_html, content_type="text/html")
        return web.FileResponse(path)

    async def healthz(_request: web.Request) -> web.Response:
        return web.Response(text="ok")

    async def version_info(_request: web.Request) -> web.Response:
        return web.json_response(version)

    app.router.add_get("/healthz", healthz)
    app.router.add_get("/version", version_info)
    app.router.add_get("/", static_file)
    app.router.add_get("/{name:check|app\\.js|style\\.css|hash\\.js|check\\.js}", static_file)

    def check_socket(request: web.Request) -> str:
        request_origin = request.headers.get("Origin")
        if request_origin is not None and request_origin != origin:
            raise web.HTTPForbidden(text="invalid Origin")
        peer_ip = request.remote or "unknown"
        if trust_proxy_ip:
            forwarded = ",".join(request.headers.getall("X-Forwarded-For", ()))
            parts = [part.strip() for part in forwarded.split(",") if part.strip()]
            if parts:
                peer_ip = parts[-1]
        now = time.monotonic()
        if peer_ip not in attempts and len(attempts) >= 4096:
            for key, entries in list(attempts.items()):
                if now - entries[-1] > RATE_WINDOW:
                    del attempts[key]
            if len(attempts) >= 4096:
                raise web.HTTPTooManyRequests()
        recent = attempts[peer_ip]
        while recent and now - recent[0] > RATE_WINDOW:
            recent.popleft()
        if len(recent) >= RATE_LIMIT:
            raise web.HTTPTooManyRequests()
        recent.append(now)
        return peer_ip

    async def pair(request: web.Request) -> web.StreamResponse:
        check_socket(request)
        ws = web.WebSocketResponse(max_msg_size=MAX_MESSAGE, heartbeat=20, timeout=2)
        await ws.prepare(request)
        room_id: str | None = None
        role: str | None = None
        room: Room | None = None
        try:
            first = await ws.receive(timeout=5)
            if first.type != WSMsgType.TEXT:
                return ws
            try:
                message = json.loads(first.data, object_pairs_hook=_unique_fields)
                if (not isinstance(message, dict)
                        or set(message) not in ({"op", "room"}, {"op", "room", "proto"})
                        or message["op"] not in ("create", "join")
                        or not isinstance(message["room"], str)
                        or not ROOM_RE.fullmatch(message["room"])):
                    raise ValueError
            except (ValueError, TypeError, KeyError, json.JSONDecodeError):
                await ws.close(code=1008, message=b"invalid handshake")
                return ws
            role, room_id = ("creator" if message["op"] == "create" else "join"), message["room"]
            proto = message.get("proto", 1)
            if "proto" in message and (type(proto) is not int or proto != 2):
                await ws.close(code=1008, message=b"version mismatch")
                return ws
            version_fields = {"proto": 2} if proto == 2 else {}
            async with app["room_lock"]:
                room = rooms.get(room_id)
                if role == "creator":
                    if room is not None or len(rooms) >= MAX_ROOMS:
                        await ws.close(code=1008, message=b"room unavailable")
                        return ws
                    room = Room(proto)
                    room.creator = ws
                    rooms[room_id] = room
                    await ws.send_json({"op": "ready", **version_fields})
                elif room is not None and room.proto != proto:
                    if proto == 2:
                        await ws.send_json({"op": "error", "proto": 2, "reason": "VERSION_MISMATCH"})
                    await ws.close(code=1008, message=b"version mismatch")
                    return ws
                elif room is None or room.joiner is not None:
                    await ws.close(code=1008, message=b"room unavailable")
                    return ws
                else:
                    room.joiner = ws
                    if proto == 2:
                        room.deadline = time.monotonic() + SIGNALING_TTL
                    await ws.send_json({"op": "ready", **version_fields})
                    if room.creator is None or room.creator.closed:
                        rooms.pop(room_id, None)
                        await ws.close(code=1008, message=b"room unavailable")
                        return ws
                    await room.creator.send_json({"op": "peer", **version_fields})
                    await ws.send_json({"op": "peer", **version_fields})

            while not ws.closed:
                remaining = room.deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    incoming = await asyncio.wait_for(ws.receive(), timeout=remaining)
                except TimeoutError:
                    continue
                if incoming.type != WSMsgType.TEXT or await _forward_pair(incoming.data, room, role):
                    break
        except (TimeoutError, ConnectionError, RuntimeError):
            pass
        finally:
            if room is not None and ws in (room.creator, room.joiner):
                async with app["room_lock"]:
                    current = rooms.get(room_id)
                    if current is room:
                        rooms.pop(room_id, None)
                other = room.joiner if role == "creator" else room.creator
                if other is not None and not other.closed:
                    await other.close(code=1000, message=b"pair ended")
            if not ws.closed:
                await ws.close()
        return ws

    async def relay(request: web.Request) -> web.StreamResponse:
        peer_ip = check_socket(request)
        ws = web.WebSocketResponse(max_msg_size=RELAY_FRAME_MAX + 1, heartbeat=20, timeout=2)
        await ws.prepare(request)
        room = None
        peer = None
        writer = None
        room_id: str | None = None
        close_code = 1001
        try:
            first = await ws.receive(timeout=5)
            if first.type != WSMsgType.TEXT or len(first.data) > RELAY_BIND_MAX:
                raise ValueError
            bind = json.loads(first.data, object_pairs_hook=_unique_fields)
            if (not isinstance(bind, dict)
                    or set(bind) != {"op", "proto", "room", "side", "challenge"}
                    or bind["op"] != "relay_bind" or type(bind["proto"]) is not int
                    or bind["proto"] != 2 or bind["side"] not in _RELAY_SIDES
                    or not ROOM_RE.fullmatch(bind["room"])
                    or not TOKEN_RE.fullmatch(bind["challenge"])):
                raise ValueError
            _sweep_relay()
            room_id, side = bind["room"], bind["side"]
            room = relay_rooms.get(room_id)
            if room is None:
                if len(relay_rooms) >= max_relay_rooms:
                    close_code = 1013
                    return ws
                if (
                    room_id not in relay_ip_rooms.get(peer_ip, ())
                    and len(relay_ip_rooms.get(peer_ip, ())) >= RELAY_MAX_ROOMS_PER_IP
                ):
                    close_code = 1013
                    return ws
                saved = relay_usage.get(room_id)
                if saved is not None:
                    used_bytes, last_activity, absolute_deadline = saved
                    if min(absolute_deadline, last_activity + RELAY_IDLE_TTL) - time.monotonic() <= 0:
                        relay_usage.pop(room_id, None)
                        saved = None
                    elif used_bytes >= relay_cap:
                        close_code = 4001
                        return ws
                if saved is not None:
                    used_bytes, last_activity, absolute_deadline = relay_usage.pop(room_id)
                    room = RelayRoom(
                        owner_ip=peer_ip,
                        used_bytes=used_bytes,
                        last_activity=last_activity,
                        absolute_deadline=absolute_deadline,
                    )
                else:
                    room = RelayRoom(owner_ip=peer_ip)
                relay_rooms[room_id] = room
                relay_ip_rooms[peer_ip].add(room_id)
            if side in room.peers or room.remaining_time() <= 0:
                raise ValueError
            if room.used_bytes >= relay_cap:
                close_code = 4001
                return ws
            peer = RelayPeer(ws, bind["challenge"])
            room.peers[side] = peer
            writer = asyncio.create_task(_relay_writer(peer))
            if len(room.peers) == 2:
                pc, phone = (room.peers[key] for key in _RELAY_SIDES)
                for target, other in ((pc, phone), (phone, pc)):
                    target.out.put_nowait({
                        "op": "relay_ready", "proto": 2, "cap": relay_cap,
                        "challenge": other.challenge,
                    })
                room.ready = True
            while not ws.closed:
                timeout = room.remaining_time() if room.ready else min(15, room.remaining_time())
                if timeout <= 0:
                    break
                try:
                    incoming = await asyncio.wait_for(ws.receive(), timeout=timeout)
                except TimeoutError:
                    if room.ready and room.remaining_time() > 0:
                        continue
                    break
                if room.peers.get(side) is not peer or room.remaining_time() <= 0:
                    break
                if incoming.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED):
                    break
                if (incoming.type != WSMsgType.BINARY or not room.ready
                        or not 36 <= len(incoming.data) <= RELAY_FRAME_MAX):
                    raise ValueError
                size = len(incoming.data)
                if room.used_bytes + size > relay_cap:
                    room.used_bytes = relay_cap
                    close_code = 4001
                    break
                target = room.peers["phone" if side == "pc" else "pc"]
                if target.out.full() or target.out_bytes + size > RELAY_QUEUE_BYTES:
                    close_code = 1013
                    break
                room.used_bytes += size
                room.last_activity = time.monotonic()
                target.out_bytes += size
                target.out.put_nowait(incoming.data)
        except (TypeError, ValueError):
            close_code = 1008
        except (TimeoutError, ConnectionError, RuntimeError):
            pass
        finally:
            if peer is not None and room is not None and room.peers.get(side) is peer:
                partners = list(room.peers.values())
                room.peers.clear()
                room.ready = False
                relay_rooms.pop(room_id, None)
                if room_id is not None:
                    ip_set = relay_ip_rooms.get(room.owner_ip)
                    if ip_set is not None:
                        ip_set.discard(room_id)
                        if not ip_set:
                            relay_ip_rooms.pop(room.owner_ip, None)
                    if room.used_bytes > 0 and room.remaining_time() > 0:
                        relay_usage[room_id] = (
                            room.used_bytes,
                            room.last_activity,
                            room.absolute_deadline,
                        )
                        max_usage = max_relay_rooms * 16
                        if len(relay_usage) > max_usage:
                            oldest = min(relay_usage, key=lambda k: relay_usage[k][1])
                            relay_usage.pop(oldest, None)
                try:
                    await asyncio.gather(
                        *(p.ws.close(code=close_code) for p in partners),
                        return_exceptions=True,
                    )
                finally:
                    if writer is not None:
                        writer.cancel()
                        await asyncio.gather(writer, return_exceptions=True)
                    if not ws.closed:
                        await ws.close(code=close_code)
            else:
                if writer is not None:
                    writer.cancel()
                    await asyncio.gather(writer, return_exceptions=True)
                if not ws.closed:
                    await ws.close(code=close_code)
        return ws

    app.router.add_get("/pair", pair)
    app.router.add_get("/relay", relay)

    async def _sweep_loop() -> None:
        while True:
            await asyncio.sleep(RELAY_SWEEP_INTERVAL)
            _sweep_relay()

    async def start_sweeper(app_ref: web.Application) -> None:
        app_ref["relay_sweeper"] = asyncio.create_task(_sweep_loop())

    async def close_sockets(app_ref: web.Application) -> None:
        sweeper = app_ref.get("relay_sweeper")
        if sweeper is not None:
            sweeper.cancel()
            await asyncio.gather(sweeper, return_exceptions=True)
        sockets = [
            ws for room in rooms.values() for ws in (room.creator, room.joiner) if ws is not None
        ] + [peer.ws for room in relay_rooms.values() for peer in room.peers.values()]
        await asyncio.gather(*(ws.close(code=1001) for ws in sockets), return_exceptions=True)

    app.on_startup.append(start_sweeper)
    app.on_shutdown.append(close_sockets)
    return app


async def _relay_writer(peer: RelayPeer) -> None:
    try:
        while not peer.ws.closed:
            message = await peer.out.get()
            async with asyncio.timeout(5):
                if isinstance(message, bytes):
                    await peer.ws.send_bytes(message)
                    peer.out_bytes -= len(message)
                else:
                    await peer.ws.send_json(message)
    except (TimeoutError, ConnectionError, RuntimeError):
        await peer.ws.close(code=1013)


async def _forward_pair(raw: str, room: Room, role: str) -> bool:
    async with room.lock:
        return await _relay_pair(raw, room, role)


async def _relay_pair(raw: str, room: Room, role: str) -> bool:
    expected = "offer" if role == "creator" else "answer"
    target = room.joiner if role == "creator" else room.creator
    source = room.creator if role == "creator" else room.joiner
    if target is None or target.closed:
        return False
    version = {"proto": 2} if room.proto == 2 else {}
    if room.proto == 2:
        try:
            value = json.loads(raw, object_pairs_hook=_unique_fields)
            if not isinstance(value, dict) or type(value.get("proto")) is not int or value["proto"] != 2:
                raise ValueError
            op = value.get("op")
            if op == "hello":
                features = value.get("features")
                versions = value.get("versions")
                if (set(value) != {"op", "proto", "features", "versions"}
                        or role in room.hellos or not isinstance(features, list)
                        or not 2 <= len(features) <= 3
                        or not all(isinstance(f, str) and f in _HELLO_FEATURES for f in features)
                        or len(set(features)) != len(features) or not _HELLO_REQUIRED <= set(features)
                        or not isinstance(versions, dict) or set(versions) != {"protocol", "client"}
                        or not all(isinstance(v, str) and TOKEN_RE.fullmatch(v) for v in versions.values())):
                    raise ValueError
                room.hellos.add(role)
                await target.send_json(value)
                return False
            if op in ("approved", "rejected") and role == "creator" and room.answer_forwarded:
                if set(value) != {"op", "proto"}:
                    raise ValueError
                await target.send_json(value)
                return True
            if len(room.hellos) != 2:
                raise ValueError
        except (ValueError, TypeError):
            await source.send_json({"op": "error", "proto": 2, "reason": "VERSION_MISMATCH"})
            await target.send_json({"op": "error", "proto": 2, "reason": "VERSION_MISMATCH"})
            return True
    if expected == "offer" and room.offer_forwarded:
        return False
    if expected == "answer" and (not room.offer_forwarded or room.answer_forwarded):
        return False
    try:
        if room.proto == 1:
            value = json.loads(raw, object_pairs_hook=_unique_fields)
        if (not isinstance(value, dict) or set(value) != {"op", "box", *version}
                or value["op"] != expected or not isinstance(value["box"], str)
                or len(value["box"]) > MAX_BOX or not BOX_RE.fullmatch(value["box"])):
            raise ValueError
        decoded = base64.urlsafe_b64decode(value["box"] + "=" * (-len(value["box"]) % 4))
        if base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii") != value["box"]:
            raise ValueError
    except (ValueError, TypeError, KeyError, binascii.Error, json.JSONDecodeError):
        return False
    await target.send_json({"op": expected, "box": value["box"], **version})
    if expected == "offer":
        room.offer_forwarded = True
    else:
        room.answer_forwarded = True
        if room.proto == 2:
            room.deadline = time.monotonic() + APPROVAL_TTL
    return expected == "answer" and room.proto == 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--origin",
        default=os.environ.get("CLIPQR_SIGNALING_ORIGIN"),
        help="canonical public origin, e.g. https://clip.example (or CLIPQR_SIGNALING_ORIGIN)",
    )
    parser.add_argument("--mobile-dir", type=Path, default=Path(__file__).resolve().parents[1] / "mobile")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8443")))
    parser.add_argument("--cert", type=Path)
    parser.add_argument("--key", type=Path)
    parser.add_argument(
        "--behind-tls-proxy",
        action="store_true",
        help="listen on HTTP behind a TLS-terminating proxy such as Azure Container Apps",
    )
    parser.add_argument("--dev-loopback", action="store_true", help="allow plaintext HTTP on loopback only")
    args = parser.parse_args()
    if not args.origin:
        parser.error("--origin or CLIPQR_SIGNALING_ORIGIN is required")
    if args.dev_loopback:
        if args.host not in ("127.0.0.1", "::1", "localhost") or not args.origin.startswith("https://"):
            parser.error("--dev-loopback requires a loopback bind; origin remains the HTTPS browser origin")
        print("Development-only plaintext loopback listener; browser clients still require configured HTTPS origin.")
        web.run_app(create_app(args.origin, args.mobile_dir), host=args.host, port=args.port, access_log=None)
        return 0
    if args.behind_tls_proxy:
        if not args.origin.startswith("https://"):
            parser.error("--behind-tls-proxy requires a canonical https:// origin")
        web.run_app(
            create_app(args.origin, args.mobile_dir, trust_proxy_ip=True),
            host=args.host,
            port=args.port,
            access_log=None,
        )
        return 0
    if not args.cert or not args.key:
        parser.error("--cert and --key are required unless --dev-loopback or --behind-tls-proxy is set")
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(args.cert, args.key)
    web.run_app(create_app(args.origin, args.mobile_dir), host=args.host, port=args.port, ssl_context=context, access_log=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
