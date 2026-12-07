"""WebSocket sync client: reconnects with backoff, catches up from the relay buffer."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import random

import websockets

from .config import data_dir
from .crypto import relay_token
from .engine import Engine

log = logging.getLogger("kopiboard.sync")


class SyncClient:
    def __init__(self, engine: Engine, max_size: int = 16 * 1024 * 1024):
        self.engine = engine
        self.max_size = max_size
        self.connected = False
        self.peers = 0
        self._queue: asyncio.Queue[dict] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._seq_path = data_dir() / "last_seq"

    # thread-safe: called from the clipboard watcher thread
    def send(self, envelope: dict) -> None:
        if self._loop and self._queue:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, envelope)

    def _last_seq(self) -> int:
        try:
            return int(self._seq_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0

    def _save_seq(self, seq: int) -> None:
        if seq > self._last_seq():
            self._seq_path.write_text(str(seq), encoding="utf-8")

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(maxsize=500)
        self.engine.add_sender("relay", self.send)
        s = self.engine.settings
        token = relay_token(base64.b64decode(s.group_key_b64))
        url = s.relay_url.rstrip("/") + "/ws"
        backoff = 1.0
        while True:
            try:
                async with websockets.connect(url, max_size=self.max_size, ping_interval=20) as ws:
                    await ws.send(json.dumps({"t": "auth", "token": token, "since": self._last_seq()}))
                    hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                    if hello.get("t") != "ok":
                        raise ConnectionError(f"relay refused: {hello}")
                    self.connected, self.peers, backoff = True, hello.get("peers", 1), 1.0
                    log.info("connected to relay (room %s, %d device(s) online)", hello.get("room"), self.peers)
                    await asyncio.gather(self._reader(ws), self._writer(ws))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("relay connection lost: %s (retry in %.0fs)", e, backoff)
            self.connected = False
            await asyncio.sleep(backoff + random.random())
            backoff = min(backoff * 2, 60)

    async def _reader(self, ws) -> None:
        async for raw in ws:
            msg = json.loads(raw)
            t = msg.get("t")
            if t == "msg":
                res = await asyncio.to_thread(self.engine.ingest_remote, msg)
                if res.item:
                    log.info("⇣ %s", res.item.preview(60))
                self._save_seq(int(msg.get("seq", 0)))
            elif t == "ack":
                self._save_seq(int(msg.get("seq", 0)))
            elif t == "error":
                log.warning("relay error: %s", msg.get("error"))

    async def _writer(self, ws) -> None:
        assert self._queue is not None
        while True:
            env = await self._queue.get()
            try:
                await ws.send(json.dumps(env))
            except Exception:
                self._queue.put_nowait(env)  # retry after reconnect
                raise
