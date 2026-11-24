"""The company's own GAAP-to-non-GAAP reconciliation, read from its earnings release (8-K Item 2.02,
EX-99.*) on SEC EDGAR. Free.

Companies lay the reconciliation out differently: some list each adjustment under operating income and
again under net income (Adobe); others reconcile cost of revenue and operating expenses line by line and
give operating and net income as totals (NVIDIA). The reader therefore works on sections: a section starts
at a "GAAP <line>" row and ends at the matching "Non-GAAP <line>" row; the rows between are the adjustments.
Each section's sign is worked out from its own arithmetic (GAAP +/- adjustments = non-GAAP), and a section
that does not add up is not used.

Which column is the fiscal year is never guessed from headers: a column is used only when its GAAP figure
equals the year's GAAP figure reported in the 10-K (``anchors``, from SEC XBRL). A release whose figures
match no reported year gives nothing.

Adjustment labels are mapped onto shared line ids (agreed with the Stage 3 statements): ``sbc``,
``amortization_intangibles``, ``acquisition_costs``, ``restructuring``, ``impairment``, ``litigation``,
``investment_gains``, ``tax_effect`` and ``other``; the company's own label is always kept.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

# ------------------------------------------------------------------ adjustment categories
CATEGORIES: list[tuple[str, str, str]] = [
    # (line id, label, pattern on the company's own label)
    ("tax_effect", "Tax effect of adjustments", r"\btax\b"),
    ("sbc", "Stock-based compensation", r"stock[-\s]based|share[-\s]based|equity[-\s]based|deferred comp"),
    (
        "amortization_intangibles",
        "Amortization of acquired intangibles",
        r"amorti[sz]ation of (?:acquired )?(?:\w+ )?intangib|intangible asset amorti",
    ),  # noqa: E501
    ("restructuring", "Restructuring", r"restructur|severance|workforce|reorgani[sz]ation"),
    ("impairment", "Impairments", r"impairment|write[-\s]?(?:down|off)"),
    ("litigation", "Litigation and contingencies", r"litigation|legal|loss contingenc|settlement"),
    (
        "investment_gains",
        "Gains / losses on investments",
        r"\bgains?\b|\blosses?\b.*(?:investment|securities)|investment|equity securities",
    ),  # noqa: E501
    ("acquisition_costs", "Acquisition-related costs", r"acqui|merger|transaction|integration|divest"),
]
LINE_LABELS = {k: lbl for k, lbl, _ in CATEGORIES} | {"other": "Other adjustments"}
OPERATING = (
    "sbc",
    "amortization_intangibles",
    "acquisition_costs",
    "restructuring",
    "impairment",
    "litigation",
)


def category(label: str) -> str:
    t = label.lower()
    for key, _lbl, pat in CATEGORIES:
        if re.search(pat, t):
            return key
    return "other"


# ------------------------------------------------------------------ HTML tables
class _Tables(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self._stack: list[list[list[str]]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._stack.append([])
        elif tag == "tr" and self._stack:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None and self._stack:
            if any(self._row):
                self._stack[-1].append(self._row)
            self._row = None
        elif tag == "table" and self._stack:
            self.tables.append(self._stack.pop())

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def tables(html: str) -> list[list[list[str]]]:
    p = _Tables()
    p.feed(html)
    return p.tables


_NUM = re.compile(r"^\(?-?\$?\s*[\d,]*\.?\d+\s*\)?%?$")
_DASH = {"—", "–", "-", "--", "─"}


def _num(cell: str) -> float | None:
    c = cell.replace("$", "").replace("\xa0", " ").strip()
    if c in _DASH:
        return 0.0
    if not c or not _NUM.match(c):
        return None
    neg = c.startswith("(") or c.startswith("-")
    v = float(re.sub(r"[^\d.]", "", c) or "nan")
    return -v if neg else v


@dataclass
class Row:
    label: str
    values: list[float]
    pct: bool = False


def rows_of(table: list[list[str]]) -> list[Row]:
    out = []
    for cells in table:
        label = ""
        vals: list[float] = []
        pct = False
        for c in cells:
            if c in ("$", "%", ""):
                pct = pct or c == "%"
                continue
            n = _num(c)
            if n is None:
                if not vals and not label:
                    label = c
                elif not vals:
                    label += " " + c
                continue
            vals.append(n)
            pct = pct or c.endswith("%")
        out.append(Row(label.strip(), vals, pct))
    return out


# ------------------------------------------------------------------ sections
SECTION_LINES = {
    "cost_of_revenue": (r"cost of (?:revenue|sales|goods)", "expense"),
    "gross_profit": (r"gross profit", "income"),
    "operating_expenses": (r"(?:total )?operating expenses", "expense"),
    "operating_income": (r"operating income|income from operations|operating profit", "income"),
    "other_income": (r"(?:total )?other income", "income"),
    "pretax_income": (r"income before (?:income )?tax", "income"),
    "net_income": (r"net income(?! per)", "income"),
    "eps": (r"(?:diluted )?(?:net income|earnings) per (?:diluted )?share|diluted eps|\beps\b", "income"),
}


def _section_of(label: str) -> tuple[str, str] | None:
    """("gaap" | "non_gaap", line) for a row that opens or closes a section."""
    t = label.lower().replace("’", "'")
    t = re.sub(r"\([a-z*]\)|\*+", "", t).strip()
    m = re.match(r"^(non[-\s]?gaap|gaap)\s+(.*)$", t)
    if not m:
        return None
    which = "non_gaap" if m.group(1).startswith("non") else "gaap"
    rest = m.group(2)
    if "margin" in rest or "rate" in rest:
        return None
    for line, (pat, _kind) in SECTION_LINES.items():
        if re.search(pat, rest):
            return which, line
    return None


@dataclass
class Adjustment:
    label: str  # the company's own words
    line: str  # shared line id (category)
    value: float  # add-back to the section's income line, $M (negative = reduces non-GAAP income)
    section: str  # operating_income | net_income | cost_of_revenue | operating_expenses | other_income


@dataclass
class Section:
    line: str
    gaap: list[float]
    non_gaap: list[float]
    items: list[tuple[str, list[float]]]  # rows between, as printed
    sign: float = 1.0  # +1: GAAP + rows = non-GAAP; -1: GAAP - rows = non-GAAP


def _gaap_prefixed(label: str) -> bool:
    return bool(re.match(r"^\s*(?:non[-\s]?gaap|gaap)\b", label.lower()))


def sections(rows: list[Row]) -> list[Section]:
    """Every "GAAP <line>" ... "Non-GAAP <line>" run in one table. Several can be open at once (NVIDIA
    opens gross profit inside cost of revenue); GAAP / non-GAAP margin and rate rows are not adjustments."""
    out: list[Section] = []
    opened: dict[str, tuple[list[float], list[tuple[str, list[float]]]]] = {}
    prev_header = ""
    for r in rows:
        label = r.label
        if label.lower().strip(" :*") in ("gaap", "non-gaap", "non gaap") and prev_header:
            label = f"{label} {prev_header}"  # NVIDIA: "Diluted net income per share" then "GAAP", "Non-GAAP"
        if not r.values:
            prev_header = r.label.strip(" :")
            continue
        sec = _section_of(label)
        if sec and sec[0] == "gaap":
            opened[sec[1]] = (r.values, [])
            continue
        if sec and sec[0] == "non_gaap":
            if sec[1] in opened:
                g, items = opened.pop(sec[1])
                n = min([len(g), len(r.values), *(len(v) for _, v in items)])
                if n:
                    sect = Section(sec[1], g[:n], r.values[:n], [(lb, v[:n]) for lb, v in items])
                    if _signed(sect):
                        out.append(sect)
            continue
        if _gaap_prefixed(label) or r.pct:
            continue  # a margin or tax-rate line, not an amount
        for _g, items in opened.values():
            items.append((label, r.values))
    return out


def _signed(s: Section) -> bool:
    """Work out the section's sign from its arithmetic; False when it does not add up in any column."""
    if not s.items:
        return False
    tol = 0.6 if s.line != "eps" else 0.015
    for sign in (1.0, -1.0):
        ok = all(
            abs(s.gaap[i] + sign * sum(v[i] for _, v in s.items) - s.non_gaap[i])
            <= tol + abs(s.gaap[i]) * 1e-4
            for i in range(len(s.gaap))
        )
        if ok:
            s.sign = sign
            return True
    return False


