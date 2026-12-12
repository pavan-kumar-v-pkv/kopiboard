"""kopiboard command line.

  kopiboard app                                open the window: pair devices, search, settings (start here)
  kopiboard autostart on                       launch at login so you never have to start it again
  kopiboard send report.pdf --to "Galaxy"      send files to your devices on the same Wi-Fi
  kopiboard init --relay ws://my-server:8787   create a device group, print the pairing code (CLI way)
  kopiboard join <code>                        add this device to the group (CLI way)
  kopiboard run                                watch clipboard + sync + local UI at 127.0.0.1:8765
  kopiboard search "docker command last tuesday"
  kopiboard history
"""
from __future__ import annotations

import asyncio
import base64
import logging
from datetime import datetime

from pathlib import Path

import typer

from .config import apply_mode, current_mode, data_dir, load_settings, reset_sync_cursor, save_settings
from .crypto import PairingInfo, new_group_key

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Encrypted cross-device clipboard with memory.")


def _store():
    from .store import Store
    s = load_settings()
    return s, Store(data_dir() / "history.db", history_limit=s.history_limit)


def _hosts(s) -> list[str]:
    from .lan import lan_addresses
    return lan_addresses(s.lan_port) if s.lan_enabled else []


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
    typer.echo("\nOn your other device run:  kopiboard join '<code>'\n")


@app.command()
def init(relay: str = typer.Option(None, help="Relay URL for syncing when devices aren't on the same network, "
                                              "e.g. wss://relay.example.com. Omit for nearby-only."),
         force: bool = typer.Option(False, help="Replace an existing pairing")):
    """Create a new device group on this machine."""
    s = load_settings()
    if s.paired and not force:
        typer.echo("Already paired. Use `kopiboard pair-code` to show the code, or --force to start over.")
        raise typer.Exit(1)
    key = new_group_key()
    s.relay_url, s.group_key_b64 = relay or None, base64.b64encode(key).decode()
    save_settings(s)
    reset_sync_cursor()
    if not relay:
        typer.echo("No relay: devices sync directly when they're on the same network (universal clipboard).")
    _print_pairing(PairingInfo(relay or "", key, hosts=_hosts(s)).encode())


@app.command()
def join(code: str):
    """Join an existing group using a pairing code from another device."""
    info = PairingInfo.decode(code)
    s = load_settings()
    s.relay_url, s.group_key_b64 = info.relay_url or None, base64.b64encode(info.key).decode()
    s.static_peers = list(dict.fromkeys(s.static_peers + info.hosts))
    save_settings(s)
    reset_sync_cursor()
    where = f"relay {info.relay_url} + nearby devices" if info.relay_url else "nearby devices only"
    typer.echo(f"Joined ({where}). Start syncing with `kopiboard run`.")


@app.command("pair-code")
def pair_code():
    """Show this group's pairing code again (to add another device)."""
    s = load_settings()
    if not s.paired:
        typer.echo("Not paired yet. Run `kopiboard init --relay ...` first.")
        raise typer.Exit(1)
    _print_pairing(PairingInfo(s.relay_url or "", base64.b64decode(s.group_key_b64), hosts=_hosts(s)).encode())


@app.command()
def unpair():
    """Forget the group key on this device (history is kept)."""
    s = load_settings()
    s.relay_url = s.group_key_b64 = None
    save_settings(s)
    reset_sync_cursor()
    typer.echo("Unpaired. Re-run `kopiboard init` on any device and re-join the others to rotate the key.")


def _run_agent(ui: bool, sync: bool, verbose: bool, open_browser: bool) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(name)s %(message)s", datefmt="%H:%M:%S")
    log = logging.getLogger("kopiboard")
    from .agent import Agent
    from .clipboard import ClipboardWatcher
    from .engine import Engine
    from .ocr import get_ocr

    s, store = _store()
    from . import autostart as auto
    if auto.migrate_legacy():
        log.info("moved start-at-login from the old clipmind name to kopiboard")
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
        agent = Agent(engine, sync=sync)
        await agent.start()
        if sync and not s.paired:
            log.info("not paired yet: history + search only. Open the Devices tab (or run `kopiboard init`) to pair.")
        tasks = []
        if ui:
            import uvicorn
            from .web import create_app
            server = uvicorn.Server(uvicorn.Config(create_app(engine, agent=agent), host="127.0.0.1",
                                                   port=s.ui_port, log_level="warning"))
            url = f"http://127.0.0.1:{s.ui_port}"
            log.info("window: %s", url)
            if open_browser:
                import threading
                import webbrowser
                threading.Timer(1.5, webbrowser.open, [url]).start()
            tasks.append(asyncio.create_task(server.serve()))
        if not tasks:
            tasks.append(asyncio.create_task(asyncio.Event().wait()))
        try:
            await asyncio.gather(*tasks)
        finally:
            await agent.stop()

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    finally:
        watcher.stop()
        engine.close()


@app.command()
def run(ui: bool = typer.Option(True, help="Serve the local window"),
        sync: bool = typer.Option(True, help="Sync with paired devices"),
        verbose: bool = typer.Option(False, "-v")):
    """Watch the clipboard, sync with your devices, and serve the window at 127.0.0.1:8765."""
    from .autostart import agent_running
    if ui and agent_running():
        # Exit cleanly (status 0) so a login item doesn't keep relaunching a second copy.
        typer.echo("kopiboard is already running: http://127.0.0.1:%d" % load_settings().ui_port)
        return
    _run_agent(ui, sync, verbose, open_browser=False)


