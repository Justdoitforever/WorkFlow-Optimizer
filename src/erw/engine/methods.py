"""Which valuation method fits a company: primary method, cross-checks and exclusions, each with a reason.

Brokers set price targets from a multiple that suits the business model and use a DCF as a cross-check.
This module recognises the business model from the SEC SIC code, the Stage 2 industry pack and the
reported numbers (losses, growth, segments, margins vs history), and says what applies and what does not:

* banks: P/B against ROE (justified P/B), residual income as a cross-check; EV multiples and an unlevered
  DCF excluded (debt is a bank's raw material, not its financing);
* insurers: P/B against ROE, P/E cross-check; EV and unlevered DCF excluded;
* broker-dealers and asset managers: P/E, P/B cross-check;
* REITs: P/FFO, with NAV (cap rate) as a cross-check; P/E excluded (real-estate depreciation);
* loss-making companies: EV/Sales (if growing) or EV/EBITDA; P/E excluded;
* software with valuation stages in the industry library (``software_stage``): by growth and profitability
  stage, as software analysts value it: not yet profitable -> EV/NTM revenue against growth plus a SaaS DCF;
  scaled and profitable -> EV/FCF, P/E on non-GAAP EPS and a DCF; each with price-target weights;
* other high-growth software and internet: EV/Sales with the Rule of 40, EV/FCF cross-check;
* other mature software and internet: P/E, EV/FCF cross-check;
* semiconductors and other cyclicals: P/E or EV/EBITDA on mid-cycle earnings (flagged when margins sit
  well above their own history);
* utilities, retail, staples, pharma, everything else: P/E, EV/EBITDA cross-check;
* several reportable segments: sum-of-the-parts as an extra cross-check.

A DCF is a cross-check everywhere it applies. Pure: no I/O. The Stage 5 agent proposes the result; the
analyst can override the primary method on the page.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# key -> (label, basis: "equity" per share | "ev" enterprise value | "intrinsic", forward metric)
METHODS: dict[str, tuple[str, str, str]] = {
    "pe": ("P/E on forward EPS", "equity", "eps"),
    "ev_ebitda": ("EV/EBITDA", "ev", "ebitda"),
    "ev_ebit": ("EV/EBIT", "ev", "ebit"),
    "ev_sales": ("EV/Sales", "ev", "revenue"),
    "ev_fcf": ("EV/FCF (unlevered)", "ev", "fcf"),
    "p_b": ("P/B against ROE", "equity", "bvps"),
    "p_tbv": ("P/TBV against ROTCE", "equity", "tbvps"),
    "p_ffo": ("P/FFO", "equity", "ffops"),
    "dcf": ("DCF (cross-check)", "intrinsic", ""),
    "residual_income": ("Residual income", "intrinsic", ""),
    "nav": ("NAV (cap rate on NOI)", "intrinsic", ""),
    "sotp": ("Sum of the parts", "intrinsic", ""),
}
MULTIPLE_METHODS = tuple(k for k, v in METHODS.items() if v[1] != "intrinsic")
HIGH_GROWTH = 0.15  # revenue growth above this counts as high growth
PEAK_MARGIN_GAP = 0.25  # operating margin 25% above its own history average: earnings look peak-cycle

BANK_SIC = ("6021", "6022", "6029", "6035", "6036", "6712", "6111", "6141", "6153", "6159", "6162")
INSURER_SIC = ("6311", "6321", "6324", "6331", "6351", "6361", "6399")
BROKER_SIC = ("6211", "6282", "6199", "6200", "6221")
REIT_SIC = ("6798",)
SOFTWARE_SIC = ("7370", "7371", "7372", "7373", "7374", "7375")
SEMI_SIC = ("3674", "3672", "3577", "3576", "3559")
CYCLICAL_SIC = (
    "10",
    "12",
    "13",
    "14",
    "1531",
    "26",
    "281",
    "282",
    "286",
    "287",
    "289",
    "2911",
    "33",
    "351",
    "352",
    "353",
    "354",
    "355",
    "356",
    "371",
    "3711",
    "3713",
    "3714",
    "4512",
    "4522",
    "4011",
    "4213",
    "4412",
)
UTILITY_SIC = ("491", "492", "493", "494", "4955", "4961", "4991")
RETAIL_STAPLES_SIC = ("20", "21", "53", "54", "56", "57", "58", "59", "2844")
PHARMA_SIC = ("2833", "2834", "2835", "2836", "8731")

PACK_PROFILE = {
    "banks": "bank",
    "reits": "reit",
    "software_saas": "software",
    "internet_platforms": "software",
    "semis_accelerated_compute": "semis",
    "oil_gas_ep": "cyclical",
    "autos": "cyclical",
    "retail": "retail",
    "pharma_biotech": "pharma",
}


@dataclass
class Facts:
    """What the selector looks at. Money in $ millions; growth as fractions."""

    sic: str = ""
    sic_description: str = ""
    pack_id: str = ""
    revenue: float | None = None
    net_income: float | None = None
    operating_income: float | None = None
    da: float | None = None
    fwd_net_income: float | None = None  # first forecast year
    revenue_growth: float | None = None  # latest reported or first forecast year
    fcf_margin: float | None = None
    history_operating_margins: list[float] = field(default_factory=list)
    segments: list[str] = field(default_factory=list)  # reportable operating segments (not products)
    dividends: float | None = None
    bank_template: bool = False  # the Stage 4 forecast is the bank template (tangible book, ROTCE)


@dataclass
class Choice:
    profile: str
    label: str
    primary: dict[str, str]
    cross_checks: list[dict[str, str]]
    excluded: list[dict[str, str]]
    signals: list[str]
    industry_inputs: list[dict[str, str]]
    rule_of_40: dict[str, Any] | None = None
    segments: list[str] = field(default_factory=list)
    stage: dict[str, Any] | None = None  # software_stage(): growth / profitability stage, weights, why
    # the industry's rule for the general DCF's terminal value (normalise margins over the cycle), from the
    # industry library; None = the forecast's own terminal year unless its earnings are too thin to value
    terminal_value: dict[str, Any] | None = None
    # the industry the model guide is shown for ({module, how}): erw.engine.model_guide
    industry: dict[str, str] | None = None

    def as_dict(self) -> dict[str, Any]:
        out = {
            "profile": self.profile,
            "label": self.label,
            "primary": self.primary,
            "cross_checks": self.cross_checks,
            "excluded": self.excluded,
            "signals": self.signals,
            "industry_inputs": self.industry_inputs,
        }
        if self.segments:
            out["segments"] = self.segments
        if self.rule_of_40 is not None:
            out["rule_of_40"] = self.rule_of_40
        if self.stage is not None:
            out["stage"] = self.stage
        if self.terminal_value:
            out["terminal_value"] = self.terminal_value
        if self.industry:
            out["industry"] = self.industry
        return out


def _m(key: str, reason: str) -> dict[str, str]:
    return {"method": key, "label": METHODS[key][0], "reason": reason}


def _starts(sic: str, prefixes: tuple[str, ...]) -> bool:
    return bool(sic) and any(sic.startswith(p) for p in prefixes)


def sic_code(text: Any) -> str:
    """'7372 Services-Prepackaged Software' -> '7372'."""
    s = str(text or "").strip()
    return s.split()[0] if s and s.split()[0].isdigit() else ""


def facts_from(business: dict[str, Any] | None, forecast: dict[str, Any] | None) -> Facts:
    """Facts from the Stage 2 payload (SIC, pack, segments) and the Stage 4 forecast (base year, growth)."""
    business = business or {}
    forecast = forecast or {}
    bmap = business.get("business_map") or {}
    sic_text = str(bmap.get("industry_sic") or business.get("industry_sic") or "")
    base = (forecast.get("schedules") or {}).get("base") or {}
    f = Facts(
        sic=sic_code(sic_text),
        sic_description=" ".join(sic_text.split()[1:]) if sic_code(sic_text) else sic_text,
        pack_id=str(business.get("industry_pack_id") or ""),
        revenue=_n(base.get("revenue")),
        net_income=_n(base.get("net_income")),
        operating_income=_n(base.get("operating_income")),
        da=_n(base.get("da")),
        dividends=_n(base.get("dividends")),
        bank_template=base.get("template") == "bank",
    )
    base_case = (forecast.get("statements") or {}).get("base") or {}
    if base_case and "income_statement" not in base_case:  # older per-year forecast
        rows = [r for r in base_case.values() if isinstance(r, dict) and _n(r.get("revenue")) is not None]
        base_case = {
            "income_statement": {
                "revenue": [None, *[r.get("revenue") for r in rows]],
                "net_income": [None, *[r.get("net_income") for r in rows]],
            },
            "unlevered_fcf": [None, *[r.get("fcf") for r in rows]],
        }
        if len(rows) > 1 and _n(rows[0].get("revenue")):
            f.revenue_growth = float(rows[1]["revenue"]) / float(rows[0]["revenue"]) - 1
    inc = base_case.get("income_statement") or {}
    rev = inc.get("revenue") or []
    ni = inc.get("net_income") or []
    if len(ni) > 1:
        f.fwd_net_income = _n(ni[1])
    if len(rev) > 1 and _n(rev[0]) and _n(rev[1]) is not None:
        f.revenue_growth = float(rev[1]) / float(rev[0]) - 1
    fcf = base_case.get("unlevered_fcf") or []
    if len(fcf) > 1 and len(rev) > 1 and _n(rev[1]) and _n(fcf[1]) is not None:
        f.fcf_margin = float(fcf[1]) / float(rev[1])
    if f.revenue_growth is None:
        g = [
            v
            for a in forecast.get("assumptions") or []
            if a.get("case") == "base" and a.get("driver") == "revenue_growth"
            for v in (a.get("values") or {}).values()
            if isinstance(v, int | float)
        ]
        f.revenue_growth = float(g[0]) if g else None
    for s in base.get("segments") or []:
        if ".segment." in str(s.get("line_id", "")):
            f.segments.append(str(s.get("label") or s.get("line_id")))
    hist = forecast.get("history_margins") or business.get("history_margins") or []
    f.history_operating_margins = [float(x) for x in hist if isinstance(x, int | float)]
    return f


def _n(v: Any) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def profile_of(f: Facts) -> str:
    """bank | insurer | broker | reit | software | semis | cyclical | utility | retail | pharma | general."""
    sic = f.sic
    if _starts(sic, BANK_SIC):
        return "bank"
    if _starts(sic, INSURER_SIC):
        return "insurer"
    if _starts(sic, REIT_SIC):
        return "reit"
    if _starts(sic, BROKER_SIC):
        return "broker"
    if _starts(sic, SOFTWARE_SIC):
        return "software"
    if _starts(sic, SEMI_SIC):
        return "semis"
    if _starts(sic, UTILITY_SIC):
        return "utility"
    if _starts(sic, PHARMA_SIC):
        return "pharma"
    if _starts(sic, CYCLICAL_SIC):
        return "cyclical"
    if _starts(sic, RETAIL_STAPLES_SIC):
        return "retail"
    return PACK_PROFILE.get(f.pack_id, "general")


STAGE_LABELS = {
    "ev_sales": "EV/NTM revenue, against growth",
    "ev_fcf": "EV/NTM FCF",
    "pe": "P/E on non-GAAP EPS",
    "dcf": "DCF (SBC as a cost)",
}


def _stage_module(f: Facts) -> tuple[str, dict[str, Any]]:
    from erw.ingest import industry_library as il

    by_sic = il.module_for_sic(f.sic)
    for mid in (f.pack_id, by_sic.id if by_sic else ""):
        st = il.valuation_stages(mid)
        if st.get("stages"):
            return mid, st
    return "", {}


def software_stage(f: Facts) -> dict[str, Any] | None:
    """The growth and profitability stage of a software company whose industry module lists valuation
    stages: {id, label, module, profitable, high_growth, primary, weights, cross, earnings_basis, fcf_basis,
    reason}. None when no module covers the company or the base year has no operating result."""
    mid, cfg = _stage_module(f)
    if not cfg:
        return None
    oi = f.operating_income if f.operating_income is not None else f.net_income
    if oi is None:
        return None
    profitable = oi > 0
    hg_cut = float(cfg.get("high_growth") or HIGH_GROWTH)
    high = (f.revenue_growth or 0.0) >= hg_cut
    st = next((s for s in cfg["stages"] if bool(s.get("profitable")) == profitable), None)
    if st is None:
        return None
    label = str(st.get("label") or st["id"])
    if not high and st.get("label_slow"):
        label = str(st["label_slow"])
    cross = [str(c) for c in st.get("cross") or []]
    if high:
        cross += [str(c) for c in st.get("cross_high_growth") or [] if c not in cross]
    margin = f"GAAP operating margin {oi / f.revenue:.1%}" if f.revenue else "GAAP operating result"
    growth = f"revenue growth {f.revenue_growth:+.1%}" if f.revenue_growth is not None else "growth n/a"
    weights = {str(k): float(v) for k, v in (st.get("weights") or {}).items()}
    return {
        "id": st["id"],
        "label": label,
        "module": mid,
        "profitable": profitable,
        "high_growth": high,
        "primary": str(st["primary"]),
        "weights": weights,
        "cross": cross,
        "earnings_basis": str(st.get("earnings_basis") or ""),
        "fcf_basis": str(st.get("fcf_basis") or ""),
        "reason": f"{label} ({growth}, {margin}): "
        + " + ".join(f"{STAGE_LABELS.get(k, METHODS[k][0])} {w:.0%}" for k, w in weights.items())
        + ". "
        + str(st.get("why") or ""),
    }


def _staged(f: Facts, stage: dict[str, Any], signals: list[str]) -> Choice:
    """The software choice for a stage: primary, weighted cross-checks (DCF included) and the rest."""
    prim = stage["primary"]
    primary = {**_m(prim, stage["reason"]), "label": STAGE_LABELS.get(prim, METHODS[prim][0])}
    cross = [
        {
            **_m(k, f"Weighted {w:.0%} in the price target."),
            "label": STAGE_LABELS.get(k, METHODS[k][0]),
        }
        for k, w in stage["weights"].items()
        if k != prim
    ]
    for k in stage["cross"]:
        if k != prim and k not in stage["weights"]:
            cross.append({**_m(k, "Cross-check, not weighted."), "label": STAGE_LABELS.get(k, METHODS[k][0])})
    excluded = []
    if not stage["profitable"]:
        excluded.append(_m("pe", "P/E does not apply: no GAAP operating profit in the base year."))
    r40 = rule_of_40(f.revenue_growth, f.fcf_margin)
    if r40:
        signals.append(f"Rule of 40: {r40['score']:.0%}")
    signals.append(f"Stage: {stage['label']}")
    label = f"Software: {stage['label'].lower()}"
    return Choice("software", label, primary, cross, excluded, signals, [], r40, list(f.segments), stage)


def terminal_rule(f: Facts) -> dict[str, Any] | None:
    """The industry library's terminal-value rule for this company (its module by SIC, else its Stage 2
    pack, else its valuation profile), or None."""
    from erw.ingest import industry_library as il

    by_sic = il.module_for_sic(f.sic) if f.sic else None
    for mid in (by_sic.id if by_sic else "", f.pack_id):
        rule = il.terminal_value(mid) if mid else {}
        if rule:
            return rule
    return il.terminal_value(None, profile_of(f)) or None


def choose(f: Facts) -> Choice:
    """The method choice (``_choose``) with the industry's terminal-value rule attached."""
    from erw.engine import model_guide

    c = _choose(f)
    module, how = model_guide.module_of(
        {"industry_pack_id": f.pack_id, "industry_sic": f"{f.sic} {f.sic_description}".strip()}
    )
    if module:
        c.industry = {"module": module, "how": how}
    if applies(c.as_dict(), "dcf"):
        c.terminal_value = terminal_rule(f)
        if c.terminal_value:
            c.signals.append("Terminal value on mid-cycle margins: " + str(c.terminal_value.get("why", "")))
    return c


