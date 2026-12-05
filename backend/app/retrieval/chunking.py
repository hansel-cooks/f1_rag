"""Chunking (spec §06): regulations by article/sub-article, decisions by fact/outcome/reason.

Every chunk is built from evidence spans, so each one can be cited back to a page and
character range of the original PDF. ``text`` is the source wording; ``embed_text`` adds
parent context (rule family, article heading; event, session, cars) to help search.

Long sections are split at line boundaries into parts of at most ``MAX_TOKENS`` estimated
tokens with ``OVERLAP_TOKENS`` of overlap (spec: 400-700 tokens, 60-token overlap). The token
count is an estimate (words and punctuation); it is used only to size chunks.

Embedding text deliberately leaves out the issue number: identical article wording in
different issues gets the same content hash and is embedded once. The issue is carried in
the chunk's metadata and used for filtering.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db.models import (
    Article,
    Document,
    EvidenceSpan,
    Incident,
    IncidentArticleLink,
    Participant,
    RegulationIssue,
)

CHUNKER_VERSION = "chunk-v1"  # bump whenever chunk text, splitting or metadata changes
MAX_TOKENS = 700
OVERLAP_TOKENS = 60

FAMILY_TITLES = {
    "F1SR": "FIA Formula 1 Sporting Regulations",
    "ISC:AppL": "FIA International Sporting Code, Appendix L, Chapter IV "
                "(code of driving conduct on circuits)",
}
_TOKEN = re.compile(r"\w+|[^\w\s]")


def estimate_tokens(text: str) -> int:
    return len(_TOKEN.findall(text))


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class Line:
    text: str
    span_id: int | None


@dataclass
class ChunkDraft:
    kind: str  # article | decision_fact | decision_outcome | decision_reason
    part: int
    text: str
    embed_text: str
    span_ids: list[int]
    document_id: int
    season: int | None
    is_synthetic: bool
    article_id: int | None = None
    incident_id: int | None = None
    decision_id: int | None = None
    metadata: dict[str, object] = field(default_factory=dict)

    @property
    def content_hash(self) -> str:
        return content_hash(self.embed_text)

    @property
    def source_key(self) -> tuple[str, int | None, int | None, int | None, int]:
        return (self.kind, self.article_id, self.incident_id, self.decision_id, self.part)


def lines_from_spans(spans: list[EvidenceSpan]) -> list[Line]:
    out: list[Line] = []
    for sp in spans:
        for raw in sp.excerpt.split("\n"):
            if raw.strip():
                out.append(Line(raw.strip(), sp.id))
    return out


def _split_long_line(line: Line, limit: int) -> list[Line]:
    words = line.text.split()
    out: list[Line] = []
    cur: list[str] = []
    for w in words:
        if cur and estimate_tokens(" ".join([*cur, w])) > limit:
            out.append(Line(" ".join(cur), line.span_id))
            cur = []
        cur.append(w)
    if cur:
        out.append(Line(" ".join(cur), line.span_id))
    return out


def pack(lines: list[Line], budget: int = MAX_TOKENS,
         overlap: int = OVERLAP_TOKENS) -> list[list[Line]]:
    """Group lines into parts of at most ``budget`` tokens, repeating ~``overlap`` tokens."""
    flat: list[Line] = []
    for ln in lines:
        flat.extend(_split_long_line(ln, budget) if estimate_tokens(ln.text) > budget else [ln])
    if sum(estimate_tokens(ln.text) for ln in flat) <= budget:
        return [flat] if flat else []
    parts: list[list[Line]] = []
    cur: list[Line] = []
    size = 0
    for ln in flat:
        t = estimate_tokens(ln.text)
        if cur and size + t > budget:
            parts.append(cur)
            carry: list[Line] = []
            carried = 0
            for prev in reversed(cur):
                pt = estimate_tokens(prev.text)
                if carried + pt > overlap:
                    break
                carry.insert(0, prev)
                carried += pt
            cur, size = carry, carried
        cur.append(ln)
        size += t
    if cur:
        parts.append(cur)
    return parts


def _span_ids(lines: list[Line]) -> list[int]:
    ids: list[int] = []
    for ln in lines:
        if ln.span_id is not None and ln.span_id not in ids:
            ids.append(ln.span_id)
    return ids


def _drafts(kind: str, lines: list[Line], context: str, base: dict[str, object],
            **ids: object) -> list[ChunkDraft]:
    budget = MAX_TOKENS - estimate_tokens(context)
    parts = pack(lines, budget=max(budget, 200))
    out = []
    for i, part in enumerate(parts):
        text = "\n".join(ln.text for ln in part)
        out.append(ChunkDraft(kind=kind, part=i, text=text, embed_text=f"{context}\n{text}",
                              span_ids=_span_ids(part), metadata=dict(base), **ids))  # type: ignore[arg-type]
    return out


# -- regulations ---------------------------------------------------------------------------

def _parent_path(path: str) -> str | None:
    if path.endswith(")") and "(" in path:
        return path[: path.rindex("(")]
    head, _, tail = path.partition(":")
    if "." in tail:
        return f"{head}:{tail[: tail.rindex('.')]}"
    return None


def _article_label(issue: RegulationIssue, art: Article, parent: Article | None) -> str:
    num = art.article_path.split(":", 1)[1]
    if issue.family == "ISC:AppL":
        num = num.removeprefix("AppL.IV.")
    heading = art.heading or (parent.heading if parent else None)
    return f"Article {num}" + (f" ({heading})" if heading else "")


def article_chunks(db: Session) -> list[ChunkDraft]:
    drafts: list[ChunkDraft] = []
    issues = db.scalars(select(RegulationIssue).join(
        Document, RegulationIssue.document_id == Document.id).where(Document.status == "parsed"))
    for issue in issues:
        doc = db.get(Document, issue.document_id)
        assert doc is not None
        articles = list(db.scalars(select(Article).where(Article.issue_id == issue.id)))
        by_path = {a.article_path: a for a in articles}
        parents = {p for a in articles if (p := _parent_path(a.article_path))}
        spans: dict[int, list[EvidenceSpan]] = {}
        for sp in db.scalars(select(EvidenceSpan).where(
                EvidenceSpan.document_id == doc.id, EvidenceSpan.record_type == "article")
                .order_by(EvidenceSpan.page, EvidenceSpan.start_offset)):
            assert sp.record_id is not None
            spans.setdefault(sp.record_id, []).append(sp)
        for art in articles:
            lines = lines_from_spans(spans.get(art.id, []))
            if art.article_path in parents and len(lines) <= 1:
                continue  # a heading with no text of its own; its sub-articles carry the text
            parent_path = _parent_path(art.article_path)
            parent = by_path.get(parent_path) if parent_path else None
            context = f"{FAMILY_TITLES.get(issue.family, issue.family)}, {issue.season}. " \
                      f"{_article_label(issue, art, parent)}."
            base: dict[str, object] = {
                "family": issue.family, "issue": issue.issue, "issue_id": issue.id,
                "article_path": art.article_path,
                "effective_date_status": issue.effective_date_status,
                "available_at": issue.published_at.isoformat() if issue.published_at else None,
            }
            drafts.extend(_drafts("article", lines, context, base, document_id=doc.id,
                                  season=issue.season, is_synthetic=doc.is_synthetic,
                                  article_id=art.id))
    return drafts


# -- decisions -----------------------------------------------------------------------------

def _cars(participants: list[Participant]) -> str:
    out = []
    for p in sorted(participants, key=lambda p: (p.role != "subject", p.car_number or 0)):
        name = p.driver.full_name if p.driver else None
        out.append(f"car {p.car_number}" + (f" {name}" if name else ""))
    return ", ".join(out)


def decision_chunks(db: Session) -> list[ChunkDraft]:
    drafts: list[ChunkDraft] = []
    q = (select(Incident).join(Document, Incident.source_document_id == Document.id)
         .where(Document.status == "parsed")
         .options(selectinload(Incident.participants).selectinload(Participant.driver),
                  selectinload(Incident.decisions), selectinload(Incident.event),
                  selectinload(Incident.source_document)))
    for inc in db.scalars(q):
        doc = inc.source_document
        active = [d for d in inc.decisions if d.status == "active"]
        if not active:
            continue
        spans = list(db.scalars(select(EvidenceSpan).where(EvidenceSpan.document_id == doc.id)
                                .order_by(EvidenceSpan.page, EvidenceSpan.start_offset)))
        ev = inc.event
        context = (f"FIA stewards' decision, {ev.name} {ev.season}, {inc.session or 'session not stated'}"
                   f". Category: {inc.category.replace('_', ' ')}. Cars: {_cars(inc.participants)}.")
        base: dict[str, object] = {
            "event_id": ev.id, "event_name": ev.name, "session": inc.session,
            "category": inc.category, "review_status": inc.review_status,
            "driver_ids": sorted({p.driver_id for p in inc.participants if p.driver_id}),
            "document_no": doc.document_no,
            "available_at": doc.published_at.isoformat() if doc.published_at else None,
        }
        common = {"document_id": doc.id, "season": ev.season, "is_synthetic": inc.is_synthetic,
                  "incident_id": inc.id}

        fact = [s for s in spans if s.record_type == "incident" and s.record_id == inc.id
                and s.field == "fact_summary"]
        fact_lines = lines_from_spans(fact) or [Line(inc.fact_summary, None)]
        drafts.extend(_drafts("decision_fact", fact_lines, context,
                              {**base, "fact_source": "pdf" if fact else "listing_title"},
                              **common))
        for dec in active:
            d_spans = [s for s in spans if s.record_type == "decision" and s.record_id == dec.id]
            links = list(db.scalars(select(IncidentArticleLink.article_path).where(
                IncidentArticleLink.decision_id == dec.id)))
            meta = {**base, "outcome": dec.outcome,
                    "infringement_status": dec.infringement_status,
                    "article_paths": [p for p in links if p],
                    "decided_at": dec.decision_at.isoformat() if dec.decision_at else None}
            outcome_lines = lines_from_spans(
                [s for s in d_spans if s.field in ("infringement_text", "decision_text")])
            if outcome_lines:
                drafts.extend(_drafts("decision_outcome", outcome_lines,
                                      f"{context} Outcome: {dec.outcome.replace('_', ' ')}.",
                                      meta, decision_id=dec.id, **common))
            reason_lines = lines_from_spans([s for s in d_spans if s.field == "reasoning"])
            if reason_lines:
                drafts.extend(_drafts("decision_reason", reason_lines, context, meta,
                                      decision_id=dec.id, **common))
    return drafts


def build_chunks(db: Session) -> list[ChunkDraft]:
    return article_chunks(db) + decision_chunks(db)

