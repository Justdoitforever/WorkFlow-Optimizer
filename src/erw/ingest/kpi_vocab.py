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


F = Family
FAMILIES: tuple[Family, ...] = (
    # software & internet
    F("kpi.net_new_arr", "Net new ARR", r"net new (?:total )?arr|\bnnarr\b|incremental (?:total )?arr", ("software_saas", "internet_platforms")),  # noqa: E501
    F("kpi.arr", "ARR", r"\barr\b|annual(?:ized)? recurring revenue", ("software_saas", "internet_platforms")),
    F("kpi.net_revenue_retention", "Net revenue retention", r"net (?:revenue|dollar|expansion) retention|\bnrr\b|\bndr\b", ("software_saas", "internet_platforms")),  # noqa: E501
    F("kpi.rpo", "RPO", r"\bc?rpo\b|remaining performance obligations?", (ANY,)),
    F("kpi.billings", "Billings", r"\bbillings\b|\bcalculated billings\b", ("software_saas", "internet_platforms")),
    F("kpi.mau", "Monthly active users", r"\bm?aus?\b|monthly active|\bmaps\b", ("internet_platforms", "software_saas")),
    F("kpi.dau", "Daily active users", r"\bdaus?\b|daily active|\bdaps\b", ("internet_platforms", "software_saas")),
    F("kpi.paid_subscribers", "Paid subscribers", r"(?:paid |paying )?(?:subscribers|memberships|members|subs)\b|paid users|net adds|subscriber net additions", ("internet_platforms", "software_saas", "retail")),  # noqa: E501
    F("kpi.arpu", "ARPU", r"\barpu\b|\barpm\b|\barpa\b|average revenue per (?:user|member|account|subscriber)", ("internet_platforms", "software_saas")),  # noqa: E501
    F("kpi.churn", "Churn", r"\bchurn\b", ("internet_platforms", "software_saas")),
    F("kpi.gmv", "Gross merchandise value", r"\bgmv\b|gross merchandise|gross bookings|\btpv\b|total payment volume", ("internet_platforms", "retail")),  # noqa: E501
    F("kpi.paid_clicks", "Paid clicks / impressions", r"paid clicks|impressions|ad (?:load|price)|cost per click", ("internet_platforms",)),  # noqa: E501
    # retail & consumer
    F("kpi.comparable_sales", "Comparable sales", r"(?<!based )(?<!stock )\bcomps?\b(?! ?ensation)|comparable (?:store )?sales|same[- ]store sales|\bsss\b|like[- ]for[- ]like|\blfl\b|comp(?:arable)? (?:store )?growth", ("retail",)),  # noqa: E501
    F("kpi.store_count", "Store count", r"(?:store|restaurant|unit|location) count|(?:number of |total )?stores\b|(?:net )?new (?:stores|units)|store openings", ("retail",)),  # noqa: E501
    F("kpi.traffic", "Traffic / transactions", r"\btraffic\b|transactions?\b|customer counts?", ("retail",)),
    F("kpi.average_ticket", "Average ticket", r"average (?:ticket|basket|check|order value)|\baov\b", ("retail",)),
    F("kpi.inventory_turnover", "Inventory turnover", r"inventory turn(?:over|s)", ("retail", "semis_accelerated_compute")),  # noqa: E501
    # banks & financials
    F("kpi.net_interest_margin", "Net interest margin", r"net interest margin|\bnim\b", ("banks",)),
    F("fin.net_interest_income", "Net interest income", r"net interest income|\bnii\b", ("banks",)),
    F("fin.loans", "Loans", r"(?:total |gross |net |average )?loans(?: and leases)?\b|loan book|loan growth", ("banks",)),  # noqa: E501
    F("fin.deposits", "Deposits", r"(?:total |average )?deposits\b|deposit growth", ("banks",)),
    F("kpi.cet1_ratio", "CET1 ratio", r"\bcet ?1\b|common equity tier 1|tier 1 capital", ("banks",)),
    F("kpi.net_charge_offs", "Net charge-offs", r"net charge[- ]offs?|\bnco\b|credit losses|provision for credit", ("banks",)),  # noqa: E501
    F("kpi.efficiency_ratio", "Efficiency ratio", r"efficiency ratio", ("banks",)),
    F("kpi.rote", "Return on tangible equity", r"\brote\b|return on (?:average )?tangible (?:common )?equity", ("banks",)),  # noqa: E501
    F("kpi.aum", "Assets under management", r"\baum\b|assets under management|client assets", ("banks",)),
    # a per-share balance-sheet line every broker table prints; a KPI only for banks and REITs
    F("fin.book_value_per_share", "Tangible book value per share", r"(?:tangible )?book value per share|\btbvps?\b|\bbvps\b", ("banks", "reits")),  # noqa: E501
    # real estate
    F("kpi.ffo", "FFO / AFFO", r"\ba?ffo\b|funds from operations", ("reits",)),
    F("kpi.occupancy", "Occupancy", r"occupancy|leased (?:rate|percentage)", ("reits",)),
    F("kpi.same_property_noi", "Same-property NOI", r"same[- ](?:property|store|center) noi|\bss ?noi\b|\bnoi\b|net operating income", ("reits",)),  # noqa: E501
    F("kpi.leasing_spread", "Leasing spreads", r"(?:re)?leasing spreads?|rent spreads?|cash spreads?", ("reits",)),
    # energy
    F("kpi.production", "Production", r"\bproduction\b|\bboe(?:/d|pd)?\b|\bmboe|barrels (?:of oil )?(?:equivalent )?per day|\bmmcf", ("oil_gas_ep", "autos")),  # noqa: E501
    F("kpi.realized_price", "Realized price", r"realized (?:oil |gas |ngl )?prices?", ("oil_gas_ep",)),
    F("kpi.reserves", "Proved reserves", r"(?:proved )?reserves\b|reserve life|reserve replacement", ("oil_gas_ep",)),
    F("kpi.lifting_cost", "Lifting cost", r"lifting cost|lease operating expense|\bloe\b|cash cost per", ("oil_gas_ep",)),
    # autos
    F("kpi.deliveries", "Deliveries", r"deliveries|vehicles? delivered|unit sales|wholesale(?:s| units)|retail units", ("autos",)),  # noqa: E501
    F("kpi.asp", "Average selling price", r"\basp\b|average selling price|average transaction price|\batp\b", (ANY,)),
    # semis & hardware
    F("kpi.data_center_revenue", "Data center revenue", r"data ?cent(?:er|re)(?: revenue| sales)?", ("semis_accelerated_compute",)),  # noqa: E501
    F("kpi.wafer_shipments", "Wafer shipments", r"wafer (?:shipments|starts)|\bwspm\b", ("semis_accelerated_compute",)),
    F("kpi.utilization", "Utilization", r"utili[sz]ation(?: rate)?|\butes\b", ("semis_accelerated_compute",)),
    F("kpi.book_to_bill", "Book-to-bill", r"book[- ]to[- ]bill|\bb2b\b", (ANY,)),
    F("kpi.backlog", "Backlog / orders", r"\bbacklog\b|order(?:s| intake| book)\b|bookings\b", (ANY,)),
    # pharma
    F("kpi.prescriptions", "Prescriptions", r"prescriptions|\btrx\b|\bnrx\b|scripts\b", ("pharma_biotech",)),
    F("kpi.pipeline", "Pipeline", r"pipeline (?:assets|programs|milestones)|phase (?:i|ii|iii|1|2|3) (?:trials|readouts)", ("pharma_biotech",)),  # noqa: E501
    # any company
    F("kpi.headcount", "Headcount", r"headcount|employees|\bfte\b", (ANY,)),
    F("kpi.customers", "Customers", r"(?:total |large |enterprise )?customers(?: count)?|customer count", (ANY,)),
)  # fmt: skip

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

