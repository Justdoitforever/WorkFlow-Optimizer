"""Stage 2 peer set: who names each competitor, and in what order they are suggested.

The analyst's rule: a peer named by the company's own management comes first, one named by sell-side
analysts second, and the industry pack's generic list last, only to fill gaps.

1. **Management**: the 10-K (Item 1 "Competition", and sentences about competition in Item 1, Item 1A
   and Item 7), earnings-call and conference transcripts, and company presentations among the run's
   documents.
2. **Analysts**: broker and industry reports among the run's documents. A company can be named two ways,
   and both are kept, labelled: a **business competitor** ("competition from X") or a **valuation comp**
   (a comp table, "trades at a discount to peers such as X"). Brokers are weighted by how many name the
   company and how recent their reports are.
3. **Pack**: the industry pack's starter list. Used only while fewer than ``MIN_LISTED`` listed peers are
   named, ranked last and labelled generic.

Names are resolved against SEC's list of listed companies (``company_tickers.json``, about 10,000 rows,
cached through the shared ``SecClient``) plus a small table of brand names (``company_aliases.json``). A
name that is clearly listed as a competitor but is not on SEC's list (a private company, or one listed
only outside the US) is kept as a competitor and flagged: it has no filings here, so it cannot give a
valuation multiple.

Nothing in this module knows a company or an industry: it reads whatever the sources say. A supplier, a
customer or a partner named near a cue word is not a peer (``related_party``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from erw.agents.stage2_sources import clauses
from erw.domain.stages.stage2_business import SourceRef, has_financials
from erw.ingest.sec import SecClient, SecError

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
MIN_LISTED = 5  # the pack fills the list only up to this many listed peers
MAX_SOURCES = 6  # passages kept per peer (the strongest per source first)

STOP = {
    # technology words and acronyms that happen to be tickers ("IP" = International Paper)
    *"ip api apis soc socs dpu dpus nic nics ssd pc pcs os it ar vr infiniband ethernet fibre".split(),
    "channel",
    *"arm-based x86 patents proprietary rights trademarks license licenses edge networking".split(),
    *"solutions platforms devices".split(),
    *"a an and as at by for from in into of on or the to with".split(),
    # question words and speaker labels that start transcript lines
    *"how what why when where who which can could would will do does did is are so but if then now".split(),
    *"next ceo cfo coo cto ir operator moderator speaker participant host our we us these those".split(),
    *"this that they their some many other others such certain including include includes also".split(),
    *"while although however competition competitors competitor company companies".split(),
    "in addition",
    *"inc inc. corp corp. corporation ltd llc plc co co. item part table contents".split(),
    *"united states u.s. china europe asia taiwan japan korea india america north south".split(),
    *"data center centers cloud ai gpu gpus cpu cpus asic asics fpga software hardware systems".split(),
    *"products services markets market industry customers question analyst thank thanks yes okay".split(),
    *"good great january february march april may june july august september october november".split(),
    *"december first second third fourth fiscal quarter year annual report form sec".split(),
    # report furniture
    *"exhibit figure overweight underweight outperform underperform consensus estimates".split(),
    *"guidance continued rising".split(),
}
# first words many companies share: alone they say nothing about which company is meant
PLACE_WORDS = {
    *"american british canadian national united general first international global pacific atlantic".split(),
    *"southern northern western eastern southwest northwest northeast southeast central royal new".split(),
    *"alaska hawaiian texas california florida spirit frontier liberty pioneer summit horizon".split(),
}
COUNTRY_TAIL = {"states", "kingdom", "nations", "arab"}
# Capitalised finance shorthand that is also somebody's ticker (ARR = Armour Residential REIT). A bare
# ticker never counts when it is one of these; the company's name still does.
ACRONYMS = {
    *"ARR EPS FCF EV PE PT DCF NTM LTM YOY QOQ CAGR GAAP TAM SAM AI IT US UK EU CEO CFO COO CTO IR".split(),
    *"ROE ROIC ROA EBIT EBITDA NIM NII NRR RPO ACV TCV SMB SAAS API GPU CPU PC IP IPO ESG FX CC OW".split(),
    *"UW EW NC NA NM MA RD SKU SKUS LLM LLMS GM OM COGS SGA OPEX CAPEX WACC NOPAT DSO BPS USD ADR".split(),
    *"FY CY YTD TTM MAU DAU ARPU GMV AUM CET RWA NPL SSS NAV FFO AFFO PEG ASP TEV KPI KPIS CIO CISO".split(),
    *"VC VCS GA MCP ALL ANY ARE CAN FOR HAS NEW ONE OUT SEE TWO WELL REAL ON SO BY BE DO GO".split(),
}
NAME_SUFFIXES = {
    *"inc corp corporation co com company ltd llc plc holdings group the sa se ag nv lp limited".split()
}

# ------------------------------------------------------------------ cue words
_COMPETE = (
    r"\bcompet(?:e|es|ed|ing|ition|itors?|itive(?!\s+(?:pay|compensation|salar\w+|benefits?|wages?)))\b"
    r"|\brivals?\b"
)
COMPETE = re.compile(_COMPETE, re.I)
# Wider words that make the surrounding passage a competitive one ("could threaten our penetration")
COMPETE_WIDE = re.compile(
    _COMPETE + r"|\bthreat(?:en\w*)?\b|\bshare\s+loss|\b(?:los\w+|ced\w+)\s+(?:market\s+)?share\b"
    r"|\bdisplac\w+|\bdisruptors?\b|\bnew\s+entrants?\b",
    re.I,
)
VALUE = re.compile(
    r"\b(?:peers?|peer\s+(?:group|set)|comps|comparables?|comparable\s+companies|comp\s+(?:group|set))\b",
    re.I,
)
MULTIPLE = re.compile(
    r"\d\s?x\b|\bmultiples?\b|\bEV\s?/|\bP\s?/\s?E\b|\bvaluation\b|\btrad(?:es|ing)\s+at\b"
    r"|\bdiscount\b|\bpremium\b",
    re.I,
)
# A supplier, customer or partner is not a peer: comps should share the business model and economics.
# These phrases, near a name, say how the company relates to it ("TSMC, our foundry partner").
SUPPLY_CHAIN = re.compile(
    r"\bour\s+(?:[\w\-]+\s+){0,2}(?:suppliers?|foundr(?:y|ies)|vendors?|(?:contract\s+)?manufacturers?"
    r"|partners?|customers?|clients?|distributors?|landlords?)\b"
    r"|\b(?:we|the\s+company)\s+(?:rely|relies|depend|depends)\s+on\b"
    r"|\b(?:manufactured|fabricated|supplied|produced|packaged|assembled)\s+(?:\w+\s+)?by\b"
    r"|\b(?:purchase[sd]?|buys?|bought|sourced?|sources)\s+(?:[\w\-]+\s+){0,4}from\b"
    r"|\bfoundr(?:y|ies)\b|\bsupplier\s+(?:to|for|of)\s+(?:us|our)\b|\bcustomers?\s+(?:such\s+as|like|including)\b",
    re.I,
)
PARTNER = re.compile(
    r"\bpartner(?:ship|ed|ing)?s?\s+(?:with|such\s+as|like|including)\b|\bintegrat\w+\s+with\b"
    r"|\bavailable\s+(?:in|inside|on|within)\b|\bacquir\w+\b|\bacquisition\s+of\b",
    re.I,
)
_RIVAL = re.compile(r"\bcompet\w*|\brivals?\b", re.I)

# What introduces a list of names. ``strong`` says competitor by itself; ``plain`` ("vendors such as")
# and ``peers`` ("peers such as") take their meaning from the passage around them.
TRIGGER = re.compile(
    r"(?P<strong>\bcompet\w+\s+(?:from|with|against)|\b(?:competitors?|rivals?)\s*,?\s*"
    r"(?:such\s+as|like|including|include[sd]?|are|:)"
    r"|\b(?:threats?|pressure|share\s+loss(?:es)?|disruption)\s+from|\bshare\s+to)"
    r"|(?P<peers>\b(?:peers|comps|comparables|peer\s+(?:group|set)|comparable\s+companies)\s*,?\s*"
    r"(?:such\s+as|like|including|e\.g\.,?|:|\())"
    r"|(?P<plain>\b[a-z][a-z\-]+s\s*,?\s*like|\b[a-z][a-z\-]+\s*,?\s*(?:such\s+as|including|e\.g\.,?)"
    r"|\bthe\s+likes\s+of)",
    re.I,
)
_FILLER = re.compile(
    r"\s*(?:the\s+likes\s+of\s+|both\s+|(?:other\s+)?companies\s+(?:such\s+as|like)\s+)?", re.I
)
_NAME = r"[A-Z][A-Za-z0-9&'’\-]*(?:\.com)?(?:\s+(?:&\s+)?[A-Z][A-Za-z0-9&'’\-]*){0,3}"
_SEP = r"(?:\s*,\s*(?:and\s+|or\s+)?|\s*/\s*|\s+and\s+|\s+or\s+)"
_TICK = r"(?:\s*\(\s*(?:[A-Za-z]+:\s*)?[A-Z.\-]{1,6}\s*\))?"  # "Salesforce (CRM)"
LIST = re.compile(rf"{_NAME}{_TICK}(?:{_SEP}{_NAME}{_TICK})*")
_ONE = re.compile(_NAME)


# ------------------------------------------------------------------ names in text
def clean_name(raw: str) -> str:
    name = re.sub(r"[’']s$", "", raw.strip(" .,'’"))
    name = re.sub(r"\s+(Inc|Corp|Corporation|Ltd|LLC|plc|Co)\.?$", "", name)
    words = name.split()
    while words and words[0].lower() in STOP:
        if words[0].lower() == "united" and len(words) > 1 and words[1].lower() not in COUNTRY_TAIL:
            break  # "United Airlines" is a name; "United States" is a country
        words = words[1:]
    name = " ".join(words)
    if len(name) < 2 or name.lower() in STOP or all(w.lower() in STOP for w in words):
        return ""
    return name


def candidate_names(text: str) -> list[str]:
    """Capitalised names (and tickers) in ``text``: 'Advanced Micro Devices', 'AMD', 'Alphabet'."""
    found: list[str] = []
    for m in re.finditer(
        r"\b[A-Z][A-Za-z0-9&'\-]*(?:\.(?=\s|,|$))?(?:\s+(?:&\s+)?[A-Z][A-Za-z0-9&'\-]*)*", text
    ):
        name = clean_name(m.group(0))
        if name and name not in found:
            found.append(name)
    return found


def list_after(text: str, pos: int) -> list[str]:
    """The names listed right after a trigger: "such as | Advanced Micro Devices, Intel and Huawei"."""
    start = _FILLER.match(text, pos)
    at = start.end() if start else pos
    m = LIST.match(text, at)
    if not m:
        return []
    return [n for n in (clean_name(x.group(0)) for x in _ONE.finditer(m.group(0))) if n]


def name_lists(text: str) -> list[list[str]]:
    """Every run of two or more names joined by commas, slashes, "and" or "or"."""
    out = []
    for m in LIST.finditer(text):
        names = [n for n in (clean_name(x.group(0)) for x in _ONE.finditer(m.group(0))) if n]
        if len(names) >= 2:
            out.append(names)
    return out


def _words(text: str) -> list[str]:
    return [w for w in (re.sub(r"[^a-z0-9&]", "", x) for x in text.lower().split()) if w]


def common_words(*texts: str) -> set[str]:
    """Words the text also uses in lower case ("new", "consumers"): ordinary words, not names."""
    return {w for t in texts for w in re.findall(r"\b[a-z][a-z'\-]+\b", t)}


def name_matches(cand: str, name: str, ticker: str, common: AbstractSet[str] = frozenset()) -> bool:
    """Whether ``cand`` (a capitalised phrase from the text) names the company ``name`` / ``ticker``.

    * A ticker only counts when written in capitals ("AMD"), so "Sam" (Sam's Club) is not SAM.
    * The whole first word must match ("How" must not match "Howmet").
    * If that word is an ordinary word the text also uses in lower case ("New competitors",
      "Consumers may..."), the candidate must name the company fully: every word of a multi-word
      candidate is in the name, or a one-word candidate is the whole name less "Inc", "Corp" etc.
    """
    if cand.isupper() and ticker.upper() == cand:
        return True
    cw, nw = _words(cand), _words(name)
    if not cw or not nw or len(cw[0]) < 3 or cw[0] != nw[0]:
        return False
    if cw[0] not in common:
        return True
    if len(cw) > 1:
        return set(cw) <= set(nw)
    return cw == [w for w in nw if w not in NAME_SUFFIXES]


def supply_chain_role(sentence: str, cand: str, span: int = 60) -> bool:
    """Whether ``sentence`` describes ``cand`` as a supplier or customer rather than a competitor.

    Looks ``span`` characters either side of the name. A name the text also calls a competitor
    ("customers such as Microsoft also compete with us") stays a peer; a remark about competition
    earlier in the sentence ("Competition is intense; we rely on X") does not make a supplier one.
    """
    i = sentence.find(cand)
    if i < 0:
        return False
    window = sentence[max(0, i - span) : i] + " " + sentence[i + len(cand) : i + len(cand) + span]
    role = SUPPLY_CHAIN.search(window)
    if not role:
        return False
    return not any(r.start() >= role.start() - 15 for r in _RIVAL.finditer(window))


def related_party(sentence: str, cand: str, span: int = 60) -> bool:
    """A supplier, customer, partner or acquisition named in ``sentence``: not a comparable company."""
    if supply_chain_role(sentence, cand, span):
        return True
    i = sentence.find(cand)
    if i < 0:
        return False
    before = sentence[max(0, i - span) : i]
    partners = list(PARTNER.finditer(before))
    if not partners:
        return False
    # a remark about competition earlier in the clause ("we compete for talent, and we partner with X")
    # does not make the partner a rival; one between the partner wording and the name does
    return not any(r.start() > partners[-1].start() for r in _RIVAL.finditer(before))


# ------------------------------------------------------------------ SEC's list of listed companies
@dataclass(frozen=True)
class Company:
    ticker: str  # "" = private, or not listed with the SEC
    name: str
    cik: str = ""
    how: str = ""  # alias | name | ticker | first_word | search | unlisted

    @property
    def key(self) -> str:
        return self.ticker or "name:" + self.name.lower()


@lru_cache(maxsize=1)
def aliases() -> dict[str, dict[str, str]]:
    path = Path(__file__).resolve().parents[1] / "ingest" / "company_aliases.json"
    try:
        rows = json.loads(path.read_text(encoding="utf-8")).get("aliases") or []
    except (OSError, ValueError):
        return {}
    return {str(r["alias"]).lower(): r for r in rows if r.get("alias") and r.get("name")}


def core_words(name: str) -> list[str]:
    """A company name without its legal form: "COSTCO WHOLESALE CORP /NEW" -> costco wholesale."""
    words = _words(re.sub(r"/.*$", "", name))
    while len(words) > 1 and words[-1] in NAME_SUFFIXES:
        words.pop()
    return words[1:] if len(words) > 1 and words[0] == "the" else words


def _same_start(cand: list[str], core: list[str]) -> bool:
    """A longer phrase names a company when it starts with the company's whole name ("Hitachi Construction"
    for Hitachi), or when its first word is distinctive: it is all the filing name has besides words of its
    trade ("Costco Warehouse" for Costco Wholesale: two words, the first shared)."""
    return cand[: len(core)] == core or (len(core) == 2 and cand[0] == core[0] and core[0] not in PLACE_WORDS)


class TickerBook:
    """SEC's ``company_tickers.json`` indexed by ticker, by name and by first word. The file is ordered
    by market value, so the first company found for a word is the largest."""

    authoritative = True  # a name it does not hold is not SEC-listed

    def __init__(self, rows: Iterable[dict[str, Any]]) -> None:
        self.by_ticker: dict[str, Company] = {}
        self.by_core: dict[str, Company] = {}
        self.by_first: dict[str, list[Company]] = {}
        seen: set[str] = set()
        for r in rows:
            ticker, name = str(r.get("ticker") or "").upper(), str(r.get("title") or "")
            cik = str(r.get("cik_str") or r.get("cik") or "").zfill(10)
            if not ticker or not name:
                continue
            comp = Company(ticker, name, cik)
            self.by_ticker.setdefault(ticker, comp)
            if cik in seen:
                continue  # a second share class: the first ticker listed stands for the company
            seen.add(cik)
            core = core_words(name)
            if core:
                self.by_core.setdefault(" ".join(core), comp)
                self.by_first.setdefault(core[0], []).append(comp)

    @classmethod
    def load(cls, client: SecClient | None) -> TickerBook | None:
        if client is None:
            return None
        try:
            data = client.get_json(TICKERS_URL, "company_tickers", max_age_s=7 * 86400)
        except SecError:
            return None
        rows = list(data.values()) if isinstance(data, dict) else list(data or [])
        book = cls(r for r in rows if isinstance(r, dict))
        return book if book.by_ticker else None

    def _as(self, comp: Company, how: str) -> Company:
        return Company(comp.ticker, comp.name, comp.cik, how)

    def find(
        self, cand: str, common: AbstractSet[str] = frozenset(), ticker_ok: bool = False
    ) -> Company | None:
        words = cand.lower().replace("’", "'").split()
        for n in range(len(words), 0, -1):  # "Google AI Mode" -> "google"
            a = aliases().get(" ".join(words[:n]))
            if a:
                ticker = str(a.get("ticker") or "").upper()
                listed = self.by_ticker.get(ticker)
                if listed:
                    return self._as(listed, "alias")
                return Company(ticker, str(a["name"]), "", "alias")  # the table's word stands
        owner, _, rest = cand.replace("’", "'").partition("'s ")
        if rest and owner != cand:  # "Walmart's Sam's Club": the owner is the company
            return self.find(owner, common, ticker_ok)
        cw = core_words(cand)
        if not cw:
            return None
        key = " ".join(cw)
        acronym = cand.isupper() and len(cand) <= 5
        if len(cw) == 1 and cw[0] in common and not ticker_ok:
            return None  # an ordinary word opening a sentence ("People are ..."), outside any list of names
        if len(key) >= 3 and key in self.by_core and not (acronym and cand in ACRONYMS):
            return self._as(self.by_core[key], "name")
        if acronym:  # a bare ticker: only where the text plainly uses it as one
            hit = self.by_ticker.get(cand)
            return self._as(hit, "ticker") if hit and ticker_ok and cand not in ACRONYMS else None
        rows = [c for c in self.by_first.get(cw[0], []) if name_matches(cand, c.name, c.ticker, common)]
        if not rows:
            return None
        full = [c for c in rows if set(cw) <= set(_words(c.name))]
        if full:
            return self._as(full[0], "name" if len(cw) > 1 else "first_word")
        if len(cw) > 1 and len(rows) > 1:
            return None  # "General Atlantic" is not General Electric
        if len(cw) > 1 and not _same_start(cw, core_words(rows[0].name)):
            return None  # only the first word is shared: "British Airways" is not British American Tobacco
        return self._as(rows[0], "first_word")


class SearchBook:
    """Fallback when SEC's ticker list cannot be read: the brand table, then EDGAR's company search,
    one call per name. It cannot say that a company is *not* listed (``authoritative`` is False), so
    names it does not find are dropped, never kept as private competitors. The same guards as the
    list apply: a finance acronym is never a ticker, a bare ticker counts only where the text uses it
    as one, and an ordinary word is not searched for."""

    authoritative = False

    def __init__(self, client: SecClient, limit: int = 40) -> None:
        self.client, self.limit = client, limit
        self.seen: dict[tuple[str, bool], Company | None] = {}
        self.calls = 0

    def find(
        self, cand: str, common: AbstractSet[str] = frozenset(), ticker_ok: bool = False
    ) -> Company | None:
        words = cand.lower().replace("’", "'").split()
        for n in range(len(words), 0, -1):
            a = aliases().get(" ".join(words[:n]))
            if a:
                return Company(str(a.get("ticker") or "").upper(), str(a["name"]), "", "alias")
        acronym = cand.isupper() and len(cand) <= 5
        if acronym and (cand in ACRONYMS or not ticker_ok):
            return None
        low = cand.lower()
        if low in STOP or len(low) < 3 or (len(words) == 1 and low in common) or not cand[:1].isupper():
            return None
        key = (cand, ticker_ok)
        if key in self.seen:
            return self.seen[key]
        if self.calls >= self.limit:
            return None
        self.calls += 1
        found: Company | None = None
        try:
            for m in self.client.search(cand)[:5]:
                if m.ticker and name_matches(cand, m.name, m.ticker, common):
                    found = Company(m.ticker.upper(), m.name, m.cik, "search")
                    break
        except SecError:
            found = None
        self.seen[key] = found
        return found


def book_for(client: SecClient | None) -> TickerBook | SearchBook | None:
    if client is None:
        return None
    return TickerBook.load(client) or SearchBook(client)


# ------------------------------------------------------------------ passages
@dataclass(frozen=True)
class Passage:
    """One sentence or clause a source says, with who is speaking."""

    text: str
    make: Callable[[str, str], SourceRef]  # (quote, relation) -> the source reference for it
    who: str  # management | analyst | document
    label: str  # "10-K Item 1 Competition" | "Earnings call 2026-09-10" | "UBS"
    weight: float = 1.0
    context: str = ""  # the text just before it (a heading, the previous sentences)
    section: bool = False  # inside the filing's Competition section: every sentence is about rivals
    strict: bool = False  # the cue must be in the sentence itself (transcripts roam between topics)
    needs_company: bool = False  # a note on many companies: the sentence must name this one
    published: str = ""
    ignore: frozenset[str] = frozenset()  # names that are not peers here (the broker who wrote the note)


@dataclass(frozen=True)
class Mention:
    name: str
    relation: str  # competitor | valuation_comp
    enumerated: bool  # named in a list a trigger introduces ("competition from X, Y and Z")
    siblings: tuple[str, ...] = ()  # the other names of the same list


def split_passages(text: str, lead: str = "", window: int = 400) -> list[tuple[str, str]]:
    """(clause, the text before it) for every clause of ``text``. ``lead`` is what came before
    ``text`` (the end of the previous page), so a heading there still gives the first clauses context."""
    flat = re.sub(r"\s+", " ", text)
    lead = re.sub(r"\s+", " ", lead)[-window:]
    out, cursor = [], 0
    for s in clauses(text):
        i = flat.find(s[:50], cursor)
        if i < 0:
            i = cursor
        before = flat[max(0, i - window) : i]
        out.append((s, (lead + " " + before)[-window:] if i < window else before))
        cursor = i + 1
    return out


def mentions(p: Passage) -> list[Mention]:
    """The companies ``p`` names as competitors or as valuation comps."""
    text = p.text
    rival = bool(COMPETE.search(text))
    wide = p.section or bool(COMPETE_WIDE.search(text))
    if not wide and not p.strict:
        wide = bool(COMPETE_WIDE.search(p.context))
    value = bool(VALUE.search(text)) and bool(MULTIPLE.search(text))
    found: dict[str, Mention] = {}

    def add(name: str, relation: str, enumerated: bool, siblings: Iterable[str] = ()) -> None:
        old = found.get(name)
        if old is None or (enumerated and not old.enumerated):
            found[name] = Mention(name, relation, enumerated, tuple(s for s in siblings if s != name))

    for m in TRIGGER.finditer(text):
        names = list_after(text, m.end())
        if not names:
            continue
        if m.lastgroup == "strong":
            relation = "competitor"
        elif m.lastgroup == "peers":
            relation = "competitor" if rival else "valuation_comp"
        elif wide:
            relation = "competitor"
        elif value:
            relation = "valuation_comp"
        else:
            continue
        for n in names:
            add(n, relation, True, names)
    if p.section or rival or value:
        groups = name_lists(text)
        for n in candidate_names(text):
            sibs = next((g for g in groups if n in g), ())
            add(n, "competitor" if (p.section or rival) else "valuation_comp", False, sibs)
    return list(found.values())


# ------------------------------------------------------------------ comp tables
TABLE_HEAD = re.compile(
    r"\b(?:comps|comp\s+(?:table|sheet|group|set)|comparables?|comparable\s+compan\w+"
    r"|peer\s+(?:group|set|valuation|multiples|comparison|comps|analysis)|peers|relative\s+valuation)\b",
    re.I,
)
_MULT_CELL = re.compile(r"\d+(?:\.\d+)?\s?x\b", re.I)
_CELLS = re.compile(r"(?:\s+[\$€£(\-]?\d[\d,.]*[)%xXKMBkmb]*|\s+(?:NM|NA|N/A|NC|n\.a\.|--?))+\s*$")


def _row_name(line: str) -> str:
    """The company a table row is for: the text before its numbers, without a "(TICK)" suffix."""
    name = _CELLS.sub("", line.strip())
    name = re.sub(r"\s*\(\s*(?:[A-Za-z]+:\s*)?[A-Z.\-]{1,6}\s*\)\s*\*?$", "", name).strip(" *•-")
    name = name.rstrip(".")  # "Bravo Systems, Inc."
    return name if 2 <= len(name) <= 50 and not re.search(r"[!?;:]$", name) else ""


def _is_table_head(line: str) -> bool:
    """A table or exhibit title that says comps or peers: short, a title, not a sentence."""
    if not (5 <= len(line) <= 90 and line[:1].isupper() and len(line.split()) <= 14):
        return False
    return bool(TABLE_HEAD.search(line)) and not line.endswith((".", ",", ";"))


def comp_tables(
    page: str,
    find: Callable[[str], Company | None],
    must: re.Pattern[str] | None = None,
    span: int = 60,
) -> list[dict[str, Any]]:
    """Comp tables on one page: a title that says comps or peers, then rows naming three or more
    listed companies with multiples ("12.4x") among them. ``find`` resolves a row's name; a row counts
    only when it is a company's name or ticker in full. ``must`` (the run company's name or ticker) has
    to appear in the table when given: a comp table in a note on many companies may be someone else's."""
    lines = [ln.strip() for ln in page.split("\n")]
    out: list[dict[str, Any]] = []
    i = 0
    while i < len(lines):
        head = lines[i]
        if not _is_table_head(head):
            i += 1
            continue
        block = lines[i + 1 : i + 1 + span]
        companies: list[Company] = []
        for ln in block:
            name = _row_name(ln)
            comp = find(name) if name and name[:1].isupper() else None
            if comp and comp.ticker and comp.how in ("name", "alias", "ticker"):
                if all(c.key != comp.key for c in companies):
                    companies.append(comp)
        about = must is None or bool(must.search(head + "\n" + "\n".join(block)))
        if about and len(companies) >= 3 and len(_MULT_CELL.findall(" ".join(block))) >= 3:
            out.append({"heading": head, "companies": companies})
            i += span
        else:
            i += 1
    return out


