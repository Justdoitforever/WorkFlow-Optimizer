"""Reported line items from SEC XBRL company facts, each with the filing it came from.

Companies switch concepts over time (e.g. ``RevenueFromContractWithCustomerExcludingAssessedTax`` ->
``Revenues``), so each line item lists candidate us-gaap concepts in order of preference; for every
period the first candidate with a value wins and the concept used is kept as evidence. When several
filings report the same period (a later 10-K repeats it as a comparative, or restates it) the most
recently filed value is used and the restatement is noted.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from erw.ingest.sec import filing_url

LEASED_DEBT = "LongTermDebtAndCapitalLeaseObligations"  # long-term debt with finance leases in the line

# (key, label, candidate concepts, kind, unit)  kind: "flow" = period amount, "stock" = balance at date
LINE_ITEMS: list[tuple[str, str, list[str], str, str]] = [
    (
        "revenue",
        "Revenue",
        [
            "Revenues",
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            # ASC 606 lets a company present revenue including the sales / excise taxes it collects; filers
            # that do (freight carriers, some retailers and service firms) tag only this concept
            "RevenueFromContractWithCustomerIncludingAssessedTax",
            "SalesRevenueNet",
        ],
        "flow",
        "USD",
    ),
    ("gross_profit", "Gross profit", ["GrossProfit"], "flow", "USD"),
    ("operating_income", "Operating income", ["OperatingIncomeLoss"], "flow", "USD"),
    ("net_income", "Net income", ["NetIncomeLoss", "ProfitLoss"], "flow", "USD"),
    ("eps_diluted", "Diluted EPS", ["EarningsPerShareDiluted"], "flow", "USD/shares"),
    ("cfo", "Cash from operations", ["NetCashProvidedByUsedInOperatingActivities"], "flow", "USD"),
    (
        "capex",
        "Capital expenditure",
        ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
        "flow",
        "USD",
    ),
    (
        "pretax_income",
        "Pre-tax income",
        [
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
        ],
        "flow",
        "USD",
    ),
    ("income_tax", "Income tax expense", ["IncomeTaxExpenseBenefit"], "flow", "USD"),
    (
        "da",
        "Depreciation and amortization",
        [
            "DepreciationDepletionAndAmortization",
            "DepreciationAndAmortization",
            "DepreciationAmortizationAndAccretionNet",
        ],
        "flow",
        "USD",
    ),
    ("buybacks", "Share repurchases", ["PaymentsForRepurchaseOfCommonStock"], "flow", "USD"),
    ("dividends", "Dividends paid", ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock"], "flow", "USD"),
    ("total_assets", "Total assets", ["Assets"], "stock", "USD"),
    ("total_liabilities", "Total liabilities", ["Liabilities"], "stock", "USD"),
    (
        "equity",
        "Shareholders' equity",
        ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
        "stock",
        "USD",
    ),
    (
        "cash",
        "Cash and equivalents",
        [
            "CashAndCashEquivalentsAtCarryingValue",
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        ],
        "stock",
        "USD",
    ),
    # total debt as filed only; without it, it is the current plus the long-term part (erw.engine.history,
    # erw.engine.statements): the long-term part alone would leave out what falls due within the year
    ("debt", "Total debt", ["LongTermDebt"], "stock", "USD"),
    ("inventory", "Inventory", ["InventoryNet"], "stock", "USD"),
    (
        "receivables",
        "Accounts receivable",
        ["AccountsReceivableNetCurrent", "ReceivablesNetCurrent"],
        "stock",
        "USD",
    ),
    (
        "payables",
        "Accounts payable",
        ["AccountsPayableCurrent", "AccountsPayableTradeCurrent"],
        "stock",
        "USD",
    ),
    (
        "diluted_shares",
        "Diluted shares (weighted)",
        ["WeightedAverageNumberOfDilutedSharesOutstanding"],
        "flow",
        "shares",
    ),
    # Fuller three statements for the Stage 3 statement tabs (erw.engine.statements)
    (
        "cogs",
        "Cost of revenue",
        ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"],
        "flow",
        "USD",
    ),
    ("rd", "Research and development", ["ResearchAndDevelopmentExpense"], "flow", "USD"),
    ("sga", "Selling, general and administrative", ["SellingGeneralAndAdministrativeExpense"], "flow", "USD"),
    ("total_opex", "Total operating expenses", ["OperatingExpenses"], "flow", "USD"),
    (
        "interest_expense",
        "Interest expense",
        ["InterestExpense", "InterestExpenseNonoperating"],
        "flow",
        "USD",
    ),
    (
        "other_income",
        "Other income / (expense), net",
        ["NonoperatingIncomeExpense", "OtherNonoperatingIncomeExpense"],
        "flow",
        "USD",
    ),
    (
        "sbc",
        "Stock-based compensation",
        ["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"],
        "flow",
        "USD",
    ),
    ("cfi", "Cash from investing", ["NetCashProvidedByUsedInInvestingActivities"], "flow", "USD"),
    ("cff", "Cash from financing", ["NetCashProvidedByUsedInFinancingActivities"], "flow", "USD"),
    (
        "securities",
        "Marketable securities",
        [
            "MarketableSecuritiesCurrent",
            "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
            "DebtSecuritiesCurrent",
            "ShortTermInvestments",
        ],
        "stock",
        "USD",
    ),
    ("current_assets", "Total current assets", ["AssetsCurrent"], "stock", "USD"),
    (
        "ppe",
        "Property, plant and equipment, net",
        [
            "PropertyPlantAndEquipmentNet",
            # with finance-lease assets in the line, as many balance sheets print it since ASC 842
            "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization",
        ],
        "stock",
        "USD",
    ),
    ("goodwill", "Goodwill", ["Goodwill"], "stock", "USD"),
    (
        "intangibles",
        "Intangible assets, net",
        ["IntangibleAssetsNetExcludingGoodwill", "FiniteLivedIntangibleAssetsNet"],
        "stock",
        "USD",
    ),
    ("current_liabilities", "Total current liabilities", ["LiabilitiesCurrent"], "stock", "USD"),
    (
        "current_debt",
        "Current portion of debt",
        # everything due within a year (commercial paper included) before the maturing long-term part alone
        [
            "DebtCurrent",
            "LongTermDebtCurrent",
            "LongTermDebtAndCapitalLeaseObligationsCurrent",
            "ShortTermBorrowings",
        ],
        "stock",
        "USD",
    ),
    (
        "long_term_debt",
        "Long-term debt",
        ["LongTermDebtNoncurrent", LEASED_DEBT],
        "stock",
        "USD",
    ),
]


@dataclass(frozen=True)
class ReportedFact:
    key: str
    label: str
    period: str  # "FY 2025-01-27..2026-01-25" | "3M 2026-04-27..2026-07-26" | "6M ..." | "at 2026-07-26"
    period_type: str  # FY | Q | YTD | I
    end: str
    value: float
    unit: str
    concept: str
    form: str
    accession: str
    filed: str
    url: str
    restated_from: float | None = None  # earlier filed value for the same period, if different


def _days(start: str, end: str) -> int:
    return (date.fromisoformat(end) - date.fromisoformat(start)).days


def _period(row: dict[str, Any], kind: str) -> tuple[str, str] | None:
    if kind == "stock":
        return ("I", f"at {row['end']}") if "start" not in row else None
    if "start" not in row:
        return None
    d = _days(row["start"], row["end"])
    if 350 <= d <= 380:
        return "FY", f"FY {row['start']}..{row['end']}"
    if 80 <= d <= 115:  # 12-16 week quarters (some retailers report a 16-week quarter)
        return "Q", f"3M {row['start']}..{row['end']}"
    if 160 <= d <= 200:
        return "YTD", f"6M {row['start']}..{row['end']}"
    if 240 <= d <= 290:
        return "YTD", f"9M {row['start']}..{row['end']}"
    return None


STALE_DAYS = 350  # a whole fiscal year behind the latest annual report
UNSPLIT_FUNDING = "ShortTermBorrowings"


def line_concepts(key: str, concepts: list[str], gaap: dict[str, Any]) -> list[str]:
    """The concepts that stand for a standard line at this company. Short-term borrowings are the current
    part of debt only on a balance sheet split into current and noncurrent. A bank's is not: they are part
    of its funding, and read as current debt they would pass for the whole of its debt."""
    if key == "current_debt" and not gaap.get("LiabilitiesCurrent"):
        return [c for c in concepts if c != UNSPLIT_FUNDING]
    return concepts


FILING_FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A", "20-F", "40-F")
QUARTERLY_FORMS = ("10-Q", "10-Q/A")


def _quarter_ends(gaap: dict[str, Any], quarters: int, all_: bool = False) -> list[str]:
    """The company's latest ``quarters`` quarter ends, from every flow line item filed in a 10-Q.

    Taken across all line items rather than from revenue alone: a company can keep tagging one revenue
    concept for the fiscal year but stop using it in 10-Qs (JPMorgan's ``Revenues`` has no quarter after
    2014), which would otherwise give quarter columns ten years old."""
    ends: set[str] = set()
    for _key, _label, concepts, kind, unit in LINE_ITEMS:
        if kind != "flow":
            continue
        for concept in concepts:
            for row in gaap.get(concept, {}).get("units", {}).get(unit, []):
                if row.get("form") in QUARTERLY_FORMS and (_period(row, kind) or ("",))[0] == "Q":
                    ends.add(row["end"])
    if all_:
        return sorted(ends)
    return sorted(ends)[-quarters:] if quarters > 0 else []


def _chosen(
    candidates: list[tuple[str, list[dict[str, Any]]]], key: str, label: str, kind: str, unit: str, cik: Any
) -> list[ReportedFact]:
    """One fact per period from companyfacts-shaped rows of candidate concepts (first concept with a value
    wins; the latest filing wins, the first filed value is kept when it was revised), oldest first."""
    chosen: dict[tuple[str, str], ReportedFact] = {}
    for concept, rows in candidates:
        by_period: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in rows:
            if row.get("form") not in FILING_FORMS:
                continue
            p = _period(row, kind)
            if p:
                by_period.setdefault((p[0], row["end"]), []).append(row)
        for pkey, versions in by_period.items():
            if pkey in chosen:
                continue  # an earlier candidate concept already covers this period
            versions.sort(key=lambda r: r["filed"])
            latest, first = versions[-1], versions[0]
            ptype, plabel = _period(latest, kind) or ("", "")
            chosen[pkey] = ReportedFact(
                key=key,
                label=label,
                period=plabel,
                period_type=ptype,
                end=latest["end"],
                value=float(latest["val"]),
                unit=unit,
                concept=concept if ":" in concept else f"us-gaap:{concept}",
                form=latest["form"],
                accession=latest["accn"],
                filed=latest["filed"],
                url=filing_url(cik, latest["accn"]),
                restated_from=float(first["val"]) if first["val"] != latest["val"] else None,
            )
    return sorted(chosen.values(), key=lambda f: f.end)


def calendar(companyfacts: dict[str, Any], years: int = 4, quarters: int = 4) -> tuple[list[str], list[str]]:
    """The company's latest ``years`` fiscal year ends (from the first flow line item that is still filed,
    normally revenue) and latest ``quarters`` quarter ends (from 10-Q facts of all flow items).

    A line item whose last fiscal year is more than a year behind the latest annual report is one the company
    stopped tagging: many banks file no revenue total, only net interest income and noninterest income, and
    their old revenue tags would give fiscal years that are years out of date."""
    cik = companyfacts.get("cik", 0)
    gaap = companyfacts.get("facts", {}).get("us-gaap", {})
    ends: list[list[str]] = []
    latest = ""
    for key, label, concepts, kind, unit in LINE_ITEMS:
        if kind != "flow":
            continue
        cands = [(c, gaap.get(c, {}).get("units", {}).get(unit, [])) for c in concepts]
        years_of = [f for f in _chosen(cands, key, label, kind, unit, cik) if f.period_type == "FY"]
        ends.append([f.end for f in years_of])
        # twelve months ending on a quarter (some 10-Qs give them) are not a fiscal year
        # (read from every filing of the figure: a year refiled in a later 10-Q was still an annual report's)
        annual = {
            str(r.get("end"))
            for _, rows in cands
            for r in rows
            if str(r.get("form", "")).startswith("10-K") and (_period(r, kind) or ("", ""))[0] == "FY"
        }
        latest = max([latest, *[f.end for f in years_of if f.end in annual]])
    for fy in ends:
        fy = [e for e in fy if not latest or e <= latest]
        if fy and (not latest or _days(fy[-1], latest) < STALE_DAYS):
            return fy[-years:], _whole_years(
                _quarter_ends(gaap, quarters), _quarter_ends(gaap, 0, all_=True), fy
            )
    return [], _quarter_ends(gaap, quarters)


def _whole_years(shown: list[str], every: list[str], fy_ends: list[str]) -> list[str]:
    """``shown`` plus the earlier quarters of the oldest fiscal year it starts in, so that year's fourth
    quarter can be derived (FY - Q1 - Q2 - Q3) instead of the quarterly view skipping it."""
    if not shown:
        return shown
    before = [e for e in fy_ends if e < shown[0]]
    start = before[-1] if before else ""
    if not start:
        return shown
    return sorted({e for e in every if start < e < shown[0]} | set(shown))


def select(
    facts: list[ReportedFact], kind: str, fy_ends: list[str], quarter_ends: list[str]
) -> list[ReportedFact]:
    """The periods shown: each fiscal year end in ``fy_ends`` and quarter in ``quarter_ends`` (flows; a
    10-Q cash flow is year to date, so the latest quarter falls back to its 6M / 9M figure), and the
    balance at every fiscal year end and quarter end (stocks)."""
    if kind == "stock":
        ends = (set(fy_ends) or {f.end for f in facts}) | set(quarter_ends)
        return [f for f in facts if f.end in ends]
    # only the company's fiscal years: a concept it stopped tagging must not show stale years
    fy = [f for f in facts if f.period_type == "FY" and f.end in fy_ends]
    q = [f for f in facts if f.period_type == "Q" and f.end in quarter_ends]
    latest_q = quarter_ends[-1] if quarter_ends else ""
    if latest_q and not any(f.end == latest_q for f in q):
        ytd = [f for f in facts if f.period_type == "YTD" and f.end == latest_q]
        q += ytd[-1:]
    return fy + q


def extract(companyfacts: dict[str, Any], years: int = 4, quarters: int = 4) -> list[ReportedFact]:
    """Latest ``years`` fiscal years and ``quarters`` quarters (flows), and the balance sheet at each of
    those fiscal year ends and quarter ends (stocks)."""
    cik = companyfacts.get("cik", 0)
    gaap = companyfacts.get("facts", {}).get("us-gaap", {})
    fy_ends, quarter_ends = calendar(companyfacts, years, quarters)
    out: list[ReportedFact] = []
    for key, label, concepts, kind, unit in LINE_ITEMS:
        names = line_concepts(key, concepts, gaap)
        cands = [(c, gaap.get(c, {}).get("units", {}).get(unit, [])) for c in names]
        found = _chosen(cands, key, label, kind, unit, cik)
        if key == "diluted_shares":
            found = _with_undiluted(found, gaap, cik)
        out.extend(select(found, kind, fy_ends, quarter_ends))
    return out


# EPS is filed to the cent. Below ten cents that rounding alone is over 5% of it, so it proves no share count.
EPS_ROUNDING, EPS_PROOF = 0.005, 0.05


def _eps_agrees(income: float, shares: float, eps: float) -> bool:
    """Whether ``income`` over ``shares`` gives the filed ``eps``: within a cent or 1%, whichever is more, and
    never more than 5% of it. An EPS too small to tell counts as not agreeing."""
    size = abs(eps)
    if shares <= 0 or EPS_ROUNDING > EPS_PROOF * size:
        return False
    return abs(income / shares - eps) <= min(max(0.01, 0.01 * size), EPS_PROOF * size)


def _with_undiluted(found: list[ReportedFact], gaap: dict[str, Any], cik: Any) -> list[ReportedFact]:
    """``found`` (diluted share counts) plus the basic count for periods where the company has nothing
    dilutive: it files a diluted EPS but no diluted count, and its net income over the basic count gives
    that diluted EPS. All three are read from the filing that gives the count: figures of two filings can be
    on two share bases (a split) or one of them restated. A period where they do not agree, or that the
    filing does not give in full, stays without a count."""

    def rows(concept: str, unit: str) -> list[dict[str, Any]]:
        return list(gaap.get(concept, {}).get("units", {}).get(unit, []))

    def filed_with(count: ReportedFact, concepts: list[str], unit: str) -> float | None:
        for concept in concepts:
            for r in rows(concept, unit):
                same = r.get("accn") == count.accession and r.get("end") == count.end
                if same and (_period(r, "flow") or ("", ""))[1] == count.period:
                    return float(r["val"])
        return None

    have = {f.period for f in found}
    basic = "WeightedAverageNumberOfSharesOutstandingBasic"
    extra = []
    for f in _chosen(
        [(basic, rows(basic, "shares"))], "diluted_shares", "Diluted shares (weighted)", "flow", "shares", cik
    ):
        if f.period in have:
            continue
        eps = filed_with(f, ["EarningsPerShareDiluted"], "USD/shares")
        income = filed_with(f, ["NetIncomeLossAvailableToCommonStockholdersDiluted", "NetIncomeLoss"], "USD")
        if eps is not None and income is not None and _eps_agrees(income, f.value, eps):
            extra.append(f)
    return sorted([*found, *extra], key=lambda f: f.end) if extra else found


# Balance-sheet items between liabilities and the parent's equity: non-controlling interests (in equity, and
# redeemable ones in temporary equity) and the parent's redeemable (temporary) equity.
BETWEEN_LIABILITIES_AND_EQUITY = (
    "MinorityInterest",
    "RedeemableNoncontrollingInterestEquityCarryingAmount",
    "TemporaryEquityCarryingAmountAttributableToParent",
)


def _balances(companyfacts: dict[str, Any] | None, concept: str) -> dict[str, float]:
    """Balance date -> the concept's value as last filed."""
    gaap = (companyfacts or {}).get("facts", {}).get("us-gaap", {})
    latest: dict[str, tuple[str, float]] = {}
    for row in gaap.get(concept, {}).get("units", {}).get("USD", []):
        end, filed, val = row.get("end"), str(row.get("filed") or ""), row.get("val")
        if end and isinstance(val, (int, float)) and (end not in latest or filed >= latest[end][0]):
            latest[end] = (filed, float(val))
    return {end: val for end, (_, val) in latest.items()}


