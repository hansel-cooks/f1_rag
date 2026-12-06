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
    # Where dense vectors live: "qdrant" (local development) or "sql" (the chunk_vectors table
    # in DATABASE_URL; production on Neon, no extra service).
    vector_store: Literal["qdrant", "sql"] = "qdrant"
    # "dense": vector search only; "hybrid": dense + BM25 keyword search merged by RRF.
    retrieval_mode: Literal["dense", "hybrid"] = "dense"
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
    allowed_origins: str = "http://localhost:3000"  # comma-separated; "*" is refused

    # Abuse protection (app/api/protect.py). Per client IP, in memory (one instance).
    rate_ask_per_minute: int = 6
    rate_ask_per_hour: int = 60
    rate_ask_global_per_minute: int = 60  # all clients together: bounds spoofed-IP abuse
    rate_models_per_minute: int = 10
    rate_default_per_minute: int = 120
    ask_concurrency: int = 4  # /ask requests processed at once; more get 503 busy
    max_body_bytes: int = 64 * 1024
    # Header holding the real client IP, set by the edge proxy and not forgeable by clients
    # (Render: "cf-connecting-ip"). Empty = not used. Checked first; must parse as an IP.
    client_ip_header: str = ""
    # Fallback: how many proxies append to X-Forwarded-For in front of the app. 0 uses the
    # socket peer address. The client IP is the entry this many hops from the right. On Render
    # the last entry is client-controlled, so production relies on client_ip_header instead.
    trusted_proxy_hops: int = 0
    # Owner-only endpoints (/llm/usage) need header x-admin-token; unset = endpoint hidden.
    admin_token: SecretStr = SecretStr("")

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

    @field_validator("database_url")
    @classmethod
    def _psycopg_driver(cls, v: str) -> str:
        # Hosted Postgres (Neon, Render) hands out postgres:// or postgresql:// URLs; SQLAlchemy
        # would pick psycopg2 for those, which is not installed. Use psycopg 3 explicitly.
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                return "postgresql+psycopg://" + v[len(prefix):]
        return v

    @field_validator("allowed_origins")
    @classmethod
    def _no_wildcard_origin(cls, v: str) -> str:
        if "*" in v:
            raise ValueError("ALLOWED_ORIGINS must list exact origins; '*' is not allowed")
        return v

    @property
    def origins(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.allowed_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
