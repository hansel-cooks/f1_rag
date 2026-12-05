"""Offline indexing: chunks in the database, vectors in the store. Never run per request.

``sync_chunks`` makes the ``chunks`` table match what the chunker produces now (stable ids
for unchanged chunks). ``index_vectors`` then embeds only chunks whose text changed or that
the store does not have, refreshes payloads whose metadata changed, and removes points for
chunks that no longer exist. A second run with no source changes embeds nothing.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.logging import log
from app.db.models import Chunk
from app.retrieval.chunking import CHUNKER_VERSION, ChunkDraft, build_chunks, estimate_tokens
from app.retrieval.embeddings import Embedder
from app.retrieval.vectorstore import Point, VectorStore

logger = logging.getLogger(__name__)

_DRAFT_FIELDS = ("kind", "part", "text", "embed_text", "span_ids", "document_id", "season",
                 "is_synthetic", "article_id", "incident_id", "decision_id")


def sync_chunks(db: Session, drafts: list[ChunkDraft] | None = None
                ) -> tuple[dict[int, ChunkDraft], Counter[str]]:
    """Returns {chunk id: draft} for the current chunker version, and counts."""
    drafts = build_chunks(db) if drafts is None else drafts
    stats: Counter[str] = Counter()
    stats["stale_version_removed"] = db.execute(
        delete(Chunk).where(Chunk.index_version != CHUNKER_VERSION)).rowcount or 0  # type: ignore[attr-defined]
    existing: dict[tuple[str, int | None, int | None, int | None, int], Chunk] = {}
    all_ids: list[int] = []
    for c in db.scalars(select(Chunk).order_by(Chunk.id)):
        all_ids.append(c.id)
        # first row per key is reused; any duplicate (e.g. after a schema downgrade) is removed
        existing.setdefault((c.kind, c.article_id, c.incident_id, c.decision_id, c.part), c)
    by_id: dict[int, ChunkDraft] = {}
    seen: set[int] = set()
    for d in drafts:
        row = existing.get(d.source_key)
        if row is None:
            row = Chunk(index_version=CHUNKER_VERSION)
            db.add(row)
            stats["added"] += 1
        elif row.content_hash == d.content_hash and row.span_ids == d.span_ids:
            stats["unchanged"] += 1
        else:
            stats["changed"] += 1
        for f in _DRAFT_FIELDS:
            setattr(row, f, getattr(d, f))
        row.content_hash = d.content_hash
        row.token_estimate = estimate_tokens(d.embed_text)
        db.flush()
        by_id[row.id] = d
        seen.add(row.id)
    gone = [cid for cid in all_ids if cid not in seen]
    if gone:
        db.execute(delete(Chunk).where(Chunk.id.in_(gone)))
    stats["removed"] = len(gone)
    stats["total"] = len(by_id)
    db.commit()
    return by_id, stats


def payload_for(d: ChunkDraft) -> dict[str, object]:
    meta = dict(d.metadata)
    avail = meta.get("available_at")
    payload: dict[str, object] = {
        "kind": d.kind, "season": d.season, "is_synthetic": d.is_synthetic,
        "chunker_version": CHUNKER_VERSION,
        "available_ts": datetime.fromisoformat(avail).timestamp() if isinstance(avail, str) else None,
        **{k: v for k, v in meta.items() if k in ("family", "issue_id", "event_id", "driver_ids",
                                                   "outcome", "category", "review_status",
                                                   "effective_date_status")},
    }
    payload["payload_hash"] = hashlib.sha256(
        json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
    payload["content_hash"] = d.content_hash
    return payload


def index_vectors(chunks: dict[int, ChunkDraft], embedder: Embedder, store: VectorStore,
                  batch_size: int = 32) -> Counter[str]:
    stats: Counter[str] = Counter()
    store.ensure(embedder.dim)
    have = store.hashes()
    stale = [i for i in have if i not in chunks]
    store.delete(stale)
    stats["vectors_deleted"] = len(stale)

    need: list[int] = []
    for cid, d in chunks.items():
        payload = payload_for(d)
        cur = have.get(cid)
        if cur is None or cur[0] != d.content_hash:
            need.append(cid)
        elif cur[1] != payload["payload_hash"]:
            store.set_payload(cid, payload)
            stats["payloads_updated"] += 1
        else:
            stats["vectors_unchanged"] += 1

    # Embed each distinct text once (identical article wording recurs across issues).
    by_hash: dict[str, list[int]] = {}
    for cid in need:
        by_hash.setdefault(chunks[cid].content_hash, []).append(cid)
    hashes = list(by_hash)
    for start in range(0, len(hashes), batch_size):
        batch = hashes[start:start + batch_size]
        vectors = embedder.embed([chunks[by_hash[h][0]].embed_text for h in batch])
        points = [Point(cid, vec, payload_for(chunks[cid]))
                  for h, vec in zip(batch, vectors, strict=True) for cid in by_hash[h]]
        store.upsert(points)
        stats["texts_embedded"] += len(batch)
        stats["vectors_written"] += len(points)
        log(logger, logging.INFO, "embedded batch", done=min(start + batch_size, len(hashes)),
            of=len(hashes))
    stats["store_count"] = store.count()
    return stats
