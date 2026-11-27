"""How to export Street data from a terminal, and what an imported export holds or still lacks (pure).

``GUIDE`` is the step-by-step help shown next to every terminal upload (Stage 1 documents, Stage 2 peers,
Stage 5 comps and consensus) and in ``docs/terminal-export.md``: per terminal (Bloomberg first, then Capital
IQ and FactSet), the screens and fields to export. Only screens and fields we are confident of are named;
where a name varies by terminal set-up or version the step says to check it on the terminal (Bloomberg
FLDS <GO>, the Capital IQ Formula Builder, FactSet's formula lookup) rather than guessing one.

``report`` turns a stored snapshot (``erw.services.street.load_terminal``) into two lists for the page:
what was read (which peers, metrics, years, bases, each with its source and date) and what is still
missing, each with a one-line fix. What counts as missing depends on the run: the peers named in Stage 2,
the years of the Stage 4 model, and the valuation methods Stage 5 proposes for the company (a P/B company
needs book value and ROE for its peers, not EV/EBITDA).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from erw.engine import basis as bs


@dataclass(frozen=True)
class Step:
    title: str
    lines: tuple[str, ...]


# ------------------------------------------------------------------ the export guide
GUIDE: dict[str, tuple[Step, ...]] = {
    "Bloomberg": (
        Step(
            "1. Consensus estimates (FY1 to FY3)",
            (
                "Load the company: <TICKER> US Equity <GO>, then EE <GO> (Earnings & Estimates).",
                "Pick the annual view and show Mean, Median, High, Low and # of Estimates for Sales, EBITDA, "
                "EPS and Free Cash Flow. Export with the Excel/Export button (or Actions > Export).",
                "Note the EPS basis the screen states (BEst EPS is Bloomberg's adjusted figure; GAAP EPS "
                "is a "
                "separate line): write 'GAAP' or 'Adjusted' in the template's Basis column, or keep that "
                "line "
                "in the export.",
                "Keep the security line (e.g. 'ADBE US Equity') in the exported sheet: a consensus file that "
                "does not name its company is not read.",
            ),
        ),
        Step(
            "2. Price target and ratings",
            (
                "ANR <GO> (Analyst Recommendations): consensus rating, Buy / Hold / Sell counts, 12-month "
                "target mean, high and low.",
                "Excel: BEST_TARGET_PRICE, BEST_TARGET_HI, BEST_TARGET_LO, BEST_ANALYST_RATING (5 = buy, "
                "1 = sell), TOT_BUY_REC, TOT_HOLD_REC, TOT_SELL_REC on the template's Company sheet.",
            ),
        ),
        Step(
            "3. Peers' forward multiples",
            (
                "RV <GO> (Relative Valuation) on the company, with the Stage 2 peers as the comparison "
                "group. Add columns: Market Cap, EV, P/E and EV/EBITDA on BEst (blended forward or FY1), "
                "EV/Sales, P/B, ROE, BEst sales growth, dividend yield; banks also P/TBV and ROTCE "
                "(check the column names in the RV column picker).",
                "Export the table (Actions > Export to Excel). Every multiple column must say its period "
                "(BF, NTM, FY1, 2027E or LTM): a 'P/E' with no period is left out, because it could be "
                "trailing.",
                "EQS <GO> with the same columns exports the same table if RV is not available.",
            ),
        ),
        Step(
            "4. Quarterly consensus (optional)",
            (
                "EE <GO>, quarterly view: Sales and EPS mean for the next four fiscal quarters.",
                "Put them in the template's FQ1-FQ4 columns and label each in the 'Fiscal quarter' row "
                "(Q1 FY2027 ...). Quarter columns in a raw export are not read: they may be calendar "
                "quarters.",
            ),
        ),
        Step(
            "Or: the Excel template with the Bloomberg add-in",
            (
                "Download the template below. In the lab, fill it with formulas, e.g. "
                '=BDP("ADBE US Equity","BEST_EPS","BEST_FPERIOD_OVERRIDE=1FY") for FY1 EPS, '
                '"BEST_FPERIOD_OVERRIDE=BF" for blended forward (NTM), 2FY / 3FY for later years and 1FQ ... '
                "4FQ for quarters.",
                "Median / high / low / count: the BEST_ field with _MEDIAN, _HI, _LO or _NUMEST "
                "(e.g. BEST_EPS_MEDIAN). Check each name with FLDS <GO> before relying on it.",
                'History: =BDH("ADBE US Equity","BEST_PE_RATIO","-5Y","","BEST_FPERIOD_OVERRIDE=BF",'
                '"Per=W") on the MultipleHistory sheet.',
                "Paste values (Home > Paste > Values) before you leave the lab, so the file opens without "
                "the add-in.",
            ),
        ),
    ),
    "Capital IQ": (
        Step(
            "1. Consensus estimates",
            (
                "Company page > Estimates > Consensus. Choose annual, FY+1 to FY+3, and show Mean, Median, "
                "High, Low and # of Estimates. Export to Excel (the Excel icon).",
                "Capital IQ labels the basis on its rows (EPS Normalized is adjusted; EPS (GAAP) is GAAP): "
                "keep those labels in the export.",
            ),
        ),
        Step(
            "2. Peers",
            (
                "Company page > Comparable Companies (or Screening with the Stage 2 tickers). Add NTM "
                "TEV/EBITDA, NTM TEV/Revenue, NTM P/E, P/BV, return on equity and NTM revenue growth; "
                "banks also P/TBV and return on tangible equity (check the names in the column picker).",
                "Export to Excel. The 'Company Name (Exchange:TICKER)' column is read as the ticker.",
            ),
        ),
        Step(
            "Or: the template with the Capital IQ plug-in",
            (
                '=CIQ("NasdaqGS:ADBE","IQ_EPS_EST",IQ_FY+1) and IQ_REVENUE_EST, IQ_EBITDA_EST, IQ_FCF_EST; '
                "IQ_NTM for the next twelve months, IQ_FQ+1 for quarters. Use the Formula Builder for the "
                "median, high, low and count fields.",
            ),
        ),
    ),
    "FactSet": (
        Step(
            "1. Consensus estimates",
            (
                "Company > Estimates > Consensus (Estimates overview): annual FY1 to FY3, with mean, median, "
                "high, low and number of estimates. Export to Excel.",
                "State the EPS basis (GAAP or adjusted) as FactSet shows it, in the template's Basis column "
                "if the export drops it.",
            ),
        ),
        Step(
            "2. Peers",
            (
                "Company > Comps (Comparables) with the Stage 2 peers: P/E NTM, EV/EBITDA NTM, EV/Sales NTM, "
                "P/B, ROE, sales growth; banks P/TBV and ROTCE. Export to Excel.",
            ),
        ),
        Step(
            "Or: the template with the FactSet add-in",
            (
                '=FDS("ADBE-US","FE_ESTIMATE(EPS,MEAN,ANNUAL,+1,NOW,,,\'\')") and MEDIAN / HIGH / LOW / NEST '
                "in place of MEAN; check each formula with FactSet's formula lookup.",
            ),
        ),
    ),
}

ACCEPTS = (
    "The filled template (any of its sheets), or screens exported as they are: a consensus page (fiscal "
    "years "
    "across, metrics and Mean / Median / High / Low / # Estimates down) or a comps table (one row per "
    "peer, a "
    "ticker or 'Name (Exchange:TICKER)' column, multiples whose headers state the period). .xlsx, .xlsm or "
    ".csv. Each file adds to what is loaded: a peers file does not remove the consensus."
)

SENSITIVE_HEADLINE = ("eps", "ebitda", "operating_income", "net_income")
METRIC_NAMES = {
    "revenue": "revenue",
    "ebitda": "EBITDA",
    "operating_income": "EBIT",
    "net_income": "net income",
    "eps": "EPS",
    "fcf": "FCF",
    "dps": "DPS",
    "capex": "capex",
    "bvps": "BVPS",
    "tbvps": "TBVPS",
    "ffo_ps": "FFO/share",
    "roe": "ROE",
    "gross_margin": "gross margin",
    "operating_margin": "operating margin",
    "ebitda_margin": "EBITDA margin",
    "revenue_growth": "revenue growth",
    "tax_rate": "tax rate",
    "cfo": "CFO",
    "gross_profit": "gross profit",
}
# valuation method -> the peer columns it needs, and what to export for them
METHOD_PEER_NEEDS: dict[str, tuple[tuple[str, str], ...]] = {
    "pe": (("pe_ntm", "forward P/E (P/E BF or NTM)"), ("eps_growth", "EPS growth FY1 to FY2")),
    "ev_ebitda": (("ev_ebitda_ntm", "forward EV/EBITDA"), ("revenue_growth", "forward revenue growth")),
    "ev_sales": (("ev_sales_ntm", "forward EV/Sales"), ("revenue_growth", "forward revenue growth")),
    "ev_ebit": (("ev_ebit_ntm", "forward EV/EBIT"),),
    "ev_fcf": (("ev_fcf_ntm", "forward EV/FCF"),),
    "p_b": (("p_b", "P/B"), ("roe", "ROE"), ("p_tbv", "P/TBV"), ("rotce", "ROTCE")),
    "p_ffo": (("p_ffo_ntm", "forward P/FFO"),),
}


def _fmt_periods(periods: list[str]) -> str:
    return ", ".join(periods)


def report(
    snap: dict[str, Any] | None,
    *,
    stage2_peers: list[str] | None = None,
    model_years: list[str] | None = None,
    methods: list[str] | None = None,
) -> dict[str, list[Any]]:
    """{"read": [line], "missing": [(what, fix)]} for a stored terminal snapshot."""
    read: list[str] = []
    missing: list[tuple[str, str]] = []
    if not snap:
        return {
            "read": [],
            "missing": [
                (
                    "No terminal export loaded",
                    "Export the consensus page and the peer comps (see 'How to export') and upload them "
                    "here.",
                )
            ],
        }
    labels = snap.get("labels") or {}
    # ---- consensus
    ests = [e for e in snap.get("estimates") or [] if isinstance(e, dict)]
    if ests:
        by_metric: dict[str, list[dict[str, Any]]] = {}
        for e in ests:
            by_metric.setdefault(str(e.get("metric")), []).append(e)
        parts = []
        for m, es in by_metric.items():
            periods = sorted({str(e["period"]) for e in es}, key=_period_key)
            bases = sorted({bs.label(str(e.get("basis") or "")) for e in es})
            stats = sorted(
                {st for e in es for st in ("mean", "median", "high", "low", "n") if e.get(st) is not None}
            )
            what = ", ".join(stats) + (f"; {', '.join(bases)}" if bs.is_sensitive(m) else "")
            parts.append(f"{METRIC_NAMES.get(m, m)} {_fmt_periods(periods)} ({what})")
        read.append(f"Consensus, {labels.get('consensus', '')}: " + "; ".join(parts) + ".")
        years = sorted({str(e["period"]) for e in ests if str(e["period"]).startswith("FY")}, key=_period_key)
        quarters = sorted(
            {str(e["period"]) for e in ests if str(e["period"]).startswith("Q")}, key=_period_key
        )
        if model_years:
            fc = [y for y in model_years if y not in years]
            if fc:
                missing.append(
                    (
                        f"No consensus for {', '.join(fc)} (the model's forecast years)",
                        "Add those fiscal years (FY1-FY3 on the screen, or the template's Fiscal year row).",
                    )
                )
        for m in ("revenue", "eps"):
            if m not in by_metric:
                missing.append(
                    (
                        f"No consensus {METRIC_NAMES[m]}",
                        f"Add {'Sales' if m == 'revenue' else 'EPS'} to the export (EE <GO> on Bloomberg).",
                    )
                )
        for m in SENSITIVE_HEADLINE:
            es = by_metric.get(m) or []
            if es and all(not e.get("basis") for e in es):
                missing.append(
                    (
                        f"Consensus {METRIC_NAMES[m]} has no GAAP / adjusted basis",
                        "Write GAAP or Adjusted in the template's Basis column (or keep the screen's label, "
                        "e.g. 'EPS Adj'): until then it is shown but not compared with the model.",
                    )
                )
        if not any(e.get("median") is not None or e.get("high") is not None for e in ests):
            missing.append(
                (
                    "Only the mean: no median, high, low or number of estimates",
                    "Show Median, High, Low and # of Estimates on the consensus screen before exporting "
                    "(they "
                    "show how far apart the Street is).",
                )
            )
        if not quarters:
            missing.append(
                (
                    "No quarterly consensus",
                    "Optional: the next four fiscal quarters in the template's FQ1-FQ4 columns.",
                )
            )
        else:
            read.append(f"Quarterly consensus: {', '.join(quarters)}.")
    else:
        missing.append(
            (
                "No consensus estimates",
                "Export the consensus page (Bloomberg EE <GO>, Capital IQ Estimates > Consensus, FactSet "
                "Estimates) and upload it.",
            )
        )
    # ---- company data
    company = snap.get("company") or {}
    target = company.get("target_price_mean") or company.get("target_price_median")
    if target:
        stat = "mean" if company.get("target_price_mean") else "median"
        rng = (
            f", range ${company['target_price_low']:,.2f}-${company['target_price_high']:,.2f}"
            if company.get("target_price_low") and company.get("target_price_high")
            else ""
        )
        n = f", {int(company['n_analysts'])} analysts" if company.get("n_analysts") else ""
        read.append(f"Street target ({stat}) ${target:,.2f}{rng}{n}, {labels.get('company', '')}.")
    else:
        missing.append(
            (
                "No Street price target",
                "Add the target mean, high and low (Bloomberg ANR <GO>) to the Company sheet.",
            )
        )
    ratings = [(k, company.get(f"rating_{k.lower()}")) for k in ("Buy", "Hold", "Sell")]
    if any(isinstance(v, int | float) for _k, v in ratings):
        read.append(
            "Ratings: " + ", ".join(f"{int(v)} {k}" for k, v in ratings if isinstance(v, int | float)) + "."
        )
    elif target:
        missing.append(
            (
                "No rating split",
                "Add the Buy / Hold / Sell counts (TOT_BUY_REC ... or ANR <GO>) to the Company sheet.",
            )
        )
    if company.get("beta_adjusted") is not None:
        read.append(
            f"Beta {company['beta_adjusted']:.2f} ({company.get('beta_basis') or 'basis not stated'})."
        )
    # ---- peers
    peers = [p for p in snap.get("peers") or [] if isinstance(p, dict)]
    cols = snap.get("peer_columns") or {}
    peer_periods: dict[str, str] = snap.get("peer_periods") or {}
    if peers:
        own = str(snap.get("ticker") or "").upper()
        tickers = [str(p.get("ticker")) for p in peers if str(p.get("ticker")).upper() != own]
        have = sorted(
            {k for p in peers for k, v in p.items() if isinstance(v, int | float) and k not in ("ticker",)}
        )
        shown = [
            f"{k}{' (' + peer_periods[k] + ')' if peer_periods.get(k) else ''}"
            for k in have
            if k in cols or k.endswith(("_ntm", "_fy1", "_fy2")) or k in ("p_b", "p_tbv", "roe", "rotce")
        ]
        read.append(
            f"Peers, {labels.get('peers', '')}: {', '.join(tickers)}; columns: {', '.join(shown[:16])}."
        )
        if stage2_peers:
            s2 = {t.upper() for t in stage2_peers}
            absent = sorted(s2 - set(tickers))
            extra = sorted(set(tickers) - s2 - {str(snap.get("ticker") or "")})
            if absent:
                missing.append(
                    (
                        f"Stage 2 peers not in the export: {', '.join(absent)}",
                        "Add them to the RV / comps screen's comparison group and export again.",
                    )
                )
            if extra:
                read.append(
                    f"Not Stage 2 peers (shown, flagged): {', '.join(extra)}. Add them in Stage 2 if "
                    "they belong."
                )
        for m in methods or []:
            for col, what in METHOD_PEER_NEEDS.get(m, ()):
                have_n = sum(1 for p in peers if isinstance(p.get(col), int | float))
                if have_n == 0:
                    missing.append(
                        (
                            f"No peer {what} (used by the {m.replace('_', '/').upper()} method)",
                            f"Add a column with the peers' {what} to the comps export; its header must "
                            "name the period (NTM / BF / FY1) where it is an estimate.",
                        )
                    )
    else:
        missing.append(
            (
                "No peer table",
                "Export RV <GO> (Bloomberg), Comparable Companies (Capital IQ) or Comps (FactSet) for "
                "the Stage 2 "
                "peers and upload it.",
            )
        )
    for u in snap.get("unread") or []:
        missing.append(("Not read: " + str(u).split(":")[0], str(u).split(":", 1)[-1].strip()))
    if not snap.get("history"):
        missing.append(
            (
                "No multiple history",
                "Optional: weekly forward P/E or EV/EBITDA for 5 years (BDH with BEST_PE_RATIO) on the "
                "MultipleHistory sheet, for the bands around the target multiple.",
            )
        )
    return {"read": read, "missing": missing}


def _period_key(p: str) -> tuple[int, int]:
    import re

    m = re.search(r"(?:Q([1-4])\s*)?FY\s*(\d{4})", p)
    if not m:
        return (0, 0) if p == "NTM" else (9999, 0)
    return (int(m.group(2)), int(m.group(1) or 5))