def _is_total(label: str) -> bool:
    return bool(re.search(r"^total\b|total (?:pre-tax )?impact", label.lower()))


# ------------------------------------------------------------------ one release
@dataclass
class YearRecon:
    """One fiscal year from the company's own reconciliation."""

    period: str  # "FY2025"
    gaap_operating_income: float | None = None
    non_gaap_operating_income: float | None = None
    gaap_net_income: float | None = None
    non_gaap_net_income: float | None = None
    gaap_eps: float | None = None
    non_gaap_eps: float | None = None
    diluted_shares: float | None = None
    adjustments: list[Adjustment] = field(default_factory=list)
    source: dict[str, Any] = field(default_factory=dict)  # title, url, accession, filed, table

    def total(self, section: str, lines: tuple[str, ...] | None = None) -> float:
        return sum(
            a.value for a in self.adjustments if a.section == section and (lines is None or a.line in lines)
        )


def _match_col(values: list[float], target: float | None, tol: float) -> int | None:
    if target is None:
        return None
    hits = [i for i, v in enumerate(values) if abs(v - target) <= max(tol, abs(target) * 0.002)]
    return hits[-1] if len(hits) == 1 or (hits and len({values[i] for i in hits}) == 1) else None


EXPENSE = {line for line, (_p, kind) in SECTION_LINES.items() if kind == "expense"}


