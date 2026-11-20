"""Financial data the analyst brings in: an Excel or CSV export (e.g. Bloomberg FA / BDH, FactSet, Capital
IQ, or a hand-made sheet) turned into Stage 3 facts that update the three statements and the
Segments & KPIs tab.

The reader is deliberately tolerant, because every terminal exports a little differently:

* one table per sheet: a header row of periods (``FY 2024``, ``Q1 2025``, ``1Q25``, ``FY 2026 E``, dates
  such as ``01/25/2026`` or real Excel dates) and line items down the first text column;
* an optional "12 Months Ending" / "3 Months Ending" row under the header gives the period end dates;
* an optional field-code column (Bloomberg mnemonics such as ``SALES_REV_TURN``) improves matching;
* "In Millions of USD" / "Thousands" / "Billions" anywhere above the table sets the scale;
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


@dataclass
class Table:
    source: str  # "file.xlsx / Income - Adjusted"
    scale: int  # multiplier from the file's figures to units (USD 1_000_000 for "In Millions")
    currency: str
    periods: list[Period]
    lines: list[Line]
    notes: list[str] = field(default_factory=list)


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
    top = [str(v) for r in rows[: header_i + 1] for v in r if isinstance(v, str)]
    scale, currency = _scale(top)
    notes: list[str] = []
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
            continue  # a heading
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
            unit=_unit_of(label)
            if not std
            else ("USD/shares" if std == "eps_diluted" else "shares" if std == "diluted_shares" else "USD"),
            values=values,
            cells={k: f"{sheet}!{_col_name(cols[k])}{r_i + 1}" for k in values},
            mnemonic=code,
        )
        lines.append(line)
        stack.append((depth, key))
    if not lines:
        return None
    return Table(source, scale, currency, periods, lines, notes)


def _col_name(j: int) -> str:
    s = ""
    j += 1
    while j:
        j, r = divmod(j - 1, 26)
        s = chr(65 + r) + s
    return s


def read_file(data: bytes, filename: str) -> list[Table]:
    """Every table in an uploaded .xlsx / .xlsm / .csv file."""
    name = filename.lower()
    if name.endswith(".csv") or name.endswith(".txt"):
        text = data.decode("utf-8-sig", errors="replace")
        rows = [list(r) for r in csv.reader(io.StringIO(text))]
        t = read_rows(rows, filename, _section(filename))
        return [t] if t else []
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    out = []
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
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
            if line.unit == "USD":
                value, unit, scale = round(v * table.scale / 1_000_000, 6), table.currency, 1_000_000
            elif line.unit == "shares":
                value, unit, scale = round(v * table.scale / 1_000_000, 6), "shares", 1_000_000
            else:
                value, unit, scale = v, line.unit, 1
            row: dict[str, Any] = {
                "line_item": line.key,
                "period": _period_string(p, prev_end, stock),
                "value": value,
                "unit": unit,
                "scale": scale,
                "source": f"Imported from {table.source}, cell {line.cells.get(k, '')} ({p.label})",
                "status": "approved",
            }
            if not line.standard:
                row.update(
                    {
                        "line_label": line.label,
                        "statement": line.statement,
                        "parent": line.parent,
                        "kind": "stock" if stock else "flow",
                        "style": "ratio"
                        if line.unit == "pure"
                        else "per_share"
                        if line.unit == "USD/shares"
                        else "item",
                    }
                )
            rows.append(row)
        if rows:
            out.append((line, rows))
    return out


def import_proposals(
    tables: list[Table], current_facts: list[dict[str, Any]], filename: str, tolerance: float = 0.0001
) -> tuple[list[Proposal], list[str]]:
    """Proposals (one per line) for what is new or different, and notes for the analyst."""
    from erw.engine.statements import existing_values

    notes: list[str] = []
    proposals: list[Proposal] = []
    same = 0
    for table in tables:
        notes += [f"{table.source}: {n}" for n in table.notes]
        for line, rows in fact_rows(table, filename):
            old = existing_values(current_facts, rows)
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
                    evidence=[
                        Evidence(
                            source_type="user_upload",
                            ref=filename,
                            locator=r["source"].rsplit("cell ", 1)[-1],
                            quote=f"{line.label} {r['period']}: {r['value']:,.2f}",
                        )
                        for r in keep[:12]
                    ],
                    claim_type=ClaimType.REPORTED_FACT,
                    confidence=0.8,
                )
            )
    if same:
        notes.append(f"{same} value(s) already in the run with the same figure; not proposed again.")
    return proposals, notes
