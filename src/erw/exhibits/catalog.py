"""The exhibit library: every chart or table a report can carry, each declaring the data it needs.

A :class:`ChartDef` has

* ``applies(d)``: the reason it fits this company, or ``None`` when its data is missing or does not apply
  (no segment chart for a one-segment company, no free-cash-flow chart for a bank, no P/E band without a
  price history). Charts that do not apply are left out, never shown empty.
* ``build(d, options)``: a :class:`Built` exhibit: a Plotly figure or a table, plus a default takeaway
  title stated as a finding from the numbers, the units line and the source line.

Every number comes from the run's approved stages or from labelled optional context (Street data, uploaded
broker reports, price history); nothing is invented. Takeaways are drafts the analyst can rewrite.
"""

from __future__ import annotations

import math
import re
import statistics
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import plotly.graph_objects as go

from erw.exhibits import style as S
from erw.exhibits.data import Axis, ReportData, short_year
from erw.services import scorecard as sc

OURS = "our estimates"


@dataclass
class Built:
    fig: go.Figure | None = None
    table: list[list[str]] | None = None  # first row is the header
    takeaway: str = ""
    units: str = ""
    source: str = ""
    note: str = ""  # shown under the exhibit (e.g. "unrated risks are not plotted")
    missing: str = ""  # set when the exhibit cannot be drawn with its current settings

    @property
    def empty(self) -> bool:
        return self.fig is None and not self.table


@dataclass(frozen=True)
class ChartDef:
    key: str
    name: str
    family: str  # summary | financials | valuation | street | risk | other
    sections: tuple[str, ...]  # section-title keywords, in order of preference
    needs: str
    applies: Callable[[ReportData], str | None]
    build: Callable[[ReportData, dict[str, Any]], Built]
    kind: str = "chart"  # chart | table
    size: str = "column"  # column | wide
    default: bool = True  # part of the default exhibit set the Stage 6 agent proposes
    settings_help: str = ""  # what the "settings" box takes, when the chart needs analyst input
    front: int = 0  # >0: candidate for the PDF front page (lower first)
    order: int = 50  # default order inside its section
    extra: dict[str, Any] = field(default_factory=dict)


# ------------------------------------------------------------------ formatting helpers
def _ok(vals: list[float | None]) -> list[float]:
    return [v for v in vals if isinstance(v, (int, float)) and not math.isnan(v)]


def money(v: float | None, unit: str = "") -> str:
    """$ millions -> "$23.8bn" / "$540m"."""
    if v is None:
        return "n/a"
    if unit == "$bn" or (not unit and abs(v) >= 1000):
        return f"${v / 1000:,.1f}bn"
    return f"${v:,.0f}m"


def ps(v: float | None) -> str:
    return f"${v:,.2f}" if isinstance(v, (int, float)) else "n/a"


def pct(v: float | None, digits: int = 0, sign: bool = False) -> str:
    if v is None:
        return "n/a"
    return f"{v:+.{digits}%}" if sign else f"{v:.{digits}%}"


def cagr(a: float | None, b: float | None, years: int) -> float | None:
    if not a or not b or a <= 0 or b <= 0 or years <= 0:
        return None
    return float((b / a) ** (1 / years) - 1)


def ratio(a: list[float | None], b: list[float | None]) -> list[float | None]:
    return [x / y if x is not None and y not in (None, 0) else None for x, y in zip(a, b, strict=False)]


def _title_case(label: str) -> str:
    return label.title() if label.isupper() and len(label) > 3 else label


def _src(d: ReportData, *parts: str) -> str:
    return "Source: " + "; ".join(p for p in parts if p) + "."


def _est(d: ReportData, case: str = "base") -> str:
    return f"{OURS} ({case} case)" if d.forecast else ""


def _bar_colors(n_hist: int, n: int, color: str) -> list[str]:
    return [color if i < n_hist else S.fade(color) for i in range(n)]


def _fc_shade(fig: go.Figure, labels: list[str], n_hist: int) -> None:
    """Light band behind the estimate years, labelled "Estimates"."""
    if 0 < n_hist < len(labels):
        fig.add_vrect(
            x0=n_hist - 0.5,
            x1=len(labels) - 0.5,
            fillcolor=S.MID,
            opacity=0.55,
            line_width=0,
            layer="below",
            annotation_text="Estimates",
            annotation_position="top left",
            annotation_font={"size": 10, "color": S.FAINT},
        )


# ------------------------------------------------------------------ financials
def _rev_applies(d: ReportData) -> str | None:
    if not d.has("revenue", 3):
        return None
    n = len(_ok(d.annual("revenue")))
    fc = len(d.fc_line("revenue"))
    return f"{n} years of reported revenue" + (f" and {fc} forecast years" if fc else "")


def _rev_build(d: ReportData, o: dict[str, Any]) -> Built:
    labels, vals, n_hist = d.combined("revenue")
    div, unit = S.money_axis(_ok(vals))
    growth = [None] + [
        (b / a - 1) if a and b is not None else None for a, b in zip(vals[:-1], vals[1:], strict=False)
    ]
    fig = go.Figure()
    fig.add_bar(
        x=labels,
        y=[v / div if v is not None else None for v in vals],
        name=f"Revenue ({unit})",
        marker_color=_bar_colors(n_hist, len(vals), S.BLUE),
        hovertemplate="%{x}: %{y:,.1f}<extra></extra>",
    )
    fig.add_scatter(
        x=labels,
        y=growth,
        name="YoY growth (rhs)",
        yaxis="y2",
        mode="lines+markers",
        line={"color": S.ORANGE, "width": 2},
        marker={"size": 6},
        hovertemplate="%{x}: %{y:.1%}<extra></extra>",
    )
    _fc_shade(fig, labels, n_hist)
    S.apply(fig, y_title=unit, y2_title="YoY growth")
    h = _ok(vals[:n_hist])
    first, last = h[0], h[-1]
    g = cagr(first, last, len(h) - 1)
    text = f"Revenue grew from {money(first)} in {labels[0]} to {money(last)} in {labels[n_hist - 1]}"
    text += f" ({pct(g)} CAGR)" if g is not None else ""
    if len(vals) > n_hist and vals[-1] is not None:
        g2 = cagr(last, vals[-1], len(vals) - n_hist)
        text += f"; we forecast {money(vals[-1])} by {labels[-1]}" + (f" ({pct(g2)} a year)" if g2 else "")
    return Built(fig=fig, takeaway=text, units=f"{unit}; growth in %", source=_src(d, d.filings, _est(d)))


def _margin_series(d: ReportData) -> dict[str, tuple[list[str], list[float | None], int]]:
    out = {}
    labels, rev, n_hist = d.combined("revenue")
    for item, name in (
        ("gross_profit", "Gross margin"),
        ("operating_income", "Operating margin"),
        ("net_income", "Net margin"),
    ):
        _, vals, _ = d.combined(item)
        m = ratio(vals, rev)
        if len(_ok(m[:n_hist])) >= 3:
            out[name] = (labels, m, n_hist)
    return out


def _margins_applies(d: ReportData) -> str | None:
    if d.financial:
        return None  # margins on revenue mean little for a bank or insurer; ROE carries the story
    s = _margin_series(d)
    if len(s) < 2:
        return None
    return f"{' / '.join(n.split()[0].lower() for n in s)} margins reported for 3+ years"


def _margins_build(d: ReportData, o: dict[str, Any]) -> Built:
    fig = go.Figure()
    s = _margin_series(d)
    labels: list[str] = []
    n_hist = 0
    for i, (name, (labels, m, _n)) in enumerate(s.items()):
        fig.add_scatter(
            x=labels,
            y=m,
            name=name,
            mode="lines+markers",
            line={"color": S.series_color(i), "width": 2},
            marker={"size": 5},
            hovertemplate="%{x}: %{y:.1%}<extra>" + name + "</extra>",
        )
    _fc_shade(fig, labels, n_hist)
    S.apply(fig)
    fig.update_yaxes(tickformat=".0%")
    key = "Operating margin" if "Operating margin" in s else next(iter(s))
    _, m, n_hist = s[key]
    hist = _ok(m[:n_hist])
    text = f"{key} {pct(hist[-1], 1)} in {labels[n_hist - 1]} vs {pct(hist[0], 1)} in {labels[0]}"
    if len(m) > n_hist and m[-1] is not None:
        text += f"; base case {pct(m[-1], 1)} by {labels[-1]}"
    return Built(fig=fig, takeaway=text, units="% of revenue", source=_src(d, d.filings, _est(d)))


def _seg_def(axis: str) -> ChartDef:
    def find(d: ReportData) -> Axis | None:
        return next((a for a in d.axes() if a.axis == axis), None)

    def applies(d: ReportData) -> str | None:
        a = find(d)
        if not a:
            return None
        plural = {"geography": "geographies"}.get(a.title, a.title + "s")
        return f"{len(a.members)} {plural} add up to reported revenue" + (
            " (forecast by the model)" if len(a.periods) > a.n_hist else ""
        )

    def build(d: ReportData, o: dict[str, Any]) -> Built:
        a = find(d)
        assert a is not None
        allv = [sum(v or 0 for v in col) for col in zip(*a.members.values(), strict=False)]
        div, unit = S.money_axis(allv)
        fig = go.Figure()
        for i, (name, vals) in enumerate(a.members.items()):
            color = S.series_color(i)
            fig.add_bar(
                x=a.periods,
                y=[v / div if v is not None else None for v in vals],
                name=_title_case(name),
                marker_color=_bar_colors(a.n_hist, len(vals), color),
                hovertemplate="%{x}: %{y:,.1f}<extra>" + _title_case(name) + "</extra>",
            )
        _fc_shade(fig, a.periods, a.n_hist)
        S.apply(fig, y_title=unit)
        fig.update_layout(barmode="stack", legend={"traceorder": "normal"})
        last = a.n_hist - 1
        tot_last = sum(v[last] or 0 for v in a.members.values())
        tot_first = sum(v[0] or 0 for v in a.members.values())
        top = max(a.members, key=lambda n: a.members[n][last] or 0)
        share_l = (a.members[top][last] or 0) / tot_last if tot_last else None
        share_f = (a.members[top][0] or 0) / tot_first if tot_first else None
        text = f"{_title_case(top)} is {pct(share_l)} of revenue in {a.periods[last]}"
        if share_f is not None and share_l is not None and abs(share_l - share_f) >= 0.01:
            text += f", {'up' if share_l > share_f else 'down'} from {pct(share_f)} in {a.periods[0]}"
        return Built(
            fig=fig,
            takeaway=text,
            units=unit,
            source=_src(
                d, d.filings + f", revenue by {a.title}", _est(d) if len(a.periods) > a.n_hist else ""
            ),
        )

    title = {
        "segment": "Revenue by segment",
        "product": "Revenue by product line",
        "geography": "Revenue by geography",
    }
    return ChartDef(
        key=f"segments_{axis}",
        name=title[axis],
        family="financials",
        sections=("business", "thesis", "investment summary", "estimates", "summary"),
        needs=f"Stage 3 revenue split by {axis} (2+ lines adding up to revenue, 2+ years)",
        applies=applies,
        build=build,
        default=True,
        order={"segment": 10, "product": 11, "geography": 12}[axis],
        front=3 if axis != "geography" else 0,
    )


def _fcf_applies(d: ReportData) -> str | None:
    if d.financial or not (d.has("cfo") and d.has("capex")):
        return None
    return "operating cash flow and capex reported for 3+ years"


def _fcf_build(d: ReportData, o: dict[str, Any]) -> Built:
    ni = d.annual("net_income")
    fcf = d.reported_fcf()
    conv = ratio(fcf, ni)
    labels = d.hist_labels
    div, unit = S.money_axis(_ok(fcf))
    fig = go.Figure()
    fig.add_bar(
        x=labels,
        y=[v / div if v is not None else None for v in fcf],
        name=f"Free cash flow ({unit})",
        marker_color=S.BLUE,
        hovertemplate="%{x}: %{y:,.1f}<extra></extra>",
    )
    fig.add_scatter(
        x=labels,
        y=conv,
        name="FCF / net income (rhs)",
        yaxis="y2",
        mode="lines+markers",
        line={"color": S.ORANGE, "width": 2},
        hovertemplate="%{x}: %{y:.0%}<extra></extra>",
    )
    S.apply(fig, y_title=unit, y2_title="FCF / net income")
    last = next((i for i in range(len(fcf) - 1, -1, -1) if fcf[i] is not None), 0)
    text = f"Free cash flow of {money(fcf[last])} in {labels[last]}"
    if conv[last] is not None:
        text += f", {pct(conv[last])} of net income"
    return Built(
        fig=fig,
        takeaway=text,
        units=f"{unit}; FCF = operating cash flow - capex",
        source=_src(d, d.filings),
    )


def _returns_applies(d: ReportData) -> str | None:
    div, buy = d.annual("dividends"), d.annual("buybacks")
    yrs = sum(1 for a, b in zip(div, buy, strict=False) if (a or 0) or (b or 0))
    if yrs < 3:
        return None
    parts = [n for n, s in (("dividends", div), ("buybacks", buy)) if _ok(s)]
    return f"{' and '.join(parts)} paid in {yrs} years"


def _returns_build(d: ReportData, o: dict[str, Any]) -> Built:
    labels = d.hist_labels
    div = [abs(v) if v is not None else None for v in d.annual("dividends")]
    buy = [abs(v) if v is not None else None for v in d.annual("buybacks")]
    tot = [(a or 0) + (b or 0) for a, b in zip(div, buy, strict=False)]
    dv, unit = S.money_axis(tot)
    fig = go.Figure()
    for i, (name, s) in enumerate((("Dividends", div), ("Buybacks", buy))):
        if _ok(s):
            fig.add_bar(
                x=labels,
                y=[v / dv if v is not None else None for v in s],
                name=name,
                marker_color=S.series_color(i),
                hovertemplate="%{x}: %{y:,.1f}<extra>" + name + "</extra>",
            )
    ni = d.annual("net_income")
    payout = ratio(tot, ni)  # type: ignore[arg-type]
    if len(_ok(payout)) >= 3:
        fig.add_scatter(
            x=labels,
            y=payout,
            name="Total payout / net income (rhs)",
            yaxis="y2",
            mode="lines+markers",
            line={"color": S.INK_2, "width": 1.5, "dash": "dot"},
        )
        S.apply(fig, y_title=unit, y2_title="payout")
    else:
        S.apply(fig, y_title=unit)
    fig.update_layout(barmode="stack")
    text = f"{money(tot[-1])} returned to shareholders in {labels[-1]}"
    parts = [f"{n} {money(s[-1])}" for n, s in (("dividends", div), ("buybacks", buy)) if s[-1]]
    if parts:
        text += f" ({', '.join(parts)})"
    return Built(fig=fig, takeaway=text, units=unit, source=_src(d, d.filings + ", cash flow statement"))


