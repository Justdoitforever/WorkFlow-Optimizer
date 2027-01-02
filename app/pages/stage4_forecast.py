"""Stage 4 work area: assumptions grid per case, integrated statements and model checks (blueprint 2.2 D).

The stage payload textarea (``pid("payload", 4)``) stays the single record the review gate saves. One
circular callback keeps everything in step:

* payload changes (draft created, proposal accepted, JSON edited) -> the engine recalculates statements
  and checks; the payload is rewritten only if they changed; tables are redrawn
* the analyst edits the grid (driver values in %, outlier justification) -> assumptions for that case are
  updated in the payload and the model recalculates

* the analyst moves a slider or types in its box (revenue growth path, margins, capex, D&A, working
  capital, operating tax rate, payout, interest, case weights) -> slider and box are synced, the input is
  written into the payload (erw.engine.discount) and the model recalculates; guard-rail warnings refresh

Discount rate, capital structure and terminal value are Stage 5 inputs (the forecast is the cash flows;
Stage 5 prices them), so changing them never reopens the forecast.

Press Save draft on the review-gate bar to keep the recalculated model.
"""

from __future__ import annotations

import json
from typing import Any

import dash_bootstrap_components as dbc
import plotly.utils
from dash import ALL, Input, Output, State, ctx, dash_table, dcc, html, no_update, set_props

from app.components import (
    case_shocks_panel,
    driver_rank,
    driver_tree,
    estimate_changes_panel,
    non_gaap_panel,
    retail_view,
    sanity_panel,
    share_basis_notice,
    street_chip,
    trace_panel,
)
from app.components.stage_panel import pid
from app.services import workflow
from erw.domain.models import StageId
from erw.engine import bank_model, case_edits, model3, retail_model
from erw.engine import consensus as cons
from erw.engine import discount as disc
from erw.engine import inputs_catalog as catalog
from erw.engine.forecast import (
    CASES,
    DRIVERS,
    _drivers_by_case,
    recalc,
    required_drivers,
    settings_of,
    with_years,
)
from erw.engine.history import base_gap, history_table

STAGE = StageId.FORECAST
P = "fc"

CHECK_LABELS = {
    "all_drivers_complete": "Every driver set for every year",
    **model3.CHECKS,
    **bank_model.CHECKS,
}
# statement rows: (key, label, style, sign); style item | subtotal | ratio | memo | shares | per_share
# sign -1 shows a cost as a bracketed (negative) number
Row = tuple[str, str, str, int]
IS_ROWS: list[Row] = [
    ("revenue", "Revenue", "subtotal", 1),
    ("subscription_revenue", "   Subscription / recurring revenue", "item", 1),
    ("services_revenue", "   Services and other revenue", "item", 1),
    ("cogs", "Cost of revenue", "item", -1),
    ("gross_profit", "Gross profit", "subtotal", 1),
    ("gross_margin", "Gross margin", "ratio", 1),
    ("rd", "Research and development", "item", -1),
    ("sales_marketing", "Sales and marketing", "item", -1),
    ("general_admin", "General and administrative", "item", -1),
    ("sga", "Selling, general and administrative", "item", -1),
    ("other_opex", "Other operating expenses", "item", -1),
    ("operating_expenses", "Total operating expenses", "item", -1),
    ("operating_income", "Operating income (EBIT)", "subtotal", 1),
    ("operating_margin", "Operating margin", "ratio", 1),
    ("interest_income", "Interest income", "item", 1),
    ("interest_expense", "Interest expense", "item", -1),
    ("other_income", "Other income (expense) and minority interests, pre-tax", "item", 1),
    ("pretax_income", "Pre-tax income", "subtotal", 1),
    ("income_tax", "Income tax", "item", -1),
    ("tax_rate", "Effective tax rate", "ratio", 1),
    ("net_income", "Net income", "subtotal", 1),
    ("net_margin", "Net margin", "ratio", 1),
    ("sbc", "Memo: stock-based compensation (in costs above)", "memo", 1),
    ("da", "Memo: depreciation and amortization (in costs above)", "memo", 1),
    ("ebitda", "EBITDA", "memo", 1),
    ("diluted_shares", "Diluted shares (millions, average)", "shares", 1),
    ("eps_diluted", "Diluted EPS ($)", "per_share", 1),
    ("dps", "Dividends per share ($)", "per_share", 1),
]
BS_ROWS: list[Row] = [
    ("cash", "Cash and equivalents", "item", 1),
    ("securities", "Marketable securities", "item", 1),
    ("receivables", "Accounts receivable", "item", 1),
    ("inventory", "Inventory", "item", 1),
    ("other_current_assets", "Other current assets", "item", 1),
    ("total_current_assets", "Total current assets", "subtotal", 1),
    ("ppe", "Property, plant and equipment, net", "item", 1),
    ("goodwill", "Goodwill", "item", 1),
    ("intangibles", "Intangible assets, net", "item", 1),
    ("other_noncurrent_assets", "Other non-current assets", "item", 1),
    ("total_assets", "Total assets", "subtotal", 1),
    ("payables", "Accounts payable", "item", 1),
    ("deferred_revenue", "Deferred revenue, current", "item", 1),
    ("other_current_liabilities", "Other current liabilities", "item", 1),
    ("total_current_liabilities", "Total current liabilities", "subtotal", 1),
    ("debt", "Debt", "item", 1),
    ("revolver", "Revolver", "item", 1),
    ("other_noncurrent_liabilities", "Other non-current liabilities", "item", 1),
    ("total_liabilities", "Total liabilities", "subtotal", 1),
    ("paid_in_capital", "Paid-in capital (incl. SBC)", "item", 1),
    ("retained_earnings", "Retained earnings and other equity", "item", 1),
    ("aoci", "Accumulated other comprehensive income", "item", 1),
    ("equity", "Shareholders' equity", "subtotal", 1),
    ("liabilities_and_equity", "Total liabilities and equity", "subtotal", 1),
    ("net_debt", "Net debt / (net cash)", "memo", 1),
]
CF_ROWS: list[Row] = [
    ("net_income", "Net income", "item", 1),
    ("da", "Depreciation and amortization", "item", 1),
    ("sbc", "Stock-based compensation", "item", 1),
    ("change_receivables", "(Increase) / decrease in receivables", "item", 1),
    ("change_inventory", "(Increase) / decrease in inventory", "item", 1),
    ("change_payables", "Increase / (decrease) in payables", "item", 1),
    ("change_other_wc", "Other working capital", "item", 1),
    ("change_deferred_revenue", "Increase / (decrease) in deferred revenue", "item", 1),
    ("cash_from_operations", "Cash from operations", "subtotal", 1),
    ("capex", "Capital expenditure", "item", 1),
    ("capitalized_software", "   of which capitalised software", "memo", 1),
    ("cash_from_investing", "Cash from investing", "subtotal", 1),
    ("debt_issuance", "Debt issued", "item", 1),
    ("debt_repayment", "Debt repaid", "item", 1),
    ("revolver_draw", "Revolver draw / (repayment)", "item", 1),
    ("dividends", "Dividends", "item", 1),
    ("buybacks", "Share repurchases", "item", 1),
    ("cash_from_financing", "Cash from financing", "subtotal", 1),
    ("net_change_cash", "Net change in cash", "subtotal", 1),
    ("beginning_cash", "Cash at beginning of year", "memo", 1),
    ("ending_cash", "Cash at end of year (to balance sheet)", "memo", 1),
]
ALWAYS = {"revenue", "operating_income", "net_income", "cash", "debt", "equity", "total_assets"}


def _load(text: str | None) -> dict[str, Any]:
    try:
        data = json.loads(text) if text and text.strip() else {}
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _same(a: Any, b: Any) -> bool:
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


# ------------------------------------------------------------------ grid <-> assumptions (pure, tested)
SCALE = {"growth": 100.0, "margin": 100.0, "rate": 100.0, "payout": 100.0}
UNIT = {"growth": "%", "margin": "%", "rate": "%", "payout": "%", "days": "days", "money": "$M", "price": "$"}


def driver_scale(driver: str, base: dict[str, Any] | None = None) -> float:
    return SCALE.get(model3.spec(driver, base).kind, 1.0)


TREE_METHOD = "Driver tree"  # rows a driver tree compiles (erw.engine.driver_tree); edited there, not here


def _tree_owned(a: dict[str, Any]) -> bool:
    return str(a.get("method") or "").startswith(TREE_METHOD)


def _deal_in(rates: dict[str, Any], a: dict[str, Any]) -> bool:
    """The driver starts from a year whose growth includes a deal that was not taken out
    (``history.mark_deals``), and the analyst has not set it."""
    return bool((rates.get(a.get("driver")) or {}).get("deal")) and not str(a.get("method") or "").startswith(
        "Analyst input"
    )


