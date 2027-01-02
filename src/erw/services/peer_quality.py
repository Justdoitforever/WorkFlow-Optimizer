"""Which peers may set a valuation multiple, for any company (SaaS rehearsal, gap 5).

A peer gives a multiple only when it is common stock of an operating company listed on a US exchange and of
a size the company can be compared with. A peer that fails is kept as **context only**: still shown as a
named competitor, with the reason, and left out of every peer median, regression and mature-peer margin.
The analyst can put it back ("Use in comps" on the Stage 2 page sets ``quality_override``).

The rules are pure functions of what is known about the peer. What could not be read is returned as
``unchecked`` and never turned into a finding: a listing that could not be checked is not "unlisted", and a
size that is not loaded is not "too small".

- ``listing_reasons``: ticker suffix (bankruptcy "Q", warrants, rights, units), blank-check name or SIC
  6770, over-the-counter only.
- ``size_reason``: revenue (or market value) outside ``SIZE_BAND`` times the company's, either way.
- ``assess``: the two together, as ``{context_only, reason, unchecked}``.
- ``profile``: the peer's SIC code and exchanges from its SEC EDGAR record, or None when it cannot be read.
- ``readiness``: the early Stage 2 warning that a Stage 5 method will lack peers, with who to add.
"""

from __future__ import annotations

import re
from typing import Any

SIZE_BAND = 20.0  # a peer's revenue within 1/20x to 20x of the company's
SHELL_SIC = {"6770"}  # blank check companies
OTC = {"OTC", "OTCBB", "PINK", "NONE", ""}
SPAC_NAME = re.compile(
    r"\b(?:acquisition|merger)\s+(?:corp(?:oration)?|co(?:mpany)?|holdings?|inc|ltd|limited|partners)\b"
    r"|\bblank[- ]check\b|\bspac\b",
    re.I,
)
# a fifth letter on a US ticker says what the security is
FIFTH_LETTER = {
    "Q": "its ticker ends in Q, the mark of a company in bankruptcy proceedings",
    "W": "its ticker ends in W: a warrant, not common shares",
    "R": "its ticker ends in R: a right, not common shares",
    "U": "its ticker ends in U: a unit (a share with a warrant, as SPACs issue), not common shares",
}
MIN_FOR_MEDIAN = 3
MIN_FOR_REGRESSION = 5
MIN_MATURE = 3
MATURE_GROWTH = 0.15
THIN_MARGIN = 0.05


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def listing_reasons(
    ticker: str, name: str = "", sic: str = "", exchanges: list[str] | None = None
) -> list[str]:
    """Why this security is not the common stock of an operating company on a US exchange ([] when nothing
    says so). ``exchanges`` None = not checked, which is not a finding."""
    t = re.sub(r"[^A-Z]", "", str(ticker or "").upper().split(".")[0].split("-")[0])
    out: list[str] = []
    if len(t) == 5 and t[-1] in FIFTH_LETTER:
        out.append(FIFTH_LETTER[t[-1]])
    if str(sic or "")[:4] in SHELL_SIC:
        out.append("the SEC classes it as a blank-check company (SIC 6770): a SPAC or shell, not a business")
    elif SPAC_NAME.search(str(name or "")):
        out.append("its name is a blank-check company's (a SPAC or shell), not an operating business")
    if exchanges is not None:
        ex = [str(e or "").upper() for e in exchanges]
        if not ex or all(e in OTC for e in ex):
            out.append("its SEC record lists no US exchange (it trades over the counter only)")
    return out


def size_reason(peer: float | None, own: float | None, what: str = "revenue") -> str | None:
    """The sentence when the peer is outside the size band, None when inside or when either is unknown."""
    if not peer or not own or peer <= 0 or own <= 0:
        return None
    ratio = peer / own
    if ratio > SIZE_BAND:
        return (
            f"its {what} (${peer:,.0f}M) is {ratio:,.0f} times the company's (${own:,.0f}M), outside "
            f"the {SIZE_BAND:.0f}x size band"
        )
    if ratio < 1 / SIZE_BAND:
        return (
            f"its {what} (${peer:,.0f}M) is 1/{1 / ratio:,.0f} of the company's (${own:,.0f}M), outside "
            f"the {SIZE_BAND:.0f}x size band"
        )
    return None


def lender_reason(peer_sic: str, own_module: str) -> str | None:
    """The sentence when the peer is a lender and the company is not a financial company: a bank that
    lends to the same customers competes with the company's finance arm, and is valued on book value and
    earnings, not on enterprise value. None when it does not apply or the company's industry is not known
    (then nothing is held against the peer). Which industries count comes from the industry library
    (``captive_finance.lender_modules`` / ``financial_modules``)."""
    from erw.ingest import industry_library

    rules = industry_library.captive_finance()
    if not peer_sic or not own_module or own_module in (rules.get("financial_modules") or ()):
        return None
    module = industry_library.module_for_sic(peer_sic)
    if module is None or module.id not in (rules.get("lender_modules") or ()):
        return None
    return (
        f"it is a lender (SIC {peer_sic}, {module.label}): it competes with the company's customer "
        "financing, not with its products, and is valued on book value and earnings rather than "
        "enterprise value"
    )


