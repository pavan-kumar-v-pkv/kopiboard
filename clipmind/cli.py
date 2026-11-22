"""clipmind command line.

  clipmind init --relay ws://my-server:8787   create a device group, print the pairing code
  clipmind join <code>                        add this device to the group
  clipmind run                                watch clipboard + sync + local UI at 127.0.0.1:8765
  clipmind search "docker command last tuesday"
  clipmind history
"""
from __future__ import annotations

import asyncio
import base64
import logging
from datetime import datetime

import typer

from .config import data_dir, load_settings, save_settings
from .crypto import PairingInfo, new_group_key

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Encrypted cross-device clipboard with memory.")


def _store():
    from .store import Store
    s = load_settings()
    return s, Store(data_dir() / "history.db", history_limit=s.history_limit)


def _print_pairing(code: str):
    typer.echo("\nPairing code (treat it like a password; it contains the group key):\n")
    typer.secho(code, bold=True)
    try:
        import qrcode  # optional
        qr = qrcode.QRCode(border=1)
        qr.add_data(code)
        qr.print_ascii(invert=True)
    except ImportError:
        typer.echo("\n(pip install qrcode to also show a QR code for the phone app)")
    typer.echo("\nOn your other device run:  clipmind join '<code>'\n")


@app.command()
def init(relay: str = typer.Option(..., help="Relay URL, e.g. ws://192.168.1.10:8787 or wss://relay.example.com"),
         force: bool = typer.Option(False, help="Replace an existing pairing")):
    """Create a new device group on this machine."""
    s = load_settings()
    if s.paired and not force:
        typer.echo("Already paired. Use `clipmind pair-code` to show the code, or --force to start over.")
        raise typer.Exit(1)
    key = new_group_key()
    s.relay_url, s.group_key_b64 = relay, base64.b64encode(key).decode()
    save_settings(s)
    _print_pairing(PairingInfo(relay, key).encode())


@app.command()
def join(code: str):
    """Join an existing group using a pairing code from another device."""
    info = PairingInfo.decode(code)
    s = load_settings()
    s.relay_url, s.group_key_b64 = info.relay_url, base64.b64encode(info.key).decode()
    save_settings(s)
    typer.echo(f"Joined. Relay: {info.relay_url}. Start syncing with `clipmind run`.")


@app.command("pair-code")
def pair_code():
    """Show this group's pairing code again (to add another device)."""
    s = load_settings()
    if not s.paired:
        typer.echo("Not paired yet. Run `clipmind init --relay ...` first.")
        raise typer.Exit(1)
    _print_pairing(PairingInfo(s.relay_url, base64.b64decode(s.group_key_b64)).encode())


@app.command()
def unpair():
    """Forget the group key on this device (history is kept)."""
    s = load_settings()
    s.relay_url = s.group_key_b64 = None
    save_settings(s)
    typer.echo("Unpaired. Re-run `clipmind init` on any device and re-join the others to rotate the key.")


@app.command()
def run(ui: bool = typer.Option(True, help="Serve the local search UI"),
        sync: bool = typer.Option(True, help="Sync with paired devices"),
        verbose: bool = typer.Option(False, "-v")):
    """Watch the clipboard, sync with your devices, and serve the search UI."""
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(name)s %(message)s", datefmt="%H:%M:%S")
    log = logging.getLogger("clipmind")
    from .clipboard import ClipboardWatcher
    from .engine import Engine
    from .ocr import get_ocr

    s, store = _store()
    engine = Engine(s, store, ocr=get_ocr())

    def on_text(text, concealed):
        r = engine.ingest_local_text(text, concealed)
        if r.item or r.reason:
            log.info("⇡ %s%s", r.item.preview(60) if r.item else "", f" ({r.reason})" if r.reason else (" → synced" if r.synced else ""))

    def on_image(png, concealed):
        r = engine.ingest_local_image(png, concealed)
        log.info("⇡ image %d KB%s", len(png) // 1024, " → synced" if r.synced else f" ({r.reason})" if r.reason else "")

    watcher = ClipboardWatcher(on_text, on_image, interval=s.poll_interval, capture_images=True)
    engine.apply_to_clipboard = watcher.write
    watcher.start()
    log.info("watching clipboard (embedder: %s, history: %s)", store.embedder.name, data_dir())

    async def main():
        tasks = []
        client = None
        if sync and s.paired:
            from .sync import SyncClient
            client = SyncClient(engine)
            tasks.append(asyncio.create_task(client.run()))
        elif sync:
            log.info("not paired: running local-only (history + search). Pair with `clipmind init`.")
        if ui:
            import uvicorn
            from .web import create_app
            server = uvicorn.Server(uvicorn.Config(create_app(engine, client), host="127.0.0.1",
                                                   port=s.ui_port, log_level="warning"))
            log.info("search UI: http://127.0.0.1:%d", s.ui_port)
            tasks.append(asyncio.create_task(server.serve()))
        if not tasks:
            tasks.append(asyncio.create_task(asyncio.Event().wait()))
        await asyncio.gather(*tasks)

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    finally:
        watcher.stop()
        engine.close()


@app.command()
def search(query: str, k: int = typer.Option(10, "-k"), mode: str = typer.Option("hybrid", help="hybrid|fts|vector"),
           copy: int = typer.Option(0, help="Copy result N (1-based) to the clipboard")):
    """Search clipboard history, e.g. `clipmind search "invoice screenshot yesterday"`."""
    from .search import search as do_search
    _, store = _store()
    pq, hits = do_search(store, query, k=k, mode=mode)
    if pq.notes:
        typer.secho("filters: " + ", ".join(pq.notes), dim=True)
    if not hits:
        typer.echo("no matches")
        return
    for n, h in enumerate(hits, 1):
        when = datetime.fromtimestamp(h.item.created_at).strftime("%a %d %b %H:%M")
        typer.echo(f"{n:>2}. {when}  [{'+'.join(h.via)}]  {h.item.preview(90)}")
    if copy:
        import pyperclip
        it = hits[copy - 1].item
        if it.masked:
            typer.echo("that item is a masked secret; not copying")
        else:
            pyperclip.copy(it.content)
            typer.echo(f"copied #{copy}")


@app.command()
def history(n: int = typer.Option(20, "-n")):
    """Show the most recent clips."""
    _, store = _store()
    for it in store.recent(n):
        typer.echo(f"{datetime.fromtimestamp(it.created_at):%a %d %b %H:%M}  {it.source_device or '':<14.14} {it.preview(90)}")


@app.command()
def add(text: str):
    """Add text to history as if copied (handy for testing search)."""
    from .engine import Engine
    s, store = _store()
    r = Engine(s, store).ingest_local_text(text)
    typer.echo("stored" if r.item else f"not stored: {r.reason}")


@app.command()
def stats():
    """History size, embedder and storage location."""
    _, store = _store()
    for k, v in store.stats().items():
        typer.echo(f"{k:>10}: {v}")
    typer.echo(f"{'data dir':>10}: {data_dir()}")


@app.command()
def reindex():
    """Re-embed all history (run after installing clipmind[embed])."""
    _, store = _store()
    typer.echo(f"re-embedded {store.reindex()} items with {store.embedder.name}")


if __name__ == "__main__":
    app()
