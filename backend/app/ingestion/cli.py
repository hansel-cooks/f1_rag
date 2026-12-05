"""Ingestion and review CLI.

    python -m app.ingestion.cli discover --season 2025
    python -m app.ingestion.cli ingest --season 2025 --categories collision,impeding --limit 50
    python -m app.ingestion.cli ingest-local --dir ../data/fixtures/synthetic
    python -m app.ingestion.cli review list --status needs_review
    python -m app.ingestion.cli review show 12
    python -m app.ingestion.cli review approve 12 --note "checked against PDF"
    python -m app.ingestion.cli report
    python -m app.ingestion.cli regulations discover|ingest|resolve|list --season 2025
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.models import (
    Article,
    Decision,
    Document,
    EvidenceSpan,
    Incident,
    IncidentArticleLink,
    Participant,
    RegulationIssue,
)
from app.db.session import get_sessionmaker
from app.ingestion.adapters.fia import FiaAdapter
from app.ingestion.adapters.local import LocalAdapter
from app.ingestion.classify import TARGET_CATEGORIES
from app.ingestion.http import PoliteClient
from app.ingestion.manifest import merge, read_manifest, write_manifest
from app.ingestion.pipeline import ingest_entries, select_entries

REVIEW_STATUSES = ("pending", "needs_review", "approved", "rejected")


def _manifest_path(season: int) -> Path:
    return get_settings().manifest_dir / f"fia_f1_{season}.jsonl"


def _client() -> PoliteClient:
    s = get_settings()
    return PoliteClient(s.cache_dir, s.http_user_agent, s.request_min_interval,
                        s.request_timeout, s.request_max_retries)


def cmd_discover(args: argparse.Namespace) -> int:
    path = Path(args.manifest) if args.manifest else _manifest_path(args.season)
    with _client() as client:
        found = FiaAdapter(client).discover(args.season, events=args.event or None)
    entries = merge(read_manifest(path), found)
    write_manifest(path, entries)
    types = Counter(e.doc_type for e in found)
    cats = Counter(e.category_hint for e in found if e.doc_type == "decision")
    print(json.dumps({"manifest": str(path), "discovered": len(found), "doc_types": types,
                      "decision_categories": cats}, indent=2))
    return 0


def _print_stats(stats) -> None:  # type: ignore[no-untyped-def]
    print(json.dumps({"counts": dict(stats.counts), "quarantined": stats.quarantined,
                      "stopped_reason": stats.stopped_reason}, indent=2, default=str))


def cmd_ingest(args: argparse.Namespace) -> int:
    s = get_settings()
    path = Path(args.manifest) if args.manifest else _manifest_path(args.season)
    entries = read_manifest(path)
    if not entries:
        print(f"manifest {path} is empty; run discover first", file=sys.stderr)
        return 2
    cats = set(args.categories.split(",")) if args.categories else set(TARGET_CATEGORIES)
    if args.all_categories:
        cats = set()
    chosen = select_entries(entries, set(args.types.split(",")), cats, args.limit)
    with _client() as client, get_sessionmaker()() as db:
        updated, stats = ingest_entries(db, FiaAdapter(client), chosen, s.raw_dir,
                                        s.data_dir / "processed")
    write_manifest(path, merge(entries, []) if not updated else _apply(entries, updated))
    _print_stats(stats)
    return 1 if stats.stopped_reason else 0


def _apply(entries, updated):  # type: ignore[no-untyped-def]
    by_url = {e.source_url: e for e in entries}
    for u in updated:
        by_url[u.source_url] = u
    return list(by_url.values())


def cmd_ingest_local(args: argparse.Namespace) -> int:
    s = get_settings()
    adapter = LocalAdapter(Path(args.dir))
    entries = [e for e in adapter.discover() if e.doc_type == "decision"]
    with get_sessionmaker()() as db:
        _, stats = ingest_entries(db, adapter, entries, s.raw_dir, s.data_dir / "processed")
    _print_stats(stats)
    return 0


def _incident_summary(inc: Incident) -> dict[str, object]:
    dec = inc.decisions[0] if inc.decisions else None
    subj = [p for p in inc.participants if p.role == "subject"]
    return {
        "id": inc.id, "event": inc.event_id, "session": inc.session, "category": inc.category,
        "drivers": [f"{p.car_number} {p.driver_id}" for p in subj],
        "outcome": dec.outcome if dec else None, "review_status": inc.review_status,
        "synthetic": inc.is_synthetic, "source_url": inc.source_document.source_url,
    }


def cmd_review(args: argparse.Namespace) -> int:
    with get_sessionmaker()() as db:
        if args.action == "list":
            q = (select(Incident).options(selectinload(Incident.decisions),
                                          selectinload(Incident.participants),
                                          selectinload(Incident.source_document))
                 .order_by(Incident.id))
            if args.status:
                q = q.where(Incident.review_status == args.status)
            for row in db.scalars(q):
                print(json.dumps(_incident_summary(row)))
            return 0
        inc = db.get(Incident, args.id)
        if inc is None:
            print(f"incident {args.id} not found", file=sys.stderr)
            return 2
        if args.action == "show":
            print(json.dumps(_show(db, inc), indent=2, default=str))
            return 0
        if args.action in ("approve", "reject"):
            if args.action == "reject" and not args.note:
                print("reject needs --note", file=sys.stderr)
                return 2
            inc.review_status = "approved" if args.action == "approve" else "rejected"
            inc.review_note = args.note or inc.review_note
            db.commit()
            print(json.dumps(_incident_summary(inc)))
            return 0
    return 2


def _show(db: Session, inc: Incident) -> dict[str, object]:
    spans = db.scalars(select(EvidenceSpan).where(
        EvidenceSpan.document_id == inc.source_document_id)).all()
    doc = inc.source_document
    return {
        **_incident_summary(inc),
        "document": {"title": doc.title, "document_no": doc.document_no,
                     "published_at": doc.published_at, "sha256": doc.sha256,
                     "local_path": doc.local_path},
        "fact": inc.fact_summary, "corner": inc.corner, "lap": inc.lap,
        "time_local": inc.occurred_time_local, "review_note": inc.review_note,
        "participants": [{"car": p.car_number, "driver": p.driver_id, "team": p.team_id,
                          "role": p.role, "driver_source": p.driver_source}
                         for p in inc.participants],
        "decisions": [{"outcome": d.outcome, "infringement_status": d.infringement_status,
                       "infringement": d.infringement_text, "decision": d.decision_text,
                       "penalties": [(p.penalty_type, p.value, p.unit) for p in d.penalties],
                       "articles": [(a.reference_type, a.article_path, a.resolution_status)
                                    for a in d.article_links],
                       "status": d.status, "decision_at": d.decision_at}
                      for d in inc.decisions],
        "evidence_spans": [{"field": s.field, "page": s.page, "offsets": [s.start_offset,
                            s.end_offset], "excerpt": s.excerpt[:120]} for s in spans],
    }


def cmd_report(args: argparse.Namespace) -> int:
    with get_sessionmaker()() as db:
        real = Incident.is_synthetic.is_(False)
        out = {
            "documents_by_status": dict(db.execute(
                select(Document.status, func.count()).group_by(Document.status)).all()),
            "real_incidents_by_category": dict(db.execute(
                select(Incident.category, func.count()).where(real)
                .group_by(Incident.category)).all()),
            "real_incidents_by_review_status": dict(db.execute(
                select(Incident.review_status, func.count()).where(real)
                .group_by(Incident.review_status)).all()),
            "real_decisions_by_outcome": dict(db.execute(
                select(Decision.outcome, func.count()).join(Incident).where(real)
                .group_by(Decision.outcome)).all()),
            "synthetic_incidents": db.scalar(select(func.count()).select_from(Incident)
                                             .where(Incident.is_synthetic.is_(True))),
            "participants_without_driver": db.scalar(
                select(func.count()).select_from(Participant)
                .where(Participant.driver_id.is_(None))),
            "incidents_missing_source_url": db.scalar(
                select(func.count()).select_from(Incident).join(Document)
                .where(Document.source_url.is_(None))),
        }
    print(json.dumps(out, indent=2))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    """Independently re-check every real incident against its stored PDF."""
    import hashlib
    from urllib.parse import urlparse

    from app.ingestion.parser import extract_pages

    problems: list[dict[str, object]] = []
    checked = spans_checked = 0
    with get_sessionmaker()() as db:
        q = (select(Incident).where(Incident.is_synthetic.is_(False))
             .options(selectinload(Incident.source_document), selectinload(Incident.decisions)))
        page_cache: dict[int, list[str]] = {}
        for inc in db.scalars(q):
            checked += 1
            doc = inc.source_document

            def bad(msg: str, inc: Incident = inc, doc: Document = doc) -> None:
                problems.append({"incident": inc.id, "url": doc.source_url, "problem": msg})

            u = urlparse(doc.source_url)
            if u.scheme != "https" or u.hostname not in ("www.fia.com", "fia.com"):
                bad("source_url is not an https fia.com URL")
            if not doc.local_path or not Path(doc.local_path).exists():
                bad("raw PDF missing")
                continue
            content = Path(doc.local_path).read_bytes()
            if hashlib.sha256(content).hexdigest() != doc.sha256:
                bad("sha256 mismatch")
            if doc.id not in page_cache:
                page_cache[doc.id] = extract_pages(content)
            pages = page_cache[doc.id]
            dec_ids = {d.id for d in inc.decisions}
            spans = db.scalars(select(EvidenceSpan).where(EvidenceSpan.document_id == doc.id))
            fields_seen: dict[str, str] = {}
            for s in spans:
                if not ((s.record_type == "incident" and s.record_id == inc.id)
                        or (s.record_type == "decision" and s.record_id in dec_ids)):
                    continue
                spans_checked += 1
                if pages[s.page - 1][s.start_offset:s.end_offset] != s.excerpt:
                    bad(f"span {s.id} ({s.field}) does not match page {s.page} text")
                fields_seen[s.field or ""] = fields_seen.get(s.field or "", "") + s.excerpt
            norm = lambda t: " ".join((t or "").split())  # noqa: E731
            if "fact_summary" in fields_seen and norm(fields_seen["fact_summary"]) != norm(
                    inc.fact_summary):
                bad("fact_summary differs from its evidence span")
            for d in inc.decisions:
                if "decision_text" in fields_seen and norm(fields_seen["decision_text"]) != norm(
                        d.decision_text):
                    bad("decision_text differs from its evidence span")
            if "fact_summary" not in fields_seen and "listing title" not in (inc.review_note or ""):
                bad("fact_summary has no evidence span and no recorded fallback")
        articles_checked, article_spans = _verify_articles(db, problems)
    print(json.dumps({"incidents_checked": checked, "spans_checked": spans_checked,
                      "articles_checked": articles_checked,
                      "article_spans_checked": article_spans, "problems": problems}, indent=2))
    return 1 if problems else 0


def _verify_articles(db: Session, problems: list[dict[str, object]]) -> tuple[int, int]:
    """Re-extract each regulation PDF and check every article span and article text."""
    import hashlib

    from app.ingestion.regparser import page_texts

    layouts = {"F1SR": "f1sr", "ISC:AppL": "appl"}
    n_articles = n_spans = 0
    for issue in db.scalars(select(RegulationIssue)):
        doc = db.get(Document, issue.document_id) if issue.document_id else None
        if doc is None or doc.status != "parsed":
            continue
        where = f"{issue.family} issue {issue.issue}"
        if not doc.source_url.startswith("https://www.fia.com/"):
            problems.append({"regulation": where, "problem": "source_url is not https fia.com"})
        if not doc.local_path or not Path(doc.local_path).exists():
            problems.append({"regulation": where, "problem": "raw PDF missing"})
            continue
        content = Path(doc.local_path).read_bytes()
        if hashlib.sha256(content).hexdigest() != doc.sha256:
            problems.append({"regulation": where, "problem": "sha256 mismatch"})
        pages = page_texts(content, layouts[issue.family])
        for art in db.scalars(select(Article).where(Article.issue_id == issue.id)):
            n_articles += 1
            spans = list(db.scalars(select(EvidenceSpan).where(
                EvidenceSpan.record_type == "article", EvidenceSpan.record_id == art.id)
                .order_by(EvidenceSpan.page, EvidenceSpan.start_offset)))
            if not spans:
                problems.append({"regulation": where, "article": art.article_path,
                                 "problem": "article has no evidence span"})
            for sp in spans:
                n_spans += 1
                if pages[sp.page - 1][sp.start_offset:sp.end_offset] != sp.excerpt:
                    problems.append({"regulation": where, "article": art.article_path,
                                     "problem": f"span {sp.id} does not match page {sp.page}"})
            if "\n".join(sp.excerpt for sp in spans).strip() != art.text:
                problems.append({"regulation": where, "article": art.article_path,
                                 "problem": "article text differs from its spans"})
    return n_articles, n_spans


def cmd_llm(args: argparse.Namespace) -> int:
    from app.llm.base import LLMError, LLMRequest
    from app.llm.factory import build_llm_service

    service, statuses = build_llm_service(get_settings(), get_sessionmaker())
    if args.action == "status":
        print(json.dumps({"allow_paid": get_settings().llm_allow_paid,
                          "providers": [s.__dict__ for s in statuses]}, indent=2))
        return 0 if any(s.enabled for s in statuses) else 1
    if args.action == "usage":
        print(json.dumps(service.usage(), indent=2, default=str))
        return 0
    # ping: one tiny structured request, to check keys and JSON mode end to end.
    req = LLMRequest(
        system="You are a connectivity check. Reply with JSON only.",
        prompt='Return {"ok": true, "word": "pong"}.',
        json_schema={"type": "object", "additionalProperties": False,
                     "required": ["ok", "word"],
                     "properties": {"ok": {"type": "boolean"}, "word": {"type": "string"}}},
        schema_name="ping", max_output_tokens=256, purpose="ping")
    try:
        resp = service.generate(req)
    except LLMError as e:
        print(json.dumps({"ok": False, "error_type": type(e).__name__, "error": str(e),
                          "retry_after": e.retry_after}, indent=2))
        return 1
    print(json.dumps({"ok": True, "provider": resp.provider, "model": resp.model,
                      "attempts": resp.attempts, "data": resp.data,
                      "usage": resp.usage.__dict__, "latency_ms": round(resp.latency_ms)},
                     indent=2))
    return 0


def _reg_manifest_path(season: int) -> Path:
    return get_settings().manifest_dir / f"fia_regulations_{season}.jsonl"


def cmd_regulations(args: argparse.Namespace) -> int:
    from app.ingestion.regulations import (
        discover_regulations,
        ingest_regulations,
        resolve_article_links,
    )

    s = get_settings()
    path = _reg_manifest_path(args.season)
    if args.action == "discover":
        with _client() as client:
            found = discover_regulations(client, args.season)
        write_manifest(path, merge(read_manifest(path), found))
        print(json.dumps({"manifest": str(path), "discovered": [
            {"family": e.extra["family"], "issue": e.extra["issue"], "title": e.title,
             "published": e.extra.get("published_raw")} for e in found]}, indent=2))
        return 0 if found else 1
    if args.action == "ingest":
        entries = read_manifest(path)
        if not entries:
            print(f"manifest {path} is empty; run regulations discover first", file=sys.stderr)
            return 2
        with _client() as client, get_sessionmaker()() as db:
            updated, stats = ingest_regulations(db, FiaAdapter(client), entries, s.raw_dir)
        write_manifest(path, _apply(entries, updated))
        print(json.dumps({"counts": dict(stats.counts), "issues": stats.issues,
                          "stopped_reason": stats.stopped_reason}, indent=2))
        return 1 if stats.stopped_reason else 0
    with get_sessionmaker()() as db:
        if args.action == "resolve":
            counts = resolve_article_links(db)
            db.commit()
            print(json.dumps({"links_by_status": dict(counts)}, indent=2))
            return 0
        out = []
        for iss in db.scalars(select(RegulationIssue).order_by(
                RegulationIssue.family, RegulationIssue.published_at)):
            doc = db.get(Document, iss.document_id) if iss.document_id else None
            n = db.scalar(select(func.count()).select_from(Article)
                          .where(Article.issue_id == iss.id))
            out.append({"id": iss.id, "family": iss.family, "season": iss.season,
                        "issue": iss.issue, "published_at": str(iss.published_at),
                        "effective_date_status": iss.effective_date_status, "articles": n,
                        "url": doc.source_url if doc else None,
                        "parse_warnings": doc.error if doc else None})
        links = Counter(db.scalars(select(IncidentArticleLink.resolution_status)))
        print(json.dumps({"issues": out, "links_by_status": dict(links)}, indent=2))
        return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="racecontrol-ingest")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("discover", help="find FIA documents and update the manifest")
    d.add_argument("--season", type=int, required=True)
    d.add_argument("--event", action="append", help="limit to an event name (repeatable)")
    d.add_argument("--manifest")
    d.set_defaults(func=cmd_discover)

    i = sub.add_parser("ingest", help="fetch, parse, validate and persist manifest entries")
    i.add_argument("--season", type=int, required=True)
    i.add_argument("--manifest")
    i.add_argument("--types", default="decision")
    i.add_argument("--categories", help=f"default: {','.join(sorted(TARGET_CATEGORIES))}")
    i.add_argument("--all-categories", action="store_true")
    i.add_argument("--limit", type=int)
    i.set_defaults(func=cmd_ingest)

    lo = sub.add_parser("ingest-local", help="ingest PDFs from a local directory")
    lo.add_argument("--dir", required=True)
    lo.set_defaults(func=cmd_ingest_local)

    r = sub.add_parser("review", help="inspect and approve parsed incidents")
    r.add_argument("action", choices=["list", "show", "approve", "reject"])
    r.add_argument("id", type=int, nargs="?")
    r.add_argument("--status", choices=REVIEW_STATUSES)
    r.add_argument("--note")
    r.set_defaults(func=cmd_review)

    rep = sub.add_parser("report", help="validation and coverage summary")
    rep.set_defaults(func=cmd_report)

    ver = sub.add_parser("verify", help="re-check real records against stored PDFs")
    ver.set_defaults(func=cmd_verify)

    reg = sub.add_parser("regulations", help="discover, ingest and link FIA regulations")
    reg.add_argument("action", choices=["discover", "ingest", "resolve", "list"])
    reg.add_argument("--season", type=int, default=2025)
    reg.set_defaults(func=cmd_regulations)

    llm = sub.add_parser("llm", help="LLM provider status, usage, and a live connectivity ping")
    llm.add_argument("action", choices=["status", "usage", "ping"])
    llm.set_defaults(func=cmd_llm)
    return p


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    args = build_parser().parse_args(argv)
    if getattr(args, "action", None) in ("show", "approve", "reject") and args.id is None:
        print("an incident id is required", file=sys.stderr)
        return 2
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
