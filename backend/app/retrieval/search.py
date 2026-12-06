"""Dense retrieval with exact-article priority (spec §06).

A query that names an article ("Article 33.3", "Appendix L Chapter IV Article 2 d)") gets
that article's chunks first, ahead of fuzzy matches. Everything else comes from the vector
store under the same filters. Hits are hydrated from the database: text, evidence spans
(page, offsets), the original document URL with a page fragment, and the rule issue with its
effective-date status, so later stages can cite them and flag uncertainty.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Article, Chunk, Document, EvidenceSpan, Incident, RegulationIssue
from app.ingestion.parser import parse_article_refs
from app.retrieval.embeddings import Embedder
from app.retrieval.vectorstore import SearchFilter, VectorStore, matches

_BARE_ARTICLE = re.compile(r"\b(?:Article|Art\.?)\s*(\d+(?:\.\d+)+)\b", re.I)
ARTICLE_KINDS = ("article",)
DECISION_KINDS = ("decision_fact", "decision_outcome", "decision_reason")


@dataclass
class SpanRef:
    span_id: int
    page: int
    start_offset: int
    end_offset: int
    section: str = ""


@dataclass
class Hit:
    chunk_id: int
    score: float
    match: str  # exact_article | dense
    kind: str
    text: str
    document_id: int
    url: str
    title: str | None
    spans: list[SpanRef]
    is_synthetic: bool
    article_id: int | None = None
    article_path: str | None = None
    family: str | None = None
    issue: str | None = None
    issue_id: int | None = None
    issue_published_at: str | None = None
    effective_date_status: str | None = None
    incident_id: int | None = None
    decision_id: int | None = None
    event_name: str | None = None
    session: str | None = None
    content_hash: str = ""
    same_text_issues: list[str] = field(default_factory=list)  # other issues, identical wording
    extra: dict[str, object] = field(default_factory=dict)

    @property
    def pages(self) -> list[int]:
        return sorted({s.page for s in self.spans})

    @property
    def page_url(self) -> str:
        return f"{self.url}#page={self.pages[0]}" if self.pages else self.url


def query_article_paths(query: str) -> list[str]:
    """Article paths named in a query. A bare "Article 33.3" is read as the F1SR."""
    paths = [r.article_path for r in parse_article_refs(query) if r.article_path]
    if not paths:
        paths = [f"F1SR:{m.group(1)}" for m in _BARE_ARTICLE.finditer(query)]
    return list(dict.fromkeys(paths))


class DenseRetriever:
    def __init__(self, db: Session, embedder: Embedder | None, store: VectorStore) -> None:
        self.db = db
        self.embedder = embedder
        self.store = store

    def search(self, query: str, k: int = 8, flt: SearchFilter | None = None,
               candidates: int = 30, vector: list[float] | None = None) -> list[Hit]:
        """``vector``: a query embedding computed elsewhere (the browser); otherwise the
        server-side embedder embeds ``query``. Exact article matching always uses the text."""
        flt = flt or SearchFilter()
        ranked: list[tuple[int, float, str]] = [(cid, 1.0, "exact_article")
                                                for cid in self._exact(query, flt)]
        if vector is None:
            if self.embedder is None:
                raise ValueError("no query vector and no server-side embedder")
            vector = self.embedder.embed_query(query)
        for p in self.store.search(vector, candidates, flt):
            ranked.append((p.id, p.score, "dense"))
        seen: set[int] = set()
        unique = []
        for cid, score, how in ranked:
            if cid not in seen:
                seen.add(cid)
                unique.append((cid, score, how))
        return collapse_issues(self.hydrate(unique))[:k]

    def _exact(self, query: str, flt: SearchFilter) -> list[int]:
        if flt.kinds and "article" not in flt.kinds:
            return []
        paths = query_article_paths(query)
        if not paths:
            return []
        rows = self.db.execute(
            select(Chunk, Article, RegulationIssue)
            .join(Article, Chunk.article_id == Article.id)
            .join(RegulationIssue, Article.issue_id == RegulationIssue.id)
            .where(Article.article_path.in_(paths))).all()
        out: list[tuple[int, float, int, int]] = []
        for chunk, art, issue in rows:
            pub = issue.published_at
            ts = (pub if pub.tzinfo else pub.replace(tzinfo=UTC)).timestamp() if pub else None
            payload: dict[str, object] = {
                "kind": chunk.kind, "season": chunk.season, "is_synthetic": chunk.is_synthetic,
                "family": issue.family, "issue_id": issue.id, "available_ts": ts}
            sub = SearchFilter(kinds=flt.kinds, season=flt.season, families=flt.families,
                               issue_ids=flt.issue_ids, include_synthetic=flt.include_synthetic,
                               available_before=flt.available_before)
            if matches(payload, sub):
                # requested article order, then newest issue, then part
                out.append((chunk.id, -(ts or 0.0), paths.index(art.article_path), chunk.part))
        out.sort(key=lambda t: (t[2], t[1], t[3]))
        return [t[0] for t in out]

    def hydrate(self, ranked: list[tuple[int, float, str]]) -> list[Hit]:
        if not ranked:
            return []
        chunks = {c.id: c for c in self.db.scalars(
            select(Chunk).where(Chunk.id.in_([r[0] for r in ranked])))}
        span_ids = {s for c in chunks.values() for s in c.span_ids}
        spans = {s.id: s for s in self.db.scalars(
            select(EvidenceSpan).where(EvidenceSpan.id.in_(span_ids)))} if span_ids else {}
        hits = []
        for cid, score, how in ranked:
            c = chunks.get(cid)
            if c is None:  # store ahead of the database; skip rather than invent
                continue
            doc = self.db.get(Document, c.document_id)
            assert doc is not None
            refs = [SpanRef(s.id, s.page, s.start_offset, s.end_offset, s.section)
                    for sid in c.span_ids if (s := spans.get(sid))]
            hit = Hit(chunk_id=c.id, score=round(score, 4), match=how, kind=c.kind, text=c.text,
                      content_hash=c.content_hash,
                      document_id=doc.id, url=doc.source_url, title=doc.title, spans=refs,
                      is_synthetic=c.is_synthetic, incident_id=c.incident_id,
                      decision_id=c.decision_id)
            if c.article_id:
                art = self.db.get(Article, c.article_id)
                issue = self.db.get(RegulationIssue, art.issue_id) if art else None
                if art and issue:
                    hit.article_id = art.id
                    hit.article_path, hit.family = art.article_path, issue.family
                    hit.issue, hit.issue_id = issue.issue, issue.id
                    hit.issue_published_at = (issue.published_at.date().isoformat()
                                              if issue.published_at else None)
                    hit.effective_date_status = issue.effective_date_status
            if c.incident_id:
                inc = self.db.get(Incident, c.incident_id)
                if inc:
                    hit.event_name, hit.session = inc.event.name, inc.session
                    cars = ", ".join(
                        f"car {p.car_number}" + (f" {p.driver.full_name}" if p.driver else "")
                        for p in sorted(inc.participants,
                                        key=lambda p: (p.role != "subject", p.car_number or 0)))
                    hit.extra = {"category": inc.category, "review_status": inc.review_status,
                                 "cars": cars}
            hits.append(hit)
        return hits


def collapse_issues(hits: list[Hit]) -> list[Hit]:
    """Merge article hits whose wording is identical across issues of the same family.

    The newest issue among them is kept (all issues present already passed the as-of
    filter) at the position of the best-ranked one; the others are listed in
    ``same_text_issues``. Wording that differs between issues stays as separate hits.
    """
    groups: dict[tuple[str | None, str], list[Hit]] = {}
    order: list[tuple[str | None, str] | int] = []
    for i, h in enumerate(hits):
        if h.kind != "article" or not h.content_hash:
            order.append(i)
            continue
        key = (h.family, h.content_hash)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(h)
    out: list[Hit] = []
    for item in order:
        if isinstance(item, int):
            out.append(hits[item])
            continue
        group = groups[item]
        keep = max(group, key=lambda h: (h.issue_published_at or "", h.issue_id or 0))
        keep.score = max(h.score for h in group)
        keep.match = "exact_article" if any(h.match == "exact_article" for h in group) else keep.match
        keep.same_text_issues = sorted(h.issue for h in group if h is not keep and h.issue)
        out.append(keep)
    return out
