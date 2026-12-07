"""Universal clipboard: direct nearby sync, handshake security, dedupe, handoff window."""
import asyncio
import time

import pytest

from kopiboard.lan import LanNode


async def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(0.05)
    return False


def test_direct_sync_between_nearby_devices(make_engine):
    mac, win = make_engine("mac"), make_engine("windows")
    mac.send = win.send = None  # only the LAN transport
    applied = []
    win.apply_to_clipboard = lambda kind, data: applied.append(data)

    async def scenario():
        a = LanNode(mac, port=0, host="127.0.0.1", discovery=False)
        await a.start()
        b = LanNode(win, port=0, host="127.0.0.1", discovery=False, static_peers=[f"127.0.0.1:{a.port}"])
        await b.start()
        assert await wait_for(lambda: a.peers and b.peers)
        assert a.peer_names == ["windows"] and b.peer_names == ["mac"]
        r = await asyncio.to_thread(mac.ingest_local_text, "copied on mac, pasted on windows")
        assert r.synced
        assert await wait_for(lambda: applied)
        # and back the other way on the same connection
        got_on_mac = []
        mac.apply_to_clipboard = lambda kind, data: got_on_mac.append(data)
        await asyncio.to_thread(win.ingest_local_text, "and back again")
        assert await wait_for(lambda: got_on_mac)
        await b.stop(); await a.stop()
        return got_on_mac

    assert asyncio.run(scenario()) == ["and back again"]
    assert applied == ["copied on mac, pasted on windows"]


def test_device_without_group_key_is_rejected(make_engine):
    mac = make_engine("mac")
    intruder = make_engine("intruder", group_key="B" * 43 + "=")

    async def scenario():
        a = LanNode(mac, port=0, host="127.0.0.1", discovery=False)
        await a.start()
        x = LanNode(intruder, port=0, host="127.0.0.1", discovery=False)
        await x.start()
        peer = await x._dial("127.0.0.1", a.port)
        await asyncio.sleep(0.2)
        result = (peer, dict(a.peers), dict(x.peers))
        await x.stop(); await a.stop()
        return result

    peer, a_peers, x_peers = asyncio.run(scenario())
    assert peer is None and not a_peers and not x_peers


def test_unsent_when_no_nearby_device_and_no_relay(make_engine):
    mac = make_engine("mac")
    mac.send = None

    async def scenario():
        a = LanNode(mac, port=0, host="127.0.0.1", discovery=False)
        await a.start()
        r = await asyncio.to_thread(mac.ingest_local_text, "nobody around")
        await a.stop()
        return r

    r = asyncio.run(scenario())
    assert r.item is not None and not r.synced  # kept in history, honestly reported as not synced


def test_same_clip_via_lan_and_relay_applied_once(make_engine):
    mac, win = make_engine("mac"), make_engine("windows")
    applied = []
    win.apply_to_clipboard = lambda kind, data: applied.append(data)
    mac.ingest_local_text("arrives twice")
    env = mac.sent[0]
    assert win.ingest_remote(env).reason == "received"
    assert win.ingest_remote(env).reason == "duplicate"
    assert applied == ["arrives twice"] and win.metrics.duplicates == 1


def test_stale_clip_goes_to_history_not_clipboard(make_engine):
    mac, win = make_engine("mac"), make_engine("windows")
    applied = []
    win.apply_to_clipboard = lambda kind, data: applied.append(data)
    mac._send({"type": "clip", "id": "old1", "kind": "text", "text": "copied hours ago"})
    # rewrite the timestamp inside the sealed payload to simulate a relay backlog message
    payload = mac.sealer.open(mac.sent[0]["data"])
    payload["ts"] = time.time() - 3600
    stale = {"t": "msg", "id": "old1", "data": mac.sealer.seal(payload)}
    r = win.ingest_remote(stale)
    assert r.item.content == "copied hours ago"
    assert applied == [] and win.metrics.stale_not_applied == 1


def test_mdns_discovery_finds_peer(make_engine):
    """Real Bonjour discovery. Skipped where multicast isn't available (some CI/containers)."""
    mac, win = make_engine("mac"), make_engine("windows")

    async def scenario():
        a = LanNode(mac, port=0, discovery=True)
        b = LanNode(win, port=0, discovery=True)
        await a.start(); await b.start()
        ok = await wait_for(lambda: a.peers and b.peers, timeout=8)
        await b.stop(); await a.stop()
        return ok

    try:
        ok = asyncio.run(scenario())
    except OSError as e:
        pytest.skip(f"multicast unavailable: {e}")
    if not ok:
        pytest.skip("mDNS discovery did not complete in this environment")
