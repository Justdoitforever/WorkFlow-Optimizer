"""Stage 5 work area: valuation inputs, Calculate, and a readable results view (blueprint 2.2 E).

The analyst enters the market data and assumptions (share price, WACC inputs with sources, terminal growth
and exit multiple, method weights, equity bridge, optional peer multiples) and presses Calculate. The
engine (``erw.engine.valuation``) values every case of the approved Stage 4 forecast and writes the result
into this stage's draft payload; nothing is approved here — the review gate still decides. The payload
textarea (``pid("payload", 5)``) stays the single record; its JSON is under "Advanced".

Results: summary tiles, football field, method values per case, the DCF schedule for a chosen case,
sensitivity heatmaps, the reverse DCF, the value bridge vs the previous valuation, and the checks (with an
override reason for any that fail).

Results update live: any input change (sliders, boxes, tables, price, weights, bridge, peers, overrides)
recomputes the valuation into the draft payload, which redraws the results. The compute is fast (tens of
ms) and deterministic, so the loop payload -> form -> recompute stops as soon as the result is unchanged.
Calculate valuation stays as an explicit recalculate. Only a draft is recomputed; an approved version is
left as it is.

Stage 5 owns the discount rate, capital structure and terminal value. They are set with sliders and boxes
at the top of the work area (live cost of equity / WACC readout); the sliders write into the rates table
below, which holds each input's source, so Calculate reads one record.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, ctx, dash_table, dcc, html, no_update

from app.components import sanity_panel, share_basis_notice, street_chip, terminal_panel, trace_panel
from app.components import valuation_charts as charts
from app.components.stage_panel import pid
from app.pages import broker_targets as targets_page
from app.services import session_factory, workflow
from erw.domain.models import StageId
from erw.domain.stages.stage2_business import has_financials
from erw.engine import comps as cp
from erw.engine import consensus as cons
from erw.engine import discount as disc
from erw.engine import method_options as mo
from erw.engine import methods as mt
from erw.engine import saas_valuation as sv
from erw.engine import valuation as val
from erw.services.scorecard import dcf_cross_check, dcf_used, target_case_value

STAGE = StageId.VALUATION
P = "val"

# rows of the assumptions table: key -> (label, unit); "%" values are shown in percent
RATE_ROWS: dict[str, tuple[str, str]] = {
    "risk_free": ("Risk-free rate (10-year government yield)", "%"),
    "erp": ("Equity risk premium", "%"),
    "beta": ("Beta (forecast period)", "x"),
    "terminal_beta": ("Beta (terminal period)", "x"),
    "cost_of_debt": ("Pre-tax cost of debt", "%"),
    "tax_rate": ("Tax rate (for the debt shield)", "%"),
    "size_premium": ("Size / company-specific premium (added to cost of equity)", "%"),
    "target_debt_weight": ("Target debt weight D/(D+E) (blank = market values)", "%"),
    "terminal_growth": ("Terminal growth", "%"),
    "exit_multiple": ("Exit multiple", "x"),
}
BRIDGE_ROWS: dict[str, str] = {
    "cash": "Cash and short-term investments ($M)",
    "investments": "Equity investments / other non-operating assets ($M)",
    "debt": "Debt ($M)",
    "leases": "Lease liabilities treated as debt ($M)",
    "minorities": "Minority interests ($M)",
    "other": "Other adjustments ($M, + adds to equity)",
    "diluted_shares": "Diluted shares (millions)",
}
CLAIMS = ["reported_fact", "consensus", "analyst_assumption", "analyst_judgment"]
CLAIM_LABELS = {
    "reported_fact": "Fact",
    "consensus": "Consensus",
    "analyst_assumption": "Assumption",
    "analyst_judgment": "Judgment",
}
CASES = ("base", "upside", "downside")
TABLE_STYLE: dict[str, Any] = dict(
    style_table={"overflowX": "auto"},
    style_cell={
        "fontFamily": "Inter, Segoe UI, system-ui, sans-serif",
        "fontSize": "13px",
        "padding": "6px",
        "textAlign": "left",
        "whiteSpace": "normal",
        "height": "auto",
    },
    style_header={"fontWeight": "600"},
)


# ------------------------------------------------------------------ helpers (pure, tested)
def load(text: Any) -> dict[str, Any]:
    if isinstance(text, dict):
        return text
    try:
        data = json.loads(text) if isinstance(text, str) and text.strip() else {}
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _num(v: Any) -> float | None:
    return val._num(v)


def rate_rows(inputs: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for key, (label, unit) in RATE_ROWS.items():
        item = inputs.get(key) or {}
        v = _num(item)
        rows.append(
            {
                "key": key,
                "input": label,
                "value": None if v is None else round(v * 100, 4) if unit == "%" else v,
                "unit": unit,
                "source": item.get("source", "") if isinstance(item, dict) else "",
                "claim_type": item.get("claim_type", "analyst_assumption")
                if isinstance(item, dict)
                else "analyst_assumption",
            }
        )
    return rows


def bridge_rows(inputs: dict[str, Any]) -> list[dict[str, Any]]:
    b = inputs.get("bridge") or {}
    return [{"key": k, "item": label, "value": _num(b.get(k))} for k, label in BRIDGE_ROWS.items()]


def bridge_item_rows(inp: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            **i,
            "include": "yes" if i.get("include", True) else "no",
            "effect": "adds" if i.get("sign", "+") == "+" else "subtracts",
        }
        for i in (inp.get("bridge") or {}).get("items") or []
        if isinstance(i, dict)
    ]


def items_from_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        if not r.get("key"):
            continue
        item = {k: v for k, v in r.items() if k not in ("effect",)}
        item["include"] = r.get("include") != "no"
        item["value"] = _num(r.get("value"))
        out.append(item)
    return out


def dilution_view(inp: dict[str, Any]) -> Any:
    d = (inp.get("bridge") or {}).get("dilution") or {}
    if not d.get("items"):
        return None
    rows = [
        html.Tr(
            [
                html.Td(i.get("label")),
                html.Td(f"{i.get('value') or 0:,.2f}", className="erw-num"),
                html.Td(f"{i.get('period', '')} · {i.get('source', '')}", className="erw-muted"),
            ]
        )
        for i in d["items"]
    ]
    rows.append(
        html.Tr(
            [
                html.Td("Diluted shares (treasury-stock method, millions)"),
                html.Td(f"{d.get('diluted') or 0:,.2f}", className="erw-num"),
                html.Td(""),
            ],
            className="erw-strong",
        )
    )
    if d.get("sbc_dilution") is not None:
        rows.append(
            html.Tr(
                [
                    html.Td("Stock-based compensation / market value (yearly dilution if not bought back)"),
                    html.Td(f"{d['sbc_dilution']:.2%}", className="erw-num"),
                    html.Td(""),
                ]
            )
        )
    return dbc.Table(html.Tbody(rows), size="sm", className="erw-fin mt-2")


def override_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    ov = (payload.get("inputs") or {}).get("check_overrides") or {}
    rows = []
    for c in payload.get("checks") or []:
        if c.get("status") in ("fail", "override"):
            rows.append(
                {
                    "check": c.get("name", ""),
                    "status": c.get("status", ""),
                    "reason": ov.get(c.get("name", ""), ""),
                }
            )
    return rows


def form_values(payload: dict[str, Any], forecast: dict[str, Any]) -> dict[str, Any]:
    """Everything the inputs panel shows, from the stored inputs (or defaults + the forecast base year)."""
    base = (forecast.get("schedules") or {}).get("base") or {}
    inp = val.merge_inputs(payload.get("inputs") or {}, base, forecast.get("discount_inputs"))
    sp = inp["share_price"] if isinstance(inp["share_price"], dict) else {"value": inp["share_price"]}
    w = inp.get("method_weights") or {}
    return {
        "price": _num(sp.get("value")),
        "price_date": sp.get("date") or None,
        "price_source": sp.get("source", ""),
        "valuation_date": inp.get("valuation_date") or date.today().isoformat(),
        "mid_year": ["mid"] if inp.get("mid_year", True) else [],
        "exit_metric": inp.get("exit_metric", "ev_ebit"),
        **terminal_form(inp),
        "comps_multiple": inp.get("comps_multiple", "ev_ebit"),
        "w_perp": round((_num(w.get("dcf_perpetuity")) or 0) * 100, 2),
        "w_exit": round((_num(w.get("dcf_exit_multiple")) or 0) * 100, 2),
        "w_comps": round((_num(w.get("comps")) or 0) * 100, 2),
        "rates": rate_rows(inp),
        "bridge": bridge_rows(inp),
        "bridge_source": (inp.get("bridge") or {}).get("source", ""),
        "bridge_items": bridge_item_rows(inp),
        "bridge_store": {k: (inp.get("bridge") or {}).get(k) for k in ("dilution",)},
        "peers": [dict(p) for p in inp.get("peers") or []],
        "overrides": override_rows(payload),
        **target_form(inp),
        "peer_set": [dict(p) for p in inp.get("peer_set") or []],
    }


def terminal_form(inp: dict[str, Any]) -> dict[str, Any]:
    """The terminal-value basis controls from the merged inputs (``inputs.terminal``)."""
    t = inp.get("terminal") or {}
    nm = t.get("normalised_margin") if isinstance(t.get("normalised_margin"), dict) else {}
    xr = t.get("exit_revenue_multiple") if isinstance(t.get("exit_revenue_multiple"), dict) else {}
    return {
        "tv_normalise": t.get("normalise") or "",
        "tv_margin": round(_num(nm) * 100, 4) if _num(nm) is not None else None,
        "tv_margin_source": nm.get("source", ""),
        "tv_revx": _num(xr),
        "tv_revx_source": xr.get("source", ""),
    }


def terminal_inputs(f: dict[str, Any]) -> dict[str, Any]:
    """``inputs.terminal`` from the form (percent -> fraction)."""
    m, x = _num(f.get("tv_margin")), _num(f.get("tv_revx"))
    mode = f.get("tv_normalise")
    return {
        "normalise": mode if mode in ("off", "mid_cycle", "mature_peers") else None,
        "normalised_margin": {
            "value": m / 100 if m is not None else None,
            "source": (f.get("tv_margin_source") or "").strip(),
        },
        "exit_revenue_multiple": {
            "value": x if x and x > 0 else None,
            "source": (f.get("tv_revx_source") or "").strip(),
        },
    }


def inputs_from_form(f: dict[str, Any], forecast: dict[str, Any] | None = None) -> dict[str, Any]:
    """The engine's inputs from the panel's values (percent -> fraction).

    ``override_keys`` lists the discount-rate and terminal inputs that differ from what the approved
    Stage 4 forecast (or the defaults) gives, so only those stay fixed when Stage 4 changes later."""
    inp: dict[str, Any] = {
        "share_price": {
            "value": _num(f.get("price")),
            "date": f.get("price_date") or "",
            "source": (f.get("price_source") or "").strip(),
        },
        "valuation_date": f.get("valuation_date") or date.today().isoformat(),
        "mid_year": "mid" in (f.get("mid_year") or []),
        "exit_metric": f.get("exit_metric") or "ev_ebit",
        "terminal": terminal_inputs(f),
        "comps_multiple": f.get("comps_multiple") or "ev_ebit",
        "method_weights": {
            "dcf_perpetuity": (_num(f.get("w_perp")) or 0) / 100,
            "dcf_exit_multiple": (_num(f.get("w_exit")) or 0) / 100,
            "comps": (_num(f.get("w_comps")) or 0) / 100,
        },
    }
    for r in f.get("rates") or []:
        key = r.get("key")
        if key not in RATE_ROWS:
            continue
        v = _num(r.get("value"))
        if v is not None and RATE_ROWS[key][1] == "%":
            v = v / 100
        inp[key] = {
            "value": v,
            "source": (r.get("source") or "").strip(),
            "claim_type": r.get("claim_type") or "analyst_assumption",
        }
    bridge: dict[str, Any] = {"source": (f.get("bridge_source") or "").strip()}
    for r in f.get("bridge") or []:
        if r.get("key") in BRIDGE_ROWS:
            bridge[r["key"]] = _num(r.get("value"))
    items = items_from_rows(f.get("bridge_items") or [])
    if items:
        bridge["items"] = items
    store = f.get("bridge_store") or {}
    if store.get("dilution"):
        bridge["dilution"] = store["dilution"]
    inp["bridge"] = bridge
    inp["peers"] = [
        {
            "ticker": (p.get("ticker") or "").strip().upper(),
            "multiple": p.get("multiple") or inp["comps_multiple"],
            "value": _num(p.get("value")),
            "source": (p.get("source") or "").strip(),
            "date": p.get("date") or "",
        }
        for p in f.get("peers") or []
        if (p.get("ticker") or "").strip() or _num(p.get("value")) is not None
    ]
    forecast = forecast or {}
    baseline = val.merge_inputs(
        {}, (forecast.get("schedules") or {}).get("base"), forecast.get("discount_inputs")
    )
    changed = []
    for key in val.DISCOUNT_KEYS:
        if key not in inp:
            continue
        mine, theirs = inp[key], baseline.get(key)
        if isinstance(mine, dict):
            theirs = theirs if isinstance(theirs, dict) else {}
            if _num(mine.get("value")) != _num(theirs.get("value")) or (mine.get("source") or "") != (
                theirs.get("source") or ""
            ):
                changed.append(key)
        elif mine != theirs:
            changed.append(key)
    inp["override_keys"] = changed
    inp["check_overrides"] = {
        r["check"]: r["reason"].strip() for r in f.get("overrides") or [] if (r.get("reason") or "").strip()
    }
    inp.update(target_inputs(f))
    inp["peer_set"] = [dict(p) for p in f.get("peer_set") or [] if isinstance(p, dict)]
    return inp


# ------------------------------------------------------------------ price target form (pure, tested)
TARGET_METHODS = [*mt.MULTIPLE_METHODS, "residual_income", "nav"]


def target_form(inp: dict[str, Any]) -> dict[str, Any]:
    """The price-target controls from the merged inputs."""
    choice = inp.get("method") or {}
    t = inp.get("target") or {}
    primary = t.get("method") or (choice.get("primary") or {}).get("method")
    cm = t.get("case_multiples") or {}
    xm = t.get("cross_multiples") or {}
    ind = inp.get("industry") or {}
    return {
        "method_store": choice,
        "pt_source": t.get("multiple_source") if isinstance(t.get("multiple_source"), dict) else None,
        "pt_method": primary,
        "pt_multiple": _num(t.get("multiple")),
        "pt_up": _num(cm.get("upside")),
        "pt_down": _num(cm.get("downside")),
        "pt_horizon": _num(t.get("horizon_months")) or 12,
        "pt_dividends": ["div"] if t.get("add_dividends") in (None, True) else [],
        "pt_justification": t.get("justification") or "",
        "pt_basis": t.get("earnings_basis") or "auto",
        "pt_fcf_basis": t.get("fcf_basis") or "model",
        "pt_weights": [
            {
                "method": k,
                "label": mt.STAGE_LABELS.get(k) or mt.METHODS.get(k, (k,))[0],
                "weight": round((_num(v) or 0.0) * 100, 2),
            }
            for k, v in (t.get("weights") or {}).items()
        ],
        "saas_sbc": sv.settings(inp)["sbc_treatment"],
        "saas_margin": (
            round(sv.settings(inp)["terminal_margin"] * 100, 2)
            if sv.settings(inp)["terminal_margin"] is not None
            else None
        ),
        "saas_regx": sv.settings(inp)["regression_x"] or "best",
        "pt_cross": [
            {
                "method": c.get("method"),
                "label": c.get("label") or mt.METHODS.get(str(c.get("method")), ("",))[0],
                "multiple": _num(xm.get(c.get("method"))),
            }
            for c in choice.get("cross_checks") or []
            if c.get("method") in mt.MULTIPLE_METHODS
        ],
        "industry": [
            {
                "key": i.get("key"),
                "label": i.get("label"),
                "unit": i.get("unit", ""),
                "value": (
                    None
                    if _num(ind.get(i.get("key"))) is None
                    else round((_num(ind.get(i.get("key"))) or 0) * (100 if i.get("unit") == "%" else 1), 6)
                ),
            }
            for i in choice.get("industry_inputs") or []
        ],
        "sotp": [dict(r) for r in inp.get("sotp") or []]
        or [
            {"segment": c, "metric": "revenue", "metric_value": None, "multiple": None}
            for c in (choice.get("segments") or [])
        ],
    }


def target_inputs(f: dict[str, Any]) -> dict[str, Any]:
    """Engine inputs for the price target from the form. Choosing a primary method other than the
    proposed one marks it as the analyst's override (a re-run of the agent then leaves it alone)."""
    choice = dict(f.get("method_store") or {})
    proposed = (choice.get("primary") or {}).get("method")
    chosen = f.get("pt_method") or proposed
    if choice and chosen and chosen != proposed:
        choice["analyst_override"] = True
    cm = {k: v for k, v in (("upside", _num(f.get("pt_up"))), ("downside", _num(f.get("pt_down")))) if v}
    out: dict[str, Any] = {
        "method": choice,
        "target": {
            "method": chosen,
            "multiple": _num(f.get("pt_multiple")),
            # kept as recorded: the engine honours it only while the multiple is the one it was recorded for
            "multiple_source": f.get("pt_source") if isinstance(f.get("pt_source"), dict) else None,
            "justification": (f.get("pt_justification") or "").strip(),
            "add_dividends": "div" in (f.get("pt_dividends") or []),
            "horizon_months": int(_num(f.get("pt_horizon")) or 12),
            "earnings_basis": f.get("pt_basis") if f.get("pt_basis") in ("gaap", "non_gaap") else "",
            "fcf_basis": "pre_sbc" if f.get("pt_fcf_basis") == "pre_sbc" else "",
            "weights": {
                str(r["method"]): (_num(r.get("weight")) or 0.0) / 100
                for r in f.get("pt_weights") or []
                if r.get("method") and (_num(r.get("weight")) or 0.0) > 0
            },
            "case_multiples": cm,
            "cross_multiples": {
                r["method"]: _num(r.get("multiple"))
                for r in f.get("pt_cross") or []
                if r.get("method") and _num(r.get("multiple")) is not None
            },
        },
        "saas": {
            "sbc_treatment": f.get("saas_sbc") if f.get("saas_sbc") in sv.TREATMENTS else "deduct",
            "terminal_margin": (_num(f.get("saas_margin")) / 100)
            if _num(f.get("saas_margin")) is not None
            else None,
            "regression_x": f.get("saas_regx") if f.get("saas_regx") in ("ntm_growth", "rule_of_40") else "",
        },
        "industry": {
            r["key"]: (_num(r.get("value")) or 0) / (100 if r.get("unit") == "%" else 1)
            for r in f.get("industry") or []
            if r.get("key") and _num(r.get("value")) is not None
        },
        "sotp": [
            {
                "segment": r.get("segment", ""),
                "metric": r.get("metric", "revenue"),
                "metric_value": _num(r.get("metric_value")),
                "multiple": _num(r.get("multiple")),
            }
            for r in f.get("sotp") or []
            if r.get("segment")
        ],
    }
    return out


