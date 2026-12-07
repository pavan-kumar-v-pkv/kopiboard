"""Retrieval eval: does search find the clip you meant?

Builds a week of realistic clipboard history (text + OCR'd screenshots) with fixed
timestamps, runs labelled queries, and reports hit@1, hit@5 and MRR for each mode.

  python evals/retrieval_eval.py                    # hash embedder (offline baseline)
  KOPIBOARD_EMBEDDER=fast python evals/retrieval_eval.py   # bge-small (pip install .[embed])
  python evals/retrieval_eval.py --show-misses
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kopiboard.embed import get_embedder  # noqa: E402
from kopiboard.search import search  # noqa: E402
from kopiboard.store import Store, content_hash  # noqa: E402

DATA = Path(__file__).parent / "data"
NOW = datetime(2026, 11, 21, 18, 0)  # Saturday evening; "last tuesday" = Nov 17


def load(name):
    return [json.loads(l) for l in (DATA / name).read_text(encoding="utf-8").splitlines() if l.strip()]


def build_store(path: Path) -> dict[int, str]:
    store = Store(path, embedder=get_embedder())
    id_to_key = {}
    for row in load("history.jsonl"):
        when = (NOW - timedelta(days=row["days_ago"])).replace(hour=row["hour"], minute=0)
        kind = row.get("kind", "text")
        it = store.add(uid=row["key"], kind=kind, content=row["text"],
                       chash=content_hash(kind, row["key"].encode()), created_at=when.timestamp())
        id_to_key[it.id] = row["key"]
    return store, id_to_key


def evaluate(store, id_to_key, mode: str, show_misses: bool):
    queries = load("queries.jsonl")
    h1 = h5 = rr = 0.0
    latencies = []
    misses = []
    for q in queries:
        t0 = time.perf_counter()
        _, hits = search(store, q["q"], k=10, mode=mode, now=NOW)
        latencies.append((time.perf_counter() - t0) * 1000)
        keys = [id_to_key[h.item.id] for h in hits]
        rank = next((i + 1 for i, k in enumerate(keys) if k in q["expect"]), None)
        if rank == 1:
            h1 += 1
        if rank and rank <= 5:
            h5 += 1
        rr += 1 / rank if rank else 0
        if rank != 1:
            misses.append((q["q"], q["expect"], keys[:3], rank))
    n = len(queries)
    latencies.sort()
    result = {"mode": mode, "hit@1": h1 / n, "hit@5": h5 / n, "mrr": rr / n,
              "p50_ms": latencies[n // 2], "p95_ms": latencies[int(n * 0.95) - 1]}
    if show_misses:
        for q, exp, got, rank in misses:
            print(f"  [{mode}] miss: {q!r} expected {exp} got {got} (rank {rank})")
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--show-misses", action="store_true")
    ap.add_argument("--json", type=Path, help="write results to this file")
    args = ap.parse_args()
    with tempfile.TemporaryDirectory() as d:
        store, id_to_key = build_store(Path(d) / "eval.db")
        print(f"embedder: {store.embedder.name}   history: {len(id_to_key)} clips   "
              f"queries: {len(load('queries.jsonl'))}\n")
        rows = [evaluate(store, id_to_key, m, args.show_misses) for m in ("fts", "vector", "hybrid")]
        store.close()
    print(f"\n{'mode':<8}{'hit@1':>8}{'hit@5':>8}{'MRR':>8}{'p50 ms':>9}{'p95 ms':>9}")
    for r in rows:
        print(f"{r['mode']:<8}{r['hit@1']:>8.2f}{r['hit@5']:>8.2f}{r['mrr']:>8.2f}{r['p50_ms']:>9.1f}{r['p95_ms']:>9.1f}")
    if args.json:
        args.json.write_text(json.dumps({"embedder": get_embedder().name, "results": rows}, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
