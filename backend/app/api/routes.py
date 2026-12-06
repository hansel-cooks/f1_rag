"""Read-only endpoints for Sprint 1: health, incidents and coverage."""

from __future__ import annotations

import base64
import binascii
from collections import defaultdict
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.api.errors import ApiError
from app.api.protect import require_admin
from app.ask.deps import get_generator
from app.ask.service import NOTICE, AskInput, AskService, Evidence, Generate
from app.core.config import get_settings
from app.core.logging import request_id_var
from app.db.models import (
    Chunk,
    Decision,
    Document,
    Driver,
    Event,
    EvidenceSpan,
    Incident,
    IngestRun,
    Participant,
)
from app.db.session import get_db
from app.ingestion.manifest import read_manifest
from app.llm.base import LLMResponse, NotConfiguredError
from app.llm.byok import PROVIDERS, ByokError, UserGenerator, build_user_provider, list_models
from app.llm.deps import get_llm
from app.retrieval.chunking import CHUNKER_VERSION
from app.retrieval.deps import get_vector_store
from app.retrieval.embeddings import Embedder, HashEmbedder, NullEmbedder, get_embedder
from app.retrieval.precedents import (
    SAME_CATEGORY_BONUS,
    SHARED_ARTICLE_BONUS,
    active_decisions,
    similar_incidents,
)
from app.retrieval.query_vector import QueryVectorError, check_query_vector
from app.retrieval.vectorstore import VectorStore, VectorStoreError
from app.schemas.api import (
    AnswerOut,
    ArticleRefOut,
    AskCoverage,
    AskFilters,
    AskRequest,
    AskResponse,
    CitationOut,
    ClaimOut,
    ComponentHealth,
    Coverage,
    DecisionOut,
    ErrorBody,
    EvidenceOut,
    FailureOut,
    Health,
    IncidentDetail,
    IncidentPage,
    IncidentSummary,
    LLMUsage,
    ModelInfo,
    ModelOut,
    ModelsRequest,
    ModelsResponse,
    ParticipantOut,
    PenaltyOut,
    ProviderInfoOut,
    ProvidersResponse,
    ProviderStatusOut,
    ProviderUsage,
    SimilarIncident,
    SimilarIncidents,
    SourceRef,
)

router = APIRouter(prefix="/api/v1")
DB = Annotated[Session, Depends(get_db)]


def _provider_health() -> ComponentHealth:
    if get_settings().llm_byok == "required":
        return ComponentHealth(status="configured",
                               detail="users' own keys only: " + ", ".join(PROVIDERS))
    _, statuses = get_llm()
    enabled = [f"{p.name}:{p.model}" for p in statuses if p.enabled]
    if not enabled:
        return ComponentHealth(status="unavailable", detail="no LLM provider configured")
    disabled = [p.name for p in statuses if not p.enabled]
    detail = "order: " + ", ".join(enabled) + (f"; disabled: {', '.join(disabled)}"
                                                  if disabled else "")
    return ComponentHealth(status="configured", detail=detail)


@router.get("/llm/usage", response_model=LLMUsage, dependencies=[Depends(require_admin)],
            include_in_schema=False)
def llm_usage() -> LLMUsage:
    """Owner-only: the server's own provider usage (needs x-admin-token)."""
    service, statuses = get_llm()
    return LLMUsage(
        allow_paid=get_settings().llm_allow_paid,
        providers=[ProviderStatusOut(**p.__dict__) for p in statuses],
        usage=[ProviderUsage(**u) for u in service.usage()],  # type: ignore[arg-type]
        note="Caps are local safety limits, not the providers' quotas. Check your Gemini "
             "limits in AI Studio and Groq limits in the Groq console.",
    )


def _index_health(db: Session, store: VectorStore) -> ComponentHealth:
    """not_built | unavailable | partial | ok, with counts. Never claims more than it sees."""
    chunks = db.scalar(select(func.count()).select_from(Chunk)
                       .where(Chunk.index_version == CHUNKER_VERSION)) or 0
    if not chunks:
        return ComponentHealth(status="not_built", detail="no chunks; run the index build")
    try:
        vectors = store.count()
    except VectorStoreError as e:
        return ComponentHealth(status="unavailable", detail=str(e)[:200])
    detail = f"{vectors} vectors / {chunks} chunks ({CHUNKER_VERSION}, {store.collection})"
    if vectors == 0:
        return ComponentHealth(status="not_built", detail=detail)
    return ComponentHealth(status="ok" if vectors == chunks else "partial", detail=detail)


