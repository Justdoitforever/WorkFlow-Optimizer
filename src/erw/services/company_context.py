"""The run's company as the document reader needs it: identity (SEC names, tickers, SIC, segment members)
and the company's own filing lines (Stage 3 facts).

Read from the run's stage outputs (the approved one, else the latest draft) and, when the brief has a CIK
or ticker, EDGAR submissions (cached by :mod:`erw.ingest.sec`; offline is fine: the run's own names are
used then).
"""

from __future__ import annotations

from typing import Any

from erw.domain.models import StageId
from erw.ingest import company_identity as ci


def _payload(repo: Any, run_id: str, stage: StageId) -> dict[str, Any]:
    row = repo.approved(run_id, stage) or repo.latest(run_id, stage)
    return dict(row.payload_json or {}) if row is not None else {}


def run_payloads(session_factory: Any, run_id: str) -> dict[str, dict[str, Any]]:
    """{brief, business, history, forecast, valuation, title, ticker} for the run ({} parts when missing)."""
    from erw.services.repository import Repository

    out: dict[str, dict[str, Any]] = {}
    with session_factory() as s:
        repo = Repository(s)
        try:
            run = repo.get_run(run_id)
        except Exception:  # noqa: BLE001 - an unknown run has no context
            return {}
        out["run"] = {"title": run.title, "ticker": run.ticker}
        for st in (StageId.BRIEF, StageId.BUSINESS, StageId.HISTORY, StageId.FORECAST, StageId.VALUATION):
            out[st.key] = _payload(repo, run_id, st)
    return out


def identity_from_payloads(parts: dict[str, dict[str, Any]], sec: Any = None) -> ci.CompanyIdentity:
    """Identity from the run's payloads; ``sec`` (a :class:`erw.ingest.sec.SecClient`, or False for
    offline) adds the registrant name, former names, all tickers and the SIC code."""
    run = parts.get("run") or {}
    company = (parts.get("brief") or {}).get("company") or {}
    title = str(run.get("title") or "").split(" - ")[0].split(":")[0].strip()
    name = str(company.get("name") or "") or title
    ticker = str(company.get("ticker") or run.get("ticker") or "").upper()
    if name.upper() == ticker:
        name = ""
    facts = (parts.get("history") or {}).get("facts") or []
    members = ci.segment_members(facts)
    from erw.services import company_measures as cm

    ident = ci.CompanyIdentity(
        name=name,
        ticker=ticker,
        cik=str(company.get("cik") or ""),
        members=members,
        measures=tuple(sorted(cm.reported_keys(cm.build(facts)))),
    )
    business = parts.get("business") or {}
    sic_text = str(
        (business.get("business_map") or {}).get("industry_sic") or business.get("industry_sic") or ""
    )
    if sic_text.split():
        ident = ci.merge(
            ident,
            ci.CompanyIdentity(sic=sic_text.split()[0], sic_description=" ".join(sic_text.split()[1:])),
        )
    modules = modules_from_business(business)
    if modules:
        ident = ident.with_modules(modules)
    if sec is not False and (ident.cik or ident.ticker):
        try:
            from erw.ingest.sec import default_client

            client = sec or default_client()
            sub = client.submissions(ident.cik) if ident.cik else None
            if sub is None:
                match = client.resolve(ident.ticker)
                sub = client.submissions(match.cik) if match else None
            if sub:
                ident = ci.merge(ident, ci.from_submissions(sub))
        except Exception:  # noqa: BLE001 - offline or not found: the run's own names are enough
            pass
    return ident


def modules_from_business(business: dict[str, Any] | None) -> list[tuple[str, str]]:
    """(segment, module id) pairs from the accepted Stage 2 industry fit: each segment's modules, plus
    the company's own ("" segment) when no segment has one. Empty when no fit is accepted and no Stage 2
    industry is set (the reader then uses the SIC code's template, as before)."""
    from erw.services import industry_fit

    rows = ((business or {}).get("industry_fit") or {}).get("modules") or []
    # largest segment first: its module is tried first when a label could be either industry's
    ranked = sorted(
        (r for r in rows if r.get("module_id")),
        key=lambda r: -float(r.get("revenue_share") or 0.0),
    )
    segments = list(dict.fromkeys(str(r.get("segment") or "") for r in ranked))
    out: list[tuple[str, str]] = []
    for seg in segments:
        out += [(seg, m) for m in industry_fit.modules_for(business, seg)]
    if not out:
        out = [("", m) for m in industry_fit.modules_for(business)]
    return list(dict.fromkeys(out))


def identity_for_run(session_factory: Any, run_id: str, sec: Any = None) -> ci.CompanyIdentity:
    return identity_from_payloads(run_payloads(session_factory, run_id), sec)


__all__ = ["identity_for_run", "identity_from_payloads", "modules_from_business", "run_payloads"]
