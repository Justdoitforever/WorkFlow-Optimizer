"""The numbers and comparisons the drafted prose rests on (pure; reads :class:`Sources` only).

* :class:`Fin`: history from the approved Stage 3 and the base-case forecast from Stage 4, by year;
* :func:`street`: the Street's figure for one metric and year (each broker's latest note; GAAP and
  non-GAAP never mixed);
* :func:`earnings_compare`: our EPS / operating margin against the Street's on one basis: non-GAAP to
  non-GAAP when the Stage 4 non-GAAP layer is on and the Street quotes non-GAAP figures
  (:attr:`Fin.basis`), else GAAP to GAAP; a figure whose basis is not stated is never compared;
* :func:`differences`: where the analyst's model differs from consensus and the brokers (revenue,
  operating margin, EPS, price target), largest first, each with the model driver behind it;
* :func:`debates`: the questions brokers argue about, each with the bull and the bear case in the
  brokers' own words and a citation (a side no broker took is said to be missing, not invented).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from erw.engine import basis as bs
from erw.engine import non_gaap as ng
from erw.services import doc_screen
from erw.services import scorecard as sc
from erw.services.report_draft import text as tx
from erw.services.report_draft.sources import Sources
from erw.services.report_draft.writer import join_names, money, musd, pct, pts, short_quote


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _div(a: float | None, b: float | None) -> float | None:
    return a / b if a is not None and b not in (None, 0) else None


def _growth(series: list[float | None]) -> list[float | None]:
    out: list[float | None] = [None]
    for a, b in zip(series, series[1:], strict=False):
        r = _div(b, a)
        out.append(r - 1 if r is not None else None)
    return out


def _year_gap(hist: list[str], fc: list[str]) -> int | None:
    def yr(label: str) -> int | None:
        m = re.search(r"(\d{2,4})", label)
        if not m:
            return None
        y = int(m.group(1))
        return y + 2000 if y < 100 else y

    a, b = (yr(hist[-1]) if hist else None), (yr(fc[0]) if fc else None)
    return b - a if a is not None and b is not None else None


@dataclass
class Fin:
    years: list[str]  # history, short labels: FY21 ... FY25
    fc_years: list[str]  # FY26E ...
    hist: dict[str, list[float | None]]
    fc: dict[str, list[float | None]]
    financial: bool = False
    # the basis our earnings are compared with the Street's on (erw.engine.non_gaap.comparison_basis):
    # "non_gaap" only with the Stage 4 layer on and non-GAAP Street figures; ``layer`` is the base case's
    # non-GAAP reconciliation ({} when the layer is off)
    basis: str = bs.GAAP
    layer: dict[str, Any] = field(default_factory=dict)
    basis_why: str = ""
    # the bank template's lines (erw.engine.bank_model), base case, the reported base year first then the
    # forecast years: NIM, provisions, efficiency, CET1, ROTCE, TBVPS ... ({} for any other model)
    bank: dict[str, list[float | None]] = field(default_factory=dict)
    # the SaaS template's lines (erw.engine.saas_model), base case, base year first: ARR, NRR, billings,
    # FCF less SBC, Rule of 40 ... only what the company reports or the model calculates ({} otherwise)
    saas: dict[str, list[float | None]] = field(default_factory=dict)
    saas_info: dict[str, Any] = field(default_factory=dict)  # mode label, not reported items
    # the retail template's lines (erw.engine.retail_model), base case, base year first
    retail: dict[str, list[float | None]] = field(default_factory=dict)

    @property
    def is_bank(self) -> bool:
        return bool(self.bank)

    @property
    def is_saas(self) -> bool:
        return bool(self.saas)

    def s(self, item: str, i: int = 0) -> float | None:
        """A SaaS line: ``i`` 0 is the reported base year, 1 the first forecast year."""
        vals = self.saas.get(item) or []
        return vals[i] if 0 <= i < len(vals) else None

    def b(self, item: str, i: int = 0) -> float | None:
        """A bank line: ``i`` 0 is the reported base year, 1 the first forecast year."""
        vals = self.bank.get(item) or []
        return vals[i] if 0 <= i < len(vals) else None

    @property
    def non_gaap(self) -> bool:
        return self.basis == bs.NON_GAAP

    def h(self, item: str, i: int = -1) -> float | None:
        vals = self.hist.get(item) or []
        try:
            return vals[i]
        except IndexError:
            return None

    def f(self, item: str, i: int = 0) -> float | None:
        vals = self.fc.get(item) or []
        try:
            return vals[i]
        except IndexError:
            return None

    @property
    def last(self) -> str:
        return self.years[-1] if self.years else ""

    def cagr(self, item: str, n: int = 4) -> tuple[float | None, str]:
        vals = [v for v in (self.hist.get(item) or [])]
        if len(vals) < 2:
            return None, ""
        n = min(n, len(vals) - 1)
        a, b = vals[-1 - n], vals[-1]
        if not a or not b or a <= 0 or b <= 0:
            return None, ""
        return (b / a) ** (1 / n) - 1, f"{self.years[-1 - n]}-{self.years[-1]}"


def fin(src: Sources) -> Fin:
    d = src.data
    hist: dict[str, list[float | None]] = {}
    for item in (
        "revenue",
        "gross_profit",
        "operating_income",
        "net_income",
        "eps_diluted",
        "cfo",
        "capex",
        "buybacks",
        "dividends",
        "rd",
        "sbc",
    ):
        hist[item] = [_num(v) for v in d.annual(item)]
    for item in ("cash", "securities", "debt", "equity", "total_assets"):
        hist[item] = [_num(v) for v in d.year_end(item)]
    rev = hist["revenue"]
    hist["growth"] = _growth(rev)
    hist["gross_margin"] = [_div(g, r) for g, r in zip(hist["gross_profit"], rev, strict=False)]
    hist["op_margin"] = [_div(o, r) for o, r in zip(hist["operating_income"], rev, strict=False)]
    hist["net_margin"] = [_div(n, r) for n, r in zip(hist["net_income"], rev, strict=False)]
    hist["fcf"] = [_num(v) for v in d.reported_fcf()]  # less capitalised software where the model deducts it
    eq = hist["equity"]
    roe: list[float | None] = [None]
    roe += [
        _div(n, (a + b) / 2) if n is not None and a and b else None
        for n, a, b in zip(hist["net_income"][1:], eq, eq[1:], strict=False)
    ]
    hist["roe"] = roe
    fc: dict[str, list[float | None]] = {}
    for item in (
        "revenue",
        "gross_profit",
        "operating_income",
        "net_income",
        "eps_diluted",
        "unlevered_fcf",
        "diluted_shares",
    ):
        fc[item] = [_num(v) for v in d.fc_line(item)]
    frev = fc["revenue"]
    fc["growth"] = _growth([rev[-1] if rev else None, *frev])[1:] if frev else []
    if fc["growth"] and _year_gap(list(d.hist_labels), list(d.fc_periods("base"))) != 1:
        fc["growth"][0] = None  # the forecast does not start the year after the last reported year
    fc["gross_margin"] = [_div(g, r) for g, r in zip(fc["gross_profit"], frev, strict=False)]
    fc["op_margin"] = [_div(o, r) for o, r in zip(fc["operating_income"], frev, strict=False)]
    fc["net_margin"] = [_div(n, r) for n, r in zip(fc["net_income"], frev, strict=False)]
    cb = ng.comparison_basis(d.forecast or {}, [r for r in d.street_rows or [] if isinstance(r, dict)])
    layer: dict[str, Any] = cb["layer"] or {}
    if layer:
        est = [k for k, p in enumerate(layer.get("periods") or []) if not str(p).endswith("A")]
        for key, line in (
            ("eps_ng", "eps"),
            ("op_margin_ng", "operating_margin"),
            ("operating_income_ng", "operating_income"),
            ("net_income_ng", "net_income"),
            ("eps_gaap_layer", "gaap_eps"),
        ):
            vals = list(layer.get(line) or [])
            fc[key] = [_num(vals[k]) if k < len(vals) else None for k in est]
        # the company's own non-GAAP history (its reconciliation), by the history's year labels
        recon = {
            _fy(str(h.get("period") or "")): h
            for h in ((d.forecast or {}).get("schedules") or {}).get("non_gaap", {}).get("history") or []
            if isinstance(h, dict)
        }
        hist["eps_ng"] = [_num((recon.get(_fy(y)) or {}).get("non_gaap_eps")) for y in d.hist_labels]
        hist["op_margin_ng"] = [
            _div(_num((recon.get(_fy(y)) or {}).get("non_gaap_operating_income")), r)
            for y, r in zip(d.hist_labels, rev, strict=False)
        ]
    return Fin(
        list(d.hist_labels),
        list(d.fc_periods("base")),
        hist,
        fc,
        bool(d.financial),
        basis=cb["basis"],
        layer=layer,
        basis_why=str(cb["why"]),
        bank=_bank_lines(d.statement("base")),
        saas=_saas_lines(d.statement("base")),
        saas_info=_saas_info(d.statement("base")),
        retail=_retail_lines(d.statement("base")),
    )


BANK_LINES = (
    "interest_income",
    "interest_expense",
    "net_interest_income",
    "fee_income",
    "noninterest_expense",
    "ppnr",
    "provision",
    "net_income_common",
    "loans",
    "deposits",
    "tangible_common_equity",
    "common_dividends",
    "buybacks",
    "cet1_ratio",
    "nim",
    "asset_yield",
    "loan_yield",
    "other_yield",
    "deposit_cost",
    "funding_cost",
    "cost_of_funds",
    "efficiency_ratio",
    "credit_cost",
    "nco_rate",
    "reserve_ratio",
    "roe",
    "rotce",
    "tbvps",
    "payout_ratio",
)


def _bank_lines(st: dict[str, Any]) -> dict[str, list[float | None]]:
    """The bank template's lines from one case's statements, base year first; {} for another template or
    when the first column is not a reported year."""
    from erw.engine import bank_model

    periods = list(st.get("periods") or [])
    if st.get("template") != bank_model.TEMPLATE or not periods or not str(periods[0]).endswith("A"):
        return {}
    out: dict[str, list[float | None]] = {}
    for part in ("ratios", "capital", "balance_sheet", "income_statement"):
        for key, vals in (st.get(part) or {}).items():
            if key in BANK_LINES and isinstance(vals, list) and key not in out:
                out[key] = [_num(v) for v in vals[: len(periods)]]
    return out


# SaaS line -> (block in st["saas"], key)
SAAS_LINES: dict[str, tuple[str, str]] = {
    "arr": ("arr", "ending"),
    "arr_growth": ("arr", "growth"),
    "net_new_arr": ("arr", "net_new"),
    "nrr": ("arr", "nrr"),
    "grr": ("arr", "grr"),
    "subscription_revenue": ("revenue", "subscription"),
    "services_revenue": ("revenue", "services"),
    "subscription_growth": ("revenue", "subscription_growth"),
    "billings": ("billings", "billings"),
    "billings_growth": ("billings", "billings_growth"),
    "deferred_revenue": ("billings", "deferred_current"),
    "crpo": ("rpo", "crpo"),
    "rpo": ("rpo", "rpo"),
    "fcf": ("cash", "fcf"),
    "fcf_margin": ("cash", "fcf_margin"),
    "sbc": ("cash", "sbc"),
    "sbc_pct": ("cash", "sbc_pct"),
    "fcf_less_sbc": ("cash", "fcf_less_sbc"),
    "fcf_less_sbc_margin": ("cash", "fcf_less_sbc_margin"),
    "rule_of_40": ("cash", "rule_of_40"),
    "net_dilution": ("shares", "net_dilution_pct"),
    "magic_number": ("unit_economics", "magic_number"),
    "sm_pct": ("margins", "sm_pct"),
}


def _saas_lines(st: dict[str, Any]) -> dict[str, list[float | None]]:
    """The SaaS template's lines from one case's statements, base year first; {} for another template or
    when the first column is not a reported year. A line with no value in any year is left out."""
    periods = list(st.get("periods") or [])
    sa = st.get("saas") if st.get("template") == "saas" else None
    if not isinstance(sa, dict) or not periods or not str(periods[0]).endswith("A"):
        return {}
    out: dict[str, list[float | None]] = {}
    for key, (block, line) in SAAS_LINES.items():
        vals = (sa.get(block) or {}).get(line) if isinstance(sa.get(block), dict) else None
        if isinstance(vals, list) and any(isinstance(v, (int, float)) for v in vals):
            out[key] = [_num(v) for v in vals[: len(periods)]]
    return out


def _retail_lines(st: dict[str, Any]) -> dict[str, list[float | None]]:
    from erw.services.report_draft import retail  # late: it reads this module's formats

    return retail.lines(st)


def _saas_info(st: dict[str, Any]) -> dict[str, Any]:
    sa = st.get("saas") if st.get("template") == "saas" else None
    if not isinstance(sa, dict):
        return {}
    return {
        "mode": sa.get("revenue_mode"),
        "mode_label": sa.get("mode_label") or "",
        "not_reported": [str(x.get("item")) for x in sa.get("not_reported") or [] if isinstance(x, dict)],
    }


# ------------------------------------------------------------------ the Street
@dataclass
class StreetFig:
    metric: str
    year: str  # "FY2027"
    median: float
    n: int
    low: float
    high: float
    kind: str  # "brokers" | the aggregator's name | "guidance"
    names: list[str]
    rows: list[dict[str, Any]]

    @property
    def who(self) -> str:
        if self.kind == "brokers":
            return f"the median of {self.n} broker{'s' if self.n != 1 else ''} ({', '.join(self.names[:4])})"
        if self.kind == "guidance":
            return "company guidance"
        if self.kind.endswith("consensus"):  # a data provider's export: "Bloomberg consensus (29 estimates)"
            n = next((r.get("n_analysts") for r in self.rows if r.get("n_analysts")), None)
            return f"{self.kind} ({int(n)} estimates)" if n else self.kind
        return f"consensus ({self.kind})"

    def docs(self) -> list[str]:
        out = []
        for r in self.rows:
            if r.get("doc_id"):
                out.append(f"{r['doc_id']} p.{r['page']}" if r.get("page") else str(r["doc_id"]))
        return out


def _fy(year_label_: str) -> str:
    m = re.search(r"(\d{2,4})", year_label_)
    if not m:
        return ""
    y = int(m.group(1))
    return f"FY{y + 2000 if y < 100 else y}"


def street(
    src: Sources, metric: str, year: str, *, gaap_only: bool = False, basis: str | None = None
) -> StreetFig | None:
    """The Street's figure for ``metric`` in fiscal ``year`` (any label: "FY27E", "FY2027"): each
    broker's latest note, else a data provider's consensus, else company guidance. With ``gaap_only``
    a non-GAAP figure is never used; with ``basis`` a basis-sensitive figure is used only on that basis
    (a figure whose basis is not stated never is)."""
    fy = _fy(year)
    want = bs.GAAP if gaap_only else basis
    rows = [
        r
        for r in street_rows(src)
        if r.get("metric") == metric
        and str(r.get("period") or "") == fy
        and _num(r.get("value")) is not None
        and (want is None or not bs.is_sensitive(metric) or r.get("basis") == want)
    ]
    for kind in ("broker", "aggregator", "guidance"):
        pick = [r for r in rows if (r.get("source_kind") or "broker") == kind]
        if not pick:
            continue
        latest: dict[str, dict[str, Any]] = {}
        for r in pick:
            b = str(r.get("broker") or "?")
            if b not in latest or str(r.get("report_date") or "") > str(latest[b].get("report_date") or ""):
                latest[b] = r
        vals = [float(r["value"]) for r in latest.values()]
        label = (
            "brokers" if kind == "broker" else "guidance" if kind == "guidance" else str(next(iter(latest)))
        )
        return StreetFig(
            metric,
            fy,
            median(vals),
            len(vals),
            min(vals),
            max(vals),
            label,
            sorted(latest),
            list(latest.values()),
        )
    return None


def street_rows(src: Sources) -> list[dict[str, Any]]:
    """The company's Street rows with their accounting basis tagged (erw.engine.basis: the source's own
    label, a labelled repeat, or GAAP when no source for the company quotes adjusted figures; else not
    stated). Peers' rows are left out."""
    return bs.clean([r for r in src.data.street_rows if isinstance(r, dict) and not r.get("peer")])


