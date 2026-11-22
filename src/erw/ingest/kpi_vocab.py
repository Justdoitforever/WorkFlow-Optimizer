# ruff: noqa: E501
"""Which KPIs and line items apply to which industries (any company, any industry; rules only).

The extractor keeps every labelled measure it finds (``kpi.<slug>`` for operating measures, ``fin.<slug>``
for financial-statement lines it has no standard name for). This module:

- gives common names one key, so "comps", "same-store sales" and "comparable sales" are one line
  (``canonical``);
- says which industries a measure belongs to (``FAMILIES``; industries are the Stage 2 industry packs,
  :mod:`erw.agents.stage2_packs`, chosen from the company's SEC SIC code);
- decides whether a measure applies to the run's company (``applies``): a measure tied to other industries
  (ARR for a bank, a loan book for a software company) is left out unless the company itself reports it;
  a measure tied to no industry is kept when the company reports it or a broker forecasts it.

Add a family here when a new industry's measures show up under several names.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

ANY = "any"
# bump when the naming rules change: stored documents are re-keyed from their printed labels on read
RULES_VERSION = 4


@dataclass(frozen=True)
class Family:
    key: str  # canonical metric key, e.g. "kpi.comparable_sales"
    label: str
    pattern: str  # regex on the normalised label
    industries: tuple[str, ...]  # pack ids, or (ANY,)


def _families() -> tuple[Family, ...]:
    from erw.ingest import industry_library as lib

    return tuple(
        Family(str(f["key"]), str(f["label"]), str(f["pattern"]), tuple(str(x) for x in f["industries"]))
        for f in lib.families()
    )


# The families are data: the "families" list of src/erw/ingest/industry_library.json (key, label, regex
# on the normalised label, and the library modules the measure belongs to, or "any").
FAMILIES: tuple[Family, ...] = _families()

# financial-statement lines (any industry) that are not KPIs: kept as fin.<slug> for driver work
FIN_LINE = re.compile(
    r"\b(?:sg&a|selling,? general|g&a|general and administrative|r&d|research and development|s&m|sales and "
    r"marketing|opex|operating expenses?|cost of (?:revenue|sales|goods)|cogs|interest (?:expense|income)|"
    r"other income|pre-?tax|ebt\b|income tax|minority|non-?controlling|depreciation|amorti[sz]ation|"
    r"stock[- ]based comp|\bsbc\b|working capital|receivables?|inventor(?:y|ies)|payables?|total assets|"
    r"per share|debt\b|liabilit|(?:fcf|free cash flow|dividend|div|earnings|eps|shareholder) yield|payout|"
    r"gearing|leverage|current ratio|capex|capital expenditure|cash flow|ebitda|ebit\b|margin|"
    r"total equity|shareholders'? equity|net (?:debt|cash)|total debt|cash (?:and|&) (?:equivalents|"
    r"investments)|dividends?|buybacks?|share repurchases?|acquisitions|diluted (?:shares|share count)|"
    r"shares outstanding|roe\b|roic\b|roa\b|return on)",
    re.I,
)
# words that make an unknown label an operating measure (a count, volume, rate or price of the business)
KPI_CUE = re.compile(
    r"\b(?:users?|subscribers?|members(?:hips)?|customers?|clients?|seats|units?|stores?|"
    r"restaurants|locations|shipments?|deliveries|volumes?|traffic|orders?|backlog|bookings|transactions|"
    r"visits|downloads|installs|capacity|load factor|yield|utili[sz]ation|occupancy|production|output|"
    r"retention|churn|arpu|asp|price per|per (?:user|unit|member|customer|store)|mix|"
    r"market share|penetration|attach rate|conversion|headcount|employees|passengers|miles|flights|"
    r"tons|barrels|boe|mwh|gwh|wafers?|beds|rooms|revpar|adr|scripts|patients|policies|premiums|"
    r"combined ratio|loss ratio|loans|deposits|aum|nim|arr|rpo|gmv|tpv|dau|mau)\b",
    re.I,
)
# labels that are not measures at all
NOT_A_MEASURE = re.compile(
    r"^(?:price|share price|market cap(?:italization)?|enterprise value|ev\b|rating|target|upside|downside|"
    r"52[- ]week|year|fy|cy|page|source|note|notes|total|other|memo|of which|change|chg|y/y|q/q|yoy|qoq|"
    r"\d|figure|exhibit|table|chart)\b|^[^a-z]*$",
    re.I,
)


def _names() -> dict[str, str]:
    from erw.ingest import industry_library as lib

    return lib.labels()


STAGE2_INDUSTRY_NAMES = _names()  # module id -> the short name shown ("Software & SaaS")


def _norm(label: str) -> str:
    t = label.lower().replace("’", "'")
    t = re.sub(r"\(.*?\)", " ", t)
    t = re.sub(r"[^a-z0-9&/%+' -]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


@lru_cache(maxsize=1)
def all_families() -> tuple[Family, ...]:
    """``FAMILIES`` plus the industry templates' measures (:mod:`erw.ingest.kpi_templates`): a template
    measure with a key here adds its industry to the family; a new key becomes a family of its own
    (matched on its distinctive wordings only, so "members" alone does not make an insurer's KPI)."""
    from erw.ingest import kpi_templates as kt

    extra: dict[str, set[str]] = {}
    new: dict[str, Family] = {}
    keys = {f.key for f in FAMILIES}
    for m in kt.all_measures():
        if not m.key.startswith(("kpi.", "fin.")):
            continue  # segments always apply
        if m.key in keys:
            extra.setdefault(m.key, set()).add(m.industry)
            continue
        words = m.distinctive()
        if m.key in new:
            old = new[m.key]
            new[m.key] = Family(
                old.key, old.label, old.pattern, tuple(dict.fromkeys((*old.industries, m.industry)))
            )
            continue
        if not words:
            continue
        alts = "|".join(sorted((re.escape(w) for w in words), key=len, reverse=True))
        new[m.key] = Family(m.key, m.label, rf"(?<![\w-])(?:{alts})(?![\w-])", (m.industry,))
    merged = tuple(
        Family(f.key, f.label, f.pattern, tuple(dict.fromkeys((*f.industries, *sorted(extra[f.key])))))
        if f.key in extra and ANY not in f.industries
        else f
        for f in FAMILIES
    )
    return merged + tuple(new.values())


def family_of(label_or_key: str) -> Family | None:
    """The family a printed label or a ``kpi.`` / ``fin.`` key belongs to."""
    t = label_or_key
    if t.startswith(("kpi.", "fin.", "seg.")):
        known = next((f for f in all_families() if f.key == t), None)
        if known:
            return known
        t = t.split(".", 1)[1].replace("_", " ")
    n = _norm(t)
    for f in all_families():
        if re.search(f.pattern, n):
            return f
    return None


def canonical(label: str) -> str:
    """``kpi.<family>`` / ``fin.<family>`` for a known measure, else ``fin.<slug>`` for a financial-statement
    line, ``kpi.<slug>`` for anything else that reads as a measure, or "" when it is not one."""
    n = _norm(label)
    if not n or len(n.split()) > 7 or NOT_A_MEASURE.search(n):
        return ""
    fam = family_of(n)
    # the family's own name ("comps", "total ARR") becomes its key; a sub-measure ("AI-first ARR") keeps
    # its own name and only borrows the family's industries
    if fam and re.fullmatch(rf"(?:(?:total|ending|reported|the|net)\s+)*(?:{fam.pattern})", n):
        return fam.key
    s = re.sub(r"[^a-z0-9]+", "_", n).strip("_")[:48]
    if not s:
        return ""
    if fam:  # a sub-measure of a known family ("AI-first ARR", "U.S. comparable sales")
        return fam.key.split(".", 1)[0] + "." + s
    # a label no family knows: an operating measure only when it reads like one; otherwise a
    # financial-statement line (tax, long-term debt, receivables...), which is not proposed as a KPI
    if KPI_CUE.search(n) and not FIN_LINE.search(n):
        return "kpi." + s
    return "fin." + s


def industry_of(business: dict | None) -> str:
    """The run's industry from the Stage 2 payload, as the filter (:func:`applies`) takes it.

    With an accepted industry fit (``industry_fit.modules``, :mod:`erw.services.industry_fit`): every
    segment's module, largest segment first, joined with "+" ("retail+banks"), so a measure of any of
    the company's businesses applies. Otherwise the single industry: ``industry_pack_id``, else the
    module of the SEC SIC code."""
    if not business:
        return ""
    rows = (business.get("industry_fit") or {}).get("modules") or []
    ranked = sorted(rows, key=lambda r: -(r.get("revenue_share") or 0))
    ids = list(dict.fromkeys(str(r["module_id"]) for r in ranked if r.get("module_id")))
    if ids:
        return "+".join(ids)
    pack = str(business.get("industry_pack_id") or "").strip()
    if pack:
        return pack
    profile = business.get("business_map") or {}
    sic = str(profile.get("industry_sic") or business.get("industry_sic") or "").strip()
    if sic:
        from erw.agents.stage2_packs import pack_for_sic

        pack_id = pack_for_sic(sic.split()[0]).pack_id
        if pack_id == "generic":  # no Stage 2 pack, but a KPI template (e.g. insurers)
            from erw.ingest.kpi_templates import industry_for_sic

            return industry_for_sic(sic.split()[0]) or pack_id
        return pack_id
    return ""


@dataclass(frozen=True)
class Decision:
    applies: bool
    reason: str


def applies(metric: str, industry: str, *, company_reports: bool = False, brokers: int = 0) -> Decision:
    """Whether a ``kpi.`` / ``fin.`` / ``seg.`` measure applies to a company in ``industry``: a module
    id, several joined with "+" (a company whose segments are different businesses: a measure of any of
    them applies), or "" when unknown. ``company_reports``: the company's own call / deck / filing gives
    it; ``brokers``: how many broker reports forecast it."""
    if not metric.startswith(("kpi.", "fin.")):
        return Decision(True, "")  # standard lines and segments always apply
    fam = family_of(metric)
    name = fam.label if fam else metric.split(".", 1)[1].replace("_", " ")
    if company_reports:
        return Decision(True, "the company reports it")
    mine = [i for i in (industry or "").split("+") if i]
    hit = next((i for i in mine if fam and i in fam.industries), "")
    if fam and (ANY in fam.industries or hit):
        return Decision(True, f"a {STAGE2_INDUSTRY_NAMES.get(hit, 'standard')} measure" if hit else "")
    if fam:
        # tied to other industries: only the company's own reporting makes it apply. With the industry
        # unknown ("" / generic) a broker's table is not enough either: brokers print the same standard
        # rows (book value per share, ...) for every company they cover
        where = ", ".join(STAGE2_INDUSTRY_NAMES.get(i, i) for i in fam.industries)
        known = bool(mine) and mine != ["generic"]
        return Decision(
            False,
            f"{name} is a {where} measure; "
            + (
                f"the company is in {' and '.join(STAGE2_INDUSTRY_NAMES.get(i, i) for i in mine)}"
                if known
                else "the company's industry is not set (Stage 2)"
            )
            + " and it does not report it",
        )
    if brokers >= 1:
        return Decision(True, f"forecast by {brokers} broker{'s' if brokers != 1 else ''}")
    return Decision(False, f"{name}: not reported by the company and not in a broker's forecast")


__all__ = [
    "ANY",
    "FAMILIES",
    "Decision",
    "Family",
    "applies",
    "canonical",
    "family_of",
    "industry_of",
]