def read(
    html: str, anchors: dict[str, dict[str, float]], source: dict[str, Any] | None = None
) -> list[YearRecon]:
    """Every fiscal year in ``anchors`` that the release reconciles.

    ``anchors``: period -> reported GAAP figures from the 10-K ({"operating_income", "net_income",
    "eps_diluted"}, $M / $). A year is read from the column whose GAAP operating income (else net income)
    equals the reported figure."""
    out: dict[str, YearRecon] = {}
    parsed = [rows_of(t) for t in tables(html)]
    for t_index, trows in enumerate(parsed):
        secs = sections(trows)
        if not secs:
            continue
        for period, anc in anchors.items():
            col = None
            for s in secs:
                key = {
                    "operating_income": "operating_income",
                    "net_income": "net_income",
                    "eps": "eps_diluted",
                }.get(s.line)
                if key and anc.get(key) is not None:
                    col = _match_col(s.gaap, anc[key], 0.6 if s.line != "eps" else 0.006)
                    if col is not None:
                        break
            if col is None:
                continue
            y = out.setdefault(period, YearRecon(period, source={**(source or {}), "tables": []}))
            y.source["tables"].append(t_index)
            _fill(y, secs, col)
    # EPS often sits in its own table (NVIDIA): match it by the reported EPS
    for trows in parsed:
        for s in sections(trows):
            if s.line != "eps":
                continue
            for period, anc in anchors.items():
                ye = out.get(period)
                if ye is None or ye.non_gaap_eps is not None:
                    continue
                c = _match_col(s.gaap, anc.get("eps_diluted"), 0.006)
                if c is not None:
                    ye.gaap_eps, ye.non_gaap_eps = s.gaap[c], s.non_gaap[c]
    for rows in parsed:  # NVIDIA: GAAP / Non-GAAP EPS rows without a section
        for i, r in enumerate(rows):
            if r.label.lower().startswith("non-gaap") and i and rows[i - 1].label.lower().startswith("gaap"):
                hdr = next((x.label for x in reversed(rows[: i - 1]) if not x.values), "")
                if "per share" not in hdr.lower():
                    continue
                for period, anc in anchors.items():
                    yr = out.get(period)
                    c = _match_col(rows[i - 1].values, anc.get("eps_diluted"), 0.006)
                    if yr is not None and yr.non_gaap_eps is None and c is not None and c < len(r.values):
                        yr.gaap_eps, yr.non_gaap_eps = rows[i - 1].values[c], r.values[c]
    return [
        y
        for y in out.values()
        if y.non_gaap_operating_income is not None or y.non_gaap_net_income is not None
    ]


def _key(label: str) -> str:
    return re.sub(r"\s*\([a-z0-9*]\)\s*|\*+", " ", label.lower()).strip()