def previous_valuation(ticker: str, run_id: str | None) -> dict[str, Any] | None:
    """The last completed valuation of this company in another run (for the value bridge)."""
    if not ticker:
        return None
    from erw.services import coverage as cov

    co = cov.company(session_factory(), ticker)
    if co is None:
        return None
    for r in reversed(co.runs):
        if r.run.run_id == run_id:
            continue
        valuation = r.payloads.get(StageId.VALUATION)
        if valuation:
            date_ = f"{r.approved_at:%d %b %Y}" if r.approved_at else ""
            return {
                "forecast": r.payloads.get(StageId.FORECAST) or {},
                "valuation": valuation,
                "label": f"v{r.model_version}, {date_}".strip(", "),
            }
    return None


# ------------------------------------------------------------------ results view
def _money(v: Any) -> str:
    return f"${v:,.2f}" if isinstance(v, (int, float)) else "–"


def _m(v: Any) -> str:
    if not isinstance(v, (int, float)):
        return ""
    return f"({abs(v):,.0f})" if v < 0 else f"{v:,.0f}"


def _pct(v: Any) -> str:
    return f"{v:+.1%}" if isinstance(v, (int, float)) else "–"


def _tile(label: str, value: str, sub: str = "", tone: float | None = None) -> html.Div:
    cls = "erw-stat-sub" + ("" if tone is None else " erw-good" if tone >= 0 else " erw-bad")
    return html.Div(
        [
            html.Div(label, className="erw-label"),
            html.Div(value, className="erw-stat-value"),
            html.Div(sub, className=cls) if sub else None,
        ],
        className="erw-stat",
    )


def _section(title: str, icon: str, children: list[Any], hint: str = "") -> html.Div:
    return html.Div(
        [
            html.Div([html.I(className=f"bi {icon}"), title], className="erw-form-title"),
            html.Small(hint, className="erw-hint d-block mb-2") if hint else None,
            *children,
        ],
        className="erw-form-section",
    )


def football_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    by_method = (payload.get("results") or {}).get("by_method") or {}
    rows = []
    for m in val.METHODS:
        vals = by_method.get(m) or {}
        if vals.get("base") is None:
            continue
        weighted = ((payload.get("inputs") or {}).get("method_weights") or {}).get(m, 0) or 0
        label = charts.METHOD_LABELS[m] + ("" if weighted else " (not weighted)")
        rows.append(
            {
                "label": label,
                "base": vals.get("base"),
                "low": vals.get("downside"),
                "high": vals.get("upside"),
            }
        )
    for r in payload.get("football_field") or []:
        if isinstance(r, dict) and r.get("kind") == "method" and r.get("mid") is not None:
            rows.append(
                {
                    "label": r.get("label") or r.get("method"),
                    "base": r["mid"],
                    "low": r.get("low"),
                    "high": r.get("high"),
                }
            )
    for r in payload.get("football_extra") or []:
        if r.get("mid") is not None or r.get("low") is not None:
            mid = r.get("mid") if r.get("mid") is not None else (r["low"] + r["high"]) / 2
            rows.append({"label": r.get("label"), "base": mid, "low": r.get("low"), "high": r.get("high")})
    ff = {r.get("case"): r for r in payload.get("football_field") or [] if isinstance(r, dict)}
    if ff.get("base", {}).get("blended") is not None:
        rows.append(
            {
                "label": charts.METHOD_LABELS["blended"],
                "base": ff["base"]["blended"],
                "low": ff.get("downside", {}).get("blended"),
                "high": ff.get("upside", {}).get("blended"),
            }
        )
    return rows


def _methods_table(payload: dict[str, Any]) -> html.Div:
    res = payload.get("results") or {}
    cases = [c for c in CASES if c in (res.get("cases") or {})]
    weights = res.get("case_weights") or {}
    head = html.Thead(
        html.Tr([html.Th("Method"), *[html.Th(c.capitalize(), className="erw-num") for c in cases]])
    )
    body = []
    for m in val.METHODS:
        vals = [(res["cases"][c]["values"].get(m), res["cases"][c]["weights"].get(m, 0)) for c in cases]
        if all(v is None for v, _ in vals):
            continue
        body.append(
            html.Tr(
                [
                    html.Td(charts.METHOD_LABELS[m]),
                    *[
                        html.Td(f"{_money(v)} · {w:.0%}" if v is not None else "–", className="erw-num")
                        for v, w in vals
                    ],
                ]
            )
        )
    body.append(
        html.Tr(
            [
                html.Td("Blended value"),
                *[html.Td(_money(res["cases"][c].get("blended")), className="erw-num") for c in cases],
            ],
            className="erw-strong",
        )
    )
    body.append(
        html.Tr(
            [
                html.Td("Case weight (Stage 4)"),
                *[html.Td(f"{weights.get(c, 0):.0%}", className="erw-num") for c in cases],
            ]
        )
    )
    return html.Div(
        dbc.Table([head, html.Tbody(body)], size="sm", className="erw-fin"), className="table-responsive"
    )


def dcf_table(payload: dict[str, Any], case: str) -> Any:
    c = ((payload.get("results") or {}).get("cases") or {}).get(case)
    if not c:
        return html.P("No DCF for this case.", className="erw-muted")
    sched = c.get("schedule") or []
    periods = [r["period"] for r in sched]
    rows = [
        ("Unlevered free cash flow ($M)", [_m(r["fcf"]) for r in sched]),
        ("Share of the year still to come", [f"{r['fraction']:.0%}" for r in sched]),
        ("Discount time (years)", [f"{r['t']:.2f}" for r in sched]),
        ("Discount factor", [f"{r['discount_factor']:.3f}" for r in sched]),
        ("Present value ($M)", [_m(r["pv"]) for r in sched]),
    ]
    body = [
        html.Tr([html.Td(label), *[html.Td(v, className="erw-num") for v in vals]]) for label, vals in rows
    ]
    table = dbc.Table(
        [
            html.Thead(
                html.Tr([html.Th("Explicit forecast"), *[html.Th(p, className="erw-num") for p in periods]])
            ),
            html.Tbody(body),
        ],
        size="sm",
        className="erw-fin",
    )
    perp, ex = c.get("perpetuity") or {}, c.get("exit") or {}
    inp = payload.get("inputs") or {}
    b = inp.get("bridge") or {}
    bridge_lines = [
        ("Sum of PV of free cash flow", c.get("pv_fcf"), c.get("pv_fcf")),
        ("PV of terminal value", perp.get("pv_tv"), ex.get("pv_tv")),
        ("Enterprise value", perp.get("ev"), ex.get("ev")),
        ("+ Cash", b.get("cash"), b.get("cash")),
        ("+ Investments", b.get("investments"), b.get("investments")),
        ("− Debt", b.get("debt"), b.get("debt")),
        ("− Leases", b.get("leases"), b.get("leases")),
        ("− Minorities", b.get("minorities"), b.get("minorities")),
        ("+ Other", b.get("other"), b.get("other")),
    ]
    vals = c.get("values") or {}
    tbl2 = dbc.Table(
        [
            html.Thead(
                html.Tr(
                    [
                        html.Th("Equity bridge ($M)"),
                        html.Th("Perpetuity", className="erw-num"),
                        html.Th("Exit multiple", className="erw-num"),
                    ]
                )
            ),
            html.Tbody(
                [
                    html.Tr(
                        [
                            html.Td(label),
                            html.Td(_m(a), className="erw-num"),
                            html.Td(_m(e), className="erw-num"),
                        ]
                    )
                    for label, a, e in bridge_lines
                    if a or e
                ]
                + [
                    html.Tr(
                        [
                            html.Td(f"÷ Diluted shares ({_m(b.get('diluted_shares'))}M) = value per share"),
                            html.Td(_money(vals.get("dcf_perpetuity")), className="erw-num"),
                            html.Td(_money(vals.get("dcf_exit_multiple")), className="erw-num"),
                        ],
                        className="erw-strong",
                    ),
                    html.Tr(
                        [
                            html.Td("Terminal value share of EV"),
                            html.Td(_share(perp.get("tv_share")), className="erw-num"),
                            html.Td(_share(ex.get("tv_share")), className="erw-num"),
                        ]
                    ),
                    html.Tr(
                        [
                            html.Td("Cross-check"),
                            html.Td(
                                f"implies {perp['implied_exit_multiple']:.1f}x "
                                f"{val.MULTIPLES.get(ex.get('metric') or 'ev_ebit', ('EV / EBIT',))[0]}"
                                if perp.get("implied_exit_multiple") is not None
                                else "–",
                                className="erw-num",
                            ),
                            html.Td(
                                f"implies {ex['implied_growth']:.1%} growth"
                                if ex.get("implied_growth") is not None
                                else "no exit value",
                                className="erw-num",
                            ),
                        ]
                    ),
                ]
            ),
        ],
        size="sm",
        className="erw-fin",
    )
    return html.Div(
        [html.Div(table, className="table-responsive"), html.Div(tbl2, className="table-responsive")]
    )


def _comps_view(payload: dict[str, Any]) -> Any:
    c = (((payload.get("results") or {}).get("cases") or {}).get("base") or {}).get("comps") or {}
    if not c.get("n"):
        return None
    ps = c.get("per_share") or {}
    return html.Div(
        [
            html.Div(
                f"{c['label']}: median {c.get('median', 0):.1f}x "
                f"(IQR {c.get('p25', 0):.1f}x–{c.get('p75', 0):.1f}x), "
                f"{c['n']} peers, applied to {c.get('period')} {c.get('metric')} "
                f"of {_m(c.get('metric_value'))}M "
                f"→ {_money(ps.get('p25'))} / {_money(ps.get('median'))} / {_money(ps.get('p75'))} per share "
                "(25th / median / 75th).",
                className="erw-muted",
            ),
            html.Div(
                f"Only {c['n']} peer multiple{'s' if c['n'] != 1 else ''}: not enough public peers for a "
                "dependable median. Read it as those companies' own multiples, and give comps little or "
                "no weight.",
                className="erw-hint",
            )
            if c["n"] < val.MIN_PEERS_FOR_MEDIAN
            else None,
        ]
    )


def _checks_list(payload: dict[str, Any]) -> html.Ul:
    icon = {
        "pass": "bi-check-circle-fill erw-good",
        "fail": "bi-x-circle-fill erw-bad",
        "override": "bi-exclamation-circle-fill erw-warn",
    }
    label = {"pass": "Pass", "fail": "Fail", "override": "Override"}
    return html.Ul(
        [
            html.Li(
                [
                    html.I(className=f"bi {icon.get(c.get('status'), 'bi-circle')}"),
                    html.Div(
                        [
                            html.B(c.get("name", "")),
                            html.Span(f" · {label.get(c.get('status'), '')}", className="erw-muted"),
                            html.Div(c.get("detail", ""), className="erw-src"),
                        ]
                    ),
                ],
                className="erw-check-row",
            )
            for c in payload.get("checks") or []
        ],
        className="erw-check-list",
    )


URL = re.compile(r"https?://[^\s;)\]]+")
WACC_ROWS = [
    ("risk_free", "Risk-free rate", "%"),
    ("equity_risk_premium", "Equity risk premium", "%"),
    ("beta", "Beta (forecast period)", "x"),
    ("terminal_beta", "Beta (terminal period)", "x"),
    ("cost_of_debt_pre_tax", "Pre-tax cost of debt", "%"),
    ("tax_rate", "Tax rate", "%"),
    ("size_premium", "Size / company-specific premium", "%"),
    ("target_debt_weight", "Target debt weight", "%"),
    ("terminal_growth", "Terminal growth", "%"),
    ("exit_multiple", "Exit multiple", "x"),
    ("share_price", "Share price", "$"),
    ("diluted_shares_m", "Diluted shares", "m"),
    ("net_cash_musd", "Net cash (cash − debt − leases)", "$m"),
    ("equity_investments_musd", "Equity investments", "$m"),
]


def _source(text: Any) -> Any:
    s = str(text or "").strip()
    if not s:
        return html.Span("no source", className="erw-bad")
    links = URL.findall(s)
    plain = URL.sub("", s).replace("()", "").strip(" ;,")
    return [plain, *[html.A(" source", href=u, target="_blank") for u in links[:2]]]


def _fmt_unit(v: Any, unit: str) -> str:
    if not isinstance(v, (int, float)):
        return "–"
    return {
        "%": f"{v:.2%}",
        "x": f"{v:.2f}x",
        "$": f"${v:,.2f}",
        "m": f"{v:,.0f}m",
        "$m": f"${v:,.0f}m",
    }.get(unit, f"{v}")


def _share(v: Any) -> str:
    """A terminal-value share, or a dash when the method has no terminal value."""
    return f"{v:.0%}" if isinstance(v, int | float) else "–"


def wacc_table(payload: dict[str, Any]) -> Any:
    wb = payload.get("wacc_build") or {}
    rows = []
    for key, label, unit in WACC_ROWS:
        item = wb.get(key)
        if item is None:
            continue
        item = item if isinstance(item, dict) else {"value": item}
        claim = CLAIM_LABELS.get(item.get("claim_type", ""), "")
        rows.append(
            html.Tr(
                [
                    html.Td(label),
                    html.Td(_fmt_unit(_num(item.get("value")), unit), className="erw-num"),
                    html.Td(claim),
                    html.Td(_source(item.get("source")), className="erw-src"),
                ]
            )
        )
    for key, label in (
        ("cost_of_equity", "Cost of equity"),
        ("after_tax_cost_of_debt", "After-tax cost of debt"),
        ("debt_weight", "Debt weight"),
        ("wacc", "WACC"),
        ("terminal_wacc", "Terminal WACC"),
    ):
        if isinstance(wb.get(key), (int, float)):
            rows.append(
                html.Tr(
                    [
                        html.Td(label),
                        html.Td(f"{wb[key]:.2%}", className="erw-num"),
                        html.Td("Derived"),
                        html.Td(
                            (wb.get("debt_weight_note") or "calculated")
                            if key == "debt_weight"
                            else "calculated",
                            className="erw-src",
                        ),
                    ],
                    className="erw-strong" if key in ("wacc", "terminal_wacc") else None,
                )
            )
    head = html.Thead(
        html.Tr([html.Th("Input"), html.Th("Value", className="erw-num"), html.Th("Type"), html.Th("Source")])
    )
    return html.Div(
        dbc.Table([head, html.Tbody(rows)], size="sm", className="erw-fin"), className="table-responsive"
    )


