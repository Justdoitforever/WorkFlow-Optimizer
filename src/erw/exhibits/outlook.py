"""KPI trends, the current year and the next quarters, read from the approved Stage 4 forecast (gap 1's
schedules) for the report's text (:mod:`erw.services.report_draft.outlook`) and its exhibits
(``kpi_drivers`` and ``quarterly_estimates`` in :mod:`erw.exhibits.catalog`). Pure: no I/O.

What it reads:

* ``schedules.kpis``: every KPI approved in Stage 3 and what the forecast does with it (``used``). A KPI
  drives the forecast only when ``used`` names a revenue build that is still active; every other KPI is
  context, and is labelled so.
* ``schedules.driver_trees``: the build a KPI drives, run for the base case to give the KPI's forecast.
  Only the level the build itself forecasts is read (ending ARR, subscribers, stores, balances); a KPI the
  build does not forecast gets no forecast here (nothing is guessed).
* ``schedules.current_year``: the reported quarters of the current fiscal year and the same quarters a
  year earlier. When ``apply`` is false the year-to-date is a different measure from the annual figures
  (the block's ``reason``), so no remaining-quarter figure is derived from it.
* ``schedules.quarters[case]``: the next four quarters with the guidance accepted in Stage 4. An even
  split (no full year of quarters reported) is an assumption, not seasonality, and is not presented.
* ``schedules.scenario_checks``: warnings where the cases cross (upside below base, for example).
* :attr:`ReportData.quarter_lines`: the brokers' figures by quarter (uploaded broker reports), each line
  tagged GAAP / non-GAAP / basis not stated. Figures of a basis-sensitive line (EPS) are only grouped
  with figures of the same basis.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from erw.engine import basis as bs

# KPIs that are a level at a date: a quarter-end value and a year-end value are the same measure
LEVEL_KINDS = {"arr", "subscribers", "stores", "balance"}
MONEY_KINDS = {"arr", "gmv", "balance", "market"}
COUNT_KINDS = {"subscribers", "stores", "units"}


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def short_period(p: str) -> str:
    """One fiscal-year style for the report: "Q4 FY2026" -> "Q4 FY26", "FY2026E" -> "FY26E"."""
    return re.sub(r"\bFY ?20(\d\d)", r"FY\1", str(p))


def period_key(p: str) -> tuple[int, int]:
    """Sort key: "Q3 FY2026" -> (2026, 3); "FY2026" / "FY2026E" -> (2026, 5): a year after its quarters."""
    m = re.search(r"(?:Q([1-4])\s*)?FY\s*((?:19|20)?\d{2})", str(p))
    if not m:
        return (0, 0)
    y = int(m.group(2))
    return (y + 2000 if y < 100 else y, int(m.group(1) or 5))


def schedules(forecast: dict[str, Any]) -> dict[str, Any]:
    s = (forecast or {}).get("schedules")
    return s if isinstance(s, dict) else {}


# ------------------------------------------------------------------ the brokers' quarterly figures
@dataclass
class QStreet:
    """The brokers' figure for one metric and quarter (each broker's latest note), on one basis."""

    metric: str
    quarter: str
    basis: str  # erw.engine.basis: GAAP, NON_GAAP or UNKNOWN
    median: float
    n: int
    brokers: list[str]
    docs: list[str]
    as_of: str  # the latest report date among them
    aggregator: bool = False  # a data provider's consensus (terminal export), not brokers' notes

    @property
    def who(self) -> str:
        """ "3 brokers: A, B and C; as of 2026-10-12" (for inside parentheses)."""
        names = ", ".join(self.brokers[:4])
        dated = f"; as of {self.as_of}" if self.as_of else ""
        if self.aggregator:
            return f"{names}{dated}"
        return f"median of {self.n} broker{'s' if self.n != 1 else ''}: {names}{dated}"

    @property
    def basis_words(self) -> str:
        return (
            "with no GAAP or non-GAAP basis stated"
            if self.basis == bs.UNKNOWN
            else f"on a {bs.label(self.basis)} basis"
        )


def street_q(lines: list[dict[str, Any]], metric: str, quarter: str) -> list[QStreet]:
    """The brokers' figures for ``metric`` in ``quarter`` ("Q4 FY2026"), one entry per basis. A metric that
    is not basis-sensitive (revenue, ARR) is one entry whatever its lines' labels."""
    sensitive = bs.is_sensitive(metric)
    groups: dict[str, dict[str, tuple[float, dict[str, Any]]]] = {}
    has_brokers = any(
        isinstance(ln, dict)
        and ln.get("metric") == metric
        and not ln.get("aggregator")
        and any(
            _f((p or {}).get(quarter)) is not None
            for p in (ln.get("brokers") or {}).values()
            if isinstance(p, dict)
        )
        for ln in lines or []
    )
    for ln in lines or []:
        if not isinstance(ln, dict) or ln.get("metric") != metric:
            continue
        if ln.get("aggregator") and has_brokers:
            continue  # brokers' own figures first; the consensus export only where none exist
        basis = str(ln.get("basis") or bs.UNKNOWN) if sensitive else bs.UNKNOWN
        src = {str(s.get("broker")): s for s in ln.get("sources") or [] if isinstance(s, dict)}
        for broker, periods in (ln.get("brokers") or {}).items():
            v = _f((periods or {}).get(quarter)) if isinstance(periods, dict) else None
            if v is None:
                continue
            groups.setdefault(basis, {})[str(broker)] = (v, src.get(str(broker)) or {})
    out = []
    for basis, by in groups.items():
        vals = [v for v, _ in by.values()]
        docs = []
        for _, s in by.values():
            if s.get("doc_id"):
                docs.append(f"{s['doc_id']} p.{s['page']}" if s.get("page") else str(s["doc_id"]))
        out.append(
            QStreet(
                metric,
                quarter,
                basis,
                median(vals),
                len(vals),
                sorted(by),
                docs,
                max((str(s.get("report_date") or "") for _, s in by.values()), default=""),
                all(s.get("kind") == "aggregator" for _, s in by.values()),
            )
        )
    order = {bs.GAAP: 0, bs.NON_GAAP: 1, bs.UNKNOWN: 2}
    return sorted(out, key=lambda q: order.get(q.basis, 3))


