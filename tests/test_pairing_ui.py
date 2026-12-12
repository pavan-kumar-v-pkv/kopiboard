"""GUI pairing: create/join/unpair over the local API, and live transport restart via Agent."""
import asyncio
import base64

from fastapi.testclient import TestClient

from kopiboard import autostart
from kopiboard.agent import Agent
from kopiboard.config import Settings, apply_mode, current_mode, data_dir
from kopiboard.crypto import PairingInfo
from kopiboard.web import create_app

H = {"x-kopiboard": "1"}


def unpaired(make_engine, name):
    e = make_engine(name)
    e.settings.group_key_b64 = e.settings.relay_url = None
    return e


def test_create_then_join_shares_the_key(make_engine):
    mac, phone = unpaired(make_engine, "mac"), unpaired(make_engine, "pc")
    a, b = TestClient(create_app(mac)), TestClient(create_app(phone))
    assert a.get("/api/pairing").json()["paired"] is False

    res = a.post("/api/pairing/create", json={"device_name": "My Mac"}, headers=H).json()
    assert res["code"].startswith("kopiboard1:") and res["qr"].startswith("<svg")
    assert mac.settings.device_name == "My Mac" and mac.settings.relay_url is None

    assert b.post("/api/pairing/join", json={"code": res["code"]}, headers=H).status_code == 200
    assert phone.settings.group_key_b64 == mac.settings.group_key_b64
    # the code shown later is the same group
    again = a.post("/api/pairing/code", headers=H).json()["code"]
    assert PairingInfo.decode(again).key == base64.b64decode(mac.settings.group_key_b64)


def test_create_with_relay_and_validation(make_engine):
    e = unpaired(make_engine, "mac")
    c = TestClient(create_app(e))
    assert c.post("/api/pairing/create", json={"relay": "http://nope"}, headers=H).status_code == 400
    assert c.post("/api/pairing/create", json={"relay": "wss://relay.example.com/"}, headers=H).status_code == 200
    assert e.settings.relay_url == "wss://relay.example.com"
    # can't silently replace an existing group
    assert c.post("/api/pairing/create", json={}, headers=H).status_code == 409
    assert c.post("/api/pairing/join", json={"code": "garbage"}, headers=H).status_code in (400, 409)


def test_bad_code_and_unpair(make_engine):
    e = unpaired(make_engine, "pc")
    c = TestClient(create_app(e))
    r = c.post("/api/pairing/join", json={"code": "hello"}, headers=H)
    assert r.status_code == 400 and "kopiboard1:" in r.json()["detail"]
    other = make_engine("mac")
    code = PairingInfo("", base64.b64decode(other.settings.group_key_b64)).encode()
    assert c.post("/api/pairing/join", json={"code": code}, headers=H).status_code == 200
    (data_dir() / "last_seq").write_text("42")
    assert c.post("/api/pairing/unpair", headers=H).status_code == 200
    assert not e.settings.paired and not (data_dir() / "last_seq").exists()


def test_pairing_writes_need_the_header(make_engine):
    c = TestClient(create_app(unpaired(make_engine, "mac")))
    assert c.post("/api/pairing/create", json={}).status_code == 403
    assert c.post("/api/pairing/code", headers={**H, "host": "evil.example:8765"}).status_code == 403


def test_settings_peers_and_modes(make_engine):
    e = make_engine("mac")
    c = TestClient(create_app(e))
    assert c.post("/api/settings", json={"device_name": "  Work   Mac "}, headers=H).status_code == 200
    assert e.settings.device_name == "Work Mac"
    assert c.post("/api/settings", json={"device_name": ""}, headers=H).status_code == 400
    assert c.post("/api/settings", json={"mode": "nearby"}, headers=H).json()["mode"] == "nearby"
    assert c.post("/api/settings", json={"mode": "bogus"}, headers=H).status_code == 400
    assert c.post("/api/peers", json={"address": "100.101.42.7"}, headers=H).json()["static_peers"] == ["100.101.42.7:8766"]
    assert c.delete("/api/peers", params={"address": "100.101.42.7:8766"}, headers=H).json()["static_peers"] == []


def test_mode_helpers_roundtrip():
    s = Settings()
    for m in ("everywhere", "nearby", "internet"):
        apply_mode(s, m)
        assert current_mode(s) == m
    apply_mode(s, "off-lan")
    assert current_mode(s) == "internet"


