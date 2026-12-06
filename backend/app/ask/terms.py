"""Abbreviation expansion for search text ("DRS" -> "driver adjustable bodywork").

The regulations spell things out ("adjustable bodywork", never "DRS"), so a question using the
common abbreviation finds little by keywords or meaning. The search text gets the full form
appended in brackets; the question itself is unchanged (it is what the model sees and what
answers are checked against).

The table is acronyms.json, shared with the browser (frontend/lib/acronyms.ts embeds the same
expanded text), so the query vector and the keyword search see the same words. Keep the two
implementations and the two JSON copies identical (tests/test_query_understanding.py).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

_TABLE = Path(__file__).with_name("acronyms.json")


@dataclass(frozen=True)
class Entry:
    abbr: tuple[str, ...]
    full: str
    anycase: bool  # the abbreviation is no ordinary word, so "drs" counts as well as "DRS"


def _pattern(form: str, anycase: bool = False) -> re.Pattern[str]:
    # Upper-case forms ("SC", "PU") are matched case-sensitively, so "sc" or "pu" in ordinary
    # text never counts, unless the entry says "anycase"; other forms ignore case. Whole words.
    upper = form.upper() == form and any(c.isalpha() for c in form)
    flags = 0 if upper and not anycase else re.I
    return re.compile(rf"(^|[^A-Za-z0-9]){re.escape(form)}($|[^A-Za-z0-9])", flags)


@lru_cache
def entries() -> tuple[Entry, ...]:
    data = json.loads(_TABLE.read_text(encoding="utf-8"))
    return tuple(Entry(tuple(e["abbr"]), e["full"], bool(e.get("anycase", False)))
                 for e in data["entries"])


def expansions(text: str) -> list[str]:
    extra: list[str] = []
    for e in entries():
        has_abbr = any(_pattern(a, e.anycase).search(text) for a in e.abbr)
        if has_abbr and not _pattern(e.full).search(text):
            extra.append(e.full)
    return list(dict.fromkeys(extra))


def expand(text: str) -> str:
    """'DRS zone rules' -> 'DRS zone rules (driver adjustable bodywork)'."""
    extra = expansions(text)
    return f"{text} ({'; '.join(extra)})" if extra else text
