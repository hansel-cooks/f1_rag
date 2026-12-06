"""SqlVectorStore (VECTOR_STORE=sql): same results as the reference MemoryStore, idempotent
indexing, dimension checks, and pick-up of writes made by another process."""

from __future__ import annotations

import random

import pytest
from sqlalchemy.orm import sessionmaker

from app.retrieval.embeddings import HashEmbedder
from app.retrieval.indexer import index_vectors, sync_chunks
from app.retrieval.search import DenseRetriever
from app.retrieval.sqlstore import SqlVectorStore
from app.retrieval.vectorstore import MemoryStore, Point, SearchFilter, VectorStoreError
from tests.test_retrieval import loaded  # noqa: F401 - pytest fixture


def _sessions(db):
    return sessionmaker(bind=db.get_bind(), expire_on_commit=False)


def test_sql_store_matches_memory_store(loaded):  # noqa: F811
    emb = HashEmbedder()
    chunks, _ = sync_chunks(loaded)
    mem, sql = MemoryStore(), SqlVectorStore(_sessions(loaded), "rc_chunks__test")
    index_vectors(chunks, emb, mem)
    stats = index_vectors(chunks, emb, sql)
    assert stats["store_count"] == mem.count() == len(chunks)

    again = index_vectors(chunks, emb, sql)  # idempotent: nothing re-embedded
    assert again["texts_embedded"] == 0 and again["vectors_unchanged"] == len(chunks)

    filters = [SearchFilter(include_synthetic=True), SearchFilter(),
               SearchFilter(kinds=["article"], include_synthetic=True),
               SearchFilter(kinds=["decision_fact", "decision_outcome"], season=2099,
                            include_synthetic=True)]
    for q in ("collision at Turn 7", "leaving the track and gaining an advantage", "pit lane"):
        v = emb.embed_query(q)
        for f in filters:
            a = [(p.id, round(p.score, 5)) for p in mem.search(v, 10, f)]
            b = [(p.id, round(p.score, 5)) for p in sql.search(v, 10, f)]
            assert a == b, (q, f)
    # the retriever works on top of it, exact-article priority included
    hits = DenseRetriever(loaded, emb, sql).search("Article 2(d) collision", k=3,
                                                   flt=SearchFilter(include_synthetic=True))
    assert hits


def test_sql_store_sees_writes_from_another_instance(loaded):  # noqa: F811
    s = _sessions(loaded)
    reader, writer = SqlVectorStore(s, "c"), SqlVectorStore(s, "c")
    rnd = random.Random(1)
    vec = [rnd.uniform(-1, 1) for _ in range(8)]
    writer.upsert([Point(1, vec, {"kind": "article", "content_hash": "h", "payload_hash": "p"})])
    assert [p.id for p in reader.search(vec, 5, SearchFilter())] == [1]
    writer.upsert([Point(2, vec, {"kind": "article"})])
    assert sorted(p.id for p in reader.search(vec, 5, SearchFilter())) == [1, 2]
    writer.delete([1])
    assert [p.id for p in reader.search(vec, 5, SearchFilter())] == [2]
    assert SqlVectorStore(s, "other").search(vec, 5, SearchFilter()) == []  # collections apart


def test_sql_store_dimension_checks(loaded):  # noqa: F811
    st = SqlVectorStore(_sessions(loaded), "c")
    st.upsert([Point(1, [1.0, 0.0, 0.0], {})])
    st.ensure(3)
    with pytest.raises(VectorStoreError):
        st.ensure(4)
    with pytest.raises(VectorStoreError):
        st.search([1.0, 0.0], 5, SearchFilter())
