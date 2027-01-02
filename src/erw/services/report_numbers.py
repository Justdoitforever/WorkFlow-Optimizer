"""Numbers in report text, matched to the approved stages (the engine behind erw.services.report_checks).

Three steps, all pure functions on payload dicts:

1. :func:`references` gathers every figure the approved stages hold: Stage 3 history, each case of the
   Stage 4 statements (standard lines, the company's own lines and segments under their own labels),
   the Stage 5 valuation (price, target, value per case and method, WACC build, scenarios, bridge) and the
   Stage 6 view fields. Growth, margins, share of revenue and CAGR are derived from those series.
2. :func:`scan` finds the numbers in a text with a unit ($ with or without bn / m, %, bps, x, shares) and
   reads their context from the sentence or table around them: metric, fiscal period, case.
3. Each number is compared with its reference, with a tolerance of half the last digit written
   ("$23.4bn" matches 23,449 but not 23,460).

Nothing here is written for one company or sector: the metric vocabulary is the standard statement lines
plus whatever labels the run's own stages carry. A number is only called a mismatch when its metric and
period are explicit in the text; anything else that cannot be matched is "unverified", never an error.
Sentences about consensus, guidance, peers, quarters, trailing periods or conditions ("if revenue falls
below ...") are not compared with the annual model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from erw.domain.models import StageId
from erw.engine.history import history_table
from erw.services import scorecard as sc

MONEY, PCT, PER_SHARE, MULTIPLE, SHARES, PLAIN = "money", "pct", "per_share", "multiple", "shares", "plain"
MATCH, MISMATCH, ROUNDING, UNVERIFIED = "match", "mismatch", "rounding", "unverified"
CASES = ("base", "upside", "downside")
CASE_LABEL = {"base": "base case", "upside": "bull case", "downside": "bear case", "weighted": "weighted"}


# ------------------------------------------------------------------------------------ vocabulary
@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    kind: str
    aliases: tuple[str, ...] = ()  # regex fragments, matched case-insensitively on word boundaries
    strict: bool = True  # a mismatch with explicit context is an error (else "unverified")
    near_value: bool = False  # a mismatch is a warning: the figure matches no approved value


def _m(key: str, label: str, kind: str, *aliases: str, strict: bool = True, near: bool = False) -> Metric:
    return Metric(key, label, kind, aliases, strict, near)


_NOT_CASE = r"(?!\s+(?:case|scenario|risks?|to (?:consensus|estimates|numbers)))"
_NG = r"(?:non-?GAAP|adjusted|adj\.)"
VOCAB: tuple[Metric, ...] = (
    _m(
        "revenue",
        "Revenue",
        MONEY,
        r"(?:total |net )?revenues?",
        r"net sales",
        r"top line",
        r"sales(?!\s+(?:and|&|force|team|cycle|reps?|channel|growth rate of the|per)\b)",
    ),
    _m("cogs", "Cost of revenue", MONEY, r"cost of (?:revenue|sales|goods sold)", r"COGS"),
    _m("gross_profit", "Gross profit", MONEY, r"gross profit"),
    _m("rd", "R&D", MONEY, r"R&D(?: expense)?", r"research (?:and|&) development(?: expense)?"),
    _m("sga", "SG&A", MONEY, r"SG&A(?: expense)?", r"selling, general (?:and|&) administrative"),
    _m("total_opex", "Operating expenses", MONEY, r"(?:total )?operating expenses", r"opex"),
    _m(
        "operating_income",
        "Operating income",
        MONEY,
        r"operating (?:income|profit)(?! margin)",
        r"EBIT(?![A-Za-z]| margin)",
    ),
    _m("ebitda", "EBITDA", MONEY, r"EBITDA(?! margin)"),
    _m("pretax_income", "Pre-tax income", MONEY, r"pre-?tax (?:income|profit)", r"income before tax(?:es)?"),
    _m("net_income", "Net income", MONEY, r"net (?:income|profit|earnings)(?! margin)"),
    _m("eps_diluted", "Diluted EPS", PER_SHARE, r"(?:diluted )?EPS", r"(?:diluted )?earnings per share"),
    _m("dps", "Dividend per share", PER_SHARE, r"DPS", r"dividends? per share"),
    _m(
        "diluted_shares",
        "Diluted shares",
        SHARES,
        r"diluted share(?:s| count)",
        r"share count",
        r"shares outstanding",
    ),
    _m("cfo", "Cash from operations", MONEY, r"operating cash flow", r"cash (?:flow )?from operations"),
    _m("capex", "Capex", MONEY, r"capex", r"capital expenditures?", r"capital spending"),
    _m(
        "fcf",
        "Free cash flow",
        MONEY,
        r"free cash flow(?! margin)(?! (?:less|minus|net of|after|to the firm) ?)",
        r"FCF(?! margin)(?! (?:less|minus|net of|after) )",
    ),
    _m(
        "unlevered_fcf",
        "Unlevered FCF",
        MONEY,
        r"unlevered (?:free cash flow|FCF)(?! margin)",
        r"free cash flow to the firm",
        r"UFCF|FCFF",
    ),
    _m("da", "D&A", MONEY, r"D&A", r"depreciation (?:and|&) amorti[sz]ation"),
    _m("sbc", "Stock-based compensation", MONEY, r"(?:stock|share)-based compensation", r"SBC"),
    _m("dividends", "Dividends", MONEY, r"dividends paid"),
    _m("buybacks", "Buybacks", MONEY, r"buybacks?", r"share repurchases?"),
    _m(
        "cash",
        "Cash",
        MONEY,
        r"cash and (?:cash )?equivalents",
        r"cash (?:balance|position)",
    ),
    # cash plus marketable securities, as the drafted risk mitigants and the balance-sheet note say it
    _m(
        "cash_investments",
        "Cash and investments",
        MONEY,
        r"cash(?:,)? (?:and|&) (?:short-term |marketable )?(?:investments|securities)",
        r"cash and (?:cash )?equivalents and (?:short-term |marketable )?(?:investments|securities)",
    ),
    _m("debt", "Total debt", MONEY, r"(?:total|gross) debt"),
    _m("net_debt", "Net debt", MONEY, r"net (?:debt|cash)"),
    _m("equity", "Shareholders' equity", MONEY, r"shareholders' equity", r"book (?:value|equity)(?! per)"),
    _m("total_assets", "Total assets", MONEY, r"total assets"),
    _m(
        "unlevered_fcf",
        "Unlevered FCF",
        MONEY,
        r"unlevered (?:free cash flow|FCF)(?! margin)",
        r"free cash flow to the firm",
        r"FCFF",
    ),
    _m("gross_margin", "Gross margin", PCT, r"gross margins?"),
    _m("operating_margin", "Operating margin", PCT, r"operating (?:profit )?margins?", r"EBIT margins?"),
    _m("ebitda_margin", "EBITDA margin", PCT, r"EBITDA margins?"),
    _m("net_margin", "Net margin", PCT, r"net (?:income |profit )?margins?"),
    _m("fcf_margin", "FCF margin", PCT, r"(?:FCF|free cash flow) margins?"),
    _m("tax_rate", "Tax rate", PCT, r"(?:effective )?tax rate", strict=False),
    # ---- banks (the bank template, erw.engine.bank_model)
    _m("net_interest_income", "Net interest income", MONEY, r"net interest income", r"NII"),
    _m("fee_income", "Noninterest income", MONEY, r"non-?interest income", r"fee income"),
    _m("provision", "Provision for credit losses", MONEY, r"provisions? for credit losses"),
    _m("nim", "Net interest margin", PCT, r"net interest margins?", r"NIM"),
    _m("loan_yield", "Yield on loans", PCT, r"yields? on loans", r"loan yields?"),
    _m(
        "other_yield",
        "Yield on other earning assets",
        PCT,
        r"yields? on cash, securities and other earning assets",
    ),
    _m("asset_yield", "Yield on earning assets", PCT, r"yields? on earning assets", r"earning-asset yields?"),
    _m(
        "deposit_cost",
        "Cost of interest-bearing deposits",
        PCT,
        r"cost of (?:interest-bearing )?deposits",
        r"deposit costs?",
    ),
    _m("funding_cost", "Cost of borrowings", PCT, r"cost of borrowings(?: and other funding)?"),
    _m("cost_of_funds", "Cost of funds", PCT, r"cost of funds"),
    _m("efficiency_ratio", "Efficiency ratio", PCT, r"efficiency ratio"),
    _m("credit_cost", "Cost of credit", PCT, r"cost of credit", strict=False),
    _m("cet1_ratio", "CET1 ratio", PCT, r"CET1(?: ratio)?", r"common equity tier 1(?: ratio)?"),
    _m("rotce", "ROTCE", PCT, r"ROTCE", r"return on tangible common equity"),
    _m("tbvps", "Tangible book value per share", PER_SHARE, r"tangible book value per share", r"TBVPS"),
    # ---- software / SaaS (the SaaS template, erw.engine.saas_model)
    _m("arr", "ARR", MONEY, r"(?:ending |total )?ARR(?! growth)", r"annual(?:ized)? recurring revenue"),
    _m("arr_growth", "ARR growth", PCT, r"ARR growth"),
    _m("net_new_arr", "Net new ARR", MONEY, r"net new ARR"),
    _m(
        "nrr",
        "Net revenue retention",
        PCT,
        r"NRR",
        r"(?:dollar-based )?net (?:revenue |dollar )?retention(?: rate)?",
    ),
    _m("grr", "Gross revenue retention", PCT, r"GRR", r"gross (?:revenue |dollar )?retention(?: rate)?"),
    _m("billings", "Billings", MONEY, r"(?:calculated )?billings(?! growth)"),
    _m("billings_growth", "Billings growth", PCT, r"billings growth"),
    _m("crpo", "Current RPO", MONEY, r"cRPO", r"current (?:RPO|remaining performance obligations?)"),
    _m("rpo", "RPO", MONEY, r"RPO", r"remaining performance obligations?"),
    _m("deferred_revenue", "Deferred revenue", MONEY, r"(?:current )?deferred revenue"),
    _m(
        "fcf_less_sbc",
        "FCF less SBC",
        MONEY,
        r"FCF (?:less|minus|net of|after) SBC",
        r"free cash flow (?:less|minus|net of|after) (?:stock|share)(?:-based)? compensation",
        r"free cash flow (?:less|minus|net of|after) SBC",
    ),
    _m("rule_of_40", "Rule of 40", PCT, r"Rule of 40(?: score)?"),
    _m("sales_marketing", "Sales and marketing", MONEY, r"sales (?:and|&) marketing(?: expense)?", r"S&M"),
    _m("general_admin", "G&A", MONEY, r"general (?:and|&) administrative(?: expense)?", r"G&A"),
    _m("subscription_revenue", "Subscription revenue", MONEY, r"subscription revenues?"),
    # ---- retail (Stage 3's store figures and the retail template, erw.engine.retail_model)
    _m(
        "comp",
        "Comparable sales growth",
        PCT,
        r"(?:comparable|same)[- ](?:store )?sales(?: growth)?",
        strict=False,
    ),
    _m(  # not the reported growth: a 53rd week is taken out
        "growth52",
        "Net sales growth, 52 weeks on 52",
        PCT,
        r"net sales growth, 52 weeks on 52",
        r"on 52 weeks against 52, net sales(?: grow)?",
        strict=False,
    ),
    _m("traffic", "Traffic growth", PCT, r"(?:customer )?traffic", strict=False),
    _m("ticket", "Average ticket growth", PCT, r"average ticket", strict=False),
    # ---- valuation (no fiscal period)
    _m(
        "price_target",
        "Price target",
        PER_SHARE,
        r"price targets?",
        r"target price",
        r"PT",
        r"12-month target",
        r"price objective",
    ),
    _m(
        "share_price",
        "Share price",
        PER_SHARE,
        r"(?:share|stock|current|closing) price",
        r"last close",
        r"trad(?:es|ing) at",
        strict=False,
        near=True,
    ),
    _m(
        "value_per_share",
        "Value per share",
        PER_SHARE,
        r"value per share",
        r"(?:fair|intrinsic) value",
        r"DCF value",
        r"probability-weighted value",
        r"weighted value",
        r"expected value",
        r"worth",
        r"valued at",
        strict=False,
        near=True,
    ),
    _m(
        "upside",
        "Upside",
        PCT,
        r"upside" + _NOT_CASE,
        r"downside" + _NOT_CASE,
        r"(?:expected|implied) return",
    ),
    _m("wacc", "WACC", PCT, r"WACC", r"discount rate", r"weighted average cost of capital"),
    _m(
        "terminal_growth",
        "Terminal growth",
        PCT,
        r"terminal growth(?: rate)?",
        r"perpetuity growth(?: rate)?",
    ),
    _m("cost_of_equity", "Cost of equity", PCT, r"cost of equity"),
    _m("risk_free", "Risk-free rate", PCT, r"risk[- ]free rate"),
    _m("erp", "Equity risk premium", PCT, r"equity risk premium", r"ERP"),
    _m("beta", "Beta", PLAIN, r"beta"),
    _m("tv_share", "Terminal value share", PCT, r"terminal value", strict=False),
    _m("probability", "Probability", PCT, r"probabilit(?:y|ies)", r"weight(?:s|ing)?", r"likelihood"),
    _m("market_cap", "Market capitalisation", MONEY, r"market cap(?:itali[sz]ation)?", strict=False),
    _m("enterprise_value", "Enterprise value", MONEY, r"enterprise value", r"EV(?![/A-Za-z])", strict=False),
    _m("pe", "P/E", MULTIPLE, r"P/E", r"price[- /]to[- /]earnings", r"earnings multiple", strict=False),
    _m("ev_ebitda", "EV/EBITDA", MULTIPLE, r"EV/EBITDA", strict=False),
    _m("ev_sales", "EV/Sales", MULTIPLE, r"EV/(?:sales|revenue)", strict=False),
    _m("p_b", "P/B", MULTIPLE, r"P/B", r"price[- /]to[- /]book", strict=False),
    _m("ev_fcf", "EV/FCF", MULTIPLE, r"EV/FCF", strict=False),
    _m("p_ffo", "P/FFO", MULTIPLE, r"P/FFO", strict=False),
    _m("multiple", "Multiple", MULTIPLE, r"(?:exit |target |forward )?multiple", strict=False),
    # non-GAAP (adjusted) lines: the Stage 4 non-GAAP layer and the company's own reconciliation
    _m(
        "eps_non_gaap",
        "Non-GAAP EPS",
        PER_SHARE,
        rf"{_NG} (?:diluted )?(?:EPS|earnings per share)",
        rf"(?:diluted )?EPS \({_NG}\)",
    ),
    _m(
        "operating_income_non_gaap",
        "Non-GAAP operating income",
        MONEY,
        rf"{_NG} (?:operating (?:income|profit)|EBIT)(?! margin)",
    ),
    _m(
        "operating_margin_non_gaap",
        "Non-GAAP operating margin",
        PCT,
        rf"{_NG} (?:operating (?:profit )?|EBIT )margins?",
    ),
    _m(
        "net_income_non_gaap",
        "Non-GAAP net income",
        MONEY,
        rf"{_NG} net (?:income|profit|earnings)(?! margin)",
    ),
)
# a GAAP line read in non-GAAP wording ("on a non-GAAP basis, EPS of $24.40") -> the non-GAAP line
NON_GAAP_OF = {
    "eps_diluted": "eps_non_gaap",
    "operating_income": "operating_income_non_gaap",
    "operating_margin": "operating_margin_non_gaap",
    "net_income": "net_income_non_gaap",
}
BASIS_SENSITIVE = {
    *NON_GAAP_OF,
    "ebitda",
    "ebitda_margin",
    "gross_margin",
    "gross_profit",
    "net_margin",
    "tax_rate",
}
_NON_GAAP_WORDS = re.compile(
    r"non-?GAAP|\badjusted\b|\badj\.|pro[- ]forma|excluding (?:stock|share)-based", re.I
)
_GAAP_WORD = re.compile(r"(?<!non-)(?<!non )\bGAAP\b", re.I)
# statement keys that mean the same line in the Stage 3 table and the two Stage 4 shapes
SAME = {
    "cash_from_operations": "cfo",
    "ebit": "operating_income",
    "operating_expenses": "total_opex",
    "eps": "eps_diluted",
}
MARGINS = {
    "gross_margin": "gross_profit",
    "operating_margin": "operating_income",
    "ebitda_margin": "ebitda",
    "net_margin": "net_income",
    "fcf_margin": "fcf",
}
GENERIC_LABELS = {"other", "others", "total", "all other", "corporate", "eliminations", "revenue", "n/a"}


# ------------------------------------------------------------------------------------ references
@dataclass(frozen=True)
class Ref:
    value: float
    case: str  # "" history or no case; base / upside / downside / weighted
    source: str


@dataclass
class Refs:
    metrics: dict[str, Metric] = field(default_factory=dict)
    series: dict[str, dict[str, dict[int, float]]] = field(default_factory=dict)  # metric -> case -> year
    flat: dict[str, list[Ref]] = field(default_factory=dict)  # metric -> values with no fiscal period
    sources: dict[str, str] = field(default_factory=dict)  # case -> where its series came from
    aliases: list[tuple[re.Pattern[str], list[str]]] = field(default_factory=list)
    external: re.Pattern[str] | None = None  # other companies named in Stage 2
    hist_years: set[int] = field(default_factory=set)
    fc_years: set[int] = field(default_factory=set)

    def put(self, metric: str, case: str, year: int, value: Any) -> None:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            self.series.setdefault(metric, {}).setdefault(case, {})[year] = float(value)

    def add(self, metric: str, value: Any, source: str, case: str = "") -> None:
        v = sc._num(value)  # noqa: SLF001 - the shared "number or {value: number}" reader
        if v is not None:
            self.flat.setdefault(metric, []).append(Ref(v, case, source))

    def has_series(self, metric: str) -> bool:
        return bool(self.series.get(metric))

    def modelled(self, metric: str) -> bool:
        """The approved forecast holds the measure in at least one estimate year."""
        return any(y in self.fc_years for c, by in self.series.get(metric, {}).items() if c for y in by)

    def reported(self, metric: str) -> bool:
        """The approved history holds the measure."""
        return bool(self.series.get(metric, {}).get(""))

    def values(self, metric: str, year: int | None, case: str = "", how: str = "value") -> list[Ref]:
        """Reference values for a metric: ``how`` = value | growth | share (of revenue) | change."""
        out: list[Ref] = []
        for c, by_year in self.series.get(metric, {}).items():
            if case and c and c != case:
                continue
            if year is None:
                years = sorted(by_year)
            else:
                years = [year] if year in by_year else []
            for y in years:
                v: float | None = by_year[y]
                if how in ("growth", "change"):
                    prev = by_year.get(y - 1)
                    if prev is None:  # the first forecast year grows from the last reported year
                        prev = self.series[metric].get("", {}).get(y - 1)
                    if prev is None or (how == "growth" and prev == 0):
                        continue
                    v = by_year[y] / prev - 1 if how == "growth" else by_year[y] - prev
                elif how == "share":
                    rev = self.series.get("revenue", {}).get(c, {}).get(y)
                    v = by_year[y] / rev if rev else None
                if v is not None:
                    out.append(Ref(v, c, f"{self.sources.get(c, 'approved stages')} FY{y}"))
        if how == "value" and (year is None or not self.has_series(metric)):
            out += [r for r in self.flat.get(metric, []) if not case or not r.case or r.case == case]
        return out

    def cagr(self, metric: str, a: int, b: int, case: str = "") -> list[Ref]:
        out = []
        for c in {*self.series.get(metric, {})}:
            if case and c and c != case:
                continue
            hist = self.series[metric].get("", {})
            by_year = {**hist, **self.series[metric][c]}
            if a in by_year and b in by_year and by_year[a] > 0 and by_year[b] > 0 and b > a:
                out.append(Ref((by_year[b] / by_year[a]) ** (1 / (b - a)) - 1, c, f"FY{a} to FY{b}"))
        return out


def _year_of(label: Any) -> int | None:
    m = re.search(r"(?<!\d)(\d{4}|\d{2})(?!\d)", str(label))
    if not m:
        return None
    y = int(m.group(1))
    return y + 2000 if y < 100 else y


def _company_alias(label: str) -> str | None:
    """Regex for a company line's own label; None for labels too generic to recognise in prose."""
    text = " ".join(str(label).split())
    if len(text) < 3 or text.lower() in GENERIC_LABELS or not re.search(r"[A-Za-z]{3}", text):
        return None
    body = r"\s+".join(re.escape(w) for w in text.split())
    tail = r"(?:\s+(?:segment\s+)?(?:revenues?|sales)|\s+segment)"
    # a one-word label ("Services") is only a line name when "revenue" / "segment" follows it
    return body + (tail if " " not in text else tail + "?")


