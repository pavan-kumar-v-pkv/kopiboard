from datetime import datetime, timedelta

from kopiboard.embed import HashEmbedder
from kopiboard.search import parse_query, search
from kopiboard.store import Store, content_hash

NOW = datetime(2026, 11, 21, 13, 0)  # a Saturday


def add(store, text, when, kind="text"):
    return store.add(uid=content_hash(kind, text.encode())[:16], kind=kind, content=text,
                     chash=content_hash(kind, text.encode()), created_at=when.timestamp())


def test_parse_weekday_means_most_recent_past_day():
    pq = parse_query("that docker command I copied last tuesday", now=NOW)
    assert pq.text == "docker command"
    assert datetime.fromtimestamp(pq.since).date() == datetime(2026, 11, 17).date()
    assert pq.until - pq.since == 86400


def test_parse_image_and_yesterday():
    pq = parse_query("screenshot with the invoice number yesterday", now=NOW)
    assert pq.kind == "image"
    assert "invoice" in pq.text
    assert datetime.fromtimestamp(pq.since).date() == datetime(2026, 11, 20).date()


def test_time_filter_and_hybrid_ranking(tmp_path):
    s = Store(tmp_path / "h.db", embedder=HashEmbedder())
    tue = datetime(2026, 11, 17, 15, 0)
    add(s, "docker compose up -d --build api", tue)
    add(s, "docker ps -a", NOW - timedelta(hours=1))
    add(s, "lunch at 1?", tue)
    pq, hits = search(s, "docker command last tuesday", now=NOW)
    assert hits[0].item.content.startswith("docker compose")
    assert all("docker ps" not in h.item.content for h in hits)


def test_semantic_side_finds_partial_words(tmp_path):
    s = Store(tmp_path / "h.db", embedder=HashEmbedder())
    add(s, "kubectl get pods -n payments", NOW)
    add(s, "groceries: milk, eggs", NOW)
    _, hits = search(s, "kubect pods", now=NOW, mode="vector")
    assert hits[0].item.content.startswith("kubectl")


def test_dedupe_bumps_instead_of_duplicating(tmp_path):
    s = Store(tmp_path / "h.db", embedder=HashEmbedder())
    a = add(s, "same text", NOW - timedelta(days=2))
    b = add(s, "same text", NOW)
    assert a.id == b.id and s.stats()["items"] == 1
    assert s.get(a.id).created_at == NOW.timestamp()


def test_empty_query_with_filters_lists_recent(tmp_path):
    s = Store(tmp_path / "h.db", embedder=HashEmbedder())
    add(s, "old", NOW - timedelta(days=3))
    add(s, "new", NOW - timedelta(minutes=5))
    _, hits = search(s, "today", now=NOW)
    assert [h.item.content for h in hits] == ["new"]