def _roe_series(d: ReportData) -> tuple[list[str], list[float | None]]:
    ni, eq = d.annual("net_income"), d.year_end("equity")
    roe: list[float | None] = []
    for i, n in enumerate(ni):
        base = [e for e in eq[max(0, i - 1) : i + 1] if e]
        roe.append(n / (sum(base) / len(base)) if n is not None and base else None)
    return d.hist_labels, roe


def _roe_applies(d: ReportData) -> str | None:
    labels, roe = _roe_series(d)
    if len(_ok(roe)) < 3:
        return None
    return "net income and shareholders' equity for 3+ years" + (
        " (the key return measure for a financial)" if d.financial else ""
    )


def _roe_build(d: ReportData, o: dict[str, Any]) -> Built:
    labels, roe = _roe_series(d)
    fig = go.Figure()
    fig.add_bar(
        x=labels,
        y=roe,
        name="Return on equity",
        marker_color=S.BLUE,
        hovertemplate="%{x}: %{y:.1%}<extra></extra>",
    )
    vals = _ok(roe)
    avg = sum(vals) / len(vals)
    S.ref_line(fig, avg, f"{len(vals)}-yr average {pct(avg, 1)}", color=S.INK_2)
    S.apply(fig, legend=False)
    fig.update_yaxes(tickformat=".0%")
    last = next(v for v in reversed(roe) if v is not None)
    return Built(
        fig=fig,
        takeaway=f"Return on equity {pct(last, 1)} in {labels[-1]} "
        f"vs a {len(vals)}-year average of {pct(avg, 1)}",
        units="net income / average shareholders' equity",
        source=_src(d, d.filings),
    )


def _eps_applies(d: ReportData) -> str | None:
    if not d.has("eps_diluted", 3):
        return None
    return "diluted EPS reported for 3+ years" + (" and forecast" if d.fc_line("eps_diluted") else "")


def _eps_build(d: ReportData, o: dict[str, Any]) -> Built:
    labels, vals, n_hist = d.combined("eps_diluted")
    fig = go.Figure()
    fig.add_bar(
        x=labels,
        y=vals,
        name="Diluted EPS ($)",
        marker_color=_bar_colors(n_hist, len(vals), S.BLUE),
        hovertemplate="%{x}: $%{y:,.2f}<extra></extra>",
        text=[f"{v:,.2f}" if v is not None else "" for v in vals],
        textposition="outside",
        textfont={"size": 10, "color": S.INK_2},
        cliponaxis=False,
    )
    _fc_shade(fig, labels, n_hist)
    S.apply(fig, legend=False, y_title="$ per share")
    h = _ok(vals[:n_hist])
    text = f"Diluted EPS {ps(h[-1])} in {labels[n_hist - 1]}"
    if len(vals) > n_hist and vals[-1] is not None:
        g = cagr(h[-1], vals[-1], len(vals) - n_hist)
        text += f"; we forecast {ps(vals[-1])} by {labels[-1]}" + (f" ({pct(g)} CAGR)" if g else "")
    return Built(fig=fig, takeaway=text, units="$ per share, diluted", source=_src(d, d.filings, _est(d)))


def _scen_applies(d: ReportData) -> str | None:
    cases = [c for c in d.cases if d.fc_line("revenue", c)]
    if len(cases) < 2:
        return None
    return f"{len(cases)} forecast cases ({', '.join(cases)})"


def _scen_build(d: ReportData, o: dict[str, Any]) -> Built:
    fig = go.Figure()
    hist = d.annual("revenue")
    labels = d.hist_labels
    allv = _ok(hist)
    finals: dict[str, float] = {}
    colors = {"base": S.BLUE, "upside": S.TEAL, "downside": S.ORANGE}
    for c in d.cases:
        fc = d.fc_line("revenue", c)
        if not fc:
            continue
        allv += _ok(fc)
        if fc[-1] is not None:
            finals[c] = fc[-1]
    div, unit = S.money_axis(allv)
    fig.add_scatter(
        x=labels,
        y=[v / div if v is not None else None for v in hist],
        name="Reported",
        mode="lines+markers",
        line={"color": S.INK, "width": 2},
    )
    for c in d.cases:
        fc = d.fc_line("revenue", c)
        if not fc:
            continue
        x = [labels[-1], *d.fc_periods(c)[: len(fc)]]
        y = [hist[-1], *fc]
        w = d.weights.get(c)
        fig.add_scatter(
            x=x,
            y=[v / div if v is not None else None for v in y],
            name=f"{c.title()}" + (f" ({w:.0%})" if w is not None else ""),
            mode="lines+markers",
            line={"color": colors.get(c, S.FAINT), "width": 2, "dash": "solid" if c == "base" else "dash"},
        )
    S.apply(fig, y_title=unit)
    last = d.fc_periods()[-1] if d.fc_periods() else ""
    lo, hi = min(finals.values()), max(finals.values())
    return Built(
        fig=fig,
        takeaway=f"{last} revenue ranges from {money(lo)} to {money(hi)} across our cases"
        + (f" (base {money(finals['base'])})" if "base" in finals else ""),
        units=unit,
        source=_src(d, d.filings, f"{OURS} (Stage 4 cases)"),
    )


def _bank_rows(d: ReportData, nh: int, nf: int) -> list[tuple[str, list[str]]]:
    """The bank template's lines (erw.engine.bank_model): the reported base year in the last history
    column, then the forecast; none for another model."""
    st = d.statement("base")
    periods = list(st.get("periods") or [])
    if st.get("template") != "bank" or not periods or not str(periods[0]).endswith("A"):
        return []
    out: list[tuple[str, list[str]]] = []
    for label, part, item in (
        ("Net interest margin", "ratios", "nim"),
        ("Efficiency ratio", "ratios", "efficiency_ratio"),
        ("ROTCE", "ratios", "rotce"),
        ("CET1 ratio", "ratios", "cet1_ratio"),
    ):
        vals = list((st.get(part) or {}).get(item) or [])
        if not any(isinstance(v, (int, float)) for v in vals):
            continue
        cells = ["-"] * (nh - 1) + [pct(v, 1) if isinstance(v, (int, float)) else "-" for v in vals[: nf + 1]]
        out.append((label, cells + ["-"] * (nh + nf - len(cells))))
    return out


def _saas_rows(d: ReportData, nh: int, nf: int, div: float, unit: str) -> list[tuple[str, list[str]]]:
    """The SaaS template's lines (erw.engine.saas_model): the reported base year in the last history
    column, then the forecast; only lines the company reports or the model calculates; none for another
    model."""
    st = d.statement("base")
    periods = list(st.get("periods") or [])
    sa = st.get("saas") if st.get("template") == "saas" else None
    if not isinstance(sa, dict) or not periods or not str(periods[0]).endswith("A"):
        return []
    out: list[tuple[str, list[str]]] = []
    for label, block, item, kind in (
        (f"Ending ARR ({unit})", "arr", "ending", "m"),
        ("Net revenue retention", "arr", "nrr", "%"),
        (f"Billings ({unit})", "billings", "billings", "m"),
        (f"FCF less SBC ({unit})", "cash", "fcf_less_sbc", "m"),
        ("Rule of 40", "cash", "rule_of_40", "%"),
    ):
        vals = list((sa.get(block) or {}).get(item) or [])
        if sum(isinstance(v, (int, float)) for v in vals) < 2:
            continue
        cells = ["-"] * (nh - 1) + [
            (pct(v, 1) if kind == "%" else f"{v / div:,.1f}") if isinstance(v, (int, float)) else "-"
            for v in vals[: nf + 1]
        ]
        out.append((label, cells + ["-"] * (nh + nf - len(cells))))
    return out


def _retail_rows(d: ReportData, hist_idx: list[int], nf: int) -> list[tuple[str, list[str]]]:
    """A retailer's comparable sales and store count: reported years (Stage 3), then the retail template's."""
    from erw.exhibits import retail as rx

    out: list[tuple[str, list[str]]] = []
    for label, key in (("Comparable sales", "comp"), ("Stores", "stores")):
        x, y, n = rx.series(d, key)
        got = dict(zip(x[:n], y[:n], strict=True))
        cells: list[float | None] = [got.get(d.hist_labels[i]) for i in hist_idx]
        cells += [*y[n : n + nf], *[None] * max(nf - len(y[n:]), 0)]
        if sum(v is not None for v in cells) >= 2:
            fmt = ".1%" if key == "comp" else ",.0f"
            out.append((label, [format(v, fmt) if v is not None else "-" for v in cells]))
    return out


def _kfin_applies(d: ReportData) -> str | None:
    return "reported revenue (and forecast when approved)" if d.has("revenue", 2) else None


def _kfin_build(d: ReportData, o: dict[str, Any]) -> Built:
    nh = min(3, len(d.fy_ends))
    labels = d.hist_labels[-nh:] + d.fc_periods()[:3]
    hist_idx = list(range(len(d.fy_ends) - nh, len(d.fy_ends)))

    def row(item: str) -> list[float | None]:
        h = d.annual(item)
        fc = d.fc_line(item)
        return [h[i] for i in hist_idx] + (fc[:3] if fc else [None] * (len(labels) - nh))

    rev = row("revenue")
    prev = d.annual("revenue")[len(d.fy_ends) - nh - 1] if len(d.fy_ends) > nh else None
    seq = [prev, *rev]
    growth = [(b / a - 1) if a and b is not None else None for a, b in zip(seq[:-1], seq[1:], strict=False)]
    ends = [int(digits.group()) if (digits := re.search(r"\d+", x)) else 0 for x in labels[nh - 1 : nh + 1]]
    if len(ends) == 2 and ends[1] - ends[0] != 1:
        growth[nh] = None  # the forecast starts later than the next year: that ratio is not one year's growth
    div, unit = S.money_axis(_ok(rev))
    rows: list[tuple[str, list[str]]] = [
        (f"Revenue ({unit})", [f"{v / div:,.1f}" if v is not None else "-" for v in rev]),
        ("Growth", [pct(g, 1) if g is not None else "-" for g in growth]),
    ]
    if not d.financial:
        for item, name in (("gross_profit", "Gross margin"), ("operating_income", "Operating margin")):
            m = ratio(row(item), rev)
            if len(_ok(m)) >= 2:
                rows.append((name, [pct(v, 1) if v is not None else "-" for v in m]))
    ni = row("net_income")
    if _ok(ni):
        rows.append((f"Net income ({unit})", [f"{v / div:,.1f}" if v is not None else "-" for v in ni]))
    eps = row("eps_diluted")
    if _ok(eps):
        rows.append(("Diluted EPS ($)", [f"{v:,.2f}" if v is not None else "-" for v in eps]))
    fcf_basis = ""
    if d.financial:
        _, roe = _roe_series(d)
        rows.append(
            (
                "ROE",
                [pct(roe[i], 1) if roe[i] is not None else "-" for i in hist_idx]
                + ["-"] * (len(labels) - nh),
            )
        )
        rows += _bank_rows(d, nh, len(labels) - nh)
    elif d.has("cfo") and d.has("capex"):
        rep = d.reported_fcf()
        fcf_h = [rep[i] for i in hist_idx]
        fcf_all, fcf_basis = d.forecast_fcf()
        fcf_f = fcf_all[:3]
        fcf = fcf_h + (fcf_f or [None] * (len(labels) - nh))
        rows.append((f"Free cash flow ({unit})", [f"{v / div:,.1f}" if v is not None else "-" for v in fcf]))
        rows += _saas_rows(d, nh, len(labels) - nh, div, unit)
        rows += _retail_rows(d, hist_idx, len(labels) - nh)
    table = [["", *labels], *[[n, *cells] for n, cells in rows]]
    text = f"Key financials, {labels[0]}-{labels[-1]}"
    if growth and growth[nh - 1] is not None:
        text += f": revenue {money(rev[nh - 1])} in {labels[nh - 1]} ({pct(growth[nh - 1], 1, sign=True)})"
        if len(growth) > nh and growth[nh] is not None:
            text += f", {pct(growth[nh], 1, sign=True)} forecast for {labels[nh]}"
    note = (
        "Free cash flow: operating cash flow less capex"
        + (" and capitalised software" if d.capitalises_software() else "")
        + (f"; estimates are {fcf_basis} (the forecast has no cash flow statement)." if fcf_basis else ".")
        if any(r[0].startswith("Free cash flow") for r in rows)
        else ""
    )
    return Built(
        table=table,
        takeaway=text,
        units=f"{unit} unless stated; E = our estimates",
        source=_src(d, d.filings, _est(d)),
        note=note,
    )


# ------------------------------------------------------------------ valuation
def broker_views(d: ReportData) -> list[dict[str, Any]]:
    """Broker views with a price target. Aggregator views (Capital IQ / Yahoo consensus) are left out so
    broker statistics count brokers only."""
    return [
        v
        for v in d.broker_views
        if isinstance(v, dict)
        and str(v.get("source_kind") or "broker") != "aggregator"
        and isinstance(v.get("price_target"), (int, float))
    ]


def primary_method(d: ReportData) -> str:
    """Stage 5's price-target method key (``pe``, ``ev_sales``, ``p_b`` ...), or "" on older payloads."""
    inp = d.valuation.get("inputs") or {}
    for m in (
        (d.valuation.get("price_target") or {}).get("method"),
        (inp.get("target") or {}).get("method"),
        ((inp.get("method") or {}).get("primary") or {}).get("method"),
        ((d.valuation.get("method_choice") or {}).get("primary") or {}).get("method"),
    ):
        if m:
            return str(m)
    return ""


