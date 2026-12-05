"""Deterministic classification of FIA document titles and incident text."""

from __future__ import annotations

import re

_DOC_NO = re.compile(r"^\s*Doc(?:ument)?\s*(\d+)\b", re.I)

# Order matters: first match wins.
_CATEGORY_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("unsafe_release", re.compile(r"unsafe(ly)?\s+release", re.I)),
    ("unsafe_rejoin", re.compile(r"unsafe(ly)?\s+re-?join|re-?join(ing|ed)?\s+(the\s+track\s+)?(in\s+an\s+)?unsafe", re.I)),
    ("collision", re.compile(r"collision|collid", re.I)),
    ("forcing_off_track", re.compile(r"forc(e|ed|ing)\s+(car\s*\d+|another\s+(car|driver))?\s*off", re.I)),
    ("leaving_track_advantage", re.compile(r"leaving\s+the\s+track|lasting\s+advantage|gain(ing|ed)?\s+(an?\s+)?advantage", re.I)),
    ("impeding", re.compile(r"imped", re.I)),
    ("change_of_direction", re.compile(r"change\s+of\s+direction", re.I)),
    ("instructions", re.compile(r"race\s+director'?s?\s+instruction", re.I)),
    ("unsafe_driving", re.compile(r"dangerous\s+driving|unsafe\s+condition|unnecessarily\s+slow", re.I)),
    ("pit_lane_speeding",re.compile(r"pit\s*lane\s+speed|speeding\s+in\s+the\s+pit", re.I)),
    ("track_limits", re.compile(r"track\s+limits", re.I)),
    ("yellow_flag", re.compile(r"yellow|flag", re.I)),
    ("safety_car", re.compile(r"safety\s+car|\bvsc\b|virtual\s+safety", re.I)),
    ("pit_lane", re.compile(r"pit\s*lane|pit\s+entry|pit\s+exit", re.I)),
    ("technical", re.compile(r"technical|parc\s+ferm|power\s+unit|\bpu\b|gearbox|weight|plank|skid", re.I)),
]

TARGET_CATEGORIES = frozenset(
    {"collision", "forcing_off_track", "leaving_track_advantage", "unsafe_rejoin", "impeding"}
)


def document_number(title: str | None) -> int | None:
    m = _DOC_NO.match(title or "")
    return int(m.group(1)) if m else None


def classify_doc_type(title: str | None) -> str:
    """Title-level type. Summons are allegations and are never treated as decisions."""
    t = (title or "").lower()
    if "summons" in t:
        return "summons"
    if re.search(r"\b(recall|recalled|withdrawn)\b", t):
        return "recall_notice"
    if re.search(r"\b(decision|infringement|offence)\b", t) and re.search(r"\bcars?\s*\d+", t):
        return "decision"
    if "classification" in t or "starting grid" in t or "championship points" in t:
        return "classification"
    if "scrutineering" in t or "parc ferm" in t or "pu elements" in t:
        return "technical"
    if "note" in t:
        return "notes"
    return "other"


def classify_category(*texts: str | None) -> str:
    joined = " ".join(t for t in texts if t)
    for name, pattern in _CATEGORY_RULES:
        if pattern.search(joined):
            return name
    return "other"
