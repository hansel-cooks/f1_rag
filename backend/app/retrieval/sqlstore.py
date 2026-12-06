"""Vector store in the main SQL database (VECTOR_STORE=sql): used in production on Neon.

The index is small (about 2,000 chunks x 384 floats, ~3 MB), so vectors are kept as float32
bytes in `chunk_vectors` and searched by exact cosine similarity in memory with numpy. No
pgvector or other database extension is needed, and the same code runs on SQLite in tests.

Each search runs one cheap `count(*), max(updated_at)` query; the in-memory matrix is reloaded
only when that changes (a rebuild by the CLI in another process is picked up on the next
search). Filter semantics are `vectorstore.matches`, shared with MemoryStore.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime

import numpy as np
from sqlalchemy import delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import ChunkVector
from app.retrieval.vectorstore import Point, ScoredPoint, SearchFilter, VectorStoreError, matches


def _pack(vector: list[float]) -> bytes:
    return np.asarray(vector, dtype="<f4").tobytes()


class SqlVectorStore:
    def __init__(self, sessions: sessionmaker[Session], collection: str) -> None:
        self.collection = collection
        self.sessions = sessions
        self._lock = threading.Lock()
        self._stamp: tuple[int, object] | None = None
        self._ids: list[int] = []
        self._payloads: list[dict[str, object]] = []
        self._matrix = np.zeros((0, 0), dtype=np.float32)

    def _session(self) -> Session:
        return self.sessions()

    # -- writes (indexer) ----------------------------------------------------------------
    def ensure(self, dim: int) -> None:
        with self._session() as db:
            have = db.scalar(select(ChunkVector.dim).where(
                ChunkVector.collection == self.collection).limit(1))
        if have is not None and have != dim:
            raise VectorStoreError(f"collection {self.collection} has dim {have}, embedder has {dim}")

    def upsert(self, points: list[Point]) -> None:
        if not points:
            return
        now = datetime.now(UTC)
        with self._session() as db:
            for p in points:
                db.merge(ChunkVector(collection=self.collection, chunk_id=p.id, dim=len(p.vector),
                                     vector=_pack(p.vector), payload=dict(p.payload),
                                     updated_at=now))
            db.commit()
        self._stamp = None

    def delete(self, ids: list[int]) -> None:
        if not ids:
            return
        with self._session() as db:
            db.execute(delete(ChunkVector).where(ChunkVector.collection == self.collection,
                                                 ChunkVector.chunk_id.in_(ids)))
            db.commit()
        self._stamp = None

    def hashes(self) -> dict[int, tuple[str, str]]:
        with self._session() as db:
            rows = db.execute(select(ChunkVector.chunk_id, ChunkVector.payload).where(
                ChunkVector.collection == self.collection)).all()
        return {cid: (str(p.get("content_hash")), str(p.get("payload_hash"))) for cid, p in rows}

    def payloads(self) -> dict[int, dict[str, object]]:
        with self._lock:
            self._refresh()
            return {cid: dict(p) for cid, p in zip(self._ids, self._payloads, strict=True)}

    def set_payload(self, id: int, payload: dict[str, object]) -> None:
        with self._session() as db:
            row = db.get(ChunkVector, (self.collection, id))
            if row is None:
                raise VectorStoreError(f"no vector for chunk {id} in {self.collection}")
            row.payload = dict(payload)
            row.updated_at = datetime.now(UTC)
            db.commit()
        self._stamp = None

    def count(self) -> int:
        try:
            with self._session() as db:
                return int(db.scalar(select(func.count()).select_from(ChunkVector).where(
                    ChunkVector.collection == self.collection)) or 0)
        except SQLAlchemyError as e:
            raise VectorStoreError(f"vector table unavailable: {type(e).__name__}") from e

    # -- search --------------------------------------------------------------------------
    def _refresh(self) -> None:
        try:
            with self._session() as db:
                n, latest = db.execute(select(func.count(), func.max(ChunkVector.updated_at)).where(
                    ChunkVector.collection == self.collection)).one()
                stamp = (int(n), latest)
                if stamp == self._stamp:
                    return
                rows = db.execute(select(ChunkVector.chunk_id, ChunkVector.dim, ChunkVector.vector,
                                         ChunkVector.payload)
                                  .where(ChunkVector.collection == self.collection)
                                  .order_by(ChunkVector.chunk_id)).all()
        except SQLAlchemyError as e:
            raise VectorStoreError(f"vector table unavailable: {type(e).__name__}") from e
        if rows:
            dims = {r.dim for r in rows}
            if len(dims) != 1:
                raise VectorStoreError(f"mixed dimensions in {self.collection}: {sorted(dims)}")
            m = np.frombuffer(b"".join(r.vector for r in rows), dtype="<f4").reshape(len(rows), -1)
            norms = np.linalg.norm(m, axis=1, keepdims=True)
            m = m / np.where(norms == 0, 1.0, norms)
        else:
            m = np.zeros((0, 0), dtype=np.float32)
        self._ids = [r.chunk_id for r in rows]
        self._payloads = [dict(r.payload) for r in rows]
        self._matrix = m.astype(np.float32)
        self._stamp = stamp

    def vectors(self, ids: list[int]) -> dict[int, list[float]]:
        """Stored (unit-length) vectors of the given chunks; missing ids are left out."""
        with self._lock:
            self._refresh()
            pos = {cid: i for i, cid in enumerate(self._ids)}
            m = self._matrix
        return {i: m[pos[i]].tolist() for i in ids if i in pos}

    def search(self, vector: list[float], limit: int, flt: SearchFilter) -> list[ScoredPoint]:
        with self._lock:
            self._refresh()
            ids, payloads, m = self._ids, self._payloads, self._matrix
        if not ids:
            return []
        q = np.asarray(vector, dtype=np.float32)
        if q.shape[0] != m.shape[1]:
            raise VectorStoreError(f"query has {q.shape[0]} dims, {self.collection} has {m.shape[1]}")
        q = q / (np.linalg.norm(q) or 1.0)
        keep = np.fromiter((matches(p, flt) for p in payloads), dtype=bool, count=len(payloads))
        idx = np.flatnonzero(keep)
        if idx.size == 0:
            return []
        scores = m[idx] @ q
        order = np.lexsort((np.asarray(ids)[idx], -scores))[:limit]  # score desc, then id
        return [ScoredPoint(ids[idx[i]], float(scores[i]), payloads[idx[i]]) for i in order]
