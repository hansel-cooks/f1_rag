"""Deterministic parser for FIA Stewards' decision documents.

FIA decisions use a labelled layout (No / Driver, Competitor, Time, Session, Fact,
Infringement, Decision, Reason). The parser reads text per page with pdfplumber, finds the
labels in their fixed order, and records a page/offset span for every field it extracts, so
each value can be traced back to the PDF.

Nothing here guesses. A field that is not printed stays None, and the validator decides
whether the record is complete enough to keep or must be quarantined.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime

import pdfplumber

PARSER_VERSION = "decision-v4"  # bump whenever parsed/validated output changes

LABELS = ["No / Driver", "Competitor", "Time", "Session", "Fact", "Infringement", "Decision",
          "Reason"]
OPTIONAL_LABELS = frozenset({"Time"})
_LABEL_RE = {lab: re.compile(rf"^{re.escape(lab)}(?=\s|[A-Z]|$)\s*") for lab in LABELS}
_BOILERPLATE = re.compile(r"^Competitors are reminded|^Decisions of the Stewards are taken", re.M)
_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"], start=1)}


@dataclass
class Span:
    page: int  # 1-based
    start: int  # offsets into that page's extracted text
    end: int
    excerpt: str


@dataclass
class Field:
    value: str
    spans: list[Span]


@dataclass
class PenaltyComponent:
    penalty_type: str
    value: float | None
    unit: str | None
    raw_text: str
    recipient: str = "driver"  # driver | competitor (e.g. a fine on the team)


@dataclass
class ArticleRef:
    reference_type: str  # alleged_breach | breach
    reference_text: str
    article_path: str | None


@dataclass
class ParsedDecision:
    parser_version: str
    page_texts: list[str]
    event_title: Field | None = None
    event_start: date | None = None
    event_end: date | None = None
    document_no: Field | None = None
    decision_date: date | None = None
    decision_time: str | None = None
    drivers: list[tuple[int, str]] = field(default_factory=list)  # (car number, name)
    fields: dict[str, Field] = field(default_factory=dict)  # label -> field
    other_cars: list[int] = field(default_factory=list)
    corner: str | None = None
    lap: int | None = None
    outcome: str | None = None
    infringement_status: str | None = None
    penalties: list[PenaltyComponent] = field(default_factory=list)
    article_refs: list[ArticleRef] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def decision_at(self) -> datetime | None:
        if self.decision_date is None:
            return None
        if self.decision_time:
            h, m = (int(x) for x in self.decision_time.split(":"))
            return datetime(self.decision_date.year, self.decision_date.month,
                            self.decision_date.day, h, m)
        return datetime(self.decision_date.year, self.decision_date.month, self.decision_date.day)

    def text(self, label: str) -> str | None:
        f = self.fields.get(label)
        return f.value if f else None


# -- text extraction ------------------------------------------------------------------------

def extract_pages(pdf_bytes: bytes) -> list[str]:
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        return [(p.extract_text() or "") for p in pdf.pages]


class _Doc:
    """Concatenated page text with a map back to (page, local offset)."""

    def __init__(self, pages: list[str]) -> None:
        self.pages = pages
        self.starts: list[int] = []
        parts: list[str] = []
        pos = 0
        for p in pages:
            self.starts.append(pos)
            parts.append(p)
            pos += len(p) + 1
        self.text = "\n".join(parts)

    def spans(self, start: int, end: int) -> list[Span]:
        out: list[Span] = []
        for i, ps in enumerate(self.starts):
            pe = ps + len(self.pages[i])
            s, e = max(start, ps), min(end, pe)
            if s < e:
                out.append(Span(i + 1, s - ps, e - ps, self.pages[i][s - ps:e - ps]))
        return out

    def field(self, start: int, end: int) -> Field:
        raw = self.text[start:end]
        lead = len(raw) - len(raw.lstrip())
        trail = len(raw.rstrip())
        start, end = start + lead, start + trail
        return Field(_clean(self.text[start:end]), self.spans(start, end))


def _clean(s: str) -> str:
    return re.sub(r"[ \t]*\n[ \t]*", "\n", s).strip()


def _flat(s: str | None) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


# -- header ---------------------------------------------------------------------------------

def _parse_day_month_year(s: str) -> date | None:
    m = re.match(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", s.strip())
    if not m or m.group(2).lower() not in _MONTHS:
        return None
    return date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))


def parse_event_dates(line: str) -> tuple[date | None, date | None]:
    """'27 - 29 June 2025' or '30 May - 01 June 2025' or '29 Nov - 01 Dec 2025'."""
    m = re.match(r"\s*(\d{1,2})\s*([A-Za-z]+)?\s*-\s*(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", line)
    if not m:
        return None, None
    d1, mon1, d2, mon2, year = m.groups()

    def month(name: str) -> int | None:
        name = name.lower()
        return next((v for k, v in _MONTHS.items() if k.startswith(name[:3])), None)

    m2 = month(mon2)
    m1 = month(mon1) if mon1 else m2
    if m1 is None or m2 is None:
        return None, None
    y2 = int(year)
    y1 = y2 - 1 if m1 > m2 else y2
    return date(y1, m1, int(d1)), date(y2, m2, int(d2))


# -- decision content -----------------------------------------------------------------------

_PENALTY_PATTERNS: list[tuple[str, re.Pattern[str], str | None]] = [
    ("time_penalty", re.compile(r"(\d+)\s*[- ]?second(?:s)?\s+time\s+penalty", re.I), "seconds"),
    ("stop_go", re.compile(r"(\d+)?\s*[- ]?(?:second\s+)?stop\s+and\s+go", re.I), "seconds"),
    ("drive_through", re.compile(r"drive[- ]through", re.I), None),
    ("grid_drop",
     re.compile(r"(?:drop\s+of\s+)?(\d+)\s+(?:grid\s+)?(?:positions?|places?)\b(?:\s+grid)?", re.I),
     "grid_positions"),
    ("pit_lane_start", re.compile(r"start\s+(?:the\s+race\s+)?from\s+the\s+pit\s*lane", re.I), None),
    ("penalty_points", re.compile(r"(\d+)\s+penalty\s+points?", re.I), "points"),
    ("fine", re.compile(r"(?:fine\s+of\s+)?(?:€|EUR\s?)\s?([\d,.]+)", re.I), "EUR"),
    ("disqualification", re.compile(r"disqualif", re.I), None),
    ("lap_time_deleted", re.compile(r"lap\s+times?\s+.*deleted|deletion\s+of", re.I), None),
    ("reprimand", re.compile(r"reprimand", re.I), None),
    ("warning", re.compile(r"\bwarning\b|black\s+and\s+white\s+flag", re.I), None),
]
_SANCTIONS = {"time_penalty", "stop_go", "drive_through", "grid_drop", "pit_lane_start",
              "penalty_points", "fine", "disqualification", "lap_time_deleted"}


def parse_amount(raw: str) -> float | None:
    """'7,500' / '7.500' / '7.500.' / '25,000.00' / '10' -> float. None if ambiguous."""
    s = raw.strip().rstrip(".,")
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", s):  # thousands separators only
        return float(re.sub(r"[.,]", "", s))
    if re.fullmatch(r"\d{1,3}(,\d{3})*\.\d{1,2}", s):  # 25,000.00
        return float(s.replace(",", ""))
    if re.fullmatch(r"\d+", s):
        return float(s)
    return None


def parse_penalties(decision_text: str) -> list[PenaltyComponent]:
    out: list[PenaltyComponent] = []
    for sentence in re.split(r"(?<=\.)\s+|\n", decision_text):
        sentence = sentence.strip()
        if not sentence:
            continue
        for ptype, pat, unit in _PENALTY_PATTERNS:
            m = pat.search(sentence)
            if not m:
                continue
            value: float | None = None
            if m.groups() and m.group(1):
                value = parse_amount(m.group(1))
            recipient = "competitor" if re.search(r"\bcompetitor\b", sentence, re.I) else "driver"
            out.append(PenaltyComponent(ptype, value, unit if value is not None else None,
                                        sentence, recipient))
            break  # one component per sentence
    return out


def classify_outcome(decision_text: str, penalties: list[PenaltyComponent]) -> str:
    kinds = {p.penalty_type for p in penalties}
    if kinds & _SANCTIONS:
        return "penalty"
    if "reprimand" in kinds:
        return "reprimand"
    if "warning" in kinds:
        return "warning"
    if re.search(r"no\s+further\s+action", decision_text, re.I):
        return "no_further_action"
    return "other"


def infringement_status(infringement: str | None, outcome: str) -> str:
    t = (infringement or "").lower()
    if outcome == "no_further_action":
        return "not_established"
    if t.startswith("alleged"):
        return "alleged"
    if t.startswith("breach") or outcome in ("penalty", "reprimand", "warning"):
        return "confirmed"
    return "unknown"


_REF = re.compile(
    r"\b(?:Articles?|Art\.?)\s+"
    r"(\d+(?:\.\d+)*\s*(?:\(?[a-z]{1,4}\))?(?:\s*(?:,|and|&)\s*\d+(?:\.\d+)*\s*(?:\(?[a-z]{1,4}\))?)*)",
    re.I)
_REF_ITEM = re.compile(r"(\d+(?:\.\d+)*)\s*(?:\(?([a-z]{1,4})\))?", re.I)
_APPENDIX_BEFORE = re.compile(r"Appendix\s+([A-Z])\s*,?\s*Chapter\s+([IVX]+)\s*,?\s*$", re.I)
_FAMILY_AFTER = re.compile(r"Sporting\s+Regulations|F1SR|Sporting\s+Code|\bISC\b", re.I)


def _family(phrase: str) -> str:
    p = phrase.lower()
    return "F1SR" if ("regulations" in p or p == "f1sr") else "ISC"


def parse_article_refs(infringement: str | None) -> list[ArticleRef]:
    """Every article cited in an Infringement line, each with its own rule family.

    Handles lists ("Articles 2 b) and 2 d)"), short forms ("Art 2(d)", "Art 2 (d)") and lines
    citing two families ("Article 33.3 of the ... Sporting Regulations and Article 12.2.1 i) of
    the International Sporting Code"). The family of each citation is the first family named
    after it; an "Appendix X, Chapter Y" prefix makes it an ISC appendix path.
    """
    if not infringement:
        return []
    flat = _flat(infringement)
    ref_type = "alleged_breach" if flat.lower().startswith("alleged") else "breach"
    paths: list[str | None] = []
    for m in _REF.finditer(flat):
        app = _APPENDIX_BEFORE.search(flat[max(0, m.start() - 60):m.start()])
        fam_m = _FAMILY_AFTER.search(flat, m.end())
        family = "ISC" if app else (_family(fam_m.group(0)) if fam_m else None)
        for item in _REF_ITEM.finditer(m.group(1)):
            num, sub = item.group(1), (item.group(2) or "").lower()
            suffix = f"({sub})" if sub else ""
            if app:
                path: str | None = f"ISC:App{app.group(1).upper()}.{app.group(2).upper()}.{num}{suffix}"
            elif family:
                path = f"{family}:{num}{suffix}"
            else:
                path = None
            if path is None or path not in paths:
                paths.append(path)
    if not paths:
        paths.append(None)
    return [ArticleRef(ref_type, flat, p) for p in paths]


# -- main entry -----------------------------------------------------------------------------

def parse_decision(page_texts: list[str]) -> ParsedDecision:
    doc = _Doc(page_texts)
    text = doc.text
    res = ParsedDecision(parser_version=PARSER_VERSION, page_texts=page_texts)

    # Body ends at the standard appeal-rights boilerplate.
    bp = _BOILERPLATE.search(text)
    body_end = bp.start() if bp else len(text)
    if bp is None:
        res.warnings.append("appeal boilerplate not found; body end uncertain")

    # Locate label lines in their fixed order.
    found: list[tuple[str, int, int]] = []  # (label, line start, value start)
    order = 0
    pos = 0
    for line in text[:body_end].split("\n"):
        # The header also has a "Time" line (document time), so labels are only searched
        # once the "No / Driver" line that opens the body has been found.
        candidates = range(order, len(LABELS)) if order else range(0, 1)
        for i in candidates:
            m = _LABEL_RE[LABELS[i]].match(line)
            if m:
                found.append((LABELS[i], pos, pos + m.end()))
                order = i + 1
                break
        pos += len(line) + 1

    header_end = found[0][1] if found else body_end
    header = text[:header_end]

    # Header: event title (first line), event dates (second line), document no, date, time.
    lines = [ln for ln in header.split("\n")]
    if lines and lines[0].strip():
        res.event_title = doc.field(0, len(lines[0]))
    if len(lines) > 1:
        res.event_start, res.event_end = parse_event_dates(lines[1])
    m = re.search(r"Document\s+(\d+)", header)
    if m:
        res.document_no = doc.field(m.start(1), m.end(1))
    m = re.search(r"Date\s+(\d{1,2}\s+[A-Za-z]+\s+\d{4})", header)
    if m:
        res.decision_date = _parse_day_month_year(m.group(1))
    m = re.search(r"\bTime\s+(\d{1,2}:\d{2})", header)
    if m:
        res.decision_time = m.group(1)

    for idx, (label, _ls, vs) in enumerate(found):
        end = found[idx + 1][1] if idx + 1 < len(found) else body_end
        res.fields[label] = doc.field(vs, end)

    # Time is legitimately absent from some decisions; it is not a review trigger.
    missing = [lab for lab in LABELS if lab not in res.fields and lab not in OPTIONAL_LABELS]
    if missing:
        res.warnings.append(f"labels not found: {', '.join(missing)}")

    # Drivers: one or more "NN - Name" entries.
    drv = res.text("No / Driver") or ""
    res.drivers = [(int(n), _flat(name)) for n, name in
                   re.findall(r"(\d{1,2})\s*[-–]\s*([^\n]+?)(?=\s+\d{1,2}\s*[-–]|\n|$)", drv)]

    fact = res.text("Fact") or ""
    subject_cars = {n for n, _ in res.drivers}
    res.other_cars = sorted({int(c) for c in re.findall(r"\bCars?\s+(\d{1,2})\b", fact, re.I)}
                            - subject_cars)
    m = re.search(r"\b(Turns?\s+\d+[A-Za-z]?(?:\s*(?:and|-|/)\s*\d+[A-Za-z]?)?)", fact, re.I)
    res.corner = _flat(m.group(1)).capitalize() if m else None
    m = re.search(r"\bLap\s+(\d{1,2})\b", fact, re.I) or re.search(
        r"\b(?:in|on|during)\s+Lap\s+(\d{1,2})\b", res.text("Reason") or "", re.I)
    res.lap = int(m.group(1)) if m else None

    decision_text = res.text("Decision") or ""
    res.penalties = parse_penalties(decision_text)
    res.outcome = classify_outcome(decision_text, res.penalties)
    res.infringement_status = infringement_status(_flat(res.text("Infringement")), res.outcome)
    res.article_refs = parse_article_refs(res.text("Infringement"))
    if res.outcome == "other":
        res.warnings.append("decision outcome not recognised; needs review")
    return res
