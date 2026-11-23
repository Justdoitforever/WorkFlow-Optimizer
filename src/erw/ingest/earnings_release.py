"""The company's latest earnings material on SEC EDGAR: 8-K Item 2.02 and its EX-99 exhibits. Free.

Every US company that announces results furnishes an 8-K with Item 2.02 ("Results of Operations and
Financial Condition"). Its exhibits are the earnings press release (EX-99.1) and, for some companies,
the CFO's commentary or prepared remarks. This is **not** the call transcript: there is no Q&A and
usually no speaker-by-speaker script. A few companies do furnish the transcript itself as an exhibit;
that is recognised (operator and question-and-answer wording) and labelled as a transcript.

Only the prose is kept: financial tables, the forward-looking-statement legend, non-GAAP definitions and
the "About the company" paragraph are dropped, since they say nothing about tone (the legal legend
would read as strongly negative).

Requests go through :class:`erw.ingest.sec.SecClient` (declared User-Agent, rate limit); each fetched
file is cached under ``data/cache/sec/archive/<accession>/``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

from erw.ingest.sec import SecClient, SecError, filing_url

ITEM = "2.02"
FORMS = ("8-K", "8-K/A")
MAX_EXHIBIT_BYTES = 1_500_000  # larger exhibits are financial supplements (tables), not prose
MAX_EXHIBITS = 3

TRANSCRIPT = "transcript"
REMARKS = "prepared_remarks"
RELEASE = "press_release"
KIND_LABEL = {
    TRANSCRIPT: "Call transcript",
    REMARKS: "Prepared remarks",
    RELEASE: "Press release",
}


@dataclass(frozen=True)
class ReleaseRef:
    """One 8-K that reports results."""

    filed: str  # filing date, YYYY-MM-DD
    accession: str
    items: str = ""
    primary: str = ""


@dataclass(frozen=True)
class Exhibit:
    type: str  # EX-99.1
    name: str  # file name inside the filing
    description: str = ""
    size: int = 0


@dataclass(frozen=True)
class Part:
    """One exhibit's prose."""

    label: str  # "Press release", "CFO commentary"
    kind: str  # press_release | prepared_remarks | transcript
    text: str  # paragraphs separated by blank lines
    url: str = ""


@dataclass
class Material:
    """What will be scored for one call."""

    kind: str  # the most complete part's kind
    call_date: str  # YYYY-MM-DD (filing date, or the uploaded transcript's date)
    source: str  # label shown to the analyst
    parts: list[Part] = field(default_factory=list)
    period: str = ""  # "Q3 FY2027" when the text says so
    url: str = ""
    accession: str = ""
    doc_id: str = ""  # set for a transcript from the run's document store
    origin: str = "edgar"  # edgar | upload

    @property
    def complete(self) -> bool:
        """True only for a full transcript (prepared remarks and Q&A)."""
        return self.kind == TRANSCRIPT

    @property
    def text(self) -> str:
        return "\n\n".join(p.text for p in self.parts)


# ------------------------------------------------------------------ which filings
def result_filings(submissions: dict[str, Any], n: int = 5) -> list[ReleaseRef]:
    """The company's most recent 8-Ks with Item 2.02, newest first."""
    recent = (submissions.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    out = []
    for i, form in enumerate(forms):
        items = str((recent.get("items") or [""] * len(forms))[i] or "")
        if form in FORMS and ITEM in [x.strip() for x in items.split(",")]:
            out.append(
                ReleaseRef(
                    filed=str(recent["filingDate"][i]),
                    accession=str(recent["accessionNumber"][i]),
                    items=items,
                    primary=str((recent.get("primaryDocument") or [""] * len(forms))[i] or ""),
                )
            )
    return sorted(out, key=lambda r: r.filed, reverse=True)[:n]


_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S | re.I)
_HREF = re.compile(r'href="([^"]+)"', re.I)
_TAG = re.compile(r"<[^>]+>")