# Rate inputs that feed only the DCF (the WACC and the exit value): hidden when the method choice leaves the
# DCF out, as for a bank valued on book and the cost of equity (dress rehearsal 2, gap 9).
DCF_ONLY_RATES = ("cost_of_debt", "tax_rate", "target_debt_weight", "exit_multiple")
DCF_ONLY_SENS = ("wacc_x_terminal_growth", "exit_multiple_x_wacc")


def method_choice(payload: dict[str, Any]) -> dict[str, Any]:
    """The method choice in use: the calculated one, else the one in the inputs."""
    return payload.get("method_choice") or (payload.get("inputs") or {}).get("method") or {}


def dcf_applies(payload: dict[str, Any]) -> bool:
    return dcf_used({"method_choice": method_choice(payload)})


def dcf_note(payload: dict[str, Any]) -> Any:
    """Why the DCF controls are hidden and what values the shares instead. When the DCF applies: what its
    terminal value rests on when that is not the forecast's own final year, or why it has no value."""
    if dcf_applies(payload):
        return dcf_basis_note(payload)
    choice = method_choice(payload)
    why = next(
        (str(e.get("reason") or "") for e in choice.get("excluded") or [] if e.get("method") == "dcf"), ""
    )
    used = [str(choice.get("label") or "")] + [
        f"{c.get('label')} (cross-check)" for c in choice.get("cross_checks") or [] if c.get("label")
    ]
    return html.Div(
        [
            html.I(className="bi bi-info-circle"),
            html.Span(
                f"The method choice leaves the DCF out{': ' + why.rstrip('.') if why else ''}. "
                "The cost of debt, its tax shield, the target debt weight and the exit multiple feed no "
                "method used, so they are hidden, with the WACC, the DCF detail and the reverse DCF. "
                f"What values the shares: {', '.join(u for u in used if u) or 'the chosen method'}; the "
                "cost of equity (risk-free rate, equity risk premium, beta) and terminal growth set it."
            ),
        ],
        className="erw-plan-note mb-2",
    )


def _dcf_tile(payload: dict[str, Any], has_target: bool) -> Any:
    """The DCF tile: the DCF that may be shown (an industry template's own, else the general one when it
    passes its checks), or a dash with the reason."""
    res = payload.get("results") or {}
    price = res.get("share_price")
    x = dcf_cross_check(payload, {})
    v = x.get("value")
    label = "DCF probability-weighted" if has_target else "Probability-weighted value"
    if "SBC as a cost" in str(x.get("label") or ""):
        label = "Software DCF, probability-weighted"
    if v is None:
        return _tile(label, "–", "not shown: " + str(x.get("short") or "no value yet"))
    up = v / price - 1 if price else None
    return _tile(label, _money(v), f"{_pct(up)} vs price {_money(price)}" if price else "no share price", up)


def dcf_basis_note(payload: dict[str, Any]) -> Any:
    """The general DCF's own verdict on itself (``results.dcf_status``): the reasons it is not a value,
    or what its terminal value rests on (a normalised margin and its source, an EV / revenue exit). None
    when it rests on the forecast's own final year and passes."""
    st = (payload.get("results") or {}).get("dcf_status") or {}
    lines = list(st.get("reasons") or []) if st.get("usable") is False else list(st.get("notes") or [])
    if not lines:
        return None
    saas = bool((payload.get("saas") or {}).get("dcf"))
    head = (
        "The general DCF is not a value for this company and is not shown as a cross-check"
        + (" (the price target uses the software DCF below, not this one)" if saas else "")
        + ":"
        if st.get("usable") is False
        else "What the general DCF's terminal value rests on:"
    )
    return html.Div(
        [
            html.I(
                className="bi bi-exclamation-triangle" if st.get("usable") is False else "bi bi-info-circle"
            ),
            html.Div([html.Span(head), html.Ul([html.Li(x) for x in lines], className="mb-0")]),
        ],
        className="erw-plan-note mb-2",
        id=f"{P}-dcf-basis",
    )


def results(payload: dict[str, Any], case: str = "base") -> Any:
    res = payload.get("results") or {}
    if not res:
        return html.Div(
            [
                html.I(className="bi bi-calculator"),
                html.H5("No valuation yet"),
                html.Div(
                    "Fill in the inputs above (share price, discount-rate inputs and their sources) "
                    "and press "
                    "Calculate valuation."
                ),
            ],
            className="erw-empty",
        )
    price, weighted = res.get("share_price"), res.get("weighted_value")
    cases = res.get("cases") or {}
    wb = payload.get("wacc_build") or {}
    pt = payload.get("price_target") or {}
    dcf = dcf_applies(payload)
    # without a DCF the cases are the target's bull and bear values, not DCF blends
    case_tiles = [
        _tile(
            f"{c.capitalize()} case",
            _money(v),
            _pct(v / price - 1) if price and v else "",
            v / price - 1 if price and v else None,
        )
        for c in CASES
        if c in cases and (v := target_case_value(payload, c)) is not None
    ]
    pt_tile = (
        [
            _tile(
                "Price target (" + str(pt.get("label", "")) + ")",
                _money(pt.get("target")),
                f"{_pct(pt.get('upside'))} vs price" if pt.get("upside") is not None else "",
                pt.get("upside"),
            )
        ]
        if pt.get("target") is not None
        else []
    )
    tiles = html.Div(
        [
            *pt_tile,
            _dcf_tile(payload, bool(pt_tile)) if dcf else None,
            *(case_tiles if not dcf else []),
            *[
                _tile(
                    f"{c.capitalize()} case",
                    _money((cases.get(c) or {}).get("blended")),
                    _pct(((cases.get(c) or {}).get("blended") or 0) / price - 1)
                    if price and (cases.get(c) or {}).get("blended")
                    else "",
                    ((cases.get(c) or {}).get("blended") or 0) / price - 1
                    if price and (cases.get(c) or {}).get("blended")
                    else None,
                )
                for c in CASES
                if c in cases and dcf
            ],
            _tile("WACC", f"{wb.get('wacc', 0):.1%}", f"terminal {wb.get('terminal_wacc', 0):.1%}")
            if dcf
            else _tile(
                "Cost of equity",
                f"{wb.get('cost_of_equity', 0):.1%}",
                f"terminal {wb.get('terminal_cost_of_equity', wb.get('cost_of_equity', 0)):.1%}",
            ),
        ],
        className="erw-stats",
    )
    ff = football_rows(payload)
    rev = payload.get("reverse_dcf") or {}
    rev_view = html.Div(
        [
            html.P(rev.get("reading") or rev.get("note") or "Not computed.", className="mb-2"),
            dbc.Table(
                [
                    html.Thead(
                        html.Tr(
                            [
                                html.Th("Revenue growth"),
                                *[
                                    html.Th(p, className="erw-num")
                                    for p in (rev.get("implied_growth_path") or {})
                                ],
                            ]
                        )
                    ),
                    html.Tbody(
                        [
                            html.Tr(
                                [
                                    html.Td("Base case"),
                                    *[
                                        html.Td(f"{g:.1%}", className="erw-num")
                                        for g in (rev.get("base_growth_path") or {}).values()
                                    ],
                                ]
                            ),
                            html.Tr(
                                [
                                    html.Td("Implied by the price"),
                                    *[
                                        html.Td(f"{g:.1%}", className="erw-num")
                                        for g in (rev.get("implied_growth_path") or {}).values()
                                    ],
                                ],
                                className="erw-strong",
                            ),
                        ]
                    ),
                ],
                size="sm",
                className="erw-fin",
            )
            if rev.get("implied_growth_path")
            else None,
        ]
    )
    sens = payload.get("sensitivities") or {}
    sens_tabs = (
        dbc.Tabs(
            [
                dbc.Tab(
                    dcc.Graph(
                        figure=charts.heatmap(s["grid"], price, *_axis_titles(k)),
                        config={"displayModeBar": False},
                    ),
                    label={
                        "wacc_x_terminal_growth": "WACC × terminal growth",
                        "exit_multiple_x_wacc": "Exit multiple × WACC",
                        "growth_x_margin": "Growth × margin",
                        "target_multiple_x_metric": "Target multiple × forward metric",
                    }.get(k, k),
                    tab_id=k,
                )
                for k, s in sens.items()
                if s.get("grid") and (dcf or k not in DCF_ONLY_SENS)
            ],
            active_tab=next((k for k in sens if dcf or k not in DCF_ONLY_SENS), None),
        )
        if sens
        else html.P("No sensitivities.", className="erw-muted")
    )
    bridge_fig = charts.bridge(payload.get("value_bridge") or [])
    bridge_view = (
        dcc.Graph(figure=bridge_fig, config={"displayModeBar": False})
        if bridge_fig
        else html.P(
            "; ".join(f"{s.get('step')}: {_money(s.get('value'))}" for s in payload.get("value_bridge") or [])
            or "No previous valuation.",
            className="erw-muted",
        )
    )
    return html.Div(
        [
            tiles,
            _section(
                "Price target build",
                "bi-bullseye",
                [target_results(payload), saas_results(payload)],
                "Target multiple × forward metric at the target date, plus dividends; bull and bear use "
                "their own forecast cases (and multiples if set); cross-checks below.",
            )
            if pt
            else None,
            _section(
                "Scenarios: bull, base, bear",
                "bi-signpost-2",
                [scenarios_view(payload)],
                "Cases and probabilities from the approved Stage 4 forecast; each case's named drivers are "
                "the ones that differ most from base (forecast rows and driver-tree inputs).",
            )
            if payload.get("scenarios")
            else None,
            _section(
                "Peer comps",
                "bi-people",
                [comps_view(payload)],
                "Stage 2 peers: trailing results from their 10-K filings; forward multiples and estimates "
                "from the terminal export (source and date shown). The line is the peers' multiple against "
                "growth; the diamond is the multiple implied at this company's growth.",
            )
            if payload.get("comps")
            else None,
            _section(
                "Multiple history",
                "bi-graph-up",
                [bands_view(payload)],
                "Forward multiple over time with its mean and ±1 standard deviation (terminal export).",
            )
            if payload.get("multiple_bands")
            else None,
            _section(
                "Broker price targets over time",
                "bi-clock-history",
                [broker_targets_view(payload)],
                "Each broker's price target from the dated notes you uploaded, against the share price "
                "and this valuation's target. Raises and cuts are marked.",
            )
            if (payload.get("broker_targets") or {}).get("notes")
            else None,
            _section(
                "Ownership and positioning",
                "bi-person-lines-fill",
                [signals_view(payload)],
                "Insider transactions (SEC Form 4), institutional ownership (SEC Form 13F) and short "
                "interest (FINRA), each with its date and source. Context: no valuation number uses them.",
            )
            if payload.get("market_signals")
            else None,
            _section(
                "Football field",
                "bi-bar-chart-steps",
                [
                    dcc.Graph(
                        figure=charts.football_field(ff, price, weighted), config={"displayModeBar": False}
                    )
                ],
                "Dot = base case, whisker = downside to upside; dashed line = share price.",
            ),
            _section("Value by method and case", "bi-table", [_methods_table(payload), _comps_view(payload)]),
            dcf_note(payload),
            _section(
                "DCF detail",
                "bi-calculator",
                [
                    dbc.RadioItems(
                        id=f"{P}-dcf-case",
                        options=[{"label": c.capitalize(), "value": c} for c in CASES if c in cases],
                        value=case if case in cases else "base",
                        className="erw-segmented mb-2",
                        inputClassName="btn-check",
                        labelClassName="btn btn-outline-secondary btn-sm",
                        labelCheckedClassName="active",
                    ),
                    html.Div(dcf_table(payload, case), id=f"{P}-dcf"),
                ],
            )
            if dcf
            else None,
            _section(
                "Sensitivities",
                "bi-grid-3x3",
                [sens_tabs],
                "Value per share; blue above the share price, red below, grey at the price; the outlined "
                "cell is your input.",
            ),
            _section(
                "Discount rate (WACC build)",
                "bi-percent",
                [wacc_table(payload)],
                "Each input with its type and source; derived rates below.",
            )
            if dcf
            else None,
            _section("Reverse DCF: what the price implies", "bi-arrow-left-right", [rev_view])
            if dcf
            else None,
            _section("Value bridge vs the previous valuation", "bi-signpost-split", [bridge_view]),
            _section(
                "Checks",
                "bi-shield-check",
                [_checks_list(payload)],
                "A failing check blocks approval unless you give an override reason in the inputs above.",
            ),
        ]
    )


def _x(v: Any, unit: str = "x") -> str:
    if not isinstance(v, int | float):
        return "–"
    return f"{v:.1%}" if unit == "%" else f"{v:,.1f}x"


def scenarios_view(payload: dict[str, Any]) -> Any:
    sc = payload.get("scenarios") or {}
    cases = sc.get("cases") or {}
    # no DCF column when the method choice leaves the DCF out (a bank): the engine then stores none
    dcf_col = any(c.get("dcf") is not None for c in cases.values())
    head = html.Thead(
        html.Tr(
            [
                html.Th("Case"),
                html.Th("Probability", className="erw-num"),
                html.Th("Price target", className="erw-num"),
                html.Th("DCF", className="erw-num") if dcf_col else None,
                html.Th("vs price", className="erw-num"),
                html.Th("What drives it"),
            ]
        )
    )
    body = [
        html.Tr(
            [
                html.Td(c["name"]),
                html.Td(f"{c['probability']:.0%}", className="erw-num"),
                html.Td(_money(c.get("target")), className="erw-num"),
                html.Td(_money(c.get("dcf")), className="erw-num") if dcf_col else None,
                html.Td(_pct(c.get("vs_price")), className="erw-num"),
                html.Td(c.get("summary", "")),
            ]
        )
        for c in cases.values()
    ]
    body.append(
        html.Tr(
            [
                html.Td("Probability-weighted"),
                html.Td(f"{sc.get('probabilities_sum') or 0:.0%}", className="erw-num"),
                html.Td(_money(sc.get("expected_target")), className="erw-num"),
                html.Td(_money(sc.get("expected_dcf")), className="erw-num") if dcf_col else None,
                html.Td(),
                html.Td(
                    f"Skew: bull upside is {sc['skew']:.1f}x the bear downside."
                    if isinstance(sc.get("skew"), int | float)
                    else ""
                ),
            ],
            className="erw-strong",
        )
    )
    return html.Div(
        dbc.Table([head, html.Tbody(body)], size="sm", className="erw-fin"), className="table-responsive"
    )


def _peer_label(r: dict[str, Any]) -> str:
    """Ticker, flagged when the peer is shown but kept out of the median and the fit."""
    if r.get("excluded_reason"):
        return f"{r['ticker']} (competitor, not a valuation comp)"
    if not r.get("in_stage2", True):
        return f"{r['ticker']} (not a Stage 2 peer)"
    return str(r["ticker"])


