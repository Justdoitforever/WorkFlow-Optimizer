"""Street consensus for each adjustable Stage 4 and Stage 5 input (pure; no I/O).

Inputs are plain dicts in the shared broker-estimate shape (agreed with the uploaded-documents extractor):

``EstimateRow`` (one number)::

    broker, source_kind ("broker" | "guidance" | "aggregator"), doc_id, doc_title, report_date (ISO),
    metric (canonical key, see METRICS), period ("FY2027"), value (percents as fractions, money in USD
    millions, per-share in USD, multiples as x), unit ("pct" | "usd_m" | "usd" | "x" | "ratio"),
    page (int | None), quote (short snippet), optional: rationale (why the broker is there),
    n_analysts (aggregators), basis ("gaap" | "non_gaap" | "": see :mod:`erw.engine.basis`)

``BrokerView`` (one per report)::

    broker, doc_id, doc_title, report_date, page, quote, rating, price_target, prior_price_target,
    valuation_method, wacc, terminal_growth, exit_multiple

For one input, :func:`consensus` picks the rows that answer it (deriving where a broker gives the parts,
e.g. revenue for two years -> growth, capex $ / revenue $ -> capex %), keeps each broker's latest
report, and returns the median, mean, range, count and age of each estimate, a short "why the Street is
there" built from the brokers' own words, and evidence for every number. Order of sources:

1. brokers (uploaded sell-side reports) -> claim type ``consensus``;
2. company guidance only -> claim type ``guidance`` (never called consensus);
3. an aggregator (e.g. Yahoo Finance, unofficial) -> ``consensus``, labelled with its source;
4. nothing -> ``kind == "none"``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from statistics import mean, median
from typing import Any

from erw.domain.models import ClaimType, Evidence
from erw.engine import basis as bs

STALE_DAYS = 120  # an estimate older than this is marked stale

# Input key -> (canonical metric, how to pick the period, display scale, unit, label)
#   period rule: "y1" first forecast year, "final" last forecast year (or the furthest Street year),
#   "any" period-free (discount rate, terminal value: each broker's latest)
STAGE4: dict[str, tuple[str, str]] = {
    "growth_y1": ("revenue_growth", "y1"),
    "growth_final": ("revenue_growth", "final"),
    "gross_margin": ("gross_margin", "y1"),
    "opex_pct": ("opex_pct", "y1"),
    "ebit_margin": ("operating_margin", "y1"),
    "capex_pct": ("capex_pct", "y1"),
    "da_pct": ("da_pct", "y1"),
    "nwc_pct": ("nwc_pct", "y1"),
    "tax_rate": ("tax_rate", "y1"),
    "payout_pct": ("payout_pct", "y1"),
    "debt_rate": ("debt_rate", "y1"),
    "cash_yield": ("cash_yield", "y1"),
}
STAGE5: dict[str, tuple[str, str]] = {
    "risk_free": ("risk_free", "any"),
    "erp": ("erp", "any"),
    "beta": ("beta", "any"),
    "size_premium": ("size_premium", "any"),
    "cost_of_debt": ("cost_of_debt", "any"),
    "tax_rate": ("tax_rate", "any"),
    "target_debt_weight": ("target_debt_weight", "any"),
    "terminal_beta": ("terminal_beta", "any"),
    "terminal_growth": ("terminal_growth", "any"),
    "exit_multiple": ("exit_multiple", "any"),
    "wacc": ("wacc", "any"),
}
METRICS = sorted({m for m, _ in [*STAGE4.values(), *STAGE5.values()]} | {"revenue", "capex", "eps", "fcf"})

# Highlight when the analyst's input is further than this from consensus (display units: pp or x)
THRESHOLD: dict[str, float] = {
    "growth_y1": 2.0,
    "growth_final": 2.0,
    "gross_margin": 1.5,
    "opex_pct": 1.5,
    "ebit_margin": 1.5,
    "capex_pct": 1.0,
    "da_pct": 1.0,
    "nwc_pct": 3.0,
    "tax_rate": 2.0,
    "payout_pct": 15.0,
    "risk_free": 0.5,
    "erp": 0.5,
    "beta": 0.15,
    "size_premium": 0.5,
    "cost_of_debt": 0.75,
    "target_debt_weight": 5.0,
    "terminal_beta": 0.15,
    "terminal_growth": 0.5,
    "exit_multiple": 2.0,
    "wacc": 0.5,
}
DEFAULT_THRESHOLD = 1.5

SHORT = {
    "deutsche bank": "DB",
    "j.p. morgan": "JPM",
    "jp morgan": "JPM",
    "jpmorgan": "JPM",
    "ubs": "UBS",
    "wells fargo": "WF",
    "morgan stanley": "MS",
    "goldman sachs": "GS",
    "bank of america": "BofA",
    "barclays": "Barclays",
    "citi": "Citi",
}


def short_name(broker: str) -> str:
    return SHORT.get((broker or "").strip().lower(), broker or "?")


# ------------------------------------------------------------------ periods
def fy_year(period: Any) -> int | None:
    """``"FY2027E"``, ``"FY27"``, ``"2027"``, ``"CY2027"`` -> 2027 (quarters -> None)."""
    s = str(period or "").upper().strip()
    if re.search(r"Q[1-4]|H[12]", s):
        return None
    m = re.search(r"(\d{4}|\d{2})", s)
    if not m:
        return None
    y = int(m.group(1))
    return y + 2000 if y < 100 else y


def _days(d: str, as_of: date) -> int | None:
    try:
        return (as_of - date.fromisoformat(str(d)[:10])).days
    except ValueError:
        return None


# ------------------------------------------------------------------ result
@dataclass
class Estimate:
    broker: str
    value: float  # fraction / x / USD, the canonical unit
    report_date: str
    age_days: int | None
    doc_title: str
    page: int | None
    quote: str
    rationale: str = ""
    period: str = ""
    derived: str = ""  # how it was worked out, e.g. "FY27 rev / FY26 rev - 1"
    basis: str = ""  # "gaap" | "non_gaap" | "" (not stated)
    basis_note: str = ""
    n_analysts: int | None = None
    lo: float | None = None  # aggregators: lowest / highest analyst
    hi: float | None = None

    @property
    def stale(self) -> bool:
        return self.age_days is not None and self.age_days > STALE_DAYS


@dataclass
class Consensus:
    key: str
    metric: str
    kind: str  # "consensus" | "guidance" | "aggregator" | "none"
    period: str = ""
    estimates: list[Estimate] = field(default_factory=list)
    guidance: list[Estimate] = field(default_factory=list)  # shown as context next to broker consensus
    source_label: str = ""
    reference: list[Estimate] = field(default_factory=list)  # a data provider's consensus, as context
    basis: str = ""  # the basis compared on ("gaap" | "non_gaap"); "" when the line is the same on both
    other_basis: Consensus | None = None  # the same line on the other basis: context, never compared
    unknown: list[Estimate] = field(default_factory=list)  # basis not stated: shown, flagged, not used

    @property
    def basis_label(self) -> str:
        return bs.LABEL[self.basis] if self.basis else ""

    @property
    def provider(self) -> bool:
        """Headline is a professional provider's consensus (e.g. Capital IQ), not an unofficial one."""
        return self.kind == "aggregator" and agg_rank(self.source_label) < 2

    @property
    def values(self) -> list[float]:
        return [e.value for e in self.estimates]

    @property
    def median(self) -> float | None:
        return median(self.values) if self.values else None

    @property
    def mean(self) -> float | None:
        return mean(self.values) if self.values else None

    @property
    def low(self) -> float | None:
        vals = self.values + [e.lo for e in self.estimates if e.lo is not None]
        return min(vals) if vals else None

    @property
    def high(self) -> float | None:
        vals = self.values + [e.hi for e in self.estimates if e.hi is not None]
        return max(vals) if vals else None

    @property
    def n(self) -> int:
        if self.kind == "aggregator" and self.estimates and self.estimates[0].n_analysts:
            return self.estimates[0].n_analysts
        return len(self.estimates)

    @property
    def claim_type(self) -> ClaimType:
        return ClaimType.GUIDANCE if self.kind == "guidance" else ClaimType.CONSENSUS

    @property
    def oldest_days(self) -> int | None:
        ages = [e.age_days for e in self.estimates if e.age_days is not None]
        return max(ages) if ages else None

    def evidence(self) -> list[Evidence]:
        """One evidence pointer per number shown (each broker's estimate and any guidance)."""
        return [
            Evidence(
                source_type="upload" if self.kind != "aggregator" else "url",
                ref=e.doc_title or e.broker,
                page=str(e.page) if e.page is not None else None,
                locator=f"{self.metric} {e.period}".strip(),
                quote=e.quote,
            )
            for e in [*self.estimates, *self.reference, *self.guidance]
        ]