Store = Annotated[VectorStore, Depends(get_vector_store)]


@router.get("/health", response_model=Health)
def health(db: DB, store: Store) -> Health:
    try:
        db.execute(text("SELECT 1"))
        database = ComponentHealth(status="ok")
    except Exception as e:  # noqa: BLE001
        database = ComponentHealth(status="unavailable", detail=type(e).__name__)
    return Health(
        status="ok" if database.status == "ok" else "degraded",
        database=database,
        index=_index_health(db, store),
        provider=_provider_health(),
    )


def _encode_cursor(last_id: int) -> str:
    return base64.urlsafe_b64encode(str(last_id).encode()).decode()


def _decode_cursor(cursor: str) -> int:
    try:
        return int(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (binascii.Error, ValueError, UnicodeDecodeError) as e:
        raise HTTPException(400, "invalid cursor") from e


def _source(doc: Document) -> SourceRef:
    return SourceRef(document_id=doc.id, url=doc.source_url, title=doc.title,
                     document_no=doc.document_no, published_at=doc.published_at,
                     sha256=doc.sha256, is_synthetic=doc.is_synthetic)


def _summary(inc: Incident) -> dict[str, object]:
    active = [d for d in inc.decisions if d.status == "active"] or inc.decisions
    return dict(
        id=inc.id, season=inc.event.season, event_id=inc.event_id, event_name=inc.event.name,
        session=inc.session, category=inc.category, fact_summary=inc.fact_summary,
        corner=inc.corner, lap=inc.lap,
        drivers=[p.driver.full_name if p.driver else f"Car {p.car_number}"
                 for p in inc.participants if p.role == "subject"],
        outcome=active[0].outcome if active else None, review_status=inc.review_status,
        is_synthetic=inc.is_synthetic, source=_source(inc.source_document),
    )


@router.get("/incidents", response_model=IncidentPage)
def list_incidents(
    db: DB,
    season: int | None = None,
    event: Annotated[str | None, Query(max_length=120)] = None,
    driver: Annotated[str | None, Query(max_length=120)] = None,
    category: Annotated[str | None, Query(max_length=40)] = None,
    outcome: Annotated[str | None, Query(max_length=40)] = None,
    session: Annotated[str | None, Query(max_length=60)] = None,
    include_synthetic: bool = False,
    include_inactive: bool = False,
    cursor: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1)] = 25,
) -> IncidentPage:
    limit = min(limit, get_settings().max_page_size)
    q = select(Incident).join(Event).join(Document, Incident.source_document_id == Document.id)
    if not include_synthetic:
        q = q.where(Incident.is_synthetic.is_(False))
    if not include_inactive:
        q = q.where(Incident.review_status != "rejected", Document.status == "parsed")
    if season is not None:
        q = q.where(Event.season == season)
    if event:
        q = q.where((Event.id == event) | (func.lower(Event.name) == event.lower()))
    if category:
        q = q.where(Incident.category == category)
    if session:
        q = q.where(func.lower(Incident.session) == session.lower())
    if driver:
        sub = (select(Participant.incident_id).join(Driver, isouter=True)
               .where((Participant.driver_id == driver)
                      | (func.lower(Driver.full_name).contains(driver.lower()))))
        q = q.where(Incident.id.in_(sub))
    if outcome:
        q = q.where(Incident.id.in_(select(Decision.incident_id).where(
            Decision.outcome == outcome, Decision.status == "active")))

    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    if cursor:
        q = q.where(Incident.id > _decode_cursor(cursor))
    rows = db.scalars(q.order_by(Incident.id).limit(limit + 1).options(
        selectinload(Incident.decisions), selectinload(Incident.participants)
        .selectinload(Participant.driver), selectinload(Incident.source_document),
        selectinload(Incident.event))).all()
    items = [IncidentSummary(**_summary(i)) for i in rows[:limit]]
    nxt = _encode_cursor(rows[limit - 1].id) if len(rows) > limit else None
    return IncidentPage(items=items, next_cursor=nxt, total=total)