def comps_view(payload: dict[str, Any]) -> Any:
    import plotly.graph_objects as go

    c = payload.get("comps") or {}
    rows = c.get("rows") or []
    cols = [
        ("pe_ntm", "P/E NTM", "x"),
        ("ev_ebitda_ntm", "EV/EBITDA", "x"),
        ("ev_sales_ntm", "EV/Sales", "x"),
        ("p_b", "P/B", "x"),
        ("revenue_growth", "Rev. growth", "%"),
        ("eps_growth", "EPS growth", "%"),
        ("ebitda_margin", "EBITDA margin", "%"),
        ("roe", "ROE", "%"),
    ]
    cols = [x for x in cols if any(isinstance(r.get(x[0]), int | float) for r in rows)]
    head = html.Thead(
        html.Tr(
            [html.Th("Peer"), *[html.Th(lbl, className="erw-num") for _, lbl, _ in cols], html.Th("Source")]
        )
    )
    body = [
        html.Tr(
            [
                html.Td(_peer_label(r), title=r.get("excluded_reason", "")),
                *[
                    html.Td(
                        _x(r.get(k), u) + (" (trailing)" if k in (r.get("trailing_cols") or []) else ""),
                        className="erw-num",
                    )
                    for k, _, u in cols
                ],
                html.Td("; ".join(x for x in r.get("sources") or [] if x), className="erw-muted"),
            ]
        )
        for r in rows
    ]
    stats = c.get("stats") or {}
    # A "median" of one or two companies would mislead: it is shown only from MIN_PEERS_FOR_MEDIAN up
    med = {s["column"]: s["median"] for s in stats.values() if s.get("n", 0) >= val.MIN_PEERS_FOR_MEDIAN}
    thin = bool(stats) and not med
    body.append(
        html.Tr(
            [
                html.Td(
                    f"Median: not enough public peers (fewer than {val.MIN_PEERS_FOR_MEDIAN} have a multiple)"
                    if thin
                    else "Median"
                ),
                *[html.Td(_x(med.get(k)) if u == "x" else "", className="erw-num") for k, _, u in cols],
                html.Td(""),
            ],
            className="erw-strong",
        )
    )
    pt = payload.get("price_target") or {}
    method = (
        pt.get("method")
        if pt.get("method") in (c.get("fits") or {})
        else next(iter(c.get("fits") or {}), None)
    )
    fit = (c.get("fits") or {}).get(method or "") or {}
    graph = None
    if fit.get("points"):
        xs = [p["x"] for p in fit["points"]]
        fig = go.Figure(
            go.Scatter(
                x=xs,
                y=[p["y"] for p in fit["points"]],
                mode="markers+text",
                text=[p["ticker"] for p in fit["points"]],
                textposition="top center",
                marker={"size": 9, "color": charts.SERIES_1},
                name="Peers",
            )
        )
        if fit.get("slope") is not None:
            lo, hi = min(xs + [fit.get("x0") or xs[0]]), max(xs + [fit.get("x0") or xs[0]])
            fig.add_trace(
                go.Scatter(
                    x=[lo, hi],
                    y=[fit["intercept"] + fit["slope"] * lo, fit["intercept"] + fit["slope"] * hi],
                    mode="lines",
                    line={"color": charts.MUTED, "dash": "dash"},
                    name="Fit",
                )
            )
        if fit.get("implied") is not None:
            fig.add_trace(
                go.Scatter(
                    x=[fit["x0"]],
                    y=[fit["implied"]],
                    mode="markers+text",
                    text=[f"{c.get('company', {}).get('ticker', '')} implied {fit['implied']:.1f}x"],
                    textposition="bottom center",
                    marker={"size": 12, "symbol": "diamond", "color": charts.DOWN},
                )
            )
        charts._layout(fig, 320, fit.get("x_label", ""), mt.METHODS.get(method or "", (method,))[0])
        fig.update_xaxes(tickformat=".0%" if fit.get("x") != "roe" else ".0%")
        r2 = f" R² {fit['r2']:.2f}," if fit.get("r2") is not None else ""
        note = (
            f"{mt.METHODS.get(method or '', (method,))[0]} on {fit.get('x_label', '').lower()}:{r2} "
            f"slope {fit.get('slope') or 0:.1f}; implied {_x(fit.get('implied'))} at "
            f"{_x(fit.get('x0'), '%')}."
            if fit.get("slope") is not None
            else fit.get("note", "")
        )
        graph = html.Div(
            [dcc.Graph(figure=fig, config={"displayModeBar": False}), html.Small(note, className="erw-hint")]
        )
    return html.Div(
        [
            html.Small(f"Forward data: {c.get('source', '')}", className="erw-hint d-block mb-1"),
            html.Small(c["trailing_note"], className="erw-hint d-block mb-1")
            if c.get("trailing_note")
            else None,
            html.Div(
                dbc.Table([head, html.Tbody(body)], size="sm", className="erw-fin"),
                className="table-responsive",
            ),
            html.Small(
                "Left out of the median and the fit: "
                + "; ".join(
                    f"{r['ticker']}: {r['excluded_reason']}" for r in rows if r.get("excluded_reason")
                ),
                className="erw-hint d-block",
            )
            if any(r.get("excluded_reason") for r in rows)
            else None,
            graph,
        ]
    )


def signals_view(payload: dict[str, Any]) -> Any:
    """The accepted market signals, the newest of each kind, each linked to its source."""
    from erw.agents.stage5_signals import latest

    rows = []
    for s in latest(payload):
        link = html.A("source", href=s["url"], target="_blank", rel="noopener") if s.get("url") else None
        rows.append(
            html.Div(
                [
                    html.B(f"{s.get('name') or s['key']}: "),
                    html.Span(str(s["reading"]) + " "),
                    link,
                    html.Small(f" {s.get('source') or ''}", className="erw-hint"),
                ],
                className="mb-2",
            )
        )
    return html.Div(rows)


def broker_targets_view(payload: dict[str, Any]) -> Any:
    import plotly.graph_objects as go

    bt = payload.get("broker_targets") or {}
    notes = bt.get("notes") or []
    if not notes:
        return None
    fig = go.Figure()
    if bt.get("prices"):
        fig.add_trace(
            go.Scatter(
                x=[p[0] for p in bt["prices"]],
                y=[p[1] for p in bt["prices"]],
                mode="lines",
                line={"color": charts.MUTED, "width": 1.5},
                name="Share price",
            )
        )
    by: dict[str, list[dict[str, Any]]] = {}
    for n in notes:
        by.setdefault(n["broker"], []).append(n)
    symbol = {"raise": "triangle-up", "cut": "triangle-down"}
    for broker, rows in by.items():
        fig.add_trace(
            go.Scatter(
                x=[r["report_date"] for r in rows],
                y=[r["price_target"] for r in rows],
                mode="lines+markers",
                line={"shape": "hv", "width": 1.5},
                marker={"size": 9, "symbol": [symbol.get(r.get("pt_action"), "circle") for r in rows]},
                name=broker,
                text=[" ".join(x for x in (r.get("rating", ""), r.get("pt_action", "")) if x) for r in rows],
                hovertemplate="%{x}: $%{y:,.2f} %{text}<extra>" + broker + "</extra>",
            )
        )
    ours = (payload.get("price_target") or {}).get("target")
    if isinstance(ours, int | float):
        fig.add_hline(
            y=ours,
            line={"color": charts.DOWN, "dash": "dash"},
            annotation_text=f"This valuation ${ours:,.2f}",
            annotation_position="top left",
        )
    charts._layout(fig, 320, "", "Price target ($)")
    fig.update_layout(showlegend=True)
    latest = sorted((rows[-1] for rows in by.values()), key=lambda r: r["report_date"], reverse=True)
    tbl = dbc.Table(
        [
            html.Thead(
                html.Tr(
                    [
                        html.Th("Broker"),
                        html.Th("Latest note"),
                        html.Th("Rating"),
                        html.Th("Target", className="erw-num"),
                        html.Th("Before", className="erw-num"),
                        html.Th("vs this valuation", className="erw-num"),
                        html.Th("Source"),
                        html.Th(""),
                    ]
                )
            ),
            html.Tbody(
                [
                    html.Tr(
                        [
                            html.Td(r["broker"]),
                            html.Td(r["report_date"]),
                            html.Td(" ".join(x for x in (r.get("rating"), r.get("rating_action")) if x)),
                            html.Td(_money(r["price_target"]), className="erw-num"),
                            html.Td(
                                _money(r["prior_price_target"])
                                if isinstance(r.get("prior_price_target"), int | float)
                                else "–",
                                className="erw-num",
                            ),
                            html.Td(
                                _pct(r["price_target"] / ours - 1)
                                if isinstance(ours, int | float) and ours
                                else "–",
                                className="erw-num",
                            ),
                            html.Td(
                                f"{r.get('doc_title', '')}" + (f", p. {r['page']}" if r.get("page") else ""),
                                className="erw-muted",
                            ),
                            # the target taken apart on the Broker targets tab (the run is found there)
                            html.Td(
                                targets_page.open_button("", str(r["doc_id"]))
                                if str(r.get("doc_id") or "").startswith("doc_")
                                else ""
                            ),
                        ]
                    )
                    for r in latest
                ]
            ),
        ],
        size="sm",
        className="erw-fin",
    )
    src = f"Share price: {bt['price_source']}. " if bt.get("price_source") else ""
    return html.Div(
        [
            dcc.Graph(figure=fig, config={"displayModeBar": False}),
            html.Small(
                f"{src}Targets: your uploaded broker notes. Decode target: the arithmetic behind a target "
                "and the forecast period and growth it needs, beside what today's price needs.",
                className="erw-hint d-block mb-1",
            ),
            html.Div(tbl, className="table-responsive"),
        ]
    )


def bands_view(payload: dict[str, Any]) -> Any:
    import plotly.graph_objects as go

    bands = payload.get("multiple_bands") or {}
    pt = payload.get("price_target") or {}
    tabs = []
    for m, b in bands.items():
        fig = go.Figure(
            go.Scatter(x=b["dates"], y=b["values"], mode="lines", line={"color": charts.SERIES_1}, name=m)
        )
        for y, dash, lbl in (
            (b["mean"], "solid", "mean"),
            (b["plus1"], "dash", "+1σ"),
            (b["minus1"], "dash", "−1σ"),
        ):
            fig.add_hline(
                y=y,
                line_dash=dash,
                line_color=charts.MUTED,
                annotation_text=f"{lbl} {y:.1f}x",
                annotation_position="right",
            )
        if pt.get("method") == m and isinstance(pt.get("multiple"), int | float):
            fig.add_hline(
                y=pt["multiple"],
                line_color=charts.DOWN,
                annotation_text=f"target {pt['multiple']:.1f}x",
                annotation_position="left",
            )
        charts._layout(fig, 280, "", "x")
        z = f", now {b['z']:+.1f}σ from the mean" if b.get("z") is not None else ""
        tabs.append(
            dbc.Tab(
                [
                    dcc.Graph(figure=fig, config={"displayModeBar": False}),
                    html.Small(
                        f"{len(b['values'])} observations{z}. {b.get('source', '')}", className="erw-hint"
                    ),
                ],
                label=mt.METHODS.get(m, (m,))[0],
                tab_id=m,
            )
        )
    return dbc.Tabs(
        tabs, active_tab=pt.get("method") if pt.get("method") in bands else next(iter(bands), None)
    )


def _axis_titles(key: str) -> tuple[str, str]:
    return {
        "wacc_x_terminal_growth": ("WACC", "Terminal growth"),
        "exit_multiple_x_wacc": ("Exit multiple", "WACC"),
        "growth_x_margin": ("Revenue growth vs base case", "Operating margin change"),
        "target_multiple_x_metric": ("Target multiple", "Forward metric vs model"),
    }.get(key, ("", ""))


# ------------------------------------------------------------------ layout
def _num_input(id_: str, placeholder: str = "", step: Any = "any") -> dbc.Input:
    return dbc.Input(id=f"{P}-{id_}", type="number", step=step, placeholder=placeholder, size="sm")


