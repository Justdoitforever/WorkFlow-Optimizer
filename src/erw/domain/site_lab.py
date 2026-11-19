"""Site Lab vocabularies, MVP targets (blueprint 3.6) and static content: the buy-side vs
sell-side explainer (blueprint 1.4) and the starter methodology notes and backlog.

Content labels follow the blueprint: [V] verified with a source, [R] recommendation,
[I] inference or judgment.
"""

from __future__ import annotations

from typing import Any

from erw.domain.models import ReasonCode, StageId

STAGE_NAMES: dict[int, str] = {
    StageId.BRIEF: "Define the question",
    StageId.BUSINESS: "Business and industry",
    StageId.HISTORY: "Historical results",
    StageId.FORECAST: "Forecast",
    StageId.VALUATION: "Valuation",
    StageId.VIEW: "View and report",
}

# feedback_log.decision values. Every decision is a reviewed proposal (the denominator);
# anything other than "accepted" is an override (the numerator).
ACCEPTED_DECISION = "accepted"
OVERRIDE_DECISIONS: frozenset[str] = frozenset({"edited", "rejected", "sent_back"})

REASON_LABELS: dict[str, str] = {
    ReasonCode.WRONG_NUMBER: "Wrong number",
    ReasonCode.MISSING_SOURCE: "Missing or bad source",
    ReasonCode.BAD_JUDGMENT: "Bad judgment",
    ReasonCode.OFF_SCOPE: "Off scope",
    ReasonCode.OTHER: "Other",
}

BACKLOG_KINDS: tuple[str, ...] = ("idea", "bug", "request")
BACKLOG_STATUSES: tuple[str, ...] = ("open", "in_progress", "done", "wont_do")
BACKLOG_PRIORITIES: tuple[str, ...] = ("P1", "P2", "P3")

# Agent evaluation metrics and their MVP targets (blueprint section 3.6).
# direction: "min" means the value should be at least the target,
# "max" means it should be at most the target.
EVAL_METRICS: dict[str, dict[str, Any]] = {
    "extraction_accuracy_xbrl": {
        "label": "Extraction accuracy (XBRL)",
        "definition": "Share of extracted values equal to gold (value, unit, period, sign)",
        "target": 0.98,
        "direction": "min",
        "unit": "pct",
    },
    "extraction_accuracy_text": {
        "label": "Extraction accuracy (text tables)",
        "definition": "Share of extracted values equal to gold (value, unit, period, sign)",
        "target": 0.90,
        "direction": "min",
        "unit": "pct",
    },
    "citation_precision": {
        "label": "Citation precision",
        "definition": "Share of cited sources that actually support the claim",
        "target": 0.95,
        "direction": "min",
        "unit": "pct",
    },
    "citation_recall": {
        "label": "Citation recall",
        "definition": "Share of claims that carry a citation",
        "target": 1.00,
        "direction": "min",
        "unit": "pct",
    },
    "flag_recall": {
        "label": "Flag recall",
        "definition": "Share of gold footnote issues the agent flagged",
        "target": 0.80,
        "direction": "min",
        "unit": "pct",
    },
    "unsupported_claim_rate": {
        "label": "Unsupported-claim rate",
        "definition": "Sentences failing verification / sentences drafted",
        "target": 0.05,
        "direction": "max",
        "unit": "pct",
    },
    "cost_per_run_usd": {
        "label": "Cost per full run",
        "definition": "Dollars per full new research run",
        "target": 2.0,
        "direction": "max",
        "unit": "usd",
    },
    "latency_per_run_min": {
        "label": "Latency per full run",
        "definition": "Minutes per full new research run",
        "target": 15.0,
        "direction": "max",
        "unit": "min",
    },
}

# Override rate above this for an agent is a flag to investigate.
OVERRIDE_ALERT_THRESHOLD = 0.30