def references(inherited: dict[str, Any], view: dict[str, Any] | None = None) -> Refs:
    """Every figure the approved stages (and the report's own headline fields) hold."""
    refs = Refs(metrics={m.key: m for m in VOCAB})
    view = view or {}
    hist_payload = inherited.get(StageId.HISTORY.key) or {}
    forecast = inherited.get(StageId.FORECAST.key) or {}
    valuation = inherited.get(StageId.VALUATION.key) or {}
    company: dict[str, str] = {}  # line id -> label

    # ---- Stage 3: reported history
    refs.sources[""] = "Stage 3 history"
    hist = history_table([f for f in hist_payload.get("facts") or [] if isinstance(f, dict)])
    for table in (hist.flows, hist.stocks):
        for item, by_end in table.items():
            key = SAME.get(item, item)
            for end, value in by_end.items():
                y = _year_of(end[:4])
                if y is not None:
                    refs.put(key, "", y, value)
                    refs.hist_years.add(y)
    for line_id, ln in hist.lines.items():
        company[line_id] = str(ln.get("label") or "")
    from erw.engine.saas_model import cap_software_by_year  # late: the checker stays light to import

    cap_software = cap_software_by_year(forecast)  # the SaaS template's FCF deducts it: one definition
    for y in refs.hist_years:
        cfo, capex = (
            refs.series.get("cfo", {}).get("", {}).get(y),
            refs.series.get("capex", {}).get("", {}).get(y),
        )
        if cfo is not None and capex is not None and y not in refs.series.get("fcf", {}).get("", {}):
            refs.put("fcf", "", y, cfo - abs(capex) - cap_software.get(y, 0.0))
        debt = refs.series.get("debt", {}).get("", {}).get(y)
        cash = refs.series.get("cash", {}).get("", {}).get(y)
        if debt is not None and cash is not None:
            sec = refs.series.get("securities", {}).get("", {}).get(y) or 0.0
            refs.put("net_debt", "", y, debt - cash - sec)

    # ---- Stage 4: each case of the forecast, in both statement shapes
    for case, st in (forecast.get("statements") or {}).items():
        if not isinstance(st, dict):
            continue
        case = str(case).lower()
        refs.sources[case] = f"Stage 4 forecast ({CASE_LABEL.get(case, case)})"
        if "periods" in st:  # linked model: line -> values per period, base year first
            years = [_year_of(p) for p in st["periods"]]
            est = [not str(p).endswith("A") for p in st["periods"]]
            parts = [
                st.get(p) or {}
                for p in ("income_statement", "cash_flow", "balance_sheet", "capital", "ratios")
            ]
            lines = {k: v for part in parts for k, v in part.items() if isinstance(v, list)}
            lines["unlevered_fcf"] = st.get("unlevered_fcf") or []
            for seg in (st.get("segments") or {}).get("lines") or []:
                if isinstance(seg, dict) and seg.get("line_id"):
                    lines[str(seg["line_id"])] = seg.get("values") or []
                    company.setdefault(str(seg["line_id"]), str(seg.get("label") or ""))
            # free cash flow is one measure in every year: cash from operations less capex, as reported
            # (the DCF's unlevered line keeps its own name)
            cash_flow = st.get("cash_flow") or {}
            flows = [cash_flow.get("cash_from_operations") or [], cash_flow.get("capex") or []]
            lines["fcf"] = [
                a - abs(b) if isinstance(a, (int, float)) and isinstance(b, (int, float)) else None
                for a, b in zip(*flows, strict=False)
            ] or lines["unlevered_fcf"]
            for key, vals in lines.items():
                for y, is_est, v in zip(years, est, vals, strict=False):
                    if y is not None:
                        refs.put(SAME.get(str(key), str(key)), case, y, v)
                        if is_est:
                            refs.fc_years.add(y)
        else:  # older shape: {year label: {line: value}}
            for label, row in st.items():
                y = _year_of(label)
                if y is None or not isinstance(row, dict):
                    continue
                refs.fc_years.add(y)
                for key, v in row.items():
                    refs.put(SAME.get(str(key), str(key)), case, y, v)
    # cash and investments: cash plus marketable securities, in every case and year that has cash
    for case, by_year in list(refs.series.get("cash", {}).items()):
        for y, cash in list(by_year.items()):
            held = refs.series.get("securities", {}).get(case, {}).get(y)
            refs.put("cash_investments", case, y, cash + (held or 0.0))
    # the SaaS template's lines per case (erw.engine.saas_model): ARR, NRR, billings, cRPO, FCF less SBC,
    # Rule of 40; the base year is the reported one
    for case, st in (forecast.get("statements") or {}).items():
        sa = st.get("saas") if isinstance(st, dict) and st.get("template") == "saas" else None
        if not isinstance(sa, dict):
            continue
        case = str(case).lower()
        years = [_year_of(p) for p in st.get("periods") or []]
        for key, (block, line) in (
            ("arr", ("arr", "ending")),
            ("arr_growth", ("arr", "growth")),
            ("net_new_arr", ("arr", "net_new")),
            ("nrr", ("arr", "nrr")),
            ("grr", ("arr", "grr")),
            ("billings", ("billings", "billings")),
            ("billings_growth", ("billings", "billings_growth")),
            ("crpo", ("rpo", "crpo")),
            ("rpo", ("rpo", "rpo")),
            ("fcf_less_sbc", ("cash", "fcf_less_sbc")),
            ("rule_of_40", ("cash", "rule_of_40")),
        ):
            svals = (sa.get(block) or {}).get(line) if isinstance(sa.get(block), dict) else None
            for i, (y, v) in enumerate(zip(years, svals or [], strict=False)):
                if y is not None:
                    refs.put(key, "" if i == 0 else case, y, v)
    # the retail template's comparable sales per case
    for case, st in (forecast.get("statements") or {}).items():
        rt = st.get("retail") if isinstance(st, dict) and st.get("template") == "retail" else None
        if isinstance(rt, dict):
            years = [_year_of(p) for p in st.get("periods") or []]
            for key in ("comp", "growth52"):
                for i, (y, v) in enumerate(zip(years, rt.get(key) or [], strict=False)):
                    if y is not None:
                        refs.put(key, "" if i == 0 else str(case).lower(), y, v)
    retail = ((forecast.get("schedules") or {}).get("base") or {}).get("retail") or {}
    for label, v in (retail.get("growth52") or {}).items():
        if (y := _year_of(label)) is not None:
            refs.put("growth52", "", y, v)
    for r in (hist_payload.get("store_data") or {}).get("rows") or []:
        if r.get("key") in ("comp", "traffic", "ticket") and not r.get("scope"):
            refs.put(str(r["key"]), "", int(str(r["end"])[:4]), r.get("value"))
    # the company's reported SaaS measures (Stage 4 base year: from Stage 3's KPI lines)
    saas_base = ((forecast.get("schedules") or {}).get("base") or {}).get("saas") or {}
    for key, src in (("arr", "arr"), ("nrr", "nrr"), ("grr", "grr"), ("crpo", "crpo")):
        for label, v in ((saas_base.get(src) or {}).get("by_year") or {}).items():
            y = _year_of(label)
            if y is not None:
                refs.put(key, "", y, v)
    # the non-GAAP layer per case (erw.engine.non_gaap) and the company's own reconciliation
    for case, st in (forecast.get("statements") or {}).items():
        layer = st.get("non_gaap") if isinstance(st, dict) else None
        if not isinstance(layer, dict):
            continue
        case = str(case).lower()
        years = [_year_of(p) for p in layer.get("periods") or []]
        for key, line in (
            ("eps_non_gaap", "eps"),
            ("operating_income_non_gaap", "operating_income"),
            ("operating_margin_non_gaap", "operating_margin"),
            ("net_income_non_gaap", "net_income"),
        ):
            for i, (y, v) in enumerate(zip(years, layer.get(line) or [], strict=False)):
                if y is not None:
                    refs.put(key, "" if i == 0 else case, y, v)
    for h in ((forecast.get("schedules") or {}).get("non_gaap") or {}).get("history") or []:
        hy = _year_of(h.get("period")) if isinstance(h, dict) else None
        if hy is None:
            continue
        refs.put("eps_non_gaap", "", hy, h.get("non_gaap_eps"))
        refs.put("operating_income_non_gaap", "", hy, h.get("non_gaap_operating_income"))
        refs.put("net_income_non_gaap", "", hy, h.get("non_gaap_net_income"))
        hrev = refs.series.get("revenue", {}).get("", {}).get(hy)
        ngoi = h.get("non_gaap_operating_income")
        if hrev and isinstance(ngoi, (int, float)):
            refs.put("operating_margin_non_gaap", "", hy, ngoi / hrev)
    # margins per case, from the lines above
    for margin, line in MARGINS.items():
        for case, by_year in refs.series.get(line, {}).items():
            rev = refs.series.get("revenue", {}).get(case, {})
            for y, v in by_year.items():
                if rev.get(y):
                    refs.put(margin, case, y, v / rev[y])

    # ---- Stage 5: valuation
    s5 = "Stage 5 valuation"
    wb = valuation.get("wacc_build") or {}
    res = valuation.get("results") or {}
    pt = valuation.get("price_target") or {}
    inputs = valuation.get("inputs") or {}
    price = sc.share_price(valuation)
    refs.add("share_price", price, f"{s5} (share price)")
    for key, names in {
        "wacc": ("wacc", "terminal_wacc"),
        "terminal_growth": ("terminal_growth",),
        "cost_of_equity": ("cost_of_equity",),
        "risk_free": ("risk_free",),
        "erp": ("equity_risk_premium", "erp"),
        "beta": ("beta", "terminal_beta"),
        "tax_rate": ("tax_rate",),
    }.items():
        for n in names:
            refs.add(key, wb.get(n), f"{s5} (WACC build: {n.replace('_', ' ')})")
    refs.add("tv_share", valuation.get("tv_share"), f"{s5} (terminal value share)")
    weighted = sc.weighted_value(valuation, forecast)
    refs.add("value_per_share", weighted, f"{s5} (probability-weighted value)", "weighted")
    for case in CASES:
        refs.add("value_per_share", sc.case_value(valuation, case), f"{s5} ({CASE_LABEL[case]})", case)
    for m in valuation.get("methods") or []:
        if isinstance(m, dict):
            refs.add(
                "value_per_share",
                m.get("value_per_share"),
                f"{s5} ({m.get('method')}, {m.get('case', 'base')})",
                str(m.get("case", "base")).lower(),
            )
    for row in [*(valuation.get("football_field") or []), *(valuation.get("football_extra") or [])]:
        if isinstance(row, dict):
            case = str(row.get("case", "")).lower()
            if case == "current price":  # the share price row is not a valuation
                continue
            case = case if case in CASES else "weighted" if case in sc.WEIGHTED else ""
            for k in ("low", "high", "blended", "mid"):
                refs.add("value_per_share", row.get(k), f"{s5} (valuation range)", case)
    for x in view.get("fair_value_range") or []:
        refs.add("value_per_share", x, "Stage 6 value range field")
    target = view.get("price_target")
    if isinstance(target, (int, float)) and not isinstance(target, bool):
        refs.add("price_target", target, "the report's price target field")
        refs.add("value_per_share", target, "the report's price target field")
    else:
        refs.add("price_target", pt.get("target"), f"{s5} (price target)")
        target = sc._num(pt.get("target"))  # noqa: SLF001
    for case, c in (pt.get("cases") or {}).items():
        refs.add("price_target", (c or {}).get("target"), f"{s5} ({CASE_LABEL.get(case, case)} target)", case)
        refs.add("multiple", (c or {}).get("multiple"), f"{s5} ({case} target multiple)", case)
    for k in ("target", "probability_weighted"):
        refs.add("value_per_share", pt.get(k), f"{s5} (price target)")
    if target and price:
        refs.add("upside", target / price - 1, "price target ÷ share price − 1")
    if weighted and price:
        refs.add("upside", weighted / price - 1, "probability-weighted value ÷ share price − 1", "weighted")
    refs.add("upside", pt.get("upside"), f"{s5} (price target upside)")
    refs.add("upside", res.get("upside"), f"{s5} (upside to weighted value)", "weighted")
    scen = (valuation.get("scenarios") or {}).get("cases") or {}
    weights = {str(k).lower(): v for k, v in (forecast.get("case_weights") or {}).items()}
    for case in {*scen, *weights}:
        c = scen.get(case) or {}
        prob = c.get("probability", weights.get(case))
        refs.add("probability", prob, f"case probability ({CASE_LABEL.get(case, case)})", case)
        refs.add("price_target", c.get("target"), f"{s5} ({CASE_LABEL.get(case, case)} target)", case)
        refs.add("value_per_share", c.get("target"), f"{s5} ({CASE_LABEL.get(case, case)} target)", case)
        refs.add("value_per_share", c.get("dcf"), f"{s5} ({CASE_LABEL.get(case, case)} DCF)", case)
        refs.add("upside", c.get("vs_price"), f"{s5} ({CASE_LABEL.get(case, case)} vs price)", case)
    refs.add("probability", 1.0 if weights or scen else None, "probabilities sum", "weighted")
    for k in ("multiple", "current_multiple", "dcf_implied_multiple"):
        refs.add(str(pt.get("method") or "multiple"), pt.get(k), f"{s5} ({k.replace('_', ' ')})")
        refs.add("multiple", pt.get(k), f"{s5} ({k.replace('_', ' ')})")
    for x in pt.get("cross_checks") or []:
        for k in ("multiple", "current_multiple", "dcf_implied_multiple"):
            refs.add(str(x.get("method") or "multiple"), x.get(k), f"{s5} (cross-check)")
            refs.add("multiple", x.get(k), f"{s5} (cross-check)")
    refs.add("multiple", wb.get("exit_multiple"), f"{s5} (exit multiple)")
    bridge = inputs.get("bridge") or {}
    base_val = ((forecast.get("statements") or {}).get("base") or {}).get("valuation") or {}
    shares = sc._num(bridge.get("diluted_shares")) or sc._num(wb.get("diluted_shares_m"))  # noqa: SLF001
    shares = shares or sc._num(base_val.get("diluted_shares"))  # noqa: SLF001
    refs.add("diluted_shares", shares, f"{s5} (diluted shares)")
    net_debt: float | None = None
    if bridge:
        net_debt = sum(sc._num(bridge.get(k)) or 0.0 for k in ("debt", "leases")) - sum(  # noqa: SLF001
            sc._num(bridge.get(k)) or 0.0
            for k in ("cash", "investments")  # noqa: SLF001
        )
    elif sc._num(wb.get("net_cash_musd")) is not None:  # noqa: SLF001
        net_debt = -(sc._num(wb.get("net_cash_musd")) or 0.0)  # noqa: SLF001
    refs.add("net_debt", net_debt, f"{s5} (value bridge)")
    refs.add("net_debt", base_val.get("net_debt"), "Stage 4 base year")
    if price and shares:
        refs.add("market_cap", price * shares, "share price × diluted shares")
        if net_debt is not None:
            refs.add("enterprise_value", price * shares + net_debt, "market cap + net debt")

    # ---- the stages' own lines: company-specific items and segments under their own labels
    by_label: dict[str, list[str]] = {}
    for line_id, label in company.items():
        if refs.has_series(line_id) and _company_alias(label):
            by_label.setdefault(" ".join(label.lower().split()), []).append(line_id)
            refs.metrics[line_id] = Metric(line_id, label, MONEY)
    found: list[tuple[str, list[str]]] = [(a, [m.key]) for m in VOCAB for a in m.aliases]
    for label, ids in by_label.items():
        alias = _company_alias(label)
        if alias:
            found.append((alias, ids))
    # longest alias first, so "free cash flow margin" wins over "free cash flow"
    refs.aliases = [
        (re.compile(rf"(?<![A-Za-z0-9/]){a}(?![A-Za-z0-9])", re.I if not a.isupper() else 0), keys)
        for a, keys in sorted(found, key=lambda x: -len(x[0]))
    ]
    others: list[str] = []
    business = inherited.get(StageId.BUSINESS.key) or {}
    for p in business.get("peers") or []:
        if isinstance(p, dict):
            others += [str(p.get(k) or "") for k in ("ticker", "name")]
    others = [n for n in others if len(n) >= 2]
    if others:
        body = "|".join(re.escape(n) for n in sorted(set(others), key=len, reverse=True))
        refs.external = re.compile(rf"(?<![A-Za-z0-9])(?:{body})(?![A-Za-z0-9])")
    return refs


