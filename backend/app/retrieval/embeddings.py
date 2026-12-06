"""Embedding providers behind one small interface.

- ``SentenceTransformerEmbedder``: the spec's model (BGE-M3 dense vectors, 1024 dims), run
  locally on CPU by default. Loaded lazily, so importing this module stays cheap and the API
  starts without it.
- ``HashEmbedder``: deterministic bag-of-words hashing for offline tests. It is not a
  semantic model and must never be used for real results.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import threading
from functools import lru_cache
from typing import Protocol

from app.core.config import Settings, get_settings


class Embedder(Protocol):
    name: str

    @property
    def dim(self) -> int: ...

    def embed(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class EmbedderUnavailableError(RuntimeError):
    """The embedding model cannot be loaded (package or weights missing)."""


_WORD = re.compile(r"\w+")


class HashEmbedder:
    """Deterministic hashed bag of words, L2-normalised. For tests only."""

    def __init__(self, dim: int = 256) -> None:
        self.name = f"fake-hash-{dim}"
        self._dim = dim

    @property
    def dim(self) -> int:
        return self._dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            v = [0.0] * self._dim
            for w in _WORD.findall(t.lower()):
                h = int.from_bytes(hashlib.blake2b(w.encode(), digest_size=8).digest(), "big")
                v[h % self._dim] += 1.0 if (h >> 32) & 1 else -1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out

    def embed_query(self, text: str) -> list[float]:
        return self.embed([text])[0]


class SentenceTransformerEmbedder:
    def __init__(self, model_name: str, device: str = "cpu", batch_size: int = 16,
                 max_seq_length: int = 1024, query_prefix: str = "") -> None:
        self.name = model_name
        # Retrieval instruction some models expect on queries only (bge-*-v1.5); documents
        # are embedded without it. The browser must apply exactly the same prefix.
        self.query_prefix = query_prefix
        self.device = device
        self.batch_size = batch_size
        self.max_seq_length = max_seq_length
        self._model = None
        self._lock = threading.Lock()

    def _load(self):  # type: ignore[no-untyped-def]
        with self._lock:
            if self._model is None:
                # No telemetry, and no background download of a converted copy of the weights
                # (transformers otherwise fetches a safetensors version of a .bin model).
                os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
                os.environ.setdefault("DISABLE_SAFETENSORS_CONVERSION", "true")
                try:
                    from sentence_transformers import SentenceTransformer
                except ImportError as e:  # pragma: no cover - depends on the environment
                    raise EmbedderUnavailableError(
                        "sentence-transformers is not installed (pip install -e .[embeddings])"
                    ) from e
                model = SentenceTransformer(self.name, device=self.device)
                # Never ask for more tokens than the model supports (bge-small: 512); longer
                # input is truncated, as in the browser.
                model.max_seq_length = min(self.max_seq_length, model.max_seq_length or self.max_seq_length)
                self._model = model
        return self._model

    @property
    def dim(self) -> int:
        return int(self._load().get_embedding_dimension())

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vecs = self._load().encode(texts, batch_size=self.batch_size, normalize_embeddings=True,
                                   convert_to_numpy=True, show_progress_bar=False)
        return [v.tolist() for v in vecs]

    def embed_query(self, text: str) -> list[float]:
        return self.embed([self.query_prefix + text])[0]


class NullEmbedder:
    """No server-side model (production: browsers embed questions). Documents are indexed
    offline with the real model; any attempt to embed here is a configuration error."""

    def __init__(self, model_name: str, dim: int) -> None:
        self.name = model_name
        self._dim = dim

    @property
    def dim(self) -> int:
        return self._dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        raise EmbedderUnavailableError(
            "server-side embedding is disabled (EMBEDDING_PROVIDER=none); "
            "the client must send query_embedding")

    def embed_query(self, text: str) -> list[float]:
        return self.embed([text])[0]


def build_embedder(settings: Settings) -> Embedder:
    if settings.embedding_provider == "fake":
        return HashEmbedder()
    if settings.embedding_provider == "none":
        return NullEmbedder(settings.embedding_model, settings.embedding_dim)
    if settings.embedding_provider == "sentence-transformers":
        return SentenceTransformerEmbedder(settings.embedding_model, settings.embedding_device,
                                           settings.embedding_batch_size,
                                           query_prefix=settings.embedding_query_prefix)
    raise ValueError(f"unknown EMBEDDING_PROVIDER {settings.embedding_provider!r}")


@lru_cache
def get_embedder() -> Embedder:
    return build_embedder(get_settings())