# ------------------------------------------------------------------ KPIs
@dataclass
class Kpi:
    line: str
    label: str
    kind: str
    unit: str  # usd_m | count | pct | "" (not known: shown as a plain number)
    used: str  # what the forecast does with it (Stage 4's words)
    history: list[tuple[str, float]]  # (period, value), oldest first: quarters and fiscal years
    build: str = ""  # the revenue build it drives ("" = context only)
    build_how: str = ""  # the build's pattern ("ARR roll-forward")
    forecast: list[tuple[str, float]] = field(default_factory=list)  # base case, by forecast year
    street_metric: str = ""  # the brokers' metric for the forecast level (the build node's own tag)

    @property
    def drives(self) -> bool:
        return bool(self.build)

    @property
    def level(self) -> bool:
        return self.kind in LEVEL_KINDS


def _unit(row: dict[str, Any], reported: list[dict[str, Any]]) -> str:
    kind = str(row.get("kind") or "")
    if row.get("unit"):  # stated by the filing: a yield in dollars per mile is a rate, but not a percentage
        return str(row["unit"])
    if kind == "ratio":
        return "pct"
    if kind in MONEY_KINDS:
        return "usd_m"
    if kind in COUNT_KINDS:
        return "count"
    # the unit the document stated for the same line (uploaded documents, Stage 3)
    suffix = str(row.get("line") or "").rsplit(".", 1)[-1]
    for r in reported or []:
        if isinstance(r, dict) and str(r.get("metric") or "").rsplit(".", 1)[-1] == suffix and r.get("unit"):
            return str(r["unit"])
    return ""


_BUILD = re.compile(r"revenue build\s+['‘“\"]([^'’”\"]+)['’”\"]", re.I)


