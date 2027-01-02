"""One decoded broker report as an Excel workbook with live formulas.

Sheets:

* **Summary**: what the report states (each with its page and quote), what could not be read, the flags.
  Values only.
* **Analyst arithmetic**: the stated method rebuilt. The multiple, the estimate, the weights, the share
  count and net cash are inputs (blue); the value per share of each method, the blend and the difference
  from the printed target are formulas.
* **Expectations**: the value drivers as inputs and thirty years of the shareholder-value schedule as
  formulas, with the value the company would have if the forecast period ended in each year. The forecast
  period the share price and the target imply are formulas on that row; a second block holds one constant
  growth rate over the fixed period, for Goal Seek.
* **All reports** (when several reports on the company are passed): one row per report, values.

The formulas are the arithmetic of :mod:`erw.engine.expectations` and
:mod:`erw.services.target_decoder.arithmetic`; a test evaluates them against both.
"""

from __future__ import annotations

import io
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter as col
from openpyxl.worksheet.worksheet import Worksheet

from erw.engine import expectations as ex
from erw.ingest import target_method as tm
from erw.services.target_decoder.labels import ORIGIN_LABEL, show

BOLD = Font(bold=True)
TITLE = Font(bold=True, size=13)
INPUT = Font(color="0000FF")  # the modelling convention: blue = input, black = formula
NOTE = Font(italic=True, color="666666")
FMT = {
    "usd": "$#,##0.00",
    "usd_m": "#,##0.0",
    "pct": "0.0%",
    "x": '0.0"x"',
    "m": "#,##0.0",
    "years": "0.0",
    "number": "0.0",
}


def _origin(f: dict[str, Any]) -> str:
    return ORIGIN_LABEL.get(str(f.get("origin") or ""), str(f.get("origin") or ""))


def _where(f: dict[str, Any]) -> str:
    bits = []
    if f.get("page"):
        bits.append(f"p. {f['page']}")
    if f.get("quote"):
        bits.append(f'"{f["quote"]}"')
    if f.get("source"):
        bits.append(str(f["source"]))
    return " · ".join(bits)


def _title(ws: Worksheet, text: str) -> None:
    ws.append([text])
    ws.cell(row=ws.max_row, column=1).font = TITLE


def _head(ws: Worksheet, *cells: str) -> None:
    ws.append(list(cells))
    for c in ws[ws.max_row]:
        c.font = BOLD


def _note(ws: Worksheet, text: str) -> None:
    ws.append([text])
    ws.cell(row=ws.max_row, column=1).font = NOTE


def _input(ws: Worksheet, label: str, f: dict[str, Any] | None, value: Any = None, unit: str = "") -> str:
    """An input row (label, blue value, origin, where it came from); returns the value cell's address."""
    f = f or {}
    v = f.get("value") if value is None else value
    ws.append([label, v, _origin(f), _where(f)])
    c = ws.cell(row=ws.max_row, column=2)
    c.font = INPUT
    c.number_format = FMT.get(unit or str(f.get("unit") or ""), "General")
    return f"$B${ws.max_row}"


def _formula(ws: Worksheet, label: str, formula: str, unit: str, note: str = "", bold: bool = False) -> str:
    ws.append([label, formula, "Formula", note])
    ws.cell(row=ws.max_row, column=2).number_format = FMT.get(unit, "General")
    if bold:
        ws.cell(row=ws.max_row, column=1).font = BOLD
        ws.cell(row=ws.max_row, column=2).font = BOLD
    return f"$B${ws.max_row}"


