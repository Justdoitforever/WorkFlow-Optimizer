"""Stage 2: read the analyst's research reports for the drivers, KPIs and talking points behind them.

Inputs are the documents the analyst adds in Stage 2 (sell-side research, industry and market research).
For each report the agent finds:

* **drivers and KPIs** the report leans on: a metric lexicon (volume, pricing, market share, margins,
  EPS, FCF, ...) scored by where it appears. A mention in a valuation sentence (price target, multiple,
  DCF, upside) counts 3, in an estimate sentence ("we model", "driven by", "sensitivity") 2, elsewhere 1.
  Lists the report states itself ("Key drivers: X, Y and Z") are taken as written;
* **talking points**: thesis, risk and catalyst sentences ("key risks", "catalyst", "we believe"),
  filed under the external factor (macro, regulation, demand, ...) or internal factor (strategy,
  margins, capital allocation, ...) they are about.

Everything is deterministic keyword and pattern matching (no AI service is configured). Each item cites the
report passage it came from; claim type ``analyst_judgment`` (a third party's view, not reported fact).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from erw.agents.stage2_packs import EXTERNAL_SCAN, INTERNAL_SCAN, Pack, PackItem
from erw.agents.stage2_sources import UserDoc, _kw, doc_sentences
from erw.domain.models import ClaimType
from erw.domain.stages.stage2_business import Driver, ExternalFactor, InternalFactor, Kpi, SourceRef
from erw.services.doc_screen import supports

RESEARCH_TYPES = ("analyst_report", "industry_report")
MAX_DRIVERS = 6
MAX_KPIS = 6
MAX_TALKING_POINTS = 10
MIN_SCORE = 3  # one valuation mention, or a few mentions in estimates

VALUATION_CUES = (
    "price target",
    "target price",
    "our pt",
    "fair value",
    "valuation",
    "we value",
    "valued at",
    "ev/ebitda",
    "ev/sales",
    "p/e",
    "multiple",
    "dcf",
    "discounted cash flow",
    "sum-of-the-parts",
    "sotp",
    "upside",
    "downside",
    "overweight",
    "underweight",
    "outperform",
    "underperform",
    "buy rating",
    "sell rating",
    "trades at",
    "premium to",
    "discount to",
    "fcf yield",
    "dividend yield",
    "undemanding",
    "re-rating",
)
ESTIMATE_CUES = (
    "we model",
    "we forecast",
    "we estimate",
    "we expect",
    "we project",
    "we assume",
    "our estimate",
    "our forecast",
    "our model",
    "key driver",
    "driven by",
    "drives",
    "sensitivity",
    "basis points",
    "bps",
    "cagr",
    "consensus",
)
RISK_CUES = (
    "key risk",
    "risks to",
    "risk to",
    "downside risk",
    "bear case",
    "headwind",
    "concern",
    "could weigh",
)
CATALYST_CUES = ("catalyst", "upside risk", "bull case", "tailwind", "inflection", "re-rate", "rerate")
THESIS_CUES = (
    "we believe",
    "our thesis",
    "investment thesis",
    "key debate",
    "underappreciated",
    "underestimat",
    "we think",
    "the street",
    "the market is",
)


@dataclass(frozen=True)
class Metric:
    name: str
    kind: str  # revenue | cost | kpi
    definition: str
    keywords: tuple[str, ...]
    unit: str = ""


def M(name: str, kind: str, definition: str, *keywords: str, unit: str = "") -> Metric:  # noqa: N802
    return Metric(name, kind, definition, tuple(keywords), unit)


METRICS: tuple[Metric, ...] = (
    # revenue drivers
    M("Volume / units", "revenue", "Units, shipments or volumes sold.", "volume", "units", "shipments"),
    M(
        "Pricing / ASP",
        "revenue",
        "Average selling price and price increases.",
        "pricing",
        "asp",
        "price increase",
    ),
    M("Market share", "revenue", "The company's share of its end markets.", "market share", "share gain"),
    M(
        "Market size and growth",
        "revenue",
        "Addressable market and its growth rate.",
        "tam",
        "addressable market",
        "market size",
        "market growth",
    ),
    M("Product mix", "revenue", "Mix of higher- and lower-value products.", "mix shift", "product mix"),
    M(
        "Comparable sales",
        "revenue",
        "Sales growth at stores or units open a year or more.",
        "comparable sales",
        "same-store sales",
        "comps",
    ),
    M(
        "Store / unit growth",
        "revenue",
        "New stores, sites or units opened.",
        "new stores",
        "store openings",
        "unit growth",
    ),
    M(
        "Customers / subscribers",
        "revenue",
        "Customer, user or subscriber count.",
        "subscribers",
        "net adds",
        "users",
    ),
    M("ARPU", "revenue", "Average revenue per user or customer.", "arpu", "revenue per user"),
    M(
        "Backlog and bookings",
        "revenue",
        "Orders received not yet delivered.",
        "backlog",
        "bookings",
        "book-to-bill",
    ),
    M("Loan growth", "revenue", "Growth in the loan book.", "loan growth", "loans"),
    M(
        "Commodity prices",
        "revenue",
        "Prices of the commodities sold.",
        "oil price",
        "commodity price",
        "realized price",
    ),
    M("Utilization / occupancy", "revenue", "Share of capacity in use.", "utilization", "occupancy"),
    # cost drivers
    M(
        "Input costs",
        "cost",
        "Raw materials, components and purchased inputs.",
        "input cost",
        "raw material",
        "component cost",
    ),
    M("Labour costs", "cost", "Wages and headcount.", "wage", "labor cost", "labour cost", "headcount"),
    M("Freight and logistics", "cost", "Shipping and distribution costs.", "freight", "logistics"),
    M(
        "Opex and operating leverage",
        "cost",
        "Operating expenses relative to sales.",
        "opex",
        "operating leverage",
        "sg&a",
    ),
    M(
        "Capex intensity",
        "cost",
        "The company's own capital spending relative to sales.",
        "capital intensity",
        "capex intensity",
        "capex to sales",
        "capex/sales",
    ),
    M("Credit costs", "cost", "Provisions and loan losses.", "provision", "credit cost", "charge-off"),
    M(
        "Funding costs",
        "cost",
        "Cost of deposits and wholesale funding.",
        "deposit cost",
        "funding cost",
        "deposit beta",
    ),
    M("Energy costs", "cost", "Power and fuel costs.", "energy cost", "power cost", "fuel cost"),
    # KPIs
    M(
        "Revenue growth",
        "kpi",
        "Year-on-year revenue growth.",
        "revenue growth",
        "sales growth",
        "top-line",
        unit="% y/y",
    ),
    M("Gross margin", "kpi", "Gross profit / revenue.", "gross margin", unit="%"),
    M("Operating margin", "kpi", "Operating income / revenue.", "operating margin", "ebit margin", unit="%"),
    M("EBITDA", "kpi", "Earnings before interest, tax, depreciation and amortisation.", "ebitda", unit="$"),
    M("EPS", "kpi", "Earnings per share.", "eps", "earnings per share", unit="$/share"),
    M("Free cash flow", "kpi", "Operating cash flow less capex.", "free cash flow", "fcf", unit="$"),
    M("ROIC", "kpi", "Return on invested capital.", "roic", "return on invested capital", unit="%"),
    M("ROE / ROTE", "kpi", "Return on (tangible) equity.", "roe", "rote", "return on equity", unit="%"),
    M("Churn", "kpi", "Share of customers lost in the period.", "churn", unit="%"),
    M(
        "Net revenue retention",
        "kpi",
        "Revenue kept and expanded from existing customers.",
        "net revenue retention",
        "nrr",
        unit="%",
    ),
    M(
        "Net interest margin",
        "kpi",
        "Net interest income / average earning assets.",
        "net interest margin",
        "nim",
        unit="%",
    ),
    M("Leverage", "kpi", "Net debt / EBITDA.", "net debt", "net leverage", "debt/ebitda", unit="x"),
    M(
        "Guidance vs consensus",
        "kpi",
        "Company outlook against street estimates.",
        "guidance",
        "guide",
        unit="",
    ),
)


@dataclass
class _Hit:
    score: int = 0
    mentions: int = 0
    valuation: int = 0
    quotes: dict[str, tuple[int, str]] = field(default_factory=dict)  # input_id -> (weight, sentence)


@dataclass
class ResearchFindings:
    drivers: list[Driver] = field(default_factory=list)
    kpis: list[Kpi] = field(default_factory=list)
    external: list[ExternalFactor] = field(default_factory=list)
    internal: list[InternalFactor] = field(default_factory=list)
    rationale: dict[str, str] = field(default_factory=dict)  # item name -> why it was picked
    reports: list[UserDoc] = field(default_factory=list)


def research_docs(docs: list[UserDoc]) -> list[UserDoc]:
    return [d for d in docs if d.doc_type in RESEARCH_TYPES]


def _has(s: str, cues: tuple[str, ...]) -> bool:
    low = s.lower()
    return any(c in low for c in cues)


def weight(s: str) -> int:
    return 3 if _has(s, VALUATION_CUES) else 2 if _has(s, ESTIMATE_CUES) else 1


def _matches(s: str, keywords: tuple[str, ...]) -> bool:
    return any(_kw(k).search(s) for k in keywords)


def report_source(doc: UserDoc, quote: str) -> SourceRef:
    return SourceRef(
        source_type=doc.doc_type,
        title=doc.title,
        url=doc.url,
        ref=doc.input_id,
        locator="Your Stage 2 input (research report)",
        quote=quote,
        claim_type=ClaimType.ANALYST_JUDGMENT,
    )


# ------------------------------------------------------------------ stated lists ("Key drivers: X, Y and Z")
_KEY_LIST = re.compile(
    r"\bkey\s+(?:revenue\s+|cost\s+|value\s+|valuation\s+|swing\s+)?"
    r"(?P<what>drivers?|metrics?|kpis?|factors?|variables?)\b"
    r"(?:\s+(?:for|of|in)\s+[^:.;]{0,40}?(?=\s+(?:are|is|include|includes|remain)\b|\s*:))?"
    r"(?:\s+(?:are|is|include|includes|to watch|remain|we watch))?\s*[:\-–]?\s*(?P<list>[^.;]{4,220})",
    re.I,
)


def stated_items(s: str) -> list[tuple[str, str]]:
    """(name, "driver" | "kpi") for each item of a list the report states as its key drivers or metrics."""
    out = []
    for m in _KEY_LIST.finditer(s):
        what = "kpi" if m.group("what").lower().startswith(("metric", "kpi")) else "driver"
        for part in re.split(r",|;|\band\b|\bas well as\b|/", m.group("list")):
            name = re.sub(r"^\s*(?:\(?[ivx\d]+[).]\s*|the\s+|our\s+)", "", part.strip(" ()\"'“”"), flags=re.I)
            name = name.strip(" .")
            if 3 <= len(name) <= 60 and 1 <= len(name.split()) <= 6 and _names_a_measure(name):
                out.append((name[0].upper() + name[1:], what))
    return out


def _names_a_measure(name: str) -> bool:
    """A listed item names a measure only when it starts with a letter and holds no amount: a broker's
    "Trading data and key metrics 52-wk range US$367.46-193.41" or a table row ("527 Adj") is page
    furniture, not a metric."""
    return bool(re.match(r"[^\W\d_]", name)) and not re.search(r"[$€£¥]|\d{3,}|\d+[.,]\d", name)


# ------------------------------------------------------------------ talking points
@dataclass(frozen=True)
class _Topic:
    name: str
    category: str
    external: bool
    direction: str = ""


def headline(s: str, words: int = 8) -> str:
    s = re.sub(
        r"^(?:we (?:believe|think)|our (?:investment )?thesis is|in our view,?)\s+(?:that\s+)?",
        "",
        s.strip(),
        flags=re.I,
    )
    w = re.sub(r"\s+", " ", s).strip(" .").split(" ")
    w[0] = w[0][:1].upper() + w[0][1:]
    return " ".join(w[:words]) + ("…" if len(w) > words else "")


def _about(s: str, item: PackItem) -> bool:
    """``s`` names the factor in its sense ("user acquisition" is not capital allocation)."""
    return supports(s, item.name, item.keywords)


def topics_of(s: str, pack: Pack) -> list[_Topic]:
    """What a talking point is about: up to two external factors it names, else the first internal
    factor or metric, else its own first words."""
    # the pack's own factors first; the generic scan only when the pack has none for this sentence
    ext = [_Topic(i.name, i.category, True, i.direction) for i in pack.external if _about(s, i)]
    ext = ext or [_Topic(i.name, i.category, True, i.direction) for i in EXTERNAL_SCAN if _about(s, i)]
    if ext:
        return ext[:2]
    for it2 in INTERNAL_SCAN:
        if _about(s, it2):
            return [_Topic(it2.name, it2.category, False)]
    for m in METRICS:
        if _matches(s, m.keywords):
            return [_Topic(m.name, "operating performance", False)]
    return [_Topic(headline(s), "thesis", False)]


def role_of(s: str) -> str:
    if _has(s, RISK_CUES):
        return "risk"
    if _has(s, CATALYST_CUES):
        return "catalyst"
    return "thesis"


def talking_points(doc: UserDoc) -> list[tuple[int, str]]:
    """(rank, sentence) for thesis, risk and catalyst sentences, best first."""
    out = []
    for s in doc_sentences(doc):
        if not _has(s, RISK_CUES + CATALYST_CUES + THESIS_CUES):
            continue
        rank = (
            2 * _has(s, VALUATION_CUES)
            + 2 * _has(s, RISK_CUES + CATALYST_CUES)
            + _has(s, THESIS_CUES)
            + bool(re.search(r"\d", s))
        )
        out.append((rank, s))
    return sorted(out, key=lambda x: -x[0])


# ------------------------------------------------------------------ main entry
def analyze(docs: list[UserDoc], pack: Pack, skip: set[str] | None = None) -> ResearchFindings:
    """Drivers, KPIs and talking points from the research reports among ``docs``.

    ``skip``: lower-case item names already in the output or proposed from the pack (not proposed again)."""
    skip = {s.lower() for s in (skip or set())}
    reports = research_docs(docs)
    out = ResearchFindings(reports=reports)
    if not reports:
        return out
    titles = {d.input_id: d.title for d in reports}

    hits: dict[str, _Hit] = {}
    stated: dict[tuple[str, str], _Hit] = {}
    for doc in reports:
        for s in doc_sentences(doc):
            w = weight(s)
            for m in METRICS:
                if _matches(s, m.keywords):
                    h = hits.setdefault(m.name, _Hit())
                    h.score, h.mentions, h.valuation = h.score + w, h.mentions + 1, h.valuation + (w == 3)
                    if w > h.quotes.get(doc.input_id, (0, ""))[0]:
                        h.quotes[doc.input_id] = (w, s)
            for name, what in stated_items(s):
                known = next((m for m in METRICS if _matches(name, m.keywords)), None)
                if known:  # "Key drivers: pricing, volume" boosts the lexicon item
                    h = hits.setdefault(known.name, _Hit())
                    h.score += 3
                    h.quotes.setdefault(doc.input_id, (3, s))
                    continue
                sh = stated.setdefault((name, what), _Hit())
                sh.score, sh.mentions = sh.score + 3, sh.mentions + 1
                sh.quotes.setdefault(doc.input_id, (3, s))

    def sources(h: _Hit) -> list[SourceRef]:
        by_id = {d.input_id: d for d in reports}
        return [report_source(by_id[i], q) for i, (_w, q) in h.quotes.items()]

    def where(h: _Hit) -> str:
        names = ", ".join(titles[i] for i in h.quotes)
        val = f", {h.valuation} in valuation discussion" if h.valuation else ""
        return f"Emphasised in research ({names}): {h.mentions} mention(s){val}."

    ranked = sorted(
        ((m, hits[m.name]) for m in METRICS if m.name in hits and hits[m.name].score >= MIN_SCORE),
        key=lambda x: -x[1].score,
    )
    for m, h in ranked:
        if m.name.lower() in skip:
            continue
        src = sources(h)
        label = "Research: " + "; ".join(s.title for s in src)
        if m.kind == "kpi" and len(out.kpis) < MAX_KPIS:
            why = (
                "Valuation anchor in the research: the reports value or rate the stock on it."
                if h.valuation
                else "The research estimates turn on it."
            )
            out.kpis.append(
                Kpi(
                    name=m.name,
                    definition=m.definition,
                    unit=m.unit,
                    why=why,
                    level="company",
                    source=label,
                    sources=src,
                )
            )
            out.rationale[m.name] = where(h)
        elif m.kind != "kpi" and len(out.drivers) < MAX_DRIVERS:
            out.drivers.append(
                Driver(
                    name=m.name,
                    definition=m.definition,
                    kind=m.kind,
                    level="company",
                    source=label,
                    sources=src,
                )
            )
            out.rationale[m.name] = where(h)

    for (name, what), sh in sorted(stated.items(), key=lambda x: -x[1].score):
        if name.lower() in skip or name in out.rationale:
            continue
        src = sources(sh)
        label = "Research: " + "; ".join(s.title for s in src)
        noun = "metric" if what == "kpi" else "driver"
        definition = f'Named by the research as a key {noun}: "{src[0].quote[:200]}"'
        if what == "kpi" and len(out.kpis) < MAX_KPIS:
            out.kpis.append(
                Kpi(
                    name=name,
                    definition=definition,
                    why="Stated key metric in the research.",
                    level="company",
                    source=label,
                    sources=src,
                )
            )
        elif what == "driver" and len(out.drivers) < MAX_DRIVERS:
            kind = "cost" if re.search(r"cost|expense|wage|freight|provision", name, re.I) else "revenue"
            out.drivers.append(
                Driver(
                    name=name, definition=definition, kind=kind, level="company", source=label, sources=src
                )
            )
        else:
            continue
        out.rationale[name] = f"Stated as a key {noun} in {', '.join(titles[i] for i in sh.quotes)}."

    _talking_points(reports, pack, skip, out)
    return out


def _talking_points(reports: list[UserDoc], pack: Pack, skip: set[str], out: ResearchFindings) -> None:
    ext: dict[str, ExternalFactor] = {}
    internal: dict[str, InternalFactor] = {}
    per_doc = max(3, MAX_TALKING_POINTS // len(reports))
    for doc in reports:
        for _rank, s, topic in (
            (r, sent, t) for r, sent in talking_points(doc)[:per_doc] for t in topics_of(sent, pack)
        ):
            role = role_of(s)
            name = f"{topic.name} ({role} in research)"
            if name.lower() in skip:
                continue
            src = report_source(doc, s)
            if topic.external:
                f = ext.get(name)
                if f is None:
                    if len(ext) + len(internal) >= MAX_TALKING_POINTS:
                        continue
                    direction = {"risk": "-", "catalyst": "+"}.get(role, topic.direction or "mixed")
                    f = ext[name] = ExternalFactor(factor=name, category=topic.category, direction=direction)
                if all(x.quote != s for x in f.sources):
                    f.sources.append(src)
                n = len({x.ref for x in f.sources})
                f.sensitivity = f"Cited as a {role} in {n} research report{'s' if n != 1 else ''}"
                out.rationale[name] = s[:300]
            else:
                g = internal.get(name)
                if g is None:
                    if len(ext) + len(internal) >= MAX_TALKING_POINTS:
                        continue
                    g = internal[name] = InternalFactor(factor=name, category=topic.category, detail=s[:300])
                if all(x.quote != s for x in g.sources):
                    g.sources.append(src)
                out.rationale[name] = s[:300]
    out.external, out.internal = list(ext.values()), list(internal.values())


def pack_names(pack: Pack) -> set[str]:
    items: tuple[PackItem, ...] = (*pack.revenue_drivers, *pack.cost_drivers, *pack.kpis)
    return {i.name.lower() for i in items}


__all__ = [
    "METRICS",
    "RESEARCH_TYPES",
    "ResearchFindings",
    "analyze",
    "pack_names",
    "research_docs",
    "stated_items",
]
