"""Stage 5 valuation engine (blueprint 4.4, 4.5): pure functions, no I/O. $ in millions, shares in millions.

``compute(forecast, inputs, previous=None)`` turns an approved Stage 4 forecast plus the analyst's inputs
into a Stage 5 payload:

* WACC build (each input with value, source and claim type), explicit and terminal WACC
* per case: DCF with a perpetuity terminal value and with an exit multiple (mid-year or year-end
  discounting, stub for a part-elapsed first year), optional comparable-company multiples from a manual
  peer table, method weights -> blended value per case, Stage 4 case weights -> probability-weighted value
* equity bridge: EV + cash + investments - debt - leases - minorities + other -> equity / diluted shares
* reverse DCF: the growth scale on the base-case path that makes the perpetuity DCF equal the price
* sensitivities (WACC x terminal growth, exit multiple x WACC, revenue growth x margin), football field,
  value bridge vs the previous valuation of the same company, and checks with pass / fail / override

Forecast formats read: the Stage 4 engine (``statements[case]`` with ``periods``, ``income_statement``,
``cash_flow`` and ``unlevered_fcf`` lists; ``schedules.base``) and the older per-year format
(``statements[case][year] = {revenue, ebit, da, fcf, ...}``). With an engine forecast, growth and margin
changes are re-projected exactly through ``erw.engine.forecast.project``; otherwise they scale the paths
(free cash flow keeps its share of revenue, a margin change flows through after tax).

Output shapes stay compatible with ``erw.services.scorecard``: ``wacc_build.share_price.value``,
``football_field`` rows with ``case``/``blended`` incl. ``probability-weighted``,
``reverse_dcf.implied_growth_path``, and a "Terminal value share of EV ..." check whose detail holds a %.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from datetime import date
from statistics import median
from typing import Any

from erw.engine import forecast as fc
from erw.engine import methods as mt
from erw.engine import saas_valuation as sv
from erw.engine import scenarios as sc
from erw.engine import target as tg
from erw.ingest import share_splits

CASES = ("base", "upside", "downside")
METHODS = ("dcf_perpetuity", "dcf_exit_multiple", "comps")
METHOD_LABELS = {
    "dcf_perpetuity": "DCF, perpetuity growth",
    "dcf_exit_multiple": "DCF, exit multiple",
    "comps": "Comparable companies",
}
MULTIPLES = {
    "ev_ebit": ("EV / EBIT", "ebit"),
    "ev_ebitda": ("EV / EBITDA", "ebitda"),
    "ev_sales": ("EV / Sales", "revenue"),
    "pe": ("P / E", "net_income"),
}
WACC_KEYS = ("risk_free", "erp", "beta", "terminal_beta", "cost_of_debt", "tax_rate")
EQUITY_KEYS = ("risk_free", "erp", "beta", "terminal_beta")  # the cost of equity, with or without a DCF
OPTIONAL_RATE_KEYS = ("size_premium", "target_debt_weight")
# discount-rate and terminal inputs. Stage 5 owns them; older Stage 4 forecasts may still carry them in
# ``discount_inputs``, which ``merge_inputs`` layers under Stage 5's own inputs
DISCOUNT_KEYS = (*WACC_KEYS, *OPTIONAL_RATE_KEYS, "terminal_growth", "exit_multiple", "exit_metric")
TERMINAL_KEYS = ("terminal_growth", "exit_multiple", "exit_metric")
TV_SHARE_LIMIT = 0.75
# Terminal value on thin earnings. A terminal-year EBIT (or EBITDA, or net income) below this share of
# revenue is too thin to put a multiple on or to grow for ever: an early-stage company, a cyclical at a
# trough, a turnaround. The terminal value then rests on normalised earnings (a mid-cycle or mature-peer
# margin, source stated) or an EV/revenue exit multiple, or the method is left out. Never a negative value.
THIN_MARGIN = 0.05
MIN_CYCLE_YEARS = 5  # reported years needed before their average margin is called mid-cycle
MIN_MATURE_PEERS = 3  # mature peers needed before their median margin is used
MATURE_PEER_GROWTH = 0.15  # peers growing slower than this, with an operating profit, are mature
EXIT_GAP_LIMIT = 0.25
DEFAULT_SOURCE_PREFIX = "Default"  # inputs whose source still starts with this have not been sourced

DEFAULT_INPUTS: dict[str, Any] = {
    "share_price": {"value": None, "date": "", "source": ""},
    "risk_free": {
        "value": 0.045,
        "source": "Default: enter the current 10-year Treasury yield",
        "claim_type": "reported_fact",
    },
    "erp": {
        "value": 0.05,
        "source": "Default: enter your equity risk premium and its source",
        "claim_type": "analyst_assumption",
    },
    "beta": {
        "value": 1.2,
        "source": "Default: enter a regression or bottom-up beta",
        "claim_type": "analyst_assumption",
    },
    "terminal_beta": {
        "value": 1.0,
        "source": "Default: beta drifts toward 1 at maturity",
        "claim_type": "analyst_assumption",
    },
    "cost_of_debt": {
        "value": 0.05,
        "source": "Default: enter the pre-tax cost of debt",
        "claim_type": "analyst_assumption",
    },
    "tax_rate": {
        "value": 0.21,
        "source": "Default: US federal statutory rate",
        "claim_type": "analyst_assumption",
    },
    "size_premium": {
        "value": 0.0,
        "source": "Default: none (added to the cost of equity)",
        "claim_type": "analyst_assumption",
    },
    "target_debt_weight": {
        "value": None,
        "source": "Default: market values (debt vs share price x diluted shares)",
        "claim_type": "analyst_assumption",
    },
    "terminal_growth": {
        "value": 0.03,
        "source": "Default: long-run nominal GDP growth",
        "claim_type": "analyst_assumption",
    },
    "exit_multiple": {
        "value": 12.0,
        "source": "Default: enter a peer-based exit multiple",
        "claim_type": "analyst_assumption",
    },
    "exit_metric": "ev_ebit",
    "mid_year": True,
    "valuation_date": "",
    "method_weights": {"dcf_perpetuity": 0.6, "dcf_exit_multiple": 0.4, "comps": 0.0},
    "bridge": {
        "cash": None,
        "investments": 0.0,
        "debt": None,
        "leases": 0.0,
        "minorities": 0.0,
        "other": 0.0,
        "diluted_shares": None,
        "source": "",
    },
    "peers": [],  # [{ticker, multiple: ev_ebit|ev_ebitda|ev_sales|pe, value, source, date}]
    "comps_multiple": "ev_ebit",
    "check_overrides": {},  # check name -> reason
    # broker-style price target (erw.engine.target / erw.engine.methods); empty = DCF-only, as before
    "method": {},  # erw.engine.methods.Choice.as_dict(), proposed by the agent; primary can be overridden
    "target": {
        "method": None,  # pe | ev_ebitda | ev_sales | ev_fcf | ev_ebit | p_b | p_ffo
        "multiple": None,
        "justification": "",
        "add_dividends": None,  # None = add when the model pays dividends
        "horizon_months": 12,
        "case_multiples": {},  # upside / downside multiple when it differs from base
        "cross_multiples": {},  # method -> multiple for the cross-checks
    },
    "industry": {},  # industry-only inputs: cap_rate, gains_on_sale, cet1_ratio, ...
    "sotp": [],  # [{segment, metric, metric_value, multiple, basis}]
    # how the general DCF's terminal value is built when the terminal year's earnings are thin or the
    # industry normalises over the cycle (see ``terminal_basis``). normalise: None = by the rules,
    # "off" = the forecast's own terminal year whatever it is, "mid_cycle" / "mature_peers" = that basis
    "terminal": {
        "normalise": None,
        "normalised_margin": {"value": None, "source": ""},  # the analyst's own normal operating margin
        "exit_revenue_multiple": {"value": None, "source": ""},  # EV / revenue exit, for thin earnings
    },
    "peer_set": [],  # Stage 2 peers' SEC fundamentals (erw.ingest.peer_fundamentals), from the agent
}


# ------------------------------------------------------------------ small helpers
def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(v) else None
    if isinstance(v, dict):
        return _num(v.get("value"))
    if isinstance(v, str):
        try:
            return float(v.replace(",", "").strip())
        except ValueError:
            return None
    return None


def _date(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def _layer(out: dict[str, Any], src: dict[str, Any], keys: Any = None) -> None:
    for k, v in src.items():
        if keys is not None and k not in keys:
            continue
        if isinstance(v, dict) and isinstance(out.get(k), dict) and k != "check_overrides":
            merged = dict(out[k])
            merged.update({kk: vv for kk, vv in v.items() if vv is not None or kk not in merged})
            out[k] = merged
        elif v is not None:
            out[k] = v


def merge_inputs(
    inputs: dict[str, Any] | None,
    base: dict[str, Any] | None = None,
    forecast_inputs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Inputs in layers: defaults -> the forecast's base-year balances (bridge) -> the Stage 4 forecast's
    ``discount_inputs`` -> the Stage 5 analyst's inputs.

    For the discount-rate and terminal inputs, Stage 5 inputs that carry ``override_keys`` win only for
    those keys, so a later change at Stage 4 still flows through every input Stage 5 did not change.
    Inputs without ``override_keys`` (older payloads) win for every key they hold."""
    out = copy.deepcopy(DEFAULT_INPUTS)
    base = base or {}
    for k, v in (
        ("cash", base.get("cash")),
        ("debt", base.get("debt")),
        ("diluted_shares", base.get("diluted_shares")),
        ("investments", base.get("securities")),  # linked model: marketable securities
    ):
        if v is not None:
            out["bridge"][k] = v
    if base.get("securities") is not None:
        out["bridge"]["securities"] = base.get("securities")
    if base.get("cash") is not None:
        out["bridge"]["source"] = f"Stage 4 base year {base.get('label', '')} balance sheet".strip()
    _layer(out, {k: v for k, v in (forecast_inputs or {}).items() if k in DISCOUNT_KEYS})
    inputs = inputs or {}
    overrides = inputs.get("override_keys")
    if isinstance(overrides, list):
        _layer(out, {k: v for k, v in inputs.items() if k not in DISCOUNT_KEYS})
        _layer(out, {k: v for k, v in inputs.items() if k in DISCOUNT_KEYS and k in overrides})
        out["override_keys"] = list(overrides)
    else:
        _layer(out, inputs)
    apply_bridge_items(out["bridge"])
    _bank_industry(out, base)
    return out


def _bank_industry(out: dict[str, Any], base: dict[str, Any]) -> None:
    """A bank-template forecast (``erw.engine.bank_model``) fills the bank's industry inputs the analyst
    has not typed: tangible book value (common equity - goodwill - intangibles, base year) and CET1 / RWA
    when Stage 4 has them (never guessed: without them the fields stay empty)."""
    if base.get("template") != "bank" or not base.get("bank"):
        return
    bank = base["bank"]
    ind = out.setdefault("industry", {})
    tce = _num(bank.get("tangible_common_equity"))
    if tce and _num(ind.get("tangible_book")) is None:
        ind["tangible_book"] = tce
    cap = base.get("capital") or {}
    for k in ("cet1_ratio", "rwa"):
        if _num(cap.get(k)) and _num(ind.get(k)) is None:
            ind[k] = _num(cap.get(k))
    out.setdefault("industry_sources", {}).update(
        {
            "tangible_book": f"Stage 4 bank model, {base.get('label', 'base year')}: common equity less "
            "goodwill and other intangibles",
            **(
                {"cet1_ratio": str(cap.get("source") or ""), "rwa": str(cap.get("source") or "")}
                if cap
                else {}
            ),
        }
    )


# bridge item key -> the bridge total it feeds (erw.ingest.sec_bridge item keys)
ITEM_TOTALS = {
    "finance_leases": "leases",
    "operating_leases": "leases",
    "minorities": "minorities",
    "equity_investments": "investments",
    "pension": "other",
    "preferred": "other",
}


def apply_bridge_items(bridge: dict[str, Any]) -> None:
    """With itemised bridge lines from the filings (``bridge.items``), the totals the DCF uses are their
    sums: included items only, + adds to equity and - subtracts. Marketable securities stay in
    ``investments``. Items the analyst typed as totals without items are left alone."""
    items = [i for i in bridge.get("items") or [] if isinstance(i, dict) and i.get("key") in ITEM_TOTALS]
    if not items:
        return
    totals = {
        "leases": 0.0,
        "minorities": 0.0,
        "investments": _num(bridge.get("securities")) or 0.0,
        "other": 0.0,
    }
    for i in items:
        if i.get("include") is False:
            continue
        v = _num(i.get("value")) or 0.0
        signed = v if i.get("sign", "+") == "+" else -v
        total = ITEM_TOTALS[i["key"]]
        # leases and minorities are stored as positive amounts the bridge subtracts
        totals[total] += -signed if total in ("leases", "minorities") else signed
    bridge.update(totals)


