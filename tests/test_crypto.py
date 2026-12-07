import base64
import json

import pytest

from kopiboard.crypto import PairingInfo, Sealer, new_group_key, relay_token, room_id_for_token


def test_seal_roundtrip():
    s = Sealer(new_group_key())
    payload = {"kind": "text", "text": "hello ✓"}
    assert s.open(s.seal(payload)) == payload


def test_ciphertext_hides_plaintext_and_uses_fresh_nonces():
    s = Sealer(new_group_key())
    a, b = s.seal({"text": "secret-ish"}), s.seal({"text": "secret-ish"})
    assert a != b
    assert b"secret-ish" not in base64.b64decode(a)


def test_wrong_key_rejected():
    sealed = Sealer(new_group_key()).seal({"x": 1})
    with pytest.raises(ValueError):
        Sealer(new_group_key()).open(sealed)


def test_tampering_rejected():
    s = Sealer(new_group_key())
    raw = bytearray(base64.b64decode(s.seal({"x": 1})))
    raw[-1] ^= 1
    with pytest.raises(ValueError):
        s.open(base64.b64encode(bytes(raw)).decode())


def test_pairing_code_roundtrip():
    key = new_group_key()
    code = PairingInfo("wss://relay.example.com", key).encode()
    assert code.startswith("kopiboard1:")
    info = PairingInfo.decode(code)
    assert info.key == key and info.relay_url == "wss://relay.example.com"


def test_relay_never_sees_key():
    key = new_group_key()
    token = relay_token(key)
    assert key.hex() not in token
    assert len(token) == 64
    assert room_id_for_token(token) != token
    # deterministic: all devices of a group land in the same room
    assert relay_token(key) == token


def test_bad_pairing_code():
    with pytest.raises(ValueError):
        PairingInfo.decode("not-a-code")
