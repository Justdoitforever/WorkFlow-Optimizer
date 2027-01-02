"""Trace a number: the chain from a figure back to where it came from.

A chain runs, as far as the approved stages record it::

    source filing (form, accession, filing date, XBRL tag, link)
      -> the Stage 3 line that holds the reported value
      -> the Stage 4 line, its formula and the drivers behind it (each with its method and rationale)
      -> the Stage 5 value, its formula and inputs (each with its own source)
      -> the proposal the analyst accepted for each of those, and when

Nothing here is inferred. A chain that stops short says where and why in ``Chain.gap`` (the figure is then
on the "no traceable source" list); a value with no proposal record says so instead of naming a decision.

For other code: :func:`history`, :func:`forecast`, :func:`valuation` (one figure of a stage page),
:func:`report` (every number in the Stage 6 report's text and table exhibits, with the untraced ones),
:func:`decisions_for_run` (the accepted proposals a chain ends in) and :func:`source_rows` (the rows of the
Excel model's "Sources" sheet).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from erw.domain.models import StageId
from erw.engine.history import HistoryTable, fy_label, history_table
from erw.engine.statements import source_url
from erw.services import report_numbers as rn

DOCUMENT, HISTORY, FORECAST, DRIVER, VALUATION, INPUT, DECISION, NOTE = (
    "document",
    "history",
    "forecast",
    "driver",
    "valuation",
    "input",
    "decision",
    "note",
)
KIND_LABEL = {
    DOCUMENT: "Source document",
    HISTORY: "Stage 3 line",
    FORECAST: "Stage 4 line",
    DRIVER: "Stage 4 driver",
    VALUATION: "Stage 5 value",
    INPUT: "Stage 5 input",
    DECISION: "Analyst decision",
    NOTE: "Note",
}

# A forecast line of the linked three-statement model: how it is computed, and the drivers behind it
# (driver keys of ``assumptions``; the ones a run does not hold are simply not listed).
FORMULAS: dict[str, tuple[str, tuple[str, ...]]] = {
    "revenue": (
        "prior-year revenue x (1 + revenue growth); with a revenue build, the sum of its segment lines",
        ("revenue_growth",),
    ),
    "gross_profit": ("revenue x gross margin", ("gross_margin",)),
    "cogs": ("revenue - gross profit", ("gross_margin",)),
    "total_opex": (
        "revenue x operating expenses % of revenue",
        ("opex_pct", "rd_pct", "sm_pct", "ga_pct", "sga_pct"),
    ),
    "rd": ("revenue x R&D % of revenue", ("rd_pct",)),
    "sga": ("revenue x SG&A % of revenue", ("sga_pct", "sm_pct", "ga_pct")),
    "operating_income": (
        "gross profit - operating expenses",
        ("gross_margin", "opex_pct", "rd_pct", "sm_pct", "ga_pct", "sga_pct"),
    ),
    "ebitda": ("operating income + depreciation and amortisation", ("dep_rate", "amort_rate")),
    "da": (
        "opening PP&E x depreciation rate + opening intangibles x amortisation rate",
        ("dep_rate", "amort_rate"),
    ),
    "sbc": ("revenue x stock-based compensation % of revenue", ("sbc_pct",)),
    "interest_expense": ("opening debt x interest rate on debt", ("debt_rate",)),
    "pretax_income": (
        "operating income + interest income - interest expense + other income",
        ("debt_rate", "cash_yield", "other_income"),
    ),
    "income_tax": ("pre-tax income x tax rate", ("tax_rate",)),
    "net_income": (
        "(operating income + interest income - interest expense) x (1 - tax rate)",
        ("tax_rate", "debt_rate", "cash_yield"),
    ),
    "diluted_shares": (
        "opening shares x (1 + dilution) - buybacks / buyback price",
        ("dilution_pct", "buyback_pct", "buyback_price"),
    ),
    "eps_diluted": (
        "net income / diluted shares",
        ("tax_rate", "dilution_pct", "buyback_pct", "buyback_price"),
    ),
    "capex": ("revenue x capex % of revenue", ("capex_pct",)),
    "cfo": (
        "net income + depreciation and amortisation + stock-based compensation - increase in working capital",
        ("dso", "dio", "dpo", "other_ca_pct", "other_cl_pct", "dep_rate", "sbc_pct"),
    ),
    "fcf": ("cash from operations - capex (unlevered: after-tax operating profit basis)", ("capex_pct",)),
    "buybacks": ("net income x buyback % of net income", ("buyback_pct", "buyback_price")),
    "dividends": ("net income x payout ratio", ("dividend_pct",)),
    "dps": ("dividends / diluted shares", ("dividend_pct",)),
}
# a reported figure the report derives from other Stage 3 lines
HISTORY_DERIVED: dict[str, tuple[str, tuple[str, ...]]] = {
    "fcf": ("cash from operations - capital expenditure", ("cfo", "capex")),
    "net_debt": ("debt - cash - marketable securities", ("debt", "cash", "securities")),
}
# a Stage 5 value: how it is computed and the inputs (keys of ``inputs``) behind it
VALUATION_FORMULAS: dict[str, tuple[str, tuple[str, ...]]] = {
    "share_price": ("", ("share_price",)),
    "risk_free": ("", ("risk_free",)),
    "erp": ("", ("erp",)),
    "beta": ("", ("beta",)),
    "tax_rate": ("", ("tax_rate",)),
    "terminal_growth": ("", ("terminal_growth",)),
    "cost_of_equity": (
        "risk-free rate + beta x equity risk premium + size premium",
        ("risk_free", "beta", "erp", "size_premium"),
    ),
    "wacc": (
        "cost of equity x equity weight + cost of debt x (1 - tax rate) x debt weight",
        ("risk_free", "beta", "erp", "size_premium", "cost_of_debt", "tax_rate", "target_debt_weight"),
    ),
    "multiple": ("", ("target",)),
    "pe": ("", ("target",)),
    "price_target": (
        "target multiple x the forward metric of the Stage 4 forecast",
        ("target", "share_price"),
    ),
    "upside": ("price target / share price - 1", ("target", "share_price")),
    "diluted_shares": ("", ("bridge",)),
    "net_debt": ("debt + leases + minorities - cash - investments", ("bridge",)),
    "market_cap": ("share price x diluted shares", ("share_price", "bridge")),
    "enterprise_value": ("market cap + net debt", ("share_price", "bridge")),
    "value_per_share": (
        "the valuation methods' values per share, weighted by method and by case probability",
        ("method_weights", "terminal_growth", "exit_multiple", "risk_free", "beta", "erp"),
    ),
    "tv_share": ("terminal value / enterprise value in the DCF", ("terminal_growth", "exit_multiple")),
}
INPUT_LABEL = {
    "share_price": "Share price",
    "risk_free": "Risk-free rate",
    "erp": "Equity risk premium",
    "beta": "Beta",
    "size_premium": "Size premium",
    "cost_of_debt": "Cost of debt",
    "tax_rate": "Tax rate",
    "target_debt_weight": "Target debt weight",
    "terminal_growth": "Terminal growth",
    "exit_multiple": "Exit multiple",
    "target": "Target multiple",
    "bridge": "Value bridge (cash, debt, shares)",
    "method_weights": "Method weights",
}
_HIST_ITEM = {v: k for k, v in rn.SAME.items()}  # metric key -> Stage 3 item name


@dataclass
class Step:
    kind: str
    title: str
    detail: str = ""
    url: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass
class Chain:
    label: str  # "Revenue FY2027 (base case)"
    shown: str = ""  # the value as text
    steps: list[Step] = field(default_factory=list)
    gap: str = ""  # why the chain reaches no source ("" = it reaches one)

    @property
    def traced(self) -> bool:
        return bool(self.steps) and not self.gap

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "traced": self.traced}


# ------------------------------------------------------------------------------------ decisions
@dataclass
class Decisions:
    """The proposals of a run's stage versions, and who approved each version and when."""

    proposals: dict[int, list[dict[str, Any]]] = field(default_factory=dict)  # stage -> proposals
    approvals: dict[int, dict[str, Any]] = field(default_factory=dict)  # stage -> {version, by, at}
    loaded: bool = True  # False: the run's records were not given (a draft in hand, a test)

    def find(self, stage: int, head: str, match: Callable[[Any], bool] | None = None) -> Step:
        """The decision behind one value: the accepted proposal for ``head`` (a target path, or its part
        before ``[``) that holds it. When none does, the step says so; it never names a decision."""
        if not self.loaded:
            return Step(DECISION, "Decision record not loaded", "The run's proposals were not read here.")
        for p in self.proposals.get(stage, []):
            path = str(p.get("target_path") or "")
            if path != head and path.split("[")[0] != head.split("[")[0]:
                continue
            if str(p.get("decision") or "") not in ("accepted", "edited"):
                continue
            value = p.get("final_value") if p.get("final_value") is not None else p.get("proposed_value")
            items = value if isinstance(value, list) else [value]
            if match is not None and not any(match(x) for x in items):
                continue
            verb = "Accepted" if p.get("decision") == "accepted" else "Edited and accepted"
            return Step(
                DECISION,
                f"{verb} by the analyst on {_when(p.get('decided_at'))}",
                f"Proposal for {path} by {p.get('agent_id') or 'manual'}"
                + (f": {str(p.get('rationale'))[:200]}" if p.get("rationale") else ""),
            )
        ap = self.approvals.get(stage)
        tail = (
            f" Stage {stage} version {ap.get('version')} was approved by {ap.get('by')} "
            f"on {_when(ap.get('at'))}."
            if ap
            else f" Stage {stage} is not approved."
        )
        return Step(
            DECISION,
            "No accepted proposal holds this value",
            "It was set on the stage page, which keeps no per-value record." + tail,
        )