# ------------------------------------------------------------------------------------ tokens
_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
# "$-0.36" is how the report writes a loss per share: the sign may follow the currency
_NUMBER = re.compile(rf"(?:(?P<cur>(?:US)?\$\s?)(?P<neg>[-−](?=\d))?)?(?P<num>{_NUM})")
_SCALE_WORD = re.compile(r"\s?(trillion|billion|million|thousand|tn|bn|mn|mm)\b", re.I)
_SCALE_LETTER = re.compile(r"([bBmMkKtT])\b(?![&/])")
_UNIT = re.compile(
    r"\s?(%|percent(?:age points?)?\b|pp\b|ppts?\b|bps\b|bp\b|basis points?\b|x(?![A-Za-z0-9])"
    r"|times (?=earnings|sales|revenue|ebitda|book|forward|ntm|ltm|fcf|free cash))",
    re.I,
)
_SHARES = re.compile(r"\s?(?:diluted |basic |common )?shares\b", re.I)
SCALES = {"trillion": 1e6, "tn": 1e6, "t": 1e6, "billion": 1e3, "bn": 1e3, "b": 1e3, "million": 1.0,
          "mn": 1.0, "mm": 1.0, "m": 1.0, "thousand": 1e-3, "k": 1e-3}  # fmt: skip