def grid_rows(payload: dict[str, Any], case: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """DataTable rows (display units: % for rates, days, $M, $) and columns for one case, ordered as the
    model is built (revenue, costs, capital assets, working capital, financing)."""
    base = (payload.get("schedules") or {}).get("base") or {}
    rates = (payload.get("schedules") or {}).get("base_rates") or {}
    periods: list[str] = base.get("periods", [])
    by_driver = {a["driver"]: a for a in payload.get("assumptions", []) if a.get("case") == case}
    need = required_drivers(base) if base else []
    groups = list(model3.GROUP_LABELS)
    extra = sorted(
        (d for d in by_driver if d not in need),
        key=lambda d: groups.index(model3.spec(d, base).group) if model3.spec(d, base).group in groups else 9,
    )
    order = [d for d in need if d in by_driver] + (extra if base else [])
    case_drivers = {d: a.get("values") or {} for d, a in by_driver.items()}
    by_segment = bool(base) and model3.segments_active(base, case_drivers)
    rows = []
    for d in order:
        a = by_driver[d]
        sp = model3.spec(d, base)
        if d == "revenue_growth" and by_segment:
            sp = model3.DriverSpec("Revenue growth (not used: segments drive revenue)", sp.kind, sp.group)
        scale = SCALE.get(sp.kind, 1.0)
        row: dict[str, Any] = {
            "driver": d,
            "group": model3.GROUP_LABELS.get(sp.group, ""),
            "label": ("⚠ " if a.get("is_outlier") else "")
            + ("⚑ " if _deal_in(rates, a) else "")
            + sp.label
            + (" (set in the revenue build)" if _tree_owned(a) else ""),
            "unit": UNIT.get(sp.kind, "%"),
            "method": a.get("method") or "",
            "tree": "yes" if _tree_owned(a) else "",
            "justification": a.get("outlier_justification", ""),
        }
        for p in periods:
            v = a.get("values", {}).get(p)
            row[p] = round(v * scale, 2) if isinstance(v, (int, float)) else None
        rows.append(row)
    cols = [
        {"name": "Group", "id": "group", "editable": False},
        {"name": "Driver", "id": "label", "editable": False},
        {"name": "Unit", "id": "unit", "editable": False},
        {"name": "Default set by", "id": "method", "editable": False},
    ]
    cols += [{"name": p, "id": p, "type": "numeric", "editable": True} for p in periods]
    cols += [{"name": "Why outside history?", "id": "justification", "editable": True}]
    return rows, cols


def apply_grid(payload: dict[str, Any], case: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Write grid edits back into the case's assumptions (display units -> stored)."""
    out = dict(payload)
    base = (out.get("schedules") or {}).get("base") or {}
    periods = base.get("periods", [])
    edits = {r["driver"]: r for r in rows}
    assumptions = []
    for a in out.get("assumptions", []):
        if a.get("case") == case and a.get("driver") in edits and not _tree_owned(a):
            r = edits[a["driver"]]
            a = dict(a)
            scale = driver_scale(a["driver"], base)
            values = dict(a.get("values", {}))
            for p in periods:
                v = r.get(p)
                if isinstance(v, (int, float)):
                    values[p] = round(float(v) / scale, 6)
            a["values"] = values
            a["outlier_justification"] = r.get("justification") or ""
        assumptions.append(a)
    out["assumptions"] = assumptions
    return out


def apply_settings(payload: dict[str, Any], years: Any, min_cash: Any, basis: Any) -> dict[str, Any]:
    """Payload with the model settings (forecast years, minimum cash / revolver, interest basis)."""
    out = payload
    base = (payload.get("schedules") or {}).get("base")
    if not base:
        return payload
    try:
        n = int(years) if years not in (None, "") else len(base.get("periods") or [])
    except (TypeError, ValueError):
        n = len(base.get("periods") or [])
    if n and n != len(base.get("periods") or []):
        out = with_years(payload, n)
    out = json.loads(json.dumps(out))
    settings = dict(out["schedules"].get("settings") or {})
    try:
        settings["min_cash"] = float(min_cash) if min_cash not in (None, "") else None
    except (TypeError, ValueError):
        pass
    settings["interest_basis"] = basis if basis in ("opening", "average") else "opening"
    settings["years"] = len(out["schedules"]["base"]["periods"])
    out["schedules"]["settings"] = settings
    return out


# ------------------------------------------------------------------ rendering
def _fmt(v: Any, style: str = "item") -> str:
    if not isinstance(v, (int, float)):
        return ""
    if style == "ratio":
        return f"{v:.1%}"
    if style == "per_share":
        return f"({abs(v):,.2f})" if v < 0 else f"{v:,.2f}"
    if abs(v) < 0.005:
        return "-"
    return f"({abs(v):,.0f})" if v < 0 else f"{v:,.0f}"


def _ratios(inc: dict[str, list[Any]]) -> dict[str, list[Any]]:
    def div(a: list[Any], b: list[Any]) -> list[Any]:
        return [x / y if isinstance(x, (int, float)) and y else None for x, y in zip(a, b, strict=False)]

    rev = inc.get("revenue") or []
    return {
        "gross_margin": div(inc.get("gross_profit") or [], rev),
        "operating_margin": div(inc.get("operating_income") or [], rev),
        "net_margin": div(inc.get("net_income") or [], rev),
        "tax_rate": div(inc.get("income_tax") or [], inc.get("pretax_income") or []),
    }


def _table(title: str, periods: list[str], rows: list[tuple[str, str, list[Any]]]) -> html.Div:
    """rows: (label, style, values). Read-only: every number here is computed by the model."""
    head = html.Thead(
        html.Tr(
            [
                html.Th(f"{title} ($M)", className="erw-fin-label"),
                *[
                    html.Th(
                        [p, html.Div("reported" if i == 0 else "forecast", className="erw-fin-sub")],
                        className="erw-num" + (" erw-fc-actual" if i == 0 else ""),
                    )
                    for i, p in enumerate(periods)
                ],
            ]
        )
    )
    body = []
    for label, style, vals in rows:
        cls = {"subtotal": "erw-fin-subtotal", "ratio": "erw-fin-ratio", "memo": "erw-fin-memo"}.get(style)
        body.append(
            html.Tr(
                [
                    html.Td(label, className="erw-fin-label"),
                    *[
                        html.Td(_fmt(v, style), className="erw-num" + (" erw-fc-actual" if i == 0 else ""))
                        for i, v in enumerate(vals)
                    ],
                ],
                className=cls,
            )
        )
    return html.Div(
        html.Table([head, html.Tbody(body)], className="erw-fin-table erw-fc-table"), className="erw-fin-wrap"
    )


def _rows(
    spec: list[Row], data: dict[str, list[Any]], extra: dict[str, list[Any]] | None = None
) -> list[Any]:
    out = []
    for key, label, style, sign in spec:
        vals = (extra or {}).get(key) if extra and key in extra else data.get(key)
        if not vals or all(v is None for v in vals):
            continue
        if key not in ALWAYS and style not in ("ratio",) and all(not v for v in vals[1:]):
            continue  # a line the model leaves at zero
        shown = [(-v if isinstance(v, (int, float)) and sign < 0 else v) for v in vals]
        out.append((label, style, shown))
    return out


def income_view(st: dict[str, Any], base: dict[str, Any]) -> html.Div:
    inc = st["income_statement"]
    spec = IS_ROWS
    if inc.get("sales_marketing"):
        # the SaaS template splits SG&A into S&M and G&A: show the parts, not the total as well
        labels = (st.get("saas") or {}).get("labels") or {}
        spec = [
            (k, f"   {labels[t]}" if t and labels.get(t) else label, style, sign)
            for k, label, style, sign in IS_ROWS
            if k != "sga"
            for t in [{"subscription_revenue": "sub", "services_revenue": "svc"}.get(k)]
        ]
    rows = _rows(spec, inc, _ratios(inc))
    seg = st.get("segments") or {}
    if seg.get("lines"):
        seg_rows = [(f"   {s['label']}", "item", s["values"]) for s in seg["lines"]]
        if any(abs(v or 0) > 0.5 for v in seg.get("other") or []):
            seg_rows.append(("   Other / reconciling", "item", seg["other"]))
        rows = rows[:1] + seg_rows + rows[1:]
    return _table("Income statement", st["periods"], rows)


def balance_view(st: dict[str, Any], base: dict[str, Any]) -> html.Div:
    bs = st["balance_sheet"]
    rows = _rows(BS_ROWS, bs)
    if base.get("ppe") is None:
        rows = [
            ("PP&E and other non-current assets" if label.startswith("Property") else label, s, v)
            for label, s, v in rows
        ]
    return _table("Balance sheet", st["periods"], rows)


def cash_flow_view(st: dict[str, Any]) -> html.Div:
    rows = _rows(CF_ROWS, st["cash_flow"])
    rows.append(("Unlevered free cash flow (to Stage 5)", "subtotal", st.get("unlevered_fcf") or []))
    return _table("Cash flow statement", st["periods"], rows)


def schedules_view(st: dict[str, Any], drivers: dict[str, dict[str, float]]) -> html.Div:
    s = st.get("schedules") or {}
    periods = st["periods"]
    inc, cf, bs = st["income_statement"], st["cash_flow"], st["balance_sheet"]
    tax = [None, *[(drivers.get("tax_rate") or {}).get(p) for p in periods[1:]]]
    ebit = inc["operating_income"]
    nopat = [
        e * (1 - t) if isinstance(e, (int, float)) and t is not None else None
        for e, t in zip(ebit, tax, strict=False)
    ]
    blocks: list[tuple[str, list[tuple[str, str, list[Any]]]]] = [
        (
            "Unlevered free cash flow",
            [
                ("EBIT", "item", [None, *ebit[1:]]),
                (
                    "Tax on EBIT",
                    "item",
                    [
                        None,
                        *[
                            (-e * t if e is not None and t is not None else None)
                            for e, t in zip(ebit[1:], tax[1:], strict=False)
                        ],
                    ],
                ),
                ("NOPAT = EBIT x (1 - tax rate)", "subtotal", nopat),
                ("+ D&A", "item", [None, *inc["da"][1:]]),
                ("- Capex", "item", [None, *cf["capex"][1:]]),
                (
                    "- Increase in net working capital",
                    "item",
                    [None, *[-v if v is not None else None for v in cf["change_nwc"][1:]]],
                ),
                ("Unlevered free cash flow", "subtotal", st.get("unlevered_fcf") or []),
            ],
        ),
        (
            "PP&E roll-forward",
            [
                ("Opening net PP&E", "item", s["ppe"]["opening"]),
                ("+ Capex", "item", s["ppe"]["capex"]),
                ("- Depreciation", "item", [-v if v is not None else None for v in s["ppe"]["depreciation"]]),
                ("Closing net PP&E", "subtotal", s["ppe"]["closing"]),
            ],
        ),
    ]
    if any(s["intangibles"]["closing"]):
        blocks.append(
            (
                "Intangibles",
                [
                    ("Opening", "item", s["intangibles"]["opening"]),
                    (
                        "- Amortization",
                        "item",
                        [-v if v is not None else None for v in s["intangibles"]["amortization"]],
                    ),
                    ("Closing", "subtotal", s["intangibles"]["closing"]),
                ],
            )
        )
    blocks.append(
        (
            "Debt and revolver",
            [
                ("Opening debt", "item", s["debt"]["opening"]),
                ("+ Issued", "item", s["debt"]["issued"]),
                ("- Repaid", "item", s["debt"]["repaid"]),
                ("Closing debt", "subtotal", s["debt"]["closing"]),
                ("Interest expense (debt and revolver)", "memo", s["debt"]["interest_expense"]),
                ("Revolver draw / (repayment)", "item", s["revolver"]["draw"]),
                ("Revolver balance", "subtotal", s["revolver"]["closing"]),
            ],
        )
    )
    wc_rows = [
        ("Receivables", "item", bs["receivables"]),
        ("Inventory", "item", bs["inventory"]),
        ("Other current assets", "item", bs["other_current_assets"]),
        ("Payables", "item", [-v if v is not None else None for v in bs["payables"]]),
        (
            "Deferred revenue, current",
            "item",
            [-v if v is not None else None for v in bs.get("deferred_revenue") or []],
        ),
        (
            "Other current liabilities",
            "item",
            [-v if v is not None else None for v in bs["other_current_liabilities"]],
        ),
        ("Net working capital", "subtotal", s["working_capital"]["net_working_capital"]),
        ("Increase / (decrease)", "memo", s["working_capital"]["change"]),
    ]
    blocks.append(("Working capital", [r for r in wc_rows if any(r[2])]))
    eq = s["equity"]
    blocks.append(
        (
            "Retained earnings and equity",
            [
                ("Opening retained earnings", "item", eq["retained_opening"]),
                ("+ Net income", "item", eq["net_income"]),
                ("- Dividends", "item", eq["dividends"]),
                ("- Buybacks", "item", eq["buybacks"]),
                ("Closing retained earnings", "subtotal", eq["retained_closing"]),
                ("SBC credited to paid-in capital", "memo", eq["sbc_to_paid_in"]),
                ("Other comprehensive income (held flat)", "memo", [0.0] * len(periods)),
            ],
        )
    )
    if s.get("shares"):
        sh = s["shares"]
        saas_tpl = st.get("template") == "saas"
        blocks.append(
            (
                "Share count (millions)",
                [
                    ("Opening shares", "item", sh["opening"]),
                    (
                        "+ Issued for stock compensation (SBC / share price)"
                        if saas_tpl
                        else "+ Issued (dilution)",
                        "item",
                        sh["issued"],
                    ),
                    ("- Repurchased (buybacks / price)", "item", sh["repurchased"]),
                    ("Closing shares", "subtotal", sh["closing"]),
                ],
            )
        )
    note = (
        "Interest on average balances, solved by iteration in Python "
        f"({s.get('iterations', 0)} passes in the slowest year)."
        if s.get("interest_basis") == "average"
        else "Interest on opening balances: no circular reference."
    )
    return html.Div(
        saas_view(st)
        + retail_view.view(st, _table)
        + [
            html.Div([html.H6(t, className="erw-fc-sched-title"), _table(t, periods, r)], className="mb-3")
            for t, r in blocks
        ]
        + [html.Small(note, className="erw-hint")]
    )


# ------------------------------------------------------------------ the SaaS template (erw.engine.saas_model)
def _col(vals: Any, n: int) -> list[Any]:
    return list(vals) if vals else [None] * n


def saas_blocks(st: dict[str, Any]) -> list[tuple[str, list[tuple[str, str, list[Any]]]]]:
    """The SaaS schedules: the revenue build (ARR bridge or the measure the company reports), billings and
    deferred revenue, RPO, cash and SBC, unit economics. A measure the company does not report is absent
    (the note under the schedules lists it), never filled in."""
    sa = st.get("saas") or {}
    if not sa:
        return []
    n = len(st["periods"])
    blocks: list[tuple[str, list[tuple[str, str, list[Any]]]]] = []
    arr = sa.get("arr") or {}
    if arr:
        rows = [
            ("Beginning ARR", "item", arr["beginning"]),
            ("+ New-logo ARR", "item", arr["new"]),
            (
                "+ Expansion"
                if any(v is not None for v in arr.get("churn") or [])
                else "+ Expansion, net of churn",
                "item",
                arr["expansion"],
            ),
            (
                "- Churn",
                "item",
                [-v if isinstance(v, (int, float)) else None for v in arr.get("churn") or []],
            ),
            ("Ending ARR", "subtotal", arr["ending"]),
            ("ARR growth", "ratio", arr.get("growth")),
            ("Net revenue retention", "ratio", arr.get("nrr")),
            ("Gross revenue retention", "ratio", arr.get("grr")),
            ("Recurring revenue / average ARR", "ratio", arr.get("conversion")),
        ]
        blocks.append(("ARR bridge", [r for r in rows if r[2] and any(v is not None for v in r[2])]))
    rev = sa.get("revenue") or {}
    labels = sa.get("labels") or {}
    rows = [
        (labels.get("sub") or "Subscription / recurring revenue", "item", rev.get("subscription")),
        (labels.get("svc") or "Services and other revenue", "item", rev.get("services")),
        ("Total revenue", "subtotal", rev.get("total")),
        ("Recurring revenue growth", "ratio", rev.get("subscription_growth")),
        ("Services % revenue", "ratio", rev.get("services_share")),
    ]
    blocks.append(
        (
            f"Revenue build: {sa.get('mode_label', '')}",
            [r for r in rows if r[2] and any(v is not None for v in r[2])],
        )
    )
    bill = sa.get("billings") or {}
    if bill:
        blocks.append(
            (
                "Billings and deferred revenue",
                [
                    ("Revenue", "item", bill["revenue"]),
                    ("+ Increase in current deferred revenue", "item", bill["change_deferred"]),
                    ("Billings (calculated)", "subtotal", bill["billings"]),
                    ("Billings growth", "ratio", bill["billings_growth"]),
                    ("Deferred revenue, current", "item", bill["deferred_current"]),
                    ("Deferred revenue, non-current (held flat)", "memo", bill["deferred_noncurrent"]),
                ],
            )
        )
    rpo = sa.get("rpo") or {}
    if rpo:
        rows = [
            ("Remaining performance obligations", "item", rpo.get("rpo")),
            ("Current RPO (next 12 months)", "item", rpo.get("crpo")),
            ("Opening current RPO / the year's revenue", "ratio", rpo.get("crpo_coverage")),
        ]
        rows = [r for r in rows if r[2] and any(v is not None for v in r[2])]
        if rows:
            blocks.append(("Contracted revenue (RPO)", rows))
    cash = sa.get("cash") or {}
    if cash:
        blocks.append(
            (
                "Free cash flow, stock compensation and the Rule of 40",
                [
                    ("Free cash flow (cash from operations - capex)", "item", cash["fcf"]),
                    ("FCF margin", "ratio", cash["fcf_margin"]),
                    ("Stock-based compensation", "item", cash["sbc"]),
                    ("SBC % revenue", "ratio", cash["sbc_pct"]),
                    ("FCF less SBC", "subtotal", cash["fcf_less_sbc"]),
                    ("FCF less SBC margin", "ratio", cash["fcf_less_sbc_margin"]),
                    ("Revenue growth", "ratio", cash["revenue_growth"]),
                    ("Rule of 40 (revenue growth + FCF margin)", "ratio", cash["rule_of_40"]),
                ],
            )
        )
    sh = sa.get("shares") or {}
    if sh:
        blocks.append(
            (
                "Dilution from stock compensation (millions of shares)",
                [
                    ("Opening shares", "item", _col(sh.get("opening"), n)),
                    ("+ Issued for SBC (SBC / share price)", "item", _col(sh.get("sbc_issued"), n)),
                    ("- Repurchased", "item", _col(sh.get("repurchased"), n)),
                    ("Closing shares", "subtotal", _col(sh.get("closing"), n)),
                    ("Net dilution", "ratio", _col(sh.get("net_dilution_pct"), n)),
                    ("Share price used ($)", "per_share", _col(sh.get("share_price"), n)),
                ],
            )
        )
    ue = sa.get("unit_economics") or {}
    if ue:
        rows = [
            ("Magic number", "per_share", ue.get("magic_number")),
            ("CAC payback (months)", "item", ue.get("cac_payback_months")),
            ("Gross revenue retention", "ratio", ue.get("gross_retention")),
        ]
        rows = [r for r in rows if r[2] and any(v is not None for v in r[2])]
        if rows:
            blocks.append(("Unit economics", rows))
    hc = sa.get("headcount") or {}
    if hc:
        blocks.append(
            (
                "Headcount implied by the cost base",
                [
                    ("Employees", "item", hc["employees"]),
                    ("Operating cost per employee ($)", "item", hc["cost_per_head_usd"]),
                ],
            )
        )
    return blocks


def saas_view(st: dict[str, Any]) -> list[Any]:
    """The SaaS schedules at the top of the Schedules tab, with what the build uses and what the company
    does not report (so is not modelled)."""
    sa = st.get("saas") or {}
    if not sa:
        return []
    periods = st["periods"]
    out: list[Any] = [
        html.Div(
            [html.H6(t, className="erw-fc-sched-title"), _table(t, periods, r)],
            className="mb-3",
        )
        for t, r in saas_blocks(st)
        if r
    ]
    uses = sa.get("uses") or []
    missing = sa.get("not_reported") or []
    basis = (sa.get("unit_economics") or {}).get("basis")
    notes = [html.Li(u) for u in uses] + ([html.Li(f"Unit economics: {basis}.")] if basis else [])
    if missing:
        notes.append(
            html.Li(
                "Not reported, so not modelled or estimated: "
                + "; ".join(f"{m['item']} ({m['why']})" for m in missing)
                + "."
            )
        )
    out.append(html.Ul(notes, className="erw-hint small mb-3"))
    return out


# ------------------------------------------------------------------ the bank template (erw.engine.bank_model)
BANK_IS_ROWS: list[Row] = [
    ("interest_income", "Interest income", "item", 1),
    ("interest_expense", "Interest expense", "item", -1),
    ("net_interest_income", "Net interest income", "subtotal", 1),
    ("fee_income", "Noninterest (fee) income", "item", 1),
    ("revenue", "Total net revenue", "subtotal", 1),
    ("noninterest_expense", "Noninterest expense", "item", -1),
    ("ppnr", "Pre-provision net revenue", "subtotal", 1),
    ("provision", "Provision for credit losses", "item", -1),
    ("pretax_income", "Pre-tax income", "subtotal", 1),
    ("income_tax", "Income tax", "item", -1),
    ("net_income", "Net income", "subtotal", 1),
    ("preferred_dividends", "Preferred dividends", "item", -1),
    ("net_income_common", "Net income to common", "subtotal", 1),
    ("diluted_shares", "Diluted shares (millions, average)", "shares", 1),
    ("eps_diluted", "Diluted EPS ($)", "per_share", 1),
    ("dps", "Dividends per share ($)", "per_share", 1),
]
BANK_BS_ROWS: list[Row] = [
    ("cash", "Cash and deposits at banks", "item", 1),
    ("securities", "Investment securities", "item", 1),
    ("loans_gross", "Loans (gross)", "item", 1),
    ("allowance", "Allowance for loan losses", "item", -1),
    ("loans", "Loans, net", "subtotal", 1),
    ("other_earning_assets", "Other earning assets (resale agreements, trading)", "item", 1),
    ("earning_assets", "Earning assets", "memo", 1),
    ("goodwill", "Goodwill", "item", 1),
    ("intangibles", "Other intangibles", "item", 1),
    ("other_assets", "Other assets", "item", 1),
    ("excess_liquidity", "Excess liquidity (funding above assets)", "item", 1),
    ("total_assets", "Total assets", "subtotal", 1),
    ("deposits", "Deposits", "item", 1),
    ("short_term_borrowings", "Short-term borrowings (funding plug)", "item", 1),
    ("long_term_borrowings", "Long-term borrowings", "item", 1),
    ("other_liabilities", "Other liabilities", "item", 1),
    ("total_liabilities", "Total liabilities", "subtotal", 1),
    ("preferred_stock", "Preferred stock", "item", 1),
    ("common_equity", "Common equity", "item", 1),
    ("equity", "Total equity", "subtotal", 1),
    ("liabilities_and_equity", "Total liabilities and equity", "subtotal", 1),
    ("tangible_common_equity", "Tangible common equity", "memo", 1),
]
BANK_RATIO_ROWS: list[Row] = [
    ("nim", "Net interest margin", "ratio", 1),
    ("asset_yield", "Yield on earning assets", "ratio", 1),
    ("loan_yield", "Yield on loans", "ratio", 1),
    ("other_yield", "Yield on cash, securities and other earning assets", "ratio", 1),
    ("nib_share", "Noninterest-bearing % deposits", "ratio", 1),
    ("deposit_cost", "Cost of interest-bearing deposits", "ratio", 1),
    ("funding_cost", "Cost of borrowings and other funding", "ratio", 1),
    ("cost_of_funds", "Cost of funds (deposits and borrowings)", "ratio", 1),
    ("efficiency_ratio", "Efficiency ratio", "ratio", 1),
    ("credit_cost", "Provision % average loans", "ratio", 1),
    ("nco_rate", "Net charge-offs % average loans", "ratio", 1),
    ("reserve_ratio", "Allowance % loans", "ratio", 1),
    ("loan_to_deposit", "Loans / deposits", "ratio", 1),
    ("roe", "ROE (common)", "ratio", 1),
    ("rotce", "ROTCE", "ratio", 1),
    ("roa", "ROA", "ratio", 1),
    ("bvps", "Book value per share ($)", "per_share", 1),
    ("tbvps", "Tangible book value per share ($)", "per_share", 1),
    ("payout_ratio", "Payout % net income to common", "ratio", 1),
]
BANK_CAPITAL_ROWS: list[Row] = [
    ("common_dividends", "Common dividends", "item", -1),
    ("buybacks", "Buybacks", "item", -1),
    ("buyback_capacity", "Buybacks the CET1 target allows", "memo", 1),
    ("rwa", "Risk-weighted assets", "item", 1),
    ("cet1_capital", "CET1 capital", "subtotal", 1),
    ("cet1_ratio", "CET1 ratio", "ratio", 1),
]


def is_bank_statement(st: dict[str, Any] | None) -> bool:
    return bool(st) and (st or {}).get("model") == "bank-v1"


def bank_income_view(st: dict[str, Any]) -> html.Div:
    rows = _rows(BANK_IS_ROWS, st["income_statement"])
    fees = st.get("fees") or []
    if fees:
        at = next((i for i, r in enumerate(rows) if r[0].startswith("Noninterest")), 1)
        rows = rows[: at + 1] + [(f"   {f['label']}", "memo", f["values"]) for f in fees] + rows[at + 1 :]
    return _table("Income statement (bank)", st["periods"], rows)


def bank_balance_view(st: dict[str, Any]) -> html.Div:
    return _table("Balance sheet (bank)", st["periods"], _rows(BANK_BS_ROWS, st["balance_sheet"]))


def bank_capital_view(st: dict[str, Any]) -> html.Div:
    """A bank has no free-cash-flow statement: this tab shows capital, payout and returns instead."""
    periods = st["periods"]
    cap = _rows(BANK_CAPITAL_ROWS, st.get("capital") or {})
    ratios = _rows(BANK_RATIO_ROWS, st.get("ratios") or {})
    note = (st.get("schedules") or {}).get("capital_note") or ""
    return html.Div(
        [
            html.P(
                "A bank's cash flows are not modelled: deposits and borrowings are its raw material, so "
                "value comes from earnings, book value and capital (Stage 5).",
                className="erw-hint",
            ),
            html.H6("Capital and payout", className="erw-fc-sched-title"),
            _table("Capital", periods, cap),
            html.Small(note, className="erw-hint d-block mb-3"),
            html.H6("Returns and ratios", className="erw-fc-sched-title"),
            _table("Ratios", periods, ratios),
        ]
    )


def bank_schedules_view(st: dict[str, Any]) -> html.Div:
    s = st.get("schedules") or {}
    cr = s.get("credit") or {}
    periods = st["periods"]
    bs = st["balance_sheet"]
    rows = [
        ("Average gross loans", "item", cr.get("avg_loans") or []),
        ("Net charge-offs", "item", cr.get("net_charge_offs") or []),
        ("+ Reserve build / (release)", "item", cr.get("reserve_build") or []),
        ("Provision for credit losses", "subtotal", st["income_statement"].get("provision") or []),
        ("Allowance at year end", "memo", bs.get("allowance") or []),
    ]
    rows = [r for r in rows if any(v is not None for v in r[2])]
    notes = [s.get("earning_assets_note") or "", *(s.get("notes") or [])]
    return html.Div(
        [
            html.H6("Credit losses", className="erw-fc-sched-title"),
            _table("Credit", periods, rows),
            *[html.Small(n, className="erw-hint d-block") for n in notes if n],
        ]
    )


def check_strip(payload: dict[str, Any], case: str) -> list[Any]:
    """One row per check: a pill per forecast year for the selected case. Approval is blocked while any
    check fails in any case."""
    checks = payload.get("model_checks") or {}
    st = (payload.get("statements") or {}).get(case) or {}
    per_year = st.get("checks") or {}
    periods = (st.get("periods") or [])[1:]
    out: list[Any] = []
    for name, ok in checks.items():
        years = per_year.get(name)
        if years:
            marks = [
                html.Span(
                    [
                        html.I(className="bi bi-check-lg" if y else "bi bi-x-lg"),
                        p.replace("FY", "").replace("E", ""),
                    ],
                    className="erw-fc-year " + ("erw-fc-year-ok" if y else "erw-fc-year-bad"),
                    title=f"{CHECK_LABELS.get(name, name)}, {p}: {'ok' if y else 'fails'}",
                )
                for p, y in zip(periods, years, strict=False)
            ]
        else:
            marks = []
        out.append(
            html.Div(
                [
                    html.Span(
                        [
                            html.I(className="bi bi-check-circle-fill" if ok else "bi bi-x-circle"),
                            CHECK_LABELS.get(name, name),
                        ],
                        className="erw-pill " + ("erw-pill-ok" if ok else "erw-pill-block"),
                    ),
                    html.Span(marks, className="erw-fc-years"),
                ],
                className="erw-fc-check",
            )
        )
    if checks and not all(checks.values()):
        out.append(html.Div("A failed check blocks approval of this stage.", className="erw-fc-check-note"))
    return out


def _rates(payload: dict[str, Any]) -> Any:
    rates = (payload.get("schedules") or {}).get("base_rates") or {}
    if not rates:
        return None
    years = sorted({y for r in rates.values() for y in r.get("by_year", {})})
    base = (payload.get("schedules") or {}).get("base") or {}

    def f(k: str, v: float) -> str:
        return f"{v:.0f}" if model3.spec(k, base).kind == "days" else f"{v:.1%}"

    rows = [
        html.Tr(
            [
                html.Td(DRIVERS.get(k, (k.replace("_", " "),))[0], className="erw-fin-label"),
                *[
                    html.Td(f(k, r["by_year"][y]) if y in r["by_year"] else "", className="erw-num")
                    for y in years
                ],
                html.Td(f(k, r["avg3"]), className="erw-num"),
            ]
        )
        for k, r in rates.items()
    ]
    head = html.Thead(
        html.Tr(
            [
                html.Th("History", className="erw-fin-label"),
                *[html.Th(y, className="erw-num") for y in years],
                html.Th("3-yr avg", className="erw-num"),
            ]
        )
    )
    return html.Div(html.Table([head, html.Tbody(rows)], className="erw-fin-table"), className="erw-fin-wrap")


TABS = ("is", "bs", "cf", "sched", "ng", "hist")


def no_model_reason(run_id: str | None) -> str:
    """Why the agent can build no forecast from the approved Stage 3 facts ("" when it can, or when Stage 3
    is not approved yet)."""
    if not run_id:
        return ""
    history = workflow().approved(run_id, StageId.HISTORY)
    return base_gap(history_table((history.payload or {}).get("facts") or [])) if history else ""


def render(payload: dict[str, Any], case: str, why: str = "") -> tuple[list[Any], Any, Any]:
    """(tab contents in TABS order, check strip, note above the tabs). ``why``: the reason there is no base
    year, when there is one to give (:func:`no_model_reason`)."""
    statements = payload.get("statements") or {}
    st = statements.get(case)
    base = (payload.get("schedules") or {}).get("base") or {}
    blank: list[Any] = [None] * len(TABS)
    if not base:
        empty = html.Div(
            [
                html.I(className="bi bi-calculator"),
                html.H5("No forecast can be built yet" if why else "No model yet"),
                html.Div(
                    why
                    or "Press Run agent: it proposes the base year, history and default cases from Stage 3."
                ),
            ],
            className="erw-empty",
        )
        return blank, [], empty
    if not st:
        note = html.P(f"No complete '{case}' case yet: accept or add its assumptions.", className="erw-muted")
        return blank, check_strip(payload, case), note
    drivers = _drivers_by_case(payload.get("assumptions") or []).get(case, {})
    if is_bank_statement(st):
        panes = [
            bank_income_view(st),
            bank_balance_view(st),
            bank_capital_view(st),
            bank_schedules_view(st),
            non_gaap_panel.view(payload, case),
            _rates(payload),
        ]
        note = html.Small(
            "Bank template (chosen by the industry module): every number is calculated from the inputs above "
            "(read-only). The first column is the reported base year from Stage 3. The Cash flow tab shows "
            "capital and returns.",
            className="erw-hint d-block",
        )
        return panes, check_strip(payload, case), note
    panes = [
        income_view(st, base),
        balance_view(st, base),
        cash_flow_view(st),
        schedules_view(st, drivers),
        non_gaap_panel.view(payload, case),
        _rates(payload),
    ]
    saas = st.get("saas") or {}
    note = html.Small(
        (
            f"SaaS template (chosen by the industry module). Revenue build: {saas.get('mode_label', '')}. "
            "The revenue build, billings, FCF less SBC and the Rule of 40 are in the Schedules tab. "
            if saas
            else "Retail template (chosen by the industry module). "
            f"{retail_model.MODES[st['retail']['mode']]}. "
            "The sales build, the 53rd week, margins and stores are in the Schedules tab. "
            if st.get("retail")
            else ""
        )
        + "Every number in these tabs is calculated by the model from the inputs above (read-only). "
        "The first column is the reported base year from Stage 3.",
        className="erw-hint d-block",
    )
    return panes, check_strip(payload, case), note


# ------------------------------------------------------------------ adjustable inputs (slider + box)
SL, BX, HINT, ROW = f"{P}-sl", f"{P}-bx", f"{P}-hint", f"{P}-row"
LBL, RM, ADD = f"{P}-lbl", f"{P}-rm", f"{P}-add"
# Segment growth sliders: the layout is fixed, so segments use numbered slots (segment line ids contain
# dots, which component ids cannot); slot i drives the i-th reported segment's ``seg:<line_id>``.
SEG_SLOTS = 12
SLOT_KEYS = [f"seg_{i + 1}" for i in range(SEG_SLOTS)]
# Industry template sliders (the bank and SaaS forecast templates): a company uses one template at most,
# so the templates share numbered rows (slot i drives the template's i-th input) rather than each adding
# its own. Every row is a property of the sync callback, which the browser walks before each action near
# Stage 4 (tests/unit/perf/test_page_speed.py caps it).
TEMPLATE_GROUPS = ("bank", "saas", "retail")
TEMPLATE_SPECS = {g: [s.key for s in disc.SPECS if s.group == g] for g in TEMPLATE_GROUPS}
TEMPLATE_SPECS["retail"].append("buyback_fcf_pct")  # shared with the SaaS template
TPL_SLOTS = max(len(v) for v in TEMPLATE_SPECS.values())
TPL_KEYS = [f"tpl_{i + 1}" for i in range(TPL_SLOTS)]
TPL_TITLE = "Industry template: the bank, software / SaaS or retail model's own drivers"
TPL_SPEC = disc.InputSpec("tpl", "", TEMPLATE_GROUPS[0], 0, 100, 0.5)
KEYS = [s.key for s in disc.SPECS if s.group not in TEMPLATE_GROUPS]
KEYS[KEYS.index("growth_final") + 1 : KEYS.index("growth_final") + 1] = SLOT_KEYS
KEYS[KEYS.index("weight_base") : KEYS.index("weight_base")] = TPL_KEYS
TREE_HINT = "Set by the driver tree in the revenue build (edit it there, or switch the tree off)."


def slot_map(payload: dict[str, Any]) -> dict[str, str]:
    """Page key -> slider key (the driver for segment and template slots; itself otherwise)."""
    segs = catalog.segment_keys(payload)
    out = {k: k for k in KEYS if k not in SLOT_KEYS and k not in TPL_KEYS}
    out.update({slot: seg for slot, seg in zip(SLOT_KEYS, segs, strict=False)})
    template = str(((payload.get("schedules") or {}).get("base") or {}).get("template") or "")
    out.update(dict(zip(TPL_KEYS, TEMPLATE_SPECS.get(template, []), strict=False)))
    return out


def _page_key(payload: dict[str, Any], key: str) -> str:
    return next((pk for pk, rk in slot_map(payload).items() if rk == key), key)


def _spec(key: str) -> disc.InputSpec:
    if key in TPL_KEYS:
        return TPL_SPEC
    return disc.SEG_SPEC if key in SLOT_KEYS else disc.SPEC[key]


def _input_row(key: str) -> html.Div:
    spec = _spec(key)
    return html.Div(
        [
            html.Div(
                [
                    html.Div(
                        [
                            html.Span(spec.label, id={"type": LBL, "key": key}, className="erw-in-label"),
                            html.Button(
                                html.I(className="bi bi-x"),
                                id={"type": RM, "key": key},
                                className="erw-in-rm",
                                title="Hide this slider (its values stay in the model and the grid)",
                                n_clicks=0,
                            ),
                        ],
                        className="erw-in-title",
                    ),
                    html.Span(spec.help, className="erw-in-help") if spec.help else None,
                    street_chip.chip(P, key) if key in cons.STAGE4 else None,
                ],
                className="erw-in-head",
            ),
            html.Div(
                [
                    html.Div(
                        dcc.Slider(
                            id={"type": SL, "key": key},
                            min=spec.lo,
                            max=spec.hi,
                            step=spec.step,
                            marks=disc.marks("seg:")
                            if key in SLOT_KEYS or key in TPL_KEYS
                            else disc.marks(key),
                            updatemode="mouseup",
                            tooltip={"placement": "bottom", "always_visible": False},
                        ),
                        className="erw-in-slider",
                    ),
                    dbc.InputGroup(
                        [
                            dbc.Input(
                                id={"type": BX, "key": key},
                                type="number",
                                step=spec.step,
                                min=spec.lo,
                                max=spec.hi,
                                debounce=True,
                            ),
                            dbc.InputGroupText(spec.unit) if spec.unit else None,
                        ],
                        size="sm",
                        className="erw-in-box",
                    ),
                ],
                className="erw-in-controls",
            ),
            html.Div(id={"type": HINT, "key": key}, className="erw-in-hint"),
        ],
        id={"type": ROW, "key": key},
        className="erw-in-row",
    )


def inputs_panel() -> html.Div:
    groups = []
    for gid, title in disc.GROUPS.items():
        keys = [k for k in KEYS if _spec(k).group == gid]
        if not keys:  # a template group: its rows are the shared template slots
            continue
        title = TPL_TITLE if keys[0] in TPL_KEYS else title
        scope = "this case" if _spec(keys[0]).per_case else "all cases"
        groups.append(
            html.Div(
                [
                    html.Div(
                        [title, html.Span(f"applies to {scope}", className="erw-in-scope")],
                        className="erw-in-group-title",
                    ),
                    *[_input_row(k) for k in keys],
                ],
                className="erw-in-group",
            )
        )
    return html.Div(
        [
            html.Div(
                [
                    html.Div([html.I(className="bi bi-sliders"), "Model inputs"], className="erw-form-title"),
                    dbc.DropdownMenu(
                        id=f"{P}-add-menu",
                        label=[html.I(className="bi bi-plus-lg me-1"), "Add slider"],
                        size="sm",
                        color="secondary",
                        align_end=True,
                        className="erw-in-add",
                        children=[],
                    ),
                ],
                className="erw-in-panel-head",
            ),
            html.Small(
                "Drag a slider or type in its box. Driver sliders set every forecast year of the selected "
                "case (revenue growth fades from the first-year to the final-year rate); fine-tune single "
                "years in the grid below. Sliders shown are the lines this company reports; add others "
                "with Add slider, hide one with its x (your choice is saved with the draft).",
                className="erw-hint d-block mb-2",
            ),
            street_chip.ciq_import(P),
            html.Div(id=f"{P}-wacc", className="erw-in-readout"),
            html.Div(id=f"{P}-warn"),
            html.Div(groups, className="erw-in-groups"),
        ],
        className="erw-in-panel",
    )


def add_menu(payload: dict[str, Any]) -> list[Any]:
    """Picker items: the sliders not shown, grouped like the panel; ones the model cannot use for this
    company are listed, disabled, with the reason."""
    items: list[Any] = []
    hidden = catalog.hidden(payload)
    base = (payload.get("schedules") or {}).get("base") or {}
    for gid, title in disc.GROUPS.items():
        rows = [(k, s) for k, s in hidden if disc.spec_of(k).group == gid]
        if not rows:
            continue
        items.append(dbc.DropdownMenuItem(title, header=True))
        for k, s in rows:
            label = _label(k, base)
            items.append(
                dbc.DropdownMenuItem(
                    [html.Div(label), html.Small(s.reason, className="erw-in-add-why")],
                    id={"type": ADD, "key": _page_key(payload, k)},
                    disabled=s.state == "na",
                    n_clicks=0,
                )
            )
    if not items:
        items.append(dbc.DropdownMenuItem("Every input is shown", disabled=True))
    return items


def _label(key: str, base: dict[str, Any]) -> str:
    if key.startswith(disc.SEG_PREFIX):
        return f"Growth: {model3.segment_label(base, key)}, first forecast year"
    return disc.SPEC[key].label


def _row_label(
    payload: dict[str, Any], case: str, page_key: str, rk: str | None, base: dict[str, Any]
) -> Any:
    """The row's label: the segment's or template input's name for slots (with the input's note)."""
    if page_key in SLOT_KEYS:
        return _label(rk, base) if rk else disc.SEG_SPEC.label
    if page_key not in TPL_KEYS:
        return _spec(page_key).label
    if not rk:
        return ""
    label = _alias_label(payload, case, rk) if rk in disc.SAAS_ALIAS else disc.SPEC[rk].label
    note = disc.SPEC[rk].help
    return [label, html.Span(note, className="erw-in-help d-block")] if note else label


def _alias_label(payload: dict[str, Any], case: str, key: str) -> str:
    """A SaaS slider names the driver it sets for this company (erw.engine.discount.SAAS_ALIAS)."""
    d = disc.alias_driver(disc._case_values(payload, case), key)  # noqa: SLF001
    if d is None:
        return disc.SPEC[key].label
    label = model3.spec(d).label
    return f"{label}, first forecast year" if key != "saas_coverage" else label


def anchors_view(payload: dict[str, Any]) -> list[Any]:
    """The accepted reference points for the drivers (public data series from Stage 2, industry benchmarks
    from SEC XBRL frames), each linked to its source. Empty when none was accepted."""
    anchors = [a for a in payload.get("driver_anchors") or [] if isinstance(a, dict) and a.get("name")]
    if not anchors:
        return []
    rows = []
    for a in anchors:
        name = html.B(f"{a['name']}: ")
        link = (
            [" ", html.A("source", href=a["url"], target="_blank", rel="noopener", title=a.get("source", ""))]
            if a.get("url")
            else []
        )
        rows.append(html.Div([name, str(a.get("reading") or ""), *link], className="erw-stat-sub"))
    return [
        html.Div(
            [
                html.Div(
                    [html.I(className="bi bi-rulers me-1"), "Reference points for the drivers"],
                    className="erw-label",
                    title="Outside figures to hold your assumptions against. They change no number here.",
                ),
                *rows,
            ],
            className="erw-stat",
        )
    ]


def readout(payload: dict[str, Any]) -> list[Any]:
    """Pointer to where the discount rate and terminal value are set (Stage 5), then the accepted
    reference points for the drivers."""
    return [*_stage5_pointer(), *anchors_view(payload)]


def _stage5_pointer() -> list[Any]:
    return [
        html.Div(
            [
                html.Div(
                    [
                        html.I(className="bi bi-signpost-split me-1"),
                        "Discount rate & terminal value: Stage 5",
                    ],
                    className="erw-label",
                ),
                html.Div(
                    "This stage forecasts the cash flows. Risk-free rate, beta, equity risk premium, cost of "
                    "debt, capital structure, terminal growth and exit multiple are set in Stage 5 "
                    "(Valuation), next to the WACC x growth sensitivity. Stage 5 checks its cost of debt "
                    "against the interest rate on debt here, and its terminal growth against your "
                    "final-year growth.",
                    className="erw-stat-sub",
                ),
            ],
            className="erw-stat",
        )
    ]


def notes_view(run_id: str | None, payload: dict[str, Any]) -> Any:
    """Above the forecast: the industry's model guide (how it is normally modelled, what Stage 3 has of it,
    which build is in use), then the warnings."""
    from app.components import model_guide as guide_panel

    try:
        guide = guide_panel.panel(guide_panel.for_run(run_id, payload))
    except Exception:  # noqa: BLE001 - the guide is advice: a failure to draw it never hides the forecast
        guide = None
    warn = warn_view(payload)
    return [x for x in (guide, warn) if x is not None] or None


def warn_view(payload: dict[str, Any]) -> Any:
    items = [
        *disc.warnings(payload),
        *[c["message"] for c in (payload.get("schedules") or {}).get("scenario_checks") or []],
        *[w for w in [(payload.get("schedules") or {}).get("year_check")] if w],
        *[
            w
            for w in [((payload.get("schedules") or {}).get("current_year_retired") or {}).get("reason")]
            if w
        ],
    ]
    if not items:
        return None
    return html.Div(
        [html.Div([html.I(className="bi bi-exclamation-triangle me-1"), w]) for w in items],
        className="erw-plan-note mb-2",
    )


def _locked(payload: dict[str, Any], case: str, key: str) -> bool:
    """A slider whose rows a driver tree sets (the revenue build owns them)."""
    owned = disc.tree_owned(payload, case)
    if key in ("growth_y1", "growth_final"):
        drivers = {a["driver"] for a in payload.get("assumptions") or [] if a.get("case") == case}
        growth = [d for d in drivers if d.startswith(disc.SEG_PREFIX)] or ["revenue_growth"]
        return all(d in owned for d in growth)
    return key in owned


def input_values(payload: dict[str, Any], case: str) -> tuple[list[Any], list[Any], list[Any]]:
    """Slider values, box values (display units) and hints for every input, in KEYS order."""
    stored = disc.read(payload, case)
    smap = slot_map(payload)
    shown, hints = [], []
    for k in KEYS:
        rk = smap.get(k)
        shown.append(disc.to_display(rk, stored.get(rk)) if rk else None)
        if rk and _locked(payload, case, rk):
            hints.append(TREE_HINT)
        elif rk:
            hints.append(disc.history_hint(payload, rk) or _method_hint(payload, case, rk))
        else:
            hints.append("")
    return shown, list(shown), hints


def _method_hint(payload: dict[str, Any], case: str, key: str) -> str:
    row = next(
        (a for a in payload.get("assumptions") or [] if a.get("case") == case and a.get("driver") == key),
        None,
    )
    return f"Default set by: {row['method']}" if row and row.get("method") else ""


def slider_props(payload: dict[str, Any], case: str) -> dict[str, list[Any]]:
    """Per-key slider range (min, max, step, marks: company-sized for $M and $/share inputs), the locked
    state (driver-tree rows) and the label (segment names for segment slots), in KEYS order."""
    stored = disc.read(payload, case)
    base = (payload.get("schedules") or {}).get("base") or {}
    smap = slot_map(payload)
    out: dict[str, list[Any]] = {"min": [], "max": [], "step": [], "marks": [], "disabled": [], "label": []}
    for k in KEYS:
        rk = smap.get(k) or "seg:"
        cur = disc.to_display(rk, stored.get(rk)) if rk in stored else None
        lo, hi, step = disc.bounds(payload, rk, cur)
        out["min"].append(lo)
        out["max"].append(hi)
        out["step"].append(step)
        out["marks"].append(disc.marks(rk, lo, hi))
        out["disabled"].append(bool(smap.get(k)) and _locked(payload, case, rk))
        out["label"].append(_row_label(payload, case, k, smap.get(k), base))
    return out


def row_styles(payload: dict[str, Any]) -> list[dict[str, str]]:
    """Shown sliders (relevant + added - removed, erw.engine.inputs_catalog) visible; the rest hidden."""
    on = set(catalog.shown(payload))
    smap = slot_map(payload)
    return [{} if smap.get(k) in on else {"display": "none"} for k in KEYS]


def apply_input(payload: dict[str, Any], case: str, key: str, raw: Any) -> dict[str, Any] | None:
    """Payload with one slider/box value written in, or None when the value is unusable. ``key`` is a page
    key (segment slots are mapped to their driver)."""
    rk = slot_map(payload).get(key)
    if rk is None:
        return None
    stored = disc.from_display(rk, raw)
    if stored is None:
        return None
    return disc.write(payload, case, rk, stored)


def apply_shown(payload: dict[str, Any], key: str, add: bool) -> dict[str, Any] | None:
    """Payload with a slider added (rows created if missing) or hidden; None for an unknown page key."""
    rk = slot_map(payload).get(key)
    if rk is None:
        return None
    return catalog.add(payload, rk) if add else catalog.remove(payload, rk)


# ------------------------------------------------------------------ Street consensus chips
STREET_KEYS = [k for k in KEYS if k in cons.STAGE4]


def street_views(
    payload: dict[str, Any], case: str, rows: list[dict[str, Any]], as_of: Any = None
) -> tuple[list[Any], list[str], list[Any]]:
    """Chip children, chip classes and popover bodies for every Street key (STREET_KEYS order)."""
    base = (payload.get("schedules") or {}).get("base") or {}
    periods = base.get("periods") or []
    stored = disc.read(payload, case) if base else {}
    out: tuple[list[Any], list[str], list[Any]] = ([], [], [])
    for k in STREET_KEYS:
        spec = disc.SPEC[k]
        c = cons.consensus(k, rows, periods, 4, as_of, base.get("revenue"))
        children, cls, body = street_chip.render(c, disc.to_display(k, stored.get(k)), spec.scale, spec.unit)
        out[0].append(children)
        out[1].append(cls)
        out[2].append(body)
    return out


# ------------------------------------------------------------------ layout + callback
def settings_bar() -> html.Div:
    return html.Div(
        [
            html.Div(
                [
                    html.Span("Forecast years", className="erw-label"),
                    dbc.Input(
                        id=f"{P}-years", type="number", min=1, max=15, step=1, size="sm", debounce=True
                    ),
                ],
                className="erw-fc-setting",
            ),
            # the general model's cash floor and interest basis: hidden for a bank (``_sync``)
            html.Div(
                [
                    html.Span("Minimum cash ($M, revolver plug)", className="erw-label"),
                    dbc.Input(
                        id=f"{P}-mincash",
                        type="number",
                        min=0,
                        step=100,
                        size="sm",
                        debounce=True,
                        placeholder="none",
                    ),
                ],
                id=f"{P}-mincash-setting",
                className="erw-fc-setting",
            ),
            html.Div(
                [
                    html.Span("Interest on", className="erw-label"),
                    dbc.RadioItems(
                        id=f"{P}-basis",
                        options=[
                            {"label": "Opening balances", "value": "opening"},
                            {"label": "Average balances (iterated)", "value": "average"},
                        ],
                        value="opening",
                        inline=True,
                        className="erw-fc-basis",
                    ),
                ],
                id=f"{P}-basis-setting",
                className="erw-fc-setting",
            ),
            html.Span(
                BANK_SETTINGS_NOTE,
                id=f"{P}-bank-settings-note",
                className="erw-hint",
                style={"display": "none"},
            ),
        ],
        className="erw-fc-settings",
    )


BANK_SETTINGS_NOTE = (
    "Bank: no minimum cash or revolver, and no choice of interest basis. Cash is an earning asset, "
    "short-term borrowings fund the gap, and interest comes from the yields and funding costs on average "
    "balances (see the driver tree below)."
)


def bank_settings(payload: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Show or hide the general model's cash settings: they do nothing in the bank template."""
    bank = bank_model.is_bank((payload.get("schedules") or {}).get("base"))
    hide: dict[str, str] = {"display": "none"}
    show: dict[str, str] = {}
    return [
        (f"{P}-mincash-setting", {"style": hide if bank else show}),
        (f"{P}-basis-setting", {"style": hide if bank else show}),
        (f"{P}-bank-settings-note", {"style": show if bank else hide}),
        # the driver-tree panel: a bank's tree is its template (app.components.bank_tree), not segments
        (f"{driver_tree.P}-title", {"children": driver_tree.BANK_TITLE if bank else driver_tree.TITLE}),
        (f"{driver_tree.P}-hint", {"style": hide if bank else show}),
    ]


def work_area() -> html.Div:
    return html.Div(
        [
            share_basis_notice.layout(STAGE),
            html.Div(
                [
                    html.Span("Case", className="erw-label"),
                    dbc.RadioItems(
                        id=f"{P}-case",
                        options=[{"label": c.capitalize(), "value": c} for c in CASES],
                        value="base",
                        className="erw-segmented",
                        inputClassName="btn-check",
                        labelClassName="btn btn-outline-secondary btn-sm",
                        labelCheckedClassName="active",
                    ),
                    html.Span("Edits apply to", className="erw-label ms-3"),
                    dcc.Dropdown(
                        id=f"{P}-scope",
                        options=[{"label": v, "value": k} for k, v in case_edits.SCOPES.items()],
                        value="case",
                        clearable=False,
                        searchable=False,
                        className="erw-fc-scope",
                        style={"minWidth": "320px", "display": "inline-block", "verticalAlign": "middle"},
                    ),
                ],
                className="mb-2",
            ),
            dcc.Store(id=f"{P}-rows-sent", data={}),
            html.Div(id=f"{P}-checks", className="erw-fc-checks mb-3"),
            settings_bar(),
            inputs_panel(),
            driver_rank.section(),
            driver_tree.section(),
            html.Div("Assumptions, year by year", className="erw-form-title mt-3"),
            html.Div(
                [
                    html.Span(className="erw-fc-key-input"),
                    "Inputs: edit the blue cells (in the unit shown). Every statement line is calculated "
                    "from them. ⚠ marks a value far outside history, which needs a reason before approval. "
                    "⚑ marks growth starting from a year with an acquisition or divestiture the filings do "
                    "not let the app take out: the figure is under Reasonableness check.",
                ],
                className="erw-hint erw-fc-key mb-1",
            ),
            dash_table.DataTable(
                id=f"{P}-grid",
                data=[],
                columns=[],
                editable=True,
                style_table={"overflowX": "auto"},
                style_cell={
                    "fontFamily": "inherit",
                    "fontSize": "13px",
                    "padding": "6px",
                    "minWidth": "70px",
                },
                style_cell_conditional=[
                    {"if": {"column_id": "group"}, "textAlign": "left", "minWidth": "120px"},
                    {"if": {"column_id": "label"}, "textAlign": "left", "minWidth": "210px"},
                    {"if": {"column_id": "unit"}, "textAlign": "left", "minWidth": "50px"},
                    {
                        "if": {"column_id": "method"},
                        "textAlign": "left",
                        "minWidth": "170px",
                        "whiteSpace": "normal",
                    },
                    {"if": {"column_id": "justification"}, "textAlign": "left", "minWidth": "200px"},
                ],
                style_data_conditional=[
                    {"if": {"column_id": c}, "color": "#5d6874", "backgroundColor": "#f5f6f8"}
                    for c in ("group", "unit", "method")
                ]
                + [
                    {
                        "if": {"filter_query": '{tree} = "yes"'},
                        "color": "#5d6874",
                        "backgroundColor": "#f5f6f8",
                        "fontStyle": "italic",
                    }
                ],
                style_header={"fontWeight": "600"},
                css=[
                    {
                        "selector": "td.dash-cell[data-dash-column^='FY']",
                        "rule": "color: #1e4f8a; background-color: #edf2f8;",
                    }
                ],
            ),
            html.Small("Press Save draft to keep changes.", className="erw-hint"),
            html.Div(id=f"{P}-note", className="mt-3"),
            dbc.Tabs(
                [
                    dbc.Tab(html.Div(id=f"{P}-tab-{t}"), label=label, tab_id=t)
                    for t, label in zip(
                        TABS,
                        (
                            "Income statement",
                            "Balance sheet",
                            "Cash flow",
                            "Schedules",
                            "Non-GAAP",
                            "History ratios",
                        ),
                        strict=True,
                    )
                ]
                + [dbc.Tab(estimate_changes_panel.layout(), label="Estimate changes", tab_id="chg")],
                id=f"{P}-tabs",
                active_tab="is",
                className="erw-fin-tabs mt-2",
            ),
            case_shocks_panel.layout(),
            sanity_panel.layout(STAGE),
            trace_panel.layout(STAGE),
        ],
        className="erw-form",
    )


MENU_SENT = "__add_menu__"  # key in the ``fc-rows-sent`` store for the "Add slider" menu


def unsent(
    menu: list[Any],
    hints: list[Any],
    styles: list[dict[str, str]],
    props: dict[str, list[Any]],
    sent: dict[str, str] | None,
) -> tuple[Any, list[tuple[dict[str, str], dict[str, Any]]], dict[str, str]]:
    """What the browser does not show yet: (menu or no_update, [(component id, props)], new ``sent``).

    Per-row settings (range, marks, lock, hint, label, shown or hidden) rarely change, and nothing listens
    to them. Declared as callback outputs they made the sync callback touch about 500 properties, which
    the browser walks before every action near Stage 4 (docs/perf/README.md). They are sent with
    ``set_props`` instead, and only for rows whose settings differ from what was last sent (``sent``, the
    ``fc-rows-sent`` store, which resets with the page). The "Add slider" menu is skipped the same way.
    """
    sent = dict(sent or {})
    menu_sig = json.dumps(menu, cls=plotly.utils.PlotlyJSONEncoder)
    out_menu: Any = no_update if sent.get(MENU_SENT) == menu_sig else menu
    sent[MENU_SENT] = menu_sig
    updates: list[tuple[dict[str, str], dict[str, Any]]] = []
    for i, k in enumerate(KEYS):
        slider = {n: props[n][i] for n in ("min", "max", "step", "marks", "disabled")}
        sig = json.dumps([hints[i], styles[i], slider, props["label"][i]], default=str)
        if sent.get(k) == sig:
            continue
        sent[k] = sig
        updates += [
            ({"type": HINT, "key": k}, {"children": hints[i]}),
            ({"type": ROW, "key": k}, {"style": styles[i]}),
            ({"type": SL, "key": k}, slider),
            ({"type": BX, "key": k}, {"disabled": props["disabled"][i]}),
            ({"type": LBL, "key": k}, {"children": props["label"][i]}),
        ]
    return out_menu, updates, sent


def _same_value(new: Any, old: Any) -> bool:
    """True when the browser already shows this slider/box value (so it need not be sent again)."""
    return type(new) is type(old) and new == old


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    payload_id = pid("payload", STAGE)

    @app.callback(
        Output(payload_id, "value", allow_duplicate=True),
        Output(f"{P}-grid", "data"),
        Output(f"{P}-grid", "columns"),
        *[Output(f"{P}-tab-{t}", "children") for t in TABS],
        Output(f"{P}-note", "children"),
        Output(f"{P}-checks", "children"),
        Output(f"{P}-years", "value"),
        Output(f"{P}-mincash", "value"),
        Output(f"{P}-basis", "value"),
        Output({"type": SL, "key": ALL}, "value"),
        Output({"type": BX, "key": ALL}, "value"),
        Output(f"{P}-add-menu", "children"),
        Output(f"{P}-wacc", "children"),
        Output(f"{P}-warn", "children"),
        Output(f"{P}-rows-sent", "data"),
        Input(payload_id, "value"),
        Input(f"{P}-case", "value"),
        Input(f"{P}-grid", "data_timestamp"),
        Input({"type": SL, "key": ALL}, "value"),
        Input({"type": BX, "key": ALL}, "value"),
        Input(f"{P}-years", "value"),
        Input(f"{P}-mincash", "value"),
        Input(f"{P}-basis", "value"),
        State(f"{P}-grid", "data"),
        State(f"{P}-rows-sent", "data"),
        State(f"{P}-scope", "value"),
        State("research-run", "value"),
        prevent_initial_call=True,
    )
    def _sync(  # type: ignore[no-untyped-def]
        payload_text, case, _ts, sliders, boxes, years, min_cash, basis, grid, sent, scope, run_id
    ):
        payload = _load(payload_text)
        case = case or "base"
        trig = ctx.triggered_id
        edited = False
        if isinstance(trig, dict) and trig.get("type") in (SL, BX):
            i = KEYS.index(trig["key"])
            raw = boxes[i] if trig["type"] == BX else sliders[i]
            changed = apply_input(payload, case, trig["key"], raw)
            if changed is not None:
                payload, edited = case_edits.spread_assumptions(payload, changed, case, scope or "case"), True
        elif trig == f"{P}-grid":
            changed = apply_grid(payload, case, grid or [])
            payload, edited = case_edits.spread_assumptions(payload, changed, case, scope or "case"), True
        elif trig in (f"{P}-years", f"{P}-mincash", f"{P}-basis"):
            payload, edited = apply_settings(payload, years, min_cash, basis), True
        fresh = recalc(payload) if (payload.get("schedules") or {}).get("base") else payload
        write = (
            json.dumps(fresh, indent=2, default=str)
            if (edited and not _same(fresh, _load(payload_text))) or not _same(fresh, payload)
            else no_update
        )
        rows, cols = grid_rows(fresh, case)
        why = "" if (fresh.get("schedules") or {}).get("base") else no_model_reason(run_id)
        panes, checks, note = render(fresh, case, why)
        sl, bx, hints = input_values(fresh, case)
        props = slider_props(fresh, case)
        settings = settings_of(fresh)
        n_years = len(((fresh.get("schedules") or {}).get("base") or {}).get("periods") or []) or None
        menu, row_updates, sent = unsent(add_menu(fresh), hints, row_styles(fresh), props, sent)
        for component_id, new_props in [*row_updates, *bank_settings(fresh)]:
            set_props(component_id, new_props)
        return (
            write,
            rows,
            cols,
            *panes,
            note,
            checks,
            n_years,
            settings.get("min_cash"),
            settings.get("interest_basis") or "opening",
            [no_update if _same_value(v, old) else v for v, old in zip(sl, sliders, strict=True)],
            [no_update if _same_value(v, old) else v for v, old in zip(bx, boxes, strict=True)],
            menu,
            readout(fresh),
            notes_view(run_id, fresh),
            sent,
        )

    @app.callback(
        Output(payload_id, "value", allow_duplicate=True),
        Input({"type": ADD, "key": ALL}, "n_clicks"),
        Input({"type": RM, "key": ALL}, "n_clicks"),
        State(payload_id, "value"),
        prevent_initial_call=True,
    )
    def _add_remove(_adds, _rms, payload_text):  # type: ignore[no-untyped-def]
        trig = ctx.triggered_id
        # menu items are re-created on every redraw (n_clicks 0): only a real click counts
        if not isinstance(trig, dict) or not (ctx.triggered and ctx.triggered[0].get("value")):
            return no_update
        changed = apply_shown(_load(payload_text), trig["key"], add=trig.get("type") == ADD)
        return no_update if changed is None else json.dumps(changed, indent=2, default=str)

    @app.callback(
        Output({"type": f"{P}-street", "key": ALL}, "children"),
        Output({"type": f"{P}-street", "key": ALL}, "className"),
        Output({"type": f"{P}-street-body", "key": ALL}, "children"),
        Input(payload_id, "value"),
        Input(f"{P}-case", "value"),
        Input(f"{P}-street-ver", "data"),
        State("research-run", "value"),
        # not at page load: the chips are drawn when Stage 4 is (its output box is an input here)
        prevent_initial_call=True,
    )
    def _street(payload_text, case, _ver, run_id):  # type: ignore[no-untyped-def]
        views = street_views(_load(payload_text), case or "base", street_chip.for_run(run_id).rows)
        return street_chip.in_layout_order(STREET_KEYS, views, ctx.outputs_list[0])

    street_chip.register_import(app, P)
    non_gaap_panel.register_callbacks(
        app, payload_id, f"{P}-case", lambda run_id: street_chip.for_run(run_id).rows
    )
    driver_tree.register_callbacks(app, payload_id, f"{P}-case", f"{P}-scope")
    driver_rank.register_callbacks(app, payload_id)
    case_shocks_panel.register_callbacks(app, payload_id)
    estimate_changes_panel.register_callbacks(app, payload_id)
    sanity_panel.register_callbacks(app, STAGE, payload_id, pid("inherited", STAGE))
    share_basis_notice.register_callbacks(app, STAGE, payload_id, pid("inherited", STAGE))
    trace_panel.register_callbacks(app, STAGE, payload_id, pid("inherited", STAGE))
