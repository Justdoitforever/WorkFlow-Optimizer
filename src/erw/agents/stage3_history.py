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
from erw.ingest.company_lines import CompanyLine, CompanyStatements, company_statements
from erw.ingest.sec import COMPANYFACTS_URL, SecClient, SecError, default_client, pad_cik
from erw.ingest.xbrl import ReportedFact, balance_check, extract

TITLES = {
    "income": "income statement",
    "balance": "balance sheet",
    "cash_flow": "cash flow statement",
    "segments": "segments, products and geography",
}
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
            companyfacts = client.companyfacts(cik)
            facts = extract(companyfacts, years=5, quarters=8)
        except SecError as exc:
            # no proposals because SEC could not be read is not "SEC holds nothing": say which it is
            ctx.notes.append(
                f"SEC EDGAR could not be read ({exc}), so no reported figures were proposed. Nothing was "
                "filled in from another source; run the agent again when EDGAR answers."
            )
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
        proposals += self._company_proposals(ctx, client, cik, companyfacts, current)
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

    def _company_proposals(
        self, ctx: AgentContext, client: SecClient, cik: str, companyfacts: dict, current: list[dict]
    ) -> list[Proposal]:
        """The company's own statements from its latest 10-K: one layout proposal per statement (lines,
        order, headings, company labels) and one proposal per statement for the company lines' values."""
        try:
            cs = company_statements(client, cik, companyfacts, years=5, quarters=8)
        except SecError as exc:
            ctx.notes.append(f"Company statement layout skipped: {exc}")
            return []
        ctx.notes.extend(cs.notes)
        out: list[Proposal] = []
        have_lines = {
            (str(ln.get("line_id")), ln.get("order"))
            for ln in (ctx.current_payload or {}).get("lines", [])
            if ln.get("status", "approved") != "rejected"
        }
        for statement, lines in cs.lines.items():
            layout = [ln.as_line() for ln in lines]
            if all((ln["line_id"], ln["order"]) in have_lines for ln in layout):
                continue
            out.append(_layout_proposal(self.agent_id, cs, statement, lines, layout))
        rows_by_statement: dict[str, list[dict[str, object]]] = {}
        evidence_by_statement: dict[str, list[Evidence]] = {}
        for line, f in cs.facts:
            # a merged line (company tag = a standard line) fills the standard line's missing periods
            row = {**_fact_row(f), "line_item": line.line_id, **({} if line.standard else _line_fields(line))}
            rows_by_statement.setdefault(line.statement, []).append(row)
            evidence_by_statement.setdefault(line.statement, []).append(_evidence(f))
        for statement, rows in rows_by_statement.items():
            present = already_present(current, rows)
            seen = {(c.get("line_item"), c.get("period")) for c in current}
            keep = [
                r
                for r, have in zip(rows, present, strict=True)
                if not have and (r["line_item"], r["period"]) not in seen
            ]
            if not keep:
                continue
            names = sorted({str(r.get("line_label") or r["line_item"]) for r in keep})
            shown = ", ".join(names[:6]) + (" ..." if len(names) > 6 else "")
            title = TITLES.get(statement, statement)
            out.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="facts[]",
                    proposed_value=keep,
                    rationale=(
                        f"Values for {len(names)} company line(s) on the {title} that the standard "
                        f"template has no row for ({shown}): {len(keep)} figures from XBRL, company-specific "
                        "concepts read from the filings themselves."
                    ),
                    evidence=evidence_by_statement[statement][:20],
                    claim_type=ClaimType.REPORTED_FACT,
                    confidence=0.85,
                )
            )
        return out


def _line_fields(line: CompanyLine) -> dict[str, object]:
    return {
        "line_label": line.label,
        "statement": line.statement,
        "parent": line.parent,
        "kind": line.kind,
        "style": line.style,
        "sign": line.sign,
    }


def _layout_proposal(
    agent_id: str, cs: CompanyStatements, statement: str, lines: list[CompanyLine], layout: list[dict]
) -> Proposal:
    fs = cs.filing
    company = [ln for ln in lines if not ln.standard and ln.style != "heading"]
    ext = [ln for ln in company if ln.extension]
    title = TITLES.get(statement, statement)
    return Proposal(
        agent_id=agent_id,
        target_path="lines[]",
        proposed_value=layout,
        rationale=(
            f"The company's own {title} as filed in {fs.form} {fs.accession}: {len(lines)} lines in its "
            f"order, with its labels, headings and subtotals; {sum(ln.standard for ln in lines)} map to "
            f"standard lines the forecast uses, {len(company)} are company lines"
            + (f" ({len(ext)} company-specific concepts)" if ext else "")
            + ". Accepting lays the statement out like the filing; standard rows it doesn't list stay below."
            + "".join(f" {c}." for c in cs.checks.get(statement, []))
        ),
        evidence=[
            Evidence(
                source_type=fs.form,
                ref=fs.accession,
                page=cs.reports.get(statement, fs.url),
                locator=f"{statement} presentation linkbase",
                quote="; ".join(ln.label for ln in lines[:8]),
            )
        ],
        claim_type=ClaimType.REPORTED_FACT,
        confidence=0.9,
    )


register(HistoryAgent())
