"""FastAPI dependencies for retrieval (overridable in tests)."""

from __future__ import annotations

from functools import lru_cache

from app.core.config import get_settings
from app.retrieval.embeddings import get_embedder
from app.retrieval.vectorstore import QdrantStore, VectorStore, collection_name


@lru_cache
def _qdrant() -> QdrantStore:
    s = get_settings()
    # Health checks must answer quickly even when Qdrant is down.
    return QdrantStore(s.qdrant_url, collection_name(get_embedder().name),
                       timeout=min(s.qdrant_timeout, 3.0))


def get_vector_store() -> VectorStore:
    return _qdrant()