@router.get("/incidents/{incident_id}/similar", response_model=SimilarIncidents)
def similar(incident_id: int, db: DB, store: Store,
            k: Annotated[int, Query(ge=1, le=10)] = 5) -> SimilarIncidents:
    """Precedents: incidents with the most similar facts, and how they were decided."""
    found = similar_incidents(db, store, incident_id, k)
    if found is None:
        raise HTTPException(404, f"incident {incident_id} not found")
    items = [SimilarIncident(
        **_summary(p.incident), score=p.score, fact_similarity=p.fact_similarity,
        same_category=p.same_category, same_event=p.same_event, shared_articles=p.shared_articles,
        penalties=[pen.raw_text for d in active_decisions(p.incident) for pen in d.penalties
                   if pen.raw_text])
        for p in found]
    method = (f"cosine similarity of the decisions' fact text, +{SAME_CATEGORY_BONUS} for the same "
              f"category, +{SHARED_ARTICLE_BONUS} for a shared cited article")
    return SimilarIncidents(incident_id=incident_id, method=method, items=items)


@router.get("/incidents/{incident_id}", response_model=IncidentDetail)
def get_incident(incident_id: int, db: DB) -> IncidentDetail:
    inc = db.get(Incident, incident_id)
    if inc is None:
        raise HTTPException(404, f"incident {incident_id} not found")
    doc = inc.source_document
    dec_ids = [d.id for d in inc.decisions]
    spans = db.scalars(select(EvidenceSpan).where(
        EvidenceSpan.document_id == doc.id,
        ((EvidenceSpan.record_type == "incident") & (EvidenceSpan.record_id == inc.id))
        | ((EvidenceSpan.record_type == "decision") & (EvidenceSpan.record_id.in_(dec_ids)))
        | (EvidenceSpan.record_type == "document")).order_by(EvidenceSpan.page,
                                                               EvidenceSpan.start_offset)).all()
    return IncidentDetail(
        **_summary(inc),
        event_start=inc.event.start_date, event_end=inc.event.end_date,
        occurred_time_local=inc.occurred_time_local, review_note=inc.review_note,
        participants=[ParticipantOut(
            car_number=p.car_number, driver_id=p.driver_id,
            driver_name=p.driver.full_name if p.driver else None,
            driver_source=p.driver_source, team_id=p.team_id,
            team_name=p.team.name if p.team else None, role=p.role)
            for p in inc.participants],
        decisions=[DecisionOut(
            id=d.id, outcome=d.outcome, infringement_status=d.infringement_status,
            infringement_text=d.infringement_text, decision_text=d.decision_text,
            penalties=[PenaltyOut(penalty_type=p.penalty_type, value=p.value, unit=p.unit,
                                  recipient=p.recipient,
                                  raw_text=p.raw_text) for p in d.penalties],
            reasoning=d.reasoning, decision_at=d.decision_at, status=d.status,
            article_refs=[ArticleRefOut(reference_type=a.reference_type,
                                        article_path=a.article_path,
                                        reference_text=a.reference_text,
                                        resolution_status=a.resolution_status)
                          for a in d.article_links])
            for d in inc.decisions],
        evidence=[EvidenceOut(
            id=s.id, record_type=s.record_type, field=s.field, page=s.page, section=s.section,
            start_offset=s.start_offset, end_offset=s.end_offset, excerpt=s.excerpt,
            url=f"{doc.source_url}#page={s.page}") for s in spans],
    )


