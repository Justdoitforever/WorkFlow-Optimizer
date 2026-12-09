"""Terminal-export template (Bloomberg, Capital IQ or FactSet) and its validated import.

The analyst fills ``docs/templates/terminal_export_template.xlsx`` in the school lab (formulas or paste
values) and uploads it on the Stage 5 page. Nothing is called from here: the file is read, checked and
kept locally (``data/street/terminal_<TICKER>.json``, outside git, because the data is licensed).

Sheets (names and headers are what the reader looks for; extra columns and sheets are ignored):

* ``Company`` (Field | Value): ticker, source, as-of date, price, beta, credit ratings, bond yield, Street
  price target. One row per field.
* ``Consensus`` (Metric | NTM | FY1 | FY2 | FY3, with a "Fiscal year" row naming FY1-FY3): revenue,
  EBITDA, EBIT, net income, EPS, FCF, DPS, capex. $ millions, per share in $.
* ``Peers``: one row per peer (the company itself may be the first row): price, market cap, EV, NTM and
  FY1/FY2 estimates, book value, ROE, net debt, forward multiples (computed when left blank).
* ``MultipleHistory``: Date | Ticker | P/E NTM | EV/EBITDA NTM | EV/Sales NTM | P/B | P/FFO NTM | EV/FCF NTM,
  weekly or monthly, any number of years.

Every imported number keeps the file's source ("Bloomberg", "Capital IQ" or "FactSet") and as-of date.
``parse`` returns errors (the file is refused) and warnings (imported, but check).
"""

from __future__ import annotations

import io
import re
from datetime import date, datetime
from typing import Any

SOURCES = ("Bloomberg", "Capital IQ", "FactSet")

# Company sheet: key -> (label, unit, Bloomberg, Capital IQ, FactSet)
COMPANY_FIELDS: list[tuple[str, str, str, str, str, str]] = [
    (
        "ticker",
        "Ticker (US listing)",
        "text",
        '=BDP("NVDA US Equity","TICKER")',
        "Company ticker",
        "FDS code",
    ),
    (
        "source",
        "Source (Bloomberg / Capital IQ / FactSet)",
        "text",
        "type Bloomberg",
        "type Capital IQ",
        "type FactSet",
    ),
    (
        "as_of",
        "As-of date (yyyy-mm-dd)",
        "date",
        "date you pulled the data",
        "date you pulled the data",
        "date you pulled the data",
    ),
    ("currency", "Currency", "text", "CRNCY", "IQ_TRADING_CURRENCY", "P_CURRENCY"),
    ("price", "Share price", "$", "PX_LAST", "IQ_LASTSALEPRICE", "P_PRICE"),
    (
        "shares_out",
        "Shares outstanding (millions)",
        "m",
        "EQY_SH_OUT",
        "IQ_SHARESOUTSTANDING",
        "FF_COM_SHS_OUT",
    ),
    ("market_cap", "Market cap ($ millions)", "$m", "CUR_MKT_CAP", "IQ_MARKETCAP", "FF_MKT_VAL"),
    ("enterprise_value", "Enterprise value ($ millions)", "$m", "CURR_ENTP_VAL", "IQ_TEV", "FF_ENTRPR_VAL"),
    (
        "beta_adjusted",
        "Beta, adjusted",
        "x",
        "EQY_BETA (2Y weekly vs SPX by default)",
        "IQ_BETA_2YR (or IQ_BETA_5YR)",
        "P_BETA_ADJ (Beta screen)",
    ),
    ("beta_raw", "Beta, raw", "x", "EQY_BETA_RAW_OVERRIDABLE", "-", "P_BETA_RAW"),
    (
        "beta_basis",
        "Beta basis (e.g. 2Y weekly vs S&P 500)",
        "text",
        "BETA settings on the BETA <GO> page",
        "as chosen",
        "as chosen",
    ),
    (
        "rating_sp",
        "S&P long-term issuer rating",
        "text",
        "RTG_SP_LT_LC_ISSUER_CREDIT",
        "IQ_SP_ISSUER_RATING",
        "Ratings screen",
    ),
    (
        "rating_moodys",
        "Moody's long-term rating",
        "text",
        "RTG_MOODY_LONG_TERM",
        "IQ_MOODYS_ISSUER_RATING",
        "Ratings screen",
    ),
    (
        "bond_yield",
        "Yield to maturity of a representative senior bond (%)",
        "%",
        "YAS_BOND_YLD on the bond (DDIS <GO> lists bonds)",
        "Fixed income > bond > YTM",
        "Fixed income screen",
    ),
    ("bond_description", "That bond (coupon, maturity)", "text", "SECURITY_DES", "bond name", "bond name"),
    (
        "target_price_mean",
        "Street target price, mean",
        "$",
        "BEST_TARGET_PRICE",
        "IQ_PRICE_TARGET",
        "FE_ESTIMATE(PRICE_TGT,MEAN,...)",
    ),
    ("target_price_high", "Street target price, high", "$", "BEST_TARGET_HI", "IQ_HIGH_PRICE_TARGET", "HIGH"),
    ("target_price_low", "Street target price, low", "$", "BEST_TARGET_LO", "IQ_LOW_PRICE_TARGET", "LOW"),
    (
        "n_analysts",
        "Number of analysts (target price)",
        "n",
        "BEST_ANALYST_RATING count / ANR <GO>",
        "IQ_PRICE_TARGET_NUM",
        "number of estimates",
    ),
    (
        "target_price_median",
        "Street target price, median (optional)",
        "$",
        "median on ANR <GO> (check the field name with FLDS)",
        "median target on Estimates > Consensus",
        "PRICE_TGT, MEDIAN",
    ),
    (
        "rating_buy",
        "Number of Buy ratings",
        "n",
        "TOT_BUY_REC (or count on ANR <GO>)",
        "Broker recommendations",
        "Recommendations",
    ),  # noqa: E501
    (
        "rating_hold",
        "Number of Hold ratings",
        "n",
        "TOT_HOLD_REC",
        "Broker recommendations",
        "Recommendations",
    ),
    (
        "rating_sell",
        "Number of Sell ratings",
        "n",
        "TOT_SELL_REC",
        "Broker recommendations",
        "Recommendations",
    ),
    (
        "rating_score",
        "Average rating (state the scale in the next row)",
        "x",
        "BEST_ANALYST_RATING (Bloomberg: 5 = buy, 1 = sell)",
        "average broker recommendation (Capital IQ: 1 = strong buy, 5 = sell)",
        "mean recommendation",
    ),
    ("rating_scale", "Rating scale (e.g. 1 = sell ... 5 = buy)", "text", "type it", "type it", "type it"),
]
TEXT_FIELDS = (
    "ticker",
    "source",
    "currency",
    "rating_sp",
    "rating_moodys",
    "bond_description",
    "beta_basis",
    "rating_scale",
)

