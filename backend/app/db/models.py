"""Relational schema (spec §05). Portable across PostgreSQL and SQLite.

Deviations from the spec's column list, all additive:
- documents: title, source_page, local_path, page_count, is_synthetic, adapter, error.
- penalties: one row per penalty component, because one decision can carry several
  (e.g. a grid drop plus penalty points). decisions.penalty_* holds the primary one.
- incident_article_links.reference_text keeps the raw rule citation until regulation
  articles are ingested (Sprint 2); article_id stays NULL with resolution_status='unresolved'.
- evidence_spans.record_type/record_id/field tie each extracted field to its source span.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (UniqueConstraint("source_url", "sha256", name="uq_documents_url_sha"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_url: Mapped[str] = mapped_column(String(1000), index=True)
    source_page: Mapped[str | None] = mapped_column(String(1000))
    title: Mapped[str | None] = mapped_column(String(500))
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    type: Mapped[str] = mapped_column(String(40), index=True)
    season: Mapped[int | None] = mapped_column(Integer, index=True)
    event_id: Mapped[str | None] = mapped_column(ForeignKey("events.id"), index=True)
    document_no: Mapped[int | None] = mapped_column(Integer)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(30), index=True)
    supersedes_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id"))
    parser_version: Mapped[str | None] = mapped_column(String(20))
    local_path: Mapped[str | None] = mapped_column(String(1000))
    page_count: Mapped[int | None] = mapped_column(Integer)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    adapter: Mapped[str] = mapped_column(String(20))
    error: Mapped[str | None] = mapped_column(Text)

    event: Mapped[Event | None] = relationship()


class Event(Base):
    __tablename__ = "events"

    id: Mapped[str] = mapped_column(String(120), primary_key=True)  # e.g. "2025-austrian-grand-prix"
    season: Mapped[int] = mapped_column(Integer, index=True)
    round: Mapped[int | None] = mapped_column(Integer)  # not published on FIA document pages
    name: Mapped[str] = mapped_column(String(200))
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, default=False)


class Driver(Base):
    __tablename__ = "drivers"

    id: Mapped[str] = mapped_column(String(120), primary_key=True)  # slug of full name
    full_name: Mapped[str] = mapped_column(String(200))


class DriverAlias(Base):
    __tablename__ = "driver_aliases"
    __table_args__ = (UniqueConstraint("driver_id", "season", "alias", "car_number"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    driver_id: Mapped[str] = mapped_column(ForeignKey("drivers.id"), index=True)
    season: Mapped[int] = mapped_column(Integer)
    alias: Mapped[str] = mapped_column(String(200))
    car_number: Mapped[int | None] = mapped_column(Integer)


class Team(Base):
    __tablename__ = "teams"

    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))


class TeamAlias(Base):
    __tablename__ = "team_aliases"
    __table_args__ = (UniqueConstraint("team_id", "season", "alias"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    team_id: Mapped[str] = mapped_column(ForeignKey("teams.id"), index=True)
    season: Mapped[int] = mapped_column(Integer)
    alias: Mapped[str] = mapped_column(String(200))


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (UniqueConstraint("source_document_id", "ordinal"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id"), index=True)
    session: Mapped[str | None] = mapped_column(String(60), index=True)
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    occurred_time_local: Mapped[str | None] = mapped_column(String(10))  # as printed, e.g. "15:36"
    lap: Mapped[int | None] = mapped_column(Integer)
    corner: Mapped[str | None] = mapped_column(String(60))
    category: Mapped[str] = mapped_column(String(40), index=True)
    fact_summary: Mapped[str] = mapped_column(Text)
    source_document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    ordinal: Mapped[int] = mapped_column(Integer, default=0)
    review_status: Mapped[str] = mapped_column(String(20), index=True, default="pending")
    review_note: Mapped[str | None] = mapped_column(Text)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    event: Mapped[Event] = relationship()
    source_document: Mapped[Document] = relationship()
    participants: Mapped[list[Participant]] = relationship(
        back_populates="incident", cascade="all, delete-orphan"
    )
    decisions: Mapped[list[Decision]] = relationship(
        back_populates="incident", cascade="all, delete-orphan"
    )


class Participant(Base):
    __tablename__ = "participants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[int] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE"), index=True
    )
    driver_id: Mapped[str | None] = mapped_column(ForeignKey("drivers.id"), index=True)
    team_id: Mapped[str | None] = mapped_column(ForeignKey("teams.id"))
    car_number: Mapped[int | None] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(String(30))  # subject | other_party
    # stated: driver printed in this document. car_number_same_season: inferred from another
    # document of the same season that maps this car number to exactly one driver.
    driver_source: Mapped[str | None] = mapped_column(String(30))

    incident: Mapped[Incident] = relationship(back_populates="participants")
    driver: Mapped[Driver | None] = relationship()
    team: Mapped[Team | None] = relationship()


class Decision(Base):
    __tablename__ = "decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[int] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE"), index=True
    )
    participant_id: Mapped[int | None] = mapped_column(ForeignKey("participants.id"))
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    outcome: Mapped[str] = mapped_column(String(40), index=True)
    infringement_status: Mapped[str] = mapped_column(String(30))
    infringement_text: Mapped[str | None] = mapped_column(Text)
    decision_text: Mapped[str] = mapped_column(Text)
    penalty_type: Mapped[str | None] = mapped_column(String(40))
    penalty_value: Mapped[float | None] = mapped_column(Float)
    penalty_unit: Mapped[str | None] = mapped_column(String(30))
    reasoning: Mapped[str | None] = mapped_column(Text)
    decision_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)

    incident: Mapped[Incident] = relationship(back_populates="decisions")
    participant: Mapped[Participant | None] = relationship()
    penalties: Mapped[list[Penalty]] = relationship(cascade="all, delete-orphan")
    article_links: Mapped[list[IncidentArticleLink]] = relationship(cascade="all, delete-orphan")


class Penalty(Base):
    __tablename__ = "penalties"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    decision_id: Mapped[int] = mapped_column(
        ForeignKey("decisions.id", ondelete="CASCADE"), index=True
    )
    penalty_type: Mapped[str] = mapped_column(String(40))
    value: Mapped[float | None] = mapped_column(Float)
    unit: Mapped[str | None] = mapped_column(String(30))
    raw_text: Mapped[str] = mapped_column(Text)
    recipient: Mapped[str] = mapped_column(String(20), default="driver")  # driver | competitor


class RegulationIssue(Base):
    __tablename__ = "regulation_issues"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    family: Mapped[str] = mapped_column(String(60), index=True)
    season: Mapped[int] = mapped_column(Integer, index=True)
    issue: Mapped[str] = mapped_column(String(40))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)  # half-open: [from, to)
    document_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id"))
    effective_date_status: Mapped[str] = mapped_column(String(20), default="unknown")


class Article(Base):
    __tablename__ = "articles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    issue_id: Mapped[int] = mapped_column(ForeignKey("regulation_issues.id"), index=True)
    article_path: Mapped[str] = mapped_column(String(80), index=True)
    heading: Mapped[str | None] = mapped_column(String(500))
    text: Mapped[str] = mapped_column(Text)
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)


class IncidentArticleLink(Base):
    __tablename__ = "incident_article_links"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    decision_id: Mapped[int] = mapped_column(
        ForeignKey("decisions.id", ondelete="CASCADE"), index=True
    )
    article_id: Mapped[int | None] = mapped_column(ForeignKey("articles.id"))
    reference_type: Mapped[str] = mapped_column(String(30))  # alleged_breach | breach
    reference_text: Mapped[str] = mapped_column(Text)
    article_path: Mapped[str | None] = mapped_column(String(120))  # normalised, e.g. "ISC:L.IV.2(d)"
    resolution_status: Mapped[str] = mapped_column(String(20), default="unresolved")


class EvidenceSpan(Base):
    __tablename__ = "evidence_spans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    page: Mapped[int] = mapped_column(Integer)  # 1-based
    section: Mapped[str] = mapped_column(String(40))
    start_offset: Mapped[int] = mapped_column(Integer)  # char offsets in that page's extracted text
    end_offset: Mapped[int] = mapped_column(Integer)
    excerpt: Mapped[str] = mapped_column(Text)
    record_type: Mapped[str | None] = mapped_column(String(30))
    record_id: Mapped[int | None] = mapped_column(Integer)
    field: Mapped[str | None] = mapped_column(String(40))


class Chunk(Base):
    __tablename__ = "chunks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    article_id: Mapped[int | None] = mapped_column(ForeignKey("articles.id"))
    incident_id: Mapped[int | None] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"))
    span_ids: Mapped[list[int]] = mapped_column(JSON, default=list)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    index_version: Mapped[str] = mapped_column(String(20), index=True)  # chunker version
    # Added in 0004. kind: article | decision_fact | decision_outcome | decision_reason.
    # text is the source wording shown to users; embed_text adds parent context for search.
    kind: Mapped[str] = mapped_column(String(30), index=True, default="article")
    part: Mapped[int] = mapped_column(Integer, default=0)  # >0 when a long section was split
    text: Mapped[str] = mapped_column(Text, default="")
    embed_text: Mapped[str] = mapped_column(Text, default="")
    token_estimate: Mapped[int] = mapped_column(Integer, default=0)
    season: Mapped[int | None] = mapped_column(Integer)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, default=False)
    decision_id: Mapped[int | None] = mapped_column(ForeignKey("decisions.id", ondelete="CASCADE"))


class IngestRun(Base):
    """One row per ingestion run, for the coverage view (FR-06)."""

    __tablename__ = "ingest_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    adapter: Mapped[str] = mapped_column(String(20))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20))
    stats: Mapped[dict[str, int]] = mapped_column(JSON, default=dict)


class LLMCall(Base):
    """One row per LLM call attempt: usage tracking and the source for rate-limit checks.

    Prompts are never stored; only a SHA-256 of system+prompt for correlation.
    """

    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    provider: Mapped[str] = mapped_column(String(30), index=True)
    model: Mapped[str] = mapped_column(String(100))
    purpose: Mapped[str] = mapped_column(String(40))
    trace_id: Mapped[str | None] = mapped_column(String(64))
    # in_flight | ok | quota_exhausted | local_cap | unavailable | auth_error | blocked |
    # invalid | not_configured
    status: Mapped[str] = mapped_column(String(20), index=True)
    sent: Mapped[bool] = mapped_column(Boolean, default=True)  # False: stopped before sending
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    estimated_tokens: Mapped[int] = mapped_column(Integer, default=0)  # reserved before call
    latency_ms: Mapped[float | None] = mapped_column(Float)
    retry_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    prompt_sha256: Mapped[str | None] = mapped_column(String(64))


class AskTrace(Base):
    """One row per /ask request. Stores a hash of the question, never its text."""

    __tablename__ = "ask_traces"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    trace_id: Mapped[str | None] = mapped_column(String(64))
    question_sha256: Mapped[str] = mapped_column(String(64))
    mode: Mapped[str] = mapped_column(String(30))  # answer | evidence_only | insufficient_evidence
    retrieved_chunk_ids: Mapped[list[int]] = mapped_column(JSON, default=list)
    cited_chunk_ids: Mapped[list[int]] = mapped_column(JSON, default=list)
    index_version: Mapped[str] = mapped_column(String(120))
    provider: Mapped[str | None] = mapped_column(String(30))
    model: Mapped[str | None] = mapped_column(String(100))
    llm_attempts: Mapped[int] = mapped_column(Integer, default=0)
    citation_errors: Mapped[list[str]] = mapped_column(JSON, default=list)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    latency_ms: Mapped[int] = mapped_column(Integer)


class ChunkVector(Base):
    """Dense vectors for chunks when the index lives in this database (VECTOR_STORE=sql).

    One row per (collection, chunk): the collection names the embedding model, as Qdrant's
    collection does. `vector` is little-endian float32 bytes; `payload` holds only the filter
    fields and hashes (text and citations are read from `chunks`). Portable: no pgvector.
    """

    __tablename__ = "chunk_vectors"

    collection: Mapped[str] = mapped_column(String(120), primary_key=True)
    chunk_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dim: Mapped[int] = mapped_column(Integer)
    vector: Mapped[bytes] = mapped_column(LargeBinary)
    payload: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
