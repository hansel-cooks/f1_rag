"""Regulation acquisition: discover issues on fia.com, store them, parse articles, resolve links.

Discovery reads the FIA regulation listing pages. Their groupings are nested
``div.view-grouping-content`` blocks, each preceded by a sibling ``div.view-grouping-header``
("Archives" > "2025" > "Sporting"). Only the listed links are used; no URLs are guessed.

Effective dates: the listing gives publication dates only. Publication is not effectiveness
(spec §06), so every issue is stored with ``effective_date_status='unverified'`` and no
effective interval. Link resolution therefore selects a *candidate* issue and says so.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from bs4 import BeautifulSoup, Tag
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.logging import log
from app.db.models import (
    Article,
    Chunk,
    Decision,
    Document,
    EvidenceSpan,
    IncidentArticleLink,
    RegulationIssue,
)
from app.ingestion.adapters.base import SourceAdapter
from app.ingestion.adapters.fia import BASE
from app.ingestion.http import AccessDeniedError, PoliteClient
from app.ingestion.manifest import ManifestEntry
from app.ingestion.persist import find_document, record_document, sha256_bytes, store_raw
from app.ingestion.regparser import REG_PARSER_VERSION, page_texts, parse_regulation

logger = logging.getLogger(__name__)

F1_REGULATIONS_URL = f"{BASE}/regulation/category/110"
ISC_REGULATIONS_URL = f"{BASE}/regulation/category/123"

_DATE = re.compile(r"(\d{2})\.(\d{2})\.(\d{2})")
_F1SR_TITLE = re.compile(r"Formula 1 Sporting Regulations\s*-\s*Issue\s*(\d+)", re.I)
_APPL_TITLE = re.compile(
    r"^Appendix L\s*-\s*International Drivers.{0,3}licences, medical examinations, driver.{0,3}s "
    r"equipment and conduct\s*\S\s*(\d{4})$", re.I)


@dataclass
class ListingItem:
    headers: list[str]
    title: str
    url: str
    published_raw: str


def parse_listing(html: str, page_url: str) -> list[ListingItem]:
    """Every PDF row on an FIA regulation page, with the grouping headers above it."""
    from urllib.parse import urljoin

    soup = BeautifulSoup(html, "html.parser")
    items: list[ListingItem] = []
    for li in soup.select("li.list-item"):
        a = li.find("a", href=True)
        if not isinstance(a, Tag) or not str(a["href"]).lower().endswith(".pdf"):
            continue
        headers: list[str] = []
        for content in li.find_parents("div", class_="view-grouping-content"):
            h = content.find_previous_sibling("div", class_="view-grouping-header")
            if h is not None:
                headers.append(h.get_text(" ", strip=True))
        title_el = li.select_one(".title")
        pub = li.select_one(".published .date-display-single")
        title = (title_el.get_text(" ", strip=True) if title_el else a.get_text(" ", strip=True))
        items.append(ListingItem(headers[::-1], " ".join(title.replace("�", "-").split()),
                                 urljoin(page_url, str(a["href"])),
                                 pub.get_text(strip=True) if pub else ""))
    return items


def _listing_date(raw: str) -> datetime | None:
    # The listing prints a date only ("30.04.25"). Stored as midnight UTC of that date; the
    # raw string is kept in the manifest. Time of day is unknown.
    m = _DATE.search(raw)
    if not m:
        return None
    d, mo, y = (int(x) for x in m.groups())
    return datetime(2000 + y, mo, d, tzinfo=UTC)


def _entry(item: ListingItem, page_url: str, season: int, family: str, layout: str,
           issue: str) -> ManifestEntry:
    return ManifestEntry(
        source_url=item.url, source_page=page_url, title=item.title, adapter="fia",
        season=season, published_at=_listing_date(item.published_raw), doc_type="regulation",
        extra={"family": family, "layout": layout, "issue": issue,
               "published_raw": item.published_raw, "listing_path": " > ".join(item.headers)})


def select_f1sr(items: list[ListingItem], page_url: str, season: int) -> list[ManifestEntry]:
    out = []
    for it in items:
        m = _F1SR_TITLE.search(it.title)
        if m and str(season) in it.headers and "Sporting" in it.headers and str(season) in it.title:
            out.append(_entry(it, page_url, season, "F1SR", "f1sr", m.group(1)))
    return out


def select_appendix_l(items: list[ListingItem], page_url: str, season: int) -> list[ManifestEntry]:
    out = []
    for it in items:
        m = _APPL_TITLE.match(it.title)
        if m and int(m.group(1)) == season and any("Appendix L" in h for h in it.headers):
            # One annual edition is listed per year; the issue label is the edition year.
            out.append(_entry(it, page_url, season, "ISC:AppL", "appl", str(season)))
    return out


def discover_regulations(client: PoliteClient, season: int) -> list[ManifestEntry]:
    found: list[ManifestEntry] = []
    for url, select_fn in ((F1_REGULATIONS_URL, select_f1sr),
                           (ISC_REGULATIONS_URL, select_appendix_l)):
        res = client.get(url)
        items = parse_listing(res.content.decode("utf-8", "replace"), res.final_url)
        chosen = select_fn(items, res.final_url, season)
        log(logger, logging.INFO, "regulation listing read", url=url, rows=len(items),
            selected=len(chosen))
        found.extend(chosen)
    return found


# -- persistence ---------------------------------------------------------------------------

@dataclass
class RegStats:
    counts: Counter[str] = field(default_factory=Counter)
    issues: list[dict[str, object]] = field(default_factory=list)
    stopped_reason: str | None = None


def _store_issue(db: Session, entry: ManifestEntry, doc: Document) -> RegulationIssue:
    family, issue_label = entry.extra["family"], entry.extra["issue"]
    assert entry.season is not None
    issue = db.scalar(select(RegulationIssue).where(
        RegulationIssue.family == family, RegulationIssue.season == entry.season,
        RegulationIssue.issue == issue_label))
    if issue is None:
        issue = RegulationIssue(family=family, season=entry.season, issue=issue_label)
        db.add(issue)
    issue.document_id = doc.id
    issue.published_at = doc.published_at
    issue.effective_from = None
    issue.effective_to = None
    issue.effective_date_status = "unverified"
    db.flush()
    return issue


def ingest_regulations(db: Session, adapter: SourceAdapter, entries: list[ManifestEntry],
                       raw_dir: Path) -> tuple[list[ManifestEntry], RegStats]:
    stats = RegStats()
    updated: list[ManifestEntry] = []
    for entry in entries:
        if stats.stopped_reason:
            updated.append(entry)
            continue
        try:
            fetched = adapter.fetch(entry)
        except AccessDeniedError as e:
            stats.stopped_reason = str(e)
            updated.append(entry.model_copy(update={"status": "access_denied", "error": str(e)}))
            continue
        except Exception as e:  # noqa: BLE001 - record and continue
            stats.counts["fetch_failed"] += 1
            updated.append(entry.model_copy(update={"status": "fetch_failed", "error": str(e)[:500]}))
            continue
        sha = sha256_bytes(fetched.content)
        raw_path = store_raw(raw_dir, entry, fetched.content, sha)
        entry = entry.model_copy(update={
            "status": "fetched", "sha256": sha, "local_path": str(raw_path),
            "fetched_at": entry.fetched_at or datetime.now(UTC), "error": None})
        updated.append(entry)

        existing = find_document(db, entry.source_url, sha)
        if (existing is not None and existing.parser_version == REG_PARSER_VERSION
                and existing.status == "parsed"):
            stats.counts["unchanged"] += 1
            continue
        try:
            pages = page_texts(fetched.content, entry.extra["layout"])
            parsed = parse_regulation(pages, entry.extra["layout"])
            status = "parsed" if parsed.articles else "quarantined"
            doc = record_document(db, entry, sha, raw_path, len(pages), status, None,
                                  error="; ".join(parsed.warnings) or None)
            doc.parser_version = REG_PARSER_VERSION
            issue = _store_issue(db, entry, doc)
            old_ids = list(db.scalars(select(Article.id).where(Article.issue_id == issue.id)))
            if old_ids:
                db.execute(update(IncidentArticleLink)
                           .where(IncidentArticleLink.article_id.in_(old_ids))
                           .values(article_id=None, resolution_status="unresolved"))
                db.execute(delete(Chunk).where(Chunk.article_id.in_(old_ids)))
                db.execute(delete(EvidenceSpan).where(EvidenceSpan.record_type == "article",
                                                      EvidenceSpan.record_id.in_(old_ids)))
                db.execute(delete(Article).where(Article.id.in_(old_ids)))
            for pa in parsed.articles:
                art = Article(issue_id=issue.id, article_path=pa.article_path,
                              heading=pa.heading, text=pa.text,
                              page_start=pa.page_start, page_end=pa.page_end)
                db.add(art)
                db.flush()
                for s in pa.spans:
                    db.add(EvidenceSpan(document_id=doc.id, page=s.page,
                                        section=pa.article_path[:40], start_offset=s.start,
                                        end_offset=s.end, excerpt=s.excerpt,
                                        record_type="article", record_id=art.id, field="text"))
            db.commit()
            stats.counts[status] += 1
            stats.issues.append({"family": issue.family, "issue": issue.issue,
                                 "articles": len(parsed.articles), "warnings": parsed.warnings})
        except Exception as e:  # noqa: BLE001 - one bad document must not stop the run
            db.rollback()
            stats.counts["quarantined"] += 1
            doc = record_document(db, entry, sha, raw_path, None, "quarantined", None,
                                  error=f"processing error: {type(e).__name__}: {e}"[:500])
            doc.parser_version = REG_PARSER_VERSION
            db.commit()
            log(logger, logging.ERROR, "regulation processing failed", url=entry.source_url,
                error=str(e))
    stats.counts["links_resolved"] = sum(
        v for k, v in resolve_article_links(db).items() if k in ("candidate", "candidate_later",
                                                                  "resolved"))
    db.commit()
    return updated, stats


# -- link resolution ------------------------------------------------------------------------

def family_of(article_path: str) -> str:
    if article_path.startswith("ISC:App"):
        return article_path.split(".", 1)[0]  # "ISC:AppL"
    return article_path.split(":", 1)[0]  # "F1SR", "ISC"


def select_issue(issues: list[RegulationIssue], on: date) -> tuple[RegulationIssue | None, str]:
    """Pick the issue to cite for something that happened on ``on``.

    1. An issue whose verified half-open interval [from, to) contains the date: ``resolved``.
    2. Otherwise the latest issue published on or before the date: ``candidate`` (applicability
       not verified).
    3. Otherwise the earliest issue published after it: ``candidate_later``, a version that was
       published after the event and must be flagged as such.
    """
    for iss in issues:
        if (iss.effective_date_status == "verified" and iss.effective_from
                and iss.effective_from <= on and (iss.effective_to is None or on < iss.effective_to)):
            return iss, "resolved"
    dated = sorted(((i.published_at.date(), i) for i in issues if i.published_at),
                   key=lambda pair: pair[0])
    before = [i for d, i in dated if d <= on]
    if before:
        return before[-1], "candidate"
    if dated:
        return dated[0][1], "candidate_later"
    return None, "not_found"


def resolve_article_links(db: Session) -> Counter[str]:
    """(Re)resolve every decision's article citations against the ingested regulations."""
    issues_by_key: dict[tuple[str, int], list[RegulationIssue]] = {}
    q = (select(RegulationIssue).join(Document, RegulationIssue.document_id == Document.id)
         .where(Document.status == "parsed"))
    for iss in db.scalars(q):
        issues_by_key.setdefault((iss.family, iss.season), []).append(iss)
    article_ids: dict[tuple[int, str], int] = {
        (a.issue_id, a.article_path): a.id for a in db.scalars(select(Article))}

    counts: Counter[str] = Counter()
    rows = db.execute(select(IncidentArticleLink, Decision).join(
        Decision, IncidentArticleLink.decision_id == Decision.id)).all()
    for link, dec in rows:
        link.article_id = None
        if not link.article_path:
            link.resolution_status = "unparsed"
        else:
            season = dec.incident.event.season
            on = (dec.decision_at.date() if dec.decision_at
                  else dec.incident.event.start_date or date(season, 12, 31))
            candidates = issues_by_key.get((family_of(link.article_path), season), [])
            if not candidates:
                link.resolution_status = "not_ingested"
            else:
                issue, status = select_issue(candidates, on)
                aid = article_ids.get((issue.id, link.article_path)) if issue else None
                link.article_id = aid
                link.resolution_status = status if aid else "not_found"
        counts[link.resolution_status] += 1
    db.flush()
    return counts
