"""The bank's driver tree on the Stage 4 page (the bank forecast template, ``erw.engine.bank_model``).

For a bank the Stage 2 driver tree *is* the model: net interest income = interest income (yields x average
earning assets) - interest expense (deposit and funding costs x average balances); fees by the company's own
lines; noninterest expense through the efficiency ratio; provisions from charge-offs and the reserve build.
This panel shows that tree with the selected case's values, read-only (the sliders and the grid set the
drivers), in place of the segment revenue trees an industrial company gets. What the filing does not
report (loan categories, a deposit split) is listed with the reason, never filled in.
"""

from __future__ import annotations

from typing import Any

from dash import html

from erw.engine import bank_model as bm

# (label, statement block, key, format, depth); format: m = $M, p = percentage
Line = tuple[str, str, str, str, int]


def _lines(base: dict[str, Any]) -> list[Line]:
    mode = bm.spread_mode(base)
    out: list[Line] = [("Net interest income", "income_statement", "net_interest_income", "m", 0)]
    if mode:
        out.append(("Interest income", "income_statement", "interest_income", "m", 1))
        if bm.loan_split(base):
            out += [
                ("x Yield on loans (on average net loans)", "ratios", "loan_yield", "p", 2),
                ("x Yield on cash, securities and other earning assets", "ratios", "other_yield", "p", 2),
            ]
        else:
            out.append(("x Yield on earning assets", "ratios", "asset_yield", "p", 2))
        out.append(("Interest expense", "income_statement", "interest_expense", "m", 1))
        if mode == "deposits":
            if bm.has_mix(base):
                out.append(("Noninterest-bearing % deposits", "ratios", "nib_share", "p", 2))
            out += [
                ("x Cost of interest-bearing deposits", "ratios", "deposit_cost", "p", 2),
                ("x Cost of borrowings and other funding", "ratios", "funding_cost", "p", 2),
            ]
        else:
            out.append(("x Cost of funds (deposits and borrowings)", "ratios", "cost_of_funds", "p", 2))
        out.append(("= Net interest margin (output)", "ratios", "nim", "p", 1))
    else:
        out.append(("Net interest margin (input) x average earning assets", "ratios", "nim", "p", 1))
    out += [
        ("Earning assets", "balance_sheet", "earning_assets", "m", 1),
        ("Loans, net", "balance_sheet", "loans", "m", 2),
        ("Deposits", "balance_sheet", "deposits", "m", 1),
        ("Noninterest (fee) income", "income_statement", "fee_income", "m", 0),
        ("Noninterest expense", "income_statement", "noninterest_expense", "m", 0),
        ("Efficiency ratio (expense / revenue)", "ratios", "efficiency_ratio", "p", 1),
        ("Provision for credit losses", "income_statement", "provision", "m", 0),
    ]
    if bm.credit_mode(base) == "reserve":
        out += [
            ("Net charge-offs % average loans", "ratios", "nco_rate", "p", 1),
            ("Allowance % loans", "ratios", "reserve_ratio", "p", 1),
        ]
    else:
        out.append(("Provision % average loans", "ratios", "credit_cost", "p", 1))
    return out


def _cell(v: Any, fmt: str) -> str:
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return "-"
    return f"{v * 100:.2f}%" if fmt == "p" else f"{v:,.0f}"


def view(payload: dict[str, Any], case: str) -> html.Div | None:
    """The bank tree for ``case``; None when the forecast is not the bank template."""
    sched = payload.get("schedules") or {}
    base = sched.get("base") or {}
    st = (payload.get("statements") or {}).get(case) or {}
    if not bm.is_bank(base) or st.get("template") != bm.TEMPLATE:
        return None
    periods = list(st.get("periods") or [])
    fees = {f"   {f['label']}": f["values"] for f in st.get("fees") or []}
    head = html.Thead(
        html.Tr(
            [
                html.Th("Driver tree ($M, %)", className="erw-fin-label"),
                *[
                    html.Th(p, className="erw-num" + (" erw-fc-actual" if i == 0 else ""))
                    for i, p in enumerate(periods)
                ],
            ]
        )
    )
    body = []
    for label, block, key, fmt, depth in _lines(base):
        vals = (st.get(block) or {}).get(key)
        if not vals or all(v is None for v in vals):
            continue
        rows = [(label, vals, fmt, depth)]
        if key == "fee_income":
            rows += [(name, v, "m", 1) for name, v in fees.items()]
        for lab, vs, f, dp in rows:
            body.append(
                html.Tr(
                    [
                        html.Td(
                            lab, className="erw-fin-label", style={"paddingLeft": f"{0.4 + 1.1 * dp}rem"}
                        ),
                        *[
                            html.Td(_cell(v, f), className="erw-num" + (" erw-fc-actual" if i == 0 else ""))
                            for i, v in enumerate(vs)
                        ],
                    ],
                    className="erw-fin-subtotal" if dp == 0 else ("erw-fin-ratio" if f == "p" else None),
                )
            )
    notes = list((base.get("bank") or {}).get("notes") or [])
    return html.Div(
        [
            html.Div(
                "Bank: the Stage 2 driver tree is the forecast itself. Each yield and cost is the bank's "
                "own reported interest over the balance it is earned or paid on; set them with the sliders "
                "or the grid below. The segment revenue builds of other industries do not apply.",
                className="erw-hint mb-1",
            ),
            html.Div(
                html.Table([head, html.Tbody(body)], className="erw-fin-table erw-fc-table"),
                className="erw-fin-wrap",
            ),
            html.Ul([html.Li(n, className="erw-hint") for n in notes], className="mt-1 mb-0")
            if notes
            else None,
        ],
        className="erw-bank-tree",
    )