def kpis(forecast: dict[str, Any], reported: list[dict[str, Any]] | None = None) -> list[Kpi] | None:
    """The Stage 3 KPIs as the forecast uses them, drivers first. ``None`` when the approved forecast has
    no KPI inventory (approved before Stage 4 listed KPIs); ``[]`` when Stage 3 approved no KPI. Stage 4
    proposes ``schedules.kpis`` only when there is a KPI, so a forecast of the same era without it (it has
    ``scenario_checks``, which every recalculation writes) means Stage 3 has none."""
    sched = schedules(forecast)
    if "kpis" not in sched:
        return [] if "scenario_checks" in sched else None
    from erw.engine import driver_tree as dt

    trees = {str(t.get("label") or ""): t for t in dt.trees_of(sched) if t.get("active", True)}
    periods = [str(p) for p in (sched.get("base") or {}).get("periods") or []]
    out = []
    for row in sched.get("kpis") or []:
        if not isinstance(row, dict) or not row.get("line"):
            continue
        hist: dict[str, float] = {}
        for src in (row.get("values") or {}, row.get("quarters") or {}):
            for p, v in src.items():
                x = _f(v)
                if x is not None:
                    hist[str(p)] = x
        if not hist:
            continue
        k = Kpi(
            line=str(row["line"]),
            label=str(row.get("label") or row["line"]),
            kind=str(row.get("kind") or "other"),
            unit=_unit(row, reported or []),
            used=str(row.get("used") or ""),
            history=sorted(hist.items(), key=lambda kv: period_key(kv[0])),
        )
        m = _BUILD.search(k.used) if k.used.lower().startswith("drives") else None
        tree = trees.get(m.group(1)) if m else None
        if tree is not None:
            k.build = str(tree.get("label") or "")
            pat = dt.PATTERNS.get(str(tree.get("pattern") or ""))
            k.build_how = pat.label if pat else ""
            node = dt.LEVEL_SERIES.get(str(tree.get("pattern") or ""))
            spec = next((n for n in tree.get("nodes") or [] if n.get("key") == node), None) if node else None
            k.street_metric = str((spec or {}).get("street_metric") or "")
            if node and periods:
                res = dt.run(tree, "base", periods)
                for p in periods:
                    v = _f((res.nodes.get(p) or {}).get(node))
                    if v is not None:
                        k.forecast.append((p, v))
        out.append(k)
    out.sort(key=lambda k: (not k.drives, k.kind == "ratio", -len(k.history)))
    return out


# ------------------------------------------------------------------ the current year
@dataclass
class CurrentYear:
    fy: str  # "FY2026"
    period: str  # the forecast year it sets ("FY2026E")
    reported: list[tuple[str, float]]  # this year's reported quarters
    prior: list[tuple[str, float]]  # the same quarters a year earlier (only those reported)
    remaining: list[str]  # quarters still to report ("Q4 FY2026")
    applied: bool  # the year-to-date sets the forecast year (same measure as the annual figures)
    reason: str  # why not, when not applied
    sources: dict[str, str]

    @property
    def ytd(self) -> float:
        return sum(v for _, v in self.reported)

    @property
    def prior_ytd(self) -> float | None:
        """The same quarters a year earlier, only when every one of them was reported."""
        return sum(v for _, v in self.prior) if len(self.prior) == len(self.reported) else None


def current_year(forecast: dict[str, Any]) -> CurrentYear | None:
    block = schedules(forecast).get("current_year")
    if not isinstance(block, dict) or not block.get("quarters"):
        return None
    fy = str(block.get("fy") or "")
    m = re.search(r"(\d{4})", fy)
    if not m:
        return None
    year = int(m.group(1))
    rep = sorted(
        ((str(q), float(v)) for q, v in (block.get("quarters") or {}).items() if _f(v) is not None),
        key=lambda kv: period_key(kv[0]),
    )
    prior_all = {str(q): float(v) for q, v in (block.get("prior") or {}).items() if _f(v) is not None}
    prior = []
    for q, _ in rep:
        pq = re.sub(r"FY\s*\d{4}", f"FY{year - 1}", q)
        if pq in prior_all:
            prior.append((pq, prior_all[pq]))
    done = {period_key(q)[1] for q, _ in rep}
    remaining = [f"Q{i} FY{year}" for i in range(1, 5) if i not in done]
    return CurrentYear(
        fy=fy,
        period=str(block.get("period") or f"{fy}E"),
        reported=rep,
        prior=prior,
        remaining=remaining,
        applied=bool(block.get("apply")),
        reason=str(block.get("reason") or ""),
        sources={str(k): str(v) for k, v in (block.get("sources") or {}).items()},
    )


def prior_quarters(forecast: dict[str, Any]) -> dict[str, float]:
    block = schedules(forecast).get("current_year") or {}
    return {str(q): float(v) for q, v in (block.get("prior") or {}).items() if _f(v) is not None}


# ------------------------------------------------------------------ the next quarters
@dataclass
class Quarter:
    quarter: str
    revenue: float | None
    method: str
    guidance: dict[str, Any] | None  # {mid, low, high, source}
    street_revenue: QStreet | None = None
    street_eps: list[QStreet] = field(default_factory=list)  # one per basis


@dataclass
class Quarters:
    rows: list[Quarter]
    seasonality: str
    last_reported: str
    withheld: str = ""  # why our quarterly figures are not presented ("" = they are)