def _year_rows(src: Sources, metric: str, year: str) -> list[dict[str, Any]]:
    fy = _fy(year)
    return [r for r in street_rows(src) if r.get("metric") == metric and str(r.get("period") or "") == fy]


def non_gaap_only(src: Sources, metric: str, year: str) -> bool:
    """The Street gives this figure only on a non-GAAP (adjusted) basis."""
    rows = _year_rows(src, metric, year)
    return bool(rows) and all(r.get("basis") == bs.NON_GAAP for r in rows)


def basis_unstated(src: Sources, metric: str, year: str) -> bool:
    """The Street gives this basis-sensitive figure, but none of it is labelled GAAP and some of it
    states no basis while other sources for the company quote non-GAAP figures: it is not compared with
    a GAAP figure (and nothing is guessed from how close the numbers are)."""
    rows = _year_rows(src, metric, year)
    return (
        bs.is_sensitive(metric)
        and bool(rows)
        and not any(r.get("basis") == bs.GAAP for r in rows)
        and any(r.get("basis") == bs.UNKNOWN for r in rows)
    )


def broker_targets(src: Sources) -> dict[str, Any]:
    """The uploaded brokers' own targets (a data provider's consensus target is not a broker: see
    :func:`street_target`)."""
    from erw.engine.consensus import targets

    views = [
        v for v in src.data.broker_views or [] if isinstance(v, dict) and v.get("source_kind") != "aggregator"
    ]
    tv = targets(views, src.as_of)
    out = tv.summary()
    out["latest"] = tv.latest
    return out