def _when(v: Any) -> str:
    return str(v)[:16].replace("T", " ") if v else "an unrecorded date"


def decisions_for_run(wf: Any, run_id: str) -> Decisions:
    """The proposals and approvals of the run's Stage 3, 4 and 5 (approved version, else the working one)."""
    out = Decisions()
    for stage in (StageId.HISTORY, StageId.FORECAST, StageId.VALUATION):
        done = wf.approved(run_id, stage)
        v = done or wf.current(run_id, stage)
        if v is None:
            continue
        out.proposals[int(stage)] = [
            {
                "target_path": p.target_path,
                "agent_id": p.agent_id,
                "decision": getattr(p.decision, "value", p.decision),
                "decided_at": p.decided_at.isoformat() if p.decided_at else "",
                "proposed_value": p.proposed_value,
                "final_value": p.final_value,
                "rationale": p.rationale,
            }
            for p in v.proposals
        ]
        if done is not None:
            out.approvals[int(stage)] = {
                "version": done.version,
                "by": done.approved_by or "the analyst",
                "at": done.approved_at.isoformat() if done.approved_at else "",
            }
    return out


NO_RECORDS = Decisions(loaded=False)


# ------------------------------------------------------------------------------------ helpers
def _table(inherited: Mapping[str, Any]) -> HistoryTable:
    hist = inherited.get(StageId.HISTORY.key) or {}
    return history_table([f for f in hist.get("facts") or [] if isinstance(f, dict)])


