"""Query vectors computed outside the server (in the user's browser) are untrusted input.

Before a client vector reaches the vector store it must name the model the index was built
with, have exactly the index's dimension, contain only finite numbers and be unit length
(the browser pipeline normalises, so anything else is a different pipeline or tampering).
A bad vector can only skew which public passages are retrieved, but it must never cause an
error deeper in the stack or a search against an incompatible index.
"""

from __future__ import annotations

import math

from app.core.config import Settings

NORM_TOLERANCE = 0.01


class QueryVectorError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def expected_dim(settings: Settings, embedder_dim: int | None = None) -> int:
    if settings.embedding_dim > 0:
        return settings.embedding_dim
    if embedder_dim:
        return embedder_dim
    raise QueryVectorError("embedding_unsupported",
                           "This server does not accept client query embeddings.")


def check_query_vector(model: str, vector: list[float], settings: Settings,
                       embedder_dim: int | None = None) -> list[float]:
    if settings.query_embedding == "server":
        raise QueryVectorError("embedding_unsupported",
                               "This server embeds questions itself; do not send query_embedding.")
    if model != settings.embedding_model:
        raise QueryVectorError(
            "embedding_model_mismatch",
            f"query_embedding.model must be {settings.embedding_model!r} (the model the index "
            f"was built with); got {model[:80]!r}. Reload the page to get the current model.")
    dim = expected_dim(settings, embedder_dim)
    if len(vector) != dim:
        raise QueryVectorError("embedding_invalid",
                               f"query_embedding.vector must have {dim} values; got {len(vector)}.")
    total = 0.0
    for x in vector:
        if not math.isfinite(x):
            raise QueryVectorError("embedding_invalid",
                                   "query_embedding.vector contains a non-finite value.")
        total += x * x
    if abs(math.sqrt(total) - 1.0) > NORM_TOLERANCE:
        raise QueryVectorError("embedding_invalid",
                               "query_embedding.vector must be L2-normalised (unit length).")
    return [float(x) for x in vector]
