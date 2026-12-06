"""API tests on a database holding only SYNTHETIC fixtures."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.api import routes
from app.api.main import create_app
from app.core.config import Settings
from app.db.session import get_db, make_engine
from app.ingestion.adapters.local import LocalAdapter
from app.ingestion.pipeline import ingest_entries
from app.retrieval.deps import get_vector_store
from app.retrieval.vectorstore import MemoryStore


@pytest.fixture
def client(db_url, fixture_copy, tmp_path, monkeypatch):
    engine = make_engine(db_url)
    maker = sessionmaker(bind=engine, expire_on_commit=False)
    with maker() as s:
        adapter = LocalAdapter(fixture_copy)
        ingest_entries(s, adapter, adapter.discover(), tmp_path / "raw", tmp_path / "proc")

    def _db():
        with maker() as s:
            yield s

    monkeypatch.setattr(routes, "get_settings", lambda: Settings(data_dir=tmp_path))
    from app.llm.factory import build_llm_service
    llm = build_llm_service(Settings(llm_provider="fake", llm_fallbacks="groq"), maker)
    monkeypatch.setattr(routes, "get_llm", lambda: llm)
    app = create_app()
    app.dependency_overrides[get_db] = _db
    store = MemoryStore("test")
    app.dependency_overrides[get_vector_store] = lambda: store
    with TestClient(app) as c:
        c.maker, c.store = maker, store  # type: ignore[attr-defined]
        yield c
    engine.dispose()


def test_health(client):
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    body = r.json()
    assert body["database"]["status"] == "ok"
    assert body["index"]["status"] == "not_built"
    assert r.headers["x-request-id"]


def test_health_index_states(client):
    from app.retrieval.embeddings import HashEmbedder
    from app.retrieval.indexer import index_vectors, sync_chunks
    from app.retrieval.vectorstore import VectorStoreError

    with client.maker() as s:
        chunks, _ = sync_chunks(s)
    idx = client.get("/api/v1/health").json()["index"]
    assert idx["status"] == "not_built" and idx["detail"].startswith("0 vectors")
    index_vectors(chunks, HashEmbedder(), client.store)
    idx = client.get("/api/v1/health").json()["index"]
    assert idx["status"] == "ok" and idx["detail"].startswith(f"{len(chunks)} vectors")
    client.store.delete([min(chunks)])
    assert client.get("/api/v1/health").json()["index"]["status"] == "partial"

    def down() -> int:
        raise VectorStoreError("qdrant unreachable: ConnectError")

    client.store.count = down
    body = client.get("/api/v1/health").json()
    assert body["index"]["status"] == "unavailable" and body["status"] == "ok"


def test_synthetic_excluded_by_default(client):
    r = client.get("/api/v1/incidents")
    assert r.json() == {"items": [], "next_cursor": None, "total": 0}
    r = client.get("/api/v1/incidents", params={"include_synthetic": True})
    assert r.json()["total"] == 3
    assert all(i["is_synthetic"] for i in r.json()["items"])


def test_filters_and_pagination(client):
    base = {"include_synthetic": True}
    r = client.get("/api/v1/incidents", params={**base, "outcome": "no_further_action"})
    assert [i["category"] for i in r.json()["items"]] == ["forcing_off_track"]
    # The driver filter matches any involved driver: Alpha is the investigated driver in
    # Doc 101 and the other party (resolved from car number) in Doc 103.
    r = client.get("/api/v1/incidents", params={**base, "driver": "alpha"})
    assert [i["drivers"] for i in r.json()["items"]] == [["Test Driver Alpha"],
                                                         ["Test Driver Beta"]]
    r = client.get("/api/v1/incidents", params={**base, "driver": "test-driver-gamma"})
    assert r.json()["total"] == 1
    r = client.get("/api/v1/incidents", params={**base, "session": "qualifying"})
    assert r.json()["total"] == 1

    p1 = client.get("/api/v1/incidents", params={**base, "limit": 2}).json()
    assert len(p1["items"]) == 2 and p1["next_cursor"]
    p2 = client.get("/api/v1/incidents",
                    params={**base, "limit": 2, "cursor": p1["next_cursor"]}).json()
    assert len(p2["items"]) == 1 and p2["next_cursor"] is None
    ids = [i["id"] for i in p1["items"] + p2["items"]]
    assert len(set(ids)) == 3


def test_incident_detail_has_sources_and_evidence(client):
    first = client.get("/api/v1/incidents",
                       params={"include_synthetic": True, "category": "collision"}).json()
    detail = client.get(f"/api/v1/incidents/{first['items'][0]['id']}").json()
    assert detail["source"]["url"].startswith("file:")
    assert detail["decisions"][0]["penalties"][0]["penalty_type"] == "time_penalty"
    fields = {e["field"] for e in detail["evidence"]}
    assert {"fact_summary", "decision_text", "reasoning", "participants"} <= fields
    assert all("#page=" in e["url"] for e in detail["evidence"])


def test_errors_use_envelope(client):
    r = client.get("/api/v1/incidents/999999")
    assert r.status_code == 404
    assert r.json()["code"] == "not_found" and r.json()["trace_id"]
    r = client.get("/api/v1/incidents", params={"cursor": "!!!"})
    assert r.status_code == 400 and r.json()["code"] == "invalid_input"
    r = client.get("/api/v1/incidents", params={"limit": 0})
    assert r.status_code == 422 and r.json()["code"] == "schema_error"
    r = client.get("/api/v1/incidents", params={"event": "x" * 500})
    assert r.status_code == 422


def test_page_size_capped(client):
    r = client.get("/api/v1/incidents", params={"include_synthetic": True, "limit": 10_000})
    assert r.status_code == 200


def test_coverage_reports_failures_honestly(client):
    body = client.get("/api/v1/coverage").json()
    # Synthetic documents are excluded from real coverage; synthetic incidents are counted
    # separately so nobody mistakes them for real records.
    assert body["real_incidents"] == 0
    assert body["synthetic_incidents_excluded"] == 3
    assert body["index_freshness"].startswith("not_built")
    assert "no manifests found; run discovery" in body["warnings"]


def test_relative_data_dir_resolves_to_repo_root():
    from app.core.config import _REPO_ROOT
    assert Settings(data_dir="./data").data_dir == (_REPO_ROOT / "data").resolve()


def test_health_reports_llm_providers(client):
    prov = client.get("/api/v1/health").json()["provider"]
    assert prov["status"] == "configured"
    assert "fake:" in prov["detail"] and "disabled: groq" in prov["detail"]


def test_llm_usage_endpoint(client, monkeypatch):
    from app.core.config import get_settings

    assert client.get("/api/v1/llm/usage").status_code == 404  # hidden without ADMIN_TOKEN
    monkeypatch.setenv("ADMIN_TOKEN", "owner-secret-123")
    get_settings.cache_clear()
    assert client.get("/api/v1/llm/usage", headers={"x-admin-token": "wrong"}).status_code == 403
    body = client.get("/api/v1/llm/usage", headers={"x-admin-token": "owner-secret-123"}).json()
    assert body["allow_paid"] is False
    assert [(p["name"], p["enabled"]) for p in body["providers"]] == [("fake", True),
                                                                      ("groq", False)]
    assert body["usage"][0]["requests_today"] == 0
    assert "test-" not in str(body)


def test_llm_unavailable_is_a_clean_503():
    from fastapi.testclient import TestClient

    from app.llm.base import AllProvidersUnavailableError, QuotaExhaustedError

    app = create_app()

    @app.get("/boom")
    def boom():
        raise AllProvidersUnavailableError(
            "x", [QuotaExhaustedError("gemini quota", "gemini", 30.0)], 30.0)

    r = TestClient(app).get("/boom")
    assert r.status_code == 503
    assert r.json()["code"] == "llm_unavailable" and r.json()["trace_id"]
    assert r.headers["retry-after"] == "30"
    assert "gemini" not in r.json()["message"]