# ------------------------------------------------------------------ forecast adapter
@dataclass
class CasePath:
    periods: list[str]
    revenue: list[float]
    ebit: list[float]
    da: list[float]
    fcf: list[float]
    net_income: list[float]
    base_revenue: float | None = None
    tax: list[float] = field(default_factory=list)  # effective tax rate per year (for margin shifts)

    @property
    def ebitda(self) -> list[float]:
        return [e + d for e, d in zip(self.ebit, self.da, strict=True)]

    def metric(self, name: str) -> list[float]:
        return {
            "ebit": self.ebit,
            "ebitda": self.ebitda,
            "revenue": self.revenue,
            "net_income": self.net_income,
        }[name]

    @property
    def growth(self) -> list[float]:
        prev = [self.base_revenue, *self.revenue[:-1]]
        return [r / p - 1 if p else 0.0 for r, p in zip(self.revenue, prev, strict=True)]


def _engine_path(st: dict[str, Any], drivers: dict[str, dict[str, float]] | None) -> CasePath | None:
    periods = list(st.get("periods") or [])[1:]
    inc, cf = st.get("income_statement") or {}, st.get("cash_flow") or {}
    rev = (inc.get("revenue") or [])[1:]
    fcf = (st.get("unlevered_fcf") or [])[1:]
    if not periods or len(rev) != len(periods) or len(fcf) != len(periods) or None in rev or None in fcf:
        return None
    ebit = [v or 0.0 for v in (inc.get("operating_income") or [None])[1:]]
    da = [v or 0.0 for v in (cf.get("da") or [None])[1:]]
    ni = [v or 0.0 for v in (inc.get("net_income") or [None])[1:]]
    tax = [(drivers or {}).get("tax_rate", {}).get(p, 0.0) for p in periods]
    base_rev = (inc.get("revenue") or [None])[0]
    return CasePath(periods, rev, ebit, da or [0.0] * len(periods), fcf, ni, base_rev, tax)


def _legacy_path(st: dict[str, Any], growth: dict[str, float] | None) -> CasePath | None:
    years = [y for y, v in st.items() if isinstance(v, dict) and v.get("revenue") is not None]
    if not years:
        return None
    rows = [st[y] for y in years]

    def col(*keys: str) -> list[float]:
        return [next((float(r[k]) for k in keys if _num(r.get(k)) is not None), 0.0) for r in rows]

    rev, fcf = col("revenue"), col("fcf", "unlevered_fcf")
    ebit, da, ni = col("ebit", "operating_income"), col("da"), col("net_income", "nopat")
    taxes, ebits = col("tax"), col("ebit", "operating_income")
    tax = [t / e if e else 0.0 for t, e in zip(taxes, ebits, strict=True)]
    base_rev = None
    if growth and years[0] in growth and growth[years[0]] > -1:
        base_rev = rev[0] / (1 + growth[years[0]])
    return CasePath(years, rev, ebit, da, fcf, ni, base_rev, tax)


def case_paths(forecast: dict[str, Any]) -> dict[str, CasePath]:
    """Per-case revenue / EBIT / D&A / FCF paths from either Stage 4 format."""
    statements = forecast.get("statements") or {}
    by_case = fc._drivers_by_case(forecast.get("assumptions") or []) if forecast.get("assumptions") else {}
    out: dict[str, CasePath] = {}
    for case, st in statements.items():
        if not isinstance(st, dict):
            continue
        if "unlevered_fcf" in st:
            p = _engine_path(st, by_case.get(case))
        else:
            growth = next(
                (
                    a.get("values")
                    for a in forecast.get("assumptions") or []
                    if a.get("case") == case
                    and str(a.get("driver", "")).lower() in ("revenue_growth", "revenue growth")
                ),
                None,
            )
            p = _legacy_path(st, growth)
        if p is not None:
            out[case] = p
    return out


def reproject(
    forecast: dict[str, Any],
    case: str,
    growth_scale: float = 1.0,
    margin_shift: float = 0.0,
    hold_years: int = 0,
) -> CasePath | None:
    """The case's path with revenue growth scaled and the operating margin shifted (decimal points).
    The first ``hold_years`` years keep their own growth (a fiscal year that is almost over)."""
    base = (forecast.get("schedules") or {}).get("base")
    by_case = fc._drivers_by_case(forecast.get("assumptions") or []) if forecast.get("assumptions") else {}
    drivers = by_case.get(case)
    if base and drivers and fc.can_project(base, drivers):
        scaled = fc.scale_growth(drivers, growth_scale)
        if hold_years:
            for key, vals in drivers.items():
                if key == "revenue_growth" or key.startswith("seg:"):
                    for per in list(vals)[:hold_years]:
                        scaled[key][per] = vals[per]
        d = fc.shift_margin(scaled, margin_shift)
        return _engine_path(fc.project(base, d, fc.settings_of(forecast)), d)
    path = case_paths(forecast).get(case)
    if path is None or path.base_revenue is None:
        return None
    rev, prev = [], path.base_revenue
    for i, g in enumerate(path.growth):
        prev = prev * (1 + g * (1.0 if i < hold_years else growth_scale))
        rev.append(prev)
    ratio = [n / o if o else 1.0 for n, o in zip(rev, path.revenue, strict=True)]
    tax = path.tax or [0.0] * len(rev)
    ebit = [e * r + margin_shift * nr for e, r, nr in zip(path.ebit, ratio, rev, strict=True)]
    fcf = [f * r + margin_shift * nr * (1 - t) for f, r, nr, t in zip(path.fcf, ratio, rev, tax, strict=True)]
    da = [d * r for d, r in zip(path.da, ratio, strict=True)]
    ni = [
        n * r + margin_shift * nr * (1 - t)
        for n, r, nr, t in zip(path.net_income, ratio, rev, tax, strict=True)
    ]
    return CasePath(path.periods, rev, ebit, da, fcf, ni, path.base_revenue, tax)


# ------------------------------------------------------------------ WACC + timing
def wacc_rates(inp: dict[str, Any]) -> dict[str, float]:
    """Cost of equity rf + beta x ERP + size premium (terminal: terminal beta); debt weight from
    ``target_debt_weight`` when set, else market values (debt + leases vs price x diluted shares).
    ``inp`` is a merged input dict (see ``merge_inputs``); Stage 4 uses the same function for its readout."""
    rf, erp = _num(inp["risk_free"]) or 0.0, _num(inp["erp"]) or 0.0
    beta, tbeta = _num(inp["beta"]) or 1.0, _num(inp["terminal_beta"]) or 1.0
    kd, tax = _num(inp["cost_of_debt"]) or 0.0, _num(inp["tax_rate"]) or 0.0
    b = inp["bridge"]
    debt = (_num(b.get("debt")) or 0.0) + (_num(b.get("leases")) or 0.0)
    price, shares = _num(inp["share_price"]), _num(b.get("diluted_shares"))
    equity = price * shares if price and shares else None
    w_d = debt / (equity + debt) if equity and equity + debt > 0 else 0.0
    size = _num(inp.get("size_premium")) or 0.0
    target = _num(inp.get("target_debt_weight"))
    if target is not None:
        w_d = min(max(target, 0.0), 1.0)
    if no_debt(inp):
        w_d = 0.0  # a company with no debt has an all-equity WACC, whatever its industry's average
    ke, ke_t = rf + beta * erp + size, rf + tbeta * erp + size
    kd_at = kd * (1 - tax)
    return {
        "cost_of_equity": ke,
        "terminal_cost_of_equity": ke_t,
        "after_tax_cost_of_debt": kd_at,
        "debt_weight": w_d,
        "equity_weight": 1 - w_d,
        "market_cap": equity or 0.0,
        "wacc": (1 - w_d) * ke + w_d * kd_at,
        "terminal_wacc": (1 - w_d) * ke_t + w_d * kd_at,
    }


def no_debt(inp: dict[str, Any]) -> bool:
    """True when the bridge says the company has no debt and no leases counted as debt (both known and
    zero). Unknown debt (None) is not "no debt"."""
    b = inp.get("bridge") or {}
    debt = _num(b.get("debt"))
    return debt is not None and debt + (_num(b.get("leases")) or 0.0) <= 0


def capital_structure_note(inp: dict[str, Any], rates: dict[str, float]) -> str:
    """One line on where the debt weight comes from, and what the cost of debt does to the WACC."""
    choice = inp.get("method") or {}
    if choice and not mt.applies(choice, "dcf"):
        # a bank or an insurer: borrowing is its raw material, not its capital structure
        return (
            "Not used: this business is not valued on enterprise cash flow, so no WACC enters its value "
            "(its methods use the cost of equity)."
        )
    if no_debt(inp):
        return (
            "No debt on the balance sheet: the WACC is the cost of equity (all-equity), and the cost of "
            "debt feeds nothing."
        )
    b = inp["bridge"]
    net_cash = (_num(b.get("cash")) or 0.0) + (_num(b.get("investments")) or 0.0)
    net_cash -= (_num(b.get("debt")) or 0.0) + (_num(b.get("leases")) or 0.0)
    basis = (
        "the target capital structure"
        if _num(inp.get("target_debt_weight")) is not None
        else "market values (debt against share price x diluted shares)"
    )
    out = f"Debt weight {rates['debt_weight']:.1%} from {basis}."
    if net_cash > 0:
        out += f" The company holds net cash of ${net_cash:,.0f}M."
    return out


def rate_problems(inp: dict[str, Any], rates: dict[str, float]) -> list[tuple[str, str]]:
    """Discount-rate inputs that make a DCF meaningless (not merely debatable): (short reason without
    figures, for a report sentence; the full reason with the figures)."""
    out = []
    kd = _num(inp.get("cost_of_debt"))
    if rates["debt_weight"] > 0 and kd is not None and kd >= rates["cost_of_equity"] > 0:
        out.append(
            (
                "the cost of debt entered is above the cost of equity",
                f"The pre-tax cost of debt ({kd:.1%}) is at or above the cost of equity "
                f"({rates['cost_of_equity']:.1%}): lenders rank ahead of shareholders, so this is not a "
                "going concern's borrowing cost (a rating read off negative or near-zero interest cover "
                "gives this). Use the yield on the company's own debt.",
            )
        )
    g = _num(inp.get("terminal_growth")) or 0.0
    if g >= rates["terminal_wacc"]:
        out.append(
            (
                "terminal growth is not below the discount rate",
                f"Terminal growth {g:.1%} is not below the terminal WACC {rates['terminal_wacc']:.1%}.",
            )
        )
    return out


# ------------------------------------------------------------------ terminal value basis
def thin_floor(forecast: dict[str, Any]) -> tuple[float, str]:
    """(the operating margin below which a terminal year is too thin to value, why it is not THIN_MARGIN).

    THIN_MARGIN for a company with no record of living on less. A business whose own reported margins are
    all positive and low (a grocer, a distributor, a warehouse club) is not "thin" at its normal margin: its
    floor is half its own average over at least three reported years."""
    vals = list(history_margins(forecast).values())
    if len(vals) >= 3 and min(vals) > 0:
        avg = sum(vals) / len(vals)
        if avg / 2 < THIN_MARGIN:
            return avg / 2, f"half the company's own average reported margin of {avg:.1%}"
    return THIN_MARGIN, ""


def history_margins(forecast: dict[str, Any]) -> dict[str, float]:
    """Reported operating (EBIT) margins by fiscal year, from the Stage 4 forecast's history rates."""
    rates = ((forecast.get("schedules") or {}).get("base_rates") or {}).get("ebit_margin") or {}
    by = rates.get("by_year") if isinstance(rates, dict) else None
    return {
        str(k): float(v)
        for k, v in (by or {}).items()
        if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)
    }


def mature_peers(inp: dict[str, Any]) -> list[dict[str, Any]]:
    """Stage 2 peers (``inputs.peer_set``, SEC annual figures) that are mature: growing slower than
    MATURE_PEER_GROWTH with an operating profit. Peers marked context only are left out."""
    out = []
    for p in inp.get("peer_set") or []:
        if not isinstance(p, dict) or p.get("context_only"):
            continue
        g, m = _num(p.get("revenue_growth")), _num(p.get("operating_margin"))
        if g is not None and m is not None and g < MATURE_PEER_GROWTH and m > 0:
            out.append(p)
    return out


