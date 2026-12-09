"""Tables in terminal exports as they come off the screen (Bloomberg RV / EQS / EE, Capital IQ Comparable
Companies, FactSet comps), read by their headers rather than by position (pure; no I/O).

Exports differ in where the table starts, how many header rows it has (Capital IQ puts "NTM" above "P/E"),
how a column names its period ("P/E BF", "NTM P/E", "P/E 2027E", "Fwd P/E", "P/E FY1") and its units
("Market Cap ($mm)", "Mkt Cap (B)"). The reader:

* finds the header row (one or two rows) with a ticker or name column and the most recognised columns;
* maps each column to a peer key (``pe_ntm``, ``ev_ebitda_ntm``, ``revenue_fy1`` ...) only when the header
  says both the measure and, for estimates and multiples on earnings, the period. A "P/E" column with no
  period could be trailing or forward: it is **not read**, and the reason is listed, so a trailing
  multiple never becomes a forward one;
* reads money columns in $ millions, from the column's own unit or the table's ("in millions"); a money
  column whose values cannot be $ millions (a market cap above $20 trillion) is refused, not rescaled;
* skips summary rows (Median, Mean, High, Low) and keeps the vendor's ticker without its suffix
  ("ADBE US Equity", "NasdaqGS:ADBE", "ADBE-US" -> ADBE).

Every column left out is returned with its reason (``unread``), for the import's "what was not read" list.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# ------------------------------------------------------------------ cells
NA = {
    "",
    "N/A",
    "NA",
    "#N/A",
    "#N/A N/A",
    "#N/A FIELD NOT APPLICABLE",
    "--",
    "-",
    "—",
    "–",
    "NM",
    "N.M.",
    "NMF",
}


def num(v: Any) -> float | None:
    """A cell as a number: ``25.3x``, ``(1,234)``, ``12.5%`` (-> 0.125), ``$330``; None for NA / text."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int | float):
        return float(v)
    s = str(v).strip().replace(",", "").replace("$", "").replace("−", "-")
    if s.upper() in NA or s.upper().startswith("#N/A"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()").strip()
    pct = s.endswith("%")
    s = s.rstrip("%").strip()
    if s.lower().endswith("x"):
        s = s[:-1].strip()
    try:
        x = float(s)
    except ValueError:
        return None
    x = -x if neg else x
    return x / 100 if pct else x


def norm(text: Any) -> str:
    t = str(text or "").replace("\n", " ").lower()
    t = t.replace("_", " ").replace("&", " and ")
    return re.sub(r"\s+", " ", t).strip()


_SUFFIX = re.compile(r"\s+(?:US|UN|UW|UQ|UA|UR|UP|UV|UF)?\s*(?:EQUITY|EQ)?$", re.I)
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9]{0,5}(?:[.\-/][A-Z])?$")
SUMMARY_ROW = re.compile(
    r"^(median|mean|average|avg|high|low|max(imum)?|min(imum)?|total|sum|count|std|"
    r"standard deviation|peer (median|mean|average)|summary statistics)\b",
    re.I,
)


def ticker(v: Any, in_name: bool = False) -> str:
    """The US ticker in a vendor identifier, or "" when none is recognisable. ``in_name``: the cell is a
    company name, so only a ticker in parentheses counts ("Adobe Inc. (NasdaqGS:ADBE)"), never a word."""
    s = str(v or "").strip()
    if not s:
        return ""
    m = re.search(r"\(([A-Za-z]+:)?([A-Za-z][A-Za-z0-9.\-]{0,7})\)\s*$", s)  # "Adobe Inc. (NasdaqGS:ADBE)"
    if m and (m.group(1) or TICKER_RE.match(m.group(2).upper())):
        s = m.group(2)
    elif in_name:
        return ""
    if ":" in s:
        s = s.split(":")[-1]
    s = s.strip().upper()
    s = re.sub(r"\s+(US|UN|UW|UQ|UA|UR|UP|UV|UF)(\s+EQUITY)?$", "", s)
    s = re.sub(r"\s+EQUITY$", "", s)
    s = re.sub(r"-(US|USA)$", "", s)
    s = s.split()[0] if s.split() else ""
    return s if TICKER_RE.match(s) else ""


