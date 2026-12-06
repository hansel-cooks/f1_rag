"""Query understanding: venues, nicknames, codes, car numbers, fuzzy names, abbreviations."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.ask.names import fold, timing_code
from app.ask.router import analyse
from app.ask.terms import expand
from app.db.models import Driver, DriverAlias, Event

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def grid(db: Session) -> Session:
    for season, name in [(2025, "Monaco Grand Prix"), (2025, "British Grand Prix"),
                         (2025, "Austrian Grand Prix"), (2025, "São Paulo Grand Prix"),
                         (2024, "Monaco Grand Prix")]:
        slug = f"{season}-{fold(name).lower().replace(' ', '-')}"
        db.add(Event(id=slug, season=season, name=name, end_date=date(season, 6, 1)))
    drivers = [("Max Verstappen", 1), ("Charles Leclerc", 16), ("Nico Hulkenberg", 27),
               ("Alexander Albon", 23), ("Lance Stroll", 18), ("Mick Schumacher", 47),
               ("Ralf Schumacher", 11)]
    for full, number in drivers:
        did = full.lower().replace(" ", "-")
        db.add(Driver(id=did, full_name=full))
        db.add(DriverAlias(driver_id=did, season=2025 if number != 47 else 2022, alias=full,
                           car_number=number))
    db.add(DriverAlias(driver_id="ralf-schumacher", season=2022, alias="Ralf Schumacher",
                       car_number=47))  # invented clash: two drivers with car 47 in 2022
    db.commit()
    return db


def test_venues_countries_and_accents(grid):
    assert analyse(grid, "Track limits at Silverstone", season=2025).event_id == "2025-british-grand-prix"
    assert analyse(grid, "What happened in Austria?", season=2025).event_id == "2025-austrian-grand-prix"
    assert analyse(grid, "Sao Paulo decisions", season=2025).event_id == "2025-sao-paulo-grand-prix"
    assert analyse(grid, "Interlagos", season=2025).event_id == "2025-sao-paulo-grand-prix"
    s = analyse(grid, "Monte Carlo incidents")  # 2024 and 2025: ask, don't guess
    assert s.event_id is None and "name the season" in s.notes[0]


def test_drivers_by_nickname_first_name_code_and_car(grid):
    def drv(q: str, season: int | None = 2025) -> str | None:
        return analyse(grid, q, season=season).driver_id

    assert drv("Was the Hulk penalised?") == "nico-hulkenberg"
    assert drv("What did Alex do?") == "alexander-albon"
    assert drv("Did Charles get a penalty?") == "charles-leclerc"
    assert drv("Did VER get a penalty?") == "max-verstappen"
    assert drv("car 16 unsafe release") == "charles-leclerc"
    assert drv("penalty for #23") == "alexander-albon"
    # first names that are ordinary words count only when capitalised
    assert drv("Did Max get a penalty?") == "max-verstappen"
    assert drv("max penalty for a collision") is None
    assert drv("a lance of light") is None
    # shouting must not turn words into timing codes ("LEC", "VER" are fine; "HAD" etc. are not)
    assert analyse(grid, "WHAT HAPPENED AT SILVERSTONE").driver_id is None


def test_ambiguity_gives_a_note_not_a_guess(grid):
    s = analyse(grid, "Why was Schumacher penalised?")
    assert s.driver_id is None and "several drivers" in s.notes[0]
    assert analyse(grid, "Why was Mick Schumacher penalised?").driver_id == "mick-schumacher"
    s = analyse(grid, "car 47 in 2022")
    assert s.driver_id is None and "car 47" in s.notes[0]
    s = analyse(grid, "Verstappen and Leclerc collision", season=2025)
    assert s.driver_id is None and "several drivers named" in s.notes[0]


def test_fuzzy_misspellings_are_read_and_reported(grid):
    s = analyse(grid, "What happened to Verstapen at Silverstne?", season=2025)
    assert (s.driver_id, s.event_id) == ("max-verstappen", "2025-british-grand-prix")
    assert "read 'Verstapen' as Max Verstappen" in s.notes
    assert s.search_text.endswith("(British Grand Prix; Max Verstappen)")
    assert analyse(grid, "Leclrec penalty", season=2025).driver_id == "charles-leclerc"
    # unrelated words are not bent into names
    for q in ("unsafe release in the pit lane", "barman stroller", "collision at turn one"):
        s = analyse(grid, q, season=2025)
        assert (s.driver_id, s.event_id, s.notes) == (None, None, []), q


def test_known_event_not_indexed_is_not_fuzzy_matched(grid):
    s = analyse(grid, "Australian Grand Prix collisions", season=2025)
    assert s.event_id is None  # never read as "Austrian"
    assert s.notes == ["no indexed documents for the Australian Grand Prix 2025"]


def test_abbreviations_expand_for_search_only(grid):
    assert expand("DRS detection zone") == "DRS detection zone (driver adjustable bodywork)"
    assert expand("drs zone") == "drs zone (driver adjustable bodywork)"
    assert expand("vsc speed") == "vsc speed (virtual safety car)"
    assert expand("SC restart") == "SC restart (safety car)"
    assert expand("scrutineering, sc and pu") == "scrutineering, sc and pu"  # case-sensitive ones
    assert expand("VSC or virtual safety car") == "VSC or virtual safety car"
    s = analyse(grid, "When can DRS be used?")
    assert s.search_text == "When can DRS be used? (driver adjustable bodywork)"


def test_abbreviation_table_matches_the_browser_copy():
    backend = (REPO / "backend" / "app" / "ask" / "acronyms.json").read_text(encoding="utf-8")
    frontend = (REPO / "frontend" / "lib" / "acronyms.json").read_text(encoding="utf-8")
    assert json.loads(backend) == json.loads(frontend)


def test_timing_codes():
    assert timing_code("Nico Hülkenberg") == "HUL"
    assert timing_code("Max Verstappen") == "VER"
