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


def sections(text: str) -> dict[str, str]:
    out = {name: _section(text, a, b) for name, (a, b) in ITEM_PATTERNS.items()}
    biz = out.get("business", "")
    m = re.search(r"(?:^|\n)\s*Competition\s*\n", biz) or re.search(r"\bCompetition\b", biz)
    out["competition"] = biz[m.start() : m.start() + 4000] if m else ""
    return out


def sentences(text: str) -> list[str]:
    flat = re.sub(r"\s+", " ", text)
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"“(])", flat)
    return [p.strip() for p in parts if 30 <= len(p.strip()) <= 700]


def find_sentence(text: str, keywords: list[str], prefer_numbers: bool = False) -> str:
    """First (or first numeric) sentence containing any keyword, case-insensitive."""
    hits = [s for s in sentences(text) if any(k.lower() in s.lower() for k in keywords)]
    if prefer_numbers:
        numeric = [s for s in hits if re.search(r"\d", s)]
        hits = numeric or hits
    return hits[0] if hits else ""


def count_mentions(text: str, keywords: list[str]) -> int:
    low = text.lower()
    return sum(low.count(k.lower()) for k in keywords)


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
    kind: str  # chat | document | url | manual
    title: str
    text: str
    url: str
    doc_type: str  # earnings_call | analyst_report | user_upload | url


def classify(text: str) -> str:
    low = text.lower()
    if "operator" in low and ("question" in low or "q&a" in low) or "earnings call" in low:
        return "earnings_call"
    if any(
        k in low
        for k in ("price target", "rating:", "overweight", "underweight", "initiat", "analyst certification")
    ):
        return "analyst_report"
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
            docs.append(
                UserDoc(u.get("input_id", ""), kind, title, body, url, classify(body) if body else "url")
            )
        elif text.strip():
            first = text.strip().splitlines()[0][:80]
            docs.append(UserDoc(u.get("input_id", ""), kind, first, text, "", classify(text)))
    return docs


__all__ = [
    "LOCATORS",
    "SecError",
    "UserDoc",
    "classify",
    "count_mentions",
    "filing_text",
    "find_sentence",
    "html_to_text",
    "sections",
    "sentences",
    "text_fragment_url",
    "user_documents",
]
