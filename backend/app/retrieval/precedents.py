"""Precedents: past incidents whose facts resemble a given incident's facts.

The facts of each decision are embedded on their own (chunk kind ``decision_fact``, apart
from the outcome and reasons), so comparing fact vectors finds similar situations without
looking at how they were judged; the outcomes are then shown side by side. The ranking is
explainable: fact similarity (cosine of the fact vectors) plus small bonuses for the same
incident category and for citing the same article. Every component is returned.

Only active records are compared: incidents not rejected in review, from parsed (not
superseded) documents, and real records unless the incident itself is synthetic.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db.models import Chunk, Decision, Document, Incident, Participant
from app.retrieval.vectorstore import SearchFilter, VectorStore

SAME_CATEGORY_BONUS = 0.05
SHARED_ARTICLE_BONUS = 0.05
MAX_K = 10
# Fact chunks fetched per wanted precedent: several chunks can belong to one incident.
_OVERFETCH = 4


@dataclass
class Precedent:
    incident: Incident
    score: float
    fact_similarity: float
    same_category: bool
    same_event: bool
    shared_articles: list[str] = field(default_factory=list)


def articles_of(inc: Incident) -> set[str]:
    """Normalised article paths cited by the incident's active decisions."""
    return {a.article_path for d in active_decisions(inc) for a in d.article_links if a.article_path}


def active_decisions(inc: Incident) -> list[Decision]:
    return [d for d in inc.decisions if d.status == "active"] or list(inc.decisions)


def _load(db: Session, ids: list[int]) -> dict[int, Incident]:
    rows = db.scalars(
        select(Incident)
        .join(Document, Incident.source_document_id == Document.id)
        .where(Incident.id.in_(ids), Incident.review_status != "rejected", Document.status == "parsed")
        .options(
            selectinload(Incident.decisions).selectinload(Decision.article_links),
            selectinload(Incident.decisions).selectinload(Decision.penalties),
            selectinload(Incident.participants).selectinload(Participant.driver),
            selectinload(Incident.source_document),
            selectinload(Incident.event),
        )
    ).all()
    return {i.id: i for i in rows}


def similar_incidents(db: Session, store: VectorStore, incident_id: int,
                      k: int = 5) -> list[Precedent] | None:
    """Up to ``k`` precedents for ``incident_id``, best first; None if the incident is unknown."""
    k = max(1, min(k, MAX_K))
    target = _load(db, [incident_id]).get(incident_id)
    if target is None:
        return None if db.get(Incident, incident_id) is None else []
    fact_ids = list(db.scalars(select(Chunk.id).where(Chunk.incident_id == incident_id,
                                                      Chunk.kind == "decision_fact")))
    vecs = store.vectors(fact_ids)
    if not vecs:
        return []
    q = np.mean(np.asarray(list(vecs.values()), dtype=np.float32), axis=0)
    q = q / (float(np.linalg.norm(q)) or 1.0)

    flt = SearchFilter(kinds=["decision_fact"], include_synthetic=target.is_synthetic)
    hits = store.search(q.tolist(), limit=(k + 1) * _OVERFETCH, flt=flt)
    rows = db.execute(select(Chunk.id, Chunk.incident_id).where(Chunk.id.in_([h.id for h in hits])))
    owner: dict[int, int | None] = {cid: inc for cid, inc in rows}
    best: dict[int, float] = {}
    for h in hits:
        inc_id = owner.get(h.id)
        if inc_id is None or inc_id == incident_id:
            continue
        best[inc_id] = max(best.get(inc_id, -1.0), h.score)

    found = _load(db, list(best))
    mine = articles_of(target)
    out = []
    for inc_id, sim in best.items():
        inc = found.get(inc_id)
        if inc is None or inc.is_synthetic != target.is_synthetic:
            continue
        same = inc.category == target.category
        shared = sorted(mine & articles_of(inc))
        score = sim + (SAME_CATEGORY_BONUS if same else 0.0) + (SHARED_ARTICLE_BONUS if shared else 0.0)
        out.append(Precedent(inc, round(score, 4), round(sim, 4), same,
                             inc.event_id == target.event_id, shared))
    out.sort(key=lambda p: (-p.score, p.incident.id))
    return out[:k]
