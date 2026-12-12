"""File sharing between your devices.

A file travels as a series of sealed messages over the nearby (same Wi-Fi) connection, exactly
like clips: each chunk is encrypted with the group key, so nothing new is trusted.

    {"type": "file", "id": <transfer id>, "name", "size", "mime", "sha256", "chunks", "chunk": i,
     "data_b64": <up to CHUNK bytes>}

Every chunk carries the file's metadata, so the receiver needs no separate start/end messages and
chunks can arrive in any order or twice. The receiver writes chunks into a temp file at their
offset, and when all have arrived checks the SHA-256 of the whole file before moving it to the
Downloads folder. Partial transfers that stall for 10 minutes are thrown away.

Sending waits for each chunk to be written to the socket before sealing the next (backpressure),
so a large file never sits in memory. Files go over nearby connections only: the relay keeps a
small encrypted backlog for clips and isn't meant for bulk data.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import math
import mimetypes
import os
import re
import shutil
import threading
import time
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

log = logging.getLogger("kopiboard.files")

CHUNK = 512 * 1024
MAX_FILE = 4 * 1024 ** 3          # 4 GiB
STALL_SECONDS = 600
KEEP_FINISHED = 30                # transfers shown in the window


def default_download_dir() -> Path:
    d = Path.home() / "Downloads"
    return d if d.is_dir() else Path.home()


_UNSAFE = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')


def safe_name(name: str) -> str:
    """A received name can't escape the download folder or be a hidden/reserved name."""
    name = unicodedata.normalize("NFC", str(name or ""))
    name = name.replace("\\", "/").split("/")[-1]
    name = _UNSAFE.sub("_", name).strip().strip(".").strip()
    if not name or name.upper().split(".")[0] in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)),
                                                    *(f"LPT{i}" for i in range(10))}:
        name = "file"
    if len(name) > 180:
        stem, ext = os.path.splitext(name)
        name = stem[: 180 - len(ext[:20])] + ext[:20]
    return name


def unique_path(folder: Path, name: str) -> Path:
    p = folder / name
    if not p.exists():
        return p
    stem, ext = os.path.splitext(name)
    for i in range(1, 10_000):
        p = folder / f"{stem} ({i}){ext}"
        if not p.exists():
            return p
    return folder / f"{stem} ({uuid.uuid4().hex[:6]}){ext}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def chunk_count(size: int) -> int:
    return max(1, math.ceil(size / CHUNK))


@dataclass
class Transfer:
    id: str
    name: str
    size: int
    direction: str                 # "send" | "receive"
    device: str                    # receive: where it came from; send: where it's going
    done: int = 0                  # bytes
    status: str = "active"         # active | done | failed
    error: str = ""
    path: str | None = None        # receive: final location
    item_id: int | None = None
    started: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)

    def json(self) -> dict:
        return asdict(self)


@dataclass
class _Partial:
    transfer: Transfer
    sha256: str
    mime: str
    chunks: int
    tmp: Path
    received: set = field(default_factory=set)