# ------------------------------------------------------------------ who names whom
@dataclass
class Named:
    company: Company
    relations: set[str] = field(default_factory=set)
    management: dict[str, float] = field(default_factory=dict)  # label -> weight
    analysts: dict[str, tuple[float, str]] = field(default_factory=dict)  # broker -> (weight, date)
    documents: dict[str, float] = field(default_factory=dict)  # the analyst's other documents
    sources: list[tuple[float, SourceRef]] = field(default_factory=list)
    seen: int = 0  # order of first mention, the tie-break: sources list their main rivals first

    @property
    def tier(self) -> str:
        return "management" if self.management else "analyst" if self.analysts else "document"

    @property
    def relation(self) -> str:
        if self.relations >= {"competitor", "valuation_comp"}:
            return "both"
        return "competitor" if "competitor" in self.relations else "valuation_comp"

    def score(self) -> tuple[float, float, float]:
        # management: the strongest place it is named counts in full (the Competition section outranks
        # a risk factor plus a call), every further place a quarter
        mgmt = sorted(self.management.values(), reverse=True)
        return (
            mgmt[0] + 0.25 * sum(mgmt[1:]) if mgmt else 0.0,
            sum(w for w, _ in self.analysts.values()),
            sum(self.documents.values()),
        )

    def refs(self) -> list[SourceRef]:
        """The strongest passage per source first, at most ``MAX_SOURCES``."""
        ordered = sorted(self.sources, key=lambda x: -x[0])
        first: list[SourceRef] = []
        rest: list[SourceRef] = []
        seen: set[tuple[str, str]] = set()
        for _w, s in ordered:
            key = (s.title, s.ref)
            (rest if key in seen else first).append(s)
            seen.add(key)
        return (first + rest)[:MAX_SOURCES]


