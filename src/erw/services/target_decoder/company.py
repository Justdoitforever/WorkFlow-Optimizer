"""The company side of a target decode: history, balance sheet, cost of capital and share price.

With a research run, the run's approved work is used: the Stage 3 history, the Stage 4 base year, and the
Stage 5 inputs (discount rate, equity bridge, share price). Without one, the same things come from SEC
EDGAR company facts and from the Stage 5 agent's own rate logic (:func:`erw.agents.stage5_valuation.
wacc_proposals`: Treasury yield, Damodaran's equity risk premium and industry betas, a regression beta, the
filed cost of debt), so the cost of capital is built one way only.

A source that cannot be read leaves its figure empty and adds a line to ``problems``; nothing is filled
with a default. The Stage 5 engine's placeholder rates ("Default: ...") count as not read.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from erw.engine import valuation as val

# (CIK, SEC company facts, SEC submissions) for a ticker; raises or returns None when SEC cannot be read
FactsLoader = Callable[[str], "tuple[str, dict[str, Any], dict[str, Any]] | None"]
AMORTIZATION_TAGS = ("AmortizationOfIntangibleAssets", "AmortizationOfAcquiredIntangibleAssets")
TAXES_PAID_TAGS = ("IncomeTaxesPaidNet", "IncomeTaxesPaid")
RATE_KEYS = ("risk_free", "erp", "beta")


@dataclass
class Fetchers:
    """Every outside source, replaceable in tests."""

    facts: FactsLoader | None = None
    rate: Any = None  # erw.agents.stage5_valuation.RateFetcher
    market: Any = None  # a stand-in for erw.ingest.market_data
    session_factory: Any = None
    today: date | None = None


@dataclass
class YearRow:
    fy_end: str
    label: str
    revenue: float | None = None
    operating_income: float | None = None
    amortization: float | None = None  # of acquired intangibles, when filed separately
    da: float | None = None
    capex: float | None = None
    nwc: float | None = None
    income_tax: float | None = None
    pretax_income: float | None = None
    taxes_paid: float | None = None
    growth: float | None = None

    @property
    def adjusted_operating_income(self) -> float | None:
        if self.operating_income is None:
            return None
        return self.operating_income + (self.amortization or 0.0)

    @property
    def margin(self) -> float | None:
        """Operating margin before amortisation of acquired intangibles (a non-cash charge)."""
        ebit = self.adjusted_operating_income
        return ebit / self.revenue if ebit is not None and self.revenue else None

    @property
    def gaap_margin(self) -> float | None:
        if self.operating_income is None or not self.revenue:
            return None
        return self.operating_income / self.revenue


@dataclass
class CompanyData:
    ticker: str
    name: str = ""
    cik: str = ""
    sic: str = ""
    sic_description: str = ""
    profile: str = "general"
    enterprise_ok: bool = True
    enterprise_reason: str = ""
    run_id: str = ""
    years: list[YearRow] = field(default_factory=list)
    fye_month: int | None = None
    base: dict[str, Any] = field(default_factory=dict)
    inputs: dict[str, Any] = field(default_factory=dict)  # merged Stage 5 inputs
    rates: dict[str, float] = field(default_factory=dict)  # erw.engine.valuation.wacc_rates
    rates_ok: bool = False
    rate_sources: dict[str, str] = field(default_factory=dict)
    bridge: dict[str, float] = field(default_factory=dict)
    bridge_source: str = ""
    shares: float | None = None
    price: float | None = None
    price_date: str = ""
    price_source: str = ""
    history_source: str = ""
    forecast: dict[str, Any] = field(default_factory=dict)  # the run's Stage 4 payload (model comparison)
    valuation: dict[str, Any] = field(default_factory=dict)  # the run's Stage 5 payload
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def last(self) -> YearRow | None:
        return self.years[-1] if self.years else None

    @property
    def net_cash(self) -> float | None:
        if not self.bridge:
            return None
        b = self.bridge
        return b["cash"] + b["investments"] - b["debt"] - b["leases"] - b["minorities"] + b["other"]


# ------------------------------------------------------------------------------------------ SEC
def sec_facts(ticker: str) -> tuple[str, dict[str, Any], dict[str, Any]] | None:
    from erw.ingest.sec import default_client

    client = default_client()
    m = client.resolve(ticker)
    if m is None or (m.ticker and m.ticker.upper() != ticker.upper()):
        return None
    return m.cik, client.companyfacts(m.cik), client.submissions(m.cik)


def _annual(cf: dict[str, Any], tags: tuple[str, ...]) -> dict[str, float]:
    """{fiscal year end: $ millions} for the first of ``tags`` the company files, annual periods only."""
    gaap = (cf.get("facts") or {}).get("us-gaap") or {}
    for tag in tags:
        out: dict[str, tuple[str, float]] = {}
        for r in ((gaap.get(tag) or {}).get("units") or {}).get("USD") or []:
            start, end, v = r.get("start"), r.get("end"), r.get("val")
            if (
                not start
                or not end
                or not isinstance(v, (int, float))
                or r.get("form") not in ("10-K", "10-K/A")
            ):
                continue
            days = (date.fromisoformat(end) - date.fromisoformat(start)).days
            if not 340 <= days <= 380:
                continue
            filed = str(r.get("filed") or "")
            if end not in out or filed >= out[end][0]:
                out[end] = (filed, float(v) / 1e6)
        if out:
            return {k: v for k, (_f, v) in out.items()}
    return {}


def _history_rows(cf: dict[str, Any]) -> list[dict[str, Any]]:
    from erw.agents.stage3_history import _fact_row
    from erw.ingest.xbrl import extract

    return [dict(_fact_row(f)) for f in extract(cf, years=8, quarters=0)]


def _years(facts: list[dict[str, Any]], cf: dict[str, Any] | None) -> tuple[list[YearRow], dict[str, Any]]:
    from erw.engine.history import _nwc, base_year, fy_label, history_table

    t = history_table([f for f in facts if isinstance(f, dict)])
    amort = _annual(cf, AMORTIZATION_TAGS) if cf else {}
    paid = _annual(cf, TAXES_PAID_TAGS) if cf else {}
    rows: list[YearRow] = []
    for end in t.fy_ends:
        rows.append(
            YearRow(
                fy_end=end,
                label=fy_label(end),
                revenue=t.flow("revenue", end),
                operating_income=t.flow("operating_income", end),
                amortization=amort.get(end),
                da=t.flow("da", end),
                capex=t.flow("capex", end),
                nwc=_nwc(t, end),
                income_tax=t.flow("income_tax", end),
                pretax_income=t.flow("pretax_income", end),
                taxes_paid=paid.get(end),
            )
        )
    for prev, cur in zip(rows, rows[1:], strict=False):
        if prev.revenue and cur.revenue is not None and prev.revenue > 0:
            cur.growth = cur.revenue / prev.revenue - 1
    return rows, (base_year(t) or {})


# ------------------------------------------------------------------------------------------ rates
def _context(ticker: str, cik: str, sic: str, sic_description: str, base: dict[str, Any], today: date) -> Any:
    from erw.agents.base import AgentContext
    from erw.domain.models import StageId, StageInput

    inherited = {
        StageId.BRIEF.key: {"company": {"ticker": ticker, "cik": cik}, "as_of_date": today.isoformat()},
        StageId.BUSINESS.key: {"industry_sic": f"{sic} {sic_description}".strip()},
        StageId.FORECAST.key: {"schedules": {"base": base}},
    }
    return AgentContext(run_id="", stage=StageId.VALUATION, input=StageInput(inherited=inherited))


def _proposed_inputs(
    co: CompanyData, cf: dict[str, Any] | None, fetch: Fetchers, today: date
) -> dict[str, Any]:
    """Stage 5 inputs for a company with no run, from the Stage 5 agent's own proposal functions."""
    from erw.agents import stage5_valuation as s5

    ctx = _context(co.ticker, co.cik, co.sic, co.sic_description, co.base, today)
    inputs: dict[str, Any] = {}

    def take(props: list[Any]) -> None:
        for p in props:
            path = str(p.target_path)
            if path.startswith("inputs.") and "." not in path[7:]:
                inputs[path[7:]] = p.proposed_value

    try:
        got = (fetch.rate or s5.ten_year)(today)
    except Exception as exc:  # noqa: BLE001 - any failure of the source is reported, not guessed around
        got = None
        co.problems.append(f"Risk-free rate: the 10-year Treasury yield could not be read ({exc}).")
    if got is None:
        co.problems.append("Risk-free rate: the 10-year Treasury yield could not be read.")
    else:
        rate, day, name, link = got
        inputs["risk_free"] = {
            "value": rate,
            "source": f"{name} on {day}: {link}",
            "claim_type": "reported_fact",
        }
    try:
        take(s5.wacc_proposals(ctx, inputs, fetch.market, None))
    except Exception as exc:  # noqa: BLE001
        co.problems.append(f"Cost of capital sources could not be read ({type(exc).__name__}: {exc}).")
    if cf is not None:
        try:
            take(s5.bridge_proposals(ctx, inputs, lambda _brief: (co.cik, cf)))
        except Exception as exc:  # noqa: BLE001
            co.problems.append(f"Equity bridge: the filings' bridge items could not be read ({exc}).")
    co.notes.extend(n for n in ctx.notes if n.startswith(("Cost of debt", "Target capital")))
    return inputs