@dataclass
class StreetTarget:
    """A data provider's consensus price target (terminal or Capital IQ export), as the export gives it."""

    source: str  # "Bloomberg consensus"
    value: float
    stat: str  # "mean" or "median"
    low: float | None
    high: float | None
    n: int | None
    ratings: dict[str, int]
    date: str
    doc_id: str

    @property
    def text(self) -> str:
        rng = f", range {money(self.low)} to {money(self.high)}" if self.low and self.high else ""
        n = f", {self.n} analysts" if self.n else ""
        return f"{self.source} target {money(self.value)} ({self.stat}{rng}{n}; as of {self.date})"

    @property
    def ratings_text(self) -> str:
        return ", ".join(f"{n} {k}" for k, n in self.ratings.items())


def street_target(src: Sources) -> StreetTarget | None:
    """The latest consensus target from a data provider's export (None when none is loaded)."""
    views = [
        v
        for v in src.data.broker_views or []
        if isinstance(v, dict) and v.get("source_kind") == "aggregator" and _num(v.get("price_target"))
    ]
    if not views:
        return None
    v = max(views, key=lambda x: str(x.get("report_date") or ""))
    n = _num(v.get("n_analysts") or v.get("n"))
    ratings = {str(k): int(x) for k, x in (v.get("ratings") or {}).items() if isinstance(x, int | float)}
    return StreetTarget(
        str(v.get("broker") or "consensus"),
        float(v["price_target"]),
        str(v.get("target_stat") or ("median" if v.get("median") == v.get("price_target") else "mean")),
        _num(v.get("low") or v.get("price_target_low")),
        _num(v.get("high") or v.get("price_target_high")),
        int(n) if n else None,
        ratings,
        str(v.get("report_date") or ""),
        str(v.get("doc_id") or ""),
    )


