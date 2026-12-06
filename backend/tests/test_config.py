"""Settings that matter for hosting: database URL driver, origins, production example."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings

REPO = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("url", ["postgres://u:p@h.example/db?sslmode=require",
                                 "postgresql://u:p@h.example/db?sslmode=require",
                                 "postgresql+psycopg://u:p@h.example/db?sslmode=require"])
def test_hosted_postgres_urls_use_psycopg3(url):
    s = Settings(database_url=url)
    assert s.database_url == "postgresql+psycopg://u:p@h.example/db?sslmode=require"


def test_sqlite_url_is_untouched():
    assert Settings(database_url="sqlite:///x.db").database_url == "sqlite:///x.db"


def test_wildcard_origin_is_refused():
    with pytest.raises(ValidationError):
        Settings(allowed_origins="*")
    assert Settings(allowed_origins="https://a.example/, https://b.example").origins == [
        "https://a.example", "https://b.example"]


def test_production_example_is_safe():
    text = (REPO / "backend" / ".env.production.example").read_text(encoding="utf-8")
    env = dict(line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith("#"))
    assert env["LLM_BYOK"] == "required"
    assert env["VECTOR_STORE"] == "sql"
    assert env["RETRIEVAL_MODE"] == "hybrid"
    assert env["QUERY_EMBEDDING"] == "client"
    assert env["EMBEDDING_PROVIDER"] == "none"
    assert env["TRUSTED_PROXY_HOPS"] == "1"
    assert env["CLIENT_IP_HEADER"] == "cf-connecting-ip"
    # no secrets or connection strings in the committed example
    for key in ("DATABASE_URL", "ADMIN_TOKEN", "GEMINI_API_KEY", "GROQ_API_KEY", "ALLOWED_ORIGINS"):
        assert key not in env
    Settings(**{k.lower(): v.strip('"') for k, v in env.items()})  # every value validates


def test_render_blueprint_matches_production_example():
    import re

    text = (REPO / "backend" / ".env.production.example").read_text(encoding="utf-8")
    env = {k: v.strip('"') for k, v in (line.split("=", 1) for line in text.splitlines()
                                        if "=" in line and not line.startswith("#"))}
    blueprint = (REPO / "render.yaml").read_text(encoding="utf-8")
    pairs = dict(re.findall(r'- key: (\w+)\n\s+value: "?(.*?)"?\n', blueprint))
    secret = set(re.findall(r"- key: (\w+)\n\s+sync: false", blueprint))
    assert pairs == env
    assert secret == {"DATABASE_URL", "ALLOWED_ORIGINS", "ADMIN_TOKEN"}
