"""Idempotent persistence of fetched documents and parsed decisions.

Identity rules:
- A document is (source_url, sha256). Same URL + same hash + same parser version: no-op.
- Same URL + same hash + newer parser version: derived records are rebuilt in place.
- Same URL + different hash: a new document row supersedes the old one; the old one's
  decisions are marked superseded and stay for audit, excluded from active results.
- Events, drivers and teams are keyed by stable slugs; aliases are recorded per season.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db.models import (
    Chunk,
    Decision,
    Document,
    Driver,
    DriverAlias,
    Event,
    EvidenceSpan,
    Incident,
    IncidentArticleLink,
    Participant,
    Penalty,
    Team,
    TeamAlias,
)
from app.ingestion.manifest import ManifestEntry
from app.ingestion.parser import PARSER_VERSION, Field, ParsedDecision
from app.ingestion.validate import ValidationResult


def slugify(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def store_raw(raw_dir: Path, entry: ManifestEntry, content: bytes, sha: str) -> Path:
    """Raw PDFs live under DATA_DIR/raw (git-ignored), addressed by content hash."""
    sub = "synthetic" if entry.is_synthetic else f"{entry.adapter}/{entry.season or 'unknown'}"
    path = raw_dir / sub / f"{sha}.pdf"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return path


def upsert_event(db: Session, season: int, name: str, start=None, end=None,
                 is_synthetic: bool = False) -> Event:
    eid = f"{season}-{slugify(name)}"
    ev = db.get(Event, eid)
    if ev is None:
        ev = Event(id=eid, season=season, name=name, start_date=start, end_date=end,
                   is_synthetic=is_synthetic)
        db.add(ev)
    else:
        ev.start_date = ev.start_date or start
        ev.end_date = ev.end_date or end
    return ev


def upsert_driver(db: Session, name: str, season: int, car_number: int) -> Driver:
    did = slugify(name)
    drv = db.get(Driver, did) or Driver(id=did, full_name=name)
    db.add(drv)
    exists = db.scalar(select(DriverAlias).where(
        DriverAlias.driver_id == did, DriverAlias.season == season,
        DriverAlias.alias == name, DriverAlias.car_number == car_number))
    if exists is None:
        db.add(DriverAlias(driver_id=did, season=season, alias=name, car_number=car_number))
    return drv


def upsert_team(db: Session, name: str, season: int) -> Team:
    tid = slugify(name)
    team = db.get(Team, tid) or Team(id=tid, name=name)
    db.add(team)
    exists = db.scalar(select(TeamAlias).where(
        TeamAlias.team_id == tid, TeamAlias.season == season, TeamAlias.alias == name))
    if exists is None:
        db.add(TeamAlias(team_id=tid, season=season, alias=name))
    return team


def find_document(db: Session, url: str, sha: str) -> Document | None:
    return db.scalar(select(Document).where(Document.source_url == url, Document.sha256 == sha))


def record_document(db: Session, entry: ManifestEntry, sha: str | None, local_path: Path | None,
                    page_count: int | None, status: str, event: Event | None,
                    error: str | None = None) -> Document:
    """Create or update the document row for (url, sha); handle supersession by URL."""
    doc = find_document(db, entry.source_url, sha) if sha else None
    if doc is None and sha is None:
        doc = db.scalar(select(Document).where(Document.source_url == entry.source_url,
                                               Document.sha256.is_(None)))
    if doc is None:
        prev = None
        if sha is not None:
            prev = db.scalar(select(Document).where(
                Document.source_url == entry.source_url, Document.sha256.is_not(None),
                Document.sha256 != sha, Document.status != "superseded"))
        doc = Document(source_url=entry.source_url, sha256=sha, adapter=entry.adapter,
                       type=entry.doc_type, status=status)
        if prev is not None:
            prev.status = "superseded"
            doc.supersedes_id = prev.id
            for dec in db.scalars(select(Decision).where(Decision.document_id == prev.id)):
                dec.status = "superseded"
        db.add(doc)
    doc.source_page = entry.source_page
    doc.title = entry.title
    doc.type = entry.doc_type
    doc.season = entry.season
    doc.event_id = event.id if event else None
    doc.document_no = entry.document_no
    # Stored in UTC so SQLite (which drops offsets) and PostgreSQL hold the same instant.
    doc.published_at = entry.published_at.astimezone(UTC) if entry.published_at else None
    fetched = entry.fetched_at or datetime.now(UTC)
    doc.fetched_at = fetched.astimezone(UTC) if fetched.tzinfo else fetched
    doc.status = status
    doc.local_path = str(local_path) if local_path else None
    doc.page_count = page_count
    doc.is_synthetic = entry.is_synthetic
    doc.error = error
    db.flush()
    return doc


def clear_derived(db: Session, doc: Document) -> None:
    """Remove records derived from a document before re-parsing it."""
    db.execute(delete(Chunk).where(Chunk.document_id == doc.id))
    db.execute(delete(EvidenceSpan).where(EvidenceSpan.document_id == doc.id))
    for inc in db.scalars(select(Incident).where(Incident.source_document_id == doc.id)):
        db.delete(inc)
    db.flush()


def _spans(db: Session, doc: Document, f: Field | None, section: str, record_type: str,
           record_id: int, field_name: str) -> None:
    if f is None:
        return
    for s in f.spans:
        db.add(EvidenceSpan(document_id=doc.id, page=s.page, section=section,
                            start_offset=s.start, end_offset=s.end, excerpt=s.excerpt,
                            record_type=record_type, record_id=record_id, field=field_name))


def persist_decision(db: Session, doc: Document, event: Event, parsed: ParsedDecision,
                     result: ValidationResult) -> Incident:
    rec = result.record
    assert rec is not None
    review = "needs_review" if result.warnings else "pending"
    inc = Incident(
        event_id=event.id, session=rec.session, occurred_time_local=rec.incident_time,
        lap=parsed.lap, corner=parsed.corner, category=rec.category, fact_summary=rec.fact,
        source_document_id=doc.id, ordinal=0, review_status=review,
        review_note="; ".join(result.warnings) or None, is_synthetic=doc.is_synthetic,
    )
    db.add(inc)
    db.flush()

    team = upsert_team(db, rec.competitor, rec.season) if rec.competitor else None
    subjects: list[Participant] = []
    for num, name in rec.drivers:
        drv = upsert_driver(db, name, rec.season, num)
        p = Participant(incident_id=inc.id, driver_id=drv.id, team_id=team.id if team else None,
                        car_number=num, role="subject", driver_source="stated")
        db.add(p)
        subjects.append(p)
    for num in parsed.other_cars:
        db.add(Participant(incident_id=inc.id, car_number=num, role="other_party"))
    db.flush()

    dec = Decision(
        incident_id=inc.id, participant_id=subjects[0].id if len(subjects) == 1 else None,
        document_id=doc.id, outcome=rec.outcome, infringement_status=rec.infringement_status,
        infringement_text=rec.infringement, decision_text=rec.decision_text,
        reasoning=rec.reason, decision_at=parsed.decision_at, status="active",
    )
    primary = next((p for p in rec.penalties if p.penalty_type not in ("reprimand", "warning")),
                   rec.penalties[0] if rec.penalties else None)
    if primary:
        dec.penalty_type, dec.penalty_value, dec.penalty_unit = (
            primary.penalty_type, primary.value, primary.unit)
    db.add(dec)
    db.flush()
    for pen in rec.penalties:
        db.add(Penalty(decision_id=dec.id, penalty_type=pen.penalty_type, value=pen.value,
                       unit=pen.unit, raw_text=pen.raw_text, recipient=pen.recipient))
    for ref in parsed.article_refs:
        db.add(IncidentArticleLink(decision_id=dec.id, reference_type=ref.reference_type,
                                   reference_text=ref.reference_text,
                                   article_path=ref.article_path, resolution_status="unresolved"))

    _spans(db, doc, parsed.fields.get("Fact"), "Fact", "incident", inc.id, "fact_summary")
    _spans(db, doc, parsed.fields.get("Session"), "Session", "incident", inc.id, "session")
    _spans(db, doc, parsed.fields.get("Time"), "Time", "incident", inc.id, "occurred_time_local")
    _spans(db, doc, parsed.fields.get("No / Driver"), "No / Driver", "incident", inc.id,
           "participants")
    _spans(db, doc, parsed.fields.get("Competitor"), "Competitor", "incident", inc.id, "team")
    _spans(db, doc, parsed.fields.get("Infringement"), "Infringement", "decision", dec.id,
           "infringement_text")
    _spans(db, doc, parsed.fields.get("Decision"), "Decision", "decision", dec.id,
           "decision_text")
    _spans(db, doc, parsed.fields.get("Reason"), "Reason", "decision", dec.id, "reasoning")
    _spans(db, doc, parsed.document_no, "Header", "document", doc.id, "document_no")
    db.flush()
    return inc


def resolve_other_parties(db: Session, season: int) -> int:
    """Fill driver_id for other-party car numbers when the season maps them unambiguously."""
    resolved = 0
    q = (select(Participant).join(Incident).join(Event)
         .where(Participant.driver_id.is_(None), Participant.car_number.is_not(None),
                Event.season == season))
    for p in db.scalars(q):
        drivers = set(db.scalars(select(DriverAlias.driver_id).where(
            DriverAlias.season == season, DriverAlias.car_number == p.car_number)))
        if len(drivers) == 1:
            p.driver_id = drivers.pop()
            p.driver_source = "car_number_same_season"
            resolved += 1
    db.flush()
    return resolved


def needs_parse(doc: Document | None) -> bool:
    return doc is None or doc.parser_version != PARSER_VERSION or doc.status not in (
        "parsed", "quarantined")
