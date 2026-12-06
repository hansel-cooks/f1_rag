"""Follow-up questions in a conversation, resolved without a language model.

The browser keeps the conversation and sends the previous questions (never the answers) with
each new one; the server stores nothing. A question counts as a follow-up when it refers back
("why was he penalised?", "and the appeal?", "what about Leclerc?"): an opener such as
"and"/"what about", "that incident" and the like, a pronoun or a trailing "it" in a short
question, or hardly any words of its own once names and question words are set aside. A
self-contained question ("DRS detection zone") starts afresh even inside a conversation.

For a follow-up, the season, event and driver it does not name are carried over from the
earlier turns (each turn resolved the same way, so chains work), the previous question is
added to the search text, and the browser's vector of "previous question + this question" is
used. The caller reports what was carried over, so a wrong guess is visible and the user can
start a new conversation.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from app.ask.names import CIRCUITS, fold
from app.ask.router import QuestionScope
from app.retrieval.lexical import tokenize

MAX_TURNS = 4
# A pronoun or a trailing "it" refers back only in a short question: "Can a driver leave his
# car on the track after a crash?" (5 words of its own) or "When may a driver rejoin the track
# after leaving it?" (4) stand alone; "Did he gain an advantage by leaving the track?" (4) and
# "What is the penalty for exceeding it?" (2) do not.
MAX_OWN_WORDS_WITH_PRONOUN = 4
MAX_OWN_WORDS_WITH_TRAILING = 3

_OPENER = re.compile(r"^\W*(and|but|so|also|then|what about|how about|what if|same for|"
                     r"what else|anything else)\b", re.I)
_PRONOUN = re.compile(r"\b(he|him|his|she|her|they|them|their|himself|herself)\b", re.I)
# "he", "him", "they" point at someone named earlier, at any length ("Did he gain an advantage
# by overtaking Tsunoda off track?"), unless the question has its own generic antecedent
# ("When may a driver rejoin after he leaves the track?"). Possessives ("his car") do not.
_PERSON = re.compile(r"\b(he|him|she|they|them|himself|herself)\b", re.I)
_ANTECEDENT = re.compile(r"\b(a|an|any|another|the other|each|every)\s+(driver|car|competitor|team|"
                         r"rival)\b|\b(drivers|cars|competitors|teams)\b", re.I)
_POINTER = re.compile(r"\b(that|this|those|these|the same)\s+(incident|decision|penalty|penalties|"
                      r"rule|rules|article|case|crash|collision|move|one|driver|race|event|session|"
                      r"lap|corner|turn|time|appeal|investigation)\b", re.I)
_TRAILING = re.compile(r"\b(that|this|it|there)\W*$", re.I)
# words that carry no topic of their own in a follow-up
_GENERIC = frozenset(tokenize("what why how who which whose whom happen happened happens "
                              "about else more explain tell me detail details then really get "
                              "got exactly also instead case so ok okay please he him his she "
                              "her they them their himself herself it its that this there"))
_NOTE_SEVERAL_EVENTS = ("event is ambiguous", "several events")
_NOTE_SEVERAL_DRIVERS = ("several drivers", "matches several drivers", "was driven by several")


def _own_words(question: str, scope: QuestionScope) -> list[str]:
    """Topic words of the question itself: not names, question words or numbers."""
    named = [scope.event_name or "", scope.driver_name or "",
             *CIRCUITS.get(fold(scope.event_name or ""), ())]
    names = set(tokenize(" ".join(named)))
    return [t for t in tokenize(fold(question)) if t not in _GENERIC and t not in names
            and not t[0].isdigit()]


def is_followup(question: str, scope: QuestionScope) -> bool:
    if _OPENER.search(question) or _POINTER.search(question):
        return True
    antecedent = bool(_ANTECEDENT.search(question))  # "a driver ... he": refers inside
    if _PERSON.search(question) and not antecedent:
        return True
    own = len(_own_words(question, scope))
    if _PRONOUN.search(question) and not antecedent:
        return own <= MAX_OWN_WORDS_WITH_PRONOUN
    if _TRAILING.search(question):
        return own <= MAX_OWN_WORDS_WITH_TRAILING
    return own <= 1


@dataclass
class FollowUp:
    active: bool = False
    previous: str = ""  # the previous question, used as search context
    kept: list[str] = field(default_factory=list)  # labels carried over, for the note


def _has_note(scope: QuestionScope, markers: tuple[str, ...]) -> bool:
    return any(m in n for n in scope.notes for m in markers)


def inherit(cur: QuestionScope, prev: QuestionScope, question: str) -> list[str]:
    """Copy what ``cur`` does not name from ``prev``; returns labels of what was kept.

    A question naming a new driver keeps the event only when it is phrased as a continuation
    ("what about Leclerc?") or says "he", "his" etc.; one naming a new event keeps the driver
    only when it says "he" etc. ("what did he do at Monza?"), not for "what happened at
    Monza?". "Did he overtake Tsunoda?" is about the earlier driver: "he" is that driver and
    Tsunoda the other party (the driver filter matches any participant of a decision)."""
    kept: list[str] = []
    pronoun = bool(_PRONOUN.search(question))
    keep_event = (cur.driver_id is None or pronoun
                  or bool(_OPENER.search(question) or _POINTER.search(question)))
    keep_driver = cur.event_id is None or pronoun
    if pronoun and prev.driver_id and cur.driver_id and cur.driver_id != prev.driver_id:
        cur.driver_id = None  # "he" is the earlier driver; the named one is the other party
    if (keep_event and cur.event_id is None and prev.event_id
            and not _has_note(cur, _NOTE_SEVERAL_EVENTS)):
        cur.event_id, cur.event_name, cur.event_end = prev.event_id, prev.event_name, prev.event_end
        kept.append(f"{prev.event_name}{f' {prev.season}' if prev.season else ''}")
        cur.season = cur.season or prev.season
    if cur.season is None and prev.season is not None:
        cur.season = prev.season
        if not kept:
            kept.append(f"season {prev.season}")
    if (keep_driver and cur.driver_id is None and prev.driver_id
            and not _has_note(cur, _NOTE_SEVERAL_DRIVERS)):
        cur.driver_id, cur.driver_name = prev.driver_id, prev.driver_name
        kept.append(str(prev.driver_name))
    return kept


def resolve(question: str, scope: QuestionScope, history: list[str],
            analyse: Callable[[str], QuestionScope]) -> FollowUp:
    """Resolve ``question`` (already analysed into ``scope``) against earlier questions,
    oldest first. ``scope`` is updated in place with anything carried over."""
    history = [h for h in history if h.strip()][-MAX_TURNS:]
    if not history or not is_followup(question, scope):
        return FollowUp()
    prev: QuestionScope | None = None
    for h in history:  # each earlier turn resolved the same way, so chains carry through
        s = analyse(h)
        if prev is not None and is_followup(h, s):
            inherit(s, prev, h)
        prev = s
    assert prev is not None
    names_own = bool(scope.event_id or scope.driver_id)
    kept = inherit(scope, prev, question)
    refers = any(p.search(question) for p in (_OPENER, _POINTER, _PRONOUN, _TRAILING))
    if names_own and not kept and not refers:
        return FollowUp()  # "What happened at Monza?": a new topic, not a continuation
    return FollowUp(active=True, previous=history[-1], kept=kept)