@router.get("/coverage", response_model=Coverage)
def coverage(db: DB, store: Store) -> Coverage:
    idx = _index_health(db, store)
    real = Document.is_synthetic.is_(False)
    by_status = dict(db.execute(select(Document.status, func.count()).where(real)
                                .group_by(Document.status)).all())
    by_season_type: dict[str, dict[str, int]] = defaultdict(dict)
    for season, dtype, n in db.execute(select(Document.season, Document.type, func.count())
                                       .where(real).group_by(Document.season, Document.type)):
        by_season_type[str(season)][dtype] = n

    manifest: dict[str, dict[str, int]] = {}
    for path in sorted(get_settings().manifest_dir.glob("*.jsonl")):
        counts: dict[str, int] = defaultdict(int)
        for e in read_manifest(path):
            counts[f"type:{e.doc_type}"] += 1
            counts[f"status:{e.status}"] += 1
        manifest[path.stem] = dict(sorted(counts.items()))

    failures = db.scalars(select(Document).where(
        real, Document.status.in_(["fetch_failed", "quarantined", "access_denied"]))
        .order_by(Document.id)).all()
    last_ok = db.scalar(select(func.max(IngestRun.finished_at))
                        .where(IngestRun.status == "completed"))
    warnings = []
    if any(r.status == "stopped" for r in db.scalars(select(IngestRun))):
        warnings.append("at least one ingest run stopped early (access denied); coverage is "
                        "partial")
    if not manifest:
        warnings.append("no manifests found; run discovery")
    return Coverage(
        documents_by_status=by_status,
        documents_by_season_type=dict(by_season_type),
        manifest=manifest,
        real_incidents=db.scalar(select(func.count()).select_from(Incident)
                                 .where(Incident.is_synthetic.is_(False))) or 0,
        synthetic_incidents_excluded=db.scalar(select(func.count()).select_from(Incident)
                                               .where(Incident.is_synthetic.is_(True))) or 0,
        failures=[FailureOut(source_url=d.source_url, title=d.title, status=d.status,
                             error=d.error) for d in failures],
        last_successful_ingest=last_ok,
        index_freshness=f"{idx.status}: {idx.detail}",
        warnings=warnings,
    )


# -- /ask ---------------------------------------------------------------------------------

def _citation(e: Evidence) -> CitationOut:
    h = e.hit
    pages = h.pages
    return CitationOut(
        id=e.id, document_id=h.document_id, url=h.page_url, page=pages[0] if pages else None,
        pages=pages, section=(h.article_path or (h.spans[0].section if h.spans else None)),
        kind=h.kind, source=e.label, excerpt=h.text[:1200],
        span_ids=[s.span_id for s in h.spans], article_id=h.article_id,
        article_path=h.article_path, issue=h.issue, issue_published_at=h.issue_published_at,
        effective_date_status=h.effective_date_status, same_text_issues=h.same_text_issues,
        incident_id=h.incident_id, decision_id=h.decision_id, event_name=h.event_name,
        is_synthetic=h.is_synthetic)


def _known_dim(embedder: Embedder) -> int | None:
    """The embedder's dimension only if it is known without loading a model."""
    if isinstance(embedder, (HashEmbedder, NullEmbedder)):
        return embedder.dim or None
    return None


BYOK_NOTICE = ("Your key is sent with each question to this server, which passes it to the "
               "provider you chose and then discards it. It is not stored or logged, and it is "
               "kept only in this browser tab's memory. You are responsible for usage and any "
               "charges on your provider account.")


def get_byok_transport() -> httpx.BaseTransport | None:
    """HTTP transport for user-key provider calls; tests override this with a mock."""
    return None


def _provider_out(pid: str) -> ProviderInfoOut:
    p = PROVIDERS[pid]
    return ProviderInfoOut(id=p.id, label=p.label, host=p.host, default_model=p.default_model,
                           data_note=p.data_note)


@router.get("/llm/providers", response_model=ProvidersResponse)
def llm_providers() -> ProvidersResponse:
    """Providers a user can connect with their own API key."""
    return ProvidersResponse(byok=get_settings().llm_byok,
                             providers=[_provider_out(p) for p in PROVIDERS], notice=BYOK_NOTICE)


@router.post("/llm/models", response_model=ModelsResponse, responses={
    400: {"model": ErrorBody}, 422: {"model": ErrorBody}, 502: {"model": ErrorBody}})
def llm_models(body: ModelsRequest,
               transport: Annotated[httpx.BaseTransport | None, Depends(get_byok_transport)]
               ) -> ModelsResponse:
    """Check a user's key against the provider's model list (no tokens used) and return the
    models that can produce the JSON answers /ask needs. The key is not stored."""
    if get_settings().llm_byok == "off":
        raise ApiError(422, "byok_disabled", "This server does not accept user API keys.")
    try:
        models = list_models(body.provider, body.api_key.get_secret_value(), transport=transport)
    except ByokError as e:
        raise ApiError(e.status, e.code, str(e)) from e
    return ModelsResponse(provider=_provider_out(body.provider),
                          models=[ModelOut(**m) for m in models])


