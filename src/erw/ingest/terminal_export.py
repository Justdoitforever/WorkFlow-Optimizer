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
]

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
]
PERIOD_COLS = ("NTM", "FY1", "FY2", "FY3")
PERIOD_HELP = {
    "NTM": "Bloomberg BEST_FPERIOD_OVERRIDE=BF (blended forward 12m); CIQ period IQ_NTM; FactSet NTMA",
    "FY1": "BEST_FPERIOD_OVERRIDE=1FY; CIQ IQ_FY+1; FactSet ANNUAL, +1",
    "FY2": "=2FY; IQ_FY+2; +2",
    "FY3": "=3FY; IQ_FY+3; +3",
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
]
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
        "3. Put the fiscal years FY1-FY3 refer to in the 'Fiscal year' row of the Consensus sheet (e.g. 2027).",  # noqa: E501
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
    ws.append(["Metric", *PERIOD_COLS, "Unit", "Bloomberg", "Capital IQ", "FactSet", "Description"])
    ws.append(["Fiscal year", None, None, None, None, "", "e.g. 2027 under FY1", "", "", "fiscal year label"])
    for key, label, unit, bbg, ciq, fds, _m in CONSENSUS_FIELDS:
        ws.append([key, None, None, None, None, unit, bbg, ciq, fds, label])
    ws.append([])
    for p, h in PERIOD_HELP.items():
        ws.append([f"{p}:", h])
    _style(ws, head, fill, wrap, [14, 12, 12, 12, 12, 8, 26, 22, 30, 30])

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


def _sheets(data: bytes, filename: str) -> dict[str, list[list[Any]]]:
    if filename.lower().endswith(".csv"):
        import csv

        rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig", "replace"))))
        return {"consensus": [list(r) for r in rows]}
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    out = {}
    for ws in wb.worksheets:
        out[_key(ws.title)] = [list(r) for r in ws.iter_rows(values_only=True)]
    return out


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
        elif k in (
            "ticker",
            "source",
            "currency",
            "rating_sp",
            "rating_moodys",
            "bond_description",
            "beta_basis",
        ):
            out[k] = str(r[1]).strip()
        else:
            out[k] = _num(r[1], pct=k == "bond_yield")
    return out


def _consensus(
    rows: list[list[Any]], warnings: list[str]
) -> tuple[dict[str, dict[str, float]], dict[str, str]]:
    if not rows:
        return {}, {}
    head = [_key(h).upper() for h in rows[0]]
    cols = {p: head.index(p) for p in PERIOD_COLS if p in head}
    fy: dict[str, str] = {}
    metrics = {k for k, *_ in CONSENSUS_FIELDS}
    labels = {_key(f[1]): f[0] for f in CONSENSUS_FIELDS}
    out: dict[str, dict[str, float]] = {}
    for r in rows[1:]:
        if not r or r[0] is None:
            continue
        k = _key(r[0])
        if k in ("fiscal_year", "fy"):
            for p, j in cols.items():
                y = r[j] if j < len(r) else None
                if y not in (None, ""):
                    yy = int(float(str(y).upper().replace("FY", "").strip()))
                    fy[p] = f"FY{yy}"
            continue
        k = k if k in metrics else labels.get(k, "")
        if not k:
            continue
        vals = {p: v for p, j in cols.items() if j < len(r) and (v := _num(r[j])) is not None}
        if vals:
            out[k] = vals
    if out and not fy:
        warnings.append(
            "Consensus: no 'Fiscal year' row, so FY1-FY3 cannot be matched to Stage 4 years "
            "(NTM values still import)."
        )
    return out, fy


def _peers(rows: list[list[Any]], warnings: list[str]) -> list[dict[str, Any]]:
    if len(rows) < 2:
        return []
    keys = {k for k, *_ in PEER_FIELDS}
    by_header = {_key(h): k for k, h, _u in PEER_FIELDS}
    hdr_row = next((i for i, r in enumerate(rows[:3]) if r and _key(r[0]) == "ticker"), 0)
    header = [(_key(h) if _key(h) in keys else by_header.get(_key(h), "")) for h in rows[hdr_row]]
    if hdr_row == 0 and len(rows) > 1 and rows[1] and _key(rows[1][0]) == "ticker":
        header = [(_key(h) if _key(h) in keys else "") for h in rows[1]]
        hdr_row = 1
    out = []
    for r in rows[hdr_row + 1 :]:
        if not r or not r[0] or str(r[0]).startswith("("):
            continue
        p: dict[str, Any] = {}
        for k, v in zip(header, r, strict=False):
            if not k:
                continue
            p[k] = (
                str(v).strip().upper()
                if k == "ticker"
                else (str(v or "").strip() if k == "name" else _num(v, pct=k == "roe"))
            )
        if p.get("ticker"):
            out.append(fill_multiples(p))
    missing = [p["ticker"] for p in out if p.get("pe_ntm") is None and p.get("ev_ebitda_ntm") is None]
    if missing:
        warnings.append(
            f"Peers without a forward multiple (no price / EV / estimates): {', '.join(missing)}."
        )
    return out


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
    p["ev_fcf_ntm"] = p.get("ev_fcf_ntm") or div(ev, p.get("fcf_ntm"))
    p["p_ffo_ntm"] = p.get("p_ffo_ntm") or div(price, p.get("ffo_ps_ntm"))
    p["ev_ebit_ntm"] = p.get("ev_ebit_ntm") or div(ev, p.get("ebit_ntm"))
    if p.get("revenue_fy1") and p.get("revenue_fy2"):
        p["revenue_growth"] = p["revenue_fy2"] / p["revenue_fy1"] - 1
    if p.get("eps_fy1") and p.get("eps_fy2") and p["eps_fy1"] > 0:
        p["eps_growth"] = p["eps_fy2"] / p["eps_fy1"] - 1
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
        if not r or r[dj] in (None, ""):
            continue
        d = _date(r[dj])
        if not d:
            bad += 1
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