# ------------------------------------------------------------------------------------------ summary
def _summary(ws: Worksheet, d: dict[str, Any]) -> None:
    doc, co = d["doc"], d["company"]
    _title(ws, f"{doc['broker']} on {co['name'] or co['ticker']} ({co['ticker']}): the price target decoded")
    ws.append([f"Report dated {doc['report_date'] or 'not read'} · {doc['title']} · decoded {d['as_of']}"])
    ws.append([d["headline"]])
    ws.cell(row=ws.max_row, column=1).font = BOLD
    _note(
        ws,
        "Stated = printed in the report (page and quote). Implied = solved here from the target or the "
        "price; never the analyst's own figure. Flags are observations, not a recommendation.",
    )
    ws.append([])
    _head(ws, "What the report states", "Value", "Origin", "Where")
    for f in d["read"]:
        ws.append([f["label"], show(f["value"], f["unit"]), _origin(f), _where(f)])
    if d["sentences"]:
        ws.append([])
        _head(ws, "The sentences that set the target", "", "", "Page")
        for s in d["sentences"][:6]:
            ws.append([s["quote"], "", "", s["page"]])
    not_read = [*d["unread"], *[m["why"] for m in d["missing"]]]
    if not_read:
        ws.append([])
        _head(ws, "What could not be read (nothing was filled in for it)")
        for t in dict.fromkeys(not_read):
            ws.append([t])
    if d["overrides"]:
        ws.append([])
        _head(ws, "Typed by you", "Value")
        for k, v in d["overrides"].items():
            ws.append([k, v])
    ws.append([])
    _head(ws, "Flags", "", "", "Evidence")
    for f in d["flags"]:
        ws.append([f["text"], "", "", f["evidence"]])
    if not d["flags"]:
        ws.append(["None."])
    problems = [*co["problems"], *d["reader_notes"], *d["arithmetic"]["notes"], *d["expectations"]["notes"]]
    if problems:
        ws.append([])
        _head(ws, "Notes and sources that could not be read")
        for t in dict.fromkeys(problems):
            ws.append([t])


# ------------------------------------------------------------------------------------------ arithmetic
def _arithmetic(ws: Worksheet, d: dict[str, Any]) -> dict[str, str]:
    """Returns the addresses of the cells a test (and the reader) cares about."""
    a = d["arithmetic"]
    ref: dict[str, str] = {}
    _title(ws, "The analyst's arithmetic, rebuilt")
    ws.append([a["kind_label"] + ". " + a["verdict"]])
    ws.append([])
    _head(ws, "Item", "Value", "Origin", "Where it came from")
    target = _input(ws, "Printed price target", a["target"])
    ref["target"] = target
    bal = a["balance"]
    shares = _input(ws, bal["shares"]["label"] + " (millions)", bal["shares"])
    net_cash = _input(ws, bal["net_cash"]["label"] + " ($ millions)", bal["net_cash"])
    terms: list[str] = []
    complete = a["kind"] != "unknown"
    for c in a["components"]:
        ws.append([])
        if c["method"] == "SOTP":
            v = _input(ws, f"Part: {c.get('segment') or 'unnamed'}, value per share", c["estimate"])
            terms.append(v)
            complete = complete and c["estimate"]["value"] is not None
            continue
        _head(ws, f"{c['method']}" + (f" on {c['period']}" if c.get("period") else ""))
        mult = _input(ws, c["multiple"]["label"], c["multiple"])
        est = _input(ws, c["estimate"]["label"], c["estimate"])
        weight = _input(ws, "Weight", {"origin": a.get("weights_origin") or "stated"}, c["weight"], "pct")
        if c["method"] in tm.PER_SHARE_METHODS:
            f = f"={mult}*{est}"
        elif c["method"] in tm.EQUITY_METHODS:
            f = f"={mult}*{est}/{shares}"
        else:
            f = f"=({mult}*{est}+{net_cash})/{shares}"
        v = _formula(ws, f"Value per share, {c['method']}", f, "usd", c.get("sum") or "")
        terms.append(f"{weight}*{v}")
        complete = complete and c["per_share"] is not None
    dcf = a.get("dcf")
    if dcf:
        ws.append([])
        _head(ws, "Discounted cash flow, from the years the report prints")
        figs = {f["key"]: f for f in dcf["figures"] if f.get("key")}
        w = _input(ws, "Discount rate", figs.get("dcf.wacc"), unit="pct")
        g_fig = figs.get("dcf.terminal_growth")
        g = _input(ws, "Terminal growth", g_fig, unit="pct") if g_fig else ""
        dshares = _input(ws, "Diluted shares (millions)", dcf["figures"][-2]) if dcf["rows"] else shares
        dcash = _input(ws, "Net cash ($ millions)", dcf["figures"][-1]) if dcf["rows"] else net_cash
        if dcf["rows"] and dcf.get("value") is not None:
            _head(ws, "Year", "Free cash flow", "Share of the year counted", "Years from the report", "PV")
            pvs: list[str] = []
            last_fcf = last_t = ""
            for r in dcf["rows"]:
                terminal = r["year"] == "Terminal value"
                ws.append([r["year"], r["fcf"], r["counted"], r["years_out"]])
                n = ws.max_row
                if terminal and g:
                    ws.cell(row=n, column=2, value=f"={last_fcf}*(1+{g})/({w}-{g})")
                    ws.cell(row=n, column=4, value=f"={last_t}")
                else:
                    ws.cell(row=n, column=2).font = INPUT
                    last_fcf, last_t = f"$B${n}", f"$D${n}"
                ws.cell(row=n, column=5, value=f"=C{n}*B{n}/(1+{w})^D{n}")
                for k in (2, 5):
                    ws.cell(row=n, column=k).number_format = FMT["usd_m"]
                pvs.append(f"$E${n}")
            v = _formula(
                ws, "Value per share, DCF", f"=({'+'.join(pvs)}+{dcash})/{dshares}", "usd", dcf["notes"][0]
            )
            ref["dcf"] = v
            wd = _input(ws, "Weight", {"origin": a.get("weights_origin") or "stated"}, dcf["weight"], "pct")
            terms.append(f"{wd}*{v}")
        else:
            complete = False
            for t in dcf["notes"]:
                _note(ws, t)
    cash = a.get("cash_per_share")
    if cash:
        ws.append([])
        terms.append(_input(ws, cash["label"], cash))
    ws.append([])
    if terms and complete:
        total = _formula(ws, "Value per share, rebuilt", "=" + "+".join(terms), "usd", bold=True)
        ref["value"] = total
        ref["diff"] = _formula(ws, "Rebuilt less printed target", f"={total}-{target}", "usd")
        ref["diff_pct"] = _formula(ws, "Difference, %", f"={total}/{target}-1", "pct")
    else:
        ws.append(["Value per share, rebuilt", "not rebuilt", "", a["verdict"]])
    if a["implied"]:
        ws.append([])
        _head(ws, "Implied by the printed target (not the analyst's figures)", "Value", "Origin", "How")
        for f in a["implied"]:
            ws.append([f["label"], f["value"], _origin(f), f.get("source") or ""])
            ws.cell(row=ws.max_row, column=2).number_format = FMT.get(f["unit"], "General")
    return ref


