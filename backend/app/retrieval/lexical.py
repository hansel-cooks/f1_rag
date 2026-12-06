"""BM25 keyword search over chunk text (Sprint 3 hybrid retrieval).

Pure Python + numpy, no extra dependency or model: the index (~2,000 chunks) is built in
memory from `chunks.embed_text` in a few hundred milliseconds and fits the 512 MB host.
Filtering uses the vector store's own payloads and `vectorstore.matches`, so season, event,
driver, family and as-of filters mean exactly the same as in dense search.

The index is rebuilt when the chunk table changes (count, max id, max content hash checked at
most every REFRESH_SECONDS), so a CLI rebuild in another process is picked up.
"""

from __future__ import annotations

import math
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Chunk
from app.retrieval.vectorstore import SearchFilter, VectorStore, matches

K1 = 1.2
B = 0.75
REFRESH_SECONDS = 60.0

# Numbers with dots stay whole ("33.3", "26.10"), so article numbers match exactly.
_TOKEN = re.compile(r"\d+(?:\.\d+)*[a-z]?|[a-z]+(?:'[a-z]+)?")
_STOP = frozenset("""a an and are as at be been but by can could did do does for from had has
have how i if in into is it its may might must not of on or shall should so than that the their
them then there these they this to under was we were what when where which while who why will
with would you your about after before during any all each other such per""".split())  # noqa: SIM905


def _stem(t: str) -> str:
    """Very light plural folding ("penalties" -> "penalty", "cars" -> "car")."""
    if t[0].isdigit() or len(t) <= 3:
        return t
    if t.endswith("ies") and len(t) > 4:
        return t[:-3] + "y"
    if t.endswith("sses"):
        return t[:-2]
    if t.endswith("s") and not t.endswith(("ss", "us", "is")):
        return t[:-1]
    return t


def tokenize(text: str) -> list[str]:
    return [_stem(t) for t in _TOKEN.findall(text.lower()) if t not in _STOP]


@dataclass
class LexicalHit:
    id: int
    score: float
    matched: int  # distinct query terms found in the chunk


class BM25Index:
    def __init__(self, ids: list[int], texts: list[str], payloads: list[dict[str, object]]) -> None:
        self.ids = ids
        self.payloads = payloads
        docs = [Counter(tokenize(t)) for t in texts]
        self.lengths = np.array([sum(d.values()) for d in docs], dtype=np.float32)
        self.avgdl = float(self.lengths.mean()) if len(docs) else 1.0
        postings: dict[str, tuple[list[int], list[int]]] = {}
        for i, d in enumerate(docs):
            for term, tf in d.items():
                ds, tfs = postings.setdefault(term, ([], []))
                ds.append(i)
                tfs.append(tf)
        n = len(docs)
        self.postings = {t: (np.array(ds, dtype=np.int32), np.array(tfs, dtype=np.float32))
                         for t, (ds, tfs) in postings.items()}
        self.idf = {t: math.log(1 + (n - len(ds) + 0.5) / (len(ds) + 0.5))
                    for t, (ds, _) in postings.items()}

    def search(self, query: str, limit: int, flt: SearchFilter) -> list[LexicalHit]:
        terms = list(dict.fromkeys(tokenize(query)))
        if not terms or not self.ids:
            return []
        scores = np.zeros(len(self.ids), dtype=np.float32)
        hits = np.zeros(len(self.ids), dtype=np.int32)
        norm = K1 * (1 - B + B * self.lengths / self.avgdl)
        for t in terms:
            post = self.postings.get(t)
            if post is None:
                continue
            ds, tfs = post
            scores[ds] += self.idf[t] * tfs * (K1 + 1) / (tfs + norm[ds])
            hits[ds] += 1
        out: list[LexicalHit] = []
        for i in np.argsort(-scores, kind="stable"):
            if scores[i] <= 0 or len(out) >= limit:
                break
            if matches(self.payloads[i], flt):
                out.append(LexicalHit(self.ids[i], float(scores[i]), int(hits[i])))
        return out

    def query_terms_known(self, query: str) -> int:
        """How many distinct query terms occur anywhere in the corpus."""
        return sum(1 for t in dict.fromkeys(tokenize(query)) if t in self.postings)


_lock = threading.Lock()
_cache: dict[str, tuple[object, float, BM25Index]] = {}


def get_index(db: Session, store: VectorStore) -> BM25Index:
    """The BM25 index for this store's collection, built once and refreshed on change."""
    key = store.collection
    now = time.monotonic()
    with _lock:
        cached = _cache.get(key)
        if cached and now - cached[1] < REFRESH_SECONDS:
            return cached[2]
        stamp = tuple(db.execute(select(func.count(Chunk.id), func.max(Chunk.id),
                                        func.max(Chunk.content_hash))).one())
        if cached and cached[0] == stamp:
            _cache[key] = (stamp, now, cached[2])
            return cached[2]
        payloads = store.payloads()
        rows = db.execute(select(Chunk.id, Chunk.embed_text, Chunk.text)
                          .where(Chunk.id.in_(list(payloads))).order_by(Chunk.id)).all() \
            if payloads else []
        index = BM25Index([r.id for r in rows], [r.embed_text or r.text for r in rows],
                          [payloads[r.id] for r in rows])
        _cache[key] = (stamp, now, index)
        return index


def clear_cache() -> None:
    with _lock:
        _cache.clear()
