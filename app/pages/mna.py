"""M&A tab: sale-of-company analysis and a merger model, built the way a fairness opinion is laid out.

1. Industry reference: the analyses financial advisers ran in recent sales of companies in an industry (SIC
   code), read from SEC merger filings (``erw.ingest.fairness_opinions``): which multiples, the ranges they
   chose, DCF discount rates. Each filing is linked; a search that fails says so and fills nothing.
2. The target: value per share by analysis (trading range, selected companies, precedent transactions,
   premiums paid, DCF standalone and with synergies, leveraged buyout) and what an offer price implies.
3. The acquirer: sources and uses, pro forma EPS, accretion / dilution, exchange ratio, ownership.

All calculation is in ``erw.engine.mna``; nothing here is written for one company or industry. An analysis
is saved by name (``erw.services.mna_store``) and downloads as an Excel model with live formulas.
"""

from __future__ import annotations

from typing import Any

import dash_bootstrap_components as dbc
from dash import Input, Output, State, ctx, dcc, html, no_update

from app.components import valuation_charts as charts
from app.services import session_factory
from erw.engine import mna
from erw.export.mna_xlsx import workbook
from erw.ingest import industry_library as lib
from erw.services import mna_load, mna_store

P = "mna"

# (key, label, kind): num | pct (typed as a percentage) | list (comma-separated) | pctlist | text
TARGET = [
    ("t_name", "Target", "text"),
    ("t_price", "Unaffected share price ($)", "num"),
    ("t_shares", "Diluted shares (M)", "num"),
    ("t_net_debt", "Net debt ($M; negative = net cash)", "num"),
    ("t_high", "52-week high ($)", "num"),
    ("t_low", "52-week low ($)", "num"),
    ("t_revenue_ltm", "Revenue, last 12 months ($M)", "num"),
    ("t_revenue_ntm", "Revenue, next 12 months ($M)", "num"),
    ("t_ebitda_ltm", "EBITDA, last 12 months ($M)", "num"),
    ("t_ebitda_ntm", "EBITDA, next 12 months ($M)", "num"),
    ("t_fcf_ntm", "Unlevered FCF, next 12 months ($M)", "num"),
    ("t_eps_ntm", "EPS, next 12 months ($)", "num"),
    ("t_net_income", "Net income by year ($M, e.g. 400, 450, 500)", "list"),
    ("t_book_equity", "Book equity ($M)", "num"),
    ("t_tax", "Tax rate (%)", "pct"),
]
COMPS = ["ev_revenue_ntm", "ev_ebitda_ntm", "ev_fcf_ntm", "pe_ntm"]
PRECEDENTS = ["ev_revenue_ltm", "ev_revenue_ntm", "ev_ebitda_ltm", "ev_ebitda_ntm"]
DCF = [("dcf_fcf", "Unlevered free cash flow by year ($M, e.g. 500, 560, 620, 680, 740)", "list")]
SYNERGIES = [
    ("syn_run", "Run-rate synergies, pre-tax ($M)", "num"),
    ("syn_phase", "Phase-in by year (%, e.g. 50, 100)", "pctlist"),
    ("syn_cost", "One-time cost to achieve ($M)", "num"),
]
LBO = [
    ("lbo_lev", "Debt at entry (x LTM EBITDA)", "num"),
    ("lbo_rate", "Interest rate (%)", "pct"),
    ("lbo_growth", "EBITDA growth (%)", "pct"),
    ("lbo_conv", "Cash flow before interest (% of EBITDA)", "pct"),
    ("lbo_years", "Holding period (years)", "num"),
]
DEAL = [
    ("d_offer", "Offer price per share ($)", "num"),
    ("d_stock", "Paid in acquirer stock (%)", "pct"),
    ("d_debt", "Cash part funded by new debt (%)", "pct"),
    ("d_debt_rate", "Interest rate on new debt (%)", "pct"),
    ("d_cash_rate", "Yield given up on cash used (%)", "pct"),
    ("d_fees", "Fees (% of equity value)", "pct"),
    ("d_intang", "Excess price written up as intangibles (%)", "pct"),
    ("d_life", "Intangibles' life (years)", "num"),
]
ACQUIRER = [
    ("a_name", "Acquirer", "text"),
    ("a_price", "Share price ($)", "num"),
    ("a_shares", "Diluted shares (M)", "num"),
    ("a_net_income", "Net income by year ($M, same years as the target)", "list"),
    ("a_tax", "Tax rate (%)", "pct"),
    ("a_ebitda", "EBITDA ($M)", "num"),
    ("a_net_debt", "Net debt ($M)", "num"),
]
# (key, label, kind) for the low/high pairs
RANGES = (
    [(f"c_{k}", f"Selected companies: {mna.MULTIPLES[k][0]} (x)", "num") for k in COMPS]
    + [(f"p_{k}", f"Precedent transactions: {mna.MULTIPLES[k][0]} (x)", "num") for k in PRECEDENTS]
    + [("prem", "Premiums paid over the unaffected price (%)", "pct")]
)
DCF_RANGES = [("wacc", "Discount rate, WACC (%)", "pct"), ("growth", "Perpetuity growth (%)", "pct")]
LBO_RANGES = [
    ("lbo_exit", "Exit multiple (x EBITDA)", "num"),
    ("lbo_irr", "Buyer's required return (%)", "pct"),
]
SINGLES = [*TARGET, *DCF, *SYNERGIES, *LBO, *DEAL, *ACQUIRER]
PAIRS = [*RANGES, *DCF_RANGES, *LBO_RANGES]
KIND = {k: kind for k, _, kind in SINGLES} | {
    f"{k}_{end}": kind for k, _, kind in PAIRS for end in ("lo", "hi")
}
KEYS = list(KIND)