# Consensus sheet: metric -> (label, unit, Bloomberg BEST field, Capital IQ, FactSet, street metric)
CONSENSUS_FIELDS: list[tuple[str, str, str, str, str, str, str]] = [
    ("revenue", "Revenue", "$m", "BEST_SALES", "IQ_REVENUE_EST", "FE_ESTIMATE(SALES,MEAN,...)", "revenue"),
    ("ebitda", "EBITDA", "$m", "BEST_EBITDA", "IQ_EBITDA_EST", "FE_ESTIMATE(EBITDA,MEAN,...)", "ebitda"),
    (
        "ebit",
        "EBIT / operating income",
        "$m",
        "BEST_EBIT",
        "IQ_EBIT_EST",
        "FE_ESTIMATE(EBIT,MEAN,...)",
        "operating_income",
    ),
    (
        "net_income",
        "Net income (adjusted)",
        "$m",
        "BEST_NET_INCOME",
        "IQ_NI_EST",
        "FE_ESTIMATE(NET_INC,...)",
        "net_income",
    ),
    ("eps", "EPS (adjusted, diluted)", "$", "BEST_EPS", "IQ_EPS_EST", "FE_ESTIMATE(EPS,MEAN,...)", "eps"),
    ("fcf", "Free cash flow", "$m", "BEST_ESTIMATE_FCF", "IQ_FCF_EST", "FE_ESTIMATE(FCF,MEAN,...)", "fcf"),
    ("dps", "Dividend per share", "$", "BEST_DPS", "IQ_DPS_EST", "FE_ESTIMATE(DPS,MEAN,...)", "dps"),
    (
        "capex",
        "Capital expenditure",
        "$m",
        "BEST_CAPEX",
        "IQ_CAPEX_EST",
        "FE_ESTIMATE(CAPEX,MEAN,...)",
        "capex",
    ),
    ("bvps", "Book value per share", "$", "BEST_BPS", "IQ_BV_SHARE_EST", "FE_ESTIMATE(BPS,MEAN,...)", "bvps"),
    (
        "ffo_ps",
        "FFO per share (REITs only)",
        "$",
        "BEST_FFO? (REITs: FFO per share)",
        "IQ_FFO_EST",
        "FE_ESTIMATE(FFO_PS,...)",
        "ffo_ps",
    ),
    (
        "tbvps",
        "Tangible book value per share (banks)",
        "$",
        "tangible BVPS estimate (check the field name with FLDS)",
        "tangible BV/share estimate (check in Formula Builder)",
        "FE_ESTIMATE(TBVPS? check)",
        "tbvps",
    ),
    (
        "roe",
        "Return on equity (%)",
        "%",
        "BEST_ROE",
        "IQ_RETURN_EQUITY_EST",
        "FE_ESTIMATE(ROE,MEAN,...)",
        "roe",
    ),
]
# Rows of the Consensus sheet may repeat a metric with a Statistic: the reader keeps each one. Bloomberg
# exposes them as <field>_MEDIAN, _HI, _LO, _NUMEST (check the exact names with FLDS <GO>).
STATISTICS = ("mean", "median", "high", "low", "n", "std")
STAT_WORDS = {
    "mean": "mean",
    "average": "mean",
    "avg": "mean",
    "consensus": "mean",
    "median": "median",
    "med": "median",
    "high": "high",
    "hi": "high",
    "max": "high",
    "low": "low",
    "lo": "low",
    "min": "low",
    "n": "n",
    "count": "n",
    "num_est": "n",
    "numest": "n",
    "of_estimates": "n",
    "no_of_estimates": "n",
    "number_of_estimates": "n",
    "estimates": "n",
    "std": "std",
    "std_dev": "std",
    "stddev": "std",
    "standard_deviation": "std",
}
TEMPLATE_STATS = ("revenue", "ebitda", "eps", "fcf")  # rows pre-listed for median / high / low / count
PERIOD_COLS = ("NTM", "FY1", "FY2", "FY3")
QUARTER_COLS = ("FQ1", "FQ2", "FQ3", "FQ4")
PERIOD_HELP = {
    "NTM": "Bloomberg BEST_FPERIOD_OVERRIDE=BF (blended forward 12m); CIQ period IQ_NTM; FactSet NTMA",
    "FY1": "BEST_FPERIOD_OVERRIDE=1FY; CIQ IQ_FY+1; FactSet ANNUAL, +1",
    "FY2": "=2FY; IQ_FY+2; +2",
    "FY3": "=3FY; IQ_FY+3; +3",
    "FQ1-FQ4": "the next four fiscal quarters: BEST_FPERIOD_OVERRIDE=1FQ ... 4FQ; CIQ IQ_FQ+1 ...; FactSet "
    "QUARTERLY +1 ... (put each quarter's label, e.g. Q1 FY2027, in the 'Fiscal quarter' row)",
}

# Peers sheet: column key -> (header, unit, note)
PEER_FIELDS: list[tuple[str, str, str]] = [
    ("ticker", "Ticker", "same tickers as Stage 2 peers"),
    ("name", "Name", ""),
    ("price", "Price", "$"),
    ("market_cap", "Market cap ($m)", "$m"),
    ("enterprise_value", "EV ($m)", "$m"),
    ("revenue_ntm", "Revenue NTM ($m)", "$m"),
    ("ebitda_ntm", "EBITDA NTM ($m)", "$m"),
    ("ebit_ntm", "EBIT NTM ($m)", "$m"),
    ("eps_ntm", "EPS NTM ($)", "$"),
    ("fcf_ntm", "FCF NTM ($m)", "$m"),
    ("revenue_fy1", "Revenue FY1 ($m)", "$m"),
    ("revenue_fy2", "Revenue FY2 ($m)", "$m"),
    ("eps_fy1", "EPS FY1 ($)", "$"),
    ("eps_fy2", "EPS FY2 ($)", "$"),
    ("bvps", "Book value per share ($)", "$"),
    ("ffo_ps_ntm", "FFO per share NTM ($, REITs)", "$"),
    ("roe", "ROE (%)", "%"),
    ("net_debt", "Net debt ($m)", "$m"),
    ("pe_ntm", "P/E NTM (x)", "x"),
    ("ev_ebitda_ntm", "EV/EBITDA NTM (x)", "x"),
    ("ev_sales_ntm", "EV/Sales NTM (x)", "x"),
    ("p_b", "P/B (x)", "x"),
    ("tbvps", "Tangible book value per share ($, banks)", "$"),
    ("p_tbv", "P/TBV (x, banks)", "x"),
    ("rotce", "ROTCE (%, banks)", "%"),
    ("dividend_yield", "Dividend yield (%)", "%"),
    ("eps_basis", "EPS basis (GAAP / Adjusted)", "text"),
    # added last so templates filled before it still line up
    ("revenue_ltm", "Revenue LTM ($m, for NTM growth)", "$m"),
]
PCT_PEER = {
    "roe",
    "rotce",
    "dividend_yield",
    "revenue_growth",
    "eps_growth",
    "ebitda_margin",
    "operating_margin",
}
HISTORY_FIELDS: list[tuple[str, str, str]] = [
    ("pe", "P/E NTM", "BEST_PE_RATIO with BEST_FPERIOD_OVERRIDE=BF; CIQ IQ_PE_NTM; FactSet P_PE_NTM"),
    (
        "ev_ebitda",
        "EV/EBITDA NTM",
        "BEST_EV_TO_BEST_EBITDA (BF); CIQ IQ_TEV_EBITDA_FWD; FactSet EV/EBITDA NTM",
    ),
    ("ev_sales", "EV/Sales NTM", "BEST_EV_TO_BEST_SALES (BF); CIQ IQ_TEV_TOTAL_REV_FWD"),
    ("p_b", "P/B", "PX_TO_BOOK_RATIO; CIQ IQ_PBV; FactSet P_PBK"),
    ("p_ffo", "P/FFO NTM", "REITs: price / BEST FFO per share (BF)"),
    ("ev_fcf", "EV/FCF NTM", "EV / BEST_ESTIMATE_FCF (BF)"),
]
STREET_UNITS = {"$m": "usd_m", "$": "usd", "%": "pct", "pct": "pct", "x": "x"}  # the Street row units
HISTORY_TO_METHOD = {
    "pe": "pe",
    "ev_ebitda": "ev_ebitda",
    "ev_sales": "ev_sales",
    "p_b": "p_b",
    "p_ffo": "p_ffo",
    "ev_fcf": "ev_fcf",
}