# ------------------------------------------------------------------ where we differ
@dataclass
class Difference:
    metric: str  # revenue | operating margin | EPS | price target
    year: str
    ours: float
    street: float
    gap: float  # ours / street - 1 (margins: ours - street, in fraction points)
    unit: str  # usd_m | pct | usd
    who: str  # whose figure
    driver: str  # the model input behind our number, in words
    docs: list[str] = field(default_factory=list)
    stages: tuple[int, ...] = (4,)

    @property
    def size(self) -> float:
        """Comparable size: a margin gap of 1 pt counts like a 2% revenue gap."""
        return abs(self.gap) * (2.0 if self.unit == "pct" else 1.0)

    def ours_text(self) -> str:
        return _fmt(self.ours, self.unit)

    def street_text(self) -> str:
        return _fmt(self.street, self.unit)

    def gap_text(self) -> str:
        if self.unit == "pct":
            return pts(self.gap)
        return pct(self.gap, 1, sign=True)


def _fmt(v: float, unit: str) -> str:
    if unit == "usd_m":
        return musd(v)
    if unit == "pct":
        return pct(v)
    return f"${v:,.2f}"


def revenue_driver(src: Sources, f: Fin, i: int) -> str:
    """What drives our revenue in forecast year ``i``: the segment that adds most to growth (linked model
    with a segment build), else our growth against last year's."""
    st = src.data.statement("base")
    seg = (st.get("segments") or {}).get("lines") or [] if isinstance(st, dict) else []
    periods = list(st.get("periods") or []) if isinstance(st, dict) else []
    est = [k for k, p in enumerate(periods) if not str(p).endswith("A")]
    total = f.f("revenue", i)
    if seg and len(est) > i and total:
        k = est[i]
        best: tuple[float, str, float, float] | None = None
        for line in seg:
            vals = line.get("values") or []
            if not isinstance(line, dict) or k >= len(vals) or k < 1:
                continue
            cur, prev = _num(vals[k]), _num(vals[k - 1])
            if cur is None or not prev:
                continue
            add = cur - prev
            if best is None or add > best[0]:
                best = (
                    add,
                    str(line.get("label") or line.get("line_id") or "a segment"),
                    cur / prev - 1,
                    cur / total,
                )
        if best and best[0] > 0:
            return (
                f"{best[1]} ({pct(best[3], 0)} of revenue) growing {pct(best[2])}, the largest contributor "
                "in "
                f"the approved segment build"
            )
    g, last = f.f("growth", i), f.h("growth")
    if g is not None and last is not None:
        return f"revenue growth of {pct(g)} in {f.fc_years[i]} against {pct(last)} in {f.last}"
    return "the approved revenue forecast"


