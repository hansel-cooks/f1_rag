"""Precedents (/incidents/{id}/similar): fact-vector similarity with explained bonuses, no
self-match, no synthetic records for real incidents, store vector reads, API limits."""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import Chunk, Incident
from app.retrieval.embeddings import HashEmbedder
from app.retrieval.indexer import index_vectors, sync_chunks
from app.retrieval.precedents import (
    SAME_CATEGORY_BONUS,
    SHARED_ARTICLE_BONUS,
    articles_of,
    similar_incidents,
)
from app.retrieval.sqlstore import SqlVectorStore
from app.retrieval.vectorstore import MemoryStore
from tests.test_ask import api  # noqa: F401 - pytest fixture
from tests.test_retrieval import loaded  # noqa: F401 - pytest fixture
from tests.test_sqlstore import _sessions


def _indexed(db):
    store, emb = MemoryStore(), HashEmbedder()
    chunks, _ = sync_chunks(db)
    index_vectors(chunks, emb, store)
    return store


def test_precedents_rank_by_facts_with_explained_bonuses(loaded):  # noqa: F811
    store = _indexed(loaded)
    incidents = loaded.scalars(select(Incident).order_by(Incident.id)).all()
    target = incidents[0]
    found = similar_incidents(loaded, store, target.id, k=10)
    assert found, "synthetic incidents have synthetic precedents"
    ids = [p.incident.id for p in found]
    assert target.id not in ids and len(ids) == len(set(ids))
    assert [p.score for p in found] == sorted((p.score for p in found), reverse=True)
    for p in found:
        bonus = (SAME_CATEGORY_BONUS if p.same_category else 0) + (SHARED_ARTICLE_BONUS if p.shared_articles else 0)
        assert abs(p.score - (p.fact_similarity + bonus)) < 1e-3
        assert p.same_category == (p.incident.category == target.category)
        assert set(p.shared_articles) == articles_of(target) & articles_of(p.incident)
        assert p.same_event == (p.incident.event_id == target.event_id)
    assert len(similar_incidents(loaded, store, target.id, k=1) or []) == 1


def test_unknown_incident_and_incident_without_vectors(loaded):  # noqa: F811
    assert similar_incidents(loaded, MemoryStore(), 999_999) is None
    first = loaded.scalars(select(Incident)).first()
    assert similar_incidents(loaded, MemoryStore(), first.id) == []  # nothing indexed


def test_real_incident_never_gets_synthetic_precedents(loaded):  # noqa: F811
    store = _indexed(loaded)
    target = loaded.scalars(select(Incident)).first()
    target.is_synthetic = False  # pretend it is real; every other record is synthetic
    loaded.flush()
    assert similar_incidents(loaded, store, target.id) == []


def test_sql_store_reads_back_vectors(loaded):  # noqa: F811
    emb = HashEmbedder()
    chunks, _ = sync_chunks(loaded)
    mem, sql = MemoryStore(), SqlVectorStore(_sessions(loaded), "rc_chunks__test")
    index_vectors(chunks, emb, mem)
    index_vectors(chunks, emb, sql)
    ids = list(loaded.scalars(select(Chunk.id).where(Chunk.kind == "decision_fact")))
    a, b = mem.vectors(ids + [987_654]), sql.vectors(ids + [987_654])
    assert set(a) == set(b) == set(ids)
    for i in ids:  # the SQL store keeps unit vectors; HashEmbedder output is unit length
        assert max(abs(x - y) for x, y in zip(a[i], b[i], strict=True)) < 1e-5
    target = loaded.scalars(select(Incident)).first()
    assert [p.incident.id for p in similar_incidents(loaded, sql, target.id)] == \
        [p.incident.id for p in similar_incidents(loaded, mem, target.id)]


def test_similar_endpoint(api):  # noqa: F811
    first = api.get("/api/v1/incidents", params={"include_synthetic": True}).json()["items"][0]
    r = api.get(f"/api/v1/incidents/{first['id']}/similar", params={"k": 2})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["incident_id"] == first["id"] and "cosine" in body["method"]
    assert 1 <= len(body["items"]) <= 2
    item = body["items"][0]
    for key in ("score", "fact_similarity", "same_category", "same_event", "shared_articles",
                "penalties", "outcome", "drivers", "source"):
        assert key in item
    assert item["id"] != first["id"]
    assert api.get("/api/v1/incidents/999999/similar").status_code == 404
    assert api.get(f"/api/v1/incidents/{first['id']}/similar", params={"k": 11}).status_code == 422
