"""Bloomberg model exports (the Excel add-in's "Multiple Periods" sheet, file names like ``MODL_ADBE_US``):
one sheet holding highlights, segment and regional breakdowns, the income statement, non-GAAP results and
adjustments, the condensed balance sheet and cash flow statement.

The layout is recognised by its header: a "12 Months Ending" row of period end dates beside a "Field
Expression" (the Bloomberg mnemonic) and "Segment Id" column, under a row of ``2025 A (Rep)`` /
``2026 A (Fwd)`` labels. From that:

* section headings ("Income Statement", "Condensed Balance Sheet", "Adjusted Results", "Regional
  Breakdown" ...) decide each line's statement; the field code maps lines to the standard rows;
* forecast (``Fwd``) columns, ratios, margins and growth rates are left out (history is reported figures;
  the engine derives ratios), and a line repeated in another section is read once;
* rows with a Segment Id are segment figures: rows sharing an id are one segment (its revenue, cost of
  revenue, gross profit, ARR ...), named after the block heading above them or their own label;
* segments are grouped into breakdowns that add up to total revenue (subscription / product / services,
  the reportable segments, regions ...), and segments that add up to another segment are nested under it
  (Creative Cloud + Document Cloud = Digital Media); each breakdown gets one heading per measure on the
  Segments & KPIs tab and a per-year check against the reported totals.

The result is a ``user_import.Table`` (lines with their values and cells) plus a layout for the Segments &
KPIs tab and the checks, so the import's proposals, reconciliation and approval work as for any import.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from itertools import combinations
from typing import Any

from erw.ingest import user_import as U

ENDING_RE = re.compile(r"months?\s+ending", re.I)
FORECAST_RE = re.compile(r"\((?:fwd|est|e|best)\)|\bfwd\b|\bestimate", re.I)
LAYOUT_ORDER = 10_000  # after the filing's own Segments & KPIs lines

# Bloomberg field codes -> standard rows, beyond user_import.MNEMONICS (codes the model sheet uses)
CODES: dict[str, str] = {
    **U.MNEMONICS,
    "IS_COMP_SALES": "revenue",
    "IS_TOT_OPER_EXP": "total_opex",
    "IS_OPEX_R_AND_D_GAAP": "rd",
    "IS_EBIT_AS_REPORTED": "operating_income",
    "IS_COMP_NET_INCOME_GAAP": "net_income",
    "IS_COMP_EPS_GAAP": "eps_diluted",
    "CB_IS_ADJ_DILUTED_AVG_SHS": "diluted_shares",
    "CB_BS_PP_AND_E_NET": "ppe",
    "BS_OTHER_INTANGIBLE_ASSETS": "intangibles",
    "BS_ST_DEBT": "current_debt",
    "BS_LONG_TERM_BORROWINGS": "long_term_debt",
    "CB_BS_LT_BORROWING": "long_term_debt",
    "BS_TOTAL_LIABILITIES": "total_liabilities",
    "BS_SHAREHOLDER_EQY_ENDING_PERIOD": "equity",
    "HEADLINE_CAPEX": "capex",
    "HEADLINE_FCF": "fcf",
    "CB_CF_NET_CASH_INVESTING_ACT": "cfi",
    "CF_NET_CSH_PROV_BY_FINANCING_ACT": "cff",
}
# on the cash flow statement, net income is the cash flow's first line
CASH_FLOW_CODES = {"IS_COMP_NET_INCOME_GAAP": "cf_net_income", "NET_INCOME": "cf_net_income"}
STANDARD_STATEMENTS = ("income", "balance", "cash_flow")

SEGMENT_MEASURES = {
    "SALES_REV_TURN": "revenue",
    "IS_COGS_TO_FE_AND_PP_AND_G": "cogs",
    "IS_COG_AND_SERVICES_SALES": "cogs",
    "CB_IS_GROSS_PROFIT": "gross_profit",
    "GROSS_PROFIT": "gross_profit",
    "IS_OPER_INC": "operating_income",
    "IS_EBIT_AS_REPORTED": "operating_income",
    "IS_ANNUALIZED_RECURRING_REV": "arr",
}
MEASURE_TITLES = {
    "revenue": "Revenue",
    "cogs": "Cost of revenue",
    "gross_profit": "Gross profit",
    "operating_income": "Operating income",
    "arr": "Annualized recurring revenue",
}
# a segment row labelled with a measure word takes the segment's name from the block heading above it
MEASURE_WORDS = {
    "revenue",
    "revenues",
    "sales",
    "net sales",
    "total revenue",
    "cost of revenue",
    "cost of revenues",
    "cost of sales",
    "gross profit",
    "operating income",
    "annualized recurring revenue",
    "arr",
    "net new arr",
}

SECTIONS: list[tuple[str, re.Pattern[str]]] = [
    ("nongaap", re.compile(r"adjusted results|non.?gaap|adjustments", re.I)),
    ("income", re.compile(r"income statement|profit and loss|statement of operations", re.I)),
    ("balance", re.compile(r"balance sheet|financial position", re.I)),
    ("cash_flow", re.compile(r"cash flow statement|statement of cash flows", re.I)),
    ("breakdown", re.compile(r"breakdown|segment|disclosure|by product|by geograph|by region", re.I)),
    ("kpi", re.compile(r"highlights|metrics|statistics|reference items|\bkpis?\b|operating data", re.I)),
]
DERIVED_RE = re.compile(r"\bdays\b|turnover|per share|book value per", re.I)
KEEP_PER_SHARE_RE = re.compile(r"\beps\b|dividend", re.I)


def is_model(rows: list[list[Any]]) -> bool:
    """Whether a sheet is a Bloomberg model export (see the module docstring)."""
    for row in rows[:12]:
        cells = [str(v).strip().lower() for v in row if isinstance(v, str)]
        if (
            row
            and ENDING_RE.search(str(row[0] or ""))
            and ("segment id" in cells or "field expression" in cells)
        ):
            return True
    return False


@dataclass
class _Row:
    i: int  # row index in the sheet (0-based)
    depth: int
    label: str
    code: str
    seg: str
    values: dict[int, float]
    section: str  # income | balance | cash_flow | nongaap | kpi | breakdown
    section_title: str
    block: str  # the sub-heading above the row ("Subscription", "Assets")
    parent_i: int | None = None  # row index of the parent line
    statement: str = ""
    std: str | None = None


@dataclass
class _Member:
    seg: str
    name: str
    section_title: str
    order: int
    parent: str = ""  # seg id of the segment it is part of
    values: dict[str, dict[int, float]] = field(default_factory=dict)  # measure -> period -> value
    cells: dict[str, dict[int, str]] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)  # measure -> row label


def _section(text: str) -> tuple[str, str] | None:
    for kind, rx in SECTIONS:
        if rx.search(text):
            return kind, text
    return None


def _derived(label: str) -> bool:
    if U._unit_of(label) == "pure":
        return True
    return bool(DERIVED_RE.search(label)) and not KEEP_PER_SHARE_RE.search(label)


def read(rows: list[list[Any]], source: str) -> U.Table | None:
    """The model sheet as a ``Table`` with a Segments & KPIs layout and checks (None if it isn't one)."""
    head_i = next(
        (
            i
            for i, r in enumerate(rows[:12])
            if r and ENDING_RE.search(str(r[0] or "")) and sum(U._date(v) is not None for v in r) >= 2
        ),
        -1,
    )
    if head_i < 0:
        return None
    head = rows[head_i]
    above = rows[head_i - 1] if head_i else []
    top = [str(v) for r in rows[: head_i + 1] for v in r if isinstance(v, str)]
    scale, currency = U._scale(top)
    lower = [str(v).strip().lower() if isinstance(v, str) else "" for v in head]
    code_col = lower.index("field expression") if "field expression" in lower else None
    seg_col = lower.index("segment id") if "segment id" in lower else None
    months = re.search(r"(\d+)\s*months?", str(head[0]), re.I)
    kind = "FY" if not months or int(months.group(1)) >= 12 else "Q"
    periods: list[U.Period] = []
    cols: list[int] = []
    forecast: list[str] = []
    for j, v in enumerate(head):
        d = U._date(v)
        if d is None or j == 0:
            continue
        label = str(above[j]) if j < len(above) and above[j] is not None else d.isoformat()
        if FORECAST_RE.search(label):
            forecast.append(label)
            continue
        periods.append(U.Period(label, kind, d.year, end=d.isoformat()))
        cols.append(j)
    notes: list[str] = []
    if forecast:
        notes.append(
            f"{len(forecast)} forecast column(s) left out ({', '.join(forecast)}): history takes reported "
            "years only."
        )
    sheet = source.rsplit(" / ", 1)[-1]

    # ---- pass 1: every row with its section, block, parent and values
    parsed: list[_Row] = []
    section, section_title, block = "kpi", "", ""
    stack: list[tuple[int, int]] = []  # (depth, row index) of lines, for parents
    skipped = 0
    for i in range(head_i + 1, len(rows)):
        row = rows[i]
        if not row or row[0] is None or not str(row[0]).strip():
            continue
        raw = str(row[0])
        depth = (len(raw) - len(raw.lstrip(" "))) // 2
        label = raw.strip()
        code = (
            str(row[code_col]).strip()
            if code_col is not None and code_col < len(row) and row[code_col]
            else ""
        )
        seg = str(row[seg_col]).strip() if seg_col is not None and seg_col < len(row) and row[seg_col] else ""
        values = {k: x for k, j in enumerate(cols) if j < len(row) and (x := U._num(row[j])) is not None}
        any_value = any(U._num(v) is not None for v in row[1:] if not isinstance(v, str))
        if not code and not any_value:
            if label.lower().startswith("source:"):
                continue
            sec = _section(label)
            if sec:
                section, section_title = sec
                block = ""
            else:
                block = label
            stack = []
            continue
        if not values or _derived(label):
            skipped += bool(values)
            continue
        while stack and stack[-1][0] >= depth:
            stack.pop()
        r = _Row(
            i, depth, label, code, seg, values, section, section_title, block, stack[-1][1] if stack else None
        )
        parsed.append(r)
        stack.append((depth, i))
    if skipped:
        notes.append(
            f"{skipped} ratio, margin, growth or per-share row(s) left out: the statements derive them."
        )

    plain = [r for r in parsed if not r.seg]
    members = _members([r for r in parsed if r.seg], cols, sheet)
    lines, layout = _plain_lines(plain, cols, sheet)
    total = {
        m: next((ln.values for ln in lines if ln.key == m), {})
        for m in ("revenue", "cogs", "gross_profit", "operating_income", "net_income")
    }
    # revenue lines a breakdown may add up to instead of total revenue (net sales, product revenue ...)
    alts = [
        (ln.label, ln.values)
        for ln in lines
        if ln.statement == "income" and not ln.standard and ln.parent == "revenue" and ln.unit == "USD"
    ]
    seg_lines, seg_layout, checks = _segment_lines(members, total, periods, {ln.key for ln in lines}, alts)
    lines += seg_lines
    for n, spec in enumerate(layout + seg_layout):
        spec["order"] = LAYOUT_ORDER + n
    if not lines:
        return None
    t = U.Table(source, scale, currency, periods, lines, notes)
    t.layout = layout + seg_layout
    t.checks = checks
    t.kind = "bloomberg_model"
    return t


# ------------------------------------------------------------------------------------- plain lines
def _statement_of(r: _Row) -> str:
    if r.section in STANDARD_STATEMENTS:
        return r.section
    if r.section == "kpi" and r.code.startswith(("CF_", "CB_CF_")):
        return "cash_flow"
    return "segments"


def _standard_of(r: _Row, statement: str) -> str | None:
    if r.section == "nongaap":
        return None  # adjusted figures are not the GAAP lines
    norm = U._norm(r.label)
    if statement == "balance" and norm.startswith("total liabilities and"):
        return "liabilities_and_equity"
    code = r.code.upper()
    if statement == "cash_flow" and code in CASH_FLOW_CODES:
        return CASH_FLOW_CODES[code]
    if code in CODES:
        return CODES[code]
    if statement in STANDARD_STATEMENTS:
        return U.LABELS.get(statement, {}).get(norm)
    return None


def _plain_lines(rows: list[_Row], cols: list[int], sheet: str) -> tuple[list[U.Line], list[dict[str, Any]]]:
    """Lines without a segment id: statement lines, KPIs and non-GAAP figures. A line repeated in another
    section (highlights, reference items) is read once, from its last appearance."""
    for r in rows:
        r.statement = _statement_of(r)
        r.std = _standard_of(r, r.statement)
    # two rows claiming one standard row with different figures (Total Revenue and Net Sales): the row
    # whose field code maps there keeps it, else the first; the other becomes a company line
    claims: dict[str, list[_Row]] = {}
    for r in rows:
        if r.std:
            claims.setdefault(r.std, []).append(r)
    for std, rs in claims.items():
        if len({tuple(sorted(r.values.items())) for r in rs}) < 2:
            continue
        by_code = [r for r in rs if CASH_FLOW_CODES.get(r.code.upper(), CODES.get(r.code.upper())) == std]
        winner = (by_code or rs)[0]
        for r in rs:
            if r.values != winner.values:
                r.std = None
    # the same figure in two places: keep the last
    ident: dict[int, tuple[Any, ...]] = {}
    last: dict[tuple[Any, ...], _Row] = {}
    for r in rows:
        k: tuple[Any, ...] = ("std", r.std) if r.std else ("code", r.code or U._norm(r.label), r.seg)
        prev = last.get(k)
        if prev is not None and not r.std and prev.values != r.values:
            k = (*k, r.i)  # same code, different figures: a different line
        ident[r.i] = k
        last[k] = r
    kept = [r for r in rows if last[ident[r.i]] is r]
    key_of: dict[tuple[Any, ...], str] = {}
    used: set[str] = set()
    lines: list[U.Line] = []
    layout: list[dict[str, Any]] = []
    heading_for: dict[str, str] = {}
    by_i = {r.i: r for r in rows}
    for r in kept:
        parent_row = by_i.get(r.parent_i) if r.parent_i is not None else None
        parent = key_of.get(ident[parent_row.i], "") if parent_row else ""
        if r.std:
            key = r.std
        else:
            label = r.label
            if r.section == "nongaap" and re.search(r"adjusted|non.?gaap", r.section_title, re.I):
                label = label if re.match(r"(adjusted|non.?gaap)\b", label, re.I) else f"Adjusted {label}"
            r.label = label
            base = f"user.{r.statement}.{U.slug(label)}"
            key, n = base, 2
            if key in used and parent:
                key = f"{base}.{U.slug(parent.rsplit('.', 1)[-1])}"
            while key in used:
                key, n = f"{base}.{n}", n + 1
        used.add(key)
        key_of[ident[r.i]] = key
        depth = 0
        p = parent_row
        while p is not None:
            depth += 1
            p = by_i.get(p.parent_i) if p.parent_i is not None else None
        unit = (
            U._unit_of(r.label)
            if not r.std
            else (
                "USD/shares" if r.std == "eps_diluted" else "shares" if r.std == "diluted_shares" else "USD"
            )
        )
        lines.append(
            U.Line(
                label=r.label,
                statement=U.STD_STATEMENT.get(r.std, r.statement) if r.std else r.statement,
                key=key,
                standard=bool(r.std),
                depth=depth,
                parent=parent,
                unit=unit,
                values=dict(r.values),
                cells={k: f"{sheet}!{U._col_name(cols[k])}{r.i + 1}" for k in r.values},
                mnemonic=r.code,
            )
        )
        line_statement = U.STD_STATEMENT.get(r.std, r.statement) if r.std else r.statement
        if r.statement in STANDARD_STATEMENTS and line_statement == r.statement:
            layout.append(
                {"line_id": key, "statement": r.statement, "label": r.label, "depth": depth}
                | ({} if r.std else {"style": "item"})  # a standard row keeps its own style (subtotals)
            )
        if r.statement == "segments" and not r.std:
            title = r.section_title or "Company figures"
            if title not in heading_for:
                hid = f"user.segments.h.{U.slug(title)}"
                while hid in used:
                    hid += "_2"
                used.add(hid)
                heading_for[title] = hid
                layout.append(_heading(hid, title))
            layout.append(
                {
                    "line_id": key,
                    "statement": "segments",
                    "label": r.label,
                    "style": "item",
                    "depth": depth + 1,
                }
            )
    return lines, layout


def _heading(line_id: str, label: str) -> dict[str, Any]:
    return {"line_id": line_id, "statement": "segments", "label": label, "style": "heading", "depth": 0}


# ----------------------------------------------------------------------------------------- segments
def _members(rows: list[_Row], cols: list[int], sheet: str) -> dict[str, _Member]:
    """Segments by id, in the order they last appear (the breakdowns come after the highlights)."""
    out: dict[str, _Member] = {}
    block_member: dict[tuple[str, str], str] = {}  # (section title, block) -> seg id of the block's segment
    for n, r in enumerate(rows):
        measure = SEGMENT_MEASURES.get(r.code.upper()) or U.slug(r.label)
        generic = U._norm(r.label) in MEASURE_WORDS
        bkey = (r.section_title, r.block)
        if generic:
            name = (
                r.block if r.block and U._norm(r.block) not in MEASURE_WORDS else r.section_title or r.label
            )
            block_member.setdefault(bkey, r.seg)
        else:
            name = r.label
        m = out.get(r.seg)
        if m is None:
            m = out[r.seg] = _Member(r.seg, name, r.section_title, n)
        else:
            m.order, m.section_title = n, r.section_title
            if generic and U._norm(m.name) in MEASURE_WORDS:
                m.name = name
        owner = block_member.get(bkey)
        if owner and owner != r.seg and not generic:
            m.parent = owner  # a named line inside another segment's block is part of that segment
        m.values[measure] = dict(r.values)
        m.cells[measure] = {k: f"{sheet}!{U._col_name(cols[k])}{r.i + 1}" for k in r.values}
        m.labels[measure] = r.label
    return out


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(0.003 * abs(b), 1.0)


def _partitions(
    members: list[_Member], totals: list[tuple[str, dict[int, float]]]
) -> tuple[
    list[list[_Member]], dict[str, list[_Member]], list[_Member], dict[int, tuple[str, dict[int, float]]]
]:
    """Breakdowns that add up to a revenue total (total revenue first, then other revenue lines such as net
    sales; consecutive segments first), segments that add up to another segment, what is left, and which
    total each breakdown adds up to (by ``id`` of the group)."""
    tops = [m for m in members if not m.parent and m.values.get("revenue")]
    groups: list[list[_Member]] = []
    against: dict[int, tuple[str, dict[int, float]]] = {}
    remaining = list(tops)
    for name, total in totals:
        for y in sorted(total, reverse=True):
            while True:
                cand = [m for m in remaining if y in m.values["revenue"]]
                found: list[_Member] | None = None
                for size in range(2, len(cand) + 1):
                    for s in range(len(cand) - size + 1):
                        w = cand[s : s + size]
                        if _close(sum(m.values["revenue"][y] for m in w), total[y]):
                            found = w
                            break
                    if found:
                        break
                if not found:
                    break
                groups.append(found)
                against[id(found)] = (name, total)
                remaining = [m for m in remaining if m not in found]
    years = sorted({y for _, t in totals for y in t}, reverse=True)
    nested: dict[str, list[_Member]] = {}
    grouped = [m for g in groups for m in g]
    for y in years:
        for p in sorted(grouped, key=lambda m: -abs(m.values["revenue"].get(y, 0.0))):
            if y not in p.values["revenue"] or p.seg in nested:
                continue
            lo = [m for m in remaining if y in m.values["revenue"]][:12]
            for size in range(2, len(lo) + 1):
                hit = next(
                    (
                        c
                        for c in combinations(lo, size)
                        if _close(sum(m.values["revenue"][y] for m in c), p.values["revenue"][y])
                    ),
                    None,
                )
                if hit:
                    nested[p.seg] = list(hit)
                    remaining = [m for m in remaining if m not in hit]
                    break
    return groups, nested, remaining, against


def _years(periods: list[U.Period], ks: list[int]) -> str:
    if not ks:
        return "no year"
    labels = [f"FY{periods[k].fy}" if periods[k].kind == "FY" else periods[k].label for k in sorted(ks)]
    return labels[0] if len(labels) == 1 else f"{labels[0]}-{labels[-1]}"


def _segment_lines(
    members: dict[str, _Member],
    total: dict[str, dict[int, float]],
    periods: list[U.Period],
    taken: set[str],
    alts: list[tuple[str, dict[int, float]]] = (),  # type: ignore[assignment]
) -> tuple[list[U.Line], list[dict[str, Any]], list[str]]:
    ordered = sorted(members.values(), key=lambda m: m.order)
    groups, nested, rest, against = _partitions(ordered, [("revenue", total.get("revenue", {})), *alts])
    children: dict[str, list[_Member]] = {}
    for m in ordered:
        if m.parent and m.parent in members:
            children.setdefault(m.parent, []).append(m)
    for p, kids in nested.items():
        children.setdefault(p, []).extend(k for k in kids if k not in children.get(p, []))
        for k in kids:
            k.parent = p
    placed = {m.seg for g in groups for m in g} | {k.seg for kids in children.values() for k in kids}
    leftover = [m for m in rest if m.seg not in placed and not m.parent]
    if leftover:
        groups.append(leftover)
    titles = [g[0].section_title or "segment" for g in groups]
    lines: list[U.Line] = []
    layout: list[dict[str, Any]] = []
    checks: list[str] = []
    used = set(taken)

    def name_of(g: list[_Member], i: int) -> str:
        if g is leftover:
            return "segment (partial)"
        if titles.count(titles[i]) == 1:
            return titles[i].lower()
        names = [m.name for m in g]
        return ", ".join(names[:-1]) + " and " + names[-1]

    for gi, g in enumerate(groups):
        gname = name_of(g, gi)
        measures = [
            ms
            for ms in ("revenue", "cogs", "gross_profit", "operating_income", "arr")
            if any(ms in m.values for m in g)
        ]
        measures += sorted({ms for m in g for ms in m.values} - set(measures))
        for ms in measures:
            title = MEASURE_TITLES.get(ms) or next(m.labels[ms] for m in g if ms in m.labels)
            hid = f"user.segments.h.{ms}.{U.slug(gname)}"[:90]
            while hid in used:
                hid += "_2"
            used.add(hid)
            heading = f"{title} by {gname}" if gname[:1].islower() else f"{title}: {gname}"

            def add(m: _Member, depth: int, parent: str, ms: str = ms) -> None:
                if ms not in m.values:
                    return
                key = f"user.segments.{ms}.{U.slug(m.name)}"
                n = 2
                while key in used:
                    key, n = f"user.segments.{ms}.{U.slug(m.name)}_{n}", n + 1
                used.add(key)
                kids = [k for k in children.get(m.seg, []) if ms in k.values]
                line = U.Line(
                    label=m.name,
                    statement="segments",
                    key=key,
                    standard=False,
                    depth=depth,
                    parent=parent,
                    unit="USD" if ms != "net_new_arr" else "USD",
                    values=dict(m.values[ms]),
                    cells=dict(m.cells[ms]),
                    mnemonic=m.seg,
                )
                line.style = "subtotal" if kids else "item"
                lines.append(line)
                layout.append(
                    {
                        "line_id": key,
                        "statement": "segments",
                        "label": m.name,
                        "style": line.style,
                        "depth": depth,
                        "segment_id": m.seg,
                    }
                )
                for k in kids:
                    add(k, depth + 1, key)
                if kids:
                    checks.extend(_child_check(m, kids, ms, periods))

            layout.append(_heading(hid, heading))
            for m in g:
                add(m, 1, "")
            tot = total.get(ms)
            name, alt = against.get(id(g), ("revenue", {}))
            if ms == "revenue" and name != "revenue":
                checks.append(_group_check(heading, g, ms, alt, periods, name))
            elif tot and g is not leftover:
                checks.append(_group_check(heading, [m for m in g if ms in m.values], ms, tot, periods))
            elif tot:
                checks.append(_coverage(heading, [m for m in g if ms in m.values], ms, tot, periods))
    return lines, layout, checks


def _group_check(
    heading: str,
    g: list[_Member],
    ms: str,
    tot: dict[int, float],
    periods: list[U.Period],
    total_name: str = "",
) -> str:
    full = [y for y in tot if g and all(y in m.values[ms] for m in g)]
    ok = [y for y in full if _close(sum(m.values[ms][y] for m in g), tot[y])]
    bad = [y for y in full if y not in ok]
    what = f"the reported {total_name}" if total_name else "the reported total"
    if ok:
        text = f"{heading}: the {len(g)} lines add up to {what} in {_years(periods, ok)}"
    else:
        text = f"{heading}: the {len(g)} lines don't add up to {what}"
    if bad:
        text += ("; not in " if ok else ": ") + ", ".join(
            f"{_years(periods, [y])} ({sum(m.values[ms][y] for m in g) / tot[y]:.1%})" for y in sorted(bad)
        )
    return text


def _coverage(heading: str, g: list[_Member], ms: str, tot: dict[int, float], periods: list[U.Period]) -> str:
    """What share of the total a partial breakdown covers, in its latest complete period."""
    full = [y for y in tot if g and all(y in m.values[ms] for m in g)]
    if not full:
        return f"{heading}: not a full breakdown (the lines don't share a period with the total)"
    y = max(full, key=lambda k: (periods[k].fy, periods[k].q or 5))
    share = sum(m.values[ms][y] for m in g) / tot[y]
    return f"{heading}: the {len(g)} lines are {share:.1%} of the reported total in {_years(periods, [y])}"


def _child_check(p: _Member, kids: list[_Member], ms: str, periods: list[U.Period]) -> list[str]:
    ys = [y for y in p.values[ms] if all(y in k.values[ms] for k in kids)]
    if not ys or len(kids) < 2:
        return []  # a single part is just that: part of the segment
    ok = [y for y in ys if _close(sum(k.values[ms][y] for k in kids), p.values[ms][y])]
    names = " + ".join(k.name for k in kids)
    bad = [y for y in ys if y not in ok]
    text = f"{p.name} = {names} in {_years(periods, ok)}" if ok else f"{p.name}: {names} come to"
    if bad:
        text += ("; " if ok else " ") + ", ".join(
            f"{_years(periods, [y])} {sum(k.values[ms][y] for k in kids) / p.values[ms][y]:.1%}"
            for y in sorted(bad)
        )
    return [text]


def snap_ends(table: U.Table, fy_ends: list[str], days: int = 7) -> int:
    """Move the file's fiscal year ends onto the filed ones when they are a few days apart (Bloomberg puts
    2023-11-30 for a year the 10-K ends on 2023-12-01). Returns how many moved."""
    from dataclasses import replace

    moved = 0
    filed = [date.fromisoformat(e) for e in fy_ends]
    for n, p in enumerate(table.periods):
        if p.kind != "FY" or not p.end or p.end in fy_ends:
            continue
        d = date.fromisoformat(p.end)
        near = [e for e in filed if abs((e - d).days) <= days]
        if near:
            table.periods[n] = replace(p, end=min(near, key=lambda e: abs((e - d).days)).isoformat())
            moved += 1
    return moved