def _finish_rates(co: CompanyData) -> None:
    inp = co.inputs
    missing = []
    for k in RATE_KEYS:
        v = inp.get(k)
        src = str(v.get("source", "")) if isinstance(v, dict) else ""
        co.rate_sources[k] = src
        if (
            not src
            or src.startswith(val.DEFAULT_SOURCE_PREFIX)
            or "placeholder" in src
            or "replace with your" in src
        ):
            missing.append({"risk_free": "risk-free rate", "erp": "equity risk premium", "beta": "beta"}[k])
    for k in ("cost_of_debt", "tax_rate", "target_debt_weight"):
        v = inp.get(k)
        co.rate_sources[k] = str(v.get("source", "")) if isinstance(v, dict) else ""
    co.price = val._num(inp.get("share_price"))
    sp = inp.get("share_price")
    if isinstance(sp, dict):
        co.price_date, co.price_source = str(sp.get("date") or ""), str(sp.get("source") or "")
    raw = inp.get("bridge") or {}
    # cash and debt still on the engine's empty defaults: the balance sheet was not read, and a net cash
    # of zero would be a statement about the company
    if val._num(raw.get("cash")) is not None or val._num(raw.get("debt")) is not None:
        co.bridge = val.bridge_items(inp)
    else:
        co.problems.append(
            "Balance sheet: cash and debt could not be read from the filings, so enterprise value cannot "
            "be walked to equity value. Type the net cash."
        )
    co.bridge_source = str(raw.get("source") or "")
    co.shares = val._num((inp.get("bridge") or {}).get("diluted_shares"))
    if missing:
        co.problems.append(
            "Cost of capital: not built, because no source could be read for the "
            + ", ".join(missing)
            + ". Type a cost of capital to run the expectations."
        )
        return
    if not co.price or not co.shares:
        # the debt weight is at market value: without a price the weights cannot be measured
        if val._num(inp.get("target_debt_weight")) is None and not val.no_debt(inp):
            co.problems.append(
                "Cost of capital: not built, because the debt weight is at market value and there is no "
                "share price. Type a share price."
            )
            return
    co.rates = val.wacc_rates(inp)
    co.rates_ok = True


