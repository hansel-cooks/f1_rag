"""Response models for the REST API (spec §07). OpenAPI docs are generated from these."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, SecretStr, StringConstraints


class ErrorBody(BaseModel):
    code: str
    message: str
    trace_id: str | None


class ComponentHealth(BaseModel):
    status: str  # ok | unavailable | not_built | configured
    detail: str | None = None


class Health(BaseModel):
    status: str
    database: ComponentHealth
    index: ComponentHealth
    provider: ComponentHealth


class SourceRef(BaseModel):
    document_id: int
    url: str
    title: str | None
    document_no: int | None
    published_at: datetime | None
    sha256: str | None
    is_synthetic: bool


class ParticipantOut(BaseModel):
    car_number: int | None
    driver_id: str | None
    driver_name: str | None
    driver_source: str | None
    team_id: str | None
    team_name: str | None
    role: str


class PenaltyOut(BaseModel):
    penalty_type: str
    value: float | None
    unit: str | None
    raw_text: str
    recipient: str


class ArticleRefOut(BaseModel):
    reference_type: str
    article_path: str | None
    reference_text: str
    resolution_status: str


class DecisionOut(BaseModel):
    id: int
    outcome: str
    infringement_status: str
    infringement_text: str | None
    decision_text: str
    penalties: list[PenaltyOut]
    reasoning: str | None
    decision_at: datetime | None
    status: str
    article_refs: list[ArticleRefOut]


class EvidenceOut(BaseModel):
    id: int
    record_type: str | None
    field: str | None
    page: int
    section: str
    start_offset: int
    end_offset: int
    excerpt: str
    url: str  # original PDF with page fragment


class IncidentSummary(BaseModel):
    id: int
    season: int
    event_id: str
    event_name: str
    session: str | None
    category: str
    fact_summary: str
    corner: str | None
    lap: int | None
    drivers: list[str]
    outcome: str | None
    review_status: str
    is_synthetic: bool
    source: SourceRef


class SimilarIncident(IncidentSummary):
    """A precedent: why it matched is given by its score components."""

    score: float
    fact_similarity: float
    same_category: bool
    same_event: bool  # same event as the incident asked about: a consistency check, not a past case
    shared_articles: list[str]
    penalties: list[str]  # penalty text as printed in the active decisions


class SimilarIncidents(BaseModel):
    incident_id: int
    method: str
    items: list[SimilarIncident]


class IncidentPage(BaseModel):
    items: list[IncidentSummary]
    next_cursor: str | None
    total: int


class IncidentDetail(IncidentSummary):
    event_start: date | None
    event_end: date | None
    occurred_time_local: str | None
    review_note: str | None
    participants: list[ParticipantOut]
    decisions: list[DecisionOut]
    evidence: list[EvidenceOut]


class FailureOut(BaseModel):
    source_url: str
    title: str | None
    status: str
    error: str | None


class Coverage(BaseModel):
    documents_by_status: dict[str, int]
    documents_by_season_type: dict[str, dict[str, int]]
    manifest: dict[str, dict[str, int]]
    real_incidents: int
    synthetic_incidents_excluded: int
    failures: list[FailureOut]
    last_successful_ingest: datetime | None
    index_freshness: str
    warnings: list[str]


class ProviderStatusOut(BaseModel):
    name: str
    model: str
    enabled: bool
    reason: str | None


class ProviderUsage(BaseModel):
    provider: str
    model: str
    window_start: datetime
    requests_today: int
    tokens_today: int
    input_tokens_today: int
    output_tokens_today: int
    requests_last_minute: int
    tokens_last_minute: int
    caps: dict[str, int]
    remaining_today: dict[str, int]
    calls_by_status_today: dict[str, int]
    cooldown_until: datetime | None


class LLMUsage(BaseModel):
    allow_paid: bool
    providers: list[ProviderStatusOut]
    usage: list[ProviderUsage]
    note: str


# -- /ask ---------------------------------------------------------------------------------

class AskFilters(BaseModel):
    season: int | None = Field(None, ge=1950, le=2100)
    event_id: str | None = Field(None, max_length=120)
    driver_id: str | None = Field(None, max_length=120)
    kinds: list[Literal["article", "decision"]] | None = None
    include_synthetic: bool = False


class QueryEmbedding(BaseModel):
    """The question embedded in the browser (untrusted; checked before use)."""

    model: str = Field(..., min_length=1, max_length=200,
                       description="Index model id, e.g. BAAI/bge-small-en-v1.5")
    vector: list[float] = Field(..., min_length=1, max_length=4096)


LLMProviderId = Literal["gemini", "groq", "openai", "anthropic", "openrouter"]


class LLMCredential(BaseModel):
    """A user's own provider key, used for this request only: never stored or logged."""

    provider: LLMProviderId
    model: str = Field(..., min_length=1, max_length=120)
    api_key: SecretStr = Field(..., min_length=8, max_length=400)


