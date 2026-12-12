"""Universal-clipboard style direct sync between devices on the same network.

Devices find each other with mDNS (Bonjour / `_kopiboard._tcp`) and talk over a direct
WebSocket, so a copy on your Mac lands on your PC without any relay. Works with no relay
at all (`kopiboard init --lan-only`) or alongside one (messages are deduplicated by id).

Security
--------
Anyone on the Wi-Fi can see the mDNS advert and open a socket, so the connection is gated
by mutual challenge-response: each side proves it holds the group key with a keyed-BLAKE2b
MAC over fresh nonces from both sides, without ever sending the key. Clips themselves are
still sealed with the group key exactly like relay traffic, so the LAN only ever carries
ciphertext. The mDNS advert carries a short group tag derived from the key (lets peers
find their own group; reveals nothing about the key, but is a stable identifier on that
network).

Discovery can be blocked on some networks (client isolation, corporate Wi-Fi, VPNs). For
those, add static peers: `kopiboard add-peer 100.101.42.7:8766` (handy with Tailscale).
"""
from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import secrets
import socket

import websockets

from .crypto import _derive
from .engine import Engine

log = logging.getLogger("kopiboard.lan")

SERVICE = "_kopiboard._tcp.local."
HANDSHAKE_TIMEOUT = 5


