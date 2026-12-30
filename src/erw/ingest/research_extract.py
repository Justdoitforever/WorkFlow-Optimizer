"""Structured facts from an uploaded research document (rules only; no AI service).

Works on :class:`erw.ingest.pdf_pages.Page` objects (positioned words), so the same code reads text PDFs,
OCR'd scans and plain text. It finds:

* **what the document is**: broker report (one company or a sector note), earnings-call or conference
  transcript, industry report or other; the broker, the report date and the company it covers;
* **tables**: a header row of periods (``FY26E``, ``4Q26E``, ``11/26E``, ``2027E``, ``CY28E``), optional
  sub-headers giving each column's role (the broker's own estimate, its old estimate, consensus, company
  guidance, actual, change) and label rows down the left. Each number becomes one value with its line
  label, canonical metric, period, role, unit and page;
* **the broker's view**: rating, price target (and prior), valuation method, multiple and its basis year,
  WACC, terminal growth, and the risk / thesis sentences behind them;
* **company statements** in transcripts: guidance ("For Q4 FY '26, we are targeting total revenue of $6.8
  billion to $6.85 billion; ...") and reported KPIs ("total ending ARR of $27.5 billion").

Every value keeps a page number and a short quote (at most ~200 characters) so the analyst can check it;
nothing longer is kept.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
from statistics import median
from typing import Any

from erw.ingest import kpi_templates as kt
from erw.ingest import name_check
from erw.ingest.company_identity import CompanyIdentity, from_names
from erw.ingest.kpi_vocab import FAMILIES, canonical, family_of
from erw.ingest.pdf_pages import Page, Row, Word

QUOTE_CHARS = 200
# bump when line keys change, so stored documents get their keys renamed (research_docs._refresh)
EXTRACT_VERSION = 3

# ------------------------------------------------------------------------------------------ brokers
BROKERS: dict[str, tuple[str, ...]] = {
    "Deutsche Bank": ("deutsche bank",),
    "J.P. Morgan": ("j.p. morgan", "j.p.morgan", "jpmorgan", "jp morgan"),
    "UBS": ("ubs securities", "ubs global research", "ubs estimates", "global research ubs"),
    "Wells Fargo": ("wells fargo",),
    "Morgan Stanley": ("morgan stanley",),
    "Goldman Sachs": ("goldman sachs",),
    "BofA Securities": ("bofa securities", "bank of america", "bofa global research"),
    "Citi": ("citi research", "citigroup global markets"),
    "Barclays": ("barclays capital", "barclays research", "barclays"),
    "Jefferies": ("jefferies",),
    "RBC Capital Markets": ("rbc capital markets",),
    "Evercore ISI": ("evercore isi",),
    "Bernstein": ("bernstein",),
    "Piper Sandler": ("piper sandler",),
    "KeyBanc": ("keybanc",),
    "Mizuho": ("mizuho",),
    "BMO Capital Markets": ("bmo capital markets",),
    "Wolfe Research": ("wolfe research",),
    "Oppenheimer": ("oppenheimer",),
    "TD Cowen": ("td cowen",),
    "Stifel": ("stifel",),
    "Needham": ("needham",),
    "Truist": ("truist securities",),
    "Baird": ("robert w. baird", "baird equity research"),
    "William Blair": ("william blair",),
    "Macquarie": ("macquarie",),
    "Daiwa": ("daiwa capital markets", "daiwa securities", "daiwa"),
    "HSBC": ("hsbc global research", "hsbc securities"),
    "Bernstein SocGen": ("societe generale",),
}
# the broker's own-estimate column prefix, e.g. "DBe", "JPMe", "WF Current"
OWN_TAGS = {
    "Deutsche Bank": ("dbe",),
    "J.P. Morgan": ("jpme",),
    "UBS": ("ubse", "ubs"),
    "Wells Fargo": ("wfe", "wf current", "wf"),
    "Morgan Stanley": ("mse", "ms"),
    "Goldman Sachs": ("gse", "gs"),
    "BofA Securities": ("bofae",),
    "Barclays": ("barce", "barclays"),
}

RATINGS = {
    "overweight": "buy",
    "ow": "buy",
    "buy": "buy",
    "outperform": "buy",
    "strong buy": "buy",
    "accumulate": "buy",
    "hold": "hold",
    "neutral": "hold",
    "equal weight": "hold",
    "equal-weight": "hold",
    "ew": "hold",
    "market perform": "hold",
    "sector perform": "hold",
    "peer perform": "hold",
    "in-line": "hold",
    "in line": "hold",
    "underweight": "sell",
    "uw": "sell",
    "sell": "sell",
    "underperform": "sell",
    "reduce": "sell",
    "op": "buy",
    "mp": "hold",
}
CUR = r"(?:US\$|NT\$|HK\$|S\$|A\$|C\$|R\$|\$|€|£|¥|(?:USD|TWD|NTD|HKD|EUR|GBP|JPY|CNY|RMB|KRW|INR)\s?)"
RATING_WORDS = (
    r"overweight|underweight|equal[- ]weight|neutral|outperform|underperform|market perform|sector perform|"
    r"peer perform|in-line|strong buy|buy|hold|sell|accumulate|reduce|OW|UW|EW"
)

MONTHS = {
    m: i
    for i, m in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1
    )
}


# ------------------------------------------------------------------------------------------ small helpers
def norm(text: str) -> str:
    t = text.lower().replace("&", " and ").replace("’", "'")
    t = re.sub(r"[^a-z0-9%/.' -]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:48] or "line"


def quote(text: str) -> str:
    t = re.sub(r"\s+", " ", text).strip()
    return t if len(t) <= QUOTE_CHARS else t[: QUOTE_CHARS - 1].rstrip() + "…"


def sentences(text: str) -> list[str]:
    t = re.sub(r"-\n(?=[a-z])", "", text)
    t = re.sub(r"\s*\n\s*", " ", t)
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z(\"“$])", t) if len(s.strip()) > 12]


def parse_date(text: str) -> str:
    """First date in ``text`` as ISO (``11 September 2026``, ``October 12, 2026``, ``2026-06-17``)."""
    pats = (
        (r"\b(\d{1,2})\s+([A-Z][a-z]{2,8})\.?\s+(20\d\d)\b", "dmy"),
        (r"\b([A-Z][a-z]{2,8})\.?\s+(\d{1,2}),?\s+(20\d\d)\b", "mdy"),
        (r"\b(20\d\d)-(\d\d)-(\d\d)\b", "iso"),
        (r"\b(\d{1,2})-([A-Z][a-z]{2})-(20\d\d)\b", "dmy"),
    )
    best: tuple[int, str] | None = None
    for pat, kind in pats:
        for m in re.finditer(pat, text):
            try:
                if kind == "iso":
                    d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                elif kind == "dmy":
                    d = date(int(m.group(3)), MONTHS[m.group(2)[:3].lower()], int(m.group(1)))
                else:
                    d = date(int(m.group(3)), MONTHS[m.group(1)[:3].lower()], int(m.group(2)))
            except (KeyError, ValueError):
                continue
            if best is None or m.start() < best[0]:
                best = (m.start(), d.isoformat())
    return best[1] if best else ""


def date_from_filename(name: str) -> str:
    m = re.search(r"(\d{1,2})[._-](\d{1,2})[._-](\d{2}|\d{4})", name)
    if not m:
        return ""
    y = int(m.group(3))
    y = y + 2000 if y < 100 else y
    try:
        return date(y, int(m.group(1)), int(m.group(2))).isoformat()
    except ValueError:
        return ""


# ------------------------------------------------------------------------------------------ numbers
NUM_TOKEN = re.compile(r"^[(~+\-–—$]*\$?\d[\d,]*(?:\.\d+)?(?:[-–]\$?\d[\d,]*(?:\.\d+)?)?(?:%|x|bps)?\)?[*]?$")


def is_num(tok: str) -> bool:
    return bool(NUM_TOKEN.match(tok.replace("US$", "$").replace("0/0", "%")))


@dataclass
class Num:
    value: float
    low: float | None = None
    high: float | None = None
    pct: bool = False
    mult: bool = False
    dollar: bool = False


def parse_num(tok: str) -> Num | None:
    t = tok.strip().replace("US$", "$").replace("0/0", "%").replace("–", "-").replace("—", "-").rstrip("*")
    if not is_num(t):
        return None
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()~+")
    dollar = "$" in t
    pct = t.endswith("%")
    mult = t.endswith("x")
    bps = t.endswith("bps")
    t = t.replace("$", "").rstrip("%x").replace("bps", "")
    sign = 1.0
    if t.startswith("-"):
        sign, t = -1.0, t[1:]
    parts = [p for p in t.split("-") if p]
    try:
        vals = [float(p.replace(",", "")) for p in parts]
    except ValueError:
        return None
    if not vals:
        return None
    if neg:
        sign = -1.0
    scale = 0.01 if pct else 0.0001 if bps else 1.0
    if len(vals) == 2:
        lo, hi = vals
        if hi < lo and len(parts[1].split(".")[0]) < len(parts[0].split(".")[0]):
            # "$26,576-626" style shorthand: take the leading digits from the low end
            hi = float(str(int(lo))[: -len(parts[1].split(".")[0])] + parts[1].replace(",", ""))
        return Num((lo + hi) / 2 * scale, lo * scale, hi * scale, pct or bps, mult, dollar)
    return Num(sign * vals[0] * scale, pct=pct or bps, mult=mult, dollar=dollar)


def fix_tokens(words: list[Word]) -> list[Word]:
    """Re-join numbers that OCR split ("1 1 ,803" -> "11,803", "31 ,527" -> "31,527")."""
    out: list[Word] = []
    for w in words:
        if out:
            p = out[-1]
            gap = w.x0 - p.x1
            joinable = gap < 0.7 * max(w.h, 1.0)
            if (
                joinable
                and re.fullmatch(r"\(?\$?\d{1,3}", p.text)
                and re.fullmatch(r"\d{0,2},\d{3}.*", w.text)
            ):
                out[-1] = Word(p.x0, w.x1, p.y, p.h, p.text + w.text)
                continue
            if joinable and re.fullmatch(r"\(?\$?\d", p.text) and re.fullmatch(r"\d,\d{3}.*", w.text):
                out[-1] = Word(p.x0, w.x1, p.y, p.h, p.text + w.text)
                continue
        out.append(Word(w.x0, w.x1, w.y, w.h, w.text))
    # second pass: "1" "1,803" -> "11,803" (OCR split a two-digit thousands group)
    res: list[Word] = []
    for w in out:
        if res:
            p = res[-1]
            if (
                w.x0 - p.x1 < 0.7 * max(w.h, 1.0)
                and re.fullmatch(r"\d", p.text)
                and re.fullmatch(r"\d,\d{3}(?:\.\d+)?", w.text)
            ):
                res[-1] = Word(p.x0, w.x1, p.y, p.h, p.text + w.text)
                continue
        res.append(w)
    return res


# ------------------------------------------------------------------------------------------ periods
PERIOD = re.compile(
    r"""^(?:
      FY\s?'?(?P<fy>\d{2}|\d{4})(?P<fye>[AEe]?)
     |CY\s?'?(?P<cy>\d{2}|\d{4})(?P<cye>[AEe]?)
     |(?P<qa>[1-4])Q\s?'?(?P<qay>\d{2}|\d{4})(?P<qae>[AEe]?)
     |Q(?P<qb>[1-4])[:\s]?(?:FY)?\s?'?(?P<qby>\d{2}|\d{4})(?P<qbe>[AEe]?)
     |F(?P<qc>[1-4])Q\s?'?(?P<qcy>\d{2}|\d{4})(?P<qce>[AEe]?)
     |(?P<y>20\d\d)(?P<ye>[AEe]?)
     |(?P<m>1[0-2]|0?[1-9])/(?P<my>\d{2})(?P<me>[AEe]?)
    )$""",
    re.X,
)


@dataclass(frozen=True)
class Period:
    label: str  # as printed
    key: str  # "FY2026" | "Q4 FY2026" | "CY2027"
    year: int
    quarter: int = 0
    calendar: bool = False
    estimate: bool | None = None  # True "E", False "A", None unmarked


def _yy(s: str) -> int:
    y = int(s)
    return y + 2000 if y < 100 else y


def parse_period(tok: str) -> Period | None:
    t = tok.strip().replace("’", "'").rstrip(".")
    t = re.sub(r"^QI\b", "Q1", t)
    t = t.replace("QZ", "Q2")
    m = PERIOD.match(t)
    if not m:
        return None
    g = m.groupdict()

    def est(s: str | None) -> bool | None:
        return None if not s else s.upper() == "E"

    if g["fy"]:
        y = _yy(g["fy"])
        return Period(tok, f"FY{y}", y, estimate=est(g["fye"]))
    if g["cy"]:
        y = _yy(g["cy"])
        return Period(tok, f"CY{y}", y, calendar=True, estimate=est(g["cye"]))
    for q, qy, qe in (("qa", "qay", "qae"), ("qb", "qby", "qbe"), ("qc", "qcy", "qce")):
        if g[q]:
            y = _yy(g[qy])
            return Period(tok, f"Q{g[q]} FY{y}", y, int(g[q]), estimate=est(g[qe]))
    if g["y"]:
        y = int(g["y"])
        return Period(tok, f"FY{y}", y, estimate=est(g["ye"]))
    if g["m"]:
        y = _yy(g["my"])
        return Period(tok, f"FY{y}", y, estimate=est(g["me"]))
    return None


def _merge_period_words(words: list[Word]) -> list[Word]:
    """Join split period labels: "FY" "26E", "Q4" "FY26E", "Q3 FY 26A"."""
    out: list[Word] = []
    i = 0
    while i < len(words):
        for n in (3, 2):
            if i + n <= len(words):
                group = words[i : i + n]
                if group[-1].x0 - group[0].x1 > 6 * max(group[0].h, 1.0):
                    continue
                joined = "".join(w.text for w in group)
                if parse_period(joined) and not parse_period(group[0].text):
                    out.append(Word(group[0].x0, group[-1].x1, group[0].y, group[0].h, joined))
                    i += n
                    break
        else:
            out.append(words[i])
            i += 1
    return out


# ------------------------------------------------------------------------------------------ metrics
PCT_METRICS = {
    "revenue_growth",
    "gross_margin",
    "operating_margin",
    "ebitda_margin",
    "net_margin",
    "tax_rate",
    "capex_pct",
    "fcf_margin",
    "fcf_yield",
}


# abbreviations brokers use in line labels, expanded before a line is named (any industry)
ABBREVIATIONS = {
    "pros": "professionals",
    "intl": "international",
    "int'l": "international",
    "govt": "government",
    "gov't": "government",
    "mgmt": "management",
    "svcs": "services",
    "svc": "service",
    "tech": "technology",
    "ent": "enterprise",
    "dc": "data center",
    "na": "north america",
    "us": "u.s.",
}
# words that never name a segment on their own ("Total X segment revenue" is segment X)
SEGMENT_FILLER = (
    r"subscriptions?|revenues?|net sales|sales|total|and|the|for|of|segments?|reportable|member|"
    r"customer groups?|groups?|business(?:es)?|divisions?|units?"
)


def singular(word: str) -> str:
    """ "consumers" -> "consumer", "services" -> "service" (labels name the same line either way)."""
    w = word
    if len(w) <= 3 or not w.endswith("s") or w.endswith(("ss", "us", "is", "ics", "ies'")):
        return w
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith(("ches", "shes", "xes", "sses")):
        return w[:-2]
    return w[:-1]


def segment_slug(label: str) -> str:
    """One key for a segment however the label words it: the company's own name, filler words
    ("total", "segment", "revenue"), abbreviations and plurals do not change it."""
    t = norm(drop_company(label))
    t = " ".join(ABBREVIATIONS.get(w.rstrip("."), w) for w in t.split())
    t = re.sub(rf"\b(?:{SEGMENT_FILLER})\b", " ", t)
    t = " ".join(singular(w) for w in re.findall(r"[a-z0-9]+", t))
    return slug(t)


# the run's company (names, tickers, segment members); set by extract()
_IDENTITY: ContextVar[CompanyIdentity | None] = ContextVar("company_identity", default=None)


def current_identity() -> CompanyIdentity | None:
    return _IDENTITY.get()


@contextmanager
def using(identity: CompanyIdentity | None) -> Iterator[None]:
    """Name lines for ``identity`` outside :func:`extract` (``with using(ident): metric_of(label)``)."""
    token = _IDENTITY.set(identity)
    try:
        yield
    finally:
        _IDENTITY.reset(token)


def drop_company(text: str) -> str:
    """``text`` without the run company's names and tickers ("Total Acme ARR" -> "Total ARR")."""
    ident = _IDENTITY.get()
    return ident.without_names(text) if ident else text