# ------------------------------------------------------------------ template
def make_template() -> bytes:
    """The template workbook with instructions on each sheet (written to docs/templates)."""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = openpyxl.Workbook()
    head = Font(bold=True)
    fill = PatternFill("solid", fgColor="DDEBF7")
    wrap = Alignment(wrap_text=True, vertical="top")

    ws = wb.active
    ws.title = "README"
    lines = [
        "Terminal export for the Equity Research Workbench (Stage 5 valuation)",
        "",
        "1. Fill the Company, Consensus, Peers and MultipleHistory sheets in the lab (Bloomberg Excel add-in, "  # noqa: E501
        "Capital IQ plug-in or FactSet). Formulas are fine; paste values before you leave the lab if the file "  # noqa: E501
        "will be opened elsewhere.",
        "2. Units: $ millions for money, $ per share for EPS, DPS, BVPS and prices, percent as 12.5 or 12.5%.",  # noqa: E501
        "3. Put the fiscal years FY1-FY3 refer to in the 'Fiscal year' row of the Consensus sheet (e.g. "
        "2027), "
        "and the quarters FQ1-FQ4 refer to in the 'Fiscal quarter' row (e.g. Q1 FY2027).",
        "   Say on each earnings row whether it is GAAP or Adjusted (Basis column); add Median / High / "
        "Low / "
        "# Estimates rows where the terminal gives them.",
        "4. Leave a cell empty when the terminal has no value; do not type 0 or N/A.",
        "5. Upload the file on Stage 5 (Import terminal export). It is checked, then kept on this computer only "  # noqa: E501
        "(data/street, outside git): licensed data never leaves it.",
        "",
        "Field names below are those of the Bloomberg Excel add-in (BDP for one value, BDH for history), the "
        "Capital IQ plug-in (CIQ, CIQRANGE) and FactSet (FDS). Check names with each tool's formula builder "
        "if one is not found: vendors rename fields now and then.",
        "",
        "Bloomberg examples:",
        '  =BDP("NVDA US Equity","BEST_EPS","BEST_FPERIOD_OVERRIDE=BF")        NTM consensus EPS',
        '  =BDP("NVDA US Equity","BEST_SALES","BEST_FPERIOD_OVERRIDE=1FY")     FY1 consensus revenue',
        '  =BDH("NVDA US Equity","BEST_PE_RATIO","-5Y","","BEST_FPERIOD_OVERRIDE=BF","Per=W")   forward P/E history',  # noqa: E501
        '  =BDP("NVDA US Equity","EQY_BETA")                                    adjusted beta (BETA <GO> settings)',  # noqa: E501
        "Capital IQ examples:",
        '  =CIQ("NasdaqGS:NVDA","IQ_EPS_EST",IQ_NTM)      =CIQ("NasdaqGS:NVDA","IQ_REVENUE_EST",IQ_FY+1)',
        '  =CIQRANGE("NasdaqGS:NVDA","IQ_PE_NTM",IQ_NTM,"11/20/2021","11/20/2026")   (or Valuation > Multiples history)',  # noqa: E501
        "FactSet examples:",
        '  =FDS("NVDA-US","FE_ESTIMATE(EPS,MEAN,NTMA,0,NOW,,,\'\')")     Estimates > Consensus also exports to Excel',  # noqa: E501
    ]
    for i, line in enumerate(lines, 1):
        ws.cell(i, 1, line)
    ws["A1"].font = Font(bold=True, size=13)
    ws.column_dimensions["A"].width = 140

    ws = wb.create_sheet("Company")
    hdr = ["Field", "Value", "Unit", "Bloomberg (BDP field)", "Capital IQ", "FactSet"]
    ws.append(hdr)
    for key, label, unit, bbg, ciq, fds in COMPANY_FIELDS:
        ws.append([key, None, unit, bbg, ciq, fds])
        ws.cell(ws.max_row, 1).comment = None
        ws.cell(ws.max_row, 7, label)
    ws.cell(1, 7, "Description")
    _style(ws, head, fill, wrap, [16, 18, 8, 42, 30, 30, 48])

    ws = wb.create_sheet("Consensus")
    ws.append(
        [
            "Metric",
            *PERIOD_COLS,
            *QUARTER_COLS,
            "Statistic",
            "Basis",
            "Unit",
            "Bloomberg",
            "Capital IQ",
            "FactSet",
            "Description",
        ]
    )
    pad = [None] * (len(PERIOD_COLS) + len(QUARTER_COLS))
    ws.append(
        ["Fiscal year", None, None, None, None, None, None, None, None, "", "", "", "e.g. 2027 under FY1"]
    )
    ws.append(
        [
            "Fiscal quarter",
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            "",
            "",
            "",
            "e.g. Q1 FY2027 under FQ1",
        ]
    )
    sensitive = {"ebitda", "ebit", "net_income", "eps", "roe"}
    for key, label, unit, bbg, ciq, fds, _m in CONSENSUS_FIELDS:
        basis = "GAAP or Adjusted" if key in sensitive else ""
        ws.append([key, *pad, "Mean", basis, unit, bbg, ciq, fds, label])
        if key in TEMPLATE_STATS:
            for stat, suffix in (
                ("Median", "_MEDIAN"),
                ("High", "_HI"),
                ("Low", "_LO"),
                ("# Estimates", "_NUMEST"),
            ):
                field = bbg.split()[0] + suffix if bbg.startswith("BEST_") else ""
                ws.append([key, *pad, stat, basis, "n" if stat.startswith("#") else unit, field, "", "", ""])
    ws.append([])
    ws.append(
        ["Statistic:", "Mean, Median, High, Low or # Estimates. One row per statistic; Mean when blank."]
    )
    ws.append(
        [
            "Basis:",
            "GAAP, or Adjusted (non-GAAP, normalized, 'Street'). Leave blank if the screen does not say: the "
            "figure is then shown as 'basis not stated' and never compared with a GAAP or non-GAAP number.",
        ]
    )
    for p, h in PERIOD_HELP.items():
        ws.append([f"{p}:", h])
    _style(ws, head, fill, wrap, [14] + [11] * 8 + [12, 16, 8, 26, 22, 30, 30])

    ws = wb.create_sheet("Peers")
    ws.append([h for _k, h, _u in PEER_FIELDS])
    ws.append([k for k, _h, _u in PEER_FIELDS])
    ws.cell(2, 1).value = "ticker"
    ws.append(
        [
            "(row 2 holds the column keys the reader uses; start peers on row 3. Multiples are computed "
            "from price, EV and estimates when left blank)"
        ]
    )
    _style(ws, head, fill, wrap, [10, 22] + [13] * (len(PEER_FIELDS) - 2))

    ws = wb.create_sheet("MultipleHistory")
    ws.append(["Date", "Ticker", *[h for _k, h, _n in HISTORY_FIELDS]])
    ws.append(["date", "ticker", *[k for k, _h, _n in HISTORY_FIELDS]])
    ws.append(["Fields:", "", *[n for _k, _h, n in HISTORY_FIELDS]])
    _style(ws, head, fill, wrap, [12, 10] + [26] * len(HISTORY_FIELDS))

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _style(ws: Any, head: Any, fill: Any, wrap: Any, widths: list[int]) -> None:
    from openpyxl.utils import get_column_letter

    for c in ws[1]:
        c.font = head
        c.fill = fill
        c.alignment = wrap
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"


