"""Peer comps and multiple history for Stage 5 (pure functions).

``build`` joins the Stage 2 peers' SEC fundamentals (``inputs.peer_set``, from the agent) with the terminal
export's forward estimates and prices (``erw.ingest.terminal_export``), and returns:

* ``rows``: one per peer with forward multiples, growth, margins and ROE, each labelled with its source;
* ``stats``: per multiple, the peer median, mean, quartiles and count;
* ``fits``: per multiple, the least-squares line of the multiple on growth across peers (EPS growth for
  P/E, revenue growth for EV multiples, ROE for P/B) and the multiple implied at the company's own growth;
* ``company``: the company's growth / ROE from the Stage 4 model and its current multiples.

``bands`` turns the terminal's multiple history into mean and +-1 standard deviation per multiple.
"""

from __future__ import annotations

import re
from datetime import date
from statistics import mean, median
from typing import Any

from erw.engine import target as tg

MIN_COMPS = 3  # fewer valuation comps than this: competitor-only peers count too

# method key -> (peer column, x for the fit, x label)
MULTIPLE_COLS: dict[str, tuple[str, str, str]] = {
    "pe": ("pe_ntm", "eps_growth", "EPS growth FY1 to FY2"),
    "ev_ebitda": ("ev_ebitda_ntm", "revenue_growth", "Revenue growth FY1 to FY2"),
    "ev_ebit": ("ev_ebit_ntm", "revenue_growth", "Revenue growth FY1 to FY2"),
    "ev_sales": ("ev_sales_ntm", "revenue_growth", "Revenue growth FY1 to FY2"),
    "ev_fcf": ("ev_fcf_ntm", "revenue_growth", "Revenue growth FY1 to FY2"),
    "p_b": ("p_b", "roe", "Return on equity"),
    "p_tbv": ("p_tbv", "rotce", "Return on tangible common equity"),
    "p_ffo": ("p_ffo_ntm", "revenue_growth", "Revenue growth FY1 to FY2"),
}


# forward column -> the trailing one built from the share price and the last 10-K
TRAILING = {
    "pe_ntm": "pe_ttm",
    "ev_ebitda_ntm": "ev_ebitda_ttm",
    "ev_sales_ntm": "ev_sales_ttm",
    "p_b": "p_b_ttm",
}

# how brokers write the method behind a price target, most specific first
BROKER_METHOD_WORDS: list[tuple[str, tuple[str, ...]]] = [
    ("ev_ebitda", ("ev/ebitda", "ebitda")),
    ("ev_fcf", ("ev/fcf", "fcf", "free cash flow")),
    ("ev_sales", ("ev/sales", "ev/revenue", "ev/s", "sales", "revenue")),
    ("ev_ebit", ("ev/ebit", "ebit")),
    ("p_ffo", ("p/affo", "p/ffo", "affo", "ffo")),
    ("p_b", ("p/tbv", "p/b", "book")),
    ("pe", ("p/e", "pe ", "eps", "earnings")),
]
_X = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)\s?x\b", re.I)


