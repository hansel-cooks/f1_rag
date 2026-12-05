from datetime import date, datetime

import pytest

from app.ingestion.parser import (
    classify_outcome,
    infringement_status,
    parse_article_refs,
    parse_decision,
    parse_event_dates,
    parse_penalties,
)

# Synthetic page text in the labelled layout (invented names, season 2099).
PAGE = """2099 SYNTHETIC TEST GRAND PRIX
10 - 12 July 2099
From The Stewards Document 7
To The Team Manager, Date 12 July 2099
Synthetic Racing Team A
Time 18:05
The Stewards have considered the following matter and determine the following:
No / Driver 91 - Test Driver Alpha
Competitor Synthetic Racing Team A
Time 14:05
Session Race
Fact Car 91 caused a collision with Car 92 in Turn 7 on Lap 12.
InfringementBreach of Appendix L, Chapter IV, Article 2 d) of the International Sporting
Code.
Decision 5 second time penalty.
1 penalty point (total of 1 for the 12 month period).
Reason Time of the session is not the decision time.
Decision making was straightforward.
Competitors are reminded that they have the right to appeal."""


def test_header_and_fields():
    r = parse_decision([PAGE])
    assert r.event_title.value == "2099 SYNTHETIC TEST GRAND PRIX"
    assert (r.event_start, r.event_end) == (date(2099, 7, 10), date(2099, 7, 12))
    assert r.document_no.value == "7"
    assert r.decision_at == datetime(2099, 7, 12, 18, 5)
    assert r.drivers == [(91, "Test Driver Alpha")]
    assert r.text("Time") == "14:05"
    assert r.text("Session") == "Race"
    assert r.other_cars == [92]
    assert (r.corner, r.lap) == ("Turn 7", 12)
    assert r.warnings == []


def test_label_words_inside_reason_do_not_split_fields():
    r = parse_decision([PAGE])
    assert r.text("Reason").startswith("Time of the session")
    assert "Decision making was straightforward." in r.text("Reason")
    assert r.text("Decision").startswith("5 second time penalty.")


def test_spans_point_at_page_text():
    r = parse_decision([PAGE])
    for label, f in r.fields.items():
        for s in f.spans:
            assert PAGE[s.start:s.end] == s.excerpt, label


def test_spans_split_across_pages():
    p1, p2 = PAGE.split("Decision making")
    r = parse_decision([p1, "Decision making" + p2])
    spans = r.fields["Reason"].spans
    assert [s.page for s in spans] == [1, 2]


def test_body_stops_at_boilerplate():
    r = parse_decision([PAGE])
    assert "appeal" not in r.text("Reason")


def test_missing_fields_stay_none():
    text = PAGE.replace("Session Race\n", "")
    r = parse_decision([text])
    assert r.text("Session") is None
    assert any("Session" in w for w in r.warnings)


@pytest.mark.parametrize("text,expected", [
    ("10 second time penalty.\n2 penalty points.", [("time_penalty", 10, "seconds"),
                                                    ("penalty_points", 2, "points")]),
    ("Drop of 3 grid positions for the next Race.", [("grid_drop", 3, "grid_positions")]),
    ("Drive-through penalty.", [("drive_through", None, None)]),
    ("Fine of €5,000.", [("fine", 5000, "EUR")]),
    ("Reprimand (Driving).", [("reprimand", None, None)]),
    ("No further action.", []),
    ("Disqualification from the Qualifying session.", [("disqualification", None, None)]),
])
def test_penalties(text, expected):
    got = [(p.penalty_type, p.value, p.unit) for p in parse_penalties(text)]
    assert got == expected


def test_outcomes_and_status():
    assert classify_outcome("No further action.", []) == "no_further_action"
    pens = parse_penalties("Reprimand (Driving).")
    assert classify_outcome("Reprimand (Driving).", pens) == "reprimand"
    assert classify_outcome("Something unusual.", []) == "other"
    assert infringement_status("Alleged breach of ...", "no_further_action") == "not_established"
    assert infringement_status("Breach of Article 1", "penalty") == "confirmed"
    assert infringement_status("Alleged breach", "other") == "alleged"


def test_article_refs():
    isc = parse_article_refs("Breach of Appendix L, Chapter IV, Article 2 d) of the ISC.")
    assert [r.article_path for r in isc] == ["ISC:AppL.IV.2(d)"]
    sr = parse_article_refs("Alleged breach of Article 33.4 of the F1 Sporting Regulations.")
    assert [(r.reference_type, r.article_path) for r in sr] == [("alleged_breach", "F1SR:33.4")]
    unknown = parse_article_refs("Breach of the rules.")
    assert unknown[0].article_path is None
    assert parse_article_refs(None) == []


@pytest.mark.parametrize("line,start,end", [
    ("27 - 29 June 2025", date(2025, 6, 27), date(2025, 6, 29)),
    ("30 May - 01 June 2025", date(2025, 5, 30), date(2025, 6, 1)),
    ("30 Dec - 01 Jan 2026", date(2025, 12, 30), date(2026, 1, 1)),
    ("no dates here", None, None),
])
def test_event_dates(line, start, end):
    assert parse_event_dates(line) == (start, end)


def test_lowercase_turn_and_car_are_extracted():
    text = PAGE.replace("Car 91 caused a collision with Car 92 in Turn 7 on Lap 12.",
                        "Car 91 unnecessarily impeded car 46 in turn 13.")
    r = parse_decision([text])
    assert r.corner == "Turn 13"
    assert r.other_cars == [46]


def test_missing_time_is_not_a_review_trigger():
    r = parse_decision([PAGE.replace("Time 14:05\n", "")])
    assert r.text("Time") is None
    assert r.warnings == []


def test_competitor_fine_recipient():
    pens = parse_penalties("The competitor (Synthetic Racing Team A) is fined €7,500.")
    assert [(p.penalty_type, p.value, p.unit, p.recipient) for p in pens] == [
        ("fine", 7500.0, "EUR", "competitor")]
    assert parse_penalties("5 second time penalty.")[0].recipient == "driver"


@pytest.mark.parametrize("raw,expected", [
    ("7,500", 7500.0), ("7.500", 7500.0), ("7.500.", 7500.0), ("25,000.00", 25000.0),
    ("10", 10.0), ("1.2.3.4", None),
])
def test_parse_amount(raw, expected):
    from app.ingestion.parser import parse_amount
    assert parse_amount(raw) == expected


def test_european_thousands_fine():
    pens = parse_penalties("A fine of €7.500.")
    assert [(p.penalty_type, p.value) for p in pens] == [("fine", 7500.0)]
