"""Name matching for question analysis: events, circuits, drivers, nicknames, car numbers.

Everything resolves to an event or driver the database already holds; the tables below only
add other ways of writing them (venue and country names, nicknames). Order of trust:

1. exact phrases (accents ignored): event names, venues, full names, unambiguous surnames and
   first names, nicknames, timing codes ("VER", upper case only) and car numbers ("car 44");
2. only for what found nothing exactly: a fuzzy match (RapidFuzz) of 1-3 word spans against
   names of 5+ letters, same first letter, ratio >= FUZZY_MIN, and a clear winner.

A phrase that fits several targets is never guessed: the caller gets a note instead
(clarification only when ambiguous). Fuzzy readings are reported as notes too.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field

from rapidfuzz import fuzz

FUZZY_MIN = 85.0
FUZZY_MARGIN = 3.0  # a fuzzy winner must beat the next target by this much
MIN_FUZZY_LEN = 5

# Other names for each event's venue or country. Only events present in the database are used.
CIRCUITS: dict[str, tuple[str, ...]] = {
    "Abu Dhabi Grand Prix": ("Yas Marina",),
    "Australian Grand Prix": ("Australia", "Melbourne", "Albert Park"),
    "Austrian Grand Prix": ("Austria", "Red Bull Ring", "Spielberg"),
    "Azerbaijan Grand Prix": ("Baku",),
    "Bahrain Grand Prix": ("Sakhir",),
    "Belgian Grand Prix": ("Belgium", "Spa", "Spa-Francorchamps"),
    "British Grand Prix": ("Silverstone", "Britain", "Great Britain"),
    "Canadian Grand Prix": ("Canada", "Montreal", "Gilles Villeneuve"),
    "Chinese Grand Prix": ("China", "Shanghai"),
    "Dutch Grand Prix": ("Netherlands", "Holland", "Zandvoort"),
    "Emilia Romagna Grand Prix": ("Imola",),
    "Hungarian Grand Prix": ("Hungary", "Hungaroring", "Budapest"),
    "Italian Grand Prix": ("Italy", "Monza"),
    "Japanese Grand Prix": ("Japan", "Suzuka"),
    "Las Vegas Grand Prix": ("Vegas",),
    "Mexico City Grand Prix": ("Mexico", "Mexican Grand Prix", "Hermanos Rodriguez"),
    "Miami Grand Prix": (),
    "Monaco Grand Prix": ("Monte Carlo", "Monte-Carlo"),
    "Qatar Grand Prix": ("Lusail", "Losail"),
    "Saudi Arabian Grand Prix": ("Saudi Arabia", "Saudi", "Jeddah"),
    "Singapore Grand Prix": ("Marina Bay",),
    "Spanish Grand Prix": ("Spain", "Barcelona", "Catalunya"),
    "Sao Paulo Grand Prix": ("Interlagos", "Brazil", "Brazilian Grand Prix"),
    "United States Grand Prix": ("Austin", "COTA", "Circuit of the Americas", "USGP", "US Grand Prix"),
}

# Common nicknames and longer forms, by the driver's name as stored.
NICKNAMES: dict[str, tuple[str, ...]] = {
    "Nico Hulkenberg": ("Hulk",),
    "Alexander Albon": ("Alex Albon", "Alex"),
    "Oliver Bearman": ("Ollie Bearman", "Ollie"),
    "Kimi Antonelli": ("Andrea Kimi Antonelli",),
    "Carlos Sainz": ("Carlos Sainz Jr",),
    "Sergio Perez": ("Checo",),
    "Daniel Ricciardo": ("Danny Ric",),
}

# First names that are also ordinary words: matched only when capitalised ("Max", not "max").
_COMMON_WORDS = frozenset({"max", "lance", "jack", "will", "mark", "may", "grace", "bob", "frank"})

_WORD = re.compile(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*")
_CAR = re.compile(r"(?i)\bcar\s*(?:number\s*|no\.?\s*|#\s*)?(\d{1,2})\b|(?<![\w#])#(\d{1,2})\b")


def fold(text: str) -> str:
    """Strip accents ("São Paulo" -> "Sao Paulo", "Hülkenberg" -> "Hulkenberg")."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


@dataclass(frozen=True)
class Key:
    text: str  # folded
    case_sensitive: bool = False


@dataclass
class Target:
    id: str
    label: str  # shown in notes, e.g. "Monaco Grand Prix 2025" or "Max Verstappen"


@dataclass
class MatchResult:
    ids: list[str] = field(default_factory=list)  # matched targets, in order found
    notes: list[str] = field(default_factory=list)
    corrected: list[str] = field(default_factory=list)  # labels read through fuzzy matching
    absent: list[str] = field(default_factory=list)  # known names with nothing indexed