def _choose(f: Facts) -> Choice:
    """Primary method, cross-checks and exclusions for one company, each with a reason."""
    prof = profile_of(f)
    signals: list[str] = []
    excluded: list[dict[str, str]] = []
    cross: list[dict[str, str]] = []
    inputs: list[dict[str, str]] = []
    r40: dict[str, Any] | None = None
    g = f.revenue_growth
    loss = (f.net_income is not None and f.net_income <= 0) and (
        f.fwd_net_income is None or f.fwd_net_income <= 0
    )
    ebitda = (f.operating_income or 0.0) + (f.da or 0.0) if f.operating_income is not None else None
    if f.sic:
        signals.append(f"SIC {f.sic} {f.sic_description}".strip())
    if f.pack_id:
        signals.append(f"Industry pack: {f.pack_id}")
    if g is not None:
        signals.append(f"Revenue growth {g:+.1%}")
    if loss:
        signals.append("Loss-making in the base year and the first forecast year")

    peak = False
    if f.history_operating_margins and f.revenue and f.operating_income is not None:
        avg = sum(f.history_operating_margins) / len(f.history_operating_margins)
        now = f.operating_income / f.revenue
        if avg > 0 and now > avg * (1 + PEAK_MARGIN_GAP):
            peak = True
            signals.append(f"Operating margin {now:.1%} vs {avg:.1%} average: earnings look above mid-cycle")

    stage = software_stage(f) if prof == "software" else None
    if stage is not None:
        ch = _staged(f, stage, signals)
        if len(f.segments) >= 2:
            ch.cross_checks.append(
                _m(
                    "sotp",
                    f"{len(f.segments)} reportable segments ({', '.join(f.segments[:4])}): value each "
                    "on its own multiple.",
                )
            )
        return ch

    no_ev = "Enterprise value does not apply: debt and deposits are this business's raw material."
    no_dcf = "An unlevered DCF does not apply: operating and financing cash flows cannot be separated."
    if prof == "bank":
        label = "Bank"
        primary = _m(
            "p_b", "Banks trade on book value; the justified P/B is (ROE - g) / (cost of equity - g)."
        )
        if f.bank_template:
            # the bank forecast carries tangible book and ROTCE: price tangible book, as brokers quote banks
            primary = _m(
                "p_tbv",
                "Banks trade on tangible book value; the justified P/TBV is (ROTCE - g) / "
                "(cost of equity - g), with ROTCE from the bank forecast.",
            )
            cross.append(_m("p_b", "P/B against ROE: the same test on reported book, goodwill included."))
        cross += [
            _m("residual_income", "Values the excess of ROE over the cost of equity on book value."),
            _m("pe", "Forward P/E as a market cross-check."),
        ]
        excluded += [_m("ev_ebitda", no_ev), _m("ev_sales", no_ev), _m("dcf", no_dcf)]
        inputs += [
            {
                "key": "cet1_ratio",
                "label": "CET1 ratio",
                "unit": "%",
                "why": "Excess capital above target can be valued separately or returned.",
            },
            {
                "key": "cet1_target",
                "label": "CET1 target (management target, or requirement plus buffer)",
                "unit": "%",
                "why": "Capital above this ratio is excess: valued at face value, not at the P/B multiple.",
            },
            {
                "key": "rwa",
                "label": "Risk-weighted assets ($M)",
                "unit": "$M",
                "why": "Turns the CET1 gap to target into dollars of excess or missing capital.",
            },
            {
                "key": "tangible_book",
                "label": "Tangible book value ($M)",
                "unit": "$M",
                "why": "Brokers often quote P/TBV for banks with large goodwill.",
            },
        ]
    elif prof == "insurer":
        label = "Insurer"
        primary = _m("p_b", "Insurers trade on book value against their sustainable ROE.")
        cross += [
            _m("pe", "Forward operating EPS as a cross-check."),
            _m("residual_income", "Excess return on book value."),
        ]
        excluded += [_m("ev_ebitda", no_ev), _m("dcf", no_dcf)]
        inputs += [
            {
                "key": "book_ex_aoci",
                "label": "Book value excluding AOCI ($M)",
                "unit": "$M",
                "why": "Unrealised bond gains and losses swing reported book value.",
            },
            {
                "key": "reserve_development",
                "label": "Prior-year reserve development ($M)",
                "unit": "$M",
                "why": "Reserve releases flatter earnings; strip them for an underlying ROE.",
            },
        ]
    elif prof == "broker":
        label = "Broker-dealer / asset manager"
        primary = _m("pe", "Capital-markets and asset-management earnings are valued on forward P/E.")
        cross += [_m("p_b", "Book value against ROE for the balance-sheet-heavy part.")]
        excluded += [_m("ev_ebitda", no_ev), _m("dcf", no_dcf)]
    elif prof == "reit":
        label = "REIT"
        primary = _m(
            "p_ffo",
            "REITs are valued on funds from operations: earnings add back real-estate "
            "depreciation, which overstates the wear on property.",
        )
        cross += [
            _m("nav", "Net asset value: forward NOI capitalised at a market cap rate, less net debt."),
            _m("dcf", "DCF on cash flows as a further cross-check."),
        ]
        excluded += [_m("pe", "P/E does not apply: real-estate depreciation distorts REIT earnings.")]
        inputs += [
            {
                "key": "cap_rate",
                "label": "Market cap rate",
                "unit": "%",
                "why": "Capitalises net operating income into property value for NAV.",
            },
            {
                "key": "gains_on_sale",
                "label": "Gains on property sales ($M, removed from FFO)",
                "unit": "$M",
                "why": "FFO (NAREIT) excludes gains on sale.",
            },
        ]
    elif loss:
        label = "Loss-making"
        if (g or 0) >= HIGH_GROWTH or ebitda is None or ebitda <= 0:
            primary = _m(
                "ev_sales",
                "No earnings yet: value revenue, the usual approach for growth companies before profits.",
            )
        else:
            primary = _m("ev_ebitda", "Net loss but positive EBITDA: value the operating earnings.")
        cross += [_m("dcf", "The DCF captures the path to profitability.")]
        excluded += [_m("pe", "P/E does not apply: losses in the base and first forecast year.")]
    elif prof == "software":
        r40 = rule_of_40(g, f.fcf_margin)
        if (g or 0) >= HIGH_GROWTH:
            label = "High-growth software / internet"
            primary = _m(
                "ev_sales", "High growth: EV/Sales, read against the Rule of 40 (growth + FCF margin)."
            )
            cross += [
                _m("ev_fcf", "EV/FCF as profitability catches up."),
                _m("dcf", "The DCF tests the growth and margin path."),
            ]
        else:
            label = "Mature software / internet"
            primary = _m("pe", "Profitable, moderate growth: brokers value mature software on forward P/E.")
            cross += [
                _m(
                    "ev_fcf",
                    "EV/FCF: software's cash conversion differs from GAAP earnings (SBC, deferred revenue).",
                ),
                _m("dcf", "DCF cross-check."),
            ]
            if r40:
                signals.append(f"Rule of 40: {r40['score']:.0%}")
    elif prof == "semis":
        label = "Semiconductors (cyclical)"
        why = "on mid-cycle EPS" if peak else "on forward EPS (check it is not peak-cycle)"
        primary = _m("pe", f"Semis are valued on P/E {why}.")
        cross += [
            _m("ev_ebitda", "EV/EBITDA as a capital-structure-neutral check."),
            _m("dcf", "DCF cross-check."),
        ]
    elif prof == "cyclical":
        label = "Cyclical"
        primary = _m(
            "ev_ebitda",
            "Cyclicals are valued on EV/EBITDA"
            + (
                " on mid-cycle EBITDA."
                if peak
                else ", applied to mid-cycle rather than peak or trough EBITDA."
            ),
        )
        cross += [_m("pe", "Forward P/E as a cross-check."), _m("dcf", "DCF cross-check.")]
    elif prof == "utility":
        label = "Utility"
        primary = _m("pe", "Regulated utilities trade on forward P/E against their rate-base growth.")
        cross += [_m("ev_ebitda", "EV/EBITDA cross-check."), _m("dcf", "DCF cross-check.")]
    else:
        label = {"retail": "Retail / consumer", "pharma": "Pharma"}.get(prof, "General")
        primary = _m("pe", "Profitable company: forward P/E is the Street's default target multiple.")
        cross += [_m("ev_ebitda", "EV/EBITDA cross-check."), _m("dcf", "DCF cross-check.")]
    if len(f.segments) >= 2 and prof not in ("bank", "insurer", "reit"):
        cross.append(
            _m(
                "sotp",
                f"{len(f.segments)} reportable segments ({', '.join(f.segments[:4])}): value each "
                "on its own multiple.",
            )
        )
    return Choice(prof, label, primary, cross, excluded, signals, inputs, r40, list(f.segments))


def rule_of_40(growth: float | None, fcf_margin: float | None) -> dict[str, Any] | None:
    if growth is None or fcf_margin is None:
        return None
    score = growth + fcf_margin
    return {"growth": growth, "fcf_margin": fcf_margin, "score": score, "passes": score >= 0.40}


def applies(choice: dict[str, Any] | None, method: str) -> bool:
    """False when the stored choice excludes ``method`` (e.g. DCF for a bank)."""
    return method not in {e.get("method") for e in (choice or {}).get("excluded") or []}
