"""FastAPI dependencies for retrieval (overridable in tests)."""

from __future__ import annotations

from functools import lru_cache

from app.core.config import Settings, get_settings
from app.db.session import get_sessionmaker
from app.retrieval.embeddings import get_embedder
from app.retrieval.sqlstore import SqlVectorStore
from app.retrieval.vectorstore import QdrantStore, VectorStore, collection_name


def build_vector_store(settings: Settings, timeout: float | None = None) -> VectorStore:
    """One collection per embedding model; naming it does not load the model."""
    name = collection_name(get_embedder().name)
    if settings.vector_store == "sql":
        return SqlVectorStore(get_sessionmaker(), name)
    return QdrantStore(settings.qdrant_url, name, timeout=timeout or settings.qdrant_timeout)


@lru_cache
def _store() -> VectorStore:
    s = get_settings()
    # Health checks must answer quickly even when Qdrant is down.
    return build_vector_store(s, timeout=min(s.qdrant_timeout, 3.0))


def get_vector_store() -> VectorStore:
    return _store()
