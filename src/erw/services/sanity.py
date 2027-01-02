"""Reasonableness check for a run: loads what the rules need and runs them (erw.engine.sanity).

What is loaded, and never by guessing:

* the forecast (Stage 4) and the valuation (Stage 5): the payloads given, or the run's latest versions;
* the industry's ranges: SEC XBRL frames for the company's SIC code as last stored on this computer
  (erw.ingest.industry_benchmarks; :func:`load_industry` downloads them, a page render never does), and
  where that has nothing the range of the run's Stage 2 peers, from the peer files already here;
* Street estimates held for the company (uploaded broker reports, terminal exports; no download here);
* the industry module's own rules (erw.ingest.industry_library);
* the rating (Stage 6) and the rating the template's bands give for the implied return.

Anything that could not be read is reported in ``Result.unavailable`` with its reason.

For other code: :func:`for_run` (the whole review), :func:`attention` (open flags as short items, for a
"what needs your attention" list), :func:`justify` (store the analyst's note in the stage payload).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from erw.domain.models import StageId, utcnow
from erw.engine import benchmarks as bm
from erw.engine import sanity as eng
from erw.engine.benchmarks import MEASURES, BenchmarkRange

PEER_SOURCE = "Stage 2 peers' latest annual filings (SEC EDGAR company facts)"
# measure -> how a peer's latest-year record gives it (None: the peer files do not hold it)
PEER_FIELDS: dict[str, Callable[[Mapping[str, Any]], float | None] | None] = {
    "revenue_growth": lambda r: _num(r.get("revenue_growth")),
    "gross_margin": lambda r: _num(r.get("gross_margin")),
    "operating_margin": lambda r: _num(r.get("operating_margin")),
    "net_margin": lambda r: _num(r.get("net_margin")),
    "capex_pct_revenue": lambda r: _ratio(r.get("capex"), r.get("revenue")),
    "rd_pct_revenue": None,
    "sm_pct_revenue": None,
    "sbc_pct_revenue": lambda r: _num(r.get("sbc_margin")),
}

IndustrySource = Callable[..., Mapping[str, Any]]
_industry_source: IndustrySource | None = None


def set_industry_source(fn: IndustrySource | None) -> None:
    """Register the industry benchmark source: ``fn(sic, measures=..., fiscal_year=...)`` returning
    ``{measure: BenchmarkRange | dict}``. It must not download on a page render (read what is stored)."""
    global _industry_source
    _industry_source = fn


def _find_industry_source() -> IndustrySource:
    return _industry_source if _industry_source is not None else sec_industry_ranges


NOT_LOADED = (
    "the SEC industry ranges for SIC {sic} are not on this computer yet "
    "(press Load industry ranges in the Reasonableness check)"
)


def _sec_range(m: str, b: Any, got: Any) -> BenchmarkRange:
    """One measure from the stored SEC industry benchmarks: the 10th to 90th percentile as the range."""
    hit = got.metrics.get(m)
    if hit is None:
        why = next(
            (
                str(x.get("reason") or "")
                for x in [*got.unavailable, *got.excluded]
                if isinstance(x, Mapping) and x.get("key") == m
            ),
            "",
        )
        return bm.unavailable(m, why or f"not computed for {got.scope or 'this industry'}", b.SOURCE)
    return BenchmarkRange(
        measure=m,
        low=hit.p10,
        median=hit.median,
        high=hit.p90,
        n=hit.n,
        period=f"CY{hit.year}",
        basis=f"10th to 90th percentile of {hit.n} SEC filers in {hit.scope}",
        source=f"{b.SOURCE}: {hit.scope}, {', '.join(hit.concepts)}",
        url=hit.urls[0] if hit.urls else None,
    )


def sec_industry_ranges(
    sic: str | None, *, measures: tuple[str, ...] = MEASURES, fiscal_year: int | None = None
) -> dict[str, BenchmarkRange]:
    """The industry's ranges from SEC XBRL frames (erw.ingest.industry_benchmarks), as last stored on this
    computer. Nothing is downloaded here (a page render calls this): :func:`load_industry` does that."""
    from erw.ingest import industry_benchmarks as b

    if not sic:
        why = "Stage 2 holds no SEC SIC code for the company"
        return {m: bm.unavailable(m, why, b.SOURCE) for m in measures}
    got = b.cached(sic)
    if got is None:
        return {m: bm.unavailable(m, NOT_LOADED.format(sic=sic), b.SOURCE) for m in measures}
    return {m: _sec_range(m, b, got) for m in measures}


def _sic(business: Mapping[str, Any] | None) -> str:
    from erw.engine.methods import sic_code

    return sic_code(((business or {}).get("business_map") or {}).get("industry_sic")) or ""


def industry_status(business: Mapping[str, Any] | None) -> dict[str, Any]:
    """Whether the SEC industry ranges are on this computer: ``{sic, loaded, text}`` (no download)."""
    from erw.ingest import industry_benchmarks as b

    sic = _sic(business)
    if not sic:
        return {"sic": "", "loaded": False, "text": "Stage 2 holds no SEC SIC code: peers only."}
    got = b.cached(sic)
    if got is None:
        return {
            "sic": sic,
            "loaded": False,
            "text": f"Industry ranges for SIC {sic} are not loaded: the Stage 2 peers are the benchmark.",
        }
    return {
        "sic": sic,
        "loaded": True,
        "text": f"Industry ranges: {len(got.metrics)} measures for {got.scope}, calendar {got.year} "
        f"({b.SOURCE}).",
    }


def load_industry(business: Mapping[str, Any] | None, *, client: Any = None) -> dict[str, Any]:
    """Download the industry's ranges from SEC EDGAR (10 to 60 requests the first time, then stored for a
    week). Returns ``{ok, text}``; a source that could not be read is named and nothing is stored."""
    from erw.ingest import industry_benchmarks as b

    sic = _sic(business)
    if not sic:
        return {"ok": False, "text": "Stage 2 holds no SEC SIC code for the company: nothing to load."}
    try:
        got = b.industry_benchmarks(sic, client=client)
    except Exception as exc:  # noqa: BLE001 - reported; the peers stay the benchmark
        return {"ok": False, "text": f"SEC EDGAR could not be read ({type(exc).__name__}: {exc})."}
    if got.problems:
        return {"ok": False, "text": "Not loaded: " + " ".join(got.problems[:2])}
    return {
        "ok": True,
        "text": f"Loaded {len(got.metrics)} measures for {got.scope}, calendar {got.year}.",
    }


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _ratio(a: Any, b: Any) -> float | None:
    x, y = _num(a), _num(b)
    return abs(x) / y if x is not None and y else None


# ------------------------------------------------------------------------------------ peers
def peer_rows(
    business: Mapping[str, Any] | None, valuation: Mapping[str, Any] | None = None
) -> list[dict[str, Any]]:
    """The peers' latest-year figures already on this computer: the Stage 2 peers' files, then the rows
    Stage 5 holds (``inputs.peer_set``). Nothing is downloaded; a peer with no file is simply absent."""
    from erw.domain.stages.stage2_business import has_financials
    from erw.services import peer_data

    rows: dict[str, dict[str, Any]] = {}
    for p in (business or {}).get("peers") or []:
        if not isinstance(p, dict) or not has_financials(p):
            continue
        ticker = str(p.get("ticker") or "").strip().upper()
        try:
            cik = str(p.get("cik") or "") or peer_data.cik_for(ticker, load=False)
            row = peer_data.comps_row(peer_data.cached(cik)) if cik else None
        except Exception:  # noqa: BLE001 - an unreadable peer file is a missing peer, not a figure
            row = None
        if row:
            rows[ticker] = {**row, "ticker": ticker}
    for r in ((valuation or {}).get("inputs") or {}).get("peer_set") or []:
        if isinstance(r, dict) and str(r.get("ticker") or "").strip():
            rows.setdefault(str(r["ticker"]).strip().upper(), dict(r))
    return list(rows.values())


def peer_benchmarks(rows: list[dict[str, Any]], listed: int | None = None) -> dict[str, BenchmarkRange]:
    """The peers' range per measure. ``listed``: how many public peers Stage 2 has (for the reason
    given when too few have figures)."""
    out: dict[str, BenchmarkRange] = {}
    names = ", ".join(sorted(str(r.get("ticker") or "?") for r in rows))
    years = sorted({str(r.get("fy_end") or "")[:4] for r in rows if r.get("fy_end")})
    period = f"FY{years[0]}-FY{years[-1]}" if len(years) > 1 else (f"FY{years[0]}" if years else "")
    for m in MEASURES:
        get = PEER_FIELDS[m]
        if get is None:
            out[m] = bm.unavailable(
                m, "the peer files hold no such figure (SEC company facts tags vary too much)", PEER_SOURCE
            )
            continue
        if not rows:
            why = (
                "no peer figures on this computer yet"
                if listed
                else "Stage 2 has no public peers to compare with"
            )
            out[m] = bm.unavailable(m, why, PEER_SOURCE)
            continue
        out[m] = bm.from_values(
            m,
            [get(r) for r in rows],
            source=f"{PEER_SOURCE}: {names}",
            period=period,
            what="Stage 2 peers",
        )
    return out


def industry_benchmarks(
    business: Mapping[str, Any] | None, rows: list[dict[str, Any]], fiscal_year: int | None = None
) -> dict[str, BenchmarkRange]:
    """The industry range per measure: the registered industry source first, the peers' range where it
    has nothing. Each result names its own source."""
    from erw.domain.stages.stage2_business import has_financials

    listed = sum(1 for p in (business or {}).get("peers") or [] if isinstance(p, dict) and has_financials(p))
    peers = peer_benchmarks(rows, listed)
    fn = _find_industry_source()
    sic = _sic(business)
    try:
        got = fn(sic or None, measures=MEASURES, fiscal_year=fiscal_year)
    except Exception as exc:  # noqa: BLE001 - the industry source failed: say so, use the peers' range
        got = {
            m: bm.unavailable(m, f"industry figures could not be read ({type(exc).__name__}: {exc})")
            for m in MEASURES
        }
    out: dict[str, BenchmarkRange] = {}
    for m in MEASURES:
        raw = (got or {}).get(m)
        ind = (
            raw
            if isinstance(raw, BenchmarkRange)
            else (BenchmarkRange.from_dict({**raw, "measure": m}) if isinstance(raw, Mapping) else None)
        )
        peer = peers[m]
        if ind is not None and not ind.ok and not peer.ok:  # neither: give both reasons
            both = f"industry: {ind.unavailable}; peers: {peer.unavailable}"
            out[m] = bm.unavailable(m, both, ind.source or peer.source)
        else:
            out[m] = bm.first_available(ind, peer) or peer
    return out


# ------------------------------------------------------------------------------------ pieces
def net_margin_history(history: Mapping[str, Any] | None) -> dict[str, float]:
    """Net margin per reported year from the approved Stage 3 facts ({} when there are none)."""
    from erw.engine.history import history_table

    facts = (history or {}).get("facts") or []
    return _net_margin(history_table(list(facts))) if facts else {}


def _net_margin(table: Any) -> dict[str, float]:
    from erw.engine.history import fy_label

    out: dict[str, float] = {}
    for end in table.fy_ends:
        ni, rev = table.flow("net_income", end), table.flow("revenue", end)
        if ni is not None and rev:
            out[fy_label(end)] = ni / rev
    return out


def street_rows(ticker: str, run_id: str | None) -> list[dict[str, Any]] | None:
    """Street rows held for the company (no download), or None when they could not be read."""
    if not ticker:
        return None
    try:
        from erw.services import street

        return list(street.load(ticker, run_id, use_yahoo=False).rows)
    except Exception:  # noqa: BLE001 - reported as "not loaded"; nothing is compared
        return None


def rating_context(
    framing: str, valuation: Mapping[str, Any] | None, view: Mapping[str, Any] | None
) -> dict[str, str]:
    from erw.services.report_draft.sections import BUY_BANDS, SELL_BANDS, suggested_rating

    rating = str((view or {}).get("rating_or_conviction") or "")
    pt = (valuation or {}).get("price_target") or {}
    upside = _num(pt.get("upside"))
    if upside is None:
        upside = _num(((valuation or {}).get("results") or {}).get("upside"))
    bands = BUY_BANDS if framing == "buy_side" else SELL_BANDS
    rule = ", ".join(f"{label.split(' ')[0]} from {floor:+.0%}" for floor, label in bands[:2])
    return {
        "rating": rating,
        "expected_rating": suggested_rating(framing, upside).split(" ")[0] if upside is not None else "",
        "rating_rule": rule,
    }


# ------------------------------------------------------------------------------------ entry points
def review(
    inherited: Mapping[str, Any],
    forecast: Mapping[str, Any] | None,
    valuation: Mapping[str, Any] | None = None,
    *,
    run_id: str | None = None,
    view: Mapping[str, Any] | None = None,
) -> eng.Result:
    """The review for payloads in hand (a page's draft, the report's inherited stages).

    ``inherited``: the approved earlier stages by key (brief, business, history, and forecast /
    valuation when ``forecast`` / ``valuation`` are not given)."""
    brief = inherited.get(StageId.BRIEF.key) or {}
    business = inherited.get(StageId.BUSINESS.key) or {}
    forecast = forecast if forecast is not None else inherited.get(StageId.FORECAST.key)
    valuation = valuation if valuation is not None else inherited.get(StageId.VALUATION.key)
    ticker = str((brief.get("company") or {}).get("ticker") or "")
    return _run(
        business,
        forecast,
        valuation,
        framing=str(brief.get("framing") or ""),
        view=view,
        street=street_rows(ticker, run_id),
        net_margin=net_margin_history(inherited.get(StageId.HISTORY.key)),
    )


def for_report(data: Any) -> eng.Result:
    """The review from what the Stage 6 report already holds (erw.exhibits.data.ReportData): the approved
    forecast and valuation, the Street rows loaded for the report, the Stage 3 history table."""
    return _run(
        data.business,
        data.forecast or None,
        data.valuation or None,
        framing=str(data.framing or ""),
        view=data.view,
        street=list(data.street_rows or []),
        net_margin=_net_margin(data.hist),
    )


def _run(
    business: Mapping[str, Any],
    forecast: Mapping[str, Any] | None,
    valuation: Mapping[str, Any] | None,
    *,
    framing: str,
    view: Mapping[str, Any] | None,
    street: list[dict[str, Any]] | None,
    net_margin: dict[str, float],
) -> eng.Result:
    from erw.ingest import industry_library

    rows = peer_rows(business, valuation)
    module = str(business.get("industry_pack_id") or "")
    periods = ((((forecast or {}).get("statements") or {}).get("base") or {}).get("periods")) or []
    year = eng._year(periods[0]) if periods else None  # noqa: SLF001
    rating = rating_context(framing, valuation, view)
    return eng.review(
        forecast,
        valuation,
        benchmarks=industry_benchmarks(business, rows, year),
        street_rows=street,
        peers=rows,
        rules=industry_library.reasonableness(module),
        module=industry_library.labels().get(module, module),
        history={"net_margin": net_margin},
        rating=rating["rating"],
        expected_rating=rating["expected_rating"],
        rating_rule=rating["rating_rule"],
        track_group=module,
    )


def _latest(wf: Any, run_id: str, stage: StageId) -> dict[str, Any] | None:
    """The stage's working version (draft) when there is one, else its approved version."""
    cur = wf.current(run_id, stage)
    if cur is not None and cur.status.value in ("draft", "in_review", "approved"):
        return dict(cur.payload)
    done = wf.approved(run_id, stage)
    return dict(done.payload) if done is not None else None


