"""The M&A tab's model as an Excel workbook: inputs, the value ranges by analysis, what the offer implies,
the merger model by year and the accretion grid. Values as calculated on the page (no live formulas yet)."""

from __future__ import annotations

import io
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.worksheet.worksheet import Worksheet

BOLD = Font(bold=True)
MONEY, PRICE, PCT, MULT = "#,##0.0", "$#,##0.00", "0.0%", '0.0"x"'


def _rows(
    ws: Worksheet, rows: list[list[Any]], formats: dict[int, str] | None = None, head: bool = True
) -> None:
    for r in rows:
        ws.append(r)
        if head and ws.max_row == 1:
            for c in ws[1]:
                c.font = BOLD
        for col, fmt in (formats or {}).items():
            cell = ws.cell(row=ws.max_row, column=col)
            if isinstance(cell.value, int | float):
                cell.number_format = fmt
    for col in ws.columns:
        width = max(len(str(c.value)) if c.value is not None else 0 for c in col)
        ws.column_dimensions[col[0].column_letter].width = min(max(width + 2, 10), 70)


def _flat(d: dict[str, Any], prefix: str = "") -> list[list[Any]]:
    out: list[list[Any]] = []
    for k, v in d.items():
        name = f"{prefix}{k}".replace("_", " ")
        if isinstance(v, dict):
            out += _flat(v, f"{name}: ")
        elif isinstance(v, list | tuple):
            out.append([name, ", ".join("" if x is None else f"{x:g}" for x in v)])
        elif v not in (None, ""):
            out.append([name, v])
    return out


def workbook(
    t: dict[str, Any],
    a: dict[str, Any],
    d: dict[str, Any],
    valuation: dict[str, Any],
    merger: dict[str, Any],
    grid: dict[str, Any],
    reference: str = "",
) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Inputs"
    _rows(
        ws,
        [["Input", "Value"], ["TARGET", ""], *_flat(t), ["ACQUIRER", ""], *_flat(a), ["DEAL", ""], *_flat(d)],
    )
    if reference:
        ws.append([])
        ws.append(["Industry reference", reference])

    ws = wb.create_sheet("Value ranges")
    _rows(
        ws,
        [["Analysis", "Low ($/share)", "High ($/share)", "Midpoint", "Basis"]]
        + [[r["label"], r["low"], r["high"], r["base"], r["basis"]] for r in valuation.get("rows") or []],
        {2: PRICE, 3: PRICE, 4: PRICE},
    )
    for s in valuation.get("skipped") or []:
        ws.append([f"Not shown: {s['label']}", "", "", "", s["why"]])

    offer = valuation.get("offer") or {}
    if offer:
        ws = wb.create_sheet("Offer")
        rows: list[list[Any]] = [
            ["At the offer price", "Value"],
            ["Offer price per share", offer["offer_price"]],
        ]
        _rows(ws, rows, {2: PRICE})
        for label, key, fmt in (
            ("Premium to the unaffected price", "premium", PCT),
            ("Premium to the 52-week high", "premium_to_52w_high", PCT),
            ("Equity value ($M)", "equity_value", MONEY),
            ("Enterprise value ($M)", "enterprise_value", MONEY),
        ):
            if offer.get(key) is not None:
                _rows(ws, [[label, offer[key]]], {2: fmt}, head=False)
        for m in offer.get("multiples") or []:
            _rows(ws, [[f"Implied {m['label']}", m["value"]]], {2: MULT}, head=False)

    if merger.get("years"):
        ws = wb.create_sheet("Merger model")
        ys = merger["years"]
        lines = [
            ("Acquirer net income", "acquirer_net_income", MONEY),
            ("Target net income", "target_net_income", MONEY),
            ("Synergies, after tax", "synergies_after_tax", MONEY),
            ("Interest on new debt, after tax", "interest_after_tax", MONEY),
            ("Income lost on cash used, after tax", "lost_cash_income_after_tax", MONEY),
            ("Amortisation of acquired intangibles, after tax", "amortisation_after_tax", MONEY),
            ("Pro forma net income", "pro_forma_net_income", MONEY),
            ("Acquirer standalone EPS", "standalone_eps", PRICE),
            ("Pro forma EPS", "pro_forma_eps", PRICE),
            ("Accretion / (dilution)", "accretion", PCT),
            ("Pro forma EPS before amortisation", "cash_eps", PRICE),
            ("Accretion before amortisation", "cash_accretion", PCT),
            ("Pre-tax synergies needed to break even", "breakeven_synergies", MONEY),
        ]
        _rows(ws, [["$M except per share", *[f"Year {y['year']}" for y in ys]]])
        for label, key, fmt in lines:
            _rows(ws, [[label, *[y.get(key) for y in ys]]], {i + 2: fmt for i in range(len(ys))}, head=False)
        ws.append([])
        for label, value, fmt in (
            ("Equity purchase price ($M)", merger["equity_value"], MONEY),
            ("Enterprise value ($M)", merger["enterprise_value"], MONEY),
            ("New acquirer shares issued (M)", merger["new_shares"], MONEY),
            ("Exchange ratio (acquirer shares per target share)", merger["exchange_ratio"], "0.0000"),
            ("Cash per target share", merger["cash_per_share"], PRICE),
            ("Target holders' ownership of the combined company", merger["target_ownership"], PCT),
            ("New debt ($M)", merger["sources"]["new_debt"], MONEY),
            ("Acquirer cash used ($M)", merger["sources"]["cash_on_hand"], MONEY),
            ("Fees ($M)", merger["uses"]["fees"], MONEY),
            ("Acquired intangibles ($M)", merger["intangibles"], MONEY),
            ("Goodwill ($M)", merger.get("goodwill"), MONEY),
            ("Pro forma net debt / EBITDA", merger.get("pro_forma_leverage"), MULT),
        ):
            if value is not None:
                _rows(ws, [[label, value]], {2: fmt}, head=False)

    if grid.get("rows"):
        ws = wb.create_sheet("Accretion grid")
        mix = grid["stock_mix"]
        _rows(
            ws, [[f"Year {grid['year']} accretion: premium \\ stock share", *[f"{s:.0%} stock" for s in mix]]]
        )
        for r in grid["rows"]:
            _rows(
                ws,
                [[f"{r['premium']:.0%} (${r['offer_price']:,.2f})", *r["accretion"]]],
                {i + 2: PCT for i in range(len(mix))},
                head=False,
            )
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