def work_area() -> html.Div:
    rates_table = dash_table.DataTable(
        id=f"{P}-rates",
        columns=[
            {"name": "Input", "id": "input", "editable": False},
            {"name": "Value", "id": "value", "type": "numeric", "editable": True},
            {"name": "Unit", "id": "unit", "editable": False},
            {"name": "Source (required)", "id": "source", "editable": True},
            {"name": "Claim type", "id": "claim_type", "editable": True, "presentation": "dropdown"},
        ],
        dropdown={"claim_type": {"options": [{"label": CLAIM_LABELS[c], "value": c} for c in CLAIMS]}},
        data=[],
        editable=True,
        **TABLE_STYLE,
        style_cell_conditional=[
            {"if": {"column_id": "input"}, "minWidth": "220px"},
            {"if": {"column_id": "source"}, "minWidth": "260px"},
            {"if": {"column_id": "value"}, "width": "90px", "textAlign": "right"},
        ],
    )
    bridge_table = dash_table.DataTable(
        id=f"{P}-bridge",
        columns=[
            {"name": "Item", "id": "item", "editable": False},
            {"name": "Value", "id": "value", "type": "numeric", "editable": True},
        ],
        data=[],
        editable=True,
        **TABLE_STYLE,
        style_cell_conditional=[{"if": {"column_id": "value"}, "width": "140px", "textAlign": "right"}],
    )
    peers_table = dash_table.DataTable(
        id=f"{P}-peers",
        columns=[
            {"name": "Peer ticker", "id": "ticker", "editable": True},
            {"name": "Multiple", "id": "multiple", "editable": True, "presentation": "dropdown"},
            {"name": "Value (x)", "id": "value", "type": "numeric", "editable": True},
            {"name": "Source", "id": "source", "editable": True},
            {"name": "As of", "id": "date", "editable": True},
        ],
        dropdown={
            "multiple": {"options": [{"label": lbl, "value": k} for k, (lbl, _) in val.MULTIPLES.items()]}
        },
        data=[],
        editable=True,
        row_deletable=True,
        **TABLE_STYLE,
    )
    overrides_table = dash_table.DataTable(
        id=f"{P}-overrides",
        columns=[
            {"name": "Check", "id": "check", "editable": False},
            {"name": "Status", "id": "status", "editable": False},
            {"name": "Override reason (leave empty to keep it failing)", "id": "reason", "editable": True},
        ],
        data=[],
        editable=True,
        **TABLE_STYLE,
    )
    multiple_opts = [{"label": lbl, "value": k} for k, (lbl, _) in val.MULTIPLES.items()]
    inputs = html.Details(
        [
            html.Summary("Valuation inputs", className="erw-form-title"),
            _section(
                "Market data and timing",
                "bi-currency-dollar",
                [
                    dbc.Row(
                        [
                            dbc.Col(
                                [
                                    html.Label("Share price ($)", className="erw-label"),
                                    _num_input("price", "e.g. 159.20"),
                                ],
                                md=3,
                            ),
                            dbc.Col(
                                [
                                    html.Label("Price date", className="erw-label"),
                                    dbc.Input(id=f"{P}-price-date", type="date", size="sm"),
                                ],
                                md=3,
                            ),
                            dbc.Col(
                                [
                                    html.Label("Price source", className="erw-label"),
                                    dbc.Input(
                                        id=f"{P}-price-source",
                                        placeholder="e.g. Nasdaq close, broker quote",
                                        size="sm",
                                    ),
                                ],
                                md=6,
                            ),
                        ],
                        className="g-2 mb-2",
                    ),
                    dbc.Row(
                        [
                            dbc.Col(
                                [
                                    html.Label("Valuation date", className="erw-label"),
                                    dbc.Input(id=f"{P}-valuation-date", type="date", size="sm"),
                                ],
                                md=3,
                            ),
                            dbc.Col(
                                [
                                    html.Label("Discounting", className="erw-label"),
                                    dbc.Checklist(
                                        id=f"{P}-mid-year",
                                        options=[{"label": "Mid-year convention", "value": "mid"}],
                                        value=["mid"],
                                        switch=True,
                                    ),
                                ],
                                md=4,
                            ),
                        ],
                        className="g-2",
                    ),
                ],
            ),
            _section(
                "Discount rate and terminal value",
                "bi-percent",
                [
                    rates_table,
                    dbc.Row(
                        [
                            dbc.Col(
                                [
                                    html.Label("Exit multiple applies to", className="erw-label"),
                                    dbc.Select(
                                        id=f"{P}-exit-metric",
                                        options=[o for o in multiple_opts if o["value"] != "pe"],
                                        value="ev_ebit",
                                        size="sm",
                                    ),
                                ],
                                md=4,
                            ),
                            dbc.Col(
                                [
                                    html.Label("Terminal-year margin", className="erw-label"),
                                    dbc.Select(
                                        id=f"{P}-tv-normalise",
                                        options=[
                                            {
                                                "label": "By the rules (normalise thin or cyclical)",
                                                "value": "",
                                            },
                                            {"label": "The forecast's own final year", "value": "off"},
                                            {
                                                "label": "Mid-cycle: own reported average",
                                                "value": "mid_cycle",
                                            },
                                            {"label": "Mature peers' median", "value": "mature_peers"},
                                        ],
                                        value="",
                                        size="sm",
                                    ),
                                ],
                                md=4,
                            ),
                        ],
                        className="g-2 mt-2",
                    ),
                    dbc.Row(
                        [
                            dbc.Col(
                                [
                                    html.Label("Normalised operating margin (%)", className="erw-label"),
                                    _num_input("tv-margin", "none: by the rules"),
                                ],
                                md=2,
                            ),
                            dbc.Col(
                                [
                                    html.Label("Its source", className="erw-label"),
                                    dbc.Input(id=f"{P}-tv-margin-source", size="sm", placeholder="required"),
                                ],
                                md=4,
                            ),
                            dbc.Col(
                                [
                                    html.Label("EV / revenue exit multiple (x)", className="erw-label"),
                                    _num_input("tv-revx", "for thin earnings"),
                                ],
                                md=2,
                            ),
                            dbc.Col(
                                [
                                    html.Label("Its source", className="erw-label"),
                                    dbc.Input(id=f"{P}-tv-revx-source", size="sm", placeholder="required"),
                                ],
                                md=4,
                            ),
                        ],
                        className="g-2 mt-1",
                    ),
                    html.Div(
                        "When the final forecast year's operating profit is below 5% of revenue (a "
                        "loss-maker, a cyclical at a trough, a turnaround), a multiple on it or a "
                        "perpetuity of it is not a value. The terminal value then rests on a "
                        "normalised margin (the company's own average over its reported years, or the"
                        " median of at least three mature peers), on an EV / revenue exit multiple "
                        "you enter here, or the method is left out and the page says why. Industries "
                        "that normalise over the cycle (the industry library says which) use the mid-"
                        "cycle margin in any year.",
                        className="erw-muted small mt-1",
                    ),
                ],
                "Rates in %. This stage owns the discount rate, capital structure and terminal value "
                "(Stage 4 forecasts the cash flows). Every input needs its own source; values still on "
                "“Default” fail the sourcing check. Cost of debt and terminal growth are checked "
                "against the forecast's interest rate and final-year growth.",
            ),
            _section(
                "Method weights (%)",
                "bi-sliders",
                [
                    dbc.Row(
                        [
                            dbc.Col(
                                [html.Label("DCF, perpetuity", className="erw-label"), _num_input("w-perp")],
                                md=3,
                                id=f"{P}-w-perp-col",
                            ),
                            dbc.Col(
                                [
                                    html.Label("DCF, exit multiple", className="erw-label"),
                                    _num_input("w-exit"),
                                ],
                                md=3,
                                id=f"{P}-w-exit-col",
                            ),
                            dbc.Col(
                                [
                                    html.Label("Comparable companies", className="erw-label"),
                                    _num_input("w-comps"),
                                ],
                                md=3,
                            ),
                        ],
                        className="g-2",
                    ),
                ],
                "Applied to every case; must sum to 100%. Case weights come from the approved Stage 4 "
                "forecast.",
            ),
            _section(
                "Equity bridge",
                "bi-diagram-2",
                [
                    bridge_table,
                    dcc.Store(id=f"{P}-bridge-store"),
                    html.Label("Items from the filings (SEC XBRL)", className="erw-label mt-2"),
                    dash_table.DataTable(
                        id=f"{P}-bridge-items",
                        columns=[
                            {"name": "Item", "id": "label", "editable": False},
                            {"name": "$M", "id": "value", "type": "numeric", "editable": True},
                            {"name": "Equity", "id": "effect", "editable": False},
                            {
                                "name": "Include",
                                "id": "include",
                                "editable": True,
                                "presentation": "dropdown",
                            },
                            {"name": "Balance at", "id": "period", "editable": False},
                            {"name": "Source", "id": "source", "editable": False},
                        ],
                        dropdown={
                            "include": {
                                "options": [{"label": "yes", "value": "yes"}, {"label": "no", "value": "no"}]
                            }
                        },
                        tooltip_data=[],
                        data=[],
                        editable=True,
                        **TABLE_STYLE,
                    ),
                    html.Div(id=f"{P}-dilution"),
                    dbc.Input(
                        id=f"{P}-bridge-source",
                        placeholder="Source for the bridge items (filing, date)",
                        size="sm",
                        className="mt-2",
                    ),
                ],
                "Cash, debt and shares are pre-filled from the Stage 4 base year. Run the agent to add the "
                "other items from the latest filing (leases, minorities, investments, pensions, preferred) "
                "and treasury-stock diluted shares; with items present, the investments, leases, "
                "minorities and other totals above are their sums.",
            ),
            _section(
                "Comparable companies (optional)",
                "bi-people",
                [
                    dbc.Row(
                        [
                            dbc.Col(
                                [
                                    html.Label("Multiple used", className="erw-label"),
                                    dbc.Select(
                                        id=f"{P}-comps-multiple",
                                        options=multiple_opts,
                                        value="ev_ebit",
                                        size="sm",
                                    ),
                                ],
                                md=4,
                            ),
                            dbc.Col(
                                dbc.Button(
                                    [html.I(className="bi bi-plus-lg"), "Add peer"],
                                    id=f"{P}-add-peer",
                                    n_clicks=0,
                                    size="sm",
                                    color="outline-secondary",
                                ),
                                md=3,
                                className="d-flex align-items-end",
                            ),
                        ],
                        className="g-2 mb-2",
                    ),
                    peers_table,
                ],
                "Enter forward multiples yourself, each with its source and date (no licensed data is "
                "pulled). The median is applied to the company's first forecast year; give comps a "
                "weight above to use it.",
            ),
            _section(
                "Check overrides",
                "bi-shield-exclamation",
                [overrides_table],
                "Failing checks from the last calculation. A reason turns a fail into an accepted override.",
            ),
            html.Div(
                [
                    dbc.Button(
                        [html.I(className="bi bi-calculator"), "Calculate valuation"],
                        id=f"{P}-calc",
                        n_clicks=0,
                        color="primary",
                    ),
                    html.Span(id=f"{P}-msg", className="erw-muted"),
                ],
                className="d-flex gap-3 align-items-center mt-2",
            ),
        ],
        open=True,
        className="erw-form-section",
    )
    return html.Div(
        [
            html.Small(
                "Results update as you change any input (sliders, boxes, tables); Calculate valuation "
                "recalculates on demand. Press Save draft on the review-gate bar to keep them. "
                "The JSON is under “Advanced” below.",
                className="erw-hint d-block mb-3",
            ),
            share_basis_notice.layout(STAGE),
            target_panel(),
            rates_panel(),
            html.Div(id=f"{P}-street-targets"),
            inputs,
            html.Div(id=f"{P}-results", className="mt-3"),
            sanity_panel.layout(STAGE),
            trace_panel.layout(STAGE),
        ],
        className="erw-form",
    )


# ------------------------------------------------------------------ price-target panel
def _small_table(id_: str, columns: list[dict[str, Any]], **kw: Any) -> dash_table.DataTable:
    return dash_table.DataTable(id=f"{P}-{id_}", columns=columns, data=[], editable=True, **TABLE_STYLE, **kw)


def target_panel() -> html.Div:
    """Method (proposed by industry, overridable), target multiple x forward metric, its justification,
    cross-check multiples and the industry-only inputs."""
    opts = [{"label": mt.METHODS[k][0], "value": k} for k in TARGET_METHODS]
    return _section(
        "Price target",
        "bi-bullseye",
        [
            dcc.Store(id=f"{P}-method-store"),
            dcc.Store(id=f"{P}-pt-source"),  # where the target multiple came from (target.multiple_source)
            dcc.Store(id=f"{P}-peer-set"),
            terminal_panel.panel(
                "s5",
                "Street data (consensus, peers, history)",
                "Forward consensus (FY1-FY3, quarters), the Street target and ratings, peers' forward "
                "multiples and the stock's multiple history from Bloomberg, Capital IQ or FactSet. They feed "
                "the peer comps and target multiple here, the Street chips, the estimate-changes table "
                "and the "
                "Stage 6 market view.",
            ),
            html.Div(id=f"{P}-method-view", className="mb-2"),
            html.Div(id=f"{P}-mopt", className="mb-1"),
            html.Div(id=f"{P}-mopt-msg", className="mb-2 text-primary small"),
            dbc.Row(
                [
                    dbc.Col(
                        [
                            html.Label("Primary method", className="erw-label"),
                            dbc.Select(id=f"{P}-pt-method", options=opts, size="sm"),
                        ],
                        md=4,
                    ),
                    dbc.Col(
                        [html.Label("Target multiple (x)", className="erw-label"), _num_input("pt-multiple")],
                        md=2,
                    ),
                    dbc.Col(
                        [
                            html.Label("Bull case multiple", className="erw-label"),
                            _num_input("pt-up", "same"),
                        ],
                        md=2,
                    ),
                    dbc.Col(
                        [
                            html.Label("Bear case multiple", className="erw-label"),
                            _num_input("pt-down", "same"),
                        ],
                        md=2,
                    ),
                    dbc.Col(
                        [
                            html.Label("Horizon (months)", className="erw-label"),
                            _num_input("pt-horizon", "12"),
                        ],
                        md=2,
                    ),
                ],
                className="g-2 mb-2",
            ),
            html.Div(
                [
                    html.Label("Earnings basis for P/E and EV/EBITDA", className="erw-label me-2 mb-0"),
                    dbc.Select(
                        id=f"{P}-pt-basis",
                        options=[
                            {
                                "label": "As the Street (brokers' basis, else the company's headline)",
                                "value": "auto",
                            },
                            {"label": "GAAP", "value": "gaap"},
                            {
                                "label": "Non-GAAP (adjusted, from the Stage 4 non-GAAP layer)",
                                "value": "non_gaap",
                            },
                        ],
                        value="auto",
                        size="sm",
                        style={"maxWidth": "28rem"},
                    ),
                ],
                className="d-flex align-items-center gap-2 mb-2",
            ),
            dbc.Checklist(
                id=f"{P}-pt-dividends",
                options=[
                    {"label": "Add dividends paid over the horizon (total-return target)", "value": "div"}
                ],
                value=["div"],
                switch=True,
                className="mb-2",
            ),
            html.Label("Why this multiple (history, peers, growth)", className="erw-label"),
            dbc.Textarea(
                id=f"{P}-pt-justification",
                placeholder="e.g. 28x CY27 EPS: in line with the 5-year average (27x) and a 10% premium to "
                "peers for faster EPS growth (PEG 1.4x).",
                rows=2,
                className="mb-2",
            ),
            html.Div(id=f"{P}-pt-evidence", className="mb-2"),
            html.Div(
                [
                    html.Label(
                        "Price-target weights (%; blank = the primary method alone). Proposed from the "
                        "company's growth and profitability stage",
                        className="erw-label",
                    ),
                    _small_table(
                        "pt-weights",
                        [
                            {"name": "Method", "id": "label", "editable": False},
                            {"name": "Weight (%)", "id": "weight", "type": "numeric", "editable": True},
                        ],
                    ),
                    html.Div(
                        [
                            html.Label("EV/FCF on", className="erw-label me-2 mb-0"),
                            dbc.Select(
                                id=f"{P}-pt-fcf-basis",
                                options=[
                                    {
                                        "label": "FCF before SBC (the basis peers' FCF is quoted on)",
                                        "value": "pre_sbc",
                                    },
                                    {"label": "The model's unlevered FCF (after SBC)", "value": "model"},
                                ],
                                value="model",
                                size="sm",
                                style={"maxWidth": "24rem"},
                            ),
                        ],
                        className="d-flex align-items-center gap-2 my-2",
                    ),
                    dbc.Row(
                        [
                            dbc.Col(
                                [
                                    html.Label("SaaS DCF: SBC counted as", className="erw-label"),
                                    dbc.Select(
                                        id=f"{P}-saas-sbc",
                                        options=[
                                            {
                                                "label": "A cost (FCF after SBC, today's shares)",
                                                "value": "deduct",
                                            },
                                            {
                                                "label": "Dilution (FCF before SBC, shares SBC issues)",
                                                "value": "dilute",
                                            },
                                        ],
                                        value="deduct",
                                        size="sm",
                                    ),
                                ],
                                md=5,
                            ),
                            dbc.Col(
                                [
                                    html.Label("Terminal FCF margin after SBC (%)", className="erw-label"),
                                    _num_input("saas-margin", "mature peers"),
                                ],
                                md=3,
                            ),
                            dbc.Col(
                                [
                                    html.Label("EV/NTM revenue regressed on", className="erw-label"),
                                    dbc.Select(
                                        id=f"{P}-saas-regx",
                                        options=[
                                            {"label": "The better fit", "value": "best"},
                                            {"label": "NTM revenue growth", "value": "ntm_growth"},
                                            {"label": "Rule of 40", "value": "rule_of_40"},
                                        ],
                                        value="best",
                                        size="sm",
                                    ),
                                ],
                                md=4,
                            ),
                        ],
                        className="g-2 mb-2",
                        id=f"{P}-saas-row",
                    ),
                ],
                id=f"{P}-weights-wrap",
            ),
            html.Label(
                "Cross-check multiples (blank = the peer median, when at least 3 peers have one)",
                className="erw-label",
            ),
            _small_table(
                "pt-cross",
                [
                    {"name": "Method", "id": "label", "editable": False},
                    {"name": "Multiple (x)", "id": "multiple", "type": "numeric", "editable": True},
                ],
            ),
            html.Div(
                [
                    html.Label("Industry inputs", className="erw-label mt-2"),
                    _small_table(
                        "industry",
                        [
                            {"name": "Input", "id": "label", "editable": False},
                            {"name": "Value", "id": "value", "type": "numeric", "editable": True},
                            {"name": "Unit", "id": "unit", "editable": False},
                        ],
                    ),
                ],
                id=f"{P}-industry-wrap",
            ),
            html.Div(
                [
                    html.Label("Sum of the parts (segment metric $M x multiple)", className="erw-label mt-2"),
                    _small_table(
                        "sotp",
                        [
                            {"name": "Segment", "id": "segment", "editable": True},
                            {"name": "Metric", "id": "metric", "editable": True},
                            {"name": "Metric value ($M)", "id": "metric_value", "type": "numeric"},
                            {"name": "Multiple (x)", "id": "multiple", "type": "numeric"},
                        ],
                        row_deletable=True,
                    ),
                ],
                id=f"{P}-sotp-wrap",
            ),
        ],
        "Brokers set the target from a multiple that fits the business and use the DCF as a cross-check. "
        "The agent proposes the method from the industry and reported data (run it from the review bar); "
        "you can change it. The multiple applies to the forward metric 12 months out (from the Stage 4 "
        "model).",
    )


def guide_view(choice: dict[str, Any]) -> Any:
    """The industry's model guide, valuation part (None when the stored choice names no industry)."""
    from app.components import model_guide as guide_panel
    from erw.engine import model_guide as mg

    ind = choice.get("industry") or {}
    if not ind.get("module"):
        return None
    return guide_panel.panel(mg.for_module(str(ind["module"]), str(ind.get("how") or "")), part="valuation")


def method_view(choice: dict[str, Any]) -> Any:
    if not choice:
        return html.Small(
            "No method proposed yet: run the Stage 5 agent to get one for this industry, or pick one below.",
            className="erw-hint",
        )
    items = [
        guide_view(choice),
        html.Div(
            [html.Strong(f"{choice.get('label', '')}: "), (choice.get("primary") or {}).get("reason", "")],
        ),
        html.Ul(
            [
                html.Li(f"Cross-check, {c.get('label')}: {c.get('reason')}")
                for c in choice.get("cross_checks") or []
            ]
            + [
                html.Li(f"Not used, {c.get('label')}: {c.get('reason')}", className="erw-muted")
                for c in choice.get("excluded") or []
            ],
            className="mb-1",
        ),
        html.Small("Based on: " + "; ".join(choice.get("signals") or ["no signal"]), className="erw-hint"),
    ]
    r40 = choice.get("rule_of_40")
    if r40:
        items.append(
            html.Div(
                f"Rule of 40: growth {r40['growth']:.0%} + FCF margin {r40['fcf_margin']:.0%} = "
                f"{r40['score']:.0%} ({'passes' if r40['passes'] else 'below 40%'}).",
                className="erw-muted",
            )
        )
    return html.Div(items)


