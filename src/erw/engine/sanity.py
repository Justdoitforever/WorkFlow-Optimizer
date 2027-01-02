"""Reasonableness check on the forecast and the valuation (Stages 4 and 5).

The model checks say the model adds up and the report checks say the report matches the model. Nothing
there asks whether the model is believable. This pass does, by rule (no AI model), against four
yardsticks:

* ``history``: the company's own reported range and trend (Stage 3, through ``schedules.base_rates``);
* ``industry``: the industry's range for growth, margins, capex and cost ratios
  (:class:`erw.engine.benchmarks.BenchmarkRange`: SEC industry figures, or the Stage 2 peers);
* ``street``: Street estimates for revenue, EPS and margins, on the same GAAP or non-GAAP basis;
* ``valuation``: terminal growth, terminal value share, terminal margin, the discount rate against its
  beta, the target multiple against peers and history, the implied return against the rating;
* ``template``: the industry module's own rules (erw.ingest.industry_library ``reasonableness``).

Every flag carries the number, the benchmark it was compared with and where that benchmark comes from.
The analyst answers a flag by changing the number or by writing why it is right; the note is kept in the
stage payload (``sanity_notes``) and carried into the report. Flags are warnings: nothing here blocks an
approval. A benchmark that could not be had is listed in ``Result.unavailable`` with the reason, and
nothing is flagged against it.

Everything is a fraction (0.12 = 12%) unless a unit says otherwise. Pure: no database, no network.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from erw.engine import basis as bs
from erw.engine import calibration, model3
from erw.engine.benchmarks import LABELS, MEASURES, BenchmarkRange, unavailable

HISTORY, INDUSTRY, STREET, VALUATION, TEMPLATE = "history", "industry", "street", "valuation", "template"
GUIDANCE = "guidance"
CASES = "cases"
TRACK = "track"  # internal: the method's own back-test record. Never report material (support_sentence)
GROUPS = {
    HISTORY: "Against the company's own history",
    INDUSTRY: "Against the industry",
    STREET: "Against the Street",
    GUIDANCE: "Against the company's own guidance",
    VALUATION: "Valuation",
    CASES: "Upside and downside cases",
    TRACK: "Against this method's track record",
    TEMPLATE: "Industry-specific",
}
NOTES_KEY = "sanity_notes"  # payload key (Stage 4 and Stage 5): {flag id: {note, at, value, benchmark}}

MIN_HISTORY_YEARS = 3
MIN_TREND_YEARS = 4
TREND_SD = 2.0
LONG_RUN_GROWTH = 0.03  # growth fading towards this is normal, never "below history"
# how far outside its reported range a figure may be before it is flagged, by kind
SLACK = {"growth": 0.01, "margin": 0.005, "rate": 0.0025, "payout": 0.05, "days": 2.0}
# the smallest residual spread a trend is given (a perfectly straight four-year line proves little)
TREND_FLOOR = {"growth": 0.025, "margin": 0.0125, "rate": 0.0075, "payout": 0.06, "days": 5.0}
MEASURE_KIND = {
    "revenue_growth": "growth",
    "gross_margin": "margin",
    "operating_margin": "margin",
    "net_margin": "margin",
    "capex_pct_revenue": "rate",
    "rd_pct_revenue": "margin",
    "sm_pct_revenue": "margin",
    "sbc_pct_revenue": "rate",
}
# Stage 4 drivers that are one of the key measures: the measure (what the model produces) is checked,
# so the driver is not flagged a second time
DRIVER_MEASURE = {
    "revenue_growth": "revenue_growth",
    "gross_margin": "gross_margin",
    "ebit_margin": "operating_margin",
    "capex_pct": "capex_pct_revenue",
    "rd_pct": "rd_pct_revenue",
    "sm_pct": "sm_pct_revenue",
    "sbc_pct": "sbc_pct_revenue",
}
RATE_KEY = {m: d for d, m in DRIVER_MEASURE.items()}  # measure -> its ``base_rates`` key
STREET_LINES = (
    # (id, label, model line in estimate_changes.headline, Street metric, basis, unit, threshold)
    ("revenue", "Revenue", "revenue", "revenue", "", "usd_m", 0.05),
    ("eps_gaap", "EPS (GAAP)", "eps_gaap", "eps", bs.GAAP, "usd", 0.10),
    ("eps_non_gaap", "EPS (non-GAAP)", "eps_non_gaap", "eps", bs.NON_GAAP, "usd", 0.10),
    (
        "operating_margin",
        "Operating margin (GAAP)",
        "operating_margin",
        "operating_margin",
        bs.GAAP,
        "pct",
        0.02,
    ),
    (
        "operating_margin_non_gaap",
        "Operating margin (non-GAAP)",
        "operating_margin_non_gaap",
        "operating_margin",
        bs.NON_GAAP,
        "pct",
        0.02,
    ),
)
STREET_YEARS = 2  # the first two forecast years: consensus is thin beyond them
NOMINAL_GDP = 0.04
NOMINAL_GDP_SOURCE = (
    "long-run US nominal GDP growth of about 4% (about 2% real growth plus 2% inflation, the range of the "
    "Congressional Budget Office's long-term projections)"
)
TV_SHARE_LIMIT = 0.75
MATURE_GROWTH = 0.15  # a peer growing slower than this is "mature" for the terminal-margin comparison
ERP_BAND = (0.035, 0.07)  # equity risk premium practitioners use (surveys and implied premia)
BETA_BAND = (0.5, 2.0)
MIN_WACC_SPREAD = 0.01  # a WACC less than this above the risk-free rate prices equity like a bond
RATING_WORDS = {
    "buy": "buy",
    "overweight": "buy",
    "outperform": "buy",
    "strong buy": "buy",
    "long": "buy",
    "hold": "hold",
    "neutral": "hold",
    "equal weight": "hold",
    "equal-weight": "hold",
    "market perform": "hold",
    "sell": "sell",
    "underweight": "sell",
    "underperform": "sell",
    "short": "sell",
    "avoid": "sell",
}


# ------------------------------------------------------------------------------------ result shapes
@dataclass
class Flag:
    id: str  # stable: "history.capex_pct_revenue", "street.eps_gaap.2027", "valuation.terminal_growth"
    stage: int  # the stage whose number it is (4 or 5): where it is changed, and where its note is kept
    group: str
    label: str
    text: str  # the whole finding in one sentence
    value: float | None = None
    unit: str = "pct"
    period: str = ""
    benchmark: str = ""  # what it was compared with, in words and numbers
    source: str = ""  # where the benchmark comes from
    where: str = ""  # where the analyst changes the number
    low: float | None = None
    high: float | None = None
    direction: str = ""  # "above" | "below" | ""
    url: str | None = None
    note: str = ""  # the analyst's justification ("" = not answered)
    note_at: str = ""
    note_value: float | None = None  # the value when the note was written (to tell a later change)

    @property
    def justified(self) -> bool:
        return bool(self.note.strip())

    @property
    def shown(self) -> str:
        return fmt(self.value, self.unit)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "justified": self.justified, "shown": self.shown}


@dataclass
class Row:
    """One line of "Key assumptions and how they compare": our figure next to each yardstick."""

    key: str
    label: str
    unit: str = "pct"
    last: float | None = None  # last reported year
    last_period: str = ""
    values: dict[str, float] = field(default_factory=dict)  # forecast period -> our figure
    history: BenchmarkRange | None = None
    industry: BenchmarkRange | None = None
    street: dict[str, Any] | None = None  # {period, median, n, basis, source}
    flag_ids: list[str] = field(default_factory=list)


@dataclass
class Result:
    flags: list[Flag] = field(default_factory=list)
    unavailable: list[dict[str, str]] = field(default_factory=list)  # {id, group, label, reason, source}
    rows: list[Row] = field(default_factory=list)
    excluded: list[dict[str, str]] = field(default_factory=list)  # {label, why}: checks that do not apply
    track: dict[str, Any] | None = None  # the cases beside the back-test record (track_record.compare)

    @property
    def open(self) -> list[Flag]:
        return [f for f in self.flags if not f.justified]

    @property
    def justified(self) -> list[Flag]:
        return [f for f in self.flags if f.justified]

    def of_stage(self, stage: int) -> list[Flag]:
        return [f for f in self.flags if f.stage == stage]

    def flag(self, flag_id: str) -> Flag | None:
        return next((f for f in self.flags if f.id == flag_id), None)

    def miss(self, flag_id: str, group: str, label: str, reason: str, source: str = "") -> None:
        if not any(u["id"] == flag_id for u in self.unavailable):
            self.unavailable.append(
                {"id": flag_id, "group": group, "label": label, "reason": reason, "source": source}
            )


# ------------------------------------------------------------------------------------ helpers
def _f(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    x = float(v)
    return x if math.isfinite(x) else None


def _val(v: Any) -> float | None:
    """A Stage 5 input: the number itself or its ``{value, source}`` record."""
    return _f(v.get("value")) if isinstance(v, Mapping) else _f(v)


def _src(v: Any) -> str:
    return str(v.get("source") or "") if isinstance(v, Mapping) else ""


def fmt(v: float | None, unit: str = "pct") -> str:
    if v is None:
        return "n/a"
    if unit == "pct":
        return f"{v * 100:.1f}%"
    if unit == "pts":
        return f"{v * 100:.0f}"
    if unit == "pp":
        return f"{v * 100:.1f} points"
    if unit == "x":
        return f"{v:.1f}x"
    if unit == "usd":
        return f"${v:,.2f}"
    if unit == "usd_m":
        return f"${v:,.0f}M"
    if unit == "days":
        return f"{v:.0f} days"
    if unit == "beta":
        return f"{v:.2f}"
    return f"{v:,.2f}"


def _unit(kind: str) -> str:
    return "days" if kind == "days" else "pct"


def _year(period: Any) -> int | None:
    from erw.engine.consensus import fy_year

    return fy_year(period)


def _base_statement(forecast: Mapping[str, Any] | None) -> dict[str, Any]:
    st = ((forecast or {}).get("statements") or {}).get("base")
    return st if isinstance(st, dict) and isinstance(st.get("periods"), list) else {}


def _line(st: Mapping[str, Any], path: str) -> list[Any]:
    """A statement line by dotted path ("income_statement.revenue", "ratios.rotce", "saas.cash.fcf")."""
    node: Any = st
    for key in path.split("."):
        node = node.get(key) if isinstance(node, Mapping) else None
    return list(node) if isinstance(node, list) else []


def measures(forecast: Mapping[str, Any] | None) -> dict[str, dict[str, float]]:
    """The key measures the base case produces, per period (the reported base year first).

    Read from the statements, so they are what the model says whichever drivers built it (segments, an
    ARR build, a bank's spread). A measure whose lines the model does not have is absent."""
    st = _base_statement(forecast)
    periods = [str(p) for p in st.get("periods") or []]
    inc, cf = st.get("income_statement") or {}, st.get("cash_flow") or {}

    def col(src: Mapping[str, Any], key: str) -> list[float | None]:
        vals = list(src.get(key) or [])
        return [_f(vals[i]) if i < len(vals) else None for i in range(len(periods))]

    rev = col(inc, "revenue")
    out: dict[str, dict[str, float]] = {}

    def put(name: str, vals: list[float | None]) -> None:
        got = {p: v for p, v in zip(periods, vals, strict=True) if v is not None}
        if any(p in got for p in periods[1:]):
            out[name] = got

    def over_rev(num: list[float | None], sign: float = 1.0) -> list[float | None]:
        return [sign * n / r if n is not None and r else None for n, r in zip(num, rev, strict=True)]

    put(
        "revenue_growth",
        [None, *[b / a - 1 if a and b is not None else None for a, b in zip(rev, rev[1:], strict=False)]],
    )
    put("gross_margin", over_rev(col(inc, "gross_profit")))
    put("operating_margin", over_rev(col(inc, "operating_income")))
    put("net_margin", over_rev(col(inc, "net_income")))
    put("capex_pct_revenue", [abs(v) if v is not None else None for v in over_rev(col(cf, "capex"))])
    put("rd_pct_revenue", over_rev(col(inc, "rd")))
    put("sm_pct_revenue", over_rev(col(inc, "sales_marketing")))
    put("sbc_pct_revenue", over_rev(col(inc, "sbc")))
    return out


def own_history(measure: str, by_year: Mapping[str, Any] | None, label: str = "") -> BenchmarkRange:
    """The company's own reported range for one measure or driver."""
    source = "the company's reported history (Stage 3)"
    years = {str(k): float(v) for k, v in (by_year or {}).items() if _f(v) is not None}
    if len(years) < MIN_HISTORY_YEARS:
        return unavailable(
            measure,
            f"Stage 3 holds {len(years)} reported year{'' if len(years) == 1 else 's'} of "
            f"{_lc(label or LABELS.get(measure, measure))} (at least {MIN_HISTORY_YEARS} needed for a range)",
            source,
        )
    vals = list(years.values())
    names = list(years)
    return BenchmarkRange(
        measure=measure,
        low=min(vals),
        median=statistics.median(vals),
        high=max(vals),
        n=len(vals),
        period=f"{names[0]}-{names[-1]}",
        basis=f"lowest to highest of {len(vals)} reported years",
        source=source,
    )


def trend(by_year: Mapping[str, Any] | None) -> tuple[float, float] | None:
    """(the next year the straight-line trend of the reported years points to, the spread around it), or
    None with fewer than ``MIN_TREND_YEARS`` years."""
    ys = [float(v) for v in (by_year or {}).values() if _f(v) is not None]
    n = len(ys)
    if n < MIN_TREND_YEARS:
        return None
    xs = list(range(n))
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sxx
    resid = [y - (my + slope * (x - mx)) for x, y in zip(xs, ys, strict=True)]
    sd = math.sqrt(sum(r * r for r in resid) / (n - 2))
    return my + slope * (n - mx), sd


def _range_flag(
    result: Result,
    *,
    flag_id: str,
    stage: int,
    group: str,
    label: str,
    unit: str,
    values: Mapping[str, float],
    bench: BenchmarkRange,
    slack: float,
    against: str,
    where: str,
    low_floor: float | None = None,
) -> Flag | None:
    """Flag the period furthest outside ``bench``'s range (none when every period is inside it)."""
    if not bench.ok or bench.low is None or bench.high is None:
        return None
    lo = min(bench.low, low_floor) if low_floor is not None else bench.low
    worst: tuple[float, str, float, str] | None = None
    for period, v in values.items():
        gap, side = (v - bench.high, "above") if v > bench.high + slack else (lo - v, "below")
        if side == "below" and not v < lo - slack:
            continue
        if worst is None or gap > worst[0]:
            worst = (gap, period, v, side)
    if worst is None:
        return None
    _gap, period, v, side = worst
    span = f"{fmt(bench.low, unit)} to {fmt(bench.high, unit)}"
    mid = f", median {fmt(bench.median, unit)}" if bench.median is not None else ""
    bench_text = f"{against} of {span}{mid} ({bench.basis}{', ' + bench.period if bench.period else ''})"
    flag = Flag(
        id=flag_id,
        stage=stage,
        group=group,
        label=label,
        text=f"{label} of {fmt(v, unit)} in {period} is {side} {bench_text}.",
        value=v,
        unit=unit,
        period=period,
        benchmark=bench_text,
        source=bench.source,
        where=where,
        low=bench.low,
        high=bench.high,
        direction=side,
        url=bench.url,
    )
    result.flags.append(flag)
    return flag


def _forecast_only(values: Mapping[str, float], st: Mapping[str, Any]) -> dict[str, float]:
    periods = [str(p) for p in st.get("periods") or []]
    return {p: v for p, v in values.items() if p in periods[1:]}


# ------------------------------------------------------------------------------------ 1. history
def history_checks(
    result: Result, forecast: Mapping[str, Any], extra_history: Mapping[str, Mapping[str, Any]] | None = None
) -> None:
    """Key measures and the remaining drivers against the company's own reported range and trend."""
    st = _base_statement(forecast)
    if not st:
        return
    schedules = forecast.get("schedules") or {}
    base, rates = schedules.get("base") or {}, schedules.get("base_rates") or {}
    periods = [str(p) for p in st.get("periods") or []]
    ms = measures(forecast)
    for m in MEASURES:
        if m not in ms:
            continue
        row = _row(result, m, ms[m], periods)
        by_year = (extra_history or {}).get(m) or (rates.get(RATE_KEY.get(m, "")) or {}).get("by_year")
        bench = own_history(m, by_year)
        row.history = bench
        kind = MEASURE_KIND[m]
        fc = _forecast_only(ms[m], st)
        fid = f"{HISTORY}.{m}"
        if not bench.ok:
            result.miss(fid, HISTORY, LABELS[m], bench.unavailable or "", bench.source)
            continue
        flag = _range_flag(
            result,
            flag_id=fid,
            stage=4,
            group=HISTORY,
            label=LABELS[m],
            unit="pct",
            values=fc,
            bench=bench,
            slack=max(SLACK[kind], 0.1 * ((bench.high or 0) - (bench.low or 0))),
            against="the company's own range",
            where="Stage 4: the drivers behind it (assumptions table)",
            low_floor=LONG_RUN_GROWTH if kind == "growth" else None,
        ) or _trend_flag(result, fid, LABELS[m], kind, "pct", fc, periods, by_year)
        if flag:
            row.flag_ids.append(flag.id)
    used = _used_drivers(forecast)
    no_history: list[str] = []
    for a in forecast.get("assumptions") or []:
        driver = str(a.get("driver") or "")
        if a.get("case") != "base" or driver in DRIVER_MEASURE or driver not in used:
            continue
        sp = model3.spec(driver, base)
        if sp.kind not in SLACK:
            continue  # dollar amounts and prices have no ratio history
        values = {str(p): float(v) for p, v in (a.get("values") or {}).items() if _f(v) is not None}
        by_year = (rates.get(driver) or {}).get("by_year")
        bench = own_history(driver, by_year, sp.label)
        if not bench.ok:
            no_history.append(sp.label)
            continue
        unit = _unit(sp.kind)
        fid = f"{HISTORY}.{driver}"
        flag = _range_flag(
            result,
            flag_id=fid,
            stage=4,
            group=HISTORY,
            label=sp.label,
            unit=unit,
            values=values,
            bench=bench,
            slack=max(SLACK[sp.kind], 0.1 * ((bench.high or 0) - (bench.low or 0))),
            against="the company's own range",
            where=f"Stage 4: assumptions table, {sp.label}",
            low_floor=LONG_RUN_GROWTH if sp.kind == "growth" else None,
        )  # the trend test is kept for the key measures: on minor drivers it mostly flags noise
        if flag and str(a.get("outlier_justification") or "").strip():
            flag.note = str(a["outlier_justification"]).strip()  # the reason already written in the table
    if no_history:
        result.miss(
            f"{HISTORY}.drivers",
            HISTORY,
            f"{len(no_history)} other driver{'' if len(no_history) == 1 else 's'}",
            "no reported history to compare with: " + ", ".join(sorted(no_history)),
            "the company's reported history (Stage 3)",
        )


def jump_checks(result: Result, forecast: Mapping[str, Any]) -> None:
    """A driver that moves more from one year to the next than it ever did in the company's reported
    history and far more than in the rest of its forecast path (``calibration.jumps``): the cliff after a
    current year calibrated on one driver, a default that restarts from a stale level, an edit to one year
    only. Base case, the drivers the model uses; the first forecast year is compared with the latest
    reported level unless the reported quarters set it. A driver with fewer than two reported year-on-year
    moves is checked against its own path only (an unmistakable cliff), and listed as not measured against
    history when nothing is found."""
    schedules = forecast.get("schedules") or {}
    base, rates = schedules.get("base") or {}, schedules.get("base_rates") or {}
    periods = [str(p) for p in base.get("periods") or []]
    if not periods:
        return
    used = _used_drivers(forecast)
    short: list[str] = []
    for a in forecast.get("assumptions") or []:
        driver = str(a.get("driver") or "")
        if a.get("case") != "base" or driver not in used:
            continue
        sp = model3.spec(driver, base)
        if sp.kind not in calibration.MIN_STEP:
            continue
        hist = rates.get(driver)
        values = {str(p): float(v) for p, v in (a.get("values") or {}).items() if _f(v) is not None}
        # a first year set from the reported quarters is a fact: it is not measured against last year
        reported = "from reported quarters" in str(a.get("method") or "")
        got = calibration.jumps(
            values, periods, hist, sp.kind, str(base.get("label") or ""), first_reported=reported
        )
        if got is None:
            if (
                hist
                and calibration.largest_step(hist.get("by_year"), None) is None
                and len(set(values.values())) > 1
            ):
                short.append(sp.label)
            continue
        unit = _unit(sp.kind)

        def pts(v: float, unit: str = unit) -> str:
            return f"{abs(v) * 100:.1f} points" if unit == "pct" else fmt(abs(v), unit)

        move = pts(got["move"])
        typical = f"the typical move in the rest of its forecast path ({pts(got['typical'])} a year)"
        if got["largest"] is not None:
            bench_text = (
                f"its largest year-on-year move in {got['steps'] + 1} reported periods, {pts(got['largest'])}"
            )
            than = f"more than {calibration.JUMP_FACTOR:g}x {bench_text}, and than {typical}"
        else:
            bench_text = typical
            than = (
                f"more than {calibration.CLIFF_FACTOR:g}x {typical}; fewer than three reported years, so "
                "it is not measured against the company's history"
            )
        result.flags.append(
            Flag(
                id=f"{HISTORY}.jump.{driver}",
                stage=4,
                group=HISTORY,
                label=f"{sp.label}: year-on-year jump",
                text=(
                    f"{sp.label} moves from {fmt(got['from_value'], unit)} in {got['from']} to "
                    f"{fmt(got['to_value'], unit)} in {got['to']} ({move} "
                    f"{'up' if got['move'] > 0 else 'down'}), {than}. "
                    "A cliff from one year to the next usually means one year was set apart "
                    "from the others (a current year calibrated on this driver alone, or an edit to one "
                    "year): spread the change over the build's drivers, or let later years glide."
                ),
                value=got["to_value"],
                unit=unit,
                period=str(got["to"]),
                benchmark=bench_text,
                source="the company's reported history (Stage 3)",
                where=f"Stage 4: assumptions table, {sp.label}",
                direction="above" if got["move"] > 0 else "below",
            )
        )
    if short:
        result.miss(
            f"{HISTORY}.jump",
            HISTORY,
            "Year-on-year jumps",
            "fewer than three reported years to measure a normal move against: " + ", ".join(sorted(short)),
            "the company's reported history (Stage 3)",
        )


def deal_checks(result: Result, forecast: Mapping[str, Any]) -> None:
    """A growth driver whose default starts from a year that includes an acquisition or divestiture the
    filings do not let the app take out (``history.mark_deals``). Base case, drivers the model uses; a driver
    the analyst has set is theirs."""
    schedules = forecast.get("schedules") or {}
    base, rates = schedules.get("base") or {}, schedules.get("base_rates") or {}
    used = _used_drivers(forecast)
    for a in forecast.get("assumptions") or []:
        driver = str(a.get("driver") or "")
        deal = (rates.get(driver) or {}).get("deal")
        if a.get("case") != "base" or driver not in used or not deal:
            continue
        if str(a.get("method") or "").startswith("Analyst input"):
            continue
        sp = model3.spec(driver, base)
        first = next(iter(a.get("values") or {}), "")
        value = _f((a.get("values") or {}).get(first))
        low = _f(deal.get("low"))
        result.flags.append(
            Flag(
                id=f"{HISTORY}.deal.{driver}",
                stage=4,
                group=HISTORY,
                label=f"{sp.label}: includes a deal",
                text=(
                    f"{deal['text']} The forecast starts from the reported rate"
                    + (f" ({fmt(value, 'pct')} in {first})" if value is not None else "")
                    + ". Set the driver to the growth you expect without the deal, or say why the reported "
                    "rate is right."
                ),
                value=value,
                unit="pct",
                period=str(first),
                benchmark=(
                    f"growth in {deal['year']} without the acquired balance, {fmt(low, 'pct')} at the lowest"
                    if low is not None
                    else f"growth in {deal['year']} as reported, deal included"
                ),
                source="the annual report and the deal sizes it files (Stage 3, Segments & KPIs)",
                where=f"Stage 4: assumptions table, {sp.label}",
                direction="above" if low is not None and value is not None and value > low else "",
            )
        )


def one_off_checks(result: Result, forecast: Mapping[str, Any]) -> None:
    """A reported quarter of the current year that stands apart from the others (``quarters.one_offs``: a
    gain on a stake, a legal charge). It is in the year as reported, and later years grow from that year."""
    from erw.engine import quarters

    block = (forecast.get("schedules") or {}).get("current_year") or {}
    if not block.get("apply"):
        return
    lines = {**(block.get("parts") or {}), **((block.get("bank") or {}).get("lines") or {})}
    for key, sub in lines.items():
        for o in quarters.one_offs(sub):
            label, more = str(sub.get("label") or key), o["excess"] > 0
            result.flags.append(
                Flag(
                    id=f"{HISTORY}.one_off.{key}.{o['quarter'].replace(' ', '_')}",
                    stage=4,
                    group=HISTORY,
                    label=f"{label}: a quarter that stands apart",
                    text=(
                        f"{label} in {o['quarter']} was {o['value']:,.0f}m, {o['growth']:+.1%} on a year "
                        f"earlier, against {o['median']:+.1%} for the median quarter so far: about "
                        f"{abs(o['excess']):,.0f}m {'more' if more else 'less'} than that pace. It is not "
                        f"carried into the rest of {block.get('period')}, but it is in the year's total, and "
                        "later years grow from that total. If it was a one-off (the release or the 10-Q says "
                        "what it was), take it out of the next year's growth."
                    ),
                    value=o["growth"],
                    unit="pct",
                    period=str(block.get("period") or ""),
                    benchmark=f"median growth of the reported quarters, {o['median']:+.1%}",
                    source="the reported quarters (Stage 3)",
                    where=f"Stage 4: current year, {label}",
                    direction="above" if more else "below",
                )
            )


def rest_of_year_checks(result: Result, forecast: Mapping[str, Any]) -> None:
    """What the forecast leaves for the quarters still to come (``schedules.year_implied``): flagged when its
    margin or EPS is outside what the company has reported lately, or outside its own guidance; and a
    reported quarter whose margin stands apart, which the rest of the year does not repeat."""
    sched = forecast.get("schedules") or {}
    left = sched.get("year_implied") or {}
    names = ", ".join(left.get("quarters") or [])
    for r in left.get("rows") or []:
        if r["key"] == "net_income":
            continue  # the same news as EPS
        unit, (last_q, last_v) = r["unit"], r["latest"]
        g = r.get("guidance")
        off = bool(g) and not g["low"] - 1e-9 <= r["value"] <= g["high"] + 1e-9
        if not r["side"] and not off:
            continue
        seen = f"{fmt(r['low'], unit)} to {fmt(r['high'], unit)} in the quarters reported"
        text = (
            f"{left.get('period')} less the quarters reported leaves {r['label'].lower()} of "
            f"{fmt(r['value'], unit)} for {names}, against {fmt(last_v, unit)} in {last_q} and {seen}."
        )
        if off:
            basis = {"gaap": "GAAP", "non_gaap": "non-GAAP"}.get(g["basis"], "basis not stated")
            text += (
                f" The company guides {fmt(g['low'], unit)} to {fmt(g['high'], unit)} "
                f"({basis}; {g['source']})."
                + ("" if basis == "GAAP" else " That basis may leave out items ours includes.")
            )
        result.flags.append(
            Flag(
                id=f"{HISTORY}.rest_of_year.{r['key']}",
                stage=4,
                group=HISTORY if r["side"] else GUIDANCE,
                label=f"{r['label']}: what is left for {names}",
                text=text,
                value=r["value"],
                unit=unit,
                period=str(left.get("period") or ""),
                benchmark=seen,
                source="the reported quarters (Stage 3)",
                where="Stage 4: current year",
                direction=r["side"] or ("above" if r["value"] > g["high"] else "below"),
            )
        )
    lines = (sched.get("year_in_progress") or {}).get("lines") or {}
    for o in (lines.get("operating_income") or {}).get("apart") or []:
        more = o["gap"] > 0
        result.flags.append(
            Flag(
                id=f"{HISTORY}.margin_apart.{o['quarter'].replace(' ', '_')}",
                stage=4,
                group=HISTORY,
                label=f"Operating margin: {o['quarter']} stands apart",
                text=(
                    f"Operating margin in {o['quarter']} was {fmt(o['ratio'], 'pct')}, about "
                    f"{abs(o['gap']) * 100:.1f} points {'above' if more else 'below'} the latest four "
                    "quarters after the seasonal pattern. The figures do not say whether it was a one-off "
                    f"or a change in the business. It is not repeated in {names}. If it is a change, set the "
                    f"{left.get('period')} margin yourself."
                ),
                value=o["ratio"],
                unit="pct",
                period=str(left.get("period") or ""),
                benchmark="the median of the latest four quarters, each with its season taken out",
                source="the reported quarters (Stage 3)",
                where="Stage 4: current year",
                direction="above" if more else "below",
            )
        )


def _used_drivers(forecast: Mapping[str, Any]) -> set[str]:
    """The drivers the model is built from (a stored driver the template ignores is not checked)."""
    from erw.engine.forecast import required_drivers

    base = (forecast.get("schedules") or {}).get("base") or {}
    try:
        need = set(required_drivers(base))
    except Exception:  # noqa: BLE001 - an unusual base year: check every stored driver instead
        need = set()
    stored = {str(a.get("driver")) for a in forecast.get("assumptions") or [] if a.get("case") == "base"}
    return (need & stored) or stored


def _trend_flag(
    result: Result,
    flag_id: str,
    label: str,
    kind: str,
    unit: str,
    values: Mapping[str, float],
    periods: list[str],
    by_year: Mapping[str, Any] | None,
) -> Flag | None:
    """The first forecast year against the straight-line trend of the reported years."""
    first = next((p for p in periods[1:] if p in values), None)
    tr = trend(by_year)
    if first is None or tr is None:
        return None
    expected, sd = tr
    sd = max(sd, TREND_FLOOR.get(kind, 0.01))
    v = values[first]
    z = (v - expected) / sd
    if abs(z) <= TREND_SD:
        return None
    side = "above" if z > 0 else "below"
    n = len([x for x in (by_year or {}).values() if _f(x) is not None])
    bench_text = (
        f"the trend of the last {n} reported years, which points to {fmt(expected, unit)} "
        f"(typical spread around the trend {fmt(sd, unit)})"
    )
    flag = Flag(
        id=flag_id,
        stage=4,
        group=HISTORY,
        label=label,
        text=(
            f"{label} of {fmt(v, unit)} in {first} is {abs(z):.1f} standard deviations {side} {bench_text}."
        ),
        value=v,
        unit=unit,
        period=first,
        benchmark=bench_text,
        source="the company's reported history (Stage 3)",
        where="Stage 4: assumptions table",
        low=expected - TREND_SD * sd,
        high=expected + TREND_SD * sd,
        direction=side,
    )
    result.flags.append(flag)
    return flag


def _row(result: Result, measure: str, values: Mapping[str, float], periods: list[str]) -> Row:
    row = next((r for r in result.rows if r.key == measure), None)
    if row is None:
        base_p = periods[0] if periods else ""
        row = Row(
            key=measure,
            label=LABELS.get(measure, measure),
            last=values.get(base_p),
            last_period=base_p,
            values={p: v for p, v in values.items() if p != base_p},
        )
        result.rows.append(row)
    return row


# ------------------------------------------------------------------------------------ 2. industry
def industry_checks(
    result: Result, forecast: Mapping[str, Any], benchmarks: Mapping[str, BenchmarkRange] | None
) -> None:
    st = _base_statement(forecast)
    if not st:
        return
    periods = [str(p) for p in st.get("periods") or []]
    ms = measures(forecast)
    for m in MEASURES:
        if m not in ms:
            result.excluded.append(
                {
                    "label": LABELS[m],
                    "why": "the forecast has no such line for this company (its template does not model it, "
                    "or Stage 3 holds no figure for it)",
                }
            )
            continue
        row = _row(result, m, ms[m], periods)
        fid = f"{INDUSTRY}.{m}"
        bench = (benchmarks or {}).get(m)
        if bench is None:
            result.miss(fid, INDUSTRY, LABELS[m], "no industry or peer benchmark was loaded for this run")
            continue
        row.industry = bench
        if not bench.ok:
            result.miss(fid, INDUSTRY, LABELS[m], bench.unavailable or "no figures", bench.source)
            continue
        kind = MEASURE_KIND[m]
        values = _forecast_only(ms[m], st)
        if kind == "growth":
            # the industry's growth is a recent year: compare the near years, not the faded out-years
            values = dict(list(values.items())[:STREET_YEARS])
        flag = _range_flag(
            result,
            flag_id=fid,
            stage=4,
            group=INDUSTRY,
            label=LABELS[m],
            unit="pct",
            values=values,
            bench=bench,
            slack=SLACK[kind],
            against="the industry range",
            where="Stage 4: the drivers behind it (assumptions table)",
        )
        if flag:
            row.flag_ids.append(flag.id)


# ------------------------------------------------------------------------------------ 3. Street
def _street_year(
    rows: list[dict[str, Any]], metric: str, basis: str, year: int
) -> tuple[dict[str, Any] | None, str]:
    """(the Street's figure for one year, which kind of source gave it)."""
    for kind, name in (("broker", "brokers"), ("aggregator", "consensus services")):
        got = bs.by_year(rows, metric, basis or bs.GAAP, [year], kind).get(year)
        if got:
            return got, name
    return None, ""


def street_checks(
    result: Result,
    forecast: Mapping[str, Any],
    valuation: Mapping[str, Any] | None,
    street_rows: list[dict[str, Any]] | None,
) -> None:
    """Revenue, EPS and margins of the first forecast years against the Street, like for like."""
    from erw.engine.estimate_changes import headline

    head = headline(dict(forecast), None)
    years = list(head.get("years") or [])[:STREET_YEARS]
    if not years:
        return
    src = "Street estimates held for this company (uploaded broker reports, terminal exports)"
    for key, label, line, metric, basis, unit, limit in STREET_LINES:
        ours = (head.get("values") or {}).get(line) or {}
        if not ours:
            continue  # the model has no such line (a bank has no operating margin; no non-GAAP layer)
        for year in years:
            fid = f"{STREET}.{key}.{year}"
            period = f"FY{year}E"
            if year not in ours:
                continue
            if street_rows is None:
                result.miss(fid, STREET, f"{label} {period}", "Street estimates were not loaded", src)
                continue
            got, kind = _street_year(street_rows, metric, basis, year)
            if not got:
                unstated = [
                    r
                    for r in bs.clean([r for r in street_rows if not r.get("peer")])
                    if r.get("metric") == metric and _year(r.get("period")) == year and not r.get("basis")
                ]
                why = f"no Street estimate for FY{year}"
                if basis:
                    why += f" on a {bs.label(basis)} basis"
                if basis and unstated:
                    why += (
                        f" ({len(unstated)} estimate{'' if len(unstated) == 1 else 's'} without a stated "
                        "basis not used)"
                    )
                result.miss(fid, STREET, f"{label} {period}", why, src)
                continue
            med = float(got["median"])
            vals = [float(v) for _n, v in got["sources"]]
            v = float(ours[year])
            gap = v - med if unit == "pct" else (v / med - 1 if med else 0.0)
            names = ", ".join(str(n) for n, _v in got["sources"][:5])
            street = {
                "period": period,
                "median": med,
                "n": int(got["n"]),
                "basis": basis,
                "source": f"median of {got['n']} {kind if got['n'] > 1 else kind.rstrip('s')} ({names})",
                "low": min(vals),
                "high": max(vals),
            }
            mkey = {"revenue": "", "operating_margin": "operating_margin"}.get(key, "")
            if mkey:
                row = next((r for r in result.rows if r.key == mkey), None)
                if row is not None and row.street is None:
                    row.street = street
            outside = v > max(vals) or v < min(vals)
            if abs(gap) <= limit or (len(vals) >= 3 and not outside):
                continue
            side = "above" if gap > 0 else "below"
            how = f"{abs(gap) * 100:.1f} points" if unit == "pct" else f"{abs(gap):.0%}"
            spread = f"; range {fmt(min(vals), unit)} to {fmt(max(vals), unit)}" if len(vals) > 1 else ""
            bench_text = (
                f"the Street's {fmt(med, unit)} ({street['source']}{spread}"
                f"{', ' + bs.label(basis) if basis else ''})"
            )
            flag = Flag(
                id=fid,
                stage=4,
                group=STREET,
                label=f"{label} {period}",
                text=f"{label} of {fmt(v, unit)} in {period} is {how} {side} {bench_text}.",
                value=v,
                unit=unit,
                period=period,
                benchmark=bench_text,
                source=src,
                where="Stage 4: the drivers behind it (assumptions table)",
                low=min(vals),
                high=max(vals),
                direction=side,
            )
            result.flags.append(flag)
            if mkey:
                row = next((r for r in result.rows if r.key == mkey), None)
                if row is not None:
                    row.flag_ids.append(fid)


# ------------------------------------------------------------------------------------ 3b. guidance
# how far outside the company's own range a base-case figure may sit before it is flagged (rounding), and
# how far from a single guided figure (a point, not a range)
GUIDANCE_SLACK = {"usd_m": 0.002, "usd": 0.005, "pct": 0.001}
GUIDANCE_POINT = {"usd_m": 0.02, "usd": 0.04, "pct": 0.01}


def _guided(rows: list[Any], metric: str, basis: str, unit: str, year: int) -> dict[str, Any] | None:
    """The latest accepted company guidance for (metric, basis, fiscal year), None when there is none.
    EPS and margin guidance without a stated basis is not set against either basis."""
    best: dict[str, Any] | None = None
    for g in rows:
        if not isinstance(g, Mapping) or str(g.get("metric") or "") != metric:
            continue
        if str(g.get("period") or "").replace(" ", "").upper() != f"FY{year}":
            continue
        if str(g.get("unit") or "usd_m") != unit or str(g.get("status") or "approved") == "rejected":
            continue
        if basis and str(g.get("basis") or "") != basis:
            continue
        lo, hi, mid = _f(g.get("low")), _f(g.get("high")), _f(g.get("value"))
        if lo is None or hi is None:
            lo = hi = mid
        if lo is None or hi is None:
            continue
        row = {**g, "low": min(lo, hi), "high": max(lo, hi)}
        if best is None or str(row.get("report_date") or "") > str(best.get("report_date") or ""):
            best = row
    return best


def guidance_checks(result: Result, forecast: Mapping[str, Any]) -> None:
    """The base case of the guided years against the company's own guidance (``guidance_track``, the rows
    the analyst accepted): a forecast outside the range the company gave is flagged, whichever side. A
    line the company did not guide is not checked and not reported as missing."""
    from erw.engine.estimate_changes import headline

    rows = [g for g in forecast.get("guidance_track") or [] if isinstance(g, Mapping)]
    if not rows:
        return
    head = headline(dict(forecast), None)
    years = list(head.get("years") or [])[:STREET_YEARS]
    for key, label, line, metric, basis, unit, _limit in STREET_LINES:
        ours = (head.get("values") or {}).get(line) or {}
        for year in years:
            if year not in ours:
                continue
            g = _guided(rows, metric, basis, unit, year)
            if g is None:
                continue
            v, lo, hi = float(ours[year]), float(g["low"]), float(g["high"])
            point = lo == hi
            slack = (GUIDANCE_POINT if point else GUIDANCE_SLACK)[unit]
            room_lo = slack if unit == "pct" else abs(lo) * slack
            room_hi = slack if unit == "pct" else abs(hi) * slack
            if lo - room_lo <= v <= hi + room_hi:
                continue
            side = "above" if v > hi else "below"
            period = f"FY{year}E"
            who = str(g.get("doc_title") or g.get("cited_by") or "accepted guidance")
            when = f", {g['report_date']}" if g.get("report_date") else ""
            rng = fmt(lo, unit) if point else f"{fmt(lo, unit)} to {fmt(hi, unit)}"
            bench_text = (
                f"the company's own guidance of {rng}"
                f"{' (' + bs.label(basis) + ')' if basis else ''} ({who}{when})"
            )
            edge = hi if v > hi else lo
            gap = abs(v - edge) if unit == "pct" else (abs(v / edge - 1) if edge else 0.0)
            how = f"{gap * 100:.1f} points" if unit == "pct" else f"{gap:.1%}"
            end = "the guided figure" if point else f"the {'top' if v > hi else 'bottom'} of the range"
            result.flags.append(
                Flag(
                    id=f"{GUIDANCE}.{key}.{year}",
                    stage=4,
                    group=GUIDANCE,
                    label=f"{label} {period}",
                    text=f"{label} of {fmt(v, unit)} in {period} is {how} {side} {end} in {bench_text}.",
                    value=v,
                    unit=unit,
                    period=period,
                    benchmark=bench_text,
                    source="Company guidance accepted in Stage 4 (guidance_track)",
                    where="Stage 4: the drivers behind it (assumptions table)",
                    low=lo,
                    high=hi,
                    direction=side,
                )
            )


# ------------------------------------------------------------------------------------ 4. valuation
def _dcf_applies(valuation: Mapping[str, Any]) -> bool:
    from erw.engine import methods as mt

    choice = (valuation.get("inputs") or {}).get("method") or valuation.get("method_choice")
    try:
        return bool(mt.applies(choice, "dcf"))
    except Exception:  # noqa: BLE001 - an older payload without a method choice: the DCF is what it has
        return True


def mature_peer_margin(
    peers: Iterable[Mapping[str, Any]] | None, key: str = "operating_margin"
) -> BenchmarkRange:
    """The best margin among the run's mature peers (those growing slower than ``MATURE_GROWTH``)."""
    source = "Stage 2 peers' latest annual filings (SEC EDGAR)"
    rows = [p for p in peers or [] if _f(p.get(key)) is not None]
    if len(rows) < 3:
        return unavailable(
            "terminal_margin",
            f"only {len(rows)} peer{'' if len(rows) == 1 else 's'} with a reported margin "
            "(at least 3 needed)",
            source,
        )
    mature = [p for p in rows if (g := _f(p.get("revenue_growth"))) is not None and g < MATURE_GROWTH]
    pool, what = (mature, "mature peers (growing below 15%)") if mature else (rows, "peers (none is mature)")
    best = max(pool, key=lambda p: float(p[key]))
    vals = [float(p[key]) for p in pool]
    return BenchmarkRange(
        measure="terminal_margin",
        low=min(vals),
        median=statistics.median(vals),
        high=max(vals),
        n=len(vals),
        basis=f"best of {len(vals)} {what}: {best.get('ticker') or best.get('name') or 'peer'}",
        source=source,
    )


def valuation_checks(
    result: Result,
    forecast: Mapping[str, Any],
    valuation: Mapping[str, Any] | None,
    *,
    peers: Iterable[Mapping[str, Any]] | None = None,
    rating: str = "",
    expected_rating: str = "",
    rating_rule: str = "",
) -> None:
    if not valuation or not (valuation.get("inputs") or valuation.get("wacc_build")):
        return
    inp = valuation.get("inputs") or {}
    wb = valuation.get("wacc_build") or {}
    dcf = _dcf_applies(valuation)
    computed = bool(valuation.get("results") or valuation.get("price_target"))
    if not computed:
        result.miss(
            f"{VALUATION}.results",
            VALUATION,
            "Valuation results",
            "the valuation has not been calculated yet (press Calculate at Stage 5): only its inputs "
            "were checked",
        )

    # terminal growth against the risk-free rate and long-run nominal GDP growth
    g, rf = _val(inp.get("terminal_growth")), _val(inp.get("risk_free"))
    if g is not None:
        caps = [(NOMINAL_GDP, NOMINAL_GDP_SOURCE)]
        if rf is not None:
            caps.append(
                (
                    rf,
                    f"the risk-free rate used in this valuation ({_src(inp.get('risk_free')) or 'Stage 5'})",
                )
            )
        else:
            result.miss(
                f"{VALUATION}.terminal_growth", VALUATION, "Terminal growth", "no risk-free rate entered"
            )
        over = [(c, s) for c, s in caps if g > c + 1e-9]
        if over:
            cap, _s = min(over)
            bench_text = " and ".join(f"{fmt(c)} ({s})" for c, s in over)
            result.flags.append(
                Flag(
                    id=f"{VALUATION}.terminal_growth",
                    stage=5,
                    group=VALUATION,
                    label="Terminal growth",
                    text=(
                        f"Terminal growth of {fmt(g)} is above {bench_text}: a company growing faster than "
                        "the economy for ever would become the economy."
                    ),
                    value=g,
                    benchmark=bench_text,
                    source="; ".join(s for _c, s in over),
                    where="Stage 5: discount rate and terminal inputs, terminal growth",
                    high=cap,
                    direction="above",
                )
            )

    # terminal value share of enterprise value
    tv = _f(valuation.get("tv_share"))
    if not dcf:
        result.excluded.append(
            {"label": "Terminal value share of EV", "why": "the method choice excludes an unlevered DCF"}
        )
    elif tv is None:
        if computed:
            result.miss(f"{VALUATION}.tv_share", VALUATION, "Terminal value share of EV", "not computable")
    elif tv >= TV_SHARE_LIMIT:
        bench_text = f"the usual ceiling of {TV_SHARE_LIMIT:.0%} to 80% of enterprise value"
        result.flags.append(
            Flag(
                id=f"{VALUATION}.tv_share",
                stage=5,
                group=VALUATION,
                label="Terminal value share of EV",
                text=(
                    f"The terminal value is {fmt(tv)} of enterprise value (base case, perpetuity method), "
                    f"above {bench_text}: most of the value rests on what happens after the forecast."
                ),
                value=tv,
                benchmark=bench_text,
                source="valuation practice (a longer explicit forecast or a fade lowers it)",
                where="Stage 5: terminal growth and discount rate; Stage 4: forecast years",
                high=TV_SHARE_LIMIT,
                direction="above",
                note=str(
                    (inp.get("check_overrides") or {}).get(
                        f"Terminal value share of EV below {TV_SHARE_LIMIT:.0%}"
                    )
                    or ""
                ),
            )
        )

    # terminal margin against the best mature peer
    st = _base_statement(forecast)
    op = measures(forecast).get("operating_margin") or {}
    periods = [str(p) for p in st.get("periods") or []]
    if not dcf or not op or not periods:
        result.excluded.append(
            {
                "label": "Terminal margin against the best mature peer",
                "why": "no operating margin in this forecast (not an operating-margin business)"
                if dcf
                else "the method choice excludes an unlevered DCF",
            }
        )
    else:
        last = next((p for p in reversed(periods[1:]) if p in op), None)
        bench = mature_peer_margin(peers)
        fid = f"{VALUATION}.terminal_margin"
        if not bench.ok:
            result.miss(fid, VALUATION, "Terminal operating margin", bench.unavailable or "", bench.source)
        elif last and bench.high is not None and op[last] > bench.high + SLACK["margin"]:
            bench_text = f"{fmt(bench.high)}, the {bench.basis}"
            result.flags.append(
                Flag(
                    id=fid,
                    stage=5,
                    group=VALUATION,
                    label="Terminal operating margin",
                    text=(
                        f"The operating margin the terminal value is built on, {fmt(op[last])} in {last}, "
                        f"is above {bench_text}."
                    ),
                    value=op[last],
                    period=last,
                    benchmark=bench_text,
                    source=bench.source,
                    where="Stage 4: margin drivers in the final forecast years",
                    high=bench.high,
                    direction="above",
                )
            )

    # discount rate against its beta
    beta, erp = _val(inp.get("beta")), _val(inp.get("erp"))
    ke, wacc = _f(wb.get("cost_of_equity")), _f(wb.get("wacc"))
    capm_src = "CAPM with an equity risk premium of 3.5% to 7% (the range of survey and implied premia)"
    if beta is not None and not BETA_BAND[0] <= beta <= BETA_BAND[1]:
        bench_text = f"the {BETA_BAND[0]:.1f} to {BETA_BAND[1]:.1f} most listed companies fall in"
        result.flags.append(
            Flag(
                id=f"{VALUATION}.beta",
                stage=5,
                group=VALUATION,
                label="Beta",
                text=f"Beta of {beta:.2f} is {'above' if beta > BETA_BAND[1] else 'below'} {bench_text}.",
                value=beta,
                unit="beta",
                benchmark=bench_text,
                source=_src(inp.get("beta")) or "Stage 5 input",
                where="Stage 5: discount rate inputs, beta",
                low=BETA_BAND[0],
                high=BETA_BAND[1],
                direction="above" if beta > BETA_BAND[1] else "below",
            )
        )
    if ke is None or beta is None or rf is None:
        if computed:
            result.miss(
                f"{VALUATION}.cost_of_equity",
                VALUATION,
                "Cost of equity for its beta",
                "the cost of equity, beta or risk-free rate is missing from the valuation",
            )
    else:
        lo, hi = rf + beta * ERP_BAND[0], rf + beta * ERP_BAND[1]
        if not lo - 1e-9 <= ke <= hi + 1e-9:
            side = "above" if ke > hi else "below"
            prem = f" The equity risk premium used is {fmt(erp)}." if erp is not None else ""
            bench_text = f"{fmt(lo)} to {fmt(hi)} for a beta of {beta:.2f} and a risk-free rate of {fmt(rf)}"
            result.flags.append(
                Flag(
                    id=f"{VALUATION}.cost_of_equity",
                    stage=5,
                    group=VALUATION,
                    label="Cost of equity",
                    text=f"Cost of equity of {fmt(ke)} is {side} the band of {bench_text}.{prem}",
                    value=ke,
                    benchmark=bench_text,
                    source=capm_src,
                    where="Stage 5: discount rate inputs (equity risk premium, size premium, beta)",
                    low=lo,
                    high=hi,
                    direction=side,
                )
            )
    if dcf and wacc is not None and rf is not None:
        problem = ""
        if wacc < rf + MIN_WACC_SPREAD:
            problem, side, edge = (
                f"less than a point above the risk-free rate of {fmt(rf)}",
                "below",
                rf + MIN_WACC_SPREAD,
            )
        elif ke is not None and wacc > ke + 1e-9:
            problem, side, edge = f"above the cost of equity of {fmt(ke)}", "above", ke
        if problem:
            result.flags.append(
                Flag(
                    id=f"{VALUATION}.wacc",
                    stage=5,
                    group=VALUATION,
                    label="WACC",
                    text=f"WACC of {fmt(wacc)} is {problem}: it should sit between the after-tax cost of "
                    "debt and the cost of equity.",
                    value=wacc,
                    benchmark=problem,
                    source="WACC build (Stage 5)",
                    where="Stage 5: discount rate inputs (debt weight, cost of debt)",
                    low=edge if side == "below" else None,
                    high=edge if side == "above" else None,
                    direction=side,
                )
            )

    _multiple_check(result, valuation)

    # implied return against the rating
    pt = valuation.get("price_target") or {}
    upside = _f(pt.get("upside"))
    if upside is None:
        upside = _f((valuation.get("results") or {}).get("upside"))
    mine, expected = (
        RATING_WORDS.get(rating.strip().lower()),
        RATING_WORDS.get(expected_rating.strip().lower()),
    )
    if not rating.strip():
        result.excluded.append(
            {"label": "Implied return against the rating", "why": "no rating set yet (Stage 6)"}
        )
    elif upside is None:
        result.miss(
            f"{VALUATION}.rating",
            VALUATION,
            "Implied return against the rating",
            "no price target or share price",
        )
    elif mine is None or expected is None:
        result.miss(
            f"{VALUATION}.rating",
            VALUATION,
            "Implied return against the rating",
            f"the rating '{rating}' is not one of the buy / hold / sell words the rule knows",
        )
    elif mine != expected:
        bench_text = (
            f"'{expected_rating}' for a return of {upside:+.0%} ({rating_rule})"
            if rating_rule
            else f"'{expected_rating}'"
        )
        result.flags.append(
            Flag(
                id=f"{VALUATION}.rating",
                stage=5,
                group=VALUATION,
                label="Implied return against the rating",
                text=f"The price target implies a return of {upside:+.0%}, but the rating is '{rating}'; "
                f"the rating bands give {bench_text}.",
                value=upside,
                benchmark=bench_text,
                source="rating bands of the report template (Stage 6)",
                where="Stage 6: rating; or Stage 5: price target",
                direction="above" if upside > 0 else "below",
            )
        )


def _multiple_check(result: Result, valuation: Mapping[str, Any]) -> None:
    """A price target that needs a multiple above both today's and what peers or history have shown."""
    pt = valuation.get("price_target") or {}
    method, mult, cur = str(pt.get("method") or ""), _f(pt.get("multiple")), _f(pt.get("current_multiple"))
    label = "Target multiple"
    fid = f"{VALUATION}.multiple_expansion"
    if not method or mult is None:
        if pt:
            result.excluded.append({"label": label, "why": "the price target is not set by a multiple"})
        return
    name = str(pt.get("label") or method)
    comps = valuation.get("comps") or {}
    stat = (comps.get("stats") or {}).get(method) or {}
    col = str(stat.get("column") or "")
    peer_vals = [
        float(r[col])
        for r in comps.get("rows") or []
        if col and r.get("in_stats", True) and _f(r.get(col)) is not None
    ]
    band = (valuation.get("multiple_bands") or {}).get(method) or {}
    hist_vals = [float(v) for v in band.get("values") or [] if _f(v) is not None]
    benches: list[tuple[float, str, str]] = []  # (top of the range, words, source)
    if len(peer_vals) >= 3:
        benches.append(
            (
                max(peer_vals),
                f"the peer range of {min(peer_vals):.1f}x to {max(peer_vals):.1f}x ({len(peer_vals)} peers, "
                f"{stat.get('basis') or 'trailing'})",
                str(comps.get("source") or "peer comps (Stage 5)"),
            )
        )
    if len(hist_vals) >= 8:
        benches.append(
            (
                max(hist_vals),
                f"the company's own range of {min(hist_vals):.1f}x to {max(hist_vals):.1f}x "
                f"({len(hist_vals)} observations)",
                str(band.get("source") or "multiple history (Stage 5)"),
            )
        )
    if not benches:
        result.miss(
            fid,
            VALUATION,
            f"{label} ({name})",
            "no peer multiples (at least 3 needed) and no history of the company's own multiple to "
            "compare with",
        )
        return
    if cur is None:
        result.miss(
            fid, VALUATION, f"{label} ({name})", "today's multiple is not computable (no share price)"
        )
        return
    over = [b for b in benches if mult > b[0] + 1e-9]
    if mult > cur + 1e-9 and len(over) == len(benches):
        bench_text = " and ".join(b[1] for b in over)
        result.flags.append(
            Flag(
                id=fid,
                stage=5,
                group=VALUATION,
                label=f"{label} ({name})",
                text=(
                    f"The price target uses {mult:.1f}x {name}, against {cur:.1f}x today: it depends on the "
                    f"multiple expanding beyond {bench_text}."
                ),
                value=mult,
                unit="x",
                benchmark=bench_text,
                source="; ".join(b[2] for b in over),
                where="Stage 5: price target, target multiple",
                high=max(b[0] for b in over),
                direction="above",
                note=str(((valuation.get("inputs") or {}).get("target") or {}).get("justification") or ""),
            )
        )


# ------------------------------------------------------------------------------------ 5. template rules
BARELY_REVENUE = 0.02  # a case whose revenue ends this close to the base case is in effect the base case
BARELY_MARGIN = 0.005


def _case_value(valuation: Mapping[str, Any], case: str) -> float | None:
    v = _f((((valuation.get("price_target") or {}).get("cases") or {}).get(case) or {}).get("target"))
    if v is None:
        v = _f((((valuation.get("results") or {}).get("cases") or {}).get(case) or {}).get("blended"))
    return v


def _case_basis(forecast: Mapping[str, Any], case: str) -> str:
    """The risks a case is built from, for a flag's source line."""
    from erw.engine import shocks

    got = shocks.summary(dict(forecast), case)
    if not got:
        return "spreads around the base case (the case is not built from named risks)"
    return "; ".join(f"{s['label']}: " + ", ".join(e["text"] for e in s["effects"]) for s in got)


def case_checks(
    result: Result,
    forecast: Mapping[str, Any],
    valuation: Mapping[str, Any] | None,
    *,
    rating: str = "",
) -> None:
    """Whether the upside and downside cases are plausible: far enough from the base case to be other
    cases (Stage 4), on the expected side of the share price, and in line with the rating (Stage 5).

    Warnings only. A flag is answered with evidence (a risk's size, a multiple, a justification); nothing
    here moves a case towards the price."""
    st = forecast.get("statements") or {}
    base = (st.get("base") or {}).get("income_statement") or {}
    cols = list((st.get("base") or {}).get("periods") or [])
    for case, name in (("downside", "Downside"), ("upside", "Upside")):
        inc = (st.get(case) or {}).get("income_statement") or {}
        rev_b, rev_c = list(base.get("revenue") or []), list(inc.get("revenue") or [])
        if len(rev_b) < 2 or len(rev_c) != len(rev_b) or not _f(rev_b[-1]) or not _f(rev_c[-1]):
            continue
        where = f"Stage 4: the risks behind the {case}, or its driver rows"
        gap, last = float(rev_c[-1]) / float(rev_b[-1]) - 1, str(cols[-1]) if cols else ""
        if abs(gap) < BARELY_REVENUE:
            result.flags.append(
                Flag(
                    id=f"{CASES}.{case}_revenue",
                    stage=4,
                    group=CASES,
                    label=f"{name} revenue difference from the base case",
                    text=f"{name} revenue ends {gap:+.1%} from the base case in {last}: that is barely "
                    "another case.",
                    value=gap,
                    period=last,
                    benchmark=f"the {BARELY_REVENUE:.0%} under which two cases are in effect one",
                    source=_case_basis(forecast, case),
                    where=where,
                )
            )
        key = "operating_income" if any(_f(v) for v in base.get("operating_income") or []) else "net_income"
        inc_b, inc_c = list(base.get(key) or []), list(inc.get(key) or [])
        pairs = [
            abs(float(c) / float(rc) - float(b) / float(rb))
            for b, c, rb, rc in zip(inc_b[1:], inc_c[1:], rev_b[1:], rev_c[1:], strict=False)
            if None not in (_f(b), _f(c)) and _f(rb) and _f(rc)
        ]
        if pairs and max(pairs) < BARELY_MARGIN:
            what = "operating margin" if key == "operating_income" else "net margin"
            result.flags.append(
                Flag(
                    id=f"{CASES}.{case}_margin",
                    stage=4,
                    group=CASES,
                    label=f"{name} {what} difference from the base case",
                    text=f"The {case} {what} is never more than {max(pairs) * 100:.1f} points from the base "
                    "case.",
                    value=max(pairs),
                    benchmark=f"the {BARELY_MARGIN * 100:.1f} points under which a margin has not moved",
                    source=_case_basis(forecast, case),
                    where=where,
                )
            )
    if not valuation:
        return
    price = _f((valuation.get("price_target") or {}).get("price")) or _val(
        (valuation.get("inputs") or {}).get("share_price")
    )
    down, up = _case_value(valuation, "downside"), _case_value(valuation, "upside")
    where = "Stage 5: case multiples and target method; Stage 4: the risks behind the case"
    if not price:
        if down is not None or up is not None:
            result.miss(f"{CASES}.price", CASES, "Case values against the share price", "no share price")
        return
    if down is not None and down > price:
        result.flags.append(
            Flag(
                id=f"{CASES}.downside_above_price",
                stage=5,
                group=CASES,
                label="Downside value per share",
                text=f"The downside case is worth ${down:,.2f}, {down / price - 1:+.0%} against today's "
                f"price of ${price:,.2f}: it says the shares rise even when things go wrong. Either the base "
                "case is well above what the market expects, or the risks are too small.",
                value=down,
                unit="usd",
                benchmark=f"the share price of ${price:,.2f}",
                source=_case_basis(forecast, "downside"),
                where=where,
                high=price,
                direction="above",
            )
        )
    if up is not None and up < price:
        result.flags.append(
            Flag(
                id=f"{CASES}.upside_below_price",
                stage=5,
                group=CASES,
                label="Upside value per share",
                text=f"The upside case is worth ${up:,.2f}, {up / price - 1:+.0%} against today's price of "
                f"${price:,.2f}: even when things go right the shares fall. Check the method and the base "
                "case before the upside.",
                value=up,
                unit="usd",
                benchmark=f"the share price of ${price:,.2f}",
                source=_case_basis(forecast, "upside"),
                where=where,
                low=price,
                direction="below",
            )
        )
    mine = RATING_WORDS.get(rating.strip().lower())
    if not mine or down is None or up is None:
        return
    gain, loss = up / price - 1, down / price - 1
    skew = gain + loss  # what the two outer cases offer, taken together
    buy, sell = RATING_WORDS.get("buy"), RATING_WORDS.get("sell")
    if (mine == buy and skew < 0) or (mine == sell and skew > 0):
        side = "more to lose than to gain" if mine == buy else "more to gain than to lose"
        result.flags.append(
            Flag(
                id=f"{CASES}.rating",
                stage=5,
                group=CASES,
                label="Upside and downside taken together",
                text=f"The rating is '{rating}', but the cases offer {side}: {gain:+.0%} in the upside and "
                f"{loss:+.0%} in the downside.",
                value=skew,
                benchmark=f"a rating of '{rating}'",
                source=f"case values and the share price of ${price:,.2f} (Stage 5)",
                where="Stage 6: rating; or the cases at Stage 4 and Stage 5",
            )
        )


def template_checks(
    result: Result, forecast: Mapping[str, Any], rules: Iterable[Mapping[str, Any]] | None, module: str = ""
) -> None:
    """The industry module's own rules (erw.ingest.industry_library ``reasonableness``)."""
    st = _base_statement(forecast)
    if not st:
        return
    periods = [str(p) for p in st.get("periods") or []]
    rates = (forecast.get("schedules") or {}).get("base_rates") or {}
    lib = f"industry library{': ' + module if module else ''}"
    for rule in rules or []:
        rid, label = str(rule.get("id") or ""), str(rule.get("label") or rule.get("id") or "")
        unit = str(rule.get("unit") or "pct")
        fid = f"{TEMPLATE}.{rid}"
        line = _line(st, str(rule.get("line") or ""))
        vals = {p: v for p, x in zip(periods, line, strict=False) if (v := _f(x)) is not None}
        fc = {p: v for p, v in vals.items() if p in periods[1:]}
        if not fc:
            result.miss(
                fid,
                TEMPLATE,
                label,
                f"the forecast holds no {_lc(label)} (not reported at Stage 3, or not entered)",
                lib,
            )
            continue
        kind = str(rule.get("rule") or "")
        why = str(rule.get("why") or "")
        source = str(rule.get("source") or lib)
        flag: Flag | None = None
        if kind in ("floor", "ceiling"):
            limit = _f(rule.get("threshold"))
            if limit is None:
                continue
            bad = {p: v for p, v in fc.items() if (v < limit if kind == "floor" else v > limit)}
            if bad:
                p, v = (min if kind == "floor" else max)(bad.items(), key=lambda kv: kv[1])
                side = "below" if kind == "floor" else "above"
                bench_text = f"{fmt(limit, unit)} ({source})"
                flag = Flag(
                    id=fid,
                    stage=4,
                    group=TEMPLATE,
                    label=label,
                    text=f"{label} of {fmt(v, unit)} in {p} is {side} {bench_text}.",
                    value=v,
                    unit=unit,
                    period=p,
                    benchmark=bench_text,
                    source=source,
                    low=limit if kind == "floor" else None,
                    high=limit if kind == "ceiling" else None,
                    direction=side,
                )
                result.flags.append(flag)
        elif kind in ("history_range", "history_peak"):
            by_year = (rates.get(str(rule.get("history") or "")) or {}).get("by_year")
            bench = own_history(rid, by_year, label)
            if not bench.ok:
                result.miss(fid, TEMPLATE, label, bench.unavailable or "", bench.source)
                continue
            if kind == "history_peak":
                bench = BenchmarkRange(
                    **{**bench.to_dict(), "low": -math.inf, "basis": f"best of {bench.n} reported years"}
                )
            flag = _range_flag(
                result,
                flag_id=fid,
                stage=4,
                group=TEMPLATE,
                label=label,
                unit=unit,
                values=fc,
                bench=bench,
                slack=SLACK["margin"],
                against="the company's own peak" if kind == "history_peak" else "the company's own range",
                where="",
            )
            if flag and kind == "history_peak":
                flag.low = None
                flag.benchmark = (
                    f"the company's own peak of {fmt(bench.high, unit)} ({bench.basis}, {bench.period})"
                )
                flag.text = f"{label} of {flag.shown} in {flag.period} is above {flag.benchmark}."
        elif kind == "gains_leverage":
            first_p, last_p = next(iter(fc)), next(reversed(fc))
            start = vals.get(periods[0], fc[first_p])
            growth = measures(forecast).get("revenue_growth") or {}
            slowing = growth.get(last_p, 0.0) < growth.get(first_p, 0.0)
            if len(fc) >= 2 and fc[last_p] >= start - 1e-9 and min(fc.values()) >= start - 1e-9 and slowing:
                bench_text = f"{fmt(start, unit)} in the last reported year ({periods[0]})"
                flag = Flag(
                    id=fid,
                    stage=4,
                    group=TEMPLATE,
                    label=label,
                    text=(
                        f"{label} never falls below {bench_text} over the forecast "
                        f"({fmt(fc[last_p], unit)} in {last_p}) while revenue growth slows from "
                        f"{fmt(growth.get(first_p))} to {fmt(growth.get(last_p))}: no operating leverage."
                    ),
                    value=fc[last_p],
                    unit=unit,
                    period=last_p,
                    benchmark=bench_text,
                    source=source,
                    high=start,
                    direction="above",
                )
                result.flags.append(flag)
        if flag is not None:
            if why:
                flag.text += f" Why it matters: {why}."
            flag.where = flag.where or "Stage 4: the drivers behind it (assumptions table)"
            flag.source = flag.source or source


# ------------------------------------------------------------------------------------ notes + entry
def notes_of(payload: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    raw = (payload or {}).get(NOTES_KEY) or {}
    out: dict[str, dict[str, Any]] = {}
    for k, v in raw.items() if isinstance(raw, Mapping) else []:
        if isinstance(v, Mapping):
            out[str(k)] = dict(v)
        elif isinstance(v, str):
            out[str(k)] = {"note": v}
    return out


def with_note(
    payload: Mapping[str, Any], flag_id: str, note: str, *, flag: Flag | None = None, at: str = ""
) -> dict[str, Any]:
    """Copy of a stage payload with the analyst's justification for one flag written (or, for an empty
    note, removed)."""
    out = dict(payload)
    notes = {k: dict(v) for k, v in notes_of(payload).items()}
    if note.strip():
        notes[flag_id] = {
            "note": note.strip(),
            "at": at,
            "value": flag.value if flag else None,
            "shown": flag.shown if flag else "",
            "label": flag.label if flag else "",
            "period": flag.period if flag else "",
            "benchmark": flag.benchmark if flag else "",
        }
    else:
        notes.pop(flag_id, None)
    out[NOTES_KEY] = notes
    return out


def track_checks(
    result: Result,
    forecast: Mapping[str, Any],
    module: str = "",
    record: Mapping[str, Any] | None = None,
    why: str = "",
) -> None:
    """Whether the cases are as wide as the method's own record says they should be.

    A case is a scenario with a stated probability (a quarter each, by default), so about half of outcomes
    should fall between downside and upside. When the cases span less, either side of base, than forecasts
    built this way have typically missed by, more than half would fall outside: a lasting risk is probably
    missing, or this company is steadier than the sample and the analyst says why. One flag per measure, at
    the year where the cases fall shortest. The record is an internal yardstick: the flag and its note stay
    out of the report. No record, or too few forecasts behind a figure: nothing is flagged and it says so."""
    from erw.engine import track_record as tr

    if record is None:
        result.miss(f"{TRACK}.record", TRACK, "Cases against the method's track record", why or "no record")
        return
    result.track = tr.compare(forecast, record, module)
    for row in result.track["rows"]:
        if row["metric"] not in tr.FLAGGED:
            continue
        short = [
            y
            for y in row["years"]
            if y["median"] is not None and y["half"] is not None and 0 <= y["half"] < y["median"]
        ]
        if not short:
            continue
        y = min(short, key=lambda y: y["half"] / y["median"])
        unit = row["unit"]
        where = "this industry" if y["from"] == module and module else "all industries together"
        result.flags.append(
            Flag(
                id=f"{TRACK}.{row['metric']}",
                stage=4,
                group=TRACK,
                label=f"{row['label']} cases against the track record",
                text=f"{y['period']} {row['label'].lower()}: the cases span "
                f"{tr.fmt(y['half'], unit)} either side of base (downside {tr.fmt(y['down'], unit, True)}, "
                f"upside {tr.fmt(y['up'], unit, True)}). Forecasts built this way have typically missed by "
                f"{tr.fmt(y['median'], unit)} {y['horizon']} year{'' if y['horizon'] == 1 else 's'} ahead, "
                "so more than half of outcomes would fall outside them. Either a lasting risk is missing "
                "from the cases, or note why this company is steadier than the sample.",
                value=y["half"],
                unit="pp" if unit == "pts" else "pct",
                period=y["period"],
                benchmark=f"a typical miss of {tr.fmt(y['median'], unit)} ({y['n']} forecasts, {where})",
                source=result.track["sample"] + " An internal check: it is not used in the report.",
                where="Stage 4: the risks behind the cases (Risks behind the cases), or their driver rows",
            )
        )


def review(
    forecast: Mapping[str, Any] | None,
    valuation: Mapping[str, Any] | None = None,
    *,
    benchmarks: Mapping[str, BenchmarkRange] | None = None,
    street_rows: list[dict[str, Any]] | None = None,
    peers: Iterable[Mapping[str, Any]] | None = None,
    rules: Iterable[Mapping[str, Any]] | None = None,
    module: str = "",
    history: Mapping[str, Mapping[str, Any]] | None = None,
    rating: str = "",
    expected_rating: str = "",
    rating_rule: str = "",
    track: Mapping[str, Any] | None | bool = True,
    track_group: str = "",
) -> Result:
    """Every reasonableness check on one forecast (and its valuation, when there is one).

    ``track``: the method's back-test record (True = the one shipped with the code, False = none);
    ``track_group``: the industry module's id, for the record's own figures on that industry.

    ``benchmarks``: industry range per measure (None = none loaded, which is reported). ``street_rows``:
    Street estimate rows (None = not loaded). ``peers``: the peers' latest-year figures (comps rows).
    ``rules``: the industry module's own rules. ``history``: extra reported series per measure
    ({measure: {FY: value}}) for measures ``schedules.base_rates`` does not hold (net margin)."""
    result = Result()
    forecast = forecast or {}
    if not _base_statement(forecast):
        result.miss("forecast", HISTORY, "Forecast", "Stage 4 has no base-case statements yet")
        return result
    history_checks(result, forecast, history)
    jump_checks(result, forecast)
    deal_checks(result, forecast)
    one_off_checks(result, forecast)
    rest_of_year_checks(result, forecast)
    industry_checks(result, forecast, benchmarks)
    street_checks(result, forecast, valuation, street_rows)
    guidance_checks(result, forecast)
    template_checks(result, forecast, rules, module)
    valuation_checks(
        result,
        forecast,
        valuation,
        peers=peers,
        rating=rating,
        expected_rating=expected_rating,
        rating_rule=rating_rule,
    )
    case_checks(result, forecast, valuation, rating=rating)
    if track is not False:
        from erw.engine import track_record

        rec, why = track_record.shipped() if track is True else (track, "")
        track_checks(result, forecast, track_group, rec, why)
    stored = {4: notes_of(forecast), 5: notes_of(valuation)}
    for f in result.flags:
        n = stored.get(f.stage, {}).get(f.id)
        if n and str(n.get("note") or "").strip():
            f.note = str(n["note"]).strip()
            f.note_at = str(n.get("at") or "")
            f.note_value = _f(n.get("value"))
    order = list(GROUPS)
    result.flags.sort(key=lambda f: (f.stage, order.index(f.group), f.id))
    return result


def support_sentence(flag: Flag) -> str:
    """A justified flag as assumption support for the report: what we assume, the benchmark, and why."""
    note = flag.note.strip().rstrip(".")
    if not note or flag.group == TRACK:  # the track record is an internal check, not research
        return ""
    period = f" in {flag.period}" if flag.period else ""
    side = f"{flag.direction} " if flag.direction else "against "
    return (
        f"We assume {_lc(flag.label)} of {flag.shown}{period}, {side}{flag.benchmark}, because {_lc(note)}."
    )


def _lc(text: str) -> str:
    """First letter in lower case, unless the word is an acronym (EPS, WACC, CET1)."""
    return text if len(text) < 2 or text[1].isupper() or text[1].isdigit() else text[0].lower() + text[1:]


__all__ = [
    "GROUPS",
    "GUIDANCE",
    "NOTES_KEY",
    "TRACK",
    "Flag",
    "Result",
    "Row",
    "fmt",
    "measures",
    "notes_of",
    "own_history",
    "review",
    "support_sentence",
    "trend",
    "with_note",
]
