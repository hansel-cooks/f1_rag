"""Browser-computed query vectors: untrusted input, validated before any search (offline)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from app.core.config import Settings, get_settings
from app.retrieval.embeddings import HashEmbedder, NullEmbedder, build_embedder
from app.retrieval.query_vector import QueryVectorError, check_query_vector
from tests.test_ask import api  # noqa: F401 - pytest fixture
from tests.test_retrieval import loaded  # noqa: F401 - pytest fixture

REPO = Path(__file__).resolve().parents[2]


def _settings(**kw: object) -> Settings:
    base: dict[str, object] = {"embedding_model": "BAAI/bge-small-en-v1.5", "embedding_dim": 4,
                               "query_embedding": "client"}
    base.update(kw)
    return Settings(**base)  # type: ignore[arg-type]


def _unit(n: int) -> list[float]:
    return [1 / math.sqrt(n)] * n


def test_valid_vector_passes():
    assert check_query_vector("BAAI/bge-small-en-v1.5", _unit(4), _settings()) == _unit(4)


@pytest.mark.parametrize("model,vector,code", [
    ("BAAI/bge-m3", _unit(4), "embedding_model_mismatch"),
    ("BAAI/bge-small-en-v1.5", _unit(5), "embedding_invalid"),
    ("BAAI/bge-small-en-v1.5", [float("nan"), 0.0, 0.0, 1.0], "embedding_invalid"),
    ("BAAI/bge-small-en-v1.5", [float("inf"), 0.0, 0.0, 0.0], "embedding_invalid"),
    ("BAAI/bge-small-en-v1.5", [1.0, 1.0, 0.0, 0.0], "embedding_invalid"),  # norm sqrt(2)
    ("BAAI/bge-small-en-v1.5", [0.0, 0.0, 0.0, 0.0], "embedding_invalid"),
])
def test_bad_vectors_are_rejected(model, vector, code):
    with pytest.raises(QueryVectorError) as e:
        check_query_vector(model, vector, _settings())
    assert e.value.code == code


def test_server_mode_refuses_client_vectors_and_unknown_dim_is_refused():
    with pytest.raises(QueryVectorError) as e:
        check_query_vector("BAAI/bge-small-en-v1.5", _unit(4), _settings(query_embedding="server"))
    assert e.value.code == "embedding_unsupported"
    with pytest.raises(QueryVectorError) as e:
        check_query_vector("BAAI/bge-small-en-v1.5", _unit(4), _settings(embedding_dim=0))
    assert e.value.code == "embedding_unsupported"


def test_null_embedder_never_embeds():
    emb = build_embedder(_settings(embedding_provider="none", embedding_dim=384))
    assert isinstance(emb, NullEmbedder) and emb.dim == 384
    assert emb.name == "BAAI/bge-small-en-v1.5"  # names the collection
    from app.retrieval.embeddings import EmbedderUnavailableError
    with pytest.raises(EmbedderUnavailableError):
        emb.embed_query("anything")


def test_frontend_and_backend_agree_on_the_browser_model():
    """frontend/lib/embedding.json is what the browser runs; the production backend must be
    configured with the same model id, dimension and query prefix (see .env.example)."""
    cfg = json.loads((REPO / "frontend" / "lib" / "embedding.json").read_text(encoding="utf-8"))
    env = dict(line.split("=", 1) for line in (REPO / "backend" / ".env.production.example")
               .read_text(encoding="utf-8").splitlines() if "=" in line and not line.startswith("#"))
    assert env["EMBEDDING_MODEL"] == cfg["indexModel"]
    assert int(env["EMBEDDING_DIM"]) == cfg["dims"]
    assert env["EMBEDDING_QUERY_PREFIX"].strip('"') == cfg["queryPrefix"]
    assert env["QUERY_EMBEDDING"] == "client" and env["EMBEDDING_PROVIDER"] == "none"
    assert cfg["pooling"] == "cls" and cfg["normalize"] is True  # BAAI's sentence-transformers config


# -- API -----------------------------------------------------------------------------------

@pytest.fixture
def client_mode(monkeypatch):
    monkeypatch.setenv("QUERY_EMBEDDING", "client")
    monkeypatch.setenv("EMBEDDING_MODEL", "fake-hash-256")
    monkeypatch.setenv("EMBEDDING_DIM", "256")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_ask_requires_a_client_vector_in_client_mode(api, client_mode):  # noqa: F811
    r = api.post("/api/v1/ask", json={"question": "collision at Turn 7"})
    assert r.status_code == 422 and r.json()["code"] == "embedding_required"


def test_ask_uses_the_client_vector(api, client_mode, monkeypatch):  # noqa: F811
    import app.ask.service as svc

    monkeypatch.setattr(svc, "MIN_DENSE_SCORE", 0.0)
    q = "collision at Turn 7"
    vec = HashEmbedder().embed_query(q)
    body = {"question": q, "filters": {"include_synthetic": True},
            "query_embedding": {"model": "fake-hash-256", "vector": vec}}
    r = api.post("/api/v1/ask", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["coverage"]["evidence_considered"] > 0

    bad = dict(body, query_embedding={"model": "fake-hash-256", "vector": [2.0] * 256})
    r = api.post("/api/v1/ask", json=bad)
    assert r.status_code == 422 and r.json()["code"] == "embedding_invalid"
    wrong = dict(body, query_embedding={"model": "BAAI/bge-m3", "vector": vec})
    assert api.post("/api/v1/ask", json=wrong).json()["code"] == "embedding_model_mismatch"
    huge = dict(body, query_embedding={"model": "fake-hash-256", "vector": [0.0] * 5000})
    assert api.post("/api/v1/ask", json=huge).json()["code"] == "schema_error"


def test_production_example_sets_a_bge_small_score_floor():
    env = dict(line.split("=", 1) for line in (REPO / "backend" / ".env.production.example")
               .read_text(encoding="utf-8").splitlines() if "=" in line and not line.startswith("#"))
    assert Settings(dense_min_score=env["DENSE_MIN_SCORE"]).dense_min_score == 0.64  # type: ignore[arg-type]
