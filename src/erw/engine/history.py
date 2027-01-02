"""Approved Stage 3 facts -> annual history table, base year and base rates (blueprint 4.1-4.2).

Money is in $ millions throughout the engine; shares in millions. Facts from the EDGAR agent carry
``scale`` = 1,000,000 (value already in millions); a fact with scale 1 and a value above 10 million is
treated as raw dollars.

Both Stage 3 fact shapes are read: the EDGAR agent's (std keys, "FY a..b" / "at d" periods) and
hand-entered or imported ones (labels such as "Revenue", periods "FY26" / "FY26 end (2026-01-25)"),
through ``erw.engine.statements.item_key``. Segment revenue lines (``co.segments.*``) feed the
linked model's segment drivers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

FY_RE = re.compile(r"^FY\s+(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$")
AT_RE = re.compile(r"^at\s+(\d{4}-\d{2}-\d{2})$")
FY_LABEL = re.compile(r"^FY\s?(\d{2}|\d{4})$")
FY_END_LABEL = re.compile(r"^FY\s?(\d{2}|\d{4})\s+end\s*\((\d{4}-\d{2}-\d{2})\)$")
SHARE_UNITS = {"shares"}
SEGMENT_PREFIX = "co.segments."
USER_SEGMENT_REVENUE = "user.segments.revenue."  # Bloomberg / analyst imports (erw.ingest.user_import)
USER_SEGMENT_HEADING = "user.segments.h."
# axis preference for segment drivers: products / markets, then reportable segments, then geography
SEGMENT_AXES = ("product", "segment", "geography")


def _millions(fact: dict[str, Any]) -> float | None:
    value = fact.get("value")
    if not isinstance(value, (int, float)):
        return None
    scale = fact.get("scale") or 1
    if scale >= 1_000_000:
        return float(value) * scale / 1_000_000
    if fact.get("unit") in ("USD", *SHARE_UNITS) and abs(value) > 10_000_000:
        return float(value) / 1_000_000
    return float(value)


def fy_label(end: str) -> str:
    return f"FY{end[:4]}"


@dataclass
class HistoryTable:
    """Annual flows by fiscal year end and balances at those year ends, in $ millions."""

    fy_ends: list[str] = field(default_factory=list)
    flows: dict[str, dict[str, float]] = field(default_factory=dict)  # item -> fy_end -> value
    stocks: dict[str, dict[str, float]] = field(default_factory=dict)  # item -> date -> value
    sources: dict[str, str] = field(default_factory=dict)  # "item@end" -> filing source
    lines: dict[str, dict[str, Any]] = field(default_factory=dict)  # company line id -> label, parent

    def flow(self, item: str, end: str) -> float | None:
        return self.flows.get(item, {}).get(end)

    def stock(self, item: str, end: str) -> float | None:
        return self.stocks.get(item, {}).get(end)


def _year(s: str) -> int:
    return int(s) + 2000 if len(s) == 2 else int(s)


def history_table(facts: list[dict[str, Any]]) -> HistoryTable:
    """Only approved facts enter the model (blueprint 2.4, Stage 3 gate)."""
    from erw.engine.statements import item_key
    from erw.ingest.model_tags import line_model_key

    t = HistoryTable()
    approved = [f for f in facts if f.get("status", "approved") == "approved"]
    # company lines tagged with the model key they feed (erw.ingest.model_tags): key -> line -> end -> value
    tagged: dict[tuple[str, bool], dict[str, dict[str, float]]] = {}
    tagged_labels: dict[str, str] = {}
    # fiscal year ends of hand-entered "FY26" labels, from their balance dates ("FY26 end (2026-01-25)")
    label_ends: dict[int, str] = {}
    for f in approved:
        if m := FY_END_LABEL.match(str(f.get("period", "")).strip()):
            label_ends[_year(m.group(1))] = m.group(2)
    month_day = next(iter(label_ends.values()))[5:] if label_ends else "12-31"

    def label_end(fy: int) -> str:
        return label_ends.get(fy) or f"{fy}-{month_day}"

    for f in approved:
        raw_item, period, value = str(f.get("line_item", "")), str(f.get("period", "")).strip(), _millions(f)
        if value is None:
            continue
        item = raw_item if raw_item.startswith(SEGMENT_PREFIX) else item_key(raw_item)
        if raw_item.startswith(SEGMENT_PREFIX) or f.get("statement") == "segments":
            t.lines.setdefault(
                item,
                {
                    "label": f.get("line_label") or raw_item,
                    "parent": f.get("parent") or "",
                    "style": f.get("style"),
                },
            )
        end, stock = None, False
        if m := FY_RE.match(period):
            end = m.group(2)
        elif m := AT_RE.match(period):
            end, stock = m.group(1), True
        elif m := FY_END_LABEL.match(period):
            end, stock = m.group(2), True
        elif m := FY_LABEL.match(period):
            end = label_end(_year(m.group(1)))
        if end is None:
            continue
        (t.stocks if stock else t.flows).setdefault(item, {})[end] = value
        t.sources[f"{item}@{end}"] = str(f.get("source", ""))
        mk = str(f.get("model_key") or "")
        if not mk and raw_item.startswith("co."):
            # bank-template keys for runs filed before those tags existed (erw.ingest.model_tags)
            mk = line_model_key(raw_item, str(f.get("line_label") or ""))
        if mk and mk != item:
            tagged.setdefault((mk, stock), {}).setdefault(item, {})[end] = value
            tagged_labels[item] = str(f.get("line_label") or item)
    _fill_from_tagged(t, tagged, tagged_labels)
    _fill_bank_revenue(t)
    # total debt from its parts, at each date where only the parts are reported
    current, long_term = (t.stocks.get(k, {}) for k in ("current_debt", "long_term_debt"))
    for end in (set(current) | set(long_term)) - set(t.stocks.get("debt", {})):
        t.stocks.setdefault("debt", {})[end] = current.get(end, 0.0) + long_term.get(end, 0.0)
        parts = [x for k in ("current_debt", "long_term_debt") if (x := t.sources.get(f"{k}@{end}"))]
        t.sources[f"debt@{end}"] = "derived: current portion + long-term debt: " + " + ".join(parts)
    # gross profit = revenue - cost of revenue when the company tags only the cost (e.g. COST)
    gp, cogs = t.flows.setdefault("gross_profit", {}), t.flows.get("cogs", {})
    for end, rev in t.flows.get("revenue", {}).items():
        if end not in gp and end in cogs:
            gp[end] = rev - cogs[end]
            t.sources.setdefault(f"gross_profit@{end}", "derived: revenue - cost of revenue")
    if not gp:
        del t.flows["gross_profit"]
    _derive_operating_income(t)
    t.fy_ends = sorted(t.flows.get("revenue", {}))
    return t


def _fill_bank_revenue(t: HistoryTable) -> None:
    """Revenue of a company that reports net interest income and noninterest income: their sum, for a year
    without a revenue total, or where the figure tagged as revenue is less than net interest income alone (it
    is a part: a bank's fee revenue under the revenue-from-customers standard)."""
    nii, fees = t.flows.get("net_interest_income", {}), t.flows.get("noninterest_income", {})
    for end in set(nii) & set(fees):
        own = t.flows.get("revenue", {}).get(end)
        if own is None or (nii[end] > 0 and fees[end] > 0 and own < nii[end]):
            t.flows.setdefault("revenue", {})[end] = nii[end] + fees[end]
            t.sources[f"revenue@{end}"] = "derived: net interest income + noninterest income"


FINANCIAL_INTEREST = 0.1  # interest expense above this share of revenue: interest is part of operations
EBIT_SOURCE = "derived: pre-tax income + interest expense (no operating income line in the filings)"


def _derive_operating_income(t: HistoryTable) -> None:
    """Operating income for a company that prints none (integrated oil, most large pharma): pre-tax income
    with interest expense added back, the EBIT analysts use for it. It includes other and equity income,
    as the company's own pre-tax line does. Only when no year has the line, only for years that file both
    figures, and never for a company whose interest is part of its operations (banks, brokers)."""
    if t.flows.get("operating_income") or t.flows.get("net_interest_income"):
        return
    rev, pre = t.flows.get("revenue", {}), t.flows.get("pretax_income", {})
    interest = t.flows.get("interest_expense", {})
    years = [e for e in rev if e in pre and e in interest]
    if not years or any(interest[e] > FINANCIAL_INTEREST * rev[e] for e in years):
        return
    t.flows["operating_income"] = {e: pre[e] + interest[e] for e in years}
    for e in years:
        t.sources[f"operating_income@{e}"] = EBIT_SOURCE


def base_gap(t: HistoryTable) -> str:
    """Why :func:`base_year` finds no base year, in words for the analyst ("" when it finds one)."""
    if base_year(t) is not None:
        return ""
    need = (
        "The forecast starts from the latest full fiscal year, which needs revenue and shareholders' equity"
    )
    if not t.fy_ends:
        return (
            f"{need}. The approved Stage 3 facts have no revenue for a full fiscal year, only "
            + ("other lines or shorter periods" if t.flows or t.stocks else "nothing yet")
            + ". Run the Stage 3 agent, accept the income statement (or import it), approve Stage 3, then "
            "run this stage again."
        )
    return (
        f"{need}. The approved Stage 3 facts have revenue for {fy_label(t.fy_ends[-1])} but no equity at "
        f"{t.fy_ends[-1]}. Accept or enter it in Stage 3, approve, then run this stage again."
    )


def _fill_from_tagged(
    t: HistoryTable,
    tagged: dict[tuple[str, bool], dict[str, dict[str, float]]],
    labels: dict[str, str],
) -> None:
    """A model key the company files no line for itself (ADBE: R&D under a software concept, S&M and G&A
    instead of SG&A, deferred revenue current + non-current) is the sum of its tagged lines, per date.
    The company's own line under the key always wins. A date where a tagged line has figures before and
    after but none of its own is skipped (a gap, not a zero); a line that starts or stops counts as zero
    outside its own years."""
    for (key, stock), by_line in tagged.items():
        target = t.stocks if stock else t.flows
        own = set(target.get(key, {}))
        span = {line: (min(v), max(v)) for line, v in by_line.items()}
        for end in sorted({e for v in by_line.values() for e in v} - own):
            if any(lo < end < hi and end not in by_line[line] for line, (lo, hi) in span.items()):
                continue
            used = [line for line in by_line if end in by_line[line]]
            target.setdefault(key, {})[end] = sum(by_line[line][end] for line in used)
            t.sources[f"{key}@{end}"] = "sum of company lines: " + "; ".join(labels[line] for line in used)


def _ratio(a: float | None, b: float | None) -> float | None:
    return a / b if a is not None and b not in (None, 0) else None


def _cogs(t: HistoryTable, end: str) -> float | None:
    cogs = t.flow("cogs", end)
    if cogs is not None:
        return cogs
    rev, gp = t.flow("revenue", end), t.flow("gross_profit", end)
    return rev - gp if rev is not None and gp is not None else None


def _other_ca(t: HistoryTable, end: str) -> float | None:
    ca = t.stock("current_assets", end)
    if ca is None:
        return None
    return ca - sum(t.stock(k, end) or 0.0 for k in ("cash", "securities", "receivables", "inventory"))


def _other_cl(t: HistoryTable, end: str) -> float | None:
    cl = t.stock("current_liabilities", end)
    if cl is None:
        return None
    return cl - sum(t.stock(k, end) or 0.0 for k in ("payables", "current_debt"))


def base_rates(t: HistoryTable) -> dict[str, dict[str, Any]]:
    """Historical ratios the default assumptions are anchored on, per fiscal year."""
    rows: dict[str, dict[str, float]] = {}

    def put(name: str, end: str, v: float | None) -> None:
        if v is not None:
            rows.setdefault(name, {})[fy_label(end)] = round(v, 4)

    for i, end in enumerate(t.fy_ends):
        prior = t.fy_ends[i - 1] if i else None
        rev = t.flow("revenue", end)
        if prior:
            g = _ratio(rev, t.flow("revenue", prior))
            put("revenue_growth", end, g - 1 if g is not None else None)
            put_organic(put, t, "revenue", "revenue_growth", end, rev, t.flow("revenue", prior))
            put("revenue_growth_cc", end, tagged_value(t, "cc.revenue_growth", end))
        gp, oi = t.flow("gross_profit", end), t.flow("operating_income", end)
        put("gross_margin", end, _ratio(gp, rev))
        put("opex_pct", end, _ratio(gp - oi, rev) if gp is not None and oi is not None else None)
        put("ebit_margin", end, _ratio(oi, rev))
        put("pretax_margin", end, _ratio(t.flow("pretax_income", end), rev))
        rd, sga = t.flow("rd", end), t.flow("sga", end)
        put("rd_pct", end, _ratio(rd, rev))
        put("sga_pct", end, _ratio(sga, rev))
        if None not in (gp, oi, rd, sga):
            put("other_opex_pct", end, _ratio(gp - oi - rd - sga, rev))  # type: ignore[operator]
        put("sbc_pct", end, _ratio(t.flow("sbc", end), rev))
        put("tax_rate", end, _ratio(t.flow("income_tax", end), t.flow("pretax_income", end)))
        put("da_pct", end, _ratio(t.flow("da", end), rev))
        put("capex_pct", end, _ratio(t.flow("capex", end), rev))
        div, bb, ni = t.flow("dividends", end), t.flow("buybacks", end), t.flow("net_income", end)
        payout = (bb or 0.0) + (div or 0.0)
        put("payout_pct", end, payout / ni if ni and ni > 0 and payout else None)
        if ni and ni > 0:
            put("dividend_pct", end, (div or 0.0) / ni if div is not None or bb is not None else None)
            put("buyback_pct", end, (bb or 0.0) / ni if div is not None or bb is not None else None)
            cfo, spent = t.flow("cfo", end), t.flow("capex", end)
            put("fcf_to_ni", end, (cfo - spent) / ni if cfo is not None and spent is not None else None)
        nwc = _nwc(t, end)
        put("nwc_pct", end, _ratio(nwc, rev) if nwc is not None else None)
        cogs = _cogs(t, end)
        ar, inv, ap = t.stock("receivables", end), t.stock("inventory", end), t.stock("payables", end)
        put("dso", end, _ratio(ar, rev) * 365 if _ratio(ar, rev) is not None else None)  # type: ignore[operator]
        put("dio", end, _ratio(inv, cogs) * 365 if _ratio(inv, cogs) is not None else None)  # type: ignore[operator]
        put("dpo", end, _ratio(ap, cogs) * 365 if _ratio(ap, cogs) is not None else None)  # type: ignore[operator]
        put("other_ca_pct", end, _ratio(_other_ca(t, end), rev))
        put("other_cl_pct", end, _ratio(_other_cl(t, end), rev))
        if prior:
            ppe0, int0, int1 = (
                t.stock("ppe", prior),
                t.stock("intangibles", prior),
                t.stock("intangibles", end),
            )
            amort = max(int0 - int1, 0.0) if int0 is not None and int1 is not None else None
            if int0 and amort is not None:
                put("amort_rate", end, amort / int0)
            da = t.flow("da", end)
            if ppe0 and da is not None:
                put("dep_rate", end, (da - (amort or 0.0)) / ppe0)
            debt0 = t.stock("debt", prior)
            put("debt_rate", end, _ratio(t.flow("interest_expense", end), debt0))
            sh0, sh1 = t.flow("diluted_shares", prior), t.flow("diluted_shares", end)
            if sh0 and sh1 and 0.5 < sh1 / sh0 < 2:  # skip stock splits
                put("share_change", end, sh1 / sh0 - 1)
    out: dict[str, dict[str, Any]] = {}
    for name, by_year in rows.items():
        vals = list(by_year.values())
        recent = vals[-3:]
        out[name] = {
            "by_year": by_year,
            "last": vals[-1],
            "avg3": round(sum(recent) / len(recent), 4),
            "min": min(vals),
            "max": max(vals),
            "years": list(by_year)[-3:],
        }
    return out


# ------------------------------------------------------------------ growth that includes a deal
# Rows erw.ingest.acquisitions puts on the Segments & KPIs tab carry these model keys: "acquired.<measure>"
# (what deals added to the measure in the year, or to the balance at its end), "organic.<measure>_growth" and
# "cc.<measure>_growth" (the company's own stated growth), "acquired.cash_paid" / "acquired.goodwill" /
# "acquired.divested" (the year's deal sizes from XBRL).
ORGANIC = "_organic"
ACQUIRED = "_acquired"
# a filing that gives what deals added to the whole (RPO) and not to the part a driver grows (current RPO):
# the part's growth if all of it fell in the part, and the amount
DEAL_LOW, DEAL_WHOLE = "_deal_low", "_deal_whole"
DEAL_KEYS = {
    "cash_paid": "cash paid for acquisitions",
    "goodwill": "goodwill acquired",
    "divested": "proceeds from divestitures",
}
MATERIAL_DEAL = 0.05  # of revenue (erw.ingest.acquisitions.MATERIAL)
GROWTH_LABELS = {
    "revenue_growth": "Revenue growth",
    "line_growth": "Recurring revenue growth",
    "arr_growth": "ARR growth",
    "crpo_growth": "cRPO growth",
    "loan_growth": "Loan growth",
    "deposit_growth": "Deposit growth",
}


def tagged_value(t: HistoryTable, key: str, end: str) -> float | None:
    v = t.flows.get(key, {}).get(end)
    return v if v is not None else t.stocks.get(key, {}).get(end)


def organic(
    t: HistoryTable, measure: str, end: str, cur: float | None, prior: float | None
) -> tuple[float, float | None, str] | None:
    """(organic growth, what deals added, basis) for one year of a measure, or None when the filings give
    neither the company's own organic growth nor what the year's deals added. The organic rate the company
    states wins; otherwise it is (this year - acquired) / last year - 1."""
    acquired = tagged_value(t, f"acquired.{measure}", end)
    stated = tagged_value(t, f"organic.{measure}_growth", end)
    if stated is not None:
        return stated, acquired, "stated"
    if acquired and cur is not None and prior:
        return (cur - acquired) / prior - 1, acquired, "derived"
    return None


def put_organic(
    put: Any, t: HistoryTable, measure: str, rate: str, end: str, cur: float | None, prior: float | None
) -> None:
    """Add ``<rate>_organic`` (and ``<rate>_acquired``, the amount) to a rates table being built. When the
    filings give only what deals added to the measure this one is a part of, nothing is netted out:
    ``<rate>_deal_low`` and ``<rate>_deal_whole`` say how far the growth could fall (:func:`mark_deals`)."""
    from erw.ingest import industry_library

    found = organic(t, measure, end, cur, prior)
    if found:
        put(rate + ORGANIC, end, found[0])
        put(rate + ACQUIRED, end, found[1])
        return
    whole = industry_library.whole_of(measure)
    amount = tagged_value(t, f"acquired.{whole}", end) if whole else None
    if amount and amount > 0 and cur is not None and prior:
        put(rate + DEAL_LOW, end, (cur - min(amount, cur)) / prior - 1)
        put(rate + DEAL_WHOLE, end, amount)


def prefer_organic(rates: dict[str, dict[str, Any]]) -> list[str]:
    """Make organic growth the starting point wherever the latest year has it: ``rates[key]["last"]``
    becomes the organic figure (every template anchors its growth default on "last"), the reported one is
    kept as ``reported_last`` and the by-year history stays as reported. Returns one sentence per driver
    changed. Safe to call twice."""
    notes: list[str] = []
    for key in [k for k in rates if k.endswith(ORGANIC)]:
        name = key[: -len(ORGANIC)]
        h, o = rates.get(name), rates[key]
        if not h or h.get("basis") == "organic" or not o.get("by_year"):
            continue
        year = list(o["by_year"])[-1]
        if year != list(h["by_year"])[-1]:
            continue
        reported, org = float(h["last"]), float(o["last"])
        amount = ((rates.get(name + ACQUIRED) or {}).get("by_year") or {}).get(year)
        h.update(reported_last=reported, last=org, basis="organic")
        label = GROWTH_LABELS.get(name, name.replace("_", " ").capitalize())
        how = (
            f"{amount:,.0f}m of the year's figure came from acquisitions"
            if amount
            else "the company's own organic figure"
        )
        notes.append(
            f"{label} {year}: {reported:+.1%} as reported, {org:+.1%} organic ({how}). The forecast starts "
            "from the organic rate; the history shows growth as reported."
        )
    return notes


WHOLE_LABELS = {"crpo_growth": "total remaining performance obligation"}


def material_deals(t: HistoryTable, end: str) -> dict[str, float]:
    """The year's deal sizes ($ millions, by :data:`DEAL_KEYS`) that are material against revenue."""
    rev = t.flow("revenue", end)
    sizes = {k: tagged_value(t, f"acquired.{k}", end) for k in DEAL_KEYS}
    return {k: v for k, v in sizes.items() if v and rev and abs(v) / rev >= MATERIAL_DEAL}


def acquired_level(t: HistoryTable, series: str, label: str, end: str) -> float | None:
    """What deals added to the level a driver tree is built on (stores, ARR, loans), as the annual report
    states it, or None. ``series``: the tree's series; ``label``: the KPI's own name, which must name the
    measure when the series covers several (a balance can be loans or deposits)."""
    from erw.ingest import industry_library

    keys = industry_library.acquired_series().get(series) or []
    if series == "balance":
        keys = [k for k in keys if k.rstrip("s") in label.lower()]
    found = [v for k in keys if (v := tagged_value(t, f"acquired.{k}", end)) and v > 0]
    return found[0] if len(found) == 1 else None


def mark_deals(t: HistoryTable, rates: dict[str, dict[str, Any]]) -> list[str]:
    """Put ``rates[<driver>]["deal"]`` on each growth driver whose latest year includes a deal that could not
    be netted out: ``{year, text, amount, low}``. Two cases: the filing gives the acquired amount for the
    whole of which the driver is a part (``low``: the growth if all of it were in the part), or a material
    deal has no figure for the driver at all. The default stays the reported growth; the reasonableness check
    and the driver table show the mark until the analyst sets the driver. Returns the notes for the first
    case; :func:`deal_notes` writes the one sentence for the second."""
    if not t.fy_ends:
        return []
    end = t.fy_ends[-1]
    year = fy_label(end)
    notes: list[str] = []
    big = material_deals(t, end)
    for name, label in GROWTH_LABELS.items():
        h = rates.get(name)
        if not h or h.get("basis") == "organic" or list(h.get("by_year") or {"": 0})[-1] != year:
            continue
        low = ((rates.get(name + DEAL_LOW) or {}).get("by_year") or {}).get(year)
        amount = ((rates.get(name + DEAL_WHOLE) or {}).get("by_year") or {}).get(year)
        if low is not None and amount:
            text = (
                f"{label} {year} of {h['last']:+.1%} includes acquired balances. The annual report gives "
                f"{amount:,.0f}m acquired in {WHOLE_LABELS.get(name, 'the whole balance')} and not the part "
                f"that belongs here, so nothing was taken out: without it the growth is between {low:+.1%} "
                f"(if all of it belongs here) and {h['last']:+.1%} (if none does)."
            )
            h["deal"] = {"year": year, "text": text, "amount": amount, "low": low}
            notes.append(text)
        elif big:
            what = ", ".join(f"{DEAL_KEYS[k]} {abs(v):,.0f}m" for k, v in big.items())
            h["deal"] = {
                "year": year,
                "text": (
                    f"{label} {year} of {h['last']:+.1%} includes "
                    f"{'a divestiture' if set(big) == {'divested'} else 'an acquisition'} ({what}), and the "
                    "filings read do not say how much of it came from the deal: it is as reported."
                ),
                "amount": None,
                "low": None,
            }
    return notes


def deal_notes(t: HistoryTable, rates: dict[str, dict[str, Any]]) -> list[str]:
    """For the latest year: a sentence when it includes a material acquisition or divestiture whose effect
    on a growth driver the filings do not quantify (growth is then left as reported), and the company's
    constant-currency growth where it states one."""
    if not t.fy_ends:
        return []
    end = t.fy_ends[-1]
    year, rev = fy_label(end), t.flow("revenue", end)
    out: list[str] = []
    big = material_deals(t, end)
    if big and rev:
        open_ = [
            GROWTH_LABELS[k].lower()
            for k in GROWTH_LABELS
            if k in rates
            and rates[k].get("basis") != "organic"
            and (rates[k].get("deal") or {}).get("amount") is None  # said on its own by mark_deals
            and list(rates[k].get("by_year") or {"": 0})[-1] == year
        ]
        what = ", ".join(
            f"{DEAL_KEYS[k]} {abs(v):,.0f}m, {abs(v) / rev:.0%} of revenue" for k, v in big.items()
        )
        kind = "a divestiture" if set(big) == {"divested"} else "an acquisition"
        if open_:
            out.append(
                f"{year} includes {kind} ({what}). The filings read do not say how much of "
                f"{', '.join(open_)} came from it, so "
                f"{'that rate is' if len(open_) == 1 else 'those rates are'} as reported and "
                "not adjusted: read the trend with that in mind."
            )
    cc = rates.get("revenue_growth_cc")
    if cc and list(cc["by_year"])[-1] == year and rates.get("revenue_growth"):
        rep = rates["revenue_growth"].get("reported_last", rates["revenue_growth"]["last"])
        out.append(
            f"Revenue growth {year} in constant currency, as the company states it: {cc['last']:+.1%} "
            f"({rep:+.1%} as reported)."
        )
    return out


def _nwc(t: HistoryTable, end: str) -> float | None:
    parts = [t.stock(k, end) for k in ("receivables", "inventory", "payables")]
    if all(p is None for p in parts):
        return None
    rec, inv, pay = (p or 0.0 for p in parts)
    return rec + inv - pay


SEGMENT_TOLERANCE = 0.05  # unallocated remainder (corporate, eliminations) the model carries as "other"
REVENUE_CONCEPT = re.compile(r"^(?:revenue|salesrevenue|netsales|sales)")
GROSS_CONCEPT = re.compile(r"^(?:grossprofit$|costofrevenue|costofgoodsandservicessold|costofgoodssold)")
OPERATING_CONCEPT = re.compile(r"^(?:operatingincomeloss|incomelossfromcontinuingoperationsbeforeincometax)")


def _concept(line_id: str) -> str:
    parts = line_id.split(".")
    return parts[3] if len(parts) > 3 else ""


def segment_cost_lines(t: HistoryTable, axis: str, label: str, gross: bool) -> list[str]:
    """Lines on ``axis`` for the member labelled ``label`` that give its margin: cost of revenue / gross
    profit when the company reports gross profit, else operating (or pre-tax) income."""
    rx = GROSS_CONCEPT if gross else OPERATING_CONCEPT
    return [
        k
        for k, ln in t.lines.items()
        if k.startswith(f"{SEGMENT_PREFIX}{axis}.") and ln.get("label") == label and rx.match(_concept(k))
    ]


def segment_lines(t: HistoryTable, end: str) -> list[dict[str, Any]]:
    """Top-level segment revenue lines for the base year on one axis whose lines add up to total revenue
    within 5% (the rest, e.g. a corporate segment, is carried as "other"); empty when no axis does.

    Choice among the filing's axes: one whose members also report their own costs (so the margin can follow
    the mix) first, then products / markets, reportable segments, geography; then the closest tie to total
    revenue, then the most lines. Analyst-imported breakdowns are used when no filing axis adds up."""
    rev = t.flow("revenue", end)
    if not rev:
        return []
    gross = t.flow("gross_profit", end) is not None or t.flow("cogs", end) is not None
    best: tuple[tuple[int, int, int, int], list[dict[str, Any]]] | None = None
    for rank, axis in enumerate(SEGMENT_AXES):
        # a heading is "co.segments.<axis>.<revenue concept>": the parent of the axis's top-level members
        def is_head(h: str, axis: str = axis) -> bool:
            parts = h.split(".")
            return (
                len(parts) == 4
                and h.startswith(f"{SEGMENT_PREFIX}{axis}.")
                and bool(REVENUE_CONCEPT.match(parts[3]))
            )

        by_head: dict[str, list[dict[str, Any]]] = {}
        for k, ln in t.lines.items():
            parent = str(ln.get("parent") or "")
            if not parent:  # older facts without a parent: the line id starts with its heading
                parent = ".".join(k.split(".")[:4])
            label = str(ln.get("label") or k)
            v = t.flow(k, end)
            if not is_head(parent) or v is None:
                continue
            if "total" in label.lower() or ln.get("style") in ("heading", "ratio"):
                continue
            by_head.setdefault(parent, []).append(
                {
                    "line_id": k,
                    "label": label,
                    "value": round(v, 4),
                    "source": t.sources.get(f"{k}@{end}", ""),
                }
            )
        for gap, lines in _candidates(by_head, rev):
            costed = all(segment_cost_lines(t, axis, x["label"], gross) for x in lines)
            key = (0 if costed else 1, rank, 0 if gap <= 0.005 else 1, -len(lines))
            if best is None or key < best[0]:
                best = (key, lines)
    if best:
        return best[1]
    # analyst-imported breakdowns (Bloomberg and other exports): "user.segments.revenue.<slug>" lines at
    # the top of their heading ("user.segments.h.*"); parts under another line are not drivers
    by_head = {}
    for k, ln in t.lines.items():
        parent = str(ln.get("parent") or "")
        v = t.flow(k, end)
        label = str(ln.get("label") or k)
        if not k.startswith(USER_SEGMENT_REVENUE) or v is None or "total" in label.lower():
            continue
        if parent and not parent.startswith(USER_SEGMENT_HEADING):
            continue
        by_head.setdefault(parent, []).append(
            {"line_id": k, "label": label, "value": round(v, 4), "source": t.sources.get(f"{k}@{end}", "")}
        )
    return _adds_up(by_head, rev)


def _candidates(
    by_head: dict[str, list[dict[str, Any]]], rev: float, tolerance: float = SEGMENT_TOLERANCE
) -> list[tuple[float, list[dict[str, Any]]]]:
    """(gap to total revenue, lines largest first) for each heading with two or more lines within
    ``tolerance`` of total revenue."""
    out = []
    for _head, lines in sorted(by_head.items()):
        total = sum(x["value"] for x in lines)
        gap = abs(total / rev - 1)
        if len(lines) >= 2 and gap <= tolerance:
            out.append((gap, sorted(lines, key=lambda x: -x["value"])))
    return out


def _adds_up(by_head: dict[str, list[dict[str, Any]]], rev: float) -> list[dict[str, Any]]:
    """The first heading's lines (two or more) that add up to total revenue within 2%, largest first."""
    found = _candidates(by_head, rev, 0.02)
    return found[0][1] if found else []


DETAIL_STOCKS = (
    "securities",
    "receivables",
    "inventory",
    "ppe",
    "goodwill",
    "intangibles",
    "payables",
    "total_assets",
    "total_liabilities",
)
DETAIL_FLOWS = (
    "cogs",
    "rd",
    "sga",
    "sbc",
    "pretax_income",
    "income_tax",
    "interest_expense",
    "dividends",
    "buybacks",
    "eps_diluted",
)


NO_OPERATING_INCOME = (
    "Gross profit is reported but operating income is not, and it could not be derived (pre-tax income "
    "plus interest expense needs both figures). The costs between gross profit and profit are therefore "
    "not known line by line, so costs are one margin on revenue (the pre-tax margin where no operating "
    "margin exists), not gross margin less operating costs. Add operating income in Stage 3 to build "
    "costs by line."
)


def base_year(t: HistoryTable, years: int = 5) -> dict[str, Any] | None:
    """Latest fiscal year: income statement, opening balance sheet (every line the linked model uses) and
    forecast period labels."""
    if not t.fy_ends:
        return None
    end = t.fy_ends[-1]
    year = int(end[:4])
    cash, debt, equity = t.stock("cash", end), t.stock("debt", end), t.stock("equity", end)
    nwc = _nwc(t, end)
    base: dict[str, Any] = {
        "label": f"{fy_label(end)}A",
        "fy_end": end,
        "periods": [f"FY{year + i}E" for i in range(1, years + 1)],
        "revenue": t.flow("revenue", end),
        "gross_profit": t.flow("gross_profit", end),
        "operating_income": t.flow("operating_income", end),
        "net_income": t.flow("net_income", end),
        "da": t.flow("da", end),
        "capex": t.flow("capex", end),
        "cash": cash or 0.0,
        "debt": debt or 0.0,
        "equity": equity,
        "nwc": nwc or 0.0,
        "diluted_shares": t.flow("diluted_shares", end),
        "units": "$ millions; shares in millions",
        "sources": {
            k: t.sources.get(f"{k}@{end}", "")
            for k in ("revenue", "gross_profit", "operating_income", "cash", "debt", "equity", "receivables")
            if t.sources.get(f"{k}@{end}")
        },
    }
    if base["revenue"] is None or equity is None:
        return None
    base["other_net_assets"] = round(equity + base["debt"] - base["cash"] - base["nwc"], 4)
    # linked three-statement model detail (erw.engine.model3)
    base["model"] = "linked-v1"
    for k in DETAIL_STOCKS:
        base[k] = t.stock(k, end)
    for k in DETAIL_FLOWS:
        base[k] = t.flow(k, end)
    base["other_current_assets"] = _other_ca(t, end)
    base["other_current_liabilities"] = _other_cl(t, end)
    # financial companies (banks, brokers) report no operating income or gross profit and carry interest
    # expense that is a large share of revenue: interest is part of their operations, not financing
    ie = base.get("interest_expense")
    base["interest_in_operations"] = bool(
        base["operating_income"] is None
        and base["gross_profit"] is None
        and ie
        and ie > FINANCIAL_INTEREST * base["revenue"]
    )
    if base["gross_profit"] is not None and base["operating_income"] is None:
        # gross profit without operating income: the costs between the two are not known (an oil major
        # files cost of purchases, and no total of its production, exploration and other operating costs).
        # Gross margin less the few cost lines that are filed would leave the rest out and overstate
        # profit several times over, so the model is built from one margin on revenue instead.
        base["gross_profit_reported"] = base["gross_profit"]
        base["gross_profit"] = None
        base["cost_build_note"] = NO_OPERATING_INCOME
    segs = segment_lines(t, end)
    if segs:
        base["segments"] = segs
        prior = t.fy_ends[-2] if len(t.fy_ends) > 1 else None
        growth = {}
        for sg in segs:
            v0 = t.flow(sg["line_id"], prior) if prior else None
            if v0:
                growth[sg["line_id"]] = round(sg["value"] / v0 - 1, 4)
        base["segment_growth"] = growth
    return base