_APPROX = re.compile(r"(?:about|around|approximately|roughly|nearly|almost|some|circa|c\.|~|≈)\s*$", re.I)
_BOUND = re.compile(
    r"(?:over|above|more than|at least|exceed\w*|north of|below|under|less than|up to|as much as|at most"
    r"|greater than|fewer than|>|<|≥|≤)\s*[~≈]?\s*$",
    re.I,
)
_PRIOR = re.compile(
    r"(?:from|prior|previous(?:ly)?|old|was|versus|vs\.?|compared (?:with|to))\s*(?:of\s*)?$", re.I
)
_RANGE = re.compile(
    rf"(?:US)?\$?\s?(?:{_NUM})\s?(?:trillion|billion|million|bn|mn|[bmk%x])?\s?(?:-|–|—)\s?(?:US)?\$?\s?(?:{_NUM})"
)
_TO_RANGE = re.compile(
    rf"(?P<c1>(?:US)?\$)?\s?(?:{_NUM})(?P<u1>%|x|bn|mn|m)?\s+to\s+(?P<c2>(?:US)?\$)?\s?(?:{_NUM})(?P<u2>%|x|bn|mn|m)?"
)
_BETWEEN = re.compile(rf"\bbetween\s+(?:US)?\$?\s?(?:{_NUM})\S*\s+and\s+(?:US)?\$?\s?(?:{_NUM})", re.I)