def exhibits(index_html: str) -> list[Exhibit]:
    """EX-99 exhibits listed on a filing's index page (columns: Seq, Description, Document, Type, Size)."""
    out = []
    for row in _ROW.findall(index_html):
        cells = [
            _TAG.sub("", c).replace("&nbsp;", " ").replace("&amp;", "&").strip() for c in _CELL.findall(row)
        ]
        if len(cells) < 5 or not cells[3].upper().startswith("EX-99"):
            continue
        href = _HREF.search(row)
        name = (href.group(1).rsplit("/", 1)[-1] if href else cells[2].split()[0]).strip()
        if not name.lower().endswith((".htm", ".html", ".txt")):
            continue
        size = int(cells[4]) if cells[4].isdigit() else 0
        out.append(Exhibit(type=cells[3].upper(), name=name, description=cells[1], size=size))
    return sorted(out, key=lambda e: e.type)


# ------------------------------------------------------------------ HTML -> prose
_BLOCK = {"p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "br", "table", "ul", "ol"}
_SKIP = {"script", "style", "head", "title", "ix:header"}


class _Prose(HTMLParser):
    """Block-level text of a page, each block tagged with whether it sat inside a table."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[str, bool]] = []
        self._buf: list[str] = []
        self._tables = 0
        self._skip = 0
        self._hidden: list[str] = []

    def _flush(self) -> None:
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        self._buf.clear()
        if text:
            self.blocks.append((text, self._tables > 0))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP:
            self._skip += 1
            return
        style = (dict(attrs).get("style") or "").replace(" ", "").lower()
        if "display:none" in style and tag not in ("br", "img", "hr"):
            self._hidden.append(tag)
        if tag in _BLOCK:
            self._flush()
        if tag == "table":
            self._tables += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
            return
        if tag in _BLOCK:
            self._flush()
        if tag == "table":
            self._tables = max(0, self._tables - 1)
        if self._hidden and self._hidden[-1] == tag:
            self._hidden.pop()

    def handle_data(self, data: str) -> None:
        if not self._skip and not self._hidden:
            self._buf.append(data)

    def close(self) -> None:
        super().close()
        self._flush()


# A short heading that opens the part of a release with no information about the quarter's tone.
_TAIL_HEAD = re.compile(
    r"^(about\s+\S+|forward[- ]looking\s+statements?|safe\s+harbor|cautionary\s+(note|statement)|"
    r"(use|discussion|explanation)\s+of\s+non[- ]gaap|non[- ]gaap\s+(financial\s+)?(measures|information)|"
    r"(note|notes)\s+(on|regarding|to)\s+(forward|non[- ]gaap)|disclosure\s+notice)\b",
    re.I,
)
_LEGAL = re.compile(
    r"(forward[- ]looking\s+statements?|private\s+securities\s+litigation\s+reform|safe\s+harbor|"
    r"risks?\s+and\s+uncertainties|undue\s+reliance|undertakes?\s+no\s+(duty|obligation)|"
    r"non[- ]gaap\s+(financial\s+)?measures?\s+(are|is|should|may|have|exclude)|"
    r"reconciliations?\s+(of|between|to)\b.*\bgaap|webcast|dial[- ]in|"
    r"conference\s+call\s+(will|to\s+discuss)|"
    r"investor\s+relations\s+(website|contact)|all\s+rights\s+reserved|registered\s+trademarks?)",
    re.I,
)
# footnotes ("12.Includes ...", "(1) Excludes ..."), and the exhibit's own header line
_NOTE = re.compile(r"^(\(?\d{1,2}[.)]\s*[A-Z]|\d[A-Z][a-z]|EX-99|Exhibit\s+99)")
_SENT_END = re.compile(r"[a-z)%\d][.!?](?:\s+[A-Z“\"]|\s*$)")
_STOP_HEAD = re.compile(r"^(condensed\s+)?consolidated\s+(statements?|balance)", re.I)


def _wordy(text: str, min_words: int) -> bool:
    words = text.split()
    if len(words) < min_words:
        return False
    letters = sum(c.isalpha() for c in text)
    if letters < 0.6 * len(text.replace(" ", "")):
        return False
    # slide text and table rows read out as "$93.9B +11.2% Comparable Sales +9.4% ...": mostly figures
    numeric = sum(1 for w in words if any(c.isdigit() for c in w))
    if numeric > 0.3 * len(words):
        return False
    # a long block with no sentence in it is a slide or a list of labels, not narrative
    ends = len(_SENT_END.findall(text))
    return len(words) < 30 or (ends > 0 and len(words) / ends <= 70)


def prose(html: str) -> str:
    """The narrative of a press release or commentary: paragraphs, one per block, blank line between.

    Table cells count only when they hold a sentence (layout tables); number tables are dropped. Text
    after an "About …", "Forward-looking statements" or "Non-GAAP" heading is dropped, and so is any
    paragraph that is the legal legend or call logistics."""
    parser = _Prose()
    parser.feed(html)
    parser.close()
    out: list[str] = []
    tail = False
    for text, in_table in parser.blocks:
        text = text.lstrip("•·●▪■–-* ").strip()
        words = text.split()
        if _NOTE.match(text):
            continue
        if len(words) <= 12 and _TAIL_HEAD.match(text):
            tail = True
            continue
        if len(words) <= 10 and _STOP_HEAD.match(text):
            break  # the financial statements follow
        if tail:
            # a new plain heading ends the dropped part only when it is clearly a results heading
            if len(words) <= 8 and re.search(r"(outlook|guidance|highlights|results)", text, re.I):
                tail = False
            continue
        if _LEGAL.search(text):
            continue
        if not _wordy(text, 12 if in_table else 6):
            continue
        if out and out[-1] == text:
            continue
        out.append(text)
    return "\n\n".join(out)


# ------------------------------------------------------------------ what kind of exhibit
_QA = re.compile(r"question[- ]and[- ]answer|\boperator\b.{0,200}\bquestion", re.I | re.S)
_REMARKS = re.compile(
    r"\b(prepared\s+remarks|cfo\s*commentary|cfo'?s?\s+comment|management\s+commentary|"
    r"shareholder\s+letter|letter\s+to\s+shareholders|script)\b",
    re.I,
)
_RESULTS = re.compile(
    r"(quarter|fiscal\s+(year|20\d\d)|full[- ]year|year[- ]end|annual|results|earnings)", re.I
)


def exhibit_kind(ex: Exhibit, text: str) -> tuple[str, str]:
    """(kind, label) for one exhibit, from its description, file name and opening text."""
    head = f"{ex.description} {re.sub(r'[^A-Za-z]+', ' ', ex.name)} {text[:300]}"
    if len(_QA.findall(text)) >= 1 and re.search(r"\boperator\b", text, re.I):
        return TRANSCRIPT, "Call transcript"
    m = _REMARKS.search(head)
    if m:
        what = m.group(1).lower()
        label = (
            "CFO commentary"
            if "cfo" in what
            else "Shareholder letter"
            if "letter" in what
            else "Prepared remarks"
        )
        return REMARKS, label
    return RELEASE, "Press release"


_PERIOD = re.compile(
    r"\b(first|second|third|fourth|1st|2nd|3rd|4th)[- ]quarter(?:\s+(?:and\s+(?:full[- ]|fiscal\s+)?year\s+)?"
    r"(?:of\s+)?(?:fiscal\s+(?:year\s+)?)?(20\d\d))?",
    re.I,
)
_ORDINAL = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4}


def period_of(text: str) -> str:
    """ "Q3 FY2027" when the opening of the text names the quarter (and year); "" otherwise."""
    head = text[:1500]
    best = ""
    for m in _PERIOD.finditer(head):
        q = _ORDINAL[m.group(1).lower()]
        year = m.group(2)
        if not year:
            near = re.search(r"(?:fiscal\s+(?:year\s+)?)?(20\d\d)", head[m.end() : m.end() + 60])
            year = near.group(1) if near else ""
        label = f"Q{q}" + (f" FY{year}" if year else "")
        if year:
            return label
        best = best or label
    return best


# ------------------------------------------------------------------ fetching
def _get(client: SecClient, cik: str, accession: str, name: str) -> str:
    path = client.cache_dir / "sec" / "archive" / accession / name
    if path.is_file():
        return path.read_text(encoding="utf-8", errors="replace")
    url = (
        filing_url(cik, accession) + name if name.endswith("-index.htm") else filing_url(cik, accession, name)
    )
    body = client.fetch_raw(url)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return body.decode("utf-8", errors="replace")


def material(client: SecClient, cik: str, ref: ReleaseRef, company: str = "") -> Material | None:
    """The prose of one results 8-K, or None when it has no readable exhibit.

    Raises :class:`SecError` when nothing was read because EDGAR refused or could not serve an exhibit
    (the index may come from the cache while the exhibits are refused): "could not read" must never be
    reported as "the filing has no readable exhibit"."""
    index = _get(client, cik, ref.accession, f"{ref.accession}-index.htm")
    parts: list[Part] = []
    refused: SecError | None = None
    for ex in exhibits(index):
        if ex.size > MAX_EXHIBIT_BYTES or len(parts) >= MAX_EXHIBITS:
            continue
        try:
            raw = _get(client, cik, ref.accession, ex.name)
        except SecError as exc:
            refused = exc
            continue
        text = prose(raw) if ex.name.lower().endswith((".htm", ".html")) else raw
        if len(text.split()) < 60:
            continue  # an exhibit of tables or images
        kind, label = exhibit_kind(ex, text)
        parts.append(Part(label=label, kind=kind, text=text, url=filing_url(cik, ref.accession, ex.name)))
    if not parts:
        if refused is not None:
            raise refused
        return None
    rank = {TRANSCRIPT: 0, REMARKS: 1, RELEASE: 2}
    kind = min((p.kind for p in parts), key=lambda k: rank[k])
    period = next((p for p in (period_of(part.text) for part in parts) if p), "")
    what = " and ".join(dict.fromkeys(p.label.lower() for p in parts))
    name = company or "Company"
    source = f"{name} {period + ' ' if period else ''}{what}, {ref.filed} (SEC 8-K)"
    return Material(
        kind=kind,
        call_date=ref.filed,
        source=source,
        parts=parts,
        period=period,
        url=filing_url(cik, ref.accession),
        accession=ref.accession,
    )


def is_results(mat: Material) -> bool:
    """A 2.02 8-K can also carry a monthly sales update or a pre-announcement: a results release names
    a quarter or year in its opening."""
    return bool(_RESULTS.search(mat.text[:1200]))


def latest(
    client: SecClient, cik: str, submissions: dict[str, Any], n: int = 4, company: str = ""
) -> list[Material]:
    """Up to ``n`` most recent results releases, newest first. Empty when the company has furnished no
    8-K Item 2.02 recently (a new listing, a foreign filer on 6-K, a company that stopped reporting).

    Raises :class:`SecError` when filings exist but none could be fetched (EDGAR refused or could not be
    reached): that is "could not read", never "the company files nothing"."""
    out: list[Material] = []
    refused: SecError | None = None
    for ref in result_filings(submissions, n + 3):
        try:
            mat = material(client, cik, ref, company)
        except SecError as exc:
            refused = exc
            continue
        if mat is not None and is_results(mat):
            out.append(mat)
        if len(out) >= n:
            break
    if not out and refused is not None:
        raise refused
    return out


__all__ = [
    "KIND_LABEL",
    "RELEASE",
    "REMARKS",
    "TRANSCRIPT",
    "Exhibit",
    "Material",
    "Part",
    "ReleaseRef",
    "exhibit_kind",
    "exhibits",
    "is_results",
    "latest",
    "material",
    "period_of",
    "prose",
    "result_filings",
]