def _label(refs: rn.Refs | None, metric: str) -> str:
    m = refs.metrics.get(metric) if refs is not None else None
    return m.label if m is not None else metric.replace("_", " ").capitalize()


def show(value: float | None, kind: str = rn.MONEY) -> str:
    if value is None:
        return "n/a"
    if kind == rn.PCT:
        return f"{value:.1%}"
    if kind == rn.PER_SHARE:
        return f"${value:,.2f}"
    if kind == rn.MULTIPLE:
        return f"{value:.1f}x"
    if kind == rn.SHARES:
        return f"{value:,.1f}m shares"
    if kind == rn.MONEY:
        return f"${value:,.0f}m"
    return f"{value:,.4g}"


def _kind(refs: rn.Refs | None, metric: str) -> str:
    m = refs.metrics.get(metric) if refs is not None else None
    return m.kind if m is not None else rn.MONEY


def document_step(source: str) -> Step | None:
    """A Stage 3 fact's source string ("10-K 0000-24-000006 filed 2024-01-17; us-gaap:Revenues; URL") as
    the source-document step. None when the string names no filing, tag or link."""
    text = (source or "").strip()
    if not text:
        return None
    url = source_url(text)
    parts = [p.strip() for p in text.split(";") if p.strip() and not p.strip().startswith("http")]
    tag = next((p for p in parts[1:] if ":" in p and " " not in p), "")
    filing = parts[0] if parts else ""
    if not (url or tag or filing):
        return None
    return Step(DOCUMENT, filing or "Source", f"XBRL tag {tag}" if tag else "", url)