def _stage5_ff(d: ReportData) -> list[dict[str, Any]]:
    """Stage 5's own football-field rows when it provides them: valuation methods from ``football_field``
    (the price-target method first, then cross-checks), then market rows (broker and consensus targets,
    52-week range) from ``football_extra`` (older payloads kept those in ``football_field``)."""
    out = []
    raw = [*(d.valuation.get("football_field") or []), *(d.valuation.get("football_extra") or [])]
    for r in raw:
        if not isinstance(r, dict) or r.get("kind") not in ("method", "broker", "consensus", "52w"):
            continue
        lo, hi = _num(r.get("low")), _num(r.get("high"))
        if lo is None or hi is None:
            continue
        label = str(r.get("label") or r.get("method") or r["kind"]).replace("_", " ")
        case = str(r.get("case") or "")
        out.append(
            {
                "label": label[:1].upper() + label[1:],
                "low": min(lo, hi),
                "high": max(lo, hi),
                "mid": _num(r.get("mid")) if r.get("mid") is not None else _num(r.get("blended")),
                "kind": "method" if r["kind"] == "method" else "market",
                "role": "cross-check" if case == "cross-check" else ("target" if case else ""),
            }
        )
    rank = {"target": 0, "": 1, "cross-check": 2}
    out.sort(key=lambda r: (r["kind"] != "method", rank[str(r["role"])]))  # stable: Stage 5's order within
    return out


def _ff_rows(d: ReportData) -> list[dict[str, Any]]:
    """Football-field rows: Stage 5's own rows when it gives them; else each method across cases, then
    the 52-week range and Street (broker) targets."""
    own = _stage5_ff(d)
    if any(r["kind"] == "method" for r in own):
        return own
    labels = {
        "dcf_perpetuity": "DCF (perpetuity growth)",
        "dcf_exit_multiple": "DCF (exit multiple)",
        "comps": "Trading comparables",
        "ddm": "Dividend discount",
        "residual_income": "Residual income",
        "sotp": "Sum of the parts",
    }
    by: dict[str, dict[str, float]] = {}
    for m in d.valuation.get("methods") or []:
        if isinstance(m, dict) and isinstance(m.get("value_per_share"), (int, float)):
            by.setdefault(str(m.get("method")), {})[str(m.get("case") or "base")] = float(
                m["value_per_share"]
            )
    rows = []
    for meth, cases in by.items():
        vals = list(cases.values())
        rows.append(
            {
                "label": labels.get(meth, meth.replace("_", " ").title()),
                "low": min(vals),
                "high": max(vals),
                "mid": cases.get("base", statistics.median(vals)),
                "kind": "method",
            }
        )
    if d.prices:
        cut = _date_back(d, 365)
        yr = [p for t, p in d.prices if t >= cut]
        if len(yr) >= 10:
            rows.append(
                {
                    "label": "52-week trading range",
                    "low": min(yr),
                    "high": max(yr),
                    "mid": None,
                    "kind": "market",
                }
            )
    tg = [float(v["price_target"]) for v in broker_views(d)]
    if len(tg) >= 2:
        rows.append(
            {
                "label": f"Street targets ({len(tg)})",
                "low": min(tg),
                "high": max(tg),
                "mid": statistics.median(tg),
                "kind": "market",
            }
        )
    return rows


def _date_back(d: ReportData, days: int) -> str:
    end = date.fromisoformat(d.prices[-1][0]) if d.prices else d.as_of_date()
    return date.fromordinal(end.toordinal() - days).isoformat()


def _ff_applies(d: ReportData) -> str | None:
    rows = _ff_rows(d)
    meth = [r for r in rows if r["kind"] == "method"]
    if not meth or (len(rows) < 2 and meth[0]["low"] == meth[0]["high"]):
        return None
    return f"{len(meth)} valuation method(s) across cases" + (
        ", with market ranges" if len(rows) > len(meth) else ""
    )


def _ff_build(d: ReportData, o: dict[str, Any]) -> Built:
    rows = _ff_rows(d)[::-1]
    fig = go.Figure()
    for r in rows:
        color = (
            S.FAINT
            if r["kind"] != "method"
            else (S.fade(S.BLUE, 0.55) if r.get("role") == "cross-check" else S.BLUE)
        )
        fig.add_bar(
            y=[r["label"]],
            x=[r["high"] - r["low"]],
            base=[r["low"]],
            orientation="h",
            marker_color=color,
            width=0.5,
            showlegend=False,
            hovertemplate=f"{r['label']}: {ps(r['low'])} - {ps(r['high'])}<extra></extra>",
            text=[
                f"{r['low']:,.0f}"
                if round(r["low"]) == round(r["high"])
                else f"{r['low']:,.0f} - {r['high']:,.0f}"
            ],
            textposition="outside",
            textfont={"size": 10, "color": S.INK_2},
            cliponaxis=False,
        )
        if r.get("mid") is not None:
            fig.add_scatter(
                y=[r["label"]],
                x=[r["mid"]],
                mode="markers",
                marker={"color": S.INK, "size": 9, "symbol": "line-ns-open", "line": {"width": 2}},
                showlegend=False,
                hoverinfo="skip",
            )
    price, w = d.price, d.weighted
    tgt = d.target or w
    # labels above the plot, each on the outer side of its line so they never overlap
    tgt_right = bool(tgt and price and tgt >= price)
    if price:
        fig.add_vline(
            x=price,
            line={"color": S.INK, "dash": "dot", "width": 1.2},
            annotation={"text": f"Price {ps(price)}", "font": {"size": 10, "color": S.INK}, "yshift": 12},
            annotation_position="top left" if tgt_right else "top right",
        )
    if tgt:
        fig.add_vline(
            x=tgt,
            line={"color": S.ORANGE, "width": 1.5},
            annotation={
                "text": f"{'Target' if d.target else 'Weighted value'} {ps(tgt)}",
                "font": {"size": 10, "color": S.ORANGE},
                "yshift": 12,
            },
            annotation_position="top right" if tgt_right else "top left",
        )
    S.apply(fig, legend=False, height=max(220, 70 + 48 * len(rows)), x_title="$ per share")
    fig.update_layout(margin={"r": 70, "t": 36})
    fig.update_yaxes(showgrid=False, zeroline=False)
    fig.update_xaxes(showgrid=True, gridcolor=S.GRID)
    text = (
        f"Probability-weighted value {ps(w)} vs a {ps(price)} share price "
        f"({pct(w / price - 1, 0, sign=True)})"
        if w and price
        else "Value per share by method and case"
    )
    if d.target and price:
        text = (
            f"Price target {ps(d.target)} vs a {ps(price)} share price "
            f"({pct(d.target / price - 1, 0, sign=True)})"
            + (f"; {_dcf_label(d)} {ps(w)}" if w and not _dcf_excluded(d) else "")
        )
    src = [_est(d) and f"{OURS} (Stage 5 valuation)"]
    if any(r["kind"] == "market" for r in rows):
        src += [d.price_source] if d.prices else []
        src += ["broker reports (uploaded)"] if broker_views(d) else []
    return Built(
        fig=fig,
        takeaway=text,
        units="$ per share; bars span downside to upside case, tick = base case"
        + ("; pale bars are cross-checks" if any(r.get("role") == "cross-check" for r in rows) else ""),
        source=_src(d, *src),
    )


def _dcf_label(d: ReportData) -> str:
    """What the DCF value next to the target is: the general DCF's, or an industry template's own."""
    return str(sc.dcf_cross_check(d.valuation, d.forecast).get("label") or "probability-weighted DCF value")


def _dcf_excluded(d: ReportData) -> bool:
    """The method choice leaves the DCF out: an exhibit built on it values nothing the business has."""
    return not sc.dcf_used(d.valuation)


def _sens_def(key: str, name: str, order: int, default: bool, dcf: bool = False) -> ChartDef:
    def grid(d: ReportData) -> dict[str, Any] | None:
        if dcf and not sc.general_dcf_is_ours(d.valuation):
            return None
        s = (d.valuation.get("sensitivities") or {}).get(key)
        if isinstance(s, dict):
            g = s.get("grid") if isinstance(s.get("grid"), dict) else s
            if isinstance(g, dict) and g and all(isinstance(v, dict) for v in g.values()):
                return {"title": s.get("title", ""), "grid": g}
        return None

    def applies(d: ReportData) -> str | None:
        g = grid(d)
        if not g:
            return None
        r = len(g["grid"])
        c = len(next(iter(g["grid"].values())))
        return f"Stage 5 {r}x{c} sensitivity grid"

    def build(d: ReportData, o: dict[str, Any]) -> Built:
        g = grid(d)
        assert g is not None
        rows = list(g["grid"])
        cols = list(next(iter(g["grid"].values())))
        z = [[_num(g["grid"][r].get(c)) for c in cols] for r in rows]
        flat = [v for row in z for v in row if v is not None]
        price = d.price
        mid = price if price else statistics.median(flat)
        lo, hi = min(flat), max(flat)
        span = max(abs(hi - mid), abs(mid - lo)) or 1.0
        fig = go.Figure(
            go.Heatmap(
                z=z,
                x=cols,
                y=rows,
                zmin=mid - span,
                zmax=mid + span,
                colorscale=S.DIVERGING,
                showscale=False,
                text=[[f"{v:,.0f}" if v is not None else "" for v in row] for row in z],
                texttemplate="%{text}",
                textfont={"size": 11},
                hovertemplate="%{y}, %{x}: $%{z:,.2f}<extra></extra>",
                xgap=1,
                ygap=1,
            )
        )
        S.apply(fig, legend=False)
        fig.update_yaxes(autorange="reversed", showgrid=False, zeroline=False)
        fig.update_xaxes(side="top", showgrid=False)
        axis_r, _, axis_c = key.partition("_x_")
        names = {
            "wacc": "WACC",
            "terminal_growth": "terminal growth",
            "exit_multiple": "exit multiple",
            "growth": "revenue growth",
            "margin": "operating margin",
            "target_multiple": "target multiple",
            "metric": "the forward metric vs our model",
        }
        axis_r, axis_c = (
            names.get(axis_r, axis_r.replace("_", " ")),
            names.get(axis_c, axis_c.replace("_", " ")),
        )
        above = sum(v > price for v in flat) if price else None
        text = f"Value ranges {ps(lo)}-{ps(hi)} per share across {axis_r} and {axis_c}"
        if above is not None:
            text += f"; {above} of {len(flat)} cells sit above the {ps(price)} price"
        ri, ci = len(rows) // 2, len(cols) // 2
        mid_row = z[ri] if key == "target_multiple_x_metric" and len(rows) % 2 and len(cols) % 2 else []
        if mid_row and None not in (mid_row[ci], mid_row[0], mid_row[-1]):
            metric = str(cols[ci]).split()[0] if str(cols[ci]).split() else "the metric"
            text = (
                f"At {rows[ri]} our estimates give {ps(mid_row[ci])}; {metric} "
                f"{str(cols[0]).split()[-1]} to {str(cols[-1]).split()[-1]} moves it to "
                f"{ps(mid_row[0])}-{ps(mid_row[-1])}"
            )
        return Built(
            fig=fig,
            takeaway=text,
            units="$ per share; blue above the share price, red below",
            source=_src(d, f"{OURS} (Stage 5 sensitivity)"),
        )

    return ChartDef(
        key=f"sens_{key}",
        name=name,
        family="valuation",
        sections=("valuation", "expected return", "downside"),
        needs=f"Stage 5 sensitivity grid '{key}'",
        applies=applies,
        build=build,
        order=order,
        default=default,
    )


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _cases_applies(d: ReportData) -> str | None:
    vals = {c: d.case_value(c) for c in ("downside", "base", "upside")}
    if sum(v is not None for v in vals.values()) < 2:
        return None
    return "values per share for " + ", ".join(c for c, v in vals.items() if v is not None)


def _cases_build(d: ReportData, o: dict[str, Any]) -> Built:
    cases = [(c, d.case_value(c)) for c in ("downside", "base", "upside")]
    cases = [(c, v) for c, v in cases if v is not None]
    w = d.case_weighted
    labels = [f"{c.title()}" + (f" ({d.weights[c]:.0%})" if c in d.weights else "") for c, _ in cases]
    vals = [v for _, v in cases]
    colors = {"downside": S.ORANGE, "base": S.BLUE, "upside": S.TEAL}
    if w is not None:
        labels.append("Weighted")
        vals.append(w)
    fig = go.Figure(
        go.Bar(
            x=labels,
            y=vals,
            marker_color=[colors.get(c, S.BLUE) for c, _ in cases] + ([S.INK_2] if w is not None else []),
            text=[f"${v:,.0f}" for v in vals],
            textposition="outside",
            cliponaxis=False,
            textfont={"size": 11, "color": S.INK_2},
            hovertemplate="%{x}: $%{y:,.2f}<extra></extra>",
        )
    )
    price = d.price
    if price:
        S.ref_line(fig, price, f"Price {ps(price)}")
    S.apply(fig, legend=False, y_title="$ per share")
    parts = [f"{c} {ps(v)}" for c, v in cases]
    text = "Scenario values: " + ", ".join(parts)
    if price:
        text += f" vs a {ps(price)} price"
    return Built(
        fig=fig,
        takeaway=text,
        units="$ per share; case weights in brackets",
        source=_src(d, f"{OURS} (Stage 4 cases, Stage 5 valuation)"),
    )


def _case_risks_applies(d: ReportData) -> str | None:
    from erw.engine import shocks

    if any(shocks.summary(d.forecast, c) for c in shocks.CASES):
        return "upside and downside cases built from named risks (Stage 4)"
    return None


def _case_risks_build(d: ReportData, o: dict[str, Any]) -> Built:
    from erw.engine import shocks

    rows = [["Case", "What happens", "Effect in the model", "Where the size comes from"]]
    for case in shocks.CASES:
        for s in shocks.summary(d.forecast, case):
            for e in s["effects"]:
                text = str(e["text"])
                why = str(e["source"]) + (f" {e['note']}" if e["note"] else "")
                rows.append([shocks.NAMES[case], str(s["label"]), text[:1].upper() + text[1:], why])
    down = shocks.summary(d.forecast, "downside")
    lead = "What the upside and downside cases assume"
    if down:
        lead = "The downside assumes: " + "; ".join(str(s["label"]).lower() for s in down)
    return Built(table=rows, takeaway=lead, units="", source=_src(d, f"{OURS} (Stage 4 cases)"))


def _rdcf_applies(d: ReportData) -> str | None:
    if _dcf_excluded(d):
        return None
    r = d.valuation.get("reverse_dcf") or {}
    if isinstance(r.get("implied_growth_path"), dict) and isinstance(r.get("base_growth_path"), dict):
        return "reverse DCF solved for the current share price"
    return None


