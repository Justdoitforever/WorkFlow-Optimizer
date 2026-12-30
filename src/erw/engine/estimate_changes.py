"""Estimate changes: our headline estimates now, against our last approved estimates and consensus (pure).

The broker exhibit "Estimate changes" shows, per forecast year, our new estimate, our previous estimate,
the change, Street consensus and our difference from it, for revenue, operating income and margin, EPS
(each row labelled GAAP or non-GAAP), free cash flow and the price target.

* :func:`headline` reads the headline estimates out of one Stage 4 payload (the linked model's
  ``statements.base``) and, optionally, the price target out of the Stage 5 payload valued on it. Approved
  stage versions are frozen in ``stage_output``, so every earlier approval can be read back exactly as it
  was: no separate copy is kept (:mod:`erw.services.estimate_history` lists them).
* :func:`compare` builds the table. Without a previous version it says so and shows new vs consensus only:
  nothing is invented for "previous". Consensus is the Street data already extracted (uploaded broker
  reports first, else an aggregator), on the same basis as our line for basis-sensitive lines (EPS,
  margins); figures whose basis is not stated are never compared.
* Lines that do not apply are left out with the reason: a bank or insurer gets net income and EPS, not
  operating income, operating margin or free cash flow.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from erw.engine import basis as bs

FINANCIAL_PACKS = ("bank", "insur", "financ", "reit", "broker", "asset_manag", "lend")


@dataclass(frozen=True)
class LineDef:
    key: str
    label: str
    unit: str  # usd_m | pct | usd
    street_metric: str  # metric in the Street rows ("" = no Street line)
    basis: str = ""  # "gaap" | "non_gaap" for basis-sensitive lines, "" when the same on both
    financial: bool | None = None  # None: every company; True: banks/insurers only; False: all but them


LINES: tuple[LineDef, ...] = (
    LineDef("revenue", "Revenue", "usd_m", "revenue"),
    LineDef("operating_income", "Operating income, GAAP", "usd_m", "", bs.GAAP, False),
    LineDef("operating_margin", "Operating margin, GAAP", "pct", "operating_margin", bs.GAAP, False),
    LineDef(
        "operating_margin_non_gaap",
        "Operating margin, non-GAAP",
        "pct",
        "operating_margin",
        bs.NON_GAAP,
        False,
    ),
    LineDef("net_income", "Net income, GAAP", "usd_m", "", bs.GAAP, True),
    LineDef("eps_gaap", "EPS, GAAP", "usd", "eps", bs.GAAP),
    LineDef("eps_non_gaap", "EPS, non-GAAP", "usd", "eps", bs.NON_GAAP),
    LineDef("fcf", "Free cash flow (CFO - capex)", "usd_m", "fcf", "", False),
)
LINE = {ln.key: ln for ln in LINES}
UNIT_TEXT = {"usd_m": "$m", "pct": "%", "usd": "$"}
NOT_FINANCIAL_WHY = "not meaningful for a bank or insurer (balance-sheet business)"


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def fy(label: Any) -> int | None:
    """ "FY2026E" / "FY2026" / "FY26E" -> 2026."""
    from erw.engine.consensus import fy_year

    return fy_year(label)


def short(year: int) -> str:
    return f"FY{str(year)[2:]}E"


def is_financial(business: dict[str, Any] | None) -> bool:
    """Banks, insurers and other balance-sheet businesses, from the Stage 2 industry pack."""
    pack = str((business or {}).get("industry_pack_id") or "").lower()
    return any(k in pack for k in FINANCIAL_PACKS)


# ------------------------------------------------------------------------------------ headline
def headline(forecast: dict[str, Any] | None, valuation: dict[str, Any] | None = None) -> dict[str, Any]:
    """Headline estimates of one Stage 4 version (base case), plus the Stage 5 price target when given.

    ``{"years": [2026, ...], "values": {line: {year: value}}, "price_target": float | None,
    "target_basis": "gaap" | "non_gaap" | "", "target_label": str}``. Money in $ millions, EPS in $,
    margins as fractions. Lines the model does not have are absent (never zero-filled)."""
    st = ((forecast or {}).get("statements") or {}).get("base") or {}
    out: dict[str, Any] = {
        "years": [],
        "values": {},
        "price_target": None,
        "target_basis": "",
        "target_label": "",
    }
    if isinstance(st, dict) and "periods" in st:
        periods = list(st.get("periods") or [])
        est: list[tuple[int, int]] = [
            (i, y) for i, p in enumerate(periods) if not str(p).endswith("A") and (y := fy(p)) is not None
        ]
        inc, cf = st.get("income_statement") or {}, st.get("cash_flow") or {}

        def col(vals: Any) -> dict[int, float]:
            vals = list(vals or [])
            return {y: v for i, y in est if i < len(vals) and (v := _f(vals[i])) is not None}

        vals: dict[str, dict[int, float]] = {}
        rev = col(inc.get("revenue"))
        vals["revenue"] = rev
        vals["operating_income"] = col(inc.get("operating_income"))
        vals["operating_margin"] = {y: v / rev[y] for y, v in vals["operating_income"].items() if rev.get(y)}
        vals["net_income"] = col(inc.get("net_income"))
        vals["eps_gaap"] = col(inc.get("eps_diluted"))
        cfo, capex = col(cf.get("cash_from_operations")), col(cf.get("capex"))
        vals["fcf"] = {y: cfo[y] + capex[y] for y in cfo if y in capex}  # capex is shown negative
        layer = st.get("non_gaap")
        cfg = ((forecast or {}).get("schedules") or {}).get("non_gaap") or {}
        if isinstance(layer, dict) and cfg.get("use", True):
            lp = list(layer.get("periods") or [])
            lest = {i: fy(p) for i, p in enumerate(lp) if not str(p).endswith("A")}
            for line, key in (("eps", "eps_non_gaap"), ("operating_margin", "operating_margin_non_gaap")):
                lv = list(layer.get(line) or [])
                vals[key] = {
                    y: v
                    for i, y in lest.items()
                    if y is not None and i < len(lv) and (v := _f(lv[i])) is not None
                }
        out["values"] = {k: v for k, v in vals.items() if v}
        out["years"] = [y for _i, y in est]
    if valuation:
        from erw.services import scorecard as sc

        out["price_target"] = sc.price_target(valuation)
        pt = valuation.get("price_target") or {}
        out["target_basis"] = str(pt.get("earnings_basis") or "") if isinstance(pt, dict) else ""
        out["target_label"] = sc.price_target_label(valuation)
    return out


# ------------------------------------------------------------------------------------ versions
def previous_of(versions: list[dict[str, Any]], current: Any) -> dict[str, Any] | None:
    """The last approved version (as listed by :mod:`erw.services.estimate_history`, oldest first) before
    the one keyed ``current`` = (forecast id, valuation id). When ``current`` is not in the list (a draft
    forecast), the latest version."""
    cur = [str(x or "") for x in (current or ["", ""])]
    idx = next((i for i, v in enumerate(versions) if list(v.get("key") or []) == cur), None)
    before = versions[:idx] if idx is not None else versions
    return before[-1] if before else None


def by_code(versions: list[dict[str, Any]], code: str) -> dict[str, Any] | None:
    """The version the analyst named ("E2"; case and spaces ignored)."""
    c = (code or "").strip().upper()
    return next((v for v in versions if str(v.get("code") or "").upper() == c), None) if c else None


def baseline_code(settings: str) -> str:
    """The baseline an exhibit's settings name: "baseline: E2" or just "E2"."""
    m = re.search(r"\bE\d+\b", settings or "", re.IGNORECASE)
    return m.group(0).upper() if m else ""