# ------------------------------------------------------------------ header classification
FWD = r"(?:ntm|bf|blended|fwd|forward|next ?12|nxt ?12|n12m|12m ?fwd|1fy|fy ?1|fy ?\+ ?1|est|best|current year|cy ?1)"  # noqa: E501
FY2 = r"(?:2fy|fy ?2|fy ?\+ ?2|next year|nxt yr|next yr)"
TTM = r"(?:ltm|ttm|trailing|last ?12|t12m|hist(?:orical)?|actual|reported)"
YEAR_E = r"(?:fy ?)?'?((?:20)?\d{2})\s?e\b"

EV_OVER = (
    r"\b(?:ev|tev|enterprise value|entrpr val) ?(?:/|to) ?"
    r"(?:(?:best|ntm|ltm|ttm|fwd|forward|next 12m?|fy ?\+?[12]|20\d\de) )?(?:total )?"
)

# (base key, pattern on the normalised header, needs a period). Specific patterns first.
BASES: list[tuple[str, str, bool]] = [
    (
        "ticker",
        r"^(?:bbg |bloomberg |fds |factset |ciq |exchange ?: "
        r"?)?(?:ticker|symbol|security|identifier|id)(?: symbol)?$",
        False,
    ),
    (
        "name",
        r"^(?:company|company name|name|short name|security name|issuer|entity name|long comp name)$",
        False,
    ),
    ("ev_ebitda", EV_OVER + r"(?:adj(?:usted)? )?ebitda\b", True),
    ("ev_ebit", EV_OVER + r"ebit\b(?!da)", True),
    ("ev_sales", EV_OVER + r"(?:sales|revenues?|total rev(?:enue)?s?)\b", True),
    ("ev_fcf", EV_OVER + r"(?:fcf|free cash flow)\b", True),
    ("p_ffo", r"\bp(?:rice)? ?/ ?a?ffo\b|price to a?ffo", True),
    ("p_tbv", r"\bp(?:rice)? ?/ ?(?:tbv|tangible book)|price to tangible book|\bptbv\b", False),
    ("p_b", r"\bp(?:rice)? ?/ ?(?:b|bv|book(?: value)?)\b|price to book|px to book|\bpbv\b", False),
    ("pe", r"\bp(?:rice)? ?/ ?e(?:ps)?\b|\bpe ratio\b|price ?/ ?earnings|price to earnings|\bp/e\b", True),
    ("revenue_growth", r"(?:revenue|sales|rev)\b.*\bgrowth\b|\bgrowth\b.*\b(?:revenue|sales)\b", True),
    ("eps_growth", r"\beps\b.*\bgrowth\b|\bgrowth\b.*\beps\b|earnings growth", True),
    ("ebitda_margin", r"ebitda margin", True),
    ("operating_margin", r"(?:ebit|operating) margin", True),
    ("rotce", r"\brotce\b|return on (?:average )?tangible (?:common )?equity", False),
    ("roe", r"\broe\b|return on (?:average |common )*equity", False),
    ("dividend_yield", r"div(?:idend)?\.? yield|\bdvd yld\b|\beqy dvd yld\b", False),
    ("tbvps", r"tangible book (?:value )?(?:per share|/ ?sh)|\btbvps\b|\btbv/sh", False),
    ("bvps", r"\bbook (?:value )?(?:per share|/ ?sh)|\bbvps\b|\bbps\b", False),
    ("eps", r"\beps\b|earnings per share", True),
    ("ebitda", r"\bebitda\b", True),
    ("ebit", r"\bebit\b|operating income", True),
    ("fcf", r"\bfcf\b|free cash flow", True),
    ("ffo_ps", r"\bffo\b", True),
    ("revenue", r"\b(?:revenues?|sales|total rev)\b", True),
    ("net_debt", r"\bnet debt\b", False),
    (
        "enterprise_value",
        r"^(?:ev|tev|enterprise value|total enterprise value|curr entp val|entrpr val)\b",
        False,
    ),
    ("market_cap", r"market cap|mkt cap|market value|cur mkt cap|equity value|mkt val", False),
    ("price", r"^(?:(?:last |share |stock |closing )?price|px last|last|close|px)\b", False),
]
MONEY = {"market_cap", "enterprise_value", "net_debt", "revenue", "ebitda", "ebit", "fcf"}
PCT = {"revenue_growth", "eps_growth", "ebitda_margin", "operating_margin", "roe", "rotce", "dividend_yield"}
# base + period -> peer key (as in erw.ingest.terminal_export.PEER_FIELDS)
FORWARD_KEY = {
    "pe": "pe_ntm",
    "ev_ebitda": "ev_ebitda_ntm",
    "ev_ebit": "ev_ebit_ntm",
    "ev_sales": "ev_sales_ntm",
    "ev_fcf": "ev_fcf_ntm",
    "p_ffo": "p_ffo_ntm",
    "eps": "eps_ntm",
    "revenue": "revenue_ntm",
    "ebitda": "ebitda_ntm",
    "ebit": "ebit_ntm",
    "fcf": "fcf_ntm",
    "ffo_ps": "ffo_ps_ntm",
    "revenue_growth": "revenue_growth",
    "eps_growth": "eps_growth",
    "ebitda_margin": "ebitda_margin",
    "operating_margin": "operating_margin",
}
LABEL = {
    "pe": "P/E",
    "ev_ebitda": "EV/EBITDA",
    "ev_ebit": "EV/EBIT",
    "ev_sales": "EV/Sales",
    "ev_fcf": "EV/FCF",
    "p_ffo": "P/FFO",
    "p_b": "P/B",
    "p_tbv": "P/TBV",
    "eps": "EPS",
    "revenue": "revenue",
    "ebitda": "EBITDA",
    "ebit": "EBIT",
    "fcf": "FCF",
    "ffo_ps": "FFO per share",
    "revenue_growth": "revenue growth",
    "eps_growth": "EPS growth",
    "ebitda_margin": "EBITDA margin",
    "operating_margin": "operating margin",
    "roe": "ROE",
    "rotce": "ROTCE",
    "dividend_yield": "dividend yield",
    "bvps": "book value per share",
    "tbvps": "tangible book value per share",
    "net_debt": "net debt",
    "enterprise_value": "EV",
    "market_cap": "market cap",
    "price": "price",
}


