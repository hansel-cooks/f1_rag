"""Deterministic question analysis: season, event, driver and article references.

Names are matched only against what the database knows (event names, drivers' full names and
unambiguous surnames), never guessed. Ambiguous matches are dropped with a note, so a filter
is applied only when the question clearly points at one event or driver.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Driver, Event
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


def _contains(text: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text, re.I) is not None


def _event_keys(name: str) -> list[str]:
    """'Monaco Grand Prix' -> ['Monaco Grand Prix', 'Monaco']; 'Mexico City Grand Prix' -> also
    'Mexico City'. Keys shorter than 4 letters are not used on their own."""
    keys = [name]
    core = re.sub(r"\b(Grand Prix|GP)\b", "", name, flags=re.I).strip()
    if core and core != name and len(core) >= 4:
        keys.append(core)
    return keys


def analyse(db: Session, question: str, season: int | None = None,
            include_synthetic: bool = False) -> QuestionScope:
    scope = QuestionScope(season=season, article_paths=query_article_paths(question))
    if scope.season is None:
        years = {int(y) for y in _YEAR.findall(question)}
        if len(years) == 1:
            scope.season = years.pop()
        elif len(years) > 1:
            scope.notes.append("the question names several seasons; no season filter applied")

    q = select(Event)
    if not include_synthetic:
        q = q.where(Event.is_synthetic.is_(False))
    if scope.season is not None:
        q = q.where(Event.season == scope.season)
    events = [e for e in db.scalars(q) if any(_contains(question, k) for k in _event_keys(e.name))]
    if len(events) == 1:
        ev = events[0]
        scope.event_id, scope.event_name, scope.event_end = ev.id, ev.name, ev.end_date
        scope.season = scope.season or ev.season
    elif len(events) > 1:
        names = sorted({f"{e.name} {e.season}" for e in events})
        scope.notes.append(f"event is ambiguous ({', '.join(names)}); name the season")

    drivers = list(db.scalars(select(Driver)))
    full = [d for d in drivers if _contains(question, d.full_name)]
    if not full:
        by_surname: dict[str, list[Driver]] = {}
        for d in drivers:
            surname = d.full_name.split()[-1]
            if len(surname) >= 4:
                by_surname.setdefault(surname.lower(), []).append(d)
        for surname, ds in by_surname.items():
            if _contains(question, surname):
                if len(ds) == 1:
                    full.append(ds[0])
                else:
                    scope.notes.append(f"surname '{surname}' matches several drivers; no driver filter")
    if len(full) == 1:
        scope.driver_id, scope.driver_name = full[0].id, full[0].full_name
    elif len(full) > 1:
        scope.notes.append("several drivers named; decisions are not filtered by driver")
    return scope