def _members_named(label: str) -> list[str]:
    """The company's segment members a label names: the whole label ("Cloud revenue") or a word run in
    it ("AWS backlog", "Family of Apps ARPP")."""
    ident = _IDENTITY.get()
    if not ident or not ident.members or not label:
        return []
    exact = member_of(label)
    if exact:
        return [exact]
    words = f"_{segment_slug(drop_company(label))}_"
    out = []
    for m in ident.members:
        s = segment_slug(m)
        if s and s != "line" and f"_{s}_" in words:
            out.append(m)
    return out


def company_templates(label: str = "") -> list[kt.Template]:
    """The industry templates that apply to the run's company, most specific first: the modules of the
    segment a label names, then every module of the accepted Stage 2 industry fit, then the SEC SIC
    code's template (the only one when no fit is accepted, as before)."""
    ident = _IDENTITY.get()
    if not ident:
        return []
    ids: list[str] = []
    for seg in _members_named(label) if ident.modules else []:
        ids += ident.module_ids(seg)
    ids += ident.module_ids()
    out = [tpl for tpl in (kt.template_by_id(i) for i in dict.fromkeys(ids)) if tpl]
    sic = kt.template_for_sic(ident.sic) if ident.sic else None
    if sic and all(tpl.id != sic.id for tpl in out):
        out.append(sic)
    return out


def current_template(label: str = "") -> kt.Template | None:
    """The industry template for a line of the run's company: one template, or several combined when the
    company's segments are in different industries (Stage 2 industry fit); the modules of a segment the
    label names come first. None when no template covers the company or it is not known."""
    return kt.combine(company_templates(label))


def template_measure_for(metric: str) -> kt.Measure | None:
    """The template measure behind a line key: the company's own industry first, then any industry."""
    tpl = current_template()
    return (tpl.measure(metric) if tpl else None) or kt.measure_for_key(metric)


def layer_of(metric: str, label: str = "") -> str:
    """Which layer recognised a line: ``filing`` (the company's own segment / product), ``template`` (its
    industry template), ``standard`` (a line every company has: revenue, EPS, margins...), ``vocabulary``
    (a known measure of some industry), ``generic`` (any other labelled row)."""
    base = re.sub(r"_growth$", "", metric)
    if base.startswith("seg."):
        if label and member_of(re.sub(r"\s+growth$", "", label, flags=re.I)):
            return "filing"
        tpl = current_template(label)
        return "template" if tpl and tpl.measure(base) else "generic"
    tpl = current_template(label)
    if tpl and tpl.measure(base):
        return "template"
    if not base.startswith(("kpi.", "fin.")):
        return "standard"
    return "vocabulary" if family_of(base) else "generic"


def member_of(label: str) -> str:
    """The company's own segment / product member a label names ("Data Center revenue" -> "Data
    Center"), when the label is that member plus filler words only; "" otherwise."""
    ident = _IDENTITY.get()
    if not ident or not ident.members:
        return ""
    mine = segment_slug(label)
    if mine == "line":
        return ""
    for m in ident.members:
        if segment_slug(m) == mine:
            return m
    return ""


# a unit in brackets after a label: "(%)", "($m)", "(US$bn)", "(000s)", "(#)", "(bps)", "(mboe/d)", "(x)"
UNIT_NOTE = re.compile(
    r"\s*\((?:%|#|x|bps|(?:us)?[$€£]?\s?(?:m|mn|mm|bn|b|k|000s?|millions?|billions?|thousands?)?|"
    r"[a-z]{1,5}/d|[$€£]/[a-z]{2,5}|in [^)]{1,20})\)",
    re.I,
)


