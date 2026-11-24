"""Three financial statements from Stage 3 facts, plus the trend transforms an analyst uses.

Reads the facts in a Stage 3 payload in either shape seen in this app:

* EDGAR agent facts: ``line_item`` keys (``revenue``) with periods ``FY 2025-01-27..2026-01-25``,
  ``3M ..``, ``6M ..``/``9M ..`` (10-Q cash flows are year-to-date) and ``at 2026-01-25``;
* hand-entered facts: labels (``Revenue``) with periods ``FY26``, ``Q2 FY27`` and ``FY26 end (2026-01-25)``.

Money in $ millions, shares in millions, EPS in $. Rows follow a standard statement order; subtotals and
ratios that a filing does not report are derived (and marked as derived) from the reported rows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from erw.engine.history import _millions

# --------------------------------------------------------------------------------------------- rows
# style: item | subtotal | ratio | per_share | shares | memo ;  sign -1 = an outflow shown in brackets


@dataclass(frozen=True)
class RowDef:
    key: str
    label: str
    style: str = "item"
    sign: int = 1


INCOME = [
    RowDef("revenue", "Revenue", "subtotal"),
    RowDef("cogs", "Cost of revenue", sign=-1),
    RowDef("gross_profit", "Gross profit", "subtotal"),
    RowDef("gross_margin", "Gross margin", "ratio"),
    RowDef("rd", "Research and development", sign=-1),
    RowDef("sga", "Selling, general and administrative", sign=-1),
    RowDef("total_opex", "Total operating expenses", sign=-1),
    RowDef("operating_income", "Operating income", "subtotal"),
    RowDef("operating_margin", "Operating margin", "ratio"),
    RowDef("interest_expense", "Interest expense", sign=-1),
    RowDef("other_income", "Other income / (expense), net"),
    RowDef("pretax_income", "Pre-tax income", "subtotal"),
    RowDef("income_tax", "Income tax expense", sign=-1),
    RowDef("tax_rate", "Effective tax rate", "ratio"),
    RowDef("net_income", "Net income", "subtotal"),
    RowDef("net_margin", "Net margin", "ratio"),
    RowDef("eps_diluted", "Diluted EPS ($)", "per_share"),
    RowDef("diluted_shares", "Diluted shares (millions)", "shares"),
]
BALANCE = [
    RowDef("cash", "Cash and equivalents"),
    RowDef("securities", "Marketable securities"),
    RowDef("receivables", "Accounts receivable"),
    RowDef("inventory", "Inventory"),
    RowDef("current_assets", "Total current assets", "subtotal"),
    RowDef("ppe", "Property, plant and equipment, net"),
    RowDef("goodwill", "Goodwill"),
    RowDef("intangibles", "Intangible assets, net"),
    RowDef("equity_investments", "Equity investments"),
    RowDef("total_assets", "Total assets", "subtotal"),
    RowDef("payables", "Accounts payable"),
    RowDef("current_debt", "Current portion of debt"),
    RowDef("current_liabilities", "Total current liabilities", "subtotal"),
    RowDef("long_term_debt", "Long-term debt"),
    RowDef("debt", "Total debt", "memo"),
    RowDef("total_liabilities", "Total liabilities", "subtotal"),
    RowDef("equity", "Shareholders' equity", "subtotal"),
    RowDef("liabilities_and_equity", "Total liabilities and equity", "subtotal"),
    RowDef("net_cash", "Net cash / (net debt)", "memo"),
]
CASH_FLOW = [
    RowDef("cf_net_income", "Net income"),
    RowDef("da", "Depreciation and amortization"),
    RowDef("sbc", "Stock-based compensation"),
    RowDef("wc_other", "Working capital and other"),
    RowDef("cfo", "Cash from operations", "subtotal"),
    RowDef("capex", "Capital expenditure", sign=-1),
    RowDef("fcf", "Free cash flow", "subtotal"),
    RowDef("fcf_margin", "FCF margin", "ratio"),
    RowDef("fcf_conversion", "FCF / net income", "ratio"),
    RowDef("cfi", "Cash from investing"),
    RowDef("buybacks", "Share repurchases", sign=-1),
    RowDef("dividends", "Dividends paid", sign=-1),
    RowDef("cff", "Cash from financing"),
]
SEGMENTS: list[RowDef] = []  # company lines only: segment revenue, KPIs (store count, comps, CET1 ...)
STATEMENTS: dict[str, tuple[str, list[RowDef]]] = {
    "income": ("Income statement", INCOME),
    "balance": ("Balance sheet", BALANCE),
    "cash_flow": ("Cash flow statement", CASH_FLOW),
    "segments": ("Segments & KPIs", SEGMENTS),
}
ROWS: dict[str, RowDef] = {r.key: r for _, rows in STATEMENTS.values() for r in rows}
STOCK_KEYS = {r.key for r in BALANCE}

# labels used by hand-entered facts -> keys (lower case)
ALIASES = {
    "revenue": "revenue",
    "revenues": "revenue",
    "cost of revenue": "cogs",
    "gross profit": "gross_profit",
    "r&d expense": "rd",
    "research and development": "rd",
    "sg&a expense": "sga",
    "operating income": "operating_income",
    "pre-tax income": "pretax_income",
    "income tax expense": "income_tax",
    "net income": "net_income",
    "diluted eps": "eps_diluted",
    "cash from operations": "cfo",
    "capital expenditure": "capex",
    "stock-based compensation": "sbc",
    "depreciation & amortization": "da",
    "depreciation and amortization": "da",
    "share repurchases": "buybacks",
    "dividends paid": "dividends",
    "total assets": "total_assets",
    "total liabilities": "total_liabilities",
    "shareholders' equity": "equity",
    "cash and cash equivalents": "cash",
    "cash and equivalents": "cash",
    "marketable debt securities (current)": "securities",
    "accounts receivable": "receivables",
    "inventory": "inventory",
    "accounts payable": "payables",
    "total debt": "debt",
    "equity securities, fair value": "equity_investments",
    "equity securities, no readily determinable fv": "equity_investments",
    "diluted shares (weighted)": "diluted_shares",
}
# keys that several facts add up into (e.g. listed + private equity investments)
SUMMED = {"equity_investments"}


def item_key(line_item: str) -> str:
    s = (line_item or "").strip()
    if s in ROWS or s in ("pretax_income",):
        return s
    return ALIASES.get(s.lower(), s.lower().replace(" ", "_"))


# ------------------------------------------------------------------------------------------ periods
FY_DATED = re.compile(r"^FY\s+(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$")
Q_DATED = re.compile(r"^3M\s+(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$")
YTD_DATED = re.compile(r"^([69])M\s+(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$")
AT_DATED = re.compile(r"^at\s+(\d{4}-\d{2}-\d{2})$")
FY_LABEL = re.compile(r"^FY\s?(\d{2}|\d{4})$")
Q_LABEL = re.compile(r"^Q([1-4])\s+FY\s?(\d{2}|\d{4})$")
INST_LABEL = re.compile(r"^(FY\s?\d{2,4}|Q[1-4]\s+FY\s?\d{2,4})\s+end\s*\((\d{4}-\d{2}-\d{2})\)$")


def _year(s: str) -> int:
    return int(s) + 2000 if len(s) == 2 else int(s)


@dataclass(frozen=True)
class Parsed:
    kind: str  # FY | Q | YTD | I
    end: str | None = None
    fy: int | None = None
    q: int | None = None
    months: int | None = None  # YTD length


def parse_period(period: str) -> Parsed | None:
    p = (period or "").strip()
    if m := FY_DATED.match(p):
        return Parsed("FY", end=m.group(2))
    if m := Q_DATED.match(p):
        return Parsed("Q", end=m.group(2))
    if m := YTD_DATED.match(p):
        return Parsed("YTD", end=m.group(3), months=int(m.group(1)))
    if m := AT_DATED.match(p):
        return Parsed("I", end=m.group(1))
    if m := INST_LABEL.match(p):
        inner = parse_period(m.group(1))
        return Parsed("I", end=m.group(2), fy=inner.fy if inner else None, q=inner.q if inner else None)
    if m := FY_LABEL.match(p):
        return Parsed("FY", fy=_year(m.group(1)))
    if m := Q_LABEL.match(p):
        return Parsed("Q", fy=_year(m.group(2)), q=int(m.group(1)))
    return None


@dataclass(frozen=True)
class Column:
    kind: str  # FY | Q | LTM
    fy: int
    q: int = 0
    end: str = ""

    @property
    def key(self) -> tuple[str, int, int]:
        return (self.kind, self.fy, self.q)

    @property
    def label(self) -> str:
        if self.kind == "FY":
            return f"FY{self.fy}"
        if self.kind == "Q":
            return f"Q{self.q} FY{self.fy}"
        return "LTM"

    @property
    def sub(self) -> str:
        if not self.end:
            return ""
        d = date.fromisoformat(self.end)
        return f"{'to ' if self.kind == 'LTM' else ''}{d:%d %b %Y}"


# --------------------------------------------------------------------------------------------- cells
@dataclass
class Cell:
    value: float
    source: str = ""
    status: str = "approved"
    derived: bool = False
    ytd: int | None = None  # months, for 10-Q cash-flow figures that are year to date
    note: str = ""

    @property
    def url(self) -> str:
        return source_url(self.source)


URL_RE = re.compile(r"(https?://\S+|(?:www\.)?(?:data\.)?sec\.gov/\S+)")


def source_url(source: str) -> str:
    m = URL_RE.search(source or "")
    if not m:
        return ""
    u = m.group(1).rstrip(").,;")
    return u if u.startswith("http") else f"https://{u}"


@dataclass
class Row:
    key: str
    label: str
    style: str
    sign: int
    cells: dict[tuple[str, int, int], Cell] = field(default_factory=dict)
    depth: int = 0  # indent under its parent line (company lines)
    custom: bool = False  # a company / analyst line, not one of the standard template rows

    def value(self, col: Column) -> float | None:
        c = self.cells.get(col.key)
        return c.value if c else None


@dataclass
class Statement:
    key: str
    title: str
    columns: list[Column]
    rows: list[Row]

    def row(self, key: str) -> Row | None:
        return next((r for r in self.rows if r.key == key), None)


# ------------------------------------------------------------------------------------------ builder
def _fiscal_position(end: str, fy_ends: list[str]) -> tuple[int, int]:
    """(fiscal year, quarter) of a quarter or balance date, from the company's fiscal year ends."""
    d = date.fromisoformat(end)
    known = sorted(date.fromisoformat(e) for e in fy_ends)
    if not known:
        return d.year, (d.month - 1) // 3 + 1
    # extend the fiscal calendar a year either side
    ends = [known[0] - timedelta(days=364), *known, known[-1] + timedelta(days=364)]
    for e in ends:
        if d <= e + timedelta(days=10):
            prior = e - timedelta(days=364)
            q = max(1, min(4, round((d - prior).days / 91.3)))
            return e.year, q
    return d.year + 1, 1


