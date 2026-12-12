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
        files = engine.files
        files.nearby_send = lambda env, only=None: self.lan.send_blocking(env, only) if self.lan else 0
        files.nearby_devices = lambda: self.lan.devices() if self.lan else []
        self.sync_enabled = sync
        self.client = None   # SyncClient | None
        self.lan = None      # LanNode | None
        self.errors: dict[str, str] = {}
        self._tasks: list[asyncio.Task] = []

    RETRY_SECONDS = 10

    async def _guard(self, name: str, make) -> None:
        """Run a transport and keep it alive. A failure in one (say its port is briefly taken by a
        copy that is shutting down) must not kill the others, and must not leave it dead for good:
        retry until it comes up."""
        while True:
            node = make()
            task = asyncio.ensure_future(node.run())
            try:
                done, _ = await asyncio.wait({task}, timeout=2)
                if not done:  # came up fine: clear any error from an earlier attempt
                    self.errors.pop(name, None)
                await task
                return
            except asyncio.CancelledError:
                task.cancel()
                raise
            except Exception as e:
                self.errors[name] = f"{type(e).__name__}: {e}"
                log.error("%s failed: %s (retrying in %ss)", name, e, self.RETRY_SECONDS)
                stop = getattr(node, "stop", None)
                if stop:
                    try:
                        await stop()
                    except Exception:
                        pass
            await asyncio.sleep(self.RETRY_SECONDS)

    async def start(self) -> None:
        s = self.engine.settings
        self.errors.clear()
        if not self.sync_enabled or not s.paired:
            return
        if s.use_relay:
            from .sync import SyncClient

            def make_client():
                self.client = SyncClient(self.engine)
                return self.client
            self._tasks.append(asyncio.create_task(self._guard("relay", make_client)))
        if s.lan_enabled:
            from .lan import LanNode

            def make_lan():
                self.lan = LanNode(self.engine, port=s.lan_port, static_peers=s.static_peers,
                                   discovery=s.lan_discovery)
                return self.lan
            self._tasks.append(asyncio.create_task(self._guard("nearby", make_lan)))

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
