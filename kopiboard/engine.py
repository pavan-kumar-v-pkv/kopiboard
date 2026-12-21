"""The ingest pipeline. Every clip, local or remote, goes through here.

local copy ──► secret guard ──► history (+OCR for images) ──► seal ──► relay
remote msg ──► open (decrypt+verify) ──► secret guard ──► history ──► write to clipboard
"""
from __future__ import annotations

import base64
import io
import logging
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import secret_guard
from .config import Settings, data_dir
from .crypto import Sealer, new_message_id
from .store import Item, Store, content_hash

log = logging.getLogger("kopiboard.engine")

MAX_TEXT_CHARS = 1_000_000


@dataclass
class IngestResult:
    item: Item | None
    synced: bool
    reason: str = ""


@dataclass
class Metrics:
    """Cheap in-process counters, exposed at /api/metrics for the dashboard and debugging."""
    copied_local: int = 0
    received_remote: int = 0
    sent: int = 0
    blocked_secret: int = 0
    blocked_concealed: int = 0
    decrypt_failures: int = 0
    duplicates: int = 0          # same clip arriving via both nearby and relay paths
    stale_not_applied: int = 0   # remote clips older than the handoff window
    ocr_runs: int = 0
    ocr_ms_total: float = 0.0
    last_sync_latency_ms: float | None = None
    started_at: float = field(default_factory=time.time)


