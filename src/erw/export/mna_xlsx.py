"""The M&A tab's model as an Excel workbook with live formulas.

Every figure on the Valuation, DCF, LBO, Offer and Merger sheets is a formula on the Inputs sheet: change an
input in Excel and the value ranges, the offer's multiples and the accretion follow. The sheets hold the
same analyses the page shows (an analysis the page left out for missing inputs is listed as not shown), and
the same arithmetic as ``erw.engine.mna`` (a test evaluates the formulas against the engine).

Fixed at download: the number of forecast years, the synergy phase-in years and the buyout's holding period
(they set how many columns a schedule has), and the accretion grid, which is a table of values.
Formulas use only + - * / and MAX, MIN, SUM so they read plainly: discounting is a chain of factors.
"""

from __future__ import annotations

import io
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter as col
from openpyxl.worksheet.worksheet import Worksheet

from erw.engine import mna

BOLD = Font(bold=True)
INPUT = Font(color="0000FF")  # the modelling convention: blue = typed input, black = formula
MONEY, PRICE, PCT, MULT, NUM = "#,##0.0", "$#,##0.00", "0.0%", '0.0"x"', "0.0000"


class _Inputs:
    """The Inputs sheet: one row per input, and the cell reference of each for the other sheets."""

    def __init__(self, ws: Worksheet) -> None:
        self.ws = ws
        self.ref: dict[str, str] = {}
        self.series: dict[str, list[str]] = {}
        ws.append(["Input", "Value / low", "High"])
        for c in ws[1]:
            c.font = BOLD

    def head(self, title: str) -> None:
        self.ws.append([])
        self.ws.append([title])
        self.ws.cell(row=self.ws.max_row, column=1).font = BOLD

    def _cell(self, column: int, value: Any, fmt: str) -> str:
        c = self.ws.cell(row=self.ws.max_row, column=column, value=value)
        c.number_format, c.font = fmt, INPUT
        return f"Inputs!${col(column)}${self.ws.max_row}"

    def scalar(self, key: str, label: str, value: Any, fmt: str = MONEY) -> None:
        self.ws.append([label])
        self.ref[key] = self._cell(2, value, fmt)

    def pair(self, key: str, label: str, rng: Any, fmt: str = MULT) -> None:
        r = mna._range(rng)
        self.ws.append([label])
        self.ref[f"{key}_lo"] = self._cell(2, r[0] if r else None, fmt)
        self.ref[f"{key}_hi"] = self._cell(3, r[1] if r else None, fmt)

    def row(self, key: str, label: str, values: list[float], fmt: str = MONEY) -> None:
        self.ws.append([label])
        self.series[key] = [self._cell(i + 2, v, fmt) for i, v in enumerate(values)]


def _line(ws: Worksheet, label: str, cells: list[Any], fmt: str = MONEY, bold: bool = False) -> int:
    """Append a row; returns its number. ``cells`` start in column B."""
    ws.append([label, *cells])
    r = ws.max_row
    for i in range(len(cells)):
        ws.cell(row=r, column=i + 2).number_format = fmt
    if bold:
        ws.cell(row=r, column=1).font = BOLD
    return r


def _widths(wb: Workbook) -> None:
    for ws in wb.worksheets:
        for column in ws.columns:
            first = column[0]
            width = len(str(first.value)) if first.value is not None else 0
            if first.column == 1:
                width = max(len(str(c.value)) if c.value is not None else 0 for c in column)
            ws.column_dimensions[first.column_letter].width = min(max(width + 2, 14), 60)