def period_of(h: str) -> str:
    """'ntm', 'fy1', 'fy2', 'ttm', 'Y2027' or '' from a normalised header."""
    if re.search(rf"\b{TTM}\b", h):
        return "ttm"
    if re.search(rf"\b{FY2}\b", h):
        return "fy2"
    if re.search(r"\b(?:ntm|bf|blended|next ?12|nxt ?12|n12m|12m ?fwd)\b", h):
        return "ntm"
    m = re.search(rf"\b{YEAR_E}", h)
    if m:
        y = int(m.group(1))
        return f"Y{y + 2000 if y < 100 else y}"
    if re.search(rf"\b{FWD}\b", h):
        return "fy1" if re.search(r"\b(?:1fy|fy ?1|fy ?\+ ?1|current year|cy ?1)\b", h) else "ntm"
    return ""


def classify(header: str) -> tuple[str, str]:
    """(base, period) for one header; base "" when the column is not a measure the comps use."""
    h = norm(header)
    if not h:
        return "", ""
    for base, pat, _needs in BASES:
        if re.search(pat, h):
            return base, period_of(h)
    return "", ""


def unit_scale(header: str) -> float | None:
    """$ millions per unit stated in a header ("($mm)" -> 1, "(B)" -> 1000), None when not stated."""
    h = norm(header)
    if re.search(r"\b(?:bn|bil|billions?|\$b|usd ?b)\b|\(b\)", h):
        return 1000.0
    if re.search(r"\b(?:mm|mn|mil|millions?|\$m|usd ?m|\$mm)\b|\(m\)", h):
        return 1.0
    if re.search(r"\b(?:thousands?|\$k|000s)\b|\(k\)", h):
        return 0.001
    return None


