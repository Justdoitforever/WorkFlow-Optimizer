"""Where each figure on a target decode comes from. Every number shown carries one of these origins, so an
implied figure is never read as the analyst's view."""

from __future__ import annotations

from typing import Any

STATED = "stated"  # the report says it: page and quote
FILINGS = "filings"  # SEC filings
MARKET = "market"  # share price, rates and betas from market data
IMPLIED = "implied"  # worked out by this page's arithmetic
YOURS = "yours"  # typed by the user
MODEL = "model"  # the user's own research run
ASSUMED = "assumed"  # a convention this page applies and says so

ORIGIN_LABEL = {
    STATED: "Stated by the analyst",
    FILINGS: "From SEC filings",
    MARKET: "Market data",
    IMPLIED: "Implied by the calculation",
    YOURS: "Typed by you",
    MODEL: "Your model",
    ASSUMED: "Convention",
}
ORIGIN_SHORT = {
    STATED: "Stated",
    FILINGS: "Filings",
    MARKET: "Market",
    IMPLIED: "Implied",
    YOURS: "Yours",
    MODEL: "Your model",
    ASSUMED: "Convention",
}


def fig(
    label: str,
    value: float | str | None,
    unit: str,
    origin: str,
    source: str = "",
    page: int | None = None,
    quote: str = "",
    key: str = "",
) -> dict[str, Any]:
    """One labelled figure. ``unit``: usd (per share) | usd_m | pct | x | years | m (millions) | text."""
    return {
        "key": key,
        "label": label,
        "value": value,
        "unit": unit,
        "origin": origin,
        "source": source,
        "page": page,
        "quote": quote,
    }


def show(value: Any, unit: str) -> str:
    if value is None:
        return "not read"
    if isinstance(value, str):
        return value
    sign = "-" if value < 0 else ""
    if unit == "usd":
        return f"{sign}${abs(value):,.2f}"
    if unit == "usd_m":
        return f"{sign}${abs(value):,.0f}M"
    if unit == "pct":
        return f"{value:.1%}"
    if unit == "x":
        return f"{value:.1f}x"
    if unit == "years":
        return f"{value:.1f} years"
    if unit == "m":
        return f"{value:,.1f}M"
    return f"{value:,.2f}"


METRIC_NAME = {
    "fcf": "free cash flow",
    "ufcf": "unlevered free cash flow",
    "eps": "earnings per share",
    "ebitda": "EBITDA",
    "ebit": "EBIT",
    "operating_income": "operating income",
    "revenue": "sales",
    "net_income": "net income",
    "book_value": "book value per share",
    "tangible_book_value": "tangible book value per share",
    "ffo": "FFO per share",
    "affo": "AFFO per share",
}


def metric_name(metric: str) -> str:
    """A report metric in plain words ("fcf" -> "free cash flow")."""
    return METRIC_NAME.get(metric, metric.replace("_", " "))
