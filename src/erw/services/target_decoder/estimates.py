"""The report's own estimate tables, looked up for the target's arithmetic.

The tables were read by :mod:`erw.ingest.research_extract` into rows (metric, fiscal period, role, value,
page, label). This module picks the row for a metric and a period, turns fiscal years into the calendar year
or the next twelve months a multiple is applied to, and returns the value with the row it came from. A
period the report does not print gives None and a reason; no year is substituted without saying so.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any

FY = re.compile(r"^FY(\d{4})$")
# rows a metric may be printed under (research_extract metric keys), in order of preference
METRIC_KEYS: dict[str, tuple[str, ...]] = {
    "eps": ("eps",),
    "fcf": ("fcf", "ufcf", "unlevered_fcf", "free_cash_flow"),
    "ebitda": ("ebitda",),
    "operating_income": ("operating_income", "ebit"),
    "revenue": ("revenue",),
    "book_value_per_share": ("book_value_per_share", "bvps"),
    "tangible_book_value_per_share": ("tangible_book_value_per_share", "tbvps"),
    "ffo_per_share": ("ffo_per_share", "ffo"),
    "affo_per_share": ("affo_per_share", "affo"),
    "diluted_shares": ("diluted_shares",),
}
# basis order: a multiple on earnings is on the broker's adjusted figure unless the report says GAAP
BASIS_ORDER = ("non_gaap", "", "gaap")
LABEL_OK: dict[str, re.Pattern[str]] = {
    "diluted_shares": re.compile(r"share", re.I),
    "eps": re.compile(r"eps|earnings per share", re.I),
}
LABEL_BAD: dict[str, re.Pattern[str]] = {
    "diluted_shares": re.compile(r"liabilit|pref|debt|change|buyback|repurchase|per share|basic|issu", re.I),
    "eps": re.compile(r"basic|cash eps|growth|consensus|street", re.I),
    "fcf": re.compile(r"yield|margin|growth|per share|conversion", re.I),
    "ebitda": re.compile(r"margin|growth|net debt|/", re.I),
    "revenue": re.compile(r"growth|%|per |/", re.I),
    "operating_income": re.compile(r"margin|growth|%", re.I),
}


@dataclass
class Found:
    value: float
    origin: str  # "stated" (the report's table) | "implied" (several years combined)
    how: str  # "FY2028 estimate" | "11/12 of FY2028 + 1/12 of FY2029"
    page: int | None
    quote: str
    basis: str = ""
    note: str = ""


def series(
    values: list[dict[str, Any]], metric: str, roles: tuple[str, ...] = ("own", "actual")
) -> dict[int, dict[str, Any]]:
    """{fiscal year: row} for a metric, the report's own figures (estimates and printed actuals). The first
    row in basis order wins per year; rows whose label is something else (a ratio, a growth rate) are left
    out."""
    keys = METRIC_KEYS.get(metric, (metric,))
    ok, bad = LABEL_OK.get(metric), LABEL_BAD.get(metric)
    out: dict[int, dict[str, Any]] = {}
    rank: dict[int, tuple[int, int, int]] = {}
    for i, v in enumerate(values):
        if v.get("metric") not in keys or v.get("role") not in roles:
            continue
        m = FY.match(str(v.get("period") or ""))
        label = str(v.get("label") or "")
        if not m or not isinstance(v.get("value"), (int, float)):
            continue
        if (ok and not ok.search(label)) or (bad and bad.search(label)):
            continue
        basis = str(v.get("basis") or "")
        b = BASIS_ORDER.index(basis) if basis in BASIS_ORDER else len(BASIS_ORDER)
        r = (b, roles.index(str(v.get("role"))), i)
        yr = int(m.group(1))
        if yr not in rank or r < rank[yr]:
            rank[yr], out[yr] = r, v
    return out


def net_cash_series(values: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """{fiscal year: row with "net_cash" added} from a net debt or net cash row. The sign follows the
    label: "Net (debt) / cash" is cash-positive, "Net debt/(cash)" debt-positive."""
    out: dict[int, dict[str, Any]] = {}
    for v in values:
        metric = str(v.get("metric") or "")
        if metric not in ("fin.net_debt", "fin.net_cash", "net_debt", "net_cash"):
            continue
        m = FY.match(str(v.get("period") or ""))
        if not m or v.get("role") not in ("own", "actual") or not isinstance(v.get("value"), (int, float)):
            continue
        label = str(v.get("label") or "").lower()
        cash_positive = bool(re.search(r"\(debt\)|net cash", label)) and not re.search(r"\(cash\)", label)
        if metric.endswith("net_cash") and "(cash)" not in label:
            cash_positive = True
        yr = int(m.group(1))
        if yr not in out:
            out[yr] = {**v, "net_cash": float(v["value"]) if cash_positive else -float(v["value"])}
    return out


def _row_found(row: dict[str, Any], how: str) -> Found:
    return Found(
        float(row["value"]),
        "stated",
        how,
        row.get("page"),
        str(row.get("quote") or row.get("label") or ""),
        str(row.get("basis") or ""),
    )


def fiscal_year_of(d: date, fye_month: int) -> int:
    """The fiscal year (named by the year it ends in) that ``d`` falls in."""
    return d.year if d.month <= fye_month else d.year + 1


def months_left(d: date, fye_month: int) -> float:
    """Months from ``d`` to the end of its fiscal year."""
    fy = fiscal_year_of(d, fye_month)
    whole = (fy - d.year) * 12 + fye_month - d.month
    return max(0.0, min(12.0, whole + 1 - d.day / 30.4))


def for_period(
    rows: dict[int, dict[str, Any]], period: str, fye_month: int | None, as_of: date | None
) -> tuple[Found | None, str]:
    """The value for "FY2027", "CY2028" or "NTM" from fiscal-year rows; (None, why not) when the report
    does not print the years it takes."""
    if not rows:
        return None, "the report prints no table row for it"
    if not period:
        return None, "the report does not say which year the multiple is applied to"
    kind, year = period[:2], int(period[2:]) if period[2:].isdigit() else 0
    if kind == "FY" or (kind == "CY" and (fye_month in (None, 12))):
        row = rows.get(year)
        if row is None:
            return None, f"no FY{year} figure is printed"
        f = _row_found(row, f"FY{year} as printed")
        if kind == "CY" and fye_month is None:
            f.note = "The fiscal year is read as the calendar year (the year end is not known)."
        return f, ""
    if kind == "CY":
        assert fye_month is not None
        a, b = rows.get(year), rows.get(year + 1)
        if a is None:
            return None, f"no FY{year} figure is printed"
        if b is None:
            f = _row_found(a, f"FY{year} as printed")
            f.note = (
                f"CY{year} is read as fiscal {year}: the report prints no FY{year + 1} figure to take the "
                f"last {12 - fye_month} month(s) from."
            )
            return f, ""
        w = fye_month / 12
        v = w * float(a["value"]) + (1 - w) * float(b["value"])
        how = f"{fye_month}/12 of FY{year} + {12 - fye_month}/12 of FY{year + 1}"
        return Found(
            v, "implied", how, a.get("page"), str(a.get("quote") or ""), str(a.get("basis") or "")
        ), ""
    if period == "NTM":
        if fye_month is None or as_of is None:
            return None, "the next twelve months need the fiscal year end and the report's date"
        fy = fiscal_year_of(as_of, fye_month)
        left = months_left(as_of, fye_month)
        a, b = rows.get(fy), rows.get(fy + 1)
        if a is None or b is None:
            missing = fy if a is None else fy + 1
            return (
                None,
                f"the next twelve months need FY{fy} and FY{fy + 1}; no FY{missing} figure is printed",
            )
        w = left / 12
        v = w * float(a["value"]) + (1 - w) * float(b["value"])
        how = f"{left:.1f}/12 of FY{fy} + {12 - left:.1f}/12 of FY{fy + 1} (twelve months from {as_of})"
        return Found(
            v, "implied", how, a.get("page"), str(a.get("quote") or ""), str(a.get("basis") or "")
        ), ""
    return None, f"the period {period!r} is not one this reader knows"
