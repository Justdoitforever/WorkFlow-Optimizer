"""Stage 3 agent: reported history from SEC XBRL company facts (blueprint 3.2, "financial-data extraction").

One proposal per line item (revenue, gross profit, ... balance-sheet items), each carrying every period
with its filing as evidence. Accepting a proposal appends its facts to ``facts`` as approved; editing
lets the analyst fix a value first; rejecting keeps them out of the model. Restated periods become
low-severity flags, and the balance-sheet identity check is proposed for ``statements_tie``.
"""

from __future__ import annotations

from erw.agents.base import AgentContext, register
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.engine.statements import already_present
from erw.ingest.sec import COMPANYFACTS_URL, SecClient, SecError, default_client, pad_cik
from erw.ingest.xbrl import ReportedFact, balance_check, extract

SCALE = {"USD": 1_000_000, "shares": 1_000_000, "USD/shares": 1}  # store $ and shares in millions


def _fact_row(f: ReportedFact) -> dict[str, object]:
    scale = SCALE.get(f.unit, 1)
    return {
        "line_item": f.key,
        "period": f.period,
        "value": round(f.value / scale, 4),
        "unit": f.unit,
        "scale": scale,
        "source": f"{f.form} {f.accession} filed {f.filed}; {f.concept}; {f.url}",
        "status": "approved",
    }


def _evidence(f: ReportedFact) -> Evidence:
    return Evidence(
        source_type=f.form,
        ref=f.accession,
        page=f.url,
        locator=f"{f.concept} {f.period}",
        quote=f"{f.label} {f.period}: {f.value:,.2f} {f.unit}",
    )


class HistoryAgent:
    agent_id = "sec-xbrl-history"
    stage = StageId.HISTORY

    def __init__(self, client: SecClient | None = None) -> None:
        self.client = client

    def _cik(self, ctx: AgentContext, client: SecClient) -> str | None:
        company = ctx.input.effective().get("brief", {}).get("company", {})
        if company.get("cik"):
            return pad_cik(company["cik"])
        query = company.get("ticker") or company.get("name")
        match = client.resolve(str(query)) if query else None
        return match.cik if match else None

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        client = self.client or default_client()
        try:
            cik = self._cik(ctx, client)
            if not cik:
                return []
            # 5 years and 8 quarters: enough for quarterly YoY and LTM in the statement tabs
            facts = extract(client.companyfacts(cik), years=5, quarters=8)
        except SecError:
            return []
        current = list((ctx.current_payload or {}).get("facts", []))
        already = {(r.get("line_item"), r.get("period")) for r in current}
        # the same cell in other words (hand-entered "Total assets" / "FY26 end (2026-01-25)") counts too
        present = already_present(current, [_fact_row(f) for f in facts])
        proposals: list[Proposal] = []
        by_item: dict[str, list[ReportedFact]] = {}
        for f, have in zip(facts, present, strict=True):
            if (f.key, f.period) not in already and not have:
                by_item.setdefault(f.key, []).append(f)
        for items in by_item.values():
            unit = items[0].unit
            scale_word = "millions" if SCALE.get(unit, 1) > 1 else "as reported"
            shown = ", ".join(
                f"{f.period.split(' ')[0]} {f.end}: {f.value / SCALE.get(unit, 1):,.2f}" for f in items
            )
            proposals.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="facts[]",
                    proposed_value=[_fact_row(f) for f in items],
                    rationale=(
                        f"{items[0].label} ({unit}, {scale_word}) "
                        f"from XBRL: {shown}. Accepting approves these facts for the model."
                    ),
                    evidence=[_evidence(f) for f in items],
                    claim_type=ClaimType.REPORTED_FACT,
                    confidence=0.9,
                )
            )
            for f in items:
                if f.restated_from is not None:
                    proposals.append(
                        Proposal(
                            agent_id=self.agent_id,
                            target_path="flags[]",
                            proposed_value={
                                "title": (
                                    f"{f.label} {f.period} was revised: first filed {f.restated_from:,.2f}, "
                                    f"latest {f.value:,.2f} (restatement, reclassification or stock split)"
                                ),
                                "severity": "low",
                                "status": "open",
                                "source": f"{f.form} {f.accession}",
                            },
                            rationale="The same period was reported with a different value later.",
                            evidence=[_evidence(f)],
                            claim_type=ClaimType.REPORTED_FACT,
                            confidence=0.8,
                        )
                    )
        checks = balance_check(facts)
        if checks:
            ties = all(ok for _, ok, _ in checks)
            proposals.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="statements_tie",
                    proposed_value=ties,
                    rationale="Assets = liabilities + equity: "
                    + "; ".join(
                        f"{end} {'ties' if ok else 'DOES NOT TIE'} ({detail})" for end, ok, detail in checks
                    ),
                    evidence=[
                        Evidence(source_type="xbrl", ref=cik, locator=COMPANYFACTS_URL.format(cik=cik))
                    ],
                    claim_type=ClaimType.REPORTED_FACT,
                    confidence=0.9,
                )
            )
        return proposals


register(HistoryAgent())