@dataclass
class _Fact:
    key: str
    parsed: Parsed
    cell: Cell


# ------------------------------------------------------------------------------------------- layout
STYLES = {"item", "subtotal", "ratio", "per_share", "shares", "memo", "heading"}


@dataclass
class Layout:
    """Which rows each statement shows, in what order: the standard template plus company lines.

    Company lines come from two places. A fact can describe its own line (``line_label``,
    ``statement``, ``parent``, ``style``, ``kind``), so an imported or filing line shows as soon as its
    facts are accepted. The payload's ``lines`` list holds the analyst's changes on top: rename
    (``label``), move (``statement`` / ``parent``), hide (``hidden``) or add a line, by ``line_id``
    (a standard key such as ``revenue`` or a company line id such as ``user.data_center_revenue``).

    Lines with an ``order`` (the company's own statement from its filing, ``co.*`` ids and standard keys)
    set that statement's order and indents (``depth``); template rows the company layout doesn't list
    follow at the end. ``heading`` lines carry no numbers and show only above lines that have some.
    """

    defs: dict[str, RowDef] = field(default_factory=lambda: dict(ROWS))
    order: dict[str, list[str]] = field(
        default_factory=lambda: {k: [d.key for d in rows] for k, (_, rows) in STATEMENTS.items()}
    )
    stock_keys: set[str] = field(default_factory=lambda: set(STOCK_KEYS))
    depth: dict[str, int] = field(default_factory=dict)
    hidden: set[str] = field(default_factory=set)
    custom: set[str] = field(default_factory=set)

    def statement_of(self, key: str) -> str | None:
        return next((s for s, keys in self.order.items() if key in keys), None)

    def place(self, key: str, statement: str, parent: str = "") -> None:
        """Put ``key`` on ``statement``: after the last line under ``parent`` if that line is on the same
        statement, else at the end."""
        if statement not in self.order:
            statement = "segments"
        for keys in self.order.values():
            if key in keys:
                keys.remove(key)
        keys = self.order[statement]
        parent = line_key(parent) if parent else ""
        if parent and parent in keys:
            i = keys.index(parent)
            pd = self.depth.get(parent, 0)
            j = i + 1
            while j < len(keys) and self.depth.get(keys[j], 0) > pd:
                j += 1
            keys.insert(j, key)
            self.depth[key] = pd + 1
        else:
            keys.append(key)
            self.depth[key] = 0

    def add(self, key: str, spec: dict[str, Any], fallback_label: str = "") -> None:
        known = self.defs.get(key)
        style = str(spec.get("style") or (known.style if known else "item"))
        label = str(spec.get("label") or spec.get("line_label") or (known.label if known else fallback_label))
        sign = int(spec.get("sign") or (known.sign if known else 1))
        self.defs[key] = RowDef(key, label or key, style if style in STYLES else "item", sign)
        statement = str(spec.get("statement") or self.statement_of(key) or "segments")
        if known is None:
            self.custom.add(key)
        if spec.get("statement") or spec.get("parent") or known is None:
            self.place(key, statement, str(spec.get("parent") or ""))
        kind = spec.get("kind")
        if kind == "stock" or (kind is None and known is None and statement == "balance"):
            self.stock_keys.add(key)
        elif kind == "flow":
            self.stock_keys.discard(key)