# ------------------------------------------------------------------------------------------ expectations
ROWS = (
    "Sales growth",
    "Operating margin",
    "Sales",
    "Operating profit",
    "Cash taxes",
    "NOPAT",
    "Fixed-capital investment",
    "Working-capital investment",
    "Free cash flow",
    "Discount factor",
    "PV of free cash flow",
    "Cumulative PV",
    "Continuing value",
    "PV of continuing value",
    "Corporate value",
    "Shareholder value",
    "Value per share if the forecast period ended here",
)


def _projection(
    ws: Worksheet, years: int, growth: list[Any], margin: list[Any], k: dict[str, str], typed: bool
) -> dict[str, int]:
    """The shareholder-value schedule: column B is the last reported year, then one column per forecast
    year. ``growth`` / ``margin`` are values (typed=True: blue inputs) or formulas. Returns row numbers."""
    _head(ws, "Year", *[str(n) for n in range(years + 1)])
    top = ws.max_row
    row = {name: top + 1 + i for i, name in enumerate(ROWS)}
    for name in ROWS:
        ws.append([name])
    r = row
    for n in range(years + 1):
        c, p = col(n + 2), col(n + 1)

        def put(name: str, value: Any, fmt: str, c: str = c) -> None:
            cell = ws[f"{c}{r[name]}"]
            cell.value, cell.number_format = value, fmt
            if typed and name in ("Sales growth", "Operating margin") and not str(value).startswith("="):
                cell.font = INPUT

        if n == 0:
            put("Operating margin", f"={k['base_margin']}", FMT["pct"])
            put("Sales", f"={k['sales0']}", FMT["usd_m"])
            put("NOPAT", f"={c}{r['Sales']}*{c}{r['Operating margin']}*(1-{k['tax']})", FMT["usd_m"])
            put("Discount factor", 1, "0.0000")
            put("Cumulative PV", 0, FMT["usd_m"])
        else:
            put("Sales growth", growth[n - 1], FMT["pct"])
            put("Operating margin", margin[n - 1], FMT["pct"])
            put("Sales", f"={p}{r['Sales']}*(1+{c}{r['Sales growth']})", FMT["usd_m"])
            put("Operating profit", f"={c}{r['Sales']}*{c}{r['Operating margin']}", FMT["usd_m"])
            put("Cash taxes", f"={c}{r['Operating profit']}*{k['tax']}", FMT["usd_m"])
            put("NOPAT", f"={c}{r['Operating profit']}-{c}{r['Cash taxes']}", FMT["usd_m"])
            put("Fixed-capital investment", f"=({c}{r['Sales']}-{p}{r['Sales']})*{k['fixed']}", FMT["usd_m"])
            put("Working-capital investment", f"=({c}{r['Sales']}-{p}{r['Sales']})*{k['wc']}", FMT["usd_m"])
            put(
                "Free cash flow",
                f"={c}{r['NOPAT']}-{c}{r['Fixed-capital investment']}-{c}{r['Working-capital investment']}",
                FMT["usd_m"],
            )
            put("Discount factor", f"={p}{r['Discount factor']}/(1+{k['k']})", "0.0000")
            put("PV of free cash flow", f"={c}{r['Free cash flow']}*{c}{r['Discount factor']}", FMT["usd_m"])
            put("Cumulative PV", f"={p}{r['Cumulative PV']}+{c}{r['PV of free cash flow']}", FMT["usd_m"])
        put("Continuing value", f"={c}{r['NOPAT']}*{k['cv']}", FMT["usd_m"])
        put("PV of continuing value", f"={c}{r['Continuing value']}*{c}{r['Discount factor']}", FMT["usd_m"])
        put("Corporate value", f"={c}{r['Cumulative PV']}+{c}{r['PV of continuing value']}", FMT["usd_m"])
        put("Shareholder value", f"={c}{r['Corporate value']}+{k['nonop']}-{k['debt']}", FMT["usd_m"])
        put(ROWS[-1], f"={c}{r['Shareholder value']}/{k['shares']}", FMT["usd"])
    return row