def assess(
    peer: dict[str, Any],
    prof: dict[str, Any] | None = None,
    row: dict[str, Any] | None = None,
    own: dict[str, Any] | None = None,
    own_module: str = "",
) -> dict[str, Any]:
    """``{context_only, reason, unchecked}`` for one peer. ``prof`` = ``profile`` (None: the SEC record was
    not read); ``row`` / ``own`` = the peer's and the company's latest annual figures (``revenue`` in $M),
    None when not loaded. ``own_module``: the company's industry module, for the lender rule
    (``lender_reason``). A peer the analyst put back (``quality_override``) is never context only."""
    if peer.get("quality_override"):
        return {"context_only": False, "reason": "", "unchecked": []}
    reasons = listing_reasons(
        str(peer.get("ticker") or ""),
        str(peer.get("name") or (prof or {}).get("name") or ""),
        str((prof or {}).get("sic") or ""),
        (prof or {}).get("exchanges") if prof is not None else None,
    )
    lender = lender_reason(str((prof or {}).get("sic") or ""), own_module)
    if lender:
        reasons.append(lender)
    unchecked: list[str] = []
    if prof is None:
        unchecked.append("listing and SIC code not checked (the SEC record was not read)")
    pr, orv = _num((row or {}).get("revenue")), _num((own or {}).get("revenue"))
    if pr is None or orv is None:
        unchecked.append("size not checked (annual figures not loaded for both companies)")
    else:
        s = size_reason(pr, orv)
        if s:
            reasons.append(s)
    return {"context_only": bool(reasons), "reason": "; ".join(reasons), "unchecked": unchecked}


def profile(client: Any, cik: str) -> dict[str, Any] | None:
    """The peer's SIC code, name and exchanges from its SEC EDGAR record, or None when it cannot be read
    (no client, no CIK, EDGAR unreachable): the caller then reports the listing as not checked."""
    if client is None or not cik:
        return None
    try:
        sub = client.submissions(cik)
    except Exception:  # noqa: BLE001 - an unreadable record is "not checked", never a finding
        return None
    if not isinstance(sub, dict) or not sub:
        return None
    return {
        "sic": str(sub.get("sic") or ""),
        "name": str(sub.get("name") or ""),
        "exchanges": [str(e or "") for e in sub.get("exchanges") or []],
    }


def flagged(peer: dict[str, Any]) -> bool:
    """A stored peer that is context only (and not put back by the analyst)."""
    return bool(peer.get("context_only")) and not peer.get("quality_override")


def usable(peers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The peers that can give a valuation multiple: public with SEC filings and not context only."""
    from erw.domain.stages.stage2_business import has_financials

    return [p for p in peers if isinstance(p, dict) and has_financials(p) and not flagged(p)]


def readiness(
    peers: list[dict[str, Any]],
    rows: dict[str, dict[str, Any]] | None = None,
    own: dict[str, Any] | None = None,
    needs_regression: bool = False,
    group: dict[str, Any] | None = None,
    own_ticker: str = "",
) -> list[str]:
    """Early warnings, in Stage 2, that a Stage 5 method will lack peers, and who could be added.

    ``rows``: ticker -> the peer's latest annual figures, for the peers whose data is loaded (the
    mature-peer count is only stated when every usable peer is loaded). ``own``: the company's own, when
    loaded: the mature-peer warning is given when the company is growing fast or thinly profitable (the
    case where its terminal margin comes from mature peers), or when its own figures are not known.
    ``group``: its sub-industry group from the industry library, for the candidates."""
    rows = {str(k).upper(): v for k, v in (rows or {}).items()}
    ok = usable(peers)
    for p in list(ok):
        t = str(p.get("ticker") or "").upper()
        if not p.get("quality_override") and size_reason(
            _num((rows.get(t) or {}).get("revenue")), _num((own or {}).get("revenue"))
        ):
            ok.remove(p)
    n = len(ok)
    out: list[str] = []
    aside = sum(1 for p in peers if isinstance(p, dict) and str(p.get("ticker") or "").strip()) - n
    tail = f" ({aside} more are context only or have no financial data)" if aside > 0 else ""
    if n < MIN_FOR_MEDIAN:
        out.append(
            f"Stage 5 peer median: {n} peer(s) can give a valuation multiple{tail}; a median needs "
            f"{MIN_FOR_MEDIAN}, so peer multiples would be shown and not used."
        )
    if needs_regression and n < MIN_FOR_REGRESSION:
        out.append(
            f"Stage 5 growth regression (multiple against growth across peers): {n} usable peer(s){tail}; "
            f"it needs {MIN_FOR_REGRESSION} with forward figures, so it would be shown and not used."
        )
    loaded = [
        rows[str(p.get("ticker") or "").upper()] for p in ok if str(p.get("ticker") or "").upper() in rows
    ]
    if ok and len(loaded) == len(ok):
        mature = [
            r
            for r in loaded
            if (g := _num(r.get("revenue_growth"))) is not None
            and (m := _num(r.get("operating_margin"))) is not None
            and g < MATURE_GROWTH
            and m > 0
        ]
        og, om = _num((own or {}).get("revenue_growth")), _num((own or {}).get("operating_margin"))
        needs = own is None or og is None or om is None or og >= MATURE_GROWTH or om < THIN_MARGIN
        if needs and len(mature) < MIN_MATURE:
            who = (
                "the company is growing fast or is thinly profitable, so its DCF terminal margin would "
                "come from mature peers"
                if own is not None and og is not None and om is not None
                else "if the company's final forecast year is not yet profitable, its DCF terminal margin "
                "comes from mature peers"
            )
            out.append(
                f"Stage 5 terminal margin: {len(mature)} of the {n} usable peers are mature (revenue "
                f"growth below {MATURE_GROWTH:.0%} with an operating profit); {MIN_MATURE} are needed, and "
                f"{who}."
            )
    if out and group:
        have = {str(p.get("ticker") or "").upper() for p in peers if isinstance(p, dict)}
        more = [
            str(t).upper()
            for t in group.get("tickers") or []
            if str(t).upper() not in have and str(t).upper() != own_ticker.upper()
        ]
        if more:
            out.append(
                f"Companies to consider adding, from the {group.get('label')} group in the industry "
                f"library: {', '.join(more[:8])}. Check each fits before adding it."
            )
    return out
