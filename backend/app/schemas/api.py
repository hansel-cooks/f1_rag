"""Response models for the REST API (spec §07). OpenAPI docs are generated from these."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel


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
