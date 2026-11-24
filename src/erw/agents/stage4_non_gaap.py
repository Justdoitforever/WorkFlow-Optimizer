"""Stage 4 agent: the company's non-GAAP reconciliation and a non-GAAP layer on the forecast.

Proposes ``schedules.non_gaap`` (see :mod:`erw.engine.non_gaap`):

* history from the company's own GAAP-to-non-GAAP reconciliation in its results releases (8-K Item 2.02
  on SEC EDGAR), each year matched against the GAAP figures approved in Stage 3 and cited to the exhibit;
* which basis the Street uses for this company (brokers' own labels in the uploaded reports, then the
  company's headline), so a GAAP-quoted company (a retailer, a bank) keeps the layer off;
* forecast defaults per adjustment line (SBC from the model's SBC driver, amortisation from the
  intangibles schedule, one-off items none) and the tax effect from the company's own figures.

When SEC EDGAR cannot be read, nothing is proposed for the reconciliation and the run notes say so: a
failed read is never reported as "the company has no non-GAAP measures".
"""

from __future__ import annotations

from typing import Any

from erw.agents.base import AgentContext, register_extra
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.engine import basis as bs
from erw.engine import non_gaap as ng
from erw.engine.history import base_year, history_table
from erw.ingest import non_gaap_recon as nr
from erw.ingest.sec import SecClient, SecError, default_client, pad_cik


def street_basis(ticker: str, run_id: str, company_headline: str) -> dict[str, Any]:
    """The Street's basis for this company from its Street data (uploaded reports first)."""
    try:
        from erw.services import street

        data = street.load(ticker, run_id, use_yahoo=False)
        rows, views = data.rows, data.views
    except Exception:  # Street data is optional; the company's headline decides then
        rows, views = [], []
    return bs.street_basis(bs.clean(rows), views, company_headline)


class NonGaapAgent:
    agent_id = "sec-non-gaap"
    stage = StageId.FORECAST

    def __init__(self, client: SecClient | None = None, street: Any = None) -> None:
        self.client = client
        self.street = street  # (ticker, run_id, headline) -> {basis, label, why}; tests pass a stub

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        eff = ctx.input.effective()
        table = history_table((eff.get("history") or {}).get("facts") or [])
        base = base_year(table)
        if base is None:
            return []
        current = ((ctx.current_payload or {}).get("schedules") or {}).get("non_gaap")
        if current:
            return []  # the analyst has one; re-run by removing it
        company = (eff.get("brief") or {}).get("company") or {}
        anchors = ng.anchors(table)
        client = self.client or default_client()
        try:
            cik = pad_cik(company["cik"]) if company.get("cik") else None
            if cik is None:
                q = company.get("ticker") or company.get("name")
                m = client.resolve(str(q)) if q else None
                cik = m.cik if m else None
        except SecError as exc:
            ctx.notes.append(f"Non-GAAP: SEC EDGAR could not be read ({exc}); nothing proposed.")
            return []
        if not cik:
            return []
        result = nr.company_reconciliation(client, cik, anchors)
        if result.status in ("unreadable", "unmatched"):
            ctx.notes.append(f"Non-GAAP: {result.message}")
            return []
        status = "company" if result.status == "company" else "none"
        headline = "non_gaap" if status == "company" and nr.headline(result.years) else "gaap"
        ticker = str(company.get("ticker") or "")
        street_fn = self.street or street_basis
        street = street_fn(ticker, ctx.run_id, headline) if ticker else bs.street_basis([], [], headline)
        history = ng.history_rows(result.years)
        cfg = ng.setup(
            status,
            result.message,
            history,
            base,
            street,
            result.latest_lines,
            result.latest_release,
        )
        if status != "company":
            cfg["note"] += f" {street.get('why', '')} The non-GAAP layer stays off."
            if street.get("basis") == "non_gaap":
                cfg["note"] += (
                    " The brokers quote non-GAAP figures although the company publishes none: compare "
                    "their adjusted figures with care."
                )
        evidence = [
            Evidence(
                source_type="8-K",
                ref=r["source"].get("accession", ""),
                locator=f"{r['source'].get('exhibit', 'EX-99.1')}: non-GAAP reconciliation, {r['period']}",
                quote=_quote(r),
            )
            for r in history
        ] or [
            Evidence(source_type="8-K", ref=rel.get("accession", ""), locator="results release")
            for rel in result.releases[:2]
        ]
        return [
            Proposal(
                agent_id=self.agent_id,
                target_path="schedules.non_gaap",
                proposed_value=cfg,
                rationale=_rationale(cfg),
                evidence=evidence,
                claim_type=ClaimType.REPORTED_FACT if status == "company" else ClaimType.ANALYST_ASSUMPTION,
                confidence=0.9 if status == "company" else 0.7,
            )
        ]


def _quote(r: dict[str, Any]) -> str:
    parts = (
        [f"GAAP operating income {r['gaap_operating_income']:,.0f}"] if r.get("gaap_operating_income") else []
    )
    parts += [f"{a['label']} {a['value']:,.0f}" for a in r["adjustments"][:4]]
    if r.get("non_gaap_operating_income") is not None:
        parts.append(f"non-GAAP operating income {r['non_gaap_operating_income']:,.0f}")
    if r.get("non_gaap_eps") is not None:
        parts.append(f"non-GAAP EPS {r['non_gaap_eps']:.2f}")
    return "; ".join(parts)[:240]


def _rationale(cfg: dict[str, Any]) -> str:
    out = cfg["note"]
    hist = cfg.get("history") or []
    if hist:
        last = hist[-1]
        adds = ", ".join(
            f"{a['label']} {a['value']:,.0f}" for a in last["adjustments"] if a.get("section") == "operating"
        )
        out += (
            f" {last['period']}: GAAP operating income {last.get('gaap_operating_income') or 0:,.0f}"
            f" + {adds} = non-GAAP {last.get('non_gaap_operating_income') or 0:,.0f}"
        )
        if last.get("non_gaap_eps") is not None:
            out += f"; EPS {last.get('gaap_eps') or 0:.2f} GAAP, {last['non_gaap_eps']:.2f} non-GAAP"
        out += "."
    if cfg.get("street", {}).get("why"):
        out += f" Street basis: {cfg['street'].get('label')} ({cfg['street']['why']})"
    if cfg.get("use"):
        kept = [f"{c['label']} ({ng.METHODS[c['method']]})" for c in cfg["lines"] if c.get("include")]
        out += f" Forecast: {'; '.join(kept)}; tax effect at {cfg['tax_rate']['value']:.1%}."
    return out


register_extra(NonGaapAgent())