def _contains(text: str, key: Key) -> bool:
    flags = 0 if key.case_sensitive else re.I
    return re.search(rf"(?<![\w-]){re.escape(key.text)}(?![\w-])", text, flags) is not None


def _spans(text: str, n: int) -> Iterable[str]:
    words = _WORD.findall(text)
    for i in range(len(words) - n + 1):
        yield " ".join(words[i:i + n])


class Lexicon:
    """Keys -> targets for one kind of thing (events or drivers)."""

    def __init__(self) -> None:
        self.targets: dict[str, Target] = {}
        self.keys: dict[Key, set[str]] = {}
        self.fuzzy: set[Key] = set()
        self.absent: dict[Key, str] = {}  # known names not in the data: never fuzzy-read as others

    def add(self, target: Target, text: str, *, case_sensitive: bool = False,
            fuzzy: bool = True) -> None:
        self.targets[target.id] = target
        key = Key(fold(text).strip(), case_sensitive)
        if not key.text:
            return
        self.keys.setdefault(key, set()).add(target.id)
        if fuzzy and not case_sensitive and len(key.text.replace(" ", "")) >= MIN_FUZZY_LEN:
            self.fuzzy.add(key)

    def add_absent(self, label: str, text: str) -> None:
        key = Key(fold(text).strip())
        if key.text and key not in self.keys:
            self.absent[key] = label

    def match(self, question: str, ambiguous_note: str) -> MatchResult:
        """``ambiguous_note`` is formatted with ``{names}`` (labels of the clashing targets)."""
        text = fold(question)
        letters = [c for c in text if c.isalpha()]
        shouting = bool(letters) and sum(c.isupper() for c in letters) > len(letters) / 2
        res = MatchResult()
        clashes: list[set[str]] = []
        for key, ids in self.keys.items():
            if key.case_sensitive and shouting:
                continue  # "WHAT HAD..." must not read as a timing code
            if _contains(text, key):
                if len(ids) == 1:
                    res.ids += [i for i in ids if i not in res.ids]
                else:
                    clashes.append(ids)
        for ids in clashes:
            if not ids & set(res.ids):  # "Mick Schumacher" settles a bare "Schumacher"
                res.notes.append(ambiguous_note.format(names=self._names(ids)))
        res.absent = sorted({lb for key, lb in self.absent.items() if _contains(text, key)})
        if not res.ids and not clashes and not res.absent:
            self._fuzzy(text, res, ambiguous_note)
        return res

    def _fuzzy(self, text: str, res: MatchResult, ambiguous_note: str) -> None:
        best: dict[str, tuple[float, str]] = {}
        for key in self.fuzzy:
            n = key.text.count(" ") + 1
            for span in _spans(text, n):
                s, k = span.lower(), key.text.lower()
                # "stroller" is another word, not a misspelt "Stroll"
                if len(s.replace(" ", "")) < MIN_FUZZY_LEN or s[0] != k[0] or s.startswith(k):
                    continue
                score = fuzz.ratio(s, k)
                if score >= FUZZY_MIN:
                    for tid in self.keys[key]:
                        if score > best.get(tid, (0.0, ""))[0]:
                            best[tid] = (score, span)
        if not best:
            return
        ranked = sorted(best.items(), key=lambda kv: -kv[1][0])
        top_id, (top, span) = ranked[0]
        rivals = {tid for tid, (s, _) in ranked if s > top - FUZZY_MARGIN}
        if len(rivals) > 1:
            res.notes.append(ambiguous_note.format(names=self._names(rivals)))
            return
        label = self.targets[top_id].label
        res.ids.append(top_id)
        res.corrected.append(label)
        res.notes.append(f"read '{span}' as {label}")

    def _names(self, ids: Iterable[str]) -> str:
        return ", ".join(sorted(self.targets[i].label for i in ids))


def event_core(name: str) -> str:
    """'Monaco Grand Prix' -> 'Monaco'; '' when nothing useful is left."""
    core = re.sub(r"\b(Grand Prix|GP)\b", "", name, flags=re.I).strip()
    return core if core != name and len(core) >= 4 else ""


def car_numbers(question: str) -> list[int]:
    return [int(a or b) for a, b in _CAR.findall(question)]


def first_name_key(first: str) -> tuple[str, bool]:
    """(text, case_sensitive) for a driver's first name."""
    return first, first.lower() in _COMMON_WORDS


def timing_code(full_name: str) -> str:
    """The three-letter timing code: first three letters of the surname, upper case."""
    letters = re.sub(r"[^A-Za-z]", "", fold(full_name.split()[-1]))
    return letters[:3].upper() if len(letters) >= 3 else ""