def recency(published: str, newest: str) -> float:
    """1.0 for the newest document, halving for each year older (undated = two years old)."""
    try:
        age = (date.fromisoformat(newest[:10]) - date.fromisoformat(published[:10])).days
    except ValueError:
        age = 730 if newest else 0
    return float(0.5 ** (max(age, 0) / 365))


def plausible_unlisted(cand: str, common: AbstractSet[str], own_terms: AbstractSet[str]) -> bool:
    """Whether an unresolved name reads like a company (a private or foreign competitor) and not like a
    product, a place or an ordinary word."""
    words = cand.split()
    low = cand.lower()
    if not 1 <= len(words) <= 3 or re.search(r"\d", cand) or len(words[0]) < 3:
        return False
    if low in STOP or low in own_terms or (cand.isupper() and len(cand) <= 5):
        return False
    if any(w.lower() in STOP for w in words) or not all(w[:1].isupper() for w in words):
        return False
    return not (len(words) == 1 and low in common)


def trim_quote(text: str, name: str, lead: int = 220, size: int = 480) -> str:
    """The passage as evidence: starts near the name when page furniture or a long list comes first."""
    i = text.find(name)
    if i <= lead and len(text) <= size:
        return text
    start = max(0, i - lead)
    if start:
        start = text.find(" ", start) + 1
    cut = text[start : start + size]
    return ("… " if start else "") + cut + (" …" if start + size < len(text) else "")