def metric_of(label: str) -> tuple[str, str]:
    """(canonical metric, basis) for a printed line label; ("", "") when it is not a forecastable line."""
    label = UNIT_NOTE.sub(" ", label)  # "Paid members (mn)" is the paid-members line
    t = norm(drop_company(label))  # names before lower-casing: tickers are matched in capitals
    # OCR reads "AI" as "Al" ("Al-first", "Al assistant")
    t = re.sub(
        r"\bal(?=-|\s+(?:first|assistant|agents?|models?|revenue|chips?|servers?|accelerators?|"
        r"infrastructure|platforms?|products?|solutions?|features?|compute|workloads?)\b)",
        "ai",
        t,
    )
    t = re.sub(r"\s*\((?:ubs|%|\$|x)[^)]*\)", lambda m: " (ubs)" if "ubs" in m.group() else "", t)
    basis = ""
    if re.search(r"non-?\s?gaap|\badj\b|adjusted|pro ?forma|\bpf\b|\(ubs\)|\bcore\b", t):
        basis = "non_gaap"
    elif re.search(r"\bgaap\b", t):
        basis = "gaap"
    t2 = re.sub(
        r"non-?\s?gaap|\badj\.?|adjusted|pro ?forma|\bpf\b|\(ubs\)|local gaap|\bgaap\b|\(.*?\)", " ", t
    )
    t2 = re.sub(r"\s+", " ", t2).strip(" .:-")
    rules: list[tuple[str, str]] = [
        (r"^(?:p/e|pie\b|ev\s?[/il1]\s?[a-z]+|p/b|p/ceps|price/)", "multiple"),
        (r"(?:fcf|free cash flow).*yield|yield", "fcf_yield"),
        (r"(?:capex|capital expenditure)s?\s*(?:/|as a % of|%)\s*(?:revenue|sales)", "capex_pct"),
        (r"gross (?:profit )?margin|^gm\b|gm %", "gross_margin"),
        (r"ebitda margin", "ebitda_margin"),
        (r"(?:operating|ebit|^oi|^om)\b.*margin|^om\b|operating margin|ebit margin", "operating_margin"),
        (r"net (?:income|earnings) margin|net margin", "net_margin"),
        (r"tax rate", "tax_rate"),
        (r"(?:subscription|recurring) revenue|subscription revs", "seg"),
        (
            r"^(?:total )?(?:net )?revenues?$|^total (?:\w+ )?revenue$|^(?:net )?sales$|^revenue total$",
            "revenue",
        ),
        (r"gross profit", "gross_profit"),
        (r"ebitda", "ebitda"),
        (r"^(?:oi|o1|01|operating income|ebit|operating profit)\b", "operating_income"),
        (r"\beps\b|earnings per share", "eps"),
        (r"net (?:income|earnings|profit)|^profit after tax", "net_income"),
        (r"^(?:fcf|ufcf|fcff|free cash flow|equity fcf|unlevered fcf)", "fcf"),
        (r"operating cash flow|cash ?flow from operations|^cfo\b", "cfo"),
        (r"^capex|capital expenditure", "capex"),
        (r"depreciation|^d&a|^d and a", "da"),
        (r"\bshares\b|share count", "diluted_shares"),
    ]
    growth = bool(re.search(r"\bgrowth\b|\by/?y\b|\byiy\b", t2)) and not re.search(r"\bmargin\b", t2)
    if growth:
        stripped = re.sub(r"\bgrowth\b|\by/?y\b|\byiy\b|\(%\)", " ", t2).strip()
        base, b2 = metric_of(stripped) if stripped and stripped != t2 else ("", "")
        if base:
            return ("revenue_growth" if base == "revenue" else base + "_growth"), b2 or basis
    tpl = current_template(t2)
    tm = tpl.match(t2) if tpl else None
    if tm and not tm.key.startswith("seg."):  # an industry measure wins over a like-named member
        return tm.key, basis
    # the company's own segment / product ("Data Center revenue", "revenue from Data Center")
    subject = re.sub(r"^(?:net )?(?:revenues?|sales) (?:for|from|in|of) ", "", t2)
    if member_of(subject):
        return "seg." + segment_slug(subject), basis
    head = rules[:8]  # multiples, yields, margins and the tax rate first ("net interest margin" is a KPI)
    for pat, metric in head:
        if re.search(pat, t2):
            return ("multiple." + slug(t2) if metric == "multiple" else metric), basis
    if tm:  # the industry template: "Paid members" for a retailer, "Combined ratio" for an insurer
        return tm.key, basis
    known = _known_measure(t2)
    if known:
        return known, basis
    for pat, metric in rules[8:]:
        if re.search(pat, t2):
            if metric == "seg":
                seg = segment_slug(t2)
                return ("seg.total" if seg == "line" else "seg." + seg), basis
            if metric == "multiple":
                return "multiple." + slug(t2), basis
            return metric, basis
    return "", basis


def _known_measure(label: str) -> str:
    """``kpi.`` / ``fin.`` key of an operating measure any industry's vocabulary knows ("Total ending ARR",
    "Comparable sales", "Net interest income", "AI-first ARR"), "" otherwise."""
    t = re.sub(r"\b(?:total|ending|reported)\b", " ", drop_company(label))
    t = re.sub(r"\s+", " ", t).strip()
    if not t:
        return ""
    key = canonical(t)
    if not key or not family_of(key):
        return ""
    if key.startswith("fin.") and not any(f.key == key for f in FAMILIES):
        return ""  # "Loans held for sale growth" etc.: only a family's own name is taken this early
    return key


GROWTH_LABEL = re.compile(
    r"^(?:y/y|yly|wy|yoy|y-o-y|growth|% ?growth|y/y growth|growth y/y|yiy).*growth?|^y/y$", re.I
)


def is_growth_label(label: str) -> bool:
    t = norm(label).replace(" ", "")
    return bool(re.fullmatch(r"(?:y/?y|yly|wy|yiy|yoy|%)?growth(?:y/?y|yiy)?(?:\(%\))?|y/?y|yoy", t))


# ------------------------------------------------------------------------------------------ table reading
ROLE_PATTERNS: list[tuple[str, str]] = [
    ("guidance", r"guid|guide|outlook|\btarget"),
    ("consensus", r"\bcons\b|cons\.|consensus|street|\bst\.?\b|bbg|visible alpha|factset"),
    ("old", r"\bold\b|prior|prev|before|previous"),
    ("actual", r"actual|reported|\bact\b"),
    ("change", r"change|chg|%\s?ch|diff|\bvs\b|above|below|beat|delta|%$|^Δ"),
    ("own", r"\w+e\b|current|\bcurr?\b|\bnew\b|\best\b|estimates?"),
]


def role_of(text: str, own_tags: tuple[str, ...] = ()) -> str:
    t = text.lower().strip()
    if any(re.search(rf"\b{re.escape(tag)}\b", t) for tag in own_tags) and not re.search(
        r"before|old|prior", t
    ):
        return "own"
    for role, pat in ROLE_PATTERNS:
        if re.search(pat, t):
            return role
    return ""


@dataclass
class Column:
    x0: float
    x1: float
    period: Period | None
    role: str  # own | old | consensus | guidance | actual | change | ""

    @property
    def xc(self) -> float:
        return (self.x0 + self.x1) / 2


@dataclass
class Value:
    page: int
    table: str
    label: str
    metric: str
    basis: str
    period: str
    period_label: str
    role: str
    value: float
    unit: str  # usd_m | usd | pct | x | count | number
    low: float | None = None
    high: float | None = None
    estimate: bool = True
    quote: str = ""
    layer: str = ""  # filing | template | standard | vocabulary | generic (see layer_of)


def _cells(words: list[Word], gap: float = 1.0) -> list[Word]:
    """Join adjacent words into cells (gap smaller than ``gap`` x text height)."""
    out: list[Word] = []
    for w in words:
        if (
            out
            and w.x0 - out[-1].x1 < gap * max(w.h, 1.0)
            and not is_num(w.text)
            and not is_num(out[-1].text)
        ):
            p = out[-1]
            out[-1] = Word(p.x0, w.x1, p.y, p.h, p.text + " " + w.text)
        else:
            out.append(Word(w.x0, w.x1, w.y, w.h, w.text))
    return out


def _period_cells(row: Row) -> list[tuple[Word, Period]]:
    return [(w, p) for w in _merge_period_words(row.words) if (p := parse_period(w.text))]


def _is_header(row: Row) -> bool:
    ps = _period_cells(row)
    if len(ps) < 2:
        return False
    if all(p.key.startswith("FY") and re.fullmatch(r"20\d\d", w.text) for w, p in ps) and len(ps) < 3:
        return False  # two bare years in a sentence are not a table header
    nums = [w for w in row.words if is_num(w.text) and not parse_period(w.text)]
    first = min(w.x0 for w, _ in ps)
    words_right = [
        w for w in row.words if w.x0 > first and not parse_period(w.text) and re.search(r"[a-z]{3}", w.text)
    ]
    words_left = [w for w in row.words if w.x1 <= first]
    if len(words_right) > max(3, len(ps)) or len(words_left) > 7:
        return False  # a sentence that mentions two periods, not a header
    return len(nums) <= len(ps) // 2


def _scale_hint(rows: list[Row]) -> float:
    text = " ".join(r.text for r in rows).lower()
    if re.search(r"\$\s?(?:bn|b\b)|billions?|\(\$b\)", text):
        return 1000.0
    if re.search(r"thousands|\$\s?000|\(\$k\)", text):
        return 0.001
    return 1.0


def _title(rows: list[Row], start: int) -> str:
    for r in reversed(rows[max(0, start - 6) : start]):
        if re.search(
            r"\b(?:figure|exhibit|table|key metrics|estimates?|financial|income statement)\b", r.text, re.I
        ):
            return quote(r.text)[:90]
    return ""


def _unit(metric: str, n: Num, label: str, scale: float) -> tuple[str, float]:
    """(unit, value in the canonical unit) for one number."""
    if metric.startswith("multiple.") or n.mult:
        return "x", n.value
    if n.pct or metric in PCT_METRICS or metric.endswith("_growth"):
        v = n.value
        if not n.pct and abs(v) > 1.5:  # "45.9" in a margin row printed without "%"
            v = v / 100
        return "pct", v
    if metric in ("capex", "da"):
        return "usd_m", abs(n.value) * scale
    if metric == "eps" or "per share" in label.lower():
        return "usd", n.value
    if metric == "diluted_shares":
        return "count", n.value
    measure = template_measure_for(metric)
    generic = metric.startswith(("kpi.", "fin.", "line."))
    unit = measure.unit if measure else unit_from_label(label) if generic else ""
    if unit == "pct":
        v = n.value
        return "pct", v / 100 if not n.pct and abs(v) > 1.5 else v
    if unit in ("count", "usd", "x"):
        return unit, n.value
    return "usd_m", n.value * scale


COUNT_WORDS = re.compile(
    r"\b(?:users?|subscribers?|members(?:hips)?|customers?|clients?|accounts?|seats|stores?|warehouses|"
    r"restaurants|locations|clubs|units|employees|headcount|fte|policies|vehicles|deliveries|shipments|"
    r"wafers|barrels|boe|mboe|kboe|bcf|mmcf|tons|passengers|rooms|beds|square (?:feet|footage)|sq\.? ?ft|"
    r"count|number of)\b|\(#\)|\((?:000s?|k|mn|m)\)\s*$",
    re.I,
)


def unit_from_label(label: str) -> str:
    """The unit a line's label states (generic reader): pct for "%", margins, ratios, rates, yields and
    "bps", and returns on capital (ROE, ROIC, ...); usd for per-share / per-unit amounts and "($)"; x for
    multiples; count for users, stores, employees, volumes and "(#)"; otherwise money (usd_m)."""
    t = label.lower()
    if re.search(r"\(x\)|\bmultiple\b|\btimes\b", t):
        return "x"
    if re.search(
        r"%|\bbps\b|\bmargin\b|\bratio\b|\brate\b|\byield\b|\bshare of\b|\bpenetration\b|\bmix\b|"
        # returns on capital (ROE, ROTE, ROTCE, ROIC, ROA, ROCE): a percentage, never $ millions
        r"\breturn on\b|\bro(?:e|te|tce|ic|a|ce)\b",
        t,
    ):
        return "pct"
    if re.search(
        r"per (?:share|unit|boe|bbl|barrel|mcf|member|user|customer|store|sq)|\(\$\)|/sh\b|\bprice\b", t
    ):
        return "usd"
    if COUNT_WORDS.search(t):
        return "count"
    return "usd_m"


def _unmatched_reason(label: str) -> str:
    t = norm(label)
    if len(t.split()) > 7:
        return "more than seven words: read as a sentence, not a line"
    if re.match(
        r"^(?:price|share price|market cap|enterprise value|ev\b|rating|target|upside|downside|52)", t
    ):
        return "market data or the broker's call, not a company line"
    if re.match(r"^(?:total|other|memo|of which|change|chg|y/y|q/q|yoy|qoq)\b|^[^a-z]*$", t):
        return "a subtotal or heading with no name of its own"
    return "not recognised as a company line"


BREAKDOWN_TOLERANCE = 0.01