def _fill(y: YearRecon, secs: list[Section], col: int) -> None:
    by = {s.line: s for s in secs if col < len(s.gaap)}
    op_has_detail = "operating_income" in by and not any(
        _is_total(lb) for lb, _ in by["operating_income"].items
    )
    detail_op: list[Adjustment] = []
    below: list[Adjustment] = []  # net income and other income items
    for s in by.values():
        sign = s.sign * (-1.0 if s.line in EXPENSE else 1.0)
        items = [
            Adjustment(re.sub(r"\s*\([A-Z]\)\s*$|\*+$", "", lb).strip(), category(lb), sign * v[col], s.line)
            for lb, v in s.items
            if not _is_total(lb) and abs(v[col]) > 1e-9
        ]
        if s.line == "operating_income":
            y.gaap_operating_income, y.non_gaap_operating_income = s.gaap[col], s.non_gaap[col]
            if op_has_detail:
                detail_op += items
        elif s.line in ("cost_of_revenue", "operating_expenses") and not op_has_detail:
            detail_op += items
        elif s.line == "net_income":
            y.gaap_net_income, y.non_gaap_net_income = s.gaap[col], s.non_gaap[col]
            below += items
        elif s.line == "other_income":
            below += items
        elif s.line == "eps":
            y.gaap_eps, y.non_gaap_eps = s.gaap[col], s.non_gaap[col]
    # operating detail once (like-named rows from the cost of revenue and opex sections merged)
    merged: dict[tuple[str, str], Adjustment] = {}
    for a in detail_op:
        k = (a.line, _key(a.label))
        if k in merged:
            merged[k].value += a.value
        else:
            merged[k] = Adjustment(a.label, a.line, a.value, "operating_income")
    op = list(merged.values())
    # net-income rows that repeat an operating row (Adobe lists each twice) are the same adjustment
    seen = {(_key(a.label), round(a.value, 3)) for a in op}
    rest: list[Adjustment] = []
    for a in below:
        kb = (_key(a.label), round(a.value, 3))
        if kb in seen:
            continue
        seen.add(kb)
        rest.append(Adjustment(a.label, a.line, a.value, "net_income"))
    y.adjustments = [*op, *rest]
    if y.gaap_net_income is not None and y.non_gaap_net_income is not None and op:
        explained = sum(a.value for a in y.adjustments)
        gap = (y.non_gaap_net_income - y.gaap_net_income) - explained
        if abs(gap) > 0.6:
            y.adjustments.append(
                Adjustment(
                    "Other items in the company's net income reconciliation", "other", gap, "net_income"
                )
            )


def headline(years: list[YearRecon]) -> bool:
    """The company headlines non-GAAP earnings (operating income, net income or EPS)."""
    return any(y.non_gaap_eps is not None or y.non_gaap_net_income is not None for y in years)


# ------------------------------------------------------------------ fetching from SEC EDGAR
MAX_BYTES = 4_000_000
WINDOW_DAYS = 110  # a fiscal year's results release is filed within this many days of its year end


@dataclass
class Result:
    """What the company's releases say, for the fiscal years asked about.

    ``status``: "company" (its own reconciliation was read), "none" (results releases were read and none
    reconciles GAAP to non-GAAP earnings), "unmatched" (a reconciliation was found but no column equals
    the 10-K figures), "no_releases" (no results 8-K after those year ends), "unreadable" (SEC EDGAR could
    not be read: nothing is known)."""

    status: str
    years: list[YearRecon] = field(default_factory=list)
    releases: list[dict[str, Any]] = field(default_factory=list)  # read: {filed, accession, url, title}
    error: str = ""
    latest_lines: list[str] = field(default_factory=list)  # adjustment lines in the newest release
    latest_release: dict[str, Any] = field(default_factory=dict)

    @property
    def message(self) -> str:
        n = len(self.releases)
        if self.status == "company":
            got = ", ".join(sorted(y.period for y in self.years))
            return f"The company's own GAAP to non-GAAP reconciliation for {got}, read from {n} results release(s) (8-K Item 2.02) on SEC EDGAR."  # noqa: E501
        if self.status == "none":
            return (
                f"Read {n} results release(s) (8-K Item 2.02) on SEC EDGAR: none reconciles GAAP to "
                "non-GAAP earnings, so the company reports GAAP earnings only."
            )
        if self.status == "unmatched":
            return (
                "The company's results releases reconcile GAAP to non-GAAP, but no column matched the "
                "GAAP figures reported in its 10-K for these years, so none is used. Enter the "
                "adjustments by hand from the release."
            )
        if self.status == "no_releases":
            return "The company furnished no results release (8-K Item 2.02) after these fiscal year ends."
        return f"Could not read the company's results releases on SEC EDGAR ({self.error}). Nothing is proposed for its non-GAAP reconciliation until they can be read."  # noqa: E501