def _rdcf_build(d: ReportData, o: dict[str, Any]) -> Built:
    r = d.valuation["reverse_dcf"]
    imp, base = r["implied_growth_path"], r["base_growth_path"]
    xs = [short_year(k) for k in imp]
    fig = go.Figure()
    fig.add_bar(
        x=xs,
        y=[base.get(k) for k in imp],
        name="Our base case",
        marker_color=S.BLUE,
        hovertemplate="%{x}: %{y:.1%}<extra>base</extra>",
    )
    fig.add_bar(
        x=xs,
        y=list(imp.values()),
        name="Implied by the share price",
        marker_color=S.ORANGE,
        hovertemplate="%{x}: %{y:.1%}<extra>implied</extra>",
    )
    S.apply(fig)
    fig.update_yaxes(tickformat=".0%")
    k0 = next(iter(imp))
    text = (
        f"The {ps(_num(r.get('price')))} price implies {pct(imp[k0], 1)} revenue growth in "
        f"{short_year(k0)} vs our {pct(base.get(k0), 1)}"
    )
    return Built(
        fig=fig,
        takeaway=text,
        units="revenue growth, % a year",
        source=_src(d, f"{OURS} (Stage 5 reverse DCF)"),
    )


# ------------------------------------------------------------------ key assumptions vs benchmarks
def _kassum_applies(d: ReportData) -> str | None:
    periods = (d.statement().get("periods")) or []
    return f"{len(periods) - 1} forecast years" if len(periods) > 1 else None


def _kassum_range(b: Any, unit: str) -> str:
    from erw.engine.sanity import fmt

    if b is None or not b.ok:
        return "n/a"
    return f"{fmt(b.low, unit)} to {fmt(b.high, unit)}"


def _kassum_build(d: ReportData, o: dict[str, Any]) -> Built:
    """Each key forecast assumption next to the company's own history, the industry (or peer) range and the
    Street, with the analyst's reason where it sits outside one. A yardstick that could not be read is
    "n/a", and the note under the table says which and why."""
    from erw.engine.sanity import fmt
    from erw.services import sanity

    try:
        result = sanity.for_report(d)
    except Exception as exc:  # noqa: BLE001 - said on the exhibit; no table of guesses
        return Built(missing=f"The reasonableness check could not be run ({type(exc).__name__}: {exc}).")
    rows = [r for r in result.rows if r.values]
    if not rows:
        return Built(missing="The approved forecast has no key assumptions to compare.")
    periods = list(dict.fromkeys(p for r in rows for p in r.values))[:3]
    last = next((r.last_period for r in rows if r.last_period), "")
    table = [
        [
            "Assumption",
            f"{last} (reported)" if last else "Last reported",
            *[p if str(p).endswith("E") else f"{p}E" for p in periods],
            "Own history",
            "Industry / peers",
            "Street",
            "Why (where outside a range)",
        ]
    ]
    outside = justified = 0
    sources: list[str] = []
    for r in rows:
        flags = [f for f in result.flags if f.id in r.flag_ids]
        outside += bool(flags)
        justified += bool(flags) and all(f.justified for f in flags)
        why = "; ".join(
            f"{f.direction or 'outside'} {GROUP_WORD.get(f.group, f.group)}: "
            + (f.note.strip().rstrip(".") if f.justified else "no reason given")
            for f in flags
        )
        street = r.street or {}
        street_text = (
            f"{fmt(street.get('median'), r.unit)} ({street.get('period')}, {street.get('n')} source"
            f"{'' if street.get('n') == 1 else 's'})"
            if street.get("median") is not None
            else "n/a"
        )
        table.append(
            [
                r.label,
                fmt(r.last, r.unit) if r.last is not None else "n/a",
                *[fmt(r.values[p], r.unit) if p in r.values else "" for p in periods],
                _kassum_range(r.history, r.unit),
                _kassum_range(r.industry, r.unit),
                street_text,
                why,
            ]
        )
        for b in (r.industry,):
            if b is not None and b.ok and b.basis and b.basis not in sources:
                sources.append(b.basis)
    missing = [
        f"{u['label']}: {u['reason']}"
        for u in result.unavailable
        if u.get("group") in ("history", "industry", "street")
    ]
    inside = len(rows) - outside
    text = (
        f"{inside} of {len(rows)} key assumptions sit inside every range they could be compared with"
        if outside
        else f"All {len(rows)} key assumptions sit inside every range they could be compared with"
    )
    if outside:
        text += f"; {justified} of the {outside} outside one carry the analyst's reason"
    return Built(
        table=table,
        takeaway=text,
        units="% unless stated",
        source="Approved Stage 4 forecast; company filings (history); "
        + ("; ".join(sources) if sources else "no industry or peer range could be read"),
        note=("Not compared (n/a): " + "; ".join(missing[:6]) + ("; ..." if len(missing) > 6 else ""))
        if missing
        else "",
    )


GROUP_WORD = {"history": "own history", "industry": "the industry range", "street": "the Street"}


def _vsum_applies(d: ReportData) -> str | None:
    if _dcf_excluded(d):  # its rows are the DCF and EV methods the method choice left out
        return None
    ms = [
        m
        for m in d.valuation.get("methods") or []
        if isinstance(m, dict) and isinstance(m.get("value_per_share"), (int, float))
    ]
    return f"{len(ms)} method results" if ms else None


def _vsum_build(d: ReportData, o: dict[str, Any]) -> Built:
    """The DCF by method, its blend, and the price target by case, each row on its own basis: a blended row
    only blends the rows above it, and the target's own method (a multiple, a mix) has a row of its own."""
    by: dict[str, dict[str, float]] = {}
    wts: dict[str, float] = {}
    own = sc.template_dcf(d.valuation)  # an industry template's DCF replaces the general one
    if own:
        by[sc.template_dcf_label(d.valuation)] = own
    else:
        for m in d.valuation.get("methods") or []:
            if isinstance(m, dict) and isinstance(m.get("value_per_share"), (int, float)):
                name = str(m.get("method")).replace("_", " ")
                by.setdefault(name, {})[str(m.get("case") or "base")] = float(m["value_per_share"])
                if isinstance(m.get("weight"), (int, float)):
                    wts[name] = float(m["weight"])
    cases = [c for c in ("downside", "base", "upside") if any(c in v for v in by.values())]
    w, price = d.weighted, d.price
    prob = len(cases) > 1 and bool(d.weights)
    head = [
        "Method",
        "Weight",
        *[c.title() + (f" ({d.weights[c]:.0%})" if c in d.weights else "") for c in cases],
        *(["Probability-weighted"] if prob else []),
    ]
    table = [head]

    def add(label: str, weight: str, vals: list[float | None], weighted: float | None) -> None:
        table.append([label, weight, *[ps(v) for v in vals], *([ps(weighted)] if prob else [])])

    def mean(vals: list[float | None]) -> float | None:
        """The cases weighted by the probabilities in the header."""
        pairs = [(d.weights.get(c), v) for c, v in zip(cases, vals, strict=True)]
        if not prob or any(p is None or v is None for p, v in pairs):
            return None
        total = sum(p for p, _ in pairs if p)
        return sum(p * v for p, v in pairs if p and v is not None) / total if total else None

    for name, v in by.items():
        label = name.upper() if not name.lower().startswith("dcf") and len(name) <= 4 else name
        vals = [v.get(c) for c in cases]
        add(label.replace("dcf", "DCF"), pct(wts.get(name)) if name in wts else "-", vals, mean(vals))
    total = sum(wts.values())
    if len(by) > 1 and len(wts) == len(by) and total > 0:
        blend = [
            sum(wts[n] * v[c] for n, v in by.items()) / total if all(c in v for v in by.values()) else None
            for c in cases
        ]
        what = "DCF blended" if all(n.lower().startswith("dcf") for n in by) else "Blended"
        add(what, "100%", blend, mean(blend))
    text = "Valuation summary"
    if w is not None:
        text = f"Probability-weighted value {ps(w)}" + (
            f", {pct(w / price - 1, 0, sign=True)} vs the {ps(price)} price" if price else ""
        )
    if d.target:
        label = sc.price_target_label(d.valuation)
        by_case = [d.case_value(c) for c in cases]
        if (d.valuation.get("price_target") or {}).get("cases") and all(v is not None for v in by_case):
            add(f"Price target by case{f' ({label})' if label else ''}", "-", by_case, d.case_weighted)
        base = d.case_value("base")
        if (
            not (d.valuation.get("price_target") or {}).get("cases")
            or base is None
            or (abs(base - d.target) > 0.005 * abs(d.target))
        ):  # the report's target is not the approved base-case target: shown as its own row
            add("Price target in this report", "-", [d.target if c == "base" else None for c in cases], None)
        text = (
            f"Price target {ps(d.target)}"
            + (f", {pct(d.target / price - 1, 0, sign=True)} vs the {ps(price)} price" if price else "")
            + (f"; {_dcf_label(d)} {ps(w)}" if w is not None else "")
        )
    return Built(
        table=table, takeaway=text, units="$ per share", source=_src(d, f"{OURS} (Stage 5 valuation)")
    )


def _wacc_applies(d: ReportData) -> str | None:
    wb = d.valuation.get("wacc_build") or {}
    n = sum(isinstance(v, dict) and isinstance(v.get("value"), (int, float)) for v in wb.values())
    return f"{n} discount-rate inputs with sources" if n >= 3 else None


def _wacc_build(d: ReportData, o: dict[str, Any]) -> Built:
    names = {
        "risk_free": "Risk-free rate",
        "equity_risk_premium": "Equity risk premium",
        "beta": "Beta",
        "terminal_beta": "Terminal beta",
        "cost_of_debt": "Pre-tax cost of debt",
        "cost_of_debt_pre_tax": "Pre-tax cost of debt",
        "tax_rate": "Tax rate",
        "target_debt_weight": "Debt weight",
        "size_premium": "Size premium",
        "terminal_growth": "Terminal growth",
        "cost_of_equity": "Cost of equity",
        "wacc": "WACC",
        "exit_multiple": "Exit multiple",
    }
    table = [["Input", "Value", "Basis"]]
    for k, v in (d.valuation.get("wacc_build") or {}).items():
        if not (isinstance(v, dict) and isinstance(v.get("value"), (int, float))) or k == "share_price":
            continue
        val = float(v["value"])
        unit = v.get("unit") or ("usd_m" if k.endswith("_musd") else "m" if k.endswith("_m") else "")
        label = names.get(k) or re.sub(r"_(musd|m)$", "", k).replace("_", " ").capitalize()
        if unit == "usd_m":
            shown = f"{'-' if val < 0 else ''}${abs(val):,.0f}M"
        elif unit == "m":
            shown = f"{val:,.1f}M"
        else:
            shown = f"{val:.2f}" if "beta" in k else f"{val:.1f}x" if "multiple" in k else pct(val, 1)
        basis = re.sub(r"https?://\S+", "", str(v.get("source") or "")).strip(" :;,")
        table.append(
            [
                label,
                shown,
                basis[:90] + ("…" if len(basis) > 90 else ""),
            ]
        )
    res = (d.valuation.get("results") or {}).get("wacc") or (d.valuation.get("inputs") or {}).get("wacc")
    text = "Discount-rate inputs and their basis"
    if isinstance(res, (int, float)):
        text = f"WACC of {pct(res, 1)} from the inputs below"
    return Built(
        table=table, takeaway=text, units="", source=_src(d, f"{OURS} (Stage 5 inputs, sources as listed)")
    )


def mult_label(m: str) -> str:
    """ "ev_sales" -> "EV/Sales" (Stage 5 multiple keys)."""
    ours = {v: k for k, v in BAND_KEYS.items()}.get(m)
    return BAND_LABEL[ours][1] if ours else m.replace("_", "/").upper()


def _comps_method(d: ReportData) -> str:
    """The multiple to show peers on: the price-target multiple when Stage 5's comps have it, else the
    multiple with the most peers."""
    stats = (d.valuation.get("comps") or {}).get("stats") or {}
    m = primary_method(d)
    if m in stats:
        return m
    return max(stats, key=lambda k: (stats[k] or {}).get("n") or 0) if stats else ""


def _comps_rows(d: ReportData) -> list[dict[str, Any]]:
    """Peers on one multiple: Stage 5's comps table (``payload.comps``) when present, else the older
    hand-entered ``inputs.peers``."""
    comps = d.valuation.get("comps") or {}
    m = _comps_method(d)
    if m:
        col = str(((comps.get("stats") or {}).get(m) or {}).get("column") or "")
        rows = [
            {"ticker": r.get("ticker"), "value": float(r[col]), "multiple": m}
            for r in comps.get("rows") or []
            if isinstance(r, dict)
            and r.get("in_stage2", True)
            and isinstance(r.get(col), (int, float))
            and r[col] > 0
        ]
        if rows:
            return rows
    inp = d.valuation.get("inputs") or {}
    kind = inp.get("comps_multiple") or "ev_ebit"
    return [
        p
        for p in inp.get("peers") or []
        if isinstance(p, dict)
        and (p.get("multiple") or kind) == kind
        and isinstance(p.get("value"), (int, float))
        and p["value"] > 0
    ]


def _comps_applies(d: ReportData) -> str | None:
    rows = _comps_rows(d)
    return f"{len(rows)} peer multiples entered in Stage 5" if len(rows) >= 3 else None


def _comps_build(d: ReportData, o: dict[str, Any]) -> Built:
    rows = sorted(_comps_rows(d), key=lambda p: p["value"])
    comps = ((d.valuation.get("results") or {}).get("cases") or {}).get("base", {}).get("comps") or {}
    label = comps.get("label") or "multiple"
    new = d.valuation.get("comps") or {}
    if rows and rows[0].get("multiple") in (new.get("stats") or {}):
        label = mult_label(str(rows[0]["multiple"]))
    names = [str(p.get("ticker") or p.get("name") or "?") for p in rows]
    vals = [float(p["value"]) for p in rows]
    med = statistics.median(vals)
    fig = go.Figure(
        go.Bar(
            x=names,
            y=vals,
            marker_color=S.BLUE,
            text=[f"{v:.1f}x" for v in vals],
            textposition="outside",
            cliponaxis=False,
            textfont={"size": 10},
            hovertemplate="%{x}: %{y:.1f}x<extra></extra>",
        )
    )
    S.ref_line(fig, med, f"Median {med:.1f}x", color=S.INK_2)
    S.apply(fig, legend=False, y_title=label)
    return Built(
        fig=fig,
        takeaway=f"Peers trade at a median {med:.1f}x {label} (range {vals[0]:.1f}x-{vals[-1]:.1f}x)",
        units=f"{label}, x",
        source=_src(d, str(new.get("source") or "") or "peer multiples as entered in Stage 5"),
    )


