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
from datetime import date, timedelta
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
    context: dict[str, str] = {}  # ticker -> why it is context only (erw.services.peer_quality)
    for p in stage2_peers or []:
        t = str(p.get("ticker") if isinstance(p, dict) else p or "").strip().upper()
        if t:
            relation[t] = str(p.get("relation") or "") if isinstance(p, dict) else ""
            if isinstance(p, dict) and p.get("context_only") and not p.get("quality_override"):
                context[t] = str(p.get("context_reason") or "not a usable valuation comp")
    for p in peer_set or []:
        if p.get("context_only") and p.get("ticker"):
            context.setdefault(str(p["ticker"]).upper(), str(p.get("context_reason") or "not a usable comp"))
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
        if r["ticker"] in context:
            # a peer that fails the quality filter never sets a multiple, however few comps remain
            r["in_stats"], r["context_only"] = False, True
            r["excluded_reason"] = (
                f"Context only: {context[r['ticker']]}. Shown, not in the median or the fit."
            )
    rows.sort(key=lambda r: (not r["in_stats"], not r["in_stage2"], r["ticker"]))
    used = [r for r in rows if r["in_stats"]] or [r for r in rows if not r.get("context_only")]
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


# ------------------------------------------------------------------ the company's own historical multiple
# method -> (the per-year figure it is measured on, True when the multiple is on enterprise value)
OWN_HISTORY_METRIC = {
    "pe": ("eps", False),
    "p_b": ("book_per_share", False),
    "ev_sales": ("revenue", True),
    "ev_ebitda": ("ebitda", True),
    "ev_ebit": ("ebit", True),
    "ev_fcf": ("fcf", True),
}
SPLIT_JUMP = 1.8  # a diluted share count that changes by this factor in a year is a split, not issuance
FILING_LAG_DAYS = 60  # a fiscal year's figures are known to the market about this long after it ends
MIN_HISTORY_YEARS = 3
MIN_HISTORY_PRICES = 52


def own_history_multiple(
    method: str,
    prices: list[tuple[str, float]],
    years: list[dict[str, Any]],
    price_source: str = "",
    current_shares: float | None = None,
) -> dict[str, Any]:
    """The range the company's own shares have traded at on a trailing multiple: each weekly close against
    the latest fiscal year reported before it (``years``, oldest first: ``end`` plus revenue, ebitda, ebit,
    fcf, eps, equity, shares, debt, cash, securities in $M / M shares / $ per share).

    ``{median, low, high, last, n, years, basis: "trailing", source}`` (low / high = the quartiles), or
    ``{unavailable: why}``: fewer than three reported years or a year of prices, a figure that is not
    positive, or a share count that jumps like a stock split (the price history is split-adjusted, the
    reported share counts and EPS are not, so the two cannot be put together; nothing is guessed)."""
    if method not in OWN_HISTORY_METRIC:
        return {"unavailable": "No reported figure to measure this multiple on in the company's history."}
    key, on_ev = OWN_HISTORY_METRIC[method]
    rows = sorted((y for y in years if y.get("end")), key=lambda y: str(y["end"]))
    counts = [(str(y["end"]), float(y["shares"])) for y in rows if _pos(y.get("shares"))]
    if len(counts) < 2:
        return {
            "unavailable": "Fewer than two reported diluted share counts: a stock split in the price history "
            "cannot be ruled out, so no historical multiple is computed."
        }
    if _pos(current_shares):
        counts.append(("today (Stage 5 share count)", float(current_shares or 0.0)))
    for (e0, s0), (e1, s1) in zip(counts, counts[1:], strict=False):
        if s1 / s0 >= SPLIT_JUMP or s0 / s1 >= SPLIT_JUMP:
            return {
                "unavailable": f"The diluted share count changes {max(s1 / s0, s0 / s1):.1f}x between "
                f"{e0} and {e1}: a stock split is likely. The price history is split-adjusted and the "
                "reported share counts are not, so no historical multiple is computed."
            }
    pts: list[tuple[str, float, float | None, float | None]] = []  # known from, figure, shares, net debt
    for y in rows:
        shares = float(y["shares"]) if _pos(y.get("shares")) else None
        if key == "book_per_share":
            fig = float(y["equity"]) / shares if _pos(y.get("equity")) and shares else None
        else:
            fig = float(y[key]) if _pos(y.get(key)) else None
        if fig is None or (on_ev and shares is None):
            continue
        net_debt = (
            float(y.get("debt") or 0.0) - float(y.get("cash") or 0.0) - float(y.get("securities") or 0.0)
        )
        known = (date.fromisoformat(str(y["end"])[:10]) + timedelta(days=FILING_LAG_DAYS)).isoformat()
        pts.append((known, fig, shares, net_debt if on_ev else None))
    if len(pts) < MIN_HISTORY_YEARS:
        return {
            "unavailable": f"{len(pts)} reported year(s) with a positive figure for this multiple; "
            f"{MIN_HISTORY_YEARS} needed for a historical range."
        }
    mult: list[float] = []
    for t, p in prices:
        prior = [x for x in pts if x[0] <= str(t)[:10]]
        if not prior or not p or p <= 0:
            continue
        _, f0, sh0, nd0 = prior[-1]
        m = (p * (sh0 or 0.0) + (nd0 or 0.0)) / f0 if on_ev else p / f0
        if m > 0:
            mult.append(m)
    if len(mult) < MIN_HISTORY_PRICES:
        return {
            "unavailable": f"{len(mult)} weekly prices line up with reported figures; "
            f"{MIN_HISTORY_PRICES} needed for a historical range."
        }
    lo, hi = _quart(mult)
    first = min(str(t)[:10] for t, _ in prices)
    return {
        "median": median(mult),
        "low": lo,
        "high": hi,
        "last": mult[-1],
        "n": len(mult),
        "years": len(pts),
        "basis": "trailing",
        "source": f"{len(mult)} weekly closes since {first} ({price_source or 'price history'}) against the "
        f"latest fiscal year reported before each (SEC filings, Stage 3; {len(pts)} years)",
    }


