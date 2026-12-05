"""Validation of parsed decisions before persistence.

A record either passes (errors empty) or is quarantined. Warnings do not block persistence
but put the record in the `needs_review` queue instead of `pending`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.ingestion.classify import classify_category
from app.ingestion.manifest import ManifestEntry
from app.ingestion.parser import ParsedDecision

Outcome = Literal["penalty", "reprimand", "warning", "no_further_action", "other"]
InfringementStatus = Literal["confirmed", "alleged", "not_established", "unknown"]
PenaltyUnit = Literal["seconds", "grid_positions", "points", "EUR"]
KNOWN_SESSIONS = {
    "practice 1", "practice 2", "practice 3", "sprint qualifying", "sprint", "qualifying",
    "race", "sprint shootout",
}


class PenaltyRecord(BaseModel):
    penalty_type: str
    value: float | None = Field(default=None, ge=0)
    unit: PenaltyUnit | None = None
    raw_text: str
    recipient: Literal["driver", "competitor"] = "driver"


class DecisionRecord(BaseModel):
    season: int = Field(ge=1950, le=2100)
    event_name: str = Field(min_length=3)
    document_no: int = Field(gt=0)
    drivers: list[tuple[int, str]] = Field(min_length=1)
    competitor: str | None
    session: str | None = None  # absent from some decisions; kept NULL, sent to review
    incident_time: str | None = None
    fact: str = Field(min_length=5)
    infringement: str | None
    decision_text: str = Field(min_length=3)
    reason: str | None
    outcome: Outcome
    infringement_status: InfringementStatus
    category: str
    penalties: list[PenaltyRecord]

    @field_validator("drivers")
    @classmethod
    def _car_numbers(cls, v: list[tuple[int, str]]) -> list[tuple[int, str]]:
        for num, name in v:
            if not 0 < num < 100:
                raise ValueError(f"car number out of range: {num}")
            if len(name) < 3:
                raise ValueError(f"driver name too short: {name!r}")
        return v

    @field_validator("incident_time")
    @classmethod
    def _hhmm(cls, v: str | None) -> str | None:
        if v is not None and not re.fullmatch(r"\d{1,2}:\d{2}", v):
            raise ValueError(f"incident time not HH:MM: {v!r}")
        return v


@dataclass
class ValidationResult:
    record: DecisionRecord | None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.record is not None and not self.errors


def _norm_event(s: str) -> str:
    s = re.sub(r"^\d{4}\s+", "", s.strip())
    s = s.replace("ã", "a").replace("Ã", "A")
    return re.sub(r"[^a-z]", "", s.lower())


def validate_decision(parsed: ParsedDecision, entry: ManifestEntry) -> ValidationResult:
    errors: list[str] = []
    warnings = list(parsed.warnings)

    title = parsed.event_title.value if parsed.event_title else ""
    m = re.match(r"(\d{4})\s+", title)
    season = int(m.group(1)) if m else None
    if season is None:
        errors.append("event title without season year")
    elif entry.season is not None and season != entry.season:
        errors.append(f"season mismatch: document {season} vs listing {entry.season}")

    if entry.event_name and title and _norm_event(entry.event_name) != _norm_event(title):
        errors.append(f"event mismatch: document {title!r} vs listing {entry.event_name!r}")

    doc_no = int(parsed.document_no.value) if parsed.document_no else None
    if doc_no is not None and entry.document_no is not None and doc_no != entry.document_no:
        errors.append(f"document number mismatch: PDF {doc_no} vs listing {entry.document_no}")

    if parsed.decision_date and parsed.event_start and parsed.event_end and not (
        parsed.event_start - timedelta(days=3)
        <= parsed.decision_date
        <= parsed.event_end + timedelta(days=14)
    ):
        warnings.append(f"decision date {parsed.decision_date} far from event dates")
    if parsed.decision_date is None:
        warnings.append("decision date not found")

    session = (parsed.text("Session") or "").strip()
    if not session:
        warnings.append("Session field absent in PDF; session left empty")
    elif session.lower() not in KNOWN_SESSIONS:
        warnings.append(f"unrecognised session label: {session!r}")

    competitor = parsed.text("Competitor")
    if len(parsed.drivers) > 1:
        warnings.append("document names more than one driver; check participant grouping")

    fact = parsed.text("Fact") or ""
    if not fact and entry.title:
        # Some decisions omit the Fact line. Fall back to the subject printed in the FIA
        # listing title (official text, not invented) and send the record to review.
        subject = re.sub(r"^\s*Doc(?:ument)?\s*\d+\s*-\s*(?:Decision|Infringement|Offence)\s*-\s*",
                         "", entry.title, flags=re.I).strip()
        if len(subject) >= 5:
            fact = subject
            warnings.append("Fact field absent in PDF; fact_summary taken from FIA listing title")
    category = classify_category(fact, parsed.text("Infringement"), entry.title)

    try:
        record = DecisionRecord(
            season=season or 0,
            event_name=entry.event_name or re.sub(r"^\d{4}\s+", "", title).title(),
            document_no=doc_no or 0,
            drivers=parsed.drivers,
            competitor=re.sub(r"\s+", " ", competitor).strip() if competitor else None,
            session=session or None,
            incident_time=(parsed.text("Time") or "").strip() or None,
            fact=fact,
            infringement=parsed.text("Infringement"),
            decision_text=parsed.text("Decision") or "",
            reason=parsed.text("Reason"),
            outcome=parsed.outcome or "other",
            infringement_status=parsed.infringement_status or "unknown",
            category=category,
            penalties=[PenaltyRecord(**p.__dict__) for p in parsed.penalties],
        )
    except ValidationError as e:
        errors.extend(f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}"
                      for err in e.errors())
        record = None

    return ValidationResult(record=record if not errors else None, errors=errors,
                            warnings=warnings)
