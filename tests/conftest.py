import base64
import os

import pytest

os.environ.setdefault("CLIPMIND_EMBEDDER", "hash")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CLIPMIND_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture
def make_engine(home):
    from clipmind.config import Settings
    from clipmind.crypto import new_group_key
    from clipmind.embed import HashEmbedder
    from clipmind.engine import Engine
    from clipmind.store import Store

    key = base64.b64encode(new_group_key()).decode()
    created = []

    def _make(name="dev", group_key=key, ocr=None):
        d = home / name
        d.mkdir(exist_ok=True)
        s = Settings(device_name=name, relay_url="ws://test", group_key_b64=group_key)
        e = Engine(s, Store(d / "h.db", embedder=HashEmbedder()), blob_dir=d / "blobs", ocr=ocr)
        sent = []
        e.send = sent.append
        e.sent = sent
        created.append(e)
        return e

    yield _make
    for e in created:
        e.close()
        e.store.close()