def line_key(line_id: str) -> str:
    """Row key of a line id: standard keys and aliases resolve as for facts; company ids are kept."""
    return item_key(line_id)


def layout(
    facts: list[dict[str, Any]] | None = None,
    lines: list[dict[str, Any]] | None = None,
    include_proposed: bool = False,
) -> Layout:
    lay = Layout()
    ordered: dict[str, dict[str, tuple[float, int]]] = {}  # statement -> key -> (order, depth)
    for f in facts or []:
        if f.get("status") == "rejected" or not (f.get("line_label") or f.get("statement")):
            continue
        key = item_key(str(f.get("line_item", "")))
        if key in ROWS or key in lay.custom:
            continue  # a standard row, or a company line already placed
        lay.add(key, f, str(f.get("line_item", "")))
    usable = []
    for ln in lines or []:
        status = str(ln.get("status") or "approved")
        if status == "rejected" or (status != "approved" and not include_proposed):
            continue
        key = line_key(str(ln.get("line_id") or ln.get("key") or ""))
        if key:
            usable.append((key, ln))
    # 1) the company's own layout (lines with an order, from its filing)
    for key, ln in usable:
        if not isinstance(ln.get("order"), (int, float)):
            continue
        lay.add(key, ln, key)
        statement = lay.statement_of(key) or "segments"
        for other in ordered.values():
            other.pop(key, None)
        ordered.setdefault(statement, {})[key] = (float(ln["order"]), int(ln.get("depth") or 0))
    for statement, keys in ordered.items():
        first = sorted(keys, key=lambda k: keys[k][0])
        lay.order[statement] = first + [k for k in lay.order[statement] if k not in keys]
        for k in first:
            lay.depth[k] = keys[k][1]
    # 2) the analyst's edits on top, in the order they were made (rename, move, hide, add)
    for key, ln in usable:
        if isinstance(ln.get("order"), (int, float)):
            continue
        lay.add(key, ln, key)
        if "hidden" in ln:
            (lay.hidden.add if ln.get("hidden") else lay.hidden.discard)(key)
    return lay


