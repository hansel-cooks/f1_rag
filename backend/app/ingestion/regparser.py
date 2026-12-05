"""Deterministic article parser for FIA regulation PDFs, with page/offset spans.

Two layouts are supported, each checked against the real 2025 documents:

- ``f1sr``: FIA Formula 1 Sporting Regulations. Articles are headed ``37) PRACTICE SESSIONS``,
  sub-articles start a line with ``37.5``. Lettered items (``a)``) stay inside their
  sub-article. Parsing stops at ``APPENDIX 1``.
- ``appl``: ISC Appendix L, a bilingual two-column PDF (French left, English right). Only the
  English column is read (the right half of each page). Only Chapter IV, the code of driving
  conduct on circuits, is parsed: items ``2.`` and lettered sub-items ``d)``.

Headings are accepted only in sequence (article n+1, sub-article minor > previous, next letter),
so cross-references that wrap onto the start of a line (``14.3.2 of the Technical ...``) and
the table of contents are not mistaken for headings.

Span offsets index into the page text produced by ``page_texts`` for the same layout; the
verifier re-extracts with the same function.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

import pdfplumber

from app.ingestion.parser import Span

REG_PARSER_VERSION = "regulation-v1"  # bump whenever parsed article output changes

LAYOUTS = ("f1sr", "appl")
FAMILY_PREFIX = {"f1sr": "F1SR", "appl": "ISC:AppL"}


def page_texts(pdf_bytes: bytes, layout: str) -> list[str]:
    if layout not in LAYOUTS:
        raise ValueError(f"unknown regulation layout {layout!r}")
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        out: list[str] = []
        for p in pdf.pages:
            if layout == "appl":
                p = p.crop((p.width / 2, 0, p.width, p.height))
            out.append(p.extract_text() or "")
        return out


@dataclass
class ParsedArticle:
    article_path: str
    heading: str | None
    spans: list[Span] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(s.excerpt for s in self.spans).strip()

    @property
    def page_start(self) -> int | None:
        return self.spans[0].page if self.spans else None

    @property
    def page_end(self) -> int | None:
        return self.spans[-1].page if self.spans else None


@dataclass
class ParsedRegulation:
    layout: str
    parser_version: str
    articles: list[ParsedArticle]
    warnings: list[str] = field(default_factory=list)

    def by_path(self) -> dict[str, ParsedArticle]:
        return {a.article_path: a for a in self.articles}


class _Collector:
    """Accumulates line ranges per article, merging consecutive lines on the same page."""

    def __init__(self, pages: list[str]) -> None:
        self.pages = pages
        self.articles: list[ParsedArticle] = []
        self.current: ParsedArticle | None = None
        self._open: list[int] | None = None  # [page_idx, start, end] of the range being built

    def start(self, path: str, heading: str | None) -> None:
        self._close()
        self.current = ParsedArticle(path, heading)
        self.articles.append(self.current)

    def add_line(self, page_idx: int, start: int, end: int) -> None:
        if self.current is None:
            return
        if self._open and self._open[0] == page_idx:
            self._open[2] = end
        else:
            self._close()
            self._open = [page_idx, start, end]

    def break_range(self) -> None:
        self._close()

    def stop(self) -> None:
        self._close()
        self.current = None

    def _close(self) -> None:
        if self._open and self.current is not None:
            pi, s, e = self._open
            self.current.spans.append(Span(pi + 1, s, e, self.pages[pi][s:e]))
        self._open = None


def _lines(text: str) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    pos = 0
    for line in text.split("\n"):
        out.append((pos, pos + len(line), line))
        pos += len(line) + 1
    return out


# -- F1 Sporting Regulations ---------------------------------------------------------------

_F1SR_ART = re.compile(r"^(\d{1,2})\)\s+(\S.*)$")
_F1SR_SUB = re.compile(r"^(\d{1,2})\.(\d{1,2})(?:\s+(\S.*))?$")
_F1SR_BOILER = re.compile(
    r"^\d{4} Formula 1 Sporting Regulations \d+/\d+|^©\s?\d{4} F[ée]d[ée]ration", re.I)
_F1SR_STOP = re.compile(r"^APPENDIX 1\b")
# A wrapped cross-reference continues mid-sentence ("37.4 of the ...", "37.4."); a real
# sub-article starts a sentence. Lowercase only: "The driver ..." is a heading.
_NOT_HEADING_START = re.compile(r"^(?:(?:of|and|or|to|in|the|above|below)\b|[.,;:)])")


def parse_f1sr(pages: list[str]) -> ParsedRegulation:
    col = _Collector(pages)
    art = 0
    minor = 0
    warnings: list[str] = []
    done = False
    for pi, text in enumerate(pages):
        if done:
            break
        for s, e, raw in _lines(text):
            line = raw.strip()
            if not line:
                continue
            if _F1SR_BOILER.search(line):
                col.break_range()
                continue
            if art and _F1SR_STOP.match(line):
                col.stop()
                done = True
                break
            m = _F1SR_ART.match(line)
            if m and pi > 0 and int(m.group(1)) == art + 1:
                art, minor = art + 1, 0
                col.start(f"F1SR:{art}", m.group(2).strip())
                col.add_line(pi, s, e)
                continue
            m2 = _F1SR_SUB.match(line)
            if (m2 and art and int(m2.group(1)) == art and int(m2.group(2)) > minor
                    and not _NOT_HEADING_START.match(m2.group(3) or "")):
                minor = int(m2.group(2))
                col.start(f"F1SR:{art}.{minor}", None)
                col.add_line(pi, s, e)
                continue
            if (m2 and art and int(m2.group(1)) == art and int(m2.group(2)) == minor
                    and (m2.group(3) or "")[:1].isupper()):
                # The source repeats a number (2025 Issue 5 has two 23.6 and two 58.8). Keep
                # the text under the same path, but say so.
                warnings.append(f"duplicate sub-article number F1SR:{art}.{minor} on page {pi + 1}")
            col.add_line(pi, s, e)
    col.stop()
    if not art:
        warnings.append("no articles found")
    elif not done:
        warnings.append("APPENDIX 1 marker not found; parsed to end of document")
    return ParsedRegulation("f1sr", REG_PARSER_VERSION, col.articles, warnings)


# -- ISC Appendix L, Chapter IV (English column) -------------------------------------------

_APPL_CHAPTER = re.compile(r"^CHAPTER\s+([IVX]+)\b")
_APPL_ITEM = re.compile(r"^(\d{1,2})\.\s+(\S.*)$")
_APPL_LETTER = re.compile(r"^([a-z])\)\s+\S")
_APPL_BOILER = re.compile(r"^(ANNEXE L|APPENDIX L)$|^Page \d+ de \d+$|^Publi|^ANNEXE L \d{4}")


def parse_appendix_l(pages: list[str], chapter: str = "IV") -> ParsedRegulation:
    col = _Collector(pages)
    warnings: list[str] = []
    state = "before"  # before -> inside -> after (never reopened: later pages repeat headers)
    item = 0
    letter = ""
    for pi, text in enumerate(pages):
        if state == "after":
            break
        for s, e, raw in _lines(text):
            line = raw.strip()
            if not line:
                continue
            if _APPL_BOILER.search(line):
                col.break_range()
                continue
            ch = _APPL_CHAPTER.match(line)
            if ch:
                if state == "inside" and ch.group(1) != chapter:
                    col.stop()
                    state = "after"
                    break
                # The contents page lists every chapter; the real chapter starts once item 1
                # follows its heading. Until then, a heading only (re)arms the parser.
                if state == "before" and ch.group(1) == chapter:
                    state = "armed"
                elif state == "armed" and ch.group(1) != chapter:
                    state = "before"
                continue
            if state == "armed":
                m = _APPL_ITEM.match(line)
                if m and int(m.group(1)) == 1:
                    state = "inside"
                else:
                    continue
            if state != "inside":
                continue
            m = _APPL_ITEM.match(line)
            if m and int(m.group(1)) == item + 1:
                item, letter = item + 1, ""
                col.start(f"ISC:AppL.{chapter}.{item}", m.group(2).strip())
                col.add_line(pi, s, e)
                continue
            lm = _APPL_LETTER.match(line)
            expected = chr(ord(letter) + 1) if letter else "a"
            if lm and item and lm.group(1) == expected:
                letter = expected
                col.start(f"ISC:AppL.{chapter}.{item}({letter})", None)
                col.add_line(pi, s, e)
                continue
            col.add_line(pi, s, e)
    col.stop()
    if not item:
        warnings.append(f"chapter {chapter} not found")
    elif state != "after":
        warnings.append(f"end of chapter {chapter} not found; parsed to end of document")
    return ParsedRegulation("appl", REG_PARSER_VERSION, col.articles, warnings)


def parse_regulation(pages: list[str], layout: str) -> ParsedRegulation:
    if layout == "f1sr":
        return parse_f1sr(pages)
    if layout == "appl":
        return parse_appendix_l(pages)
    raise ValueError(f"unknown regulation layout {layout!r}")