def margin_driver(f: Fin, i: int) -> str:
    gm0, gm1 = f.h("gross_margin"), f.f("gross_margin", i)
    om0, om1 = f.h("op_margin"), f.f("op_margin", i)
    if None in (om0, om1):
        return "the approved cost assumptions"
    assert om0 is not None and om1 is not None
    if gm0 is not None and gm1 is not None and not f.financial:
        dg = gm1 - gm0
        dopex = (om1 - gm1) - (om0 - gm0)  # minus operating costs as a share of revenue
        if abs(dg) >= abs(dopex):
            return f"the gross margin moving from {pct(gm0)} in {f.last} to {pct(gm1)}"
        return (
            f"operating costs moving from {pct(gm0 - om0)} of revenue in {f.last} to {pct(gm1 - om1)} "
            f"(operating margin {pct(om0)} to {pct(om1)})"
        )
    return f"the operating margin moving from {pct(om0)} in {f.last} to {pct(om1)}"


def differences(src: Sources, f: Fin) -> list[Difference]:
    """Our base case against the Street for the first two forecast years, and our target against the
    brokers'. Only figures on the same basis are compared."""
    out: list[Difference] = []
    for i in range(min(2, len(f.fc_years))):
        y = f.fc_years[i]
        rev = f.f("revenue", i)
        s = street(src, "revenue", y)
        if rev and s and s.median:
            out.append(
                Difference(
                    "revenue",
                    y,
                    rev,
                    s.median,
                    rev / s.median - 1,
                    "usd_m",
                    s.who,
                    revenue_driver(src, f, i),
                    s.docs(),
                )
            )
        if f.non_gaap:
            for metric in ("operating_margin", "eps"):
                cmp = earnings_compare(src, f, metric, i)
                if cmp.diff is not None:
                    out.append(cmp.diff)
                elif cmp.note:
                    src.notes.append(cmp.note)
            continue
        om = f.f("op_margin", i)
        s = street(src, "operating_margin", y, gaap_only=True)
        if om is not None and s is None and basis_unstated(src, "operating_margin", y):
            src.notes.append(
                f"{y} operating margin: the brokers' figures do not say whether they are GAAP or non-GAAP, "
                "and "
                "other sources for the company quote non-GAAP figures; not compared with our GAAP margin."
            )
        if om is not None and s:
            out.append(
                Difference(
                    "operating margin",
                    y,
                    om,
                    s.median,
                    om - s.median,
                    "pct",
                    s.who,
                    margin_driver(f, i),
                    s.docs(),
                )
            )
        eps = f.f("eps_diluted", i)
        s = street(src, "eps", y, gaap_only=True)
        if eps and s is None and basis_unstated(src, "eps", y):
            src.notes.append(
                f"{y} EPS: the brokers' figures do not say whether they are GAAP or non-GAAP, and other "
                "sources "
                "for the company quote non-GAAP EPS; not compared with our GAAP EPS."
            )
        if eps and s and s.median:
            drv = "the revenue and margin assumptions above"
            sh = f.f("diluted_shares", i)
            sh0 = f.h("eps_diluted") and _div(f.h("net_income"), f.h("eps_diluted"))
            if sh and sh0:
                drv += f", with diluted shares of {sh:,.0f}m against {sh0:,.0f}m in {f.last}"
            out.append(Difference("EPS", y, eps, s.median, eps / s.median - 1, "usd", s.who, drv, s.docs()))
    tgt = src.data.target
    bt = broker_targets(src)
    st = street_target(src)
    if tgt and not bt.get("median") and st:
        out.append(
            Difference(
                "price target",
                "12-month",
                float(tgt),
                st.value,
                float(tgt) / st.value - 1,
                "usd",
                f"the {st.source} {st.stat} target" + (f" ({st.n} analysts)" if st.n else ""),
                sc.price_target_label(src.data.valuation) or "the approved valuation",
                [st.doc_id] if st.doc_id else [],
                (5,),
            )
        )
    if tgt and bt.get("median"):
        label = sc.price_target_label(src.data.valuation) or "the approved valuation"
        docs = [
            f"{v['doc_id']} p.{v['page']}" if v.get("page") else str(v.get("doc_id"))
            for v in bt.get("latest") or []
            if v.get("doc_id")
        ]
        out.append(
            Difference(
                "price target",
                "12-month",
                float(tgt),
                float(bt["median"]),
                float(tgt) / float(bt["median"]) - 1,
                "usd",
                f"the median of {bt['n']} broker target{'s' if bt['n'] != 1 else ''}",
                label,
                docs,
                (5,),
            )
        )
    return sorted(out, key=lambda x: -x.size)