def breakdown_checks(values: list[Value]) -> list[dict[str, Any]]:
    """Does each breakdown in a table add up to its total? Segment lines (``seg.*``) against revenue, or
    against the total their template names (e.g. an oil major's upstream / downstream earnings against
    net income), per period and column role. Each check says the share of the total the parts cover."""
    out: list[dict[str, Any]] = []
    groups: dict[tuple[int, str, str, str], list[Value]] = {}
    for v in values:
        if v.unit == "usd_m" and not v.metric.endswith("_growth"):
            groups.setdefault((v.page, v.table, v.period, v.role), []).append(v)
    for (page, _table, period, role), vals in groups.items():
        # the segment lines of one table are one breakdown; a template may say what they add up to
        # (an oil major's segment earnings add up to net income)
        parts: dict[str, float] = {}
        named = ""
        for v in vals:
            if not v.metric.startswith("seg.") or v.metric == "seg.total":
                continue
            m = template_measure_for(v.metric)
            named = named or (m.breakdown_of if m else "")
            parts.setdefault(v.metric, v.value)
        for of in [named or "revenue"] if parts else []:
            total_metric, total = of, None
            # a table of segment earnings has no revenue row: compare with the profit line it shows
            for cand in dict.fromkeys((of, "revenue", "operating_income", "net_income")):
                total = next((v.value for v in vals if v.metric == cand and v.basis == ""), None)
                if total is None:
                    total = next((v.value for v in vals if v.metric == cand), None)
                if total is not None:
                    total_metric = cand
                    break
            if total is None or not total or len(parts) < 2:
                continue
            s = sum(parts.values())
            share = s / total
            status = (
                "adds_up" if abs(share - 1) <= BREAKDOWN_TOLERANCE else "partial" if share < 1 else "over"
            )
            out.append(
                {
                    "page": page,
                    "period": period,
                    "role": role,
                    "total_metric": total_metric,
                    "total": total,
                    "parts": sorted(parts),
                    "sum": round(s, 6),
                    "share": round(share, 4),
                    "status": status,
                }
            )
    return out


def _check_note(c: dict[str, Any]) -> str:
    what = f"{len(c['parts'])} segment lines vs {c['total_metric'].replace('_', ' ')}"
    when = f"{c['period']} {c['role']}".strip()
    if c["status"] == "adds_up":
        return f"{what} ({when}, page {c['page']}): add up."
    if c["status"] == "partial":
        return (
            f"{what} ({when}, page {c['page']}): cover {c['share']:.0%} of the total; the rest is not "
            "broken down (other / corporate)."
        )
    if c["total_metric"] != "revenue":
        return (
            f"{what} ({when}, page {c['page']}): add up to {c['share']:.0%} of the total; the rest "
            "(corporate, financing, eliminations) is negative."
        )
    return f"{what} ({when}, page {c['page']}): add up to {c['share']:.0%} of the total; check the lines."


def _overlap(a: Word | Column, b: Word | Column) -> float:
    return min(a.x1, b.x1) - max(a.x0, b.x0)


def _is_stop(r: Row) -> bool:
    return bool(re.match(r"^\s*(?:source|sources|note)s?\b", r.text, re.I)) or _is_header(r)


def _data_columns(rows: list[Row], start: int, min_x: float) -> list[Column]:
    """Columns as the x-ranges the table's numbers occupy: numbers whose ranges overlap share a column
    (works for right-aligned and centred figures, and when OCR drops a column heading)."""
    spans: list[list[float]] = []
    misses = 0
    for r in rows[start : start + 80]:
        if _is_stop(r):
            break
        nums = [w for w in fix_tokens(r.words) if w.x0 >= min_x and is_num(w.text)]
        if not nums:
            misses += 1
            if misses > 3:
                break
            continue
        misses = 0
        spans += [[w.x0, w.x1, 1.0] for w in nums]
    spans.sort()
    merged: list[list[float]] = []
    for x0, x1, n in spans:
        if merged and min(x1, merged[-1][1]) - max(x0, merged[-1][0]) > 0.3 * min(
            x1 - x0, merged[-1][1] - merged[-1][0]
        ):
            m = merged[-1]
            m[0], m[1], m[2] = min(m[0], x0), max(m[1], x1), m[2] + n
        else:
            merged.append([x0, x1, n])
    return [Column(x0, x1, None, "") for x0, x1, n in merged if n >= 2]


def read_tables(page: Page, broker: str = "", unmatched: list[dict[str, Any]] | None = None) -> list[Value]:
    """Every number in every period table on the page, with its line, period and column role. Rows with
    numbers that are not a line (a heading, a price, more than seven words) go to ``unmatched`` with the
    reason, when a list is given."""
    rows = page.rows
    own_tags = OWN_TAGS.get(broker, ())
    out: list[Value] = []
    i = 0
    while i < len(rows):
        if not _is_header(rows[i]):
            i += 1
            continue
        hdr = rows[i]
        periods = _period_cells(hdr)
        first_x = min(w.x0 for w, _ in periods)
        h = median([w.h for w in hdr.words] or [10.0])
        # sub-header rows just below (or just above) carrying column roles
        role_rows: list[Row] = []
        j = i + 1
        while (
            j < len(rows)
            and j <= i + 3
            and not any(is_num(w.text) for w in rows[j].words if w.x0 >= first_x - 4 * h)
        ):
            if any(role_of(w.text, own_tags) for w in rows[j].words if w.x1 >= first_x - 4 * h):
                role_rows.append(rows[j])
            j += 1
        data_start = j
        above = [
            rows[k]
            for k in range(max(0, i - 2), i)
            if any(role_of(w.text, own_tags) for w in rows[k].words if w.x0 >= first_x - 4 * h)
            and len(rows[k].words) <= 8
            and not re.search(r"\b(?:exhibit|figure|table|source)\b", rows[k].text, re.I)
        ]
        sub_x = [w.x0 for r in role_rows for w in r.words if role_of(w.text, own_tags)]
        min_x = min([first_x, *sub_x]) - 3 * h
        cols = _data_columns(rows, data_start, min_x)
        if len(cols) < 2:
            i += 1
            continue
        # label each column: period from the nearest period header, role from the header words over it
        head_words = [w for r in [*above, hdr, *role_rows] for w in r.words if w.x1 >= min_x]
        owner: dict[int, list[Word]] = {}
        for w in head_words:  # each header word labels the one column it overlaps most
            if parse_period(w.text):
                continue
            best = max(range(len(cols)), key=lambda n: _overlap(w, cols[n]))
            if _overlap(w, cols[best]) > 0.3 * min(w.x1 - w.x0, cols[best].x1 - cols[best].x0):
                owner.setdefault(best, []).append(w)
        for n_col, c in enumerate(cols):
            c.period = min(periods, key=lambda wp: abs(wp[0].xc - c.xc))[1]
            over = owner.get(n_col, [])
            text = " ".join(w.text for w in over)
            if role_rows:
                c.role = role_of(text, own_tags) or ("" if not over else "own")
            else:
                found = role_of(text, own_tags) if over else ""
                c.role = (
                    found
                    if found in ("change", "consensus", "guidance", "old")
                    else ("change" if "%" in text else "")
                )
                if not c.role:
                    on_header = [wp for wp in periods if _overlap(wp[0], c) > 0]
                    if not on_header and len(cols) > len(periods):
                        c.role = "change"  # an unlabelled column between periods (e.g. "%ch")
                    else:
                        c.role = "actual" if c.period.estimate is False else "own"
        if any(c.period and c.period.estimate for c in cols):
            for c in cols:
                if c.period and c.period.estimate is None and c.role == "own" and not role_rows:
                    c.role = "actual"
        spacing = median([b.xc - a.xc for a, b in zip(cols, cols[1:], strict=False)] or [50.0])
        label_edge = cols[0].x0 - 0.15 * spacing
        import os

        if os.environ.get("ERW_DEBUG_TABLES"):
            print("COLS", page.no, [(round(c.x0), c.period.key if c.period else None, c.role) for c in cols])
        scale = _scale_hint(rows[max(0, i - 4) : i + 1])
        # the header's own label says what the rows are: "Growth (%)" rows are growth rates,
        # "Valuation (x)" rows are multiples, whatever the row labels say
        head_label = " ".join(w.text for w in hdr.words if w.x1 <= first_x).lower()
        table_kind = (
            "growth"
            if re.search(r"\bgrowth\b", head_label)
            else "multiple"
            if re.search(r"valuation|\(x\)", head_label)
            else ""
        )
        title = _title(rows, i)
        table_vals: list[Value] = []
        prev_label = ""
        misses = 0
        k = data_start
        while k < len(rows):
            r = rows[k]
            if re.match(r"^\s*(?:source|sources|note)s?\b", r.text, re.I) or _is_header(r):
                break
            words = fix_tokens(r.words)
            if sum(bool(re.search(r"[A-Za-z]{2}", w.text)) for w in words) > 12:
                break  # prose, not a table row
            label = " ".join(
                w.text for w in words if w.x1 <= label_edge + 0.1 * spacing and not is_num(w.text)
            ).strip(" .:|")
            nums = [w for w in words if w.x0 > label_edge - 0.1 * spacing and is_num(w.text)]
            if not nums:
                misses += 1
                if misses > 3:
                    break
                if label and not re.search(r"\d", label):
                    prev_label = label if not is_growth_label(label) else prev_label
                k += 1
                continue
            misses = 0
            if not label:
                k += 1
                continue
            growth = is_growth_label(label)
            full = f"{prev_label} growth" if growth and prev_label else label
            base_label = prev_label if growth else label
            metric, basis = metric_of(base_label)
            if not metric and base_label:
                metric = "line." + slug(base_label)  # kept only if it turns out to be a segment (below)
            if (
                table_kind == "growth"
                and metric
                and not metric.endswith("_growth")
                and metric not in PCT_METRICS
            ):
                growth = True
            elif table_kind == "multiple" and metric and not metric.startswith("multiple."):
                metric = "multiple." + slug(base_label)
            if growth and not metric.endswith("_growth"):
                metric = "revenue_growth" if metric == "revenue" else (f"{metric}_growth" if metric else "")
            if not metric:
                k += 1
                if not growth:
                    prev_label = label
                continue
            taken: dict[int, tuple[float, Word]] = {}
            for w in nums:
                ci = max(range(len(cols)), key=lambda c: _overlap(w, cols[c]))
                ov = _overlap(w, cols[ci])
                if ov > 0 and (ci not in taken or ov > taken[ci][0]):
                    taken[ci] = (ov, w)
            for ci, (_d, w) in sorted(taken.items()):
                col = cols[ci]
                n = parse_num(w.text)
                if n is None or col.period is None or col.role in ("change", ""):
                    continue
                unit, v = _unit(metric, n, full, scale)
                if unit == "pct" and col.role == "guidance" and v < 0 and "~" not in w.text:
                    v = abs(v)  # OCR reads "~44%" as "-44%"
                lo = hi = None
                if n.low is not None and n.high is not None:
                    f = v / n.value if n.value else 1.0
                    lo, hi = n.low * f, n.high * f
                est = col.role != "actual" and col.period.estimate is not False
                table_vals.append(
                    Value(
                        page.no,
                        title,
                        full,
                        metric,
                        basis,
                        col.period.key,
                        col.period.label,
                        col.role,
                        round(v, 6),
                        unit,
                        lo,
                        hi,
                        est,
                        quote(f"{full}: {col.period.label} {col.role or ''} {w.text}"),
                    )
                )
            if not growth:
                prev_label = label
            k += 1
        # second pass: segment rows above the total revenue row are segments
        rev_at = next((n for n, tv in enumerate(table_vals) if tv.metric == "revenue"), None)
        if rev_at is not None:
            for tv in table_vals[:rev_at]:
                # an operating measure listed above revenue ("ARR", "Stores") is not a segment
                fam = family_of(re.sub(r"\s+growth$", "", tv.label))
                if tv.metric.startswith("line.") and (not fam or fam.key.endswith("_revenue")):
                    growth_row = tv.metric.endswith("_growth")
                    seg = segment_slug(re.sub(r"\s+growth$", "", tv.label))
                    tv.metric = f"seg.{seg}" + ("_growth" if growth_row else "")
        for tv in table_vals:
            if tv.metric.startswith("line."):
                growth_row = tv.metric.endswith("_growth")
                key = canonical(re.sub(r"\s+growth$", "", tv.label, flags=re.I))
                tv.metric = (key + ("_growth" if growth_row else "")) if key else ""
        if unmatched is not None:
            left: dict[str, dict[str, Any]] = {}
            for tv in table_vals:
                if tv.metric:
                    continue
                row = left.setdefault(
                    tv.label,
                    {
                        "page": page.no,
                        "table": title,
                        "label": tv.label,
                        "values": {},
                        "reason": _unmatched_reason(tv.label),
                    },
                )
                row["values"][f"{tv.period_label} {tv.role}".strip()] = tv.value
            unmatched += left.values()
        out += [tv for tv in table_vals if tv.metric]
        i = max(k, i + 1)
    return out