class FileTransfers:
    def __init__(self, engine, download_dir: Path | None = None, incoming_dir: Path | None = None):
        self.engine = engine
        self.download_dir = Path(download_dir) if download_dir else default_download_dir()
        from .config import data_dir
        self.incoming_dir = Path(incoming_dir) if incoming_dir else data_dir() / "incoming"
        self.incoming_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._partials: dict[str, _Partial] = {}
        self.transfers: dict[str, Transfer] = {}
        # set by the agent: (envelope, only_device_ids|None) -> number of peers it was written to
        self.nearby_send: Callable[[dict, set | None], int] | None = None
        self.nearby_devices: Callable[[], list[dict]] | None = None
        self.on_change: Callable[[], None] | None = None
        self.version = 0  # bumped on every progress/status change; the window watches it

    # ------------------------------------------------------------------ status
    def list(self) -> list[dict]:
        with self._lock:
            items = sorted(self.transfers.values(), key=lambda t: t.started, reverse=True)
            return [t.json() for t in items]

    def _track(self, t: Transfer) -> None:
        with self._lock:
            self.transfers[t.id] = t
            finished = [x for x in self.transfers.values() if x.status != "active"]
            for old in sorted(finished, key=lambda x: x.updated)[:-KEEP_FINISHED]:
                self.transfers.pop(old.id, None)

    def _changed(self) -> None:
        self.version += 1
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass

    # ------------------------------------------------------------------ sending
    def send_file(self, path: Path, name: str | None = None, to: set | None = None,
                  delete_after: bool = False) -> Transfer:
        """Start sending in a background thread; returns the Transfer to poll."""
        path = Path(path)
        size = path.stat().st_size
        name = safe_name(name or path.name)
        names = {d["id"]: d["name"] for d in (self.nearby_devices() if self.nearby_devices else [])}
        target = ", ".join(names.get(i, i) for i in to) if to else ", ".join(names.values()) or "nearby devices"
        t = Transfer(id=uuid.uuid4().hex, name=name, size=size, direction="send", device=target)
        if size > MAX_FILE:
            t.status, t.error = "failed", "Files over 4 GB aren't supported"
        elif not self.engine.sealer:
            t.status, t.error = "failed", "This device isn't paired"
        elif not self.nearby_send or not names or (to and not (to & names.keys())):
            t.status, t.error = "failed", "No device nearby. File sharing works when both are on the same Wi-Fi"
        self._track(t)
        if t.status == "failed":
            if delete_after:
                path.unlink(missing_ok=True)
            self._changed()
            return t
        threading.Thread(target=self._send_worker, args=(t, path, to, delete_after), daemon=True,
                         name=f"send-{name}").start()
        self._changed()
        return t

    def _send_worker(self, t: Transfer, path: Path, to: set | None, delete_after: bool) -> None:
        try:
            digest = sha256_file(path)
            mime = mimetypes.guess_type(t.name)[0] or "application/octet-stream"
            n = chunk_count(t.size)
            sealer = self.engine.sealer
            s = self.engine.settings
            with open(path, "rb") as f:
                for i in range(n):
                    data = f.read(CHUNK)
                    payload = {"type": "file", "id": t.id, "name": t.name, "size": t.size, "mime": mime,
                               "sha256": digest, "chunks": n, "chunk": i,
                               "data_b64": base64.b64encode(data).decode(),
                               "ts": time.time(), "device": s.device_name, "device_id": s.device_id}
                    envelope = {"t": "msg", "id": f"{t.id}.{i}", "data": sealer.seal(payload)}
                    if not self.nearby_send(envelope, to):
                        raise ConnectionError("the device disconnected")
                    t.done = min(t.size, (i + 1) * CHUNK)
                    t.updated = time.time()
                    if i % 8 == 0:
                        self._changed()
            t.status = "done"
            log.info("⇡ sent file %s (%d bytes) to %s", t.name, t.size, t.device)
        except Exception as e:
            t.status, t.error = "failed", str(e) or type(e).__name__
            log.warning("sending %s failed: %s", t.name, t.error)
        finally:
            t.updated = time.time()
            if delete_after:
                path.unlink(missing_ok=True)
            self._changed()

    # ------------------------------------------------------------------ receiving
    def on_chunk(self, msg: dict) -> str:
        """Called by the engine for each decrypted file chunk. Returns a short status."""
        try:
            tid = str(msg["id"])
            size, chunks, i = int(msg["size"]), int(msg["chunks"]), int(msg["chunk"])
            digest = str(msg["sha256"]).lower()
            data = base64.b64decode(msg["data_b64"], validate=True)
        except (KeyError, ValueError, TypeError):
            return "bad chunk"
        if not (re.fullmatch(r"[0-9a-f]{8,64}", tid) and re.fullmatch(r"[0-9a-f]{64}", digest)):
            return "bad chunk"
        if not (0 <= size <= MAX_FILE and chunks == chunk_count(size) and 0 <= i < chunks):
            return "bad chunk"
        expected = CHUNK if i < chunks - 1 else size - CHUNK * (chunks - 1)
        if len(data) != expected:
            return "bad chunk"

        finished: _Partial | None = None
        with self._lock:
            self._expire_stalled()
            p = self._partials.get(tid)
            if p is None:
                if tid in self.transfers and self.transfers[tid].status != "active":
                    return "duplicate"  # already finished (e.g. a chunk arriving twice)
                t = Transfer(id=tid, name=safe_name(msg.get("name", "")), size=size, direction="receive",
                             device=str(msg.get("device") or "another device"))
                tmp = self.incoming_dir / f"{tid}.part"
                with open(tmp, "wb") as f:
                    f.truncate(size)
                p = _Partial(t, digest, str(msg.get("mime") or ""), chunks, tmp)
                self._partials[tid] = p
                self.transfers[tid] = t
            if i in p.received:
                return "duplicate"
            with open(p.tmp, "r+b") as f:
                f.seek(i * CHUNK)
                f.write(data)
            p.received.add(i)
            p.transfer.done = min(size, len(p.received) * CHUNK)
            p.transfer.updated = time.time()
            if len(p.received) == p.chunks:
                finished = self._partials.pop(tid)
        if finished:
            self._finish(finished)
            return "received"
        if len(p.received) % 8 == 1:
            self._changed()
        return "chunk"

    def _finish(self, p: _Partial) -> None:
        t = p.transfer
        try:
            if sha256_file(p.tmp) != p.sha256:
                raise ValueError("the file arrived damaged (checksum mismatch)")
            self.download_dir.mkdir(parents=True, exist_ok=True)
            final = unique_path(self.download_dir, t.name)
            shutil.move(str(p.tmp), final)
            t.path, t.status, t.done = str(final), "done", t.size
            from .store import content_hash
            item = self.engine.store.add(uid=t.id, kind="file", content=final.name,
                                         chash=content_hash("file", f"{p.sha256}:{final}".encode()),
                                         blob_path=str(final), source_device=t.device)
            t.item_id = item.id
            log.info("⇣ received file %s from %s → %s", final.name, t.device, final)
        except Exception as e:
            t.status, t.error = "failed", str(e)
            p.tmp.unlink(missing_ok=True)
            log.warning("receiving %s failed: %s", t.name, e)
        finally:
            t.updated = time.time()
            self._changed()

    def _expire_stalled(self) -> None:
        now = time.time()
        for tid, p in list(self._partials.items()):
            if now - p.transfer.updated > STALL_SECONDS:
                p.tmp.unlink(missing_ok=True)
                p.transfer.status, p.transfer.error = "failed", "stopped arriving"
                del self._partials[tid]