def parse(data: bytes, filename: str, ticker: str = "") -> dict[str, Any]:
    """Read and check a filled template. ``errors`` non-empty means: do not import."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        sheets = _sheets(data, filename)
    except Exception as e:
        return {"errors": [f"Not a readable Excel or CSV file: {e}"], "warnings": []}
    company = _company(sheets.get("company") or [])
    consensus, fy = _consensus(sheets.get("consensus") or [], warnings)
    peers = _peers(sheets.get("peers") or [], warnings)
    t = (ticker or company.get("ticker") or "").strip().upper()
    file_t = str(company.get("ticker") or "").strip().upper().split()[0] if company.get("ticker") else ""
    if ticker and file_t and file_t != ticker.upper():
        errors.append(f"The file is for {file_t}, but this run is {ticker.upper()}.")
    history = _history(sheets.get("multiplehistory") or sheets.get("multiple_history") or [], t, warnings)
    source = str(company.get("source") or "").strip()
    match = next((s for s in SOURCES if s.lower().replace(" ", "") in source.lower().replace(" ", "")), "")
    if not match:
        low = filename.lower()
        match = next(
            (s for s in SOURCES if s.lower().split()[0] in low or (s == "Capital IQ" and "ciq" in low)), ""
        )
        warnings.append(
            "Source not given on the Company sheet"
            + (f": taken as {match} from the file name." if match else "; labelled 'Terminal export'.")
        )
    source = match or "Terminal export"
    as_of = company.get("as_of") or ""
    if not as_of:
        as_of = date.today().isoformat()
        warnings.append(f"No as-of date on the Company sheet: labelled {as_of} (today).")
    elif as_of > date.today().isoformat():
        errors.append(f"As-of date {as_of} is in the future.")
    if not consensus and not peers and not history and not company.get("beta_adjusted"):
        errors.append(
            "Nothing to import: fill at least one of Consensus, Peers, MultipleHistory or the beta."
        )
    if company.get("price") is not None and company["price"] <= 0:
        errors.append("Share price must be positive.")
    eps = consensus.get("eps") or {}
    if eps.get("NTM") and eps.get("FY1") and eps.get("FY2"):
        lo, hi = sorted((eps["FY1"], eps["FY2"]))
        if not (lo * 0.9 <= eps["NTM"] <= hi * 1.1 or lo <= 0):
            warnings.append(
                f"EPS NTM {eps['NTM']:.2f} is outside FY1-FY2 ({eps['FY1']:.2f}-{eps['FY2']:.2f}): "
                "check the period settings (BF / IQ_NTM)."
            )
    rev = consensus.get("revenue") or {}
    if rev and company.get("market_cap") and max(rev.values()) < company["market_cap"] / 1e4:
        warnings.append("Revenue looks too small next to the market cap: is it in $ millions?")
    label = f"{source} consensus"
    rows: list[dict[str, Any]] = []
    street_metric = {k: m for k, *_rest, m in CONSENSUS_FIELDS}
    unit_of = {k: u for k, _l, u, *_ in CONSENSUS_FIELDS}
    for k, vals in consensus.items():
        for p, v in vals.items():
            period = fy.get(p) or p
            if period in PERIOD_COLS and p != "NTM":
                continue  # FY1 without a fiscal year label cannot be matched
            rows.append(_row(label, filename, as_of, street_metric[k], period, v, unit_of[k]))
    for pr in peers:
        for k, unit in (("revenue_fy1", "$m"), ("revenue_fy2", "$m"), ("eps_fy1", "$"), ("eps_fy2", "$")):
            if pr.get(k) is not None:
                rows.append(
                    {
                        **_row(label, filename, as_of, k.split("_")[0], k.split("_")[1].upper(), pr[k], unit),
                        "peer": pr["ticker"],
                    }
                )
    views = []
    if company.get("target_price_mean"):
        views.append(
            {
                "broker": label,
                "source_kind": "aggregator",
                "doc_id": f"terminal:{filename}",
                "doc_title": filename,
                "report_date": as_of,
                "price_target": company["target_price_mean"],
                "price_target_high": company.get("target_price_high"),
                "price_target_low": company.get("target_price_low"),
                "n": company.get("n_analysts"),
                "median": None,
                "low": company.get("target_price_low"),
                "high": company.get("target_price_high"),
                "n_analysts": company.get("n_analysts"),
                "rating": None,
                "valuation_method": None,
                "quote": "",
            }
        )
    for key, unit in (("beta_adjusted", "x"), ("bond_yield", "pct")):
        if company.get(key) is not None:
            metric = "beta" if key == "beta_adjusted" else "cost_of_debt"
            rows.append(_row(label, filename, as_of, metric, "", company[key], unit))
    return {
        "errors": errors,
        "warnings": warnings,
        "source": source,
        "as_of": as_of,
        "filename": filename,
        "ticker": t,
        "company": company,
        "consensus": consensus,
        "fiscal_years": fy,
        "peers": peers,
        "history": history,
        "rows": rows,
        "views": views,
    }


def _row(
    label: str, filename: str, as_of: str, metric: str, period: str, value: float, unit: str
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