# ------------------------------------------------------------------ earnings on one basis
EARNINGS = {
    # metric -> (our GAAP line, our non-GAAP line, words, unit)
    "eps": ("eps_diluted", "eps_ng", "EPS", "usd"),
    "operating_margin": ("op_margin", "op_margin_ng", "operating margin", "pct"),
}


@dataclass
class EarningsCompare:
    metric: str  # "eps" | "operating_margin"
    year: str
    basis: str  # the basis compared on ("" when nothing was compared)
    diff: Difference | None = None
    note: str = ""  # why nothing was compared (bases not stated / not matching), for the analyst


def eps_driver(f: Fin, i: int) -> str:
    """What drives our EPS against the Street's (the same words on either basis: the non-GAAP add-backs
    explain GAAP against non-GAAP, not our figure against the Street's)."""
    drv = "the revenue and margin assumptions above"
    sh = f.f("diluted_shares", i)
    sh0 = f.h("eps_diluted") and _div(f.h("net_income"), f.h("eps_diluted"))
    if sh and sh0:
        drv += f", with diluted shares of {sh:,.0f}m against {sh0:,.0f}m in {f.last}"
    return drv


def ng_margin_driver(f: Fin, i: int) -> str:
    m0, m1 = f.h("op_margin_ng"), f.f("op_margin_ng", i)
    if m0 is not None and m1 is not None:
        return f"the non-GAAP operating margin moving from {pct(m0)} in {f.last} to {pct(m1)}"
    return "the approved cost assumptions and the company's non-GAAP adjustments"


def adjustment_names(f: Fin, i: int, top: int = 3) -> list[str]:
    """The largest non-GAAP adjustments in forecast year ``i`` of the base case, in words, largest first
    (the lines the company itself excludes in its reconciliation)."""
    est = [k for k, p in enumerate(f.layer.get("periods") or []) if not str(p).endswith("A")]
    if i >= len(est):
        return []
    k = est[i]
    sized = []
    for line in f.layer.get("lines") or []:
        vals = line.get("values") or [] if isinstance(line, dict) else []
        v = _num(vals[k]) if k < len(vals) else None
        if v and abs(v) > 0 and line.get("include", True):
            sized.append((abs(v), str(line.get("label") or line.get("line") or "").lower()))
    sized.sort(key=lambda x: -x[0])
    return [t[1].replace("amortization", "amortisation") for t in sized[:top] if t[1]]


def earnings_compare(src: Sources, f: Fin, metric: str, i: int) -> EarningsCompare:
    """Our ``metric`` (EPS or operating margin) in forecast year ``i`` against the Street's, like with
    like: non-GAAP to non-GAAP when the draft compares on non-GAAP (:attr:`Fin.basis`) and both sides
    have the figure, else GAAP to GAAP. A Street figure whose basis is not stated is never compared, and
    the note says so."""
    y = f.fc_years[i]
    gaap_line, ng_line, words, unit = EARNINGS[metric]
    order = [bs.NON_GAAP, bs.GAAP] if f.non_gaap else [bs.GAAP]
    for basis in order:
        ours = f.f(ng_line if basis == bs.NON_GAAP else gaap_line, i)
        s = street(src, metric, y, basis=basis)
        if ours is None or s is None or (unit == "usd" and not s.median):
            continue
        name = f"{bs.label(basis)} {words}"
        if unit == "usd":
            gap, drv = ours / s.median - 1, eps_driver(f, i)
        else:
            gap = ours - s.median
            drv = ng_margin_driver(f, i) if basis == bs.NON_GAAP else margin_driver(f, i)
        return EarningsCompare(
            metric, y, basis, Difference(name, y, ours, s.median, gap, unit, s.who, drv, s.docs())
        )
    rows = _year_rows(src, metric, y)
    ours_any = f.f(ng_line, i) if f.non_gaap else f.f(gaap_line, i)
    if ours_any is None or not rows:
        return EarningsCompare(metric, y, "")
    have = {r.get("basis") for r in rows}
    ours_basis = "non-GAAP or GAAP" if f.non_gaap else "GAAP"
    if have == {bs.UNKNOWN}:
        why = "do not say whether they are GAAP or non-GAAP"
    else:
        why = f"are only on a {join_names(sorted(bs.label(b) for b in have if b))} basis"
        if bs.UNKNOWN in have:
            why += " or do not state one"
    return EarningsCompare(
        metric,
        y,
        "",
        note=f"{y} {words}: the Street's figures {why}; not compared with our {ours_basis} {words}.",
    )