TICKER_USE = r"\(\s*(?:[A-Za-z]+:\s*)?{t}\s*\)|\b{t}\s+(?:US|UW|UN|UQ)\b|\b(?:NYSE|NASDAQ|Nasdaq)\s*:\s*{t}\b"


@dataclass
class Resolver:
    """Turns a passage's mentions into companies, with every guard the peer set needs: never the run
    company itself, never a supplier, customer, partner or acquisition, never the note's own broker, a
    bare ticker only where the text uses it as one, and an unlisted name only when it is plainly listed
    as a competitor and SEC's list (authoritative) does not hold it. Shared by :func:`collect` and the
    earnings-call competitor scan (:mod:`erw.services.competitor_scan`)."""

    book: TickerBook | SearchBook
    own_cik: str = ""
    own_tickers: AbstractSet[str] = frozenset()
    own_names: AbstractSet[str] = frozenset()
    common: AbstractSet[str] = frozenset()
    own_terms: AbstractSet[str] = frozenset()
    cache: dict[tuple[str, bool], Company | None] = field(default_factory=dict)

    def __post_init__(self) -> None:
        names = sorted(set(self.own_names) | set(self.own_tickers))
        self.company_re = (
            re.compile("|".join(rf"\b{re.escape(n)}\b" for n in names if n), re.I) if names else None
        )

    def is_self(self, name: str, comp: Company | None) -> bool:
        if comp and (comp.cik and comp.cik == self.own_cik or comp.ticker in self.own_tickers):
            return True
        low = name.lower()
        return any(low == n or low.split()[0] == n for n in self.own_names)

    def companies(
        self, p: Passage, found: list[Mention] | None = None, unlisted_ok: bool = True
    ) -> list[tuple[Mention, Company]]:
        """The companies ``p`` names (``found``: its mentions, :func:`mentions` when not given)."""
        if p.needs_company and not (self.company_re and self.company_re.search(p.text)):
            return []
        found = mentions(p) if found is None else found
        if not found:
            return []
        resolved: dict[str, Company | None] = {}
        for m in found:
            ticker_ok = m.enumerated or bool(
                re.search(TICKER_USE.format(t=re.escape(m.name)), p.text) if m.name.isupper() else None
            )
            key = (m.name, ticker_ok)
            if key not in self.cache:
                self.cache[key] = self.book.find(m.name, self.common, ticker_ok)
            comp = self.cache[key]
            if comp and comp.how in ("first_word", "search") and m.name.lower() in self.own_terms:
                comp = None  # the company's own product that happens to share a listed company's name
            resolved[m.name] = comp
        out: list[tuple[Mention, Company]] = []
        for m in found:
            comp = resolved[m.name]
            if self.is_self(m.name, comp) or related_party(p.text, m.name):
                continue
            if any(m.name.lower().startswith(x) for x in p.ignore):
                continue
            if comp is None:
                listed_sibling = any(
                    (c := resolved.get(s)) is not None and c.ticker and not self.is_self(s, c)
                    for s in m.siblings
                )
                if not unlisted_ok or m.relation != "competitor" or not (m.enumerated or listed_sibling):
                    continue
                if not getattr(self.book, "authoritative", True):
                    continue  # without SEC's list "not found" does not mean "not listed"
                if not plausible_unlisted(m.name, self.common, self.own_terms):
                    continue
                comp = Company("", m.name, "", "unlisted")
            if not comp.ticker and m.relation != "competitor":
                continue
            out.append((m, comp))
        return out


