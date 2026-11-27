"""Which model input a company's own statement line feeds (``model_key``), for any company.

Stage 3 shows each company's own lines (``erw.ingest.company_lines``); Stages 4 and 5 read model keys
(``rd``, ``sga``, ``deferred_revenue`` ...). A line tagged with a ``model_key`` feeds that key: Stage 4's
``erw.engine.history.history_table`` adds up the approved lines sharing a key, for the periods where the
company files no line under the standard key itself (its own total always wins).

Tags come from US-GAAP concepts first (standard accounting concepts, the same for every company), then,
for company extension concepts (``adbe:...``), from the filing's own label on that statement. Nothing here
names a company or an industry: a bank gets ``net_interest_income`` because it files that concept.

``NON_GAAP`` lists the keys a non-GAAP bridge usually adds back (stock-based compensation, amortisation
of acquired intangibles, restructuring, impairments, acquisition costs, investment gains and losses); such
lines carry ``non_gaap`` = True so the non-GAAP reconciliation can offer them.
"""

from __future__ import annotations

import re

# us-gaap concept -> model key, by the statement the line sits on
CONCEPTS: dict[str, dict[str, str]] = {
    "income": {
        "ResearchAndDevelopmentExpense": "rd",
        "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost": "rd",
        "ResearchAndDevelopmentExpenseSoftwareExcludingAcquiredInProcessCost": "rd",
        "SellingGeneralAndAdministrativeExpense": "sga",
        "SellingAndMarketingExpense": "sga",
        "SellingExpense": "sga",
        "GeneralAndAdministrativeExpense": "sga",
        "AmortizationOfIntangibleAssets": "amortization_intangibles",
        "AmortizationOfAcquiredIntangibleAssets": "amortization_intangibles",
        "RestructuringCharges": "restructuring",
        "RestructuringSettlementAndImpairmentProvisions": "restructuring",
        "RestructuringCostsAndAssetImpairmentCharges": "restructuring",
        "GoodwillImpairmentLoss": "impairment",
        "AssetImpairmentCharges": "impairment",
        "ImpairmentOfIntangibleAssetsExcludingGoodwill": "impairment",
        "GoodwillAndIntangibleAssetImpairment": "impairment",
        "BusinessCombinationAcquisitionRelatedCosts": "acquisition_costs",
        "GainLossOnInvestments": "investment_gains",
        "EquitySecuritiesFvNiGainLoss": "investment_gains",
        "DebtAndEquitySecuritiesGainLoss": "investment_gains",
        "InvestmentIncomeInterest": "interest_income",
        "InvestmentIncomeInterestAndDividend": "interest_income",
        "InterestAndDividendIncomeOperating": "interest_income",
        "InterestIncomeOperating": "interest_income",
        "InterestExpense": "interest_expense",
        "InterestExpenseNonoperating": "interest_expense",
        "InterestExpenseDebt": "interest_expense",
        "InterestExpenseOperating": "interest_expense",
        "InterestIncomeExpenseNet": "net_interest_income",
        "InterestIncomeExpenseAfterProvisionForLoanLoss": "net_interest_income_after_provision",
        "ProvisionForLoanLeaseAndOtherLosses": "provision_credit_losses",
        "ProvisionForLoanAndLeaseLosses": "provision_credit_losses",
        "ProvisionForCreditLossesNet": "provision_credit_losses",
        "NoninterestIncome": "noninterest_income",
        "NoninterestExpense": "noninterest_expense",
        # banks: what the bank forecast template reads (erw.engine.bank_model)
        "NetIncomeLossAvailableToCommonStockholdersDiluted": "net_income_common",
        "PreferredStockDividendsIncomeStatementImpact": "preferred_dividends",
        "InterestExpenseDeposits": "deposit_interest_expense",
        "InterestAndFeeIncomeLoansAndLeases": "loan_interest_income",
        "InterestAndFeeIncomeLoansAndLeasesHeldInPortfolio": "loan_interest_income",
        "InterestAndFeeIncomeLoansAndLeasesHeldForSale": "loan_interest_income",
    },
    "balance": {
        "ContractWithCustomerLiability": "deferred_revenue",
        "ContractWithCustomerLiabilityCurrent": "deferred_revenue",
        "ContractWithCustomerLiabilityNoncurrent": "deferred_revenue",
        "DeferredRevenue": "deferred_revenue",
        "DeferredRevenueCurrent": "deferred_revenue",
        "DeferredRevenueNoncurrent": "deferred_revenue",
        "OperatingLeaseLiability": "operating_lease_liabilities",
        "OperatingLeaseLiabilityCurrent": "operating_lease_liabilities",
        "OperatingLeaseLiabilityNoncurrent": "operating_lease_liabilities",
        "OperatingLeaseRightOfUseAsset": "operating_lease_assets",
        "LoansAndLeasesReceivableNetReportedAmount": "loans",
        "FinancingReceivableExcludingAccruedInterestAfterAllowanceForCreditLoss": "loans",
        "LoansAndLeasesReceivableNetOfDeferredIncome": "loans",
        "Deposits": "deposits",
        # banks: the deposit mix the spread build reads (domestic + foreign are added up)
        "InterestBearingDepositLiabilities": "interest_bearing_deposits",
        "InterestBearingDepositLiabilitiesDomestic": "interest_bearing_deposits",
        "InterestBearingDepositLiabilitiesForeign": "interest_bearing_deposits",
        "NoninterestBearingDepositLiabilities": "noninterest_bearing_deposits",
        "NoninterestBearingDepositLiabilitiesDomestic": "noninterest_bearing_deposits",
        "NoninterestBearingDepositLiabilitiesForeign": "noninterest_bearing_deposits",
        "AccumulatedOtherComprehensiveIncomeLossNetOfTax": "aoci",
        # banks (erw.engine.bank_model): lines sharing a key are added up (AFS + HTM securities ...)
        "FinancingReceivableAllowanceForCreditLossExcludingAccruedInterest": "loan_allowance",
        "FinancingReceivableAllowanceForCreditLosses": "loan_allowance",
        "LoansAndLeasesReceivableAllowance": "loan_allowance",
        "DebtSecuritiesAvailableForSaleExcludingAccruedInterest": "investment_securities",
        "AvailableForSaleSecuritiesDebtSecurities": "investment_securities",
        "DebtSecuritiesHeldToMaturityExcludingAccruedInterestAfterAllowanceForCreditLoss": (
            "investment_securities"
        ),
        "DebtSecuritiesHeldToMaturityAmortizedCostAfterAllowanceForCreditLoss": "investment_securities",
        "HeldToMaturitySecurities": "investment_securities",
        "FederalFundsSoldAndSecuritiesPurchasedUnderAgreementsToResell": "other_earning_assets",
        "SecuritiesPurchasedUnderAgreementsToResell": "other_earning_assets",
        "SecuritiesBorrowed": "other_earning_assets",
        "TradingSecurities": "other_earning_assets",
        "LoansHeldForSaleFairValueDisclosure": "other_earning_assets",
        "ShortTermBorrowings": "short_term_borrowings",
        "FederalFundsPurchasedAndSecuritiesSoldUnderAgreementsToRepurchase": "short_term_borrowings",
        "SecuritiesSoldUnderAgreementsToRepurchase": "short_term_borrowings",
        "OtherShortTermBorrowings": "short_term_borrowings",
        "CommercialPaper": "short_term_borrowings",
        "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": "long_term_borrowings",
        "AdvancesFromFederalHomeLoanBanks": "long_term_borrowings",
        "OtherBorrowings": "long_term_borrowings",
        "PreferredStockValue": "preferred_stock",
        "PreferredStockIncludingAdditionalPaidInCapitalNetOfDiscount": "preferred_stock",
        "PreferredStockIncludingAdditionalPaidInCapital": "preferred_stock",
    },
    "cash_flow": {
        "ShareBasedCompensation": "sbc",
        "AllocatedShareBasedCompensationExpense": "sbc",
        "DepreciationDepletionAndAmortization": "da",
        "DepreciationAmortizationAndAccretionNet": "da",
        "DepreciationAndAmortization": "da",
        "PaymentsToAcquireBusinessesNetOfCashAcquired": "acquisitions",
        "IncreaseDecreaseInDeferredRevenue": "change_deferred_revenue",
        "IncreaseDecreaseInContractWithCustomerLiability": "change_deferred_revenue",
    },
    "kpi": {
        "RevenueRemainingPerformanceObligation": "rpo",
    },
}