# ------------------------------------------------- buy-side vs sell-side
EXPLAINER_INTRO = (
    "Both sides use the same analysis (business, history, forecast, valuation) "
    "but answer different questions for different audiences [I]. This site runs "
    "one workflow for both. The framing you pick in the Stage 1 Research Brief "
    "changes the Stage 6 template and the decision criteria, not the model."
)

# (dimension, sell-side, buy-side)
EXPLAINER_TABLE: list[tuple[str, str, str]] = [
    (
        "Who pays",
        "Broker-dealer; research supports its clients and the firm's franchise",
        "Asset manager; research supports its own portfolio",
    ),
    ("Audience", "External clients, published widely", "Internal: portfolio manager, investment committee"),
    (
        "Core question",
        "Where will this stock trade in 12 months, and why?",
        "Should we own it, how much, and what would make us sell?",
    ),
    (
        "Core output",
        "Published report with rating and 12-month price target",
        "Investment memo with fair value range, conviction and position size",
    ),
    (
        "Coverage",
        "Deep and continuous on a fixed list, often 15 to 25 stocks",
        "Broader and opportunistic; names are dropped quickly",
    ),
    (
        "Time horizon",
        "Usually a 12-month price target, updated every quarter",
        "Matches the fund's holding period; may be years",
    ),
    (
        "Edge sought",
        "Industry depth, management access, model detail",
        "Variant view versus consensus, and portfolio fit",
    ),
    ("Success measure", "Accuracy, client votes, influence", "Portfolio returns, risk-adjusted"),
    (
        "Regulation (US)",
        "FINRA Rule 2241 disclosures and Reg AC certification apply to member firms [V]",
        "Investment Advisers Act and firm compliance; no Reg AC certification for internal memos [I]",
    ),
]

# Which stages differ, and how the site supports each side.
EXPLAINER_STAGES: list[tuple[str, str, str]] = [
    (
        "1. Define the question",
        "Initiation, earnings update or rating change on a covered name",
        "New idea, or add / trim / hold / exit on a current position",
    ),
    (
        "2. Business and industry",
        "Same work; sell-side often publishes the industry primer",
        "Same work; focus on what the market is missing",
    ),
    ("3. Historical results", "Same work", "Same work"),
    (
        "4. Forecast",
        "Full published estimates, compared with consensus",
        "Focus on the few drivers that make the variant view",
    ),
    (
        "5. Valuation",
        "Price target with a stated method and basis",
        "Fair value range with scenarios and probability weights",
    ),
    (
        "6. View and report",
        "Report: rating definitions, price target basis, risks, disclosure block",
        "Memo: variant view, pre-mortem, conviction, position sizing",
    ),
]

EXPLAINER_SOURCES: list[tuple[str, str]] = [
    (
        "FINRA Rule 2241 (Research Analysts and Research Reports)",
        "https://www.finra.org/rules-guidance/rulebooks/finra-rules/2241",
    ),
    (
        "SEC Regulation Analyst Certification (Reg AC), final rule",
        "https://www.sec.gov/rules/final/33-8193.htm",
    ),
    (
        "CFA Institute Code of Ethics and Standards of Professional Conduct",
        "https://www.cfainstitute.org/standards/professionals/code-ethics-standards",
    ),
]

PERSONAL_USE_NOTE = (
    "Version 1 is for your own research and learning. Reports made here are not "
    "regulated research. If you start sharing them with others, review the "
    "regulatory notes in the blueprint first (not legal advice)."
)