def _crossing(ws: Worksheet, label: str, price: str, value_row: int, years: int) -> str:
    """A row that carries the forecast period at which value per share first reaches ``price`` (0 until
    then); returns the address of its last cell."""
    ws.append([label, 0])
    n_row = ws.max_row
    for n in range(1, years + 1):
        c, p = col(n + 2), col(n + 1)
        a, b = f"{p}{value_row}", f"{c}{value_row}"
        ws[f"{c}{n_row}"] = (
            f"=IF({p}{n_row}>0,{p}{n_row},IF(({a}-{price})*({b}-{price})<=0,"
            f"{n - 1}+({price}-{a})/({b}-{a}),0))"
        )
        ws[f"{c}{n_row}"].number_format = FMT["years"]
    return f"${col(years + 2)}${n_row}"


def _expectations(ws: Worksheet, d: dict[str, Any]) -> dict[str, str]:
    e = d["expectations"]
    ref: dict[str, str] = {}
    _title(ws, "What the price and the target need the business to deliver")
    if not e.get("applies"):
        ws.append([e.get("reason") or "Not worked out."])
        for m in e.get("missing") or []:
            ws.append([m["why"]])
        return ref
    dr = e["drivers"]
    figs = {f["key"]: f for f in e["figures"] if f.get("key")}
    _note(ws, e["held"])
    ws.append([])
    _head(ws, "Value driver", "Value", "Origin", "Where it came from")
    cv = dr["continuing"]
    k = {
        "sales0": _input(
            ws, "Sales, last reported year ($ millions)", figs.get("sales0"), dr["sales0"], "usd_m"
        ),
        "base_margin": _input(
            ws, "Operating margin, last reported year", figs.get("base_margin"), dr["base_margin"], "pct"
        ),
        "tax": _input(ws, "Cash tax rate", figs.get("cash_tax"), dr["cash_tax"], "pct"),
        "fixed": _input(
            ws,
            "Fixed-capital investment per $ of added sales",
            figs.get("fixed_rate"),
            dr["fixed_rate"],
            "pct",
        ),
        "wc": _input(
            ws, "Working-capital investment per $ of added sales", figs.get("wc_rate"), dr["wc_rate"], "pct"
        ),
        "k": _input(ws, "Cost of capital", figs.get("cost_of_capital"), dr["cost_of_capital"], "pct"),
    }
    rate = ex.Continuing(**cv).rate
    g = _input(
        ws,
        "Growth of profit after the forecast period",
        {"origin": "assumed", "source": ex.CONTINUING_LABEL.get(cv["method"], cv["method"])},
        rate,
        "pct",
    )
    k["cv"] = _formula(
        ws,
        "Continuing value, per $ of NOPAT in the last forecast year",
        f"=(1+{g})/({k['k']}-{g})",
        "number",
        "NOPAT x (1 + growth) / (cost of capital - growth)",
    )
    k["nonop"] = _input(
        ws, "Cash and investments ($ millions)", figs.get("nonoperating"), dr["nonoperating"], "usd_m"
    )
    k["debt"] = _input(ws, "Debt and other claims ($ millions)", figs.get("debt"), dr["debt"], "usd_m")
    k["shares"] = _input(ws, "Diluted shares (millions)", figs.get("shares"), dr["shares"], "m")
    price_fig = e.get("price_fig") or {}
    price = _input(ws, "Share price", price_fig) if price_fig.get("value") else ""
    today = ""
    if e.get("target_today"):
        target = _input(ws, "Printed price target", d["arithmetic"]["target"])
        ke = _input(
            ws,
            "Cost of equity",
            {"origin": "assumed", "source": "the return shareholders require; discounts the target to today"},
            e["cost_of_equity"],
            "pct",
        )
        months = _input(
            ws,
            "Months until the target date",
            {
                "origin": d["arithmetic"].get("target_date_origin") or "assumed",
                "source": d["arithmetic"].get("target_date_how") or "",
            },
            e["horizon_months"],
            "number",
        )
        today = _formula(
            ws, "The target in today's money", f"={target}/(1+{ke})^({months}/12)", "usd", "Implied"
        )
        ref["target_today"] = today
    ws.append([])
    years = ex.MAX_YEARS
    n_path = max(len(dr["growth"]), len(dr["margin"]))
    growth = [dr["growth"][min(i, len(dr["growth"]) - 1)] for i in range(years)]
    margin = [dr["margin"][min(i, len(dr["margin"]) - 1)] for i in range(years)]
    _head(ws, "The schedule: the report's estimates, then their last year held")
    _note(
        ws,
        f"Years 1 to {n_path}: the report's own estimates where it prints them. Later years repeat the "
        "last one. Change any blue cell.",
    )
    row = _projection(ws, years, growth, margin, k, typed=True)
    ref["per_share_row"] = str(row[ROWS[-1]])
    ws.append([])
    _head(ws, "Forecast period implied (years; 0 = not reached in 30 years, or already above)")
    if price:
        ref["period_price"] = _crossing(ws, "At the share price", price, row[ROWS[-1]], years)
    if today:
        ref["period_target"] = _crossing(ws, "At the target in today's money", today, row[ROWS[-1]], years)
    # one constant growth rate over the fixed period
    fixed = int(e["fixed_years"])
    solved = ((e.get("at_target") or e.get("at_price") or {}).get("growth") or {}).get("value")
    ws.append([])
    _head(ws, f"One constant sales growth rate for {fixed} years, the other drivers as above")
    gc = _input(
        ws,
        "Sales growth, every year",
        {
            "origin": "implied",
            "source": "solved so the value equals the "
            + ("target in today's money" if e.get("at_target") else "share price")
            + "; change it, or use Goal Seek on the last value per share",
        },
        solved if solved is not None else growth[0],
        "pct",
    )
    top_margin = row["Operating margin"]
    row2 = _projection(
        ws,
        fixed,
        [f"={gc}"] * fixed,
        [f"={col(n + 2)}{top_margin}" for n in range(1, fixed + 1)],
        k,
        typed=False,
    )
    ref["fixed_value"] = f"${col(fixed + 2)}${row2[ROWS[-1]]}"
    ws.append([])
    _head(ws, "Solved in the app", "At the share price", "At the target in today's money")
    ap, at = e.get("at_price") or {}, e.get("at_target") or {}

    def cell(side: dict[str, Any], key: str) -> Any:
        s = side.get(key) or {}
        v = s.get("value") if key != "period" else s.get("years")
        return v if v is not None else (s.get("status") or "")

    for label, key, fmt in (
        ("Forecast period (years)", "period", FMT["years"]),
        (f"Sales growth needed every year for {fixed} years", "growth", FMT["pct"]),
        (f"Operating margin needed every year for {fixed} years", "margin", FMT["pct"]),
    ):
        ws.append([label, cell(ap, key), cell(at, key)])
        for c in (2, 3):
            ws.cell(row=ws.max_row, column=c).number_format = fmt
    if e.get("threshold_margin") is not None:
        ws.append(["Threshold margin (below it, growth destroys value)", e["threshold_margin"]])
        ws.cell(row=ws.max_row, column=2).number_format = FMT["pct"]
    for label, rows in (
        ("Cost of capital one point either side, at the target", e.get("sensitivity_target")),
        ("Cost of capital one point either side, at the share price", e.get("sensitivity_price")),
    ):
        if rows:
            ws.append([])
            _head(ws, label, "Forecast period (years)", f"Growth needed, {fixed} years")
            for s in rows:
                ws.append(
                    [
                        s["cost_of_capital"],
                        s["period"] if s["period"] is not None else s["period_status"],
                        s["growth"] if s["growth"] is not None else s["growth_status"],
                    ]
                )
                n = ws.max_row
                ws.cell(row=n, column=1).number_format = FMT["pct"]
                ws.cell(row=n, column=2).number_format = FMT["years"]
                ws.cell(row=n, column=3).number_format = FMT["pct"]
    return ref