# ------------------------------------------------------------------------------------ Stage 3
def history(
    inherited: Mapping[str, Any],
    metric: str,
    year: int,
    *,
    decisions: Decisions = NO_RECORDS,
    refs: rn.Refs | None = None,
    table: HistoryTable | None = None,
) -> Chain:
    """A reported figure: its Stage 3 line, the filing and XBRL tag it was read from, and the decision."""
    t = table if table is not None else _table(inherited)
    label = f"{_label(refs, metric)} FY{year}"
    chain = Chain(label)
    end = next((e for e in t.fy_ends if fy_label(e) == f"FY{year}"), "")
    if not end:
        chain.gap = f"Stage 3 holds no reported year FY{year}."
        return chain
    item = metric if (metric in t.flows or metric in t.stocks) else _HIST_ITEM.get(metric, metric)
    value = t.flow(item, end)
    if value is None:
        value = t.stock(item, end)
    if value is None and metric in HISTORY_DERIVED:
        formula, parts = HISTORY_DERIVED[metric]
        chain.steps.append(Step(HISTORY, f"{label}: computed as {formula}", "From the Stage 3 lines below."))
        gaps = []
        for part in parts:
            sub = history(inherited, part, year, decisions=decisions, refs=refs, table=t)
            if sub.steps:
                chain.steps += sub.steps
            elif part != "securities":  # an optional part: absent means none is held
                gaps.append(sub.gap)
        chain.gap = " ".join(gaps)
        return chain
    if value is None:
        chain.gap = f"Stage 3 holds no reported {_label(refs, metric).lower()} for FY{year}."
        return chain
    chain.shown = show(value, _kind(refs, metric))
    chain.steps.append(
        Step(HISTORY, f"{label} = {chain.shown}", f"Stage 3 line '{item}', fiscal year ending {end}.")
    )
    source = t.sources.get(f"{item}@{end}", "")
    doc = document_step(source)
    if doc is not None:
        chain.steps.append(doc)
    elif source:
        chain.steps.append(Step(NOTE, "Derived in Stage 3", source))
    else:
        chain.gap = f"Stage 3 holds no source for {_label(refs, metric).lower()} in FY{year}."

    def same(x: Any) -> bool:
        return isinstance(x, dict) and x.get("line_item") == item and str(x.get("period") or "").endswith(end)

    chain.steps.append(decisions.find(int(StageId.HISTORY), "facts[]", same))
    return chain


# ------------------------------------------------------------------------------------ Stage 4
def _statement(inherited: Mapping[str, Any], case: str) -> dict[str, Any]:
    st = ((inherited.get(StageId.FORECAST.key) or {}).get("statements") or {}).get(case)
    return st if isinstance(st, dict) else {}


def _period(st: Mapping[str, Any], year: int) -> str:
    return next((str(p) for p in st.get("periods") or [] if rn._year_of(str(p)) == year), "")  # noqa: SLF001


def _driver_steps(
    inherited: Mapping[str, Any], names: tuple[str, ...], case: str, period: str, decisions: Decisions
) -> list[Step]:
    forecast_payload = inherited.get(StageId.FORECAST.key) or {}
    out: list[Step] = []
    for a in forecast_payload.get("assumptions") or []:
        if not isinstance(a, dict) or a.get("case") != case:
            continue
        driver = str(a.get("driver") or "")
        if driver not in names and not ("seg:" in names and driver.startswith("seg:")):
            continue
        value = (a.get("values") or {}).get(period)
        if value is None:
            continue
        name = driver.replace("_", " ") if not driver.startswith("seg:") else "Revenue build line"
        shown = f"{value:.1%}" if isinstance(value, (int, float)) and abs(value) < 5 else f"{value:,.4g}"
        why = ". ".join(
            x.strip().rstrip(".")
            for x in (
                str(a.get("method") or ""),
                str(a.get("rationale") or ""),
                f"Analyst's justification: {a['outlier_justification']}"
                if a.get("outlier_justification")
                else "",
            )
            if x.strip()
        )
        out.append(Step(DRIVER, f"{name.capitalize()} {period} = {shown}", why))

        def same(x: Any, d: str = driver) -> bool:
            return isinstance(x, dict) and x.get("driver") == d and x.get("case") == case

        out.append(decisions.find(int(StageId.FORECAST), "assumptions[]", same))
    return out


