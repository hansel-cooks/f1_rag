"""Shared fixtures. Every DB test runs the real Alembic migrations on a temp SQLite file."""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy.orm import Session, sessionmaker

from alembic import command
from app.db.session import make_engine

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
FIXTURE_SCRIPT = REPO / "scripts" / "make_synthetic_fixtures.py"


@pytest.fixture(scope="session")
def synthetic_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("synthetic")
    subprocess.run([sys.executable, str(FIXTURE_SCRIPT), str(out)], check=True,
                   capture_output=True)
    return out


@pytest.fixture
def fixture_copy(synthetic_dir: Path, tmp_path: Path) -> Path:
    """A writable copy of the synthetic fixtures (tests may modify or add files)."""
    dst = tmp_path / "fixtures"
    shutil.copytree(synthetic_dir, dst)
    return dst


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    url = f"sqlite:///{(tmp_path / 'test.db').as_posix()}"
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    cfg.attributes["database_url"] = url
    command.upgrade(cfg, "head")
    return url


@pytest.fixture
def db(db_url: str) -> Iterator[Session]:
    engine = make_engine(db_url)
    with sessionmaker(bind=engine, expire_on_commit=False)() as s:
        yield s
    engine.dispose()


@pytest.fixture(autouse=True)
def _no_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never read the developer's .env (it may hold real API keys)."""
    from app.core.config import Settings

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for var in ("GEMINI_API_KEY", "GROQ_API_KEY", "LLM_API_KEY", "LLM_PROVIDER",
                "LLM_FALLBACKS", "LLM_MODEL", "LLM_ALLOW_PAID", "DATABASE_URL",
                "EMBEDDING_PROVIDER", "EMBEDDING_MODEL", "QDRANT_URL", "EMBEDDING_DIM",
                "EMBEDDING_QUERY_PREFIX", "QUERY_EMBEDDING", "DENSE_MIN_SCORE", "LLM_BYOK",
                "ADMIN_TOKEN", "VECTOR_STORE", "TRUSTED_PROXY_HOPS", "CLIENT_IP_HEADER", "RETRIEVAL_MODE",
                "ALLOWED_ORIGINS"):
        monkeypatch.delenv(var, raising=False)
    # API tests send many requests from one client; test_protect.py checks the real limits.
    for var in ("RATE_ASK_PER_MINUTE", "RATE_ASK_PER_HOUR", "RATE_ASK_GLOBAL_PER_MINUTE",
                "RATE_MODELS_PER_MINUTE", "RATE_DEFAULT_PER_MINUTE", "ASK_CONCURRENCY"):
        monkeypatch.setenv(var, "100000")
    from app.core.config import get_settings
    get_settings.cache_clear()
