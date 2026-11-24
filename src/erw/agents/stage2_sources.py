"""Stage 2 source readers: annual-report text from SEC EDGAR and the analyst's own inputs.

* ``filing_text``: downloads one filing document through the shared ``SecClient`` (same throttle, same
  User-Agent, cached under ``data/cache/sec``) and turns the HTML into plain text.
* ``sections``: splits a 10-K into Item 1 (Business), Item 1A (Risk Factors) and Item 7 (MD&A), and
  pulls the "Competition" passage out of Item 1.
* ``user_documents``: the Stage 2 "Add inputs" items (pasted transcripts, analyst notes, URLs), each
  classified as an earnings call, an analyst report or a general document.
* ``text_fragment_url``: a link that opens the original page scrolled to and highlighting the quote
  (browser text fragments, ``#:~:text=``; browsers without support just open the page).

SEC note: www.sec.gov archive pages (the 10-K text) need ``ERW_SEC_USER_AGENT`` with a contact email;
without it SEC answers 403 and Stage 2 falls back to the industry pack and the analyst's own documents.
"""

from __future__ import annotations

import html
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any

from erw.ingest.sec import SecClient, SecError

ITEM_PATTERNS = {
    "business": (r"item\s*1\s*[.:\-–—]?\s*business", r"item\s*1a\s*[.:\-–—]?\s*risk\s*factors"),
    "risk": (r"item\s*1a\s*[.:\-–—]?\s*risk\s*factors", r"item\s*(?:1b|1c|2)\s*[.:\-–—]?\s*\w"),
    "mdna": (
        r"item\s*7\s*[.:\-–—]?\s*management.s\s*discussion",
        r"item\s*(?:7a|8)\s*[.:\-–—]?\s*\w",
    ),
}
LOCATORS = {
    "business": "Item 1. Business",
    "risk": "Item 1A. Risk Factors",
    "mdna": "Item 7. Management's Discussion and Analysis",
    "competition": "Item 1. Business > Competition",
}