@dataclass
class PeerTable:
    peers: list[dict[str, Any]] = field(default_factory=list)
    columns: dict[str, str] = field(default_factory=dict)  # peer key -> the header it came from
    periods: dict[str, str] = field(default_factory=dict)  # peer key -> period as the header gave it
    unread: list[str] = field(default_factory=list)  # "<header>: <why>"
    header_row: int = -1


def _headers(rows: list[list[Any]], i: int) -> list[str]:
    """Row ``i`` as headers, with the row above folded in where it labels a group (Capital IQ "NTM" over
    "P/E"; merged cells are filled rightwards)."""
    cur = [str(v or "").strip() for v in rows[i]]
    if i == 0:
        return cur
    above = [str(v or "").strip() for v in rows[i - 1]]
    if sum(1 for a in above if a) == 0 or num_count(rows[i - 1]) > 1:
        return cur
    filled, last = [], ""
    for j in range(len(cur)):
        a = above[j] if j < len(above) else ""
        last = a or last
        filled.append(last)
    return [
        f"{a} {c}".strip() if c and a and a.lower() not in c.lower() else c
        for a, c in zip(filled, cur, strict=False)
    ]


def num_count(r: list[Any]) -> int:
    return sum(1 for v in r if num(v) is not None)


def _score(headers: list[str]) -> tuple[tuple[int, int], bool]:
    """((measure columns, of which with a period), has an identifier column)."""
    got = [classify(h) for h in headers]
    has_id = any(b in ("ticker", "name") for b, _p in got)
    measures = [(b, p) for b, p in got if b and b not in ("ticker", "name")]
    return (len(measures), sum(1 for _b, p in measures if p)), has_id


