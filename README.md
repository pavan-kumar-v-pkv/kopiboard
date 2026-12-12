# kopiboard

**An end-to-end encrypted clipboard that syncs across your devices and remembers everything you copied, without remembering your passwords.**

Copy on your Mac and paste on your Windows PC, the way Apple's Universal Clipboard works but across platforms. A week later, search for *"that docker command I copied last Tuesday"* or *"the screenshot with the invoice number"* and get it back in milliseconds. API keys and passwords are caught before they're synced or indexed.

![kopiboard demo: natural-language search over clipboard history, OCR'd screenshot from the phone, a masked API key, and pairing a device by QR](docs/demo.gif)

<sub>The local window with sample data: "last tuesday" becomes a date filter, a screenshot sent from the phone is found by its text, the API key was blocked from syncing, and devices pair by scanning a QR.</sub>

> Status: v0.1. The desktop agent (macOS, Windows, Linux), the Android app, the zero-knowledge relay, hybrid search, the secret guard and file sharing work and are tested; clip sync has been tested end to end between a MacBook Air (M1), a Galaxy S24 Ultra and a OnePlus Nord 2.

---

## Why

Clipboard sync between platforms is patchy. Apple's Universal Clipboard is Apple-only, and Phone Link mostly covers Windows and Android. The tools that do work across platforms (KDE Connect, ClipCascade and others) treat the clipboard as a pipe, so once something scrolls out of history it's gone.

kopiboard treats your clipboard as **searchable memory**:

| | Plain clipboard sync | kopiboard |
|---|---|---|
| Mac ⇄ Windows ⇄ Linux | ✓ | ✓ |
| Android phone ⇄ computer | partly | ✓ automatic to the phone, one tap from the phone |
| Universal clipboard on the same Wi-Fi, no server needed | rarely | ✓ Bonjour discovery + direct encrypted link |
| End-to-end encrypted, self-hostable relay | sometimes | ✓ (relay sees ciphertext only) |
| Searchable history | keyword, if any | hybrid keyword + semantic, with time and type filters |
| Text inside screenshots | ✗ | ✓ OCR (Apple Vision / Windows OCR / Tesseract) |
| Never syncs secrets | ✗ | ✓ 18 credential formats + entropy + password-manager hints |
| Send files between devices | separate app | ✓ any file, any size up to 4 GB, encrypted, straight to Downloads |

## How it works

```mermaid
flowchart LR
  subgraph Mac["MacBook (agent)"]
    W1[Clipboard watcher] --> G1{Secret guard}
    G1 -- secret --> X1[dropped / masked locally]
    G1 -- ok --> H1[(History<br/>SQLite FTS5 + vectors)]
    G1 -- ok --> S1[Seal<br/>XSalsa20-Poly1305]
  end
  S1 -- ciphertext --> R[[Relay<br/>zero-knowledge<br/>24h backlog]]
  R -- ciphertext --> O2
  subgraph Win["Windows PC (agent)"]
    O2[Open + verify] --> G2{Secret guard}
    G2 --> H2[(History)]
    G2 --> C2[Write to clipboard<br/>loop-safe]
  end
  H1 --> Q[Search UI · CLI<br/>hybrid retrieval]
```

* **Watcher.** Uses the OS change counter (`NSPasteboard.changeCount`, `GetClipboardSequenceNumber`) so it only reads the clipboard when it changes. It skips copies marked concealed by password managers (`org.nspasteboard.ConcealedType`, `ExcludeClipboardContentFromMonitorProcessing`).
* **Secret guard.** Provider regexes (AWS, GitHub, OpenAI, Anthropic, Slack, Stripe, private keys, JWTs, DB URLs…), `password=` style assignments, and length-aware entropy. Detected secrets are never synced. By default they're not stored either, or they can be stored masked.
* **Crypto.** One 32-byte group key per set of devices. It's moved by pairing code or QR and never through the relay. The relay routes by a keyed-BLAKE2b token, so it can't read, alter or forge clips. Full details are in [docs/PROTOCOL.md](docs/PROTOCOL.md).
* **Universal clipboard (nearby sync).** Each agent advertises itself over mDNS/Bonjour and connects directly to your other devices on the same network. Devices prove they hold the group key through mutual challenge-response, so a stranger on the café Wi-Fi can't join. Clips go peer-to-peer in a few milliseconds. With a relay also configured, clips travel both paths and the receiver deduplicates by message id. A **handoff window** (120 s by default) means only fresh clips replace what's on your clipboard. Older ones, like the relay backlog after your laptop wakes up, go into history only.
* **File sharing.** Drag files onto the window (or "Send a file…", or `kopiboard send FILE --to phone`), or on Android use **Share → Send file to computer**. A file travels as 512 KB chunks over the nearby connection, each one sealed exactly like a clip and carrying the file's metadata, so chunks can arrive in any order or twice. The receiver writes them into a temp file at their offset, checks the SHA-256 of the whole file, and only then moves it into Downloads (`Downloads/kopiboard` on Android), never overwriting an existing file. The sender waits for each chunk to reach the socket before sealing the next, so a 4 GB file never sits in memory. Received names are sanitised, so a name like `../../.ssh/authorized_keys` can't escape the folder.
* **Search.** The query parser pulls out time ("last tuesday", "yesterday", "3 days ago") and type ("screenshot") filters. BM25 (FTS5) and vector search then run in parallel and merge with Reciprocal Rank Fusion plus a small recency prior. Embeddings run locally: `bge-small-en-v1.5` via ONNX, or a dependency-free n-gram hash embedder as fallback.
* **OCR.** Runs in a background worker using the OS engine. A screenshot of a key gets its OCR text masked before indexing.

## Quick start

> **New here? Follow the step-by-step [setup guide](docs/SETUP.md)**: install, pair your phone and computers from the window, daily use, and troubleshooting.

Requires Python 3.10+.

```bash
git clone https://github.com/pavan-kumar-v-pkv/kopiboard && cd kopiboard
pip install -e ".[embed]"          # + ".[mac]" on macOS, ".[windows]" on Windows
```

**Simplest setup: the window (no commands after install)**

```bash
kopiboard app        # opens http://127.0.0.1:8765 in your browser and starts the agent
```

1. On the first computer: **Devices → Create group**. A QR code and a copyable code appear.
2. On the phone: kopiboard app → Pair → scan the QR. On another computer: `kopiboard app` → Devices → paste the code → **Join group**.
3. Tick **Start kopiboard when I log in** on each computer. From then on it runs by itself; open the window any time with `kopiboard app` (or bookmark the URL).

Pairing, renaming, switching between Wi-Fi-only and relay, adding a device by IP and leaving the group all take effect immediately, with no restart. `kopiboard autostart on` does the login item from the terminal.

<details><summary>Same thing from the terminal</summary>

```bash
kopiboard init                 # on the Mac: prints a pairing code
kopiboard join 'kopiboard1:…'   # on the Windows PC
kopiboard run                  # on both; they find each other automatically
```
</details>

Allow incoming connections when macOS or Windows Firewall asks (port 8766). If your network blocks discovery (corporate Wi-Fi, guest networks, VPN), point the devices at each other: `kopiboard add-peer 192.168.1.20:8766`. This also works over Tailscale.

**To also sync when you're not on the same network, add a relay:**

**1. Run a relay** somewhere both machines can reach: a home server, a $4 VPS, or just your laptop on the same Wi-Fi or Tailscale network.

```bash
kopiboard-relay --port 8787
# or: docker build -f relay/Dockerfile -t kopiboard-relay . && docker run -p 8787:8787 kopiboard-relay
```

Use `wss://` behind a TLS proxy (Caddy, Cloudflare Tunnel) if the relay is on the public internet. Clips are already end-to-end encrypted, but TLS hides metadata.

**2. Pair your devices**

```bash
# on the Mac
kopiboard init --relay wss://relay.example.com    # prints a pairing code + QR

# on the Windows PC
kopiboard join 'kopiboard1:eyJ2Ijox...'
```

**3. Run the agent on each device**

```bash
kopiboard run            # watches clipboard, syncs, serves the UI at http://127.0.0.1:8765
```

**4. Search**

```bash
kopiboard search "docker command last tuesday"
kopiboard search "invoice screenshot" --copy 1
kopiboard history
```

**5. Send files** (devices on the same Wi-Fi; or drag files onto the window)

```bash
kopiboard send report.pdf                 # to every nearby device
kopiboard send photos.zip --to galaxy     # to one device (name match)
```

### Android

Download `kopiboard-android.apk` from the [android-latest release](../../releases/tag/android-latest) on your phone, install it (allow installs from your browser), then:

1. On your computer, open the window (`kopiboard app`) → Devices → Show QR code (or run `kopiboard pair-code`).
2. In the app, tap **Scan QR code**, or paste the code.
3. Allow notifications, and set **Battery → Unrestricted** for kopiboard (Samsung phones close background apps aggressively).

| Direction | How |
|---|---|
| Computer → phone | Automatic. A foreground service keeps the connection open and puts each new clip on the phone's clipboard. |
| Phone → computer | One tap: the **Send clip** Quick Settings tile, the notification's **Send clipboard** button, or **Share → Copy to computer** from any app. Android 10+ doesn't let any app read the clipboard in the background, so this can't be fully automatic. |
| Files, either way | Computer: drop files on the window or use **Send a file…**. Phone: **Share → Send file to computer** from Photos, Files or any app. Received files land in Downloads and in the history list. Same Wi-Fi only. |

The phone dials your computer directly on the same Wi-Fi. It tries the address in the QR code first, then addresses that worked before, then Bonjour discovery, so pairing connects immediately even on routers that block discovery. It uses the same mutual-auth handshake and encryption as the desktop, and falls back to the relay if one is configured. Secrets copied on the phone are caught by the same guard (ported to Java and checked against the Python rules in CI) and never leave the phone.

**Sync modes:** `kopiboard mode everywhere` (nearby + relay, the default), `kopiboard mode nearby` (same network only, like Apple's), or `kopiboard mode internet` (relay only), or the same choice in the Devices tab.

Or open `http://127.0.0.1:8765`: type a query, use ↑/↓ to move, and press Enter to copy.

To start the agent at login, tick **Start kopiboard when I log in** in the Devices tab, or run `kopiboard autostart on`.

## Evaluation

Two eval suites live in `evals/` and run in CI. The secret-guard job fails the build if recall drops below 0.95.

### Retrieval: does search find the clip you meant?

A synthetic week of realistic history (50 clips: shell commands, SQL, links, notes, and 5 OCR'd screenshots) with 35 labelled queries. The queries mix keyword, paraphrase, temporal ("last tuesday", "yesterday") and image queries.

| Mode | hit@1 | hit@5 | MRR | p50 latency |
|---|---|---|---|---|
| Keyword only (FTS5/BM25) | 0.74 | 0.89 | 0.80 | 0.2 ms |
| Vector only (`bge-small-en-v1.5`) | 0.37 | 0.94 | 0.63 | 5.2 ms |
| **Hybrid (RRF)** | **0.77** | **0.97** | **0.86** | 5.9 ms |

Measured on a MacBook Air M1 with the local ONNX model. Hybrid finds the right clip in the top 5 for 34 of 35 queries.

What the numbers show: the keyword and semantic retrievers fail on different queries. Keyword search misses paraphrases ("undo last commit" → `git reset --soft HEAD~1`), and vector search alone ranks the exact match lower when a query has a distinctive token (a ticket ID, a flag). Fusing them is what lifts hit@5 from 0.89 to 0.97. Vector-only hit@1 is low because most clipboard queries are short and keyword-heavy, which is the argument for hybrid rather than pure embeddings. The offline hash-embedder baseline (`KOPIBOARD_EMBEDDER=hash`) scores 0.74 / 0.91 / 0.82, and CI tracks both.

### Secret guard: precision and recall

70 labelled snippets: 30 fake credentials across 9 categories, and 40 safe look-alikes such as hashes, UUIDs, `os.getenv(...)`, placeholders and integrity hashes.

| Precision | Recall | F1 |
|---|---|---|
| 1.00 | 0.97 | 0.98 |

The one known miss is a 26-character random password with no label. Its entropy sits right at the threshold, and lowering the bar further starts flagging identifiers.

**Caveat:** I wrote both eval sets, and I fixed three false positives (the `getpass`/`getenv` calls and SRI hashes) after running against them, so these numbers are optimistic. The next step is a held-out set built from real (scrubbed) clipboard logs.

```bash
python evals/retrieval_eval.py --show-misses
python evals/secret_eval.py --show-errors
pytest -q        # 83 tests: end-to-end sync through the relay, nearby sync with real mDNS discovery, intruder rejection, file transfers
cd android && ./gradlew testDebugUnitTest   # Android crypto + secret guard must match the Python implementation byte-for-byte
```

## Security model

| Threat | Mitigation |
|---|---|
| Relay operator reads your clips | E2E encryption; relay only ever holds ciphertext |
| Relay forges or edits clips | Poly1305 MAC; receivers drop anything that doesn't verify |
| Replay of old messages | Message ids are unique in history, so replays are no-ops |
| Stranger joins your room | Room requires a token derived from the group key |
| Password manager copies get synced | Concealed-type hints from the OS are respected |
| You paste an API key | Secret guard on send *and* receive; masked or dropped |
| Someone on the same Wi-Fi connects to your agent | Mutual challenge-response proves group-key possession before any data flows; clips are still sealed |
| A peer sends a file named `../../something` | Names are reduced to a plain file name and saved inside Downloads only; nothing is ever overwritten or opened automatically |
| A file is corrupted or tampered with in transit | Every chunk is authenticated, and the whole file's SHA-256 is checked before it's saved; failures are discarded |
| Same clip arrives via LAN and relay | Deduplicated by message id; applied once |
| Stale clip overwrites your clipboard after wake | 120 s handoff window; older clips go to history only |
| A website talks to the local UI | UI binds to 127.0.0.1 with a Host-header check (DNS rebinding) and a custom header on writes (CSRF) |
| Laptop stolen | History is plaintext SQLite on disk; rely on FileVault or BitLocker |

Not covered in v1: metadata (when you copy, roughly how much) is visible to the relay, there's no key rotation (re-pair to rotate), and there are no per-device keys. See the v2 plan in [PROTOCOL.md](docs/PROTOCOL.md).

## Roadmap

- [x] Desktop agent: text and image sync, history, hybrid search, OCR, secret guard
- [x] Zero-knowledge relay with offline backlog, rate limits, Docker
- [x] Universal clipboard: Bonjour discovery, direct authenticated LAN sync, nearby-only mode, handoff window
- [x] Retrieval and secret evals in CI
- [x] **Android app** (Kotlin + Compose): automatic computer→phone, Quick Settings tile / notification / Share for phone→computer, QR pairing, nearby + relay
- [x] Pairing from the window (QR + code, live re-pair, no restart), start at login, window updates live
- [x] **File sharing** between computers and phones over the nearby connection (chunked, checksummed, up to 4 GB)
- [x] Global hotkey: **⌥V** clipboard history on macOS through [WinMode](https://github.com/pavan-kumar-v-pkv/winmode), reading kopiboard's history
- [ ] Android: clipboard history search on the phone, Material You widget
- [ ] Files over the relay (when devices aren't on the same network), resumable transfers
- [ ] Copied file paths (copy a file in Finder/Explorer, paste it on the other computer)
- [ ] PAKE short pairing codes, key rotation, per-device Ed25519 keys
- [ ] Lazy transfer for large images (send a promise, fetch on paste via NSPasteboard providers / Windows delayed rendering)
- [ ] "Ask your clipboard": a local LLM answers questions over history ("what was the PNR for my Delhi flight?")

## Project layout

```
kopiboard/
  clipboard.py     OS watcher, concealed-type detection, loop prevention
  secret_guard.py  credential regexes, assignment + entropy rules, masking
  crypto.py        group key, relay token, SecretBox sealing, pairing codes
  engine.py        ingest pipeline for local and remote clips, metrics
  files.py         file sharing: chunking, reassembly, checksum, safe names
  agent.py         runs and restarts the relay + nearby transports (live re-pairing, retries)
  autostart.py     start at login (LaunchAgent / Windows Run key / XDG autostart)
  config.py        settings, data folder (and migration from the clipmind name)
  qr.py            pairing QR codes
  store.py         SQLite + FTS5 + embeddings, dedupe, retention
  search.py        query parser (time/type), BM25 + vector, RRF fusion
  embed.py         bge-small (ONNX) or offline hash embedder
  ocr.py           Apple Vision / Windows OCR / Tesseract
  sync.py          relay WebSocket client with backoff and catch-up
  lan.py           universal clipboard: mDNS discovery, mutual-auth direct links
  web.py, static/  local window + JSON API: search, pairing, devices, file upload/transfers, live events (SSE)
  cli.py           app, run, autostart, send, init, join, pair-code, search, history, stats, reindex
relay/             zero-knowledge relay server + Dockerfile
android/           Android app: Java crypto core (tested against PyNaCl vectors), Kotlin transports, service, UI
evals/             retrieval + secret-guard evals and datasets
tests/             83 tests incl. end-to-end relay sync, nearby sync and file transfers
docs/PROTOCOL.md   wire format, key derivation, file transfer, threat model, v2 plan
docs/SETUP.md      step-by-step setup, daily use, troubleshooting
```

## License

MIT