def test_autostart_files_are_well_formed(tmp_path):
    import plistlib
    plist = plistlib.loads(autostart.mac_plist(["/venv/bin/python", "-m", "kopiboard", "run"], tmp_path / "a.log"))
    assert plist["ProgramArguments"][-2:] == ["kopiboard", "run"] and plist["RunAtLoad"]
    desktop = autostart.linux_desktop(["/my venv/python", "-m", "kopiboard", "run"])
    assert 'Exec="/my venv/python" -m kopiboard run' in desktop


def test_agent_restarts_transports_when_pairing_changes(make_engine):
    """Join from the GUI while running: nearby sync must come up without restarting the process."""
    mac = make_engine("mac")
    pc = unpaired(make_engine, "pc")
    for e in (mac, pc):
        e.send = None
        e.settings.relay_url = None
        e.settings.lan_discovery = False
        e.settings.lan_port = 0
    got = []
    pc.apply_to_clipboard = lambda kind, data: got.append(data)

    async def scenario():
        a, b = Agent(mac), Agent(pc)
        await a.start()
        await b.start()
        for _ in range(100):  # transports start in background tasks
            if a.lan and a.lan._server:
                break
            await asyncio.sleep(0.02)
        assert b.lan is None  # not paired: nothing running
        # pc learns mac's address (stands in for mDNS) and joins via the API's code path
        pc.settings.static_peers = [f"127.0.0.1:{a.lan.port}"]
        pc.settings.group_key_b64 = mac.settings.group_key_b64
        await b.reconfigure()
        for _ in range(100):
            if a.nearby_names and b.nearby_names:
                break
            await asyncio.sleep(0.05)
        assert b.nearby_names == ["mac"], (a.errors, b.errors)
        await asyncio.to_thread(mac.ingest_local_text, "paired from the window")
        for _ in range(100):
            if got:
                break
            await asyncio.sleep(0.05)
        assert got == ["paired from the window"]
        # leaving the group shuts nearby sync down
        pc.settings.group_key_b64 = None
        await b.reconfigure()
        assert b.lan is None and "lan" not in pc.senders
        await a.stop()

    asyncio.run(scenario())


def test_pairing_code_carries_host_hints_and_join_uses_them(make_engine, monkeypatch):
    import kopiboard.web as web
    monkeypatch.setattr(web, "lan_addresses", lambda port: [f"192.168.0.10:{port}"])
    mac, pc = unpaired(make_engine, "mac"), unpaired(make_engine, "pc")
    code = TestClient(create_app(mac)).post("/api/pairing/create", json={}, headers=H).json()["code"]
    info = PairingInfo.decode(code)
    assert info.hosts == ["192.168.0.10:8766"]
    monkeypatch.setattr(web, "lan_addresses", lambda port: [f"192.168.0.22:{port}"])
    TestClient(create_app(pc)).post("/api/pairing/join", json={"code": code}, headers=H)
    assert pc.settings.static_peers == ["192.168.0.10:8766"]


def test_old_codes_still_decode_and_hosts_are_sanitised():
    key = bytes(range(32))
    old = "kopiboard1:eyJ2IjoxLCJyIjoiIiwiayI6IkFBRUNBd1FGQmdjSUNRb0xEQTBPRHhBUkVoTVVGUllYR0JrYUd4d2RIaDg9In0"
    assert PairingInfo.decode(old).hosts == [] and PairingInfo.decode(old).key == key
    body = PairingInfo("", key).encode()[len("kopiboard1:"):]
    assert '"h"' not in base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode()
    weird = PairingInfo("", key, hosts=["a" * 100, "10.0.0.2:8766"]).encode()
    assert PairingInfo.decode(weird).hosts == ["10.0.0.2:8766"]


def test_lan_addresses_prefers_home_wifi(monkeypatch):
    import kopiboard.lan as lan
    monkeypatch.setattr(lan, "_local_ipv4s", lambda: ["100.101.42.7", "8.8.8.8", "192.168.0.10", "172.17.0.1", "10.0.0.5"])
    assert lan.lan_addresses(8766) == ["192.168.0.10:8766", "10.0.0.5:8766", "172.17.0.1:8766", "100.101.42.7:8766"]