# ------------------------------------------------------------------ market (prices, Street)
def _price_applies(d: ReportData) -> str | None:
    return f"{len(d.prices)} weekly closes ({d.price_source})" if len(d.prices) >= 26 else None


def _price_build(d: ReportData, o: dict[str, Any]) -> Built:
    years = int(o.get("years") or 2)
    cut = _date_back(d, 365 * years)
    pts = [(t, p) for t, p in d.prices if t >= cut]
    fig = go.Figure(
        go.Scatter(
            x=[t for t, _ in pts],
            y=[p for _, p in pts],
            mode="lines",
            name=d.ticker or "Share price",
            line={"color": S.BLUE, "width": 1.8},
            hovertemplate="%{x}: $%{y:,.2f}<extra></extra>",
        )
    )
    tgt = d.target
    if tgt:
        S.ref_line(fig, tgt, f"Target {ps(tgt)}", color=S.ORANGE, dash="dash")
    elif d.weighted:
        S.ref_line(fig, d.weighted, f"Value {ps(d.weighted)}", color=S.ORANGE, dash="dash")
    S.apply(fig, legend=False, y_title="$ per share")
    S.date_axis(fig, [t for t, _ in pts])
    yr = [p for t, p in d.prices if t >= _date_back(d, 365)]
    chg = pts[-1][1] / yr[0] - 1 if yr else None
    move = "up" if (chg or 0) >= 0 else "down"
    text = f"Shares {move} {pct(abs(chg or 0))} over 12 months to {ps(pts[-1][1])}"
    if tgt:
        text += f"; our target {ps(tgt)}"
    return Built(
        fig=fig,
        takeaway=text,
        units="$ per share, weekly close (split-adjusted)",
        source=_src(d, d.price_source),
    )


def _band_data(d: ReportData, item: str) -> tuple[list[str], list[float]] | None:
    """(dates, multiple) using the latest fiscal year reported before each date (trailing basis)."""
    if len(d.prices) < 52:
        return None
    if item == "pe":
        per = d.annual("eps_diluted")
    else:
        eq, sh = d.year_end("equity"), d.annual("diluted_shares")
        per = [e / s if e and s else None for e, s in zip(eq, sh, strict=False)]
    pairs = [(e, v) for e, v in zip(d.fy_ends, per, strict=False) if v is not None and v > 0]
    if len(pairs) < 3:
        return None
    dates, mult = [], []
    for t, p in d.prices:
        prior = [v for e, v in pairs if e < t]
        if prior:
            dates.append(t)
            mult.append(p / prior[-1])
    return (dates, mult) if len(mult) >= 52 else None


# ours -> Stage 5 multiple_bands key; only P/E and P/B can also be computed from prices and filings
BAND_KEYS = {
    "pe": "pe",
    "pb": "p_b",
    "ev_ebitda": "ev_ebitda",
    "ev_sales": "ev_sales",
    "ev_fcf": "ev_fcf",
    "p_ffo": "p_ffo",
}
BAND_LABEL = {
    "pe": ("P/E band", "P/E"),
    "pb": ("Price-to-book band", "P/B"),
    "ev_ebitda": ("EV/EBITDA band", "EV/EBITDA"),
    "ev_sales": ("EV/Sales band", "EV/Sales"),
    "ev_fcf": ("EV/FCF band", "EV/FCF"),
    "p_ffo": ("P/FFO band", "P/FFO"),
}


def _band(d: ReportData, item: str) -> dict[str, Any] | None:
    """Band series: Stage 5's ``multiple_bands`` (e.g. from a terminal export) when it has one for this
    multiple, else trailing multiples from the price history and reported EPS / book value."""
    own = (d.valuation.get("multiple_bands") or {}).get(BAND_KEYS[item])
    if isinstance(own, dict):
        dates = [str(x)[:10] for x in own.get("dates") or []]
        vals = [_num(v) for v in own.get("values") or []]
        pts = [(t, v) for t, v in zip(dates, vals, strict=False) if v is not None]
        if len(pts) >= 8:
            mult = [v for _, v in pts]
            return {
                "dates": [t for t, _ in pts],
                "mult": mult,
                "mean": _num(own.get("mean"))
                if _num(own.get("mean")) is not None
                else statistics.fmean(mult),
                "sd": _num(own.get("sd")) if _num(own.get("sd")) is not None else statistics.pstdev(mult),
                "basis": "Stage 5 multiple history",
                "source": str(own.get("source") or "multiple history as approved in Stage 5"),
            }
    if item not in ("pe", "pb"):
        return None
    bd = _band_data(d, item)
    if not bd:
        return None
    dates, mult = bd
    return {
        "dates": dates,
        "mult": mult,
        "mean": statistics.fmean(mult),
        "sd": statistics.pstdev(mult),
        "basis": f"trailing reported {'diluted EPS' if item == 'pe' else 'book value per share'}",
        "source": "",
    }


def _band_def(item: str) -> ChartDef:
    name, label = BAND_LABEL[item]

    def applies(d: ReportData) -> str | None:
        own = (d.valuation.get("multiple_bands") or {}).get(BAND_KEYS[item])
        b = _band(d, item)
        if not b:
            return None
        if not own:  # computed bands follow the convention: P/B for financials, P/E for the rest
            if item == "pb" and not d.financial:
                return None
            if item == "pe" and d.financial and _band(d, "pb"):
                return None
            return (
                f"{len(b['dates'])} weekly prices against reported {'EPS' if item == 'pe' else 'book value'}"
            )
        why = f"{label} history ({len(b['dates'])} points) approved in Stage 5"
        return why + ("; the price-target multiple" if BAND_KEYS[item] == primary_method(d) else "")

    def build(d: ReportData, o: dict[str, Any]) -> Built:
        b = _band(d, item)
        assert b is not None
        dates, mult, mean, sd = b["dates"], b["mult"], b["mean"], b["sd"]
        fig = go.Figure(
            go.Scatter(
                x=dates,
                y=mult,
                mode="lines",
                name=label,
                line={"color": S.BLUE, "width": 1.6},
                hovertemplate="%{x}: %{y:.1f}x<extra></extra>",
            )
        )
        for k, dash in ((0, "solid"), (1, "dash"), (-1, "dash")):
            y = mean + k * sd
            fig.add_hline(
                y=y,
                line={"color": S.INK_2 if k == 0 else S.FAINT, "width": 1, "dash": dash},
                annotation={
                    "text": f"{'Mean' if k == 0 else ('+1σ' if k > 0 else '-1σ')} {y:.1f}x",
                    "font": {"size": 10, "color": S.MUTED},
                },
                annotation_position="right",
            )
        S.apply(fig, legend=False, y_title=f"{label}, x")
        S.date_axis(fig, dates)
        fig.update_layout(margin={"r": 70})
        now = mult[-1]
        z = (now - mean) / sd if sd else 0.0
        years = len({t[:4] for t in dates})
        text = f"Trades at {now:.1f}x {label} vs a {years}-year mean of {mean:.1f}x ({z:+.1f}σ)"
        src = [b["source"]] if b["source"] else [d.price_source, d.filings]
        return Built(fig=fig, takeaway=text, units=f"x; {b['basis']}", source=_src(d, *src))

    return ChartDef(
        key=f"band_{item}",
        name=name,
        family="valuation",
        sections=("valuation", "expected return"),
        needs=(
            f"Stage 5 {label} history"
            if item not in ("pe", "pb")
            else "Stage 5 multiple history, or share prices and 3+ years of reported "
            + ("EPS" if item == "pe" else "book value")
        ),
        applies=applies,
        build=build,
        order=30 if item in ("pe", "pb") else 31,
        default=item in ("pe", "pb"),
    )


def _brokers_applies(d: ReportData) -> str | None:
    if _bhist_applies(d):
        return None  # the rating / target history chart covers the same notes in more detail
    pts = [v for v in broker_views(d) if v.get("report_date")]
    return f"{len(pts)} broker price targets from uploaded reports or Street data" if len(pts) >= 2 else None


def _brokers_build(d: ReportData, o: dict[str, Any]) -> Built:
    pts = sorted(
        (
            v
            for v in broker_views(d)
            if isinstance(v.get("price_target"), (int, float)) and v.get("report_date")
        ),
        key=lambda v: str(v["report_date"]),
    )
    fig = go.Figure()
    brokers = sorted({str(v.get("broker") or "?") for v in pts})
    for i, b in enumerate(brokers):
        mine = [v for v in pts if str(v.get("broker") or "?") == b]
        fig.add_scatter(
            x=[str(v["report_date"])[:10] for v in mine],
            y=[v["price_target"] for v in mine],
            name=b,
            mode="lines+markers",
            line={"color": S.series_color(i), "width": 1.2},
            marker={"size": 7},
            hovertemplate="%{x}: $%{y:,.0f}<extra>" + b + "</extra>",
            text=[str(v.get("rating") or "") for v in mine],
        )
    if d.prices:
        first = str(pts[0]["report_date"])[:10]
        pp = [(t, p) for t, p in d.prices if t >= first]
        fig.add_scatter(
            x=[t for t, _ in pp],
            y=[p for _, p in pp],
            name="Share price",
            mode="lines",
            line={"color": S.INK, "width": 1.2, "dash": "dot"},
        )
    if d.target:
        S.ref_line(fig, d.target, f"Our target {ps(d.target)}", dash="dash")
    S.apply(fig, y_title="$ per share")
    latest: dict[str, float] = {}
    for v in pts:
        latest[str(v.get("broker"))] = float(v["price_target"])
    med = statistics.median(latest.values())
    text = f"Median Street target {ps(med)} across {len(latest)} brokers" + (
        f" vs our {ps(d.target)}" if d.target else ""
    )
    return Built(
        fig=fig,
        takeaway=text,
        units="$ per share",
        source=_src(
            d,
            "uploaded broker reports / Street data as listed in Stage 4-5",
            d.price_source if d.prices else "",
        ),
    )


CONS_KEYS = (
    ("growth_y1", "Revenue growth"),
    ("gross_margin", "Gross margin"),
    ("ebit_margin", "Operating margin"),
)


def _earnings_basis(d: ReportData) -> dict[str, Any]:
    """The basis earnings lines are compared with the Street on (erw.engine.non_gaap.comparison_basis):
    non-GAAP only with the Stage 4 layer on and non-GAAP Street figures, else GAAP."""
    from erw.engine import non_gaap as ng

    return ng.comparison_basis(d.forecast or {}, [r for r in d.street_rows if isinstance(r, dict)])


def _layer_y1(layer: dict[str, Any], line: str) -> float | None:
    """The first forecast year's value of a non-GAAP layer line."""
    vals = list(layer.get(line) or [])
    for p, v in zip(layer.get("periods") or [], vals, strict=False):
        if not str(p).endswith("A"):
            return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    return None


def _ours(d: ReportData) -> dict[str, float | None]:
    rev_h = _ok(d.annual("revenue"))
    rev = d.fc_line("revenue")
    out: dict[str, float | None] = {}
    if rev and rev_h:
        out["growth_y1"] = rev[0] / rev_h[-1] - 1 if rev[0] is not None else None
        for key, item in (("gross_margin", "gross_profit"), ("ebit_margin", "operating_income")):
            v = d.fc_line(item)
            out[key] = v[0] / rev[0] if v and v[0] is not None and rev[0] else None
    cb = _earnings_basis(d)
    if cb["basis"] == "non_gaap":
        out["ebit_margin_non_gaap"] = _layer_y1(cb["layer"], "operating_margin")
        out["eps_non_gaap"] = _layer_y1(cb["layer"], "eps")
    return out


def _eps_street(d: ReportData, periods: list[str]) -> dict[str, Any] | None:
    """The Street's non-GAAP EPS median for the first forecast year (each broker's latest note), when
    the draft compares on non-GAAP; figures whose basis is not stated are never used."""
    from erw.engine import basis as bs
    from erw.engine.consensus import fy_year

    y = fy_year(periods[0]) if periods else None
    if y is None or _earnings_basis(d)["basis"] != bs.NON_GAAP:
        return None
    rows = [r for r in d.street_rows if isinstance(r, dict)]
    got = bs.by_year(rows, "eps", bs.NON_GAAP, [y]).get(y)
    if got is None:
        return None
    vals = [v for _n, v in got["sources"]]
    return {**got, "period": f"FY{y}", "low": min(vals), "high": max(vals)}


def _consensus(d: ReportData) -> list[tuple[str, str, Any]]:
    if not d.street_rows or not d.fc_line("revenue"):
        return []
    from erw.engine import basis as bs
    from erw.engine import consensus as cs

    st = d.statement("base")
    periods = [p for p in st.get("periods") or [] if not str(p).endswith("A")] or [
        f"FY20{p[2:4]}E" for p in d.fc_periods()
    ]
    base_rev = _ok(d.annual("revenue"))[-1] if _ok(d.annual("revenue")) else None
    out = []
    non_gaap = _earnings_basis(d)["basis"] == bs.NON_GAAP
    for key, name in CONS_KEYS:
        try:
            c = cs.consensus(key, d.street_rows, periods, 4, d.as_of_date(), base_rev)
            if non_gaap and key == "ebit_margin":
                # like with like: our non-GAAP margin against the Street's non-GAAP margin, else GAAP
                n = cs.consensus(key, d.street_rows, periods, 4, d.as_of_date(), base_rev, bs.NON_GAAP)
                if n.kind != "none" and n.median is not None:
                    c, key, name = n, "ebit_margin_non_gaap", "Non-GAAP operating margin"
                else:
                    name = "GAAP operating margin"
        except Exception:  # noqa: BLE001
            continue
        if c.kind != "none" and c.median is not None:
            out.append((key, name, c))
    return out


def _cons_periods(d: ReportData) -> list[str]:
    st = d.statement("base")
    return [p for p in st.get("periods") or [] if not str(p).endswith("A")] or [
        f"FY20{p[2:4]}E" for p in d.fc_periods()
    ]


def _cons_applies(d: ReportData) -> str | None:
    c = _consensus(d)
    names = [n.lower() for _, n, _ in c]
    if c and _eps_street(d, _cons_periods(d)):
        names.append("non-GAAP EPS")
    return f"Street figures for {', '.join(names)}" if c else None