def _days_between(a: str, b: str) -> int:
    from datetime import date

    return (date.fromisoformat(b[:10]) - date.fromisoformat(a[:10])).days


def _exhibit_texts(client: Any, cik: str, accession: str) -> list[tuple[str, str]]:
    from erw.ingest import earnings_release as er

    index = er._get(client, cik, accession, f"{accession}-index.htm")
    out = []
    for ex in er.exhibits(index):
        if ex.size > MAX_BYTES:
            continue
        out.append((ex.name, er._get(client, cik, accession, ex.name)))
    return out


def lines_in(html: str) -> list[str]:
    """Adjustment line ids the release's operating reconciliations name (any column)."""
    found: list[str] = []
    for table in tables(html):
        for s in sections(rows_of(table)):
            if s.line in ("operating_income", "cost_of_revenue", "operating_expenses"):
                for lb, _v in s.items:
                    if not _is_total(lb) and (c := category(lb)) not in found:
                        found.append(c)
    return found


def company_reconciliation(
    client: Any, cik: str, anchors: dict[str, dict[str, Any]], submissions: dict[str, Any] | None = None
) -> Result:
    """The company's own reconciliation for the years in ``anchors`` (period -> {fy_end, operating_income,
    net_income, eps_diluted}), from the results releases filed after each year end, plus the adjustment
    lines its newest release uses (a company can change what it excludes, e.g. start including SBC)."""
    from erw.ingest import earnings_release as er
    from erw.ingest.sec import SecError, filing_url

    try:
        sub = submissions if submissions is not None else client.submissions(cik)
    except SecError as exc:
        return Result("unreadable", error=f"company filings list: {exc}")
    refs = er.result_filings(sub, 40)
    if not refs:
        return Result("no_releases")
    wanted: list[Any] = []
    for _period, anc in sorted(anchors.items(), key=lambda kv: str(kv[1].get("fy_end")), reverse=True):
        end = str(anc.get("fy_end") or "")
        hit = next(
            (r for r in reversed(refs) if end and 0 < _days_between(end, r.filed) <= WINDOW_DAYS), None
        )
        if hit and hit not in wanted:
            wanted.append(hit)
    result = Result("none")
    newest = refs[0]
    errors: list[str] = []
    for ref in [*wanted[:3], *([newest] if newest not in wanted else [])]:
        try:
            texts = _exhibit_texts(client, cik, ref.accession)
        except SecError as exc:
            errors.append(f"8-K filed {ref.filed}: {exc}")
            continue
        rel = {"filed": ref.filed, "accession": ref.accession, "url": filing_url(cik, ref.accession)}
        result.releases.append(rel)
        for name, html in texts:
            src = {**rel, "exhibit": name, "url": filing_url(cik, ref.accession, name)}
            if ref is newest:
                for c in lines_in(html):
                    if c not in result.latest_lines:
                        result.latest_lines.append(c)
                result.latest_release = src
            if ref not in wanted:
                continue
            have = {y.period for y in result.years}
            for y in read(html, {p: a for p, a in anchors.items() if p not in have}, src):
                result.years.append(y)
    if result.years:
        result.status = "company"
    elif errors:
        # some releases could not be read: never conclude the company has no reconciliation
        return Result("unreadable", error="; ".join(errors[:2]), releases=result.releases)
    elif not result.releases:
        result.status = "no_releases"
    elif result.latest_lines:
        result.status = "unmatched"  # it reconciles, but no column matched a reported year
    result.years.sort(key=lambda y: y.period)
    return result