def collect(
    passages: Iterable[Passage],
    book: TickerBook | SearchBook | None,
    *,
    own_cik: str = "",
    own_tickers: AbstractSet[str] = frozenset(),
    own_names: AbstractSet[str] = frozenset(),
    common: AbstractSet[str] = frozenset(),
    own_terms: AbstractSet[str] = frozenset(),
) -> dict[str, Named]:
    """Every company the passages name as a competitor or a comp, keyed by ticker (or ``name:x``)."""
    if book is None:
        return {}
    hits: dict[str, Named] = {}
    resolver = Resolver(book, own_cik, own_tickers, own_names, common, own_terms)
    for p in passages:
        for m, comp in resolver.companies(p):
            hit = hits.setdefault(comp.key, Named(comp, seen=len(hits)))
            hit.relations.add(m.relation)
            weight = p.weight * (1.0 if m.enumerated or p.section else 0.7)
            if p.who == "management":
                hit.management[p.label] = max(hit.management.get(p.label, 0.0), weight)
            elif p.who == "analyst":
                if weight >= hit.analysts.get(p.label, (0.0, ""))[0]:
                    hit.analysts[p.label] = (weight, p.published)
            else:
                hit.documents[p.label] = max(hit.documents.get(p.label, 0.0), weight)
            quote = trim_quote(p.text, m.name)
            if not any(s.quote == quote for _w, s in hit.sources):
                hit.sources.append((weight, p.make(quote, m.relation)))
    return hits


