"""Local-only search UI and JSON API on 127.0.0.1. Never bind this to a public interface."""
from __future__ import annotations

import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse

from .engine import Engine
from .search import search


def create_app(engine: Engine, sync=None, lan=None) -> FastAPI:
    app = FastAPI(title="clipmind", docs_url=None, redoc_url=None)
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
        if request.method in ("POST", "DELETE", "PUT") and request.headers.get("x-clipmind") != "1":
            return JSONResponse({"error": "missing x-clipmind header"}, status_code=403)
        return await call_next(request)

    def item_json(it, score=None, via=None):
        return {"id": it.id, "kind": it.kind, "preview": it.preview(300), "content": it.content,
                "created_at": it.created_at, "source": it.source_device, "masked": it.masked,
                "pinned": it.pinned, "has_image": bool(it.blob_path), "score": score, "via": via}

    @app.get("/", response_class=HTMLResponse)
    def index():
        return (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")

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

    @app.post("/api/items/{item_id}/copy")
    def copy(item_id: int):
        it = store.get(item_id)
        if not it:
            raise HTTPException(404)
        if it.masked:
            raise HTTPException(400, "masked secrets can't be copied back")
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

    @app.get("/api/metrics")
    def metrics():
        m = engine.metrics
        return {**store.stats(), **{k: v for k, v in m.__dict__.items()},
                "avg_ocr_ms": round(m.ocr_ms_total / m.ocr_runs, 1) if m.ocr_runs else None,
                "relay_connected": bool(sync and sync.connected), "paired": engine.settings.paired,
                "nearby_devices": lan.peer_names if lan else [],
                "device": engine.settings.device_name}

    return app