def find_header(rows: list[list[Any]], limit: int = 40) -> tuple[int, list[str]]:
    """The header row of a peer table: the row (with the one above folded in) with an identifier column
    and the most measure columns, at least two. (-1, []) when there is none."""
    best: tuple[int, list[str], tuple[int, int]] = (-1, [], (1, 0))
    for i, r in enumerate(rows[:limit]):
        if not r or num_count(r) > max(2, len(r) // 2):
            continue
        for hdr in ([str(v or "").strip() for v in r], _headers(rows, i)):
            n, has_id = _score(hdr)
            if has_id and n > best[2]:
                best = (i, hdr, n)
    return best[0], best[1]


def read_peers(rows: list[list[Any]], context: list[str] | None = None) -> PeerTable:
    """One peer table from a sheet (template or raw export). ``context``: text above the table (units)."""
    out = PeerTable()
    hi, headers = find_header(rows)
    if hi < 0:
        return out
    out.header_row = hi
    table_scale = unit_scale(" ".join(context or [])) or unit_scale(
        " ".join(str(v) for r in rows[:hi] for v in r if isinstance(v, str))
    )
    cols: dict[int, tuple[str, str]] = {}
    for j, h in enumerate(headers):
        base, period = classify(h)
        if base:
            cols[j] = (base, period)
        elif h and num_count([r[j] for r in rows[hi + 1 : hi + 30] if j < len(r)]) >= 2:
            out.unread.append(f"{h}: not a measure the comps use")
    needs = {b for b, _p, n in BASES if n}
    # choose, per base, the forward column: NTM, else FY1, else the earliest year estimate
    chosen: dict[str, tuple[int, str]] = {}
    second: dict[str, tuple[int, str]] = {}
    rank = {"ntm": 0, "fy1": 1}
    ltm: dict[str, int] = {}
    for j, (base, period) in cols.items():
        if base not in needs:
            chosen.setdefault(base, (j, period))
            continue
        if period == "ttm" and base == "revenue":
            ltm.setdefault(base, j)  # LTM revenue: the base of NTM growth, never a forward figure
            continue
        if period == "ttm":
            out.unread.append(f"{headers[j]}: trailing, not forward (kept out of the forward comps)")
            continue
        if not period:
            out.unread.append(
                f"{headers[j]}: no period in the header (trailing or forward?); rename it, e.g. "
                f"'{LABEL.get(base, base)} NTM' or '{LABEL.get(base, base)} LTM'"
            )
            continue
        if period == "fy2":
            second.setdefault(base, (j, period))
            continue
        r_new = rank.get(period, 2 + int(period[1:]) if period.startswith("Y") else 9)
        cur = chosen.get(base)
        r_cur = rank.get(cur[1], 2 + int(cur[1][1:]) if cur[1].startswith("Y") else 9) if cur else 99
        if r_new < r_cur:
            if cur and cur[1].startswith("Y"):
                second.setdefault(base, cur)
            chosen[base] = (j, period)
        elif period.startswith("Y") and base not in second:
            second[base] = (j, period)
    keymap: dict[int, str] = {}
    for base, (j, period) in chosen.items():
        key = FORWARD_KEY.get(base, base) if base in needs else base
        if base in ("eps", "revenue") and period != "ntm":
            key = f"{base}_fy1"
        keymap[j] = key
        out.columns[key] = headers[j]
        out.periods[key] = {"ntm": "NTM", "fy1": "FY1"}.get(
            period, period.replace("Y", "FY") if period else ""
        )
    for base, (j, period) in second.items():
        if base in ("eps", "revenue"):
            keymap[j] = f"{base}_fy2"
            out.columns[f"{base}_fy2"] = headers[j]
            out.periods[f"{base}_fy2"] = "FY2" if period == "fy2" else period.replace("Y", "FY")
    for base, j in ltm.items():
        keymap[j] = f"{base}_ltm"
        out.columns[f"{base}_ltm"] = headers[j]
        out.periods[f"{base}_ltm"] = "LTM"
    money_scale: dict[int, float] = {}
    for j in keymap:
        base = cols[j][0]
        if base in MONEY:
            money_scale[j] = unit_scale(headers[j]) or table_scale or 1.0
    id_j = next((j for j, k in keymap.items() if k == "ticker"), None)
    name_j = next((j for j, k in keymap.items() if k == "name"), None)
    blank_run = 0
    for r in rows[hi + 1 :]:
        if not r or all(v in (None, "") for v in r):
            blank_run += 1
            if blank_run >= 2 and out.peers:
                break
            continue
        blank_run = 0
        ident = str(r[id_j] if id_j is not None and id_j < len(r) else "").strip()
        nm = str(r[name_j] if name_j is not None and name_j < len(r) else "").strip()
        if SUMMARY_ROW.match(ident or nm) or SUMMARY_ROW.match(nm):
            continue
        t = ticker(ident) or ticker(nm, in_name=True)
        if not t:
            continue
        p: dict[str, Any] = {"ticker": t}
        if nm:
            p["name"] = nm
        for j, key in keymap.items():
            if key in ("ticker", "name") or j >= len(r):
                continue
            v = num(r[j])
            if v is None:
                continue
            base = cols[j][0]
            if base in PCT and abs(v) > 1.5 and not str(r[j]).strip().endswith("%"):
                v = v / 100
            if j in money_scale:
                v = v * money_scale[j]
            p[key] = v
        out.peers.append(p)
    money_keys = {keymap[j] for j in money_scale}
    big = max(
        (p[k] for p in out.peers for k in ("market_cap", "enterprise_value") if isinstance(p.get(k), float)),
        default=0.0,
    )
    if big > 2e7:  # above $20 trillion: these are not $ millions (raw dollars or thousands)
        out.unread.append(
            f"Money columns ({', '.join(out.columns[k] for k in sorted(money_keys) if k in out.columns)}): "
            f"values up to {big:,.0f} cannot be $ millions and the unit is not stated; add it to the header "
            "('Market Cap ($mm)') or the table title ('USD in millions') and upload again"
        )
        for p in out.peers:
            for k in money_keys:
                p.pop(k, None)
        for k in money_keys:
            out.columns.pop(k, None)
            out.periods.pop(k, None)
    return out