# ------------------------------------------------- starter methodology notes
SEED_METHODOLOGY: list[dict[str, str]] = [
    {
        "slug": "wacc",
        "title": "WACC build",
        "body": (
            "WACC = E/(D+E) x Re + D/(D+E) x Rd x (1 - t).\n\n"
            "- Cost of equity (Re) = risk-free rate + beta x equity risk premium.\n"
            "- Risk-free rate: 10-year US Treasury yield as of the valuation date (source and date stored).\n"
            "- Beta: regression beta against a broad index, or the peer median unlevered then relevered "
            "at the target capital structure. The method used is recorded.\n"
            "- Equity risk premium: an analyst input with its source (for example Damodaran's implied ERP).\n"
            "- Cost of debt (Rd): yield on the company's debt, or interest expense / average debt "
            "as a fallback.\n"
            "- Tax rate (t): marginal rate for the shield, not the effective rate.\n"
            "- Weights: market value of equity; debt at book unless market value is available. "
            "Leases are included in debt if they are included in EBITDA and free cash flow.\n\n"
            "Every input shows its source and as-of date. All arithmetic runs in code."
        ),
    },
    {
        "slug": "derived-q4",
        "title": "Derived Q4",
        "body": (
            "US companies do not file a 10-Q for the fourth quarter, so Q4 = full year (10-K) "
            "minus the first nine months (Q3 10-Q year-to-date).\n\n"
            "- Valid for flow items (revenue, expenses, cash flow). Balance-sheet items are point-in-time "
            "and come straight from the 10-K.\n"
            "- Per-share figures are recomputed from derived net income and Q4 share count, "
            "never subtracted.\n"
            "- If the 10-K restates earlier quarters, the derived Q4 uses the restated nine months "
            "and is flagged."
        ),
    },
    {
        "slug": "calendarization",
        "title": "Fiscal-year calendarization",
        "body": (
            "To compare peers with different fiscal year ends, convert each to a calendar year.\n\n"
            "Calendar-year value = (months of FY(n) inside the calendar year / 12) x FY(n) "
            "+ (remaining months / 12) x FY(n+1).\n\n"
            "Where quarterly data exists, the site sums the four quarters inside the calendar year "
            "instead, which is more accurate for seasonal businesses."
        ),
    },
    {
        "slug": "roic",
        "title": "ROIC and DuPont",
        "body": (
            "ROIC = NOPAT / average invested capital.\n"
            "- NOPAT = EBIT x (1 - operating tax rate), with non-recurring items removed and noted.\n"
            "- Invested capital = net working capital + net PP&E + operating leases + goodwill and "
            "acquired intangibles (shown with and without goodwill).\n\n"
            "DuPont ROE = net margin x asset turnover x equity multiplier "
            "(net income / revenue x revenue / average assets x average assets / average equity)."
        ),
    },
    {
        "slug": "override-rate",
        "title": "Analyst override rate",
        "body": (
            "Override rate = (edited + rejected + sent back) / all decided proposals, by agent, stage "
            "and month. Every review-gate decision is written to the feedback log automatically, "
            "including accepted proposals, which form the denominator.\n\n"
            "An agent above 30% is flagged for investigation. Tag each override with a reason code "
            "(wrong number, missing source, bad judgment, off scope) so the fix can be targeted."
        ),
    },
    {
        "slug": "stale-propagation",
        "title": "Stale propagation",
        "body": (
            "When an approved stage output is edited, every downstream stage whose inputs include it "
            "is marked STALE. Nothing is recomputed silently: the analyst re-reviews each stale stage "
            "and approves it again."
        ),
    },
]

# ------------------------------------------------- starter backlog
SEED_BACKLOG: list[dict[str, str]] = [
    {
        "title": "Build the gold test set (5 companies x 8 quarters)",
        "kind": "request",
        "priority": "P1",
        "notes": "Blueprint 3.6: needed before any agent metric means anything.",
    },
    {"title": "Add an eval runner that writes results to Site Lab", "kind": "request", "priority": "P1"},
    {"title": "Show override rate trend chart per agent", "kind": "idea", "priority": "P2"},
    {
        "title": "Prompt the analyst for a reason code right at the review gate",
        "kind": "idea",
        "priority": "P2",
        "notes": "Today reason codes are tagged afterwards in the feedback log.",
    },
]
