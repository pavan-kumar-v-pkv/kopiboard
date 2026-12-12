# kopiboard sync protocol (v1)

## Goals

1. The relay must not be able to read, alter or forge clips.
2. Pairing must not send the key through the relay.
3. A device that was offline catches up when it reconnects.
4. Secrets never leave the device that copied them.

## Keys

| Value | Derivation | Who knows it |
|---|---|---|
| `K` group key | 32 random bytes (libsodium `randombytes`) | your devices only |
| `token` | `BLAKE2b(key=K, person="clipmind-relay")`, 32 bytes hex | your devices, sent to relay on connect |
| `room` | `sha256(token)[:32]` | relay (routing key) |

The relay sees `token` at auth time, but can't go backwards from it to `K`
(BLAKE2b is a PRF keyed with `K`).

## Pairing

Creating a group (Devices tab, or `kopiboard init`) generates `K` and shows a pairing code:

```
kopiboard1:<base64url({"v":1,"r":"<relay url>","k":"<base64url K>","h":["192.168.0.10:8766", ...]})>
```

`h` is optional: up to 8 local `ip:port` addresses of the device that made the code, private
ranges only, home-LAN addresses first. Joiners dial them right away, so pairing connects even where
mDNS is blocked; the phone also remembers every address that completed a handshake. They are only
hints: a stale or wrong address just fails the mutual-auth handshake. Decoders that predate `h`
ignore it, so the version stays 1.

It is shown as text and a QR code. You move it to the other device yourself
(scan, AirDrop, or paste), so `K` never touches the relay. **The code is as sensitive as a password.**

## Message format

Plaintext payload (before sealing):

```json
{"type":"clip","id":"<16 hex>","kind":"text","text":"...",
 "ts":1763712000.12,"device":"macbook-air","device_id":"<12 hex>"}
{"type":"clip","id":"...","kind":"image","mime":"image/png","image_b64":"...", ...}
```

Sealed with `crypto_secretbox` (XSalsa20-Poly1305, random 24-byte nonce prepended), base64.

Envelope on the wire:

```json
client → relay   {"t":"auth","token":"<64 hex>","since":<last seq seen>}
relay  → client  {"t":"ok","room":"<8 hex>","peers":2,"seq":41}
client → relay   {"t":"msg","id":"<16 hex>","data":"<sealed>"}
relay  → peers   {"t":"msg","seq":42,"id":"...","data":"<sealed>"}
relay  → sender  {"t":"ack","id":"...","seq":42}
```

The relay keeps the last 50 messages per room for 24 h. On connect it replays every
buffered message with `seq > since`.

## Nearby (LAN) transport

Each agent listens on TCP 8766 and advertises `_kopiboard._tcp.local.` over mDNS with TXT
`g=<BLAKE2b(K, "clipmind-mdns")[:8] hex>` (group tag) and `d=<device_id>`. Peers with a
matching tag connect; only the device with the smaller id dials, to avoid duplicate links.

Handshake (`L = BLAKE2b(key=K, person="clipmind-lan")`, `MAC = BLAKE2b(key=L, ...)`):

```
server → client  {"t":"challenge","nonce":Ns,"device_id":S}
client → server  {"t":"auth","nonce":Nc,"device_id":C,"mac":MAC("client|Ns|Nc|C")}
server → client  {"t":"ok","device_id":S,"mac":MAC("server|Nc|Ns|S")}
```

Both sides verify with a constant-time compare and contribute a fresh nonce, so a recorded
handshake can't be replayed. After that, the same sealed `{"t":"msg"}` envelopes flow as
over the relay. Devices on both paths receive each clip twice, and the receiver drops the
second copy by message id.

**Handoff window:** a received clip is written to the clipboard only if its sender
timestamp is under `apply_window_seconds` (120 s) old. Older clips are stored in history only.

## Receiver checks

1. Decrypt with `K`; drop on MAC failure (wrong group or tampered).
2. Drop messages whose `device_id` is our own (echo).
3. Run the secret guard again (defence in depth if a peer runs older rules).
4. Insert by `id`, so a replayed message never creates a second history row.
5. Images must be PNG and under `max_image_bytes`.
6. Write to the clipboard and record the content hash, so the local watcher doesn't
   bounce it back out (loop prevention).

## What the relay can still learn

The relay can see when you copy something, roughly how big it is, and how many devices
you have online. It can also drop or delay messages. Padding and cover traffic are out
of scope for v1.

## v2 plan

* **Short pairing codes via PAKE (SPAKE2/CPace).** A 6-digit code typed on the phone
  would derive `K` without the relay learning it. That replaces moving the long code by hand.
* **Key rotation and device removal.** Today you `unpair`, `init` a new group and re-join.
  v2 would add a signed device list and a re-key message.
* **Per-device signing keys (Ed25519)**, so a compromised device can be identified and evicted.
* **Noise/TLS on the LAN link** for forward secrecy (today clips are sealed with the long-term group key).

## Naming note

The project was called clipmind before it was renamed to kopiboard. The key-derivation labels
(`clipmind-relay`, `clipmind-lan`, `clipmind-mdns`) keep the old name on purpose: they're inputs to
BLAKE2b, so renaming them would change every derived token and key. Pairing codes starting with
`clipmind1:` are still accepted; new codes start with `kopiboard1:`.

## Files

A file is sent as `ceil(size / 524288)` sealed messages (at least one), over nearby connections only:

```json
{"type": "file", "id": "<32 hex>", "name": "report.pdf", "size": 1234567, "mime": "application/pdf",
 "sha256": "<64 hex, whole file>", "chunks": 3, "chunk": 0, "data_b64": "<up to 524288 bytes>",
 "ts": 1765550000.0, "device": "PKV's MacBook Air", "device_id": "<id>"}
```

The envelope id is `<file id>.<chunk>`. Receivers check that `chunks` matches `size`, that each
chunk except the last is exactly 512 KB and the last one is the remainder, write chunks at
`chunk × 524288` in a temp file, and ignore chunks they already have. When every chunk is in, the
SHA-256 must match before the file is moved into Downloads under a sanitised, non-clashing name.
Transfers with no new chunk for 10 minutes are discarded. Limit: 4 GiB.
