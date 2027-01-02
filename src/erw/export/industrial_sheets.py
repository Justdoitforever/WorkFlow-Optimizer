"""The "Order book" sheet of the Excel model, for a company whose Stage 4 base year carries orders and
backlog (``schedules.base.industrial``, erw.engine.industrial). Live formulas: orders = revenue + change in
backlog, book-to-bill = orders / revenue, share delivered = revenue / (opening backlog + orders); in the
forecast years revenue is linked to the income statement sheet and the backlog follows from the share
delivered, which is an input held at the base year's (change it to see the backlog a view implies).
"""

from __future__ import annotations

from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from erw.export.model_sheets import BOLD, INPUT, INPUT_FILL, KEY_COL, MILLIONS, NAVY, PCT

SHEET = "Order book"
RATIO = "0.00"
ROWS = {"revenue": 4, "backlog": 5, "orders": 6, "book_to_bill": 7, "conversion": 8}


def _revenue_row(wb: Workbook) -> int | None:
    """The row of the revenue line on the linked model's income statement sheet (found by its line key)."""
    if "IS" not in wb.sheetnames:
        return None
    ws = wb["IS"]
    for r in range(1, ws.max_row + 1):
        if ws.cell(row=r, column=KEY_COL).value == "revenue":
            return r
    return None


def add_order_book(wb: Workbook, forecast: dict[str, Any], case: str = "base") -> bool:
    """Add the sheet; False (and nothing added) when the forecast has no backlog history to show."""
    base = (forecast.get("schedules") or {}).get("base") or {}
    ob = base.get("industrial") if isinstance(base.get("industrial"), dict) else None
    if not ob or len(ob.get("backlog") or {}) < 2:
        return False
    years = sorted(y for y in ob["backlog"] if y in (ob.get("revenue") or {}))
    st = (forecast.get("statements") or {}).get(case) or {}
    periods = [str(p) for p in st.get("periods") or []]
    ahead = periods[1:] if periods and years and periods[0][:6] == years[-1] else []
    if len(years) < 2:
        return False
    rev_fc = list((st.get("income_statement") or {}).get("revenue") or [])[1:]
    ws = wb.create_sheet(SHEET)
    ws["A1"] = f"Order book: {ob.get('label') or 'backlog'}"
    ws["A1"].font = Font(bold=True, size=14, color=NAVY)
    ws["A2"] = (
        "$ millions; blue = input or reported figure, black = formula. Forecast years: revenue from the "
        "income statement; backlog from the share delivered."
    )
    ws["A2"].font = Font(italic=True, color="64748B")
    ws.cell(row=3, column=1, value="Line").font = BOLD
    labels = {
        "revenue": "Revenue",
        "backlog": f"Year-end backlog ({ob.get('label') or 'backlog'})",
        "orders": "Orders"
        + ("" if ob.get("orders_source") != "implied" else " (revenue + change in backlog)"),
        "book_to_bill": "Book-to-bill (orders / revenue)",
        "conversion": "Share delivered (revenue / (opening backlog + orders))",
    }
    for key, r in ROWS.items():
        ws.cell(row=r, column=1, value=labels[key])
        ws.cell(row=r, column=KEY_COL, value=key)
    ws.column_dimensions["A"].width = 58
    ws.column_dimensions[get_column_letter(KEY_COL)].hidden = True
    is_row = _revenue_row(wb)
    implied = ob.get("orders_source") == "implied"
    n = len(years)
    for i, label in enumerate(years + ahead):
        col, prev = get_column_letter(2 + i), get_column_letter(1 + i)
        ws.column_dimensions[col].width = 14
        ws[f"{col}3"] = label
        ws[f"{col}3"].font = BOLD
        rev, back, orders = (f"{col}{ROWS[k]}" for k in ("revenue", "backlog", "orders"))
        conv = f"{col}{ROWS['conversion']}"
        if i < n:  # reported years
            for key, cell in (("revenue", rev), ("backlog", back)):
                ws[cell] = ob[key][label]
                ws[cell].font, ws[cell].fill, ws[cell].number_format = INPUT, INPUT_FILL, MILLIONS
            if i == 0:
                continue  # the first year has no opening backlog: no orders to read
            if implied or label not in ob["orders"]:
                ws[orders] = f"={rev}+{back}-{prev}{ROWS['backlog']}"
            else:
                ws[orders] = ob["orders"][label]
                ws[orders].font, ws[orders].fill = INPUT, INPUT_FILL
            ws[conv] = f'=IF({prev}{ROWS["backlog"]}+{orders}=0,"",{rev}/({prev}{ROWS["backlog"]}+{orders}))'
        else:  # forecast years
            j = i - n
            if is_row is not None:  # the linked model's own revenue cell
                ws[rev] = f"=IS!{get_column_letter(3 + j)}{is_row}"
            else:
                ws[rev] = rev_fc[j] if j < len(rev_fc) else None
                ws[rev].font = INPUT
            ws[conv] = f"={prev}{ROWS['conversion']}"  # held: overwrite to test another delivery share
            ws[conv].font, ws[conv].fill = INPUT, INPUT_FILL
            ws[back] = f'=IF({conv}=0,"",{rev}*(1-{conv})/{conv})'
            ws[orders] = f"={rev}+{back}-{prev}{ROWS['backlog']}"
        ws[f"{col}{ROWS['book_to_bill']}"] = f'=IF({rev}=0,"",{orders}/{rev})'
        for key, fmt in (("revenue", MILLIONS), ("backlog", MILLIONS), ("orders", MILLIONS)):
            ws[f"{col}{ROWS[key]}"].number_format = fmt
        ws[f"{col}{ROWS['book_to_bill']}"].number_format = RATIO
        ws[conv].number_format = PCT
    r = max(ROWS.values()) + 2
    notes = []
    if ob.get("due_share") is not None:
        notes.append(
            f"Due within {ob.get('due_months')} months of {ob.get('due_end')}: {float(ob['due_share']):.0%} "
            "of the backlog (annual report)."
        )
    if ob.get("cover") is not None:
        notes.append(f"Backlog at {years[-1]} is {float(ob['cover']):.0%} of the year's revenue.")
    notes += [str(x) + "." for x in ob.get("not_reported") or []]
    if ob.get("source"):
        notes.append(f"Backlog source: {ob['source']}")
    for text in notes:
        ws.cell(row=r, column=1, value=text).font = Font(italic=True, color="64748B")
        r += 1
    ws.freeze_panes = "B4"
    ws.sheet_view.showGridLines = False
    return True