def quarters(
    forecast: dict[str, Any], lines: list[dict[str, Any]] | None, case: str = "base"
) -> Quarters | None:
    """The next quarters for ``case`` with guidance and the Street; ``None`` when Stage 4 has none."""
    sched = schedules(forecast)
    q = (sched.get("quarters") or {}).get(case)
    if not isinstance(q, dict) or not q.get("rows"):
        return None
    rows = []
    for r in q.get("rows") or []:
        if not isinstance(r, dict) or not r.get("quarter"):
            continue
        g = r.get("guidance") if isinstance(r.get("guidance"), dict) else None
        if g is not None and _f(g.get("mid")) is None and _f(g.get("low")) is None:
            g = None
        qq = Quarter(str(r["quarter"]), _f(r.get("revenue")), str(r.get("method") or ""), g)
        rev = street_q(lines or [], "revenue", qq.quarter)
        qq.street_revenue = rev[0] if rev else None
        qq.street_eps = street_q(lines or [], "eps", qq.quarter)
        rows.append(qq)
    out = Quarters(rows, str(q.get("seasonality") or ""), str(q.get("last_reported") or ""))
    cy = current_year(forecast)
    if cy is not None and not cy.applied:
        out.withheld = f"the {short_period(cy.fy)} year-to-date is not reconciled with the annual figures" + (
            f" ({cy.reason.rstrip('.')})" if cy.reason else ""
        )
    elif out.seasonality.lower().startswith("even split"):
        out.withheld = (
            "no full year of quarters is reported, so a split of our annual revenue by quarter would be an "
            "even split, not the company's seasonality"
        )
    return out


def guidance_text(g: dict[str, Any] | None, fmt: Any) -> str:
    if not g:
        return ""
    lo, hi, mid = _f(g.get("low")), _f(g.get("high")), _f(g.get("mid"))
    if lo is not None and hi is not None and abs(hi - lo) > 1e-9:
        return f"{fmt(lo)} to {fmt(hi)}"
    return fmt(mid if mid is not None else lo)


def in_range(v: float, g: dict[str, Any]) -> str:
    """'within', 'above' or 'below' the guidance range (or its midpoint)."""
    lo, hi, mid = _f(g.get("low")), _f(g.get("high")), _f(g.get("mid"))
    lo = lo if lo is not None else mid
    hi = hi if hi is not None else mid
    if lo is None or hi is None:
        return ""
    tol = 1e-6 * max(1.0, abs(hi))
    if v < lo - tol:
        return "below"
    if v > hi + tol:
        return "above"
    return "within"


def signed_pct(v: float) -> str:
    """+1.2% / -0.8%; a gap that rounds to zero is "0.0%", never "-0.0%"."""
    x = round(v * 100, 1)
    return "0.0%" if x == 0 else f"{x:+.1f}%"


def quarter_rows(qt: Quarters) -> list[list[str]]:
    """The quarterly table (shared with the ``quarterly_estimates`` exhibit): our revenue, guidance and the
    Street's revenue, and the Street's EPS by basis."""
    has_g = any(r.guidance for r in qt.rows)
    has_s = any(r.street_revenue for r in qt.rows)
    eps_bases = []
    for r in qt.rows:
        for e in r.street_eps:
            if e.basis not in eps_bases:
                eps_bases.append(e.basis)
    head = ["Quarter", "Our revenue ($m)"]
    if has_g:
        head += ["Guidance ($m)", "vs guidance"]
    if has_s:
        head += ["Street revenue ($m)", "vs Street"]
    head += [f"Street EPS, {bs.label(b)} ($)" for b in eps_bases]
    rows = [head]
    for r in qt.rows:
        ours = r.revenue
        # every row is our estimate: marked E, as the annual columns are (FY26E)
        row = [short_period(r.quarter) + "E", f"{ours:,.0f}" if ours is not None else "-"]
        if has_g:
            g = r.guidance
            mid = _f(g.get("mid")) if g else None
            row += [
                guidance_text(g, lambda v: f"{v:,.0f}") if g else "-",
                signed_pct(ours / mid - 1) if g and mid and ours is not None else "-",
            ]
        if has_s:
            s = r.street_revenue
            row += [
                f"{s.median:,.0f} ({s.n})" if s else "-",
                signed_pct(ours / s.median - 1) if s and ours is not None and s.median else "-",
            ]
        eps = {e.basis: e for e in r.street_eps}
        row += [f"{eps[b].median:,.2f} ({eps[b].n})" if b in eps else "-" for b in eps_bases]
        rows.append(row)
    return rows


# ------------------------------------------------------------------ scenario checks
LINE_LABEL = {"revenue": "revenue", "operating_income": "operating income", "eps_diluted": "diluted EPS"}


def scenario_checks(forecast: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        c for c in schedules(forecast).get("scenario_checks") or [] if isinstance(c, dict) and c.get("case")
    ]