class AskRequest(BaseModel):
    question: str = Field(..., min_length=3, max_length=1000)
    as_of: date | None = Field(None, description="Only use material published on or before this date.")
    filters: AskFilters | None = None
    query_embedding: QueryEmbedding | None = None
    history: list[Annotated[str, StringConstraints(min_length=1, max_length=1000)]] = Field(
        default_factory=list, max_length=4,
        description="Earlier questions of this conversation, oldest first (at most 4). Answers "
                    "are not sent back. The server keeps no conversation state.")
    context_embedding: QueryEmbedding | None = Field(
        None, description="Browser embedding of the last history question and this question, "
                          "joined by a newline; used when the question is a follow-up.")
    llm: LLMCredential | None = Field(
        None, description="Your own LLM provider key for this request. Never stored or logged; "
                          "you are responsible for usage and charges on your provider account.")


class ModelsRequest(BaseModel):
    provider: LLMProviderId
    api_key: SecretStr = Field(..., min_length=8, max_length=400)


class ModelOut(BaseModel):
    id: str
    label: str
    free: bool | None = None


class ProviderInfoOut(BaseModel):
    id: str
    label: str
    host: str
    default_model: str | None
    data_note: str


class ProvidersResponse(BaseModel):
    byok: str
    providers: list[ProviderInfoOut]
    notice: str


class ModelsResponse(BaseModel):
    provider: ProviderInfoOut
    models: list[ModelOut]


class CitationOut(BaseModel):
    """A validated citation: it resolves to a retrieved chunk, its evidence spans and the
    original PDF page. The API never returns a citation it did not validate."""

    id: str
    document_id: int
    url: str  # original PDF with #page fragment
    page: int | None
    pages: list[int]
    section: str | None
    kind: str  # article | decision_fact | decision_outcome | decision_reason
    source: str
    excerpt: str
    span_ids: list[int]
    article_id: int | None = None
    article_path: str | None = None
    issue: str | None = None
    issue_published_at: str | None = None
    effective_date_status: str | None = None
    same_text_issues: list[str] = []
    incident_id: int | None = None
    decision_id: int | None = None
    event_name: str | None = None
    is_synthetic: bool = False


class ClaimOut(BaseModel):
    text: str
    citations: list[str]


class AnswerOut(BaseModel):
    claims: list[ClaimOut]
    missing_information: str


class AskCoverage(BaseModel):
    index_version: str
    evidence_considered: int
    season: int | None
    event: str | None
    driver: str | None
    article_references: list[str]
    as_of: date | None
    synthetic_included: bool
    follow_up: bool = False


class ModelInfo(BaseModel):
    provider: str
    model: str
    attempts: int


class AskResponse(BaseModel):
    mode: Literal["answer", "evidence_only", "insufficient_evidence"]
    answer: AnswerOut | None
    citations: list[CitationOut]
    coverage: AskCoverage
    warnings: list[str]
    notice: str
    model: ModelInfo | None
    latency_ms: int
    trace_id: str | None
