"""Peer fundamentals from SEC XBRL company facts (free): annual revenue, operating income, D&A, net income,
EPS, cash flow, equity, cash, debt and share count, with growth, margins and ROE. Each peer keeps its
filing reference. Forward estimates come from the terminal export or broker documents, not from here.

Works for any SEC filer with XBRL annual reports:

* US companies (10-K, US GAAP, USD);
* foreign private issuers that file 20-F or 40-F, in US GAAP or IFRS (``ifrs-full``), in whatever
  currency they report. Ratios (growth, margins, ROE) are currency-free; amounts are in the reporting
  currency, which every row states.

Share counts and EPS are put on today's share basis when a filing confirms a split since they were filed
(``erw.ingest.share_splits``, the detection the subject company uses). A change that is seen but not
confirmed leaves them as filed, and ``basis_unclear`` says so: no price multiple is computed on them.

``fundamentals`` returns the latest fiscal year (the row Stage 5's comps table reads) plus ``history``,
one row per fiscal year, and ``coverage``, a plain sentence on what was found.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from erw.ingest import share_splits

ANNUAL = ("10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A")
M = 1e6
MAX_YEARS = 6
TAXONOMIES = ("us-gaap", "ifrs-full")
TAXONOMY_LABEL = {"us-gaap": "US GAAP", "ifrs-full": "IFRS"}

# key -> candidate concepts, in order of preference, US GAAP first then IFRS
FLOWS: dict[str, tuple[str, ...]] = {
    "revenue": (
        "Revenues",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "SalesRevenueNet",
        "RevenuesNetOfInterestExpense",
        "Revenue",
        "RevenueFromContractsWithCustomers",
    ),
    "gross_profit": ("GrossProfit",),
    "operating_income": ("OperatingIncomeLoss", "ProfitLossFromOperatingActivities"),
    "net_income": ("NetIncomeLoss", "ProfitLoss", "ProfitLossAttributableToOwnersOfParent"),
    "da": (
        "DepreciationDepletionAndAmortization",
        "DepreciationAndAmortization",
        "DepreciationAmortizationAndAccretionNet",
        "DepreciationAmortizationAndOther",
        "DepreciationAndAmortisationExpense",
        "DepreciationAmortisationAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss",
    ),
    # used only when no combined D&A tag is reported: the two parts, added together
    "depreciation": ("Depreciation",),
    "amortization": ("AmortizationOfIntangibleAssets",),
    "eps": ("EarningsPerShareDiluted", "DilutedEarningsLossPerShare"),
    "cfo": ("NetCashProvidedByUsedInOperatingActivities", "CashFlowsFromUsedInOperatingActivities"),
    "sbc": ("ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"),
    "capex": (
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",
        "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
        "PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets",
        "PurchaseOfIntangibleAssetsAndPropertyPlantAndEquipment",
    ),
    "diluted_shares": (
        "WeightedAverageNumberOfDilutedSharesOutstanding",
        "AdjustedWeightedAverageShares",
    ),
}
STOCKS: dict[str, tuple[str, ...]] = {
    "equity": (
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        "EquityAttributableToOwnersOfParent",
        "Equity",
    ),
    "cash": (
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        "CashAndCashEquivalents",
    ),
    # total debt as filed; without one, the part due within a year plus the rest; then the note's total
    "debt": ("LongTermDebt", "DebtAndCapitalLeaseObligations", "DebtLongtermAndShorttermCombinedAmount"),
    "long_term_debt": ("LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"),
    "current_debt": (
        "DebtCurrent",
        "LongTermDebtCurrent",
        "LongTermDebtAndCapitalLeaseObligationsCurrent",
        "ShortTermBorrowings",
    ),
    "debt_note": ("DebtInstrumentCarryingAmount", "Borrowings"),
    "assets": ("Assets",),
}
PER_SHARE = {"eps"}
COUNTS = {"diluted_shares"}
# What the coverage sentence calls each group, and the keys that show the group is there
GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("revenue", ("revenue",)),
    ("margins", ("operating_income", "net_income")),
    ("EPS", ("eps",)),
    ("cash flow", ("cfo",)),
    ("balance sheet", ("equity", "cash")),
    ("share count", ("diluted_shares",)),
)


def _days(a: str, b: str) -> int:
    return (date.fromisoformat(b[:10]) - date.fromisoformat(a[:10])).days


def _unit_ok(key: str, unit: str) -> bool:
    if key in COUNTS:
        return unit == "shares"
    if key in PER_SHARE:
        return unit.endswith("/shares")
    return unit.isalpha() and len(unit) == 3  # a currency: USD, EUR, JPY ...


def _annual(
    cf: dict[str, Any], key: str, tags: tuple[str, ...], flow: bool, currency: str = ""
) -> dict[str, tuple[float, dict[str, Any]]]:
    """fiscal year end -> (value, fact) for full-year flows (~1 year) or year-end stocks. The first tag
    that has the year wins; when several filings report it, the latest filed (a restatement) wins.
    ``currency``: keep only this currency (set once revenue has told which one the company reports in)."""
    out: dict[str, tuple[float, dict[str, Any]]] = {}
    facts = cf.get("facts") or {}
    for taxonomy in TAXONOMIES:
        concepts = facts.get(taxonomy) or {}
        for tag in tags:
            found: dict[str, tuple[float, dict[str, Any]]] = {}
            for unit, rows in ((concepts.get(tag) or {}).get("units") or {}).items():
                if not _unit_ok(key, unit):
                    continue
                if currency and key not in COUNTS and unit.split("/")[0] != currency:
                    continue
                for r in rows:
                    if r.get("form") not in ANNUAL or r.get("fp") not in (None, "FY") or r.get("val") is None:
                        continue
                    if flow:
                        s, e = r.get("start"), r.get("end")
                        if not s or not e or not (350 <= _days(s, e) <= 380):
                            continue
                    elif "start" in r:
                        continue
                    end = str(r["end"])
                    old = found.get(end)
                    if old is None or str(r.get("filed") or "") > str(old[1].get("filed") or ""):
                        found[end] = (float(r["val"]), {**r, "_tag": tag, "_unit": unit, "_tax": taxonomy})
            for end, v in found.items():
                out.setdefault(end, v)
    return out


DEBT_TAG = re.compile(
    r"^(?!.*(Securities|Receivable|AvailableForSale|HeldToMaturity)).*(Debt|Borrowings|NotesPayable)"
)


def _debt_dates(cf: dict[str, Any]) -> set[str]:
    """The year ends at which the company files any balance of borrowings, whatever the tag."""
    out: set[str] = set()
    for taxonomy in TAXONOMIES:
        for tag, body in ((cf.get("facts") or {}).get(taxonomy) or {}).items():
            if not DEBT_TAG.match(tag):
                continue
            for unit, rows in (body.get("units") or {}).items():
                if unit.isalpha() and len(unit) == 3:
                    out |= {str(r["end"]) for r in rows if "start" not in r and r.get("val")}
    return out


def _fy(end: str) -> str:
    """Fiscal-year label by the calendar year the year ends in (the convention filings use)."""
    return f"FY{end[:4]}"


def fundamentals(
    cf: dict[str, Any], ticker: str = "", price_splits: list[tuple[str, float]] | None = None
) -> dict[str, Any] | None:
    """The latest fiscal year's figures and ratios, with ``history`` and ``coverage``. None when the
    company facts hold no annual revenue (not a filer of annual financial statements).

    ``price_splits``: (ISO date, new shares per old share) from the price source, a second witness only."""
    rev = _annual(cf, "revenue", FLOWS["revenue"], True)
    if not rev:
        return None
    ends = sorted(rev)
    end = ends[-1]
    fact = rev[end][1]
    currency = str(fact["_unit"]).split("/")[0]
    rev = {e: v for e, v in rev.items() if str(v[1]["_unit"]) == currency}
    ends = sorted(rev)[-MAX_YEARS:]
    flows = {k: _annual(cf, k, t, True, currency) for k, t in FLOWS.items() if k != "revenue"}
    flows["revenue"] = rev
    stocks = {k: _annual(cf, k, t, False, currency) for k, t in STOCKS.items()}
    report = share_splits.detect(cf, price_splits)

    def restated(k: str, v: tuple[float, dict[str, Any]]) -> float:
        by = share_splits.factor_at(report.splits, str(v[1].get("filed") or ""))
        return v[0] * by if k in COUNTS else v[0] / by if k in PER_SHARE else v[0]

    borrowed = _debt_dates(cf)

    def f(k: str, e: str | None, scale: float = M) -> float | None:
        v = flows[k].get(e or "")
        return restated(k, v) / scale if v else None

    def s(k: str, e: str | None) -> float | None:
        v = stocks[k].get(e or "")
        return v[0] / M if v else None

    def year(e: str, prior: str | None) -> dict[str, Any]:
        r, oi, ni, da = f("revenue", e), f("operating_income", e), f("net_income", e), f("da", e)
        if da is None and f("depreciation", e) is not None:
            da = (f("depreciation", e) or 0.0) + (f("amortization", e) or 0.0)
        gp, cfo, capex = f("gross_profit", e), f("cfo", e), f("capex", e)
        r0 = f("revenue", prior) if prior else None
        eq, eq0 = s("equity", e), s("equity", prior) if prior else None
        fcf = cfo - capex if cfo is not None and capex is not None else None
        ebitda = oi + da if oi is not None and da is not None else None  # no D&A tag: not guessed
        cash, debt = s("cash", e), s("debt", e)
        if debt is None and s("long_term_debt", e) is not None:
            debt = (s("long_term_debt", e) or 0.0) + (s("current_debt", e) or 0.0)
        if debt is None:
            debt = s("debt_note", e)
        # a balance sheet with debt on it that none of the tags above total: net debt is not known
        unread = debt is None and any(end == e for end in borrowed)
        sbc = f("sbc", e)
        return {
            "fy": _fy(e),
            "fy_end": e,
            "revenue": r,
            "revenue_growth": (r / r0 - 1) if r and r0 else None,
            "gross_margin": gp / r if gp is not None and r else None,
            "operating_income": oi,
            "operating_margin": oi / r if oi is not None and r else None,
            "ebitda": ebitda,
            "ebitda_margin": ebitda / r if ebitda is not None and r else None,
            "net_income": ni,
            "net_margin": ni / r if ni is not None and r else None,
            "roe": ni / ((eq + eq0) / 2 if eq0 else eq) if ni is not None and eq else None,
            "eps": f("eps", e, 1.0),
            "cfo": cfo,
            "capex": capex,
            "fcf": fcf,
            "fcf_margin": fcf / r if fcf is not None and r else None,
            "sbc": sbc,
            "sbc_margin": sbc / r if sbc is not None and r else None,
            "equity": eq,
            "cash": cash,
            "debt": debt,
            "net_debt": (debt or 0.0) - cash if cash is not None and not unread else None,
            "assets": s("assets", e),
            "diluted_shares": f("diluted_shares", e),
        }

    history = [year(e, ends[i - 1] if i else None) for i, e in enumerate(ends)]
    last = history[-1]
    shares, cover_filed = _shares(cf)
    used = [str(flows[k][end][1].get("filed") or "") for k in ("eps", "diluted_shares") if end in flows[k]]
    basis_note, basis_unclear = _basis(report, price_splits, used, cover_filed)
    form, taxonomy = str(fact.get("form") or ""), str(fact.get("_tax") or "us-gaap")
    have = [name for name, keys in GROUPS if any(last.get(k) is not None for k in keys)]
    missing = [name for name, keys in GROUPS if not any(last.get(k) is not None for k in keys)]
    span = history[0]["fy"] if len(history) == 1 else f"{history[0]['fy']}–{history[-1]['fy']}"
    basis = f"{form}, {TAXONOMY_LABEL.get(taxonomy, taxonomy)}, {currency}"
    coverage = f"{span} ({basis}): {', '.join(have)}" + (
        f". Not reported: {', '.join(missing)}" if missing else ""
    )
    out = {k: v for k, v in last.items() if k != "fy"}
    out.update(
        ticker=ticker.upper(),
        name=str(cf.get("entityName") or ""),
        currency=currency,
        taxonomy=taxonomy,
        form=form,
        years=[h["fy"] for h in history],
        span=span,
        coverage=coverage,
        history=history,
        source=f"SEC XBRL {form} filed {fact.get('filed')} (FY ending {end})",
        accn=fact.get("accn", ""),
        # cover-page shares outstanding (millions), today's basis; None with several share classes
        shares=shares * share_splits.factor_at(report.splits, cover_filed) if shares else None,
    )
    if basis_note:
        out["basis_note"] = basis_note
    if basis_unclear:
        out["basis_unclear"] = basis_unclear
    return out


def _basis(
    report: share_splits.SplitReport,
    price_splits: list[tuple[str, float]] | None,
    used: list[str],
    cover_filed: str,
) -> tuple[str, str]:
    """(what was restated, why the latest year's share figures may not be on today's basis). ``used``: the
    filing dates of the EPS and share count in the row. A change older than all of them is already in them."""
    dates = [d for d in (*used, cover_filed) if d]
    if not dates:
        return "", ""
    oldest = min(dates)
    applied = [s for s in report.splits if s.switch > oldest]
    note = "; ".join(
        f"shares and EPS filed before {s.switch} restated for a {share_splits.describe(s.factor)}"
        for s in applied
    )
    seen = [d for d in report.open if d >= oldest]
    # a split the price source dates after these filings that no filing confirms: the price is on the new
    # basis and the figures are not (the filings may simply not be out yet, or not be in US GAAP)
    seen += [d for d, _ in price_splits or [] if d > oldest and not share_splits.dated(report.splits, d)]
    unclear = (
        f"a stock split may have changed the share basis around {max(seen)}, and no filing confirms how"
        if seen
        else ""
    )
    return note, unclear


def _shares(cf: dict[str, Any]) -> tuple[float | None, str]:
    """(latest shares outstanding in millions, date filed) from the filing cover page, as filed."""
    facts = (cf.get("facts") or {}).get("dei") or {}
    rows = ((facts.get("EntityCommonStockSharesOutstanding") or {}).get("units") or {}).get("shares") or []
    rows = [r for r in rows if r.get("val") and r.get("end")]
    if not rows:
        return None, ""
    r = max(rows, key=lambda x: (x.get("end", ""), x.get("filed", "")))
    return float(r["val"]) / M, str(r.get("filed") or "")


def with_trailing_multiples(
    row: dict[str, Any], price: float | None, price_date: str = "", price_source: str = ""
) -> dict[str, Any]:
    """The peer row with trailing multiples at ``price``: P/E on last fiscal year's diluted EPS, EV/EBITDA
    and EV/Sales on market cap + net debt, P/B on year-end equity. ``priced`` records that a price was
    looked for, so the row is not fetched again when none is available."""
    out = {**row, "priced": bool(price)}
    sh, nd = row.get("shares"), row.get("net_debt")
    if not price:
        return out
    out.update(price=price, price_date=price_date, price_source=price_source)
    eps = row.get("eps")
    if eps and eps > 0:
        out["pe_ttm"] = price / eps
    if not sh:
        return out
    cap = price * sh
    out["market_cap"] = cap
    if row.get("equity") and row["equity"] > 0:
        out["p_b_ttm"] = cap / row["equity"]
    if nd is not None:
        ev = cap + nd
        out["ev"] = ev
        if row.get("ebitda") and row["ebitda"] > 0:
            out["ev_ebitda_ttm"] = ev / row["ebitda"]
        if row.get("revenue"):
            out["ev_sales_ttm"] = ev / row["revenue"]
    return out