def _facts(facts: list[dict[str, Any]], include_proposed: bool, lay: Layout | None = None) -> list[_Fact]:
    out = []
    for f in facts:
        status = str(f.get("status") or "approved")
        if status != "approved" and not include_proposed:
            continue  # include_proposed shows proposed and rejected facts too (shaded in the grid)
        parsed = parse_period(str(f.get("period", "")))
        key = item_key(str(f.get("line_item", "")))
        if parsed is None or key not in (lay.defs if lay else ROWS) and key not in ("net_income",):
            continue
        if key == "eps_diluted" or f.get("unit") == "USD/shares":
            value = f.get("value")
            value = float(value) if isinstance(value, (int, float)) else None
        else:
            value = _millions(f)
        if value is None:
            continue
        out.append(_Fact(key, parsed, Cell(value, str(f.get("source", "")), status, ytd=parsed.months)))
    return out


def _put(rows: dict[str, Row], key: str, col: tuple[str, int, int], cell: Cell) -> None:
    row = rows.get(key)
    if row is None:
        rdef = ROWS[key]
        row = rows.setdefault(key, Row(key, rdef.label, rdef.style, rdef.sign))
    if key in SUMMED and col in row.cells:
        prev = row.cells[col]
        row.cells[col] = Cell(prev.value + cell.value, f"{prev.source} | {cell.source}", prev.status)
    else:
        row.cells[col] = cell


def _fy_ends(parsed: list[_Fact]) -> list[str]:
    return sorted({f.parsed.end for f in parsed if f.parsed.kind == "FY" and f.parsed.end})


def _column(p: Parsed, fy_ends: list[str]) -> Column | None:
    """The statement column a period lands in, from the company's fiscal year ends."""
    if p.kind == "FY":
        fy = p.fy or date.fromisoformat(p.end or "1900-01-01").year
        fy_end_of = {date.fromisoformat(e).year: e for e in fy_ends}
        return Column("FY", fy, end=p.end or fy_end_of.get(fy, ""))
    if p.kind in ("Q", "YTD"):
        if p.fy and p.q:
            return Column("Q", p.fy, p.q)
        fy, q = _fiscal_position(p.end or "", fy_ends)
        return Column("Q", fy, q, end=p.end or "")
    if p.kind == "I":
        if p.fy and not p.q:
            return Column("FY", p.fy, end=p.end or "")
        if p.fy and p.q:
            return Column("Q", p.fy, p.q, end=p.end or "")
        d = p.end or ""
        if d in fy_ends:
            return Column("FY", date.fromisoformat(d).year, end=d)
        fy, q = _fiscal_position(d, fy_ends)
        if q == 4 and not fy_ends:
            return Column("FY", fy, end=d)
        return Column("Q", fy, q, end=d)
    return None


