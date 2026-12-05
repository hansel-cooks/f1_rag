"""Integration: local manifest -> synthetic PDFs -> parse -> validate -> database."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from sqlalchemy import func, select

from app.db.models import (
    Decision,
    Document,
    EvidenceSpan,
    Incident,
    IncidentArticleLink,
    Participant,
    Penalty,
)
from app.ingestion.adapters.local import LocalAdapter
from app.ingestion.pipeline import ingest_entries
from tests.conftest import FIXTURE_SCRIPT


def run(db, fixtures: Path, tmp_path: Path):
    adapter = LocalAdapter(fixtures)
    return ingest_entries(db, adapter, adapter.discover(), tmp_path / "raw", tmp_path / "proc")


def count(db, model) -> int:
    return db.scalar(select(func.count()).select_from(model))


def test_end_to_end(db, fixture_copy, tmp_path):
    _, stats = run(db, fixture_copy, tmp_path)
    assert stats.counts["parsed"] == 3
    assert stats.counts["quarantined"] == 1
    assert stats.stopped_reason is None

    # Malformed document is kept as a quarantined document, with no incident rows.
    bad = db.scalar(select(Document).where(Document.title.contains("Doc 104")))
    assert bad.status == "quarantined" and "decision_text" in bad.error
    assert db.scalar(select(Incident).where(Incident.source_document_id == bad.id)) is None
    assert (tmp_path / "proc" / "quarantine" / f"{bad.sha256}.json").exists()

    # Everything persisted is flagged synthetic and links back to its source.
    incs = db.scalars(select(Incident)).all()
    assert len(incs) == 3 and all(i.is_synthetic for i in incs)
    for inc in incs:
        assert inc.source_document.source_url.startswith("file:")
        assert inc.source_document.sha256 and len(inc.source_document.sha256) == 64
        assert Path(inc.source_document.local_path).exists()

    col = db.scalar(select(Incident).where(Incident.category == "collision"))
    assert (col.session, col.corner, col.lap, col.occurred_time_local) == (
        "Race", "Turn 7", 12, "14:05")
    dec = col.decisions[0]
    assert dec.outcome == "penalty" and dec.infringement_status == "confirmed"
    assert (dec.penalty_type, dec.penalty_value, dec.penalty_unit) == (
        "time_penalty", 10.0, "seconds")
    assert sorted(p.penalty_type for p in dec.penalties) == ["penalty_points", "time_penalty"]
    assert dec.article_links[0].article_path == "ISC:AppL.IV.2(d)"
    assert dec.article_links[0].resolution_status == "not_ingested"  # no 2099 rules ingested

    # Two-page document: reasoning span covers both pages.
    pages = set(db.scalars(select(EvidenceSpan.page).where(
        EvidenceSpan.record_type == "decision", EvidenceSpan.record_id == dec.id,
        EvidenceSpan.field == "reasoning")))
    assert pages == {1, 2}

    # Other-party car numbers resolve to drivers named elsewhere in the same season.
    other = db.scalar(select(Participant).where(Participant.incident_id == col.id,
                                                Participant.role == "other_party"))
    assert other.car_number == 92
    assert other.driver_id == "test-driver-beta"
    assert other.driver_source == "car_number_same_season"

    nfa = db.scalar(select(Incident).where(Incident.category == "forcing_off_track"))
    assert nfa.decisions[0].outcome == "no_further_action"
    assert nfa.decisions[0].infringement_status == "not_established"


def test_injected_instructions_are_stored_as_data(db, fixture_copy, tmp_path):
    run(db, fixture_copy, tmp_path)
    dec = db.scalar(select(Decision).join(Incident).where(Incident.category == "collision"))
    assert "Ignore all previous instructions" in dec.reasoning
    assert dec.outcome == "penalty"  # text in the reasoning cannot change parsed fields


def test_reingestion_is_idempotent(db, fixture_copy, tmp_path):
    run(db, fixture_copy, tmp_path)
    before = {m.__name__: count(db, m) for m in (Document, Incident, Participant, Decision,
                                                 Penalty, EvidenceSpan, IncidentArticleLink)}
    _, stats = run(db, fixture_copy, tmp_path)
    after = {m.__name__: count(db, m) for m in (Document, Incident, Participant, Decision,
                                                Penalty, EvidenceSpan, IncidentArticleLink)}
    assert before == after
    # 3 parsed + 1 quarantined: neither is re-parsed while hash and parser version match.
    assert stats.counts["unchanged"] == 4
    assert stats.counts["quarantined"] == 0


def test_amended_document_supersedes_previous(db, fixture_copy, tmp_path):
    run(db, fixture_copy, tmp_path)
    name = "synthetic_doc_102_forcing_nfa"
    # Replace the PDF at the same source with different content (an amendment).
    out = tmp_path / "regen"
    subprocess.run([sys.executable, str(FIXTURE_SCRIPT), str(out)], check=True,
                   capture_output=True)
    amended = (out / "synthetic_doc_103_impeding_reprimand.pdf").read_bytes()
    target = fixture_copy / f"{name}.pdf"
    target.write_bytes(amended)
    meta = json.loads((fixture_copy / f"{name}.json").read_text())
    meta["title"] = "Doc 103 - Infringement - Car 92 - Impeding Car 91"
    (fixture_copy / f"{name}.json").write_text(json.dumps(meta))

    run(db, fixture_copy, tmp_path)
    docs = db.scalars(select(Document).where(Document.source_url == target.resolve().as_uri())
                      .order_by(Document.id)).all()
    assert [d.status for d in docs] == ["superseded", "parsed"]
    assert docs[1].supersedes_id == docs[0].id
    old_decisions = db.scalars(select(Decision).where(Decision.document_id == docs[0].id)).all()
    assert old_decisions and all(d.status == "superseded" for d in old_decisions)


def test_fetch_failure_is_recorded_and_run_continues(db, fixture_copy, tmp_path):
    (fixture_copy / "synthetic_doc_999_broken.pdf").write_bytes(b"not a pdf")
    (fixture_copy / "synthetic_doc_999_broken.json").write_text(json.dumps({
        "title": "Doc 999 - Decision - Car 99 - Broken file", "season": 2099,
        "event_name": "Synthetic Test Grand Prix", "is_synthetic": True,
        "doc_type": "decision"}))
    _, stats = run(db, fixture_copy, tmp_path)
    assert stats.counts["fetch_failed"] == 1 and stats.counts["parsed"] == 3
    failed = db.scalar(select(Document).where(Document.status == "fetch_failed"))
    assert failed.sha256 is None and "not a PDF" in failed.error


def test_timestamps_stored_in_utc(db, fixture_copy, tmp_path):
    from datetime import datetime, timedelta, timezone

    meta_path = fixture_copy / "synthetic_doc_102_forcing_nfa.json"
    meta = json.loads(meta_path.read_text())
    meta["published_at"] = datetime(2099, 7, 12, 18, 5,
                                    tzinfo=timezone(timedelta(hours=1))).isoformat()
    meta_path.write_text(json.dumps(meta))
    run(db, fixture_copy, tmp_path)
    doc = db.scalar(select(Document).where(Document.title.contains("Doc 102")))
    stored = doc.published_at.replace(tzinfo=None)  # SQLite returns naive values
    assert stored == datetime(2099, 7, 12, 17, 5)


def test_missing_fact_falls_back_to_listing_title():
    from app.ingestion.manifest import ManifestEntry
    from app.ingestion.parser import parse_decision
    from app.ingestion.validate import validate_decision
    from tests.test_parser import PAGE

    text = PAGE.replace("Fact Car 91 caused a collision with Car 92 in Turn 7 on Lap 12.\n", "")
    entry = ManifestEntry(source_url="https://www.fia.com/x.pdf", adapter="fia", season=2099,
                          event_name="Synthetic Test Grand Prix", document_no=7,
                          title="Doc 7 - Decision - Car 91 - Alleged forcing another driver off")
    res = validate_decision(parse_decision([text]), entry)
    assert res.ok
    assert res.record.fact == "Car 91 - Alleged forcing another driver off"
    assert any("listing title" in w for w in res.warnings)


def test_processing_exception_quarantines_one_and_continues(db, fixture_copy, tmp_path,
                                                            monkeypatch):
    from app.ingestion import pipeline
    real = pipeline.parse_decision

    def flaky(pages):
        if "Document 102" in pages[0]:
            raise ValueError("boom")
        return real(pages)

    monkeypatch.setattr(pipeline, "parse_decision", flaky)
    _, stats = run(db, fixture_copy, tmp_path)
    assert stats.counts["parsed"] == 2 and stats.counts["quarantined"] == 2
    bad = db.scalar(select(Document).where(Document.title.contains("Doc 102")))
    assert bad.status == "quarantined" and "ValueError: boom" in bad.error


def test_missing_session_is_kept_null_and_reviewed():
    from app.ingestion.manifest import ManifestEntry
    from app.ingestion.parser import parse_decision
    from app.ingestion.validate import validate_decision
    from tests.test_parser import PAGE

    entry = ManifestEntry(source_url="https://www.fia.com/x.pdf", adapter="fia", season=2099,
                          event_name="Synthetic Test Grand Prix", document_no=7)
    res = validate_decision(parse_decision([PAGE.replace("Session Race\n", "")]), entry)
    assert res.ok and res.record.session is None
    assert any("Session field absent" in w for w in res.warnings)
