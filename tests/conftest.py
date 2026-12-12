import base64
import os

import pytest

os.environ.setdefault("KOPIBOARD_EMBEDDER", "hash")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("KOPIBOARD_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture
def make_engine(home):
    from kopiboard.config import Settings
    from kopiboard.crypto import new_group_key
    from kopiboard.embed import HashEmbedder
    from kopiboard.engine import Engine
    from kopiboard.store import Store

    key = base64.b64encode(new_group_key()).decode()
    created = []

    def _make(name="dev", group_key=key, ocr=None):
        d = home / name
        d.mkdir(exist_ok=True)
        s = Settings(device_name=name, relay_url="ws://test", group_key_b64=group_key)
        e = Engine(s, Store(d / "h.db", embedder=HashEmbedder()), blob_dir=d / "blobs", ocr=ocr)
        e.files.download_dir = d / "Downloads"  # never the real ~/Downloads in tests
        sent = []
        e.send = sent.append
        e.sent = sent
        created.append(e)
        return e

    yield _make
    for e in created:
        e.close()
        e.store.close()