# ------------------------------------------------------------------ reading
PARTS = ("company", "consensus", "peers", "history")
SHEET_ALIASES = {
    "company": ("company", "snapshot", "market_data", "overview"),
    "consensus": ("consensus", "estimates", "ee", "best", "eeo", "consensus_estimates", "earnings_estimates"),
    "peers": ("peers", "comps", "comparables", "comparable_companies", "rv", "relative_value", "peer_comps"),
    "history": ("multiplehistory", "multiple_history", "history", "multiples_history", "valuation_history"),
}
PEER_KEYS = {k for k, *_ in PEER_FIELDS}
SOURCE_WORDS = (
    ("Bloomberg", r"\bbloomberg\b|\bbest\b(?= (?:eps|sales|ebitda|target|consensus|estimates?))|\bbbg\b"),
    ("Capital IQ", r"capital ?iq|\bciq\b|s&p global market intelligence"),
    ("FactSet", r"\bfactset\b|\bfds\b"),
)
# labels that say a figure is adjusted ("EPS Adj", "Adjusted EBITDA", "EPS Normalized", "Street EPS")
NON_GAAP_WORDS = (
    r"\badj(?:usted|\.)?(?:\b|$)|non.?gaap|normali[sz]ed|\bstreet\b|pro ?forma|\bcash eps\b|\bex[- ]?items\b"
)
QUARTER_RE = re.compile(
    r"^(?:F?Q([1-4])\s*(?:FY|F)\s*'?(\d{2}|\d{4})|FY\s*'?(\d{2}|\d{4})\s*F?Q([1-4])|([1-4])Q\s*FY\s*'?(\d{2}|\d{4}))$",
    re.I,
)
ANY_QUARTER = re.compile(r"^(?:F?Q[1-4]\b|[1-4]Q\b|\d{4}\s*Q[1-4]\b)", re.I)


def _num(v: Any, pct: bool = False) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int | float):
        x = float(v)
    else:
        s = str(v).strip().replace(",", "").replace("$", "")
        if not s or s.upper() in ("N/A", "NA", "#N/A", "--", "-", "NM", "#N/A N/A"):
            return None
        is_pct = s.endswith("%")
        try:
            x = float(s.rstrip("%x"))
        except ValueError:
            return None
        if is_pct:
            return x / 100
    if pct and abs(x) > 1.5:  # 12.5 meaning 12.5%
        return x / 100
    return x


def _date(v: Any) -> str:
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%d-%b-%Y", "%b %d, %Y"):
        try:
            return datetime.strptime(s[:12].strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def _key(v: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(v or "").strip().lower()).strip("_")


def _sheets(data: bytes, filename: str) -> list[tuple[str, list[list[Any]]]]:
    """(title, rows) for every sheet; a CSV is one sheet named after the file."""
    if filename.lower().endswith((".csv", ".txt")):
        import csv

        rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig", "replace"))))
        return [(filename.rsplit(".", 1)[0], [list(r) for r in rows])]
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    try:
        return [(str(ws.title), [list(r) for r in ws.iter_rows(values_only=True)]) for ws in wb.worksheets]
    finally:
        wb.close()


def _role(title: str) -> str:
    k = _key(title)
    return next(
        (part for part, names in SHEET_ALIASES.items() if k in names or k.replace("_", "") in names), ""
    )


def basis_of(v: Any) -> str:
    """A Basis cell or label as erw.engine.basis says it: "gaap", "non_gaap" or "" (not stated)."""
    t = str(v or "").strip().lower()
    if not t or " or " in t:  # blank, or the template's "GAAP or Adjusted" prompt
        return ""
    if re.search(NON_GAAP_WORDS, t):
        return "non_gaap"
    if re.search(r"\bgaap\b|reported|as reported|statutory", t):
        return "gaap"
    return ""


def quarter_label(v: Any) -> str:
    """'Q1 FY2027' from 'Q1 FY27', 'FQ1 2027'... only when the label says fiscal; '' otherwise."""
    s = re.sub(r"\s+", " ", str(v or "")).strip()
    m = QUARTER_RE.match(s)
    if not m:
        m2 = re.match(r"^FQ([1-4])\s*'?(\d{2}|\d{4})$", s, re.I)
        if not m2:
            return ""
        q, y = m2.group(1), m2.group(2)
    else:
        q = m.group(1) or m.group(4) or m.group(5)
        y = m.group(2) or m.group(3) or m.group(6)
    yy = int(y)
    return f"Q{q} FY{yy + 2000 if yy < 100 else yy}"


def _company(rows: list[list[Any]]) -> dict[str, Any]:
    keys = {k for k, *_ in COMPANY_FIELDS}
    labels = {_key(lbl): k for k, lbl, *_ in COMPANY_FIELDS}
    out: dict[str, Any] = {}
    for r in rows[1:]:
        if not r or r[0] is None:
            continue
        k = _key(r[0])
        k = k if k in keys else labels.get(k, "")
        if not k or len(r) < 2 or r[1] in (None, ""):
            continue
        if k == "as_of":
            out[k] = _date(r[1])
        elif k in TEXT_FIELDS:
            out[k] = str(r[1]).strip()
        else:
            out[k] = _num(r[1], pct=k == "bond_yield")
    return out


def _stat(v: Any) -> str | None:
    k = _key(v)
    if not k:
        return "mean"
    return STAT_WORDS.get(k) or STAT_WORDS.get(k.lstrip("_").replace("_", ""))


def _consensus(
    rows: list[list[Any]], warnings: list[str], unread: list[str]
) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, str], dict[str, dict[str, float]]] | None:
    """The template's Consensus sheet: (estimates, fiscal years, fiscal quarters, legacy mean table), or
    None when the sheet is not in the template's layout (no 'Metric' header)."""
    hi = next((i for i, r in enumerate(rows[:5]) if r and _key(r[0]) == "metric"), None)
    if hi is None:
        return None
    head = [_key(h).upper() for h in rows[hi]]
    cols = {p: head.index(p) for p in (*PERIOD_COLS, *QUARTER_COLS) if p in head}
    stat_j = head.index("STATISTIC") if "STATISTIC" in head else None
    basis_j = head.index("BASIS") if "BASIS" in head else None
    fy: dict[str, str] = {}
    fq: dict[str, str] = {}
    metrics = {f[0]: f for f in CONSENSUS_FIELDS}
    labels = {_key(f[1]): f[0] for f in CONSENSUS_FIELDS}
    slots: dict[tuple[str, str, str], dict[str, Any]] = {}
    legacy: dict[str, dict[str, float]] = {}
    unlabelled: set[str] = set()
    for i, r in enumerate(rows[hi + 1 :], start=hi + 1):
        if not r or r[0] is None:
            continue
        k = _key(r[0])
        if k in ("fiscal_year", "fy"):
            for p, j in cols.items():
                y = r[j] if j < len(r) else None
                if p.startswith("FY") and y not in (None, ""):
                    m = re.search(r"(\d{4}|\d{2})", str(y))
                    if m:
                        yy = int(m.group(1))
                        fy[p] = f"FY{yy + 2000 if yy < 100 else yy}"
            continue
        if k in ("fiscal_quarter", "fq", "quarter"):
            for p, j in cols.items():
                if p.startswith("FQ") and j < len(r) and r[j] not in (None, ""):
                    lab = quarter_label(r[j])
                    if lab:
                        fq[p] = lab
                    else:
                        unread.append(
                            f"Consensus {p} '{r[j]}': not a fiscal quarter label (write e.g. Q1 FY2027); "
                            "that column was not read"
                        )
            continue
        stat = "mean"
        mk = k
        if mk not in metrics and mk not in labels:  # "eps_median", "revenue_high"
            base, _, suffix = mk.rpartition("_")
            if base in metrics and STAT_WORDS.get(suffix):
                mk, stat = base, STAT_WORDS[suffix]
            elif "_" in mk and mk.split("_")[0] in metrics and _stat("_".join(mk.split("_")[1:])):
                mk, stat = mk.split("_")[0], _stat("_".join(mk.split("_")[1:])) or "mean"
        mk = mk if mk in metrics else labels.get(mk, "")
        if not mk:
            continue
        if stat_j is not None and stat_j < len(r) and r[stat_j] not in (None, ""):
            st = _stat(r[stat_j])
            if st is None:
                unread.append(f"Consensus row {i + 1} ({r[0]}): statistic '{r[stat_j]}' not recognised")
                continue
            stat = st
        basis = basis_of(r[basis_j]) if basis_j is not None and basis_j < len(r) else ""
        _k, label, unit, *_rest, street_metric = metrics[mk]
        for p, j in cols.items():
            if j >= len(r):
                continue
            v = _num(r[j], pct=unit == "%" and stat != "n")
            if v is None:
                continue
            if p == "NTM":
                period = "NTM"
            elif p.startswith("FY"):
                period = fy.get(p, "")
            else:
                period = fq.get(p, "")
            if not period:
                unlabelled.add(p)
                continue
            slot = slots.setdefault(
                (street_metric, period, basis),
                {
                    "metric": street_metric,
                    "key": mk,
                    "label": label,
                    "period": period,
                    "basis": basis,
                    "unit": STREET_UNITS.get(unit, unit),
                    "cell": f"Consensus!{_col(j)}{i + 1}",
                },
            )
            slot[stat] = int(v) if stat == "n" else v
            if stat == "mean" and p in PERIOD_COLS:
                legacy.setdefault(mk, {})[p] = v
    # a statistic row with no basis takes the one stated on the same metric's other rows (the template
    # asks for the basis once per metric); two different bases stated for one metric stay apart
    stated: dict[tuple[str, str], set[str]] = {}
    for metric_, per, b in slots:
        if b:
            stated.setdefault((metric_, per), set()).add(b)
    for key in [k for k in slots if not k[2]]:
        bases = stated.get((key[0], key[1])) or set()
        if len(bases) == 1:
            src = slots.pop(key)
            dst = slots[(key[0], key[1], next(iter(bases)))]
            for st in STATISTICS:
                if src.get(st) is not None and dst.get(st) is None:
                    dst[st] = src[st]
    for p in sorted(unlabelled):
        if p.startswith("FY"):
            unread.append(
                f"Consensus {p}: no fiscal year in the 'Fiscal year' row, so its figures cannot be "
                "matched to "
                "the model's years and were not read (NTM values still are)"
            )
        else:
            unread.append(f"Consensus {p}: no label in the 'Fiscal quarter' row (e.g. Q1 FY2027); not read")
    if any(p.startswith("FY") for p in unlabelled) and not fy:
        warnings.append(
            "Consensus: no 'Fiscal year' row, so FY1-FY3 cannot be matched to Stage 4 years "
            "(NTM values still import)."
        )
    return list(slots.values()), fy, fq, legacy


