"""Master valuation model as an Excel workbook (blueprint 4.8, Coverage).

Built from one completed run's frozen, approved stage outputs. Sheets:

* Cover        company, model version, run, approval, headline view
* Valuation    method values by case with live formulas for the blended and probability-weighted value,
               WACC build, reverse DCF, sensitivity grid, football field
* Inputs, IS, BS, CF, Schedules
               the linked three-statement model (base case) with live formulas: change a blue input
               and the statements recalculate (erw.export.model_sheets); only for engine forecasts
* Forecast     statements per case (rows = line items, columns = years), as values
* Assumptions  driver values per case, rationale and outlier justification
* History      approved facts with their source, ratios, flags
* Estimate changes
               headline estimates and price target: new, previous approved version, change, consensus
               and our difference from it (changes are live formulas); only when the caller loads them
* Checks       Stage 4 model checks and Stage 5 valuation checks
* Report       the Stage 6 report text

Numbers keep the units of the stage outputs ($ in millions unless a label says otherwise).
"""

from __future__ import annotations

import dataclasses
import io
import json
import re
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from erw.domain.models import StageId
from erw.export.bank_sheets import add_bank_model, add_bank_valuation
from erw.export.model_sheets import add_linked_model
from erw.services.coverage import Company, CompletedRun

NAVY = "0E1A2B"
GOLD = "C9A227"
GREY = "F3F5F8"
INPUT_BLUE = "1D4ED8"  # blue font = hard-coded input, black = formula (banker convention)
HEAD = Font(bold=True, color="FFFFFF")
HEAD_FILL = PatternFill("solid", fgColor=NAVY)
SUB_FILL = PatternFill("solid", fgColor=GREY)
TITLE = Font(bold=True, size=14, color=NAVY)
BOLD = Font(bold=True)
INPUT = Font(color=INPUT_BLUE)
THIN = Border(bottom=Side(style="thin", color="CBD5E1"))
MONEY = "#,##0.00;[Red](#,##0.00)"
MILLIONS = "#,##0;[Red](#,##0)"
PCT = "0.0%"
DISCLAIMER = "Personal research for educational purposes only. Not investment advice."


