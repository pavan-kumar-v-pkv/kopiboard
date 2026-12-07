"""End-to-end encryption and pairing codes.

Trust model (v1)
----------------
* A *group* is the set of your devices. It shares one random 32-byte key.
* The key travels between devices only inside the pairing code (QR or copy/paste),
  never through the relay.
* Every clip is sealed with XSalsa20-Poly1305 (libsodium SecretBox) under that key,
  so the relay sees only ciphertext and cannot read or forge clips.
* The relay routes by a *room id* derived from the key with keyed BLAKE2b. Knowing the
  room id does not reveal the key. The client authenticates to the relay with a separate
  derived token, and the relay stores only sha256(token).

See docs/PROTOCOL.md for the wire format and the v2 plan (PAKE short codes, key rotation).
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets as pysecrets
from dataclasses import dataclass, field

import nacl.secret
import nacl.utils
from nacl.exceptions import CryptoError
from nacl.hash import blake2b
from nacl.encoding import RawEncoder

PROTOCOL_VERSION = 1
PAIRING_PREFIX = "kopiboard1:"
LEGACY_PREFIXES = ("clipmind1:",)  # codes made before the rename


def new_group_key() -> bytes:
    return nacl.utils.random(nacl.secret.SecretBox.KEY_SIZE)


def _derive(key: bytes, purpose: bytes, size: int = 32) -> bytes:
    # personalisation is limited to 16 bytes in BLAKE2b
    return blake2b(b"", key=key, person=purpose[:16].ljust(16, b"\0"), digest_size=size, encoder=RawEncoder)


def relay_token(key: bytes) -> str:
    """Secret bearer token presented to the relay to join the group's room."""
    # The "clipmind-*" derivation labels predate the rename to kopiboard. They are protocol
    # constants, not branding: changing them would change every derived key (see docs/PROTOCOL.md).
    return _derive(key, b"clipmind-relay").hex()


def room_id_for_token(token: str) -> str:
    """What the relay actually stores/indexes on. Computable by relay from the token."""
    return hashlib.sha256(token.encode()).hexdigest()[:32]


class Sealer:
    def __init__(self, key: bytes):
        if len(key) != nacl.secret.SecretBox.KEY_SIZE:
            raise ValueError("group key must be 32 bytes")
        self._box = nacl.secret.SecretBox(key)

    def seal(self, payload: dict) -> str:
        data = json.dumps(payload, separators=(",", ":")).encode()
        return base64.b64encode(self._box.encrypt(data)).decode()  # nonce is prepended

    def open(self, sealed: str) -> dict:
        try:
            data = self._box.decrypt(base64.b64decode(sealed))
        except (CryptoError, ValueError) as e:
            raise ValueError("could not decrypt: wrong key or tampered message") from e
        return json.loads(data)


@dataclass
class PairingInfo:
    relay_url: str
    key: bytes
    # "ip:port" hints for reaching the device that made the code directly, so a phone can connect
    # right after scanning even where mDNS discovery is blocked. Optional; old clients ignore it.
    hosts: list[str] = field(default_factory=list)

    def encode(self) -> str:
        fields = {"v": PROTOCOL_VERSION, "r": self.relay_url, "k": base64.urlsafe_b64encode(self.key).decode()}
        if self.hosts:
            fields["h"] = list(self.hosts)
        body = json.dumps(fields, separators=(",", ":")).encode()
        return PAIRING_PREFIX + base64.urlsafe_b64encode(body).decode().rstrip("=")

    @classmethod
    def decode(cls, code: str) -> "PairingInfo":
        code = code.strip()
        prefix = next((p for p in (PAIRING_PREFIX, *LEGACY_PREFIXES) if code.startswith(p)), None)
        if prefix is None:
            raise ValueError("not a kopiboard pairing code")
        b64 = code[len(prefix):]
        b64 += "=" * (-len(b64) % 4)
        body = json.loads(base64.urlsafe_b64decode(b64))
        if body.get("v") != PROTOCOL_VERSION:
            raise ValueError(f"unsupported pairing code version {body.get('v')}")
        key = base64.urlsafe_b64decode(body["k"])
        if len(key) != 32:
            raise ValueError("bad key in pairing code")
        hosts = [h for h in body.get("h", []) if isinstance(h, str) and 0 < len(h) <= 64][:8]
        return cls(relay_url=body["r"], key=key, hosts=hosts)


def new_message_id() -> str:
    return pysecrets.token_hex(8)