def forecast(
    inherited: Mapping[str, Any],
    metric: str,
    case: str,
    year: int,
    *,
    decisions: Decisions = NO_RECORDS,
    refs: rn.Refs | None = None,
) -> Chain:
    """A forecast figure: its Stage 4 line and formula, the drivers behind it with their rationale and the
    proposals accepted for them, then the reported base year it starts from (and that year's filing)."""
    refs = refs if refs is not None else rn.references(dict(inherited), {})
    case = case or "base"
    label = f"{_label(refs, metric)} FY{year} ({rn.CASE_LABEL.get(case, case)})"
    chain = Chain(label)
    st = _statement(inherited, case)
    period = _period(st, year)
    value = refs.series.get(metric, {}).get(case, {}).get(year)
    if not st or not period or value is None:
        chain.gap = f"Stage 4 holds no {_label(refs, metric).lower()} for FY{year} in the {case} case."
        return chain
    chain.shown = show(value, _kind(refs, metric))
    if period.endswith("A"):  # the model's base year is the reported one
        chain.steps.append(
            Step(FORECAST, f"{label} = {chain.shown}", "The model's base year: the reported figure.")
        )
        sub = history(inherited, metric, year, decisions=decisions, refs=refs)
        chain.steps += sub.steps
        chain.gap = sub.gap
        return chain
    formula, names = FORMULAS.get(metric, ("", ()))
    template = str(st.get("template") or st.get("model") or "linked three-statement model")
    chain.steps.append(
        Step(
            FORECAST,
            f"{label} = {chain.shown}",
            f"Computed as {formula}."
            if formula
            else f"Computed by the Stage 4 model ({template}); its formula is in the Excel model's cell.",
        )
    )
    if metric == "revenue":
        names = (*names, "seg:")
    drivers = _driver_steps(inherited, names, case, period, decisions)
    chain.steps += drivers
    periods = [str(p) for p in st.get("periods") or []]
    base_year = rn._year_of(periods[0]) if periods and periods[0].endswith("A") else None  # noqa: SLF001
    base = history(inherited, metric, base_year, decisions=decisions, refs=refs) if base_year else None
    if base is not None and base.steps:
        chain.steps.append(Step(NOTE, f"Starts from the reported base year FY{base_year}"))
        chain.steps += base.steps
    if not drivers and (base is None or not base.traced):
        chain.gap = (
            "Stage 4 holds the value, but neither a driver for this line nor a reported base-year figure "
            "with a source."
        )
    return chain