def for_run(wf: Any, run_id: str) -> eng.Result:
    """The review of a run as it stands: its latest forecast, valuation and rating."""
    inherited = {
        s.key: _latest(wf, run_id, s) or {} for s in (StageId.BRIEF, StageId.BUSINESS, StageId.HISTORY)
    }
    forecast = _latest(wf, run_id, StageId.FORECAST)
    valuation = _latest(wf, run_id, StageId.VALUATION)
    view = _latest(wf, run_id, StageId.VIEW)
    return review(inherited, forecast, valuation, run_id=run_id, view=view)


def attention(wf: Any, run_id: str) -> list[dict[str, Any]]:
    """Open reasonableness flags of a run as short items for a "what needs your attention" list:
    ``{id, stage, group, label, text, where, value, benchmark, source}``. Flags the analyst has
    justified are left out; so is everything that could not be checked (it is not a finding)."""
    return [
        {
            "id": f.id,
            "stage": f.stage,
            "group": eng.GROUPS[f.group],
            "label": f.label,
            "text": f.text,
            "where": f.where,
            "value": f.shown,
            "benchmark": f.benchmark,
            "source": f.source,
        }
        for f in for_run(wf, run_id).open
    ]


def justify(payload: Mapping[str, Any], flag: eng.Flag, note: str) -> dict[str, Any]:
    """Copy of the flag's stage payload with the analyst's justification stored (empty note: removed)."""
    return eng.with_note(payload, flag.id, note, flag=flag, at=utcnow().isoformat(timespec="seconds"))


def support(result: eng.Result) -> list[tuple[eng.Flag, str]]:
    """Justified flags as assumption-support sentences for the Stage 6 draft."""
    return [(f, s) for f in result.justified if (s := eng.support_sentence(f))]