@dataclass
class Token:
    start: int
    end: int
    text: str
    value: float  # as written, before scaling ("23.4" for "$23.4bn")
    decimals: int
    kind: str  # money | pct | bps | multiple | shares | plain
    scale: float | None = None  # $ millions per unit written; None = no scale word
    currency: bool = False
    negative: bool = False
    approx: bool = False
    bound: bool = False
    prior: bool = False
    in_range: bool = False


def tokens(text: str, all_numbers: bool = False) -> list[Token]:
    """Numbers with a unit in ``text``. Bare numbers (years, counts) are skipped unless ``all_numbers``."""
    ranges = [m.span() for m in _RANGE.finditer(text)] + [m.span() for m in _BETWEEN.finditer(text)]
    for tm in _TO_RANGE.finditer(text):  # "$50 to $60", "8% to 10%": same unit, and not "from X to Y"
        same = bool(tm["c1"]) == bool(tm["c2"]) and (tm["u1"] or tm["u2"] or "") == (tm["u2"] or "")
        if same and not re.search(r"\bfrom\b", text[max(0, tm.start() - 25) : tm.start()], re.I):
            ranges.append(tm.span())
    out: list[Token] = []
    pos = 0
    while m := _NUMBER.search(text, pos):
        pos = m.end()
        start, end = m.start(), m.end()
        before = text[max(0, start - 1) : start]
        if before and (before.isalnum() or before in "._/#") and not m["cur"]:
            continue  # part of a word, a version or an id ("FY2026", "v2", "10-K")
        raw = m["num"]
        value = float(raw.replace(",", ""))
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        cur = bool(m["cur"])
        scale: float | None = None
        kind = PLAIN
        rest = text[end:]
        if sm := _SCALE_WORD.match(rest):
            scale = SCALES[sm.group(1).lower()]
            end += sm.end()
        elif cur and (sl := _SCALE_LETTER.match(rest)):
            scale = SCALES[sl.group(1).lower()]
            end += sl.end()
        rest = text[end:]
        if um := _UNIT.match(rest):
            u = um.group(1).lower().strip()
            kind = PCT if u in ("%", "percent") else MULTIPLE if u in ("x", "times") else "bps"
            if kind == "bps" and u not in ("bps", "bp", "basis point", "basis points"):
                value, decimals = value * 100, max(0, decimals - 2)  # percentage points as bps
            end += len(um.group(0).rstrip())
        elif scale is not None and (sh := _SHARES.match(rest)):
            kind = SHARES
            end += sh.end()
        elif cur or scale is not None:
            kind = MONEY
        if kind == PLAIN and not all_numbers:
            continue
        lead = text[max(0, start - 28) : start]
        sign = text[max(0, start - 2) : start]
        negative = bool(m["neg"] or re.search(r"(?:^|[\s(])[-−–]$", sign)) or (
            sign.endswith("(") and text[end : end + 1] == ")" and kind != PCT
        )
        out.append(
            Token(
                start,
                end,
                text[start:end],
                value,
                decimals,
                kind,
                scale,
                cur,
                negative,
                approx=bool(_APPROX.search(lead)),
                bound=bool(_BOUND.search(lead)),
                prior=bool(_PRIOR.search(lead)),
                in_range=any(a <= start < b for a, b in ranges),
            )
        )
    return out


# ------------------------------------------------------------------------------------ periods, cases
_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"
_PERIOD = re.compile(
    r"(?P<fy>\bFY\s?'?(?P<y1>\d{4}|\d{2}))(?P<s1>[AE])?(?![\dA-Za-z])"
    r"|(?P<fis>\bfiscal(?:\s+year)?\s+(?P<y2>20\d{2}))(?P<s2>[AE])?\b"
    r"|(?<![\w$.,/-])(?P<y3>20\d{2})(?P<s3>[AE])?(?![\w%]|[.,]\d|\s?(?:bn|mn|million|billion|bps))"
)
_QUARTER = re.compile(
    r"\b(?:Q[1-4]|[1-4]Q|H[12]|[1-4]H|quarter(?:ly|s)?|first half|second half|half[- ]year|9M|6M|3M)\b", re.I
)


@dataclass(frozen=True)
class Period:
    start: int
    end: int
    year: int
    style: str  # FY2026 | FY26 | fiscal 2026 | 2026
    suffix: str  # A | E | ""
    quarter: bool = False


def periods(text: str) -> list[Period]:
    out = []
    for m in _PERIOD.finditer(text):
        if m["fy"]:
            y, style, suf = m["y1"], "FY2026" if len(m["y1"]) == 4 else "FY26", m["s1"] or ""
        elif m["fis"]:
            y, style, suf = m["y2"], "fiscal 2026", m["s2"] or ""
        else:
            y, style, suf = m["y3"], "2026", m["s3"] or ""
            lead = text[max(0, m.start() - 12) : m.start()]
            if re.search(rf"(?:{_MONTH}|\d{{1,2}}(?:st|nd|rd|th)?,?)\s*$", lead):
                continue  # a calendar date ("19 Nov 2026"), not a fiscal period
        year = int(y) + 2000 if len(y) == 2 else int(y)
        lead = text[max(0, m.start() - 10) : m.start()]
        out.append(Period(m.start(), m.end(), year, style, suf, bool(_QUARTER.search(lead))))
    return out


_CASE = (
    ("weighted", re.compile(r"probability[- ]weighted|\bweighted\b|\bexpected value\b", re.I)),
    ("base", re.compile(r"\bbase[- ]case\b|\bbase scenario\b|^\W*base\W*$", re.I)),
    (
        "upside",
        re.compile(r"\bbull(?:ish)?\b|\bupside (?:case|scenario)\b|\bbest[- ]case\b|^\W*upside\W*$", re.I),
    ),
    (
        "downside",
        re.compile(
            r"\bbear(?:ish)?\b|\bdownside (?:case|scenario)\b|\bworst[- ]case\b|^\W*downside\W*$", re.I
        ),
    ),
)


def cases_in(text: str) -> list[tuple[int, int, str]]:
    return sorted((m.start(), m.end(), case) for case, rx in _CASE for m in rx.finditer(text))


