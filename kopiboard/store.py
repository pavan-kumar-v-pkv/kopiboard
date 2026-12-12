"""Local clipboard history: SQLite + FTS5 for keywords, float32 vectors for semantics.

History is plaintext on purpose (it is local and must be searchable). Protect it the way
you protect the rest of your home directory: full-disk encryption (FileVault/BitLocker).
Secrets are filtered before they reach this layer.
"""
from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .embed import get_embedder

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id            INTEGER PRIMARY KEY,
    uid           TEXT UNIQUE NOT NULL,
    created_at    REAL NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('text','image','file')),
    content       TEXT NOT NULL DEFAULT '',   -- clip text, OCR text for images, file name for files
    blob_path     TEXT,                       -- image under blobs/, or the received file's path
    source_device TEXT,
    content_hash  TEXT NOT NULL,
    masked        INTEGER NOT NULL DEFAULT 0, -- 1 if secrets were masked before storing
    pinned        INTEGER NOT NULL DEFAULT 0,
    use_count     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS items_created ON items(created_at);
CREATE INDEX IF NOT EXISTS items_hash ON items(content_hash);

CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
    content, content='items', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS items_ai AFTER INSERT ON items BEGIN
  INSERT INTO items_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TRIGGER IF NOT EXISTS items_ad AFTER DELETE ON items BEGIN
  INSERT INTO items_fts(items_fts, rowid, content) VALUES('delete', old.id, old.content);
END;
CREATE TRIGGER IF NOT EXISTS items_au AFTER UPDATE OF content ON items BEGIN
  INSERT INTO items_fts(items_fts, rowid, content) VALUES('delete', old.id, old.content);
  INSERT INTO items_fts(rowid, content) VALUES (new.id, new.content);
END;

