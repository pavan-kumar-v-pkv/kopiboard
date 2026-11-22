"""Paths and persisted settings.

Everything lives under one data dir (override with CLIPMIND_HOME):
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


def data_dir() -> Path:
    override = os.environ.get("CLIPMIND_HOME")
    if override:
        p = Path(override)
    elif platform.system() == "Windows":
        p = Path(os.environ.get("APPDATA", Path.home())) / "clipmind"
    elif platform.system() == "Darwin":
        p = Path.home() / "Library" / "Application Support" / "clipmind"
    else:
        p = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "clipmind"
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

    @property
    def paired(self) -> bool:
        return bool(self.relay_url and self.group_key_b64)


def config_path() -> Path:
    return data_dir() / "config.json"


def load_settings() -> Settings:
    path = config_path()
    if path.exists():
        raw = json.loads(path.read_text())
        known = {k: v for k, v in raw.items() if k in Settings.__dataclass_fields__}
        return Settings(**known)
    s = Settings()
    save_settings(s)
    return s


def save_settings(s: Settings) -> None:
    path = config_path()
    path.write_text(json.dumps(asdict(s), indent=2))
    try:
        os.chmod(path, 0o600)  # the group key lives here
    except OSError:
        pass