# ------------------------------------------------------------------------------------ Stage 5
def valuation(
    inherited: Mapping[str, Any],
    metric: str,
    *,
    decisions: Decisions = NO_RECORDS,
    refs: rn.Refs | None = None,
    case: str = "",
) -> Chain:
    """A valuation figure: the Stage 5 value, its formula, and each input with its own source and the
    proposal accepted for it."""
    refs = refs if refs is not None else rn.references(dict(inherited), {})
    val = inherited.get(StageId.VALUATION.key) or {}
    label = _label(refs, metric)
    chain = Chain(label)
    held = refs.flat.get(metric) or []
    ref = next(
        (r for r in held if r.case == case),
        next((r for r in held if r.case == "weighted"), held[0] if held else None),
    )
    if ref is None:
        chain.gap = f"Stage 5 holds no {label.lower()}."
        return chain
    chain.shown = show(ref.value, _kind(refs, metric))
    if metric == "probability":  # the case weights are a Stage 4 judgement
        chain.label = f"{label} ({rn.CASE_LABEL.get(ref.case, ref.case)})"
        chain.steps.append(Step(FORECAST, f"{chain.label} = {chain.shown}", "Stage 4 case weights."))
        chain.steps.append(decisions.find(int(StageId.FORECAST), "case_weights"))
        return chain
    formula, keys = VALUATION_FORMULAS.get(metric, ("", ()))
    chain.steps.append(
        Step(
            VALUATION,
            f"{label} = {chain.shown}",
            ref.source + (f". Computed as {formula}." if formula else ""),
        )
    )
    inputs = val.get("inputs") or {}
    sourced = False
    for key in keys:
        raw = inputs.get(key)
        if raw is None:
            continue
        name = INPUT_LABEL.get(key, key.replace("_", " ").capitalize())
        if isinstance(raw, dict):
            source = str(raw.get("source") or raw.get("justification") or "")
            v = raw.get("value", raw.get("multiple"))
            shown = f" = {v:,.4g}" if isinstance(v, (int, float)) and not isinstance(v, bool) else ""
            chain.steps.append(
                Step(
                    INPUT,
                    f"{name}{shown}",
                    source or "Stage 5 holds no source for this input.",
                    source_url(source),
                )
            )
            sourced = sourced or bool(source)
        else:
            chain.steps.append(Step(INPUT, f"{name} = {raw}", "Set on the Stage 5 page."))
        chain.steps.append(decisions.find(int(StageId.VALUATION), f"inputs.{key}"))
    if metric == "price_target":
        pt = val.get("price_target") or {}
        if pt.get("basis"):
            chain.steps.append(Step(NOTE, "Price target basis", str(pt["basis"])))
    if not sourced and not formula:
        chain.gap = f"Stage 5 holds no source for {label.lower()}."
    return chain


# ------------------------------------------------------------------------------------ any figure
def locate(refs: rn.Refs, metric: str, value: float | None) -> tuple[str, int] | None:
    """(case, year) of the series value a matched number refers to; history ("") first, then base."""
    if value is None:
        return None
    by_case = refs.series.get(metric) or {}
    for case in ("", "base", "upside", "downside", *by_case):
        for year, v in sorted((by_case.get(case) or {}).items()):
            if abs(v - value) <= 1e-9 * max(1.0, abs(v)):
                return case, year
    return None


def figure(
    inherited: Mapping[str, Any],
    refs: rn.Refs,
    metric: str,
    value: float | None,
    *,
    decisions: Decisions = NO_RECORDS,
) -> Chain:
    """The chain for a value of ``metric`` wherever the approved stages hold it."""
    hit = locate(refs, metric, value)
    if hit is not None:
        case, year = hit
        if case == "":
            return history(inherited, metric, year, decisions=decisions, refs=refs)
        return forecast(inherited, metric, case, year, decisions=decisions, refs=refs)
    held = refs.flat.get(metric) or []
    for r in held:
        if value is None or abs(r.value - value) <= 1e-9 * max(1.0, abs(r.value)):
            return valuation(inherited, metric, decisions=decisions, refs=refs, case=r.case)
    return Chain(_label(refs, metric), gap="The approved stages hold no such value.")


def _at(
    inherited: Mapping[str, Any], refs: rn.Refs, metric: str, case: str, year: int, decisions: Decisions
) -> Chain:
    if case == "" or (year in refs.hist_years and year not in refs.fc_years):
        return history(inherited, metric, year, decisions=decisions, refs=refs)
    return forecast(inherited, metric, case, year, decisions=decisions, refs=refs)


_FY = re.compile(r"FY\s?(\d{4})")
_CASE_OF = {v: k for k, v in rn.CASE_LABEL.items()}


