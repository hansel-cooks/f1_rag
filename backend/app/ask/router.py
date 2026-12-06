"""Deterministic question analysis: season, event, driver and article references.

Names are matched only against what the database knows (app/ask/names.py adds venues,
nicknames, timing codes, car numbers and fuzzy matching of misspellings), never guessed.
Ambiguous matches are dropped with a note, so a filter is applied only when the question
clearly points at one event or driver. The search text gets abbreviations spelled out
(app/ask/terms.py) and fuzzy-corrected names appended.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ask.names import (
    CIRCUITS,
    NICKNAMES,
    Lexicon,
    Target,
    car_numbers,
    event_core,
    first_name_key,
    fold,
    timing_code,
)
from app.ask.terms import expansions
from app.db.models import Driver, DriverAlias, Event
from app.retrieval.search import query_article_paths

_YEAR = re.compile(r"\b(19[5-9]\d|20\d{2})\b")


@dataclass
class QuestionScope:
    season: int | None = None
    event_id: str | None = None
    event_name: str | None = None
    event_end: date | None = None
    driver_id: str | None = None
    driver_name: str | None = None
    article_paths: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    corrected: list[str] = field(default_factory=list)  # names read through fuzzy matching
    search_text: str = ""  # the question plus expansions and corrected names, for retrieval


def analyse(db: Session, question: str, season: int | None = None,
            include_synthetic: bool = False) -> QuestionScope:
    scope = QuestionScope(season=season, article_paths=query_article_paths(question))
    if scope.season is None:
        years = {int(y) for y in _YEAR.findall(question)}
        if len(years) == 1:
            scope.season = years.pop()
        elif len(years) > 1:
            scope.notes.append("the question names several seasons; no season filter applied")

    _match_event(db, question, scope, include_synthetic)
    _match_driver(db, question, scope)
    extra = scope.corrected + expansions(question)
    scope.search_text = f"{question} ({'; '.join(extra)})" if extra else question
    return scope


def _match_event(db: Session, question: str, scope: QuestionScope, include_synthetic: bool) -> None:
    q = select(Event)
    if not include_synthetic:
        q = q.where(Event.is_synthetic.is_(False))
    if scope.season is not None:
        q = q.where(Event.season == scope.season)
    events = {e.id: e for e in db.scalars(q)}
    lex = Lexicon()
    present = set()
    for e in events.values():
        t = Target(e.id, f"{e.name} {e.season}")
        name = fold(e.name)
        present.add(name.lower())
        lex.add(t, name, fuzzy=False)  # full names share "Grand Prix": fuzzy on the core only
        if core := event_core(name):
            lex.add(t, core)
        for alias in CIRCUITS.get(name, ()):
            lex.add(t, alias)
    for name, aliases in CIRCUITS.items():
        if name.lower() not in present:
            for text in (name, event_core(name), *aliases):
                lex.add_absent(name, text)
    res = lex.match(question, "event is ambiguous ({names}); name the season")
    scope.notes += res.notes
    scope.notes += [f"no indexed documents for the {n}{f' {scope.season}' if scope.season else ''}"
                    for n in res.absent]
    if len(res.ids) == 1:
        ev = events[res.ids[0]]
        scope.event_id, scope.event_name, scope.event_end = ev.id, ev.name, ev.end_date
        scope.season = scope.season or ev.season
        scope.corrected += [ev.name for _ in res.corrected]
    elif len(res.ids) > 1:
        scope.notes.append("several events named; decisions are not filtered by event")


def _match_driver(db: Session, question: str, scope: QuestionScope) -> None:
    drivers = list(db.scalars(select(Driver)))
    aliases = list(db.scalars(select(DriverAlias)))
    if scope.season is not None:
        in_season = {a.driver_id for a in aliases if a.season == scope.season}
        if in_season:
            drivers = [d for d in drivers if d.id in in_season]
            aliases = [a for a in aliases if a.season == scope.season]
    lex = Lexicon()
    by_first: dict[str, set[str]] = {}
    for d in drivers:
        t = Target(d.id, d.full_name)
        lex.add(t, d.full_name)
        parts = fold(d.full_name).split()
        if len(parts[-1]) >= 4:
            lex.add(t, parts[-1])
        by_first.setdefault(parts[0], set()).add(d.id)
        for nick in NICKNAMES.get(d.full_name, ()):
            lex.add(t, nick)
        if code := timing_code(d.full_name):
            lex.add(t, code, case_sensitive=True, fuzzy=False)
    names = {d.id: d for d in drivers}
    for first, ids in by_first.items():
        if len(ids) == 1:  # a first name shared by two drivers is no clue
            text, cs = first_name_key(first)
            lex.add(lex.targets[next(iter(ids))], text, case_sensitive=cs, fuzzy=False)
    res = lex.match(question, "the name matches several drivers ({names}); no driver filter")
    scope.notes += res.notes
    found = list(res.ids)
    for n in car_numbers(question):
        ids = {a.driver_id for a in aliases if a.car_number == n}
        if len(ids) == 1:
            found += [i for i in ids if i not in found]
        elif ids:
            scope.notes.append(f"car {n} was driven by several drivers; name the season or driver")
    if len(found) == 1:
        drv = names.get(found[0])
        if drv is not None:
            scope.driver_id, scope.driver_name = drv.id, drv.full_name
            scope.corrected += [drv.full_name for _ in res.corrected]
    elif len(found) > 1:
        scope.notes.append("several drivers named; decisions are not filtered by driver")