# company extension concepts: the filing's own label on that statement (start of the label)
LABELS: dict[str, list[tuple[re.Pattern[str], str]]] = {
    "income": [
        (re.compile(r"^research(,)? (and|&) development"), "rd"),
        (re.compile(r"^(sales|selling|marketing)( and| &|,) (marketing|general)"), "sga"),
        (re.compile(r"^general (and|&) administrative"), "sga"),
        (
            re.compile(r"^amorti[sz]ation of (acquired |purchased )?(intangible|acquisition)"),
            "amortization_intangibles",
        ),
        (re.compile(r"^restructuring"), "restructuring"),
    ],
    "balance": [
        (re.compile(r"^(deferred revenue|unearned revenue|contract liabilit)"), "deferred_revenue"),
        (re.compile(r"^trading assets"), "other_earning_assets"),
    ],
    "cash_flow": [
        (re.compile(r"^(stock|share|equity)[- ]based compensation"), "sbc"),
    ],
}

NON_GAAP = frozenset(
    {
        "sbc",
        "amortization_intangibles",
        "restructuring",
        "impairment",
        "acquisition_costs",
        "investment_gains",
    }
)


# the keys only the bank template reads: Stage 3 runs filed before they existed carry no model_key for these
# lines, so ``line_model_key`` recovers them from the line id (``co.<statement>.us-gaap.<concept>``)
BANK_KEYS = frozenset(
    {
        "net_income_common",
        "preferred_dividends",
        "loan_allowance",
        "investment_securities",
        "other_earning_assets",
        "short_term_borrowings",
        "long_term_borrowings",
        "preferred_stock",
        "deposit_interest_expense",
        "loan_interest_income",
        "interest_bearing_deposits",
        "noninterest_bearing_deposits",
    }
)
# concepts added for the bank spread build under a general key: recovered the same way
BANK_CONCEPTS = frozenset({"InterestIncomeOperating", "InterestExpenseOperating"})
_BANK_BY_LOWER = {
    (statement, concept.lower()): key
    for statement, by in CONCEPTS.items()
    for concept, key in by.items()
    if key in BANK_KEYS or concept in BANK_CONCEPTS
}


def line_model_key(line_id: str, label: str = "") -> str:
    """A bank-template key for a company line id without a stored model_key ("" when none)."""
    parts = line_id.split(".", 3)
    if len(parts) < 4 or parts[0] != "co":
        return ""
    statement, prefix, name = parts[1], parts[2], parts[3]
    if prefix == "us-gaap":
        return _BANK_BY_LOWER.get((statement, name), "")
    key = model_key(statement, f"{prefix}:{name}", label)
    return key if key in BANK_KEYS else ""


def model_key(statement: str, concept: str, label: str = "") -> str:
    """The model key a line feeds, or "" when it feeds none."""
    prefix, _, name = concept.partition(":")
    if prefix == "us-gaap":  # a standard concept says exactly what it is: no label guessing
        return CONCEPTS.get(statement, {}).get(name, "")
    text = (label or "").strip().lower()
    return next((key for pat, key in LABELS.get(statement, []) if pat.search(text)), "")
