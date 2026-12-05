"""Regulation discovery, article parsing, citation parsing and link resolution (offline).

All inputs are synthetic: invented text in the FIA layouts, season 2099, stamped
"SYNTHETIC FIXTURE - NOT AN FIA DOCUMENT".
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fpdf import FPDF
from sqlalchemy import select

from app.db.models import Article, Decision, EvidenceSpan, IncidentArticleLink, RegulationIssue
from app.ingestion.adapters.base import FetchedDocument
from app.ingestion.adapters.local import LocalAdapter
from app.ingestion.manifest import ManifestEntry
from app.ingestion.parser import parse_article_refs
from app.ingestion.pipeline import ingest_entries
from app.ingestion.regparser import page_texts, parse_appendix_l, parse_f1sr
from app.ingestion.regulations import (
    ingest_regulations,
    parse_listing,
    resolve_article_links,
    select_appendix_l,
    select_f1sr,
    select_issue,
)

STAMP = "SYNTHETIC FIXTURE - NOT AN FIA DOCUMENT"

# -- F1SR layout ---------------------------------------------------------------------------

F1SR_PAGES = [
    # contents page: its "33 DRIVING" lines must not start articles
    "2099 FORMULA ONE SPORTING REGULATIONS\nART CONTENTS PAGE\n1 REGULATIONS 2\n2 DRIVING 3\n",
    "1) REGULATIONS\n1.1 The Example Federation shall govern the example series.\n"
    "1.2 All drivers are bound by these regulations,\nincluding Article\n"
    "14.3.2 of the Technical Regulations.\n"
    "2099 Formula 1 Sporting Regulations 2/3 1 January 2099\n"
    "©2099 Fédération Internationale de l'Automobile Issue 1",
    "2) DRIVING\n2.1 The driver must drive alone.\n2.2 Drivers must use the track. See Article\n"
    "2.1 of these regulations.\n2.3 A first paragraph.\n2.3 A repeated number in the source.\n"
    "APPENDIX 1\n3) NOT AN ARTICLE\n",
]


def test_f1sr_articles_and_guards():
    parsed = parse_f1sr(F1SR_PAGES)
    paths = [a.article_path for a in parsed.articles]
    assert paths == ["F1SR:1", "F1SR:1.1", "F1SR:1.2", "F1SR:2", "F1SR:2.1", "F1SR:2.2", "F1SR:2.3"]
    by = parsed.by_path()
    assert by["F1SR:2"].heading == "DRIVING"
    # A wrapped cross-reference to another article family stays inside the text.
    assert "14.3.2 of the Technical Regulations." in by["F1SR:1.2"].text
    # A backward reference ("2.1 of these") is not a new heading.
    assert "2.1 of these regulations." in by["F1SR:2.2"].text
    # Footers are excluded; nothing after APPENDIX 1 is parsed.
    assert "Fédération" not in by["F1SR:1.2"].text
    assert "NOT AN ARTICLE" not in by["F1SR:2.3"].text
    assert parsed.warnings == ["duplicate sub-article number F1SR:2.3 on page 3"]
    for art in parsed.articles:
        for s in art.spans:
            assert F1SR_PAGES[s.page - 1][s.start:s.end] == s.excerpt


def test_f1sr_article_crossing_pages():
    # page 1 is the cover/contents page and never starts an article
    pages = ["1 GENERAL 2", "1) GENERAL\n1.1 Text that continues",
             "onto the next page.\n1.2 Next."]
    art = parse_f1sr(pages).by_path()["F1SR:1.1"]
    assert (art.page_start, art.page_end) == (2, 3)
    assert art.text == "1.1 Text that continues\nonto the next page."


# -- Appendix L layout ---------------------------------------------------------------------

APPL_PAGES = [
    "CONTENTS\nCHAPTER III - EQUIPMENT\nCHAPTER IV - CODE OF DRIVING CONDUCT\nArt. 1 Signals\n"
    "CHAPTER V - OFFROAD\nSUPPLEMENTS\n1. POINTS TABLE\nPage 1 de 3",
    "ANNEXE L\nAPPENDIX L\nCHAPTER IV - CODE OF DRIVING CONDUCT\nON CIRCUITS\n"
    "1. Observance of signals\nDrivers must obey signals.\n2. Overtaking and track limits\n"
    "a) A car alone may use the full width.\nb) Overtaking may be on either side.\n"
    "c) Drivers must use the track.\nPage 2 de 3",
    "ANNEXE L\nAPPENDIX L\nd) Causing a collision will be reported.\nd) not a new item\n"
    "CHAPTER V - CODE OF DRIVING CONDUCT OFFROAD\n1. Other chapter\n",
    "ANNEXE L\nAPPENDIX L\nCHAPTER IV - CODE OF DRIVING CONDUCT\n1. Future amendment text\n",
]


def test_appendix_l_chapter_iv():
    parsed = parse_appendix_l(APPL_PAGES)
    paths = [a.article_path for a in parsed.articles]
    assert paths == ["ISC:AppL.IV.1", "ISC:AppL.IV.2", "ISC:AppL.IV.2(a)", "ISC:AppL.IV.2(b)",
                     "ISC:AppL.IV.2(c)", "ISC:AppL.IV.2(d)"]
    by = parsed.by_path()
    assert by["ISC:AppL.IV.2"].heading == "Overtaking and track limits"
    d = by["ISC:AppL.IV.2(d)"]
    assert d.page_start == 3 and d.text.startswith("d) Causing a collision")
    assert "Page 2 de 3" not in by["ISC:AppL.IV.2(c)"].text
    assert parsed.warnings == []  # chapter V closed it; page 4's repeat did not reopen it


def _two_column_pdf(path: Path) -> bytes:
    pdf = FPDF(format="A4")
    pdf.set_font("Helvetica", size=10)
    pdf.add_page()
    w = pdf.w
    for y, (fr, en) in enumerate([("CHAPITRE IV - CODE", "CHAPTER IV - CODE OF DRIVING CONDUCT"),
                                  ("1. Respect des signaux", "1. Observance of signals"),
                                  ("2. Depassements", "2. Overtaking"),
                                  ("d) Provoquer une collision", "d) Causing a collision"),
                                  ("CHAPITRE V", "CHAPTER V - OFFROAD")]):
        pdf.text(15, 30 + y * 8, fr)
        pdf.text(w / 2 + 5, 30 + y * 8, en)
    pdf.text(15, 280, STAMP)
    pdf.output(str(path))
    return path.read_bytes()


def test_appendix_l_reads_english_column_only(tmp_path):
    content = _two_column_pdf(tmp_path / "appl.pdf")
    pages = page_texts(content, "appl")
    assert "Observance of signals" in pages[0] and "Respect" not in pages[0]
    paths = [a.article_path for a in parse_appendix_l(pages).articles]
    assert paths == ["ISC:AppL.IV.1", "ISC:AppL.IV.2"]  # "d)" is not "a)": not accepted
    with pytest.raises(ValueError):
        page_texts(content, "unknown")


# -- citations in decisions ----------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("Breach of Article 33.3 of the FIA Formula One Sporting Regulations and Article 12.2.1 i) "
     "of the International Sporting Code - Non-compliance", ["F1SR:33.3", "ISC:12.2.1(i)"]),
    ("Alleged breach of Appendix L, Chapter IV, Articles 2 b) and 2 d) of the FIA International "
     "Sporting Code.", ["ISC:AppL.IV.2(b)", "ISC:AppL.IV.2(d)"]),
    ("Alleged breach of Appendix L, Chapter IV Art 2(d) of the International Sporting Code.",
     ["ISC:AppL.IV.2(d)"]),
    ("Alleged breach of Appendix L, Chapter IV, Art 2 (d) of the International Sporting Code.",
     ["ISC:AppL.IV.2(d)"]),
    ("Breach of Article 33.3 of the FIA Formula One Sporting Regulations, Breach of Appendix L, "
     "Chapter IV, Article 2 c) of the International Sporting Code.",
     ["F1SR:33.3", "ISC:AppL.IV.2(c)"]),
    ("Breach of Article 37.5 of the 2099 FIA Formula One Sporting Regulations.", ["F1SR:37.5"]),
    ("Breach of Article 5 of something unnamed.", [None]),
])
def test_article_refs_real_shapes(text, expected):
    assert [r.article_path for r in parse_article_refs(text)] == expected


# -- listing discovery ---------------------------------------------------------------------

LISTING_110 = """
<div class="view-grouping"><div class="view-grouping-header">2100 Regulations</div>
 <div class="view-grouping-content"><ul><li class="list-item">
  <a href="/system/files/documents/x_2100.pdf"><div class="title">FIA 2100 Formula 1 Sporting
  Regulations - Issue 1 - 2099-06-01</div><div class="published">Published on
  <span class="date-display-single">01.06.99</span></div></a></li></ul></div>
 <div class="view-grouping-header">Archives</div>
 <div class="view-grouping-content"><ul>
  <div class="view-grouping"><div class="view-grouping-header">2099</div>
   <div class="view-grouping-content"><ul>
    <div class="view-grouping"><div class="view-grouping-header">Sporting</div>
     <div class="view-grouping-content"><ul>
      <li class="list-item"><a href="https://www.fia.com/system/files/documents/sr_2099_i2.pdf">
       <div class="title">FIA 2099 Formula 1 Sporting Regulations - Issue 2 - 2099-03-01</div>
       <div class="published">Published on <span class="date-display-single">02.03.99</span>
       </div></a></li>
      <li class="list-item"><a href="https://www.fia.com/sites/default/files/sr_2099_i1.pdf">
       <div class="title">FIA 2099 Formula 1 Sporting Regulations - Issue 1 - 2098-12-01</div>
       <div class="published">Published on <span class="date-display-single">01.12.98</span>
       </div></a></li></ul></div>
     <div class="view-grouping-header">Technical</div>
     <div class="view-grouping-content"><ul>
      <li class="list-item"><a href="https://www.fia.com/t_2099.pdf">
       <div class="title">FIA 2099 Formula 1 Technical Regulations - Issue 01</div></a></li>
     </ul></div></div>
   </ul></div></div>
 </ul></div></div>
