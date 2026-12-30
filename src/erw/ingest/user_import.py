"""Financial data the analyst brings in: an Excel or CSV export (e.g. Bloomberg FA / BDH, FactSet, Capital
IQ, or a hand-made sheet) turned into Stage 3 facts that update the three statements and the
Segments & KPIs tab.

The reader is deliberately tolerant, because every terminal exports a little differently:

* one table per sheet: a header row of periods (``FY 2024``, ``Q1 2025``, ``1Q25``, ``FY 2026 E``, dates
  such as ``01/25/2026`` or real Excel dates) and line items down the first text column;
* an optional "12 Months Ending" / "3 Months Ending" row under the header gives the period end dates;
* an optional field-code column (Bloomberg mnemonics such as ``SALES_REV_TURN``) improves matching;
* "In Millions of USD" / "Thousands" / "Billions" anywhere above the table sets the scale;
* units are read wherever the file states them, nearest first: a ``Unit`` column beside the label, a unit in
  brackets at the end of the label (``NRR (%)``, ``Net debt ($bn)``), a heading over a block of rows
  (``KPIs (in percent)``), ``In percent`` above the table. A percentage is stored as a fraction (126 under
  "In percent" is 1.26), a multiple as it is, a count as a count, money at the scale stated;
* indentation (leading spaces, ``+`` / ``-`` prefixes) gives the hierarchy; rows without numbers are
  headings, and a heading such as "Balance Sheet" or "Segments" switches the statement;
* estimate columns (``E``, ``Est``, ``BEst``) and LTM / current columns are skipped for history.

Rows that match a standard line (revenue, cash, capex ...) update that line; every other row becomes a
company line (``user.<statement>.<name>``) placed under its parent on the right statement. Nothing enters
the model directly: ``import_proposals`` makes one proposal per line for the agent panel, showing new
periods and every value that differs from what the run already has (the old value is kept on the fact as
``reported_value``).
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from erw.domain.models import ClaimType, Evidence, Proposal

AGENT_ID = "user-import"
UNITS = {"thousand": 1_000, "million": 1_000_000, "billion": 1_000_000_000}

# Bloomberg field mnemonics -> standard keys (erw.engine.statements rows)
MNEMONICS: dict[str, str] = {
    "SALES_REV_TURN": "revenue",
    "IS_COGS_TO_FE_AND_PP_AND_G": "cogs",
    "IS_COG_AND_SERVICES_SALES": "cogs",
    "GROSS_PROFIT": "gross_profit",
    "IS_SGA_EXPENSE": "sga",
    "IS_SG_AND_A_EXPENSE": "sga",
    "IS_RD_EXPEND": "rd",
    "IS_OPERATING_EXPN": "total_opex",
    "IS_OPER_INC": "operating_income",
    "IS_INT_EXPENSE": "interest_expense",
    "PRETAX_INC": "pretax_income",
    "IS_INC_TAX_EXP": "income_tax",
    "NET_INCOME": "net_income",
    "IS_DILUTED_EPS": "eps_diluted",
    "IS_SH_FOR_DILUTED_EPS": "diluted_shares",
    "BS_CASH_NEAR_CASH_ITEM": "cash",
    "BS_MKT_SEC_OTHER_ST_INVEST": "securities",
    "BS_ACCTS_REC_EXCL_NOTES_REC": "receivables",
    "BS_INVENTORIES": "inventory",
    "BS_CUR_ASSET_REPORT": "current_assets",
    "BS_NET_FIX_ASSET": "ppe",
    "BS_GOODWILL": "goodwill",
    "BS_TOT_ASSET": "total_assets",
    "BS_ACCT_PAYABLE": "payables",
    "BS_ST_BORROW": "current_debt",
    "BS_CUR_LIAB": "current_liabilities",
    "BS_LT_BORROW": "long_term_debt",
    "BS_TOT_LIAB2": "total_liabilities",
    "TOT_SHRHLDR_EQY": "equity",
    "TOTAL_EQUITY": "equity",
    "SHORT_AND_LONG_TERM_DEBT": "debt",
    "CF_DEPR_AMORT": "da",
    "CF_STOCK_BASED_COMPENSATION": "sbc",
    "CF_CASH_FROM_OPER": "cfo",
    "CAPITAL_EXPEND": "capex",
    "CF_CASH_FROM_INV_ACT": "cfi",
    "CF_CASH_FROM_FNC_ACT": "cff",
    "CF_DVD_PAID": "dividends",
    "CF_DECR_CAP_STOCK": "buybacks",
    "CF_FREE_CASH_FLOW": "fcf",
}

# label (normalised) -> standard key, per statement; only unambiguous wording
LABELS: dict[str, dict[str, str]] = {
    "income": {
        "revenue": "revenue",
        "revenues": "revenue",
        "total revenue": "revenue",
        "total revenues": "revenue",
        "net sales": "revenue",
        "sales": "revenue",
        "cost of revenue": "cogs",
        "cost of revenues": "cogs",
        "cost of goods sold": "cogs",
        "cost of sales": "cogs",
        "gross profit": "gross_profit",
        "research and development": "rd",
        "research development": "rd",
        "selling general and admin": "sga",
        "selling general and administrative": "sga",
        "sg a": "sga",
        "operating expenses": "total_opex",
        "total operating expenses": "total_opex",
        "operating income": "operating_income",
        "operating income loss": "operating_income",
        "interest expense": "interest_expense",
        "pretax income": "pretax_income",
        "pretax income loss": "pretax_income",
        "income before income taxes": "pretax_income",
        "income tax expense": "income_tax",
        "income tax expense benefit": "income_tax",
        "provision for income taxes": "income_tax",
        "net income": "net_income",
        "net income gaap": "net_income",
        "diluted eps": "eps_diluted",
        "diluted eps gaap": "eps_diluted",
        "diluted weighted avg shares": "diluted_shares",
    },
    "balance": {
        "cash and equivalents": "cash",
        "cash and cash equivalents": "cash",
        "accounts receivable": "receivables",
        "accounts receivable net": "receivables",
        "inventories": "inventory",
        "inventory": "inventory",
        "total current assets": "current_assets",
        "property plant and equip net": "ppe",
        "property plant and equipment net": "ppe",
        "goodwill": "goodwill",
        "total assets": "total_assets",
        "accounts payable": "payables",
        "total current liabilities": "current_liabilities",
        "long term debt": "long_term_debt",
        "lt debt": "long_term_debt",
        "total debt": "debt",
        "total liabilities": "total_liabilities",
        "total shareholders equity": "equity",
        "total stockholders equity": "equity",
        "total equity": "equity",
    },
    "cash_flow": {
        "depreciation and amortization": "da",
        "stock based compensation": "sbc",
        "cash from operating activities": "cfo",
        "cash from operations": "cfo",
        "net cash from operating activities": "cfo",
        "capital expenditures": "capex",
        "capital expenditure": "capex",
        "cash from investing activities": "cfi",
        "cash from financing activities": "cff",
        "dividends paid": "dividends",
        "repurchase of common equity": "buybacks",
        "share repurchases": "buybacks",
        "free cash flow": "fcf",
    },
}
STD_STATEMENT = {k: s for s, m in LABELS.items() for k in m.values()}
STD_STATEMENT.update(
    {"eps_diluted": "income", "diluted_shares": "income", "debt": "balance", "fcf": "cash_flow"}
)
OUTFLOW_KEYS = {
    "cogs",
    "rd",
    "sga",
    "total_opex",
    "interest_expense",
    "income_tax",
    "capex",
    "buybacks",
    "dividends",
}

SECTION_WORDS = [
    ("cash_flow", ("cash flow",)),
    ("balance", ("balance sheet", "bal sheet", "financial position", "financial condition")),
    ("segments", ("segment", "kpi", "operating metric", "key metric", "by product", "by geograph")),
    ("income", ("income statement", "income stmt", "profit and loss", "p&l", "statement of operations")),
]


# ------------------------------------------------------------------------------------------ results
@dataclass(frozen=True)
class Period:
    label: str  # as in the file
    kind: str  # FY | Q
    fy: int
    q: int = 0
    end: str = ""  # ISO date, when the file gives one
    estimate: bool = False


@dataclass
class Line:
    label: str
    statement: str
    key: str  # a standard key, or user.<statement>.<slug>
    standard: bool
    depth: int
    parent: str  # key of the parent line ("" = top level)
    unit: str  # USD | USD/shares | shares | pure | count
    values: dict[int, float] = field(default_factory=dict)  # period index -> value as in the file
    cells: dict[int, str] = field(default_factory=dict)  # period index -> "Sheet!C12"
    mnemonic: str = ""
    style: str = ""  # layout style when the reader knows it (a segment with parts is a subtotal)
    scale: int | None = None  # the line's own scale when its unit says one ("$bn"); else the table's


@dataclass
class Table:
    source: str  # "file.xlsx / Income - Adjusted"
    scale: int  # multiplier from the file's figures to units (USD 1_000_000 for "In Millions")
    currency: str
    periods: list[Period]
    lines: list[Line]
    notes: list[str] = field(default_factory=list)
    # set by richer readers (erw.ingest.bloomberg_model): Segments & KPIs layout (``lines[]`` specs with an
    # order) and the per-year checks of breakdowns against the reported totals
    layout: list[dict[str, Any]] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)
    kind: str = "table"


# ------------------------------------------------------------------------------------------ parsing
def _norm(text: str) -> str:
    t = text.lower().replace("&", " and ").replace("'", "")
    t = re.sub(r"\(.*?\)", " ", t)
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _norm(text)).strip("_")[:48] or "line"


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "").replace("$", "").replace("−", "-")
    if not s or s.upper().startswith("#N/A") or s in ("-", "--", "—", "–", "NM", "N/A", "n/a"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    pct = s.endswith("%")
    s = s.rstrip("%").strip()
    try:
        x = float(s)
    except ValueError:
        return None
    x = -x if neg else x
    return x / 100 if pct else x


def _year(s: str) -> int:
    y = int(s)
    return y + 2000 if y < 100 else y


DATE_FORMATS = ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%d-%b-%Y", "%d %b %Y", "%b %d, %Y")


def _date(v: Any) -> date | None:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v or "").strip()
    for f in DATE_FORMATS:
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            continue
    return None


EST_RE = re.compile(r"\b(E|EST|BEST|ESTIMATE|F|FCST)\b\.?$", re.I)
FY_RE = re.compile(r"^(?:FY\s*'?(\d{2}|\d{4})|(\d{4})\s*FY|(\d{4}))$", re.I)
Q_RES = (
    re.compile(r"^Q([1-4])\s*(?:FY)?\s*'?(\d{2}|\d{4})$", re.I),  # Q1 2025, Q1 FY25, Q1 '25
    re.compile(r"^([1-4])Q\s*(?:FY)?\s*'?(\d{2}|\d{4})$", re.I),  # 1Q 2025, 1Q25
)
Q_YEAR_FIRST = re.compile(r"^(\d{4})\s*Q([1-4])$", re.I)  # 2025 Q1
FORECAST_LABEL_RE = re.compile(r"\((?:fwd|est|e|best)\)|\bfwd\b|\bestimate|\b(?:BEst|Est)\b", re.I)
SKIP_HEADER = re.compile(r"^(LTM|TTM|CURRENT|LAST|NTM|CY\s*\d)", re.I)


def parse_period(v: Any) -> Period | None:
    """A column header as a period, or None if it is not one."""
    d = _date(v)
    if d is not None:
        return Period(str(v), "", d.year, end=d.isoformat())
    text = re.sub(r"\s+", " ", str(v or "").strip())
    if not text or SKIP_HEADER.match(text):
        return None
    est = bool(EST_RE.search(text))
    core = EST_RE.sub("", text).strip() if est else text
    if m := FY_RE.match(core):
        y = m.group(1) or m.group(2) or m.group(3)
        if m.group(3) and not 1980 <= int(y) <= 2100:
            return None
        return Period(text, "FY", _year(y), estimate=est)
    for r in Q_RES:
        if m := r.match(core):
            return Period(text, "Q", _year(m.group(2)), int(m.group(1)), estimate=est)
    if m := Q_YEAR_FIRST.match(core):
        return Period(text, "Q", int(m.group(1)), int(m.group(2)), estimate=est)
    return None


def _scale(texts: list[str]) -> tuple[int, str]:
    joined = " ".join(texts).lower()
    scale = 1_000_000  # terminals default to millions
    for word, mult in UNITS.items():
        if re.search(rf"\b(in\s+)?{word}s?\b", joined):
            scale = mult
            break
    m = re.search(r"\b(USD|EUR|GBP|JPY|CNY|CAD|CHF|AUD|HKD|TWD|KRW|INR)\b", " ".join(texts).upper())
    return scale, (m.group(1) if m else "USD")


def _section(text: str) -> str | None:
    t = text.lower()
    for statement, words in SECTION_WORDS:
        if any(w in t for w in words):
            return statement
    if re.search(r"\b(is|inc)\b", t) and "income" in t:
        return "income"
    return None


def _unit_of(label: str) -> str:
    t = label.lower()
    if re.search(r"\beps\b|per share|\bdps\b|dividends? per", t):
        return "USD/shares"
    if re.search(r"\bshares?\b|\bshs\b|share count", t) and "repurchase" not in t:
        return "shares"
    if "%" in label or re.search(r"\bmargin\b|\bratio\b|\breturn on\b|\bgrowth\b|\byield\b|\bcomps?\b", t):
        return "pure"
    if re.search(r"\bnumber of\b|\bcount\b|\bstores?\b|\bemployees\b|\bheadcount\b|\bsquare f", t):
        return "count"
    return "USD"


@dataclass(frozen=True)
class UnitSpec:
    """A unit the file states: the fact unit, what a figure is multiplied by to store it (0.01 for a
    percentage), and for money and share counts the scale ("bn" = 1,000,000,000; None = the table's)."""

    unit: str  # USD | USD/shares | shares | pure | count
    factor: float = 1.0
    scale: int | None = None
    said: str = ""  # the words in the file


_SCALE_WORDS = (
    (r"bn|bln|billions?|b", 1_000_000_000),
    (r"mn|mm|mln|millions?|m", 1_000_000),
    (r"k|thousands?|000s?|000's", 1_000),
)
_CURRENCY = r"\$|usd|us\$|eur|€|gbp|£|jpy|¥|cny|cad|chf|aud|hkd|twd|krw|inr"
UNIT_HEADER = re.compile(r"^(units?|uom|unit of measure|measure(ment)?( unit)?)$", re.I)
IN_PERCENT = re.compile(
    r"\b(?:in|as)\s+(?:a\s+)?(?:%|percent(?:ages?)?|pct)(?!\w)|^\(?\s*(?:%|percent)\s*\)?$", re.I
)
LABEL_UNIT = re.compile(r"[\(\[]\s*(?:in\s+)?([^()\[\]]{1,24}?)\s*[\)\]]\s*$|,\s*(%|percent|bps|x)\s*$", re.I)


def parse_unit(text: Any) -> UnitSpec | None:
    """The unit a short phrase names ("%", "USD mn", "x", "bps", "$ per share", "count"); None when it
    names none (then the label's own words decide, as before)."""
    said = str(text or "").strip()
    t = said.lower().strip(" ()[].:")
    t = re.sub(r"^(?:in|as a|as)\s+", "", t)
    if not t or len(t) > 32:
        return None
    if re.fullmatch(r"%|percent(?:ages?)?|pct|% of [a-z ]+|percent of [a-z ]+", t):
        return UnitSpec("pure", 0.01, None, said)
    if re.fullmatch(r"bps?|basis points?", t):
        return UnitSpec("pure", 0.0001, None, said)
    if re.fullmatch(r"x|times|multiple|ratio", t):
        return UnitSpec("pure", 1.0, None, said)
    if re.search(r"per share|/\s*sh(are)?s?\b", t):
        return UnitSpec("USD/shares", 1.0, None, said)
    scale = next((m for rx, m in _SCALE_WORDS if re.search(rf"(?:^|[\s({_CURRENCY}])(?:{rx})$", t)), None)
    if re.search(r"\bshares?\b|\bshs\b", t):
        return UnitSpec("shares", 1.0, scale, said)
    if re.fullmatch(r"#|count|number|no\.?|units?|people|customers?|stores?|employees?|headcount|fte", t):
        return UnitSpec("count", 1.0, None, said)
    if re.search(rf"(?:{_CURRENCY})", t):
        return UnitSpec("USD", 1.0, scale, said)
    if scale and re.fullmatch(r"(?:" + "|".join(rx for rx, _ in _SCALE_WORDS) + r")", t):
        return UnitSpec("USD", 1.0, scale, said)
    return None


def _label_unit(label: str) -> tuple[str, UnitSpec | None]:
    """(label without its unit, the unit) for a label that ends with one in brackets or after a comma."""
    m = LABEL_UNIT.search(label)
    if not m:
        return label, None
    words = (m.group(1) or m.group(2) or "").strip()
    if len(words) == 1 and words.lower() not in ("%", "x", "#"):
        return label, None  # "(a)", "(b)", "(m)": a footnote mark, not a unit
    spec = parse_unit(words)
    return (label[: m.start()].rstrip(" ,") or label, spec) if spec else (label, None)


def _pct_cell(v: Any) -> bool:
    """The cell itself carries a percent sign: ``_num`` already made it a fraction."""
    return isinstance(v, str) and v.strip().strip("()").strip().endswith("%")


def _depth(raw: str) -> tuple[int, str]:
    lead = len(raw) - len(raw.lstrip("  \t"))
    s = raw.strip("  \t")
    sign = 0
    while s[:1] in ("+", "-") and s[1:2] == " ":
        s = s[2:].strip()
        sign = 1
    return lead // 2 + sign, s


MNEMONIC_RE = re.compile(r"^[A-Z][A-Z0-9_]{3,}$")


def read_rows(rows: list[list[Any]], source: str, sheet_statement: str | None = None) -> Table | None:
    """One table from a grid of cells (a sheet or a CSV)."""
    header_i, periods_at = -1, {}
    for i, row in enumerate(rows[:40]):
        found = {j: p for j, v in enumerate(row) if j > 0 and (p := parse_period(v))}
        if len(found) >= 2:
            header_i, periods_at = i, found
            break
    if header_i < 0:
        return None
    if header_i > 0:
        above = rows[header_i - 1]
        periods_at = {
            j: Period(p.label, p.kind, p.fy, p.q, p.end, True)
            if j < len(above) and isinstance(above[j], str) and FORECAST_LABEL_RE.search(above[j])
            else p
            for j, p in periods_at.items()
        }
    top = [str(v) for r in rows[: header_i + 1] for v in r if isinstance(v, str)]
    scale, currency = _scale(top)
    notes: list[str] = []
    # "In percent" above the table: every row that states no unit of its own is a percentage
    table_unit = (
        UnitSpec("pure", 0.01, None, "In percent") if any(IN_PERCENT.search(x) for x in top) else None
    )
    # "12 Months Ending" / "3 Months Ending" row of dates under the header
    kind_hint = ""
    data_start = header_i + 1
    for i in range(header_i + 1, min(header_i + 3, len(rows))):
        row = rows[i]
        first = str(row[0] or "") if row else ""
        dates = {j: _date(row[j]) for j in periods_at if j < len(row) and _date(row[j])}
        if dates and (len(dates) >= len(periods_at) // 2 or "ending" in first.lower()):
            if m := re.search(r"(\d+)\s*months?", first, re.I):
                kind_hint = "FY" if int(m.group(1)) >= 12 else "Q"
            periods_at = {
                j: Period(
                    p.label, p.kind, p.fy, p.q, d.isoformat() if (d := dates.get(j)) else p.end, p.estimate
                )
                for j, p in periods_at.items()
            }
            data_start = i + 1
    # columns with dates only: annual or quarterly from the spacing
    if any(not p.kind for p in periods_at.values()):
        ends = sorted(date.fromisoformat(p.end) for p in periods_at.values() if p.end)
        gaps = [(b - a).days for a, b in zip(ends, ends[1:], strict=False)]
        kind = kind_hint or ("Q" if gaps and min(gaps) < 200 else "FY")
        periods_at = {
            j: p if p.kind else Period(p.label, kind, p.fy, 0, p.end, p.estimate)
            for j, p in periods_at.items()
        }
    est = [j for j, p in periods_at.items() if p.estimate]
    if est:
        notes.append(f"{len(est)} estimate column(s) skipped: history takes reported periods only.")
    cols = [j for j in sorted(periods_at) if not periods_at[j].estimate]
    periods = [periods_at[j] for j in cols]
    label_col = 0
    code_col = None
    sample = [r for r in rows[data_start : data_start + 30] if r]
    for j in range(1, min(cols) if cols else 1):
        codes = [
            r[j] for r in sample if j < len(r) and isinstance(r[j], str) and MNEMONIC_RE.match(r[j].strip())
        ]
        head = str(rows[header_i][j] or "") if j < len(rows[header_i]) else ""
        if codes and (
            re.search(r"field|mnemonic|code", head, re.I) or len(codes) >= max(2, len(sample) // 3)
        ):
            code_col = j
    unit_col = next(
        (
            j
            for j in range(1, min(cols) if cols else 1)
            if j < len(rows[header_i]) and UNIT_HEADER.match(str(rows[header_i][j] or "").strip())
        ),
        None,
    )
    block_unit: UnitSpec | None = None  # from a heading over a block of rows ("KPIs (in percent)")
    read_as: dict[str, int] = {}
    statement = sheet_statement or "income"
    lines: list[Line] = []
    stack: list[tuple[int, str]] = []  # (depth, key) of lines with values, for parents
    used: set[str] = set()
    sheet = source.rsplit(" / ", 1)[-1]
    for r_i in range(data_start, len(rows)):
        row = rows[r_i]
        if not row or row[label_col] is None or not str(row[label_col]).strip():
            continue
        depth, label = _depth(str(row[label_col]))
        values = {k: x for k, j in enumerate(cols) if j < len(row) and (x := _num(row[j])) is not None}
        if not values:
            sec = _section(label)
            if sec and depth == 0:
                statement, stack = sec, []
            if depth == 0:
                block_unit = (
                    UnitSpec("pure", 0.01, None, label.strip())
                    if IN_PERCENT.search(label)
                    else _label_unit(label)[1]
                )
            continue  # a heading
        said: UnitSpec | None = None
        if unit_col is not None and unit_col < len(row):
            said = parse_unit(row[unit_col])
        if said is None:
            label, said = _label_unit(label)
        said = said or block_unit or table_unit
        code = (
            str(row[code_col]).strip()
            if code_col is not None and code_col < len(row) and row[code_col]
            else ""
        )
        std = MNEMONICS.get(code.upper()) or LABELS.get(statement, {}).get(_norm(label))
        if std is None:
            # a standard label on another statement's sheet (capex on a KPI sheet), if it is unambiguous
            hits = {m[_norm(label)] for m in LABELS.values() if _norm(label) in m}
            std = hits.pop() if len(hits) == 1 else None
        if std and std in used:
            std = None  # a second "Revenue" row (e.g. in a segment block) is a company line
        std_unit = "USD/shares" if std == "eps_diluted" else "shares" if std == "diluted_shares" else "USD"
        if std and said and said.unit != std_unit:
            std = None  # "Revenue" stated in percent is not the revenue line: a company line of its own
        unit = std_unit if std else (said.unit if said else _unit_of(label))
        if said and said.factor != 1.0:
            # a percentage or basis points: stored as a fraction, unless the cell's own % sign already did
            values = {
                k: (x if _pct_cell(row[cols[k]]) else round(x * said.factor, 10)) for k, x in values.items()
            }
            read_as[said.said or "%"] = read_as.get(said.said or "%", 0) + 1
        elif (
            not said and unit == "pure" and "%" in label and not any(_pct_cell(row[cols[k]]) for k in values)
        ):
            # the label says percent, the cells carry no sign: 45.2 is 45.2%; figures all at or under 1.5
            # are what a spreadsheet stores for percent-formatted cells (0.452), and are left as they are
            if any(abs(x) > 1.5 for x in values.values()):
                values = {k: round(x / 100, 10) for k, x in values.items()}
                read_as["% in the label"] = read_as.get("% in the label", 0) + 1
            else:
                notes.append(
                    f"{label}: figures at or under 1.5 with no % sign were read as fractions (0.45 = 45%). "
                    "If they are percentages (0.45%), state the unit (a Unit column or 'In percent')."
                )
        while stack and stack[-1][0] >= depth:
            stack.pop()
        parent = stack[-1][1] if stack else ""
        if std:
            key, line_statement = std, STD_STATEMENT.get(std, statement)
            used.add(std)
        else:
            line_statement = statement
            base = f"user.{statement}.{slug(label)}"
            key = base if base not in used else f"{base}.{slug(parent.rsplit('.', 1)[-1] or 'x')}"
            n = 2
            while key in used:
                key, n = f"{base}.{n}", n + 1
            used.add(key)
        line = Line(
            label=label,
            statement=line_statement,
            key=key,
            standard=bool(std),
            depth=depth,
            parent=parent,
            unit=unit,
            values=values,
            cells={k: f"{sheet}!{_col_name(cols[k])}{r_i + 1}" for k in values},
            mnemonic=code,
            scale=said.scale if said and said.unit == unit and unit in ("USD", "shares") else None,
        )
        lines.append(line)
        stack.append((depth, key))
    if not lines:
        return None
    for words, n in read_as.items():
        notes.append(f"{n} line(s) read as percentages or basis points ({words}) and stored as fractions.")
    return Table(source, scale, currency, periods, lines, notes)


def _col_name(j: int) -> str:
    s = ""
    j += 1
    while j:
        j, r = divmod(j - 1, 26)
        s = chr(65 + r) + s
    return s


def _where(cell: str) -> str:
    return cell if cell.startswith("page ") or not cell else f"cell {cell}"


def _cell_value(cell: Any) -> Any:
    """A worksheet cell's value; a number formatted as a percentage comes back as "45.2%", so it is read
    as the percentage it shows (a spreadsheet stores 0.452) whatever unit the headers state."""
    v = getattr(cell, "value", None)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if "%" in str(getattr(cell, "number_format", "") or ""):
            return f"{v * 100:.10g}%"
    return v


def read_file(data: bytes, filename: str) -> list[Table]:
    """Every table in an uploaded .xlsx / .xlsm / .csv file, or the reported figures in a research PDF."""
    name = filename.lower()
    if name.endswith(".pdf") or data[:5] == b"%PDF-":
        from erw.ingest import pdf_history

        return pdf_history.read(data, filename)
    if name.endswith(".csv") or name.endswith(".txt"):
        text = data.decode("utf-8-sig", errors="replace")
        rows = [list(r) for r in csv.reader(io.StringIO(text))]
        t = read_rows(rows, filename, _section(filename))
        return [t] if t else []
    from openpyxl import load_workbook

    from erw.ingest import bloomberg_model

    wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    out = []
    for ws in wb.worksheets:
        rows = [[_cell_value(c) for c in r] for r in ws.iter_rows()]
        if bloomberg_model.is_model(rows):
            model = bloomberg_model.read(rows, f"{filename} / {ws.title}")
            if model:
                out.append(model)
                continue
        title_text = " ".join(str(v) for r in rows[:6] for v in r if isinstance(v, str))
        t = read_rows(rows, f"{filename} / {ws.title}", _section(ws.title) or _section(title_text))
        if t:
            out.append(t)
    return out


# ------------------------------------------------------------------------------------------ to facts
def _period_string(p: Period, prev_end: str, stock: bool) -> str:
    if p.end:
        if stock:
            return f"at {p.end}"
        end = date.fromisoformat(p.end)
        if prev_end:
            start = date.fromisoformat(prev_end) + timedelta(days=1)
        else:
            start = end - timedelta(days=364 if p.kind == "FY" else 90)
        months = (end - start).days
        if p.kind == "FY" or months > 300:
            return f"FY {start.isoformat()}..{end.isoformat()}"
        return f"3M {start.isoformat()}..{end.isoformat()}"
    yy = p.fy
    return f"FY{yy}" if p.kind == "FY" else f"Q{p.q} FY{yy}"


def fact_rows(table: Table, filename: str) -> list[tuple[Line, list[dict[str, Any]]]]:
    """Each line with its fact rows (values in $ millions for money, as in the file otherwise)."""
    from erw.engine.statements import STOCK_KEYS

    out = []
    for line in table.lines:
        stock = line.key in STOCK_KEYS or (not line.standard and line.statement == "balance")
        vals = dict(line.values)
        if line.standard and line.key in OUTFLOW_KEYS and vals and all(v <= 0 for v in vals.values()):
            vals = {k: -v for k, v in vals.items()}  # outflows shown negative in the file; stored positive
        rows = []
        for k, v in sorted(vals.items()):
            p = table.periods[k]
            same_kind = [q for q in table.periods[:k] if q.kind == p.kind and q.end]
            prev_end = same_kind[-1].end if same_kind else ""
            if (
                p.kind == "FY"
                and prev_end
                and (date.fromisoformat(p.end or prev_end) - date.fromisoformat(prev_end)).days > 380
            ):
                prev_end = ""
            if (
                p.kind == "Q"
                and prev_end
                and (date.fromisoformat(p.end or prev_end) - date.fromisoformat(prev_end)).days > 120
            ):
                prev_end = ""
            by = line.scale or table.scale
            if line.unit == "USD":
                value, unit, scale = round(v * by / 1_000_000, 6), table.currency, 1_000_000
            elif line.unit == "shares":
                value, unit, scale = round(v * by / 1_000_000, 6), "shares", 1_000_000
            else:
                value, unit, scale = v, line.unit, 1
            row: dict[str, Any] = {
                "line_item": line.key,
                "period": _period_string(p, prev_end, stock),
                "value": value,
                "unit": unit,
                "scale": scale,
                "source": f"Imported from {table.source}, {_where(line.cells.get(k, ''))} ({p.label})",
                "status": "approved",
            }
            if not line.standard:
                row.update(
                    {
                        "line_label": line.label,
                        "statement": line.statement,
                        "parent": line.parent,
                        "kind": "stock" if stock else "flow",
                        "style": line.style
                        or (
                            "ratio"
                            if line.unit == "pure"
                            else "per_share"
                            if line.unit == "USD/shares"
                            else "item"
                        ),
                    }
                )
            rows.append(row)
        if rows:
            out.append((line, rows))
    return out


def _cells(facts: list[dict[str, Any]], fy_ends: list[str]) -> dict[str, dict[tuple[str, int, int], float]]:
    """line key -> statement column -> value, as the statements would show them (last fact wins)."""
    from erw.engine import statements as S

    out: dict[str, dict[tuple[str, int, int], float]] = {}
    for f in S._facts(facts, include_proposed=True, lay=S.layout(facts, include_proposed=True)):
        if f.cell.status == "rejected":
            continue
        col = S._column(f.parsed, fy_ends)
        if col is not None:
            out.setdefault(f.key, {})[col.key] = f.cell.value
    return out


def reconcile_lines(
    tables: list[Table], current_facts: list[dict[str, Any]]
) -> tuple[dict[str, str], list[str]]:
    """Company lines in the file that the run already has under another id (the filing's own segment or
    statement line with the same figures): file key -> existing key, and a note per match. A line matches
    when it shares at least one period with an existing company line on the same statement and every
    shared period agrees (0.5%)."""
    from erw.engine import statements as S

    if not current_facts:
        return {}, []
    lay = S.layout(current_facts, include_proposed=True)
    fy_ends = S._fy_ends(S._facts(current_facts, include_proposed=True))
    custom = {k: v for k, v in _cells(current_facts, fy_ends).items() if k in lay.custom}
    out: dict[str, str] = {}
    notes: list[str] = []
    taken: set[str] = set()
    for table in tables:
        for line, rows in fact_rows(table, ""):
            if line.standard:
                continue
            mine = _cells(rows, fy_ends).get(line.key, {})
            best, best_score = "", (0, 0.0)
            words = set(_norm(line.label).split())
            for key, cells in custom.items():
                if key in taken or (lay.statement_of(key) or "segments") != line.statement:
                    continue
                shared = [c for c in mine if c in cells]
                if not any(abs(cells[c]) >= 1 for c in shared) or any(
                    abs(mine[c] - cells[c]) > max(0.005 * abs(cells[c]), 0.5) for c in shared
                ):
                    continue  # nothing in common, a figure that disagrees, or only zeros and fractions
                theirs = set(_norm(lay.defs[key].label if key in lay.defs else key).split())
                score = (len(shared), len(words & theirs) / max(len(words | theirs), 1))
                if score > best_score:
                    best, best_score = key, score
            if best:
                out[line.key] = best
                taken.add(best)
                label = lay.defs[best].label if best in lay.defs else best
                notes.append(label if _norm(label) == _norm(line.label) else f"{line.label} = {label}")
    return out, notes


def _apply_matches(
    table: Table, matched: dict[str, str], current_lines: list[dict[str, Any]] | None = None
) -> None:
    """Point the file's lines at the run's lines they matched: a matched line keeps the run's place, and its
    parts (lines under it in the file) go right under it; without the run's layout they are left to the
    statements to place under their parent."""
    placed = {
        str(ln.get("line_id")): (float(ln["order"]), int(ln.get("depth") or 0))
        for ln in current_lines or []
        if isinstance(ln.get("order"), (int, float)) and ln.get("status", "approved") != "rejected"
    }
    parent_of = {}
    for line in table.lines:
        line.parent = matched.get(line.parent, line.parent)
        parent_of[line.key] = line.parent
    under: dict[str, int] = {}
    # a statement the run already lays out from the filing keeps that layout; the file's order is used
    # only for statements the run has no layout for
    laid_out = {
        str(ln.get("statement"))
        for ln in current_lines or []
        if isinstance(ln.get("order"), (int, float)) and ln.get("status", "approved") != "rejected"
    }
    layout = []
    for spec in table.layout:
        if spec["line_id"] in matched:
            continue  # the run's line keeps its place
        if spec.get("statement") != "segments" and spec.get("statement") in laid_out:
            continue
        parent = parent_of.get(spec["line_id"], "")
        if parent in matched.values():
            if parent not in placed:
                continue
            order, depth = placed[parent]
            under[parent] = under.get(parent, 0) + 1
            spec = {**spec, "order": order + under[parent] / 1000, "depth": depth + 1}
        layout.append(spec)
    # a heading left with nothing under it goes too
    table.layout = [
        spec
        for i, spec in enumerate(layout)
        if spec.get("style") != "heading" or (i + 1 < len(layout) and layout[i + 1].get("style") != "heading")
    ]


DESCRIPTIVE = ("line_label", "statement", "parent", "kind", "style")


def import_proposals(
    tables: list[Table],
    current_facts: list[dict[str, Any]],
    filename: str,
    tolerance: float = 0.0001,
    current_lines: list[dict[str, Any]] | None = None,
) -> tuple[list[Proposal], list[str]]:
    """Proposals for what is new or different, and notes for the analyst (``current_lines``: the run's
    statement layout, so parts of a matched line can go right under it).

    Before comparing, the file is reconciled with the run: fiscal year ends a few days off the filed ones
    are moved onto them, and company lines whose figures match a line the run already has (the filing's
    segment or statement lines) fill that line instead of adding a copy. Simple tables give one proposal
    per line; a Bloomberg model gives one proposal per statement for new figures, one per line whose
    figures differ from the run, and one for the Segments & KPIs layout with its checks."""
    from erw.engine import statements as S
    from erw.ingest.bloomberg_model import snap_ends

    notes: list[str] = []
    proposals: list[Proposal] = []
    same = 0
    fy_ends = S._fy_ends(S._facts(current_facts, include_proposed=True)) if current_facts else []
    for table in tables:
        moved = snap_ends(table, fy_ends) if fy_ends else 0
        if moved:
            notes.append(f"{table.source}: {moved} fiscal year end(s) moved onto the filed dates.")
    matched, match_notes = reconcile_lines(tables, current_facts)
    filed_years = {
        str(f["period"]).rsplit("..", 1)[-1]: str(f["period"])
        for f in current_facts
        if re.match(r"^FY \d{4}-\d{2}-\d{2}\.\.\d{4}-\d{2}-\d{2}$", str(f.get("period", "")))
    }
    # a report's "FY2025" is the filed fiscal year that ends in 2025
    filed_years.update({f"FY{end[:4]}": period for end, period in filed_years.items()})
    for table in tables:
        _apply_matches(table, matched, current_lines)
        notes += [f"{table.source}: {n}" for n in table.notes]
        grouped: dict[str, list[tuple[Line, list[dict[str, Any]]]]] = {}
        for line, rows in fact_rows(table, filename):
            if line.key in matched:
                line.key = matched[line.key]
                rows = [
                    {**{k: v for k, v in r.items() if k not in DESCRIPTIVE}, "line_item": line.key}
                    for r in rows
                ]
            # the run's own wording of a fiscal year with the same end ("FY 2022-12-03..2023-12-01")
            rows = [
                {**r, "period": filed_years.get(r["period"].rsplit("..", 1)[-1], r["period"])}
                if r["period"].startswith("FY")
                else r
                for r in rows
            ]
            old = S.existing_values(current_facts, rows)
            keep, new_n, diffs = [], 0, []
            for row, prev in zip(rows, old, strict=True):
                if prev is None:
                    keep.append(row)
                    new_n += 1
                    continue
                cur_v, cur_src = prev
                if abs(cur_v - row["value"]) <= max(
                    tolerance * abs(cur_v), 0.5 if row["unit"] not in ("pure", "USD/shares") else 1e-4
                ):
                    same += 1
                    continue
                keep.append(
                    {
                        **row,
                        "reported_value": cur_v,
                        "adjustment": {
                            "reason": f"Imported value replaces {cur_v:,.2f} ({cur_src[:120]})",
                            "source": "import",
                        },
                    }
                )
                diffs.append(f"{row['period']}: {cur_v:,.2f} -> {row['value']:,.2f}")
            if not keep:
                continue
            if table.kind != "table" and not diffs:
                grouped.setdefault(line.statement, []).append((line, keep))
                continue
            what = []
            if new_n:
                what.append(f"{new_n} new period(s)")
            if diffs:
                more = " ..." if len(diffs) > 4 else ""
                what.append(f"{len(diffs)} value(s) differ from the run ({'; '.join(diffs[:4])}{more})")
            where = (
                "standard line" if line.standard else f"company line on {line.statement.replace('_', ' ')}"
            )
            proposals.append(
                Proposal(
                    agent_id=AGENT_ID,
                    target_path="facts[]",
                    proposed_value=keep,
                    rationale=(
                        f"{line.label} ({where}{', under ' + line.parent if line.parent else ''}) from "
                        f"{table.source}: {', '.join(what)}. Accepting updates the statements; "
                        "a replaced value is kept on the fact as reported_value."
                    ),
                    evidence=_evidence(filename, line, keep),
                    claim_type=ClaimType.REPORTED_FACT,
                    confidence=0.8,
                )
            )
        for statement, items in grouped.items():
            rows = [r for _, keep in items for r in keep]
            names = [ln.label for ln, _ in items]
            shown = ", ".join(names[:8]) + (f" and {len(names) - 8} more" if len(names) > 8 else "")
            proposals.append(
                Proposal(
                    agent_id=AGENT_ID,
                    target_path="facts[]",
                    proposed_value=rows,
                    rationale=(
                        f"{len(rows)} figure(s) the run doesn't have yet for {len(items)} line(s) on the "
                        f"{STATEMENT_TITLES.get(statement, statement)} from {table.source}: {shown}."
                    ),
                    evidence=[e for ln, keep in items[:6] for e in _evidence(filename, ln, keep)[:2]],
                    claim_type=ClaimType.REPORTED_FACT,
                    confidence=0.8,
                )
            )
        if table.layout:
            proposals.append(
                Proposal(
                    agent_id=AGENT_ID,
                    target_path="lines[]",
                    proposed_value=[{**spec, "status": "approved"} for spec in table.layout],
                    rationale=(
                        f"Segments & KPIs layout from {table.source}: "
                        f"{sum(s.get('style') == 'heading' for s in table.layout)} headings, each segment "
                        "under the breakdown it belongs to and its parts indented under it."
                        + "".join(f" {c}." for c in table.checks)
                    ),
                    evidence=[Evidence(source_type="user_upload", ref=filename, locator=table.source)],
                    claim_type=ClaimType.REPORTED_FACT,
                    confidence=0.8,
                )
            )
        notes += [f"Check: {c}." for c in table.checks]
    if match_notes:
        names = list(dict.fromkeys(match_notes))
        notes.append(
            f"Reconciled {len(match_notes)} line(s) with the run's own lines (same figures, so the file "
            f"fills them instead of adding copies): {'; '.join(names[:15])}"
            + (" ..." if len(names) > 15 else "")
            + "."
        )
    if same:
        notes.append(f"{same} value(s) already in the run with the same figure; not proposed again.")
    return proposals, notes


STATEMENT_TITLES = {
    "income": "income statement",
    "balance": "balance sheet",
    "cash_flow": "cash flow statement",
    "segments": "Segments & KPIs tab",
}


def _evidence(filename: str, line: Line, rows: list[dict[str, Any]]) -> list[Evidence]:
    return [
        Evidence(
            source_type="user_upload",
            ref=filename,
            locator=r["source"].rsplit("cell ", 1)[-1],
            quote=f"{line.label} {r['period']}: {r['value']:,.2f}",
        )
        for r in rows[:12]
    ]