def _source_line(e: dict[str, Any]) -> Any:
    """One source of a method option: a broker report (page, sentence, its reason) or an SEC filing."""
    if e.get("kind") == "broker":
        mult = f" {e['multiple']:g}x" if e.get("multiple") else ""
        basis = f" {e['basis']}" if e.get("basis") else ""
        pt = e.get("price_target")
        pt_s = f", PT ${pt:,.0f}" if isinstance(pt, int | float) else ""
        bits: list[Any] = [
            html.Strong(f"{e.get('broker', '')}"),
            f" ({e.get('report_date', '')}{', ' + str(e['rating']) if e.get('rating') else ''}{pt_s})"
            f"{mult}{basis}",
            f", p.{e['page']}" if e.get("page") else "",
        ]
        if e.get("wacc"):
            bits.append(f", WACC {e['wacc']:.1%}")
        quote = str(e.get("quote") or "")[:300]
        if e.get("stated_reason") and str(e["stated_reason"])[:60] not in quote:
            bits.append(html.Em(f" Its reason: \u201c{e['stated_reason']}\u201d"))
        if e.get("multiple_check"):
            bits.append(html.Span(f" Check: {e['multiple_check']}.", className="text-warning"))
        if quote:
            bits.append(html.Div(f"\u201c{quote}\u201d", className="erw-hint"))
        return html.Li(bits)
    rng = e.get("range")
    what = " ".join(
        x
        for x in (
            str(e.get("metric") or ""),
            str(e.get("period") or ""),
            f"{rng[0]:g}x-{rng[1]:g}x" if rng else "",
        )
        if x
    )
    details = e.get("details") or {}
    dcf = "; ".join(
        f"{k.replace('_', ' ')} {v[0]:.1%}-{v[1]:.1%}"
        if k != "terminal_multiple"
        else f"exit {v[0]:g}x-{v[1]:g}x"
        for k, v in details.items()
        if isinstance(v, list) and len(v) == 2
    )
    if details.get("sbc"):
        dcf = "; ".join(x for x in (dcf, str(details["sbc"])) if x)
    return html.Li(
        [
            html.Strong(str(e.get("company") or "")),
            f" ({e.get('form', '')} {e.get('date', '')}{', a Stage 2 peer' if e.get('peer') else ''})",
            f", {e['advisor']}" if e.get("advisor") else "",
            f": {e.get('analysis', '')}",
            f", {what}" if what else "",
            f", {dcf}" if dcf else "",
            " (takeover basis: includes a control premium)" if e.get("takeover") else "",
            " ",
            html.A("filing", href=str(e.get("url") or ""), target="_blank", rel="noopener noreferrer"),
            html.Div(f"Peers chosen: {e['why_selected']}", className="erw-hint")
            if e.get("why_selected")
            else None,
        ]
    )


def method_options_view(opts: list[dict[str, Any]], research: dict[str, Any] | None) -> Any:
    """'Valuation methods to choose from': every method the broker reports, the fairness opinions or the
    industry rule name, with the sources, why analysts use it, what this company's figures say, and buttons
    to make it the primary method or a cross-check."""
    if not opts:
        return None
    rows = []
    for o in opts:
        k = o["method"]
        tags = []
        if o.get("n_brokers"):
            tags.append(f"{o['n_brokers']} broker report{'s' if o['n_brokers'] != 1 else ''}")
        if o.get("n_filings"):
            tags.append(f"{o['n_filings']} SEC filing{'s' if o['n_filings'] != 1 else ''}")
        if o.get("industry"):
            tags.append("industry rule: " + str(o["industry"]).split(":")[0])
        role = {"primary": "in use: primary", "cross_check": "in use: cross-check"}.get(o.get("role", ""), "")
        buttons: list[Any] = []
        if o.get("selectable") and k in TARGET_METHODS + ["dcf", "sotp"]:
            if k in TARGET_METHODS and o.get("role") != "primary":
                buttons.append(
                    dbc.Button(
                        "Use as primary",
                        id={"type": f"{P}-mopt-use", "method": k},
                        size="sm",
                        color="primary",
                        outline=True,
                        className="me-1",
                    )
                )
            if not o.get("role"):
                buttons.append(
                    dbc.Button(
                        "Add as cross-check",
                        id={"type": f"{P}-mopt-cross", "method": k},
                        size="sm",
                        color="secondary",
                        outline=True,
                    )
                )
        elif not o.get("selectable"):
            buttons.append(
                html.Small(
                    "Reference only: a sale-of-company analysis, not a price-target method here.",
                    className="erw-hint",
                )
            )
        body = [
            html.Div(o.get("captures", ""), className="erw-muted") if o.get("captures") else None,
            html.Div(
                html.Strong("Not applicable to this company: ") if not o.get("applies") else None,
            ),
            html.Div(o["not_applicable"], className="text-warning") if o.get("not_applicable") else None,
            html.Div([html.Strong("Why analysts use it"), html.Ul([html.Li(w) for w in o.get("why") or []])]),
            html.Div([html.Strong("For this company"), html.Ul([html.Li(w) for w in o["for_company"]])])
            if o.get("for_company")
            else None,
            html.Div([html.Strong("Watch"), html.Ul([html.Li(w) for w in o.get("cautions") or []])])
            if o.get("cautions")
            else None,
            html.Div(
                [html.Strong("Used by"), html.Ul([_source_line(e) for e in o["brokers"] + o["filings"]])]
            )
            if o["brokers"] or o["filings"]
            else None,
            html.Div(f"Industry library: {o['industry']}", className="erw-muted")
            if o.get("industry")
            else None,
            html.Div(buttons, className="mt-1") if buttons else None,
        ]
        rows.append(
            html.Details(
                [
                    html.Summary(
                        [
                            html.Strong(o["label"]),
                            f" \u2014 {', '.join(tags)}" if tags else "",
                            html.Span(f" ({role})", className="text-success") if role else "",
                            html.Span(" (not applicable)", className="erw-muted")
                            if not o.get("applies")
                            else "",
                        ]
                    ),
                    html.Div([b for b in body if b is not None], className="ms-3 mb-2"),
                ],
                open=bool(o.get("n_brokers")) and o.get("applies", True),
            )
        )
    note = []
    if research and research.get("filings"):
        note.append(
            html.Small(
                f"SEC merger filings (accepted {research.get('as_of', '')}): {research.get('note', '')}",
                className="erw-hint d-block",
            )
        )
    else:
        note.append(
            html.Small(
                "Fairness opinions from SEC merger filings appear here once the Stage 5 agent's "
                "inputs.method_research proposal is accepted.",
                className="erw-hint d-block",
            )
        )
    return html.Div(
        [
            html.Div(html.Strong("Valuation methods to choose from"), className="mt-2"),
            html.Small(
                "Every method your uploaded broker reports, SEC fairness opinions and the industry library "
                "name, most used first. Open one for the reasons and sources; the buttons change the method "
                "above "
                "(Calculate to update the target).",
                className="erw-hint d-block mb-1",
            ),
            *rows,
            *note,
        ]
    )


def apply_option(
    payload: dict[str, Any], opts: list[dict[str, Any]], method: str, role: str, rule: dict[str, Any]
) -> tuple[dict[str, Any], str]:
    """The payload with ``method`` as the primary method or a cross-check, and a message. Making it the
    primary clears the target multiple (it belonged to the old method) and names the brokers' multiples."""
    o = next((x for x in opts if x["method"] == method), None)
    if o is None:
        return payload, ""
    inputs = dict(payload.get("inputs") or {})
    base = inputs.get("method") or rule
    reason = mo.option_reason(o)
    if role == "primary":
        inputs["method"] = mo.with_primary(base, method, reason)
        target = {
            k: v
            for k, v in (inputs.get("target") or {}).items()
            if k not in ("multiple", "bull_multiple", "bear_multiple", "weights")
        }
        target["method"] = method
        inputs["target"] = target
        quoted = [
            f"{e['broker']} {e['multiple']:g}x" + (f" {e['basis']}" if e.get("basis") else "")
            for e in o["brokers"]
            if e.get("multiple")
        ]
        msg = (
            f"{o['label']} is now the primary method. Enter the target multiple"
            + (f" (your brokers: {'; '.join(quoted)})" if quoted else "")
            + ", then Calculate and Save draft."
        )
    else:
        inputs["method"] = mo.with_cross_check(base, method, reason)
        msg = f"{o['label']} added as a cross-check. Calculate and Save draft."
    if not o.get("applies"):
        msg += f" Note: {o.get('not_applicable', '')}"
    return {**payload, "inputs": inputs}, msg


def page_options(
    payload: dict[str, Any], inherited: dict[str, Any], run_id: str | None
) -> list[dict[str, Any]]:
    try:
        views = street_chip.for_run(run_id).views if run_id else []
    except Exception:  # uploaded reports are optional
        views = []
    inputs = payload.get("inputs") or {}
    return mo.options(
        views,
        inputs.get("method_research"),
        inherited.get(StageId.BUSINESS.key),
        inherited.get(StageId.FORECAST.key),
        inputs.get("method"),
    )


def target_evidence(payload: dict[str, Any]) -> Any:
    """What the target multiple stands against: current and DCF-implied multiple, peers, history."""
    pt = payload.get("price_target") or {}
    if not pt.get("method") or pt.get("method") not in mt.MULTIPLE_METHODS:
        return None
    src = pt.get("multiple_source") or {}
    rows: list[tuple[str, Any]] = []
    if src:
        rows.append(
            (
                "Source of the target multiple",
                f"{src.get('name')}" + (f": {src['text']}" if src.get("text") else ""),
            )
        )
    rows += [
        ("Current (NTM at today's price)", pt.get("current_multiple")),
        ("Implied by the DCF at the target date", pt.get("dcf_implied_multiple")),
    ]
    for case, name in (("downside", "Downside"), ("upside", "Upside")):
        c = (pt.get("cases") or {}).get(case) or {}
        if c.get("multiple") is not None:
            why = c.get("multiple_note") or (
                "same as the base case" if c["multiple"] == pt.get("multiple") else "typed on this page"
            )
            rows.append((f"{name} case multiple", f"{c['multiple']:.1f}x: {why}"))
    comps = payload.get("comps") or {}
    stat = (comps.get("stats") or {}).get(pt["method"]) or {}
    basis = ", trailing" if stat.get("basis") == "trailing" else ""
    if stat.get("median") is not None and stat.get("n", 0) >= val.MIN_PEERS_FOR_MEDIAN:
        rows.append((f"Peer median ({stat.get('n', 0)} peers{basis})", stat["median"]))
    elif stat.get("median") is not None:
        rows.append(
            (
                f"Peers ({stat.get('n', 0)} with this multiple{basis})",
                "not enough public peers for a median",
            )
        )
    bm = (payload.get("broker_multiples") or {}).get(pt["method"]) or {}
    for b in bm.get("brokers") or []:
        rows.append((f"{b.get('broker')} target multiple ({b.get('report_date', '')})", b.get("multiple")))
    fit = (comps.get("fits") or {}).get(pt["method"]) or {}
    if fit.get("implied") is not None:
        rows.append((f"Peer regression on growth (R² {fit.get('r2') or 0:.2f})", fit["implied"]))
    bands = (payload.get("multiple_bands") or {}).get(pt["method"]) or {}
    if bands.get("mean") is not None:
        rows.append(("History mean", bands["mean"]))
        rows.append(("History +1σ / −1σ", f"{bands['plus1']:.1f}x / {bands['minus1']:.1f}x"))
    if pt.get("justified_pb") is not None:
        what = "P/TBV" if pt.get("method") == "p_tbv" else "P/B"
        ret = pt.get("return_label") or "ROE"
        rows.append((f"Justified {what} ({ret} {pt.get('roe_fwd') or 0:.1%})", pt["justified_pb"]))
    return dbc.Table(
        html.Tbody(
            [
                html.Tr(
                    [
                        html.Td(label),
                        html.Td(
                            f"{v:.1f}x" if isinstance(v, int | float) else (v or "–"), className="erw-num"
                        ),
                    ]
                )
                for label, v in rows
            ]
        ),
        size="sm",
        className="erw-fin mb-0",
    )


def _xm(v: Any) -> str:
    return f"{v:.1f}x" if isinstance(v, int | float) else "–"


def saas_results(payload: dict[str, Any]) -> Any:
    """Software valuation detail: NTM multiples (company and peers, with sources), the growth-adjusted
    fit, and the SaaS DCF (SBC treatment, fade, terminal margin and its source)."""
    sa = payload.get("saas") or {}
    if not sa:
        return None
    c = sa.get("company_ntm") or {}
    med = sa.get("peer_medians") or {}
    reg = sa.get("regression") or {}
    d = (sa.get("dcf") or {}).get("base") or {}
    rows = [
        (
            "EV/NTM revenue",
            c.get("ev_ntm_revenue"),
            (med.get("ev_sales") or {}).get("median"),
            c.get("revenue_source"),
        ),
        (
            "EV/NTM FCF (before SBC)",
            c.get("ev_ntm_fcf"),
            (med.get("ev_fcf") or {}).get("median"),
            c.get("fcf_source"),
        ),
        ("EV/NTM FCF after SBC", c.get("ev_ntm_fcf_after_sbc"), None, c.get("fcf_source")),
    ]
    tbl = dbc.Table(
        [
            html.Thead(
                html.Tr(
                    [
                        html.Th("NTM multiple"),
                        html.Th(payload.get("ticker") or "Company", className="erw-num"),
                        html.Th("Peer median", className="erw-num"),
                        html.Th("Company basis"),
                    ]
                )
            ),
            html.Tbody(
                [
                    html.Tr(
                        [
                            html.Td(a),
                            html.Td(_xm(b), className="erw-num"),
                            html.Td(_xm(m), className="erw-num"),
                            html.Td(src or ""),
                        ]
                    )
                    for a, b, m, src in rows
                ]
            ),
        ],
        size="sm",
        className="erw-fin mb-1",
    )
    lines = [
        f"Stage: {(sa.get('stage') or {}).get('label', '')}.",
        f"EV today: {c.get('ev_source', 'no share price')}. "
        f"Peers: {sa.get('peer_source') or 'no peer multiples imported'}.",
        f"NTM revenue {_m(c.get('revenue'))}M vs LTM {_m(c.get('revenue_ltm'))}M "
        f"({c.get('revenue_ltm_source', '')}): "
        f"growth {_pct(c.get('growth'))}; FCF margin before SBC {_pct(c.get('fcf_pre_sbc_margin'))}; "
        f"Rule of 40 {_pct(c.get('rule_of_40'))}.",
        f"Growth-adjusted EV/NTM revenue: {reg.get('reason', 'not computed')}",
    ]
    if d and d.get("per_share") is None and d.get("note"):
        lines.append(str(d["note"]))
    elif d:
        lines += [
            f"SaaS DCF {_money(d.get('per_share'))} a share. {d.get('sbc_note', '')}",
            d.get("fade_note", ""),
            f"Terminal FCF margin after SBC {_pct((d.get('terminal_margin') or {}).get('value'))}: "
            f"{(d.get('terminal_margin') or {}).get('source', '')}. Terminal value "
            f"{_pct(d.get('tv_share'))} of EV.",
        ]
    elif sa.get("dcf") or {}:
        lines.append(next(iter(sa["dcf"].values())).get("note", ""))
    return html.Div(
        [html.H6("Software valuation (NTM multiples, growth-adjusted, SaaS DCF)", className="mt-3"), tbl]
        + [html.Div(x, className="erw-muted") for x in lines if x]
    )