# sub_industry: the industry library's peer group for the company's own sub-industry (no source names
# it); pack: the industry's generic starter list
TIER_ORDER = {"management": 0, "analyst": 1, "document": 2, "sub_industry": 3, "pack": 4}
UNNAMED_TIERS = ("sub_industry", "pack")  # proposed from the library, not named by any source read


def ranked(hits: dict[str, Named]) -> list[Named]:
    """Management first, then analysts (more brokers and newer reports first), then other documents."""

    def key(h: Named) -> tuple[Any, ...]:
        mgmt, brokers, docs = h.score()
        return (
            TIER_ORDER[h.tier],
            -round(mgmt, 3),
            -len(h.analysts),
            -round(brokers, 3),
            -round(docs, 3),
            -len(h.sources),
            h.seen,
            h.company.ticker or h.company.name,
        )

    return sorted(hits.values(), key=key)


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def named_by(h: Named) -> list[str]:
    """Who names the company, strongest first: management's sources, then each broker with its date."""
    out = [lab for lab, _ in sorted(h.management.items(), key=lambda x: -x[1])]
    out += [
        f"{broker} ({when})" if when else broker
        for broker, (_w, when) in sorted(h.analysts.items(), key=lambda x: (-x[1][0], x[0]))
    ]
    out += [lab for lab, _ in sorted(h.documents.items(), key=lambda x: -x[1])]
    return out


