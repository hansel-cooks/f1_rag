"""Index CLI (offline). Run from backend/:

    python -m app.retrieval.cli build            # sync chunks, embed what changed, upsert to Qdrant
    python -m app.retrieval.cli build --chunks-only
    python -m app.retrieval.cli status
    python -m app.retrieval.cli search "unsafe rejoin after leaving the track" --kind decision
    python -m app.retrieval.cli eval [--set ../data/eval/retrieval_2025.jsonl] [--vectors q.json]
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.models import Chunk
from app.db.session import get_sessionmaker
from app.retrieval.chunking import CHUNKER_VERSION
from app.retrieval.deps import build_vector_store
from app.retrieval.embeddings import get_embedder
from app.retrieval.indexer import index_vectors, sync_chunks
from app.retrieval.search import ARTICLE_KINDS, DECISION_KINDS, DenseRetriever
from app.retrieval.vectorstore import SearchFilter, VectorStore


def _store() -> VectorStore:
    return build_vector_store(get_settings())


def cmd_build(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    with get_sessionmaker()() as db:
        chunks, cstats = sync_chunks(db)
    out: dict[str, object] = {"chunker_version": CHUNKER_VERSION, "chunks": dict(cstats),
                              "by_kind": dict(Counter(d.kind for d in chunks.values()))}
    if not args.chunks_only:
        store = _store()
        vstats = index_vectors(chunks, get_embedder(), store,
                               batch_size=get_settings().embedding_batch_size)
        out.update({"collection": store.collection, "embedder": get_embedder().name,
                    "vectors": dict(vstats)})
    out["seconds"] = round(time.perf_counter() - started, 1)
    print(json.dumps(out, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    store = _store()
    with get_sessionmaker()() as db:
        by_kind = dict(db.execute(select(Chunk.kind, func.count()).group_by(Chunk.kind)).all())
        versions = dict(db.execute(select(Chunk.index_version, func.count())
                                   .group_by(Chunk.index_version)).all())
    print(json.dumps({"collection": store.collection, "vectors": store.count(),
                      "chunks_by_kind": by_kind, "chunks_by_version": versions,
                      "current_chunker_version": CHUNKER_VERSION}, indent=2))
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    kinds = {"article": list(ARTICLE_KINDS), "decision": list(DECISION_KINDS)}.get(args.kind)
    as_of = (datetime.fromisoformat(args.as_of).replace(tzinfo=UTC) if args.as_of else None)
    flt = SearchFilter(kinds=kinds, season=args.season, include_synthetic=args.include_synthetic,
                       available_before=as_of)
    with get_sessionmaker()() as db:
        hits = DenseRetriever(db, get_embedder(), _store(), lexical=args.mode == "hybrid").search(
            args.query, k=args.k, flt=flt)
    print(json.dumps([{
        "chunk_id": h.chunk_id, "score": h.score, "match": h.match, "kind": h.kind,
        "dense": h.dense_score, "bm25": h.lexical_score and round(h.lexical_score, 3),
        "source": h.article_path and f"{h.family} issue {h.issue} {h.article_path}"
        or f"{h.event_name} / {h.session}", "effective_date_status": h.effective_date_status,
        "same_text_issues": h.same_text_issues,
        "url": h.page_url, "pages": h.pages, "text": h.text[:300]} for h in hits],
        indent=2, ensure_ascii=False))
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from app.retrieval.evaluate import EvalItem, evaluate, load_items

    items = load_items(Path(args.set))
    vectors: dict[str, list[float]] = {}
    if args.vectors:
        vectors = json.loads(Path(args.vectors).read_text(encoding="utf-8"))
        missing = [it.id for it in items if it.id not in vectors]
        if missing:
            raise SystemExit(f"vectors file has no entry for: {missing[:5]}")

    def vector_for(it: EvalItem) -> list[float] | None:
        return vectors.get(it.id) if vectors else None

    store = _store()
    with get_sessionmaker()() as db:
        embedder = None if vectors else get_embedder()
        result = evaluate(db, DenseRetriever(db, embedder, store, lexical=args.mode == "hybrid"),
                          items, vector_for, router=args.router,
                          history=not args.ignore_history)
    result = {"collection": store.collection, "mode": args.mode, "router": args.router,
              "query_vectors": args.vectors or "server embedder",
              "query_prefix": get_settings().embedding_query_prefix, **result}
    print(json.dumps(result, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="racecontrol-index")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="sync chunks and (unless --chunks-only) vectors")
    b.add_argument("--chunks-only", action="store_true")
    b.set_defaults(func=cmd_build)
    st = sub.add_parser("status", help="chunk and vector counts")
    st.set_defaults(func=cmd_status)
    s = sub.add_parser("search", help="dense search with exact-article priority")
    s.add_argument("query")
    s.add_argument("--kind", choices=["article", "decision"])
    s.add_argument("--season", type=int)
    s.add_argument("--as-of", help="YYYY-MM-DD: only material published on or before")
    s.add_argument("--k", type=int, default=8)
    s.add_argument("--include-synthetic", action="store_true")
    s.add_argument("--mode", choices=["dense", "hybrid"], default=get_settings().retrieval_mode)
    s.set_defaults(func=cmd_search)
    ev = sub.add_parser("eval", help="recall@k / MRR on a labelled question set")
    ev.add_argument("--set", default=str(get_settings().data_dir / "eval" / "retrieval_2025.jsonl"))
    ev.add_argument("--vectors", help="JSON {item id: query vector}, e.g. from the browser model")
    ev.add_argument("--mode", choices=["dense", "hybrid"], default=get_settings().retrieval_mode)
    ev.add_argument("--router", action="store_true",
                    help="apply the /ask question analysis (filters, search text) first")
    ev.add_argument("--ignore-history", action="store_true",
                    help="with --router: treat follow-up questions as if asked alone (baseline)")
    ev.set_defaults(func=cmd_eval)
    return p


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