def target_results(payload: dict[str, Any]) -> Any:
    pt = payload.get("price_target") or {}
    if not pt:
        return None
    price = pt.get("price")
    lines = []
    if pt.get("multiple") is not None and pt.get("metric_ntm_at_target") is not None:
        word = {"gaap": "GAAP ", "non_gaap": "non-GAAP "}.get(str(pt.get("earnings_basis") or ""), "")
        metric = word + str(pt.get("metric", "")).upper()
        per_share = pt.get("method") in ("pe", "p_b", "p_ffo")
        lines.append(
            f"{pt['multiple']:.1f}x × {metric} {'$' if per_share else ''}"
            f"{pt['metric_ntm_at_target']:,.2f}{'' if per_share else 'M'} ({pt.get('basis', '')})"
        )
        if not per_share and pt.get("ev") is not None:
            lines.append(
                f"EV {_m(pt['ev'])}M − net debt at target {_m(pt.get('net_debt_at_target'))}M "
                f"+ other bridge {_m(pt.get('other_bridge'))}M = equity {_m(pt.get('equity_value'))}M "
                f"÷ {pt.get('shares') or 0:,.0f}M shares"
            )
        if pt.get("dividends"):
            lines.append(f"+ dividends over the horizon {_money(pt['dividends'])} per share")
    if pt.get("weights_note"):
        lines.insert(0, pt["weights_note"])
        if pt.get("primary_target") is not None:
            lines.insert(1, f"Primary method alone: {_money(pt['primary_target'])}.")
    if pt.get("independence_note"):
        lines.insert(1 if pt.get("weights_note") else 0, pt["independence_note"])
    if pt.get("earnings_basis_note"):
        lines.append(pt["earnings_basis_note"])
    if pt.get("note"):
        lines.append(pt["note"])
    lines += [pt[k] for k in ("capital_note", "roe_note", "ffo_adjustment") if pt.get(k)]
    head = [
        html.Div(
            [
                html.Span(f"{_money(pt.get('target'))}", className="erw-stat-value me-2"),
                html.Span(
                    f"{_pct(pt.get('upside'))} vs {_money(price)}" if price else "",
                    className="erw-good" if (pt.get("upside") or 0) >= 0 else "erw-bad",
                ),
            ]
        ),
        *[html.Div(x, className="erw-muted") for x in lines],
    ]
    cases = pt.get("cases") or {}
    case_tbl = (
        dbc.Table(
            [
                html.Thead(
                    html.Tr(
                        [
                            html.Th("Case"),
                            html.Th("Multiple", className="erw-num"),
                            html.Th("Forward metric", className="erw-num"),
                            html.Th("Target", className="erw-num"),
                        ]
                    )
                ),
                html.Tbody(
                    [
                        html.Tr(
                            [
                                html.Td({"upside": "Bull", "downside": "Bear"}.get(c, c.capitalize())),
                                html.Td(f"{v.get('multiple') or 0:.1f}x", className="erw-num"),
                                html.Td(f"{v.get('metric') or 0:,.2f}", className="erw-num"),
                                html.Td(_money(v.get("target")), className="erw-num"),
                            ]
                        )
                        for c, v in cases.items()
                    ]
                    + (
                        [
                            html.Tr(
                                [
                                    html.Td("Probability-weighted"),
                                    html.Td(),
                                    html.Td(),
                                    html.Td(_money(pt.get("probability_weighted")), className="erw-num"),
                                ],
                                className="erw-strong",
                            )
                        ]
                        if pt.get("probability_weighted") is not None
                        else []
                    )
                ),
            ],
            size="sm",
            className="erw-fin",
        )
        if any(v.get("target") is not None for v in cases.values())
        else None
    )
    xs = pt.get("cross_checks") or []
    x_tbl = dbc.Table(
        [
            html.Thead(
                html.Tr(
                    [
                        html.Th("Cross-check"),
                        html.Th("Multiple", className="erw-num"),
                        html.Th("Value", className="erw-num"),
                        html.Th("vs target", className="erw-num"),
                        html.Th("Why"),
                    ]
                )
            ),
            html.Tbody(
                [
                    html.Tr(
                        [
                            html.Td(x.get("label")),
                            html.Td(
                                f"{_x(x.get('multiple'))} ({x['multiple_source']})"
                                if x.get("multiple") is not None and x.get("multiple_source")
                                else _x(x.get("multiple"))
                                if x.get("multiple") is not None
                                else "–",
                                className="erw-num",
                            ),
                            html.Td(_money(x.get("value")), className="erw-num"),
                            html.Td(
                                _pct(x["value"] / pt["target"] - 1)
                                if x.get("value") and pt.get("target")
                                else "–",
                                className="erw-num",
                            ),
                            html.Td(x.get("note") or x.get("reason") or ""),
                        ]
                    )
                    for x in xs
                ]
            ),
        ],
        size="sm",
        className="erw-fin",
    )
    return html.Div([*head, case_tbl, x_tbl if xs else None])


# ------------------------------------------------------------------ discount-rate sliders
SL, BX = f"{P}-rate-sl", f"{P}-rate-bx"
RATE_KEYS = [s.key for s in disc.RATE_SPECS]


def _rate_row(spec: disc.InputSpec) -> html.Div:
    return html.Div(
        [
            html.Div(
                [
                    html.Span(spec.label, className="erw-in-label"),
                    html.Span(spec.help, className="erw-in-help") if spec.help else None,
                    street_chip.chip(P, spec.key),
                ],
                className="erw-in-head",
            ),
            html.Div(
                [
                    html.Div(
                        dcc.Slider(
                            id={"type": SL, "key": spec.key},
                            min=spec.lo,
                            max=spec.hi,
                            step=spec.step,
                            marks=disc.rate_marks(spec.key),
                            updatemode="mouseup",
                            tooltip={"placement": "bottom", "always_visible": False},
                        ),
                        className="erw-in-slider",
                    ),
                    dbc.InputGroup(
                        [
                            dbc.Input(
                                id={"type": BX, "key": spec.key},
                                type="number",
                                step=spec.step,
                                min=spec.lo,
                                max=spec.hi,
                                debounce=True,
                                placeholder="market" if spec.key == "target_debt_weight" else "",
                            ),
                            dbc.InputGroupText(spec.unit) if spec.unit else None,
                        ],
                        size="sm",
                        className="erw-in-box",
                    ),
                ],
                className="erw-in-controls",
            ),
        ],
        id={"type": f"{P}-rate-row", "key": spec.key},
        className="erw-in-row",
    )


def rate_row_styles(payload: dict[str, Any], keys: list[str]) -> list[dict[str, str] | None]:
    """Each rate row's style, in ``keys`` order: the DCF-only inputs hidden when the DCF does not apply."""
    hide = not dcf_applies(payload)
    return [{"display": "none"} if hide and k in DCF_ONLY_RATES else None for k in keys]


def rates_panel() -> html.Div:
    groups = [
        html.Div(
            [
                html.Div(
                    [title, html.Span("applies to all cases", className="erw-in-scope")],
                    className="erw-in-group-title",
                ),
                *[_rate_row(s) for s in disc.RATE_SPECS if s.group == gid],
            ],
            className="erw-in-group",
        )
        for gid, title in disc.RATE_GROUPS.items()
    ]
    return html.Div(
        [
            html.Div(
                [html.I(className="bi bi-sliders"), "Discount rate & terminal value"],
                className="erw-form-title",
            ),
            html.Small(
                "Drag a slider or type in its box; the readout updates as you go. Give each input a source "
                "in the table under Valuation inputs, then press Calculate valuation.",
                className="erw-hint d-block mb-2",
            ),
            street_chip.ciq_import(P),
            html.Div(
                [html.Span("Street WACC", className="erw-label me-2"), street_chip.chip(P, "wacc")],
                className="erw-in-head mb-1",
            ),
            html.Div(id=f"{P}-dcf-note"),
            html.Div(id=f"{P}-rate-readout", className="erw-in-readout"),
            html.Div(groups, className="erw-in-groups"),
        ],
        className="erw-in-panel mb-3",
    )


def rate_values(rows: list[dict[str, Any]]) -> list[float | None]:
    """Display values for every slider, in RATE_KEYS order, from the rates table rows."""
    by_key = {r.get("key"): r for r in rows or []}
    return [_num((by_key.get(k) or {}).get("value")) for k in RATE_KEYS]


def set_rate(rows: list[dict[str, Any]], key: str, shown: float | None) -> list[dict[str, Any]]:
    """Rates table rows with one input's value changed (display units)."""
    out = []
    for r in rows or []:
        if r.get("key") == key:
            r = {**r, "value": shown, "claim_type": r.get("claim_type") or "analyst_assumption"}
        out.append(r)
    return out


def _rate_inputs(rows: list[dict[str, Any]]) -> dict[str, Any]:
    inputs: dict[str, Any] = {}
    for r in rows or []:
        key = r.get("key")
        if key in RATE_ROWS:
            v = _num(r.get("value"))
            if v is not None and RATE_ROWS[key][1] == "%":
                v = v / 100
            inputs[key] = {"value": v}
    return inputs


def rate_readout(rows: list[dict[str, Any]], dcf: bool = True) -> list[Any]:
    """Cost of equity, after-tax cost of debt, WACC and terminal WACC from the table rows. ``dcf``: False
    when the method choice leaves the DCF out; then only the cost of equity and terminal growth."""
    inputs = _rate_inputs(rows)
    rates = disc.rates(inputs)
    g, tw = rates.get("terminal_growth"), rates.get("terminal_wacc")
    if not dcf:
        ke = rates["cost_of_equity"]
        tiles_ke = [
            ("Cost of equity", ke, "risk-free + beta x ERP + premium"),
            ("Terminal growth", g, "must stay below the cost of equity"),
        ]
        return [
            html.Div(
                [
                    html.Div(t, className="erw-label"),
                    html.Div("-" if v is None else f"{v:.2%}", className="erw-stat-value"),
                    html.Div(n, className="erw-stat-sub"),
                ],
                className="erw-stat",
            )
            for t, v, n in tiles_ke
        ]
    weight = (inputs.get("target_debt_weight") or {}).get("value")
    if weight is not None:
        weight_note = f"debt weight {weight:.0%} (target)"
    else:
        weight_note = "equity only here; Calculate adds market weights from price and debt"
    if g is None or tw is None or g < tw:
        tw_note = "terminal growth must stay below this"
    else:
        tw_note = f"terminal growth {g:.1%} is not below it"
    tiles = [
        ("Cost of equity", rates["cost_of_equity"], "risk-free + beta x ERP + premium"),
        ("After-tax cost of debt", rates["after_tax_cost_of_debt"], "pre-tax x (1 - tax shield)"),
        ("WACC", rates["wacc"], weight_note),
        ("Terminal WACC", tw, tw_note),
    ]
    return [
        html.Div(
            [
                html.Div(t, className="erw-label"),
                html.Div("-" if v is None else f"{v:.2%}", className="erw-stat-value"),
                html.Div(n, className="erw-stat-sub"),
            ],
            className="erw-stat",
        )
        for t, v, n in tiles
    ]


# ------------------------------------------------------------------ Street consensus (pure, tested)
STREET_KEYS = [*RATE_KEYS, "wacc"]


def street_views(
    rows: list[dict[str, Any]],
    street_rows: list[dict[str, Any]],
    as_of: Any = None,
    views: list[dict[str, Any]] | None = None,
) -> tuple[list[Any], list[str], list[Any]]:
    """Chip children, classes and popover bodies for every rate input and the WACC (STREET_KEYS order)."""
    shown = dict(zip(RATE_KEYS, rate_values(rows), strict=True))
    wacc = disc.rates(_rate_inputs(rows)).get("wacc")
    shown["wacc"] = wacc * 100 if isinstance(wacc, (int, float)) else None
    out: tuple[list[Any], list[str], list[Any]] = ([], [], [])
    for k in STREET_KEYS:
        spec = disc.RATE_SPEC.get(k)
        scale, unit = (spec.scale, spec.unit) if spec else (100.0, "%")
        c = cons.consensus(k, [*street_rows, *cons.rows_from_views(views or [])], None, 5, as_of)
        children, cls, body = street_chip.render(c, shown.get(k), scale, unit)
        out[0].append(children)
        out[1].append(cls)
        out[2].append(body)
    return out


def street_targets(payload: dict[str, Any], views: list[dict[str, Any]], as_of: Any = None) -> html.Div:
    res = payload.get("results") or {}
    return street_chip.targets_panel(
        cons.targets(views, as_of), _num(res.get("weighted_value")), _num(res.get("share_price"))
    )