# a sentence that carries on about the subject of the one before ("Two value the shares on ...")
_ANAPHOR = re.compile(
    r"^\W*(?:one|two|three|four|five|six|both|another|others?|some|most|several|each|they|their|the "
    r"(?:other|others|rest|first|second|third|latter|former|remaining|same))\b",
    re.I,
)
_BARE_CASE = re.compile(r"\b(base|upside|downside|bull|bear)\b", re.I)
_EXTERNAL = re.compile(
    r"\b(?:consensus|street|sell-side|brokers?|analysts?|research notes?|guidance|guided"
    r"|guides?|outlook|management(?:'s|’s)? (?:target|goal|expect\w*)|peers?|competitors?|comps|industry"
    r"|sector"
    r"|market size|TAM|addressable|organic|constant[- ]currency|S&P|index"
    r"|median|historical(?:ly)? average|long-run average|52-week)\b",
    re.I,
)
_HYPOTHETICAL = re.compile(
    r"\b(?:if|unless|should|would|could|were|assum\w+ that|threshold|trigger\w*|hurdle|requires?|needs? to"
    r"|must|impl(?:y|ies|ied)|pric(?:es|ing|ed) in|every|each|per (?:1|one)|sensitiv\w+"
    r"|(?:change|move|shift|increase|decrease|rise|fall|swing)s? in|point (?:change|move))\b",
    re.I,
)
_NOT_ANNUAL = re.compile(
    r"\b(?:LTM|TTM|NTM|trailing|next twelve months|run[- ]rate|annuali[sz]ed|year[- ]to[- ]date|YTD"
    r"|cumulative|over the (?:next|past|last)|(?:two|three|four|five|ten|\d+)[- ]year|average|averag\w+)\b",
    re.I,
)
_GROWTH = re.compile(
    r"\b(?:grow\w*|grew|increas\w*|ris(?:e|es|ing)|rose|up|higher|gain\w*|accelerat\w*|declin\w*|fell|fall\w*"
    r"|decreas\w*|down|lower|drop\w*|shr[iau]nk\w*|contract\w*|YoY|y/y|year[- ]o(?:ver|n)[- ]year)\b",
    re.I,
)
_DECLINE = re.compile(
    r"\b(?:declin\w*|fell|fall\w*|decreas\w*|down|lower|drop\w*|shr[iau]nk\w*|contract\w*)\b", re.I
)
_CAGR = re.compile(r"\bCAGR\b|compound(?:ed)? (?:annual|rate)", re.I)
# "We lower FY27E revenue 9% to $26.7bn (from $29.5bn)": the percentage is the change in our estimate, not
# a growth rate. report_checks.estimate_change_items checks it against the estimate-changes table.
_ESTIMATE_CHANGE = re.compile(r"\bwe (?:raise|lower|keep)\b", re.I)
_OF_REVENUE = re.compile(r"\s*of (?:total |net |group )?(?:revenues?|sales)\b", re.I)
_PER_SHARE = re.compile(r"\s*(?:per|a|/)\s?share\b", re.I)
_CURRENT = re.compile(r"\b(?:current(?:ly)?|today|now|last close|closing|as of|at the time)\b", re.I)
_SPLIT = re.compile(r";|,\s|\s(?:and|while|whereas|but|versus|vs\.?|from|against)\s|\sto\s(?=[$~\d])")
_SENTENCE = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[A-Z0-9(\[$*_\"'])|\n+")
_CONNECT = re.compile(
    r"^\s*(?:\)|\*|_)*\s*(?:in|for|by|during|at|through|at the end of)?\s*(?:the\s)?\s*$", re.I
)


# ------------------------------------------------------------------------------------ findings
@dataclass
class Finding:
    status: str  # match | mismatch | rounding | unverified
    start: int  # span of the number in the text scanned
    end: int
    text: str  # the number as written
    sentence: str
    metric: str = ""  # metric key ("" when none was recognised)
    label: str = ""  # "Revenue FY2026 (base case)"
    expected: str = ""  # the model value, written the way the text writes its number
    expected_value: float | None = None
    source: str = ""
    reason: str = ""  # why it could not be verified
    strict: bool = False  # metric, period (and case) were explicit: a mismatch is an error
    near_value: bool = False  # mismatch is a warning ("matches no approved value")
    replacement: str = ""  # safe one-click replacement for ``text`` ("" = none offered)
    # what the number says, for the checks that compare the report with itself (report_consistency)
    year: int | None = None
    how: str = ""  # value | growth | share | cagr | change ("" = the number was not read)
    case: str = ""  # the case the text names ("" = none)
    ref_case: str = ""  # the case of the approved value it matched
    value: float | None = None  # in model units ($ millions, fractions), signed
    tol: float = 0.0  # half of the last digit written, in model units
    explicit: bool = False  # metric and period are stated, with no condition or range
    prior: bool = False  # follows "from", "previously", "was": the earlier value of a pair, or a plain past
    external: bool = False  # the sentence is about the Street, guidance or another company


def _fmt_like(tok: Token, value: float) -> str:
    """The model value written in the token's own style ("$23.4bn", "12.5%", "18.0x")."""
    d = tok.decimals
    if tok.kind == PCT:
        return f"{value * 100:.{d}f}%"
    if tok.kind == "bps":
        return f"{value * 10000:.0f}bps"
    if tok.kind == MULTIPLE:
        return f"{value:.{d}f}x"
    num = f"{value / (tok.scale or 1.0):,.{d}f}"
    if "," not in tok.text:
        num = num.replace(",", "")
    m = re.match(r"((?:US)?\$\s?[-−]?)?[\d.,]+(.*)$", tok.text, re.S)
    return f"{m.group(1) or '' if m else ''}{num}{m.group(2) if m else ''}"


def _compare(
    tok: Token, candidates: list[Ref], kind: str, signed: bool = False
) -> tuple[str, Ref | None, float]:
    """(status, best reference, tolerance) for a token against reference values in model units."""
    if not candidates:
        return UNVERIFIED, None, 0.0
    unit = 10.0**-tok.decimals
    if tok.kind == PCT:
        written, unit = [tok.value / 100], unit / 100
    elif tok.kind == "bps":
        written, unit = [tok.value / 10000], unit / 10000
    elif tok.kind in (MONEY, SHARES) and kind in (MONEY, SHARES):
        if tok.scale is not None:
            written, unit = [tok.value * tok.scale], unit * tok.scale
        else:  # "$23,450" for a statement line: $ millions, or raw dollars
            written = [tok.value, tok.value / 1e6]
    else:
        written = [tok.value]
    if tok.negative and signed:
        written = [-w for w in written]
    best: tuple[float, Ref, float] | None = None
    for w in written:
        u = unit / 1e6 if (w != written[0]) else unit
        for ref in candidates:
            a, b = (w, ref.value) if signed else (abs(w), abs(ref.value))
            tol = 0.5 * u * 1.02 + 1e-9
            if tok.approx or tok.bound:
                tol = max(tol * 2, abs(b) * (0.10 if tok.bound else 0.03))
            score = abs(a - b) / tol if tol else float("inf")
            if best is None or score < best[0]:
                best = (score, ref, tol)
    assert best is not None
    score, ref, tol = best
    return (MATCH if score <= 1 else ROUNDING if score <= 2.05 else MISMATCH), ref, tol


def _written(tok: Token, kind: str) -> tuple[float, float]:
    """(value, half of the last digit) of a token in model units, with its sign."""
    unit = 10.0**-tok.decimals
    if tok.kind == PCT:
        by = 0.01
    elif tok.kind == "bps":
        by = 0.0001
    elif tok.kind in (MONEY, SHARES) and kind in (MONEY, SHARES):
        by = tok.scale if tok.scale is not None else 1e-6 if tok.value > 1e6 else 1.0
    else:
        by = 1.0
    return (-1 if tok.negative else 1) * tok.value * by, 0.5 * unit * by


def _nearest(
    spans: list[tuple[int, int, Any]],
    start: int,
    end: int,
    breaks: list[int],
    others: list[int] | None = None,
) -> tuple[Any, float]:
    """The closest span to [start, end) and its distance. A clause break in between costs 25; another
    number in between costs 80 (that number usually belongs to the metric instead)."""
    best: tuple[Any, float] = (None, 1e9)
    for a, b, item in spans:
        gap = start - b if b <= start else a - end if a >= end else 0
        lo, hi = (b, start) if b <= start else (end, a)
        cost = gap * (1.0 if b <= start else 1.4) + 25 * sum(1 for x in breaks if lo <= x < hi)
        cost += 80 * sum(1 for x in others or [] if lo <= x < hi)
        if cost < best[1]:
            best = (item, cost)
    return best


def _mentions(text: str, refs: Refs) -> list[tuple[int, int, list[str]]]:
    """Metric mentions in ``text``: where two overlap, the longer text matched wins ("net new ARR" over
    "ARR"), then the longer alias (the order of ``refs.aliases``)."""
    found: list[tuple[int, int, int, list[str]]] = []
    for rank, (rx, keys) in enumerate(refs.aliases):
        for m in rx.finditer(text):
            found.append((m.start(), m.end(), rank, keys))
    out: list[tuple[int, int, list[str]]] = []
    for a0, b0, _rank, keys in sorted(found, key=lambda x: (x[0] - x[1], x[2], x[0])):
        if not any(a < b0 and a0 < b for a, b, _ in out):
            out.append((a0, b0, keys))
    return sorted(out)


_FILLER = re.compile(r"\b(?:growth|rate|ratio|margin|total|the|our|company|GAAP)\b|[^A-Za-z]+", re.I)


def measure_of(name: str, refs: Refs) -> str:
    """The measure a KPI's name stands for, or "" when the name says more than the vocabulary knows:
    "Comparable sales growth" is not revenue growth, though it contains the word sales."""
    spans = _mentions(name, refs)
    if not spans:
        return ""
    rest = "".join(ch for i, ch in enumerate(name) if not any(a <= i < b for a, b, _ in spans))
    return "" if _FILLER.sub("", rest) else spans[0][2][0]


def _compatible(tok: Token, metric: Metric) -> bool:
    k = metric.kind
    if tok.kind == MONEY:
        return k == MONEY if tok.scale is not None else k in (PER_SHARE, MONEY)
    if tok.kind == PCT:
        return k in (PCT, MONEY, PER_SHARE)
    if tok.kind == "bps":
        return k == PCT
    if tok.kind == MULTIPLE:
        return k == MULTIPLE
    if tok.kind == SHARES:
        return k == SHARES
    return k in (PLAIN, PER_SHARE, MONEY, SHARES, PCT, MULTIPLE)  # bare table cell


def _period_for(tok: Token, ps: list[Period], text: str, seg: tuple[int, int]) -> tuple[Period | None, bool]:
    """(period, explicit) for a number: the period right after it, else the last one before it in its
    clause, else the first after it there; failing that the sentence's only period. A period carried
    over from an earlier clause is not explicit."""
    after = [p for p in ps if p.start >= tok.end]
    if after and _CONNECT.match(text[tok.end : after[0].start]):
        return after[0], True
    inside = [p for p in ps if seg[0] <= p.start < seg[1]]
    before = [p for p in inside if p.end <= tok.start]
    if before:
        return before[-1], True
    if inside:
        return inside[0], True
    if len({p.year for p in ps}) == 1:
        return ps[0], True
    earlier = [p for p in ps if p.end <= tok.start]
    return (earlier[-1], False) if earlier else (None, False)


def _judge(
    tok: Token,
    keys: list[str],
    refs: Refs,
    *,
    period: Period | None,
    explicit: bool,
    case: str,
    context: str,
    window: str,
    after: str,
    table: bool = False,
    span: tuple[int, int] | None = None,
) -> Finding:
    """Compare one number with the references for its metric, period and case."""
    f = Finding(UNVERIFIED, tok.start, tok.end, tok.text, context)
    metric = refs.metrics[keys[0]]
    f.metric = metric.key
    year = period.year if period else None
    how, signed = "value", False
    kind = metric.kind
    cagr_years: tuple[int, int] | None = None
    if tok.kind == PCT and metric.kind in (MONEY, PER_SHARE, SHARES):
        if _OF_REVENUE.match(after) or re.search(r"(?:share|mix|% of revenue)", window, re.I):
            how = "share"
        elif _CAGR.search(context) and span:
            cagr_years = span
            how = "cagr"
        elif _GROWTH.search(window) or re.search(r"\bgrowth\b|\bchange\b|\bchg\b|%", window, re.I) and table:
            how, signed = "growth", True
            if _DECLINE.search(window) and not tok.negative:
                tok = Token(**{**tok.__dict__, "negative": True})
        elif re.search(r"\bgrowth\b", window, re.I):
            how, signed = "growth", True
        else:
            f.reason = f"a percentage next to “{metric.label}” without growth or share wording"
            f.label = metric.label
            return f
        kind = PCT
    elif tok.kind == "bps":
        how, signed, kind = "change", False, PCT
    elif tok.kind == PCT and _CAGR.search(context) and metric.kind == PCT:
        f.reason, f.label = "a compound rate of a ratio is not in the model", metric.label
        return f
    f.year, f.how, f.case = year, how, case
    f.value, f.tol = _written(tok, kind)
    f.explicit = explicit and not (tok.approx or tok.bound or tok.in_range)
    f.prior = tok.prior
    candidates: list[Ref] = []
    for k in keys:
        if how == "cagr" and cagr_years:
            candidates += refs.cagr(k, cagr_years[0], cagr_years[1], case)
        else:
            candidates += refs.values(k, year, case, how)
    periodic = any(refs.has_series(k) for k in keys)
    if metric.key in ("price_target", "upside") and not case:
        # with no case named, the headline figure is meant, not a scenario's
        candidates = [r for r in candidates if r.case in ("", "weighted")] or candidates
    what = metric.label + (" growth" if how == "growth" else " share of revenue" if how == "share" else "")
    what += " CAGR" if how == "cagr" else " change" if how == "change" else ""
    when = (
        f" FY{cagr_years[0]}–FY{cagr_years[1]}"
        if cagr_years and how == "cagr"
        else f" FY{year}"
        if year and periodic
        else ""
    )
    f.label = f"{what}{when}" + (f" ({CASE_LABEL.get(case, case)})" if case else "")
    if not candidates:
        f.reason = (
            f"the approved stages hold no {what}{when or ''}"
            if (year or not periodic)
            else f"no fiscal period given for {what}"
        )
        return f
    status, ref, _tol = _compare(tok, candidates, kind, signed)
    assert ref is not None
    f.source = ref.source
    f.expected_value = ref.value
    f.ref_case = ref.case
    if status == MATCH:
        f.status = MATCH
        return f
    # which single value the text should have shown: the named case, else the base case
    if case:
        preferred = [r for r in candidates if r.case == case] or [r for r in candidates if not r.case]
    else:
        preferred = [r for r in candidates if r.case == "base"] if periodic else []
        preferred = (
            preferred or [r for r in candidates if not r.case] or [r for r in candidates if r.case == "base"]
        )
    if case or (periodic and year is not None) or not periodic:
        pick = preferred[0] if preferred else ref
        f.expected_value, f.source = pick.value, pick.source
    shown = f.expected_value if signed else abs(f.expected_value or 0.0)
    if tok.kind in (MONEY, SHARES) and tok.scale is None and kind in (MONEY, SHARES) and tok.value > 1e6:
        shown = (shown or 0.0) * 1e6
    f.expected = _fmt_like(tok, shown or 0.0)
    certain = (
        metric.strict
        and (explicit or not periodic)
        and (year is not None or not periodic)
        and how in ("value", "growth", "share", "cagr")
        and not (tok.approx or tok.bound)
        and not (tok.kind == MONEY and tok.scale is None and kind == MONEY and not table)
    )
    if metric.key == "share_price" and _CURRENT.search(context):
        certain = True
    if (
        metric.key in ("probability", "value_per_share")
        and len({round(r.value, 6) for r in candidates}) > 1
        and not case
    ):
        certain = False  # several approved values and the text does not say which
    if metric.key == "probability" and not case:
        f.reason = "a probability with no case named"
        return f
    if status == ROUNDING and not case and ref.case not in ("", "base", "weighted") and preferred:
        status = MISMATCH  # close to another case's value only: compare with the base case
    if status == ROUNDING and not (tok.approx or tok.bound):
        f.status, f.source, f.expected_value = ROUNDING, ref.source, ref.value
        f.expected = _fmt_like(tok, ref.value if signed else abs(ref.value))
        return f
    if tok.bound and not certain:
        f.reason = "a threshold, not a model value"
        return f
    if certain:
        f.status, f.strict = MISMATCH, True
        f.replacement = f.expected if len({round(r.value, 9) for r in preferred}) <= 1 else ""
    elif metric.near_value or tok.approx or tok.bound or (metric.strict and not periodic):
        f.status, f.near_value = MISMATCH, True
    else:
        f.reason = (
            f"no approved {what} equals it"
            if year is None
            else f"{what}{when} differs, but the text does not tie the number to that period clearly"
        )
    return f


def scan_prose(text: str, refs: Refs, offset: int = 0) -> list[Finding]:
    out: list[Finding] = []
    pos = 0
    pieces = []
    for m in _SENTENCE.finditer(text):
        pieces.append((pos, m.start()))
        pos = m.end()
    pieces.append((pos, len(text)))
    prev_external: re.Match[str] | None = None
    for a, b in pieces:
        sent = text[a:b]
        toks = tokens(sent)
        if not toks:
            if sent.strip():
                prev_external = _EXTERNAL.search(sent) or (
                    refs.external.search(sent) if refs.external else None
                )
            continue
        mentions = _mentions(sent, refs)
        ps = periods(sent)
        cs = cases_in(sent)
        breaks = [m.start() for m in _SPLIT.finditer(sent)]
        bounds = [0, *breaks, len(sent)]
        external = _EXTERNAL.search(sent) or (refs.external.search(sent) if refs.external else None)
        # "Brokers disagree. Two value the shares on a DCF with a 12% WACC": still about the brokers
        if external is None and prev_external is not None and _ANAPHOR.match(sent):
            external = prev_external
        prev_external = external
        weights_list = any("probability" in keys for _, _, keys in mentions)
        if weights_list:
            # "case weights base 50%, upside 25%, downside 25%": the cases, not the upside to a target
            mentions = [m for m in mentions if m[2] != ["upside"]]
            names = {"bull": "upside", "bear": "downside"}
            cs = sorted(
                {
                    *cs,
                    *(
                        (m.start(), m.end(), names.get(m[1].lower(), m[1].lower()))
                        for m in _BARE_CASE.finditer(sent)
                    ),
                }
            )
        soft = _HYPOTHETICAL.search(sent) or _NOT_ANNUAL.search(sent) or _QUARTER.search(sent)
        est_change = _ESTIMATE_CHANGE.search(sent)
        for tok in toks:
            if est_change and tok.kind == PCT and tok.start > est_change.start():
                continue
            f = Finding(UNVERIFIED, tok.start, tok.end, tok.text, sent.strip())
            compat = [
                (s, e, keys)
                for s, e, keys in mentions
                if any(_compatible(tok, refs.metrics[k]) for k in keys)
            ]
            if tok.kind == MONEY and tok.scale is None and _PER_SHARE.match(sent[tok.end :]):
                compat = [c for c in compat if refs.metrics[c[2][0]].kind == PER_SHARE] or compat
            # (a list of case weights is the exception: every number in it is a weight)
            others = [] if weights_list and tok.kind == PCT else [t.start for t in toks if t is not tok]
            keys, cost = _nearest(compat, tok.start, tok.end, breaks, others)
            case_hit, case_cost = _nearest(cs, tok.start, tok.end, breaks)
            if (keys is None or cost > 110) and tok.kind == MONEY and tok.scale is None and case_cost < 40:
                keys, cost = ["value_per_share"], case_cost  # "the bear case $44": a value per share
                compat = [(tok.start, tok.start, keys)]
            basis_note, named = "", keys
            if keys is not None and cost <= 110:
                keys, basis_note = _basis_keys(keys, sent, compat, tok, refs)
            if keys is None or cost > 110:
                f.reason = "no metric recognised next to it"
            elif basis_note:
                f.metric, f.reason = keys[0], basis_note
            elif external:
                f.metric, f.external = keys[0], True
                f.reason = f"refers to “{external.group(0)}”, which is not in the approved model"
            elif tok.in_range:
                f.metric, f.reason = keys[0], "part of a range"
            else:
                seg = next(
                    ((x, y) for x, y in zip(bounds, bounds[1:], strict=False) if x <= tok.start < y),
                    (0, len(sent)),
                )
                period, explicit = _period_for(tok, ps, sent, seg)
                distinct = {c for _, _, c in cs}
                case = case_hit if case_hit and (case_cost < 60 or len(distinct) == 1) else ""
                m_span = next((s, e) for s, e, k in compat if k is named)
                gap_a, gap_b = (m_span[1], tok.start) if m_span[1] <= tok.start else (tok.end, m_span[0])
                carried = any(gap_a <= x < gap_b for x in breaks)  # the metric is named in another clause
                lo, hi = min(m_span[0], tok.start), max(m_span[1], tok.end)
                window = sent[max(0, lo - 14) : hi + 14]
                # a compound rate's years are the ones in its own clause ("10.9% over FY22-FY26; growth
                # slows to 0.4% in FY27E" is FY22 to FY26), the whole sentence's when the clause names none
                years = sorted({p.year for p in ps if seg[0] <= p.start < seg[1]})
                if len(years) < 2:
                    years = sorted({p.year for p in ps})
                f = _judge(
                    tok,
                    keys,
                    refs,
                    period=None if period is not None and period.quarter else period,
                    explicit=explicit and not soft and not carried,
                    case=case,
                    context=sent.strip(),
                    window=window,
                    after=sent[tok.end : tok.end + 30],
                    span=(years[0], years[-1]) if len(years) >= 2 else None,
                )
                metric = refs.metrics[keys[0]]
                if f.status == MISMATCH and (soft or (tok.prior and not refs.has_series(metric.key))):
                    f.status, f.strict, f.near_value, f.replacement = UNVERIFIED, False, False, ""
                    f.reason = (
                        "a prior or comparison value"
                        if tok.prior and not soft
                        else "a conditional, quarterly or multi-year figure, not an annual model value"
                    )
            f.start, f.end = tok.start + a + offset, tok.end + a + offset
            out.append(f)
    return out


def _basis_keys(
    keys: list[str], sent: str, compat: list[tuple[int, int, list[str]]], tok: Token, refs: Refs
) -> tuple[list[str], str]:
    """A GAAP line named in non-GAAP wording is the non-GAAP line; with no non-GAAP line in the model the
    number is not checked (it is never compared with the GAAP figure). Returns (keys, reason to skip)."""
    k = keys[0]
    if k not in BASIS_SENSITIVE:
        return keys, ""
    span = next(((s, e) for s, e, kk in compat if kk is keys), (tok.start, tok.end))
    lo, hi = min(span[0], tok.start), max(span[1], tok.end)
    near = sent[max(0, lo - 40) : hi + 12]
    # "GAAP EPS" right before the number keeps the GAAP line (the lookbehind sees "non-" before the window)
    if not _NON_GAAP_WORDS.search(near) or _GAAP_WORD.search(sent, max(0, span[0] - 12), span[1]):
        return keys, ""
    ng = NON_GAAP_OF.get(k)
    if ng and (refs.has_series(ng) or refs.flat.get(ng)):
        return [ng], ""
    return keys, (
        "a non-GAAP (adjusted) figure: the approved model has no non-GAAP line for it, so it is not "
        "compared with the GAAP figure"
    )


# ------------------------------------------------------------------------------------ tables
_ROW = re.compile(r"^\s*\|.*\|\s*$")
_SEP = re.compile(r"^\s*\|?\s*:?-{2,}")
_CELL_NUM = re.compile(rf"^\W*(?:\(?[-−–]?\(?(?:US)?\$?\s?(?:{_NUM})\)?\s?(?:%|x|bn|mn|m|bps)?\)?)\W*$", re.I)
_UNITS = (
    (re.compile(r"\$\s?(?:bn|billions?|b)\b", re.I), 1e3),
    (re.compile(r"\$\s?(?:mn|mm|millions?|m)\b|usd ?m\b", re.I), 1.0),
    (re.compile(r"\$\s?(?:k|thousands?|000s?)\b", re.I), 1e-3),
)


def _unit_of(*texts: str) -> float | None:
    for t in texts:
        for rx, scale in _UNITS:
            if rx.search(t):
                return scale
    return None


def scan_table(lines: list[tuple[int, str]], refs: Refs, caption: str = "") -> list[Finding]:
    """Numbers in one Markdown table: the row label and the column header are each cell's context."""
    rows: list[list[tuple[int, str]]] = []  # cells as (offset, text)
    for off, line in lines:
        if _SEP.match(line.replace("|", "", 1)) and set(line.strip()) <= set("|-: "):
            continue
        cells, p = [], line.index("|") + 1
        for part in line[p:].split("|")[:-1]:
            cells.append((off + p, part))
            p += len(part) + 1
        rows.append(cells)
    if len(rows) < 2:
        return []
    head = [c for _, c in rows[0]]
    table_scale = _unit_of(*head, caption)
    out: list[Finding] = []
    for row in rows[1:]:
        texts = [c for _, c in row if not _CELL_NUM.match(c)]
        row_text = " | ".join(texts)
        for i, (off, cell) in enumerate(row):
            if not _CELL_NUM.match(cell) or not re.search(r"\d", cell):
                continue
            col = head[i] if i < len(head) else ""
            toks = tokens(cell, all_numbers=True)
            if len(toks) != 1:
                continue
            tok = toks[0]
            ctx = f"{row_text} | {col}".strip(" |")
            f = Finding(UNVERIFIED, off + tok.start, off + tok.end, tok.text, ctx)
            col_m, row_m = _mentions(col, refs), _mentions(row_text, refs)
            keys = next(
                (k for _, _, k in [*col_m, *row_m] if any(_compatible(tok, refs.metrics[x]) for x in k)), None
            )
            if keys is None and tok.currency and tok.scale is None and (cases_in(row_text) or cases_in(col)):
                keys = ["value_per_share"]  # "| Base | DCF | $154 |": a value per share for that case
            if keys is None:
                f.reason = "no metric recognised in its row or column"
                out.append(f)
                continue
            metric = refs.metrics[keys[0]]
            ps = periods(col) or periods(row_text)
            cs = cases_in(col) or cases_in(row_text)
            if tok.kind == PLAIN:  # a bare cell takes the row's unit
                growth = re.search(r"growth|margin|%", ctx, re.I) and metric.kind != PCT
                kind = (
                    PCT
                    if metric.kind == PCT and tok.value > 1.5
                    else MONEY
                    if metric.kind in (MONEY, PER_SHARE)
                    else metric.kind
                )
                if growth and "%" in ctx:
                    kind = PCT
                scale = (_unit_of(row_text, col) or table_scale or 1.0) if metric.kind == MONEY else None
                tok = Token(**{**tok.__dict__, "kind": kind, "scale": scale if kind == MONEY else None})
            elif tok.kind == MONEY and tok.scale is None and metric.kind == MONEY:
                scale = _unit_of(row_text, col) or table_scale
                tok = Token(**{**tok.__dict__, "scale": scale})
            if cell.strip().strip("*").startswith("(") and tok.kind != PCT:
                tok = Token(**{**tok.__dict__, "negative": True})
            external = _EXTERNAL.search(ctx) or (refs.external.search(ctx) if refs.external else None)
            if external:
                f.metric, f.external = keys[0], True
                f.reason = f"refers to “{external.group(0)}”, which is not in the approved model"
                out.append(f)
                continue
            period = ps[0] if ps and not ps[0].quarter else None
            j = _judge(
                tok,
                keys,
                refs,
                period=period,
                explicit=bool(period) and not _QUARTER.search(ctx) and not _NOT_ANNUAL.search(ctx),
                case=cs[0][2] if cs else "",
                context=ctx,
                window=ctx,
                after="",
                table=True,
            )
            j.start, j.end = off + tok.start, off + tok.end
            out.append(j)
    return out


def scan(text: str, refs: Refs) -> list[Finding]:
    """Every number with a unit in a Markdown text, each judged against the approved stages."""
    out: list[Finding] = []
    block: list[tuple[int, str]] = []
    prose_start = 0
    pos = 0
    caption = ""
    lines = text.splitlines(keepends=True)

    def flush_table() -> None:
        nonlocal block
        if block:
            out.extend(scan_table(block, refs, caption))
            block = []

    for line in lines:
        if _ROW.match(line.rstrip("\n")):
            if not block:
                prose = text[prose_start:pos]
                out.extend(scan_prose(prose, refs, prose_start))
                caption = prose.strip().splitlines()[-1] if prose.strip() else ""
            block.append((pos, line.rstrip("\n")))
            prose_start = pos + len(line)
        else:
            flush_table()
        pos += len(line)
    flush_table()
    out.extend(scan_prose(text[prose_start:], refs, prose_start))
    return sorted(out, key=lambda f: f.start)
