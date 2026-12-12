"""File sharing: real transfers between two agents over the encrypted nearby connection,
plus the hostile-input cases a receiver must survive."""
import asyncio
import base64
import hashlib
import os

from fastapi.testclient import TestClient

from kopiboard.agent import Agent
from kopiboard.files import CHUNK, chunk_count, safe_name, unique_path
from kopiboard.web import create_app


def nearby_pair(make_engine):
    mac, pc = make_engine("mac"), make_engine("pc")
    for e in (mac, pc):
        e.send = None
        e.settings.relay_url = None
        e.settings.lan_discovery = False
        e.settings.lan_port = 0
    return mac, pc


async def connect(mac, pc):
    a, b = Agent(mac), Agent(pc)
    await a.start()
    for _ in range(100):
        if a.lan and a.lan._server:
            break
        await asyncio.sleep(0.02)
    pc.settings.static_peers = [f"127.0.0.1:{a.lan.port}"]
    await b.start()
    for _ in range(200):
        if a.lan.peers and b.lan and b.lan.peers:
            break
        await asyncio.sleep(0.02)
    assert a.lan.peers and b.lan.peers
    return a, b


async def wait_for(cond, seconds=15):
    for _ in range(int(seconds / 0.05)):
        if cond():
            return True
        await asyncio.sleep(0.05)
    return False


def test_file_round_trip_both_directions(make_engine, tmp_path):
    mac, pc = nearby_pair(make_engine)
    big = os.urandom(CHUNK * 3 + 12345)          # 4 chunks, last one partial
    src = tmp_path / "Quarterly report.pdf"
    src.write_bytes(big)
    small = tmp_path / "note.txt"
    small.write_bytes(b"hello from the phone")

    async def scenario():
        a, b = await connect(mac, pc)
        t = await asyncio.to_thread(mac.files.send_file, src)
        assert t.status == "active" and t.device == "pc"
        assert await wait_for(lambda: pc.files.transfers.get(t.id) and pc.files.transfers[t.id].status == "done")
        assert await wait_for(lambda: t.status == "done")
        got = pc.files.download_dir / "Quarterly report.pdf"
        assert got.read_bytes() == big
        # history entry on the receiver, searchable by name
        items = [i for i in pc.store.recent(10) if i.kind == "file"]
        assert items and items[0].content == "Quarterly report.pdf" and items[0].source_device == "mac"
        # the other direction, and a name clash gets a suffix instead of overwriting
        t2 = await asyncio.to_thread(pc.files.send_file, small)
        assert await wait_for(lambda: mac.files.transfers.get(t2.id) and mac.files.transfers[t2.id].status == "done")
        assert (mac.files.download_dir / "note.txt").read_bytes() == b"hello from the phone"
        t3 = await asyncio.to_thread(pc.files.send_file, small)
        assert await wait_for(lambda: mac.files.transfers.get(t3.id) and mac.files.transfers[t3.id].status == "done")
        assert (mac.files.download_dir / "note (1).txt").exists()
        # no partial files left behind
        assert not list(pc.files.incoming_dir.glob("*.part"))
        await a.stop()
        await b.stop()

    asyncio.run(scenario())


def test_send_targets_one_device_and_fails_cleanly_with_nobody_nearby(make_engine, tmp_path):
    mac, _ = nearby_pair(make_engine)
    f = tmp_path / "x.bin"
    f.write_bytes(b"x")
    mac.files.nearby_send = lambda env, only=None: 0
    mac.files.nearby_devices = lambda: []
    t = mac.files.send_file(f)
    assert t.status == "failed" and "same Wi-Fi" in t.error
    mac.files.nearby_devices = lambda: [{"id": "abc", "name": "phone"}]
    t = mac.files.send_file(f, to={"someone-else"})
    assert t.status == "failed"


def _chunk(engine_from, tid, name, data, i, size=None, sha=None, n=None):
    size = len(data) if size is None else size
    return {"type": "file", "id": tid, "name": name, "size": size, "chunks": n or chunk_count(size), "chunk": i,
            "sha256": sha or hashlib.sha256(data).hexdigest(), "mime": "application/octet-stream",
            "data_b64": base64.b64encode(data).decode(), "device": "mac", "device_id": "other"}


def test_receiver_rejects_bad_chunks_and_traversal_names(make_engine):
    pc = make_engine("pc")
    f = pc.files
    tid = "a" * 32
    data = b"secret payload"
    # path traversal in the name is neutralised
    assert f.on_chunk(_chunk(None, tid, "../../.ssh/authorized_keys", data, 0)) == "received"
    t = f.transfers[tid]
    assert t.status == "done" and t.path.endswith("authorized_keys")
    assert os.path.dirname(t.path) == str(f.download_dir)
    # duplicate chunk after completion
    assert f.on_chunk(_chunk(None, tid, "x", data, 0)) == "duplicate"
    # wrong length, bad index, bad id, chunks/size mismatch, size over the limit
    assert f.on_chunk(_chunk(None, "b" * 32, "y", data, 0, size=len(data) + 5)) == "bad chunk"
    assert f.on_chunk(_chunk(None, "b" * 32, "y", data, 3)) == "bad chunk"
    assert f.on_chunk(_chunk(None, "not-hex!", "y", data, 0)) == "bad chunk"
    assert f.on_chunk(_chunk(None, "b" * 32, "y", data, 0, n=9)) == "bad chunk"
    assert f.on_chunk(_chunk(None, "b" * 32, "y", data, 0, size=5 * 1024 ** 3)) == "bad chunk"
    assert f.on_chunk({"type": "file", "id": "c" * 32}) == "bad chunk"