def _all_reports(ws: Worksheet, rows: list[dict[str, Any]]) -> None:
    _title(ws, "Every report on the company, side by side")
    _head(
        ws,
        "Broker",
        "Report date",
        "Rating",
        "Target",
        "Upside to price",
        "Stated method",
        "Reproduced",
        "Rebuilt",
        "Forecast period at target (yrs)",
        "Forecast period at price (yrs)",
        "Growth needed at target",
        "Growth needed at price",
        "Flags",
    )
    for r in rows:
        ws.append(
            [
                r["broker"],
                r["report_date"],
                r["rating"],
                r["target"],
                r["upside"],
                r["method"],
                {True: "yes", False: "no"}.get(r["reproduced"], "not rebuilt"),
                r["rebuilt"],
                r["period_target"] if r["period_target"] is not None else r["period_target_status"],
                r["period_price"] if r["period_price"] is not None else r["period_price_status"],
                r["growth_target"],
                r["growth_price"],
                r["flags"],
            ]
        )
        n = ws.max_row
        for c, fmt in (
            (4, "usd"),
            (5, "pct"),
            (8, "usd"),
            (9, "years"),
            (10, "years"),
            (11, "pct"),
            (12, "pct"),
        ):
            ws.cell(row=n, column=c).number_format = FMT[fmt]


def _widths(wb: Workbook) -> None:
    for ws in wb.worksheets:
        ws.column_dimensions["A"].width = 58
        for i in range(2, 34):
            ws.column_dimensions[col(i)].width = 16
        for r in ws.iter_rows(min_col=1, max_col=1):
            r[0].alignment = Alignment(wrap_text=False)


def build(d: dict[str, Any], side: list[dict[str, Any]] | None = None) -> tuple[Workbook, dict[str, str]]:
    """The workbook and the addresses of its headline cells (``sheet!cell`` by name)."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Summary"
    _summary(ws, d)
    ref = {f"arithmetic.{k}": v for k, v in _arithmetic(wb.create_sheet("Analyst arithmetic"), d).items()}
    ref |= {f"expectations.{k}": v for k, v in _expectations(wb.create_sheet("Expectations"), d).items()}
    if side and len(side) > 1:
        _all_reports(wb.create_sheet("All reports"), side)
    _widths(wb)
    return wb, ref


def workbook(d: dict[str, Any], side: list[dict[str, Any]] | None = None) -> bytes:
    wb, _ref = build(d, side)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
