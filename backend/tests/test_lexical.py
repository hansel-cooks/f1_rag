"""BM25 keyword search, RRF fusion and the relevance gate (Sprint 3 hybrid retrieval)."""

from __future__ import annotations

from sqlalchemy.orm import sessionmaker

from app.ask.service import relevant
from app.retrieval import lexical
from app.retrieval.embeddings import HashEmbedder
from app.retrieval.indexer import index_vectors, sync_chunks
from app.retrieval.lexical import BM25Index, tokenize
from app.retrieval.search import DECISION_KINDS, DenseRetriever, Hit
from app.retrieval.sqlstore import SqlVectorStore
from app.retrieval.vectorstore import MemoryStore, SearchFilter, matches
from tests.test_retrieval import loaded  # noqa: F401 - pytest fixture


def test_tokenize_keeps_article_numbers_and_folds_plurals():
    assert tokenize("Article 33.3: the cars' penalties and DRS zones") == [
        "article", "33.3", "car", "penalty", "drs", "zone"]
    assert tokenize("26.10 a) 2(d)") == ["26.10", "2", "d"]


def test_bm25_ranks_rare_terms_and_applies_filters():
    payloads = [{"kind": "article", "season": 2025}, {"kind": "article", "season": 2025},
                {"kind": "decision_fact", "season": 2024}]
    idx = BM25Index([10, 11, 12], ["pit lane speed limit exceeded", "track limits at turn 4",
                                   "pit lane speeding by car 22"], payloads)
    hits = idx.search("pit lane speed", 5, SearchFilter())
    assert [h.id for h in hits][:2] == [10, 12] and hits[0].matched == 3
    assert [h.id for h in idx.search("pit lane", 5, SearchFilter(season=2025))] == [10]
    assert idx.search("pizza", 5, SearchFilter()) == []
    assert idx.search("the and of", 5, SearchFilter()) == []  # stop words only


def _hybrid(db, store):
    lexical.clear_cache()
    emb = HashEmbedder()
    chunks, _ = sync_chunks(db)
    index_vectors(chunks, emb, store)
    return emb


def test_hybrid_keeps_exact_first_and_filters_like_dense(loaded):  # noqa: F811
    store = MemoryStore()
    emb = _hybrid(loaded, store)
    r = DenseRetriever(loaded, emb, store, lexical=True)
    flt = SearchFilter(include_synthetic=True)
    q = "What does Appendix L, Chapter IV, Article 2 d) of the International Sporting Code say?"
    hits = r.search(q, k=6, flt=flt)
    assert hits[0].match == "exact_article" and hits[0].article_path == "ISC:AppL.IV.2(d)"
    assert {h.match for h in hits[1:]} <= {"dense", "lexical", "hybrid", "exact_article"}
    # every hybrid hit satisfies the same filter as the dense ones
    payloads = store.payloads()
    for f in (SearchFilter(kinds=list(DECISION_KINDS), include_synthetic=True),
              SearchFilter(kinds=["article"], season=2099, include_synthetic=True)):
        for h in r.search("collision turn track", k=10, flt=f):
            assert matches(payloads[h.chunk_id], f)
    # synthetic records stay excluded by default in the keyword list too
    assert r.search("collision", k=10, flt=SearchFilter()) == []


def test_lexical_index_refreshes_and_reads_sql_store(loaded):  # noqa: F811
    sql = SqlVectorStore(sessionmaker(bind=loaded.get_bind(), expire_on_commit=False), "c")
    _hybrid(loaded, sql)
    idx = lexical.get_index(loaded, sql)
    assert len(idx.ids) == sql.count() > 0
    assert lexical.get_index(loaded, sql) is idx  # cached


def _hit(match: str, dense: float | None, terms: int = 0) -> Hit:
    return Hit(chunk_id=1, score=dense or 0.0, match=match, kind="article", text="", document_id=1,
               url="", title=None, spans=[], is_synthetic=False, dense_score=dense,
               lexical_score=5.0 if match in ("lexical", "hybrid") else None, lexical_terms=terms)


def test_relevance_gate():
    strong, weak = _hit("dense", 0.7), _hit("hybrid", 0.5, 3)
    kw_good, kw_thin = _hit("lexical", None, 2), _hit("lexical", None, 1)
    exact = _hit("exact_article", None)
    assert relevant([weak, kw_good], 0.64) == []  # off-topic: nothing passes on its own
    assert relevant([strong, weak, kw_good, kw_thin], 0.64) == [strong, kw_good]
    assert relevant([exact, kw_good], 0.64) == [exact, kw_good]