def broker_multiples(views: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Target multiples the brokers state for their price targets, by method: {method: {median, n,
    brokers: [{broker, multiple, report_date, text}]}}. Read from each view's ``valuation_method`` text
    ("7x CY27 EV/FCF"); a view without a multiple and a recognised method is left out."""
    found: dict[str, list[dict[str, Any]]] = {}
    for v in views or []:
        text = str((v or {}).get("valuation_method") or "")
        if not text or v.get("peer") or v.get("source_kind") == "aggregator":
            continue
        m = _X.search(text)
        low = text.lower()
        method = next((k for k, words in BROKER_METHOD_WORDS if any(w in low for w in words)), None)
        if not m or not method:
            continue
        found.setdefault(method, []).append(
            {
                "broker": v.get("broker", ""),
                "multiple": float(m.group(1)),
                "report_date": v.get("report_date", ""),
                "text": text[:160],
            }
        )
    return {
        k: {"median": median([b["multiple"] for b in rows]), "n": len(rows), "brokers": rows}
        for k, rows in found.items()
    }


def _quart(v: list[float]) -> tuple[float, float]:
    s = sorted(v)
    if len(s) == 1:
        return s[0], s[0]

    def pct(p: float) -> float:
        k = (len(s) - 1) * p
        lo, hi = int(k), min(int(k) + 1, len(s) - 1)
        return s[lo] + (s[hi] - s[lo]) * (k - lo)

    return pct(0.25), pct(0.75)


def company_x(forecast: dict[str, Any]) -> dict[str, float | None]:
    s = tg.series(forecast, "base", date.today())
    if not s:
        return {}

    def g(xs: list[float | None]) -> float | None:
        a, b = (xs[1], xs[2]) if len(xs) > 2 else (None, None)
        return b / a - 1 if a and b is not None and a > 0 else None

    roe = None
    if len(s["net_income"]) > 1 and s["net_income"][1] is not None and s["equity"][0]:
        roe = s["net_income"][1] / s["equity"][0]
    return {
        "revenue_growth": g(s["revenue"]),
        "eps_growth": g(s["eps"]),
        "roe": roe,
        "rotce": _rotce(forecast),
    }


def _rotce(forecast: dict[str, Any]) -> float | None:
    """The first forecast year's ROTCE of a bank-template model (``statements.base.ratios.rotce``, index 0
    the reported year). None for any other model: never ROE in its place."""
    st = ((forecast or {}).get("statements") or {}).get("base") or {}
    if st.get("template") != "bank":
        return None
    vals = (st.get("ratios") or {}).get("rotce") or []
    v = vals[1] if len(vals) > 1 else None
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def build(
    terminal: dict[str, Any] | None,
    peer_set: list[dict[str, Any]] | None,
    forecast: dict[str, Any],
    ticker: str = "",
    stage2_peers: list[Any] | None = None,
) -> dict[str, Any]:
    """``stage2_peers``: tickers, or the Stage 2 peer dicts (their ``relation`` is read: a peer named only
    as a business ``competitor``, never used as a valuation comp, is shown but kept out of the median and
    the fit while at least ``MIN_COMPS`` valuation comps remain)."""
    term = terminal or {}
    by_t: dict[str, dict[str, Any]] = {}
    relation: dict[str, str] = {}
    for p in stage2_peers or []:
        t = str(p.get("ticker") if isinstance(p, dict) else p or "").strip().upper()
        if t:
            relation[t] = str(p.get("relation") or "") if isinstance(p, dict) else ""
    allowed = set(relation)
    for p in peer_set or []:
        t = str(p.get("ticker") or "").upper()
        if t:
            by_t[t] = {**p, "ticker": t, "sources": [p.get("source", "SEC")]}
    label = (
        (term.get("labels") or {}).get("peers") or f"{term.get('source')} as of {term.get('as_of')}"
        if term
        else ""
    )
    for p in term.get("peers") or []:
        t = str(p.get("ticker") or "").upper().split()[0]
        if not t or t == ticker.upper():
            continue
        row = by_t.setdefault(t, {"ticker": t, "sources": []})
        for k, v in p.items():
            if v is not None and k != "ticker":
                row[k] = v  # forward data from the terminal wins over SEC trailing data
        row["sources"].append(label)
    rows = list(by_t.values())
    for r in rows:
        r["in_stage2"] = (
            not allowed or r["ticker"] in allowed
        )  # terminal rows outside the Stage 2 set are flagged
        r["relation"] = relation.get(r["ticker"], "")
    comps_only = [r for r in rows if r["relation"] != "competitor"]
    use_competitors = len(comps_only) < MIN_COMPS
    for r in rows:
        # terminal peers outside the Stage 2 set still count (the analyst exported them); they are flagged
        r["in_stats"] = use_competitors or r["relation"] != "competitor"
        if not r["in_stats"]:
            r["excluded_reason"] = (
                "Named as a business competitor, not used as a valuation comp: shown, not in the median "
                "or the fit."
            )
    rows.sort(key=lambda r: (not r["in_stats"], not r["in_stage2"], r["ticker"]))
    used = [r for r in rows if r["in_stats"]] or rows
    cx = company_x(forecast)
    stats: dict[str, Any] = {}
    fits: dict[str, Any] = {}
    trailing_used = False
    for m, (col, xk, xl) in MULTIPLE_COLS.items():
        basis = "forward"
        if not any(isinstance(r.get(col), int | float) for r in rows) and col in TRAILING:
            # no forward multiple for anyone: fall back to trailing, never mix the two in one column
            for r in rows:
                if isinstance(r.get(TRAILING[col]), int | float):
                    r[col] = r[TRAILING[col]]
                    r.setdefault("trailing_cols", []).append(col)
                    basis = "trailing"
        vals = [float(r[col]) for r in used if isinstance(r.get(col), int | float) and r[col] > 0]
        if not vals:
            continue
        trailing_used = trailing_used or basis == "trailing"
        p25, p75 = _quart(vals)
        stats[m] = {
            "median": median(vals),
            "mean": mean(vals),
            "p25": p25,
            "p75": p75,
            "n": len(vals),
            "column": col,
            "basis": basis,
        }
        pts = [
            (float(r[xk]), float(r[col]))
            for r in used
            if isinstance(r.get(xk), int | float) and isinstance(r.get(col), int | float) and r[col] > 0
        ]
        fit = tg.peer_fit(pts, cx.get(xk))
        fit.update(
            x=xk,
            x_label=xl,
            points=[
                {"ticker": r["ticker"], "x": r[xk], "y": r[col]}
                for r in used
                if isinstance(r.get(xk), int | float) and isinstance(r.get(col), int | float) and r[col] > 0
            ],
        )
        fits[m] = fit
    return {
        "rows": rows,
        "stats": stats,
        "fits": fits,
        "company": {"ticker": ticker.upper(), **cx},
        "source": label or "SEC filings (trailing; import a terminal export for forward multiples)",
        "trailing_note": (
            "Multiples marked trailing use the latest share price and the last fiscal year's results "
            "(10-K), because no forward estimate is loaded for them."
            if trailing_used
            else ""
        ),
        "as_of": ((term.get("parts") or {}).get("peers") or {}).get("as_of") or term.get("as_of", ""),
    }


def bands(terminal: dict[str, Any] | None, ticker: str) -> dict[str, Any]:
    hist = ((terminal or {}).get("history") or {}).get(ticker.upper()) or {}
    out: dict[str, Any] = {}
    for m, s in hist.items():
        b = tg.band(s.get("values") or [])
        if b:
            out[m] = {
                **b,
                "dates": s["dates"],
                "values": s["values"],
                "source": (
                    ((terminal or {}).get("labels") or {}).get("history")
                    or f"{terminal.get('source')} as of {terminal.get('as_of')}"
                    if terminal
                    else ""
                ),
            }
    return out