def between_liabilities_and_equity(companyfacts: dict[str, Any] | None) -> dict[str, float]:
    """Balance date -> non-controlling interests plus temporary equity, as last filed (absent: none)."""
    out: dict[str, float] = {}
    for concept in BETWEEN_LIABILITIES_AND_EQUITY:
        for end, val in _balances(companyfacts, concept).items():
            out[end] = out.get(end, 0.0) + val
    return out


def balance_check(
    facts: list[ReportedFact], tolerance: float = 0.005, companyfacts: dict[str, Any] | None = None
) -> list[tuple[str, bool, str]]:
    """Assets = liabilities + equity at each balance date that has all three. ``equity`` is the parent's
    equity, so non-controlling interests and temporary equity (from ``companyfacts``) are added back.

    Many companies print no "total liabilities" line. The check then uses what they do file: current plus
    noncurrent liabilities, and, when there is no noncurrent subtotal either, their own "total liabilities
    and equity" line, which must equal total assets. The text says which was used. A date with none of
    these is not checked."""
    by_end: dict[str, dict[str, float]] = {}
    for f in facts:
        if f.key in ("total_assets", "total_liabilities", "equity"):
            by_end.setdefault(f.end, {})[f.key] = f.value
    between = between_liabilities_and_equity(companyfacts)
    current = _balances(companyfacts, "LiabilitiesCurrent")
    noncurrent = _balances(companyfacts, "LiabilitiesNoncurrent")
    whole = _balances(companyfacts, "LiabilitiesAndStockholdersEquity")
    out = []
    for end, v in sorted(by_end.items()):
        if "total_assets" not in v or "equity" not in v:
            continue
        assets, how = v["total_assets"], "liabilities"
        limit = tolerance * max(abs(assets), 1.0)
        if "total_liabilities" in v:
            liabilities = v["total_liabilities"]
        elif end in current and end in noncurrent:
            liabilities, how = current[end] + noncurrent[end], "current and noncurrent liabilities"
        elif end in whole:
            diff = assets - whole[end]
            said = "total liabilities and equity as filed (no total liabilities line)"
            out.append((end, abs(diff) <= limit, f"assets {assets:,.0f} - {said} = {diff:,.0f}"))
            continue
        else:
            continue
        mid = between.get(end, 0.0)
        diff = assets - liabilities - v["equity"] - mid
        extra = f" - non-controlling interests and temporary equity {mid:,.0f}" if mid else ""
        out.append((end, abs(diff) <= limit, f"assets {assets:,.0f} - {how} - equity{extra} = {diff:,.0f}"))
    return out
