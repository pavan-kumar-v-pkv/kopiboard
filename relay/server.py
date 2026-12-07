"""Zero-knowledge relay.

It forwards opaque ciphertext between the devices of a group and keeps a short buffer
so a device that was asleep catches up. It never has the key, so it can't read clips,
and Poly1305 means it can't forge or alter them either.

Wire protocol (JSON over WebSocket at /ws):
  client → {"t":"auth","token":<hex>,"since":<seq|0>}
  relay  → {"t":"ok","room":<room id prefix>,"peers":<n>,"seq":<latest>}
  relay  → {"t":"msg","seq":n,"id":..,"data":<sealed>}      (backlog after auth, then live)
  client → {"t":"msg","id":..,"data":<sealed>}
  relay  → {"t":"ack","id":..,"seq":n}
  client ↔ {"t":"ping"} / {"t":"pong"}

Run:  kopiboard-relay --host 0.0.0.0 --port 8787   (or docker, see relay/Dockerfile)
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
import time
from collections import deque
from dataclasses import dataclass, field

from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

log = logging.getLogger("kopiboard.relay")

BUFFER_SIZE = int(os.environ.get("RELAY_BUFFER", "50"))         # messages kept per room
BUFFER_TTL = float(os.environ.get("RELAY_TTL", str(24 * 3600)))  # seconds
MAX_MSG_BYTES = int(os.environ.get("RELAY_MAX_BYTES", str(12 * 1024 * 1024)))
RATE_PER_MIN = int(os.environ.get("RELAY_RATE", "120"))
MAX_PEERS = int(os.environ.get("RELAY_MAX_PEERS", "10"))
TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass
class Room:
    peers: set = field(default_factory=set)
    buffer: deque = field(default_factory=lambda: deque(maxlen=BUFFER_SIZE))
    seq: int = 0
    last_active: float = field(default_factory=time.time)

    def prune(self):
        cutoff = time.time() - BUFFER_TTL
        while self.buffer and self.buffer[0]["_ts"] < cutoff:
            self.buffer.popleft()


rooms: dict[str, Room] = {}
stats = {"connections": 0, "messages": 0, "bytes": 0, "rejected": 0, "started": time.time()}


def room_id(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:32]


async def _janitor():
    """Drop expired backlog and idle rooms so a long-running relay doesn't grow forever."""
    while True:
        await asyncio.sleep(600)
        cutoff = time.time() - BUFFER_TTL
        for rid, room in list(rooms.items()):
            room.prune()
            if not room.peers and (not room.buffer or room.last_active < cutoff):
                rooms.pop(rid, None)


@asynccontextmanager
async def lifespan(_app):
    task = asyncio.create_task(_janitor())
    yield
    task.cancel()


app = FastAPI(title="kopiboard relay", docs_url=None, redoc_url=None, lifespan=lifespan)


@app.get("/health")
async def health():
    return {"ok": True, "rooms": len(rooms), "peers": sum(len(r.peers) for r in rooms.values()),
            "messages": stats["messages"], "bytes": stats["bytes"], "rejected": stats["rejected"],
            "uptime_s": int(time.time() - stats["started"])}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    try:
        first = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=10))
    except Exception:
        await ws.close(code=4400)
        return
    token = str(first.get("token", ""))
    if first.get("t") != "auth" or not TOKEN_RE.match(token):
        stats["rejected"] += 1
        await ws.close(code=4401)
        return

    rid = room_id(token)
    room = rooms.setdefault(rid, Room())
    if len(room.peers) >= MAX_PEERS:
        stats["rejected"] += 1
        await ws.close(code=4429)
        return
    room.peers.add(ws)
    room.prune()
    stats["connections"] += 1
    since = int(first.get("since") or 0)
    await ws.send_text(json.dumps({"t": "ok", "room": rid[:8], "peers": len(room.peers), "seq": room.seq}))
    for m in list(room.buffer):
        if m["seq"] > since:
            await ws.send_text(json.dumps({k: v for k, v in m.items() if not k.startswith("_")}))

    window_start, count = time.time(), 0
    try:
        while True:
            raw = await ws.receive_text()
            if len(raw) > MAX_MSG_BYTES:
                stats["rejected"] += 1
                await ws.send_text(json.dumps({"t": "error", "error": "too_large"}))
                continue
            msg = json.loads(raw)
            if msg.get("t") == "ping":
                await ws.send_text('{"t":"pong"}')
                continue
            if msg.get("t") != "msg" or not isinstance(msg.get("data"), str):
                continue
            now = time.time()
            if now - window_start > 60:
                window_start, count = now, 0
            count += 1
            if count > RATE_PER_MIN:
                stats["rejected"] += 1
                await ws.send_text(json.dumps({"t": "error", "error": "rate_limited"}))
                continue

            room.seq += 1
            room.last_active = now
            out = {"t": "msg", "seq": room.seq, "id": str(msg.get("id", ""))[:32], "data": msg["data"]}
            room.buffer.append({**out, "_ts": now})
            stats["messages"] += 1
            stats["bytes"] += len(raw)
            text = json.dumps(out)
            dead = []
            for peer in list(room.peers):
                if peer is ws:
                    continue
                try:
                    await peer.send_text(text)
                except Exception:
                    dead.append(peer)
            for d in dead:
                room.peers.discard(d)
            await ws.send_text(json.dumps({"t": "ack", "id": out["id"], "seq": room.seq}))
    except (WebSocketDisconnect, RuntimeError, json.JSONDecodeError):
        pass
    finally:
        room.peers.discard(ws)
        if not room.peers and not room.buffer:
            rooms.pop(rid, None)


def main():
    import uvicorn
    p = argparse.ArgumentParser(description="kopiboard zero-knowledge relay")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8787")))
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO)
    uvicorn.run(app, host=a.host, port=a.port, ws_max_size=MAX_MSG_BYTES + 1024, log_level="info")


if __name__ == "__main__":
    main()
