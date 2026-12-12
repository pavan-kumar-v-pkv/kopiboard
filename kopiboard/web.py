"""Local-only search UI and JSON API on 127.0.0.1. Never bind this to a public interface."""
from __future__ import annotations

import asyncio
import base64
import time
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse

from . import autostart, qr
from .config import MODES, apply_mode, current_mode, reset_sync_cursor, save_settings
from .crypto import PairingInfo, new_group_key
from .engine import Engine
from .lan import lan_addresses
from .search import search


def create_app(engine: Engine, sync=None, lan=None, agent=None) -> FastAPI:
    app = FastAPI(title="kopiboard", docs_url=None, redoc_url=None)
    store = engine.store
    port = engine.settings.ui_port
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", "testserver"}

    @app.middleware("http")
    async def local_only(request, call_next):
        # Host check blocks DNS-rebinding; the custom header on writes forces a CORS preflight,
        # so a random web page can't trigger copy/delete against this local server.
        from fastapi.responses import JSONResponse
        if request.headers.get("host") not in allowed_hosts:
            return JSONResponse({"error": "forbidden host"}, status_code=403)
        if request.method in ("POST", "DELETE", "PUT") and request.headers.get("x-kopiboard") != "1":
            return JSONResponse({"error": "missing x-kopiboard header"}, status_code=403)
        return await call_next(request)

    def item_json(it, score=None, via=None):
        d = {"id": it.id, "kind": it.kind, "preview": it.preview(300), "content": it.content,
             "created_at": it.created_at, "source": it.source_device, "masked": it.masked,
             "pinned": it.pinned, "has_image": it.kind == "image" and bool(it.blob_path),
             "score": score, "via": via}
        if it.kind == "file":
            p = Path(it.blob_path) if it.blob_path else None
            d["file"] = {"name": it.content, "exists": bool(p and p.exists()),
                         "size": p.stat().st_size if p and p.exists() else None}
        return d

    @app.get("/", response_class=HTMLResponse)
    def index():
        return (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")

    @app.get("/api/events")
    async def events(request: Request, once: bool = False):
        """Server-sent events: one message whenever the clip list changes (new clip from any device,
        OCR text arriving, pin, delete), so the window updates without a reload."""
        def current():
            return f"{store.revision}:{engine.files.version}"

        async def stream():
            last = current()
            yield f"retry: 2000\ndata: {last}\n\n"
            idle = 0.0
            while not once:
                await asyncio.sleep(0.3)
                if await request.is_disconnected():
                    return
                if current() != last:
                    last, idle = current(), 0.0
                    yield f"data: {last}\n\n"
                else:
                    idle += 0.3
                    if idle >= 15:  # keep-alive so proxies and sleep/wake don't silently drop it
                        idle = 0.0
                        yield ": ping\n\n"
        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    @app.get("/api/search")
    def api_search(q: str = "", k: int = 25, mode: str = "hybrid"):
        if not q.strip():
            return {"parsed": None, "results": [item_json(i) for i in store.recent(k)]}
        t0 = time.perf_counter()
        pq, hits = search(store, q, k=k, mode=mode)
        return {"parsed": {"text": pq.text, "kind": pq.kind, "since": pq.since, "until": pq.until,
                           "notes": pq.notes},
                "took_ms": round((time.perf_counter() - t0) * 1000, 1),
                "results": [item_json(h.item, round(h.score, 5), h.via) for h in hits]}

    @app.get("/api/items/{item_id}/image")
    def image(item_id: int):
        it = store.get(item_id)
        if not it or not it.blob_path or not Path(it.blob_path).exists():
            raise HTTPException(404)
        return FileResponse(it.blob_path, media_type="image/png")

    # ------------------------------------------------------------- file sharing
    @app.get("/api/devices")
    def nearby_devices():
        return {"devices": engine.files.nearby_devices() if engine.files.nearby_devices else []}

    @app.get("/api/transfers")
    def transfers():
        return {"transfers": engine.files.list(), "download_dir": str(engine.files.download_dir)}

    @app.post("/api/files")
    async def send_file(request: Request, name: str, to: str = ""):
        """Raw request body = the file. Streamed to disk, then sent in the background."""
        from .files import MAX_FILE, safe_name
        out_dir = engine.files.incoming_dir / "outgoing"
        out_dir.mkdir(parents=True, exist_ok=True)
        tmp = out_dir / f"{time.time_ns()}-{safe_name(name)}"
        size = 0
        try:
            with open(tmp, "wb") as f:
                async for block in request.stream():
                    size += len(block)
                    if size > MAX_FILE:
                        raise HTTPException(413, "Files over 4 GB aren't supported")
                    f.write(block)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        t = engine.files.send_file(tmp, name=name, to={to} if to else None, delete_after=True)
        if t.status == "failed":
            raise HTTPException(409, t.error)
        return t.json()

    @app.post("/api/items/{item_id}/reveal")
    def reveal(item_id: int):
        it = store.get(item_id)
        if not it or it.kind != "file" or not it.blob_path or not Path(it.blob_path).exists():
            raise HTTPException(404, "The file is no longer there")
        _reveal(Path(it.blob_path))
        return {"ok": True}

    @app.post("/api/items/{item_id}/copy")
    def copy(item_id: int):
        it = store.get(item_id)
        if not it:
            raise HTTPException(404)
        if it.masked:
            raise HTTPException(400, "masked secrets can't be copied back")
        if it.kind == "file":
            raise HTTPException(400, "files are opened from the Downloads folder")
        if engine.apply_to_clipboard:
            if it.kind == "image" and it.blob_path:
                engine.apply_to_clipboard("image", Path(it.blob_path).read_bytes())
            else:
                engine.apply_to_clipboard("text", it.content)
        return {"ok": True}

    @app.post("/api/items/{item_id}/pin")
    def pin(item_id: int, pinned: bool = True):
        store.set_pinned(item_id, pinned)
        return {"ok": True}

    @app.delete("/api/items/{item_id}")
    def delete(item_id: int):
        store.delete(item_id)
        return {"ok": True}

    # ------------------------------------------------------------- pairing and devices
    settings = engine.settings

    def relay_client():
        return agent.client if agent else sync

    def lan_node():
        return agent.lan if agent else lan

    async def apply_changes():
        """Persist settings and restart the transports so the change takes effect immediately."""
        save_settings(settings)
        if agent:
            await agent.reconfigure()

    def clean_relay(value) -> str | None:
        value = (value or "").strip()
        if not value:
            return None
        if not value.startswith(("ws://", "wss://")):
            raise HTTPException(400, "The relay address must start with ws:// or wss://")
        return value.rstrip("/")

    def clean_name(value) -> str | None:
        value = " ".join((value or "").split())[:60]
        return value or None

    def addresses():
        return lan_addresses(settings.lan_port) if settings.lan_enabled else []

    def pairing_response():
        code = PairingInfo(settings.relay_url or "", base64.b64decode(settings.group_key_b64),
                           hosts=addresses()).encode()
        return {"code": code, "qr": qr.svg_for(code)}

    @app.get("/api/pairing")
    def pairing_state():
        return {"paired": settings.paired, "relay_url": settings.relay_url, "mode": current_mode(settings),
                "device_name": settings.device_name, "static_peers": settings.static_peers,
                "addresses": addresses(),
                "qr_available": qr.svg_for("x") is not None}

    @app.post("/api/pairing/code")
    def pairing_code():
        if not settings.paired:
            raise HTTPException(400, "This device isn't in a group yet")
        return pairing_response()

    @app.post("/api/pairing/create")
    async def pairing_create(payload: dict = Body(default_factory=dict)):
        if settings.paired and not payload.get("replace"):
            raise HTTPException(409, "Already in a group")
        name = clean_name(payload.get("device_name"))
        settings.relay_url = clean_relay(payload.get("relay"))
        settings.group_key_b64 = base64.b64encode(new_group_key()).decode()
        if name:
            settings.device_name = name
        reset_sync_cursor()
        await apply_changes()
        return pairing_response()

    @app.post("/api/pairing/join")
    async def pairing_join(payload: dict = Body(default_factory=dict)):
        if settings.paired and not payload.get("replace"):
            raise HTTPException(409, "Already in a group")
        try:
            info = PairingInfo.decode(payload.get("code") or "")
        except Exception:
            raise HTTPException(400, "That doesn't look like a kopiboard pairing code. "
                                     "It should start with kopiboard1:")
        name = clean_name(payload.get("device_name"))
        settings.relay_url = info.relay_url or None
        settings.group_key_b64 = base64.b64encode(info.key).decode()
        mine = set(addresses())
        settings.static_peers = list(dict.fromkeys(settings.static_peers + [h for h in info.hosts if h not in mine]))
        if name:
            settings.device_name = name
        reset_sync_cursor()
        await apply_changes()
        return {"ok": True}

    @app.post("/api/pairing/unpair")
    async def pairing_unpair():
        settings.relay_url = settings.group_key_b64 = None
        reset_sync_cursor()
        await apply_changes()
        return {"ok": True}

    @app.post("/api/settings")
    async def update_settings(payload: dict = Body(default_factory=dict)):
        if "device_name" in payload:
            name = clean_name(payload["device_name"])
            if not name:
                raise HTTPException(400, "Name can't be empty")
            settings.device_name = name
        if "mode" in payload:
            if payload["mode"] not in MODES:
                raise HTTPException(400, f"mode must be one of {', '.join(MODES)}")
            apply_mode(settings, payload["mode"])
        await apply_changes()
        return {"ok": True, "mode": current_mode(settings)}

    @app.post("/api/peers")
    async def add_peer(payload: dict = Body(default_factory=dict)):
        addr = (payload.get("address") or "").strip()
        if not addr or " " in addr:
            raise HTTPException(400, "Enter an address like 100.101.42.7 or 100.101.42.7:8766")
        if ":" not in addr:
            addr += f":{settings.lan_port}"
        if addr not in settings.static_peers:
            settings.static_peers.append(addr)
        await apply_changes()
        return {"static_peers": settings.static_peers}

    @app.delete("/api/peers")
    async def remove_peer(address: str):
        settings.static_peers = [p for p in settings.static_peers if p != address]
        await apply_changes()
        return {"static_peers": settings.static_peers}

    @app.get("/api/autostart")
    def autostart_state():
        try:
            return {"enabled": autostart.is_enabled()}
        except Exception:
            return {"enabled": False}

    @app.post("/api/autostart")
    def autostart_set(payload: dict = Body(default_factory=dict)):
        try:
            if payload.get("enabled"):
                detail = autostart.enable()
            else:
                autostart.disable()
                detail = "removed"
        except Exception as e:
            raise HTTPException(500, f"Couldn't change startup settings: {e}")
        return {"enabled": autostart.is_enabled(), "detail": detail}

    @app.get("/api/metrics")
    def metrics():
        m = engine.metrics
        client, node = relay_client(), lan_node()
        return {**store.stats(), **{k: v for k, v in m.__dict__.items()},
                "avg_ocr_ms": round(m.ocr_ms_total / m.ocr_runs, 1) if m.ocr_runs else None,
                "relay_connected": bool(client and client.connected), "paired": settings.paired,
                "relay_configured": settings.use_relay,
                "relay_peers": client.peers if client and client.connected else 0,
                "nearby_devices": node.peer_names if node else [],
                "errors": dict(agent.errors) if agent else {},
                "device": settings.device_name, "device_id": settings.device_id}

    return app


def _reveal(path: Path) -> None:
    """Show the file in Finder / Explorer / the file manager."""
    import platform
    import subprocess
    system = platform.system()
    if system == "Darwin":
        subprocess.Popen(["open", "-R", str(path)])
    elif system == "Windows":
        subprocess.Popen(["explorer", "/select,", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])