# ------------------------------------------------------------------------------------------ the document
@dataclass
class View:
    """The broker's call on the stock."""

    rating: str = ""
    rating_norm: str = ""
    price_target: float | None = None
    prior_price_target: float | None = None
    valuation_method: str = ""
    multiple: float | None = None
    multiple_basis: str = ""
    wacc: float | None = None
    terminal_growth: float | None = None
    exit_multiple: float | None = None
    page: int | None = None
    quote: str = ""  # the valuation sentence
    rating_quote: str = ""
    prior_rating: str = ""
    rating_action: str = ""  # initiate | upgrade | downgrade | reiterate | ""
    pt_action: str = ""  # raise | cut | maintain | ""
    # where each field was read: {"rating" | "price_target" | "valuation_method" | "wacc" |
    # "terminal_growth" | "exit_multiple": page} and the sentence ("page" above is the rating's page)
    field_pages: dict[str, int] = field(default_factory=dict)
    field_quotes: dict[str, str] = field(default_factory=dict)


@dataclass
class Statement:
    """A company statement in a transcript: guidance or a reported KPI."""

    kind: str  # guidance | reported
    metric: str
    basis: str
    label: str
    period: str
    value: float
    unit: str
    low: float | None
    high: float | None
    page: int
    quote: str
    layer: str = ""


@dataclass
class Extraction:
    doc_type: str = "other"  # broker_report | earnings_call | conference_transcript | industry_report | company_presentation | other  # noqa: E501
    scope: str = ""  # company | sector (broker reports)
    broker: str = ""
    report_date: str = ""
    title: str = ""
    company_found: bool = False
    content_pages: list[int] = field(default_factory=list)
    values: list[Value] = field(default_factory=list)
    view: View = field(default_factory=View)
    statements: list[Statement] = field(default_factory=list)
    points: list[dict[str, Any]] = field(
        default_factory=list
    )  # {kind: risk|positive|negative|thesis, text, page}
    notes: list[str] = field(default_factory=list)
    industry: str = ""  # the KPI template used (kpi_templates id), "" = generic reader only
    # table rows with numbers that are not a line (headings, prices, ratings...): {page, table, label,
    # values, reason}, listed on the document so nothing is dropped silently
    unmatched: list[dict[str, Any]] = field(default_factory=list)
    # does each breakdown add up to its total? {period, role, total_metric, total, parts, sum, share,
    # status: adds_up | partial | over, page}
    checks: list[dict[str, Any]] = field(default_factory=list)


DISCLOSURE_HEAD = re.compile(
    r"important disclosures|analyst certification|required disclosures|appendix 1|disclosure appendix|"
    r"general disclaimer|additional information|rating dispersion|companies mentioned",
    re.I,
)


def content_pages(pages: list[Page]) -> list[Page]:
    """Pages before the disclosures section (the first page whose opening lines are a disclosure heading)."""
    out = []
    for p in pages:
        head = " ".join(r.text for r in p.rows[:6])
        if p.no > 1 and DISCLOSURE_HEAD.search(head):
            break
        out.append(p)
    return out


# wording only a published research report carries (its certification and disclosure sections)
PUBLISHER_WORDS = re.compile(
    r"analyst certification|important disclosures|required disclosures|disclosure appendix|"
    r"regulation ac\b|reg ac\b|research analysts?[^.]{0,60}certif|conflicts? of interest|"
    r"not registered/qualified as research analysts|this (?:report|research) (?:is|has been) "
    r"(?:prepared|produced|issued|distributed) by",
    re.I,
)
GENERIC_BROKER = re.compile(
    r"\b([A-Z][\w.&'-]+(?: [A-Z][\w.&'-]+){0,2}) (?:Securities|Equity Research|Capital Markets|Research)\b"
)


def published(pages: list[Page], filename: str = "") -> bool:
    """Whether a broker published the document: its name heads the first page, the text carries a
    research report's certification / disclosure wording, or the file is named after a broker.

    A report or model the analyst wrote that *cites* a broker ("per Deutsche Bank...") has none of these;
    it must not be read as that broker's view."""
    if not pages:
        return False
    # a masthead: a short line near the top carrying the broker's name (a sentence that mentions a
    # broker, "Deutsche Bank expects revenue growth of 9%", is a citation, not a masthead)
    for row in pages[0].rows[:25]:
        low = row.text.lower()
        named = any(k in low for keys in BROKERS.values() for k in keys) or (
            re.search(r"\bwells\b", low) and re.search(r"\bfargo\b", low)
        )
        if named and (len(low.split()) <= 8 or re.search(r"research|securities|global markets", low)):
            return True
    if any(GENERIC_BROKER.search(r.text) and len(r.text.split()) <= 8 for r in pages[0].rows[:12]):
        return True
    if any(PUBLISHER_WORDS.search(p.text) for p in pages):
        return True
    if filename:
        from erw.services.research_docs import broker_from_filename

        return bool(broker_from_filename(filename))
    return False


def find_broker(pages: list[Page]) -> str:
    text = " ".join(p.text for p in pages).lower()
    counts = {b: sum(text.count(k) for k in keys) for b, keys in BROKERS.items()}
    first = " ".join(r.text for r in pages[0].rows[:25]).lower() if pages else ""
    for b, keys in BROKERS.items():
        if any(k in first for k in keys):
            counts[b] += 5
    if pages and re.search(r"\bwells\b", first) and re.search(r"\bfargo\b", first):
        counts["Wells Fargo"] += 5
    if re.search(r"\bab\b.*\bglobal research\b|ubs securities llc", text):
        counts["UBS"] += 3
    best = max(counts.items(), key=lambda kv: kv[1])
    if best[1] >= 3:
        return best[0]
    # a broker not in the list: "<Name> Securities / Research / Capital Markets" near the top
    head = " ".join(r.text for r in pages[0].rows[:12]) if pages else ""
    m = re.search(
        r"\b([A-Z][\w.&'-]+(?: [A-Z][\w.&'-]+){0,2}) (?:Securities|Equity Research|Capital Markets|Research)\b",  # noqa: E501
        head,
    )
    return m.group(1) if m else ""


def classify(pages: list[Page], filename: str = "") -> str:
    first = " ".join(p.text for p in pages[:2]).lower()
    if re.search(
        r"company participants|final transcript|\boperator\b.*\bquestion|conference call participants", first
    ):
        return (
            "earnings_call"
            if re.search(r"earnings (?:conference )?call|results call|q[1-4] (?:fy ?)?'?\d{2,4}", first)
            else "conference_transcript"
        )
    text = " ".join(p.text for p in pages[:4]).lower()
    rating_or_pt = re.search(r"price target|target price|analyst certification|rating[:\s]|\bpt\b", text)
    if rating_or_pt and (find_broker(pages) or re.search(rf"\b(?:{RATING_WORDS})\b", text, re.I)):
        # a rating and a target, but nothing says a broker published it: the analyst's own report
        return "broker_report" if published(pages, filename) else "own_report"
    if re.search(r"forward-looking statements", text) and re.search(
        r"investor (?:day|presentation)|non-gaap reconciliation", text
    ):
        return "company_presentation"
    if (
        sum(
            k in text
            for k in ("market size", "cagr", "addressable market", "market share", "forecast period")
        )
        >= 2
    ):
        return "industry_report"
    return "other"


def _company_re(company: str, ticker: str) -> re.Pattern[str]:
    """Text that names the company (its names, short names and tickers)."""
    return from_names(company, ticker).mention_pattern()


# short rating codes some brokers use ("Upgrade to OP from N")
RATING_CODES = {
    "op": "Outperform",
    "n": "Neutral",
    "up": "Underperform",
    "ow": "Overweight",
    "uw": "Underweight",
    "ew": "Equal Weight",
    "mp": "Market Perform",
}  # noqa: E501
_RC = RATING_WORDS + r"|OP|N|UP|MP"


def _rating_name(word: str) -> str:
    w = word.strip()
    return (
        RATING_CODES.get(w.lower(), w)
        if (w.isupper() and len(w) <= 2) or w.lower() in ("op", "up", "mp")
        else w
    )


def _rating_action(v: View, texts: list[tuple[int, str]]) -> None:
    """Upgrade / downgrade / initiation, the rating before ("to Buy from Neutral") and the rating after."""
    for n, s in texts:
        m = re.search(
            rf"\b(upgrad|downgrad)\w*\s+(?:\w+\s+){{0,4}}?to\s+({_RC})\b(?:\s*(?:\(|,)?\s*from\s+({_RC})\b)?",
            s,
            re.I,
        )  # noqa: E501
        m2 = m or re.search(
            rf"\b(upgrad|downgrad)\w*\s+(?:\w+\s+){{0,4}}?from\s+({_RC})\s+to\s+({_RC})\b", s, re.I
        )  # noqa: E501
        if m2:
            up = m2.group(1).lower().startswith("up")
            new, old = (m2.group(2), m2.group(3)) if m else (m2.group(3), m2.group(2))
            v.rating_action = "upgrade" if up else "downgrade"
            if new and _rating_name(new).lower() in RATINGS:
                v.rating = _rating_name(new)
                v.rating_quote, v.page = quote(s), v.page or n
            if old and _rating_name(old).lower() in RATINGS:
                v.prior_rating = _rating_name(old)
            return
    for _n, s in texts:
        if re.search(r"\binitiat\w*\s+(?:coverage\s+)?(?:on\s+\S+\s+)?(?:at|with)\b", s, re.I):
            v.rating_action = "initiate"
            return
        if re.search(
            r"\b(?:reiterat|maintain)\w*\s+(?:our\s+|the\s+|an?\s+)?(?:" + RATING_WORDS + r")\b", s, re.I
        ):
            v.rating_action = "reiterate"
            return