def reason(h: Named) -> str:
    """One plain sentence on who names the company and as what."""
    what = {
        "competitor": "Named as a competitor",
        "valuation_comp": "Used as a valuation comp",
        "both": "Named as a competitor and used as a valuation comp",
    }[h.relation]
    mgmt = [lab for lab, _ in sorted(h.management.items(), key=lambda x: -x[1])]
    brokers = sorted(h.analysts, key=lambda b: (-h.analysts[b][0], b))
    docs = list(h.documents)
    parts = []
    if mgmt:
        parts.append(f"by management ({_join(mgmt)})")
    if brokers:
        n = len(brokers)
        parts.append(f"by {n} analyst source{'s' if n != 1 else ''} ({_join(brokers)})")
    if docs:
        parts.append(f"in your document{'s' if len(docs) != 1 else ''} ({_join(docs)})")
    text = f"{what} {_join(parts)}."
    if not mgmt:
        text += " Management does not name it in the sources read."
    if h.relation == "valuation_comp":
        text += " No source calls it a direct competitor."
    if not h.company.ticker:
        text += (
            " Private or not SEC-listed under this name: a competitor, but it cannot give a valuation "
            "multiple. If it is listed under another name, add its ticker."
        )
    return text


# ------------------------------------------------------------------ the filing's Competition section
_COMP_HEAD = re.compile(
    r"(?im)^[ \t]*(?:competition|competitors|competitive\s+(?:environment|landscape|conditions|position"
    r"|factors))[ \t]*$"
)
_ANY_HEAD = re.compile(r"\n[ \t]*([A-Z][A-Za-z0-9,&'’\-/ ]{3,70})[ \t]*\n")
_SMALL = {"and", "of", "the", "to", "for", "in", "on", "a", "an", "&", "or", "with"}