def existing_values(
    current: list[dict[str, Any]], candidates: list[dict[str, Any]]
) -> list[tuple[float, str] | None]:
    """For each candidate fact, the (value in display units, source) that ``current`` already holds for
    the same line item in the same statement column, whatever its wording (``"Total assets" / "FY26 end
    (2026-01-25)"`` and ``"total_assets" / "at 2026-01-25"`` are the same cell), or None. Rejected facts
    don't count; when several facts fill a cell the last one wins, as in the statements."""
    lay = layout([*current, *candidates])
    cur = [f for f in _facts(current, include_proposed=True, lay=lay) if f.cell.status != "rejected"]
    cand = _facts(candidates, include_proposed=True, lay=lay)
    fy_ends = _fy_ends(cur + cand)
    have: dict[tuple[str, tuple[str, int, int]], tuple[float, str]] = {}
    for f in cur:
        col = _column(f.parsed, fy_ends)
        if col is not None:
            have[(f.key, col.key)] = (f.cell.value, f.cell.source)
    out: list[tuple[float, str] | None] = []
    for c in candidates:
        got = _facts([{**c, "status": "approved"}], include_proposed=True, lay=lay)
        col = _column(got[0].parsed, fy_ends) if got else None
        out.append(have.get((got[0].key, col.key)) if got and col is not None else None)
    return out


def already_present(current: list[dict[str, Any]], candidates: list[dict[str, Any]]) -> list[bool]:
    """For each candidate fact, whether ``current`` already holds a value in the same cell (see
    ``existing_values``)."""
    return [v is not None for v in existing_values(current, candidates)]


def build(
    facts: list[dict[str, Any]],
    basis: str = "annual",
    include_proposed: bool = False,
    lines: list[dict[str, Any]] | None = None,
) -> dict[str, Statement]:
    """Statements for ``basis`` = annual | quarterly | ltm (annual columns plus a trailing-12-month
    column). ``lines`` = the payload's line changes by the analyst (see ``Layout``)."""
    shown = [f for f in facts if include_proposed or str(f.get("status") or "approved") == "approved"]
    lay = layout(shown, lines, include_proposed)
    parsed = _facts(facts, include_proposed, lay)
    fy_ends = _fy_ends(parsed)

    def col_for(p: Parsed) -> Column | None:
        return _column(p, fy_ends)

    annual: dict[tuple[str, int, int], Column] = {}
    quarterly: dict[tuple[str, int, int], Column] = {}
    rows_a: dict[str, Row] = {}
    rows_q: dict[str, Row] = {}
    for key, d in lay.defs.items():  # labels, styles and indents as laid out (incl. company lines)
        for rows_ in (rows_a, rows_q):
            rows_[key] = Row(
                key, d.label, d.style, d.sign, depth=lay.depth.get(key, 0), custom=key in lay.custom
            )
    for f in parsed:
        col = col_for(f.parsed)
        if col is None:
            continue
        target_cols, target_rows = (annual, rows_a) if col.kind == "FY" else (quarterly, rows_q)
        if f.parsed.kind == "I" and f.key not in lay.stock_keys:
            continue
        existing = target_cols.get(col.key)
        if existing is None or (not existing.end and col.end):
            target_cols[col.key] = col
        key = f.key
        cell = f.cell
        # a quarterly YTD figure never overrides a true quarter
        if cell.ytd and key in target_rows and col.key in target_rows[key].cells:
            continue
        _put(target_rows, key, col.key, cell)
        if key == "net_income":
            _put(
                target_rows,
                "cf_net_income",
                col.key,
                Cell(cell.value, cell.source, cell.status, ytd=cell.ytd),
            )

    _derive_q4(annual, quarterly, rows_a, rows_q, lay.stock_keys)
    if basis == "quarterly":
        cols = sorted(quarterly.values(), key=lambda c: (c.fy, c.q))
        rows = rows_q
    else:
        cols = sorted(annual.values(), key=lambda c: c.fy)
        rows = rows_a
        if basis == "ltm":
            ltm = _ltm(quarterly, rows_q, lay.stock_keys)
            if ltm is not None:
                col, cells = ltm
                cols.append(col)
                for key, cell in cells.items():
                    _put(rows, key, col.key, cell)
    for col in cols:
        _derive(rows, col)
    out = {}
    for skey, (title, _defs) in STATEMENTS.items():
        listed = [rows[k] for k in lay.order[skey] if k in rows and k not in lay.hidden]
        out[skey] = Statement(skey, title, cols, _with_headings(listed))
    return out