def case_factors(
    own: dict[str, Any] | None, peers: dict[str, Any] | None, broker: dict[str, Any] | None
) -> dict[str, Any]:
    """How far the target multiple moves in the downside and the upside case: ``{downside: {factor, kind,
    text}, upside: {...}}``, or ``{unavailable: why}``.

    From the first source that has a range: the company's own trailing multiple (the lower and upper
    quartile of its weekly history against its median), the peers' quartiles against their median, then the
    lowest and highest broker target multiple against theirs. It is a ratio, so it applies to a base multiple
    from any source, forward or trailing. The upside never moves further than the downside: an unusually
    high multiple is mostly one the company has outgrown."""
    why: list[str] = []
    for kind, name, r in (
        ("own_history", "the company's own trailing multiple", own or {}),
        ("peers", "the peers' trailing multiples", peers or {}),
        ("brokers", "the brokers' target multiples", broker or {}),
    ):
        m, low, high = (float(r[k]) if _pos(r.get(k)) else 0.0 for k in ("median", "low", "high"))
        if not (m and low and high) or not (low < m or high > m):
            why.append(f"{name}: {str(r.get('unavailable') or 'no range').rstrip('.')}")
            continue
        ends = ("lowest", "highest") if kind == "brokers" else ("lower quartile", "upper quartile")
        down = low / m
        up = min(high / m, 1 / down) if down < 1 else high / m
        src = str(r.get("source") or "")
        held = f", held at x{up:.2f}, as far as the downside moves" if up < high / m - 1e-9 else ""
        return {
            "downside": {
                "factor": round(down, 4),
                "kind": kind,
                "text": f"{ends[0]} of {name}, {low:.1f}x against a median of {m:.1f}x ({src})",
            },
            "upside": {
                "factor": round(up, 4),
                "kind": kind,
                "text": f"{ends[1]} of {name}, {high:.1f}x against a median of {m:.1f}x{held} ({src})",
            },
        }
    return {"unavailable": "; ".join(why)}


def _pos(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and v > 0


def trailing_peer_multiple(method: str, peer_set: list[dict[str, Any]] | None) -> dict[str, Any]:
    """The peers' median trailing multiple from their SEC figures and latest prices (``inputs.peer_set``):
    ``{median, n, peers, basis: "trailing", source}`` or ``{unavailable: why}``. Peers marked context only
    are left out; fewer than three with a positive multiple is not a median."""
    vals: list[tuple[str, float]] = []
    for p in peer_set or []:
        if not isinstance(p, dict) or p.get("context_only"):
            continue
        ev = p.get("ev")
        x: Any = None
        if method == "pe":
            x = p.get("pe_ttm")
        elif method == "p_b":
            x = p.get("p_b_ttm")
        elif method == "ev_sales":
            x = p.get("ev_sales_ttm")
        elif method == "ev_ebitda":
            x = p.get("ev_ebitda_ttm")
        elif method == "ev_ebit" and _pos(ev) and _pos(p.get("operating_income")):
            x = float(ev or 0.0) / float(p["operating_income"])
        elif method == "ev_fcf" and _pos(ev) and _pos(p.get("fcf")):
            x = float(ev or 0.0) / float(p["fcf"])
        if _pos(x):
            vals.append((str(p.get("ticker") or p.get("name") or "?"), float(x)))
    if len(vals) < 3:
        return {
            "unavailable": f"{len(vals)} Stage 2 peer(s) have a positive trailing multiple of this kind; "
            "3 needed for a median."
        }
    lo, hi = _quart([v for _, v in vals])
    return {
        "median": median(v for _, v in vals),
        "low": lo,
        "high": hi,
        "n": len(vals),
        "peers": [t for t, _ in vals],
        "basis": "trailing",
        "source": f"median trailing multiple of {len(vals)} Stage 2 peers ({', '.join(t for t, _ in vals)}; "
        "latest annual reports on SEC EDGAR at the latest share price)",
    }