# ------------------------------------------------------------------ broker debates
BULL = re.compile(
    r"\b(?:upside|accelerat\w*|beat\w*|strong\w*|tailwind\w*|better|outperform\w*|re-?rat\w*|undervalu\w*|"
    r"opportunit\w*|expand\w*|inflect\w*|improv\w*|attractive|ahead|raise[sd]?|durable|leader\w*)\b",
    re.I,
)
BEAR = re.compile(
    r"\b(?:downside|decelerat\w*|miss\w*|weak\w*|headwind\w*|pressure\w*|slow\w*|concern\w*|risk\w*|"
    r"compet\w*|disrupt\w*|overvalu\w*|cut|lower\w*|declin\w*|erosion|erod\w*|cautious|uncertain\w*|threat\w*)\b",
    re.I,
)
RATING_SIDE = {"buy": "bull", "sell": "bear", "hold": ""}


@dataclass
class Quote:
    text: str
    broker: str
    date: str
    doc_id: str
    page: int | None
    rating: str = ""

    @property
    def cite(self) -> str:
        p = f", p.{self.page}" if self.page else ""
        return f"{self.broker}, {self.date}{p}"

    @property
    def doc_ref(self) -> str:
        return f"{self.doc_id} p.{self.page}" if self.page else self.doc_id


@dataclass
class Debate:
    topic: str
    bull: list[Quote]
    bear: list[Quote]
    ours: str = ""  # where the analyst's model stands, in words
    kind: str = "quotes"  # "quotes" (broker sentences) or "spread" (the range of consensus estimates)


def broker_sentences(src: Sources) -> list[Quote]:
    """Sentences from the company's own broker reports that are about this company, are not boilerplate
    and are not about another company. Earnings-call questions are not broker views."""
    own = tx.names_of(src.company, src.ticker)
    others = tx.other_names(list((src.data.business or {}).get("peers") or []), own)
    ratings = {
        str(v.get("doc_id")): str(v.get("rating_norm") or v.get("rating") or "").lower()
        for v in src.data.broker_views
    }
    out: list[Quote] = []
    for rec in src.docs:
        if rec.get("doc_type") != "broker_report":
            continue
        sector = str(rec.get("scope") or "") == "sector"
        pages = rec.get("text") or []
        for no, page in enumerate(pages, start=1):
            if not isinstance(page, str) or tx.disclosure_page(page):
                continue
            for s in tx.sentences(page):
                if len(s) < 50 or len(s) > 420 or tx.boilerplate(s):
                    continue
                if sector and not tx.mentions(s, own):
                    continue
                if not tx.about_company(s, own, others):
                    continue
                if sum(ch.isdigit() for ch in s) > len(s) * 0.25:  # a table row read as text
                    continue
                # the one screen every reader of documents goes through: page furniture, table rows,
                # questions and disclosure wording are never quoted, and a quote carries no header,
                # footer, bullet or sidebar heading the PDF reader ran into it
                if not doc_screen.prose(s, "broker_report"):
                    continue
                s = doc_screen.clean_quote(s)
                if len(s) < 50:
                    continue
                out.append(
                    Quote(
                        short_quote(s, 40),
                        str(rec.get("broker") or rec.get("filename") or "broker"),
                        str(rec.get("report_date") or ""),
                        str(rec.get("doc_id") or ""),
                        no,
                        ratings.get(str(rec.get("doc_id")), ""),
                    )
                )
    return out


def _topic_words(name: str) -> set[str]:
    return {w for w in tx.words_of(name) if len(w) >= 4} | {
        a.lower() for a in re.findall(r"\b[A-Z]{2,6}\b", name) if a not in ("KPI", "USD")
    }