def _with_headings(rows: list[Row]) -> list[Row]:
    """Rows with numbers, plus each heading that has a row with numbers under it (deeper, before the next
    row at the heading's depth or above)."""
    out = []
    for i, r in enumerate(rows):
        if r.style != "heading":
            if r.cells:
                out.append(r)
            continue
        for nxt in rows[i + 1 :]:
            if nxt.depth <= r.depth:
                break
            if nxt.cells and nxt.style != "heading":
                out.append(r)
                break
    return out


NOT_ADDITIVE = {"eps_diluted", "diluted_shares"}


def _derive_q4(
    annual: dict[tuple[str, int, int], Column],
    quarterly: dict[tuple[str, int, int], Column],
    rows_a: dict[str, Row],
    rows_q: dict[str, Row],
    stock_keys: set[str] = STOCK_KEYS,
) -> None:
    """10-Ks report the full year only: Q4 = fiscal year - Q1 - Q2 - Q3 (flows), year-end balance (stocks)."""
    for fy_col in annual.values():
        fy = fy_col.fy
        q_keys = [("Q", fy, q) for q in (1, 2, 3)]
        if ("Q", fy, 4) in quarterly or not all(k in quarterly for k in q_keys):
            continue
        q4 = Column("Q", fy, 4, end=fy_col.end)
        added = False
        for key, row in rows_a.items():
            full = row.cells.get(fy_col.key)
            if full is None:
                continue
            if key in stock_keys:
                _put(rows_q, key, q4.key, full)
                added = True
                continue
            if key in NOT_ADDITIVE:
                continue
            qrow = rows_q.get(key)
            parts = [qrow.cells.get(k) if qrow else None for k in q_keys]
            if all(p is not None and not p.ytd for p in parts):
                value = full.value - sum(p.value for p in parts if p is not None)
                _put(
                    rows_q,
                    key,
                    q4.key,
                    Cell(value, f"Derived: FY{fy} - Q1 - Q2 - Q3 ({full.source})", derived=True),
                )
                added = True
        if added:
            quarterly[q4.key] = q4


def _ltm(
    cols: dict[tuple[str, int, int], Column], rows: dict[str, Row], stock_keys: set[str] = STOCK_KEYS
) -> tuple[Column, dict[str, Cell]] | None:
    """Trailing twelve months: sum of the last four quarters for flows, latest balance for stocks."""
    qs = sorted(cols.values(), key=lambda c: (c.fy, c.q))
    if len(qs) < 4:
        return None
    last4 = qs[-4:]
    if [(c.fy * 4 + c.q) for c in last4] != list(
        range(last4[0].fy * 4 + last4[0].q, last4[0].fy * 4 + last4[0].q + 4)
    ):
        return None  # not four consecutive quarters
    latest = qs[-1]
    if latest.q == 4:
        return None  # the trailing twelve months are the fiscal year already shown
    cells: dict[str, Cell] = {}
    for key, row in rows.items():
        if key in stock_keys:
            c = row.cells.get(latest.key)
            if c:
                cells[key] = c
            continue
        if key == "diluted_shares":
            c = row.cells.get(latest.key)
            if c:
                cells[key] = c
            continue
        vals = [row.cells.get(c.key) for c in last4]
        if all(v is not None and not v.ytd for v in vals):
            cells[key] = Cell(
                sum(v.value for v in vals if v is not None),
                "Sum of the last four quarters: " + "; ".join(c.label for c in last4),
                derived=True,
            )
    return Column("LTM", latest.fy, latest.q, end=latest.end), cells