@app.command("app")
def open_app(verbose: bool = typer.Option(False, "-v")):
    """Open the kopiboard window (starts the agent if it isn't running). The easy way to pair devices."""
    import webbrowser
    from .autostart import agent_running
    port = load_settings().ui_port
    url = f"http://127.0.0.1:{port}"
    if agent_running(port):  # already running (e.g. started at login): just open the window
        webbrowser.open(url)
        typer.echo(f"kopiboard is already running: {url}")
        return
    _run_agent(ui=True, sync=True, verbose=verbose, open_browser=True)


@app.command()
def send(paths: list[Path] = typer.Argument(..., exists=True, dir_okay=False, help="Files to send"),
         to: str = typer.Option("", "--to", help="Device name (default: every nearby device)")):
    """Send files to your other devices on the same Wi-Fi. kopiboard must be running."""
    import json
    import time
    import urllib.parse
    import urllib.request
    from .autostart import agent_running
    port = load_settings().ui_port
    base = f"http://127.0.0.1:{port}"
    if not agent_running(port):
        raise typer.BadParameter("kopiboard isn't running. Start it with: kopiboard app")
    get = lambda path: json.loads(urllib.request.urlopen(base + path, timeout=5).read())
    devices = get("/api/devices")["devices"]
    target = ""
    if to:
        match = [d for d in devices if d["name"].lower() == to.lower()] or \
                [d for d in devices if to.lower() in d["name"].lower()]
        if not match:
            raise typer.BadParameter(f"no nearby device called {to!r}. Nearby: "
                                     + (", ".join(d["name"] for d in devices) or "none"))
        target = match[0]["id"]
    for path in paths:
        q = urllib.parse.urlencode({"name": path.name, "to": target})
        with open(path, "rb") as body:
            req = urllib.request.Request(f"{base}/api/files?{q}", data=body, method="POST",
                                         headers={"x-kopiboard": "1", "Content-Length": str(path.stat().st_size)})
            try:
                t = json.loads(urllib.request.urlopen(req, timeout=600).read())
            except urllib.error.HTTPError as e:
                detail = json.loads(e.read() or b"{}").get("detail", str(e))
                typer.echo(f"✗ {path.name}: {detail}", err=True)
                raise typer.Exit(1)
        while t["status"] == "active":
            time.sleep(0.3)
            t = next((x for x in get("/api/transfers")["transfers"] if x["id"] == t["id"]), t)
            pct = 100 * t["done"] // max(1, t["size"])
            typer.echo(f"\r⇡ {path.name} → {t['device']}  {pct}%", nl=False)
        typer.echo("")
        if t["status"] != "done":
            typer.echo(f"✗ {path.name}: {t['error']}", err=True)
            raise typer.Exit(1)
        typer.echo(f"✓ sent {path.name}")


@app.command()
def autostart(action: str = typer.Argument("status", help="on | off | status")):
    """Start kopiboard automatically when you log in."""
    from . import autostart as auto
    if action == "on":
        typer.echo(auto.enable())
        typer.echo("kopiboard will now start at login. Window: kopiboard app")
    elif action == "off":
        auto.disable()
        typer.echo("kopiboard will no longer start at login.")
    elif action == "status":
        typer.echo("start at login: " + ("on" if auto.is_enabled() else "off"))
    else:
        raise typer.BadParameter("use on, off or status")


@app.command("add-peer")
def add_peer(address: str = typer.Argument(..., help="host:port of another device, e.g. 100.101.42.7:8766")):
    """Add a device to dial directly when mDNS discovery is blocked (corporate Wi-Fi, Tailscale)."""
    if ":" not in address:
        address += ":8766"
    s = load_settings()
    if address not in s.static_peers:
        s.static_peers.append(address)
        save_settings(s)
    typer.echo(f"peers: {', '.join(s.static_peers)}")


@app.command("remove-peer")
def remove_peer(address: str):
    """Stop dialing a static peer."""
    s = load_settings()
    s.static_peers = [p for p in s.static_peers if p != address and p != f"{address}:8766"]
    save_settings(s)
    typer.echo(f"peers: {', '.join(s.static_peers) or '(none)'}")


@app.command()
def mode(which: str = typer.Argument(..., help="everywhere | nearby | internet")):
    """everywhere: nearby + relay (default). nearby: same-network only, relay unused. internet: relay only."""
    s = load_settings()
    try:
        apply_mode(s, which)
    except ValueError as e:
        raise typer.BadParameter(str(e))
    save_settings(s)
    typer.echo(f"mode: {current_mode(s)} (relay {'on' if s.use_relay else 'off'}, nearby {'on' if s.lan_enabled else 'off'})")


@app.command()
def search(query: str, k: int = typer.Option(10, "-k"), mode: str = typer.Option("hybrid", help="hybrid|fts|vector"),
           copy: int = typer.Option(0, help="Copy result N (1-based) to the clipboard")):
    """Search clipboard history, e.g. `kopiboard search "invoice screenshot yesterday"`."""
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
    """Re-embed all history (run after installing kopiboard[embed])."""
    _, store = _store()
    typer.echo(f"re-embedded {store.reindex()} items with {store.embedder.name}")


if __name__ == "__main__":
    app()
