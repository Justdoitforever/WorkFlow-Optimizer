"""The linked three-statement model as live Excel formulas: Inputs, IS, BS, CF and Schedules sheets.

Every forecast cell is a formula that reads the Inputs sheet (blue cells: the case's drivers and the model
settings) and earlier lines, in the same order as ``erw.engine.model3``, so the workbook recalculates
when an input changes and agrees with the app. Base-year columns hold the reported Stage 3 figures
(blue: hard-coded). No circular references: interest is on opening balances and the revolver is solved
from the cash available before it. With ``interest_basis = "average"`` the app iterates; the workbook
then holds the converged interest per year as inputs (noted on the sheet).

Layout on every sheet: column A the line label, B the base year, C onwards the forecast years.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from erw.engine import model3
from erw.engine.forecast import _drivers_by_case, settings_of
from erw.export import retail_sheets, saas_sheets

NAVY = "0E1A2B"
INPUT = Font(color="1D4ED8")
INPUT_FILL = PatternFill("solid", fgColor="EDF2F8")
BOLD = Font(bold=True)
TOP = Border(top=Side(style="thin", color="10161D"))
MILLIONS = "#,##0;(#,##0);-"
PCT = "0.0%"
DAYS = "0.0"
PER_SHARE = "#,##0.00;(#,##0.00)"
SHEETS = ("Inputs", "IS", "BS", "CF", "Schedules")
KEY_COL = 26  # column Z: each row's line key (hidden), so tools and tests can find lines by name

Cell = Callable[[str, str], str]  # (column, previous column) -> formula


class Book:
    """Row registry: line key -> (sheet, row), so formulas can reference any line by name."""

    def __init__(self, wb: Workbook, periods: list[str], base_label: str) -> None:
        self.wb = wb
        self.periods = periods
        self.base_label = base_label
        self.rows: dict[str, tuple[str, int]] = {}
        self.next_row: dict[str, int] = {}
        self.cols = [get_column_letter(3 + i) for i in range(len(periods))]
        self.pending: list[tuple[str, int, Cell, str, bool]] = []

    def ws(self, sheet: str) -> Worksheet:
        return self.wb[sheet]

    def ref(self, key: str, col: str, from_sheet: str) -> str:
        sheet, row = self.rows[key]
        return f"{col}{row}" if sheet == from_sheet else f"{sheet}!{col}{row}"

    def header(self, sheet: str, title: str) -> None:
        ws = self.ws(sheet)
        ws["A1"] = title
        ws["A1"].font = Font(bold=True, size=14, color=NAVY)
        ws["A2"] = "$ millions; shares in millions; blue = input or reported figure, black = formula"
        ws["A2"].font = Font(italic=True, color="64748B")
        ws.cell(row=3, column=1, value="Line").font = BOLD
        ws.cell(row=3, column=2, value=self.base_label).font = BOLD
        for c, p in zip(self.cols, self.periods, strict=True):
            ws[f"{c}3"] = p
            ws[f"{c}3"].font = BOLD
        ws.column_dimensions["A"].width = 46
        for i in range(2, 3 + len(self.periods)):
            ws.column_dimensions[get_column_letter(i)].width = 14
        ws.freeze_panes = "B4"
        ws.column_dimensions[get_column_letter(KEY_COL)].hidden = True
        self.next_row[sheet] = 4

    def section(self, sheet: str, label: str) -> None:
        r = self.next_row[sheet] + (1 if self.next_row[sheet] > 4 else 0)
        c = self.ws(sheet).cell(row=r, column=1, value=label)
        c.font = Font(bold=True, color=NAVY)
        self.next_row[sheet] = r + 1

    def line(
        self,
        sheet: str,
        key: str,
        label: str,
        base: Any,
        formula: Cell | None,
        fmt: str = MILLIONS,
        total: bool = False,
        values: list[Any] | None = None,
    ) -> int:
        """One row: base-year value in B, then a formula (or input values) per forecast year."""
        ws = self.ws(sheet)
        r = self.next_row[sheet]
        self.rows[key] = (sheet, r)
        ws.cell(row=r, column=1, value=label).font = BOLD if total else Font()
        b = ws.cell(row=r, column=2, value=base if isinstance(base, (int, float)) else None)
        b.number_format = fmt
        if isinstance(base, (int, float)):
            b.font = INPUT
        ws.cell(row=r, column=KEY_COL, value=key)
        for i, col in enumerate(self.cols):
            if values is not None:
                c = ws[f"{col}{r}"]
                c.value = values[i]
                c.font, c.fill = INPUT, INPUT_FILL
                c.number_format = fmt
        if values is None and formula is not None:
            self.pending.append((sheet, r, formula, fmt, total))
        self.next_row[sheet] = r + 1
        return r

    def finish(self) -> None:
        """Write every formula, once all rows are registered (formulas may reference later rows)."""
        for sheet, r, formula, fmt, total in self.pending:
            ws = self.ws(sheet)
            prev = "B"
            for col in self.cols:
                c = ws[f"{col}{r}"]
                c.value = formula(col, prev)
                c.number_format = fmt
                if total:
                    c.font, c.border = BOLD, TOP
                prev = col

    def constant(self, key: str, label: str, value: float | None, fmt: str = MILLIONS) -> None:
        """A single input cell in column B of the Inputs sheet (a setting)."""
        ws = self.ws("Inputs")
        r = self.next_row["Inputs"]
        self.rows[key] = ("Inputs", r)
        ws.cell(row=r, column=1, value=label)
        ws.cell(row=r, column=KEY_COL, value=key)
        c = ws.cell(row=r, column=2, value=value)
        c.font, c.fill, c.number_format = INPUT, INPUT_FILL, fmt
        self.next_row["Inputs"] = r + 1

    def const_ref(self, key: str, from_sheet: str) -> str:
        sheet, row = self.rows[key]
        return f"{sheet}!$B${row}" if sheet != from_sheet else f"$B${row}"


def _fmt(kind: str) -> str:
    return {"days": DAYS, "money": MILLIONS, "price": PER_SHARE, "count": "#,##0", "ratio": "0.00"}.get(
        kind, PCT
    )


def _seg_formula(
    ref: Callable[[str, str], str], inp: Callable[[str, str, str], str], key: str, driver: str, sheet: str
) -> Cell:
    return lambda c, p: f"={ref(key, p)}*(1+{inp(driver, c, sheet)})"


def add_linked_model(wb: Workbook, forecast: dict[str, Any], case: str = "base") -> bool:
    """Add the Inputs / IS / BS / CF / Schedules sheets for one case. False if the forecast has no
    linked model for that case."""
    sched = forecast.get("schedules") or {}
    base = sched.get("base") or {}
    st = (forecast.get("statements") or {}).get(case) or {}
    drivers = _drivers_by_case(forecast.get("assumptions") or []).get(case) or {}
    if not base or not st or st.get("model") != "linked-v1":
        return False
    settings = settings_of(forecast)
    periods = list(base["periods"])
    for name in SHEETS:
        wb.create_sheet(name)
    bk = Book(wb, periods, str(base.get("label") or "Base"))
    titles = {
        "Inputs": f"Inputs: {case} case drivers (edit the blue cells)",
        "IS": "Income statement",
        "BS": "Balance sheet",
        "CF": "Cash flow statement",
        "Schedules": "Schedules: PP&E, intangibles, debt, equity and shares",
    }
    for name in SHEETS:
        bk.header(name, titles[name])
    open_bs = model3.opening(base)
    b0 = model3.base_column(base)
    inc0, bs0, cf0 = st["income_statement"], st["balance_sheet"], st["cash_flow"]
    rev0 = float(base.get("revenue") or 0.0)

    saas = saas_sheets.is_saas(base)
    saas_rev = saas_sheets.revenue_built(base)
    saas_gp = saas_sheets.gross_profit_built(base, drivers)
    saas_opex = saas and ("sm_pct" in drivers or "ga_pct" in drivers)
    retail = retail_sheets.is_retail(base)
    deferred = model3.deferred_line(base)

    # ---------------------------------------------------------------- Inputs
    bk.section("Inputs", "Drivers (one value per forecast year)")
    order = [d for d in model3.SAAS_DRIVER_SPECS if d in drivers] if saas else []
    if retail:
        own = (model3.COMP_PREFIX, model3.NONCOMP_PREFIX)
        order = [d for d in drivers if d.startswith(own) or d in model3.RETAIL_DRIVER_SPECS]
    order += [
        d
        for d in model3.DRIVER_SPECS
        if d in drivers and d not in order and not (retail and d == "revenue_growth")
    ]
    segs = model3.base_segments(base)
    seg_active = model3.segments_active(base, drivers)
    seg_keys = [f"{model3.SEG_PREFIX}{s['line_id']}" for s in segs] if seg_active else []
    for d in seg_keys + order:
        sp = model3.spec(d, base)
        vals = [drivers.get(d, {}).get(p, 0.0) for p in periods]
        bk.line("Inputs", f"in:{d}", sp.label, None, None, _fmt(sp.kind), values=vals)
    bk.section("Inputs", "Settings")
    min_cash = settings.get("min_cash")
    bk.constant("min_cash", "Minimum cash ($M; blank = no revolver)", min_cash)
    bk.constant("revolver_rate", "Revolver interest rate", float(settings.get("revolver_rate") or 0.0), PCT)
    bk.constant("days", "Days in year", model3.DAYS, "0")
    held = {k: (open_bs[k] / rev0 if rev0 else 0.0) for k in model3.WC_KEYS}
    if deferred:
        held["deferred_revenue"] = open_bs["deferred_revenue"] / rev0 if rev0 else 0.0
    for k in (*model3.WC_KEYS, *(["deferred_revenue"] if deferred else [])):
        bk.constant(
            f"held:{k}",
            f"{k.replace('_', ' ').capitalize()} % revenue (base year, used when no driver)",
            held[k],
            PCT,
        )
    average = settings.get("interest_basis") == "average"
    if average:
        bk.section("Inputs", "Converged interest (average balances, solved by iteration in the app)")
        bk.line(
            "Inputs", "in:interest_income", "Interest income", None, None, values=inc0["interest_income"][1:]
        )
        bk.line(
            "Inputs",
            "in:interest_expense",
            "Interest expense",
            None,
            None,
            values=inc0["interest_expense"][1:],
        )

    def I(key: str, col: str, sheet: str) -> str:  # noqa: E743 - an input cell
        return bk.ref(f"in:{key}", col, sheet) if f"in:{key}" in bk.rows else "0"

    def has(key: str) -> bool:
        return key in drivers

    # ---------------------------------------------------------------- Income statement
    S = "IS"
    R = lambda k, c: bk.ref(k, c, S)  # noqa: E731

    def lev(c: str) -> str:  # a retailer's fixed costs weigh more when comparable sales are weak
        return f"*{R('rt_lev', c)}" if retail else ""

    if seg_active:
        bk.section(S, "Revenue by segment")
        seg_rows = []
        for s in segs:
            key = f"seg_line:{s['line_id']}"
            d = f"{model3.SEG_PREFIX}{s['line_id']}"
            bk.line(
                S,
                key,
                f"  {s.get('label') or s['line_id']}",
                float(s["value"]),
                _seg_formula(R, I, key, d, S),
            )
            seg_rows.append(key)
        other0 = rev0 - sum(float(s["value"]) for s in segs)

        def seg_sum(col: str) -> str:
            return "+".join(R(k, col) for k in seg_rows)

        bk.line(
            S,
            "seg_other",
            "  Other / reconciling",
            other0,
            lambda c, p: f"={R('seg_other', p)}*(({seg_sum(c)})/({seg_sum(p)}))",
        )
        bk.line(S, "revenue", "Revenue", rev0, lambda c, p: f"={seg_sum(c)}+{R('seg_other', c)}", total=True)
    elif retail:
        bk.line(
            S,
            "revenue",
            "Revenue (the Retail sheet's sales build)",
            rev0,
            lambda c, p: f"={R('rt_revenue', c)}",
            total=True,
        )
    elif saas_rev:
        bk.line(
            S,
            "revenue",
            "Revenue (the SaaS sheet's revenue build)",
            rev0,
            lambda c, p: f"={R('saas_revenue', c)}",
            total=True,
        )
    else:
        bk.line(
            S,
            "revenue",
            "Revenue",
            rev0,
            lambda c, p: f"={R('revenue', p)}*(1+{I('revenue_growth', c, S)})",
            total=True,
        )
    gross = has("gross_margin") or saas_gp
    detail = gross and (has("rd_pct") or has("sga_pct") or saas_opex)
    if gross:
        bk.line(
            S,
            "cogs",
            "Cost of revenue",
            b0.get("cogs"),
            lambda c, p: f"={R('revenue', c)}-{R('gross_profit', c)}",
        )
        bk.line(
            S,
            "gross_profit",
            "Gross profit (subscription + services, SaaS sheet)" if saas_gp else "Gross profit",
            b0.get("gross_profit"),
            (lambda c, p: f"={R('saas_gross_profit', c)}")
            if saas_gp
            else (lambda c, p: f"={R('revenue', c)}*{R('rt_gm', c)}")
            if retail
            else (lambda c, p: f"={R('revenue', c)}*{I('gross_margin', c, S)}"),
            total=True,
        )
        if detail:
            bk.line(
                S,
                "rd",
                "Research and development",
                b0.get("rd"),
                lambda c, p: f"={R('revenue', c)}*{I('rd_pct', c, S)}",
            )
            if saas_opex:
                bk.line(
                    S,
                    "sales_marketing",
                    "Sales and marketing",
                    inc0["sales_marketing"][0] if inc0.get("sales_marketing") else None,
                    lambda c, p: f"={R('revenue', c)}*{I('sm_pct', c, S)}",
                )
                bk.line(
                    S,
                    "general_admin",
                    "General and administrative",
                    inc0["general_admin"][0] if inc0.get("general_admin") else None,
                    lambda c, p: f"={R('revenue', c)}*{I('ga_pct', c, S)}",
                )
                bk.line(
                    S,
                    "sga",
                    "Selling, general and administrative (S&M + G&A)",
                    b0.get("sga"),
                    lambda c, p: f"={R('sales_marketing', c)}+{R('general_admin', c)}",
                )
            else:
                bk.line(
                    S,
                    "sga",
                    "Selling, general and administrative",
                    b0.get("sga"),
                    lambda c, p: f"={R('revenue', c)}*{I('sga_pct', c, S)}{lev(c)}",
                )
            bk.line(
                S,
                "other_opex",
                "Other operating expenses",
                b0.get("other_opex"),
                lambda c, p: f"={R('revenue', c)}*{I('other_opex_pct', c, S)}",
            )
            bk.line(
                S,
                "operating_expenses",
                "Total operating expenses",
                b0.get("operating_expenses"),
                lambda c, p: f"={R('rd', c)}+{R('sga', c)}+{R('other_opex', c)}",
            )
        else:
            bk.line(
                S,
                "operating_expenses",
                "Total operating expenses",
                b0.get("operating_expenses"),
                lambda c, p: f"={R('revenue', c)}*{I('opex_pct', c, S)}{lev(c)}",
            )
        bk.line(
            S,
            "operating_income",
            "Operating income (EBIT)",
            b0.get("operating_income"),
            lambda c, p: f"={R('gross_profit', c)}-{R('operating_expenses', c)}",
            total=True,
        )
    else:
        bk.line(
            S,
            "operating_income",
            "Operating income (EBIT)",
            b0.get("operating_income"),
            lambda c, p: f"={R('revenue', c)}*{I('ebit_margin', c, S)}",
            total=True,
        )
        bk.line(
            S,
            "cogs",
            "Operating costs (for working-capital days)",
            None,
            lambda c, p: f"={R('revenue', c)}-{R('operating_income', c)}",
        )
    if average:
        bk.line(S, "interest_income", "Interest income", None, lambda c, p: f"={I('interest_income', c, S)}")
        bk.line(
            S,
            "interest_expense",
            "Interest expense",
            b0.get("interest_expense"),
            lambda c, p: f"={I('interest_expense', c, S)}",
        )
    else:
        bk.line(
            S,
            "interest_income",
            "Interest income (opening cash and securities)",
            None,
            lambda c, p: f"=({R('cash', p)}+{R('securities', p)})*{I('cash_yield', c, S)}",
        )
        bk.line(
            S,
            "interest_expense",
            "Interest expense (opening debt and revolver)",
            b0.get("interest_expense"),
            lambda c, p: (
                f"={R('debt_bs', p)}*{I('debt_rate', c, S)}"
                f"+{R('revolver', p)}*{bk.const_ref('revolver_rate', S)}"
            ),
        )
    bk.line(
        S,
        "net_interest",
        "Net interest",
        None,
        lambda c, p: f"={R('interest_income', c)}-{R('interest_expense', c)}",
    )
    if has("other_income"):
        bk.line(
            S,
            "other_income",
            "Other income (expense) and minority interests, pre-tax",
            None,
            lambda c, p: f"={I('other_income', c, S)}",
        )
    other_inc = (lambda c: f"+{R('other_income', c)}") if has("other_income") else (lambda c: "")
    bk.line(
        S,
        "pretax_income",
        "Pre-tax income",
        b0.get("pretax_income"),
        lambda c, p: f"={R('operating_income', c)}+{R('net_interest', c)}{other_inc(c)}",
        total=True,
    )
    bk.line(
        S,
        "income_tax",
        "Income tax",
        b0.get("income_tax"),
        lambda c, p: f"=MAX({R('pretax_income', c)},0)*{I('tax_rate', c, S)}",
    )
    bk.line(
        S,
        "net_income",
        "Net income",
        b0.get("net_income"),
        lambda c, p: f"={R('pretax_income', c)}-{R('income_tax', c)}",
        total=True,
    )
    bk.section(S, "Memo")
    bk.line(
        S,
        "sbc",
        "Stock-based compensation (in costs above)",
        b0.get("sbc"),
        lambda c, p: f"={R('revenue', c)}*{I('sbc_pct', c, S)}",
    )
    bk.line(S, "da", "D&A (in costs above)", b0.get("da"), lambda c, p: f"={R('dep', c)}+{R('amort', c)}")
    bk.line(S, "ebitda", "EBITDA", b0.get("ebitda"), lambda c, p: f"={R('operating_income', c)}+{R('da', c)}")

    # ---------------------------------------------------------------- Schedules
    S2 = "Schedules"
    Q = lambda k, c: bk.ref(k, c, S2)  # noqa: E731
    bk.section(S2, "PP&E roll-forward")
    bk.line(S2, "ppe_open", "Opening net PP&E", None, lambda c, p: f"={Q('ppe', p)}")
    if saas and has("cap_software_pct"):
        bk.line(
            S2,
            "capex",
            "+ Capex (incl. capitalised software, SaaS sheet)",
            b0.get("capex"),
            lambda c, p: f"={Q('revenue', c)}*{I('capex_pct', c, S2)}+{Q('saas_cap_software', c)}",
        )
    else:
        bk.line(
            S2,
            "capex",
            "+ Capex",
            b0.get("capex"),
            lambda c, p: f"={Q('revenue', c)}*{I('capex_pct', c, S2)}",
        )
    if has("dep_rate"):
        bk.line(S2, "dep", "- Depreciation", None, lambda c, p: f"={Q('ppe_open', c)}*{I('dep_rate', c, S2)}")
    else:
        bk.line(
            S2,
            "dep",
            "- Depreciation (D&A % revenue)",
            None,
            lambda c, p: f"={Q('revenue', c)}*{I('da_pct', c, S2)}",
        )
    bk.line(
        S2,
        "ppe",
        "Closing net PP&E",
        open_bs["ppe"],
        lambda c, p: f"={Q('ppe_open', c)}+{Q('capex', c)}-{Q('dep', c)}",
        total=True,
    )
    bk.section(S2, "Intangibles")
    bk.line(S2, "intang_open", "Opening intangibles", None, lambda c, p: f"={Q('intangibles', p)}")
    bk.line(
        S2, "amort", "- Amortization", None, lambda c, p: f"={Q('intang_open', c)}*{I('amort_rate', c, S2)}"
    )
    bk.line(
        S2,
        "intangibles",
        "Closing intangibles",
        open_bs["intangibles"],
        lambda c, p: f"={Q('intang_open', c)}-{Q('amort', c)}",
        total=True,
    )
    bk.section(S2, "Debt")
    bk.line(S2, "debt_open", "Opening debt", None, lambda c, p: f"={Q('debt', p)}")
    bk.line(S2, "debt_issued", "+ Issued", None, lambda c, p: f"={I('debt_issuance', c, S2)}")
    bk.line(
        S2,
        "debt_repaid",
        "- Repaid (capped at the balance)",
        None,
        lambda c, p: f"=MIN({I('debt_repayment', c, S2)},{Q('debt_open', c)}+{Q('debt_issued', c)})",
    )
    bk.line(
        S2,
        "debt",
        "Closing debt",
        open_bs["debt"],
        lambda c, p: f"={Q('debt_open', c)}+{Q('debt_issued', c)}-{Q('debt_repaid', c)}",
        total=True,
    )
    bk.section(S2, "Payout")
    if has("dividend_pct") or has("buyback_pct"):
        bk.line(
            S2,
            "dividends",
            "Dividends",
            b0.get("dividends"),
            lambda c, p: f"=MAX({Q('net_income', c)},0)*{I('dividend_pct', c, S2)}",
        )
        if has("buyback_fcf_pct"):
            bk.line(
                S2,
                "buybacks",
                "Buybacks (% net income + % free cash flow)",
                b0.get("buybacks"),
                lambda c, p: (
                    f"=MAX({Q('net_income', c)},0)*{I('buyback_pct', c, S2)}"
                    f"+MAX({Q('cash_from_operations', c)}-{Q('capex', c)},0)*{I('buyback_fcf_pct', c, S2)}"
                ),
            )
        else:
            bk.line(
                S2,
                "buybacks",
                "Buybacks",
                b0.get("buybacks"),
                lambda c, p: f"=MAX({Q('net_income', c)},0)*{I('buyback_pct', c, S2)}",
            )
    else:
        bk.line(S2, "dividends", "Dividends", b0.get("dividends"), lambda c, p: "=0")
        bk.line(
            S2,
            "buybacks",
            "Buybacks + dividends (payout % net income)",
            b0.get("buybacks"),
            lambda c, p: f"=MAX({Q('net_income', c)},0)*{I('payout_pct', c, S2)}",
        )
    shares = (st.get("schedules") or {}).get("shares") or {}
    if shares:
        bk.section(S2, "Share count (millions)")
        bk.line(S2, "sh_open", "Opening shares", None, lambda c, p: f"={Q('sh_close', p)}")
        if model3.sbc_shares(base):
            bk.line(
                S2,
                "sh_issued",
                "+ Issued for stock compensation (SBC / share price) and dilution",
                None,
                lambda c, p: (
                    f"={Q('sh_open', c)}*{I('dilution_pct', c, S2)}"
                    f"+IF({I('buyback_price', c, S2)}>0,{Q('sbc', c)}/{I('buyback_price', c, S2)},0)"
                ),
            )
        else:
            bk.line(
                S2,
                "sh_issued",
                "+ Issued (dilution)",
                None,
                lambda c, p: f"={Q('sh_open', c)}*{I('dilution_pct', c, S2)}",
            )
        bk.line(
            S2,
            "sh_bought",
            "- Repurchased (buybacks / price)",
            None,
            lambda c, p: (
                f"=IF({I('buyback_price', c, S2)}>0,{Q('buybacks', c)}/{I('buyback_price', c, S2)},0)"
            ),
        )
        bk.line(
            S2,
            "sh_close",
            "Closing shares",
            shares["closing"][0],
            lambda c, p: f"={Q('sh_open', c)}+{Q('sh_issued', c)}-{Q('sh_bought', c)}",
            total=True,
        )

    # ---------------------------------------------------------------- Balance sheet
    S3 = "BS"
    B = lambda k, c: bk.ref(k, c, S3)  # noqa: E731
    flat = lambda key: lambda c, p: f"={B(key, p)}"  # noqa: E731
    days = bk.const_ref("days", S3)

    def wc(key: str, driver: str, on: str) -> Cell:
        if has(driver):
            return lambda c, p: f"={B(on, c)}*{I(driver, c, S3)}/{days}"
        held_ref = bk.const_ref(f"held:{key}", S3)
        return lambda c, p: f"={B('revenue', c)}*{held_ref}"

    legacy_nwc = has("nwc_pct") and not (has("other_ca_pct") or has("dso"))
    bk.line(S3, "cash", "Cash and equivalents", open_bs["cash"], lambda c, p: f"={B('ending_cash', c)}")
    bk.line(S3, "securities", "Marketable securities", open_bs["securities"], flat("securities"))
    bk.line(
        S3, "receivables", "Accounts receivable", open_bs["receivables"], wc("receivables", "dso", "revenue")
    )
    bk.line(S3, "inventory", "Inventory", open_bs["inventory"], wc("inventory", "dio", "cogs"))
    if legacy_nwc:
        bk.line(
            S3,
            "other_current_assets",
            "Net working capital (older model)",
            open_bs["other_current_assets"],
            lambda c, p: f"={B('revenue', c)}*{I('nwc_pct', c, S3)}",
        )
    elif has("other_ca_pct"):
        bk.line(
            S3,
            "other_current_assets",
            "Other current assets",
            open_bs["other_current_assets"],
            lambda c, p: f"={B('revenue', c)}*{I('other_ca_pct', c, S3)}",
        )
    else:
        bk.line(
            S3,
            "other_current_assets",
            "Other current assets",
            open_bs["other_current_assets"],
            wc("other_current_assets", "other_ca_pct", "revenue"),
        )
    ca = ["cash", "securities", "receivables", "inventory", "other_current_assets"]
    bk.line(
        S3,
        "total_current_assets",
        "Total current assets",
        None,
        lambda c, p: "=" + "+".join(B(k, c) for k in ca),
        total=True,
    )
    ppe_label = (
        "Property, plant and equipment, net"
        if base.get("ppe") is not None
        else "PP&E and other non-current assets"
    )
    bk.line(S3, "ppe_bs", ppe_label, open_bs["ppe"], lambda c, p: f"={B('ppe', c)}")
    bk.line(S3, "goodwill", "Goodwill", open_bs["goodwill"], flat("goodwill"))
    bk.line(
        S3,
        "intangibles_bs",
        "Intangible assets, net",
        open_bs["intangibles"],
        lambda c, p: f"={B('intangibles', c)}",
    )
    bk.line(
        S3,
        "other_noncurrent_assets",
        "Other non-current assets",
        open_bs["other_noncurrent_assets"],
        flat("other_noncurrent_assets"),
    )
    nca = ["ppe_bs", "goodwill", "intangibles_bs", "other_noncurrent_assets"]
    bk.line(
        S3,
        "total_assets",
        "Total assets",
        None,
        lambda c, p: f"={B('total_current_assets', c)}+" + "+".join(B(k, c) for k in nca),
        total=True,
    )
    bk.line(S3, "payables", "Accounts payable", open_bs["payables"], wc("payables", "dpo", "cogs"))
    if deferred:
        held_dr = bk.const_ref("held:deferred_revenue", S3)
        bk.line(
            S3,
            "deferred_revenue",
            "Deferred revenue, current",
            open_bs["deferred_revenue"],
            (lambda c, p: f"={B('revenue', c)}*{I('deferred_pct', c, S3)}")
            if has("deferred_pct")
            else (lambda c, p: f"={B('revenue', c)}*{held_dr}"),
        )
    if legacy_nwc:
        bk.line(
            S3,
            "other_current_liabilities",
            "Other current liabilities",
            open_bs["other_current_liabilities"],
            flat("other_current_liabilities"),
        )
    elif has("other_cl_pct"):
        bk.line(
            S3,
            "other_current_liabilities",
            "Other current liabilities",
            open_bs["other_current_liabilities"],
            lambda c, p: f"={B('revenue', c)}*{I('other_cl_pct', c, S3)}",
        )
    else:
        bk.line(
            S3,
            "other_current_liabilities",
            "Other current liabilities",
            open_bs["other_current_liabilities"],
            wc("other_current_liabilities", "other_cl_pct", "revenue"),
        )
    bk.line(
        S3,
        "total_current_liabilities",
        "Total current liabilities",
        None,
        lambda c, p: (
            f"={B('payables', c)}+{B('other_current_liabilities', c)}"
            + (f"+{B('deferred_revenue', c)}" if deferred else "")
        ),
        total=True,
    )
    bk.line(S3, "debt_bs", "Debt", open_bs["debt"], lambda c, p: f"={B('debt', c)}")
    bk.line(S3, "revolver", "Revolver", 0.0, lambda c, p: f"={B('revolver', p)}+{B('revolver_draw', c)}")
    bk.line(
        S3,
        "other_noncurrent_liabilities",
        "Other non-current liabilities",
        open_bs["other_noncurrent_liabilities"],
        flat("other_noncurrent_liabilities"),
    )
    tl = ["total_current_liabilities", "debt_bs", "revolver", "other_noncurrent_liabilities"]
    bk.line(
        S3,
        "total_liabilities",
        "Total liabilities",
        None,
        lambda c, p: "=" + "+".join(B(k, c) for k in tl),
        total=True,
    )
    bk.line(
        S3,
        "paid_in_capital",
        "Paid-in capital (incl. SBC)",
        open_bs["paid_in_capital"],
        lambda c, p: f"={B('paid_in_capital', p)}+{B('sbc', c)}",
    )
    bk.line(
        S3,
        "retained_earnings",
        "Retained earnings and other equity",
        open_bs["retained_earnings"],
        lambda c, p: (
            f"={B('retained_earnings', p)}+{B('net_income', c)}-{B('dividends', c)}-{B('buybacks', c)}"
        ),
    )
    bk.line(S3, "aoci", "Accumulated other comprehensive income (held flat)", open_bs["aoci"], flat("aoci"))
    bk.line(
        S3,
        "equity",
        "Shareholders' equity",
        None,
        lambda c, p: f"={B('paid_in_capital', c)}+{B('retained_earnings', c)}+{B('aoci', c)}",
        total=True,
    )
    bk.line(
        S3,
        "liabilities_and_equity",
        "Total liabilities and equity",
        None,
        lambda c, p: f"={B('total_liabilities', c)}+{B('equity', c)}",
        total=True,
    )
    bk.section(S3, "Checks (should be zero)")
    bk.line(
        S3,
        "check_balance",
        "Assets - liabilities - equity",
        None,
        lambda c, p: f"={B('total_assets', c)}-{B('liabilities_and_equity', c)}",
    )
    bk.line(
        S3,
        "net_debt",
        "Memo: net debt / (net cash)",
        None,
        lambda c, p: f"={B('debt_bs', c)}+{B('revolver', c)}-{B('cash', c)}-{B('securities', c)}",
    )
    for k in (
        "total_current_assets",
        "total_assets",
        "total_current_liabilities",
        "total_liabilities",
        "equity",
        "liabilities_and_equity",
    ):
        ws = bk.ws(S3)
        ws.cell(row=bk.rows[k][1], column=2, value=bs0[k][0]).font = INPUT

    # ---------------------------------------------------------------- Cash flow
    S4 = "CF"
    C = lambda k, c: bk.ref(k, c, S4)  # noqa: E731
    bk.line(S4, "cf_net_income", "Net income", cf0["net_income"][0], lambda c, p: f"={C('net_income', c)}")
    bk.line(S4, "cf_da", "Depreciation and amortization", cf0["da"][0], lambda c, p: f"={C('da', c)}")
    bk.line(S4, "cf_sbc", "Stock-based compensation", cf0["sbc"][0], lambda c, p: f"={C('sbc', c)}")
    bk.line(
        S4,
        "change_receivables",
        "(Increase) / decrease in receivables",
        None,
        lambda c, p: f"=-({C('receivables', c)}-{C('receivables', p)})",
    )
    bk.line(
        S4,
        "change_inventory",
        "(Increase) / decrease in inventory",
        None,
        lambda c, p: f"=-({C('inventory', c)}-{C('inventory', p)})",
    )
    bk.line(
        S4,
        "change_payables",
        "Increase / (decrease) in payables",
        None,
        lambda c, p: f"={C('payables', c)}-{C('payables', p)}",
    )
    bk.line(
        S4,
        "change_other_wc",
        "Other working capital",
        None,
        lambda c, p: (
            f"=-(({C('other_current_assets', c)}-{C('other_current_assets', p)})"
            f"-({C('other_current_liabilities', c)}-{C('other_current_liabilities', p)}))"
        ),
    )
    cfo = [
        "cf_net_income",
        "cf_da",
        "cf_sbc",
        "change_receivables",
        "change_inventory",
        "change_payables",
        "change_other_wc",
    ]
    if deferred:
        bk.line(
            S4,
            "change_deferred_revenue",
            "Increase / (decrease) in deferred revenue",
            None,
            lambda c, p: f"={C('deferred_revenue', c)}-{C('deferred_revenue', p)}",
        )
        cfo.append("change_deferred_revenue")
    bk.line(
        S4,
        "cash_from_operations",
        "Cash from operations",
        None,
        lambda c, p: "=" + "+".join(C(k, c) for k in cfo),
        total=True,
    )
    bk.line(S4, "cf_capex", "Capital expenditure", cf0["capex"][0], lambda c, p: f"=-{C('capex', c)}")
    bk.line(
        S4,
        "cash_from_investing",
        "Cash from investing",
        None,
        lambda c, p: f"={C('cf_capex', c)}",
        total=True,
    )
    bk.line(S4, "debt_issuance", "Debt issued", None, lambda c, p: f"={C('debt_issued', c)}")
    bk.line(S4, "debt_repayment", "Debt repaid", None, lambda c, p: f"=-{C('debt_repaid', c)}")
    bk.line(S4, "cf_dividends", "Dividends", cf0["dividends"][0], lambda c, p: f"=-{C('dividends', c)}")
    bk.line(S4, "cf_buybacks", "Share repurchases", cf0["buybacks"][0], lambda c, p: f"=-{C('buybacks', c)}")
    pre = ["debt_issuance", "debt_repayment", "cf_dividends", "cf_buybacks"]
    mc = bk.const_ref("min_cash", S4)
    if min_cash is not None:
        draw: Cell = lambda c, p: (  # noqa: E731
            f"=MAX({mc}-({C('cash', p)}+{C('cash_from_operations', c)}+{C('cash_from_investing', c)}+"
            + "+".join(C(k, c) for k in pre)
            + f"),-{C('revolver', p)})"
        )
    else:
        draw = lambda c, p: "=0"  # noqa: E731
    bk.line(S4, "revolver_draw", "Revolver draw / (repayment)", None, draw)
    bk.line(
        S4,
        "cash_from_financing",
        "Cash from financing",
        None,
        lambda c, p: "=" + "+".join(C(k, c) for k in [*pre, "revolver_draw"]),
        total=True,
    )
    bk.line(
        S4,
        "net_change_cash",
        "Net change in cash",
        None,
        lambda c, p: (
            f"={C('cash_from_operations', c)}+{C('cash_from_investing', c)}+{C('cash_from_financing', c)}"
        ),
        total=True,
    )
    bk.line(S4, "beginning_cash", "Cash at beginning of year", None, lambda c, p: f"={C('cash', p)}")
    bk.line(
        S4,
        "ending_cash",
        "Cash at end of year (to balance sheet)",
        open_bs["cash"],
        lambda c, p: f"={C('beginning_cash', c)}+{C('net_change_cash', c)}",
        total=True,
    )
    bk.section(S4, "Unlevered free cash flow (to valuation)")
    bk.line(
        S4,
        "change_nwc",
        "Increase in net working capital",
        None,
        lambda c, p: (
            "=-("
            + "+".join(
                C(k, c)
                for k in (
                    "change_receivables",
                    "change_inventory",
                    "change_payables",
                    "change_other_wc",
                    *(["change_deferred_revenue"] if deferred else []),
                )
            )
            + ")"
        ),
    )
    bk.line(
        S4,
        "unlevered_fcf",
        "EBIT x (1 - tax rate) + D&A - capex - increase in NWC",
        None,
        lambda c, p: (
            f"={C('operating_income', c)}*(1-{I('tax_rate', c, S4)})"
            f"+{C('da', c)}-{C('capex', c)}-{C('change_nwc', c)}"
        ),
        total=True,
    )

    # per-share lines on the income statement (after Schedules exist)
    if shares:
        bk.section("IS", "Per share")
        bk.line(
            "IS",
            "diluted_shares",
            "Diluted shares (average)",
            b0.get("diluted_shares"),
            lambda c, p: f"=({R('sh_open', c)}+{R('sh_close', c)})/2",
            "#,##0.0",
        )
        bk.line(
            "IS",
            "eps_diluted",
            "Diluted EPS ($)",
            b0.get("eps_diluted"),
            lambda c, p: f"={R('net_income', c)}/{R('diluted_shares', c)}",
            PER_SHARE,
        )
        bk.line(
            "IS",
            "dps",
            "Dividends per share ($)",
            None,
            lambda c, p: f"={R('dividends', c)}/{R('diluted_shares', c)}",
            PER_SHARE,
        )
    if average:
        bk.ws("IS").cell(row=bk.rows["interest_income"][1], column=1).comment = Comment(
            "Average balances: converged values from the app's iteration (see Inputs), "
            "so no circular reference.",
            "erw",
        )
    if retail:
        retail_sheets.add_retail_sheet(bk, base, drivers, I)
    if saas:
        saas_sheets.add_saas_sheet(bk, base, st, drivers, I)
    _non_gaap_sheet(wb, bk, forecast, st, I, bool(shares))
    bk.finish()
    return True


NG_SHEET = "Non-GAAP"


def _non_gaap_sheet(
    wb: Workbook,
    bk: Book,
    forecast: dict[str, Any],
    st: dict[str, Any],
    inp: Callable[[str, str, str], str],
    shares: bool,
) -> None:
    """The non-GAAP reconciliation as formulas on the GAAP lines (GAAP stays the base of the statements):
    adjustment inputs on the Inputs sheet, SBC from the IS memo line, amortisation from the intangibles
    schedule. Only when the forecast builds the layer."""
    layer = st.get("non_gaap")
    cfg = (forecast.get("schedules") or {}).get("non_gaap") or {}
    if not layer or not cfg.get("use"):
        return
    wb.create_sheet(NG_SHEET)
    bk.header(NG_SHEET, "Non-GAAP reconciliation (on top of the GAAP statements)")
    S = NG_SHEET
    R = lambda k, c: bk.ref(k, c, S)  # noqa: E731
    bk.section("Inputs", "Non-GAAP adjustments (forecast)")
    base_vals = {ln["line"]: (ln["values"] or [None])[0] for ln in layer["lines"]}
    for c in cfg.get("lines") or []:
        m, line = c.get("method"), c["line"]
        if m == "model_sbc":
            continue
        vals = [float((c.get("values") or {}).get(p) or 0.0) for p in bk.periods]
        if m == "model_amortization":
            # a blank share is scaled in the app (erw.engine.non_gaap): write the share it used
            amort = ((st.get("schedules") or {}).get("intangibles") or {}).get("amortization") or []
            used: list[Any] = next((ln["values"] for ln in layer["lines"] if ln["line"] == line), [])
            for i, p in enumerate(bk.periods):
                if (c.get("values") or {}).get(p) is None and i + 1 < len(amort) and amort[i + 1]:
                    vals[i] = float((used[i + 1] if i + 1 < len(used) else 0.0) or 0.0) / float(amort[i + 1])
        unit = {"pct_revenue": " (% revenue)", "model_amortization": " (share of amortisation)"}.get(
            m, " ($M)"
        )
        fmt = PCT if m in ("pct_revenue", "model_amortization") else MILLIONS
        bk.line("Inputs", f"in:ng:{line}", f"{c.get('label')}{unit}", None, None, fmt, values=vals)
    bk.constant(
        "ng_tax", "Tax effect of non-GAAP adjustments (% of pre-tax adjustments)", layer["tax_rate"], PCT
    )
    bk.section(S, "Operating income")
    bk.line(
        S,
        "ng_gaap_oi",
        "GAAP operating income",
        layer["gaap_operating_income"][0],
        lambda c, p: f"={R('operating_income', c)}",
    )
    ops, below = [], []
    for c in cfg.get("lines") or []:
        line, m = c["line"], c.get("method")
        key = f"ng:{line}"
        if not c.get("include", True):
            formula: Cell = lambda col, prev: "=0"  # noqa: E731
        elif m == "model_sbc":
            formula = lambda col, prev: f"={R('sbc', col)}"  # noqa: E731
        elif m == "model_amortization":
            formula = lambda col, prev, k=line: f"={R('amort', col)}*{inp('ng:' + k, col, S)}"  # type: ignore[misc]  # noqa: E731
        elif m == "pct_revenue":
            formula = lambda col, prev, k=line: f"={R('revenue', col)}*{inp('ng:' + k, col, S)}"  # type: ignore[misc]  # noqa: E731
        else:
            formula = lambda col, prev, k=line: f"={inp('ng:' + k, col, S)}"  # type: ignore[misc]  # noqa: E731
        if c.get("section") == "below":
            below.append((key, c, formula))
            continue
        bk.line(S, key, f"  + {c.get('label')}", base_vals.get(line), formula)
        ops.append(key)
    plus = lambda col, keys: "".join(f"+{R(k, col)}" for k in keys)  # noqa: E731
    bk.line(
        S,
        "ng_oi",
        "Non-GAAP operating income",
        layer["operating_income"][0],
        lambda c, p: f"={R('ng_gaap_oi', c)}{plus(c, ops)}",
        total=True,
    )
    bk.line(
        S,
        "ng_margin",
        "Non-GAAP operating margin",
        layer["operating_margin"][0],
        lambda c, p: f"={R('ng_oi', c)}/{R('revenue', c)}",
        PCT,
    )
    bk.section(S, "Net income and EPS")
    bk.line(
        S, "ng_gaap_ni", "GAAP net income", layer["gaap_net_income"][0], lambda c, p: f"={R('net_income', c)}"
    )
    for key, c, formula in below:
        bk.line(S, key, f"  + {c.get('label')}", base_vals.get(c["line"]), formula)
    below_keys = [k for k, _c, _f in below]
    bk.line(
        S,
        "ng_pretax",
        "  Pre-tax adjustments",
        layer["pretax_adjustments"][0],
        lambda c, p: f"=0{plus(c, ops)}{plus(c, below_keys)}",
    )
    tax_ref = bk.const_ref("ng_tax", S) if "ng_tax" in bk.rows else "0"
    bk.line(
        S,
        "ng_tax_effect",
        "  + Tax effect of adjustments",
        layer["tax_effect"][0],
        lambda c, p: f"=-{tax_ref}*{R('ng_pretax', c)}",
    )
    bk.line(
        S,
        "ng_ni",
        "Non-GAAP net income",
        layer["net_income"][0],
        lambda c, p: f"={R('ng_gaap_ni', c)}+{R('ng_pretax', c)}+{R('ng_tax_effect', c)}",
        total=True,
    )
    if shares:
        bk.line(
            S,
            "ng_eps",
            "Non-GAAP diluted EPS ($)",
            layer["eps"][0],
            lambda c, p: f"={R('ng_ni', c)}/{R('diluted_shares', c)}",
            PER_SHARE,
            total=True,
        )
        bk.line(
            S,
            "ng_gaap_eps",
            "GAAP diluted EPS ($)",
            layer["gaap_eps"][0],
            lambda c, p: f"={R('eps_diluted', c)}",
            PER_SHARE,
        )
    src = layer.get("base_source") or {}
    if src.get("url"):
        ws = bk.ws(S)
        ws.cell(
            row=bk.next_row[S] + 1,
            column=1,
            value=f"Base year: the company's own reconciliation, 8-K filed {src.get('filed')} "
            f"({src.get('url')})",
        ).font = Font(italic=True, color="64748B")


# workbook line -> key in the app's non-GAAP layer, for the consistency test
NG_CHECK_MAP = {
    "ng_oi": "operating_income",
    "ng_pretax": "pretax_adjustments",
    "ng_tax_effect": "tax_effect",
    "ng_ni": "net_income",
    "ng_eps": "eps",
}


# line key in the workbook -> (statement, key) in the app's statements, for the consistency test
CHECK_MAP: dict[str, tuple[str, str]] = {
    "revenue": ("income_statement", "revenue"),
    "gross_profit": ("income_statement", "gross_profit"),
    "operating_expenses": ("income_statement", "operating_expenses"),
    "operating_income": ("income_statement", "operating_income"),
    "interest_income": ("income_statement", "interest_income"),
    "interest_expense": ("income_statement", "interest_expense"),
    "pretax_income": ("income_statement", "pretax_income"),
    "income_tax": ("income_statement", "income_tax"),
    "net_income": ("income_statement", "net_income"),
    "sbc": ("income_statement", "sbc"),
    "da": ("income_statement", "da"),
    "ebitda": ("income_statement", "ebitda"),
    "diluted_shares": ("income_statement", "diluted_shares"),
    "eps_diluted": ("income_statement", "eps_diluted"),
    "cash": ("balance_sheet", "cash"),
    "receivables": ("balance_sheet", "receivables"),
    "inventory": ("balance_sheet", "inventory"),
    "other_current_assets": ("balance_sheet", "other_current_assets"),
    "ppe_bs": ("balance_sheet", "ppe"),
    "intangibles_bs": ("balance_sheet", "intangibles"),
    "total_assets": ("balance_sheet", "total_assets"),
    "payables": ("balance_sheet", "payables"),
    "deferred_revenue": ("balance_sheet", "deferred_revenue"),
    "sales_marketing": ("income_statement", "sales_marketing"),
    "general_admin": ("income_statement", "general_admin"),
    "change_deferred_revenue": ("cash_flow", "change_deferred_revenue"),
    "total_current_liabilities": ("balance_sheet", "total_current_liabilities"),
    "debt_bs": ("balance_sheet", "debt"),
    "revolver": ("balance_sheet", "revolver"),
    "total_liabilities": ("balance_sheet", "total_liabilities"),
    "retained_earnings": ("balance_sheet", "retained_earnings"),
    "paid_in_capital": ("balance_sheet", "paid_in_capital"),
    "equity": ("balance_sheet", "equity"),
    "liabilities_and_equity": ("balance_sheet", "liabilities_and_equity"),
    "net_debt": ("balance_sheet", "net_debt"),
    "cash_from_operations": ("cash_flow", "cash_from_operations"),
    "cf_capex": ("cash_flow", "capex"),
    "revolver_draw": ("cash_flow", "revolver_draw"),
    "cf_dividends": ("cash_flow", "dividends"),
    "cf_buybacks": ("cash_flow", "buybacks"),
    "cash_from_financing": ("cash_flow", "cash_from_financing"),
    "net_change_cash": ("cash_flow", "net_change_cash"),
    "ending_cash": ("cash_flow", "ending_cash"),
    "change_nwc": ("cash_flow", "change_nwc"),
}
