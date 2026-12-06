"""Retrieval evaluation on a labelled question set (offline).

Each line of the set is ``{"id", "kind": "article"|"decision", "query", "expected": [...]}``:
article targets are article paths (any issue counts, since identical wording is merged to
the newest issue), decision targets are document ids (any of the decision's chunks counts).
Search runs dense-only under the same kind filter /ask uses, with no season filter.

Metrics per kind and overall: recall@1/@4/@5/@10 (an expected target among the first k
distinct targets) and MRR@10. Query vectors come from the embedder, or from a JSON file of
precomputed vectors (``{"<id>": [floats]}``) so browser-side embeddings can be scored on the
same footing.

``router=True`` runs each question through the /ask question analysis first (app/ask/router):
its season, event and driver filters (event and driver on decisions only, as in /ask) and its
search text (abbreviations spelled out, misspelt names fixed). The server embedder then embeds
the question with abbreviations spelled out, as the browser does.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session

from app.retrieval.search import ARTICLE_KINDS, DECISION_KINDS, DenseRetriever, Hit
from app.retrieval.vectorstore import SearchFilter

KS = (1, 4, 5, 10)


@dataclass
class EvalItem:
    id: str
    kind: str
    query: str
    expected: list[str]
    history: list[str] = field(default_factory=list)  # earlier questions (follow-up sets)


def load_items(path: Path) -> list[EvalItem]:
    items = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            d = json.loads(line)
            if d["kind"] not in ("article", "decision"):
                raise ValueError(f"{d['id']}: unknown kind {d['kind']!r}")
            items.append(EvalItem(d["id"], d["kind"], d["query"], [str(x) for x in d["expected"]],
                                  [str(h) for h in d.get("history", [])]))
    return items


def target_of(hit: Hit) -> str:
    return str(hit.article_path) if hit.kind == "article" else str(hit.document_id)


def rank_of(item: EvalItem, hits: list[Hit]) -> int | None:
    """1-based rank of the first expected target among distinct targets, or None."""
    seen: list[str] = []
    for h in hits:
        t = target_of(h)
        if t not in seen:
            seen.append(t)
    for i, t in enumerate(seen, start=1):
        if t in item.expected:
            return i
    return None


def summarise(ranks: list[int | None]) -> dict[str, float]:
    n = len(ranks) or 1
    out = {f"recall@{k}": round(sum(1 for r in ranks if r is not None and r <= k) / n, 3) for k in KS}
    out["mrr@10"] = round(sum(1 / r for r in ranks if r is not None and r <= 10) / n, 3)
    out["n"] = len(ranks)
    return out


def evaluate(db: Session, retriever: DenseRetriever, items: list[EvalItem],
             vector_for: Callable[[EvalItem], list[float] | None] | None = None,
             router: bool = False, history: bool = True) -> dict[str, object]:
    from app.ask.followup import resolve
    from app.ask.router import analyse
    from app.ask.terms import expand

    per_item: list[dict[str, object]] = []
    ranks: list[tuple[str, int | None]] = []
    for it in items:
        kinds = list(ARTICLE_KINDS) if it.kind == "article" else list(DECISION_KINDS)
        vec = vector_for(it) if vector_for else None
        text, flt = it.query, SearchFilter(kinds=kinds)
        if router:
            scope = analyse(db, it.query)
            text = scope.search_text or it.query
            embed_text = it.query
            if history and it.history:  # as /ask does for a conversation (ask/followup.py)
                follow = resolve(it.query, scope, it.history, lambda q: analyse(db, q))
                if follow.active:
                    text = f"{text} ({expand(follow.previous)})"
                    embed_text = f"{follow.previous}\n{it.query}"
            flt = SearchFilter(kinds=kinds, season=scope.season)
            if it.kind == "decision":
                flt = SearchFilter(kinds=kinds, season=scope.season, event_id=scope.event_id,
                                   driver_id=scope.driver_id)
            if vec is None and retriever.embedder is not None:
                vec = retriever.embedder.embed_query(expand(embed_text))
        hits = retriever.search(text, k=30, flt=flt, candidates=60, vector=vec)
        rank = rank_of(it, hits)
        ranks.append((it.kind, rank))
        per_item.append({"id": it.id, "kind": it.kind, "rank": rank,
                         "top": [target_of(h) for h in hits[:3]]})
    result: dict[str, object] = {"overall": summarise([r for _, r in ranks])}
    for kind in ("article", "decision"):
        result[kind] = summarise([r for k, r in ranks if k == kind])
    result["misses_at_5"] = [p for p, (_, r) in zip(per_item, ranks, strict=True)
                             if r is None or r > 5]
    return result