def _no_llm(_: object) -> LLMResponse:
    raise NotConfiguredError("No language model is connected", "none")


@router.post("/ask", response_model=AskResponse, responses={
    422: {"model": ErrorBody}, 503: {"model": ErrorBody}})
def ask(body: AskRequest, db: DB, store: Store,
        embedder: Annotated[Embedder, Depends(get_embedder)],
        generate: Annotated[Generate, Depends(get_generator)],
        transport: Annotated[httpx.BaseTransport | None, Depends(get_byok_transport)],
        ) -> AskResponse:
    """Answer a question from retrieved regulation text and stewards' decisions.

    Every citation is validated against retrieved evidence spans before it is returned. If
    the model's answer fails validation twice, or the model is unavailable, the response
    falls back to `evidence_only`. The question is sent to the configured LLM provider
    (Gemini's free tier may use prompts to improve Google's products): do not enter
    personal data.
    """
    f = body.filters or AskFilters()
    settings = get_settings()
    vector: list[float] | None = None
    context_vector: list[float] | None = None
    if body.query_embedding is not None:
        try:
            vector = check_query_vector(body.query_embedding.model, body.query_embedding.vector,
                                        settings, embedder_dim=_known_dim(embedder))
            if body.context_embedding is not None:
                context_vector = check_query_vector(
                    body.context_embedding.model, body.context_embedding.vector, settings,
                    embedder_dim=_known_dim(embedder))
        except QueryVectorError as e:
            raise ApiError(422, e.code, str(e)) from e
    elif settings.query_embedding == "client":
        raise ApiError(422, "embedding_required",
                       "query_embedding is required: this server does not embed questions. "
                       "Wait for the in-browser model to finish loading and try again.")
    user_gen: UserGenerator | None = None
    if body.llm is not None:
        if settings.llm_byok == "off":
            raise ApiError(422, "byok_disabled", "This server does not accept user API keys.")
        key = body.llm.api_key.get_secret_value()
        try:
            provider = build_user_provider(body.llm.provider, body.llm.model, key,
                                           settings.llm_timeout, transport)
        except ByokError as e:
            raise ApiError(e.status, e.code, str(e)) from e
        # usage rows go to the request's own database, in a separate session
        user_gen = UserGenerator(provider, key,
                                 sessionmaker(bind=db.get_bind(), expire_on_commit=False))
        generate = user_gen
    elif settings.llm_byok == "required":
        generate = _no_llm  # never the server's own keys
    inp = AskInput(question=body.question.strip(), as_of=body.as_of, season=f.season,
                   event_id=f.event_id, driver_id=f.driver_id,
                   kinds=[str(k) for k in f.kinds] if f.kinds else None,
                   include_synthetic=f.include_synthetic, query_vector=vector,
                   history=[h.strip() for h in body.history if h.strip()],
                   context_vector=context_vector)
    try:
        res = AskService(db, embedder, store, generate, min_score=settings.dense_min_score,
                         lexical=settings.retrieval_mode == "hybrid").ask(
            inp, trace_id=request_id_var.get())
    finally:
        if user_gen is not None:
            user_gen.close()
    scope = res.scope
    return AskResponse(
        mode=res.mode,  # type: ignore[arg-type]
        answer=AnswerOut(claims=[ClaimOut(**c) for c in res.claims],
                         missing_information=res.missing_information)
        if res.mode != "evidence_only" else None,
        citations=[_citation(e) for e in res.cited],
        coverage=AskCoverage(
            index_version=res.index_version, evidence_considered=len(res.evidence),
            season=scope.season if scope else None,
            event=scope.event_name if scope else None,
            driver=scope.driver_name if scope else None,
            article_references=scope.article_paths if scope else [],
            as_of=body.as_of, synthetic_included=f.include_synthetic,
            follow_up=res.follow_up),
        warnings=res.warnings, notice=NOTICE,
        model=ModelInfo(provider=res.provider, model=res.model, attempts=res.attempts)
        if res.provider and res.model else None,
        latency_ms=res.latency_ms, trace_id=request_id_var.get())
