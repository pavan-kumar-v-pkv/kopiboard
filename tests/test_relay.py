"""End-to-end: two engines exchanging clips through the real relay app."""
import base64
import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from kopiboard.crypto import relay_token
from relay import server


@pytest.fixture(autouse=True)
def clean_rooms():
    server.rooms.clear()
    yield
    server.rooms.clear()


def auth(ws, token, since=0):
    ws.send_text(json.dumps({"t": "auth", "token": token, "since": since}))
    return json.loads(ws.receive_text())


def test_bad_token_rejected():
    c = TestClient(server.app)
    with c.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"t": "auth", "token": "nope"}))
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()


def test_clip_flows_mac_to_windows_through_relay(make_engine):
    mac, win = make_engine("mac"), make_engine("windows")
    token = relay_token(base64.b64decode(mac.settings.group_key_b64))
    c = TestClient(server.app)
    with c.websocket_connect("/ws") as a, c.websocket_connect("/ws") as b:
        assert auth(a, token)["t"] == "ok"
        assert auth(b, token)["peers"] == 2
        mac.ingest_local_text("kubectl rollout restart deploy/api")
        a.send_text(json.dumps(mac.sent[0]))
        assert json.loads(a.receive_text())["t"] == "ack"
        got = json.loads(b.receive_text())
        assert got["t"] == "msg" and got["seq"] == 1
        # the relay only ever held ciphertext
        assert "kubectl" not in json.dumps(server.rooms[next(iter(server.rooms))].buffer[0])
        r = win.ingest_remote(got)
        assert r.item.content == "kubectl rollout restart deploy/api"


def test_offline_device_catches_up_from_buffer(make_engine):
    mac, phone = make_engine("mac"), make_engine("phone")
    token = relay_token(base64.b64decode(mac.settings.group_key_b64))
    c = TestClient(server.app)
    with c.websocket_connect("/ws") as a:
        auth(a, token)
        for text in ["one", "two", "three"]:
            mac.ingest_local_text(text)
            a.send_text(json.dumps(mac.sent[-1]))
            a.receive_text()  # ack
        # phone comes online later, having already seen seq 1
        with c.websocket_connect("/ws") as b:
            auth(b, token, since=1)
            backlog = [json.loads(b.receive_text()) for _ in range(2)]
    assert [phone.ingest_remote(m).item.content for m in backlog] == ["two", "three"]


def test_groups_are_isolated(make_engine):
    a_dev = make_engine("a")
    other_token = "f" * 64
    c = TestClient(server.app)
    with c.websocket_connect("/ws") as a, c.websocket_connect("/ws") as x:
        auth(a, relay_token(base64.b64decode(a_dev.settings.group_key_b64)))
        assert auth(x, other_token)["peers"] == 1
        a.send_text(json.dumps({"t": "msg", "id": "1", "data": "zz"}))
        a.receive_text()
        x.send_text(json.dumps({"t": "ping"}))
        assert json.loads(x.receive_text())["t"] == "pong"  # nothing from group A arrived first


def test_health():
    assert TestClient(server.app).get("/health").json()["ok"] is True