class Engine:
    def __init__(self, settings: Settings, store: Store, blob_dir: Path | None = None,
                 ocr: Callable[[Path], str] | None = None):
        self.settings = settings
        self.store = store
        self.blob_dir = blob_dir or (data_dir() / "blobs")
        self.blob_dir.mkdir(parents=True, exist_ok=True)
        self._ocr = ocr
        self._ocr_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ocr")
        self.metrics = Metrics()
        # transports: name -> fn(envelope) -> bool (relay and/or nearby LAN)
        self.senders: dict[str, Callable[[dict], object]] = {}
        self._seen: OrderedDict[str, None] = OrderedDict()
        from .files import FileTransfers
        self.files = FileTransfers(self, download_dir=Path(settings.download_dir) if settings.download_dir else None,
                                   incoming_dir=self.blob_dir.parent / "incoming")
        self.apply_to_clipboard: Callable[[str, bytes | str], None] | None = None  # set by watcher
        self._lock = threading.Lock()

    def add_sender(self, name: str, fn: Callable[[dict], object]) -> None:
        self.senders[name] = fn

    @property
    def send(self):  # backwards-compatible single-sender setter
        return self.senders.get("default")

    @send.setter
    def send(self, fn):
        if fn is None:
            self.senders.pop("default", None)
        else:
            self.senders["default"] = fn

    def _mark_seen(self, msg_id: str) -> bool:
        """True if this message id was already processed (arrived via another path)."""
        if msg_id in self._seen:
            return True
        self._seen[msg_id] = None
        if len(self._seen) > 5000:
            self._seen.popitem(last=False)
        return False

    @property
    def sealer(self) -> Sealer | None:
        if not self.settings.group_key_b64:
            return None
        return Sealer(base64.b64decode(self.settings.group_key_b64))

    # ------------------------------------------------------------------ local
    def ingest_local_text(self, text: str, concealed: bool = False) -> IngestResult:
        if not text or not text.strip():
            return IngestResult(None, False, "empty")
        if concealed:
            self.metrics.blocked_concealed += 1
            return IngestResult(None, False, "concealed by source app")
        text = text[:MAX_TEXT_CHARS]
        self.metrics.copied_local += 1
        findings = secret_guard.scan(text)
        if findings:
            self.metrics.blocked_secret += 1
            kinds = sorted({f.kind for f in findings})
            log.info("secret detected (%s): not syncing", ", ".join(kinds))
            item = None
            if self.settings.store_secrets:
                masked = secret_guard.mask(text, findings)
                item = self.store.add(uid=new_message_id(), kind="text", content=masked,
                                      chash=content_hash("text", text.encode()),
                                      source_device=self.settings.device_name, masked=True)
            return IngestResult(item, False, "secret: " + ", ".join(kinds))

        uid = new_message_id()
        item = self.store.add(uid=uid, kind="text", content=text, chash=content_hash("text", text.encode()),
                              source_device=self.settings.device_name)
        synced = self._send({"type": "clip", "id": uid, "kind": "text", "text": text})
        return IngestResult(item, synced)

    def ingest_local_image(self, png: bytes, concealed: bool = False) -> IngestResult:
        if concealed:
            self.metrics.blocked_concealed += 1
            return IngestResult(None, False, "concealed by source app")
        self.metrics.copied_local += 1
        chash = content_hash("image", png)
        if self.store.has_hash(chash):  # same image re-copied: bump, don't resend
            item = self.store.add(uid=new_message_id(), kind="image", content="", chash=chash)
            return IngestResult(item, False, "duplicate")
        uid = new_message_id()
        item = self._store_image(uid, png, chash, self.settings.device_name)
        synced = False
        if self.settings.sync_images:
            # Retina screenshots are often >8 MB; shrink them for the phone instead of dropping them
            small = shrink_png(png, self.settings.max_image_bytes)
            if small is not None:
                synced = self._send({"type": "clip", "id": uid, "kind": "image", "mime": "image/png",
                                     "image_b64": base64.b64encode(small).decode()})
        return IngestResult(item, synced, "" if synced else "image not synced (size/setting/unpaired)")

    def _store_image(self, uid: str, png: bytes, chash: str, source: str | None) -> Item:
        path = self.blob_dir / f"{chash[:24]}.png"
        path.write_bytes(png)
        item = self.store.add(uid=uid, kind="image", content="", chash=chash, blob_path=str(path),
                              source_device=source)
        if self._ocr:
            self._ocr_pool.submit(self._run_ocr, item.id, path)
        return item

    def _run_ocr(self, item_id: int, path: Path) -> None:
        t0 = time.perf_counter()
        try:
            text = self._ocr(path) or ""
        except Exception as e:  # OCR must never take the agent down
            log.warning("ocr failed: %s", e)
            return
        self.metrics.ocr_runs += 1
        self.metrics.ocr_ms_total += (time.perf_counter() - t0) * 1000
        if text.strip():
            if secret_guard.contains_secret(text):  # screenshot of a key: index masked text only
                text = secret_guard.mask(text)
            self.store.update_content(item_id, text)

    def _send(self, payload: dict) -> bool:
        sealer = self.sealer
        if not (self.senders and sealer):
            return False
        payload = {**payload, "ts": time.time(), "device": self.settings.device_name,
                   "device_id": self.settings.device_id}
        envelope = {"t": "msg", "id": payload["id"], "data": sealer.seal(payload)}
        self._mark_seen(payload["id"])
        delivered = False
        for name, fn in list(self.senders.items()):
            try:
                ok = fn(envelope)
            except Exception as e:
                log.warning("send via %s failed: %s", name, e)
                continue
            delivered = delivered or ok is not False  # relay queues (None); LAN reports peers
        if delivered:
            self.metrics.sent += 1
        return delivered

    def _should_apply(self, msg: dict) -> bool:
        """Universal-clipboard handoff window: only fresh clips replace what's on your clipboard.
        Older ones (e.g. relay backlog after the laptop wakes up) go to history only."""
        window = self.settings.apply_window_seconds
        ts = msg.get("ts")
        if not window or not isinstance(ts, (int, float)):
            return True
        if time.time() - ts > window:
            self.metrics.stale_not_applied += 1
            return False
        return True

    # ----------------------------------------------------------------- remote
    def ingest_remote(self, envelope: dict) -> IngestResult:
        sealer = self.sealer
        if not sealer:
            return IngestResult(None, False, "not paired")
        try:
            msg = sealer.open(envelope["data"])
        except (ValueError, KeyError):
            self.metrics.decrypt_failures += 1
            return IngestResult(None, False, "decrypt failed")
        if msg.get("device_id") == self.settings.device_id:
            return IngestResult(None, False, "ignored")
        if msg.get("type") == "file":
            # chunks dedupe themselves (by transfer id + index); keep them out of the clip LRU
            status = self.files.on_chunk(msg)
            item = None
            if status == "received":
                t = self.files.transfers.get(str(msg.get("id")))
                item = self.store.get(t.item_id) if t and t.item_id else None
            return IngestResult(item, False, status)
        if msg.get("type") != "clip":
            return IngestResult(None, False, "ignored")
        if self._mark_seen(str(msg.get("id", ""))):
            self.metrics.duplicates += 1
            return IngestResult(self.store.get_by_uid(str(msg.get("id"))), False, "duplicate")
        self.metrics.received_remote += 1
        if isinstance(msg.get("ts"), (int, float)):
            self.metrics.last_sync_latency_ms = max(0.0, (time.time() - msg["ts"]) * 1000)
        source = msg.get("device") or "remote"

        if msg.get("kind") == "text":
            text = str(msg.get("text", ""))[:MAX_TEXT_CHARS]
            if secret_guard.contains_secret(text):  # defence in depth if a peer runs old rules
                self.metrics.blocked_secret += 1
                return IngestResult(None, False, "secret from peer dropped")
            item = self.store.add(uid=msg["id"], kind="text", content=text,
                                  chash=content_hash("text", text.encode()), source_device=source)
            if self.apply_to_clipboard and self._should_apply(msg):
                self.apply_to_clipboard("text", text)
            return IngestResult(item, False, "received")

        if msg.get("kind") == "image":
            png = base64.b64decode(msg.get("image_b64", ""))
            if not png or len(png) > self.settings.max_image_bytes or not _is_png(png):
                return IngestResult(None, False, "bad image")
            item = self._store_image(msg["id"], png, content_hash("image", png), source)
            if self.apply_to_clipboard and self._should_apply(msg):
                self.apply_to_clipboard("image", png)
            return IngestResult(item, False, "received")
        return IngestResult(None, False, "unknown kind")

    def close(self):
        self._ocr_pool.shutdown(wait=False, cancel_futures=True)


def _is_png(data: bytes) -> bool:
    return data[:8] == b"\x89PNG\r\n\x1a\n"


def shrink_png(png: bytes, limit: int) -> bytes | None:
    """Return png unchanged if it fits, else a downscaled copy under limit (None if impossible)."""
    if len(png) <= limit:
        return png
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(png))
        img.load()
        scale = 0.8
        for _ in range(8):
            w, h = max(1, int(img.width * scale)), max(1, int(img.height * scale))
            out = to_png(img.resize((w, h), Image.LANCZOS))
            if len(out) <= limit:
                return out
            scale *= 0.8
    except Exception:
        log.exception("could not shrink image for sync")
    return None


def to_png(image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