# DCF inputs: any sentence about the company may state them ("We use a terminal growth rate of 2%" need
# not mention the target); each keeps the page and sentence it came from
DCF_PATTERNS = {
    "wacc": r"\b(?:wacc|discount rate)\b[^.%]{0,20}?(\d{1,2}(?:\.\d+)?)\s?%",
    "terminal_growth": r"(?:terminal|perpetu\w*|long[- ]term) (?:fcf |cash flow )?growth(?: rate)?(?: of)?[^.%]{0,15}?(\d(?:\.\d+)?)\s?%|(\d(?:\.\d+)?)\s?% (?:terminal|perpetu\w*) growth",  # noqa: E501
    "exit_multiple": r"(?:exit|terminal) (?:ev/\w+ )?multiple(?: of)? (\d+(?:\.\d+)?)x",
}
VIEW_RULES = 3  # bump when DCF_PATTERNS change: stored documents fill missing inputs on read


def dcf_inputs(v: View, sents: list[tuple[int, str]], only_missing: bool = False) -> None:
    """WACC, terminal growth and exit multiple from ``(page, sentence)`` pairs, first match wins."""
    for name, pat in DCF_PATTERNS.items():
        have = getattr(v, name)
        if only_missing and have is not None and name in v.field_pages:
            continue
        for n, s in sents:
            m = re.search(pat, re.sub(r"\bN(?=\d+(?:\.\d+)?x\b)", "~", s), re.I)
            if not m:
                continue
            num = float(next(g for g in m.groups() if g))
            val = num if name == "exit_multiple" else num / 100
            if only_missing and have is not None and abs(val - have) > 1e-9:
                continue  # a value already read: only look for the sentence that states it
            setattr(v, name, val)
            v.field_pages[name] = n
            v.field_quotes[name] = quote(s)
            break


def _view(pages: list[Page], company_re: re.Pattern[str], sector: bool) -> View:
    v = View()
    page_sents = [(p.no, s) for p in pages for s in sentences(p.text)]
    rows_text = [(p.no, r.text) for p in pages for r in p.rows]
    # sector notes: sentences that name the company, and the two that follow (same page)
    keep_until: dict[int, int] = {}
    scoped = []
    for idx, (n, s) in enumerate(page_sents):
        if company_re.search(s):
            keep_until[n] = idx + 2
        if not sector or company_re.search(s) or keep_until.get(n, -1) >= idx:
            scoped.append((n, s))
    scoped_rows = [(n, t) for n, t in rows_text if not sector or company_re.search(t)]

    # rating
    pats = [
        rf"(?:12-month rating|rating)\s*[:\-]?\s*({RATING_WORDS})\b",
        rf"(?:maintain|reiterate|reiterating|maintaining|keep|remain)\w*\s+(?:our\s+|an?\s+)?({RATING_WORDS})\b",
        rf"(?:downgrad|upgrad)\w*\s+(?:\w+\s+){{0,3}}to\s+({RATING_WORDS})\b",
        rf"initiat\w*\s+(?:coverage\s+)?(?:at|with)\s+(?:an?\s+)?({RATING_WORDS})\b",
        rf"\bwe (?:remain|are)\s+({RATING_WORDS})[- ]rated\b",
        rf"\bremain\s+({RATING_WORDS})[- ]rated\b",
    ]
    for pat in pats:
        for n, s in [*scoped_rows, *scoped]:
            m = re.search(pat, s, re.I)
            if m and m.group(1).lower() in RATINGS:
                v.rating, v.rating_quote, v.page = m.group(1), quote(s), n
                break
        if v.rating:
            break
    if not v.rating and pages and not sector:
        # a "Rating" heading with the rating on the next row (DB style), or the word alone near the top
        rows = pages[0].rows[:30]
        for row_a, row_b in zip(rows, rows[1:], strict=False):
            if re.fullmatch(r"rating", row_a.text.strip(), re.I):
                w = row_b.words[0].text if row_b.words else ""
                if w.lower() in RATINGS:
                    v.rating, v.rating_quote, v.page = w, quote(f"Rating {w}"), pages[0].no
                    break
        if not v.rating:
            for r in rows:
                m = re.search(rf"\b({RATING_WORDS})\b", r.text)
                if m and m.group(1).lower() in RATINGS and m.group(1)[0].isupper() and len(m.group(1)) > 3:
                    v.rating, v.rating_quote, v.page = m.group(1), quote(r.text), pages[0].no
                    break
    _rating_action(v, [*scoped_rows, *scoped])
    v.rating_norm = RATINGS.get(v.rating.lower(), "") if v.rating else ""
    if v.rating.upper() in ("OW", "UW", "EW"):
        v.rating = {"OW": "Overweight", "UW": "Underweight", "EW": "Equal Weight"}[v.rating.upper()]

    # price target and prior (any currency: "$315", "NT$4,500", "TWD 2,280")
    pt_pats = [
        rf"(?:12m |12-month |12-mth )?(?:price target|target price|\bpt\b|\btp\b)(?:\s*\((?:usd|twd|eur|gbp)\))?\s*(?:to|of|is|at|:)?\s*{CUR}\s?(\d[\d,]*(?:\.\d+)?)",  # noqa: E501
        r"(?:price target|target price)\s*\((?:usd|us\$|\$)\)\s*(\d[\d,]*(?:\.\d+)?)",
        r"(?:dec|jun|mar|sep)-\d{2} (?:price target|pt) of \$\s?(\d[\d,]*(?:\.\d+)?)",
        rf"{CUR}\s?(\d[\d,]*(?:\.\d+)?)\s+(?:price target|target price|pt|tp)\b",
    ]
    for pat in pt_pats:
        for n, s in [*scoped_rows, *scoped]:
            m = re.search(pat, s, re.I)
            if m:
                val = float(m.group(1).replace(",", ""))
                if 1 <= val <= 100000:
                    v.price_target = val
                    v.page = v.page or n
                    v.field_pages["price_target"] = n
                    v.field_quotes["price_target"] = quote(s)
                    pm = re.search(
                        rf"(?:from|was|prior(?: dec-\d{{2}})?(?: pt| tp)?(?: of)?)\s*[:(]?\s*{CUR}\s?(\d[\d,]*(?:\.\d+)?)",  # noqa: E501
                        s[max(0, m.start() - 20) :],
                        re.I,
                    )
                    if pm:
                        v.prior_price_target = float(pm.group(1).replace(",", ""))
                    break
        if v.price_target:
            break
    if v.price_target and v.prior_price_target is None:
        pt_txt = f"{v.price_target:g}"
        for _n, t in [*scoped_rows, *scoped]:
            pm = re.search(
                rf"{CUR}\s?{pt_txt}(?:\.00)?\s*(?:tp|pt)?\s*\(?(?:from|was)\s*{CUR}\s?(\d[\d,]*(?:\.\d+)?)",
                t,
                re.I,
            )
            if pm:
                v.prior_price_target = float(pm.group(1).replace(",", ""))
                break
    if v.price_target and v.prior_price_target is None:
        for _n, t in scoped_rows:
            pm = re.search(r"\bprior\s*:\s*(?:US)?\$\s?(\d[\d,]*(?:\.\d+)?)", t, re.I)
            if pm:
                v.prior_price_target = float(pm.group(1).replace(",", ""))
                break

    if v.price_target and v.prior_price_target:
        v.pt_action = (
            "raise"
            if v.price_target > v.prior_price_target
            else "cut"
            if v.price_target < v.prior_price_target
            else "maintain"
        )

    # valuation method
    val_sents = [
        (n, s)
        for n, s in scoped
        if re.search(
            r"\bdcf\b|discounted cash flow|\bwacc\b|terminal|multiple|\d+(?:\.\d+)?x\b|ev/|p/e", s, re.I
        )
        and re.search(r"price target|\bpt\b|target price|valu|based on|derived|\bdcf\b|\bwacc\b", s, re.I)
    ]
    # the sentence that says how the target is set comes first ("PT is derived from", "based on")
    val_sents.sort(
        key=lambda ns: (
            not re.search(r"derived|based on|pt is|target is|we value|valuation method", ns[1], re.I)
        )
    )
    texts = " ".join(s for _, s in val_sents)
    texts = re.sub(r"\bN(?=\d+(?:\.\d+)?x\b)", "~", texts)  # OCR reads "~8x" as "N8x"
    if val_sents:
        v.quote = quote(val_sents[0][1])
        v.page = v.page or val_sents[0][0]
    dcf_inputs(v, [*val_sents, *[(n, s) for n, s in scoped if (n, s) not in val_sents]])
    if val_sents:
        v.field_pages.setdefault("valuation_method", val_sents[0][0])
        v.field_quotes.setdefault("valuation_method", quote(val_sents[0][1]))
    mult = re.search(
        r"(\d+(?:\.\d+)?)x\s+(?:our\s+)?(?:(CY|FY|C|F)'?(\d{2,4})E?\s+)?(ev/\s?u?fcf|ev/ebitda|ev/sales|ev/revenue|p/e|u?fcf|eps|ebitda|sales|revenue)",
        texts,
        re.I,
    ) or re.search(
        r"(ev/\s?u?fcf|ev/ebitda|ev/sales|p/e|u?fcf|eps|ebitda|sales)\s+multiple\s+(?:of\s+)?(\d+(?:\.\d+)?)x",
        texts,
        re.I,
    )
    if mult:
        g = mult.groups()
        if len(g) == 4:
            v.multiple, base = float(g[0]), g[3]
            yr = f"{(g[1] or 'CY').upper().rstrip('Y') + 'Y' if g[1] else 'CY'}{_yy(g[2])}" if g[2] else ""
        else:
            base, v.multiple, yr = g[0], float(g[1]), ""
        before = texts[max(0, mult.start() - 30) : mult.end()]
        if not yr and (ym := re.search(r"\b(CY|FY|C|F)'?(\d{2,4})E\b", before, re.I)):
            yr = f"{'CY' if ym.group(1).upper().startswith('C') else 'FY'}{_yy(ym.group(2))}"
        if not yr and (ym := re.search(r"\b(CY|FY|C|F)'?(\d{2,4})E\b", texts[mult.start() :], re.I)):
            yr = f"{'CY' if ym.group(1).upper().startswith('C') else 'FY'}{_yy(ym.group(2))}"
        b = base.lower().replace(" ", "")
        kind = (
            "EV/FCF"
            if "fcf" in b
            else "P/E"
            if b in ("p/e", "eps")
            else "EV/EBITDA"
            if "ebitda" in b
            else "EV/Sales"
        )
        v.valuation_method = kind
        v.multiple_basis = f"{yr}E {kind.split('/')[-1]}" if yr else ""
    fm = (
        None
        if v.valuation_method
        else re.search(r"(ev/\s?u?fcf|ev/ebitda|ev/sales|p/e)\b[^.]{0,40}?\b(CY|FY)'?(\d{2,4})E", texts, re.I)
    )
    if fm:  # the method is named but OCR lost the multiple
        b = fm.group(1).lower().replace(" ", "")
        kind = (
            "EV/FCF" if "fcf" in b else "P/E" if b == "p/e" else "EV/EBITDA" if "ebitda" in b else "EV/Sales"
        )
        v.valuation_method = kind
        v.multiple_basis = f"{fm.group(2).upper()}{_yy(fm.group(3))}E {kind.split('/')[-1]}"
    if re.search(r"\bdcf\b|discounted cash flow", texts, re.I):
        v.valuation_method = "DCF" + (
            f" + {v.valuation_method}" if v.valuation_method and v.valuation_method != "DCF" else ""
        )
    return v