def _enterprise(co: CompanyData) -> None:
    from erw.engine import methods as mt

    facts = mt.Facts(sic=co.sic, sic_description=co.sic_description)
    last = co.last
    if last is not None:
        facts.revenue, facts.operating_income = last.revenue, last.operating_income
    co.profile = mt.profile_of(facts)
    choice = mt.choose(facts).as_dict()
    if not mt.applies(choice, "dcf"):
        why = next(
            (e.get("reason", "") for e in choice.get("excluded") or [] if e.get("method") == "dcf"), ""
        )
        co.enterprise_ok = False
        co.enterprise_reason = (
            f"This is a financial company ({co.profile}; SIC {co.sic} {co.sic_description}). Borrowing is "
            "part of how it earns, so the enterprise cash flow method does not describe it; reading its "
            "price needs the equity cash flow method, which this page does not build yet."
            + (f" Stage 5's rule: {why}" if why else "")
        )


def load(ticker: str, run_id: str = "", fetch: Fetchers | None = None) -> CompanyData:
    """Everything the decode needs about the company. Never raises for a source that fails."""
    fetch = fetch or Fetchers()
    today = fetch.today or date.today()
    co = CompanyData(ticker=ticker.upper(), run_id=run_id)
    parts: dict[str, dict[str, Any]] = {}
    if run_id and fetch.session_factory is not None:
        from erw.services import company_context as cc

        parts = cc.run_payloads(fetch.session_factory, run_id)
        co.name = str((parts.get("run") or {}).get("title") or "")

    cf: dict[str, Any] | None = None
    if co.ticker:
        try:
            got = (fetch.facts or sec_facts)(co.ticker)
        except Exception as exc:  # noqa: BLE001
            got = None
            co.problems.append(f"SEC EDGAR could not be read for {co.ticker} ({type(exc).__name__}: {exc}).")
        if got is None:
            if not any("SEC EDGAR" in p for p in co.problems):
                co.problems.append(f"SEC EDGAR has no company facts under the ticker {co.ticker}.")
        else:
            co.cik, cf, sub = got
            co.name = co.name or str(sub.get("name") or cf.get("entityName") or "")
            co.sic, co.sic_description = str(sub.get("sic") or ""), str(sub.get("sicDescription") or "")
    if not co.sic and parts:
        from erw.engine import methods as mt

        f = mt.facts_from(parts.get("business"), parts.get("forecast"))
        co.sic, co.sic_description = f.sic, f.sic_description

    run_facts = [f for f in (parts.get("history") or {}).get("facts") or [] if isinstance(f, dict)]
    if run_facts:
        co.years, base = _years(run_facts, cf)
        co.history_source = "the run's approved Stage 3 history (SEC filings)"
    elif cf is not None:
        try:
            co.years, base = _years(_history_rows(cf), cf)
            co.history_source = "SEC EDGAR company facts (10-K)"
        except Exception as exc:  # noqa: BLE001
            base = {}
            co.problems.append(f"The filed history could not be read ({type(exc).__name__}: {exc}).")
    else:
        base = {}
    co.years = [y for y in co.years if y.revenue]
    forecast = parts.get("forecast") or {}
    run_base = (forecast.get("schedules") or {}).get("base") or {}
    co.base = dict(run_base or base)
    if co.years:
        co.fye_month = int(co.years[-1].fy_end[5:7])
    co.forecast, co.valuation = forecast, parts.get("valuation") or {}

    run_inputs = (co.valuation.get("inputs") or {}) if co.valuation else {}
    if run_inputs:
        co.inputs = val.merge_inputs(run_inputs, co.base, forecast.get("discount_inputs"))
        co.notes.append("Cost of capital, share price and balance sheet: the run's Stage 5 inputs.")
    else:
        co.inputs = val.merge_inputs(_proposed_inputs(co, cf, fetch, today), co.base, None)
    _finish_rates(co)
    _enterprise(co)
    return co
