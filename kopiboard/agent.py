"""Owns the network side of a running kopiboard: the relay client and the nearby (LAN) node.

Pairing from the GUI changes the group key while the agent is running, so the transports
have to be restartable without restarting the whole process. `reconfigure()` stops them and
starts whatever the current settings call for.
"""
from __future__ import annotations

import asyncio
import logging

from .engine import Engine

log = logging.getLogger("kopiboard.agent")


class Agent:
    def __init__(self, engine: Engine, sync: bool = True):
        self.engine = engine
        self.sync_enabled = sync
        self.client = None   # SyncClient | None
        self.lan = None      # LanNode | None
        self.errors: dict[str, str] = {}
        self._tasks: list[asyncio.Task] = []

    async def _guard(self, name: str, coro) -> None:
        """Run a transport; a failure in one (say the LAN port is taken) must not kill the others."""
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.errors[name] = f"{type(e).__name__}: {e}"
            log.error("%s failed: %s", name, e)

    async def start(self) -> None:
        s = self.engine.settings
        self.errors.clear()
        if not self.sync_enabled or not s.paired:
            return
        if s.use_relay:
            from .sync import SyncClient
            self.client = SyncClient(self.engine)
            self._tasks.append(asyncio.create_task(self._guard("relay", self.client.run())))
        if s.lan_enabled:
            from .lan import LanNode
            self.lan = LanNode(self.engine, port=s.lan_port, static_peers=s.static_peers,
                               discovery=s.lan_discovery)
            self._tasks.append(asyncio.create_task(self._guard("nearby", self.lan.run())))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self.lan:
            try:
                await self.lan.stop()
            except Exception as e:  # already half-down; nothing useful to do
                log.debug("lan stop: %s", e)
        self.engine.senders.pop("relay", None)
        self.engine.senders.pop("lan", None)
        self.client = self.lan = None

    async def reconfigure(self) -> None:
        await self.stop()
        await self.start()

    # ---- read by the UI
    @property
    def relay_connected(self) -> bool:
        return bool(self.client and self.client.connected)

    @property
    def nearby_names(self) -> list[str]:
        return self.lan.peer_names if self.lan else []