# ------------------------------------------------------------------ market data around the valuation
def market_blocks(
    inherited: dict[str, Any],
    peer_set: list[dict[str, Any]] | None,
    terminal: dict[str, Any] | None = None,
    views: list[dict[str, Any]] | None = None,
    price_range: dict[str, Any] | None = None,
    history: dict[str, list[dict[str, Any]]] | None = None,
    prices: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Peer comps, multiple bands, the imported terminal data and the football-field rows that are not
    valuation methods (broker targets, consensus target, 52-week range). Pure: the caller loads the data."""
    forecast = inherited.get(StageId.FORECAST.key) or {}
    business = inherited.get(StageId.BUSINESS.key) or {}
    ticker = str(((inherited.get(StageId.BRIEF.key) or {}).get("company") or {}).get("ticker") or "").upper()
    stage2 = [p for p in business.get("peers") or [] if isinstance(p, dict) and has_financials(p)]
    out: dict[str, Any] = {}
    comps = cp.build(terminal, peer_set, forecast, ticker, stage2)
    if comps["rows"]:
        out["comps"] = comps
    bands = cp.bands(terminal, ticker)
    if bands:
        out["multiple_bands"] = bands
    if terminal:
        out["market_data"] = {
            k: terminal.get(k)
            for k in ("source", "as_of", "filename", "company", "consensus", "fiscal_years")
        }
    bt = broker_targets(history, prices)
    if bt:
        out["broker_targets"] = bt
    bm = cp.broker_multiples(views)
    if bm:
        out["broker_multiples"] = bm
    extra: list[dict[str, Any]] = []
    pts = [
        float(v["price_target"])
        for v in views or []
        if isinstance(v, dict)
        and isinstance(v.get("price_target"), int | float)
        and not v.get("peer")
        and v.get("source_kind") != "aggregator"
    ]
    if pts:
        pts.sort()
        extra.append(
            {
                "kind": "broker",
                "label": f"Broker price targets ({len(pts)})",
                "low": pts[0],
                "high": pts[-1],
                "mid": pts[len(pts) // 2],
            }
        )
    for v in views or []:
        if isinstance(v, dict) and v.get("source_kind") == "aggregator" and v.get("price_target"):
            extra.append(
                {
                    "kind": "consensus",
                    "label": f"{v.get('broker')} target ({v.get('report_date', '')})",
                    "mid": v["price_target"],
                    "low": v.get("price_target_low"),
                    "high": v.get("price_target_high"),
                }
            )
    if price_range and price_range.get("low") and price_range.get("high"):
        extra.append(
            {
                "kind": "52w",
                "label": "52-week range",
                "low": price_range["low"],
                "high": price_range["high"],
                "mid": price_range.get("last"),
                "source": price_range.get("source", ""),
            }
        )
    if extra:
        out["football_extra"] = extra
    return out


def load_market(inherited: dict[str, Any], run_id: str | None, peer_set: Any) -> dict[str, Any]:
    """market_blocks with the data loaded: terminal snapshot, Street views, 52-week range (cached)."""
    from erw.ingest import market_data as md
    from erw.services import street

    ticker = str(((inherited.get(StageId.BRIEF.key) or {}).get("company") or {}).get("ticker") or "").upper()
    if not ticker:
        return {}
    terminal = street.load_terminal(ticker)
    try:
        views = street_chip.for_run(run_id).views
    except Exception:  # noqa: BLE001 - Street data is optional
        views = []
    rng = None
    try:
        h = md.price_history(ticker, "1y", "1d")
        if h and h.get("points"):
            closes = [c for _, c in h["points"]]
            rng = {"low": min(closes), "high": max(closes), "last": h.get("last"), "source": h["source"]}
    except Exception:  # noqa: BLE001 - offline
        rng = None
    history: dict[str, list[dict[str, Any]]] = {}
    prices = None
    try:
        from erw.services import research_docs

        history = research_docs.broker_history(run_id)
        if any(e.get("price_target") for v in history.values() for e in v):
            prices = md.price_history(ticker)  # 5 years weekly, cached a day
    except Exception:  # noqa: BLE001 - uploaded notes and prices are optional
        prices = None
    return market_blocks(
        inherited, peer_set if isinstance(peer_set, list) else [], terminal, views, rng, history, prices
    )


def with_peer_medians(
    inputs: dict[str, Any], comps: dict[str, Any] | None, brokers: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The inputs with the peer median of each multiple (``target.peer_medians``), so a cross-check with no
    typed multiple uses the peers' median and says so. Stored with the inputs: the saved payload then
    recomputes to the same values."""
    stats = (comps or {}).get("stats") or {}
    med = {
        m: {
            "median": v.get("median"),
            "n": v.get("n"),
            "basis": v.get("basis", "forward"),
            "source": (comps or {}).get("source", ""),
        }
        for m, v in stats.items()
        if isinstance(v, dict) and isinstance(v.get("median"), int | float)
    }
    target = {**(inputs.get("target") or {}), "peer_medians": med}
    pts = sv.peer_points(comps)
    if pts:
        target["peer_points"] = pts  # the SaaS NTM multiples and growth regression read these
    if brokers:
        target["broker_multiples"] = brokers
    return {**inputs, "target": target}


def broker_targets(
    history: dict[str, list[dict[str, Any]]] | None, prices: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Dated broker price targets from the uploaded reports (``research_docs.broker_history``), with the
    share price since the first note. Empty without a dated target."""
    notes = [
        {
            "broker": broker,
            "report_date": str(e.get("report_date"))[:10],
            "price_target": float(e["price_target"]),
            "prior_price_target": e.get("prior_price_target"),
            "pt_action": e.get("pt_action", ""),
            "rating": e.get("rating", ""),
            "rating_action": e.get("rating_action", ""),
            "doc_title": e.get("doc_title", ""),
            "page": e.get("page"),
        }
        for broker, entries in (history or {}).items()
        for e in entries or []
        if isinstance(e, dict)
        and isinstance(e.get("price_target"), int | float)
        and re.match(r"\d{4}-\d{2}-\d{2}", str(e.get("report_date") or ""))
    ]
    if not notes:
        return {}
    notes.sort(key=lambda n: (n["report_date"], n["broker"]))
    first = notes[0]["report_date"]
    pts = [[d, c] for d, c in (prices or {}).get("points") or [] if d >= first]
    return {"notes": notes, "prices": pts, "price_source": (prices or {}).get("source", "") if pts else ""}


# ------------------------------------------------------------------ live recompute (pure, tested)
def terminal_status(snap: dict[str, Any] | None) -> str:
    if not snap:
        return "No terminal export for this company yet."
    parts = []
    if snap.get("consensus"):
        parts.append(f"{len(snap['consensus'])} consensus metrics")
    if snap.get("peers"):
        parts.append(f"{len(snap['peers'])} peers")
    if snap.get("history"):
        n = sum(len(v) for v in snap["history"].values())
        parts.append(f"{n} multiple histories")
    if (snap.get("company") or {}).get("beta_adjusted"):
        parts.append("beta")
    warn = f" Check: {' '.join(snap.get('warnings') or [])}" if snap.get("warnings") else ""
    return (
        f"{snap.get('source')} export as of {snap.get('as_of')} ({snap.get('filename')}): "
        + ", ".join(parts)
        + "."
        + warn
    )


def recompute(
    form: dict[str, Any],
    payload: dict[str, Any],
    forecast: dict[str, Any],
    prev: dict[str, Any] | None = None,
    market: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """The draft payload with the valuation recomputed from the form, or None when nothing changed.

    Returns (new payload or None, message). None means "leave the payload alone", which is what stops the
    payload -> form -> recompute loop."""
    if not forecast:
        return None, "No approved forecast: approve Stage 4 first."
    comps = (market or {}).get("comps") or payload.get("comps")
    brokers = (market or {}).get("broker_multiples") or payload.get("broker_multiples")
    out = val.compute(forecast, with_peer_medians(inputs_from_form(form, forecast), comps, brokers), prev)
    merged = {**payload, **out, **(market or {})}
    fails = sum(c["status"] == "fail" for c in out["checks"])
    msg = (
        f"Updated. {fails} check{'s' if fails != 1 else ''} failing."
        if fails
        else "Updated. All checks pass."
    ) + " Press Save draft to keep it."
    if json.dumps(merged, sort_keys=True, default=str) == json.dumps(payload, sort_keys=True, default=str):
        return None, msg
    return merged, msg


# ------------------------------------------------------------------ callbacks
FORM_IDS = [
    ("price", "value"),
    ("price-date", "value"),
    ("price-source", "value"),
    ("valuation-date", "value"),
    ("mid-year", "value"),
    ("exit-metric", "value"),
    ("tv-normalise", "value"),
    ("tv-margin", "value"),
    ("tv-margin-source", "value"),
    ("tv-revx", "value"),
    ("tv-revx-source", "value"),
    ("comps-multiple", "value"),
    ("w-perp", "value"),
    ("w-exit", "value"),
    ("w-comps", "value"),
    ("rates", "data"),
    ("bridge", "data"),
    ("bridge-source", "value"),
    ("bridge-items", "data"),
    ("bridge-store", "data"),
    ("peers", "data"),
    ("overrides", "data"),
    ("method-store", "data"),
    ("pt-source", "data"),
    ("pt-method", "value"),
    ("pt-multiple", "value"),
    ("pt-up", "value"),
    ("pt-down", "value"),
    ("pt-horizon", "value"),
    ("pt-dividends", "value"),
    ("pt-justification", "value"),
    ("pt-basis", "value"),
    ("pt-fcf-basis", "value"),
    ("pt-weights", "data"),
    ("saas-sbc", "value"),
    ("saas-margin", "value"),
    ("saas-regx", "value"),
    ("pt-cross", "data"),
    ("industry", "data"),
    ("sotp", "data"),
    ("peer-set", "data"),
]
FORM_KEYS = [
    "price",
    "price_date",
    "price_source",
    "valuation_date",
    "mid_year",
    "exit_metric",
    "tv_normalise",
    "tv_margin",
    "tv_margin_source",
    "tv_revx",
    "tv_revx_source",
    "comps_multiple",
    "w_perp",
    "w_exit",
    "w_comps",
    "rates",
    "bridge",
    "bridge_source",
    "bridge_items",
    "bridge_store",
    "peers",
    "overrides",
    "method_store",
    "pt_source",
    "pt_method",
    "pt_multiple",
    "pt_up",
    "pt_down",
    "pt_horizon",
    "pt_dividends",
    "pt_justification",
    "pt_basis",
    "pt_fcf_basis",
    "pt_weights",
    "saas_sbc",
    "saas_margin",
    "saas_regx",
    "pt_cross",
    "industry",
    "sotp",
    "peer_set",
]


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    payload_id, inherited_id = pid("payload", STAGE), pid("inherited", STAGE)
    sanity_panel.register_callbacks(app, STAGE, payload_id, inherited_id)
    share_basis_notice.register_callbacks(app, STAGE, payload_id, inherited_id)
    trace_panel.register_callbacks(app, STAGE, payload_id, inherited_id)

    @app.callback(
        Output(f"{P}-results", "children"),
        *[Output(f"{P}-{i}", prop) for i, prop in FORM_IDS],
        Input(payload_id, "value"),
        State(inherited_id, "children"),
    )
    def _render(payload_text, inherited_text):  # type: ignore[no-untyped-def]
        payload = load(payload_text)
        forecast = load(inherited_text).get(StageId.FORECAST.key) or {}
        f = form_values(payload, forecast)
        return (results(payload), *[f[k] for k in FORM_KEYS])

    @app.callback(
        Output(f"{P}-mopt", "children"),
        Input(payload_id, "value"),
        Input(inherited_id, "children"),
        State("research-run", "value"),
    )
    def _mopt(payload_text, inherited_text, run_id):  # type: ignore[no-untyped-def]
        payload, inherited = load(payload_text), load(inherited_text)
        if not inherited.get(StageId.FORECAST.key):
            return None
        return method_options_view(
            page_options(payload, inherited, run_id), (payload.get("inputs") or {}).get("method_research")
        )

    @app.callback(
        Output(payload_id, "value", allow_duplicate=True),
        Output(f"{P}-mopt-msg", "children"),
        Input({"type": f"{P}-mopt-use", "method": ALL}, "n_clicks"),
        Input({"type": f"{P}-mopt-cross", "method": ALL}, "n_clicks"),
        State(payload_id, "value"),
        State(inherited_id, "children"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _mopt_pick(use, cross, payload_text, inherited_text, run_id):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        if not isinstance(trig, dict) or not any(c for c in (*(use or []), *(cross or [])) if c):
            return no_update, no_update
        clicked = ctx.triggered[0].get("value") if ctx.triggered else None
        if not clicked:
            return no_update, no_update
        payload, inherited = load(payload_text), load(inherited_text)
        if not payload and payload_text is None:
            return no_update, "Start a draft for this stage first (New draft / re-run)."
        opts = page_options(payload, inherited, run_id)
        rule = mt.choose(
            mt.facts_from(inherited.get(StageId.BUSINESS.key), inherited.get(StageId.FORECAST.key))
        ).as_dict()
        role = "primary" if trig.get("type") == f"{P}-mopt-use" else "cross_check"
        new, msg = apply_option(payload, opts, str(trig.get("method")), role, rule)
        if not msg:
            return no_update, no_update
        return json.dumps(new, indent=2, default=str), msg

    @app.callback(
        Output(f"{P}-method-view", "children"),
        Output(f"{P}-pt-evidence", "children"),
        Output(f"{P}-industry-wrap", "style"),
        Output(f"{P}-sotp-wrap", "style"),
        Output(f"{P}-dilution", "children"),
        Output({"type": f"{P}-rate-row", "key": ALL}, "style"),
        Output(f"{P}-dcf-note", "children"),
        Output(f"{P}-w-perp-col", "style"),
        Output(f"{P}-w-exit-col", "style"),
        Output(f"{P}-saas-row", "style"),
        Input(payload_id, "value"),
    )
    def _method(payload_text):  # type: ignore[no-untyped-def]
        payload = load(payload_text)
        choice = (payload.get("inputs") or {}).get("method") or {}
        hide = {"display": "none"}
        sotp = any(c.get("method") == "sotp" for c in choice.get("cross_checks") or [])
        keys = [o["id"]["key"] for o in ctx.outputs_list[5]]
        no_dcf = hide if not dcf_applies(payload) else None
        return (
            method_view(choice),
            target_evidence(payload),
            None if choice.get("industry_inputs") else hide,
            None if sotp else hide,
            dilution_view(payload.get("inputs") or {}),
            rate_row_styles(payload, keys),
            dcf_note(payload),
            no_dcf,
            no_dcf,
            None if choice.get("stage") else hide,
        )

    @app.callback(
        Output(f"{P}-dcf", "children"),
        Input(f"{P}-dcf-case", "value"),
        State(payload_id, "value"),
        prevent_initial_call=True,
    )
    def _dcf_case(case, payload_text):  # type: ignore[no-untyped-def]
        return dcf_table(load(payload_text), case or "base")

    @app.callback(
        Output(f"{P}-peers", "data", allow_duplicate=True),
        Input(f"{P}-add-peer", "n_clicks"),
        State(f"{P}-peers", "data"),
        State(f"{P}-comps-multiple", "value"),
        prevent_initial_call=True,
    )
    def _add_peer(n, rows, multiple):  # type: ignore[no-untyped-def]
        if not n:
            return no_update
        return [
            *(rows or []),
            {
                "ticker": "",
                "multiple": multiple or "ev_ebit",
                "value": None,
                "source": "",
                "date": date.today().isoformat(),
            },
        ]

    @app.callback(
        Output(payload_id, "value", allow_duplicate=True),
        Output(f"{P}-msg", "children"),
        Input(f"{P}-calc", "n_clicks"),
        *[State(f"{P}-{i}", prop) for i, prop in FORM_IDS],
        State(payload_id, "value"),
        State(inherited_id, "children"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _calculate(n, *args):  # type: ignore[no-untyped-def]
        if not n or ctx.triggered_id != f"{P}-calc":
            return no_update, no_update
        form = dict(zip(FORM_KEYS, args[: len(FORM_KEYS)], strict=True))
        payload_text, inherited_text, run_id = args[len(FORM_KEYS) :]
        inherited = load(inherited_text)
        forecast = inherited.get(StageId.FORECAST.key) or {}
        if not forecast:
            return no_update, "No approved forecast: approve Stage 4 first."
        payload = load(payload_text)
        if not payload and payload_text is None:
            return no_update, "Start a draft for this stage first (New draft / re-run)."
        ticker = ((inherited.get(StageId.BRIEF.key) or {}).get("company") or {}).get("ticker", "")
        try:
            prev = previous_valuation(ticker, run_id)
        except Exception:  # bridge is optional; never block the calculation on it
            prev = None
        market = load_market(inherited, run_id, form.get("peer_set"))
        inputs = with_peer_medians(
            inputs_from_form(form, forecast), market.get("comps"), market.get("broker_multiples")
        )
        out = val.compute(forecast, inputs, prev)
        merged = {**payload, **out, **market}
        fails = sum(c["status"] == "fail" for c in out["checks"])
        msg = (
            f"Calculated. {fails} check{'s' if fails != 1 else ''} failing."
            if fails
            else "Calculated. All checks pass."
        )
        return json.dumps(merged, indent=2, default=str), msg + " Press Save draft to keep it."

    @app.callback(
        Output(payload_id, "value", allow_duplicate=True),
        Output(f"{P}-msg", "children", allow_duplicate=True),
        Output(f"{P}-results", "children", allow_duplicate=True),
        Output(f"{P}-overrides", "data", allow_duplicate=True),
        *[Input(f"{P}-{i}", prop) for i, prop in FORM_IDS],
        State(payload_id, "value"),
        State(inherited_id, "children"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _live(*args):  # type: ignore[no-untyped-def]
        """Recompute on every input change (sliders write the rates table, so they count too) and draw
        the results here: Dash does not re-run ``_render`` for a payload this callback wrote, because
        that would close the loop payload -> form -> recompute."""
        form = dict(zip(FORM_KEYS, args[: len(FORM_KEYS)], strict=True))
        payload_text, inherited_text, run_id = args[len(FORM_KEYS) :]
        if not run_id or payload_text is None:
            return no_update, no_update, no_update, no_update
        try:
            if workflow().status(run_id, STAGE) != "draft":
                return (
                    no_update,
                    "Not a draft: start a new draft to change the valuation.",
                    no_update,
                    no_update,
                )
        except Exception:  # noqa: BLE001 - no run or stage yet: nothing to recompute
            return no_update, no_update, no_update, no_update
        inherited = load(inherited_text)
        forecast = inherited.get(StageId.FORECAST.key) or {}
        ticker = ((inherited.get(StageId.BRIEF.key) or {}).get("company") or {}).get("ticker", "")
        try:
            prev = previous_valuation(ticker, run_id)
        except Exception:  # noqa: BLE001 - the bridge is optional; never block on it
            prev = None
        payload = load(payload_text)
        try:
            market = load_market(inherited, run_id, form.get("peer_set"))
            merged, msg = recompute(form, payload, forecast, prev, market)
        except Exception as exc:  # noqa: BLE001 - half-typed inputs: show, don't crash
            return no_update, f"Not updated: {exc}", no_update, no_update
        if merged is None:
            return no_update, msg, results(payload) if payload.get("results") else no_update, no_update
        # a check that starts or stops failing needs its row in the override table now, not after the
        # next full render; rows are only replaced when the list of checks changes, so typing is safe
        rows = override_rows(merged)
        same = [r["check"] for r in rows] == [r.get("check") for r in form.get("overrides") or []]
        return (
            json.dumps(merged, indent=2, default=str),
            msg,
            results(merged),
            no_update if same else rows,
        )

    @app.callback(
        Output({"type": SL, "key": ALL}, "value"),
        Output({"type": BX, "key": ALL}, "value"),
        Output(f"{P}-rates", "data", allow_duplicate=True),
        Output(f"{P}-rate-readout", "children"),
        Input({"type": SL, "key": ALL}, "value"),
        Input({"type": BX, "key": ALL}, "value"),
        Input(f"{P}-rates", "data"),
        State(payload_id, "value"),
        prevent_initial_call=True,
    )
    def _rates_sync(sliders, boxes, rows, payload_text):  # type: ignore[no-untyped-def]
        """Sliders, boxes and the rates table stay equal; whichever changed wins."""
        trig = ctx.triggered_id
        if isinstance(trig, dict) and trig.get("key") in RATE_KEYS:
            key = trig["key"]
            i = RATE_KEYS.index(key)
            raw = boxes[i] if trig.get("type") == BX else sliders[i]
            shown = disc.clamp_rate(key, raw)
            if shown is None and key != "target_debt_weight":
                return no_update, no_update, no_update, no_update
            rows = set_rate(rows, key, shown)
        values = rate_values(rows)
        return values, values, rows, rate_readout(rows, dcf_applies(load(payload_text)))

    @app.callback(
        Output({"type": f"{P}-street", "key": ALL}, "children"),
        Output({"type": f"{P}-street", "key": ALL}, "className"),
        Output({"type": f"{P}-street-body", "key": ALL}, "children"),
        Output(f"{P}-street-targets", "children"),
        Input(f"{P}-rates", "data"),
        Input(payload_id, "value"),
        Input(f"{P}-street-ver", "data"),
        State("research-run", "value"),
    )
    def _street(rows, payload_text, _ver, run_id):  # type: ignore[no-untyped-def]
        data = street_chip.for_run(run_id)
        chips, classes, bodies = street_chip.in_layout_order(
            STREET_KEYS, street_views(rows or [], data.rows, None, data.views), ctx.outputs_list[0]
        )
        return chips, classes, bodies, street_targets(load(payload_text), data.views)

    street_chip.register_import(app, P)

    @app.callback(
        Output(f"{P}-street-ver", "data", allow_duplicate=True),
        Input({"type": "term-ver", "where": "s5"}, "data"),
        State(f"{P}-street-ver", "data"),
        prevent_initial_call=True,
    )
    def _terminal(term_ver, ver):  # type: ignore[no-untyped-def]
        """A terminal export was imported: recompute with the new market data."""
        return (ver or 0) + 1 if term_ver else no_update