def is_question(s: str) -> bool:
    """A question (an analyst's, in a call or a survey), not a statement."""
    return s.rstrip(" \"'”’)").endswith("?")


# disclosure furniture any broker prints: a ratings key ("OW = Overweight, EW = Equal-weight") or a
# survey's instructions ("Relative to YOUR current earnings forecast...")
BOILERPLATE = re.compile(
    r"\b[A-Z]{1,3}\s?=\s?(?:Overweight|Underweight|Equal|Neutral|Buy|Sell|Hold|Outperform|Underperform)|"
    r"\b(?:YOUR|PLEASE)\b|\bratings? (?:key|definitions?|system|distribution)\b",
)


def _points(pages: list[Page], company_re: re.Pattern[str], sector: bool) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in pages:
        for s in sentences(p.text):
            if sector and not company_re.search(s):
                continue
            if is_question(s) or BOILERPLATE.search(s):
                continue
            low = s.lower()
            kind = (
                "risk"
                if re.search(r"downside risks?|risks? (?:include|to our)|key risks?|bear case", low)
                else "upside"
                if re.search(r"upside risks?|catalysts?\b|bull case", low)
                else "debate"
                if re.search(
                    r"key debate|investors (?:will|are) (?:focus|look)|the debate|we believe|in our view", low
                )
                else ""
            )
            if kind:
                out.append({"kind": kind, "text": quote(s), "page": p.no})
    return out[:12]


# ------------------------------------------------------------------------------------------ transcripts
AMOUNT = r"\$\s?(\d+(?:\.\d+)?)\s*(billion|million|bn|mn|b|m)?"


def _money(v: str, unit: str | None) -> float:
    x = float(v)
    u = (unit or "").lower()
    if u in ("trillion", "tn"):
        return x * 1_000_000
    return x * 1000 if u in ("billion", "bn", "b") else x if u in ("million", "mn", "m") else x


def _call_period(pages: list[Page]) -> tuple[int, int]:
    head = " ".join(r.text for p in pages[:2] for r in p.rows[:40])
    m = re.search(r"\bQ([1-4])\s*(?:FY)?\s*'?(20\d\d|\d\d)\b", head) or re.search(
        r"\b(first|second|third|fourth) quarter (?:of )?(?:fiscal )?(?:year )?'?(20\d\d|\d\d)", head, re.I
    )
    if not m:
        return 0, 0
    q = {"first": 1, "second": 2, "third": 3, "fourth": 4}.get(m.group(1).lower(), 0) or int(m.group(1))
    return q, _yy(m.group(2))


def _clause_metric(text: str) -> tuple[str, str, str]:
    """(metric, basis, label) for the words before an amount in a guidance or results clause."""
    verb = r"^.*\b(?:targeting|target|expecting|expect|assumes|assume|guiding|guide)\b\s*"
    if re.search(verb, text, re.I):
        t = re.sub(verb, "", text, flags=re.I)
    else:
        t = re.sub(r"^.*?\b(?:of|was|were|is|are)\b\s+(?=\S)", "", text, flags=re.I)
    t = re.sub(r"^(?:a|an|the|our)\s+", "", t.strip(), flags=re.I)
    t = re.sub(
        r"\b(?:of|was|were|grew|growing|increasing|approximately|about|roughly|now|exceeding|surpassing|at)\b.*$",
        "",
        t,
        flags=re.I,
    )
    label = t.strip(" ,;:")[:80]
    m, basis = metric_of(label)
    return m, basis, label


# money balances any industry reports with words between the name and the amount ("total ending ARR,
# growing 11%, of $27.5 billion", "average deposits, up 2%, of $2.4 trillion")
MONEY_MEASURES = (
    r"ending ARR|ARR|annual recurring revenue|cRPO|RPO|remaining performance obligations?|"
    r"subscription revenue|backlog|billings|deposits|loans|net interest income|assets under management|"
    r"AUM|client assets|gross merchandise value|GMV|total payment volume|TPV|gross written premiums|"
    r"net premiums written|net premiums earned|membership fee income|AFFO|FFO|funds from operations"
)
KPI_BEFORE = re.compile(
    rf"((?:[A-Za-z][\w'-]*\s+){{0,4}}?(?:{MONEY_MEASURES}))\b[^$.;]{{0,45}}?"
    r"\$\s?(\d+(?:\.\d+)?)\s*(trillion|billion|million|bn|mn|tn)\b",
    re.I,
)
# "<revenue> for <segment> was $N": a segment's revenue named after the word revenue
KPI_AFTER = re.compile(
    r"((?:subscription |product |service )?(?:revenues?|net sales))\s+(?:for|from)\s+"
    r"((?:[a-z&]+\s+){1,5}?)(?:was|were|of|grew|reached)\s+"
    r"\$\s?(\d+(?:\.\d+)?)\s*(trillion|billion|million|bn|mn|tn)\b",
    re.I,
)
FILLER = re.compile(
    r"^(?:(?:with|now|our|and|the|of|in|for|a|an|its|total|q[1-4]|achieved|record|"
    r"financial|highlights|included|including|exiting|ending|we|had|also|across)\s+)+",
    re.I,
)


# a period in front of a measure ("In the quarter RPO grew 8%", "This quarter net new ARR was...")
PERIOD_LEAD = re.compile(
    r"^(?:(?:in|during|for|over|this|last|the|that|each)\s+)*(?:(?:first|second|third|fourth|fiscal|"
    r"latest|recent|current|full)\s+)*(?:quarter|year|period|half|fiscal year|q[1-4])(?=[\s,])[\s,]*",
    re.I,
)


def _reported_kpis(s: str, period: str, page: int) -> list[Statement]:
    out: list[Statement] = []
    if is_question(s):
        return out
    ident = _IDENTITY.get()
    for m in KPI_AFTER.finditer(s):
        who = drop_company(m.group(2)).strip()
        if not who or re.match(r"(?:the|this|our|a|fiscal|q[1-4]|each)\b", who, re.I):
            continue  # "revenue for the quarter was": not a segment
        if ident and ident.members and not member_of(who):
            continue  # the company's segments are known and this is not one of them
        label = f"{who} {m.group(1).strip()}"
        out.append(
            Statement(
                "reported",
                "seg." + segment_slug(label),
                "",
                label,
                period,
                _money(m.group(3), m.group(4)),
                "usd_m",
                None,
                None,
                page,
                quote(s),
            )
        )
    for m in KPI_BEFORE.finditer(s):
        label = FILLER.sub("", drop_company(m.group(1)).strip(" ,")).strip()
        if re.search(r"\b(?:growth|growing|target|guide)\b", label, re.I) or len(label) < 3:
            continue
        metric, basis = metric_of(label)
        if not metric or metric in ("revenue",):
            continue
        out.append(
            Statement(
                "reported",
                metric,
                basis,
                label,
                period,
                _money(m.group(2), m.group(3)),
                "usd_m",
                None,
                None,
                page,
                quote(s),
            )
        )
    found = {st.metric for st in out}
    for st in general_kpis(s, period, page):
        if st.metric not in found:
            found.add(st.metric)
            out.append(st)
    return out


# any measure the company states: "<measure> was / reached / of <number>", "<measure> grew N%"
KPI_LEVEL = re.compile(
    r"(?P<label>(?:[A-Za-z][\w&/'’-]*\s+){0,5}?[A-Za-z][\w&/'’-]*)\s+(?:was|were|of|reached|totaled|totalled|"
    r"came in at|grew to|increased to|rose to|ended (?:the (?:quarter|year) )?at|stood at|hit)\s+"
    r"(?:a record\s+|approximately\s+|about\s+|roughly\s+|nearly\s+|over\s+|more than\s+|almost\s+)?"
    r"(?P<cur>\$)?\s?(?P<num>\d[\d,]*(?:\.\d+)?)\s*(?P<scale>%|percent\b|billion\b|million\b|thousand\b|bn\b|mn\b|"
    r"bps\b|basis points\b)?",
    re.I,
)
KPI_GROWTH = re.compile(
    r"(?P<label>(?:[A-Za-z][\w&/'’-]*\s+){0,5}?[A-Za-z][\w&/'’-]*)\s+(?P<dir>grew|increased|rose|was up|were up|"  # noqa: E501
    r"declined|decreased|fell|was down|were down)\s+(?:by\s+)?(?:approximately\s+|about\s+|roughly\s+|nearly\s+)?"  # noqa: E501
    r"(?P<num>\d+(?:\.\d+)?)\s?%",
    re.I,
)
# phrases that are not a measure ("we", "this quarter", "the year")
LABEL_STOP = re.compile(
    r"\b(?:we|i|you|they|it|this|that|these|those|which|who|guidance|outlook|quarter|year|today|call|growth|"
    r"increase|decline|period|percent|basis|total|number|amount|level|rate|times|approximately|fiscal|q[1-4]|"
    r"fy\d*|first|second|third|fourth|half)$",
    re.I,
)
LABEL_PRONOUN = re.compile(r"\b(?:we|i|you|they|it|he|she|which|who)\b", re.I)