def debate_topics(src: Sources) -> list[tuple[str, set[str]]]:
    """Candidate debate topics: the brief's own key questions, then the approved Stage 2 KPIs and
    drivers (what the company is judged on), each with the words that find it in a broker's text."""
    biz = src.data.business or {}
    brief = src.brief
    out: list[tuple[str, set[str]]] = []
    for q in brief.get("key_questions") or []:
        text = str((q or {}).get("question") or "").strip()
        # a question the analyst wrote; not one quoting a document's raw text
        if text and len(text) <= 120 and not re.search(r"[\"“”]", text):
            out.append((text.rstrip("?"), _topic_words(text)))
    for k in biz.get("kpis") or []:
        if isinstance(k, dict) and k.get("name"):
            out.append((str(k["name"]), _topic_words(str(k["name"]))))
    for drv in biz.get("driver_tree") or []:
        if isinstance(drv, dict) and drv.get("name"):
            out.append(
                (str(drv["name"]), _topic_words(str(drv["name"]) + " " + str(drv.get("definition") or "")))
            )
    for fct in biz.get("external_factors") or []:
        if isinstance(fct, dict) and fct.get("factor"):
            out.append((str(fct["factor"]), _topic_words(str(fct["factor"]))))
    return [(t, w) for t, w in out if w]


def _overlap(words: set[str], text: str) -> int:
    low, have = text.lower(), tx.words_of(text)
    return sum(1 for w in words if w in have or re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", low))


def _side(q: Quote) -> str:
    bull, bear = len(BULL.findall(q.text)), len(BEAR.findall(q.text))
    if bull > bear:
        return "bull"
    if bear > bull:
        return "bear"
    return RATING_SIDE.get(q.rating, "")


def debates(src: Sources, limit: int = 4) -> list[Debate]:
    """The topics the brokers argue about: a topic is a debate when broker sentences about it exist, and
    each sentence is put on the bull or bear side by its own words (else by the broker's rating)."""
    quotes = broker_sentences(src)
    if not quotes:
        return street_debates(src, min(limit, 3))
    found: list[Debate] = []
    used: set[str] = set()
    for topic, words in debate_topics(src):
        need = min(2, len(words))
        hits = []
        for q in quotes:
            key = " ".join(q.text.split())[:100]
            if key not in used and _overlap(words, q.text) >= need:
                used.add(key)
                hits.append(q)
        if not hits:
            continue
        bull = [q for q in hits if _side(q) == "bull"][:2]
        bear = [q for q in hits if _side(q) == "bear"][:2]
        if not bull and not bear:
            continue
        for q in hits:
            if q not in bull + bear:
                used.discard(" ".join(q.text.split())[:100])
        found.append(Debate(topic, bull, bear))
    # the topics with both sides argued first, then the most discussed
    found.sort(key=lambda d: (-(bool(d.bull) and bool(d.bear)), -(len(d.bull) + len(d.bear))))
    return found[:limit]


SPREAD_METRICS = ("revenue", "eps", "ebitda", "operating_income", "fcf")


def street_debates(src: Sources, limit: int = 3) -> list[Debate]:
    """Without broker notes, where a data provider's consensus (a terminal export) is widest apart: per
    metric, the forecast year whose high and low estimates differ most against the mean. Each side is the
    highest or lowest estimate as the export gives it; nothing is said about why (no broker text exists)."""
    by_metric: dict[str, tuple[float, Debate]] = {}
    rows = [
        r
        for r in street_rows(src)
        if r.get("source_kind") == "aggregator"
        and r.get("metric") in SPREAD_METRICS
        and re.fullmatch(r"FY\d{4}", str(r.get("period") or ""))
    ]
    near = sorted({str(r["period"]) for r in rows})[:2]  # the export's FY1 and FY2: what the debate is about
    for r in rows:
        period = str(r.get("period") or "")
        if period not in near:
            continue
        mid, lo, hi = _num(r.get("value")), _num(r.get("low")), _num(r.get("high"))
        if mid is None or lo is None or hi is None or mid == 0 or hi <= lo:
            continue
        spread = (hi - lo) / abs(mid)
        unit = str(r.get("unit") or "")
        words = {
            "revenue": "revenue",
            "eps": "EPS",
            "ebitda": "EBITDA",
            "operating_income": "EBIT",
            "fcf": "FCF",
        }
        name = words[str(r["metric"])]
        if bs.is_sensitive(str(r["metric"])):
            name = (
                f"{bs.label(str(r.get('basis') or ''))} {name}"
                if r.get("basis")
                else f"{name} (basis not stated)"
            )
        n = r.get("n_analysts")
        who = str(r.get("broker") or "consensus")
        stat = str(r.get("stat") or "mean")
        q_hi = Quote(
            f"the highest estimate is {_fmt(hi, unit)}, {(hi / mid - 1):+.0%} against the {stat} of "
            f"{_fmt(mid, unit)}" + (f" ({int(n)} estimates)" if n else ""),
            who,
            str(r.get("report_date") or ""),
            str(r.get("doc_id") or ""),
            None,
        )
        q_lo = Quote(
            f"the lowest is {_fmt(lo, unit)}, {(lo / mid - 1):+.0%} against the {stat}",
            who,
            str(r.get("report_date") or ""),
            str(r.get("doc_id") or ""),
            None,
        )
        deb = Debate(
            f"{period} {name}: the Street's estimates span {spread:.0%} of the {stat}",
            [q_hi],
            [q_lo],
            kind="spread",
        )
        key = str(r["metric"])
        if key not in by_metric or spread > by_metric[key][0]:
            by_metric[key] = (spread, deb)
    ranked = sorted(by_metric.values(), key=lambda x: -x[0])
    return [d for _s, d in ranked[:limit]]
