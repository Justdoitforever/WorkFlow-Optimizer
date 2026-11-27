"""Bank Stage 3 facts from a companyfacts fixture, the way the Stage 3 agent files them.

In the app a bank's own lines (net interest income, fees, loans, deposits ...) come from its 10-K
statements (``erw.ingest.company_lines``), which needs the filing. Tests build the same company lines from
companyfacts: one ``co.<statement>.us-gaap.<concept>`` line per bank concept, tagged with its model key
(``erw.ingest.model_tags``), next to the standard lines ``erw.ingest.xbrl.extract`` gives.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from erw.agents.stage3_history import _fact_row
from erw.ingest.model_tags import model_key
from erw.ingest.xbrl import _chosen, calendar, extract, select

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "sec"
BANK_LINES: list[tuple[str, str]] = [
    ("income", "InterestIncomeExpenseNet"),
    ("income", "NoninterestIncome"),
    ("income", "NoninterestExpense"),
    ("income", "ProvisionForLoanLeaseAndOtherLosses"),
    ("income", "NetIncomeLossAvailableToCommonStockholdersDiluted"),
    ("income", "PreferredStockDividendsIncomeStatementImpact"),
    # the spread build: interest income and expense, deposit interest, the deposit mix
    ("income", "InterestIncomeOperating"),
    ("income", "InterestAndDividendIncomeOperating"),
    ("income", "InterestExpenseOperating"),
    ("income", "InterestExpenseDeposits"),
    ("income", "InterestAndFeeIncomeLoansAndLeases"),
    ("income", "InterestAndFeeIncomeLoansAndLeasesHeldInPortfolio"),
    ("income", "InterestAndFeeIncomeLoansAndLeasesHeldForSale"),
    ("balance", "InterestBearingDepositLiabilities"),
    ("balance", "InterestBearingDepositLiabilitiesDomestic"),
    ("balance", "InterestBearingDepositLiabilitiesForeign"),
    ("balance", "NoninterestBearingDepositLiabilities"),
    ("balance", "NoninterestBearingDepositLiabilitiesDomestic"),
    ("balance", "NoninterestBearingDepositLiabilitiesForeign"),
    ("balance", "FinancingReceivableExcludingAccruedInterestAfterAllowanceForCreditLoss"),
    ("balance", "FinancingReceivableAllowanceForCreditLossExcludingAccruedInterest"),
    ("balance", "Deposits"),
    ("balance", "DebtSecuritiesAvailableForSaleExcludingAccruedInterest"),
    ("balance", "AvailableForSaleSecuritiesDebtSecurities"),
    ("balance", "DebtSecuritiesHeldToMaturityExcludingAccruedInterestAfterAllowanceForCreditLoss"),
    ("balance", "FederalFundsSoldAndSecuritiesPurchasedUnderAgreementsToResell"),
    ("balance", "ShortTermBorrowings"),
    ("balance", "FederalFundsPurchasedAndSecuritiesSoldUnderAgreementsToRepurchase"),
    ("balance", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"),
    ("balance", "PreferredStockIncludingAdditionalPaidInCapitalNetOfDiscount"),
    ("balance", "PreferredStockValue"),
]


def companyfacts(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / f"companyfacts_{name}.json").read_text(encoding="utf-8"))
    return data


def bank_facts(cf: dict[str, Any], years: int = 5) -> list[dict[str, Any]]:
    facts = [_fact_row(f) for f in extract(cf, years=years, quarters=4)]
    gaap = cf.get("facts", {}).get("us-gaap", {})
    fy_ends, q_ends = calendar(cf, years, 4)
    for statement, concept in BANK_LINES:
        rows = gaap.get(concept, {}).get("units", {}).get("USD", [])
        if not rows:
            continue
        line_id = f"co.{statement}.us-gaap.{concept.lower()}"
        kind = "flow" if statement == "income" else "stock"
        got = select(
            _chosen([(concept, rows)], line_id, concept, kind, "USD", cf.get("cik")), kind, fy_ends, q_ends
        )
        for f in got:
            facts.append(
                {
                    **_fact_row(f),
                    "statement": statement,
                    "line_label": concept,
                    "model_key": model_key(statement, f"us-gaap:{concept}"),
                }
            )
    return facts