def _derive(rows: dict[str, Row], col: Column) -> None:
    k = col.key

    def v(key: str) -> float | None:
        r = rows.get(key)
        c = r.cells.get(k) if r else None
        return c.value if c and c.status != "rejected" else None  # rejected facts never feed derived lines

    def ytd(*keys: str) -> int | None:
        for key in keys:
            r = rows.get(key)
            c = r.cells.get(k) if r else None
            if c and c.ytd:
                return c.ytd
        return None

    def put(key: str, value: float | None, how: str, *inputs: str) -> None:
        if value is None:
            return
        r = rows.get(key)
        if r and k in r.cells:
            return  # reported value wins
        _put(rows, key, k, Cell(value, f"Derived: {how}", derived=True, ytd=ytd(*inputs)))

    def ratio(a: float | None, b: float | None) -> float | None:
        return a / b if a is not None and b not in (None, 0) else None

    rev, gp, cogs = v("revenue"), v("gross_profit"), v("cogs")
    if gp is None and rev is not None and cogs is not None:
        put("gross_profit", rev - cogs, "revenue - cost of revenue", "revenue", "cogs")
    if cogs is None and rev is not None and gp is not None:
        put("cogs", rev - gp, "revenue - gross profit", "revenue", "gross_profit")
    gp, oi = v("gross_profit"), v("operating_income")
    if v("total_opex") is None and gp is not None and oi is not None:
        put("total_opex", gp - oi, "gross profit - operating income", "gross_profit", "operating_income")
    pre = v("pretax_income")
    if v("other_income") is None and pre is not None and oi is not None:
        interest = v("interest_expense") or 0.0
        put(
            "other_income",
            pre - oi + interest,
            "pre-tax income - operating income (+ interest shown separately)",
            "pretax_income",
            "operating_income",
        )
    put("gross_margin", ratio(v("gross_profit"), rev), "gross profit / revenue", "revenue")
    put("operating_margin", ratio(oi, rev), "operating income / revenue", "revenue")
    put("net_margin", ratio(v("net_income"), rev), "net income / revenue", "revenue")
    put("tax_rate", ratio(v("income_tax"), pre), "income tax / pre-tax income", "pretax_income")
    cfo, capex = v("cfo"), v("capex")
    if cfo is not None and capex is not None and ytd("cfo") == ytd("capex"):
        put("fcf", cfo - capex, "cash from operations - capital expenditure", "cfo", "capex")
    fcf = v("fcf")
    if not ytd("fcf"):
        put("fcf_margin", ratio(fcf, rev), "free cash flow / revenue", "fcf")
        put("fcf_conversion", ratio(fcf, v("net_income")), "free cash flow / net income", "fcf")
    ni, da, sbc = v("cf_net_income"), v("da"), v("sbc")
    if cfo is not None and ni is not None and da is not None and not ytd("cfo", "cf_net_income", "da"):
        put("wc_other", cfo - ni - da - (sbc or 0.0), "cash from operations - net income - D&A - SBC", "cfo")
    debt = v("debt")
    if debt is None and (v("long_term_debt") is not None or v("current_debt") is not None):
        put("debt", (v("long_term_debt") or 0.0) + (v("current_debt") or 0.0), "long-term + current debt")
        debt = v("debt")
    tl, eq = v("total_liabilities"), v("equity")
    if tl is not None and eq is not None:
        put("liabilities_and_equity", tl + eq, "total liabilities + equity")
    cash = v("cash")
    if cash is not None:
        put("net_cash", cash + (v("securities") or 0.0) - (debt or 0.0), "cash + securities - total debt")


def balance_ties(st: Statement, tolerance: float = 0.005) -> dict[str, bool]:
    """Per column: total assets = total liabilities and equity."""
    ta, le = st.row("total_assets"), st.row("liabilities_and_equity")
    out: dict[str, bool] = {}
    if not ta or not le:
        return out
    for c in st.columns:
        a, b = ta.value(c), le.value(c)
        if a is not None and b is not None:
            out[c.label] = abs(a - b) <= tolerance * max(abs(a), 1.0)
    return out


@dataclass(frozen=True)
class SubtotalCheck:
    """One subtotal in one column: the sum of its lines (calculation linkbase weights) vs its own figure."""

    statement: str
    key: str
    label: str
    column: str
    reported: float
    computed: float
    lines: tuple[str, ...]  # labels of the lines that add up into it (with a figure in this column)

    @property
    def gap(self) -> float:
        return self.reported - self.computed

    @property
    def ok(self) -> bool:
        # figures are filed rounded to the million: allow half a million per line, or 0.5%
        return abs(self.gap) <= max(0.005 * abs(self.reported), 0.5 * (len(self.lines) + 1))


def subtotal_checks(
    statements: dict[str, Statement], lines: list[dict[str, Any]] | None
) -> list[SubtotalCheck]:
    """Every subtotal the company's calculation linkbase defines (``calc_parent`` / ``weight`` on the
    payload's lines), checked in every column where it and at least one of its lines have a figure. A line
    with no figure in a column counts as zero there (a line the company showed in other years only); if
    that is wrong the check fails and says so, it never passes by it. A hidden line drops the check.

    A subtotal an earlier report added up differently (``calc_alt`` on its lines) passes in a column when
    either way adds up there; when neither does, the latest way is reported. Use annual statements:
    quarterly cash flows mix year-to-date figures."""
    # parent -> set id ("" = the latest report) -> [(child, weight)]
    sets: dict[str, dict[str, list[tuple[str, float]]]] = {}

    def link(parent_id: str, child_id: str, weight: Any, set_id: str) -> None:
        if not isinstance(weight, (int, float)) or not weight:
            return
        child, parent = line_key(child_id), line_key(parent_id)
        if not child or not parent or child == parent:
            return
        kids = sets.setdefault(parent, {}).setdefault(set_id, [])
        if child not in {k for k, _ in kids}:
            kids.append((child, float(weight)))

    for ln in lines or []:
        if ln.get("status", "approved") == "rejected":
            continue
        lid = str(ln.get("line_id") or "")
        if ln.get("calc_parent"):
            link(str(ln["calc_parent"]), lid, ln.get("weight"), "")
        for alt in ln.get("calc_alt") or []:
            if isinstance(alt, dict) and alt.get("parent"):
                link(str(alt["parent"]), lid, alt.get("weight"), str(alt.get("set") or "earlier"))
    out: list[SubtotalCheck] = []
    for skey, st in statements.items():
        rows = {r.key: r for r in st.rows}
        for parent, by_set in sets.items():
            prow = rows.get(parent)
            if prow is None:
                continue
            ways = [kids for sid, kids in sorted(by_set.items(), key=lambda kv: kv[0] != "")]
            ways = [kids for kids in ways if all(c in rows for c, _ in kids)]
            for col in st.columns:
                total = prow.value(col)
                if total is None:
                    continue
                found: list[SubtotalCheck] = []
                for kids in ways:
                    vals = [rows[c].value(col) for c, _ in kids]
                    if all(v is None for v in vals):
                        continue
                    pairs = [
                        (w, v, rows[c].label) for (c, w), v in zip(kids, vals, strict=True) if v is not None
                    ]
                    computed = sum(w * v for w, v, _ in pairs)
                    used = tuple(label for _, _, label in pairs)
                    found.append(SubtotalCheck(skey, parent, prow.label, col.label, total, computed, used))
                if found:
                    out.append(next((c for c in found if c.ok), found[0]))
    return out