def derived(
    inherited: Mapping[str, Any],
    refs: rn.Refs,
    metric: str,
    label: str,
    *,
    decisions: Decisions = NO_RECORDS,
) -> Chain | None:
    """The chain of a figure the report computes from stage lines: a margin or share of revenue (line /
    revenue) or a growth rate (this year / last year - 1). ``label`` is the number check's own name for
    it ("Operating margin FY2027 (base case)"). None when the label names no such figure or no year."""
    years = [int(y) for y in _FY.findall(label)]
    if not years:
        return None
    year = years[-1]
    case = next((k for words, k in _CASE_OF.items() if f"({words})" in label), "")
    case = case if case in ("base", "upside", "downside") else ("" if year in refs.hist_years else "base")
    if "CAGR" in label and len(years) == 2:
        how = f"(FY{years[1]} / FY{years[0]}) ^ (1 / {years[1] - years[0]}) - 1"
        parts = [(metric, years[0]), (metric, years[1])]
    elif metric in rn.MARGINS or "share of revenue" in label:
        top = rn.MARGINS.get(metric, metric)
        how = f"{_label(refs, top).lower()} / revenue"
        parts = [(top, year), ("revenue", year)]
    elif " growth " in f" {label.lower()} " and not metric.endswith("_growth"):
        how = f"FY{year} / FY{year - 1} - 1"
        parts = [(metric, year), (metric, year - 1)]
    else:
        return None
    chain = Chain(label)
    chain.steps.append(Step(NOTE, f"{label}: computed as {how}", "From the stage lines below."))
    gaps = []
    for part, y in parts:
        sub = _at(inherited, refs, part, case, y, decisions)
        chain.steps += sub.steps
        if sub.gap:
            gaps.append(sub.gap)
    chain.gap = " ".join(gaps)
    return chain


# ------------------------------------------------------------------------------------ Stage 6 report
@dataclass
class Entry:
    where: str  # "Investment summary", "Exhibit 3 (table)"
    text: str  # the number as written
    sentence: str
    status: str  # rn.MATCH | ROUNDING | MISMATCH | UNVERIFIED
    chain: Chain
    cited: list[str] = field(default_factory=list)  # the sentence's own evidence (links, documents)

    @property
    def traced(self) -> bool:
        return self.chain.traced

    def to_dict(self) -> dict[str, Any]:
        return {
            "where": self.where,
            "text": self.text,
            "sentence": self.sentence,
            "status": self.status,
            "traced": self.traced,
            "cited": self.cited,
            "chain": self.chain.to_dict(),
        }


@dataclass
class ReportTrace:
    entries: list[Entry] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # parts of the report that could not be read

    @property
    def traced(self) -> list[Entry]:
        return [e for e in self.entries if e.traced]

    @property
    def untraced(self) -> list[Entry]:
        """The audit list: every figure in the report with no chain to a source."""
        return [e for e in self.entries if not e.traced]


def _cited(view: Mapping[str, Any], sentence: str) -> list[str]:
    """Evidence the report's own claim record gives for a sentence (links and document ids)."""
    key = " ".join(sentence.split())[:80]
    if not key:
        return []
    for c in view.get("claims") or []:
        if isinstance(c, dict) and key in " ".join(str(c.get("text") or "").split()):
            return [str(e) for e in c.get("evidence_ids") or [] if e]
    return []


def _entry(
    where: str,
    f: rn.Finding,
    inherited: Mapping[str, Any],
    view: Mapping[str, Any],
    refs: rn.Refs,
    decisions: Decisions,
) -> Entry:
    cited = _cited(view, f.sentence)
    if f.status in (rn.MATCH, rn.ROUNDING) and f.metric:
        chain = derived(inherited, refs, f.metric, f.label, decisions=decisions) or figure(
            inherited, refs, f.metric, f.expected_value, decisions=decisions
        )
        chain.label = f.label or chain.label
    elif f.status == rn.MISMATCH:
        chain = Chain(
            f.label or f.text,
            gap=f"The approved stages hold {f.expected} for this, not {f.text}: "
            "the number as written has no source.",
        )
    else:
        chain = Chain(f.label or f.text, gap=f.reason or "Not a figure of the approved stages.")
        if cited:  # the sentence cites a document: that is where to look, not a check of the number
            chain.gap = (
                "Not a figure of the approved stages. The sentence cites a source (below), which the number "
                "has not been checked against."
            )
    chain.shown = chain.shown or f.text
    return Entry(where, f.text, f.sentence[:300], f.status, chain, cited)