def _cons_build(d: ReportData, o: dict[str, Any]) -> Built:
    ours = _ours(d)
    rows = [["", "Period", "Ours", "Street median", "Range", "n", "Difference", "Source"]]
    big = None
    for key, name, c in _consensus(d):
        mine = ours.get(key)
        diff = (mine - c.median) if mine is not None and c.median is not None else None
        if diff is not None and (big is None or abs(diff) > abs(big[1])):
            big = (name, diff, c)
        rows.append(
            [
                name,
                short_year(c.period + "E") if c.period else "",
                pct(mine, 1),
                pct(c.median, 1),
                f"{pct(c.low, 1)}-{pct(c.high, 1)}" if c.low is not None else "-",
                str(c.n),
                f"{diff * 1e4:+.0f} bp" if diff is not None else "-",
                c.source_label or c.kind,
            ]
        )
    eps = _eps_street(d, _cons_periods(d))
    mine_eps = ours.get("eps_non_gaap")
    if eps and mine_eps is not None:
        gap = mine_eps / eps["median"] - 1 if eps["median"] else None
        rows.append(
            [
                "Non-GAAP EPS ($)",
                short_year(eps["period"] + "E"),
                f"{mine_eps:,.2f}",
                f"{eps['median']:,.2f}",
                f"{eps['low']:,.2f}-{eps['high']:,.2f}",
                str(eps["n"]),
                _signed_pct(gap) if gap is not None else "-",
                "Uploaded broker reports",
            ]
        )
    text = "Our estimates vs Street consensus"
    if big:
        side = "above" if big[1] > 0 else "below"
        text = f"Our {big[0].lower()} is {abs(big[1]) * 1e4:.0f} bp {side} the Street median"
    return Built(
        table=rows,
        takeaway=text,
        units="%; bp = basis points" + ("; EPS in $, difference in %" if "EPS" in rows[-1][0] else ""),
        source=_src(d, f"{OURS} (base case)", "; ".join(d.street_sources) or "Street data"),
    )


def _chg_applies(d: ReportData) -> str | None:
    t = d.estimate_table()
    if t is None or not t.rows:
        return None
    if t.first:
        return "first approved estimates for the company: new estimates against consensus"
    return f"changes since our last approved estimates ({t.prev_label.split(',')[0]})"


def _chg_build(d: ReportData, o: dict[str, Any]) -> Built:
    from erw.engine import estimate_changes as ec

    t = d.estimate_table(str(o.get("settings") or ""))
    said = ec.sentences(t)
    takeaway = next((x for x in said if x.startswith("We ")), "") or (said[0] if said else "Estimate changes")
    notes = list(t.notes)
    if t.prev_label:
        notes.append(f"Previous: {t.prev_label}.")
    if t.base_label:
        notes.append(f"Baseline: {t.base_label}.")
    elif str(o.get("settings") or "").strip() and not t.has_base:
        notes.append(f"No approved version named {o.get('settings')!s}: baseline not shown.")
    notes += [f"Left out: {name}, {why}." for name, why in t.left_out]
    street = sorted({r.street_source for r in t.rows if r.street_source})
    return Built(
        table=ec.grid(t),
        takeaway=takeaway.rstrip("."),
        units="$ millions; EPS and price target in $; margins in %, changes in bp; other changes in %",
        source=_src(d, f"{OURS} (base case, approved versions)", "; ".join(street) or "no Street data"),
        note=" ".join(notes),
    )


def _kpi_series(d: ReportData) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for r in d.kpis:
        if str(r.get("metric", "")).startswith("kpi.") and isinstance(r.get("value"), (int, float)):
            out.setdefault(str(r["metric"]), []).append(r)
    return {
        k: sorted(v, key=lambda r: str(r.get("period")))
        for k, v in out.items()
        if len({r.get("period") for r in v}) >= 3
    }


def _kpi_applies(d: ReportData) -> str | None:
    s = _kpi_series(d)
    return (
        "company KPIs reported in uploaded documents: "
        + ", ".join(str(v[0].get("label") or k) for k, v in s.items())[:120]
        if s
        else None
    )


def _kpi_build(d: ReportData, o: dict[str, Any]) -> Built:
    s = _kpi_series(d)
    want = str(o.get("metric") or "")
    metric = want if want in s else max(s, key=lambda k: len(s[k]))
    rows = s[metric]
    label = str(rows[0].get("label") or metric)
    unit = str(rows[0].get("unit") or "")
    fig = go.Figure(
        go.Bar(
            x=[str(r["period"]) for r in rows],
            y=[r["value"] for r in rows],
            marker_color=S.BLUE,
            hovertemplate="%{x}: %{y:,.2f}<extra></extra>",
        )
    )
    S.apply(fig, legend=False, y_title=unit)
    first, last = rows[0], rows[-1]
    u = f" {unit}" if unit and unit != "count" else ""
    text = (
        f"{label} reached {last['value']:,.1f}{u} in {last['period']}, "
        f"from {first['value']:,.1f} in {first['period']}"
    )
    docs = sorted({str(r.get("doc_title") or r.get("source") or "") for r in rows} - {""})
    return Built(
        fig=fig,
        takeaway=text,
        units=unit,
        source=_src(d, "company documents uploaded to the run" + (f" ({docs[0][:60]})" if docs else "")),
    )


# ------------------------------------------------------------------ earnings-call tone (accepted in Stage 2)
def _call_tone(d: ReportData) -> dict[str, Any] | None:
    """The latest accepted earnings-call tone summary that has topics (Stage 2
    ``earnings_call_sentiment``, proposed by erw.services.call_auto and accepted by the analyst)."""
    calls = [
        c
        for c in d.business.get("earnings_call_sentiment") or []
        if isinstance(c, dict)
        and len([t for t in c.get("by_topic") or [] if t.get("sentences", 0) >= 2]) >= 2
    ]
    return max(calls, key=lambda c: str(c.get("call_date") or "")) if calls else None


def _call_applies(d: ReportData) -> str | None:
    c = _call_tone(d)
    if not c:
        return None
    n = len([t for t in c.get("by_topic") or [] if t.get("sentences", 0) >= 2])
    source = str(c.get("source") or "the latest call")[:70]
    return f"earnings-call tone accepted in Stage 2: {n} topics from {source}"


def _call_build(d: ReportData, o: dict[str, Any]) -> Built:
    c = _call_tone(d) or {}
    topics = [t for t in c.get("by_topic") or [] if t.get("sentences", 0) >= 2][:10]
    topics = sorted(topics, key=lambda t: float(t.get("tone") or 0.0))
    names = [str(t["name"])[:34] for t in topics]
    tones = [float(t.get("tone") or 0.0) for t in topics]
    fig = go.Figure(
        go.Bar(
            x=tones,
            y=names,
            orientation="h",
            marker_color=[S.BLUE if v >= 0 else S.ORANGE for v in tones],
            text=[f"{v:+.2f} ({t['sentences']})" for v, t in zip(tones, topics, strict=True)],
            textposition="outside",
            hovertemplate="%{y}: %{x:+.2f}<extra></extra>",
        )
    )
    S.apply(fig, legend=False, x_title="Net tone (-1 to +1)", height=max(300, 34 * len(names) + 90))
    span = max([abs(v) for v in tones] + [0.3]) * 1.35
    fig.update_xaxes(range=[-span, span], zeroline=True, zerolinecolor=S.RULE)
    best, worst = topics[-1], topics[0]
    written = "" if c.get("complete") else " (written release, not the full call)"
    text = (
        f"Tone was most positive on {best['name']} ({float(best['tone']):+.2f}) and least on "
        f"{worst['name']} ({float(worst['tone']):+.2f}); overall {float(c.get('tone') or 0):+.2f}"
    )
    return Built(
        fig=fig,
        takeaway=text,
        units="net tone = share of positive minus negative wording, by sentence; sentences in brackets",
        source=f"{c.get('source') or 'Earnings call'}{written}; FinBERT sentence scores (AI-generated)",
        note="Tone of the wording only: FinBERT does not check facts or compare results with expectations.",
    )


# ------------------------------------------------------------------ risk and events
RISK_LINE = re.compile(r"^(?P<risk>.+?)\s*\|\s*(?P<p>[1-5])\s*\|\s*(?P<i>[1-5])\s*$")


def risk_ratings(text: str) -> list[tuple[str, int, int]]:
    """Parse the risk-matrix settings box: one risk per line, ``risk | probability 1-5 | impact 1-5``."""
    out = []
    for line in (text or "").splitlines():
        m = RISK_LINE.match(line.strip())
        if m:
            out.append((m["risk"].strip(), int(m["p"]), int(m["i"])))
    return out


def _risk_applies(d: ReportData) -> str | None:
    n = len([r for r in d.view.get("risks") or [] if str(r).strip()])
    return (
        f"{n} risks in the report; rate each one's probability and impact (1-5) in the settings"
        if n >= 2
        else None
    )


def _risk_build(d: ReportData, o: dict[str, Any]) -> Built:
    rated = risk_ratings(str(o.get("settings") or ""))
    if not rated:
        return Built(
            missing="Rate the risks first: in Settings write one per line as "
            "'risk | probability 1-5 | impact 1-5'."
        )
    fig = go.Figure()
    for x0, x1, y0, y1, color in ((0.5, 5.5, 0.5, 5.5, "#f3f5f7"),):
        fig.add_shape(type="rect", x0=x0, x1=x1, y0=y0, y1=y1, fillcolor=color, line_width=0, layer="below")
    for lo in (2.5, 3.5):
        fig.add_shape(type="line", x0=lo, x1=lo, y0=0.5, y1=5.5, line={"color": S.GRID, "width": 1})
        fig.add_shape(type="line", y0=lo, y1=lo, x0=0.5, x1=5.5, line={"color": S.GRID, "width": 1})
    seen: dict[tuple[int, int], int] = {}
    xs, ys, nums, colors = [], [], [], []
    for n, (_risk, p, i) in enumerate(rated, start=1):
        k = seen.get((p, i), 0)
        seen[(p, i)] = k + 1
        xs.append(p + 0.18 * k)
        ys.append(i)
        nums.append(str(n))
        score = p * i
        colors.append(S.DOWN if score >= 15 else S.ORANGE if score >= 8 else S.BLUE)
    fig.add_scatter(
        x=xs,
        y=ys,
        mode="markers+text",
        text=nums,
        textfont={"color": "#ffffff", "size": 11},
        marker={"size": 22, "color": colors},
        hovertext=[r for r, _, _ in rated],
        hoverinfo="text",
        showlegend=False,
    )
    S.apply(fig, legend=False, height=360, x_title="Probability", y_title="Impact")
    ticks = {
        "tickvals": [1, 2, 3, 4, 5],
        "ticktext": ["Very low", "Low", "Medium", "High", "Very high"],
        "range": [0.5, 5.6],
        "showgrid": False,
        "zeroline": False,
    }
    fig.update_xaxes(**ticks)
    fig.update_yaxes(**ticks)
    worst = max(rated, key=lambda r: r[1] * r[2])
    legend = "; ".join(f"{n}. {r}" for n, (r, _, _) in enumerate(rated, start=1))
    return Built(
        fig=fig,
        takeaway=f"Highest-rated risk: {worst[0][:80]}",
        units="probability and impact, 1 (very low) to 5 (very high)",
        source=_src(d, "analyst assessment"),
        note=legend,
    )


def _cat_points(d: ReportData) -> list[tuple[str, str]]:
    out = []
    for c in d.view.get("catalysts") or []:
        if isinstance(c, dict) and re.match(r"\d{4}-\d{2}(-\d{2})?$", str(c.get("date") or "").strip()):
            dt = str(c["date"]).strip()
            out.append((dt if len(dt) == 10 else dt + "-15", str(c.get("event") or "")))
    return sorted(out)


def _cat_applies(d: ReportData) -> str | None:
    n = len(_cat_points(d))
    return f"{n} dated catalysts" if n >= 2 else None


def _cat_build(d: ReportData, o: dict[str, Any]) -> Built:
    pts = _cat_points(d)
    fig = go.Figure()
    fig.add_scatter(
        x=[t for t, _ in pts],
        y=[0] * len(pts),
        mode="markers",
        marker={"size": 11, "color": S.BLUE},
        hovertext=[e for _, e in pts],
        hoverinfo="text+x",
        showlegend=False,
    )
    for k, (t, e) in enumerate(pts):
        fig.add_annotation(
            x=t,
            y=0,
            text=(e[:38] + "…") if len(e) > 40 else e,
            showarrow=True,
            arrowhead=0,
            ax=0,
            ay=-40 if k % 2 == 0 else 40,
            font={"size": 10, "color": S.INK_2},
            arrowcolor=S.RULE,
        )
    S.apply(fig, legend=False, height=230)
    fig.update_yaxes(visible=False, range=[-1, 1])
    S.date_axis(fig, [t for t, _ in pts])
    fig.update_xaxes(showgrid=True, gridcolor=S.GRID)
    return Built(
        fig=fig,
        takeaway=f"{len(pts)} dated catalysts between {pts[0][0][:7]} and {pts[-1][0][:7]}",
        units="",
        source=_src(d, "analyst catalyst list (Stage 6)"),
    )


# ------------------------------------------------------------------ revenue build (Stage 4 driver trees)
def _build_tree(d: ReportData) -> dict[str, Any] | None:
    """The first active driver tree that builds revenue from operating drivers (not plain growth %)."""
    try:
        from erw.engine import driver_tree as dt
    except ImportError:
        return None
    for t in dt.trees_of(d.forecast):
        if t.get("active") and t.get("pattern") not in ("growth", "", None):
            inputs = [n for n in t.get("nodes") or [] if n.get("role", "input") == "input"]
            if inputs and any(n.get("history") for n in inputs):
                return t
    return None


def _build_series(d: ReportData, t: dict[str, Any]) -> tuple[list[str], int, list[dict[str, Any]]]:
    """(periods short, n_hist, [{label, unit, values}]) for the tree's input nodes, history then base case."""
    from erw.engine import driver_tree as dt

    periods = [str(p) for p in ((d.forecast.get("schedules") or {}).get("base") or {}).get("periods") or []]
    res = dt.run(t, "base", periods) if periods else None
    inputs = [n for n in t.get("nodes") or [] if n.get("role", "input") == "input"]
    hist_years = sorted({str(y) for n in inputs for y in (n.get("history") or {})})
    labels = [short_year(y) for y in hist_years] + [short_year(p) for p in periods]
    series = []
    for n in inputs:
        h = n.get("history") or {}
        vals: list[float | None] = [_num(h.get(y)) for y in hist_years]
        vals += [_num((res.nodes.get(p) or {}).get(n["key"])) if res else None for p in periods]
        if len(_ok(vals)) >= 2:
            series.append(
                {"label": str(n.get("label") or n["key"]), "unit": str(n.get("unit") or ""), "values": vals}
            )
    return labels, len(hist_years), series


