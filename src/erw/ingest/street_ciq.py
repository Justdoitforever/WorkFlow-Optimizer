"""S&P Capital IQ consensus estimates from an Excel or CSV export, for the Street chips (Stages 4 and 5).

The analyst exports the consensus page (Estimates > Consensus, or a sheet built with the Excel plug-in)
and uploads it. No API is called, and only the parsed numbers are kept locally
(``data/street/ciq_<TICKER>.json``, outside git), because Capital IQ data is licensed.

The reader is tolerant, because exports differ:

* a header row of fiscal periods: ``FY2026``, ``FY2026E``, ``FY Nov-2026``, ``FY Nov-27-2026`` or a
  date such as ``11/27/2026``. Quarter, LTM and NTM columns are skipped;
* metric rows by label (Revenue, Gross Margin %, EBIT, EBIT Margin %, EBITDA, Net Income, EPS Normalized,
  Capital Expenditure, Free Cash Flow, Effective Tax Rate, Target Price, Avg. Broker Recommendation ...);
* statistic rows: either under the metric ("Revenue" then "Mean", "Median", "High", "Low",
  "# of Estimates"), or in one label ("Revenue - Mean", "Revenue (Median)"), or the metric row itself
  holding the mean;
* "USD in Millions" / "Thousands" / "Billions" above the table sets the scale (default millions);
* an "As of" date near the top dates the snapshot (otherwise a date in the file name, otherwise today).

Output is the shared Street shape (see :mod:`erw.engine.consensus`) with ``source_kind="aggregator"``
and ``broker=SOURCE``: one row per metric and fiscal year (median, or mean when no median, with
low / high and the estimate count), and one price-target view.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime
from typing import Any

from erw.ingest.user_import import _date, _norm, _num, _scale

SOURCE = "S&P Capital IQ consensus"

# (label pattern, metric, unit). Checked in order: the first match wins, so specific labels come first.
METRIC_PATTERNS: list[tuple[str, str, str]] = [
    (r"\b(revenue|sales)\b.*\bgrowth\b|\bgrowth\b.*\b(revenue|sales)\b", "revenue_growth", "pct"),
    (r"\bgross (profit )?margin\b", "gross_margin", "pct"),
    (r"\bgross profit\b", "gross_profit", "usd_m"),
    (r"\bebitda margin\b", "ebitda_margin", "pct"),
    (r"\bebitda\b", "ebitda", "usd_m"),
    (r"\b(ebit|operating) margin\b", "operating_margin", "pct"),
    (r"^ebit\b|\boperating income\b|\bebit\b(?! ?da)", "operating_income", "usd_m"),
    (r"\b(effective )?tax rate\b", "tax_rate", "pct"),
    (r"\b(capital expenditure|capex)\b", "capex", "usd_m"),
    (r"\bfree cash flow\b|\bfcf\b", "fcf", "usd_m"),
    (r"\bcash (flow )?from operations\b|\bcfo\b", "cfo", "usd_m"),
    (r"\bnet income\b", "net_income", "usd_m"),
    (r"\bdividends? per share\b|\bdps\b", "dps", "usd"),
    (r"\beps\b|\bearnings per share\b", "eps", "usd"),
    (r"\b(target price|price target)\b", "price_target", "usd"),
    (r"\brecommendation\b", "recommendation", "score"),
    (r"\b(total )?revenues?\b|\bsales\b", "revenue", "usd_m"),
]
STATS: list[tuple[str, str]] = [
    (r"(\bno|\bnumber|\bnum|#) ?(of )?(estimates|est|analysts|brokers)\b", "n"),
    (r"\bmedian\b", "median"),
    (r"\bmean\b|\bconsensus\b|\baverage\b|\bavg\b(?! broker)", "mean"),
    (r"\bhigh(est)?\b", "high"),
    (r"\blow(est)?\b", "low"),
    (r"\bstd\b|\bstandard deviation\b", "std"),
]
RATING = {1: "Strong Buy", 2: "Outperform", 3: "Hold", 4: "Underperform", 5: "Sell"}
MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
DATE_IN_TEXT = (
    rf"((?:{MONTHS})[a-z]*[- ]\d{{1,2}}[- ,]+\d{{4}}"
    r"|\d{1,2}/\d{1,2}/\d{2,4}|\d{4}-\d{2}-\d{2})"
)
SKIP_COL = re.compile(r"\b(ltm|ntm|ttm|cy|q[1-4]|[1-4]q|h[12]|3 ?months|6 ?months|quarter)\b", re.I)


def _metric(label: str) -> tuple[str, str] | None:
    t = _norm(label)
    for pat, metric, unit in METRIC_PATTERNS:
        if re.search(pat, t) or (unit == "pct" and "%" in label and re.search(pat, t + " margin")):
            return metric, unit
    return None


def _stat(label: str) -> str | None:
    t = label.lower().replace(".", "")
    for pat, stat in STATS:
        if re.search(pat, t):
            return stat
    return None


def _basis(label: str) -> str:
    t = label.lower()
    if "normalized" in t or "adjusted" in t or "non-gaap" in t or "non gaap" in t:
        return "non_gaap"
    if "gaap" in t or "reported" in t:
        return "gaap"
    return ""


def fiscal_year(v: Any) -> int | None:
    """A column header as a fiscal year (None for quarters, LTM/NTM and anything else)."""
    if isinstance(v, (datetime, date)):
        return v.year
    s = re.sub(r"\s+", " ", str(v or "")).strip()
    if not s or SKIP_COL.search(s):
        return None
    d = _date(s)
    if d is not None:
        return d.year
    m = re.search(
        rf"\bFY\s*'?(\d{{4}}|\d{{2}})\s*[AE]?\b|\bFY\s*(?:{MONTHS})[a-z]*[- ](?:\d{{1,2}}[- ])?(\d{{4}})",
        s,
        re.I,
    )
    if m:
        y = int(m.group(1) or m.group(2))
        return y + 2000 if y < 100 else y
    m = re.fullmatch(r"(\d{4})\s*[AE]?", s)
    if m and 1990 <= int(m.group(1)) <= 2100:
        return int(m.group(1))
    m = re.search(rf"\b(?:{MONTHS})[a-z]*[- ](?:\d{{1,2}}[- ])?(\d{{4}})\b", s, re.I)
    if m and "fy" in s.lower():
        return int(m.group(1))
    return None


def _as_of(rows: list[list[Any]], filename: str) -> str:
    for r in rows[:15]:
        for i, v in enumerate(r):
            if isinstance(v, (datetime, date)) and i > 0 and "as of" in str(r[i - 1] or "").lower():
                return (v.date() if isinstance(v, datetime) else v).isoformat()
            s = str(v or "")
            if "as of" in s.lower() or "date" in s.lower():
                m = re.search(
                    DATE_IN_TEXT,
                    s,
                    re.I,
                )
                if m:
                    d = _date(m.group(1)) or _date(m.group(1).replace("-", " ").replace(",", ""))
                    if d is None:
                        try:
                            d = datetime.strptime(m.group(1).replace(",", ""), "%b-%d-%Y").date()
                        except ValueError:
                            d = None
                    if d:
                        return d.isoformat()
                if i + 1 < len(r) and (d := _date(r[i + 1])):
                    return d.isoformat()
    m = re.search(r"(\d{4})[-_.]?(\d{2})[-_.]?(\d{2})", filename)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            pass
    return date.today().isoformat()


def _cell(sheet: str, i: int, j: int) -> str:
    col, n = "", j + 1
    while n:
        n, r = divmod(n - 1, 26)
        col = chr(65 + r) + col
    return f"{sheet}!{col}{i + 1}" if sheet else f"{col}{i + 1}"


def read_grid(rows: list[list[Any]], sheet: str = "") -> dict[tuple[str, int], dict[str, Any]]:
    """(metric, fiscal year) -> {unit, label, basis, mean, median, high, low, n, std, cell}."""
    header_i, years = -1, {}
    for i, r in enumerate(rows[:40]):
        found = {j: y for j, v in enumerate(r) if (y := fiscal_year(v)) is not None}
        if len(found) >= 2 or (found and header_i < 0 and any("fy" in str(v).lower() for v in r)):
            header_i, years = i, found
            break
    if header_i < 0:
        return {}
    scale, _ = _scale([str(v) for r in rows[: header_i + 1] for v in r if isinstance(v, str)])
    out: dict[tuple[str, int], dict[str, Any]] = {}
    current: tuple[str, str, str, str] | None = None  # metric, unit, label, basis
    first_year_col = min(years)
    for i in range(header_i + 1, len(rows)):
        r = rows[i]
        texts = [
            str(v).strip()
            for j, v in enumerate(r)
            if j < first_year_col and isinstance(v, str) and str(v).strip()
        ]
        if not texts:
            continue
        label = " ".join(texts)
        hit = _metric(texts[0]) or _metric(label)
        stat = _stat(texts[-1]) if len(texts) > 1 else None
        if hit and not stat:
            stat = _stat(texts[0])  # "Revenue - Mean", "Revenue (Median)": the statistic is in the label
        if hit:
            current = (hit[0], hit[1], texts[0], _basis(label))
            if stat is None:
                stat = "mean"
        elif current is not None:
            stat = _stat(label)
            if stat is None:
                current = None  # some other row: stop attaching statistics to the last metric
                continue
        else:
            continue
        metric, unit, mlabel, basis = current
        for j, y in years.items():
            v = _num(r[j]) if j < len(r) else None
            if v is None:
                continue
            if stat != "n" and unit == "usd_m":
                v = v * scale / 1_000_000
            slot = out.setdefault((metric, y), {"unit": unit, "label": mlabel, "basis": basis})
            if slot.get("basis") and basis and slot["basis"] != basis:
                continue  # keep the first basis seen (e.g. EPS Normalized before EPS GAAP)
            slot.setdefault(stat, v)
            slot.setdefault("cell", _cell(sheet, i, j))
    # percent rows given in percent points (12.3) -> fractions, decided per metric across years
    for metric in {m for m, _ in out}:
        cells = [s for (m, _), s in out.items() if m == metric and s["unit"] == "pct"]
        if any(abs(s.get(k) or 0) > 1.5 for s in cells for k in ("mean", "median", "high", "low")):
            for s in cells:
                for k in ("mean", "median", "high", "low", "std"):
                    if s.get(k) is not None:
                        s[k] = s[k] / 100
    return out


def read_file(data: bytes, filename: str) -> tuple[dict[tuple[str, int], dict[str, Any]], str]:
    """Every sheet of an .xlsx / .xlsm / .csv export, merged (first sheet wins), and the as-of date."""
    name = filename.lower()
    grids: list[tuple[list[list[Any]], str]] = []
    if name.endswith((".csv", ".txt")):
        text = data.decode("utf-8-sig", errors="replace")
        grids.append(([list(r) for r in csv.reader(io.StringIO(text))], ""))
    else:
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        for ws in wb.worksheets:
            grids.append(([list(r) for r in ws.iter_rows(values_only=True)], ws.title))
    merged: dict[tuple[str, int], dict[str, Any]] = {}
    as_of = ""
    for rows, sheet in grids:
        for k, v in read_grid(rows, sheet).items():
            merged.setdefault(k, v)
        as_of = as_of or (_as_of(rows, filename) if rows else "")
    return merged, as_of or date.today().isoformat()


def _fmt(v: float | None, unit: str) -> str:
    if v is None:
        return "-"
    if unit == "pct":
        return f"{v:.1%}"
    if unit == "usd_m":
        return f"${v:,.0f}M"
    return f"{v:,.2f}"


def to_rows(
    grid: dict[tuple[str, int], dict[str, Any]], as_of: str, filename: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Shared-shape estimate rows and the price-target view."""
    common = {
        "broker": SOURCE,
        "source_kind": "aggregator",
        "doc_id": f"ciq:{filename}",
        "doc_title": f"Capital IQ export: {filename}",
        "report_date": as_of,
        "page": None,
    }
    rows: list[dict[str, Any]] = []
    for (metric, year), s in sorted(grid.items()):
        if metric in ("price_target", "recommendation"):
            continue
        value = s.get("median") if s.get("median") is not None else s.get("mean")
        if value is None:
            continue
        n = int(s["n"]) if s.get("n") else None
        unit = s["unit"]
        quote = (
            f"{s['label']} FY{year}: mean {_fmt(s.get('mean'), unit)}, median {_fmt(s.get('median'), unit)}, "
            f"high {_fmt(s.get('high'), unit)}, low {_fmt(s.get('low'), unit)}"
            + (f", {n} estimates" if n else "")
            + f" ({s.get('cell', '')})"
        )
        rows.append(
            {
                **common,
                "metric": metric,
                "period": f"FY{year}",
                "value": value,
                "mean": s.get("mean"),
                "unit": unit,
                "low": s.get("low"),
                "high": s.get("high"),
                "n_analysts": n,
                "basis": s.get("basis", ""),
                "quote": quote,
            }
        )
    views: list[dict[str, Any]] = []
    targets = sorted((y, s) for (m, y), s in grid.items() if m == "price_target")
    recs = sorted((y, s) for (m, y), s in grid.items() if m == "recommendation")
    if targets:
        _, t = targets[0]
        score = recs[0][1].get("mean") if recs else None
        views.append(
            {
                **common,
                "price_target": t.get("median") if t.get("median") is not None else t.get("mean"),
                "median": t.get("median"),
                "low": t.get("low"),
                "high": t.get("high"),
                "n_analysts": int(t["n"]) if t.get("n") else None,
                "rating": (
                    f"{RATING[min(5, max(1, round(score)))]} ({score:.1f} on 1-5)"
                    if score is not None
                    else None
                ),
                "valuation_method": None,
                "quote": f"Target price: mean {_fmt(t.get('mean'), 'usd')}, "
                f"median {_fmt(t.get('median'), 'usd')} ({t.get('cell', '')})",
            }
        )
    return rows, views


def parse(data: bytes, filename: str) -> dict[str, Any]:
    """Everything kept from one export: JSON-safe, with a short summary for the upload message."""
    grid, as_of = read_file(data, filename)
    rows, views = to_rows(grid, as_of, filename)
    metrics = sorted({r["metric"] for r in rows})
    years = sorted({r["period"] for r in rows})
    return {
        "filename": filename,
        "as_of": as_of,
        "imported_at": datetime.now().isoformat(timespec="seconds"),
        "rows": rows,
        "views": views,
        "summary": {"metrics": metrics, "periods": years, "price_target": bool(views)},
    }