# ------------------------------------------------------------------ inputs
def _input(key: str, kind: str, placeholder: str = "") -> dbc.Input:
    return dbc.Input(
        id=f"{P}-{key}",
        type="text" if kind in ("text", "list", "pctlist") else "number",
        size="sm",
        placeholder=placeholder,
        persistence=True,
        persistence_type="local",
        debounce=True,
    )


def _fields(fields: list[tuple[str, str, str]], md: int = 3) -> dbc.Row:
    return dbc.Row(
        [
            dbc.Col([html.Label(label, className="erw-label"), _input(key, kind)], md=md, className="mb-2")
            for key, label, kind in fields
        ]
    )


def _pairs(fields: list[tuple[str, str, str]]) -> dbc.Row:
    return dbc.Row(
        [
            dbc.Col(
                [
                    html.Label(label, className="erw-label"),
                    dbc.InputGroup(
                        [_input(f"{key}_lo", kind, "low"), _input(f"{key}_hi", kind, "high")], size="sm"
                    ),
                ],
                md=4,
                className="mb-2",
            )
            for key, label, kind in fields
        ]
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


def _num(v: Any, kind: str) -> Any:
    """A typed value from a form field: None when empty or unreadable."""
    if kind == "text":
        return (v or "").strip() if isinstance(v, str) else ""
    if kind in ("list", "pctlist"):
        parts = [mna._n(x.strip()) for x in str(v or "").replace(";", ",").split(",") if x.strip()]
        vals = [x for x in parts if x is not None]
        return [x / 100 for x in vals] if kind == "pctlist" else vals
    x = mna._n(v)
    return x / 100 if (kind == "pct" and x is not None) else x


def build(values: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """(target, acquirer, deal) for ``erw.engine.mna`` from the form's values."""
    v = {k: _num(values.get(k), KIND[k]) for k in KEYS}

    def rng(key: str) -> list[Any] | None:
        lo, hi = v[f"{key}_lo"], v[f"{key}_hi"]
        return None if lo is None and hi is None else [lo, hi]

    lbo = {
        "leverage": v["lbo_lev"],
        "interest_rate": v["lbo_rate"],
        "growth": v["lbo_growth"],
        "cash_conversion": v["lbo_conv"],
        "years": v["lbo_years"],
        "exit_multiple": rng("lbo_exit"),
        "irr": rng("lbo_irr"),
    }
    t = {
        "name": v["t_name"],
        "price": v["t_price"],
        "shares": v["t_shares"],
        "net_debt": v["t_net_debt"],
        "high_52w": v["t_high"],
        "low_52w": v["t_low"],
        **{
            k: v[f"t_{k}"]
            for k in ("revenue_ltm", "revenue_ntm", "ebitda_ltm", "ebitda_ntm", "fcf_ntm", "eps_ntm")
        },
        "net_income": v["t_net_income"],
        "book_equity": v["t_book_equity"],
        "tax_rate": v["t_tax"],
        "ebitda": v["t_ebitda_ltm"],
        "comps": {k: rng(f"c_{k}") for k in COMPS if rng(f"c_{k}")},
        "precedents": {k: rng(f"p_{k}") for k in PRECEDENTS if rng(f"p_{k}")},
        "premiums": rng("prem"),
        "dcf": {"fcf": v["dcf_fcf"], "wacc": rng("wacc"), "growth": rng("growth")},
        "synergies": {"run_rate": v["syn_run"], "phase": v["syn_phase"], "one_time_cost": v["syn_cost"]},
        "lbo": lbo if any(x is not None for x in lbo.values()) else {},
        "offer_price": v["d_offer"],
    }
    a = {
        "name": v["a_name"],
        "price": v["a_price"],
        "shares": v["a_shares"],
        "net_income": v["a_net_income"],
        "tax_rate": v["a_tax"],
        "ebitda": v["a_ebitda"],
        "net_debt": v["a_net_debt"],
    }
    d = {
        "offer_price": v["d_offer"],
        "pct_stock": v["d_stock"],
        "pct_cash_from_debt": v["d_debt"],
        "debt_rate": v["d_debt_rate"],
        "cash_rate": v["d_cash_rate"],
        "fees_pct": v["d_fees"],
        "synergies": v["syn_run"],
        "synergy_phase": v["syn_phase"],
        "intangibles_pct": v["d_intang"],
        "intangibles_life": v["d_life"],
    }
    return t, a, d


GRID_PREMIUMS = [0.1, 0.2, 0.3, 0.4, 0.5]
GRID_STOCK = [0.0, 0.25, 0.5, 0.75, 1.0]


def calculate(values: dict[str, Any]) -> dict[str, Any]:
    t, a, d = build(values)
    merger = mna.merger_model(a, t, d) if any(values.get(k) not in (None, "") for k, _, _ in ACQUIRER) else {}
    grid = mna.accretion_grid(a, t, d, GRID_PREMIUMS, GRID_STOCK) if merger.get("years") else {}
    return {"t": t, "a": a, "d": d, "valuation": mna.takeover_valuation(t), "merger": merger, "grid": grid}


# ------------------------------------------------------------------ results
def _table(head: list[str], rows: list[list[Any]]) -> dbc.Table:
    return dbc.Table(
        [
            html.Thead(html.Tr([html.Th(h) for h in head])),
            html.Tbody([html.Tr([html.Td(c) for c in r]) for r in rows]),
        ],
        size="sm",
        bordered=False,
        className="erw-table",
    )


def _usd(v: Any, d: int = 2) -> str:
    return f"${v:,.{d}f}" if isinstance(v, int | float) else "-"


def _pct(v: Any) -> str:
    return f"{v:+.1%}" if isinstance(v, int | float) else "-"


def valuation_view(res: dict[str, Any]) -> Any:
    val, t = res["valuation"], res["t"]
    rows = val.get("rows") or []
    out: list[Any] = []
    if rows:
        fig = charts.football_field(
            rows,
            t.get("price"),
            t.get("offer_price"),
            point_labels=("Midpoint", "Low", "High"),
            line_labels=("Unaffected price", "Offer"),
        )
        out.append(dcc.Graph(figure=fig, config={"displayModeBar": False}))
        out.append(
            html.Small(
                "Dot = midpoint of each range. Lines: the unaffected share price and, when entered, the "
                "offer.",
                className="erw-hint d-block mb-2",
            )
        )
        out.append(
            _table(
                ["Analysis", "Low", "High", "Basis"],
                [[r["label"], _usd(r["low"]), _usd(r["high"]), r["basis"]] for r in rows],
            )
        )
    if val.get("skipped"):
        out.append(
            html.Details(
                [
                    html.Summary(f"{len(val['skipped'])} analyses not shown, and why"),
                    html.Ul([html.Li(f"{s['label']}: {s['why']}") for s in val["skipped"]]),
                ],
                className="erw-hint",
            )
        )
    offer = val.get("offer") or {}
    if offer:
        lines = [
            ["Offer price per share", _usd(offer["offer_price"])],
            ["Premium to the unaffected price", _pct(offer.get("premium"))],
            ["Premium to the 52-week high", _pct(offer.get("premium_to_52w_high"))],
            ["Equity value", _usd(offer["equity_value"], 0) + "M"],
            ["Enterprise value", _usd(offer["enterprise_value"], 0) + "M"],
            *[[f"Implied {m['label']}", f"{m['value']:.1f}x"] for m in offer["multiples"]],
        ]
        out += [html.Div(html.Strong("What the offer implies"), className="mt-3"), _table(["", ""], lines)]
    return (
        html.Div(out)
        if out
        else html.Small("Enter the target's figures and press Calculate.", className="erw-hint")
    )


def merger_view(res: dict[str, Any]) -> Any:
    m, grid = res["merger"], res["grid"]
    if not m:
        return html.Small("Enter the acquirer to see the merger model.", className="erw-hint")
    if m.get("error"):
        return html.Div(m["error"], className="text-warning")
    ys = m["years"]
    lines = [
        ("Acquirer net income ($M)", "acquirer_net_income", lambda v: f"{v:,.0f}"),
        ("Target net income ($M)", "target_net_income", lambda v: f"{v:,.0f}"),
        ("Synergies, after tax", "synergies_after_tax", lambda v: f"{v:,.0f}"),
        ("Interest on new debt, after tax", "interest_after_tax", lambda v: f"{v:,.0f}"),
        ("Income lost on cash used, after tax", "lost_cash_income_after_tax", lambda v: f"{v:,.0f}"),
        ("Amortisation of acquired intangibles, after tax", "amortisation_after_tax", lambda v: f"{v:,.0f}"),
        ("Pro forma net income ($M)", "pro_forma_net_income", lambda v: f"{v:,.0f}"),
        ("Acquirer standalone EPS", "standalone_eps", _usd),
        ("Pro forma EPS", "pro_forma_eps", _usd),
        ("Accretion / (dilution)", "accretion", _pct),
        ("Accretion before amortisation", "cash_accretion", _pct),
        ("Pre-tax synergies needed to break even ($M)", "breakeven_synergies", lambda v: f"{v:,.0f}"),
    ]
    table = _table(
        ["", *[f"Year {y['year']}" for y in ys]],
        [[label, *[fmt(y[key]) if y.get(key) is not None else "-" for y in ys]] for label, key, fmt in lines],
    )
    facts = [
        ["Equity purchase price", _usd(m["equity_value"], 0) + "M"],
        [
            "Funded by new shares / new debt / cash on hand",
            " / ".join(
                _usd(m["sources"][k], 0) + "M" for k in ("new_shares_value", "new_debt", "cash_on_hand")
            ),
        ],
        [
            "Exchange ratio",
            f"{m['exchange_ratio']:.4f} acquirer shares + {_usd(m['cash_per_share'])} cash per target share",
        ],
        ["Target holders own", f"{m['target_ownership']:.1%} of the combined company"],
        [
            "Offer P/E vs acquirer P/E",
            f"{m['offer_pe']:.1f}x vs {m['acquirer_pe']:.1f}x"
            if m.get("offer_pe") and m.get("acquirer_pe")
            else "-",
        ],
        [
            "Goodwill / acquired intangibles",
            f"{_usd(m['goodwill'], 0)}M / {_usd(m['intangibles'], 0)}M"
            if m.get("goodwill") is not None
            else "-",
        ],
        [
            "Pro forma net debt / EBITDA",
            f"{m['pro_forma_leverage']:.1f}x (run-rate synergies included)"
            if m.get("pro_forma_leverage") is not None
            else "-",
        ],
    ]
    out: list[Any] = [table, _table(["", ""], facts)]
    out += [html.Small(n, className="erw-hint d-block") for n in m.get("notes") or []]
    if grid.get("rows"):
        out.append(
            html.Div(
                html.Strong(f"Year {grid['year']} accretion by premium and stock share"), className="mt-3"
            )
        )
        out.append(
            _table(
                ["Premium (offer)", *[f"{s:.0%} stock" for s in grid["stock_mix"]]],
                [
                    [f"{r['premium']:.0%} ({_usd(r['offer_price'])})", *[_pct(c) for c in r["accretion"]]]
                    for r in grid["rows"]
                ],
            )
        )
    return html.Div(out)


# ------------------------------------------------------------------ industry reference
def industry_options() -> list[dict[str, str]]:
    return [
        {"label": m.label, "value": ", ".join(c for c in m.sic if len(c) == 4)[:23]}
        for m in lib.modules()
        if any(len(c) == 4 for c in m.sic)
    ]


def run_research(sic: str) -> dict[str, Any]:
    """Fairness-opinion research for the SIC code(s); {error} when EDGAR cannot be read."""
    from erw.ingest import fairness_opinions as fo
    from erw.ingest.sec import default_client

    try:
        res = fo.research(default_client(), sic=sic, limit=8)
    except Exception as exc:  # any failure: report it, show nothing
        return {"source": fo.SOURCE, "error": f"{type(exc).__name__}: {exc}"}
    if not res.get("error"):
        res["ranges"] = fo.reference_ranges(res.get("filings") or [])
    return res


def research_view(res: dict[str, Any] | None) -> Any:
    if not res:
        return None
    if res.get("error"):
        return html.Div(
            f"Could not be read ({res.get('source', 'SEC EDGAR')}): {res['error']}. Nothing was filled in.",
            className="text-warning",
        )
    filings = res.get("filings") or []
    if not filings:
        why = "; ".join(f"{s['company']}: {s['why']}" for s in (res.get("skipped") or [])[:4])
        return html.Div(
            "No merger filing with adviser analyses found for SIC "
            f"{res.get('sic')} in the last 5 years. {why}",
            className="erw-muted",
        )
    used = ", ".join(f"{r['label']} ({r['n']})" for r in res.get("summary") or [])
    rows = []
    for f in filings:
        for a in f.get("analyses") or []:
            bits = [
                f"{m['label']} {m.get('period', '')}".strip()
                + (f" {m['range'][0]:g}x-{m['range'][1]:g}x" if m.get("range") else "")
                for m in a.get("multiples") or []
            ]
            det = a.get("details") or {}
            for key, label in (("discount_rate", "discount rate"), ("terminal_growth", "perpetuity growth")):
                if det.get(key):
                    bits.append(f"{label} {det[key][0]:.1%}-{det[key][1]:.1%}")
            if det.get("terminal_multiple"):
                bits.append(
                    f"exit multiple {det['terminal_multiple'][0]:g}x-{det['terminal_multiple'][1]:g}x"
                )
            if det.get("sbc"):
                bits.append(str(det["sbc"]))
            if det.get("premium"):
                lo, hi = det["premium"]
                bits.append(f"premium {lo:.0%} to {hi:.0%} over the unaffected price")
            rows.append(
                [
                    html.A(
                        f"{f['company']} ({f['form']}, {f['date']})",
                        href=f["url"],
                        target="_blank",
                        rel="noopener noreferrer",
                    ),
                    a.get("advisor") or "-",
                    a.get("heading", ""),
                    "; ".join(bits) or "-",
                ]
            )
    ref = []
    for group, title in (
        ("comps", "Selected companies"),
        ("precedents", "Precedent transactions"),
        ("premiums", "Premiums paid"),
        ("dcf", "DCF"),
    ):
        for key, r in (res.get("ranges") or {}).get(group, {}).items():
            pct = group in ("dcf", "premiums")
            names = {
                "wacc": "discount rate",
                "growth": "perpetuity growth",
                "premium": "over the unaffected price",
            }
            label = names.get(key) or mna.MULTIPLES.get(key, (key,))[0]
            rng = f"{r['low']:.1%} to {r['high']:.1%}" if pct else f"{r['low']:g}x to {r['high']:g}x"
            ref.append(
                html.Li(
                    f"{title}, {label}: {rng} (middle of {r['n']} filing{'s' if r['n'] != 1 else ''}: "
                    f"{', '.join(r['companies'])})"
                )
            )
    return html.Div(
        [
            html.Div([html.Strong("Analyses used: "), used]),
            _table(["Sale (filing)", "Adviser", "Analysis", "Multiples, ranges and rates"], rows),
            html.Div(html.Strong("Reference ranges from these filings")) if ref else None,
            html.Ul(ref)
            if ref
            else html.Small("No range could be read from these filings.", className="erw-hint"),
            html.Small(
                f"{res.get('note', '')} Ranges depend on each target's growth and size: choose the sales "
                "that "
                "resemble yours. A premium range is read only where the adviser states the range it "
                "applied.",
                className="erw-hint d-block",
            ),
            html.Small(
                "Skipped: " + "; ".join(f"{s['company']} ({s['why']})" for s in res.get("skipped") or []),
                className="erw-hint d-block",
            )
            if res.get("skipped")
            else None,
        ]
    )


def fills(res: dict[str, Any] | None) -> dict[str, float]:
    """Form values for the ranges the filings give (percent fields as percentages)."""
    out: dict[str, float] = {}
    ranges = (res or {}).get("ranges") or {}
    for group, prefix, keys in (("comps", "c_", COMPS), ("precedents", "p_", PRECEDENTS)):
        for key, r in ranges.get(group, {}).items():
            if key in keys:
                out[f"{prefix}{key}_lo"], out[f"{prefix}{key}_hi"] = r["low"], r["high"]
    for key, r in ranges.get("dcf", {}).items():
        out[f"{key}_lo"], out[f"{key}_hi"] = round(r["low"] * 100, 2), round(r["high"] * 100, 2)
    prem = ranges.get("premiums", {}).get("premium")
    if prem:
        out["prem_lo"], out["prem_hi"] = round(prem["low"] * 100, 2), round(prem["high"] * 100, 2)
    return out


FILL_KEYS = [f"{k}_{e}" for k, _, _ in [*RANGES, *DCF_RANGES] for e in ("lo", "hi")]


# ------------------------------------------------------------------ load by ticker
LOAD_KEYS = {
    "t": ["t_name", "t_price", "t_shares", "t_net_debt", "t_high", "t_low", "t_revenue_ltm", "t_ebitda_ltm"]
    + ["t_book_equity"],
    "a": ["a_name", "a_price", "a_shares", "a_ebitda", "a_net_debt"],
}


def _loader(side: str, label: str) -> dbc.Row:
    return dbc.Row(
        [
            dbc.Col(dbc.Input(id=f"{P}-{side}-ticker", size="sm", placeholder=label, debounce=True), md=2),
            dbc.Col(
                dbc.Button(
                    [html.I(className="bi bi-cloud-download me-1"), "Load reported figures"],
                    id=f"{P}-{side}-load",
                    size="sm",
                    color="secondary",
                    outline=True,
                ),
                md="auto",
            ),
            dbc.Col(dcc.Loading(html.Small(id=f"{P}-{side}-load-msg", className="erw-hint"), type="dot")),
        ],
        className="mb-2 align-items-center",
    )


def load_company(side: str, ticker: str | None) -> tuple[dict[str, Any], Any]:
    """(form values to set, message) for one side's Load button. On any failure the values are empty."""
    try:
        got = mna_load.company(ticker or "", "target" if side == "t" else "acquirer")
    except Exception as exc:  # an unexpected failure fills nothing
        return {}, html.Span(f"Not loaded: {type(exc).__name__}: {exc}", className="text-warning")
    if got.get("error"):
        return {}, html.Span(got["error"], className="text-warning")
    notes = f" Not filled: {'; '.join(got['notes'])}." if got["notes"] else ""
    return got["values"], (
        f"Loaded {got['values'].get(f'{side}_name', '')} from {got['source']}. Revenue, EBITDA, net debt "
        "and book equity are the last fiscal year's, not the last twelve months'; forward figures, "
        f"forecasts and the tax rate are yours to enter.{notes}"
    )


# ------------------------------------------------------------------ saved analyses
def saved_options() -> list[dict[str, str]]:
    """The saved analyses for the Open list; empty when the database cannot be read."""
    try:
        rows = mna_store.listing(session_factory())
    except Exception:  # the list is a convenience: the tab still works without it
        return []
    return [
        {"label": f"{r['name']} (saved {r['updated_at']:%d %b %Y %H:%M} UTC)", "value": r["id"]} for r in rows
    ]


def _saved_bar() -> html.Div:
    return _section(
        "Saved analyses",
        "bi-folder2-open",
        [
            dbc.Row(
                [
                    dbc.Col(
                        [
                            html.Label("Name", className="erw-label"),
                            dbc.Input(id=f"{P}-name", size="sm", placeholder="e.g. the target's name"),
                        ],
                        md=3,
                    ),
                    dbc.Col(
                        dbc.Button([html.I(className="bi bi-save me-1"), "Save"], id=f"{P}-save", size="sm"),
                        md="auto",
                        className="d-flex align-items-end",
                    ),
                    dbc.Col(
                        [
                            html.Label("Saved", className="erw-label"),
                            dbc.Select(
                                id=f"{P}-saved", options=saved_options(), size="sm", placeholder="Choose one"
                            ),
                        ],
                        md=4,
                    ),
                    dbc.Col(
                        dbc.Button("Open", id=f"{P}-open", size="sm", color="secondary", outline=True),
                        md="auto",
                        className="d-flex align-items-end",
                    ),
                    dbc.Col(
                        dcc.ConfirmDialogProvider(
                            dbc.Button("Delete", size="sm", color="danger", outline=True),
                            id=f"{P}-delete",
                            message="Delete the chosen saved analysis? This cannot be undone.",
                        ),
                        md="auto",
                        className="d-flex align-items-end",
                    ),
                ],
                className="mb-1",
            ),
            html.Div(id=f"{P}-save-msg", className="erw-hint"),
        ],
        "Save keeps every input below and the industry reference shown. Saving under an existing name "
        "replaces it.",
    )


# ------------------------------------------------------------------ layout
def layout() -> html.Div:
    return html.Div(
        [
            html.Div(
                html.Div(
                    [
                        html.H1("M&A", className="erw-page-title"),
                        html.P(
                            "Sale-of-company analysis: what a company is worth to a buyer, analysis by "
                            "analysis, "
                            "and what buying it does to the acquirer's earnings.",
                            className="erw-page-sub",
                        ),
                    ]
                ),
                className="erw-page-head",
            ),
            dcc.Store(id=f"{P}-research"),
            dcc.Download(id=f"{P}-download"),
            _saved_bar(),
            _section(
                "1. Industry reference",
                "bi-journal-text",
                [
                    dbc.Row(
                        [
                            dbc.Col(
                                [
                                    html.Label("Industry", className="erw-label"),
                                    dbc.Select(
                                        id=f"{P}-industry",
                                        options=industry_options(),
                                        size="sm",
                                        placeholder="Choose an industry",
                                    ),
                                ],
                                md=4,
                            ),
                            dbc.Col(
                                [
                                    html.Label("SIC code(s), four digits", className="erw-label"),
                                    dbc.Input(
                                        id=f"{P}-sic",
                                        size="sm",
                                        placeholder="e.g. 7372",
                                        persistence=True,
                                        persistence_type="local",
                                    ),
                                ],
                                md=3,
                            ),
                            dbc.Col(
                                dbc.Button(
                                    [html.I(className="bi bi-search me-1"), "Find recent sales"],
                                    id=f"{P}-find",
                                    size="sm",
                                    color="primary",
                                ),
                                md="auto",
                                className="d-flex align-items-end",
                            ),
                            dbc.Col(
                                dbc.Button(
                                    "Fill the ranges below",
                                    id=f"{P}-fill",
                                    size="sm",
                                    color="secondary",
                                    outline=True,
                                ),
                                md="auto",
                                className="d-flex align-items-end",
                            ),
                        ],
                        className="mb-2",
                    ),
                    dcc.Loading(html.Div(id=f"{P}-research-view"), type="dot"),
                    html.Div(id=f"{P}-fill-msg", className="erw-hint"),
                ],
                "How financial advisers valued companies of this industry when they were sold, from the "
                "fairness opinions in SEC merger filings (DEFM14A, SC 14D9, S-4; last 5 years). About 10 to "
                "30 seconds.",
            ),
            _section(
                "2. The target",
                "bi-bullseye",
                [
                    _loader("t", "Target's ticker"),
                    _fields(TARGET),
                    html.Div(html.Strong("Multiple and premium ranges"), className="mt-2"),
                    html.Small(
                        "From the industry reference above or your own selection of companies and "
                        "transactions.",
                        className="erw-hint d-block mb-1",
                    ),
                    _pairs(RANGES),
                    html.Div(html.Strong("Discounted cash flow"), className="mt-2"),
                    _fields(DCF, md=6),
                    _pairs(DCF_RANGES),
                    html.Div(html.Strong("Synergies (what a strategic buyer adds)"), className="mt-2"),
                    _fields(SYNERGIES, md=4),
                    html.Div(
                        html.Strong("Leveraged buyout (what a financial buyer can pay)"), className="mt-2"
                    ),
                    _fields(LBO, md=4),
                    _pairs(LBO_RANGES),
                ],
                "Per-share values use diluted shares and net debt. An analysis with missing inputs is left "
                "out "
                "and listed with the reason.",
            ),
            _section(
                "3. The deal and the acquirer",
                "bi-arrow-left-right",
                [_fields(DEAL), _loader("a", "Acquirer's ticker"), _fields(ACQUIRER)],
                "Leave the acquirer empty for a target-only valuation.",
            ),
            html.Div(
                [
                    dbc.Button(
                        [html.I(className="bi bi-calculator me-1"), "Calculate"],
                        id=f"{P}-calc",
                        color="primary",
                        className="me-2",
                    ),
                    dbc.Button(
                        [html.I(className="bi bi-download me-1"), "Download Excel model"],
                        id=f"{P}-xlsx",
                        color="secondary",
                        outline=True,
                    ),
                    html.Span(id=f"{P}-msg", className="ms-3 erw-hint"),
                ],
                className="mb-3",
            ),
            _section("Value per share by analysis", "bi-bar-chart-steps", [html.Div(id=f"{P}-valuation")]),
            _section("Merger model: accretion / dilution", "bi-graph-up-arrow", [html.Div(id=f"{P}-merger")]),
        ]
    )


def register_callbacks(app) -> None:  # type: ignore[no-untyped-def]
    @app.callback(Output(f"{P}-sic", "value"), Input(f"{P}-industry", "value"), prevent_initial_call=True)
    def _industry(sic):  # type: ignore[no-untyped-def]
        return sic or no_update

    @app.callback(
        Output(f"{P}-research", "data"),
        Output(f"{P}-research-view", "children"),
        Input(f"{P}-find", "n_clicks"),
        State(f"{P}-sic", "value"),
        prevent_initial_call=True,
    )
    def _find(n, sic):  # type: ignore[no-untyped-def]
        if not n:
            return no_update, no_update
        if not (sic or "").strip():
            return no_update, html.Div(
                "Enter a four-digit SIC code or choose an industry.", className="text-warning"
            )
        res = run_research(str(sic))
        return res, research_view(res)

    for side in ("t", "a"):

        @app.callback(
            *[Output(f"{P}-{k}", "value", allow_duplicate=True) for k in LOAD_KEYS[side]],
            Output(f"{P}-{side}-load-msg", "children"),
            Input(f"{P}-{side}-load", "n_clicks"),
            State(f"{P}-{side}-ticker", "value"),
            prevent_initial_call=True,
        )
        def _load(n, ticker, side=side):  # type: ignore[no-untyped-def]
            keys = LOAD_KEYS[side]
            if not n:
                return (*[no_update] * len(keys), no_update)
            values, msg = load_company(side, ticker)
            if not values:  # nothing could be loaded: the form stays as it is
                return (*[no_update] * len(keys), msg)
            # a field the sources did not give is emptied, so no figure of a company loaded before stays
            return (*[values.get(k) for k in keys], msg)

    @app.callback(
        Output(f"{P}-saved", "options"),
        Output(f"{P}-saved", "value"),
        Output(f"{P}-save-msg", "children"),
        Input(f"{P}-save", "n_clicks"),
        Input(f"{P}-delete", "submit_n_clicks"),
        State(f"{P}-name", "value"),
        State(f"{P}-saved", "value"),
        State(f"{P}-research", "data"),
        *[State(f"{P}-{k}", "value") for k in KEYS],
        prevent_initial_call=True,
    )
    def _save_or_delete(n_save, n_del, name, chosen, research, *vals):  # type: ignore[no-untyped-def]
        try:
            if ctx.triggered_id == f"{P}-delete":
                if not (n_del and chosen):
                    return no_update, no_update, "Choose a saved analysis to delete."
                gone = mna_store.delete(session_factory(), chosen)
                return saved_options(), None, "Deleted." if gone else "It was already deleted."
            if not n_save:
                return no_update, no_update, no_update
            aid, created = mna_store.save(
                session_factory(), name or "", dict(zip(KEYS, vals, strict=True)), research
            )
        except ValueError as exc:
            return no_update, no_update, html.Span(str(exc), className="text-warning")
        except Exception as exc:  # the database could not be written: say so, keep the form
            return (
                no_update,
                no_update,
                html.Span(f"Not saved: {type(exc).__name__}: {exc}", className="text-warning"),
            )
        return (
            saved_options(),
            aid,
            f"Saved as “{(name or '').strip()}”" + ("." if created else " (replaced)."),
        )

    @app.callback(
        *[Output(f"{P}-{k}", "value", allow_duplicate=True) for k in KEYS],
        Output(f"{P}-name", "value"),
        Output(f"{P}-research", "data", allow_duplicate=True),
        Output(f"{P}-research-view", "children", allow_duplicate=True),
        Output(f"{P}-save-msg", "children", allow_duplicate=True),
        Input(f"{P}-open", "n_clicks"),
        State(f"{P}-saved", "value"),
        prevent_initial_call=True,
    )
    def _open(n, chosen):  # type: ignore[no-untyped-def]
        keep = [no_update] * (len(KEYS) + 3)
        if not n:
            return (*keep, no_update)
        if not chosen:
            return (*keep, "Choose a saved analysis to open.")
        try:
            got = mna_store.load(session_factory(), chosen)
        except Exception as exc:  # could not be read: change nothing on the form
            return (*keep, html.Span(f"Not opened: {type(exc).__name__}: {exc}", className="text-warning"))
        if got is None:
            return (*keep, "That analysis no longer exists.")
        vals = [got["inputs"].get(k) for k in KEYS]
        return (
            *vals,
            got["name"],
            got["research"],
            research_view(got["research"]),
            f"Opened “{got['name']}”. Press Calculate.",
        )

    @app.callback(
        *[Output(f"{P}-{k}", "value", allow_duplicate=True) for k in FILL_KEYS],
        Output(f"{P}-fill-msg", "children"),
        Input(f"{P}-fill", "n_clicks"),
        State(f"{P}-research", "data"),
        prevent_initial_call=True,
    )
    def _fill(n, res):  # type: ignore[no-untyped-def]
        got = fills(res) if n else {}
        msg = (
            f"Filled {len(got) // 2} range(s) from the filings; the rest are yours to enter."
            if got
            else "No ranges to fill: find recent sales first."
        )
        return (*[got.get(k, no_update) for k in FILL_KEYS], msg)

    @app.callback(
        Output(f"{P}-valuation", "children"),
        Output(f"{P}-merger", "children"),
        Output(f"{P}-msg", "children"),
        Input(f"{P}-calc", "n_clicks"),
        *[State(f"{P}-{k}", "value") for k in KEYS],
        prevent_initial_call=True,
    )
    def _calc(n, *vals):  # type: ignore[no-untyped-def]
        if not n:
            return no_update, no_update, no_update
        res = calculate(dict(zip(KEYS, vals, strict=True)))
        shown = len(res["valuation"].get("rows") or [])
        return valuation_view(res), merger_view(res), f"{shown} analyses shown."

    @app.callback(
        Output(f"{P}-download", "data"),
        Input(f"{P}-xlsx", "n_clicks"),
        State(f"{P}-research", "data"),
        *[State(f"{P}-{k}", "value") for k in KEYS],
        prevent_initial_call=True,
    )
    def _xlsx(n, research, *vals):  # type: ignore[no-untyped-def]
        if not n:
            return no_update
        res = calculate(dict(zip(KEYS, vals, strict=True)))
        ref = ""
        if research and research.get("filings"):
            ref = (
                f"{research.get('source', '')}, SIC {research.get('sic', '')}, as of "
                f"{research.get('as_of', '')}: "
                + "; ".join(f"{f['company']} ({f['url']})" for f in research["filings"])
            )
        data = workbook(
            res["t"],
            res["a"],
            res["d"],
            res["valuation"],
            res["merger"] if res["merger"].get("years") else {},
            res["grid"],
            ref,
        )
        name = (res["t"].get("name") or "target").replace(" ", "_")
        return dcc.send_bytes(data, f"mna_model_{name}.xlsx")
