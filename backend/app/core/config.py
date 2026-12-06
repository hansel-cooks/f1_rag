"""Application settings loaded from environment variables (spec §04 Configuration)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_REPO_ROOT / ".env", extra="ignore")

    database_url: str = f"sqlite:///{(_REPO_ROOT / 'data' / 'processed' / 'racecontrol.db').as_posix()}"
    qdrant_url: str = "http://localhost:6333"
    # LLM providers. Keys are server-side only (SecretStr: never logged or serialised).
    # LLM_PROVIDER is the primary; LLM_FALLBACKS is a comma-separated ordered list.
    # LLM_MODEL / LLM_API_KEY (spec names) apply to the primary when its own vars are unset.
    llm_provider: str = "fake"
    llm_fallbacks: str = ""
    llm_model: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_allow_paid: bool = False
    llm_timeout: float = 60.0
    llm_max_output_tokens: int = 2048
    # Users' own keys (app/llm/byok.py): off = server keys only; optional = a user key if sent,
    # else the server's; required = user keys only, never the server's (production). Without a
    # user key, "required" answers with the retrieved sources only.
    llm_byok: Literal["off", "optional", "required"] = "optional"

    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = "gemini-3.8-flash"
    gemini_thinking_level: str = "low"  # "" = model default; thought tokens use the output cap
    groq_api_key: SecretStr = SecretStr("")
    groq_model: str = "openai/gpt-oss-20b"

    # Local safety caps, enforced before every call. They are NOT the providers' limits
    # (Google shows free-tier limits only in AI Studio; Groq's table is per account), so
    # they are set conservatively. Check your account pages and lower them if needed.
    gemini_rpm: int = 10
    gemini_rpd: int = 200
    gemini_tpm: int = 100_000
    gemini_tpd: int = 1_000_000
    groq_rpm: int = 30
    groq_rpd: int = 1_000
    groq_tpm: int = 8_000
    groq_tpd: int = 200_000
    # Embeddings run locally. "fake" is a hashing embedder for tests only.
    embedding_provider: str = "sentence-transformers"
    embedding_model: str = "BAAI/bge-m3"
    embedding_device: str = "cpu"
    embedding_batch_size: int = 16
    # Query instruction for bge-*-v1.5 models: "Represent this sentence for searching relevant
    # passages: " (documents get none). Must match frontend/lib/embedding.json.
    embedding_query_prefix: str = ""
    embedding_dim: int = 0  # vector size of the index model; required when clients send vectors
    # Who embeds questions: "server" (local model), "client" (browser sends query_embedding;
    # required) or "either" (use the client's vector when present).
    query_embedding: str = "either"
    # Cosine floor for dense hits in /ask; None uses the BGE-M3 default (0.5). bge-small: 0.64.
    dense_min_score: float | None = None
    qdrant_timeout: float = 10.0
    reranker_model: str = "BAAI/bge-reranker-v2-m3"
    data_dir: Path = _REPO_ROOT / "data"
    allowed_origins: str = "http://localhost:3000"

    request_min_interval: float = 1.0
    request_timeout: float = 30.0
    request_max_retries: int = 3
    http_user_agent: str = "RaceControlAI-research/0.1 (non-commercial; local research pipeline)"

    max_page_size: int = 100

    @field_validator("data_dir")
    @classmethod
    def _resolve_data_dir(cls, v: Path) -> Path:
        # A relative DATA_DIR (e.g. "./data" in .env) means relative to the repo root,
        # not to whichever directory a command happens to be run from.
        return v if v.is_absolute() else (_REPO_ROOT / v).resolve()

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def manifest_dir(self) -> Path:
        return self.data_dir / "manifests"

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