class LanNode:
    def __init__(self, engine: Engine, port: int = 8766, static_peers: list[str] | None = None,
                 discovery: bool = True, host: str = "0.0.0.0", max_size: int = 16 * 1024 * 1024):
        self.engine = engine
        self.port = port
        self.host = host
        self.static_peers = list(static_peers or [])
        self.discovery = discovery
        self.max_size = max_size
        s = engine.settings
        key = base64.b64decode(s.group_key_b64)
        self._auth_key = _derive(key, b"clipmind-lan")
        self.group_tag = _derive(key, b"clipmind-mdns", 16).hex()[:16]
        self.me = s.device_id
        # peer device_id -> (websocket, dialer device_id, display name)
        self.peers: dict[str, tuple[object, str, str]] = {}
        self._addr_peer: dict[str, str] = {}   # "host:port" -> device_id
        self._dialing: set[str] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server = None
        self._zc = None
        self._browser = None
        self._tasks: list[asyncio.Task] = []

    # ------------------------------------------------------------------ public
    @property
    def peer_names(self) -> list[str]:
        return [name for _, _, name in self.peers.values()]

    def send(self, envelope: dict) -> bool:
        """Thread-safe. Returns True if at least one nearby device is connected."""
        if not (self._loop and self.peers):
            return False
        data = json.dumps(envelope)
        for ws, _, _ in list(self.peers.values()):
            asyncio.run_coroutine_threadsafe(self._safe_send(ws, data), self._loop)
        return True

    def devices(self) -> list[dict]:
        return [{"id": pid, "name": name} for pid, (_, _, name) in list(self.peers.items())]

    def send_blocking(self, envelope: dict, only: set | None = None, timeout: float = 60.0) -> int:
        """Thread-safe send that waits until the message is written to each peer's socket
        (backpressure for file transfers). Returns how many peers it reached."""
        if not (self._loop and self.peers):
            return 0
        data = json.dumps(envelope)
        futures = [asyncio.run_coroutine_threadsafe(self._checked_send(ws, data), self._loop)
                   for pid, (ws, _, _) in list(self.peers.items()) if not only or pid in only]
        reached = 0
        for f in futures:
            try:
                reached += bool(f.result(timeout))
            except Exception:
                pass
        return reached

    @staticmethod
    async def _checked_send(ws, data: str) -> bool:
        try:
            await ws.send(data)
            return True
        except Exception:
            return False

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.engine.add_sender("lan", self.send)
        self._server = await websockets.serve(self._handle_inbound, self.host, self.port, max_size=self.max_size)
        self.port = self._server.sockets[0].getsockname()[1]  # resolves port=0 in tests
        log.info("nearby sync listening on :%d", self.port)
        for addr in self.static_peers:
            self._tasks.append(asyncio.create_task(self._static_dial_loop(addr)))
        if self.discovery:
            try:
                await self._start_mdns()
            except Exception as e:  # multicast blocked, no interfaces, etc.
                log.warning("mDNS discovery unavailable (%s); use `kopiboard add-peer host:port`", e)

    async def run(self) -> None:
        await self.start()
        await asyncio.Event().wait()

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for ws, _, _ in list(self.peers.values()):
            await ws.close()
        if self._server:
            self._server.close()
            try:  # free the port before a restart re-binds it
                await asyncio.wait_for(self._server.wait_closed(), 2)
            except Exception:
                pass
        if self._zc:
            await self._zc.async_unregister_all_services()
            await self._zc.async_close()

    # --------------------------------------------------------------- handshake
    def _mac(self, *parts: str) -> str:
        from nacl.encoding import RawEncoder
        from nacl.hash import blake2b
        return blake2b("|".join(parts).encode(), key=self._auth_key, digest_size=32, encoder=RawEncoder).hex()

    async def _handle_inbound(self, ws) -> None:
        try:
            nonce_s = secrets.token_hex(16)
            await ws.send(json.dumps({"t": "challenge", "nonce": nonce_s, "device_id": self.me}))
            msg = json.loads(await asyncio.wait_for(ws.recv(), HANDSHAKE_TIMEOUT))
            peer, nonce_c = str(msg.get("device_id", "")), str(msg.get("nonce", ""))
            if msg.get("t") != "auth" or not peer or peer == self.me or len(nonce_c) < 16 or \
                    not hmac.compare_digest(str(msg.get("mac", "")), self._mac("client", nonce_s, nonce_c, peer)):
                log.warning("rejected nearby connection from %s (bad proof)", ws.remote_address[0])
                await ws.close(code=4401)
                return
            await ws.send(json.dumps({"t": "ok", "device_id": self.me, "name": self.engine.settings.device_name,
                                      "mac": self._mac("server", nonce_c, nonce_s, self.me)}))
        except (asyncio.TimeoutError, json.JSONDecodeError, websockets.ConnectionClosed):
            return
        await self._serve_peer(ws, peer, dialer=peer, name=str(msg.get("name", peer)))

    async def _dial(self, host: str, port: int) -> str | None:
        addr = f"{host}:{port}"
        if addr in self._dialing:
            return None
        self._dialing.add(addr)
        try:
            # proxy=None: LAN peers must be dialed directly, never via a system/corporate HTTP proxy
            ws = await asyncio.wait_for(websockets.connect(f"ws://{host}:{port}", max_size=self.max_size,
                                                           ping_interval=20, proxy=None), HANDSHAKE_TIMEOUT)
        except Exception as e:
            self._dialing.discard(addr)
            log.debug("dial %s failed: %s", addr, e)
            return None
        try:
            ch = json.loads(await asyncio.wait_for(ws.recv(), HANDSHAKE_TIMEOUT))
            peer = str(ch.get("device_id", ""))
            if ch.get("t") != "challenge" or peer == self.me:
                await ws.close()
                return None
            nonce_c = secrets.token_hex(16)
            await ws.send(json.dumps({"t": "auth", "nonce": nonce_c, "device_id": self.me,
                                      "name": self.engine.settings.device_name,
                                      "mac": self._mac("client", ch["nonce"], nonce_c, self.me)}))
            ok = json.loads(await asyncio.wait_for(ws.recv(), HANDSHAKE_TIMEOUT))
            if ok.get("t") != "ok" or ok.get("device_id") != peer or \
                    not hmac.compare_digest(str(ok.get("mac", "")), self._mac("server", nonce_c, ch["nonce"], peer)):
                log.warning("nearby device at %s failed to prove group membership", addr)
                await ws.close()
                return None
        except Exception as e:
            log.debug("handshake with %s failed: %s", addr, e)
            await ws.close()
            return None
        finally:
            self._dialing.discard(addr)
        self._addr_peer[addr] = peer
        asyncio.create_task(self._serve_peer(ws, peer, dialer=self.me, name=str(ok.get("name", peer))))
        return peer

    # ------------------------------------------------------------------ session
    async def _serve_peer(self, ws, peer: str, dialer: str, name: str) -> None:
        existing = self.peers.get(peer)
        if existing:
            if existing[1] == dialer:
                # Same side dialed again (e.g. the phone reconnecting after Wi-Fi blipped): the old
                # socket is probably half-dead, so the newer connection wins.
                await existing[0].close()
            else:
                # Both sides dialed each other; keep the connection dialed by the smaller id,
                # which both ends agree on without talking.
                preferred = min(self.me, peer)
                if existing[1] == preferred or dialer != preferred:
                    await ws.close()
                    return
                await existing[0].close()
        self.peers[peer] = (ws, dialer, name)
        log.info("nearby: connected to %s (%d device(s))", name, len(self.peers))
        try:
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("t") == "msg":
                    res = await asyncio.to_thread(self.engine.ingest_remote, msg)
                    if res.item and res.reason == "received":
                        log.info("⇣ nearby %s", res.item.preview(60))
                elif msg.get("t") == "ping":
                    await ws.send('{"t":"pong"}')
        except (websockets.ConnectionClosed, json.JSONDecodeError):
            pass
        finally:
            if self.peers.get(peer, (None,))[0] is ws:
                del self.peers[peer]
                log.info("nearby: %s disconnected", name)

    @staticmethod
    async def _safe_send(ws, data: str) -> None:
        try:
            await ws.send(data)
        except Exception:
            pass

    async def _static_dial_loop(self, addr: str) -> None:
        host, _, port = addr.rpartition(":")
        backoff = 2.0
        while True:
            known = self._addr_peer.get(addr)
            if known and known in self.peers:
                backoff = 2.0
            elif await self._dial(host, int(port)):
                backoff = 2.0
            else:
                backoff = min(backoff * 2, 30)
            await asyncio.sleep(backoff)

    # -------------------------------------------------------------------- mDNS
    async def _start_mdns(self) -> None:
        from zeroconf import ServiceStateChange
        from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

        self._zc = AsyncZeroconf()
        addrs = _local_ipv4s()
        info = AsyncServiceInfo(SERVICE, f"kopiboard-{self.me}.{SERVICE}", port=self.port,
                                parsed_addresses=addrs, properties={"g": self.group_tag, "d": self.me})
        await self._zc.async_register_service(info)

        def on_change(zeroconf, service_type, name, state_change):
            if state_change in (ServiceStateChange.Added, ServiceStateChange.Updated):
                asyncio.ensure_future(self._on_found(name))

        self._browser = AsyncServiceBrowser(self._zc.zeroconf, SERVICE, handlers=[on_change])
        log.info("advertising on mDNS (%s)", ", ".join(addrs) or "no IPv4")

    async def _on_found(self, name: str) -> None:
        from zeroconf.asyncio import AsyncServiceInfo
        info = AsyncServiceInfo(SERVICE, name)
        if not await info.async_request(self._zc.zeroconf, 3000):
            return
        props = {k.decode(): (v or b"").decode() for k, v in info.properties.items()}
        peer = props.get("d", "")
        if props.get("g") != self.group_tag or not peer or peer == self.me or peer in self.peers:
            return
        if self.me > peer:  # only the smaller id dials, so discovery doesn't create duplicates
            return
        for ip in info.parsed_addresses():
            if await self._dial(ip, info.port):
                break


def _local_ipv4s() -> list[str]:
    try:
        import ifaddr  # dependency of zeroconf
        ips = [ip.ip for a in ifaddr.get_adapters() for ip in a.ips
               if isinstance(ip.ip, str) and not ip.ip.startswith(("127.", "169.254."))]
        if ips:
            return ips
    except Exception:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # no packet is sent
            return [s.getsockname()[0]]
    except OSError:
        return []


def _is_private(ip: str) -> bool:
    import ipaddress
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    cgnat = ipaddress.ip_network("100.64.0.0/10")  # Tailscale
    return a.version == 4 and (a.is_private or a in cgnat) and not a.is_loopback and not a.is_link_local


def lan_addresses(port: int, limit: int = 4) -> list[str]:
    """This machine's reachable local addresses as "ip:port", best first (home Wi-Fi before VPNs)."""
    ips = [ip for ip in dict.fromkeys(_local_ipv4s()) if _is_private(ip)]
    rank = lambda ip: (0 if ip.startswith("192.168.") else 1 if ip.startswith("10.") else
                       2 if ip.startswith("172.") else 3)
    return [f"{ip}:{port}" for ip in sorted(ips, key=rank)[:limit]]