# ------------------------------------------------------------------ HTML -> text
class _TextParser(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section"}
    SKIP = {"script", "style", "head", "title"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0
        self._hidden: list[bool] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        style = (dict(attrs).get("style") or "").replace(" ", "").lower()
        hidden = tag in self.SKIP or "display:none" in style or tag == "ix:header"
        self._hidden.append(hidden)
        if hidden:
            self._skip += 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self._hidden and self._hidden.pop():
            self._skip -= 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<ix:header>.*?</ix:header>", " ", raw)
    parser = _TextParser()
    parser.feed(raw)
    text = html.unescape("".join(parser.parts)).replace("\xa0", " ")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    # page furniture: running "Table of Contents" links and bare page numbers
    text = re.sub(r"(?im)^[ \t]*(?:table of contents|\d{1,3})[ \t]*$", "", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


# ------------------------------------------------------------------ fetching
def filing_text(client: SecClient, url: str, cache_key: str) -> str:
    """Plain text of one filing document (cached). Raises SecError (403 without a contact UA)."""
    path = client.cache_dir / "sec" / f"{cache_key}.txt"
    if path.is_file():
        return path.read_text(encoding="utf-8")
    with client._lock:  # share the client's 10 requests/second throttle
        wait = client.min_interval - (client.clock() - client._last_call)
        if wait > 0:
            client.sleep(wait)
        try:
            body = client.fetch(url, {"User-Agent": client.user_agent, "Accept-Encoding": "gzip"})
        finally:
            client._last_call = client.clock()
    text = html_to_text(body.decode("utf-8", errors="replace"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return text


def fetch_url_text(url: str, timeout: float = 20.0) -> str:
    """Text of a web page the analyst added as an input. Returns "" if it cannot be read."""
    if not re.match(r"^https?://", url.strip(), re.I):
        return ""
    req = urllib.request.Request(
        url.strip(), headers={"User-Agent": "WorkFlow-Optimizer personal research tool"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - analyst-supplied URL
            body: bytes = resp.read(3_000_000)
    except (urllib.error.URLError, TimeoutError, ValueError):
        return ""
    return html_to_text(body.decode("utf-8", errors="replace"))


# ------------------------------------------------------------------ 10-K sections
def _section(text: str, start: str, end: str) -> str:
    """Longest span between a start heading and the next end heading (skips the table of contents)."""
    best = ""
    for m in re.finditer(start, text, re.I):
        nxt = re.search(end, text[m.end() :], re.I)
        span = text[m.start() : m.end() + (nxt.start() if nxt else min(len(text) - m.end(), 400_000))]
        if len(span) > len(best):
            best = span
    return best


# A sub-heading inside Item 1: a short title-case line without end punctuation ("Patents and Proprietary
# Rights", "Human Capital"). Page furniture ("Table of Contents", page numbers) is not a heading.
_HEADING = re.compile(r"\n\s*([A-Z][A-Za-z,&'\- ]{3,70})\s*\n")
_NOT_HEADINGS = {"table of contents", "competition"}


def _cut_at_next_heading(text: str, start: int, limit: int = 20_000) -> str:
    window = text[start : start + limit]
    for m in _HEADING.finditer(window, 200):
        title = m.group(1).strip()
        words = title.split()
        if title.lower() in _NOT_HEADINGS or len(words) > 8:
            continue
        if sum(w[0].isupper() for w in words if w.lower() not in ("and", "of", "the", "to", "for")) == len(
            [w for w in words if w.lower() not in ("and", "of", "the", "to", "for")]
        ):
            return window[: m.start()]
    return window


def sections(text: str) -> dict[str, str]:
    out = {name: _section(text, a, b) for name, (a, b) in ITEM_PATTERNS.items()}
    biz = out.get("business", "")
    m = re.search(r"(?:^|\n)\s*Competition\s*\n", biz) or re.search(r"\bCompetition\b", biz)
    out["competition"] = _cut_at_next_heading(biz, m.start()) if m else ""
    return out


# Abbreviations that end in a period but do not end a sentence ("Advanced Micro Devices, Inc., or AMD")
_ABBREV = re.compile(r"\b(Inc|Corp|Co|Ltd|Bros|Holdings|N\.V|S\.A|L\.P|U\.S|U\.K|No|vs|Mr|Ms|Dr|St)\.", re.I)


def sentences(text: str) -> list[str]:
    flat = _ABBREV.sub(lambda m: m.group(0)[:-1] + "․", re.sub(r"\s+", " ", text))  # one-dot leader
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"“(•])|\s*[•●▪]\s*", flat)
    out = []
    for p in parts:
        p = p.replace("․", ".").strip()
        if 30 <= len(p) <= 1200:
            out.append(p)
    return out


def clauses(text: str) -> list[str]:
    """Sentences further split at bullets and semicolons: one list item per clause (competitor lists)."""
    out = []
    for s in sentences(text):
        out += [c.strip(" ;") for c in re.split(r";\s+", s) if len(c.strip()) >= 15]
    return out


def find_sentence(
    text: str | list[str],
    keywords: list[str],
    prefer_numbers: bool = False,
    ok: Callable[[str], bool] | None = None,
) -> str:
    """First (or first numeric) sentence containing any keyword, case-insensitive. ``text`` is a text or
    its sentences already split (and screened); ``ok`` must accept the sentence too (the evidence check:
    :func:`erw.services.doc_screen.supports`)."""
    pats = [_kw(k) for k in keywords]
    sents = sentences(text) if isinstance(text, str) else text
    hits = [s for s in sents if any(p.search(s) for p in pats) and (ok is None or ok(s))]
    if prefer_numbers:
        numeric = [s for s in hits if re.search(r"\d", s)]
        hits = numeric or hits
    return hits[0] if hits else ""


def _kw(k: str) -> re.Pattern[str]:
    """Whole-word, case-insensitive keyword with common endings ("war" must not match "software";
    "export control" matches "export controls", "repurchase" matches "repurchased")."""
    return re.compile(rf"(?<![A-Za-z]){re.escape(k)}(?:s|es|d|ed|ing)?(?![A-Za-z])", re.I)


def count_mentions(text: str, keywords: list[str]) -> int:
    return sum(len(_kw(k).findall(text)) for k in keywords)


def text_fragment_url(url: str, quote: str) -> str:
    """Link that opens ``url`` scrolled to ``quote`` (first ~8 words as a text fragment)."""
    if not url or not quote:
        return url
    words = re.sub(r"\s+", " ", quote).strip().split(" ")
    snippet = " ".join(words[:8]).strip(" ,;:")
    return f"{url.split('#')[0]}#:~:text={urllib.parse.quote(snippet, safe='')}"


# ------------------------------------------------------------------ analyst's own inputs
@dataclass(frozen=True)
class UserDoc:
    input_id: str
    kind: str  # chat | document | url | manual | sell_side_report | industry_report | earnings_call
    title: str
    text: str
    url: str
    doc_type: str  # earnings_call | analyst_report | industry_report | user_upload | url
    # Set for documents from the run's store (erw.services.research_docs.user_docs); empty for pasted text
    broker: str = ""
    published: str = ""  # report or call date, ISO
    scope: str = ""  # "sector" = a note on many companies, where a sentence must name this one
    store_type: str = (
        ""  # the store's own type: broker_report, conference_transcript, company_presentation...
    )
    pages: tuple[tuple[int, str], ...] = ()  # (page number, text) of the pages with content
    # the sentences that are the run company's own prose (erw.services.doc_screen): about the company, not
    # a table row, disclosure, survey or another company's passage. None = not screened yet
    usable: tuple[str, ...] | None = None


def doc_sentences(doc: UserDoc) -> list[str]:
    """The sentences of ``doc`` a reader may cite for the company (all of them when not screened)."""
    return list(doc.usable) if doc.usable is not None else sentences(doc.text)


# Input kinds the analyst picks when adding a Stage 2 document -> document type (overrides ``classify``)
KIND_DOC_TYPE = {
    "sell_side_report": "analyst_report",
    "industry_report": "industry_report",
    "earnings_call": "earnings_call",
}


def classify(text: str) -> str:
    low = text.lower()
    if "operator" in low and ("question" in low or "q&a" in low) or "earnings call" in low:
        return "earnings_call"
    if any(
        k in low
        for k in ("price target", "rating:", "overweight", "underweight", "initiat", "analyst certification")
    ):
        return "analyst_report"
    if (
        sum(
            k in low
            for k in (
                "market size",
                "cagr",
                "addressable market",
                "market share",
                "forecast period",
                "market research",
            )
        )
        >= 2
    ):
        return "industry_report"
    return "user_upload"


def user_documents(user_inputs: list[dict[str, Any]], fetch: bool = True) -> list[UserDoc]:
    docs = []
    for u in user_inputs:
        content = u.get("content")
        text = content if isinstance(content, str) else str(content or "")
        kind = u.get("kind", "")
        url = text.strip() if kind == "url" or re.fullmatch(r"https?://\S+", text.strip()) else ""
        if url:
            body = fetch_url_text(url) if fetch else ""
            title = urllib.parse.urlparse(url).netloc + urllib.parse.urlparse(url).path[:60]
            doc_type = KIND_DOC_TYPE.get(kind) or (classify(body) if body else "url")
            docs.append(UserDoc(u.get("input_id", ""), kind, title, body, url, doc_type))
        elif text.strip():
            first = text.strip().splitlines()[0][:80]
            docs.append(
                UserDoc(
                    u.get("input_id", ""), kind, first, text, "", KIND_DOC_TYPE.get(kind) or classify(text)
                )
            )
    return docs


__all__ = [
    "KIND_DOC_TYPE",
    "LOCATORS",
    "SecError",
    "UserDoc",
    "classify",
    "doc_sentences",
    "count_mentions",
    "filing_text",
    "find_sentence",
    "html_to_text",
    "sections",
    "sentences",
    "text_fragment_url",
    "user_documents",
]