def table_from_history(
    history: dict[str, Any],
    forecast: dict[str, Any] | None,
    valuation: dict[str, Any] | None,
    *,
    street_rows: list[dict[str, Any]] | None = None,
    views: list[dict[str, Any]] | None = None,
    financial: bool = False,
    baseline: str = "",
) -> Table | None:
    """The table for ``forecast`` / ``valuation`` against the version history
    (``{"versions": [...], "current": [forecast id, valuation id]}``) and the baseline code named in
    ``baseline``. None when the forecast has no linked-model statements."""
    cur = headline(forecast, valuation)
    if not cur.get("values"):
        return None
    found = list(history.get("versions") or [])
    prev = previous_of(found, history.get("current"))
    base = by_code(found, baseline_code(baseline))
    return compare(
        cur,
        prev.get("headline") if prev else None,
        street_rows=street_rows,
        views=views,
        financial=financial,
        baseline=base.get("headline") if base else None,
        prev_label=str(prev.get("label") or "") if prev else "",
        base_label=str(base.get("label") or "") if base else "",
    )


# ------------------------------------------------------------------------------------ consensus
def _street_year(rows: list[dict[str, Any]], line: LineDef, year: int) -> dict[str, Any] | None:
    """Street median for one line and year on the line's basis: brokers' latest reports, else an
    aggregator's figure. ``{median, n, source}`` or None."""
    if not line.street_metric:
        return None
    basis = line.basis or bs.GAAP
    for kind, source in (("broker", "Uploaded broker reports"), ("aggregator", "")):
        got = bs.by_year(rows, line.street_metric, basis, [year], kind=kind).get(year)
        if got:
            src = source or ", ".join(sorted({str(n) for n, _v in got["sources"]}))
            return {"median": got["median"], "n": got["n"], "source": src}
    return None