def test_damaged_file_is_discarded(make_engine):
    pc = make_engine("pc")
    data = os.urandom(CHUNK + 10)
    tid = "d" * 32
    wrong = hashlib.sha256(b"something else").hexdigest()
    assert pc.files.on_chunk(_chunk(None, tid, "a.bin", data[CHUNK:], 1, size=len(data), sha=wrong)) == "chunk"
    assert pc.files.on_chunk(_chunk(None, tid, "a.bin", data[:CHUNK], 0, size=len(data), sha=wrong)) == "received"
    t = pc.files.transfers[tid]
    assert t.status == "failed" and "damaged" in t.error
    assert not (pc.files.download_dir / "a.bin").exists()
    assert not list(pc.files.incoming_dir.glob("*.part"))


def test_out_of_order_chunks_reassemble(make_engine):
    pc = make_engine("pc")
    data = os.urandom(CHUNK * 2 + 7)
    tid = "e" * 32
    order = [2, 0, 1]
    for k, i in enumerate(order):
        piece = data[i * CHUNK:(i + 1) * CHUNK]
        res = pc.files.on_chunk(_chunk(None, tid, "photo.jpg", piece, i, size=len(data),
                                       sha=hashlib.sha256(data).hexdigest()))
        assert res == ("received" if k == 2 else "chunk")
    assert (pc.files.download_dir / "photo.jpg").read_bytes() == data


def test_remote_chunks_go_through_encryption_and_ignore_own_messages(make_engine):
    mac, pc = make_engine("mac"), make_engine("pc")
    payload = _chunk(None, "f" * 32, "a.txt", b"hi", 0)
    payload["device_id"] = mac.settings.device_id
    env = {"t": "msg", "id": "x.0", "data": mac.sealer.seal(payload)}
    assert pc.ingest_remote(env).reason == "received"
    assert mac.ingest_remote(env).reason == "ignored"  # its own message
    outsider = make_engine("evil", group_key=base64.b64encode(os.urandom(32)).decode())
    env2 = {"t": "msg", "id": "y.0", "data": outsider.sealer.seal({**payload, "id": "9" * 32})}
    assert pc.ingest_remote(env2).reason == "decrypt failed"


def test_safe_names():
    assert safe_name("../../etc/passwd") == "passwd"
    assert safe_name("C:\\Windows\\evil.exe") == "evil.exe"
    assert safe_name("..") == "file" and safe_name("") == "file" and safe_name("CON.txt") == "file"
    assert safe_name(".hidden") == "hidden"
    assert safe_name('a<b>c:d"e|f?g*h') == "a_b_c_d_e_f_g_h"
    assert len(safe_name("x" * 500 + ".pdf")) <= 200 and safe_name("x" * 500 + ".pdf").endswith(".pdf")


def test_unique_path(tmp_path):
    (tmp_path / "a.txt").write_text("1")
    (tmp_path / "a (1).txt").write_text("2")
    assert unique_path(tmp_path, "a.txt").name == "a (2).txt"
    assert unique_path(tmp_path, "b.txt").name == "b.txt"


def test_upload_api(make_engine, tmp_path):
    mac = make_engine("mac")
    c = TestClient(create_app(mac))
    H = {"x-kopiboard": "1"}
    # nobody nearby: clear error, and the uploaded copy is cleaned up
    r = c.post("/api/files", params={"name": "a.txt"}, content=b"hello", headers=H)
    assert r.status_code == 409 and "same Wi-Fi" in r.json()["detail"]
    assert not list((mac.files.incoming_dir / "outgoing").glob("*"))
    # with a (fake) nearby device the upload is accepted and sent
    sent = []
    mac.files.nearby_devices = lambda: [{"id": "p1", "name": "Galaxy S24 Ultra"}]
    mac.files.nearby_send = lambda env, only=None: sent.append((env, only)) or 1
    r = c.post("/api/files", params={"name": "a.txt", "to": "p1"}, content=b"hello", headers=H)
    assert r.status_code == 200 and r.json()["device"] == "Galaxy S24 Ultra"
    for _ in range(100):
        if c.get("/api/transfers").json()["transfers"][0]["status"] == "done":
            break
        import time; time.sleep(0.02)
    assert sent and sent[0][1] == {"p1"}
    assert mac.sealer.open(sent[0][0]["data"])["name"] == "a.txt"
    assert c.post("/api/files", params={"name": "a.txt"}, content=b"x").status_code == 403  # header required
    assert c.get("/api/devices").json()["devices"] == [{"id": "p1", "name": "Galaxy S24 Ultra"}]


def test_received_file_shows_in_history_api_and_can_be_revealed(make_engine, monkeypatch):
    import kopiboard.web as web
    pc = make_engine("pc")
    pc.files.on_chunk(_chunk(None, "1" * 32, "invoice.pdf", b"%PDF-1.4 ...", 0))
    c = TestClient(create_app(pc))
    res = c.get("/api/search", params={"q": "invoice"}).json()["results"]
    f = next(r for r in res if r["kind"] == "file")
    assert f["file"]["name"] == "invoice.pdf" and f["file"]["exists"] and f["source"] == "mac"
    revealed = []
    monkeypatch.setattr(web, "_reveal", revealed.append)
    assert c.post(f"/api/items/{f['id']}/reveal", headers={"x-kopiboard": "1"}).status_code == 200
    assert revealed and revealed[0].name == "invoice.pdf"
    assert c.post(f"/api/items/{f['id']}/copy", headers={"x-kopiboard": "1"}).status_code == 400