def report(
    inherited: Mapping[str, Any],
    view: Mapping[str, Any],
    *,
    decisions: Decisions = NO_RECORDS,
    tables: list[tuple[str, list[list[str]]]] | None = None,
) -> ReportTrace:
    """Every number in the report's text, and in the table exhibits given as ``(name, rows)``, with its
    chain. ``untraced`` is the audit list."""
    from erw.services import report_checks

    refs = rn.references(dict(inherited), dict(view))
    out = ReportTrace()
    for _target, where, text, _ in report_checks.texts(dict(view)):
        try:
            found = rn.scan(text, refs)
        except Exception as exc:  # noqa: BLE001 - said, and the rest of the report is still traced
            out.problems.append(f"{where}: the text could not be read ({type(exc).__name__}: {exc}).")
            continue
        out.entries += [_entry(where, f, inherited, view, refs, decisions) for f in found]
    for name, rows in tables or []:
        if len(rows) < 2:
            continue
        width = len(rows[0])
        lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
        lines += ["| " + " | ".join((r + [""] * width)[:width]) + " |" for r in rows[1:]]
        try:
            found = rn.scan("\n".join(lines), refs)
        except Exception as exc:  # noqa: BLE001
            out.problems.append(f"{name}: the table could not be read ({type(exc).__name__}: {exc}).")
            continue
        out.entries += [_entry(name, f, inherited, view, refs, decisions) for f in found]
    return out


# ------------------------------------------------------------------------------------ Excel "Sources"
SOURCE_HEAD = [
    "Sheet",
    "Line",
    "Period",
    "Value",
    "Where it comes from",
    "Detail",
    "Link",
    "Analyst decision",
]
KEY_FORECAST = ("revenue", "gross_profit", "operating_income", "net_income", "eps_diluted", "capex", "cfo")


def _row(sheet: str, line: str, period: str, chain: Chain) -> list[str]:
    main = [s for s in chain.steps if s.kind not in (DECISION, NOTE)]
    first = main[0] if main else None
    origin = first if first and first.kind in (FORECAST, VALUATION) else None
    origin = origin or next((s for s in main if s.kind == DOCUMENT), None) or first
    detail = "; ".join(
        f"{s.title}: {s.detail}" if s.detail else s.title
        for s in main
        if s is not origin and s.kind != HISTORY
    )
    decision = next((s for s in chain.steps if s.kind == DECISION), None)
    return [
        sheet,
        line,
        period,
        chain.shown,
        (origin.detail if origin.kind in (FORECAST, VALUATION) else _titled(origin))
        if origin and not chain.gap
        else "",
        chain.gap or detail[:500],
        next((s.url for s in chain.steps if s.url), ""),
        decision.title if decision else "",
    ]


def _titled(step: Step) -> str:
    return step.title + (f" ({step.detail})" if step.detail else "")


def source_rows(inherited: Mapping[str, Any], decisions: Decisions = NO_RECORDS) -> list[list[str]]:
    """Rows of the Excel model's "Sources" sheet (header first): every reported figure of the history
    with its filing, tag and link; the key forecast lines with their formula and drivers; the valuation
    inputs with their sources. A figure with no source says so in the "Detail" column."""
    refs = rn.references(dict(inherited), {})
    t = _table(inherited)
    rows = [list(SOURCE_HEAD)]
    for table in (t.flows, t.stocks):
        for item in table:
            if item.startswith("co."):
                continue  # company sub-lines: their parent standard line is listed
            for end in t.fy_ends:
                if table[item].get(end) is None:
                    continue
                year = int(fy_label(end)[2:])
                chain = history(inherited, item, year, decisions=decisions, refs=refs, table=t)
                rows.append(_row("History", _label(refs, rn.SAME.get(item, item)), fy_label(end), chain))
    st = _statement(inherited, "base")
    for metric in KEY_FORECAST:
        for p in [str(p) for p in st.get("periods") or [] if not str(p).endswith("A")]:
            fy = rn._year_of(p)  # noqa: SLF001
            if fy is None or refs.series.get(metric, {}).get("base", {}).get(fy) is None:
                continue
            chain = forecast(inherited, metric, "base", fy, decisions=decisions, refs=refs)
            rows.append(_row("Forecast (base)", _label(refs, metric), p, chain))
    for metric in VALUATION_FORMULAS:
        if refs.flat.get(metric):
            chain = valuation(inherited, metric, decisions=decisions, refs=refs)
            rows.append(_row("Valuation", _label(refs, metric), "", chain))
    return rows


__all__ = [
    "Chain",
    "Decisions",
    "Entry",
    "ReportTrace",
    "Step",
    "decisions_for_run",
    "document_step",
    "figure",
    "forecast",
    "history",
    "locate",
    "report",
    "source_rows",
    "valuation",
]
