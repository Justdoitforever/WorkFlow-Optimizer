"""Reported figures from research PDFs (broker reports, earnings-call transcripts) for the Stage 3 statements.

``erw.ingest.research_extract`` already reads a document's tables (each number with its line label, metric,
period, column role and page) and a transcript's statements. Estimates go to the Street consensus in Stages 4
and 5; this module takes the other half, the *reported* figures, so they can be reconciled with the filings
and fill what the filings don't show:

* values in actual columns (``FY25A``, a column headed "Actual" / "Reported") and the KPIs a company states
  on its call ("total ending ARR of $25.7 billion"); estimates, ratios, growth rates, multiples and
  calendar-year columns are left out;
* GAAP lines map to the standard rows (revenue, gross profit, operating income, net income, EPS, cash flow
  from operations, capex, free cash flow, D&A, diluted shares); non-GAAP lines (adjusted EPS, adjusted
  operating income, EBITDA) and KPIs (ARR, RPO, users) go to the Segments & KPIs tab under one heading;
* segment revenue lines are grouped into breakdowns that add up to revenue, as for a Bloomberg model;
* the same figure printed on two pages is read once; when two pages disagree the first is kept and the
  other is named in a note.

The result is a ``user_import.Table`` (one per document), so ``user_import.import_proposals`` reconciles it
with the run exactly as it does a spreadsheet: same figures are skipped, different ones are proposed with the
filed value kept, and company lines that match the filing's own lines fill them.
"""

from __future__ import annotations

import re
from dataclasses import asdict, is_dataclass
from typing import Any

from erw.ingest import bloomberg_model as B
from erw.ingest import user_import as U

LAYOUT_ORDER = 20_000  # after the filing's lines and a Bloomberg model's
STANDARD = {
    "revenue": "revenue",
    "gross_profit": "gross_profit",
    "operating_income": "operating_income",
    "net_income": "net_income",
    "eps": "eps_diluted",
    "cfo": "cfo",
    "capex": "capex",
    "fcf": "fcf",
    "da": "da",
    "diluted_shares": "diluted_shares",
}
UNITS = {"usd_m": "USD", "usd": "USD/shares", "count": "count", "number": "count"}
QUARTER_RE = re.compile(r"^Q([1-4]) FY(\d{4})$")
YEAR_RE = re.compile(r"^FY(\d{4})$")


def _dict(v: Any) -> dict[str, Any]:
    return asdict(v) if is_dataclass(v) and not isinstance(v, type) else dict(v)


def reported(values: list[Any], statements: list[Any] = ()) -> list[dict[str, Any]]:  # type: ignore[assignment]
    """The reported (not estimated) figures among a document's table values and transcript statements."""
    out = []
    for raw in values:
        v = _dict(raw)
        if v.get("estimate", True) and v.get("role") != "actual":
            continue
        out.append(v)
    for raw in statements:
        s = _dict(raw)
        if s.get("kind") == "reported":
            out.append({**s, "role": "actual", "estimate": False})
    return [
        v
        for v in out
        if v.get("unit") in UNITS
        and (YEAR_RE.match(str(v.get("period"))) or QUARTER_RE.match(str(v.get("period"))))
        and not str(v.get("metric", "")).endswith("_growth")
        and not str(v.get("metric", "")).startswith("multiple.")
        and v.get("metric")
    ]


def _period(key: str) -> U.Period:
    if m := QUARTER_RE.match(key):
        return U.Period(key, "Q", int(m.group(2)), int(m.group(1)))
    m = YEAR_RE.match(key)
    assert m
    return U.Period(key, "FY", int(m.group(1)))


def _sort_key(p: U.Period) -> tuple[int, int]:
    return (p.fy, p.q or 5)  # a fiscal year after its quarters


