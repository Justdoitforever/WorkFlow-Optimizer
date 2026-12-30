"""One screen every reader of uploaded documents goes through before it proposes anything.

Broker notes and transcripts mix the run company's facts with other companies' (a sector note on twelve
vendors, a comp table, a "companies mentioned" list), the broker's opinions and forecasts, table rows read
as text and page furniture (a ratings key, a survey, an analyst's phone number). For each sentence or table
row the screen decides, by rules only:

1. **which company it is about**: the run company (its names and tickers, :mod:`erw.ingest.company_identity`),
   another company (a ticker or a name the document uses, or one on SEC's list of listed companies), both,
   or unclear. In a note on many companies a sentence that names nobody belongs to the company the text
   last named ("Growth algorithm: management reiterated...", under an Adobe heading); where nobody has been
   named yet it is unclear;
2. **what kind of text it is**: a fact, management guidance, the broker's forecast or opinion, a question,
   a table row (price-target or ratings history, comp table, key-data box, an exhibit's numbers) or
   boilerplate (disclosures, survey, ratings definitions, a biography, forward-looking-statement wording);
3. **whether it supports a claim**: :func:`supports` checks that a cited sentence really mentions the
   factor, KPI or driver it is cited for (``Customer concentration`` needs a customer and a share of
   revenue, not "accounted for separately").

A sentence about another company, a table row or boilerplate never becomes guidance, a KPI, a driver, a
factor, a catalyst, a risk or a debate. Where the screen cannot tell which company a sentence is about it
is not used, and the reason is kept (:class:`Verdict.reason`), so nothing is dropped silently and nothing
is guessed.

Other companies are recognised from the document itself (``Tyler Technologies (TYL)``, ``PANW:``) and from
SEC's ``company_tickers.json`` when it is in the cache. When that list cannot be read, a sector note's
sentences count only when they name the run company themselves (no carrying over from an earlier
sentence), and the screen says so (:attr:`Screen.notes`).
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from erw.ingest.company_identity import CompanyIdentity

# ------------------------------------------------------------------ kinds
FACT, GUIDANCE, FORECAST, OPINION = "fact", "guidance", "forecast", "opinion"
QUESTION, TABLE_ROW, BOILERPLATE = "question", "table_row", "boilerplate"
COMPANY, OTHER, BOTH, UNCLEAR = "company", "other", "both", "unclear"

PROSE = frozenset({FACT, GUIDANCE, FORECAST, OPINION})

# disclosure, survey and legal wording any broker or filer prints
_BOILERPLATE = re.compile(
    r"\b[A-Z]{1,3}\s?=\s?(?:Overweight|Underweight|Equal|Neutral|Buy|Sell|Hold|Outperform|Underperform|"
    r"Not Rated|Not Available|No Change)|"
    r"\b(?:YOUR|PLEASE)\b|\bratings? (?:key|definitions?|system|distribution|dispersion)\b|"
    r"\banalyst certification\b|\bimportant disclosures\b|\bregulation ac\b|\bconflicts? of interest\b|"
    r"\bforward-looking statements?\b|\bprivate securities litigation reform act\b|"
    r"\bsafe harbor\b|\bsingle factor in making (?:their|an) investment decision\b|"
    r"\bpast performance is not\b|\bthis (?:report|document|material) (?:is|has been|may) |"
    r"\bfor (?:institutional|professional) (?:investors|clients) only\b|"
    r"\bcompanies mentioned\b|\bother companies mentioned\b|\bsurvey (?:respondents|methodology)\b|"
    r"\bon a scale of\b|\b1 = \w+|\bquantitative (?:assessment|research review)\b|\bforecast stock return\b|"
    r"\bshall (?:have no|not be) liab|\ball rights reserved\b|\bno representation or warrant",
    re.I,
)
# a person's career, not the company's business ("Mr. Wadhwani previously worked at...")
_BIOGRAPHY = re.compile(
    r"\b(?:Mr|Ms|Mrs|Dr)\.?\s+[A-Z][\w'-]+\b[^.]{0,160}?\b(?:previously|served|serves|joined|has been|"
    r"was (?:named|appointed)|prior to (?:joining|that)|holds? a|graduated|board of directors of)\b|"
    r"\bprior to joining\b|\bhas served as\b|\bpreviously (?:served|worked|held)\b",
    re.I,
)
# page furniture: a sidebar's key-data box, an analyst's contact line, an exhibit caption or source line
_FURNITURE = re.compile(
    r"\bRIC:\s|\bBBG:\s|\b52[- ]?(?:wk|week) range\b|\bavg\.? daily (?:volume|value)\b|\bmarket cap\b|"
    r"\bprice \(\d{1,2} \w{3} \d{4}\)|\b12m price target\b|\bshares o/s\b|\bfree float\b|"
    r"^\s*(?:Exhibit|Figure|Table|Chart|Source)s?\s*\d*\s*[:\-–]|"
    r"\bSource:\s|\bExhibit \d+\s*[-–:]|\bprice target history\b|\brating history\b|"
    r"\bratings? and price target\b",
    re.I,
)
_RATED_PRICE = re.compile(r"\b(?:OW|UW|EW|NR|ow|uw|ew|Buy|Sell|Hold|Neutral)\s+\$\d")
_PERIOD_HEAD = re.compile(r"\b(?:FY|CY|F)?\s?'?\d{2}(?:\d{2})?[EA]\b|\b\d[QH]\d{2}[EA]?\b")
_PHONE = re.compile(r"(?:\+?\d?[-\s.]?\(?\d{3}\)?|\(\d-\d{3}\))[-\s.]\d{3}[-\s.]\d{4}\b")
# a research report's page header: the analyst's contact line next to the report's title and date
_MASTHEAD = re.compile(r"\b(?:equity research|research analyst|research associate)\b", re.I)
_DATE = re.compile(
    r"\b\d{1,2} (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* \d{4}\b|"
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* \d{1,2}, \d{4}\b",
    re.I,
)
# a table of contents or index: headings run into page numbers ("Capital Risk89-99 Liquidity Risk100-107")
_TOC = re.compile(r"[a-z]{3}\d{1,3}(?:-\d{1,3})?\b")
# a cross-reference, not a statement ("Refer to Note 26 for...", "See page 6")
_XREF = re.compile(
    r"^\W*(?:\d\s+)?(?:refer to|see|for (?:notes|further information|more information)\b)[^.]{0,60}"
    r"\b(?:note|page|item|table)s?\s+\d|\b(?:refer to|see) (?:page|note)s? \d",
    re.I,
)
_VERB = re.compile(
    r"\b(?:we|our|is|are|was|were|will|has|have|had|grew|rose|fell|declined|increased|expects?)\b", re.I
)
_NUMBER = re.compile(r"(?<![A-Za-z])[-+(]?[$€£]?\d[\d,]*(?:\.\d+)?[%x)]?(?![A-Za-z])")
_FORECAST = re.compile(
    r"\bwe (?:model|forecast|estimate|project|expect|assume|now see)\b|\bour (?:estimates?|forecasts?|"
    r"model|numbers|price target|pt)\b|\b(?:FY|CY|F)?\d{2,4}E\b|\bwe (?:raise|lower|cut|trim|tweak)\b",
    re.I,
)
_OPINION = re.compile(
    r"\bwe (?:believe|think|view|see|like|prefer|remain)\b|\bin our view\b|\bour (?:view|thesis|call)\b|"
    r"\b(?:upgrade|downgrade|reiterate|initiate)\w*\b",
    re.I,
)
_GUIDANCE = re.compile(
    r"\b(?:we|the company|management|mgmt\.?) (?:expects?|is targeting|are targeting|targets?|guides?|"
    r"anticipates?|reaffirm\w*|raised? (?:its|our) (?:outlook|guidance))\b|\bour (?:outlook|guidance|"
    r"targets?) (?:for|is|of)\b|\bwe are (?:targeting|raising|reaffirming)\b",
    re.I,
)
# words that start a sentence about the last company named ("It", "The company", "Management")
_CARRY = re.compile(
    r"^\W*(?:it|its|they|their|the company|the firm|management|mgmt\.?|this|that|ceo|cfo)\b", re.I
)

_COMPANY_VOICE = ("earnings_call", "company_presentation", "conference_transcript")
_FIRST_PERSON = re.compile(r"\b(?:we|we're|we've|our|us)\b|\bwe ' re\b", re.I)
# capitalised runs that may name a company
_CAND = re.compile(r"\b[A-Z][A-Za-z0-9&'’\-]*(?:\s+(?:&\s+)?[A-Z][A-Za-z0-9&'’\-]*){0,3}")
_TICKER_CTX = re.compile(
    r"\((?:NYSE|NASDAQ|Nasdaq|NASDAQGS)?:?\s?([A-Z]{1,5})(?:\.[A-Z]{1,2})?\*?\)|"
    r"\b([A-Z]{2,5})(?:\.(?:O|OQ|N|K|US))\b|\b([A-Z]{2,5}):\s|\b(?:NYSE|NASDAQ|Nasdaq):\s?([A-Z]{1,5})\b|"
    r"^\s*([A-Z]{2,5})\s+[-–]\s+[A-Z]"
)
_NAMED_TICKER = re.compile(
    r"\b([A-Z][\w&.’'-]*(?:\s+[A-Z][\w&.’'-]*){0,4}),?\s*\((?:NYSE|NASDAQ|Nasdaq)?:?\s?([A-Z]{1,5})"
    r"(?:\.[A-Z]{1,2})?\*?\)"
)
# acronyms and words that are tickers of some company but almost never mean it in a research note
NOT_TICKERS = frozenset(
    (
        "ARR EPS FCF EV PE PT DCF NTM LTM YOY QOQ CAGR GAAP TAM SAM AI IT US UK EU CEO CFO COO CTO IR ROE "
        "ROIC ROA EBIT EBITDA NIM NII NRR RPO ACV TCV SMB SAAS API GPU CPU PC IP IPO ESG FX CC OW UW EW NC "
        "NA NM NR NE MA RD SKU LLM GM OM COGS SGA OPEX CAPEX WACC NOPAT DSO BPS USD ADR FY CY YTD TTM MAU "
        "DAU ARPU GMV AUM CET RWA NPL SSS NAV FFO AFFO PEG ASP TEV KPI CIO CISO VC GA MCP ALL ANY ARE CAN "
        "FOR HAS NEW ONE OUT SEE TWO WELL REAL ON SO BY BE DO GO AND THE BBG RIC LLC INC COM CRM ERP HR "
        "CX DX DM QA PR OK UBS JPM WF DB GS MS BOFA CITI EST PF BB OP UP MP AM PM ET PT EPS TLAC LTD CIO "
        "AFS AOCI CECL CCAR SCB GSIB SEC FDIC OCC FRB FED IRS"
    ).split()
)
# capitalised words that are not company names even if some company is called that
_NOT_NAMES = frozenset(
    (
        "the we our in on at for and but while although however this that these those it its they their "
        "management mgmt growth revenue total net new key our risks risk upside downside valuation "
        "summary highlights source exhibit figure table q1 q2 q3 q4 fy cy price target rating "
        "overweight underweight neutral buy sell hold outperform underperform equal weight street "
        "consensus guidance company companies customer customers"
    ).split()
)
# words many company names share: a name made only of these is not taken as a company without its ticker
_GENERIC = frozenset(
    (
        "global international american america united national first general new capital financial "
        "digital technologies technology systems solutions holdings group partners energy resources "
        "market markets research report industries industry services software data cloud networks "
        "north south east west pacific atlantic us usa world one bank trust investors investment "
        "health medical life sciences realty properties income growth value fund acquisition corp"
    ).split()
)
_SUFFIX = re.compile(
    r"[,]?\s+(?:inc|corp|corporation|co|company|ltd|llc|plc|holdings|group|sa|se|ag|nv|lp|limited)\.?$",
    re.I,
)


def _core(name: str) -> str:
    n = re.sub(r"/.*$", "", name).replace("’", "'")
    n = re.sub(r"'s$", "", n.strip(" .,*"))
    prev = None
    while prev != n:
        prev, n = n, _SUFFIX.sub("", n).strip(" .,")
    n = re.sub(r"^the\s+", "", n, flags=re.I)
    return re.sub(r"\s+", " ", n).lower()


@lru_cache(maxsize=4)
def _book_from(path: str, mtime: float) -> tuple[Mapping[str, str], Mapping[str, tuple[str, ...]]]:
    """(core name -> ticker, ticker -> core names) from SEC's company_tickers.json."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = list(data.values()) if isinstance(data, dict) else list(data or [])
    by_core: dict[str, str] = {}
    by_ticker: dict[str, list[str]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        t, title = str(r.get("ticker") or "").upper(), str(r.get("title") or "")
        core = _core(title)
        if t and core:
            by_core.setdefault(core, t)
            by_ticker.setdefault(t, []).append(core)
    return by_core, {k: tuple(v) for k, v in by_ticker.items()}


def listed_companies(
    cache_dir: Path | None = None,
) -> tuple[Mapping[str, str], Mapping[str, tuple[str, ...]]] | None:
    """SEC's listed companies from the cache (never fetched here). ``None`` when the file is not there or
    cannot be read: the caller then recognises other companies from the document alone, and says so."""
    if os.environ.get("ERW_SCREEN_COMPANY_LIST", "").strip() == "0":
        return None  # turned off (the tests: same verdicts with or without a cache on the machine)
    if cache_dir is None:
        try:
            from erw.config import settings

            cache_dir = settings().cache_dir
        except Exception:  # noqa: BLE001 - no settings, no list
            return None
    path = cache_dir / "sec" / "company_tickers.json"
    try:
        return _book_from(str(path), path.stat().st_mtime)
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------ verdicts
@dataclass(frozen=True)
class Verdict:
    about: str  # company | other | both | unclear
    kind: str  # fact | guidance | forecast | opinion | question | table_row | boilerplate
    others: tuple[str, ...] = ()  # the other companies it names (tickers or names)
    reason: str = ""  # why it cannot be used ("" when it can)

    @property
    def usable(self) -> bool:
        """The run company's own prose: may back a KPI, driver, factor, catalyst, risk or debate."""
        return self.about == COMPANY and self.kind in PROSE


def _kind(s: str, doc_type: str) -> tuple[str, str]:
    # a page footer run into the sentence ("... about 18%. © COPYRIGHT 2026, ...") is cut, not counted
    flat = re.sub(r"\s*(?:©|\bCOPYRIGHT\b).*$", "", _PHONE.sub(" ", s)) or s
    if _BOILERPLATE.search(flat):
        return BOILERPLATE, "disclosure, survey or ratings-key wording"
    if _BIOGRAPHY.search(flat):
        return BOILERPLATE, "a biography, not the company's business"
    if flat.rstrip(" \"'”’)").endswith("?"):
        return QUESTION, "a question, not a statement"
    if _XREF.search(flat):
        return BOILERPLATE, "a cross-reference to another page or note"
    if len(_TOC.findall(flat)) >= 3:
        return TABLE_ROW, "a table of contents or index"
    if _PHONE.search(s) and _MASTHEAD.search(s) and _DATE.search(s):
        return TABLE_ROW, "a report's page header (analyst contact line, title and date)"
    if _FURNITURE.search(flat):
        return TABLE_ROW, "page furniture (key-data box, exhibit caption or source line)"
    if len(_RATED_PRICE.findall(flat)) >= 2:
        return TABLE_ROW, "a ratings and price-target table"
    heads = len(_PERIOD_HEAD.findall(flat))
    if (heads >= 3 or (heads and len(flat.split()) <= 8)) and not _VERB.search(flat):
        return TABLE_ROW, "a table's header row or cell"
    words = flat.split()
    nums = len(_NUMBER.findall(flat))
    if nums >= 6 and nums >= 0.3 * len(words):
        return TABLE_ROW, "a table's numbers read as text"
    if doc_type in ("earnings_call", "company_presentation", "conference_transcript") and _GUIDANCE.search(
        flat
    ):
        return GUIDANCE, ""
    if _FORECAST.search(flat):
        return FORECAST, ""
    if _OPINION.search(flat):
        return OPINION, ""
    return FACT, ""


def kind(s: str, doc_type: str = "") -> tuple[str, str]:
    """(kind, why) for one sentence: fact | guidance | forecast | opinion | question | table_row |
    boilerplate, and the reason when it is not prose. Says nothing about which company it is about."""
    return _kind(s, doc_type)


def prose(s: str, doc_type: str = "") -> bool:
    """A statement a reader may cite (a fact, guidance, forecast or opinion): not a question, a table's
    numbers, page furniture, disclosure or survey wording, or a biography. Says nothing about which
    company it is about (that needs a :class:`Screen`)."""
    return _kind(s, doc_type)[0] in PROSE


# a sidebar's heading run into a sentence by the PDF reader ("... free cash flow of $2.44B tracked Quarterly
# Forecasts (FYE Nov) meaningfully above expectations"): headings brokers print beside the text
_SIDEBAR = re.compile(
    r"\s+(?:(?:Quarterly|Annual) (?:Forecasts|Estimates)(?: \((?:FYE?|CY|FY)[^)]{0,20}\))?|"
    r"(?:Key (?:Data|Metrics|Changes|Statistics)|Price Performance|Company (?:Data|Summary|Description)|"
    r"Valuation (?:Summary|Metrics)|(?:Estimates?|Financial|Earnings) Summary|(?:Stock|Trading|Market) "
    r"Data) \((?:FYE?|CY|FY)[^)]{0,20}\))(?=\s)"
)
_BULLET = re.compile(r"^\s*(?:\([-+=~]\)|[-–—•·▪■►*+]|\d{1,2}[.)])\s+")
_FOOTER = re.compile(r"\s*(?:©|\bCOPYRIGHT\b|\bPage \d+ of \d+\b).*$")
_PREFIX = r"(?:non|pre|post|re|co|multi|mid|sub|semi|anti|over|under|high|low|single|double|year|quarter)"


def clean_quote(s: str) -> str:
    """A sentence as a report may quote it: without the page furniture a PDF reader runs into it (a list
    bullet, a page header's contact line, a footer, a sidebar's heading in the middle of the sentence) and
    with the hyphens a line break split put back ("non- GAAP", "newly -acquired", a soft hyphen). The
    words of the sentence are not changed. "" when nothing of a sentence is left."""
    t = re.sub(r"[\ufffe\uffff\u00ad]\s*", "-", str(s or ""))
    t = _FOOTER.sub("", _PHONE.sub(" ", t))
    t = _BULLET.sub("", t)
    t = _SIDEBAR.sub("", t)
    t = re.sub(rf"\b({_PREFIX})- (?=\w)", r"\1-", t, flags=re.I)
    t = re.sub(r"(?<=[a-z]) -(?=[a-z])", "-", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t.split()) >= 4 else ""


def evidence_check(topic_name: str, keywords: Iterable[str]) -> Callable[[str], bool]:
    """The check a cited sentence must pass to back ``topic_name``: prose, and :func:`supports`."""
    kws = tuple(keywords)
    return lambda s: prose(s) and supports(s, topic_name, kws)


@dataclass
class Screen:
    """The screen for one run company and one document (or a set of texts read together).

    ``scope``: "sector" for a note on many companies (a sentence must name the company, or follow one that
    does); "company" for a document about the run company (a sentence that names nobody is about it).
    ``doc_text``: the whole document, to learn the other companies it names (its tickers and the names it
    pairs with them) and the words it uses in lower case (ordinary words, not names)."""

    identity: CompanyIdentity
    scope: str = "company"
    doc_type: str = ""
    doc_text: str = ""
    listed: tuple[Mapping[str, str], Mapping[str, tuple[str, ...]]] | None = None
    notes: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._mine = self.identity.mention_pattern()
        own = {t.upper() for t in self.identity.all_tickers}
        self._own_tickers = own
        own_names = {_core(n) for n in self.identity.names if n}
        own_names |= {_core(m) for m in self.identity.members if m}
        self._own_names = {n for n in own_names if n}
        text = self.doc_text
        self._lower = set(re.findall(r"\b[a-z][a-z'\-]{2,}\b", text))
        # tickers the document plainly uses as tickers, and the names it pairs with them
        self._doc_tickers: set[str] = set()
        for m in _TICKER_CTX.finditer(text):
            t = next((g for g in m.groups() if g), "")
            if len(t) < 2 or t in NOT_TICKERS or t in own or _abbreviation(text, m.start(), t):
                continue
            if self.listed is None or t in self.listed[1]:
                self._doc_tickers.add(t)
        self._doc_names: dict[str, str] = {}
        for m in _NAMED_TICKER.finditer(text):
            name, t = _core(m.group(1)), m.group(2)
            if t not in self._doc_tickers or name in self._own_names or not name:
                continue
            self._doc_names[name] = t
            first = name.split()[0]
            if len(first) >= 4 and first not in self._lower and first not in _NOT_NAMES:
                self._doc_names.setdefault(first, t)
        # products the company sells under its own name ("Adobe Firefly"): never another company
        self._own_products: set[str] = set()
        for n in self.identity.names:
            if len(n) >= 3:
                for m in re.finditer(rf"\b{re.escape(n)}\s+([A-Z][\w'-]+)", text):
                    self._own_products.add(m.group(1).lower())
        if self.listed is None and self.scope == "sector":
            self.notes.append(
                "SEC's list of listed companies could not be read from the cache, so other companies are "
                "recognised only by the tickers this document prints; in this note only sentences that "
                "name the company themselves were used."
            )

    # ---------------------------------------------------------------- who
    def others_in(self, s: str) -> list[str]:
        """Other companies ``s`` names (tickers, or names), in the order they appear."""
        found: list[tuple[int, str]] = []
        for m in re.finditer(r"\b[A-Z]{2,5}\b", s):
            t = m.group(0)
            if t in self._own_tickers or t in NOT_TICKERS:
                continue
            if t in self._doc_tickers or (
                self.listed is not None
                and len(t) >= 4
                and t in self.listed[1]
                and t.lower() not in self._lower
            ):
                found.append((m.start(), t))
        for m in _CAND.finditer(s):
            cand = m.group(0)
            words = cand.split()
            # a run's leading words are often a heading or a sentence start: try every sub-run
            for i in range(len(words)):
                for j in range(len(words), i, -1):
                    name = _core(" ".join(words[i:j]))
                    hit = self._name(name)
                    if hit:
                        found.append((m.start() + len(" ".join(words[:i])), hit))
                        break
                else:
                    continue
                break
        seen: dict[str, int] = {}
        for pos, who in sorted(found):
            seen.setdefault(who, pos)
        return list(seen)

    def _name(self, name: str) -> str:
        if not name or len(name) < 3 or name in self._own_names or name in _NOT_NAMES:
            return ""
        first = name.split()[0]
        if first in self._own_products or name in self._own_products:
            return ""
        if name in self._doc_names:
            return self._doc_names[name]
        if self.listed is None:
            return ""
        t = self.listed[0].get(name, "")
        if not t or t in self._own_tickers:
            return ""
        if " " not in name and (
            len(name) < 4
            or name in self._lower
            or len(re.findall(rf"\b{re.escape(name)}\b", self.doc_text, re.I)) < 2
        ):
            # one ordinary word ("target", "perfect"), or a name the document uses once: only with its ticker
            return ""
        if not any(
            w not in _GENERIC and w.upper() not in NOT_TICKERS and w not in self._lower for w in name.split()
        ):
            return ""  # "Global AI", "First Capital": generic words, a heading more often than a company
        return t

    @property
    def many_companies(self) -> bool:
        """The document prints two or more other companies' tickers: a note on many companies."""
        return len(self._doc_tickers) >= 2

    def names_company(self, s: str) -> bool:
        return bool(self._mine.search(s))

    def about(self, s: str, subject: str = "") -> tuple[str, tuple[str, ...], str]:
        """(about, other companies named, the subject for the next sentence)."""
        others = tuple(self.others_in(s))
        m = self._mine.search(s)
        if others and self.doc_type in _COMPANY_VOICE and _FIRST_PERSON.search(s):
            # management speaking ("we are extending Acrobat to Microsoft Copilot"): the company's own words
            return COMPANY, others, COMPANY
        if m and len(others) >= 2:
            # a list of companies ("highlights from Adobe, Autodesk, CrowdStrike..."): about none in
            # particular, and the text after it is not about the company either
            return BOTH, others, ""
        if m and others:
            # the company named first is the sentence's subject ("Adobe trades below INTU")
            first_other = min(s.find(o) if s.find(o) >= 0 else len(s) for o in others)
            about = COMPANY if m.start() <= first_other else BOTH
            return about, others, COMPANY if about == COMPANY else OTHER
        if m:
            return COMPANY, (), COMPANY
        if others:
            return OTHER, others, OTHER
        # names nobody: the last company named, if any
        if self.scope == "sector":
            if self.listed is None:
                return UNCLEAR, (), subject
            return (subject or UNCLEAR), (), subject
        if subject == OTHER and _CARRY.search(s):
            return OTHER, (), OTHER
        return COMPANY, (), COMPANY

    # ---------------------------------------------------------------- verdicts
    def sentence(self, s: str, subject: str = "") -> tuple[Verdict, str]:
        """The verdict on one sentence, and the subject for the next one."""
        about, others, nxt = self.about(s, subject)
        kind, why = _kind(s, self.doc_type)
        reason = why
        if not reason:
            if about == OTHER:
                reason = "about another company" + (
                    f" ({', '.join(others[:3])})" if others else " (named earlier)"
                )
            elif about == BOTH:
                reason = (
                    f"a list of companies ({', '.join(others[:3])}...), not about this one in particular"
                    if len(others) >= 2
                    else f"names another company first ({others[0]})"
                )
            elif about == UNCLEAR:
                reason = "a note on many companies, and this sentence does not say which one it is about"
        return Verdict(about, kind, others, reason), nxt

    def walk(self, pages: Iterable[tuple[int, str]]) -> list[tuple[int, str, Verdict]]:
        """Every sentence of the pages, in order, with its verdict (the subject carries across pages)."""
        from erw.agents.stage2_sources import sentences

        out = []
        subject = COMPANY if self.scope != "sector" else ""
        for page, text in pages:
            for s in sentences(text):
                v, nxt = self.sentence(s, subject)
                if v.kind in PROSE:  # a table row or a disclosure does not change who the text is about
                    subject = nxt
                out.append((page, s, v))
        return out

    def row(self, label: str, table: str = "") -> Verdict:
        """The verdict on one table row (its label and the table's title)."""
        others = tuple(self.others_in(label))
        names_me = bool(self._mine.search(label))
        if others:
            return Verdict(OTHER, TABLE_ROW, others, f"a row for another company ({', '.join(others[:3])})")
        if names_me and _company_row(label, self.identity):
            return Verdict(
                COMPANY, TABLE_ROW, (), "a row naming the company itself: a comp or price-target table"
            )
        if re.search(
            r"price target|target price|rating history|ratings? (?:and|&) price|comp(?:arable)?s? table|"
            r"peer (?:comp|valuation)|valuation comps?|companies mentioned",
            f"{table} {label}",
            re.I,
        ):
            return Verdict(COMPANY, TABLE_ROW, (), "a price-target, ratings or comp table")
        return Verdict(COMPANY, FACT)


def _abbreviation(text: str, at: int, t: str) -> bool:
    """ "Rubrik Agent Cloud (RAC)", "Net New ARR (NNARR)": the letters spell the words before them."""
    words = re.findall(r"[A-Za-z][\w'-]*", text[max(0, at - 80) : at])
    for n in range(2, min(len(words), 6) + 1):
        if "".join(w[0] for w in words[-n:]).upper() == t:
            return True
    return False


def _company_row(label: str, identity: CompanyIdentity) -> bool:
    """A row labelled with the company's name or ticker alone ("Adobe Inc. (ADBE)"): a table of
    companies, not a line of the company's accounts ("Adobe Digital Media revenue" is a line)."""
    rest = identity.without_names(label)
    rest = re.sub(
        r"[()*,.:\s-]+|\b(?:inc|corp|co|ltd|ow|uw|ew|nr|buy|sell|hold|neutral)\b", " ", rest, flags=re.I
    )
    return not rest.strip()


def screen_for(
    identity: CompanyIdentity,
    scope: str = "company",
    doc_type: str = "",
    doc_text: str = "",
    cache_dir: Path | None = None,
) -> Screen:
    return Screen(identity, scope, doc_type, doc_text, listed_companies(cache_dir))


# ------------------------------------------------------------------ evidence
@dataclass(frozen=True)
class Topic:
    """What a sentence must say to back a factor: a keyword alone is not enough when it is ambiguous.

    ``weak``: keywords that count only with one of their context words in the same sentence;
    ``needs``: a pattern the sentence must also match; ``never``: wording that rules the sentence out."""

    weak: Mapping[str, str] = field(default_factory=dict)
    needs: str = ""
    never: str = ""


# Generic (any company, any industry): the ambiguous words of the Stage 2 factor scans.
TOPICS: dict[str, Topic] = {
    "Customer concentration": Topic(
        needs=r"\b(?:customers?|clients?|distributors?|resellers?|channel partners?|government|largest)\b"
        r"[^.]{0,200}(?:\d+(?:\.\d+)?\s?%|percent|accounted for)",
        never=r"\baccounted for (?:as|separately|under|using|at fair value|in)\b",
    ),
    "Supply and capacity commitments": Topic(
        weak={
            "capacity": r"suppl|manufactur|production|data cent|compute|purchase|commit|plant|fab|"
            r"warehouse|fleet|inventor|wafer|power",
        },
        never=r"loss[- ]absorbing capacity|\bgtm capacity|sales capacity|debt capacity|capacity to pay|"
        r"in (?:his|her|their|its) capacity",
    ),
    "Capital allocation": Topic(
        weak={
            "acquisition": r"acquisitions? of\b|\bacquired?\b|\bm&a\b|\bpurchase price\b|"
            r"\b(?:completed|announced|pending|closed|strategic|bolt-on|tuck-in)\b[^.]{0,40}acquisitions?",
        },
        never=r"\b(?:user|customer|client|account|talent|subscriber|member|data) acquisition",
    ),
    "Foreign exchange": Topic(weak={"currency": r"exchange|fluctuat|foreign|dollar|\bfx\b|translation"}),
    "Geopolitics": Topic(
        weak={
            "war": r"geopolit|military|invasion|ukraine|russia|middle east|armed|hostilit|sanction",
            "conflict": r"geopolit|military|armed|region|war\b|hostilit|sanction",
            "Taiwan": r"geopolit|tension|china|strait|conflict",
        },
        never=r"conflicts? of interest",
    ),
    "Cybersecurity": Topic(
        weak={"breach": r"cyber|data|security|system|information|hack|intrusion|privacy"},
        never=r"breach(?:es)? (?:in|of) (?:risk appetite|limits?|covenants?|contract)",
    ),
    "Climate, energy and power": Topic(
        weak={
            "energy": r"cost|price|consum|suppl|grid|electric|renewable|emission|fuel|climate|efficien",
            "power": r"cost|price|consum|suppl|grid|electric|renewable|emission|fuel|outage|data cent",
        },
        never=r"pricing power|purchasing power|earnings power|power of attorney|voting power",
    ),
    # "demands" as a verb ("what the workflow demands at speed") is not customers' demand
    "Customer demand and spending cycles": Topic(
        never=r"demand deposits?|on[- ]demand|\bdemands (?:at|that|of|a|an|the)\b"
    ),
    "Regulation and litigation": Topic(never=r"securities litigation reform act"),
    # a "content / talent supply chain" is a workflow, not suppliers
    "Supply chain": Topic(never=r"\b(?:content|talent|information|data|marketing|creative) supply chain"),
}


def keyword_hits(s: str, keywords: Iterable[str]) -> list[str]:
    return [
        k
        for k in keywords
        if re.search(rf"(?<![A-Za-z]){re.escape(k)}(?:s|es|d|ed|ing)?(?![A-Za-z])", s, re.I)
    ]


def supports(s: str, topic_name: str, keywords: Iterable[str]) -> bool:
    """Whether sentence ``s`` backs ``topic_name``: it names one of the topic's keywords in that sense.

    A keyword the topic marks as weak counts only with one of its context words; the topic's ``needs``
    must match and its ``never`` must not. Topics without rules accept any keyword."""
    hits = keyword_hits(s, keywords)
    if not hits:
        return False
    rule = TOPICS.get(topic_name)
    if rule is None:
        return True
    if rule.never and re.search(rule.never, s, re.I):
        return False
    if rule.needs and not re.search(rule.needs, s, re.I):
        return False
    strong = [k for k in hits if k not in rule.weak]
    if strong:
        return True
    return any(re.search(rule.weak[k], s, re.I) for k in hits)


def usable_sentences(
    screen: Screen, pages: Iterable[tuple[int, str]]
) -> tuple[list[tuple[int, str]], list[dict[str, Any]]]:
    """(page, sentence) the run company's own prose, and what was left out with the reason."""
    kept, left = [], []
    for page, s, v in screen.walk(pages):
        if v.usable:
            kept.append((page, s))
        else:
            left.append({"page": page, "text": s[:200], "about": v.about, "kind": v.kind, "reason": v.reason})
    return kept, left


# ------------------------------------------------------------------ stored documents
SCREEN_VERSION = 1  # bump when the rules change (the per-document cache below is keyed by it)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


@dataclass
class Screened:
    """One stored document after the screen: what every reader may use, and what was left out and why."""

    values: list[dict[str, Any]]
    statements: list[dict[str, Any]]
    points: list[dict[str, Any]]
    view_ok: bool
    usable: list[tuple[int, str]]  # the company's own prose, (page, sentence)
    left_out: list[dict[str, Any]]  # {what, page, text, reason}
    notes: list[str]


_CACHE: dict[tuple[str, ...], _Decision] = {}


def screen_record(rec: dict[str, Any], identity: CompanyIdentity, cache_dir: Path | None = None) -> Screened:
    """Screen a stored document (:mod:`erw.services.research_docs`): its table values, transcript
    statements, talking points, the broker's view and its sentences."""
    pages_all = rec.get("text") or []
    keep = set(rec.get("content_pages") or range(1, len(pages_all) + 1))
    pages = [(n, t) for n, t in enumerate(pages_all, 1) if n in keep and isinstance(t, str)]
    listed = listed_companies(cache_dir)
    key = (
        str(rec.get("doc_id", "")),
        str(rec.get("sha256", "")),
        str(rec.get("scope", "")),
        str(rec.get("doc_type", "")),
        json.dumps([[v.get("label"), v.get("table")] for v in rec.get("values") or []], default=str),
        json.dumps([s.get("quote") for s in rec.get("statements") or []], default=str),
        json.dumps([p.get("text") for p in rec.get("points") or []], default=str),
        json.dumps(rec.get("view") or {}, sort_keys=True, default=str),
        identity.name,
        ",".join(identity.all_tickers),
        "listed" if listed is not None else "no list",
        str(SCREEN_VERSION),
    )
    hit = _CACHE.get(key) if pages else None
    if hit is None:
        hit = _decide(rec, identity, pages, listed)
        if pages:
            if len(_CACHE) > 64:
                _CACHE.clear()
            _CACHE[key] = hit
    keep_v, keep_s, keep_p, view_ok, usable, left, notes = hit
    vals, sts, pts = rec.get("values") or [], rec.get("statements") or [], rec.get("points") or []
    return Screened(
        [vals[i] for i in keep_v],
        [sts[i] for i in keep_s],
        [pts[i] for i in keep_p],
        view_ok,
        list(usable),
        [dict(x) for x in left],
        list(notes),
    )


_Decision = tuple[
    tuple[int, ...],
    tuple[int, ...],
    tuple[int, ...],
    bool,
    tuple[tuple[int, str], ...],
    tuple[dict[str, Any], ...],
    tuple[str, ...],
]


def _decide(
    rec: dict[str, Any],
    identity: CompanyIdentity,
    pages: list[tuple[int, str]],
    listed: tuple[Mapping[str, str], Mapping[str, tuple[str, ...]]] | None,
) -> _Decision:
    doc_type = str(rec.get("doc_type") or "")
    # the company's own documents (its calls, releases, presentations) speak for it whatever other
    # companies they name; only a broker's or an industry note on many companies is screened as one
    own_voice = doc_type in _COMPANY_VOICE or (rec.get("auto_source") or {}).get("origin") == "edgar"
    scope = "sector" if rec.get("scope") == "sector" and not own_voice else "company"
    screen = Screen(identity, scope, doc_type, "\n".join(t for _, t in pages), listed)
    walked = screen.walk(pages)
    by_text = {_norm(s)[:60]: v for _, s, v in walked}
    left: list[dict[str, Any]] = []

    def verdict_of(text: str, page: Any) -> Verdict:
        n = _norm(text)[:60]
        v = by_text.get(n)
        if v is None:  # a quote cut differently: the walk's sentence that starts the same way
            v = next(
                (
                    vv
                    for k, vv in by_text.items()
                    if n[:40] and (k.startswith(n[:40]) or n.startswith(k[:40]))
                ),
                None,
            )
        if v is None:
            v, _ = screen.sentence(text, COMPANY if scope != "sector" else "")
        return v

    values: list[int] = []
    for i, val in enumerate(rec.get("values") or []):
        rv = screen.row(str(val.get("label") or ""), str(val.get("table") or ""))
        if rv.kind == TABLE_ROW:
            left.append(
                {
                    "what": "table row",
                    "page": val.get("page"),
                    "text": str(val.get("label")),
                    "reason": rv.reason,
                }
            )
        else:
            values.append(i)
    statements: list[int] = []
    for i, st in enumerate(rec.get("statements") or []):
        sv = verdict_of(str(st.get("quote") or ""), st.get("page"))
        if sv.about in (OTHER, BOTH) or sv.kind in (QUESTION, BOILERPLATE, TABLE_ROW):
            why = sv.reason or "not the company's own statement"
            left.append(
                {
                    "what": "statement",
                    "page": st.get("page"),
                    "text": str(st.get("quote"))[:200],
                    "reason": why,
                }
            )
        else:
            statements.append(i)
    points: list[int] = []
    for i, pt in enumerate(rec.get("points") or []):
        pv = verdict_of(str(pt.get("text") or ""), pt.get("page"))
        if pv.usable:
            points.append(i)
        else:
            left.append(
                {
                    "what": "talking point",
                    "page": pt.get("page"),
                    "text": str(pt.get("text"))[:200],
                    "reason": pv.reason,
                }
            )
    view = rec.get("view") or {}
    view_ok = True
    if scope == "sector" and (view.get("rating") or view.get("price_target") is not None):
        quotes = [view.get("rating_quote") or "", *(view.get("field_quotes") or {}).values()]
        quotes = [q for q in quotes if q]
        verdicts = [verdict_of(q, view.get("page")) for q in quotes]
        # the rating and target must be read from a passage about the company, not a peer's
        if verdicts and all(v.about == OTHER for v in verdicts):
            view_ok = False
            left.append(
                {
                    "what": "broker view",
                    "page": view.get("page"),
                    "text": quotes[0][:200],
                    "reason": verdicts[0].reason,
                }
            )
    usable = [(p, s) for p, s, v in walked if v.usable]
    notes = list(screen.notes)
    n_sent = sum(1 for _, _, v in walked if not v.usable)
    if left or n_sent:
        kinds: dict[str, int] = {}
        for x in left:
            kinds[x["what"]] = kinds.get(x["what"], 0) + 1
        parts = [f"{n} {w}{'s' if n != 1 else ''}" for w, n in kinds.items()]
        if n_sent:
            parts.append(f"{n_sent} sentence{'s' if n_sent != 1 else ''}")
        notes.append(
            "Left out as not the company's own facts, guidance or views (another company, a table row, "
            "disclosure or survey wording, or unclear which company): " + ", ".join(parts) + "."
        )
    return tuple(values), tuple(statements), tuple(points), view_ok, tuple(usable), tuple(left), tuple(notes)


__all__ = [
    "SCREEN_VERSION",
    "Screened",
    "screen_record",
    "BOILERPLATE",
    "COMPANY",
    "OTHER",
    "TABLE_ROW",
    "TOPICS",
    "evidence_check",
    "prose",
    "Screen",
    "Topic",
    "Verdict",
    "listed_companies",
    "screen_for",
    "supports",
    "usable_sentences",
]