# --------------------------------------------------------------------------------- chart transforms
MODES = {
    "absolute": "Reported value",
    "yoy": "YoY growth %",
    "change": "Change vs prior period",
    "pop": "Growth vs prior period %",
    "pct_revenue": "% of revenue",
    "pct_assets": "% of total assets",
    "indexed": "Indexed (first period = 100)",
}


def display_value(row: Row, value: float | None) -> float | None:
    """Outflows (sign -1) shown as negatives, as on a statement."""
    return None if value is None else value * row.sign if row.style == "item" else value


def series(statements: dict[str, Statement], key: str) -> tuple[list[Column], list[float | None]]:
    for st in statements.values():
        r = st.row(key)
        if r is not None:
            return st.columns, [display_value(r, r.value(c)) for c in st.columns]
    cols = next(iter(statements.values())).columns if statements else []
    return cols, [None] * len(cols)


def transform(
    statements: dict[str, Statement], key: str, mode: str, basis: str = "annual"
) -> tuple[list[str], list[float | None]]:
    """Labels and values for one line item under a display mode."""
    cols, vals = series(statements, key)
    labels = [c.label for c in cols]
    if mode == "absolute":
        return labels, vals
    if mode in ("pct_revenue", "pct_assets"):
        base_key = "revenue" if mode == "pct_revenue" else "total_assets"
        _, base = series(statements, base_key)
        return labels, [
            a / b * 100 if a is not None and b not in (None, 0) else None
            for a, b in zip(vals, base, strict=True)
        ]
    if mode == "indexed":
        first = next((x for x in vals if x not in (None, 0)), None)
        return labels, [x / first * 100 if x is not None and first else None for x in vals]
    lag = 4 if mode == "yoy" and basis == "quarterly" else 1
    out: list[float | None] = []
    for i, x in enumerate(vals):
        p = vals[i - lag] if i >= lag else None
        if x is None or p is None:
            out.append(None)
        elif mode == "change":
            out.append(x - p)
        else:  # yoy | pop growth
            out.append((x / p - 1) * 100 if p > 0 else None)
    return labels, out


def cagr(first: float | None, last: float | None, years: float) -> float | None:
    if first is None or last is None or first <= 0 or last <= 0 or years <= 0:
        return None
    return (last / first) ** (1 / years) - 1


def summary(statements: dict[str, Statement], key: str, basis: str = "annual") -> dict[str, Any]:
    """First and last values, total change, CAGR and latest growth for one item."""
    cols, vals = series(statements, key)
    pts = [(c, v) for c, v in zip(cols, vals, strict=True) if v is not None]
    row = next((r for st in statements.values() if (r := st.row(key)) is not None), None)
    label = row.label if row else ROWS[key].label if key in ROWS else key
    if len(pts) < 2:
        return {"key": key, "label": label, "points": len(pts)}
    (c0, v0), (c1, v1) = pts[0], pts[-1]
    if basis == "quarterly":
        years = ((c1.fy * 4 + c1.q) - (c0.fy * 4 + c0.q)) / 4
    else:
        years = float(c1.fy - c0.fy) if c1.kind == c0.kind == "FY" else float(len(pts) - 1)
    prev = pts[-2][1]
    return {
        "key": key,
        "label": label,
        "points": len(pts),
        "from": c0.label,
        "to": c1.label,
        "first": v0,
        "last": v1,
        "change": v1 - v0,
        "cagr": cagr(v0, v1, years),
        "latest_growth": (v1 / prev - 1) if prev and prev > 0 else None,
    }
