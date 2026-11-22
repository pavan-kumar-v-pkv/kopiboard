"""Hybrid search over clipboard history.

  "docker command I copied last tuesday"
        │
        ├─ query parser ──► time window (last Tuesday 00:00–24:00), kind filter, cleaned text
        ├─ FTS5 / BM25 ───► keyword hits ("docker")
        ├─ vector search ─► semantic hits ("docker run …", "compose up")
        └─ Reciprocal Rank Fusion + small recency prior ──► ranked results

Modes `fts`, `vector`, `hybrid` exist so evals/retrieval_eval.py can compare them.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np

from .store import Item, Store

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
IMAGE_WORDS = r"\b(screenshots?|screen ?shots?|images?|pictures?|pics?|photos?)\b"
FILLER = re.compile(
    r"\b(that|the|a|an|i|me|my|which|copied|copy|pasted|from|on|in|at|was|were|did|find|show|"
    r"with|some|thing|one|around|about|ago)\b", re.I)


@dataclass
class ParsedQuery:
    text: str
    since: float | None = None
    until: float | None = None
    kind: str | None = None
    notes: list[str] = field(default_factory=list)


def _day_bounds(d: datetime) -> tuple[float, float]:
    start = d.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


def parse_query(q: str, now: datetime | None = None) -> ParsedQuery:
    now = now or datetime.now()
    text = q
    pq = ParsedQuery(text="")

    def cut(pattern: str):
        nonlocal text
        m = re.search(pattern, text, re.I)
        if m:
            text = text[:m.start()] + " " + text[m.end():]
        return m

    if cut(IMAGE_WORDS):
        pq.kind = "image"; pq.notes.append("images only")

    if m := cut(r"\b(\d+)\s+(day|week|hour)s?\s+ago\b"):
        n, unit = int(m.group(1)), m.group(2).lower()
        delta = {"day": timedelta(days=n), "week": timedelta(weeks=n), "hour": timedelta(hours=n)}[unit]
        if unit == "hour":
            pq.since, pq.until = (now - delta - timedelta(hours=1)).timestamp(), (now - delta + timedelta(hours=1)).timestamp()
        else:
            pq.since, pq.until = _day_bounds(now - delta)
        pq.notes.append(m.group(0))
    elif cut(r"\btoday\b|\bthis morning\b"):
        pq.since, pq.until = _day_bounds(now); pq.notes.append("today")
    elif cut(r"\byesterday\b"):
        pq.since, pq.until = _day_bounds(now - timedelta(days=1)); pq.notes.append("yesterday")
    elif cut(r"\bthis week\b"):
        start = now - timedelta(days=now.weekday())
        pq.since = _day_bounds(start)[0]; pq.notes.append("this week")
    elif cut(r"\blast week\b"):
        start = now - timedelta(days=now.weekday() + 7)
        pq.since, pq.until = _day_bounds(start)[0], _day_bounds(start + timedelta(days=7))[0]
        pq.notes.append("last week")
    elif cut(r"\blast month\b|\bpast month\b"):
        pq.since = (now - timedelta(days=30)).timestamp(); pq.notes.append("last 30 days")
    elif m := cut(r"\b(last|on|this past)?\s*(" + "|".join(WEEKDAYS) + r")\b"):
        target = WEEKDAYS.index(m.group(2).lower())
        back = (now.weekday() - target) % 7 or 7  # most recent *past* occurrence
        pq.since, pq.until = _day_bounds(now - timedelta(days=back))
        pq.notes.append(m.group(2).lower())

    text = FILLER.sub(" ", text)
    pq.text = " ".join(text.split())
    return pq


def _fts_query(text: str) -> str:
    terms = re.findall(r"[\w]+", text.lower())
    if not terms:
        return ""
    # OR for recall; prefix-match each term so "kube" finds "kubectl"
    return " OR ".join(f'"{t}"*' for t in terms)


@dataclass
class Hit:
    item: Item
    score: float
    via: list[str]


def search(store: Store, query: str, k: int = 10, mode: str = "hybrid", now: datetime | None = None,
           rrf_k: int = 60) -> tuple[ParsedQuery, list[Hit]]:
    pq = parse_query(query, now)
    filt = dict(kind=pq.kind, since=pq.since, until=pq.until)

    if not pq.text:
        return pq, [Hit(it, 0.0, ["recent"]) for it in store.recent(k, **filt)]

    pool = max(k * 5, 50)
    rankings: dict[str, list[int]] = {}

    if mode in ("fts", "hybrid"):
        rankings["keyword"] = [i for i, _ in store.fts(_fts_query(pq.text), pool, **filt)]

    if mode in ("vector", "hybrid"):
        ids, mat = store.vectors(**filt)
        if len(ids):
            qv = store.embedder.embed([pq.text])[0]
            sims = mat @ qv
            order = np.argsort(-sims)[:pool]
            rankings["semantic"] = [int(ids[j]) for j in order if sims[j] > 0.05]

    fused: dict[int, float] = {}
    via: dict[int, list[str]] = {}
    for name, ranked in rankings.items():
        for rank, item_id in enumerate(ranked):
            fused[item_id] = fused.get(item_id, 0.0) + 1.0 / (rrf_k + rank + 1)
            via.setdefault(item_id, []).append(name)

    hits = []
    now_ts = (now or datetime.now()).timestamp()
    for item_id, score in fused.items():
        item = store.get(item_id)
        if not item:
            continue
        age_days = max(0.0, (now_ts - item.created_at) / 86400)
        score += 0.002 / (1 + age_days)  # tiny recency prior: breaks ties toward newer clips
        hits.append(Hit(item, score, via[item_id]))
    hits.sort(key=lambda h: -h.score)
    return pq, hits[:k]