def test_store_revision_tracks_every_list_change(make_engine):
    e = make_engine("mac")
    st = e.store
    r0 = st.revision
    it = e.ingest_local_text("first clip").item
    assert st.revision > r0
    r1 = st.revision
    e.ingest_local_text("first clip")            # re-copy moves it to the top
    assert st.revision > r1
    for change in (lambda: st.set_pinned(it.id, True), lambda: st.update_content(it.id, "ocr text"),
                   lambda: st.delete(it.id)):
        before = st.revision
        change()
        assert st.revision > before


def test_events_endpoint_streams_current_revision(make_engine):
    e = make_engine("mac")
    e.ingest_local_text("hello")
    with TestClient(create_app(e)).stream("GET", "/api/events?once=true") as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        body = "".join(r.iter_text())
    assert f"data: {e.store.revision}" in body


def test_codes_from_before_the_rename_still_work():
    key = bytes(range(32))
    new = PairingInfo("", key, hosts=["192.168.0.10:8766"]).encode()
    assert new.startswith("kopiboard1:")
    legacy = "clipmind1:" + new[len("kopiboard1:"):]
    assert PairingInfo.decode(legacy).key == key and PairingInfo.decode(legacy).hosts == ["192.168.0.10:8766"]


def test_old_clipmind_folder_is_migrated(tmp_path, monkeypatch):
    import sqlite3
    from kopiboard import config
    monkeypatch.delenv("KOPIBOARD_HOME", raising=False)
    monkeypatch.delenv("CLIPMIND_HOME", raising=False)
    monkeypatch.setattr(config, "_default_dir", lambda name: tmp_path / name)
    old = tmp_path / "clipmind"
    (old / "blobs").mkdir(parents=True)
    (old / "blobs" / "a.png").write_bytes(b"png")
    (old / "settings.json").write_text('{"device_name": "Mac"}')
    con = sqlite3.connect(old / "history.db")
    con.execute("CREATE TABLE items(id INTEGER PRIMARY KEY, blob_path TEXT)")
    con.execute("INSERT INTO items(blob_path) VALUES (?)", (str(old / "blobs" / "a.png"),))
    con.commit(); con.close()

    d = config.data_dir()
    assert d == tmp_path / "kopiboard" and not old.exists()
    assert (d / "settings.json").read_text() == '{"device_name": "Mac"}'
    path = sqlite3.connect(d / "history.db").execute("SELECT blob_path FROM items").fetchone()[0]
    assert path == str(d / "blobs" / "a.png") and open(path, "rb").read() == b"png"


def test_transport_retries_until_its_port_is_free(make_engine):
    """A busy port at startup (another copy shutting down) must not leave nearby sync dead."""
    import socket
    e = make_engine("mac")
    e.send = None
    e.settings.relay_url = None
    e.settings.lan_discovery = False
    blocker = socket.socket()
    blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    blocker.bind(("0.0.0.0", 0))
    blocker.listen()
    e.settings.lan_port = blocker.getsockname()[1]

    async def scenario():
        a = Agent(e)
        a.RETRY_SECONDS = 0.2
        await a.start()
        for _ in range(50):
            if "nearby" in a.errors:
                break
            await asyncio.sleep(0.05)
        assert "nearby" in a.errors          # port taken: reported, not fatal
        blocker.close()                      # the other copy goes away
        for _ in range(100):
            if a.lan and a.lan._server and "nearby" not in a.errors:
                break
            await asyncio.sleep(0.05)
        assert a.lan._server is not None and "nearby" not in a.errors
        await a.stop()

    asyncio.run(scenario())


def test_enable_from_a_running_agent_does_not_start_a_second_copy(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(autostart.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(autostart.os, "getuid", lambda: 501, raising=False)  # faking macOS on Windows CI
    monkeypatch.setattr(autostart, "_mac_path", lambda: tmp_path / "dev.kopiboard.agent.plist")
    monkeypatch.setattr(autostart, "_remove_legacy", lambda: None)
    monkeypatch.setattr(autostart.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    monkeypatch.setattr(autostart, "agent_running", lambda port=None: True)
    autostart.enable()
    assert (tmp_path / "dev.kopiboard.agent.plist").exists() and calls == []
    monkeypatch.setattr(autostart, "agent_running", lambda port=None: False)
    autostart.enable()
    assert any("bootstrap" in c for c in calls)
