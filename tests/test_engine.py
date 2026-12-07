import io

from PIL import Image, ImageDraw


def png_bytes(color="white"):
    img = Image.new("RGB", (60, 30), color)
    ImageDraw.Draw(img).text((2, 8), "INV-4471", fill="black")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def test_local_text_is_stored_and_sealed(make_engine):
    a = make_engine("mac")
    r = a.ingest_local_text("docker run hello-world")
    assert r.item and r.synced
    env = a.sent[0]
    assert env["t"] == "msg" and "hello-world" not in env["data"]


def test_secret_never_synced_or_stored_by_default(make_engine):
    a = make_engine("mac")
    r = a.ingest_local_text("export OPENAI_API_KEY=sk-proj-Ab12Cd34Ef56Gh78Ij90Kl12Mn34")
    assert r.item is None and not r.synced and r.reason.startswith("secret")
    assert a.sent == [] and a.store.stats()["items"] == 0
    assert a.metrics.blocked_secret == 1


def test_secret_masked_locally_when_enabled(make_engine):
    a = make_engine("mac")
    a.settings.store_secrets = True
    r = a.ingest_local_text("token ghp_a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8")
    assert r.item.masked and "a1B2c3D4" not in r.item.content and a.sent == []


def test_concealed_copy_from_password_manager_ignored(make_engine):
    a = make_engine("mac")
    r = a.ingest_local_text("correct horse battery staple", concealed=True)
    assert r.item is None and a.sent == []


def test_remote_roundtrip_between_devices(make_engine):
    mac, win = make_engine("mac"), make_engine("windows")
    applied = []
    win.apply_to_clipboard = lambda kind, data: applied.append((kind, data))
    mac.ingest_local_text("ssh pkv@10.0.0.7 -p 2222")
    r = win.ingest_remote(mac.sent[0])
    assert r.item.content == "ssh pkv@10.0.0.7 -p 2222"
    assert r.item.source_device == "mac"
    assert applied == [("text", "ssh pkv@10.0.0.7 -p 2222")]
    # replay of the same message doesn't create a second row
    win.ingest_remote(mac.sent[0])
    assert win.store.stats()["items"] == 1


def test_device_from_other_group_cannot_read(make_engine):
    mac = make_engine("mac")
    stranger = make_engine("stranger", group_key="A" * 43 + "=")
    mac.ingest_local_text("private note")
    r = stranger.ingest_remote(mac.sent[0])
    assert r.item is None and stranger.metrics.decrypt_failures == 1


def test_own_echo_ignored(make_engine):
    mac = make_engine("mac")
    mac.ingest_local_text("hello")
    assert mac.ingest_remote(mac.sent[0]).reason == "ignored"


def test_image_sync_and_ocr_indexing(make_engine):
    ocr = lambda path: "Invoice INV-4471 total 12,400"
    mac, win = make_engine("mac", ocr=ocr), make_engine("windows", ocr=ocr)
    r = mac.ingest_local_image(png_bytes())
    assert r.synced
    r2 = win.ingest_remote(mac.sent[0])
    assert r2.item.kind == "image"
    win._ocr_pool.shutdown(wait=True)
    from kopiboard.search import search
    _, hits = search(win.store, "screenshot invoice 4471")
    assert hits and hits[0].item.id == r2.item.id


def test_bad_image_from_peer_rejected(make_engine):
    mac, win = make_engine("mac"), make_engine("windows")
    mac._send({"type": "clip", "id": "x1", "kind": "image", "image_b64": "bm90IGEgcG5n"})
    assert win.ingest_remote(mac.sent[0]).reason == "bad image"