STAGE2_INDUSTRY_NAMES = {
    "semis_accelerated_compute": "Semiconductors",
    "software_saas": "Software & SaaS",
    "internet_platforms": "Internet platforms",
    "retail": "Retail",
    "banks": "Banks",
    "reits": "REITs",
    "oil_gas_ep": "Oil & gas",
    "pharma_biotech": "Pharma & biotech",
    "autos": "Autos",
    "insurance": "Insurance",
    "generic": "General",
}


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
    """The run's industry pack id from the Stage 2 payload (``industry_pack_id`` or the SEC SIC code)."""
    if not business:
        return ""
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
    """Whether a ``kpi.`` / ``fin.`` / ``seg.`` measure applies to a company in ``industry`` (a pack id,
    "" when unknown). ``company_reports``: the company's own call / deck / filing gives it; ``brokers``: how
    many broker reports forecast it."""
    if not metric.startswith(("kpi.", "fin.")):
        return Decision(True, "")  # standard lines and segments always apply
    fam = family_of(metric)
    name = fam.label if fam else metric.split(".", 1)[1].replace("_", " ")
    if company_reports:
        return Decision(True, "the company reports it")
    if fam and (ANY in fam.industries or (industry and industry in fam.industries)):
        return Decision(
            True, f"a {STAGE2_INDUSTRY_NAMES.get(industry, 'standard')} measure" if industry else ""
        )
    if fam:
        # tied to other industries: only the company's own reporting makes it apply. With the industry
        # unknown ("" / generic) a broker's table is not enough either: brokers print the same standard
        # rows (book value per share, ...) for every company they cover
        where = ", ".join(STAGE2_INDUSTRY_NAMES.get(i, i) for i in fam.industries)
        known = industry and industry != "generic"
        return Decision(
            False,
            f"{name} is a {where} measure; "
            + (
                f"the company is in {STAGE2_INDUSTRY_NAMES.get(industry, industry)}"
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
