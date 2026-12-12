"""Paths and persisted settings.

Everything lives under one data dir (override with KOPIBOARD_HOME):
  config.json   device id, name, relay url, group key (base64), preferences
  history.db    SQLite history (plaintext, local only, never leaves the device)
  blobs/        image files referenced from history
"""
from __future__ import annotations

import json
import os
import platform
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path


def _default_dir(name: str) -> Path:
    if platform.system() == "Windows":
        return Path(os.environ.get("APPDATA", Path.home())) / name
    if platform.system() == "Darwin":
        return Path.home() / "Library" / "Application Support" / name
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / name


def _migrate_from_clipmind(new: Path) -> None:
    """The project used to be called clipmind. Move its folder (key, settings, history, images)
    on first run so nothing is lost, and fix the image paths stored in the database."""
    old = _default_dir("clipmind")
    if new.exists() or not old.is_dir():
        return
    import shutil
    import sqlite3
    shutil.move(str(old), str(new))
    db = new / "history.db"
    if db.exists():
        con = sqlite3.connect(db)
        try:
            con.execute("UPDATE items SET blob_path = replace(blob_path, ?, ?) WHERE blob_path IS NOT NULL",
                        (str(old), str(new)))
            con.commit()
        except sqlite3.Error:
            pass
        finally:
            con.close()


def data_dir() -> Path:
    override = os.environ.get("KOPIBOARD_HOME") or os.environ.get("CLIPMIND_HOME")
    if override:
        p = Path(override)
    else:
        p = _default_dir("kopiboard")
        _migrate_from_clipmind(p)
    p.mkdir(parents=True, exist_ok=True)
    (p / "blobs").mkdir(exist_ok=True)
    return p


@dataclass
class Settings:
    device_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    device_name: str = field(default_factory=platform.node)
    relay_url: str | None = None
    group_key_b64: str | None = None  # 32-byte shared symmetric key; NEVER sent to the relay
    poll_interval: float = 0.5
    sync_images: bool = True
    max_image_bytes: int = 8 * 1024 * 1024
    store_secrets: bool = False  # if True, detected secrets are kept locally (masked), never synced
    history_limit: int = 50_000
    ui_port: int = 8765
    # universal clipboard / nearby sync
    lan_enabled: bool = True
    lan_port: int = 8766
    lan_discovery: bool = True          # mDNS/Bonjour
    static_peers: list = field(default_factory=list)  # ["100.101.42.7:8766", ...]
    nearby_only: bool = False           # don't use the relay even if configured
    apply_window_seconds: int = 120     # remote clips older than this go to history only
    download_dir: str | None = None     # received files; default ~/Downloads

    @property
    def paired(self) -> bool:
        return bool(self.group_key_b64)

    @property
    def use_relay(self) -> bool:
        return bool(self.paired and self.relay_url and not self.nearby_only)


def config_path() -> Path:
    return data_dir() / "config.json"


def load_settings() -> Settings:
    path = config_path()
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8"))
        known = {k: v for k, v in raw.items() if k in Settings.__dataclass_fields__}
        return Settings(**known)
    s = Settings()
    save_settings(s)
    return s


def save_settings(s: Settings) -> None:
    path = config_path()
    path.write_text(json.dumps(asdict(s), indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)  # the group key lives here
    except OSError:
        pass


def reset_sync_cursor() -> None:
    """Forget the relay catch-up position. Must happen whenever the group changes: sequence numbers
    are per room, so a stale cursor from the old group would hide every message in the new one."""
    try:
        (data_dir() / "last_seq").unlink()
    except FileNotFoundError:
        pass


MODES = ("everywhere", "nearby", "internet")


def current_mode(s: Settings) -> str:
    if s.nearby_only:
        return "nearby"
    return "everywhere" if s.lan_enabled else "internet"


def apply_mode(s: Settings, which: str) -> None:
    """everywhere: same-network + relay. nearby: same-network only. internet: relay only."""
    which = {"off-lan": "internet"}.get(which, which)  # old CLI spelling
    if which == "everywhere":
        s.nearby_only, s.lan_enabled = False, True
    elif which == "nearby":
        s.nearby_only, s.lan_enabled = True, True
    elif which == "internet":
        s.nearby_only, s.lan_enabled = False, False
    else:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
