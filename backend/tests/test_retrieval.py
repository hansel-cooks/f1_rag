"""Chunking, indexing and dense retrieval, offline (hash embedder, in-memory store, mock Qdrant)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app.db.models import Chunk, EvidenceSpan, Incident
from app.ingestion.adapters.local import LocalAdapter
from app.ingestion.manifest import ManifestEntry
from app.ingestion.pipeline import ingest_entries
from app.ingestion.regulations import ingest_regulations
from app.retrieval.chunking import (
    MAX_TOKENS,
    OVERLAP_TOKENS,
    Line,
    build_chunks,
    estimate_tokens,
    pack,
)
from app.retrieval.embeddings import HashEmbedder
from app.retrieval.indexer import index_vectors, sync_chunks
from app.retrieval.search import DenseRetriever, query_article_paths
from app.retrieval.vectorstore import (
    MemoryStore,
    QdrantStore,
    SearchFilter,
    collection_name,
    matches,
    to_qdrant,
)
from tests.test_regulations import _appl_pdf, _BytesAdapter

# -- packing -------------------------------------------------------------------------------


def test_pack_keeps_short_sections_whole():
    lines = [Line("a short line", 1), Line("another one", 2)]
    assert pack(lines) == [lines]
    assert pack([]) == []


def test_pack_splits_long_sections_with_overlap():
    lines = [Line(" ".join(f"w{i}_{j}" for j in range(50)), i) for i in range(40)]  # ~2000 tokens
    parts = pack(lines)
    assert len(parts) > 1
    for part in parts:
        assert sum(estimate_tokens(ln.text) for ln in part) <= MAX_TOKENS
    for prev, nxt in zip(parts, parts[1:], strict=False):
        shared = [ln for ln in nxt if ln in prev]
        assert shared and sum(estimate_tokens(ln.text) for ln in shared) <= OVERLAP_TOKENS
    # every source line is covered
    assert {ln.span_id for p in parts for ln in p} == set(range(40))


def test_pack_splits_a_single_overlong_line():
    parts = pack([Line(" ".join(["word"] * 1500), 7)])
    assert len(parts) >= 3 and all(ln.span_id == 7 for p in parts for ln in p)


# -- chunking + indexing on a database -----------------------------------------------------

@pytest.fixture
def loaded(db, fixture_copy, tmp_path):
    adapter = LocalAdapter(fixture_copy)
    ingest_entries(db, adapter, adapter.discover(), tmp_path / "raw", tmp_path / "proc")
    url = "https://www.fia.com/system/files/documents/synthetic_appl_2099.pdf"
    entry = ManifestEntry(source_url=url, title="Appendix L - synthetic 2099", adapter="fia",
                          season=2099, doc_type="regulation", is_synthetic=True,
                          published_at=datetime(2099, 1, 1, tzinfo=UTC),
                          extra={"family": "ISC:AppL", "layout": "appl", "issue": "2099"})
    ingest_regulations(db, _BytesAdapter({url: _appl_pdf(tmp_path / "a.pdf")}), [entry],
                       tmp_path / "raw")
    return db


def test_chunks_cover_articles_and_decisions(loaded):
    drafts = build_chunks(loaded)
    kinds = {d.kind for d in drafts}
    assert kinds == {"article", "decision_fact", "decision_outcome", "decision_reason"}
    paths = [d.metadata["article_path"] for d in drafts if d.kind == "article"]
    # "2." is only a heading over a)-d): no chunk of its own; its sub-items carry the text
    assert "ISC:AppL.IV.2" not in paths and "ISC:AppL.IV.2(d)" in paths
    d = next(x for x in drafts if x.metadata.get("article_path") == "ISC:AppL.IV.2(d)")
    assert d.text == "d) Causing a collision will be reported."
    assert "Appendix L" in d.embed_text and "Overtaking, car control and track limits" in d.embed_text
    assert d.is_synthetic and d.metadata["effective_date_status"] == "unverified"
    # every chunk cites evidence spans whose text it contains
    for draft in drafts:
        if draft.kind == "decision_fact" and draft.metadata.get("fact_source") == "listing_title":
            continue
        assert draft.span_ids
        for sid in draft.span_ids:
            sp = loaded.get(EvidenceSpan, sid)
            assert sp.document_id == draft.document_id
            assert any(line.strip() in draft.text for line in sp.excerpt.split("\n") if line.strip())
    # facts and outcomes are separate chunks
    fact = next(x for x in drafts if x.kind == "decision_fact")
    outcome = next(x for x in drafts if x.kind == "decision_outcome"
                   and x.incident_id == fact.incident_id)
    assert "Outcome:" in outcome.embed_text and "Outcome:" not in fact.embed_text


def test_sync_and_index_are_idempotent(loaded):
    store, emb = MemoryStore(), HashEmbedder()
    chunks, stats = sync_chunks(loaded)
    assert stats["added"] == stats["total"] == len(chunks) > 0
    v1 = index_vectors(chunks, emb, store)
    assert v1["vectors_written"] == len(chunks) == store.count()
    assert v1["texts_embedded"] <= len(chunks)

    chunks2, stats2 = sync_chunks(loaded)
    assert stats2["unchanged"] == stats2["total"] and set(chunks2) == set(chunks)
    assert stats2["removed"] == 0

    # a duplicate row for an existing key (e.g. left by a schema downgrade) is removed
    first = loaded.get(Chunk, min(chunks))
    loaded.add(Chunk(document_id=first.document_id, kind=first.kind, part=first.part,
                     article_id=first.article_id, incident_id=first.incident_id,
                     decision_id=first.decision_id, span_ids=[], content_hash="x",
                     index_version=first.index_version))
    loaded.commit()
    chunks2, stats2 = sync_chunks(loaded)
    assert stats2["removed"] == 1 and set(chunks2) == set(chunks)
    v2 = index_vectors(chunks2, emb, store)
    assert v2["texts_embedded"] == 0 and v2["vectors_unchanged"] == len(chunks2)

    # metadata-only change: payload refreshed, nothing re-embedded
    inc = loaded.scalar(select(Incident))
    inc.review_status = "approved"
    loaded.commit()
    chunks3, _ = sync_chunks(loaded)
    v3 = index_vectors(chunks3, emb, store)
    assert v3["texts_embedded"] == 0 and v3["payloads_updated"] >= 1
    pid = next(c.id for c in loaded.scalars(select(Chunk).where(Chunk.incident_id == inc.id)))
    assert store.points[pid].payload["review_status"] == "approved"

    # a chunk that disappears from the source loses its vector
    loaded.delete(inc)
    loaded.commit()
    chunks4, stats4 = sync_chunks(loaded)
    v4 = index_vectors(chunks4, emb, store)
    # (the database may already have cascaded the chunk rows away; the vectors must follow)
    assert len(chunks4) < len(chunks3)
    assert v4["vectors_deleted"] == len(chunks3) - len(chunks4)
    assert store.count() == len(chunks4)


def test_search_exact_article_first_and_filters(loaded):
    store, emb = MemoryStore(), HashEmbedder()
    chunks, _ = sync_chunks(loaded)
    index_vectors(chunks, emb, store)
    r = DenseRetriever(loaded, emb, store)

    # synthetic records are excluded unless asked for
    assert r.search("collision", flt=SearchFilter()) == []

    q = "What does Appendix L, Chapter IV, Article 2 d) of the International Sporting Code say?"
    hits = r.search(q, k=5, flt=SearchFilter(include_synthetic=True))
    assert hits[0].match == "exact_article" and hits[0].article_path == "ISC:AppL.IV.2(d)"
    assert hits[0].effective_date_status == "unverified" and hits[0].pages == [1]
    assert hits[0].page_url.endswith("#page=1")
    assert len({h.chunk_id for h in hits}) == len(hits)

    only_decisions = r.search(q, k=5, flt=SearchFilter(include_synthetic=True,
                                                       kinds=["decision_fact", "decision_outcome"]))
    assert only_decisions and all(h.kind.startswith("decision") for h in only_decisions)
    assert all(h.match == "dense" for h in only_decisions)

    # as-of before the regulation was published: no article chunks at all
    early = r.search(q, k=10, flt=SearchFilter(include_synthetic=True, kinds=["article"],
                                               available_before=datetime(2098, 12, 31, tzinfo=UTC)))
    assert early == []


def test_query_article_paths():
    assert query_article_paths("explain Article 33.3") == ["F1SR:33.3"]
    assert query_article_paths("Appendix L, Chapter IV Art 2(d) of the ISC") == ["ISC:AppL.IV.2(d)"]
    assert query_article_paths("track limits") == []


# -- filters and Qdrant requests -----------------------------------------------------------

def test_filter_semantics_and_qdrant_translation():
    cut = datetime(2025, 5, 1, tzinfo=UTC)
    flt = SearchFilter(kinds=["article"], season=2025, families=["F1SR"],
                       available_before=cut)
    ok = {"kind": "article", "season": 2025, "family": "F1SR", "is_synthetic": False,
          "available_ts": (cut - timedelta(days=1)).timestamp()}
    assert matches(ok, flt)
    assert not matches({**ok, "is_synthetic": True}, flt)
    assert not matches({**ok, "available_ts": (cut + timedelta(days=1)).timestamp()}, flt)
    assert not matches({**ok, "available_ts": None}, flt)
    must = to_qdrant(flt)["must"]
    assert {"key": "is_synthetic", "match": {"value": False}} in must
    assert {"key": "available_ts", "range": {"lte": cut.timestamp()}} in must
    assert collection_name("BAAI/bge-m3") == "rc_chunks__baai-bge-m3"


def test_qdrant_store_requests():
    calls: list[tuple[str, str, object]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        calls.append((req.method, req.url.path, body))
        if req.method == "GET":
            return httpx.Response(404, json={"status": {"error": "not found"}})
        if req.url.path.endswith("/points/search"):
            return httpx.Response(200, json={"result": [
                {"id": 5, "score": 0.9, "payload": {"kind": "article"}}]})
        return httpx.Response(200, json={"result": {}})

    store = QdrantStore("http://qdrant:6333", "rc_test", transport=httpx.MockTransport(handler))
    store.ensure(8)
    assert calls[1] == ("PUT", "/collections/rc_test",
                        {"vectors": {"size": 8, "distance": "Cosine"}})
    indexed = {c[2]["field_name"] for c in calls if c[1].endswith("/index")}
    assert {"kind", "season", "is_synthetic", "available_ts", "driver_ids"} <= indexed
    hits = store.search([0.1] * 8, 3, SearchFilter(season=2025))
    assert [(h.id, h.score) for h in hits] == [(5, 0.9)]
    sent = calls[-1][2]
    assert sent["limit"] == 3 and {"key": "season", "match": {"value": 2025}} in sent["filter"]["must"]


def test_qdrant_errors_are_typed():
    from app.retrieval.vectorstore import VectorStoreError

    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    store = QdrantStore("http://qdrant:6333", "x", transport=httpx.MockTransport(boom))
    with pytest.raises(VectorStoreError):
        store.count()


def test_collapse_identical_wording_across_issues():
    from app.retrieval.search import Hit, collapse_issues

    def art(cid, issue, date, h, score, match="dense"):
        return Hit(chunk_id=cid, score=score, match=match, kind="article", text="t", document_id=cid,
                   url="u", title=None, spans=[], is_synthetic=False, article_path="F1SR:1.1",
                   family="F1SR", issue=issue, issue_id=cid, issue_published_at=date, content_hash=h)

    dec = Hit(chunk_id=9, score=0.7, match="dense", kind="decision_fact", text="d", document_id=9,
              url="u", title=None, spans=[], is_synthetic=False, content_hash="x")
    hits = [art(1, "1", "2099-01-01", "same", 0.9), dec, art(2, "2", "2099-03-01", "same", 0.8),
            art(3, "3", "2099-06-01", "changed", 0.5)]
    out = collapse_issues(hits)
    assert [(h.chunk_id, h.score) for h in out] == [(2, 0.9), (9, 0.7), (3, 0.5)]
    assert out[0].same_text_issues == ["1"] and out[2].same_text_issues == []