def normalised_margin(forecast: dict[str, Any], inp: dict[str, Any]) -> dict[str, Any]:
    """The operating margin a terminal value may rest on instead of the forecast's own terminal year, with
    its source: the analyst's, else the company's own mid-cycle margin (the average of its reported years,
    at least MIN_CYCLE_YEARS of them, or the number the industry rule asks for), else the median of at least
    MIN_MATURE_PEERS mature peers. ``{value, basis, source}``, or ``{value: None, unavailable: [why]}``:
    a margin that cannot be sourced is not guessed."""
    t = inp.get("terminal") or {}
    rule = (inp.get("method") or {}).get("terminal_value") or {}
    mode = t.get("normalise") or None
    typed: dict[str, Any] = t["normalised_margin"] if isinstance(t.get("normalised_margin"), dict) else {}
    if _num(typed) is not None:
        src = str(typed.get("source") or "").strip()
        return {
            "value": _num(typed),
            "basis": "analyst",
            "source": src or "Analyst's normalised operating margin (no source written)",
        }
    why: list[str] = []
    order = ["mature_peers", "mid_cycle"] if mode == "mature_peers" else ["mid_cycle", "mature_peers"]
    if mode in ("mid_cycle", "mature_peers"):
        order = [mode]
    for basis in order:
        if basis == "mid_cycle":
            hist = history_margins(forecast)
            need = max(int(_num(rule.get("min_years")) or MIN_CYCLE_YEARS), 2)
            years = list(hist)[-int(_num(rule.get("years")) or len(hist) or 1) :]
            vals = [hist[y] for y in years]
            if len(vals) < need:
                why.append(
                    f"Mid-cycle margin: {len(vals)} reported year(s) of operating margin, {need} needed."
                )
                continue
            avg = sum(vals) / len(vals)
            if avg <= thin_floor(forecast)[0]:
                why.append(
                    f"Mid-cycle margin: the company's own {years[0]} to {years[-1]} average is {avg:.1%}, "
                    "not a normal level of profit to value."
                )
                continue
            return {
                "value": avg,
                "basis": "mid_cycle",
                "years": years,
                "source": f"Mid-cycle operating margin {avg:.1%}: the average of the company's reported "
                f"{years[0]} to {years[-1]} ({len(vals)} years, low {min(vals):.1%}, high {max(vals):.1%}; "
                "SEC filings, Stage 3)",
            }
        peers = mature_peers(inp)
        if len(peers) < MIN_MATURE_PEERS:
            n_all = len([p for p in inp.get("peer_set") or [] if isinstance(p, dict)])
            why.append(
                f"Mature-peer margin: {len(peers)} of the {n_all} Stage 2 peer(s) with SEC figures are "
                f"mature (growth below {MATURE_PEER_GROWTH:.0%} with an operating profit), "
                f"{MIN_MATURE_PEERS} needed."
            )
            continue
        vals = sorted(float(p["operating_margin"]) for p in peers)
        med = median(vals)
        names = ", ".join(str(p.get("ticker") or p.get("name") or "?") for p in peers)
        return {
            "value": med,
            "basis": "mature_peers",
            "peers": [str(p.get("ticker") or "") for p in peers],
            "source": f"Mature-peer operating margin {med:.1%}: the median of {len(peers)} mature Stage 2 "
            f"peers ({names}; latest annual reports on SEC EDGAR)",
        }
    return {"value": None, "unavailable": why}


def terminal_basis(path: CasePath, forecast: dict[str, Any], inp: dict[str, Any]) -> dict[str, Any]:
    """What the general DCF's terminal value rests on for one case, and why.

    * The forecast's own terminal year, when its earnings are a normal level of profit.
    * Normalised earnings when they are thin (below THIN_MARGIN of revenue) or negative, when the industry
      rule says margins are normalised over the cycle (``inputs.method.terminal_value``, from the industry
      library), or when the analyst typed a normalised margin: terminal EBIT = revenue x that margin, and
      the change in EBIT flows to free cash flow after tax. The source of the margin is part of the result.
    * An EV / revenue exit multiple, when the analyst entered one and earnings are thin.
    * Otherwise no value for that method, with the reason. The exit value is never negative.
    """
    t = inp.get("terminal") or {}
    rule = (inp.get("method") or {}).get("terminal_value") or {}
    mode = t.get("normalise") or None
    exit_metric = str(inp.get("exit_metric") or "ev_ebit")
    if exit_metric not in MULTIPLES:
        exit_metric = "ev_ebit"
    key = MULTIPLES[exit_metric][1]
    rev, ebit, fcf = path.revenue[-1], path.ebit[-1], path.fcf[-1]
    metric = path.metric(key)[-1]
    margin = ebit / rev if rev else None
    floor, floor_why = thin_floor(forecast)
    thin = rev <= 0 or (key != "revenue" and metric / rev < floor) or (margin or 0.0) < floor
    xm = _num(inp.get("exit_multiple")) or 0.0
    out: dict[str, Any] = {
        "period": path.periods[-1],
        "revenue": rev,
        "margin": margin,
        "thin": thin,
        "fcf": fcf,
        "exit_metric": exit_metric,
        "exit_multiple": xm,
        "metric_value": metric,
        "normalised": None,
        "notes": [],
    }
    typed = _num(t.get("normalised_margin")) is not None
    by_rule = rule.get("normalise") == "mid_cycle"
    wanted = mode != "off" and (thin or by_rule or typed or mode in ("mid_cycle", "mature_peers"))
    if wanted and rev > 0 and margin is not None:
        norm = normalised_margin(forecast, inp)
        if norm.get("value") is not None and (norm["value"] > floor or norm["basis"] == "analyst"):
            tax = path.tax[-1] if path.tax and path.tax[-1] > 0 else (_num(inp.get("tax_rate")) or 0.0)
            shift = (norm["value"] - margin) * rev
            out["normalised"] = {**norm, "tax_rate": tax, "ebit": norm["value"] * rev}
            out["fcf"] = fcf + shift * (1 - tax)
            if key == "ebit":
                out["metric_value"] = norm["value"] * rev
            elif key == "ebitda":
                out["metric_value"] = norm["value"] * rev + path.da[-1]
            elif key == "net_income":
                out["metric_value"] = path.net_income[-1] + shift * (1 - tax)
            why = (
                f"the terminal year's operating margin is {margin:.1%}, too thin to value"
                if thin
                else str(rule.get("why") or "margins are normalised over the cycle for this industry")
                if by_rule and not typed
                else "the analyst set it"
            )
            out["notes"].append(
                f"Terminal value on a normalised operating margin of {norm['value']:.1%} instead of the "
                f"forecast's {path.periods[-1]} margin of {margin:.1%}: {why}. {norm['source']}. The change "
                f"in EBIT reaches free cash flow after tax at {tax:.0%}."
            )
        elif thin or by_rule:
            out["notes"] += list(norm.get("unavailable") or [])
    x_rev = _num(t.get("exit_revenue_multiple"))
    if thin and x_rev and x_rev > 0 and key != "revenue":
        src = str((t.get("exit_revenue_multiple") or {}).get("source") or "").strip()
        out.update(exit_metric="ev_sales", exit_multiple=x_rev, metric_value=rev)
        out["notes"].append(
            f"Exit value on EV / revenue of {x_rev:.1f}x, because the terminal year's earnings are too thin "
            f"for an earnings multiple ({src or 'no source written'})."
        )
    elif thin and key != "revenue" and out["normalised"] is None:
        out["exit_problem"] = (
            f"{path.periods[-1]} {MULTIPLES[exit_metric][0].split('/')[-1].strip()} is "
            + (f"{metric / rev:.1%} of revenue" if rev > 0 else "not measurable against revenue")
            + f" (below {floor:.1%}{', ' + floor_why if floor_why else ''}): an exit multiple on it is "
            "not a value. Enter an EV / revenue "
            "exit multiple or a normalised margin, with its source."
        )
    if "exit_problem" not in out and out["exit_multiple"] * out["metric_value"] <= 0:
        out["exit_problem"] = "The exit multiple times the terminal-year figure is not positive."
    if out["fcf"] <= 0:
        out["perpetuity_problem"] = (
            f"{path.periods[-1]} free cash flow is {out['fcf']:,.0f}"
            + (" after normalising the margin" if out["normalised"] else "")
            + ": a perpetuity on a cash outflow is not a value."
            + ("" if out["normalised"] else " A normalised margin with its source would give one.")
        )
    return out


def year_ends(base_end: date | None, n: int) -> list[date | None]:
    if base_end is None:
        return [None] * n
    out: list[date | None] = []
    for i in range(1, n + 1):
        try:
            out.append(base_end.replace(year=base_end.year + i))
        except ValueError:  # 29 Feb
            out.append(base_end.replace(year=base_end.year + i, day=28))
    return out


def timing(ends: list[date | None], val_date: date, mid_year: bool) -> list[tuple[float, float, float]]:
    """Per forecast year: (share of the year's cash flow still to come, discount time, years to year end).

    A first year already partly elapsed at the valuation date is a stub: only the remaining share of its
    cash flow counts, discounted from the middle of the remaining stretch (mid-year) or its end."""
    out = []
    for i, end in enumerate(ends):
        t_end = (end - val_date).days / 365.25 if end else i + 1.0
        start = max(t_end - 1.0, 0.0)
        frac = min(max(t_end, 0.0), 1.0)
        t = (start + max(t_end, 0.0)) / 2 if mid_year else max(t_end, 0.0)
        out.append((frac, t, max(t_end, 0.0)))
    return out