def general_kpis(s: str, period: str, page: int) -> list[Statement]:
    """Measures a company states in one sentence ("<measure> was / reached <number>", "<measure> grew
    N%"), as reported statements for ``period`` on ``page``. Uses the identity set by :func:`using` /
    :func:`extract` to strip the company's names and recognise its segments and template measures.
    Public: :mod:`erw.ingest.filing_kpis` reads filings with it."""
    out: list[Statement] = []
    if is_question(s):
        return out  # an analyst's question ("...was down 36%, right?") is not the company's figure
    for m in [*KPI_GROWTH.finditer(s), *KPI_LEVEL.finditer(s)]:
        label = FILLER.sub("", drop_company(m.group("label")).strip(" ,")).strip()
        label = FILLER.sub("", PERIOD_LEAD.sub("", label)).strip(" ,")
        label = re.sub(r"^(?:and|but|while|with|as|so|also|where|in|for|of)\s+", "", label, flags=re.I)
        # "year-over-year increase in AI-first ARR of 30%" is AI-first ARR growth
        gm = re.match(
            r"(?:year[- ]over[- ]year |yoy |y/y |sequential )?(?:increase|growth|decrease|decline|change) in (.+)",  # noqa: E501
            label,
            re.I,
        )
        as_growth = bool(gm)
        if gm:
            label = gm.group(1)
        if len(label) < 3 or LABEL_STOP.search(label) or LABEL_PRONOUN.search(label):
            continue
        if name_check.problem(label):
            # the words before the number are the middle of a sentence, not a measure's name ("inherently
            # variable at our customers' discretion", "As of October"): no KPI is made of them
            continue
        std, basis = metric_of(label)
        if std and not std.startswith(("kpi.", "seg.", "fin.")):
            continue  # a standard line (revenue, EPS, margins): read from tables and guidance instead
        tpl = current_template(label)
        if std.startswith("seg.") and member_of(label):
            key = std
        elif std.startswith(("kpi.", "fin.")) and tpl and tpl.measure(std):
            key = std  # the industry template's measure ("Paid members" for a retailer)
        else:
            key = canonical(label)
        if key.startswith("seg."):
            pass  # the company's own segment ("NVIDIA's Gaming revenue was $4.3 billion")
        elif not key.startswith("kpi.") and not (key.startswith("fin.") and family_of(key)):
            continue  # an industry line (deposits, loans) is kept; a generic one (buybacks) is not
        num = float(m.group("num").replace(",", ""))
        if m.groupdict().get("dir"):
            down = re.search(r"declin|decreas|fell|down", m.group("dir"), re.I)
            val, unit = num / 100 * (-1 if down else 1), "pct"
            key += "_growth"
        else:
            scale = (m.group("scale") or "").lower()
            if as_growth and scale not in ("%", "percent"):
                continue  # "increase in X of $..." is a change, not a level
            if scale in ("%", "percent"):
                val, unit = num / 100, "pct"
                if as_growth:
                    key += "_growth"
            elif scale in ("bps", "basis points"):
                val, unit = num / 10000, "pct"
            elif m.group("cur"):
                if scale:
                    val, unit = _money(m.group("num").replace(",", ""), scale), "usd_m"
                else:
                    val, unit = num, "usd"
            elif scale in ("billion", "bn", "million", "mn", "thousand"):
                val = num * {"billion": 1e9, "bn": 1e9, "million": 1e6, "mn": 1e6, "thousand": 1e3}[scale]
                unit = "count"
            elif "," in m.group("num") and num >= 1000:
                val, unit = num, "count"  # "435,000 vehicles"
            else:
                continue  # a bare small number ("of 3") or a year
        out.append(
            Statement("reported", key, basis, label, period, round(val, 6), unit, None, None, page, quote(s))
        )
    return out


_general_kpis = general_kpis  # the old private name, kept for callers not yet updated


def transcript_statements(pages: list[Page]) -> list[Statement]:
    """Company guidance and reported KPIs from an earnings-call transcript."""
    q, fy = _call_period(pages)
    out: list[Statement] = []
    seen: set[tuple[str, str, str]] = set()
    for p in pages:
        for s in sentences(p.text):
            low = s.lower()
            fwd = re.search(r"\btarget(?:ing|s)?\b|\bguid|\boutlook\b|\bwe (?:expect|assume)|\bassume\b", low)
            # period of the sentence
            pm = re.search(
                r"\bfor\s+(?:the\s+)?(?:(Q[1-4])|(fourth|third|second|first) quarter)?\s*(?:of\s+)?(?:FY|fiscal(?: year)?)\s*'?\s*(20\d\d|\d\d)",  # noqa: E501
                s,
                re.I,
            ) or re.search(r"\bfor\s+(Q[1-4])\b()()", s, re.I)
            if fwd and pm:
                qq = pm.group(1) or ""
                word = (pm.group(2) or "").lower()
                qn = int(qq[1]) if qq else {"first": 1, "second": 2, "third": 3, "fourth": 4}.get(word, 0)
                yy = _yy(pm.group(3)) if pm.group(3) else fy
                period = f"Q{qn} FY{yy}" if qn else f"FY{yy}"
                kind = "guidance"
            elif not fwd and q and re.search(r"\d", s) and not re.search(r"\bwill\b|\bnext year\b", low):
                period, kind = f"Q{q} FY{fy}", "reported"
            else:
                continue
            if kind == "reported":
                for st in _reported_kpis(s, period, p.no):
                    k2 = (kind, st.metric, period)
                    if k2 not in seen:
                        seen.add(k2)
                        out.append(st)
                continue
            lo: float | None
            hi: float | None
            for clause in re.split(r";|,\s+and\s+(?=[a-z])|,\s+(?=(?:a\s+)?(?:gaap|non-gaap)\b)", s):
                rng = re.search(AMOUNT + r"\s*(?:to|-|–)\s*" + AMOUNT, clause, re.I)
                pct = re.search(r"(?:approximately|about|of|roughly)?\s*(\d+(?:\.\d+)?)\s?%", clause)
                one = re.search(AMOUNT, clause)
                first_amount = rng or one or pct
                metric, basis, label = _clause_metric(
                    clause[: first_amount.start()] if first_amount else clause
                )
                if not metric:
                    continue
                if metric == "eps" and not basis:
                    basis = (
                        "gaap"
                        if re.search(r"\bgaap\b", clause, re.I) and not re.search(r"non-gaap", clause, re.I)
                        else "non_gaap"
                        if "non-gaap" in clause.lower()
                        else ""
                    )
                if rng:
                    lo, hi = (
                        _money(rng.group(1), rng.group(2)),
                        _money(rng.group(3), rng.group(4) or rng.group(2)),
                    )
                    unit = "usd" if metric == "eps" else "usd_m"
                    if unit == "usd":
                        lo, hi = float(rng.group(1)), float(rng.group(3))
                    val = (lo + hi) / 2
                elif pct and (
                    metric in PCT_METRICS or "growth" in clause.lower() or metric.endswith("_growth")
                ):
                    lo = hi = None
                    val, unit = float(pct.group(1)) / 100, "pct"
                    if "growth" in clause.lower() and metric in ("revenue",) or metric.startswith("kpi."):
                        if "growth" in clause.lower() and not metric.endswith("_growth"):
                            metric = "revenue_growth" if metric == "revenue" else metric + "_growth"
                elif one:
                    lo = hi = None
                    unit = "usd" if metric == "eps" else "usd_m"
                    val = float(one.group(1)) if unit == "usd" else _money(one.group(1), one.group(2))
                    if unit == "usd_m" and not one.group(2):
                        continue  # "$650" without a scale is ambiguous
                else:
                    continue
                key = (kind, metric + basis, period)
                if key in seen:
                    continue
                seen.add(key)
                out.append(
                    Statement(
                        kind,
                        metric,
                        basis,
                        label,
                        period,
                        round(val, 6),
                        unit,
                        lo,
                        hi,
                        p.no,
                        quote(clause.strip()),
                    )
                )
    return out


# ------------------------------------------------------------------------------------------ entry point
def extract(
    pages: list[Page],
    filename: str = "",
    company: str = "",
    ticker: str = "",
    identity: CompanyIdentity | None = None,
) -> Extraction:
    """Read one document. ``identity`` (names, former names, tickers, segment members and SIC from SEC
    data, :mod:`erw.ingest.company_identity`) strips the company's names from line labels and recognises
    its own segments; without it, one is made from ``company`` / ``ticker``."""
    ident = identity or from_names(company, ticker)
    token = _IDENTITY.set(ident)
    try:
        return _extract(pages, filename, company or ident.name, ticker or ident.ticker, ident)
    finally:
        _IDENTITY.reset(token)


def _extract(
    pages: list[Page], filename: str, company: str, ticker: str, ident: CompanyIdentity
) -> Extraction:
    ex = Extraction()
    if not pages:
        return ex
    ex.doc_type = classify(pages, filename)
    first_rows = [r.text for r in pages[0].rows[:12]]
    ex.title = quote(" ".join(t for t in first_rows if len(t) > 15)[:160])
    ex.report_date = parse_date(" ".join(r.text for r in pages[0].rows[:40])) or date_from_filename(filename)
    company_re = ident.mention_pattern()
    ex.company_found = any(company_re.search(p.text) for p in pages)
    body = content_pages(pages)
    ex.content_pages = [p.no for p in body]
    if ex.doc_type in ("earnings_call", "conference_transcript"):
        ex.statements = transcript_statements(body) if ex.doc_type == "earnings_call" else []
        ex.points = _points(body, company_re, False)
        return _finish(ex)
    if ex.doc_type == "own_report":
        # read as text (Stage 2 can use it); its rating, target and numbers are the analyst's own, so
        # they are not a broker's view or estimate
        ex.points = _points(body, company_re, False)
        ex.notes.append(
            "Read as your own report or notes: it gives a rating or target, but no broker's name heads "
            "it and it has no research-report disclosures. Used as text only, not as a broker's view."
        )
        return _finish(ex)
    ex.broker = find_broker(pages) if published(pages, filename) else ""
    top = " ".join(r.text for r in pages[0].rows[:8])
    share = sum(bool(company_re.search(p.text)) for p in body) / max(len(body), 1)
    body_text = " ".join(p.text for p in body)
    # other companies' tickers, as "(CRWD)" or "CRWD:" (not units, ratios or the broker's own name)
    not_tickers = {
        "USD",
        "EPS",
        "FCF",
        "GAAP",
        "EBIT",
        "BBG",
        "RIC",
        "COM",
        "LLC",
        "ARR",
        "CEO",
        "CFO",
        "US",
        "UK",
    }
    found = set(re.findall(r"\(([A-Z]{2,5})\)|\b([A-Z]{2,5}):\s", body_text))
    others = {a or b for a, b in found} - not_tickers - {ticker.upper(), *ident.all_tickers}
    others -= {w.upper() for w in re.findall(r"[A-Za-z]+", ex.broker or "")}
    many = len(others) >= 2
    ex.scope = "company" if not many and (company_re.search(top) or share >= 0.75) else "sector"
    ex.view = _view(body, company_re, ex.scope == "sector")
    for p in body:
        if ex.scope == "sector" and not company_re.search(p.text):
            continue
        ex.values += read_tables(p, ex.broker, ex.unmatched)
    ex.points = _points(body, company_re, ex.scope == "sector")
    if ex.scope == "sector":
        ex.notes.append("Sector note: only pages and sentences that name the company were used.")
    return _finish(ex)


def _finish(ex: Extraction) -> Extraction:
    """Tag each line with the layer that recognised it, check breakdowns, and say what was not used."""
    tpl = current_template()
    ex.industry = tpl.id if tpl else ""
    for v in ex.values:
        v.layer = layer_of(v.metric, v.label)
    for s in ex.statements:
        s.layer = layer_of(s.metric, s.label)
    ex.checks = breakdown_checks(ex.values)
    seen: set[tuple[str, str, str]] = set()
    for c in ex.checks:
        key = (c["total_metric"], c["status"], f"{c['share']:.2f}")
        if key in seen:
            continue
        seen.add(key)
        ex.notes.append(_check_note(c))
    if ex.unmatched:
        names = ", ".join(f"'{u['label']}' (p. {u['page']})" for u in ex.unmatched[:8])
        more = f" and {len(ex.unmatched) - 8} more" if len(ex.unmatched) > 8 else ""
        ex.notes.append(f"{len(ex.unmatched)} table row(s) not used as lines: {names}{more}.")
    return ex


__all__ = [
    "BROKERS",
    "Extraction",
    "Statement",
    "Value",
    "View",
    "classify",
    "extract",
    "find_broker",
    "general_kpis",
    "is_question",
    "metric_of",
    "parse_num",
    "parse_period",
    "read_tables",
    "segment_slug",
    "transcript_statements",
]