def _is_heading(title: str) -> bool:
    words = [w for w in title.split() if w.lower() not in _SMALL]
    if not words or len(title.split()) > 9 or title.lower().strip() in ("table of contents",):
        return False
    return title.isupper() or all(w[:1].isupper() for w in words)


def competition_section(business: str, limit: int = 20_000) -> str:
    """The "Competition" passage of Item 1, whatever the heading's case ("Competition", "COMPETITION",
    "Competitive Environment"), up to the next sub-heading. The longest one wins (skips a contents list)."""
    best = ""
    for m in _COMP_HEAD.finditer(business):
        window = business[m.start() : m.start() + limit]
        end = len(window)
        for h in _ANY_HEAD.finditer(window, min(200, len(window))):
            if _is_heading(h.group(1).strip()) and not _COMP_HEAD.match(h.group(1).strip()):
                end = h.start()
                break
        if end > len(best):
            best = window[:end]
    return best


def own_vocabulary(business: str, minimum: int = 3) -> set[str]:
    """Capitalised names the company's own Item 1 uses again and again outside any sentence about
    competition: its products, segments and programmes, which are never its competitors."""
    counts: dict[str, int] = {}
    rivals: set[str] = set()
    for s in clauses(business):
        names = candidate_names(s)
        if COMPETE.search(s):
            rivals.update(n.lower() for n in names)
            continue
        for n in names:
            counts[n.lower()] = counts.get(n.lower(), 0) + 1
    return {n for n, k in counts.items() if k >= minimum and n not in rivals}


# ------------------------------------------------------------------ stored peers (any version)
def stored_tier(peer: dict[str, Any]) -> str:
    """Who stands behind a peer already in the stage output: user | management | analyst | document |
    pack, or "" when it has no sources to tell. Read from its sources, so peers saved before this
    ranking existed are labelled too."""
    if peer.get("tier"):
        return str(peer["tier"])
    if peer.get("origin") == "user":
        return "user"
    kinds = {str(s.get("source_type", "")) for s in peer.get("sources") or [] if isinstance(s, dict)}
    if kinds & {"10-K", "10-Q", "8-K", "20-F", "40-F", "earnings_call", "company_presentation"}:
        return "management"
    if kinds & {"analyst_report", "industry_report"}:
        return "analyst"
    if kinds - {"industry_pack"}:
        return "document"
    return "pack" if kinds else ""  # no sources at all (hand-written): unknown


def usable_for_multiples(peer: dict[str, Any]) -> bool:
    """A peer can give a valuation multiple only if it is listed (has a ticker and SEC filings)."""
    return has_financials(peer)


__all__ = [
    "MIN_LISTED",
    "STOP",
    "Company",
    "Mention",
    "Named",
    "Passage",
    "Resolver",
    "SearchBook",
    "TickerBook",
    "book_for",
    "candidate_names",
    "collect",
    "common_words",
    "comp_tables",
    "competition_section",
    "mentions",
    "name_matches",
    "named_by",
    "own_vocabulary",
    "ranked",
    "reason",
    "recency",
    "related_party",
    "split_passages",
    "stored_tier",
    "supply_chain_role",
    "usable_for_multiples",
]
