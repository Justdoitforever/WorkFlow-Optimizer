"""Load a company's reported figures by ticker for the M&A tab: SEC XBRL annual statements and the
app's free share-price source, through ``erw.services.peer_data`` (the same company file Stage 2's peers
and Stage 5's peer table use).

What is filled is what was read: the last fiscal year's revenue, EBITDA, net debt, book equity and
diluted shares, the last share price and the 52-week high and low of daily closes. Forward (next twelve
months) figures, forecasts and the tax rate are not in these sources and stay the analyst's to enter.
When the ticker list, the statements or the price cannot be read, nothing is filled for that part and the
message says which source failed: a ticker that could not be checked is never called "not listed".
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from erw.ingest.sec import SecClient, SecError
from erw.services import peer_data

# record field -> form field suffix, per side of the deal
_FIELDS = {
    "target": (
        ("net_debt", "net_debt"),
        ("ebitda", "ebitda_ltm"),
        ("revenue", "revenue_ltm"),
        ("equity", "book_equity"),
    ),
    "acquirer": (("net_debt", "net_debt"), ("ebitda", "ebitda")),
}


def _year_range(points: list[tuple[str, float]], today: date) -> tuple[float, float] | None:
    """(low, high) of the closes in the last 365 days, when they cover most of a year."""
    since = (today - timedelta(days=365)).isoformat()
    closes = [c for d, c in points if d >= since]
    if len(closes) < 150:  # a recent listing or a thin history: not a 52-week range
        return None
    return min(closes), max(closes)


def company(
    ticker: str, side: str = "target", client: SecClient | None = None, today: date | None = None
) -> dict[str, Any]:
    """{"values": {form key: value}, "notes": [...], "source": str}, or {"error": str} when nothing can
    be filled. ``side`` is "target" (keys ``t_*``) or "acquirer" (keys ``a_*``)."""
    t = peer_data._ticker_key(ticker or "")
    if not t:
        return {"error": "Enter a ticker."}
    client = client or peer_data._client()
    try:
        cik = peer_data.cik_for(t, client)
        if not cik:
            if peer_data.book(client) is None:
                return {
                    "error": f"{t} could not be checked: SEC's list of listed companies "
                    "(www.sec.gov/files/company_tickers.json) could not be read. Nothing was loaded."
                }
            return {"error": f"{t} is not in SEC's list of listed companies. Nothing was loaded."}
        rec = peer_data.cached(cik, client.cache_dir)
        if peer_data._stale(rec):
            rec = peer_data.fetch(cik, t, client)
    except SecError as exc:
        return {"error": f"SEC EDGAR could not be read for {t}: {exc}. Nothing was loaded."}
    if not rec or rec.get("status") != "loaded" or not isinstance(rec.get("data"), dict):
        return {"error": f"{t}: {(rec or {}).get('message') or 'no financial data'} Nothing was loaded."}
    f = rec["data"]
    if f.get("currency") != "USD" or str(f.get("form") or "").startswith("20-F"):
        return {
            "error": f"{t} ({f.get('name', '')}) reports in {f.get('currency')} on form {f.get('form')}: "
            "this tab works in US dollars per US share, so nothing was loaded."
        }
    p = "t_" if side == "target" else "a_"
    values: dict[str, Any] = {f"{p}name": f.get("name") or t}
    notes: list[str] = []
    for src, key in _FIELDS["target" if side == "target" else "acquirer"]:
        if f.get(src) is not None:
            values[f"{p}{key}"] = round(float(f[src]), 1)
        else:
            notes.append(f"{src.replace('_', ' ')} is not in the filings")
    shares = f.get("diluted_shares") or f.get("shares")
    cover, diluted = f.get("shares"), f.get("diluted_shares")
    split = bool(cover and diluted and not (0.67 <= cover / diluted <= 1.5))
    if shares and not split:
        values[f"{p}shares"] = round(float(shares), 2)
    elif split:
        notes.append(
            "the share count changed sharply since the fiscal year (a split or a large issue), so shares "
            "and the share price were not filled: they would be on different bases"
        )
    else:
        notes.append("no share count in the filings")
    source = str(f.get("source") or "SEC XBRL")
    if not split:
        h = peer_data._price(t)
        if h.get("last"):
            values[f"{p}price"] = round(float(h["last"]), 2)
            source += f"; price {h.get('last_date', '')} {h.get('source', '')}".rstrip()
            rng = _year_range(h.get("points") or [], today or date.today()) if side == "target" else None
            if rng:
                values["t_low"], values["t_high"] = round(rng[0], 2), round(rng[1], 2)
            elif side == "target":
                notes.append("no full year of daily prices, so no 52-week range")
        else:
            notes.append("no share price (the free price source is off or could not be read)")
    return {"values": values, "notes": notes, "source": source, "fy_end": f.get("fy_end", "")}