# ------------------------------------------------------------------ DCF
def dcf(
    path: CasePath,
    wacc: float,
    twacc: float,
    g: float,
    exit_multiple: float,
    exit_metric: str,
    times: list[tuple[float, float, float]],
    mid_year: bool,
    term: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Present value of the forecast's free cash flow plus a terminal value, two ways. ``term`` is the
    case's ``terminal_basis``; without one the forecast's own terminal year is used, and a method whose
    terminal value would not be positive has no value (NaN) rather than a negative one."""
    if term is None:
        term = {
            "fcf": path.fcf[-1],
            "exit_metric": exit_metric,
            "metric_value": path.metric(MULTIPLES.get(exit_metric, MULTIPLES["ev_ebit"])[1])[-1],
        }
    rows, pv = [], 0.0
    for p, f, (frac, t, _end) in zip(path.periods, path.fcf, times, strict=True):
        df = (1 + wacc) ** -t
        cash = f * frac
        pv += cash * df
        rows.append(
            {
                "period": p,
                "fcf": f,
                "fraction": round(frac, 4),
                "t": round(t, 4),
                "discount_factor": df,
                "pv": cash * df,
            }
        )
    t_n = times[-1][2]  # end of the final forecast year
    metric_n = float(term["metric_value"])
    fcf_n = float(term["fcf"])
    out: dict[str, Any] = {"schedule": rows, "pv_fcf": pv, "t_final": t_n}
    # perpetuity: Gordon on the final year's (normalised) FCF, discounted from mid-year when the flows are
    ok_g = twacc > g and fcf_n > 0 and not term.get("perpetuity_problem")
    tv_g = fcf_n * (1 + g) / (twacc - g) if ok_g else math.nan
    t_tv_g = max(t_n - 0.5, 0.0) if mid_year else t_n
    pv_tv_g = tv_g * (1 + wacc) ** -t_tv_g
    out["perpetuity"] = {
        "tv": tv_g,
        "pv_tv": pv_tv_g,
        "ev": pv + pv_tv_g,
        "tv_share": pv_tv_g / (pv + pv_tv_g) if ok_g and pv + pv_tv_g else math.nan,
        "implied_exit_multiple": tv_g / metric_n if ok_g and metric_n > 0 else math.nan,
        "fcf": fcf_n,
    }
    tv_x = exit_multiple * metric_n
    ok_x = tv_x > 0 and not term.get("exit_problem")
    if not ok_x:
        tv_x = math.nan
    pv_tv_x = tv_x * (1 + wacc) ** -t_n
    implied_g = (tv_x * twacc - fcf_n) / (tv_x + fcf_n) if ok_x and tv_x + fcf_n else math.nan
    out["exit"] = {
        "tv": tv_x,
        "pv_tv": pv_tv_x,
        "ev": pv + pv_tv_x,
        "tv_share": pv_tv_x / (pv + pv_tv_x) if ok_x and pv + pv_tv_x else math.nan,
        "metric": str(term.get("exit_metric") or exit_metric),
        "metric_value": metric_n,
        "implied_growth": implied_g,
    }
    return out


def bridge_items(inp: dict[str, Any]) -> dict[str, float]:
    b = inp["bridge"]
    return {
        k: _num(b.get(k)) or 0.0 for k in ("cash", "investments", "debt", "leases", "minorities", "other")
    }


def equity_value(ev: float, items: dict[str, float]) -> float:
    return (
        ev
        + items["cash"]
        + items["investments"]
        - items["debt"]
        - items["leases"]
        - items["minorities"]
        + items["other"]
    )


def per_share(ev: float, inp: dict[str, Any]) -> float | None:
    shares = _num(inp["bridge"].get("diluted_shares"))
    if not shares or not math.isfinite(ev):
        return None
    return equity_value(ev, bridge_items(inp)) / shares


def comps(path: CasePath, inp: dict[str, Any]) -> dict[str, Any]:
    kind = inp.get("comps_multiple") or "ev_ebit"
    vals = [
        v
        for p in inp.get("peers") or []
        if isinstance(p, dict)
        and (p.get("multiple") or kind) == kind
        and (v := _num(p.get("value"))) is not None
        and v > 0
    ]
    label, metric = MULTIPLES.get(kind, MULTIPLES["ev_ebit"])
    out: dict[str, Any] = {"multiple": kind, "label": label, "n": len(vals)}
    if not vals:
        return out
    vals.sort()
    q = _quartiles(vals)
    m1 = path.metric(metric)[0]  # first forecast year (forward multiple)
    out.update(median=q[1], p25=q[0], p75=q[2], metric=metric, metric_value=m1, period=path.periods[0])
    shares = _num(inp["bridge"].get("diluted_shares"))
    if not shares:
        return out
    if kind == "pe":
        out["per_share"] = {k: v * m1 / shares for k, v in zip(("p25", "median", "p75"), q, strict=True)}
    else:
        out["per_share"] = {
            k: equity_value(v * m1, bridge_items(inp)) / shares
            for k, v in zip(("p25", "median", "p75"), q, strict=True)
        }
    return out


def _quartiles(vals: list[float]) -> tuple[float, float, float]:
    if len(vals) == 1:
        return vals[0], vals[0], vals[0]

    def pct(p: float) -> float:
        k = (len(vals) - 1) * p
        lo, hi = math.floor(k), math.ceil(k)
        return vals[lo] + (vals[hi] - vals[lo]) * (k - lo)

    return pct(0.25), median(vals), pct(0.75)


# ------------------------------------------------------------------ core valuation (one set of inputs)
def value_cases(forecast: dict[str, Any], inp: dict[str, Any]) -> dict[str, Any]:
    """Per-case method values, blended values and the probability-weighted value."""
    paths = case_paths(forecast)
    rates = wacc_rates(inp)
    w, tw = rates["wacc"], rates["terminal_wacc"]
    g = _num(inp["terminal_growth"]) or 0.0
    metric = str(inp.get("exit_metric") or "ev_ebit")
    mid = bool(inp.get("mid_year", True))
    base = (forecast.get("schedules") or {}).get("base") or {}
    val_date = _date(inp.get("valuation_date")) or date.today()
    weights = {m: _num(v) or 0.0 for m, v in (inp.get("method_weights") or {}).items()}
    cases: dict[str, Any] = {}
    for case in [c for c in CASES if c in paths] + [c for c in paths if c not in CASES]:
        path = paths[case]
        ends = year_ends(_date(base.get("fy_end")), len(path.periods))
        times = timing(ends, val_date, mid)
        term = terminal_basis(path, forecast, inp)
        d = dcf(path, w, tw, g, term["exit_multiple"], metric, times, mid, term)
        c = comps(path, inp)
        values = {
            "dcf_perpetuity": per_share(d["perpetuity"]["ev"], inp),
            "dcf_exit_multiple": per_share(d["exit"]["ev"], inp),
            "comps": (c.get("per_share") or {}).get("median"),
        }
        # a method the terminal-value rules leave out has no value: the others carry its weight
        dropped = {
            m: term[k]
            for m, k in (("dcf_perpetuity", "perpetuity_problem"), ("dcf_exit_multiple", "exit_problem"))
            if term.get(k)
        }
        asked = {m: weights.get(m, 0.0) for m in METHODS if weights.get(m, 0.0) > 0}
        used = {m: wt for m, wt in asked.items() if m not in dropped}
        tot_w = sum(used.values())
        if dropped and used and tot_w > 0:
            used = {m: wt / tot_w * sum(asked.values()) for m, wt in used.items()}
        computable = all(values[m] is not None for m in used)
        blended = sum((values[m] or 0.0) * wt for m, wt in used.items()) if used and computable else None
        cases[case] = {
            "dcf": d,
            "comps": c,
            "values": values,
            "weights": used,
            "dropped": dropped,
            "terminal": term,
            "blended": blended,
            "periods": path.periods,
            "fcf": path.fcf,
            "revenue": path.revenue,
        }
    cw = {str(k): _num(v) or 0.0 for k, v in (forecast.get("case_weights") or {}).items()}
    present = [c for c in cases if cases[c]["blended"] is not None]
    if present and not any(cw.get(c) for c in present):
        cw = {c: 1 / len(present) for c in present}
    total = sum(cw.get(c, 0.0) for c in present)
    weighted = (sum(cases[c]["blended"] * cw.get(c, 0.0) for c in present) / total) if total else None
    status = dcf_status(cases, rates, inp)
    return {
        "rates": rates,
        "cases": cases,
        "case_weights": {c: cw.get(c, 0.0) for c in cases},
        # a DCF that fails its own checks is not a value: nothing downstream may show it as one
        "weighted": weighted if status["usable"] else None,
        "weighted_unchecked": weighted,
        "dcf_status": status,
        "valuation_date": val_date.isoformat(),
    }


def dcf_status(cases: dict[str, Any], rates: dict[str, float], inp: dict[str, Any]) -> dict[str, Any]:
    """Whether the general DCF may be shown as a value or a cross-check: ``{usable, reasons, notes}``.
    Not usable when the base case has no positive value on its weighted methods (a terminal value the rules
    leave out, a negative equity value) or when a discount-rate input makes the result meaningless.
    ``notes`` say what the terminal value rests on when it is not the forecast's own terminal year."""
    base = cases.get("base")
    if not base:
        return {"usable": False, "reasons": ["No base case in the forecast."], "notes": []}
    problems = rate_problems(inp, rates)
    short, reasons = [a for a, _ in problems], [b for _, b in problems]
    term = base.get("terminal") or {}
    if base.get("blended") is None and not _num((inp.get("bridge") or {}).get("diluted_shares")):
        reasons.append("No diluted share count: the DCF has no value per share.")
        short.append("there is no diluted share count")
    elif base.get("blended") is None:
        reasons += list(dict.fromkeys(base.get("dropped", {}).values())) or [
            "The base case has no value on its weighted methods."
        ]
        reasons += [n for n in term.get("notes") or [] if n not in reasons and not term.get("normalised")]
        short.append(
            "the forecast's final year has no profit or cash flow to rest a terminal value on, and no "
            "normalised margin or revenue multiple is sourced"
            if base.get("dropped")
            else "the base case has no value on its weighted methods"
        )
    elif base["blended"] <= 0:
        reasons.append(
            f"The base-case equity value is negative ({base['blended']:,.2f} a share): the forecast's cash "
            "flows do not cover the debt."
        )
        short.append("the forecast's cash flows do not cover the debt")
    notes = list(term.get("notes") or [])
    notes += [f"{METHOD_LABELS[m]} left out: {why}" for m, why in (base.get("dropped") or {}).items()]
    return {
        "usable": not reasons,
        "reasons": reasons,
        "short": "; ".join(short),
        "notes": [n for n in notes if n not in reasons],
    }


def base_value(forecast: dict[str, Any], inp: dict[str, Any], method: str = "dcf_perpetuity") -> float | None:
    v = value_cases(forecast, inp)["cases"].get("base")
    return v["values"].get(method) if v else None


# ------------------------------------------------------------------ reverse DCF + sensitivities
def _with_path(forecast: dict[str, Any], case: str, path: CasePath) -> dict[str, Any]:
    """A minimal forecast holding one re-projected case (legacy format, so no further re-projection)."""
    st = {
        p: {"revenue": r, "ebit": e, "da": d, "fcf": f, "net_income": n}
        for p, r, e, d, f, n in zip(
            path.periods, path.revenue, path.ebit, path.da, path.fcf, path.net_income, strict=True
        )
    }
    return {
        "statements": {case: st},
        "schedules": forecast.get("schedules") or {},
        "case_weights": {case: 1.0},
    }


def reverse_dcf(forecast: dict[str, Any], inp: dict[str, Any]) -> dict[str, Any]:
    price = _num(inp["share_price"])
    base = case_paths(forecast).get("base")
    if not price or base is None:
        return {"note": "Needs a share price and a base case."}

    # a first forecast year that is mostly over cannot grow at a different rate any more: hold it
    hold = 0
    end0 = _date(((forecast.get("schedules") or {}).get("base") or {}).get("fy_end"))
    vd = _date(inp.get("valuation_date")) or date.today()
    if end0 is not None and len(base.periods) > 1:
        elapsed = (vd - end0).days / 365.25
        hold = 1 if ELAPSED_YEAR <= elapsed < 1.5 else 0

    def value_at(k: float) -> float | None:
        p = reproject(forecast, "base", growth_scale=k, hold_years=hold)
        return base_value(_with_path(forecast, "base", p), inp) if p else None

    lo, hi = -3.0, 4.0
    v_lo, v_hi = value_at(lo), value_at(hi)
    if v_lo is None or v_hi is None:
        return {"price": price, "note": "Base case cannot be re-projected (no base-year revenue)."}
    if not (v_lo <= price <= v_hi):
        return {
            "price": price,
            "note": "The price is outside what growth alone can explain "
            f"(value ranges {v_lo:,.2f} to {v_hi:,.2f} as growth is scaled from -3x to 4x).",
        }
    for _ in range(80):
        mid = (lo + hi) / 2
        v = value_at(mid)
        if v is None:
            break
        lo, hi = (mid, hi) if v < price else (lo, mid)
    k = (lo + hi) / 2
    implied = reproject(forecast, "base", growth_scale=k, hold_years=hold)
    assert implied is not None
    path = dict(zip(implied.periods, [round(g, 4) for g in implied.growth], strict=True))
    first = list(path.values())[hold]
    held = (
        f" {implied.periods[0]} is {min(elapsed, 1.0):.0%} over at the valuation date, so it keeps its "
        "base-case growth."
        if hold
        else ""
    )
    return {
        "price": price,
        "method": "dcf_perpetuity",
        "implied_growth_scale_vs_base": round(k, 3),
        "implied_growth_path": path,
        "held_periods": list(implied.periods[:hold]),
        "base_growth_path": dict(zip(base.periods, [round(g, 4) for g in base.growth], strict=True)),
        "implied_final_year_revenue_musd": round(implied.revenue[-1]),
        "reading": f"At {price:,.2f} the market implies {implied.periods[hold]} revenue growth of "
        f"{first:+.1%} (base case {base.growth[hold]:+.1%}): the base-case growth path scaled by {k:.2f}x, "
        f"holding base-case margins and the discount rate.{held}",
    }


def _grid(rows: list[float], cols: list[float], fn: Any, rfmt: str, cfmt: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for r in rows:
        out[rfmt.format(r)] = {
            cfmt.format(c): (round(v, 2) if (v := fn(r, c)) is not None else None) for c in cols
        }
    return out


def sensitivities(forecast: dict[str, Any], inp: dict[str, Any]) -> dict[str, Any]:
    rates = wacc_rates(inp)
    w0, spread = rates["wacc"], rates["wacc"] - rates["terminal_wacc"]
    g0 = _num(inp["terminal_growth"]) or 0.0
    x0 = _num(inp["exit_multiple"]) or 0.0
    paths = case_paths(forecast)
    if "base" not in paths:
        return {}
    base = (forecast.get("schedules") or {}).get("base") or {}
    path = paths["base"]
    mid = bool(inp.get("mid_year", True))
    times = timing(
        year_ends(_date(base.get("fy_end")), len(path.periods)),
        _date(inp.get("valuation_date")) or date.today(),
        mid,
    )
    metric = str(inp.get("exit_metric") or "ev_ebit")
    term = terminal_basis(path, forecast, inp)
    x0 = term["exit_multiple"]  # the EV / revenue exit multiple when that is what the exit value rests on

    def dcf_ps(w: float, g: float, x: float, which: str, p: CasePath = path) -> float | None:
        d = dcf(p, w, w - spread, g, x, metric, times, mid, term)
        return per_share(d[which]["ev"], inp)

    waccs = [w0 + s for s in (-0.01, -0.005, 0.0, 0.005, 0.01)]
    out: dict[str, Any] = {
        "wacc_x_terminal_growth": {
            "title": "DCF perpetuity value per share: WACC (rows) x terminal growth (columns), base case",
            "grid": _grid(
                waccs,
                [g0 + s for s in (-0.01, -0.005, 0.0, 0.005, 0.01)],
                lambda w, g: dcf_ps(w, g, x0, "perpetuity"),
                "WACC {:.1%}",
                "g {:.1%}",
            ),
        },
        "exit_multiple_x_wacc": {
            "title": "DCF exit-multiple value per share: exit multiple (rows) x WACC (columns), base case",
            "grid": _grid(
                [max(x0 + s, 0.5) for s in (-4, -2, 0, 2, 4)],
                waccs,
                lambda x, w: dcf_ps(w, g0, x, "exit"),
                "{:.1f}x",
                "WACC {:.1%}",
            ),
        },
    }

    def growth_margin(k: float, dm: float) -> float | None:
        p = reproject(forecast, "base", growth_scale=k, margin_shift=dm)
        if p is None:
            return None
        blended = value_cases(_with_path(forecast, "base", p), inp)["cases"]["base"]["blended"]
        return blended

    if path.base_revenue is not None or (forecast.get("schedules") or {}).get("base"):
        out["growth_x_margin"] = {
            "title": "Blended value per share: revenue growth vs base (rows) x operating margin change "
            "(columns), base case",
            "grid": _grid(
                [0.8, 0.9, 1.0, 1.1, 1.2],
                [-0.02, -0.01, 0.0, 0.01, 0.02],
                growth_margin,
                "growth x{:.1f}",
                "margin {:+.0%}",
            ),
        }
    return out


# ------------------------------------------------------------------ checks, bridge, payload
def _check(name: str, ok: bool, detail: str, overrides: dict[str, str]) -> dict[str, Any]:
    if ok:
        return {"name": name, "status": "pass", "detail": detail}
    reason = (overrides.get(name) or "").strip()
    if reason:
        return {"name": name, "status": "override", "detail": f"{detail} Override: {reason}"}
    return {"name": name, "status": "fail", "detail": detail}


# Stage 5 owns the discount-rate and terminal inputs; these tie them back to the Stage 4 forecast.
COST_OF_DEBT_GAP = 0.03  # WACC pre-tax cost of debt vs the forecast's interest rate on debt
TERMINAL_GROWTH_HEADROOM = 0.005  # terminal growth may exceed the final forecast year's growth by this
TARGET_DCF_GAP = 0.25  # price target vs DCF cross-check


def forecast_driver(forecast: dict[str, Any], driver: str, case: str = "base") -> list[float]:
    """A Stage 4 driver's yearly values for one case, in forecast order (empty if not modelled)."""
    for a in forecast.get("assumptions") or []:
        if a.get("case") == case and a.get("driver") == driver:
            return [float(v) for v in (a.get("values") or {}).values() if isinstance(v, int | float)]
    return []


def consistency_checks(
    inp: dict[str, Any], forecast: dict[str, Any], ov: dict[str, str], dcf_applies: bool = True
) -> list[dict[str, Any]]:
    """Valuation inputs against the forecast they value (skipped for hand-built forecasts).

    The cost of debt only feeds the WACC, so it is not checked when the method choice excludes an
    unlevered DCF (a bank: deposits and debt are its raw material, valued on book and the cost of equity).
    """
    out = []
    debt_rate = forecast_driver(forecast, "debt_rate")
    kd = _num(inp.get("cost_of_debt"))
    if debt_rate and kd is not None and dcf_applies:
        rate, what = debt_rate[0], "Stage 4 interest rate"
        # with a finance arm apart, Stage 4's rate spreads the product business's interest over all debt
        # (erw.engine.captive): the borrowing cost to compare is that interest over the debt it is paid on
        split = ((forecast.get("schedules") or {}).get("base") or {}).get("captive") or {}
        own = split.get("product") or {} if split.get("available") else {}
        own_interest, own_debt = _num(own.get("interest")), _num(own.get("debt"))
        if own_interest and own_debt and own_debt > 0:
            rate = abs(own_interest) / own_debt
            what = f"interest on the debt outside {split.get('label') or 'the finance arm'}"
        gap = abs(kd - rate)
        out.append(
            _check(
                f"Cost of debt within {COST_OF_DEBT_GAP:.0%} of the forecast's interest rate on debt",
                gap <= COST_OF_DEBT_GAP + 1e-9,
                f"WACC pre-tax cost of debt {kd:.1%} vs {what} {rate:.1%} "
                "(marginal vs current borrowing cost).",
                ov,
            )
        )
    growth = forecast_driver(forecast, "revenue_growth")
    g = _num(inp.get("terminal_growth"))
    if growth and g is not None:
        out.append(
            _check(
                "Terminal growth no higher than the forecast's final-year revenue growth",
                g <= growth[-1] + TERMINAL_GROWTH_HEADROOM + 1e-9,
                f"Terminal {g:.1%} vs final forecast year {growth[-1]:.1%}: growth should not speed up "
                "after the explicit forecast.",
                ov,
            )
        )
    return out


def case_order(result: dict[str, Any], pt: dict[str, Any]) -> tuple[bool, str] | None:
    """(upside >= base >= downside, what was compared) on each case's price target, else its blended value.
    None with fewer than two of the three cases. A bull case below base usually means only the base case
    was edited at Stage 4 and the other cases still hold their starting assumptions."""
    pt_cases = pt.get("cases") or {}
    vals: dict[str, float] = {}
    for c in ("upside", "base", "downside"):
        t = (pt_cases.get(c) or {}).get("target")
        v = t if t is not None else (result["cases"].get(c) or {}).get("blended")
        if isinstance(v, int | float):
            vals[c] = float(v)
    if "base" not in vals or len(vals) < 2:
        return None
    ok = vals.get("upside", vals["base"]) >= vals["base"] >= vals.get("downside", vals["base"])
    shown = ", ".join(
        f"{n} {vals[c]:,.2f}"
        for c, n in (("upside", "bull"), ("base", "base"), ("downside", "bear"))
        if c in vals
    )
    return ok, shown + (
        "."
        if ok
        else ". The cases are out of order: check that the upside and downside assumptions at Stage 4 were "
        "updated along with the base case."
    )


SHARE_TIE_CHECK = "Model share count ties to the market cap used in enterprise value"
SHARE_TIE_RANGE = (
    0.75,
    1.34,
)  # buybacks and issuance since the base year fit; a split or a wrong unit does not


def share_count_tie(inp: dict[str, Any], forecast: dict[str, Any]) -> tuple[bool, str] | None:
    """Whether the forecast's diluted shares (EPS, NTM multiples) and the equity bridge's (market cap,
    enterprise value) are on the same share basis: (ok, sentence), or None when either is missing.

    They differ by buybacks and issuance since the base year. A gap of a third or more is a stock split
    applied to one and not the other (Stage 3 restates filed share counts: erw.ingest.share_splits), or a
    share count typed in the wrong unit: EPS and the multiples would be off by that factor."""
    base = (forecast.get("schedules") or {}).get("base") or {}
    model, bridge = _num(base.get("diluted_shares")), _num((inp.get("bridge") or {}).get("diluted_shares"))
    if not model or not bridge or model <= 0 or bridge <= 0:
        return None
    ratio = bridge / model
    price = _num(inp.get("share_price"))
    caps = (
        f" At ${price:,.2f} a share that is a market cap of ${model * price:,.0f}M on the model's count "
        f"against ${bridge * price:,.0f}M in the bridge."
        if price
        else ""
    )
    text = (
        f"Model (Stage 4 base year {base.get('label', '')}): {model:,.1f}M diluted shares; equity bridge: "
        f"{bridge:,.1f}M ({ratio:.2f}x).{caps}"
    )
    ok = SHARE_TIE_RANGE[0] <= ratio <= SHARE_TIE_RANGE[1]
    if not ok:
        text += (
            " The two are on different share bases: most likely a stock split the forecast does not reflect, "
            "or a share count in the wrong unit. EPS and the per-share values are off by that factor until "
            "they agree. For a split, in this order: run the Stage 3 agent and accept the share-basis "
            "suggestion (skip this if Stage 3 already lists the split); take a new draft of Stage 4, run its "
            "agent and accept the base year; then a new draft of Stage 5."
        )
    return ok, text


def checks(result: dict[str, Any], inp: dict[str, Any], forecast: dict[str, Any]) -> list[dict[str, Any]]:
    ov = {str(k): str(v) for k, v in (inp.get("check_overrides") or {}).items()}
    rates = result["rates"]
    g = _num(inp["terminal_growth"]) or 0.0
    xm = _num(inp["exit_multiple"]) or 0.0
    base = result["cases"].get("base")
    out = []
    dcf_applies = mt.applies(inp.get("method"), "dcf")
    if base and not dcf_applies:
        out.append(
            _check(
                "DCF checks",
                True,
                "Not applicable: the method choice excludes an unlevered DCF for this business "
                "(shown for reference only).",
                ov,
            )
        )
    elif base:
        status = result.get("dcf_status") or {"usable": True, "reasons": [], "notes": []}
        out.append(
            _check(
                "General DCF rests on a usable terminal value and discount rate",
                bool(status["usable"]),
                " ".join(status["reasons"])
                or " ".join(status["notes"])
                or "The terminal value rests on the forecast's own terminal year.",
                ov,
            )
        )
        term = base.get("terminal") or {}
        xm = _num(term.get("exit_multiple")) or xm
    has_g = bool(base) and dcf_applies and math.isfinite(base["dcf"]["perpetuity"]["ev"])
    has_x = bool(base) and dcf_applies and math.isfinite(base["dcf"]["exit"]["ev"])
    if base and has_g:
        tv = base["dcf"]["perpetuity"]["tv_share"]
        out.append(
            _check(
                f"Terminal value share of EV below {TV_SHARE_LIMIT:.0%}",
                math.isfinite(tv) and tv < TV_SHARE_LIMIT,
                f"Base perpetuity: {tv:.0%}" if math.isfinite(tv) else "Not computable: no perpetuity value.",
                ov,
            )
        )
    if base and has_g and has_x:
        imp = base["dcf"]["perpetuity"]["implied_exit_multiple"]
        gap = abs(imp / xm - 1) if xm and math.isfinite(imp) else math.inf
        out.append(
            _check(
                f"Perpetuity-implied exit multiple within {EXIT_GAP_LIMIT:.0%} of the exit assumption",
                gap <= EXIT_GAP_LIMIT,
                f"Implied {imp:.1f}x vs {xm:.1f}x assumed ({gap:.0%} apart)."
                if math.isfinite(gap)
                else "Not computable.",
                ov,
            )
        )
    if base and has_x:
        ig = base["dcf"]["exit"]["implied_growth"]
        out.append(
            _check(
                "Exit multiple implies a sustainable growth rate (below terminal WACC, at most 6%)",
                math.isfinite(ig) and ig < min(rates["terminal_wacc"], 0.06),
                f"Exit {xm:.1f}x implies perpetual growth of {ig:.1%}."
                if math.isfinite(ig)
                else "Not computable.",
                ov,
            )
        )
    if not base:
        out.append(_check("Base case present in the forecast", False, "No base case in Stage 4.", ov))
    pt = result.get("price_target") or {}
    dcf_x = next((c for c in pt.get("cross_checks") or [] if c.get("method") == "dcf"), None)
    if pt.get("target") and dcf_x and dcf_x.get("value") and dcf_applies:
        gap = pt["target"] / dcf_x["value"] - 1
        out.append(
            _check(
                f"Price target within {TARGET_DCF_GAP:.0%} of the DCF cross-check",
                abs(gap) <= TARGET_DCF_GAP,
                f"Target {pt['target']:,.2f} vs DCF {dcf_x['value']:,.2f} ({gap:+.0%}). A wider gap needs a "
                "reason (e.g. the multiple prices growth beyond the forecast).",
                ov,
            )
        )
    src = pt.get("multiple_source") or {}
    ws0 = pt.get("weights") or []
    in_target = not ws0 or any(w.get("method") == pt["method"] for w in ws0)
    if src and pt.get("target") is not None and in_target:
        out.append(
            _check(
                "Target multiple comes from a source independent of the DCF",
                bool(src.get("independent")),
                f"{pt.get('multiple') or 0:.1f}x: {src.get('name')}"
                + (f" ({src['text']})" if src.get("text") else "")
                + ". "
                + (
                    ""
                    if src.get("independent")
                    else "Independent sources, in order: forward peer multiples from a terminal export, "
                    "the brokers' target multiples in uploaded notes, the company's own historical range, "
                    "trailing peer multiples. " + str(pt.get("independence_note") or "")
                ),
                ov,
            )
        )
    if pt.get("weights"):
        ws = pt["weights"]
        blended = sum(float(w["weight"]) * float(w["value"]) for w in ws)
        ok = bool(pt.get("target")) and abs(blended - pt["target"]) <= 0.005 * abs(pt["target"]) + 0.01
        out.append(
            _check(
                "Price target equals its weighted methods",
                ok,
                " + ".join(f"{w['weight']:.0%} x {w['value']:,.2f} ({w['label']})" for w in ws)
                + f" = {blended:,.2f}; target {pt.get('target') or 0:,.2f}.",
                ov,
            )
        )
    sd = ((result.get("saas") or {}).get("dcf") or {}).get("base") or {}
    if sd.get("per_share") is not None:
        # SBC counted exactly once: deducted from FCF on today's shares, or added back with new shares
        once = (sd["treatment"] == "deduct" and not sd.get("new_shares")) or (
            sd["treatment"] == "dilute" and (sd.get("new_shares") or 0) > 0
        )
        out.append(_check("SaaS DCF counts SBC once", once, sd.get("sbc_note", ""), ov))
    order = case_order(result, pt)
    if order:
        out.append(_check("Bull case above base, base above bear", order[0], order[1], ov))
    if pt.get("method") and pt.get("multiple") is not None:
        out.append(
            _check(
                "Target multiple has a written justification",
                bool(str((inp.get("target") or {}).get("justification") or "").strip()),
                "Say why this multiple: history, peers, growth (see the justification panel).",
                ov,
            )
        )
    tie = share_count_tie(inp, forecast)
    if tie:
        out.append(_check(SHARE_TIE_CHECK, tie[0], tie[1], ov))
    splits = share_splits.splits_of(((forecast.get("schedules") or {}).get("base") or {}).get("share_basis"))
    if splits and isinstance(inp.get("share_price"), dict):
        stale = share_splits.price_mismatch(splits, inp["share_price"])
        out.append(
            _check(
                "Share price is from after the latest stock split",
                not stale,
                stale or "The price and the share count are on today's share basis.",
                ov,
            )
        )
    out.append(
        _check(
            "Terminal growth below terminal WACC",
            g < rates["terminal_wacc"],
            f"{g:.1%} vs {rates['terminal_wacc']:.1%}.",
            ov,
        )
    )
    out += consistency_checks(inp, forecast, ov, dcf_applies)
    total = sum(_num(v) or 0.0 for v in (inp.get("method_weights") or {}).values())
    out.append(
        _check("Method weights sum to 100%", abs(total - 1) < 1e-6, f"Weights sum to {total:.0%}.", ov)
    )
    missing = [c for c, v in result["cases"].items() if v["weights"] and v["blended"] is None]
    out.append(
        _check(
            "Every weighted method is computable",
            not missing,
            "All weighted methods have a value."
            if not missing
            else f"Missing values in: {', '.join(missing)} (e.g. comps weighted but no peers).",
            ov,
        )
    )
    cw = sum((forecast.get("case_weights") or {}).values()) if forecast.get("case_weights") else 1.0
    out.append(_check("Case weights (Stage 4) sum to 100%", abs(cw - 1) < 1e-6, f"Sum {cw:.0%}.", ov))
    price = _num(inp["share_price"])
    sp = inp["share_price"] if isinstance(inp["share_price"], dict) else {}
    out.append(
        _check(
            "Share price has a date and a source",
            bool(price and sp.get("date") and sp.get("source")),
            f"Price {price:,.2f} as of {sp.get('date') or '?'} ({sp.get('source') or 'no source'})."
            if price
            else "No share price entered.",
            ov,
        )
    )
    # without a DCF only the cost of equity and terminal growth value the shares (justified P/B, residual
    # income): the cost of debt, the debt shield's tax rate and the exit multiple feed nothing
    needed = (
        (*WACC_KEYS, "terminal_growth", "exit_multiple") if dcf_applies else (*EQUITY_KEYS, "terminal_growth")
    )
    unsourced = [
        k
        for k in needed
        if not str((inp.get(k) or {}).get("source", "")).strip()
        or str((inp.get(k) or {}).get("source", "")).startswith(DEFAULT_SOURCE_PREFIX)
    ]
    out.append(
        _check(
            "Every discount-rate and terminal input has its own source",
            not unsourced,
            "All sourced." if not unsourced else f"Still on defaults: {', '.join(unsourced)}.",
            ov,
        )
    )
    if (inp.get("method_weights") or {}).get("comps"):
        n = (base or {}).get("comps", {}).get("n", 0)
        out.append(_check("Comparable companies: at least 3 peers", n >= 3, f"{n} peer multiple(s).", ov))
    if base:
        d, items = base["dcf"], bridge_items(inp)
        which = "perpetuity" if base["values"]["dcf_perpetuity"] is not None else "exit"
        ev = d[which]["ev"]
        shares = _num(inp["bridge"].get("diluted_shares"))
        ps = base["values"]["dcf_perpetuity" if which == "perpetuity" else "dcf_exit_multiple"]
        if not math.isfinite(ev):
            out.append(
                _check(
                    "Equity bridge reconciles (EV + net cash items = equity value per share)",
                    True,
                    "Not applicable: the general DCF has no enterprise value to bridge (see its check).",
                    ov,
                )
            )
        else:
            eq = equity_value(ev, items)
            ok = shares is not None and ps is not None and abs(eq / shares - ps) < 1e-6
            out.append(
                _check(
                    "Equity bridge reconciles (EV + net cash items = equity value per share)",
                    ok,
                    f"EV {ev:,.0f} -> equity {eq:,.0f} / {shares or 0:,.0f} shares."
                    if shares
                    else "Diluted share count missing.",
                    ov,
                )
            )
    return out


def bridge_steps(
    prev_forecast: dict[str, Any] | None,
    prev_inputs: dict[str, Any] | None,
    cur_forecast: dict[str, Any],
    cur_inputs: dict[str, Any],
    prev_weighted: float | None = None,
    prev_label: str = "previous",
) -> list[dict[str, Any]]:
    """Value bridge from the previous valuation to this one, swapping inputs one group at a time."""
    cur = value_cases(cur_forecast, cur_inputs)["weighted"]
    if prev_forecast is None or not prev_inputs:
        if prev_weighted is None:
            return [{"step": "First valuation for this company", "value": cur}]
        return [
            {"step": f"Previous ({prev_label})", "value": prev_weighted, "kind": "total"},
            {
                "step": "Change (not attributable: the previous version has no engine inputs)",
                "delta": (cur or 0) - prev_weighted,
            },
            {"step": "This valuation", "value": cur, "kind": "total"},
        ]
    prev_full = merge_inputs(
        prev_inputs, (prev_forecast.get("schedules") or {}).get("base"), prev_forecast.get("discount_inputs")
    )
    cur_full = cur_inputs
    stages = [
        ("Forecast (Stage 4)", lambda i: (cur_forecast, i)),
        (
            "Discount rate",
            lambda i: (
                cur_forecast,
                {
                    **i,
                    **{k: cur_full[k] for k in (*WACC_KEYS, *OPTIONAL_RATE_KEYS)},
                    "share_price": cur_full["share_price"],
                },
            ),
        ),
        ("Terminal assumptions", lambda i: (cur_forecast, {**i, **{k: cur_full[k] for k in TERMINAL_KEYS}})),
        ("Bridge, shares, method weights and comps", lambda i: (cur_forecast, cur_full)),
    ]
    steps: list[dict[str, Any]] = []
    prev_val = value_cases(prev_forecast, prev_full)["weighted"]
    steps.append({"step": f"Previous ({prev_label})", "value": prev_val, "kind": "total"})
    running_inputs, last = prev_full, prev_val
    for name, fn in stages:
        f, running_inputs = fn(running_inputs)
        v = value_cases(f, running_inputs)["weighted"]
        steps.append({"step": name, "delta": (v - last) if v is not None and last is not None else None})
        last = v
    steps.append({"step": "This valuation", "value": cur, "kind": "total"})
    return steps


# ------------------------------------------------------------------ broker-style price target
ELAPSED_YEAR = 0.75  # share of the first forecast year gone at which the reverse DCF stops flexing it
MIN_PEERS_FOR_MEDIAN = 3  # fewer peers with a multiple: the median is shown, never used automatically


def _dcf_value(result: dict[str, Any]) -> float | None:
    if not (result.get("dcf_status") or {"usable": True})["usable"]:
        return None  # a DCF that fails its own checks is not a cross-check
    base = result["cases"].get("base") or {}
    vals = base.get("values") or {}
    v = base.get("blended") if base.get("blended") is not None else vals.get("dcf_perpetuity")
    return float(v) if isinstance(v, int | float) else None


def price_target_block(
    forecast: dict[str, Any], inp: dict[str, Any], result: dict[str, Any]
) -> dict[str, Any]:
    """Primary-method price target per case, probability-weighted, with cross-checks and the multiples
    that justify it (DCF-implied, current). Empty when no target method is set."""
    t = inp.get("target") or {}
    choice = inp.get("method") or {}
    method = t.get("method") or (choice.get("primary") or {}).get("method")
    if not method:
        return {}
    vd = _date(inp.get("valuation_date")) or date.today()
    horizon = int(_num(t.get("horizon_months")) or 12)
    add_div = t.get("add_dividends")
    rates = result["rates"]
    ke, g = rates["cost_of_equity"], _num(inp["terminal_growth"]) or 0.0
    price = _num(inp["share_price"])
    ind = inp.get("industry") or {}
    out: dict[str, Any] = {"method": method, "label": mt.METHODS.get(method, (method,))[0]}
    dcf_v = _dcf_value(result)
    saas = result.get("saas") or {}
    saas_note = str((((saas.get("dcf") or {}).get("base")) or {}).get("note") or "")
    if sv.dcf_value(saas) is not None:
        dcf_v = sv.dcf_value(saas)  # software: the SaaS DCF (SBC counted once, growth faded)
    elif saas_note:
        dcf_v = None  # the SaaS DCF waits for an input (a terminal margin): no general DCF stands in for it
    multiple = _num(t.get("multiple"))
    if method in mt.MULTIPLE_METHODS:
        out.update(tg.price_target(forecast, inp, method, multiple, "base", vd, horizon, add_div))
        if method == "ev_sales" and choice.get("stage"):
            out["label"] = "EV/NTM revenue"  # software: revenue 12 months forward, against growth
        out["dcf_implied_multiple"] = tg.implied_multiple(dcf_v, forecast, inp, method, vd, horizon)
        out["current_multiple"] = tg.current_multiple(price, forecast, inp, method, vd)
        src = multiple_source(t, multiple, out["dcf_implied_multiple"])
        if src:
            out["multiple_source"] = src
            if src["kind"] == "dcf_implied":
                out["label"] = f"{out['label']} (DCF-implied multiple)"
        if method in ("p_b", "p_tbv"):
            s = tg.series(forecast)
            roe = None
            book = "tce" if method == "p_tbv" else "equity"  # P/TBV: return on tangible common equity
            if s and len(s["net_income"]) > 1 and s["net_income"][1] is not None and s[book][0]:
                roe = s["net_income"][1] / s[book][0]
            out["roe_fwd"] = roe
            out["return_label"] = "ROTCE" if method == "p_tbv" else "ROE"
            out["justified_pb"] = tg.justified_pb(roe, ke, g)
            rd = _num(ind.get("reserve_development"))
            if rd and roe is not None and s and s["equity"][0]:
                # a reserve release (favourable development) is not repeatable: strip it, after tax
                after_tax = rd * (1 - (_num(inp.get("tax_rate")) or 0.0))
                under = roe - after_tax / s["equity"][0]
                out["roe_underlying"] = under
                out["justified_pb_reported"] = out["justified_pb"]
                out["justified_pb"] = tg.justified_pb(under, ke, g)
                out["roe_note"] = (
                    f"Underlying ROE {under:.1%} strips ${rd:,.0f}M of prior-year reserve development "
                    f"(after tax) from the forecast {roe:.1%}; the justified P/B uses the underlying ROE."
                )
            xc = tg.excess_capital(ind)
            if xc is not None:
                out["capital_note"] = (
                    f"Excess capital ${xc:,.0f}M (CET1 {_num(ind.get('cet1_ratio')):.1%} vs target "
                    f"{_num(ind.get('cet1_target')):.1%}) is valued at face value; the multiple applies "
                    "to the rest of book."
                    if xc > 0
                    else f"CET1 is ${-xc:,.0f}M short of the target ratio: no excess capital is added, and "
                    "rebuilding capital would hold back buybacks and dividends."
                )
        cases: dict[str, Any] = {}
        # a forecast without free cash flow (the bank template) has no DCF cases: price the model's cases
        stmts = forecast.get("statements") or {}
        listed_cases = list(result["cases"]) or [c for c in CASES if c in stmts]
        base_j = out.get("justified_pb") if method in ("p_b", "p_tbv") else None
        for case in listed_cases:
            typed = _num((t.get("case_multiples") or {}).get(case))
            x = typed or multiple
            note = ""
            if typed is None and multiple and base_j and case != "base":
                # book-value methods: a case's multiple moves with the return it earns (its justified
                # multiple), keeping the analyst's premium or discount to the base case's justified one
                cj = tg.justified_pb(_case_return(forecast, case, method), ke, g)
                if cj and cj > 0:
                    x = multiple * cj / base_j
                    note = (
                        f"{multiple:.2f}x scaled by the case's justified multiple "
                        f"({cj:.2f}x vs {base_j:.2f}x)"
                    )
            elif typed is None and multiple and case != "base":
                x, note = case_multiple(t, method, multiple, case)
            c = tg.price_target(forecast, inp, method, x, case, vd, horizon, add_div)
            cases[case] = {"multiple": x, "metric": c.get("metric_ntm_at_target"), "target": c.get("target")}
            if note:
                cases[case]["multiple_note"] = note
        out["cases"] = cases
    elif method == "residual_income":
        ri = tg.residual_income(forecast, ke, g)
        out.update(target=ri.get("per_share"), detail=ri)
    elif method == "nav":
        nv = tg.nav(forecast, inp, _num(ind.get("cap_rate")), "base", vd)
        out.update(target=nv.get("per_share"), detail=nv)
    xs: list[dict[str, Any]] = []
    medians = t.get("peer_medians") or {}
    listed = list(choice.get("cross_checks") or [])
    if not any(c.get("method") == "dcf" for c in listed) and mt.applies(choice, "dcf"):
        listed.append({"method": "dcf", "label": "DCF (cross-check)", "reason": "Intrinsic value check."})
    for c in listed:
        m = c.get("method")
        if m == method:
            continue
        row: dict[str, Any] = {
            "method": m,
            "label": c.get("label") or mt.METHODS.get(m, (m,))[0],
            "reason": c.get("reason", ""),
        }
        if m == "dcf":
            row["value"] = dcf_v
            if sv.dcf_value(saas) is not None:
                row["label"] = "DCF (SBC as a cost" + (
                    ", growth faded)" if saas["dcf"]["base"].get("fade_years") else ")"
                )
                row["note"] = saas["dcf"]["base"].get("sbc_note", "")
            elif saas_note:
                row["note"] = saas_note
            elif dcf_v is None:
                st = result.get("dcf_status") or {}
                row["note"] = "Left out: " + (
                    " ".join(st.get("reasons") or []) or "the general DCF has no value for the base case."
                )
            elif (result.get("dcf_status") or {}).get("notes"):
                row["note"] = " ".join(result["dcf_status"]["notes"])
        elif m == "residual_income":
            row["value"] = tg.residual_income(forecast, ke, g).get("per_share")
        elif m == "nav":
            nv = tg.nav(forecast, inp, _num(ind.get("cap_rate")), "base", vd)
            row["value"], row["note"] = nv.get("per_share"), nv.get("note", nv.get("noi_basis", ""))
        elif m == "sotp":
            sp = tg.sotp(inp.get("sotp") or [], forecast, inp, vd)
            row["value"], row["note"] = sp.get("per_share"), sp.get("note", "")
        elif m in mt.MULTIPLE_METHODS:
            x = _num((t.get("cross_multiples") or {}).get(m))
            pm = medians.get(m) or {}
            n_peers = int(_num(pm.get("n")) or 0)
            bm = (t.get("broker_multiples") or {}).get(m) or {}
            forward = pm.get("basis", "forward") != "trailing"
            if x is None and m == "p_b" and method == "p_tbv":
                # the bank's reported-book check: justified P/B on forward ROE, like the primary on ROTCE
                sb = tg.series(forecast)
                if sb and len(sb["net_income"]) > 1 and sb["net_income"][1] is not None and sb["equity"][0]:
                    roe_b = sb["net_income"][1] / sb["equity"][0]
                    x = tg.justified_pb(roe_b, ke, g)
                    if x is not None and x > 0:
                        row["multiple_source"] = "justified"
                        row["note"] = (
                            f"Justified {x:.2f}x on forward ROE {roe_b:.1%}. Type one to replace it."
                        )
                    else:
                        x = None
            if row.get("multiple_source") == "justified":
                pass
            elif x is not None:
                row["multiple_source"] = "entered"
            elif _num(bm.get("median")) and not (
                forward and _num(pm.get("median")) and n_peers >= MIN_PEERS_FOR_MEDIAN
            ):
                # no usable forward peer median: the multiple the brokers put on the same metric
                x = _num(bm.get("median"))
                row["multiple_source"] = "broker median"
                names = ", ".join(
                    f"{b.get('broker')} {b.get('multiple'):.1f}x" for b in (bm.get("brokers") or [])[:4]
                )
                row["note"] = (
                    f"{x:.1f}x: median of the brokers' target multiples ({names}). Type one to replace it."
                )
            elif not forward and _num(pm.get("median")):
                row["peer_median"] = _num(pm.get("median"))
                row["peer_median_trailing"] = True
            elif _num(pm.get("median")) and n_peers >= MIN_PEERS_FOR_MEDIAN:
                x = _num(pm.get("median"))
                row["multiple_source"] = "peer median"
                row["note"] = (
                    f"{x:.1f}x: median of {n_peers} peers ({pm.get('source') or 'peer comps'}). "
                    "Type a multiple to replace it."
                )
            elif _num(pm.get("median")):
                row["peer_median"] = _num(pm.get("median"))
            if x is not None:
                row["multiple"] = x
                pt = tg.price_target(forecast, inp, m, x, "base", vd, horizon, add_div)
                row["value"] = pt.get("target")
                if pt.get("earnings_basis"):
                    row["earnings_basis"] = pt["earnings_basis"]
                    row["label"] = pt.get("label") or row.get("label")
                elif pt.get("metric") == "fcf_pre_sbc":
                    row["label"] = pt.get("label") or row.get("label")
            else:
                row["note"] = (
                    f"Enter a multiple for this cross-check (the peer median {row['peer_median']:.1f}x is on "
                    "trailing results: shown, not applied to a forward metric)."
                    if row.get("peer_median_trailing")
                    else f"Enter a multiple for this cross-check (only {n_peers} peers have one, median "
                    f"{row['peer_median']:.1f}x: too few to use automatically)."
                    if row.get("peer_median")
                    else "Enter a multiple for this cross-check (no peer multiples to take a median from)."
                )
            row["current_multiple"] = tg.current_multiple(price, forecast, inp, m, vd)
            row["dcf_implied_multiple"] = tg.implied_multiple(dcf_v, forecast, inp, m, vd, horizon)
        xs.append(row)
    if mt.applies(choice, "p_b") or method in ("p_b", "p_tbv"):
        for key, m, label, what, ret in (
            ("tangible_book", "p_tbv", "P/TBV against ROTCE", "goodwill and intangibles", "ROTCE"),
            ("book_ex_aoci", "p_b_ex_aoci", "P/B excluding AOCI", "AOCI", "ROE excluding AOCI"),
        ):
            book0 = _num(ind.get(key))
            if not book0 or m == method or any(r.get("method") == m for r in xs):
                continue  # P/TBV already priced from the bank forecast
            adj = 0.0
            if key == "book_ex_aoci" and _num(ind.get("reserve_development")):
                adj = (_num(ind.get("reserve_development")) or 0.0) * (1 - (_num(inp.get("tax_rate")) or 0.0))
            ab = tg.adjusted_book(forecast, inp, book0, ke, g, adj, vd, horizon, add_div)
            row = {
                "method": m,
                "label": label,
                "reason": f"Book value without {what}, against the return earned on it.",
                "value": ab.get("value"),
                "multiple": ab.get("multiple"),
                "multiple_source": "justified",
                "detail": ab,
            }
            if ab.get("value") is not None:
                row["note"] = (
                    f"Justified {ab['multiple']:.2f}x on {ret} {ab['return']:.1%}; "
                    f"${ab['per_share_at_target']:,.2f} a share at the target date ({what} held flat)."
                )
                if price and ab.get("per_share_now"):
                    row["current_multiple"] = price / ab["per_share_now"]
            else:
                row["note"] = ab.get("note", "")
            xs.append(row)
    out["cross_checks"] = xs
    weights = {str(k): _num(v) or 0.0 for k, v in (t.get("weights") or {}).items() if (_num(v) or 0.0) > 0}
    if weights and out.get("cases"):
        _blend(out, weights, forecast, inp, result, vd, horizon, add_div)
    cw = result.get("case_weights") or {
        str(k): _num(v) or 0.0 for k, v in (forecast.get("case_weights") or {}).items()
    }
    present = {c: v["target"] for c, v in (out.get("cases") or {}).items() if v.get("target") is not None}
    tot = sum(cw.get(c, 0.0) for c in present)
    if present and tot:
        out["probability_weighted"] = sum(v * cw.get(c, 0.0) for c, v in present.items()) / tot
    if out.get("target") is not None and price:
        out["upside"] = out["target"] / price - 1
        out["price"] = price
    _independence(out)
    return out


# Where a target multiple came from. Everything but "dcf_implied" is evidence from outside the DCF; a
# DCF-implied multiple is the DCF's own value restated, and "unrecorded" is a multiple nobody has sourced.
MULTIPLE_SOURCES = {
    "regression": "peers' forward multiple against growth (regression)",
    "peer_forward": "forward peer median",
    "broker": "brokers' target multiples",
    "own_history": "the company's own historical range (trailing)",
    "peer_trailing": "trailing peer median",
    "justified": "justified multiple from the return on book",
    "dcf_implied": "DCF-implied",
    "analyst": "analyst's justification",
    "unrecorded": "no source recorded",
}


def multiple_source(t: dict[str, Any], multiple: float | None, implied: Any = None) -> dict[str, Any]:
    """``{kind, name, text, independent}`` for the target multiple. ``inputs.target.multiple_source`` (set
    with the multiple by whoever proposed it) holds only while the multiple is the one it was recorded for:
    a multiple the analyst then changes is theirs (their written justification), or has no recorded source.
    A multiple equal to the one the DCF implies is DCF-implied whatever else is recorded as missing."""
    if multiple is None:
        return {}
    raw = t.get("multiple_source")
    rec: dict[str, Any] = raw if isinstance(raw, dict) else {}
    rv = _num(rec.get("value"))
    just = str(t.get("justification") or "").strip()
    kind, text = "unrecorded", ""
    if rec.get("kind") in MULTIPLE_SOURCES and rv is not None and abs(rv - multiple) <= 0.051:
        kind, text = str(rec["kind"]), str(rec.get("text") or "")
    if kind in ("unrecorded", "dcf_implied") and just:
        kind, text = "analyst", just
    elif kind == "unrecorded":
        iv = _num(implied)
        if iv and abs(multiple / iv - 1) <= 0.01:
            kind, text = "dcf_implied", f"equal to the multiple the base-case DCF implies ({iv:.1f}x)"
        else:
            text = (
                "nothing records where this multiple came from: run the agent for a sourced one, or write "
                "the justification"
            )
    return {
        "kind": kind,
        "name": MULTIPLE_SOURCES[kind],
        "text": text,
        "independent": kind not in ("dcf_implied", "unrecorded"),
    }


def _independence(out: dict[str, Any]) -> None:
    """How much of the target rests on something other than the DCF: ``independent_weight``, ``dcf_only``
    and a sentence (``independence_note``). A method priced at a DCF-implied multiple counts as the DCF."""
    if out.get("target") is None:
        return
    method = out.get("method")
    derived = (out.get("multiple_source") or {}).get("kind") == "dcf_implied"
    ws = out.get("weights") or []
    if ws:
        indep = 0.0
        for w in ws:
            if w.get("method") == method and derived:
                w["dcf_derived"] = True
            elif w.get("method") != "dcf":
                indep += float(w.get("weight") or 0.0)
    else:
        indep = 0.0 if derived or method == "dcf" else 1.0
    out["independent_weight"] = indep
    out["dcf_only"] = indep <= 1e-9
    if derived:
        x = _num(out.get("multiple"))
        lead = (
            f"The {x:.1f}x is the multiple the DCF itself implies, so this method restates the DCF: it is "
            "not an independent method. "
            if x is not None
            else ""
        )
        out["independence_note"] = lead + (
            "The price target is in effect 100% DCF."
            if out["dcf_only"]
            else f"Only {indep:.0%} of the price target rests on evidence from outside the DCF."
        )
    elif out["dcf_only"]:
        out["independence_note"] = "The price target is the DCF alone: no multiple-based method is weighted."


def case_multiple(t: dict[str, Any], method: str, multiple: float, case: str) -> tuple[float, str]:
    """(the multiple a case is priced at, where the change comes from). A bad outcome usually brings a lower
    multiple too: ``inputs.target.multiple_source.cases`` holds, per method, how far the multiple has moved
    in the company's own history, across its peers or between brokers (erw.engine.comps.case_factors). No
    recorded range: every case keeps the base multiple, and nothing is assumed."""
    raw = t.get("multiple_source")
    cases = (raw.get("cases") if isinstance(raw, dict) else None) or {}
    f = (cases.get(method) or {}).get(case) or {}
    k = _num(f.get("factor"))
    if case == "base" or k is None or k <= 0:
        return multiple, ""
    return multiple * k, f"{multiple:.1f}x times {k:.2f}: {f.get('text') or 'recorded range'}"


def _blend(
    out: dict[str, Any],
    weights: dict[str, float],
    forecast: dict[str, Any],
    inp: dict[str, Any],
    result: dict[str, Any],
    vd: date,
    horizon: int,
    add_div: Any,
) -> None:
    """The price target as the weighted sum of its methods (``inputs.target.weights``), per case: the
    primary at its case multiple, each weighted cross-check at its multiple on the case's forecast, the DCF
    of the case. A weighted method without a value is left out and the rest re-weighted, and the note says
    so. ``primary_target`` keeps the primary method's own value."""
    method = out["method"]
    saas = result.get("saas") or {}
    xrows = {r.get("method"): r for r in out.get("cross_checks") or []}
    rows: list[dict[str, Any]] = []
    missing: list[str] = []
    for m, w in weights.items():
        per_case: dict[str, float | None] = {}
        for case, c in out["cases"].items():
            if m == method:
                per_case[case] = c.get("target")
            elif m == "dcf":
                v = sv.dcf_value(saas, case)
                waits = (((saas.get("dcf") or {}).get(case)) or {}).get("note")  # e.g. no terminal margin
                if v is None and not waits and not saas and (result.get("dcf_status") or {}).get("usable"):
                    # no industry template with a DCF of its own: the general DCF, when it passes its checks
                    cv = result["cases"].get(case) or {}
                    v = cv.get("blended")
                    if v is None:
                        v = (cv.get("values") or {}).get("dcf_perpetuity")
                per_case[case] = v
            elif m in mt.MULTIPLE_METHODS and _num((xrows.get(m) or {}).get("multiple")) is not None:
                x, _ = case_multiple(inp.get("target") or {}, m, float(xrows[m]["multiple"]), case)
                per_case[case] = tg.price_target(forecast, inp, m, x, case, vd, horizon, add_div).get(
                    "target"
                )
            else:
                per_case[case] = None
        if per_case.get("base") is None:
            missing.append(mt.METHODS.get(m, (m,))[0])
            continue
        label = (out.get("label") if m == method else (xrows.get(m) or {}).get("label")) or mt.METHODS[m][0]
        rows.append({"method": m, "label": label, "weight": w, "values": per_case})
    tot = sum(r["weight"] for r in rows)
    if not rows or not tot:
        out["weights_note"] = "No weighted method has a value: the price target is the primary method's."
        return
    out["primary_target"] = out.get("target")
    for case, c in out["cases"].items():
        used = [(r["weight"], r["values"].get(case)) for r in rows if r["values"].get(case) is not None]
        wsum = sum(w for w, _ in used)
        c["primary_target"] = c.get("target")
        c["target"] = sum(w * v for w, v in used) / wsum if wsum else None  # type: ignore[operator]
    out["target"] = out["cases"].get("base", {}).get("target")
    out["weights"] = [
        {
            "method": r["method"],
            "label": r["label"],
            "weight": r["weight"] / tot,
            "value": r["values"]["base"],
        }
        for r in rows
    ]
    out["weights_note"] = (
        "Price target = "
        + " + ".join(f"{r['weight'] / tot:.0%} {r['label']}" for r in rows)
        + (f". Left out (no value yet): {', '.join(missing)}; the rest re-weighted." if missing else ".")
    )


def _case_return(forecast: dict[str, Any], case: str, method: str) -> float | None:
    """A case's first forecast-year return on opening book: ROTCE for P/TBV, ROE for P/B."""
    s = tg.series(forecast, case)
    book = "tce" if method == "p_tbv" else "equity"
    if not s or len(s["net_income"]) < 2 or s["net_income"][1] is None or not s[book][0]:
        return None
    return float(s["net_income"][1]) / float(s[book][0])


def method_rows(pt: dict[str, Any]) -> list[dict[str, Any]]:
    """Football-field rows per method (kind "method"): the primary target (range across cases) and each
    cross-check with a value."""
    rows = []
    cases = [v.get("target") for v in (pt.get("cases") or {}).values() if v.get("target") is not None]
    if pt.get("target") is not None:
        rows.append(
            {
                "kind": "method",
                "case": "price target",
                "method": pt.get("method"),
                "label": "Price target: " + str(pt.get("label", "")),
                "mid": _round(pt["target"]),
                "low": _round(min(cases)) if cases else None,
                "high": _round(max(cases)) if cases else None,
                "blended": _round(pt["target"]),
            }
        )
    for c in pt.get("cross_checks") or []:
        if c.get("value") is not None:
            rows.append(
                {
                    "kind": "method",
                    "case": "cross-check",
                    "method": c.get("method"),
                    "label": c.get("label"),
                    "mid": _round(c["value"]),
                    "blended": _round(c["value"]),
                }
            )
    return rows


def compute(
    forecast: dict[str, Any], inputs: dict[str, Any] | None = None, previous: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Stage 5 payload from a Stage 4 forecast and the analyst's inputs.

    ``previous``: ``{"forecast", "valuation", "label"}`` of the last completed valuation of this company,
    for the value bridge (optional).
    """
    base_sched = (forecast.get("schedules") or {}).get("base") or {}
    inp = merge_inputs(inputs, base_sched, forecast.get("discount_inputs"))
    if not inp.get("valuation_date"):
        inp["valuation_date"] = date.today().isoformat()
    result = value_cases(forecast, inp)
    stage = (inp.get("method") or {}).get("stage")
    if stage and forecast.get("statements"):
        result["saas"] = sv.block(forecast, inp, result["rates"], stage)
    result["price_target"] = price_target_block(forecast, inp, result)
    rates = result["rates"]
    price = _num(inp["share_price"])
    sp = inp["share_price"] if isinstance(inp["share_price"], dict) else {"value": price}

    def src(k: str) -> dict[str, Any]:
        v = inp[k] if isinstance(inp[k], dict) else {"value": inp[k]}
        return {
            "value": _num(v.get("value")),
            "source": v.get("source", ""),
            "claim_type": v.get("claim_type", "analyst_assumption"),
        }

    items = bridge_items(inp)
    wacc_build = {
        "risk_free": src("risk_free"),
        "equity_risk_premium": src("erp"),
        "beta": src("beta"),
        "terminal_beta": src("terminal_beta"),
        "cost_of_debt_pre_tax": src("cost_of_debt"),
        "tax_rate": src("tax_rate"),
        "size_premium": src("size_premium"),
        "target_debt_weight": src("target_debt_weight"),
        "share_price": {"value": price, "date": sp.get("date", ""), "source": sp.get("source", "")},
        "diluted_shares_m": {
            "value": _num(inp["bridge"].get("diluted_shares")),
            "source": inp["bridge"].get("source", ""),
            "unit": "m",
        },
        "cost_of_equity": round(rates["cost_of_equity"], 4),
        "after_tax_cost_of_debt": round(rates["after_tax_cost_of_debt"], 4),
        "debt_weight": round(rates["debt_weight"], 4),
        "debt_weight_note": capital_structure_note(inp, rates),
        "wacc": round(rates["wacc"], 4),
        "terminal_wacc": round(rates["terminal_wacc"], 4),
        "terminal_growth": src("terminal_growth"),
        "exit_multiple": {**src("exit_multiple"), "metric": inp.get("exit_metric", "ev_ebit")},
        "terminal_basis": _terminal_summary((result["cases"].get("base") or {}).get("terminal")),
        "net_cash_musd": {
            "value": items["cash"] - items["debt"] - items["leases"],
            "source": inp["bridge"].get("source", ""),
            "unit": "usd_m",
        },
        "equity_investments_musd": {
            "value": items["investments"],
            "source": inp["bridge"].get("source", ""),
            "unit": "usd_m",
        },
    }
    methods, ff = [], []
    for case, c in result["cases"].items():
        for m in METHODS:
            if m in c["weights"] or (m != "comps" and c["values"][m] is not None):
                methods.append(
                    {
                        "method": m,
                        "case": case,
                        "value_per_share": _round(c["values"][m]),
                        "weight": round(c["weights"].get(m, 0.0), 6),
                    }
                )
        vals = [v for m, v in c["values"].items() if v is not None and (m in c["weights"] or m != "comps")]
        ff.append(
            {
                "case": case,
                "low": _round(min(vals)) if vals else None,
                "high": _round(max(vals)) if vals else None,
                "blended": _round(c["blended"]),
            }
        )
    ff.append(
        {
            "case": "probability-weighted",
            "blended": _round(result["weighted"]),
            "weights": result["case_weights"],
        }
    )
    if price:
        ff.append({"case": "current price", "blended": price})
    by_method: dict[str, dict[str, float | None]] = {}
    for m in METHODS:
        case_vals = {c: v["values"][m] for c, v in result["cases"].items() if v["values"][m] is not None}
        if case_vals:
            by_method[m] = {k: _round(v) for k, v in case_vals.items()}
    prev = previous or {}
    payload: dict[str, Any] = {
        "wacc_build": wacc_build,
        "methods": methods,
        "sensitivities": sensitivities(forecast, inp),
        "reverse_dcf": reverse_dcf(forecast, inp),
        "football_field": ff,
        "value_bridge": bridge_steps(
            prev.get("forecast"),
            (prev.get("valuation") or {}).get("inputs"),
            forecast,
            inp,
            _prev_weighted(prev.get("valuation")),
            prev.get("label", "previous"),
        ),
        "checks": checks(result, inp, forecast),
        "inputs": inp,
        "results": {
            "valuation_date": result["valuation_date"],
            "weighted_value": _round(result["weighted"]),
            "dcf_status": result["dcf_status"],
            "share_price": price,
            "upside": round(result["weighted"] / price - 1, 4) if price and result["weighted"] else None,
            "case_weights": result["case_weights"],
            "by_method": by_method,
            "cases": {c: _case_summary(v) for c, v in result["cases"].items()},
        },
    }
    pt = result["price_target"]
    if pt:
        payload["price_target"] = pt
        payload["results"]["price_target"] = _round(pt.get("target"))
        payload["results"]["price_target_upside"] = _round(pt.get("upside"), 4)
        mkind = pt.get("method")
        if mkind in mt.MULTIPLE_METHODS and pt.get("multiple") is not None:
            t = inp.get("target") or {}
            grid = tg.multiple_x_metric_grid(
                forecast,
                inp,
                mkind,
                float(pt["multiple"]),
                _date(inp.get("valuation_date")),
                int(_num(t.get("horizon_months")) or 12),
                t.get("add_dividends"),
            )
            if grid:
                payload["sensitivities"]["target_multiple_x_metric"] = grid
        payload["football_field"] += method_rows(pt)
    if inp.get("method"):
        payload["method_choice"] = inp["method"]
    if result.get("saas"):
        payload["saas"] = result["saas"]
        grid = result["saas"].get("dcf_sensitivity")
        if grid:
            payload["sensitivities"]["saas_dcf_margin_x_growth"] = grid
    scen = sc.build(
        forecast,
        result["cases"],
        result["case_weights"],
        pt or None,
        price,
        mt.applies(inp.get("method"), "dcf"),
    )
    if scen:
        payload["scenarios"] = scen
    if result["cases"].get("base"):
        payload["tv_share"] = round(result["cases"]["base"]["dcf"]["perpetuity"]["tv_share"], 4)
    return _clean(payload)


def _terminal_summary(term: dict[str, Any] | None) -> dict[str, Any]:
    """The base case's terminal-value basis, for the page and the report."""
    if not term:
        return {}
    norm = term.get("normalised") or {}
    return {
        "period": term.get("period"),
        "margin": term.get("margin"),
        "thin": bool(term.get("thin")),
        "normalised_margin": norm.get("value"),
        "normalised_basis": norm.get("basis", ""),
        "normalised_source": norm.get("source", ""),
        "exit_metric": term.get("exit_metric"),
        "exit_multiple": term.get("exit_multiple"),
        "exit_problem": term.get("exit_problem", ""),
        "perpetuity_problem": term.get("perpetuity_problem", ""),
        "notes": list(term.get("notes") or []),
    }


def _prev_weighted(valuation: dict[str, Any] | None) -> float | None:
    for row in (valuation or {}).get("football_field") or []:
        if isinstance(row, dict) and str(row.get("case", "")).lower() == "probability-weighted":
            return _num(row.get("blended"))
    return None


def _case_summary(c: dict[str, Any]) -> dict[str, Any]:
    d = c["dcf"]
    return {
        "blended": _round(c["blended"]),
        "values": {k: _round(v) for k, v in c["values"].items()},
        "weights": c["weights"],
        "pv_fcf": d["pv_fcf"],
        "perpetuity": {
            k: d["perpetuity"][k] for k in ("tv", "pv_tv", "ev", "tv_share", "implied_exit_multiple")
        },
        "exit": {
            k: d["exit"][k]
            for k in ("tv", "pv_tv", "ev", "tv_share", "metric", "metric_value", "implied_growth")
        },
        "schedule": d["schedule"],
        "comps": c["comps"],
    }


def _round(v: float | None, n: int = 2) -> float | None:
    return round(v, n) if v is not None and math.isfinite(v) else None


def _clean(obj: Any) -> Any:
    """JSON-safe: NaN / inf -> None, floats rounded to 6 places."""
    if isinstance(obj, float):
        return round(obj, 6) if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    return obj


def is_fresh(payload: dict[str, Any], forecast: dict[str, Any]) -> bool:
    """True when the stored results match a recomputation from the stored inputs (bridge excluded)."""
    inputs = payload.get("inputs")
    if not inputs:
        return True
    fresh = compute(forecast, inputs)
    keys = ("methods", "football_field")
    return all(_clean(fresh.get(k)) == _clean(payload.get(k)) for k in keys)