def _tree_applies(d: ReportData) -> str | None:
    t = _build_tree(d)
    if not t:
        return None
    from erw.engine import driver_tree as dt

    pat = dt.PATTERNS.get(str(t.get("pattern")))
    how = pat.label if pat else t.get("pattern")
    return f"Stage 4 builds {t.get('label') or 'revenue'} as {how} ({t.get('formula')})"


def _fmt_unit(v: float | None, unit: str) -> str:
    if v is None:
        return "n/a"
    if unit == "pct":
        return pct(v, 1)
    if unit == "usd_m":
        return money(v)
    if unit == "usd_m_per_unit":
        return f"${v * 1e6:,.0f}" if abs(v) < 1 else f"${v:,.2f}m"
    for size, word in ((1e9, "bn"), (1e6, "m")):  # a count filed in single units (seat miles)
        if abs(v) >= size:
            return f"{v / size:,.1f}{word}"
    return f"{v:,.1f}"


def _tree_build(d: ReportData, o: dict[str, Any]) -> Built:
    from erw.engine import driver_tree as dt

    t = _build_tree(d)
    assert t is not None
    labels, n_hist, series = _build_series(d, t)
    if not series:
        return Built(missing="The driver tree has no history or values to chart yet.")
    fig = go.Figure()
    first = series[0]
    fig.add_bar(
        x=labels,
        y=first["values"],
        name=first["label"],
        marker_color=_bar_colors(n_hist, len(labels), S.BLUE),
    )
    y2 = ""
    if len(series) > 1:
        sec = series[1]
        y2 = sec["label"]
        fig.add_scatter(
            x=labels,
            y=sec["values"],
            name=f"{sec['label']} (rhs)",
            yaxis="y2",
            mode="lines+markers",
            line={"color": S.ORANGE, "width": 2},
        )
    _fc_shade(fig, labels, n_hist)
    S.apply(fig, y_title=first["unit"].replace("usd_m", "$m").replace("count", "units"), y2_title=y2)
    if len(series) > 1 and series[1]["unit"] != "pct":
        fig.update_layout(yaxis2={"tickformat": ",.2s"})
    pat = dt.PATTERNS.get(str(t.get("pattern")))
    v = [x for x in first["values"] if x is not None]
    text = (
        f"{t.get('label') or 'Revenue'} = {t.get('formula')}: {first['label'].lower()} from "
        f"{_fmt_unit(v[0], first['unit'])} to {_fmt_unit(v[-1], first['unit'])} by {labels[-1]}"
    )
    return Built(
        fig=fig,
        takeaway=text,
        units=f"{pat.label if pat else 'driver'} build; history then our base case",
        source=_src(d, "company filings and documents as cited in Stage 4", f"{OURS} (Stage 4 driver tree)"),
    )


# ------------------------------------------------------------------ broker rating / target history
ACTION_SYMBOL = {"upgrade": "triangle-up", "downgrade": "triangle-down", "initiate": "diamond"}


