# Setting up clipmind

A complete walkthrough from nothing to "copy on the Mac, paste on the phone". About 10 minutes the first time; after that it runs by itself.

- [1. Install on your computer](#1-install-on-your-computer)
- [2. Create your group](#2-create-your-group)
- [3. Add your phone](#3-add-your-phone)
- [4. Add another computer](#4-add-another-computer)
- [5. Daily use](#5-daily-use)
- [Troubleshooting](#troubleshooting)
- [Start over from scratch](#start-over-from-scratch)

---

## 1. Install on your computer

Needs Python 3.10 or newer (`python3 --version`).

**macOS**

```bash
git clone https://github.com/pavan-kumar-v-pkv/clipmind
cd clipmind
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[embed,mac]"
clipmind app
```

**Windows** (PowerShell)

```powershell
git clone https://github.com/pavan-kumar-v-pkv/clipmind
cd clipmind
py -m venv .venv
.venv\Scripts\activate
pip install -e ".[embed,windows]"
clipmind app
```

`clipmind app` starts clipmind and opens its window in your browser at http://127.0.0.1:8765. The window is served only to this computer; nothing on the network can open it.

The first time, macOS or Windows may ask whether Python can **accept incoming connections**. Click **Allow**: that's how your other devices reach this one.

## 2. Create your group

A *group* is the set of your own devices. They share one encryption key, so only they can read each other's clips.

1. In the window, open **Devices**.
2. Check the name (this is what your other devices will show), e.g. *PKV's MacBook Air*.
3. Click **Create group**.
   - Leave **Sync over the internet too** empty if your devices are usually on the same Wi-Fi. You can add a relay later.
4. A QR code appears. Keep this page open for the next step.
5. Tick **Start clipmind when I log in**. From now on you never need the terminal on this computer.

## 3. Add your phone

**Install the app (Android 10+):**

1. On the phone, open the [android-latest release](https://github.com/pavan-kumar-v-pkv/clipmind/releases/tag/android-latest) and download `clipmind-android.apk`.
2. Open it and allow installs from your browser when asked.

**Pair:**

1. Open clipmind on the phone → **Scan QR code** → scan the QR on your computer.
2. Allow notifications (the app keeps a small notification while it syncs).
3. Settings → Apps → clipmind → Battery → **Unrestricted**. Samsung and other phones otherwise close background apps and sync stops.
4. Add the **Send clip** tile: pull down Quick Settings → pencil/edit → drag **Send clip** in.

Within a few seconds the phone shows **Connected to <your computer>**, and the computer's Devices tab lists the phone with a green dot.

The QR code includes your computer's current local address, so the phone connects straight away even on networks where automatic discovery doesn't work. Once connected, the phone remembers the address.

## 4. Add another computer

1. Install on it ([step 1](#1-install-on-your-computer)) and run `clipmind app`.
2. On a computer that's already set up: **Devices → Show QR code → Copy code**. Send the code to yourself (it's your encryption key: don't post it anywhere public).
3. On the new computer: **Devices** → paste into **Join group** → **Join group**.
4. Tick **Start clipmind when I log in**.

## 5. Daily use

| You want to | Do this |
|---|---|
| Copy on a computer, paste on another computer | Just copy. It arrives on the other one's clipboard. |
| Copy on a computer, paste on the phone | Just copy. It's on the phone's clipboard and in the app's **Recent** list. |
| Copy on the phone, paste on a computer | Copy, then tap the **Send clip** tile (or the notification button, or Share → **Send to computer**). Android doesn't let apps read the clipboard in the background, so this needs one tap. |
| Find something you copied days ago | Open the window (`clipmind app` or the bookmark) → type what you remember: *"docker command last tuesday"*, *"screenshot invoice"*. ↑/↓ then Enter copies it. |
| Copy a password | Nothing to do. Passwords, API keys and tokens are detected and never sent to other devices. |

A clip only jumps onto another device's clipboard if it arrives within 2 minutes. Older ones (e.g. a device was asleep) go into history instead of overwriting what you have on your clipboard.

---

## Troubleshooting

**The phone says "Looking for your computer…"**

1. Phone and computer on the same Wi-Fi? (A guest network counts as different.) Phone VPN off?
2. Is clipmind running on the computer? The window at http://127.0.0.1:8765 should load.
3. Tap **Scan QR again** on the phone and scan the computer's QR (Devices → Show QR code). This refreshes the computer's address, which changes when you move networks or the router restarts.
4. Still nothing: on the computer, the Devices tab shows *This computer's address: 192.168.x.x*. Type that into the phone: Settings → **Computer not found automatically?** → Add.
5. Make the address permanent: in your router's admin page (often http://192.168.0.1 or http://192.168.1.1) look for **DHCP reservation** / **Address reservation** and reserve the computer's current IP.

**Typing the address doesn't work either**

The connection is being blocked. Check, on the computer:

```bash
lsof -nP -iTCP:8766 -sTCP:LISTEN     # macOS: should print a Python line
```

- Nothing printed: clipmind's nearby sync isn't running. Check the Devices tab for a *Problem:* line, or run `clipmind run -v` in a terminal and look for errors.
- macOS: System Settings → Network → Firewall → Options → **Python** must be *Allow incoming connections*.
- Windows: Windows Security → Firewall → Allow an app → tick **Python** for *Private* networks.
- From the phone (in Termux): `curl -s -o /dev/null -w "%{http_code}\n" --max-time 3 http://<computer-ip>:8766`. `426` = reachable (good). `000` = blocked: usually the router's **AP isolation** / **client isolation** setting, common on mesh, ISP and office Wi-Fi. Turn it off, or use a relay.

**Two computers don't see each other**

Same checks as above. On either one, Devices → **Devices don't find each other? Add one by IP** → type the other's address.

**It works at home but not elsewhere**

Nearby sync needs both devices on the same network. To sync from anywhere, run a relay (see the README: `clipmind-relay --port 8787`, ideally behind HTTPS) and create the group with its `wss://` address, or use Tailscale and add each device's `100.x` address as a peer.

**Copying on the phone does nothing**

Expected: Android blocks background clipboard reading. Use the **Send clip** tile after copying.

**The phone stopped syncing after a while**

Battery optimisation closed it. Settings → Apps → clipmind → Battery → **Unrestricted**, and don't swipe the app away from recents.

**Searching an image finds nothing**

Text in screenshots is read on the computer that received them (Apple Vision on macOS, Windows OCR on Windows). Install the platform extra (`.[mac]` / `.[windows]`) and run `clipmind reindex`.

---

## Start over from scratch

**macOS**

```bash
pkill -f clipmind
rm -f ~/Library/LaunchAgents/dev.clipmind.agent.plist
rm -rf ~/Library/Application\ Support/clipmind     # deletes the key AND your clip history
```

To keep history and only forget the group: Devices → **Leave group** (or `clipmind unpair`).

**Windows**: stop clipmind, run `clipmind autostart off`, then delete `%APPDATA%\clipmind`.

**Phone**: Settings → Apps → clipmind → Storage → **Clear data**.

Then start again at [step 1](#1-install-on-your-computer) (skip the install if it's still there).