def _nums(v: Any) -> list[float]:
    return [x for x in (mna._n(i) for i in (v or [])) if x is not None]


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
    ws0 = wb.active
    assert ws0 is not None
    ws0.title = "Inputs"
    inp = _Inputs(ws0)
    R, S = inp.ref, inp.series
    dcf, syn, lbo = t.get("dcf") or {}, t.get("synergies") or {}, t.get("lbo") or {}
    fcf, phase = _nums(dcf.get("fcf")), _nums(syn.get("phase")) or [1.0]
    a_ni, t_ni = mna._series(a.get("net_income")), mna._series(t.get("net_income"))

    inp.head(f"TARGET{': ' + str(t['name']) if t.get('name') else ''}")
    inp.scalar("price", "Unaffected share price", t.get("price"), PRICE)
    inp.scalar("shares", "Diluted shares (M)", t.get("shares"))
    inp.scalar("net_debt", "Net debt ($M; negative = net cash)", mna._n(t.get("net_debt")) or 0.0)
    inp.scalar("high_52w", "52-week high", t.get("high_52w"), PRICE)
    inp.scalar("low_52w", "52-week low", t.get("low_52w"), PRICE)
    for key, (label, metric, _is_ev) in mna.MULTIPLES.items():
        if metric not in R:
            what = label.split(" / ")[-1].replace("P/E on ", "")
            inp.scalar(
                metric, f"{what} ($M; EPS in $)", t.get(metric), PRICE if metric == "eps_ntm" else MONEY
            )
        del key
    inp.scalar("book_equity", "Book equity ($M)", t.get("book_equity"))
    inp.scalar("tax", "Tax rate (target; synergies and the buyout)", t.get("tax_rate"), PCT)
    inp.row("t_ni", "Target net income by year ($M)", t_ni)
    inp.head("MULTIPLE AND PREMIUM RANGES")
    for group, title in (("comps", "Selected companies"), ("precedents", "Precedent transactions")):
        for key, rng in (t.get(group) or {}).items():
            if key in mna.MULTIPLES:
                inp.pair(f"{group}.{key}", f"{title}: {mna.MULTIPLES[key][0]}", rng)
    inp.pair("prem", "Premiums paid over the unaffected price", t.get("premiums"), PCT)
    inp.head("DISCOUNTED CASH FLOW")
    inp.row("fcf", "Unlevered free cash flow by year ($M)", fcf)
    inp.pair("wacc", "Discount rate (WACC)", dcf.get("wacc"), PCT)
    inp.pair("growth", "Perpetuity growth", dcf.get("growth"), PCT)
    inp.pair("exit", "Terminal exit multiple", dcf.get("exit_multiple"))
    inp.scalar("exit_metric", "Final-year metric the exit multiple applies to ($M)", dcf.get("exit_metric"))
    inp.head("SYNERGIES")
    inp.scalar("syn", "Run-rate synergies, pre-tax ($M)", mna._n(syn.get("run_rate")) or 0.0)
    inp.row("phase", "Phase-in by year (share of the run rate)", phase, PCT)
    inp.scalar("syn_cost", "One-time cost to achieve ($M)", mna._n(syn.get("one_time_cost")) or 0.0)
    inp.head("LEVERAGED BUYOUT")
    inp.scalar("lbo_lev", "Debt at entry (x LTM EBITDA)", lbo.get("leverage"), MULT)
    inp.scalar("lbo_rate", "Interest rate", lbo.get("interest_rate"), PCT)
    inp.scalar("lbo_growth", "EBITDA growth", lbo.get("growth"), PCT)
    inp.scalar("lbo_conv", "Cash flow before interest (share of EBITDA)", lbo.get("cash_conversion"), PCT)
    inp.pair("lbo_exit", "Exit multiple (x EBITDA)", lbo.get("exit_multiple"))
    inp.pair("lbo_irr", "Buyer's required return", lbo.get("irr"), PCT)
    inp.head("DEAL")
    inp.scalar("offer", "Offer price per share", d.get("offer_price"), PRICE)
    inp.scalar(
        "pct_stock", "Paid in acquirer stock", min(max(mna._n(d.get("pct_stock")) or 0.0, 0.0), 1.0), PCT
    )
    share = mna._n(d.get("pct_cash_from_debt"))
    inp.scalar(
        "pct_debt",
        "Cash part funded by new debt (100% when not entered)",
        1.0 if share is None else share,
        PCT,
    )
    inp.scalar("debt_rate", "Interest rate on new debt", mna._n(d.get("debt_rate")) or 0.0, PCT)
    inp.scalar("cash_rate", "Yield given up on cash used", mna._n(d.get("cash_rate")) or 0.0, PCT)
    inp.scalar("fees", "Fees (share of equity value)", mna._n(d.get("fees_pct")) or 0.0, PCT)
    inp.scalar(
        "intang", "Excess price written up as intangibles", mna._n(d.get("intangibles_pct")) or 0.0, PCT
    )
    inp.scalar("life", "Intangibles' life (years)", mna._n(d.get("intangibles_life")) or 0.0)
    inp.head(f"ACQUIRER{': ' + str(a['name']) if a.get('name') else ''}")
    inp.scalar("a_price", "Share price", a.get("price"), PRICE)
    inp.scalar("a_shares", "Diluted shares (M)", a.get("shares"))
    inp.scalar("a_tax", "Tax rate", a.get("tax_rate"), PCT)
    inp.row("a_ni", "Acquirer net income by year ($M)", a_ni)
    inp.scalar("a_ebitda", "EBITDA ($M)", a.get("ebitda"))
    inp.scalar("a_net_debt", "Net debt ($M)", a.get("net_debt"))
    if reference:
        ws0.append([])
        ws0.append(["Industry reference", reference])

    keys = {r["key"] for r in valuation.get("rows") or []}
    ps = lambda ev: f"({ev}-{R['net_debt']})/{R['shares']}"  # noqa: E731 - equity value per share

    # ---------------------------------------------------------------- DCF (and synergies)
    cell: dict[str, tuple[str, str]] = {}  # analysis key -> (low formula, high formula), before MIN/MAX
    if "dcf" in keys:
        ws = wb.create_sheet("DCF")
        n = len(fcf)
        _line(ws, "Year", list(range(1, n + 1)), "0", bold=True)
        r_fcf = _line(ws, "Unlevered free cash flow", [f"={c}" for c in S["fcf"]])
        ev = {}
        use_exit = (
            mna._range(dcf.get("exit_multiple")) is not None and mna._n(dcf.get("exit_metric")) is not None
        )
        for case, w, g, ex in (
            ("low", "wacc_hi", "growth_lo", "exit_lo"),
            ("high", "wacc_lo", "growth_hi", "exit_hi"),
        ):
            df = [f"=1/(1+{R[w]})"] + [f"={col(i + 1)}{ws.max_row + 1}/(1+{R[w]})" for i in range(1, n)]
            r_df = _line(ws, f"Discount factor, {case} case", df, NUM)
            r_pv = _line(
                ws,
                f"Present value, {case} case",
                [f"={col(i + 2)}{r_fcf}*{col(i + 2)}{r_df}" for i in range(n)],
            )
            last = col(n + 1)
            tv = (
                f"={R[ex]}*{R['exit_metric']}*{last}{r_df}"
                if use_exit
                else f"={last}{r_fcf}*(1+{R[g]})/({R[w]}-{R[g]})*{last}{r_df}"
            )
            r_tv = _line(ws, f"Terminal value, discounted, {case} case", [tv])
            pvs = ",".join(f"{col(i + 2)}{r_pv}" for i in range(n))
            r_ev = _line(ws, f"Enterprise value, {case} case", [f"=SUM({pvs})+B{r_tv}"], bold=True)
            ev[case] = f"DCF!$B${r_ev}"
            ev[f"{case}_df"] = (r_df, w)  # type: ignore[assignment]
        cell["dcf"] = (ps(ev["low"]), ps(ev["high"]))
        if "dcf_synergies" in keys:
            ws.append([])
            m = len(phase)
            _line(ws, "Synergies: year", list(range(1, m + 1)), "0", bold=True)
            r_syn = _line(ws, "Synergies, after tax", [f"={R['syn']}*(1-{R['tax']})*{c}" for c in S["phase"]])
            val = {}
            for case, w in (("low", "wacc_hi"), ("high", "wacc_lo")):
                df = [f"=1/(1+{R[w]})"] + [f"={col(i + 1)}{ws.max_row + 1}/(1+{R[w]})" for i in range(1, m)]
                r_df = _line(ws, f"Discount factor, {case} case", df, NUM)
                r_pv = _line(
                    ws,
                    f"Present value, {case} case",
                    [f"={col(i + 2)}{r_syn}*{col(i + 2)}{r_df}" for i in range(m)],
                )
                pvs = ",".join(f"{col(i + 2)}{r_pv}" for i in range(m))
                last = col(m + 1)
                r_v = _line(
                    ws,
                    f"Value of synergies, {case} case (run rate held after the phase-in, less the one-time "
                    "cost)",
                    [
                        f"=SUM({pvs})+{R['syn']}*(1-{R['tax']})/{R[w]}*{last}{r_df}"
                        f"-{R['syn_cost']}*(1-{R['tax']})*B{r_df}"
                    ],
                    bold=True,
                )
                val[case] = f"DCF!$B${r_v}"
            cell["dcf_synergies"] = (ps(f"({ev['low']}+{val['low']})"), ps(f"({ev['high']}+{val['high']})"))

    # ---------------------------------------------------------------- LBO
    if "lbo" in keys:
        ws = wb.create_sheet("LBO")
        n = int(mna._n(lbo.get("years")) or 0)
        _line(ws, "Year", list(range(0, n + 1)), "0", bold=True)
        r_e = _line(
            ws,
            "EBITDA",
            [f"={R['ebitda_ltm']}"] + [f"={col(i + 1)}2*(1+{R['lbo_growth']})" for i in range(1, n + 1)],
        )
        r_d = _line(
            ws,
            "Debt at year end",
            [f"={R['lbo_lev']}*B{r_e}"]
            + [
                f"=MAX({col(i + 1)}3-({R['lbo_conv']}*{col(i + 2)}{r_e}"
                f"-{col(i + 1)}3*{R['lbo_rate']}*(1-{R['tax']})),0)"
                for i in range(1, n + 1)
            ],
        )
        last = col(n + 2)
        out = {}
        for case, ex, irr in (("low", "lbo_exit_lo", "lbo_irr_hi"), ("high", "lbo_exit_hi", "lbo_irr_lo")):
            f = ["=1"] + [f"={col(i + 1)}{ws.max_row + 1}/(1+{R[irr]})" for i in range(1, n + 1)]
            r_f = _line(ws, f"Discount factor at the buyer's return, {case} case", f, NUM)
            r_x = _line(ws, f"Equity at exit, {case} case", [f"={R[ex]}*{last}{r_e}-{last}{r_d}"])
            r_q = _line(ws, f"Equity the buyer can put in, {case} case", [f"=MAX(B{r_x},0)*{last}{r_f}"])
            r_v = _line(
                ws, f"Enterprise value the buyer can pay, {case} case", [f"=B{r_d}+B{r_q}"], bold=True
            )
            out[case] = f"LBO!$B${r_v}"
        cell["lbo"] = (ps(out["low"]), ps(out["high"]))

    # ---------------------------------------------------------------- value ranges
    ws = wb.create_sheet("Valuation", 1)
    ws.append(["Analysis", "Low ($/share)", "High ($/share)", "Midpoint", "Basis"])
    for c in ws[1]:
        c.font = BOLD
    for r in valuation.get("rows") or []:
        k = r["key"]
        if k == "range_52w":
            lo, hi = R["low_52w"], R["high_52w"]
        elif k == "premiums":
            lo, hi = f"{R['price']}*(1+{R['prem_lo']})", f"{R['price']}*(1+{R['prem_hi']})"
        elif k in cell:
            lo, hi = cell[k]
        else:
            group, key = k.split("_", 1)
            _label, metric, is_ev = mna.MULTIPLES[key]
            one = (lambda m: ps(f"{m}*{R[metric]}")) if is_ev else (lambda m: f"{m}*{R[metric]}")  # noqa: B023
            lo, hi = one(R[f"{group}.{key}_lo"]), one(R[f"{group}.{key}_hi"])
        row = ws.max_row + 1
        ws.append([r["label"], f"=MIN({lo},{hi})", f"=MAX({lo},{hi})", f"=(B{row}+C{row})/2", r["basis"]])
        for i in (2, 3, 4):
            ws.cell(row=row, column=i).number_format = PRICE
    for s in valuation.get("skipped") or []:
        ws.append([f"Not shown: {s['label']}", None, None, None, s["why"]])
    ws.append([])
    ws.append(["The basis text describes the inputs at download; the figures follow the Inputs sheet."])

    # ---------------------------------------------------------------- offer
    if valuation.get("offer"):
        ws = wb.create_sheet("Offer")
        _line(ws, "At the offer price", ["Value"], bold=True)
        _line(ws, "Offer price per share", [f"={R['offer']}"], PRICE)
        if mna._n(t.get("price")):
            _line(ws, "Premium to the unaffected price", [f"={R['offer']}/{R['price']}-1"], PCT)
        if mna._n(t.get("high_52w")):
            _line(ws, "Premium to the 52-week high", [f"={R['offer']}/{R['high_52w']}-1"], PCT)
        r_eq = _line(ws, "Equity value ($M)", [f"={R['offer']}*{R['shares']}"])
        r_ev = _line(ws, "Enterprise value ($M)", [f"=B{r_eq}+{R['net_debt']}"])
        for m_ in valuation["offer"].get("multiples") or []:
            _label, metric, is_ev = mna.MULTIPLES[m_["key"]]
            _line(
                ws,
                f"Implied {m_['label']}",
                [f"=B{r_ev}/{R[metric]}" if is_ev else f"={R['offer']}/{R[metric]}"],
                MULT,
            )

    # ---------------------------------------------------------------- merger model
    if merger.get("years"):
        ws = wb.create_sheet("Merger")
        n = len(merger["years"])
        has_book = mna._n(t.get("book_equity")) is not None
        _line(ws, "Sources, uses and purchase accounting ($M)", ["Value"], bold=True)
        r_eq = _line(ws, "Equity purchase price", [f"={R['offer']}*{R['shares']}"])
        r_fee = _line(ws, "Fees", [f"=B{r_eq}*{R['fees']}"])
        r_stk = _line(ws, "Paid in new acquirer shares", [f"=B{r_eq}*{R['pct_stock']}"])
        r_new = _line(ws, "New acquirer shares issued (M)", [f"=B{r_stk}/{R['a_price']}"])
        r_cash = _line(ws, "Cash needed", [f"=B{r_eq}-B{r_stk}+B{r_fee}"])
        r_debt = _line(ws, "New debt", [f"=B{r_cash}*{R['pct_debt']}"])
        r_used = _line(ws, "Acquirer cash used", [f"=B{r_cash}-B{r_debt}"])
        _line(
            ws,
            "Exchange ratio (acquirer shares per target share)",
            [f"={R['offer']}*{R['pct_stock']}/{R['a_price']}"],
            NUM,
        )
        _line(ws, "Cash per target share", [f"={R['offer']}*(1-{R['pct_stock']})"], PRICE)
        r_pf = _line(ws, "Pro forma shares (M)", [f"={R['a_shares']}+B{r_new}"])
        _line(ws, "Target holders' ownership of the combined company", [f"=B{r_new}/B{r_pf}"], PCT)
        if has_book:
            r_int = _line(ws, "Acquired intangibles", [f"=MAX(B{r_eq}-{R['book_equity']},0)*{R['intang']}"])
            r_dtl = _line(ws, "Deferred tax liability on them", [f"=B{r_int}*{R['a_tax']}"])
            _line(ws, "Goodwill", [f"=B{r_eq}-{R['book_equity']}-B{r_int}+B{r_dtl}"])
            life = mna._n(d.get("intangibles_life")) or 0.0
            r_am = _line(ws, "Amortisation a year", [f"=B{r_int}/{R['life']}" if life > 0 else 0.0])
        else:
            r_am = _line(ws, "Amortisation a year (target book equity not entered: none)", [0.0])
        ws.append([])
        _line(ws, "$M except per share", [f"Year {i + 1}" for i in range(n)], bold=True)
        cols = [col(i + 2) for i in range(n)]
        tax = f"(1-{R['a_tax']})"
        ph = [S["phase"][min(i, len(S["phase"]) - 1)] for i in range(n)]
        r_a = _line(ws, "Acquirer net income", [f"={S['a_ni'][i]}" for i in range(n)])
        r_t = _line(ws, "Target net income", [f"={S['t_ni'][i]}" for i in range(n)])
        r_s = _line(ws, "Synergies, after tax", [f"={R['syn']}*{ph[i]}*{tax}" for i in range(n)])
        r_i = _line(ws, "Interest on new debt, after tax", [f"=-$B${r_debt}*{R['debt_rate']}*{tax}"] * n)
        r_l = _line(ws, "Income lost on cash used, after tax", [f"=-$B${r_used}*{R['cash_rate']}*{tax}"] * n)
        r_m = _line(ws, "Amortisation of acquired intangibles, after tax", [f"=-$B${r_am}*{tax}"] * n)
        r_ni = _line(
            ws,
            "Pro forma net income",
            [f"=SUM({c}{r_a},{c}{r_t},{c}{r_s},{c}{r_i},{c}{r_l},{c}{r_m})" for c in cols],
            bold=True,
        )
        r_al = _line(ws, "Acquirer standalone EPS", [f"={c}{r_a}/{R['a_shares']}" for c in cols], PRICE)
        r_ep = _line(ws, "Pro forma EPS", [f"={c}{r_ni}/$B${r_pf}" for c in cols], PRICE, bold=True)
        _line(ws, "Accretion / (dilution)", [f"={c}{r_ep}/{c}{r_al}-1" for c in cols], PCT, bold=True)
        r_ce = _line(
            ws, "Pro forma EPS before amortisation", [f"=({c}{r_ni}-{c}{r_m})/$B${r_pf}" for c in cols], PRICE
        )
        _line(ws, "Accretion before amortisation", [f"={c}{r_ce}/{c}{r_al}-1" for c in cols], PCT)
        _line(
            ws,
            "Pre-tax synergies needed to break even",
            [f"=MAX({R['syn']}*{ph[i]}+({c}{r_al}-{c}{r_ep})*$B${r_pf}/{tax},0)" for i, c in enumerate(cols)],
        )

    if grid.get("rows"):
        ws = wb.create_sheet("Grid")
        mix = grid["stock_mix"]
        _line(
            ws,
            f"Year {grid['year']} accretion (values at download): premium \\ stock share",
            [f"{s:.0%} stock" for s in mix],
            bold=True,
        )
        for r in grid["rows"]:
            _line(ws, f"{r['premium']:.0%} (${r['offer_price']:,.2f})", list(r["accretion"]), PCT)
    _widths(wb)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