def _col(j: int) -> str:
    col, n = "", j + 1
    while n:
        n, r = divmod(n - 1, 26)
        col = chr(65 + r) + col
    return col


def _raw_consensus(
    title: str, rows: list[list[Any]], unread: list[str]
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """A consensus screen exported as it is (Bloomberg EE / BEst, Capital IQ or FactSet consensus): fiscal
    years across, metrics and statistics down (erw.ingest.street_ciq's tolerant grid reader). Returns the
    estimates and the price-target statistics (or None)."""
    from erw.ingest import street_ciq

    grid = street_ciq.read_grid(rows, title)
    ests: list[dict[str, Any]] = []
    target = None
    for (metric, year), s in sorted(grid.items()):
        if metric == "price_target":
            target = target or s
            continue
        if metric == "recommendation":
            continue
        e = {
            "metric": metric,
            "key": metric,
            "label": s.get("label", metric),
            "period": f"FY{year}",
            "basis": s.get("basis") or basis_of(s.get("label", "")),
            "unit": s.get("unit", ""),
            "cell": s.get("cell", ""),
        }
        for st in STATISTICS:
            if s.get(st) is not None:
                e[st] = int(s[st]) if st == "n" else s[st]
        ests.append(e)
    quarters = sorted(
        {str(v).strip() for r in rows[:40] for v in r if isinstance(v, str) and ANY_QUARTER.match(v.strip())}
    )
    if ests and quarters:
        unread.append(
            f"{title}: quarter columns ({', '.join(quarters[:4])}) were not read: an export does not say "
            "whether "
            "they are fiscal or calendar quarters. Put quarterly consensus in the template's FQ1-FQ4 columns "
            "with the 'Fiscal quarter' row"
        )
    return ests, target


def _named(rows: list[list[Any]], filename: str, ticker: str, company: str) -> tuple[set[str], bool]:
    """Tickers a raw export names near its top, and whether the run's company is named at all (ticker as a
    word in the top rows or the file name, or the company name)."""
    from erw.ingest.terminal_tables import ticker as tick

    texts = [str(v) for r in rows[:12] for v in r if isinstance(v, str) and v.strip()]
    found = set()
    for t in texts:
        if re.search(r"\bequity\b", t, re.I) or re.search(r":[A-Z]|\b[A-Z]{1,5}-US\b", t):
            x = tick(t)
            if x:
                found.add(x)
    hay = " ".join([*texts, filename])
    named = bool(ticker) and bool(re.search(rf"(?<![A-Za-z]){re.escape(ticker.upper())}(?![A-Za-z])", hay))
    first = company.split(",")[0].split(" Inc")[0].strip().lower() if company else ""
    if first and len(first) > 3 and first in hay.lower():
        named = True
    return found, named or ticker.upper() in found


def _peers(rows: list[list[Any]], warnings: list[str], unread: list[str]) -> dict[str, Any]:
    """Peers from the template (row 2 holds the keys) or from a comps screen exported as it is."""
    from erw.ingest import terminal_tables as tt

    hits = [
        (sum(1 for c in r if _key(c) in PEER_KEYS), i)
        for i, r in enumerate(rows[:3])
        if r and _key(r[0]) == "ticker"
    ]
    best = max(hits, default=(0, -1))
    key_row = best[1] if best[0] >= 3 and best[0] >= len([c for c in rows[best[1]] if c]) * 0.8 else None
    peers: list[dict[str, Any]] = []
    columns: dict[str, str] = {}
    periods: dict[str, str] = {}
    if key_row is not None:
        header = [(_key(h) if _key(h) in PEER_KEYS else "") for h in rows[key_row]]
        titles = rows[0] if key_row == 1 else rows[key_row]
        for k, t in zip(header, titles, strict=False):
            if k:
                columns[k] = str(t or k)
                periods[k] = "NTM" if k.endswith("_ntm") else ("FY1" if k.endswith("_fy1") else "")
        for r in rows[key_row + 1 :]:
            if not r or not r[0] or str(r[0]).startswith("("):
                continue
            p: dict[str, Any] = {}
            for k, v in zip(header, r, strict=False):
                if not k or v in (None, ""):
                    continue
                if k == "ticker":
                    p[k] = tt.ticker(v) or str(v).strip().upper()
                elif k in ("name", "eps_basis"):
                    p[k] = str(v).strip()
                else:
                    p[k] = _num(v, pct=k in PCT_PEER)
            if p.get("ticker"):
                peers.append(p)
    else:
        table = tt.read_peers(rows)
        peers, columns, periods = table.peers, table.columns, table.periods
        unread.extend(table.unread)
    for p in peers:
        if p.get("eps_basis"):
            p["eps_basis"] = basis_of(p["eps_basis"]) or ""
        fill_multiples(p)
    missing = [p["ticker"] for p in peers if p.get("pe_ntm") is None and p.get("ev_ebitda_ntm") is None]
    if missing and peers:
        warnings.append(
            f"Peers without a forward P/E or EV/EBITDA (no price / EV / estimates): {', '.join(missing)}."
        )
    return {"peers": peers, "columns": columns, "periods": periods}


def fill_multiples(p: dict[str, Any]) -> dict[str, Any]:
    """Forward multiples from price, EV and NTM estimates where the terminal left them blank."""
    price, ev = p.get("price"), p.get("enterprise_value")

    def div(a: Any, b: Any) -> float | None:
        return a / b if isinstance(a, int | float) and isinstance(b, int | float) and b > 0 else None

    p.setdefault("pe_ntm", None)
    if p.get("pe_ntm") is None:
        p["pe_ntm"] = div(price, p.get("eps_ntm"))
    if p.get("ev_ebitda_ntm") is None:
        p["ev_ebitda_ntm"] = div(ev, p.get("ebitda_ntm"))
    if p.get("ev_sales_ntm") is None:
        p["ev_sales_ntm"] = div(ev, p.get("revenue_ntm"))
    if p.get("p_b") is None:
        p["p_b"] = div(price, p.get("bvps"))
    if p.get("p_tbv") is None and p.get("tbvps") is not None:
        p["p_tbv"] = div(price, p.get("tbvps"))
    p["ev_fcf_ntm"] = p.get("ev_fcf_ntm") or div(ev, p.get("fcf_ntm"))
    p["p_ffo_ntm"] = p.get("p_ffo_ntm") or div(price, p.get("ffo_ps_ntm"))
    p["ev_ebit_ntm"] = p.get("ev_ebit_ntm") or div(ev, p.get("ebit_ntm"))
    if p.get("revenue_growth") is None and p.get("revenue_fy1") and p.get("revenue_fy2"):
        p["revenue_growth"] = p["revenue_fy2"] / p["revenue_fy1"] - 1
    if p.get("revenue_growth_ntm") is None and p.get("revenue_ntm") and p.get("revenue_ltm"):
        # NTM growth: next twelve months over the last twelve (software comps are read on it)
        r = div(p["revenue_ntm"], p["revenue_ltm"])
        p["revenue_growth_ntm"] = r - 1 if r is not None else None
    if p.get("fcf_margin_ntm") is None:
        fm = div(p.get("fcf_ntm"), p.get("revenue_ntm"))  # negative FCF: still a margin
        if fm is not None:
            p["fcf_margin_ntm"] = fm
    if p.get("eps_growth") is None and p.get("eps_fy1") and p.get("eps_fy2") and p["eps_fy1"] > 0:
        p["eps_growth"] = p["eps_fy2"] / p["eps_fy1"] - 1
    if p.get("ebitda_margin") is None:
        m = div(p.get("ebitda_ntm"), p.get("revenue_ntm"))
        if m is not None:
            p["ebitda_margin"] = m
    return p


def _history(rows: list[list[Any]], ticker: str, warnings: list[str]) -> dict[str, dict[str, Any]]:
    if len(rows) < 2:
        return {}
    keys = {k for k, *_ in HISTORY_FIELDS}
    by_header = {_key(h): k for k, h, _n in HISTORY_FIELDS}
    header_i = 1 if len(rows) > 1 and rows[1] and _key(rows[1][0]) == "date" else 0
    header = [_key(h) for h in rows[header_i]]
    cols = {(h if h in keys else by_header.get(h, "")): j for j, h in enumerate(header)}
    dj = header.index("date") if "date" in header else 0
    tj = header.index("ticker") if "ticker" in header else None
    out: dict[str, dict[str, Any]] = {}
    bad = 0
    for r in rows[header_i + 1 :]:
        if not r or dj >= len(r) or r[dj] in (None, ""):
            continue
        d = _date(r[dj])
        if not d:
            # a row of numbers without a date is a problem; a note row (the template's "Fields:") is not
            bad += any(_num(v) is not None for j, v in enumerate(r) if j != dj)
            continue
        t = str(r[tj]).strip().upper() if tj is not None and tj < len(r) and r[tj] else ticker
        for k in keys:
            j = cols.get(k)
            if j is None or j >= len(r):
                continue
            v = _num(r[j])
            if v is None or v <= 0:
                continue
            series = out.setdefault(t, {}).setdefault(k, {"dates": [], "values": []})
            series["dates"].append(d)
            series["values"].append(v)
    for by_t in out.values():
        for s in by_t.values():
            pairs = sorted(zip(s["dates"], s["values"], strict=True))
            s["dates"], s["values"] = [a for a, _ in pairs], [b for _, b in pairs]
    if bad:
        warnings.append(f"Multiple history: {bad} row(s) without a readable date were skipped.")
    return out


def _source(company: dict[str, Any], sheets: list[tuple[str, list[list[Any]]]], filename: str) -> str:
    named = str(company.get("source") or "").strip().lower().replace(" ", "")
    hit = next((s for s in SOURCES if s.lower().replace(" ", "") in named), "")
    if hit:
        return hit
    texts = " ".join(
        [filename, *(t for t, _ in sheets)]
        + [str(v) for _t, rows in sheets for r in [*rows[:12], *rows[-6:]] for v in r if isinstance(v, str)]
    ).lower()
    found = [s for s, pat in SOURCE_WORDS if re.search(pat, texts)]
    return found[0] if len(found) == 1 else ""


def parse(data: bytes, filename: str, ticker: str = "", company_name: str = "") -> dict[str, Any]:
    """Read and check a terminal export: the filled template, or screens exported as they are (a comps
    table, a consensus page). ``errors`` non-empty means: do not import. ``unread`` lists what was left
    out of the file and why; ``parts`` holds each part read (company, consensus, peers, history) with its
    source, as-of date and file, so a later file adds to it instead of replacing it."""
    errors: list[str] = []
    warnings: list[str] = []
    unread: list[str] = []
    try:
        sheets = _sheets(data, filename)
    except Exception as e:  # noqa: BLE001 - reported to the analyst, never raised into the page
        return {"errors": [f"Not a readable Excel or CSV file: {e}"], "warnings": [], "unread": []}
    by_role: dict[str, list[tuple[str, list[list[Any]]]]] = {}
    for title, rows in sheets:
        by_role.setdefault(_role(title), []).append((title, rows))
    company = _company(next(iter(by_role.get("company") or []), ("", []))[1])
    t = (ticker or company.get("ticker") or "").strip().upper()
    file_t = ""
    if company.get("ticker"):
        from erw.ingest.terminal_tables import ticker as tick

        file_t = tick(company["ticker"]) or str(company["ticker"]).strip().upper().split()[0]
    if ticker and file_t and file_t != ticker.upper():
        errors.append(f"The file is for {file_t}, but this run is {ticker.upper()}.")
    parts: dict[str, dict[str, Any]] = {}
    if company:
        parts["company"] = {"company": company}
    raw_target = None
    # the template's sheets
    for title, rows in by_role.get("consensus") or []:
        got = _consensus(rows, warnings, unread)
        if got is not None:
            ests, fy, fq, legacy = got
            if ests:
                parts["consensus"] = {
                    "estimates": ests,
                    "fiscal_years": fy,
                    "fiscal_quarters": fq,
                    "consensus": legacy,
                }
            by_role.setdefault("_done", []).append((title, rows))
    for _title, rows in by_role.get("peers") or []:
        got_p = _peers(rows, warnings, unread)
        if got_p["peers"]:
            parts["peers"] = got_p
            break
    for _title, rows in by_role.get("history") or []:
        h = _history(rows, t, warnings)
        if h:
            parts["history"] = {"history": h}
            break
    # screens exported as they are: any sheet not recognised by name, and consensus sheets not in the
    # template's layout
    done = {id(rows) for _t, rows in by_role.get("_done") or []}
    raw = [
        (title, rows)
        for role in ("", "consensus", "peers")
        for title, rows in by_role.get(role) or []
        if id(rows) not in done and not (role == "peers" and "peers" in parts)
    ]
    for title, rows in raw:
        if "peers" not in parts:
            got_p = _peers(rows, warnings, unread)
            if len(got_p["peers"]) >= 2 and any(k not in ("ticker", "name") for k in got_p["columns"]):
                parts["peers"] = got_p
                continue
        if "consensus" in parts:
            continue
        ests, target = _raw_consensus(title, rows, unread)
        if len({e["metric"] for e in ests}) < 2 and not target:
            continue
        found, named = _named(rows, filename, t, company_name)
        other = sorted(x for x in found if x != t)
        if t and other and t not in found:
            errors.append(
                f"{title}: the consensus names {', '.join(other)}, not {t}; nothing was read from it."
            )
            continue
        if not named and not file_t:
            unread.append(
                f"{title}: a consensus table, but the file does not say which company it is for, so it "
                "was not "
                f"read. Keep the security line from the screen (e.g. '{t or 'TICKER'} US Equity') above the "
                f"table, or put {t or 'the ticker'} in the file name, and upload it again"
            )
            continue
        parts["consensus"] = {
            "estimates": ests,
            "fiscal_years": {},
            "fiscal_quarters": {},
            "consensus": {},
        }
        raw_target = target
    source = _source(company, sheets, filename)
    if not source:
        warnings.append("The file does not say which terminal it came from: labelled 'Terminal export'.")
    source = source or "Terminal export"
    as_of = company.get("as_of") or ""
    if not as_of:
        from erw.ingest import street_ciq

        dated = ""
        for _title, rows in sheets:
            d = street_ciq._as_of(rows, filename)
            if d != date.today().isoformat() or re.search(r"\d{4}[-_.]?\d{2}[-_.]?\d{2}", filename):
                dated = d
                break
        as_of = dated or date.today().isoformat()
        if not dated:
            warnings.append(f"No as-of date in the file: labelled {as_of} (today, the upload date).")
    elif as_of > date.today().isoformat():
        errors.append(f"As-of date {as_of} is in the future.")
    if company.get("price") is not None and company["price"] <= 0:
        errors.append("Share price must be positive.")
    if raw_target is not None:
        company = {
            **company,
            "target_price_mean": raw_target.get("mean"),
            "target_price_median": raw_target.get("median"),
            "target_price_high": raw_target.get("high"),
            "target_price_low": raw_target.get("low"),
            "n_analysts": raw_target.get("n"),
        }
        parts["company"] = {"company": {k: v for k, v in company.items() if v is not None}}
    if not parts or (list(parts) == ["company"] and not _company_has_data(company)):
        why = "; ".join(unread[:3])
        errors.append(
            "Nothing to import: no consensus table, peer table, multiple history or company data was found"
            + (f" ({why})" if why else "")
            + ". See 'How to export' for the layouts the reader takes."
        )
    meta = {"source": source, "as_of": as_of, "filename": filename}
    for p in parts.values():
        p.update(meta)
    _checks(parts, warnings)
    out: dict[str, Any] = {
        "errors": errors,
        "warnings": warnings,
        "unread": unread,
        "ticker": t,
        "parts": parts,
        **meta,
    }
    out.update(assemble(parts))
    return out


def _company_has_data(company: dict[str, Any]) -> bool:
    return any(
        company.get(k) is not None
        for k in ("beta_adjusted", "target_price_mean", "target_price_median", "bond_yield", "rating_buy")
    )


def _checks(parts: dict[str, dict[str, Any]], warnings: list[str]) -> None:
    company = (parts.get("company") or {}).get("company") or {}
    legacy = (parts.get("consensus") or {}).get("consensus") or {}
    eps = legacy.get("eps") or {}
    if eps.get("NTM") and eps.get("FY1") and eps.get("FY2"):
        lo, hi = sorted((eps["FY1"], eps["FY2"]))
        if not (lo * 0.9 <= eps["NTM"] <= hi * 1.1 or lo <= 0):
            warnings.append(
                f"EPS NTM {eps['NTM']:.2f} is outside FY1-FY2 ({eps['FY1']:.2f}-{eps['FY2']:.2f}): "
                "check the period settings (BF / IQ_NTM)."
            )
    rev = [
        e.get("mean") or e.get("median") or 0
        for e in (parts.get("consensus") or {}).get("estimates") or []
        if e["metric"] == "revenue"
    ]
    if rev and company.get("market_cap") and max(rev) < company["market_cap"] / 1e4:
        warnings.append("Revenue looks too small next to the market cap: is it in $ millions?")


# ------------------------------------------------------------------ the stored snapshot
def legacy_parts(snap: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Parts of a snapshot saved before files were kept part by part (one file held everything)."""
    if isinstance(snap.get("parts"), dict):
        return dict(snap["parts"])
    meta = {k: snap.get(k, "") for k in ("source", "as_of", "filename")}
    parts: dict[str, dict[str, Any]] = {}
    if snap.get("company"):
        parts["company"] = {"company": snap["company"], **meta}
    if snap.get("consensus"):
        fy = snap.get("fiscal_years") or {}
        ests = []
        fields = {f[0]: f for f in CONSENSUS_FIELDS}
        for k, vals in snap["consensus"].items():
            if k not in fields:
                continue
            for p, v in vals.items():
                period = "NTM" if p == "NTM" else fy.get(p, "")
                if period:
                    ests.append(
                        {
                            "metric": fields[k][6],
                            "key": k,
                            "label": fields[k][1],
                            "period": period,
                            "basis": "",
                            "unit": STREET_UNITS.get(fields[k][2], fields[k][2]),
                            "mean": v,
                        }
                    )
        parts["consensus"] = {
            "estimates": ests,
            "fiscal_years": fy,
            "fiscal_quarters": {},
            "consensus": snap["consensus"],
            **meta,
        }
    if snap.get("peers"):
        parts["peers"] = {"peers": snap["peers"], "columns": {}, "periods": {}, **meta}
    if snap.get("history"):
        parts["history"] = {"history": snap["history"], **meta}
    return parts


def merge(old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    """The stored snapshot after importing ``new``: each part in the new file replaces that part; parts it
    does not hold are kept from earlier files (a peers export does not wipe the consensus)."""
    parts = legacy_parts(old) if old else {}
    parts.update(new.get("parts") or {})
    files = [f for f in (old or {}).get("files") or [] if f.get("filename") != new.get("filename")]
    files.append(
        {
            "filename": new.get("filename"),
            "source": new.get("source"),
            "as_of": new.get("as_of"),
            "parts": sorted(new.get("parts") or {}),
            "imported_at": datetime.now().isoformat(timespec="seconds"),
        }
    )
    out = {k: new.get(k) for k in ("ticker", "source", "as_of", "filename", "warnings", "unread", "errors")}
    out["files"] = files[-12:]
    out["parts"] = parts
    out.update(assemble(parts))
    return out


def part_label(part: dict[str, Any] | None) -> str:
    """'Bloomberg as of 2026-11-20' for a part (empty when there is none)."""
    if not part:
        return ""
    return f"{part.get('source') or 'Terminal export'} as of {part.get('as_of') or '?'}"


def assemble(parts: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The flat view every reader uses (company, consensus, peers, history, Street rows and views), each
    figure labelled with the source and date of the file its part came from."""
    company_p = parts.get("company") or {}
    cons_p = parts.get("consensus") or {}
    peers_p = parts.get("peers") or {}
    hist_p = parts.get("history") or {}
    company = dict(company_p.get("company") or {})
    rows: list[dict[str, Any]] = []
    views: list[dict[str, Any]] = []
    if cons_p:
        label = f"{cons_p.get('source') or 'Terminal export'} consensus"
        for e in cons_p.get("estimates") or []:
            rows.append(
                estimate_row(e, label, str(cons_p.get("filename") or ""), str(cons_p.get("as_of") or ""))
            )
    if peers_p:
        label = f"{peers_p.get('source') or 'Terminal export'} consensus"
        for pr in peers_p.get("peers") or []:
            for k, unit in (("revenue_fy1", "$m"), ("revenue_fy2", "$m"), ("eps_fy1", "$"), ("eps_fy2", "$")):
                if pr.get(k) is not None:
                    rows.append(
                        {
                            **_row(
                                label,
                                str(peers_p.get("filename") or ""),
                                str(peers_p.get("as_of") or ""),
                                k.split("_")[0],
                                k.split("_")[1].upper(),
                                pr[k],
                                unit,
                            ),
                            "peer": pr["ticker"],
                        }
                    )
    if company_p:
        label = f"{company_p.get('source') or 'Terminal export'} consensus"
        fn, as_of = str(company_p.get("filename") or ""), str(company_p.get("as_of") or "")
        target = company.get("target_price_mean") or company.get("target_price_median")
        if target:
            ratings = {
                name: int(company[k])
                for name, k in (("Buy", "rating_buy"), ("Hold", "rating_hold"), ("Sell", "rating_sell"))
                if isinstance(company.get(k), int | float)
            }
            stat = "mean" if company.get("target_price_mean") else "median"
            views.append(
                {
                    "broker": label,
                    "source_kind": "aggregator",
                    "doc_id": f"terminal:{fn}",
                    "doc_title": fn,
                    "report_date": as_of,
                    "price_target": target,
                    "target_stat": stat,
                    "price_target_high": company.get("target_price_high"),
                    "price_target_low": company.get("target_price_low"),
                    "n": company.get("n_analysts"),
                    "median": company.get("target_price_median"),
                    "mean": company.get("target_price_mean"),
                    "low": company.get("target_price_low"),
                    "high": company.get("target_price_high"),
                    "n_analysts": company.get("n_analysts"),
                    "ratings": ratings,
                    "rating_score": company.get("rating_score"),
                    "rating_scale": company.get("rating_scale"),
                    "rating": ", ".join(f"{n} {k}" for k, n in ratings.items()) or None,
                    "valuation_method": None,
                    "quote": "",
                }
            )
        for key, unit in (("beta_adjusted", "x"), ("bond_yield", "pct")):
            if company.get(key) is not None:
                metric = "beta" if key == "beta_adjusted" else "cost_of_debt"
                rows.append(_row(label, fn, as_of, metric, "", company[key], unit))
    return {
        "company": company,
        "consensus": cons_p.get("consensus") or {},
        "estimates": cons_p.get("estimates") or [],
        "fiscal_years": cons_p.get("fiscal_years") or {},
        "fiscal_quarters": cons_p.get("fiscal_quarters") or {},
        "peers": peers_p.get("peers") or [],
        "peer_columns": peers_p.get("columns") or {},
        "peer_periods": peers_p.get("periods") or {},
        "history": hist_p.get("history") or {},
        "labels": {k: part_label(parts.get(k)) for k in PARTS if parts.get(k)},
        "rows": rows,
        "views": views,
    }


def _fmt(v: Any, unit: str) -> str:
    if not isinstance(v, int | float):
        return "-"
    if unit == "pct":
        return f"{v:.1%}"
    if unit == "usd_m":
        return f"${v:,.0f}M"
    if unit == "usd":
        return f"${v:,.2f}"
    return f"{v:,.2f}"


def estimate_row(e: dict[str, Any], label: str, filename: str, as_of: str) -> dict[str, Any]:
    """One Street row (the shared shape, erw.engine.consensus) for an estimate with its statistics."""
    value = e.get("mean") if e.get("mean") is not None else e.get("median")
    unit = str(e.get("unit") or "")
    stats = ", ".join(
        f"{st} {_fmt(e[st], unit)}" for st in ("mean", "median", "high", "low") if e.get(st) is not None
    )
    n = e.get("n")
    row = {
        **_row(label, filename, as_of, str(e["metric"]), str(e["period"]), value, unit),
        "mean": e.get("mean"),
        "median": e.get("median"),
        "low": e.get("low"),
        "high": e.get("high"),
        "n_analysts": n,
        "stat": "mean" if e.get("mean") is not None else "median",
        "quote": f"{e.get('label', e['metric'])} {e['period']}: {stats}"
        + (f", {n} estimates" if n else "")
        + (f" ({e['cell']})" if e.get("cell") else ""),
    }
    if e.get("basis"):
        row["basis"] = e["basis"]
        row["basis_note"] = f"Basis stated in the {label.replace(' consensus', '')} export."
    else:
        row["basis_unstated"] = True  # never read as GAAP by default (erw.engine.basis.clean)
    return row


def _row(
    label: str, filename: str, as_of: str, metric: str, period: str, value: Any, unit: str
) -> dict[str, Any]:
    return {
        "broker": label,
        "source_kind": "aggregator",
        "doc_id": f"terminal:{filename}",
        "doc_title": filename,
        "report_date": as_of,
        "metric": metric,
        "period": period,
        "value": value,
        "unit": STREET_UNITS.get(unit, unit),
        "page": "",
        "quote": "",
    }