"""

LISTING_123 = """
<div class="view-grouping"><div class="view-grouping-header">Appendix L International Sporting
 Code</div><div class="view-grouping-content"><ul>
 <li class="list-item"><a href="https://www.fia.com/system/files/documents/appl_2099.pdf">
  <div class="title">Appendix L - International Drivers' licences, medical examinations,
  driver's equipment and conduct � 2099</div><div class="published">Published on
  <span class="date-display-single">10.12.99</span></div></a></li>
 <li class="list-item"><a href="https://www.fia.com/appl_points.pdf">
  <div class="title">Appendix L � Reference for Super Licence Points � 2099</div>
  </a></li></ul></div></div>
"""


def test_listing_selects_season_and_family():
    page = "https://www.fia.com/regulation/category/110"
    items = parse_listing(LISTING_110, page)
    assert items[0].headers == ["2100 Regulations"]
    assert items[1].headers == ["Archives", "2099", "Sporting"]
    sr = select_f1sr(items, page, 2099)
    assert [(e.extra["issue"], e.extra["family"], e.published_at) for e in sr] == [
        ("2", "F1SR", datetime(2099, 3, 2, tzinfo=UTC)),
        ("1", "F1SR", datetime(2098, 12, 1, tzinfo=UTC))]
    assert all(e.doc_type == "regulation" and e.extra["layout"] == "f1sr" for e in sr)

    page = "https://www.fia.com/regulation/category/123"
    appl = select_appendix_l(parse_listing(LISTING_123, page), page, 2099)
    assert [(e.source_url.rsplit("/", 1)[1], e.extra["issue"]) for e in appl] == [
        ("appl_2099.pdf", "2099")]
    assert select_appendix_l(parse_listing(LISTING_123, page), page, 2098) == []


# -- issue selection -----------------------------------------------------------------------

def _issue(label: str, published: date | None, status: str = "unverified",
           frm: date | None = None, to: date | None = None) -> RegulationIssue:
    return RegulationIssue(family="F1SR", season=2099, issue=label,
                           published_at=datetime(published.year, published.month, published.day,
                                                 tzinfo=UTC) if published else None,
                           effective_from=frm, effective_to=to, effective_date_status=status)


def test_select_issue_never_treats_publication_as_verified():
    i1, i2 = _issue("1", date(2099, 1, 1)), _issue("2", date(2099, 6, 1))
    assert select_issue([i2, i1], date(2099, 5, 31)) == (i1, "candidate")
    assert select_issue([i1, i2], date(2099, 6, 1)) == (i2, "candidate")
    assert select_issue([i2], date(2099, 3, 1)) == (i2, "candidate_later")
    assert select_issue([_issue("x", None)], date(2099, 3, 1)) == (None, "not_found")


def test_select_issue_verified_interval_is_half_open():
    v1 = _issue("1", date(2099, 1, 1), "verified", date(2099, 1, 10), date(2099, 6, 10))
    v2 = _issue("2", date(2099, 6, 1), "verified", date(2099, 6, 10), None)
    assert select_issue([v1, v2], date(2099, 6, 9)) == (v1, "resolved")
    assert select_issue([v1, v2], date(2099, 6, 10)) == (v2, "resolved")


# -- integration: decisions + regulations in the database ----------------------------------

class _BytesAdapter:
    name = "fia"

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files

    def discover(self, season: int) -> list[ManifestEntry]:
        return []

    def fetch(self, entry: ManifestEntry) -> FetchedDocument:
        return FetchedDocument(entry=entry, content=self.files[entry.source_url])


def _appl_pdf(path: Path) -> bytes:
    pdf = FPDF(format="A4")
    pdf.set_font("Helvetica", size=10)
    pdf.add_page()
    lines = ["CHAPTER IV - CODE OF DRIVING CONDUCT", "1. Observance of signals",
             "Drivers obey signals.", "2. Overtaking, car control and track limits",
             "a) A car alone may use the full width.", "b) Overtaking either side.",
             "c) Drivers must use the track.", "d) Causing a collision will be reported.",
             "CHAPTER V - OFFROAD"]
    for y, en in enumerate(lines):
        pdf.text(pdf.w / 2 + 5, 30 + y * 8, en)
    pdf.text(15, 280, STAMP)
    pdf.output(str(path))
    return path.read_bytes()


def test_ingest_regulations_and_resolve_links(db, fixture_copy, tmp_path):
    adapter = LocalAdapter(fixture_copy)
    ingest_entries(db, adapter, adapter.discover(), tmp_path / "raw", tmp_path / "proc")
    link = db.scalar(select(IncidentArticleLink).where(
        IncidentArticleLink.article_path == "ISC:AppL.IV.2(d)"))
    assert link.resolution_status == "not_ingested"  # no 2099 regulations yet
    dec = db.get(Decision, link.decision_id)
    decided = dec.decision_at.date()

    url = "https://www.fia.com/system/files/documents/synthetic_appl_2099.pdf"
    entry = ManifestEntry(
        source_url=url, title="Appendix L - synthetic 2099", adapter="fia", season=2099,
        doc_type="regulation", is_synthetic=True,
        published_at=datetime.combine(decided + timedelta(days=30), datetime.min.time(), UTC),
        extra={"family": "ISC:AppL", "layout": "appl", "issue": "2099"})
    files = {url: _appl_pdf(tmp_path / "appl.pdf")}
    _, stats = ingest_regulations(db, _BytesAdapter(files), [entry], tmp_path / "raw")
    assert stats.counts["parsed"] == 1, stats.issues

    issue = db.scalar(select(RegulationIssue))
    assert (issue.family, issue.issue, issue.effective_date_status) == ("ISC:AppL", "2099",
                                                                         "unverified")
    assert issue.effective_from is None
    art = db.scalar(select(Article).where(Article.article_path == "ISC:AppL.IV.2(d)"))
    assert art.text == "d) Causing a collision will be reported."
    span = db.scalar(select(EvidenceSpan).where(EvidenceSpan.record_type == "article",
                                                EvidenceSpan.record_id == art.id))
    assert span.page == 1 and span.excerpt == art.text

    db.refresh(link)
    # Only a version published after the decision exists: linked, and flagged as such.
    assert (link.article_id, link.resolution_status) == (art.id, "candidate_later")

    # Idempotent: same bytes, same parser version -> unchanged, same article ids.
    _, stats = ingest_regulations(db, _BytesAdapter(files), [entry], tmp_path / "raw")
    assert stats.counts["unchanged"] == 1
    assert db.scalar(select(Article.id).where(Article.article_path == "ISC:AppL.IV.2(d)")) == art.id

    # An earlier-published issue becomes the candidate for the decision date.
    issue.published_at = datetime.combine(decided - timedelta(days=1), datetime.min.time(), UTC)
    db.commit()
    counts = resolve_article_links(db)
    db.refresh(link)
    assert link.resolution_status == "candidate" and counts["candidate"] >= 1
