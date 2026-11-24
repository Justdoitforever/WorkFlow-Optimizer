"""Text mining for the drafting engine: sentences that are about the company, free of boilerplate, and
the dates in them. Nothing here names a company, a ticker or an industry."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from erw.agents.stage2_sources import sentences

__all__ = ["sentences"]

# disclosure furniture a broker note prints on every page, survey instructions, contact lines, chart
# captions and rating keys: never a statement about the company
_BOILER = re.compile(
    r"\b[A-Z]{1,3}\s?=\s?(?:Overweight|Underweight|Equal|Neutral|Buy|Sell|Hold|Outperform|Underperform)"
    r"|\b(?:YOUR|PLEASE)\b"
    r"|\bratings? (?:key|definitions?|system|distribution|and price target history)\b"
    r"|\bsurvey\b|\brespondents?\b|\bquestionnaire\b"
    r"|\banalyst certification\b|\bimportant disclosures?\b|\bdisclosures? (?:appendix|section)\b"
    r"|\bthis (?:report|document|material) (?:has been|is|was|may)\b|\binvestors should\b"
    r"|\bsee (?:page|the end|important)\b|\bfor (?:important|additional) (?:disclosures|information)\b"
    r"|\bsource(?:s)?:\s|\b(?:exhibit|figure|table|chart)\s+\d+\b"
    r"|@[a-z0-9.-]+\.[a-z]{2,}|\+?\d[\d\s().-]{8,}\d"
    r"|\bpriced? (?:as of|at the close)\b|\bmarket data\b|\bnot (?:be )?rated\b"
    r"|\bconflicts? of interest\b|\bcompensation for investment banking\b|\bmake markets?\b"
    r"|\byou agree\b|\bshall not\b|\bderivative work\b|\binformation contained herein\b|\brecipient\b"
    r"|\bcoverage universe\b|\bstocks? under coverage\b|\bresearch analyst\b|\boption clearing\b"
    r"|\bderivative transactions\b|\bhttps?://|\bwww\.|\bvaluation method(?:ology)? and risks?\b"
    r"|\bprice target is based on\b|\bRIC:|\bBBG:|\bavg\. daily\b|\bPrice \(\d|\bnot (?:intended|"
    r"an offer)\b|\bpast performance\b|\bregulat\w+ (?:authority|by the)\b|\bmember (?:of|firm)\b",
    re.I,
)
_QUESTION = re.compile(r"\?\s*$")
_DISCLOSURE_PAGE = re.compile(
    r"analyst certification|important disclosures|conflicts? of interest|investment banking|rating "
    r"(?:system|definitions|distribution)|regulat\w+|FINRA|Securities and Futures|research analyst|"
    r"this (?:report|material|document)|disclaimer|price target history|legal entit",
    re.I,
)


def boilerplate(sentence: str) -> bool:
    """Disclosure text, survey questions, rating keys, captions, contact lines and sentences that begin
    mid-thought (a lower-case start is a fragment cut at a page or column break)."""
    s = sentence.strip()
    return (
        bool(_BOILER.search(s))
        or bool(_QUESTION.search(s))
        or (s[:1].islower())
        or s.count("“") + s.count('"') == 1
    )


def disclosure_page(page: str) -> bool:
    """A broker report's disclosure or legal page: three or more different disclosure phrases."""
    return len({m.group(0).lower()[:12] for m in _DISCLOSURE_PAGE.finditer(page)}) >= 3


# a sentence that leans on the one before it ("They value ...", "This includes ...")
_ANAPHORA = re.compile(r"^(?:They|This|These|Those|It|Such|That|In addition|Additionally|Also|However)\b")


def standalone(sentence: str) -> bool:
    """Can stand alone in a report, out of its paragraph."""
    return not _ANAPHORA.match(sentence.strip())


_HEADING_LINE = re.compile(r"(?m)^[ \t]*([A-Z][^\n.!?:;]{1,90}?)[ \t]*$")


def prose(text: str) -> str:
    """Filing text ready for sentence splitting: a heading on its own line ("General Risk Factors",
    "Human Capital") ends with a full stop, so it is not glued to the first sentence under it."""

    def close(m: re.Match[str]) -> str:
        line = m.group(1)
        words = line.split()
        if len(words) <= 10 and not line.endswith((",", "-", "—", "(")):
            return line + "."
        return m.group(0)

    return _HEADING_LINE.sub(close, text)


def filing_sentences(text: str) -> list[str]:
    """Sentences of filing text (headings kept apart), each able to stand on its own."""
    return [s for s in sentences(prose(text)) if standalone(s)]


def names_of(company: str, ticker: str) -> list[str]:
    """Ways a document names the company: the ticker and the first distinctive word of its name
    ("Adobe Inc." -> "Adobe"), plus the name without its legal suffix."""
    out = []
    if ticker:
        out.append(ticker.upper())
    base = re.sub(
        r"[,.]?\s+(?:inc|corp|corporation|co|company|ltd|plc|holdings?|group|n\.?a)\.?$",
        "",
        company,
        flags=re.I,
    )
    base = base.strip(" ,.")
    if base:
        out.append(base)
        first = base.split()[0]
        if len(first) > 3 and first.lower() not in (
            "the",
            "first",
            "american",
            "united",
            "general",
            "national",
        ):
            out.append(first)
    return list(dict.fromkeys(out))