def street_target(views: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Median of each broker's latest price target."""
    best: dict[str, tuple[str, float]] = {}
    for v in views or []:
        if not isinstance(v, dict) or v.get("peer"):
            continue
        t = _f(v.get("price_target"))
        if t is None or t <= 0:
            continue
        name, date = str(v.get("broker") or "?"), str(v.get("report_date") or "")
        if name not in best or date > best[name][0]:
            best[name] = (date, t)
    if not best:
        return None
    vals = [t for _d, t in best.values()]
    return {"median": median(vals), "n": len(vals), "source": "Uploaded broker reports"}


# ------------------------------------------------------------------------------------ table
@dataclass
class Row:
    key: str  # line key, or "price_target"
    label: str  # with the basis for EPS and margins: "EPS, non-GAAP"
    unit: str
    year: int | None  # None for the price target
    new: float | None
    prev: float | None = None
    base: float | None = None  # the analyst's chosen baseline
    street: float | None = None
    street_n: int = 0
    street_source: str = ""
    basis: str = ""

    @property
    def period(self) -> str:
        return short(self.year) if self.year else "12-month"

    @staticmethod
    def change(new: float | None, old: float | None, unit: str) -> float | None:
        """Fraction for money and per-share lines, percentage points (as a fraction) for margins. None from
        a zero or negative base: a loss that halves is not "-50%", so no percentage is given."""
        if new is None or old is None:
            return None
        if unit == "pct":
            return new - old
        return new / old - 1 if old > 0 else None

    @property
    def verb(self) -> str:
        """raise | lower | keep, by the amounts themselves ("" when there is no previous value)."""
        if self.new is None or self.prev is None:
            return ""
        if self.chg is not None:
            if round(self.chg * 100) == 0:
                return "keep"
        elif say(self.new, self.unit) == say(self.prev, self.unit):
            return "keep"
        return "raise" if self.new > self.prev else "lower"

    @property
    def size(self) -> str:
        """ " 5%" for the sentence, or "" when a percentage has no meaning."""
        return f" {abs(self.chg) * 100:.0f}%" if self.chg is not None else ""

    @property
    def chg(self) -> float | None:
        return self.change(self.new, self.prev, self.unit)

    @property
    def chg_base(self) -> float | None:
        return self.change(self.new, self.base, self.unit)

    @property
    def vs_street(self) -> float | None:
        if self.new is None or self.street is None:
            return None
        if self.unit == "pct":
            return self.new - self.street
        return self.new / self.street - 1 if self.street > 0 else None


@dataclass
class Table:
    rows: list[Row] = field(default_factory=list)
    first: bool = True  # no previous approved version
    prev_label: str = ""
    base_label: str = ""
    left_out: list[tuple[str, str]] = field(default_factory=list)  # (line label, why)
    notes: list[str] = field(default_factory=list)
    eps_basis: str = bs.GAAP  # the basis the headline EPS sentence quotes

    @property
    def has_base(self) -> bool:
        return bool(self.base_label)

    def row(self, key: str, year: int | None = None) -> Row | None:
        return next((r for r in self.rows if r.key == key and (year is None or r.year == year)), None)


def compare(
    current: dict[str, Any],
    previous: dict[str, Any] | None,
    *,
    street_rows: list[dict[str, Any]] | None = None,
    views: list[dict[str, Any]] | None = None,
    financial: bool = False,
    baseline: dict[str, Any] | None = None,
    prev_label: str = "",
    base_label: str = "",
    years: int = 3,
    eps_basis: str | None = None,
) -> Table:
    """The estimate-changes table for ``current`` (a :func:`headline`) against ``previous`` (the last
    approved version's headline, or None for a first version) and an optional analyst-chosen ``baseline``.

    ``years``: forecast years shown (brokers show two or three). ``eps_basis``: the basis the summary
    sentence quotes (default: non-GAAP when the model has non-GAAP EPS and the Street quotes it, else
    GAAP)."""
    rows_in = bs.clean([r for r in (street_rows or []) if isinstance(r, dict) and not r.get("peer")])
    t = Table(first=previous is None, prev_label=prev_label if previous else "", base_label="")
    if baseline is not None:
        t.base_label = base_label or "baseline"
    show = list(current.get("years") or [])[:years]
    cur_vals = current.get("values") or {}
    for ln in LINES:
        if ln.financial is True and not financial:
            continue  # net income is the headline profit line only where operating income is not
        if ln.financial is False and financial:
            if cur_vals.get(ln.key):
                t.left_out.append((ln.label, NOT_FINANCIAL_WHY))
            continue
        mine = cur_vals.get(ln.key) or {}
        if not mine:
            continue
        before = ((previous or {}).get("values") or {}).get(ln.key) or {}
        base = ((baseline or {}).get("values") or {}).get(ln.key) or {}
        for y in show:
            if y not in mine:
                continue
            s = _street_year(rows_in, ln, y)
            t.rows.append(
                Row(
                    ln.key,
                    ln.label,
                    ln.unit,
                    y,
                    mine.get(y),
                    _key(before, y),
                    _key(base, y),
                    s["median"] if s else None,
                    s["n"] if s else 0,
                    s["source"] if s else "",
                    ln.basis,
                )
            )
    pt = _f(current.get("price_target"))
    if pt is not None:
        s = street_target(views or [])
        t.rows.append(
            Row(
                "price_target",
                "Price target",
                "usd",
                None,
                pt,
                _f((previous or {}).get("price_target")),
                _f((baseline or {}).get("price_target")),
                s["median"] if s else None,
                s["n"] if s else 0,
                s["source"] if s else "",
                str(current.get("target_basis") or ""),
            )
        )
    # the EPS the summary quotes: like with like against the Street
    has_ng = any(r.key == "eps_non_gaap" for r in t.rows)
    street_ng = any(r.key == "eps_non_gaap" and r.street is not None for r in t.rows)
    t.eps_basis = eps_basis or (bs.NON_GAAP if has_ng and street_ng else bs.GAAP)
    if not any(r.street is not None for r in t.rows):
        t.notes.append("No Street consensus for these lines in the data extracted for this company.")
    unstated = [
        r.label
        for r in t.rows
        if r.street is None
        and r.year
        and bs.is_sensitive(LINE[r.key].street_metric or "x")
        and _unstated(rows_in, LINE[r.key].street_metric, r.year)
    ]
    if unstated:
        t.notes.append(
            "Street figures whose GAAP or non-GAAP basis is not stated are not compared: "
            + ", ".join(dict.fromkeys(unstated))
            + "."
        )
    if t.first:
        t.notes.insert(
            0, "First approved estimates for this company: there is no previous version to compare."
        )
    return t


def _key(d: dict[Any, Any], y: int) -> float | None:
    """Value for year ``y``; JSON round trips turn int keys into strings."""
    v = d.get(y)
    if v is None:
        v = d.get(str(y))
    return _f(v)


def _unstated(rows: list[dict[str, Any]], metric: str, year: int) -> bool:
    return any(
        r.get("metric") == metric and r.get("basis") == bs.UNKNOWN and fy(r.get("period")) == year
        for r in rows
    )


# ------------------------------------------------------------------------------------ formatting
def fmt_value(v: float | None, unit: str) -> str:
    if v is None:
        return "-"
    if unit == "pct":
        return f"{v * 100:.1f}%"
    if unit == "usd":
        return f"${v:,.2f}"
    return f"{v:,.0f}"


def fmt_change(v: float | None, unit: str) -> str:
    if v is None:
        return "-"
    if unit == "pct":
        bp = round(v * 1e4)
        return f"{bp:+d} bp" if bp else "0 bp"  # never "-0 bp"
    p = round(v * 100, 1)
    return f"{p:+.1f}%" if p else "0.0%"  # never "-0.0%"


def change_text(v: float | None, old: float | None, unit: str) -> str:
    """The change cell: "n.m." (not meaningful) where there is a base but no percentage can be read."""
    return "n.m." if v is None and old is not None else fmt_change(v, unit)


def row_label(r: Row) -> str:
    return f"{r.label} ({UNIT_TEXT[r.unit]})" if r.unit != "pct" else r.label


def grid(t: Table) -> list[list[str]]:
    """The table as text cells, header first (report exhibit, Stage 4 panel)."""
    head = ["", "Period", "New"]
    if not t.first:
        head += ["Previous", "Change"]
    if t.has_base:
        head += ["Baseline", "vs baseline"]
    head += ["Consensus", "n", "vs consensus"]
    out = [head]
    for r in t.rows:
        cells = [row_label(r), r.period, fmt_value(r.new, r.unit)]
        if not t.first:
            cells += [
                fmt_value(r.prev, r.unit),
                change_text(r.chg, r.prev, r.unit) if r.prev is not None else "new",
            ]
        if t.has_base:
            cells += [fmt_value(r.base, r.unit), change_text(r.chg_base, r.base, r.unit)]
        cells += [
            fmt_value(r.street, r.unit),
            str(r.street_n or "-"),
            change_text(r.vs_street, r.street, r.unit),
        ]
        out.append(cells)
    return out


# ------------------------------------------------------------------------------------ sentences
def _vs(r: Row, noun: str = "consensus") -> str:
    d = r.vs_street
    if d is None and r.new is not None and r.street is not None:  # a loss: the gap in dollars
        gap = r.new - r.street
        if say(r.new, r.unit) == say(r.street, r.unit):
            return f", in line with {noun}"
        return f", {say(abs(gap), r.unit)} {'above' if gap > 0 else 'below'} {noun}"
    if d is None:
        return ""
    if round(d * 100) == 0:
        return f", in line with {noun}"
    return f", {abs(d) * 100:.0f}% {'above' if d > 0 else 'below'} {noun}"


def say(v: float | None, unit: str) -> str:
    """A value as a sentence writes it: "$23.50", "$25.1bn", "$850m", "31.0%"."""
    if v is None:
        return "-"
    if unit == "usd_m":
        return f"${v / 1000:,.1f}bn" if abs(v) >= 1000 else f"${v:,.0f}m"
    return fmt_value(v, unit)


def _phrase(r: Row, what: str) -> str:
    val = say(r.new, r.unit)
    if r.prev is None:
        return f"our {what} estimate is {val}{_vs(r)}"
    verb = r.verb
    if verb == "keep":
        return f"we keep {what} at {val}{_vs(r)}"
    return f"we {verb} {what}{r.size} to {val} (from {say(r.prev, r.unit)}){_vs(r)}"


def sentences(t: Table) -> list[str]:
    """One sentence per headline change, in the words the report checks read back:
    "We raise FY26E non-GAAP EPS 3% to $23.50 (from $22.82), 2% above consensus." """
    out: list[str] = []
    if not t.rows:
        return out
    y1 = next((r.year for r in t.rows if r.year), None)
    eps_key = "eps_non_gaap" if t.eps_basis == bs.NON_GAAP else "eps_gaap"
    picks = [("revenue", "revenue"), (eps_key, f"{bs.label(t.eps_basis)} EPS")]
    if t.first:
        out.append(
            "These are our first published estimates for the company, so there are no changes to report."
        )
    for key, noun in picks:
        r = t.row(key, y1)
        if r is None or r.year is None:
            continue
        s = _phrase(r, f"{r.period} {noun}")
        out.append(s[0].upper() + s[1:] + ".")
    r = t.row("price_target")
    if r is not None:
        if r.prev is None:
            s = f"our price target is {fmt_value(r.new, r.unit)}"
            s += _vs(r, "the brokers' median target")
        else:
            verb = r.verb
            if verb == "keep":
                s = f"we keep our price target at {say(r.new, r.unit)}"
            else:
                s = f"we {verb} our price target{r.size} to {say(r.new, r.unit)} (from {say(r.prev, r.unit)})"
            s += _vs(r, "the brokers' median target")
        out.append(s[0].upper() + s[1:] + ".")
    return out


# ------------------------------------------------------------------------------------ check
_SENT = re.compile(
    r"\bwe (raise|lower|keep)\s+(?:our\s+)?(FY\d{2}E\s+)?(.{1,40}?)\s+"
    r"(?:(?:(\d+(?:\.\d+)?)%\s+)?to|at)\s+\$?([-−]?[\d,]+(?:\.\d+)?)(bn|m\b|%)?",
    re.IGNORECASE,
)


def check_text(text: str, t: Table) -> list[dict[str, str]]:
    """Every "We raise / lower / keep ..." sentence in ``text`` checked against the table: the direction,
    the % change and the new value must match the row it names. Returns one dict per mismatch:
    ``{found, expected, snippet}``."""
    out: list[dict[str, str]] = []
    for m in _SENT.finditer(text or ""):
        verb, period, what, pct_s, val_s, scale = m.groups()
        r = _match_row(t, (period or "").strip(), what.lower())
        if r is None:
            continue
        if r.prev is None:
            out.append(
                {
                    "found": m.group(0),
                    "expected": f"no previous estimate for {r.label} {r.period}: nothing to {verb.lower()}",
                    "snippet": m.group(0),
                }
            )
            continue
        want_verb = r.verb
        val = float(val_s.replace(",", "").replace("−", "-")) * (
            1000.0 if (scale or "").lower() == "bn" else 1.0
        )
        new = r.new * 100 if r.unit == "pct" and r.new is not None else r.new
        tol = 0.006 if r.unit != "usd_m" else (50.0 if (scale or "").lower() == "bn" else 0.6)
        bad = []
        if verb.lower() != want_verb:
            bad.append(f"{want_verb} (change {change_text(r.chg, r.prev, r.unit)})")
        if (
            pct_s is not None
            and r.chg is not None
            and r.unit != "pct"
            and abs(float(pct_s) - abs(r.chg) * 100) > 0.6
        ):
            bad.append(f"{abs(r.chg) * 100:.0f}%")
        if new is not None and abs(val - new) > max(0.005 * abs(new), tol):
            bad.append(f"to {say(r.new, r.unit)}")
        if bad:
            out.append({"found": m.group(0), "expected": "; ".join(bad), "snippet": m.group(0)})
    return out


def _match_row(t: Table, period: str, what: str) -> Row | None:
    if "target" in what:
        return t.row("price_target")
    if "eps" in what:
        key = "eps_non_gaap" if ("non-gaap" in what or "adjusted" in what) else "eps_gaap"
        if "gaap" not in what and "adjusted" not in what:
            key = "eps_non_gaap" if t.eps_basis == bs.NON_GAAP else "eps_gaap"
    elif "margin" in what:
        key = "operating_margin_non_gaap" if "non-gaap" in what else "operating_margin"
    elif "revenue" in what or "sales" in what:
        key = "revenue"
    elif "free cash" in what or "fcf" in what:
        key = "fcf"
    elif "net income" in what:
        key = "net_income"
    elif "operating income" in what:
        key = "operating_income"
    else:
        return None
    year = None
    if period:
        year = fy(period)
    rows = [r for r in t.rows if r.key == key and (year is None or r.year == year)]
    return rows[0] if rows else None