def table(values: list[dict[str, Any]], source: str) -> U.Table | None:
    """One document's reported figures as an import table (None if it has none)."""
    if not values:
        return None
    periods = sorted({_period(str(v["period"])) for v in values}, key=_sort_key)
    at = {p.label: k for k, p in enumerate(periods)}
    notes: list[str] = []
    seen: dict[tuple[str, str, str], dict[str, Any]] = {}
    for v in values:
        key = (str(v["metric"]), str(v.get("basis") or ""), str(v["period"]))
        first = seen.get(key)
        if first is None:
            seen[key] = v
        elif abs(float(first["value"]) - float(v["value"])) > max(0.0005 * abs(float(first["value"])), 0.5):
            notes.append(
                f"{v['label']} {v['period']}: {first['value']:,.2f} on page {first['page']} and "
                f"{v['value']:,.2f} on page {v['page']}; page {first['page']} is used"
            )
    lines: dict[tuple[str, str], U.Line] = {}
    members: dict[str, B._Member] = {}
    for (metric, basis, period), v in seen.items():
        k = at[period]
        cell = f"page {v['page']}"
        if metric.startswith("seg."):
            m = members.setdefault(
                metric, B._Member(metric, _clean(str(v["label"])), "segment", len(members))
            )
            m.values.setdefault("revenue", {})[k] = float(v["value"])
            m.cells.setdefault("revenue", {})[k] = cell
            m.labels["revenue"] = str(v["label"])
            continue
        std = STANDARD.get(metric) if basis != "non_gaap" else None
        line = lines.get((metric, basis))
        if line is None:
            label = str(v["label"]).strip()
            if std:
                line_id, statement, unit = std, U.STD_STATEMENT.get(std, "income"), _std_unit(std)
            else:
                if basis == "non_gaap" and not re.match(r"(adj|non)", label, re.I):
                    label = f"Adjusted {label}"
                line_id = f"user.segments.{U.slug(label)}"
                statement, unit = "segments", UNITS[str(v["unit"])]
            line = lines[(metric, basis)] = U.Line(
                label=label,
                statement=statement,
                key=line_id,
                standard=bool(std),
                depth=1 if not std else 0,
                parent="",
                unit=unit,
                mnemonic=metric,
            )
        line.values[k] = float(v["value"])
        line.cells[k] = cell
    out = list(lines.values())
    used = {ln.key for ln in out}
    layout: list[dict[str, Any]] = []
    kpis = [ln for ln in out if not ln.standard]
    if kpis:
        hid = f"user.segments.h.{U.slug(source)[:40]}"
        layout.append(B._heading(hid, f"Reported in {source}"))
        layout += [
            {"line_id": ln.key, "statement": "segments", "label": ln.label, "style": "item", "depth": 1}
            for ln in kpis
        ]
    revenue = next((ln.values for ln in out if ln.key == "revenue"), {})
    seg_lines, seg_layout, checks = B._segment_lines(members, {"revenue": revenue}, periods, used)
    out += seg_lines
    for n, spec in enumerate(layout + seg_layout):
        spec["order"] = LAYOUT_ORDER + n
    t = U.Table(source, 1_000_000, "USD", periods, out, notes)
    t.layout, t.checks, t.kind = layout + seg_layout, checks, "research_pdf"
    return t


def _std_unit(std: str) -> str:
    return "USD/shares" if std == "eps_diluted" else "shares" if std == "diluted_shares" else "USD"


def _clean(label: str) -> str:
    return re.sub(r"\s+(?:subscription\s+)?revenues?$", "", label.strip(), flags=re.I) or label.strip()


def source_name(filename: str, broker: str = "", report_date: str = "") -> str:
    who = ", ".join(x for x in (broker, report_date) if x)
    return f"{filename} ({who})" if who else filename


def read(data: bytes, filename: str, company: str = "", ticker: str = "") -> list[U.Table]:
    """A research PDF (or a transcript as text) as import tables: its reported figures, if any."""
    from erw.services.research_docs import parse

    _, ex = parse(data, filename, company, ticker)
    t = table(reported(ex.values, ex.statements), source_name(filename, ex.broker, ex.report_date))
    return [t] if t else []


def from_documents(records: list[dict[str, Any]]) -> list[U.Table]:
    """Tables from the run's stored research documents (``erw.services.research_docs.documents``)."""
    out = []
    for rec in records:
        name = source_name(
            str(rec.get("filename") or rec.get("title") or "document"),
            rec.get("broker", ""),
            rec.get("report_date", ""),
        )
        t = table(reported(rec.get("values") or [], rec.get("statements") or []), name)
        if t:
            out.append(t)
    return out