# Characters an .xlsx (XML 1.0) cannot hold: control characters, U+FFFE/U+FFFF and lone surrogates. PDF text
# can carry them (a broken line-end hyphen reads as U+FFFE); openpyxl refuses control characters and writes
# U+FFFE into a sheet that Excel then reports as corrupt.
_NOT_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _xml_safe(v: Any) -> Any:
    """``v`` with every string in it stripped of characters an .xlsx cannot hold (dicts and lists copied)."""
    if isinstance(v, str):
        return _NOT_XML.sub("", v)
    if isinstance(v, dict):
        return {k: _xml_safe(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_xml_safe(x) for x in v]
    if isinstance(v, tuple):
        return tuple(_xml_safe(x) for x in v)
    return v


def _text(v: Any) -> Any:
    if isinstance(v, (int, float, str)) or v is None:
        return v
    return json.dumps(v, default=str)


def _title(ws: Worksheet, title: str, sub: str = "") -> int:
    ws["A1"] = title
    ws["A1"].font = TITLE
    if sub:
        ws["A2"] = sub
        ws["A2"].font = Font(italic=True, color="64748B")
    return 4


def _header(ws: Worksheet, row: int, labels: list[str]) -> None:
    for i, label in enumerate(labels, start=1):
        c = ws.cell(row=row, column=i, value=label)
        c.font, c.fill = HEAD, HEAD_FILL
        c.alignment = Alignment(vertical="center")


def _section(ws: Worksheet, row: int, label: str) -> int:
    c = ws.cell(row=row, column=1, value=label)
    c.font = Font(bold=True, color=NAVY, size=12)
    c.border = Border(bottom=Side(style="medium", color=GOLD))
    return row + 1


def _widths(ws: Worksheet, widths: dict[str, int]) -> None:
    for col, w in widths.items():
        ws.column_dimensions[col].width = w


def _number_format(value: Any, key: str = "") -> str | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    k = key.lower()
    if (
        any(t in k for t in ("margin", "growth", "rate", "wacc", "share", "weight", "beta_"))
        and abs(value) <= 2
    ):
        return PCT
    if "per_share" in k or "price" in k or "value" == k:
        return MONEY
    return MILLIONS if abs(value) >= 1000 else "#,##0.00"


# ------------------------------------------------------------------ sheets
def _cover(ws: Worksheet, co: Company, run: CompletedRun) -> None:
    view, brief = run.view, run.brief
    _title(ws, f"{co.name} ({co.ticker}) master valuation model", f"Model version v{run.model_version}")
    rows = [
        ("Company", co.name),
        ("Ticker", co.ticker),
        ("SEC CIK", co.cik),
        ("Industry", co.industry),
        ("Model version", f"v{run.model_version} of {len(co.runs)}"),
        ("Research run", run.run.title),
        ("Run id", run.run.run_id),
        ("As-of date", brief.get("as_of_date", "")),
        ("Approved", run.approved_at.strftime("%Y-%m-%d %H:%M UTC") if run.approved_at else ""),
        ("Approved by", run.approved_by),
        ("Framing", brief.get("framing", "")),
        ("Research question", brief.get("question", "")),
        ("View", view.get("rating_or_conviction", "")),
        ("Price target / value per share", view.get("price_target")),
        ("Fair value range", " - ".join(f"{x:,.2f}" for x in view.get("fair_value_range") or [])),
        ("Units", "$ in millions unless a label says otherwise"),
        ("Colour code", "Blue = input from the approved stage outputs; black = formula"),
        ("Disclaimer", view.get("disclaimer") or DISCLAIMER),
    ]
    for i, (k, v) in enumerate(rows, start=4):
        ws.cell(row=i, column=1, value=k).font = BOLD
        c = ws.cell(row=i, column=2, value=_text(v))
        c.alignment = Alignment(wrap_text=True, vertical="top")
        if isinstance(v, float):
            c.number_format = MONEY
    _widths(ws, {"A": 32, "B": 90})


def _valuation(ws: Worksheet, run: CompletedRun) -> None:
    val = run.payloads.get(StageId.VALUATION, {})
    fc = run.payloads.get(StageId.FORECAST, {})
    r = _title(ws, "Valuation", "Value per share by method and case; blended values are live formulas")

    methods = val.get("methods") or []
    cases = list(dict.fromkeys(m.get("case", "base") for m in methods))
    names = list(dict.fromkeys(m.get("method", "") for m in methods))
    r = _section(ws, r, "Method values and weights (per share)")
    _header(
        ws,
        r,
        [
            "Case",
            *[f"{n} value" for n in names],
            *[f"{n} weight" for n in names],
            "Blended value",
            "Case weight",
        ],
    )
    first = r + 1
    weights = fc.get("case_weights") or {}
    n = len(names)
    for i, case in enumerate(cases):
        row = first + i
        ws.cell(row=row, column=1, value=case).font = BOLD
        for j, name in enumerate(names):
            m: dict[str, Any] = next(
                (x for x in methods if x.get("case") == case and x.get("method") == name), {}
            )
            v = ws.cell(row=row, column=2 + j, value=m.get("value_per_share"))
            v.font, v.number_format = INPUT, MONEY
            w = ws.cell(row=row, column=2 + n + j, value=m.get("weight"))
            w.font, w.number_format = INPUT, PCT
        vals = f"{get_column_letter(2)}{row}:{get_column_letter(1 + n)}{row}"
        wts = f"{get_column_letter(2 + n)}{row}:{get_column_letter(1 + 2 * n)}{row}"
        b = ws.cell(row=row, column=2 + 2 * n, value=f"=SUMPRODUCT({vals},{wts})")
        b.number_format, b.font = MONEY, BOLD
        cw = ws.cell(row=row, column=3 + 2 * n, value=weights.get(case, 1 / max(len(cases), 1)))
        cw.font, cw.number_format = INPUT, PCT
    last = first + len(cases) - 1
    r = last + 2
    blended = get_column_letter(2 + 2 * n)
    cweight = get_column_letter(3 + 2 * n)
    price = (val.get("wacc_build") or {}).get("share_price") or {}
    price_v = price.get("value") if isinstance(price, dict) else price
    summary = [
        (
            "Probability-weighted value per share",
            f"=SUMPRODUCT({blended}{first}:{blended}{last},{cweight}{first}:{cweight}{last})",
            MONEY,
            BOLD,
        ),
        ("Share price used", price_v, MONEY, INPUT),
        ("Upside / (downside) vs price", f"=B{r}/B{r + 1}-1" if price_v else None, PCT, BOLD),
        ("Case weights sum", f"=SUM({cweight}{first}:{cweight}{last})", PCT, Font()),
    ]
    for i, (label, value, fmt, font) in enumerate(summary):
        ws.cell(row=r + i, column=1, value=label).font = BOLD
        c = ws.cell(row=r + i, column=2, value=value)
        c.number_format, c.font = fmt, font
    r += len(summary) + 1

    # a valuation that leaves the DCF out (banks, insurers) shows the cost of equity, not a WACC build,
    # reverse DCF or DCF sensitivities
    no_dcf = any(
        e.get("method") == "dcf"
        for e in ((val.get("inputs") or {}).get("method") or {}).get("excluded") or []
    )
    build = val.get("wacc_build") or {}
    if no_dcf:
        keep = (
            "risk_free",
            "equity_risk_premium",
            "beta",
            "size_premium",
            "cost_of_equity",
            "terminal_growth",
        )
        build = {k: build[k] for k in (*keep, "share_price", "diluted_shares_m") if k in build}
    r = _section(
        ws,
        r,
        "Cost of equity (each input with its source)"
        if no_dcf
        else "WACC build (each input with its source)",
    )
    _header(ws, r, ["Input", "Value", "Source"])
    for k, v in build.items():
        r += 1
        value, source = (v.get("value"), v.get("source", "")) if isinstance(v, dict) else (v, "")
        ws.cell(row=r, column=1, value=k.replace("_", " "))
        c = ws.cell(row=r, column=2, value=_text(value))
        c.number_format = _number_format(value, k) or "General"
        c.font = INPUT
        ws.cell(row=r, column=3, value=source).alignment = Alignment(wrap_text=True)
    r += 2

    rev = {} if no_dcf else val.get("reverse_dcf") or {}
    if rev:
        r = _section(ws, r, "Reverse DCF (what the price implies)")
        for k, v in rev.items():
            if isinstance(v, dict):
                for kk, vv in v.items():
                    ws.cell(row=r, column=1, value=f"{k.replace('_', ' ')} {kk}")
                    c = ws.cell(row=r, column=2, value=_text(vv))
                    c.number_format = _number_format(vv, k) or "General"
                    r += 1
            else:
                ws.cell(row=r, column=1, value=k.replace("_", " "))
                c = ws.cell(row=r, column=2, value=_text(v))
                c.number_format = _number_format(v, k) or "General"
                c.alignment = Alignment(wrap_text=True)
                r += 1
        r += 1

    for name, grid in ({} if no_dcf else val.get("sensitivities") or {}).items():
        if not isinstance(grid, dict) or not grid:
            continue
        r = _section(ws, r, f"Sensitivity: {name.replace('_', ' ')}")
        cols = list(next(iter(grid.values())).keys()) if isinstance(next(iter(grid.values())), dict) else []
        _header(ws, r, ["", *cols])
        for rk, row_vals in grid.items():
            r += 1
            ws.cell(row=r, column=1, value=rk).font = BOLD
            for j, ck in enumerate(cols):
                c = ws.cell(row=r, column=2 + j, value=(row_vals or {}).get(ck))
                c.number_format = MONEY
        r += 2

    ff = val.get("football_field") or []
    if ff:
        r = _section(ws, r, "Football field (per share)")
        _header(ws, r, ["Case", "Low", "High", "Blended"])
        for f in ff:
            r += 1
            ws.cell(row=r, column=1, value=f.get("case"))
            for j, k in enumerate(("low", "high", "blended")):
                c = ws.cell(row=r, column=2 + j, value=f.get(k))
                c.number_format = MONEY
    _widths(ws, {"A": 42, "B": 18, "C": 18, "D": 18, "E": 18, "F": 18, "G": 18})
    ws.column_dimensions["C"].width = 70 if not names else 18


def _forecast(ws: Worksheet, run: CompletedRun) -> None:
    fc = run.payloads.get(StageId.FORECAST, {})
    r = _title(ws, "Forecast", "Statements per case ($ in millions)")
    for case, years in (fc.get("statements") or {}).items():
        if isinstance(years, dict) and years.get("model") == "linked-v1":
            r = _linked_values(ws, r, case, years)
            continue
        if not isinstance(years, dict) or not years:
            continue
        r = _section(ws, r, f"{case.title()} case")
        cols = list(years.keys())
        _header(ws, r, ["Line item", *cols])
        items = list(dict.fromkeys(k for y in years.values() if isinstance(y, dict) for k in y))
        for item in items:
            r += 1
            ws.cell(row=r, column=1, value=item.replace("_", " "))
            for j, y in enumerate(cols):
                v = (years[y] or {}).get(item)
                c = ws.cell(row=r, column=2 + j, value=_text(v))
                c.number_format = _number_format(v, item) or "General"
        r += 2
    notes = fc.get("schedules") or {}
    if notes:
        r = _section(ws, r, "Schedules and notes")
        for k, v in notes.items():
            ws.cell(row=r, column=1, value=k)
            ws.cell(row=r, column=2, value=_text(v)).alignment = Alignment(wrap_text=True)
            r += 1
    _widths(ws, {"A": 30, **{get_column_letter(i): 16 for i in range(2, 12)}})


def _linked_values(ws: Worksheet, r: int, case: str, st: dict[str, Any]) -> int:
    """One case of the linked model as values: income statement, balance sheet, cash flow."""
    r = _section(ws, r, f"{case.title()} case")
    _header(ws, r, ["Line item", *st.get("periods", [])])
    for title, key in (
        ("Income statement", "income_statement"),
        ("Balance sheet", "balance_sheet"),
        ("Cash flow", "cash_flow"),
    ):
        r += 1
        ws.cell(row=r, column=1, value=title).font = BOLD
        for item, vals in (st.get(key) or {}).items():
            if not vals or all(v is None for v in vals):
                continue
            r += 1
            ws.cell(row=r, column=1, value=item.replace("_", " "))
            for j, v in enumerate(vals):
                c = ws.cell(row=r, column=2 + j, value=v)
                c.number_format = "#,##0.00" if item in ("eps_diluted", "dps") else MILLIONS
    r += 1
    ws.cell(row=r, column=1, value="unlevered free cash flow").font = BOLD
    for j, v in enumerate(st.get("unlevered_fcf") or []):
        ws.cell(row=r, column=2 + j, value=v).number_format = MILLIONS
    return r + 2


def _assumptions(ws: Worksheet, run: CompletedRun) -> None:
    fc = run.payloads.get(StageId.FORECAST, {})
    rows = fc.get("assumptions") or []
    r = _title(ws, "Assumptions", "Driver values per case; outliers need a written justification")
    years = list(dict.fromkeys(y for a in rows for y in (a.get("values") or {})))
    _header(ws, r, ["Driver", "Case", *years, "Rationale", "Outlier", "Justification"])
    for a in rows:
        r += 1
        ws.cell(row=r, column=1, value=a.get("driver"))
        ws.cell(row=r, column=2, value=a.get("case"))
        for j, y in enumerate(years):
            v = (a.get("values") or {}).get(y)
            c = ws.cell(row=r, column=3 + j, value=v)
            c.font = INPUT
            c.number_format = PCT if isinstance(v, (int, float)) and abs(v) <= 2 else "#,##0.00"
        base = 3 + len(years)
        ws.cell(row=r, column=base, value=a.get("rationale", "")).alignment = Alignment(wrap_text=True)
        ws.cell(row=r, column=base + 1, value="yes" if a.get("is_outlier") else "")
        ws.cell(row=r, column=base + 2, value=a.get("outlier_justification", "")).alignment = Alignment(
            wrap_text=True
        )
    from erw.engine import shocks

    built = [(c, s, e) for c in shocks.CASES for s in shocks.summary(fc, c) for e in s["effects"]]
    if built:
        r += 2
        r = _section(ws, r, "Risks behind the upside and downside (their rows above follow from these)")
        _header(ws, r, ["Risk", "Case", "Size", "Effect, and where the size comes from"])
        for case, s, e in built:
            r += 1
            ws.cell(row=r, column=1, value=_text(s["label"]))
            ws.cell(row=r, column=2, value=case)
            c = ws.cell(row=r, column=3, value=e["size"])
            c.font, c.number_format = INPUT, "0.00%"
            ws.cell(row=r, column=4, value=_text(f"{e['text']}. {e['source']} {e['note']}".strip()))
    gt = fc.get("guidance_track") or []
    if gt:
        r += 2
        r = _section(ws, r, "Guidance tracked")
        keys = list(dict.fromkeys(k for g in gt for k in g))
        _header(ws, r, keys)
        for g in gt:
            r += 1
            for j, k in enumerate(keys):
                ws.cell(row=r, column=1 + j, value=_text(g.get(k)))
    _widths(ws, {"A": 26, "B": 11, **{get_column_letter(i): 11 for i in range(3, 3 + len(years))}})
    ws.column_dimensions[get_column_letter(3 + len(years))].width = 60
    ws.column_dimensions[get_column_letter(5 + len(years))].width = 50


def _history(ws: Worksheet, run: CompletedRun) -> None:
    h = run.payloads.get(StageId.HISTORY, {})
    r = _title(ws, "History", "Approved reported facts; only approved facts enter the model")
    from erw.ingest import share_splits

    split_note = share_splits.note(h.get("share_basis"))
    if split_note:
        ws.cell(row=r, column=1, value=split_note + " " + share_splits.limits())
        r += 2
    _header(
        ws, r, ["Line item", "Period", "Value", "Unit", "Scale", "Status", "Source", "As filed", "Adjustment"]
    )
    for f in h.get("facts") or []:
        r += 1
        if f.get("reported_value") is not None:
            ws.cell(row=r, column=8, value=f.get("reported_value"))
            ws.cell(row=r, column=9, value=str((f.get("adjustment") or {}).get("reason") or ""))
        ws.cell(row=r, column=1, value=f.get("line_item"))
        ws.cell(row=r, column=2, value=f.get("period"))
        c = ws.cell(row=r, column=3, value=f.get("value"))
        c.number_format = (
            MILLIONS if isinstance(f.get("value"), (int, float)) and abs(f["value"]) >= 1000 else "#,##0.00"
        )
        ws.cell(row=r, column=4, value=f.get("unit"))
        ws.cell(row=r, column=5, value=f.get("scale"))
        ws.cell(row=r, column=6, value=f.get("status"))
        ws.cell(row=r, column=7, value=f.get("source"))
    flags = h.get("flags") or []
    if flags:
        r += 2
        r = _section(ws, r, "Flags (earnings quality and unusual items)")
        _header(ws, r, ["Flag", "Severity", "Status", "Source"])
        for f in flags:
            r += 1
            for j, k in enumerate(("title", "severity", "status", "source")):
                ws.cell(row=r, column=1 + j, value=f.get(k)).alignment = Alignment(
                    wrap_text=True, vertical="top"
                )
    ratios = h.get("ratios") or {}
    if ratios:
        r += 2
        r = _section(ws, r, "Ratios")
        for k, v in ratios.items():
            ws.cell(row=r, column=1, value=k.replace("_", " "))
            if isinstance(v, dict):
                for j, (kk, vv) in enumerate(v.items()):
                    ws.cell(row=r, column=2 + 2 * j, value=kk)
                    c = ws.cell(row=r, column=3 + 2 * j, value=vv)
                    c.number_format = _number_format(vv, k) or "General"
            else:
                c = ws.cell(row=r, column=2, value=v)
                c.number_format = _number_format(v, k) or "General"
            r += 1
    _widths(ws, {"A": 46, "B": 24, "C": 16, "D": 8, "E": 12, "F": 11, "G": 110})


def _checks(ws: Worksheet, run: CompletedRun) -> None:
    fc = run.payloads.get(StageId.FORECAST, {})
    val = run.payloads.get(StageId.VALUATION, {})
    r = _title(ws, "Checks", "Model checks (Stage 4) and valuation checks (Stage 5)")
    _header(ws, r, ["Stage", "Check", "Status", "Detail"])
    for name, ok in (fc.get("model_checks") or {}).items():
        r += 1
        ws.cell(row=r, column=1, value="Forecast")
        ws.cell(row=r, column=2, value=name)
        ws.cell(row=r, column=3, value="pass" if ok else "fail").font = Font(
            bold=True, color="0F7B5F" if ok else "B42318"
        )
    for c in val.get("checks") or []:
        r += 1
        ws.cell(row=r, column=1, value="Valuation")
        ws.cell(row=r, column=2, value=c.get("name"))
        status = c.get("status", "")
        ws.cell(row=r, column=3, value=status).font = Font(
            bold=True, color={"pass": "0F7B5F", "fail": "B42318"}.get(status, "B45309")
        )
        ws.cell(row=r, column=4, value=c.get("detail", "")).alignment = Alignment(wrap_text=True)
    _widths(ws, {"A": 12, "B": 70, "C": 10, "D": 90})


# ------------------------------------------------------------------ sources (trace a number)
def _sources(ws: Worksheet, run: CompletedRun, decisions: Any = None) -> None:
    """Where the model's figures come from: every reported figure with its filing, XBRL tag and link, the
    key forecast lines with their formula and drivers, the valuation inputs with their sources, and the
    analyst's decision on each (erw.services.trace). A figure with no source says so."""
    from erw.services import trace

    inherited = {stage.key: payload for stage, payload in run.payloads.items()}
    r = _title(
        ws,
        "Sources",
        "Where each figure comes from: filing and XBRL tag, the formula and drivers, the analyst's decision",
    )
    try:
        rows = trace.source_rows(inherited, decisions if decisions is not None else trace.NO_RECORDS)
    except Exception as exc:  # noqa: BLE001 - said on the sheet; the rest of the workbook is unaffected
        ws.cell(row=r, column=1, value=f"The sources could not be listed ({type(exc).__name__}: {exc}).")
        return
    _header(ws, r, rows[0])
    for row in rows[1:]:
        r += 1
        for c, value in enumerate(row, start=1):
            cell = ws.cell(row=r, column=c, value=value)
            if c == 7 and value:
                cell.hyperlink = value
                cell.font = Font(color=INPUT_BLUE, underline="single")
            elif c in (5, 6):
                cell.alignment = Alignment(wrap_text=True, vertical="top")
        if not row[4]:  # no source: marked
            ws.cell(row=r, column=5, value="NO TRACEABLE SOURCE").font = Font(bold=True, color="B42318")
    _widths(ws, {"A": 16, "B": 30, "C": 10, "D": 14, "E": 60, "F": 70, "G": 50, "H": 42})


# ------------------------------------------------------------------ estimate changes
def estimate_table_for(co: Company, run: CompletedRun, session_factory: Any) -> Any:
    """The estimate-changes table for a completed run (erw.engine.estimate_changes.Table), or the error
    text when the earlier versions or the Street data could not be read (never an empty "first version")."""
    from erw.engine import estimate_changes as ec
    from erw.services import estimate_history, street

    try:
        history = estimate_history.history_for(session_factory, co.ticker, None)
        history["current"] = [
            run.output_ids.get(StageId.FORECAST, ""),
            run.output_ids.get(StageId.VALUATION, ""),
        ]
        sd = street.load(co.ticker, run.run.run_id)
        return ec.table_from_history(
            history,
            run.payloads.get(StageId.FORECAST, {}),
            run.payloads.get(StageId.VALUATION, {}),
            street_rows=list(sd.rows),
            views=list(sd.views),
            financial=ec.is_financial(run.payloads.get(StageId.BUSINESS, {})),
        )
    except Exception as exc:  # noqa: BLE001 - reported on the sheet, never guessed around
        return f"{type(exc).__name__}: {exc}"


def _diff_formula(new: str, old: str, unit: str) -> str:
    """Live change formula: percentage points for margins, % for money and per-share lines."""
    return f"={new}-{old}" if unit == "pct" else f'=IF({old}=0,"",{new}/{old}-1)'


def _estimate_changes(ws: Worksheet, table: Any) -> None:
    from erw.engine import estimate_changes as ec

    r = _title(
        ws, "Estimate changes", "Our approved estimates: new vs previous approved version, and vs consensus"
    )
    if isinstance(table, str):
        ws.cell(
            row=r, column=1, value=f"Earlier estimates could not be read ({table}); no changes are shown."
        )
        ws.column_dimensions["A"].width = 110
        return
    if table is None or not table.rows:
        ws.cell(row=r, column=1, value="No linked-model forecast: no headline estimates to compare.")
        return
    cols = ["Line", "Period", "New"]
    if not table.first:
        cols += ["Previous", "Change"]
    if table.has_base:
        cols += ["Baseline", "vs baseline"]
    cols += ["Consensus", "n", "vs consensus", "Consensus source"]
    _header(ws, r, cols)
    fmt = {"usd_m": MILLIONS, "usd": MONEY, "pct": PCT}
    for row in table.rows:
        r += 1
        c = {name: get_column_letter(i) for i, name in enumerate(cols, start=1)}
        vals: dict[str, Any] = {
            "Line": ec.row_label(row),
            "Period": row.period,
            "New": row.new,
            "Previous": row.prev,
            "Baseline": row.base,
            "Consensus": row.street,
            "n": row.street_n or None,
            "Consensus source": row.street_source,
        }
        for name, other in (
            ("Change", "Previous"),
            ("vs baseline", "Baseline"),
            ("vs consensus", "Consensus"),
        ):
            if other in c and vals.get(other) is not None and row.new is not None:
                vals[name] = _diff_formula(f"{c['New']}{r}", f"{c[other]}{r}", row.unit)
        for name in cols:
            cell = ws.cell(row=r, column=cols.index(name) + 1, value=_text(vals.get(name)))
            if name in ("New", "Previous", "Baseline", "Consensus"):
                cell.number_format = fmt[row.unit]
                if name == "New":
                    cell.font = BOLD
            elif name in ("Change", "vs baseline", "vs consensus"):
                cell.number_format = "+0.0%;-0.0%" if row.unit != "pct" else "+0.00%;-0.00%"
    r += 2
    notes = list(table.notes)
    if table.prev_label:
        notes.append(f"Previous: {table.prev_label}.")
    if table.base_label:
        notes.append(f"Baseline: {table.base_label}.")
    notes += [f"Left out: {name}, {why}." for name, why in table.left_out]
    notes.append("Margin changes are in percentage points (0.50% = 50 bp); other changes in %.")
    for n in notes:
        ws.cell(row=r, column=1, value=_text(n)).font = Font(italic=True, color="64748B")
        r += 1
    _widths(
        ws, {"A": 34, "B": 10, "C": 12, "D": 12, "E": 12, "F": 12, "G": 12, "H": 12, "I": 8, "J": 14, "K": 30}
    )


def _report(ws: Worksheet, run: CompletedRun) -> None:
    doc = run.view.get("report_doc") or ""
    _title(ws, "Report", f"Stage 6 report, approved {run.approved_at:%Y-%m-%d}" if run.approved_at else "")
    for i, line in enumerate(doc.splitlines(), start=4):
        c = ws.cell(row=i, column=1, value=line)
        c.alignment = Alignment(wrap_text=True, vertical="top")
        if line.startswith("#"):
            c.font = Font(bold=True, size=12, color=NAVY)
    ws.column_dimensions["A"].width = 130


def master_model_xlsx(
    co: Company, run: CompletedRun | None = None, estimates: Any = None, decisions: Any = None
) -> bytes:
    """Workbook bytes for a company's master model (latest completed run by default). ``estimates``: the
    run's estimate-changes table or the error that stopped it loading (:func:`estimate_table_for`);
    None leaves the sheet out. ``decisions``: the run's accepted proposals
    (erw.services.trace.decisions_for_run) for the "Sources" sheet's decision column; None says "not
    loaded" there."""
    run = run or co.master
    run = dataclasses.replace(run, payloads=_xml_safe(run.payloads))  # text read from PDFs can break the file
    wb = Workbook()
    ws = wb.active
    ws.title = "Cover"
    _cover(ws, co, run)
    for name, build in (
        ("Valuation", _valuation),
        ("Forecast", _forecast),
        ("Assumptions", _assumptions),
        ("History", _history),
        ("Checks", _checks),
        ("Report", _report),
    ):
        build(wb.create_sheet(name), run)
    _sources(wb.create_sheet("Sources"), run, decisions)
    if estimates is not None:
        ws_e = wb.create_sheet("Estimate changes")
        _estimate_changes(ws_e, estimates)
        wb.move_sheet(
            "Estimate changes",
            offset=wb.sheetnames.index("Forecast") + 1 - wb.sheetnames.index("Estimate changes"),
        )
    # the linked model with live formulas, after Valuation (a bank: the bank template's sheets)
    fc = run.payloads.get(StageId.FORECAST, {})
    model_sheets: tuple[str, ...] = ()
    if add_linked_model(wb, fc):
        model_sheets = ("Inputs", "IS", "BS", "CF", "Schedules")
    elif add_bank_model(wb, fc):
        model_sheets = ("Inputs", "IS", "BS", "Capital")
        if add_bank_valuation(wb, fc, run.payloads.get(StageId.VALUATION, {})):
            model_sheets = ("Bank valuation", *model_sheets)
    from erw.export.industrial_sheets import SHEET as ORDER_BOOK
    from erw.export.industrial_sheets import add_order_book

    if add_order_book(wb, fc):  # orders and backlog, where the base year carries them
        model_sheets = (*model_sheets, ORDER_BOOK)
    for i, name in enumerate(model_sheets):
        wb.move_sheet(name, offset=wb.sheetnames.index("Valuation") + 1 + i - wb.sheetnames.index(name))
    for sheet in wb.worksheets:
        if sheet.title in model_sheets:
            sheet.sheet_view.showGridLines = False
            continue
        sheet.sheet_view.showGridLines = False
        sheet.freeze_panes = "A4" if sheet.title != "Cover" else None
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def model_filename(co: Company, run: CompletedRun) -> str:
    date = f"{run.approved_at:%Y-%m-%d}" if run.approved_at else "draft"
    return f"{co.ticker}_master_model_v{run.model_version}_{date}.xlsx"


def report_markdown(co: Company, run: CompletedRun, header: bool = True) -> str:
    """The Stage 6 report as Markdown, with a visible provenance line and the disclaimer."""
    view = run.view
    meta = (
        f"*{co.name} ({co.ticker}) research report · model v{run.model_version} · completed "
        f"{run.approved_at:%Y-%m-%d} · approved by {run.approved_by or '-'}*\n\n"
        if header and run.approved_at
        else ""
    )
    doc = view.get("report_doc") or f"# {co.name} ({co.ticker})\n\n{view.get('variant_view', '')}"
    if view.get("exhibits") and view.get("sections"):  # exhibits as Markdown tables / chart notes
        from erw.exhibits import data as exdata
        from erw.exhibits import report as exr

        inherited = {s.key: p for s, p in run.payloads.items() if p}
        d = exdata.gather(inherited, view, **exdata.load_context(co.ticker, run.run.run_id))
        doc = exr.markdown(view, d)
    disclaimer = view.get("disclaimer") or DISCLAIMER
    return f"{meta}{doc.rstrip()}\n\n---\n\n*{disclaimer}*\n"


def report_filename(co: Company, run: CompletedRun) -> str:
    date = f"{run.approved_at:%Y-%m-%d}" if run.approved_at else "draft"
    return f"{co.ticker}_research_report_{date}_v{run.model_version}.md"
