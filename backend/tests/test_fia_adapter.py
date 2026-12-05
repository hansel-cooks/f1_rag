"""FIA HTML parsing on a SYNTHETIC page that mirrors the document-row markup."""

from datetime import datetime

from app.ingestion.adapters.fia import (
    FIA_LABELLED_CET,
    find_event_urls,
    find_season_url,
    parse_event_page,
    parse_published,
)

SEASON_HTML = """<select>
<option value="/documents/championships/f1-14">SEASON 2099</option>
<option value="/documents/championships/f1-14/season/season-2098-1">SEASON 2098</option>
</select><select>
<option value="0">Event</option>
<option value="/documents/championships/f1-14/season/season-2099-2/event/Synthetic%20GP">Synthetic GP</option>
</select>"""

EVENT_HTML = """<ul>
<li class="document-row key-2"><div><a href="/system/files/decision-document/synthetic_doc_2.pdf">
<div class="title"><div class="field-item">Doc 2 - Infringement - Car 91 - Causing a collision with Car 92</div></div>
<div class="published"><span class="date-display-single">12.07.99 18:05</span> CET</div></a></div></li>
<li class="document-row key-1"><div><a href="/system/files/decision-document/synthetic_doc_1.pdf">
<div class="title"><div class="field-item">Doc 1 - Summons - Car 91 - Alleged causing a collision</div></div>
<div class="published"><span class="date-display-single">12.07.99 17:00</span> CET</div></a></div></li>
<li class="document-row"><div><a href="/somewhere/not-a-pdf">x</a></div></li>
</ul>"""

BASE = "https://www.fia.com/documents/championships/f1-14"


def test_season_and_event_links_come_from_html():
    assert find_season_url(SEASON_HTML, 2098, BASE).endswith("season-2098-1")
    assert find_season_url(SEASON_HTML, 1990, BASE) is None
    events = find_event_urls(SEASON_HTML, BASE)
    assert events == [("Synthetic GP",
                       "https://www.fia.com/documents/championships/f1-14/season/season-2099-2/event/Synthetic%20GP")]


def test_event_rows():
    rows = parse_event_page(EVENT_HTML, BASE, 2099, "Synthetic GP")
    assert len(rows) == 2
    dec, summ = rows
    assert dec.source_url == "https://www.fia.com/system/files/decision-document/synthetic_doc_2.pdf"
    assert dec.document_no == 2 and dec.doc_type == "decision"
    assert dec.category_hint == "collision"
    assert summ.doc_type == "summons"
    assert dec.published_at == datetime(2099, 7, 12, 18, 5, tzinfo=FIA_LABELLED_CET)
    assert dec.extra["published_raw"] == "12.07.99 18:05"


def test_published_parse_missing():
    assert parse_published("") is None