PROVIDERS = ("capital iq", "bloomberg", "factset", "lseg", "refinitiv", "visible alpha")


def agg_rank(name: str) -> int:
    """Which aggregate to trust first: a terminal export (Capital IQ, Bloomberg, FactSet) 0, consensus
    quoted in a broker report 1, Yahoo 2."""
    n = (name or "").lower()
    if any(p in n for p in PROVIDERS):
        return 0
    if "yahoo" in n:
        return 2
    return 1


def _best_aggregate(ests: list[Estimate]) -> Estimate | None:
    if not ests:
        return None
    best = min(agg_rank(e.broker) for e in ests)
    return max((e for e in ests if agg_rank(e.broker) == best), key=lambda e: e.report_date or "")


# ------------------------------------------------------------------ row helpers
def _f(v: Any) -> float | None:
    try:
        return float(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def _estimate(row: dict[str, Any], value: float, as_of: date, derived: str = "") -> Estimate:
    page = row.get("page")
    return Estimate(
        broker=str(row.get("broker") or "?"),
        value=value,
        report_date=str(row.get("report_date") or "")[:10],
        age_days=_days(str(row.get("report_date") or ""), as_of),
        doc_title=str(row.get("doc_title") or ""),
        page=int(str(page).split(".")[0]) if str(page or "").replace(".", "", 1).isdigit() else None,
        quote=str(row.get("quote") or "")[:240],
        rationale=str(row.get("rationale") or "")[:240],
        period=str(row.get("period") or ""),
        derived=derived,
        basis=str(row.get("basis") or ""),
        basis_note=str(row.get("basis_note") or ""),
        n_analysts=int(row["n_analysts"]) if _f(row.get("n_analysts")) else None,
        lo=None if derived else _f(row.get("low")),
        hi=None if derived else _f(row.get("high")),
    )


def _as_fraction(row: dict[str, Any]) -> float | None:
    """Percent-type rows as fractions (tolerates "10.5" given in pct points)."""
    v = _f(row.get("value"))
    if v is None:
        return None
    if str(row.get("unit") or "pct") in ("pct", "%") and abs(v) > 1.5:
        return v / 100
    return v


def _rows(rows: list[dict[str, Any]], kind: str, metric: str) -> list[dict[str, Any]]:
    return [
        r
        for r in rows
        if (r.get("source_kind") or "broker") == kind
        and r.get("metric") == metric
        and _f(r.get("value")) is not None
    ]


def _by_year(rows: list[dict[str, Any]], year: int | None) -> list[dict[str, Any]]:
    return [r for r in rows if year is None or fy_year(r.get("period")) == year]


def _derive(
    rows: list[dict[str, Any]], kind: str, metric: str, year: int, base_revenue: float | None, as_of: date
) -> list[Estimate]:
    """Estimates a broker gives only in parts (same broker, same report)."""
    out: list[Estimate] = []
    by_doc: dict[tuple[str, str], dict[tuple[str, int | None], dict[str, Any]]] = {}
    for r in rows:
        if (r.get("source_kind") or "broker") != kind or _f(r.get("value")) is None:
            continue
        key = (str(r.get("broker")), str(r.get("doc_id") or r.get("report_date")))
        by_doc.setdefault(key, {})[(str(r.get("metric")), fy_year(r.get("period")))] = r
    for parts in by_doc.values():
        rev = parts.get(("revenue", year))
        if metric == "revenue_growth" and rev:
            prev = parts.get(("revenue", year - 1))
            prev_v = _f(prev.get("value")) if prev else None
            label = f"FY{year} revenue / FY{year - 1} revenue - 1"
            if prev_v is None and base_revenue:
                prev_v, label = base_revenue, f"FY{year} revenue / reported FY{year - 1} revenue - 1"
            cur_v = _f(rev.get("value"))
            if prev_v and cur_v:
                out.append(_estimate(rev, cur_v / prev_v - 1, as_of, label))
        elif metric in LEVEL_OF and rev:
            part = parts.get((LEVEL_OF[metric], year))
            pv, rv = (_f(part.get("value")) if part else None), _f(rev.get("value"))
            if part and pv is not None and rv:
                v = abs(pv) if metric in ("capex_pct", "da_pct") else pv
                out.append(_estimate(part, v / rv, as_of, f"{part['metric']} / revenue, FY{year}"))
        elif metric == "opex_pct":
            gm, om = parts.get(("gross_margin", year)), parts.get(("operating_margin", year))
            gp, oi = parts.get(("gross_profit", year)), parts.get(("operating_income", year))
            g, o = (_as_fraction(gm) if gm else None), (_as_fraction(om) if om else None)
            if g is not None and o is not None and om:
                out.append(_estimate(om, g - o, as_of, f"gross margin - operating margin, FY{year}"))
            elif gp and oi and rev and (rv := _f(rev.get("value"))):
                gv, ov = _f(gp.get("value")), _f(oi.get("value"))
                if gv is not None and ov is not None:
                    out.append(
                        _estimate(
                            oi,
                            (gv - ov) / rv,
                            as_of,
                            f"(gross profit - operating income) / revenue, FY{year}",
                        )
                    )
    return out


# Ratio inputs a broker may give only as a dollar line: ratio metric -> level metric (divided by revenue)
LEVEL_OF = {
    "capex_pct": "capex",
    "da_pct": "da",
    "nwc_pct": "nwc",
    "gross_margin": "gross_profit",
    "operating_margin": "operating_income",
}


def rows_from_views(views: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Stage 5 rate rows (WACC, terminal growth, exit multiple) from the brokers' valuation views."""
    out = []
    for v in views or []:
        if not isinstance(v, dict) or v.get("source_kind") == "aggregator" or v.get("peer"):
            continue
        for metric, unit in (("wacc", "pct"), ("terminal_growth", "pct"), ("exit_multiple", "x")):
            if _f(v.get(metric)) is None:
                continue
            # each input's own page and sentence when the extractor gives them, else the view's
            page = v.get(f"{metric}_page") or v.get("valuation_method_page") or v.get("page")
            quote = (v.get("field_quotes") or {}).get(metric) or v.get("valuation_method") or v.get("quote")
            out.append(
                {
                    **{k: v.get(k) for k in ("broker", "doc_id", "doc_title", "report_date")},
                    "page": page,
                    "source_kind": "broker",
                    "metric": metric,
                    "period": "",
                    "value": v[metric],
                    "unit": unit,
                    "quote": str(quote or "")[:200],
                }
            )
    return out


def _latest_per_broker(ests: list[Estimate]) -> list[Estimate]:
    best: dict[str, Estimate] = {}
    for e in ests:
        cur = best.get(e.broker)
        if cur is None or (e.report_date, e.value) > (cur.report_date, cur.value):
            best[e.broker] = e
    return sorted(best.values(), key=lambda e: e.broker)


def _collect(
    rows: list[dict[str, Any]],
    kind: str,
    metric: str,
    year: int | None,
    base_revenue: float | None,
    as_of: date,
) -> list[Estimate]:
    direct = [
        _estimate(r, v, as_of)
        for r in _by_year(_rows(rows, kind, metric), year)
        if (v := (_as_fraction(r) if str(r.get("unit") or "pct") in ("pct", "%") else _f(r.get("value"))))
        is not None
    ]
    if year is not None:
        have = {e.broker for e in direct}
        direct += [e for e in _derive(rows, kind, metric, year, base_revenue, as_of) if e.broker not in have]
    return _latest_per_broker(direct)


def _furthest_year(rows: list[dict[str, Any]], metric: str) -> int | None:
    years = [
        fy_year(r.get("period"))
        for r in rows
        if r.get("metric") in (metric, "revenue") and fy_year(r.get("period")) is not None
    ]
    return max(y for y in years if y is not None) if years else None


# ------------------------------------------------------------------ public API
def consensus(
    key: str,
    rows: list[dict[str, Any]],
    periods: list[str] | None = None,
    stage: int = 4,
    as_of: date | None = None,
    base_revenue: float | None = None,
    basis: str = bs.GAAP,
) -> Consensus:
    """Street view for one input key. ``periods`` are the forecast labels (``FY2026E`` ...).

    ``basis`` is the basis of the analyst's input (the linked model is GAAP). For a basis-sensitive line
    (EPS, margins, tax rate ...) only rows on that basis are compared; the other basis is kept as context
    (``other_basis``) and rows whose basis is not stated are listed (``unknown``) but never used."""
    as_of = as_of or date.today()
    rows = bs.clean([r for r in rows if not r.get("peer")])  # peers' rows are not this company's
    table = STAGE4 if stage == 4 else STAGE5
    if key not in table:
        return Consensus(key, key, "none")
    metric = table[key][0]
    if not bs.is_sensitive(metric):
        return _consensus(key, rows, periods, stage, as_of, base_revenue)
    c = _consensus(key, bs.for_basis(rows, basis), periods, stage, as_of, base_revenue)
    c.basis = basis
    alt = _consensus(key, bs.for_basis(rows, bs.other(basis)), periods, stage, as_of, base_revenue)
    if alt.kind != "none" and alt.median is not None:
        alt.basis = bs.other(basis)
        c.other_basis = alt
    unk = _consensus(key, bs.for_basis(rows, bs.UNKNOWN), periods, stage, as_of, base_revenue)
    c.unknown = [*unk.estimates, *unk.guidance] if unk.kind != "none" else []
    return c


def _consensus(
    key: str,
    rows: list[dict[str, Any]],
    periods: list[str] | None,
    stage: int,
    as_of: date,
    base_revenue: float | None,
) -> Consensus:
    table = STAGE4 if stage == 4 else STAGE5
    metric, rule = table[key]
    periods = periods or []
    year: int | None = None
    if rule == "y1":
        year = fy_year(periods[0]) if periods else None
    elif rule == "final":
        want = fy_year(periods[-1]) if periods else None
        # Brokers rarely publish five years out: use the furthest year they do give, said so in the label
        avail = _furthest_year([r for r in rows if (r.get("source_kind") or "broker") != "guidance"], metric)
        year = min(want, avail) if want and avail else (want or avail)
    period = f"FY{year}" if year else ""
    if rule != "any" and year is None:
        return Consensus(key, metric, "none")
    y1_base = base_revenue if (periods and year == fy_year(periods[0])) else None
    brokers = _collect(rows, "broker", metric, year, y1_base, as_of)
    guidance = _collect(rows, "guidance", metric, year, y1_base, as_of)
    ref = _best_aggregate(_collect(rows, "aggregator", metric, year, y1_base, as_of))
    refs = [ref] if ref else []
    if brokers:
        return Consensus(key, metric, "consensus", period, brokers, guidance, "Uploaded broker reports", refs)
    if ref and agg_rank(ref.broker) < 2:  # a provider's consensus (Capital IQ) outranks guidance
        return Consensus(key, metric, "aggregator", period, refs, guidance, ref.broker)
    if guidance:
        return Consensus(key, metric, "guidance", period, guidance, [], "Company guidance", refs)
    if ref:
        return Consensus(key, metric, "aggregator", period, refs, [], ref.broker)
    return Consensus(key, metric, "none", period)


def all_consensus(
    keys: list[str],
    rows: list[dict[str, Any]],
    periods: list[str] | None = None,
    stage: int = 4,
    as_of: date | None = None,
    base_revenue: float | None = None,
    basis: str = bs.GAAP,
) -> dict[str, Consensus]:
    rows = bs.clean([r for r in rows if not r.get("peer")])
    return {k: consensus(k, rows, periods, stage, as_of, base_revenue, basis) for k in keys}


# ------------------------------------------------------------------ formatting (display units)
def fmt(value: float | None, scale: float = 100.0, unit: str = "%") -> str:
    """A canonical value in the input's own display units: 0.105 -> "10.5%", 22 -> "22.0x"."""
    if value is None:
        return "-"
    shown = value * scale
    if unit == "%":
        return f"{shown:.1f}%"
    if unit == "x":
        return f"{shown:.1f}x"
    return f"{shown:.2f}"


def gap(c: Consensus, user_shown: float | None, scale: float = 100.0) -> float | None:
    """Analyst input minus consensus median, in display units (None when either is missing)."""
    if c.median is None or user_shown is None:
        return None
    return float(user_shown) - c.median * scale


def differs(c: Consensus, user_shown: float | None, scale: float = 100.0) -> bool:
    g = gap(c, user_shown, scale)
    return g is not None and abs(g) > THRESHOLD.get(c.key, DEFAULT_THRESHOLD)


def _age(days: int | None) -> str:
    if days is None:
        return "date unknown"
    if days < 1:
        return "today"
    if days < 60:
        return f"{days}d old"
    return f"{days // 30}mo old"


def headline(c: Consensus, scale: float = 100.0, unit: str = "%") -> str:
    """Chip text: "Street 10.5%" / "Guide 10.0%" / "Street -"; a basis-sensitive line names its basis
    ("Street 36.1% GAAP", "Street: non-GAAP only")."""
    if c.kind == "none" or c.median is None:
        if c.basis and c.other_basis is not None:
            return f"Street: {bs.SHORT[c.other_basis.basis]} only"
        if c.basis and c.unknown:
            return "Street: basis?"
        return "Street -"
    tag = {"guidance": "Guide", "aggregator": "Street" if c.provider else "Street*"}.get(c.kind, "Street")
    return f"{tag} {fmt(c.median, scale, unit)}" + (f" {bs.SHORT[c.basis]}" if c.basis else "")


def basis_note(c: Consensus, scale: float = 100.0, unit: str = "%") -> str:
    """What the popover says about the basis: compared like with like, the other basis as context, and
    any figure whose basis no source states."""
    if not c.basis:
        return ""
    f = lambda v: fmt(v, scale, unit)  # noqa: E731
    parts: list[str] = []
    if c.kind != "none" and c.median is not None:
        parts.append(f"Compared on a {bs.label(c.basis)} basis, like the input.")
    o = c.other_basis
    if o is not None and o.median is not None:
        each = ", ".join(f"{short_name(e.broker)} {f(e.value)}" for e in o.estimates[:4])
        parts.append(
            f"The Street's {bs.label(o.basis)} figure{'s' if o.n > 1 else ''} ({each}) "
            f"{'are' if o.n > 1 else 'is'} on another basis and not compared with this input"
            + (
                ": the non-GAAP reconciliation in Stage 4 compares them with the model."
                if o.basis == bs.NON_GAAP
                else "."
            )
        )
    if c.unknown:
        each = ", ".join(f"{short_name(e.broker)} {f(e.value)}" for e in c.unknown[:4])
        parts.append(f"Basis not stated, so not used: {each}.")
    return " ".join(parts)


def why(c: Consensus, scale: float = 100.0, unit: str = "%") -> str:
    """Short "why the Street is there", from the sources' own words (no invention)."""
    if c.kind == "none" or c.median is None:
        if c.basis and (c.other_basis is not None or c.unknown):
            return f"No {bs.label(c.basis)} figure for this input in the sources. " + basis_note(
                c, scale, unit
            )
        return "No consensus available. Upload broker reports to see Street views."
    f = lambda v: fmt(v, scale, unit)  # noqa: E731
    per = f" for {c.period}" if c.period else ""
    if c.kind == "guidance":
        lead = f"Company guidance{per}: {f(c.median)}" + (
            f" (range {f(c.low)} to {f(c.high)})" if c.low != c.high else ""
        )
        lead += ". Guidance, not consensus: no broker estimates for this input yet."
    elif c.kind == "aggregator":
        e = c.estimates[0]
        lead = f"{c.source_label}{per}: {f(c.median)}" + (f" from {c.n} estimates" if c.n > 1 else "")
        lead += f", range {f(c.low)} to {f(c.high)}" if c.low != c.high else ""
        lead += f", as of {e.report_date}" if e.report_date else ""
        lead += (
            ". The export does not name the brokers or their reasons: upload their reports for that."
            if c.provider
            else ". Unofficial aggregate; brokers and their reasons are not named."
        )
        for g in c.guidance[:1]:
            lead += f" Company guidance {f(g.value)} ({g.doc_title or g.broker}" + (
                f" p.{g.page})." if g.page else ")."
            )
    else:
        each = ", ".join(f"{short_name(e.broker)} {f(e.value)}" for e in c.estimates)
        stat = f"median of {c.n}: " if c.n > 2 else "mean of 2: " if c.n == 2 else "one broker only: "
        lead = f"Street at {f(c.median)}{per} ({stat}{each}"
        lead += f"; range {f(c.low)} to {f(c.high)})." if c.n > 1 else ")."
        for g in c.guidance[:1]:
            lead += f" Company guidance {f(g.value)} ({g.doc_title or g.broker}" + (
                f" p.{g.page})." if g.page else ")."
            )
    if c.kind in ("consensus", "guidance"):
        for r in c.reference[:1]:
            lead += f" {r.broker}: {f(r.value)}" + (f" ({r.n_analysts} estimates" if r.n_analysts else " (")
            lead += (", " if r.n_analysts else "") + f"as of {r.report_date})." if r.report_date else ")."
    reasons = [
        f"{short_name(e.broker)}: “{(e.rationale or e.quote).strip()[:140]}”"
        for e in c.estimates
        if (e.rationale or e.quote).strip()
    ][:3]
    if reasons and c.kind != "aggregator":
        lead += (
            " " + ("Brokers cite " if c.kind == "consensus" else "Source says ") + "; ".join(reasons) + "."
        )
    if c.basis:
        lead += " " + basis_note(c, scale, unit)
    return lead


def sources(c: Consensus) -> list[dict[str, Any]]:
    """One line per number: who, value, date, age, page, document, how derived."""
    return [
        {
            "broker": e.broker,
            "value": e.value,
            "period": e.period,
            "date": e.report_date,
            "age": _age(e.age_days),
            "stale": e.stale,
            "page": e.page,
            "doc": e.doc_title,
            "derived": e.derived,
            "basis": e.basis,
            "basis_note": e.basis_note,
            "kind": "guidance"
            if e in c.guidance or (c.kind == "guidance" and e not in c.reference)
            else "aggregator"
            if e in c.reference
            else c.kind,
        }
        for e in [*c.estimates, *c.reference, *c.guidance]
    ]


# ------------------------------------------------------------------ price targets (Stage 5)
@dataclass
class TargetsView:
    views: list[dict[str, Any]]
    as_of: date

    def _latest(self) -> list[dict[str, Any]]:
        best: dict[str, dict[str, Any]] = {}
        for v in self.views:
            b = str(v.get("broker") or "?")
            if b not in best or str(v.get("report_date") or "") > str(best[b].get("report_date") or ""):
                best[b] = v
        return sorted(best.values(), key=lambda v: str(v.get("broker")))

    @property
    def latest(self) -> list[dict[str, Any]]:
        out = []
        for v in self._latest():
            out.append({**v, "age_days": _days(str(v.get("report_date") or ""), self.as_of)})
        return out

    @property
    def targets(self) -> list[float]:
        return [t for v in self._latest() if (t := _f(v.get("price_target"))) is not None]

    def summary(self) -> dict[str, Any]:
        t = self.targets
        ratings: dict[str, int] = {}
        for v in self._latest():
            r = str(v.get("rating") or "").strip()
            if r:
                ratings[r] = ratings.get(r, 0) + 1
        return {
            "n": len(t),
            "median": median(t) if t else None,
            "mean": mean(t) if t else None,
            "low": min(t) if t else None,
            "high": max(t) if t else None,
            "ratings": ratings,
        }


def targets(views: list[dict[str, Any]], as_of: date | None = None) -> TargetsView:
    return TargetsView(
        [v for v in views or [] if isinstance(v, dict) and not v.get("peer")], as_of or date.today()
    )


def position(value: float | None, low: float | None, high: float | None, brokers: bool = True) -> str:
    """Where the analyst's value sits against the brokers' (or an aggregate's) target range."""
    if value is None or low is None or high is None:
        return ""
    who = "broker" if brokers else "Street"
    if value < low:
        return f"below every {who} target"
    if value > high:
        return f"above every {who} target"
    return "inside the brokers' range" if brokers else "inside the Street range"