CREATE TABLE IF NOT EXISTS embeddings (
    item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    model   TEXT NOT NULL,
    vec     BLOB NOT NULL
);
"""


@dataclass
class Item:
    id: int
    uid: str
    created_at: float
    kind: str
    content: str
    blob_path: str | None
    source_device: str | None
    masked: bool
    pinned: bool

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> "Item":
        return cls(r["id"], r["uid"], r["created_at"], r["kind"], r["content"], r["blob_path"],
                   r["source_device"], bool(r["masked"]), bool(r["pinned"]))

    def preview(self, n: int = 120) -> str:
        if self.kind == "file":
            return f"[file] {self.content}"[:n]
        if self.kind == "image":
            label = "[image]"
            return f"{label} {self.content[:n - 8]}".strip() if self.content else label
        one_line = " ".join(self.content.split())
        return one_line if len(one_line) <= n else one_line[: n - 1] + "…"


def content_hash(kind: str, data: bytes) -> str:
    return hashlib.sha256(kind.encode() + b"\0" + data).hexdigest()


class Store:
    def __init__(self, path: str | Path, embedder=None, history_limit: int = 50_000):
        self.path = str(path)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._migrate_kinds()
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)
        self.embedder = embedder or get_embedder()
        self.history_limit = history_limit
        # Bumped on every change to the list, so the window can refresh itself (see /api/events).
        self.revision = 0

    def _migrate_kinds(self) -> None:
        """Databases made before file sharing only allow kind text/image. SQLite can't change a
        CHECK constraint, so rebuild the table once, keeping ids (the search index and the
        embeddings refer to them). Foreign keys stay off so dropping the old table doesn't
        cascade-delete the embeddings."""
        row = self._db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='items'").fetchone()
        if not row or "'file'" in row[0]:
            return
        new_sql = row[0].replace("CHECK (kind IN ('text','image'))", "CHECK (kind IN ('text','image','file'))")
        new_sql = new_sql.replace("CREATE TABLE items", "CREATE TABLE items_new", 1)
        self._db.execute("PRAGMA foreign_keys=OFF")
        try:
            with self._db:
                self._db.execute("DROP TABLE IF EXISTS items_new")
                self._db.execute(new_sql)
                self._db.execute("INSERT INTO items_new SELECT * FROM items")
                self._db.execute("DROP TABLE items")  # also drops its indexes and triggers
                self._db.execute("ALTER TABLE items_new RENAME TO items")
        finally:
            self._db.execute("PRAGMA foreign_keys=ON")
        # SCHEMA (run next) recreates the indexes and FTS triggers.

    # ---------- writes ----------
    def add(self, *, uid: str, kind: str, content: str, chash: str, blob_path: str | None = None,
            source_device: str | None = None, masked: bool = False, created_at: float | None = None) -> Item:
        """Insert a clip. Re-copying identical content moves the existing row to the top."""
        now = created_at or time.time()
        with self._lock:
            existing = self._db.execute("SELECT * FROM items WHERE content_hash=?", (chash,)).fetchone()
            if existing:
                self._db.execute("UPDATE items SET created_at=?, use_count=use_count+1 WHERE id=?",
                                 (now, existing["id"]))
                self._db.commit()
                self.revision += 1  # moved to the top
                return self.get(existing["id"])
            dup_uid = self._db.execute("SELECT id FROM items WHERE uid=?", (uid,)).fetchone()
            if dup_uid:  # replayed message
                return self.get(dup_uid["id"])
            cur = self._db.execute(
                "INSERT INTO items(uid, created_at, kind, content, blob_path, source_device, content_hash, masked)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (uid, now, kind, content, blob_path, source_device, chash, int(masked)))
            item_id = cur.lastrowid
            if content.strip():
                self._embed_and_store(item_id, content)
            self._db.commit()
            self.revision += 1
            self._enforce_limit()
            return self.get(item_id)

    def update_content(self, item_id: int, content: str) -> None:
        """Used when OCR finishes after the image was stored."""
        with self._lock:
            self._db.execute("UPDATE items SET content=? WHERE id=?", (content, item_id))
            self._db.execute("DELETE FROM embeddings WHERE item_id=?", (item_id,))
            if content.strip():
                self._embed_and_store(item_id, content)
            self._db.commit()
            self.revision += 1

    def _embed_and_store(self, item_id: int, content: str) -> None:
        vec = self.embedder.embed([content])[0].astype(np.float32)
        self._db.execute("INSERT OR REPLACE INTO embeddings(item_id, model, vec) VALUES (?,?,?)",
                         (item_id, self.embedder.name, vec.tobytes()))

    def set_pinned(self, item_id: int, pinned: bool) -> None:
        with self._lock:
            self._db.execute("UPDATE items SET pinned=? WHERE id=?", (int(pinned), item_id))
            self._db.commit()
            self.revision += 1

    def delete(self, item_id: int) -> None:
        with self._lock:
            row = self._db.execute("SELECT blob_path FROM items WHERE id=?", (item_id,)).fetchone()
            self._db.execute("DELETE FROM items WHERE id=?", (item_id,))
            self._db.commit()
            self.revision += 1
        if row and row["blob_path"]:
            Path(row["blob_path"]).unlink(missing_ok=True)

    def _enforce_limit(self) -> None:
        n = self._db.execute("SELECT COUNT(*) FROM items WHERE pinned=0").fetchone()[0]
        excess = n - self.history_limit
        if excess > 0:
            for r in self._db.execute("SELECT id FROM items WHERE pinned=0 ORDER BY created_at LIMIT ?",
                                      (excess,)).fetchall():
                self.delete(r["id"])

    def reindex(self) -> int:
        """Re-embed everything (after switching embedders)."""
        with self._lock:
            rows = self._db.execute("SELECT id, content FROM items WHERE content != ''").fetchall()
            self._db.execute("DELETE FROM embeddings")
            for i in range(0, len(rows), 64):
                batch = rows[i:i + 64]
                vecs = self.embedder.embed([r["content"] for r in batch])
                self._db.executemany("INSERT INTO embeddings(item_id, model, vec) VALUES (?,?,?)",
                                     [(r["id"], self.embedder.name, v.astype(np.float32).tobytes())
                                      for r, v in zip(batch, vecs)])
            self._db.commit()
            return len(rows)

    # ---------- reads ----------
    def get(self, item_id: int) -> Item | None:
        r = self._db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        return Item.from_row(r) if r else None

    def get_by_uid(self, uid: str) -> Item | None:
        r = self._db.execute("SELECT * FROM items WHERE uid=?", (uid,)).fetchone()
        return Item.from_row(r) if r else None

    def has_hash(self, chash: str) -> bool:
        return self._db.execute("SELECT 1 FROM items WHERE content_hash=?", (chash,)).fetchone() is not None

    def recent(self, limit: int = 50, kind: str | None = None, since: float | None = None,
               until: float | None = None) -> list[Item]:
        where, params = self._filters(kind, since, until)
        rows = self._db.execute(f"SELECT * FROM items {where} ORDER BY pinned DESC, created_at DESC LIMIT ?",
                                (*params, limit)).fetchall()
        return [Item.from_row(r) for r in rows]

    @staticmethod
    def _filters(kind, since, until, alias: str = "") -> tuple[str, list]:
        a = f"{alias}." if alias else ""
        clauses, params = [], []
        if kind:
            clauses.append(f"{a}kind=?"); params.append(kind)
        if since is not None:
            clauses.append(f"{a}created_at>=?"); params.append(since)
        if until is not None:
            clauses.append(f"{a}created_at<?"); params.append(until)
        return ("WHERE " + " AND ".join(clauses)) if clauses else "", params

    def fts(self, match: str, limit: int, kind=None, since=None, until=None) -> list[tuple[int, float]]:
        where, params = self._filters(kind, since, until, alias="i")
        extra = (" AND " + where[6:]) if where else ""
        sql = (f"SELECT i.id, bm25(items_fts) AS score FROM items_fts JOIN items i ON i.id = items_fts.rowid "
               f"WHERE items_fts MATCH ?{extra} ORDER BY score LIMIT ?")
        try:
            return [(r["id"], -r["score"]) for r in self._db.execute(sql, (match, *params, limit)).fetchall()]
        except sqlite3.OperationalError:
            return []

    def vectors(self, kind=None, since=None, until=None) -> tuple[np.ndarray, np.ndarray]:
        where, params = self._filters(kind, since, until, alias="i")
        rows = self._db.execute(
            f"SELECT e.item_id, e.vec FROM embeddings e JOIN items i ON i.id = e.item_id {where}"
            + (" AND" if where else " WHERE") + " e.model=?", (*params, self.embedder.name)).fetchall()
        if not rows:
            return np.zeros(0, dtype=np.int64), np.zeros((0, self.embedder.dim), dtype=np.float32)
        ids = np.array([r["item_id"] for r in rows], dtype=np.int64)
        mat = np.frombuffer(b"".join(r["vec"] for r in rows), dtype=np.float32).reshape(len(rows), -1)
        return ids, mat

    def stats(self) -> dict:
        q = lambda s: self._db.execute(s).fetchone()[0]
        return {"items": q("SELECT COUNT(*) FROM items"),
                "text": q("SELECT COUNT(*) FROM items WHERE kind='text'"),
                "images": q("SELECT COUNT(*) FROM items WHERE kind='image'"),
                "masked": q("SELECT COUNT(*) FROM items WHERE masked=1"),
                "embedder": self.embedder.name}

    def close(self):
        self._db.close()