def _history(d: ReportData) -> dict[str, list[dict[str, Any]]]:
    """Each broker's dated notes with a price target, oldest first (uploaded broker reports)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for broker, entries in d.broker_history.items():
        rows = [
            e
            for e in entries or []
            if isinstance(e, dict)
            and isinstance(e.get("price_target"), (int, float))
            and re.match(r"\d{4}-\d{2}-\d{2}", str(e.get("report_date") or ""))
        ]
        if rows:
            out[broker] = sorted(rows, key=lambda e: str(e["report_date"]))
    return out


def _bhist_applies(d: ReportData) -> str | None:
    h = _history(d)
    n = sum(len(v) for v in h.values())
    if n < 2:
        return None
    return f"{n} dated broker notes from {len(h)} broker(s) in the uploaded reports"


def _bhist_build(d: ReportData, o: dict[str, Any]) -> Built:
    h = _history(d)
    fig = go.Figure()
    first = min(str(e["report_date"])[:10] for v in h.values() for e in v)
    if d.prices:
        pts = [(t, p) for t, p in d.prices if t >= first]
        if pts:
            fig.add_scatter(
                x=[t for t, _ in pts],
                y=[p for _, p in pts],
                name="Share price",
                mode="lines",
                line={"color": S.INK, "width": 1.3},
                hovertemplate="%{x}: $%{y:,.2f}<extra>price</extra>",
            )
    end = d.prices[-1][0] if d.prices else d.as_of_date().isoformat()
    for i, (broker, rows) in enumerate(sorted(h.items())):
        color = S.series_color(i)
        xs = [str(e["report_date"])[:10] for e in rows]
        ys = [float(e["price_target"]) for e in rows]
        fig.add_scatter(  # the target holds until the next note: a step line to today
            x=[*xs, max(end, xs[-1])],
            y=[*ys, ys[-1]],
            name=broker,
            mode="lines",
            line={"color": color, "width": 1.6, "shape": "hv"},
            hoverinfo="skip",
            legendgroup=broker,
        )
        fig.add_scatter(
            x=xs,
            y=ys,
            mode="markers",
            showlegend=False,
            legendgroup=broker,
            marker={
                "color": color,
                "size": 9,
                "symbol": [ACTION_SYMBOL.get(str(e.get("rating_action") or ""), "circle") for e in rows],
                "line": {"color": "#ffffff", "width": 1},
            },
            hovertext=[
                f"{broker} {str(e['report_date'])[:10]}: {e.get('rating') or 'rating n/a'}, "
                f"target ${float(e['price_target']):,.0f}"
                + (f" ({e['pt_action']})" if e.get("pt_action") else "")
                for e in rows
            ],
            hoverinfo="text",
        )
    if d.target:
        S.ref_line(fig, d.target, f"Our target {ps(d.target)}", dash="dash", where="bottom right")
    S.apply(fig, y_title="$ per share")
    S.date_axis(fig, [first, end])
    # what changed over the last 12 months
    cut = date.fromordinal(date.fromisoformat(end[:10]).toordinal() - 365).isoformat()
    recent = [e for v in h.values() for e in v if str(e["report_date"]) >= cut]
    count = {
        k: sum(1 for e in recent if e.get(f) == k)
        for f, k in (
            ("pt_action", "raise"),
            ("pt_action", "cut"),
            ("rating_action", "upgrade"),
            ("rating_action", "downgrade"),
        )
    }
    parts = [f"{count[k]} target {k}{'s' if count[k] != 1 else ''}" for k in ("raise", "cut") if count[k]]
    parts += [f"{count[k]} {k}{'s' if count[k] != 1 else ''}" for k in ("upgrade", "downgrade") if count[k]]
    latest = max(((b, v[-1]) for b, v in h.items()), key=lambda x: str(x[1]["report_date"]))
    text = f"{len(h)} broker{'s' if len(h) != 1 else ''}"
    text += (
        f": {', '.join(parts)} in the last 12 months"
        if parts
        else ", no target changes in the last 12 months"
    )
    lb, le = latest
    lt = f"${float(le['price_target']):,.0f}"
    text += f"; latest {lb} {le.get('rating') or ''} at {lt} ({str(le['report_date'])[:10]})"
    note = "Markers: ▲ upgrade, ▼ downgrade, ◆ initiation, ● other note. " + "; ".join(
        f"{b}: {v[-1].get('rating') or '-'} ${float(v[-1]['price_target']):,.0f}"
        for b, v in sorted(h.items())
    )
    return Built(
        fig=fig,
        takeaway=" ".join(text.split()),
        units="$ per share; each broker's target held until its next note",
        note=note,
        source=_src(d, "broker reports uploaded to the run", d.price_source if d.prices else ""),
    )


# ------------------------------------------------------------------ peer multiple vs growth (comps fit)
def _lc(t: str) -> str:
    return t[:1].lower() + t[1:]


def _fit(d: ReportData) -> tuple[str, dict[str, Any]] | None:
    fits = (d.valuation.get("comps") or {}).get("fits") or {}
    order = [primary_method(d), *sorted(fits)]
    for m in order:
        f = fits.get(m)
        if (
            isinstance(f, dict)
            and isinstance(f.get("slope"), (int, float))
            and len(f.get("points") or []) >= 3
        ):
            return m, f
    return None


def _fit_applies(d: ReportData) -> str | None:
    got = _fit(d)
    if not got:
        return None
    m, f = got
    lab = mult_label(m)
    xl = _lc(str(f.get("x_label") or "growth"))
    return f"{len(f['points'])} peers' {lab} against {xl} in Stage 5 comps"


def _fit_build(d: ReportData, o: dict[str, Any]) -> Built:
    got = _fit(d)
    assert got is not None
    m, f = got
    lab = mult_label(m)
    pts = [
        p
        for p in f["points"]
        if isinstance(p.get("x"), (int, float)) and isinstance(p.get("y"), (int, float))
    ]
    xs = [float(p["x"]) for p in pts]
    fig = go.Figure(
        go.Scatter(
            x=xs,
            y=[float(p["y"]) for p in pts],
            mode="markers+text",
            text=[str(p.get("ticker") or "") for p in pts],
            textposition="top center",
            textfont={"size": 9, "color": S.MUTED},
            marker={"color": S.BLUE, "size": 8},
            name="Peers",
            cliponaxis=False,
            hovertemplate="%{text}: %{x:.1%}, %{y:.1f}x<extra></extra>",
        )
    )
    x0, implied = _num(f.get("x0")), _num(f.get("implied"))
    lo, hi = min([*xs, *([x0] if x0 is not None else [])]), max([*xs, *([x0] if x0 is not None else [])])
    a, k = float(f.get("intercept") or 0.0), float(f["slope"])
    fig.add_scatter(
        x=[lo, hi],
        y=[a + k * lo, a + k * hi],
        mode="lines",
        line={"color": S.FAINT, "dash": "dash", "width": 1.2},
        name=f"Fit (R² {f['r2']:.2f})" if isinstance(f.get("r2"), (int, float)) else "Fit",
        hoverinfo="skip",
    )
    if x0 is not None and implied is not None:
        fig.add_scatter(
            x=[x0],
            y=[implied],
            mode="markers+text",
            text=[d.ticker or "Company"],
            textposition="bottom center",
            textfont={"size": 10, "color": S.ORANGE},
            marker={"color": S.ORANGE, "size": 11, "symbol": "diamond"},
            name=f"{d.ticker or 'Company'} (implied)",
            hovertemplate="%{x:.1%}: implied %{y:.1f}x<extra></extra>",
        )
    S.apply(fig, x_title=str(f.get("x_label") or "growth"), y_title=f"{lab}, x")
    fig.update_xaxes(tickformat=".0%")
    text = f"{lab} rises {k / 100:.2f}x per point of {_lc(str(f.get('x_label') or 'growth'))} across peers"
    if k <= 0:
        text = f"Across peers, {lab} does not rise with {_lc(str(f.get('x_label') or 'growth'))}"
    if x0 is not None and implied is not None:
        text += f"; at our {pct(x0, 1)} the fit implies {implied:.1f}x"
    comps = d.valuation.get("comps") or {}
    return Built(
        fig=fig,
        takeaway=text,
        units=f"x; least-squares line of {lab} on {_lc(str(f.get('x_label') or 'growth'))}",
        source=_src(
            d, str(comps.get("source") or "peer data in Stage 5"), f"{OURS} (Stage 4 model for the company)"
        ),
    )


# ------------------------------------------------------------------ KPI trend and quarters (Stage 4)
def _kpi_pick(d: ReportData) -> tuple[Any, list[tuple[str, float]], list[tuple[str, float]]] | None:
    """The KPI to chart (one the forecast uses first), its reported points and its forecast. A level
    (ARR, subscribers, stores, balances) mixes quarter-end and year-end values; a flow is charted by fiscal
    year only, so a quarter is never set against a year."""
    from erw.exhibits import outlook as ol

    for k in ol.kpis(d.forecast, d.kpis) or []:
        if k.kind == "ratio":
            continue
        hist = k.history if k.level else [(p, v) for p, v in k.history if not p.startswith("Q")]
        fc = k.forecast  # by fiscal year (a level at the year end)
        if len(hist) + len(fc) >= 3 and hist:
            return k, hist, fc
    return None


def _kpid_applies(d: ReportData) -> str | None:
    pick = _kpi_pick(d)
    if pick is None:
        return None
    k = pick[0]
    return f"Stage 3 KPI {k.label}" + (
        f", which drives the Stage 4 build {k.build}" if k.drives else " (context)"
    )


def _kpid_build(d: ReportData, o: dict[str, Any]) -> Built:
    from erw.exhibits import outlook as ol

    pick = _kpi_pick(d)
    assert pick is not None
    k, hist, fc = pick
    labels = [ol.short_period(p) for p, _ in hist] + [ol.short_period(p) for p, _ in fc]
    vals = [v for _, v in hist] + [v for _, v in fc]
    fig = go.Figure(
        go.Bar(
            x=labels,
            y=vals,
            marker_color=_bar_colors(len(hist), len(labels), S.BLUE),
            hovertemplate="%{x}: %{y:,.1f}<extra></extra>",
        )
    )
    _fc_shade(fig, labels, len(hist))
    unit = {"usd_m": "$m", "count": "", "pct": "%"}.get(k.unit, k.unit)
    S.apply(fig, legend=False, y_title=unit)

    def f(v: float) -> str:
        return money(v) if k.unit == "usd_m" else pct(v, 1) if k.unit == "pct" else f"{v:,.0f}"

    (p0, v0), (pl, vl) = hist[0], (fc or hist)[-1]
    text = f"{k.label}: {f(v0)} in {ol.short_period(p0)}, {f(vl)} by {ol.short_period(pl)}"
    if fc:
        text += " in our base case"
    return Built(
        fig=fig,
        takeaway=text,
        units=(unit + "; " if unit else "") + ("reported, then our base case" if fc else "reported"),
        source=_src(
            d,
            "company reports approved in Stage 3",
            f"{OURS} (Stage 4 build “{k.build}”)" if fc else "",
        ),
        note="" if k.drives else "Context only: the forecast does not use this KPI.",
    )


def _qtr_applies(d: ReportData) -> str | None:
    from erw.exhibits import outlook as ol

    q = ol.quarters(d.forecast, d.quarter_lines)
    if q is None or q.withheld or not q.rows:
        return None
    return f"Stage 4 estimates for the next {len(q.rows)} quarters (split by {q.seasonality or 'last year'})"


def _qtr_build(d: ReportData, o: dict[str, Any]) -> Built:
    from erw.exhibits import outlook as ol

    q = ol.quarters(d.forecast, d.quarter_lines)
    assert q is not None
    rows = ol.quarter_rows(q)
    nxt = q.rows[0]
    text = f"Next {len(q.rows)} quarters: our revenue vs guidance and the Street"
    if nxt.revenue is not None and nxt.street_revenue is not None and nxt.street_revenue.median:
        gap = nxt.revenue / nxt.street_revenue.median - 1
        where = "in line with" if abs(gap) < 0.0005 else f"{pct(gap, 1, sign=True)} vs"
        text = (
            f"{ol.short_period(nxt.quarter)} revenue: ours {where} the Street median of "
            f"{nxt.street_revenue.n} brokers"
        )
    note = ""
    if not any(r.street_revenue for r in q.rows):
        note = (
            f"The brokers' quarterly figures could not be read ({d.quarter_lines_error})."
            if d.quarter_lines_error
            else "No uploaded broker report gives revenue by quarter."
        )
    return Built(
        table=rows,
        takeaway=text,
        units="$ millions; EPS in $ with its basis; (n) = number of brokers",
        source=_src(
            d, f"{OURS} (base case, Stage 4)", "guidance accepted in Stage 4", "uploaded broker reports"
        ),
        note=note,
    )


# ------------------------------------------------------------------ registry
SUMMARY = ("investment summary", "summary", "recommendation", "view")
FINANCIALS = ("estimates", "financial", "earnings", "thesis", "business")
VALUATION = ("valuation", "expected return", "price target")
RISK = ("risk", "downside", "break")

_DEFS: list[ChartDef] = [
    ChartDef(
        "price",
        "Share price performance",
        "summary",
        SUMMARY,
        "share-price history (Tiingo or Yahoo Finance)",
        _price_applies,
        _price_build,
        front=1,
        order=1,
    ),
    ChartDef(
        "key_financials",
        "Key financials",
        "summary",
        SUMMARY + FINANCIALS,
        "Stage 3 history (Stage 4 forecast if approved)",
        _kfin_applies,
        _kfin_build,
        kind="table",
        front=2,
        order=2,
    ),
    ChartDef(
        "revenue",
        "Revenue and growth",
        "financials",
        FINANCIALS + SUMMARY,
        "3+ years of reported revenue",
        _rev_applies,
        _rev_build,
        order=5,
        front=4,
    ),
    _seg_def("segment"),
    _seg_def("product"),
    _seg_def("geography"),
    ChartDef(
        "margins",
        "Margin trends",
        "financials",
        FINANCIALS,
        "revenue plus 2 of gross / operating / net income, 3+ years (not for financials)",
        _margins_applies,
        _margins_build,
        order=15,
    ),
    ChartDef(
        "roe",
        "Return on equity",
        "financials",
        FINANCIALS,
        "net income and equity, 3+ years",
        _roe_applies,
        _roe_build,
        order=19,
    ),
    ChartDef(
        "eps",
        "EPS trend",
        "financials",
        FINANCIALS,
        "diluted EPS, 3+ years",
        _eps_applies,
        _eps_build,
        order=17,
    ),
    ChartDef(
        "fcf",
        "Free cash flow and conversion",
        "financials",
        FINANCIALS,
        "operating cash flow and capex, 3+ years (not for financials)",
        _fcf_applies,
        _fcf_build,
        order=18,
    ),
    ChartDef(
        "capital_returns",
        "Shareholder returns",
        "financials",
        FINANCIALS,
        "dividends or buybacks in 3+ years",
        _returns_applies,
        _returns_build,
        order=19,
        default=False,
    ),
    ChartDef(
        "kpi",
        "Reported KPI trend",
        "financials",
        FINANCIALS,
        "a company KPI with 3+ periods in uploaded documents",
        _kpi_applies,
        _kpi_build,
        order=20,
    ),
    ChartDef(
        "kpi_drivers",
        "KPI trend and forecast",
        "financials",
        ("business", "estimates", "financial") + FINANCIALS,
        "a Stage 3 KPI with reported values, listed in the approved Stage 4 forecast",
        _kpid_applies,
        _kpid_build,
        order=11,
    ),
    ChartDef(
        "quarterly_estimates",
        "Next four quarters: estimates vs guidance and the Street",
        "street",
        ("estimates", "financial", "earnings") + FINANCIALS,
        "Stage 4 quarterly estimates from reported quarters (guidance and broker figures when available)",
        _qtr_applies,
        _qtr_build,
        kind="table",
        order=24,
        size="wide",
    ),
    ChartDef(
        "case_risks",
        "Upside and downside: the risks and their sizes",
        "valuation",
        ("downside", "risks", "valuation"),
        "upside or downside cases built from named risks (Stage 4)",
        _case_risks_applies,
        _case_risks_build,
        kind="table",
        order=26,
        size="wide",
    ),
    ChartDef(
        "scenarios",
        "Revenue scenarios",
        "financials",
        ("estimates", "downside", "valuation") + FINANCIALS,
        "2+ approved forecast cases",
        _scen_applies,
        _scen_build,
        order=25,
    ),
    ChartDef(
        "consensus",
        "Our estimates vs consensus",
        "street",
        ("estimates", "key debates", "variant") + FINANCIALS,
        "Street consensus (uploaded reports, Capital IQ or Yahoo) and an approved forecast",
        _cons_applies,
        _cons_build,
        kind="table",
        order=26,
        size="wide",
    ),
    ChartDef(
        "estimate_changes",
        "Estimate changes",
        "street",
        ("estimates", "financial", "earnings", "summary", "variant"),
        "an approved forecast; the previous approved version and Street consensus where there are any",
        _chg_applies,
        _chg_build,
        kind="table",
        order=27,
        size="wide",
        settings_help="Optional baseline to compare with as well, by version code: baseline: E2",
    ),
    ChartDef(
        "valuation_summary",
        "Valuation summary",
        "valuation",
        SUMMARY + VALUATION,
        "Stage 5 method results",
        _vsum_applies,
        _vsum_build,
        kind="table",
        order=3,
        front=5,
    ),
    ChartDef(
        "key_assumptions",
        "Key assumptions and how they compare",
        "financials",
        ("estimates",) + FINANCIALS + VALUATION,
        "an approved Stage 4 forecast",
        _kassum_applies,
        _kassum_build,
        kind="table",
        size="wide",
        order=16,
    ),
    ChartDef(
        "football_field",
        "Valuation range (football field)",
        "valuation",
        VALUATION,
        "Stage 5 methods across cases",
        _ff_applies,
        _ff_build,
        order=4,
        size="wide",
    ),
    ChartDef(
        "scenario_values",
        "Scenario values vs price",
        "valuation",
        VALUATION + RISK,
        "2+ case values per share",
        _cases_applies,
        _cases_build,
        order=6,
    ),
    _sens_def("target_multiple_x_metric", "Price target: target multiple x forward estimate", 7, True),
    _sens_def("wacc_x_terminal_growth", "DCF sensitivity: WACC x terminal growth", 8, True, dcf=True),
    _sens_def("exit_multiple_x_wacc", "DCF sensitivity: exit multiple x WACC", 9, False, dcf=True),
    _sens_def("growth_x_margin", "Sensitivity: revenue growth x margin", 10, False, dcf=True),
    ChartDef(
        "reverse_dcf",
        "What the price implies (reverse DCF)",
        "valuation",
        VALUATION + ("key debates", "variant"),
        "Stage 5 reverse DCF",
        _rdcf_applies,
        _rdcf_build,
        order=12,
    ),
    ChartDef(
        "revenue_build",
        "Revenue build (driver tree)",
        "financials",
        ("estimates", "thesis", "business") + FINANCIALS,
        "an active Stage 4 driver tree with operating drivers (e.g. units x price)",
        _tree_applies,
        _tree_build,
        order=13,
    ),
    ChartDef(
        "broker_history",
        "Broker rating and price-target history",
        "street",
        VALUATION + ("key debates", "estimates"),
        "2+ dated broker notes with price targets in the uploaded reports",
        _bhist_applies,
        _bhist_build,
        order=21,
    ),
    _band_def("pe"),
    _band_def("pb"),
    _band_def("ev_ebitda"),
    _band_def("ev_sales"),
    _band_def("ev_fcf"),
    _band_def("p_ffo"),
    ChartDef(
        "comps",
        "Peer multiples",
        "valuation",
        VALUATION,
        "3+ peer multiples entered in Stage 5",
        _comps_applies,
        _comps_build,
        order=14,
    ),
    ChartDef(
        "comps_fit",
        "Peer multiple vs growth",
        "valuation",
        VALUATION,
        "3+ peers with a multiple and growth (Stage 5 comps)",
        _fit_applies,
        _fit_build,
        order=15,
        default=False,
    ),
    ChartDef(
        "wacc",
        "Discount-rate build",
        "valuation",
        VALUATION,
        "Stage 5 WACC inputs with sources",
        _wacc_applies,
        _wacc_build,
        kind="table",
        order=20,
        default=False,
    ),
    ChartDef(
        "broker_targets",
        "Street price targets over time",
        "street",
        VALUATION + ("key debates",),
        "2+ dated broker price targets",
        _brokers_applies,
        _brokers_build,
        order=22,
    ),
    ChartDef(
        "call_tone",
        "Earnings-call tone by topic",
        "other",
        ("key debates", "earnings", "thesis", "business") + RISK,
        "an earnings-call tone summary with topics, accepted in Stage 2",
        _call_applies,
        _call_build,
        default=False,
        order=30,
    ),
    ChartDef(
        "risk_matrix",
        "Risk matrix (probability x impact)",
        "risk",
        RISK,
        "2+ risks, each rated 1-5 for probability and impact",
        _risk_applies,
        _risk_build,
        default=False,
        order=1,
        settings_help="One risk per line: risk | probability 1-5 | impact 1-5",
    ),
    ChartDef(
        "catalysts",
        "Catalyst timeline",
        "risk",
        ("catalyst",) + RISK,
        "2+ catalysts with dates (YYYY-MM-DD)",
        _cat_applies,
        _cat_build,
        order=1,
        size="wide",
    ),
]


def _saas_defs() -> list[ChartDef]:
    """The software and SaaS exhibits (erw.exhibits.saas): they apply only when the company reports the
    data (ARR, retention, cRPO, SBC) or Stage 5 valued it as a software company."""
    from erw.exhibits import saas as sx

    return [
        ChartDef(
            "saas_arr_bridge",
            "ARR bridge",
            "financials",
            FINANCIALS,
            "ARR at 3+ year ends (Stage 3 KPI or the Stage 4 SaaS template)",
            sx._arr_applies,
            sx._arr_build,
            order=3,
        ),
        ChartDef(
            "saas_retention",
            "Net revenue retention and current RPO growth",
            "financials",
            FINANCIALS,
            "net revenue retention or current RPO reported for 2+ periods",
            sx._ret_applies,
            sx._ret_build,
            order=4,
        ),
        ChartDef(
            "saas_margin_bridge",
            "Operating-margin bridge",
            "financials",
            FINANCIALS,
            "a software valuation in Stage 5 and the Stage 4 operating margin",
            sx._mb_applies,
            sx._mb_build,
            order=6,
        ),
        ChartDef(
            "saas_fcf_sbc",
            "FCF and FCF less SBC",
            "financials",
            FINANCIALS,
            "a software valuation in Stage 5, cash flow and SBC for 3+ years",
            sx._fs_applies,
            sx._fs_build,
            order=7,
        ),
        ChartDef(
            "saas_ev_ntm_growth",
            "EV/NTM revenue against growth",
            "valuation",
            VALUATION,
            "3+ peers with EV/NTM revenue and growth (Stage 5 software valuation)",
            sx._reg_applies,
            sx._reg_build,
            order=3,
        ),
        ChartDef(
            "saas_rule_of_40",
            "Rule of 40 against peers",
            "valuation",
            VALUATION,
            "3+ peers with NTM growth and FCF margin (Stage 5 software valuation)",
            sx._r40_applies,
            sx._r40_build,
            order=4,
        ),
    ]


_DEFS += _saas_defs()


def _industrial_defs() -> list[ChartDef]:
    """The orders-and-backlog exhibits (erw.exhibits.industrial): they apply only when Stage 4's base year
    carries the block (the industry's model guide names the order-book build) and it holds the data."""
    from erw.exhibits import industrial as ix

    return [
        ChartDef(
            "orders_backlog",
            "Orders, backlog and book-to-bill",
            "financials",
            FINANCIALS,
            "backlog at 3+ year ends in Stage 3 (orders are implied where not reported)",
            ix._ob_applies,
            ix._ob_build,
            order=4,
        ),
        ChartDef(
            "incremental_margin",
            "Operating margin and incremental margin",
            "financials",
            FINANCIALS,
            "operating income and revenue for 3+ years, with revenue moving 2% or more in two of them",
            ix._im_applies,
            ix._im_build,
            order=5,
        ),
    ]


_DEFS += _industrial_defs()


def _retail_defs() -> list[ChartDef]:
    from erw.exhibits import retail as rx

    return rx.defs()


_DEFS += _retail_defs()
CATALOG: dict[str, ChartDef] = {c.key: c for c in _DEFS}


def get(key: str) -> ChartDef | None:
    return CATALOG.get(key)


def available(d: ReportData) -> list[tuple[ChartDef, str]]:
    """(chart, reason it applies) for every chart whose data exists and applies to this company."""
    out = []
    for c in _DEFS:
        try:
            reason = c.applies(d)
        except Exception:  # noqa: BLE001 - a malformed payload means "not offered", never a crash
            reason = None
        if reason:
            out.append((c, reason))
    return out


def build(key: str, d: ReportData, options: dict[str, Any] | None = None) -> Built:
    """Built exhibit, or one with ``missing`` set when the chart is unknown or its data is gone."""
    c = CATALOG.get(key)
    if c is None:
        return Built(missing=f"Unknown exhibit type '{key}'.")
    try:
        if not c.applies(d):
            return Built(missing=f"No data for this exhibit any more ({c.needs}).")
        return c.build(d, options or {})
    except Exception as e:  # noqa: BLE001
        return Built(missing=f"Could not build this exhibit: {type(e).__name__}: {e}")


def _signed_pct(v: float) -> str:
    from erw.exhibits import outlook as ol  # late, as in the quarter exhibit

    return ol.signed_pct(v)
