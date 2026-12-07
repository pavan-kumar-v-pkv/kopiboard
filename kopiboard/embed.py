"""Local text embeddings. Nothing is sent to an API.

* FastEmbedder: BAAI/bge-small-en-v1.5 via ONNX (pip install kopiboard[embed]).
  384 dims, ~130 MB, fast on CPU, good quality for short snippets.
* HashEmbedder: dependency-free fallback using hashed word and character n-grams.
  It's lexical-ish rather than truly semantic, but it handles typos and partial words,
  keeps tests offline, and gives the eval a baseline to beat.

Select with KOPIBOARD_EMBEDDER=fast|hash (default: fast if installed, else hash).
"""
from __future__ import annotations

import hashlib
import os
import re
from functools import lru_cache

import numpy as np


class HashEmbedder:
    name = "hash-ngram-v1"
    dim = 512

    def _features(self, text: str):
        text = text.lower()
        words = re.findall(r"[a-z0-9]+", text)
        for w in words:
            yield "w:" + w, 1.0
            padded = f"#{w}#"
            for i in range(len(padded) - 2):
                yield "c:" + padded[i:i + 3], 0.5
        for a, b in zip(words, words[1:]):
            yield f"b:{a}_{b}", 0.7

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, t in enumerate(texts):
            for feat, w in self._features(t[:4000]):
                h = int.from_bytes(hashlib.blake2b(feat.encode(), digest_size=8).digest(), "little")
                out[row, h % self.dim] += w if (h >> 63) & 1 else -w
        norms = np.linalg.norm(out, axis=1, keepdims=True)
        norms[norms == 0] = 1
        return out / norms


class FastEmbedder:
    name = "bge-small-en-v1.5"
    dim = 384

    def __init__(self):
        from fastembed import TextEmbedding  # type: ignore
        self._model = TextEmbedding("BAAI/bge-small-en-v1.5")

    def embed(self, texts: list[str]) -> np.ndarray:
        vecs = np.array(list(self._model.embed([t[:2000] for t in texts])), dtype=np.float32)
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms[norms == 0] = 1
        return vecs / norms


@lru_cache(maxsize=1)
def get_embedder():
    choice = os.environ.get("KOPIBOARD_EMBEDDER", "auto")
    if choice in ("auto", "fast"):
        try:
            return FastEmbedder()
        except Exception:
            if choice == "fast":
                raise
    return HashEmbedder()
