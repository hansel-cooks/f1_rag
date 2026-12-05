"""Acquisition workflow: fetch -> fingerprint -> parse -> validate -> persist -> report.

Discovery and classification happen in the adapters. Indexing is Sprint 2.
Each document is committed on its own, so an interrupted run keeps its progress.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.logging import log
from app.db.models import IngestRun
from app.ingestion.adapters.base import SourceAdapter
from app.ingestion.http import AccessDeniedError
from app.ingestion.manifest import ManifestEntry
from app.ingestion.parser import PARSER_VERSION, extract_pages, parse_decision
from app.ingestion.persist import (
    clear_derived,
    find_document,
    needs_parse,
    persist_decision,
    record_document,
    resolve_other_parties,
    sha256_bytes,
    store_raw,
    upsert_event,
)
from app.ingestion.regulations import resolve_article_links
from app.ingestion.validate import validate_decision

logger = logging.getLogger(__name__)


@dataclass
class RunStats:
    counts: Counter[str] = field(default_factory=Counter)
    quarantined: list[dict[str, object]] = field(default_factory=list)
    stopped_reason: str | None = None


def select_entries(entries: Iterable[ManifestEntry], doc_types: set[str],
                   categories: set[str] | None, limit: int | None) -> list[ManifestEntry]:
    out = [e for e in entries if e.doc_type in doc_types
           and (not categories or e.category_hint in categories)]
    return out[:limit] if limit else out


def ingest_entries(db: Session, adapter: SourceAdapter, entries: list[ManifestEntry],
                   raw_dir: Path, processed_dir: Path) -> tuple[list[ManifestEntry], RunStats]:
    stats = RunStats()
    run = IngestRun(adapter=adapter.name, started_at=datetime.now(UTC), status="running")
    db.add(run)
    db.commit()
    updated: list[ManifestEntry] = []
    seasons: set[int] = set()

    for i, entry in enumerate(entries):
        if stats.stopped_reason:
            updated.append(entry)
            continue
        try:
            fetched = adapter.fetch(entry)
        except AccessDeniedError as e:
            stats.stopped_reason = str(e)
            stats.counts["access_denied"] += 1
            updated.append(entry.model_copy(update={"status": "access_denied", "error": str(e)}))
            log(logger, logging.ERROR, "access denied; stopping run", url=entry.source_url)
            continue
        except Exception as e:  # noqa: BLE001 - record and continue with other documents
            stats.counts["fetch_failed"] += 1
            failed = entry.model_copy(update={"status": "fetch_failed", "error": str(e)[:500]})
            ev = (upsert_event(db, entry.season, entry.event_name, is_synthetic=entry.is_synthetic)
                  if entry.season and entry.event_name else None)
            record_document(db, failed, None, None, None, "fetch_failed", ev, error=str(e)[:500])
            db.commit()
            updated.append(failed)
            log(logger, logging.WARNING, "fetch failed", url=entry.source_url, error=str(e))
            continue

        sha = sha256_bytes(fetched.content)
        raw_path = store_raw(raw_dir, entry, fetched.content, sha)
        entry = entry.model_copy(update={
            "status": "fetched", "sha256": sha, "local_path": str(raw_path),
            "fetched_at": entry.fetched_at or datetime.now(UTC), "error": None})
        updated.append(entry)

        existing = find_document(db, entry.source_url, sha)
        if not needs_parse(existing):
            stats.counts["unchanged"] += 1
            continue

        pages: list[str] = []
        errors: list[str] = []
        warnings: list[str] = []
        status = "quarantined"
        try:
            pages = extract_pages(fetched.content)
            parsed = parse_decision(pages)
            result = validate_decision(parsed, entry)
            errors, warnings = result.errors, result.warnings
            season = result.record.season if result.record else entry.season
            event = None
            if season and entry.event_name:
                event = upsert_event(db, season, entry.event_name, parsed.event_start,
                                     parsed.event_end, is_synthetic=entry.is_synthetic)
                seasons.add(season)
            status = "parsed" if result.ok and event else "quarantined"
            doc = record_document(db, entry, sha, raw_path, len(pages), status, event,
                                  error="; ".join(errors) or None)
            doc.parser_version = PARSER_VERSION
            clear_derived(db, doc)
            if status == "parsed":
                assert event is not None
                persist_decision(db, doc, event, parsed, result)
            db.commit()
        except Exception as e:  # noqa: BLE001 - one bad document must not stop the run
            db.rollback()
            status = "quarantined"
            errors = [f"processing error: {type(e).__name__}: {e}"]
            log(logger, logging.ERROR, "document processing failed", url=entry.source_url,
                error=errors[0])
            doc = record_document(db, entry, sha, raw_path, len(pages) or None, status, None,
                                  error=errors[0])
            doc.parser_version = PARSER_VERSION
            db.commit()

        if status == "parsed":
            stats.counts["needs_review" if warnings else "parsed"] += 1
        else:
            stats.counts["quarantined"] += 1
            q = {"source_url": entry.source_url, "title": entry.title, "sha256": sha,
                 "errors": errors, "warnings": warnings, "page_texts": pages}
            stats.quarantined.append({k: q[k] for k in ("source_url", "title", "errors")})
            qdir = processed_dir / "quarantine"
            qdir.mkdir(parents=True, exist_ok=True)
            (qdir / f"{sha}.json").write_text(json.dumps(q, indent=2, default=str),
                                              encoding="utf-8")
        log(logger, logging.INFO, "document processed", n=i + 1, of=len(entries),
            status=status, title=entry.title)

    for season in seasons:
        stats.counts["other_parties_resolved"] += resolve_other_parties(db, season)
    if seasons:
        # Newly parsed decisions start with unresolved citations; link them to any
        # regulations already ingested.
        links = resolve_article_links(db)
        stats.counts["article_links_linked"] += sum(
            v for k, v in links.items() if k in ("resolved", "candidate", "candidate_later"))
    run.finished_at = datetime.now(UTC)
    run.status = "stopped" if stats.stopped_reason else "completed"
    run.stats = dict(stats.counts)
    db.commit()
    return updated, stats