def mentions(sentence: str, names: list[str]) -> bool:
    for n in names:
        if not n:
            continue
        flags = 0 if n.isupper() and len(n) <= 5 else re.I
        if re.search(rf"(?<![A-Za-z]){re.escape(n)}(?![A-Za-z])", sentence, flags):
            return True
    return False


def about_company(sentence: str, own: list[str], others: list[str]) -> bool:
    """False for a sentence that names another company (a peer) and not this one: a broker's line about
    a competitor is context, never this company's fact."""
    return not (mentions(sentence, others) and not mentions(sentence, own))


def other_names(peers: list[dict[str, Any]], own: list[str]) -> list[str]:
    out: list[str] = []
    mine = {o.lower() for o in own}
    for p in peers:
        if not isinstance(p, dict):
            continue
        for n in names_of(str(p.get("name") or ""), str(p.get("ticker") or "")):
            if n.lower() not in mine:
                out.append(n)
    return list(dict.fromkeys(out))


def words_of(text: str) -> set[str]:
    """Content words (4+ letters, no stop words), lower case: for matching a risk to a driver."""
    return {w for w in re.findall(r"[a-z][a-z-]{3,}", text.lower()) if w not in STOP}


STOP = {
    "that",
    "this",
    "with",
    "from",
    "have",
    "will",
    "which",
    "their",
    "they",
    "them",
    "than",
    "into",
    "such",
    "these",
    "those",
    "other",
    "could",
    "would",
    "should",
    "may",
    "might",
    "also",
    "more",
    "most",
    "some",
    "over",
    "under",
    "about",
    "each",
    "only",
    "been",
    "were",
    "when",
    "what",
    "where",
    "including",
    "include",
    "includes",
    "result",
    "results",
    "company",
    "companies",
    "business",
    "businesses",
    "our",
    "ours",
    "your",
    "its",
    "able",
    "ability",
    "adversely",
    "adverse",
    "affect",
    "affected",
    "material",
    "materially",
    "significant",
    "significantly",
    "certain",
    "future",
    "operations",
    "operating",
    "financial",
    "condition",
    "conditions",
    "products",
    "product",
    "services",
    "service",
    "customers",
    "customer",
    "market",
    "markets",
    "growth",
    "revenue",
    "revenues",
    "risk",
    "risks",
    "factors",
    "factor",
    "harm",
    "impact",
    "impacts",
    "negatively",
    "successfully",
    "effectively",
    "continue",
    "continued",
    "level",
    "levels",
    "rate",
    "rates",
    "change",
    "changes",
    "related",
    "number",
    "make",
    "made",
    "time",
    "year",
    "years",
    "quarter",
    "quarters",
    "fiscal",
    "expect",
    "expects",
    "expected",
    "believe",
}


# ------------------------------------------------------------------ dates
MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}
_MON = (
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|"
    r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
)
_DATE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(20\d\d)-(\d\d)-(\d\d)\b"), "iso"),
    (re.compile(rf"\b{_MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d\d)\b", re.I), "mdy"),
    (re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+{_MON},?\s+(20\d\d)\b", re.I), "dmy"),
    (re.compile(rf"\b{_MON}\s+(20\d\d)\b", re.I), "my"),
    (re.compile(r"\b(early|mid|late)[- ](20\d\d)\b", re.I), "part"),
    (re.compile(r"\b([1-4])Q\s?'?(\d\d)\b|\bQ([1-4])\s?'?(?:FY|CY)?\s?(20\d\d|\d\d)\b", re.I), "quarter"),
    (re.compile(r"\b([12])H\s?'?(\d\d)\b", re.I), "half"),
]


def dates_in(sentence: str) -> list[tuple[date, str, bool]]:
    """Dates a sentence states: (date, as written, exact day?). A month or a quarter is dated to its
    last day and is not exact; nothing is inferred beyond what the words say."""
    out: list[tuple[date, str, bool]] = []
    for pat, kind in _DATE_PATTERNS:
        for m in pat.finditer(sentence):
            try:
                d, exact = _parse(m, kind)
            except (ValueError, KeyError):
                continue
            if d is not None:
                out.append((d, m.group(0).strip(), exact))
    return out


def _month_end(y: int, mo: int) -> date:
    nxt = date(y + (mo == 12), mo % 12 + 1, 1)
    return nxt - timedelta(days=1)


def _parse(m: re.Match[str], kind: str) -> tuple[date | None, bool]:
    g = m.groups()
    if kind == "iso":
        return date(int(g[0]), int(g[1]), int(g[2])), True
    if kind == "mdy":
        return date(int(g[2]), _mon(g[0]), int(g[1])), True
    if kind == "dmy":
        return date(int(g[2]), _mon(g[1]), int(g[0])), True
    if kind == "my":
        return _month_end(int(g[1]), _mon(g[0])), False
    if kind == "part":
        y = int(g[1])
        mo = {"early": 3, "mid": 6, "late": 12}[g[0].lower()]
        return _month_end(y, mo), False
    if kind == "quarter":
        q = int(g[0] or g[2])
        y = int(g[1] or g[3])
        y = y + 2000 if y < 100 else y
        return _month_end(y, q * 3), False
    if kind == "half":
        h, y = int(g[0]), 2000 + int(g[1])
        return _month_end(y, 6 * h), False
    return None, False


def _mon(text: str) -> int:
    t = text.lower().rstrip(".")
    return MONTHS.get(t) or MONTHS[t[:3]]
