"""Stage 3 agent: reported history from SEC XBRL company facts (blueprint 3.2, "financial-data extraction").

One proposal per line item (revenue, gross profit, ... balance-sheet items), each carrying every period
with its filing as evidence. Accepting a proposal appends its facts to ``facts`` as approved; editing
lets the analyst fix a value first; rejecting keeps them out of the model. Restated periods become
low-severity flags, and the balance-sheet identity check is proposed for ``statements_tie``.
"""

from __future__ import annotations

from typing import Any

from erw.agents.base import AgentContext, register
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.engine import gap_audit as gaps
from erw.engine.statements import already_present, existing_values
from erw.ingest import share_splits as ss
from erw.ingest.company_lines import CompanyLine, CompanyStatements, company_statements
from erw.ingest.model_tags import model_key
from erw.ingest.sec import COMPANYFACTS_URL, SecClient, SecError, default_client, pad_cik
from erw.ingest.xbrl import ReportedFact, balance_check, calendar, extract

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
        before = companyfacts.get("predecessor")
        if before:
            ctx.notes.append(
                f"The company became a new SEC registrant on {before['until']}. Figures filed before that "
                f"come from its predecessor, {before['name']} (CIK {before['cik']}): {before['evidence']}."
            )
        elif companyfacts.get("registrant_note"):
            ctx.notes.append(str(companyfacts["registrant_note"]))
        every = list((ctx.current_payload or {}).get("facts", []))
        # figures read from an earnings release stand only until the 10-Q or 10-K is filed: the filed
        # figure is proposed over them (the later fact wins a cell), and differences are flagged below
        current = _filed_only(every)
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
        proposals += _share_basis_proposals(self.agent_id, ctx, companyfacts, facts, cik)
        from erw.agents.stage3_acquisitions import acquisition_proposals

        proposals += acquisition_proposals(self.agent_id, ctx, client, cik, companyfacts, facts)
        from erw.agents.stage3_captive import captive_proposals

        proposals += captive_proposals(self.agent_id, ctx, client, cik, facts)

        from erw.agents.stage3_stores import store_proposals

        proposals += store_proposals(self.agent_id, ctx, client, companyfacts)
        layout_skipped: list[str] = []
        proposals += self._company_proposals(ctx, client, cik, companyfacts, current, layout_skipped)
        proposals += _superseded(self.agent_id, every, proposals)
        proposals += self._gap_proposals(ctx, companyfacts, current, proposals, layout_skipped)
        note = str(companyfacts.get("registrant_note") or "")
        if "history is incomplete" in note:  # known to be a new registrant; not merely unchecked
            proposals.append(_registrant_flag(self.agent_id, note, cik))
        checks = balance_check(facts, companyfacts=companyfacts)
        if not checks:
            ctx.notes.append(
                "The balance sheet was not checked (assets = liabilities + equity): the filings give no date "
                "with total assets, equity, and total liabilities or the subtotals that make them up."
            )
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
        self,
        ctx: AgentContext,
        client: SecClient,
        cik: str,
        companyfacts: dict,
        current: list[dict],
        skipped: list[str] | None = None,
    ) -> list[Proposal]:
        """The company's own statements from its latest 10-K: one layout proposal per statement (lines,
        order, headings, company labels) and one proposal per statement for the company lines' values.
        ``skipped`` collects why the filings could not be read (the gap audit flags it)."""
        try:
            cs = company_statements(client, cik, companyfacts, years=5, quarters=8)
        except SecError as exc:
            ctx.notes.append(f"Company statement layout skipped: {exc}")
            if skipped is not None:
                skipped.append(str(exc))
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

    def _gap_proposals(
        self,
        ctx: AgentContext,
        companyfacts: dict,
        current: list[dict],
        drafted: list[Proposal],
        layout_skipped: list[str],
    ) -> list[Proposal]:
        """The gap audit (:mod:`erw.engine.gap_audit`) on the statements as drafted (the run's facts plus
        this run's proposals): filed industry measures no line uses, statements that don't add up, lines
        with quarters but no full year, and filings that could not be read."""
        payload = ctx.current_payload or {}
        rows = list(current) + [
            r for p in drafted if p.target_path == "facts[]" for r in (p.proposed_value or [])
        ]
        # the run's line edits plus the layouts drafted now (the filing's calculation parents)
        lines = list(payload.get("lines", [])) + [
            ln for p in drafted if p.target_path == "lines[]" for ln in (p.proposed_value or [])
        ]
        flags = {str(f.get("title")) for f in payload.get("flags", []) if isinstance(f, dict)}
        out: list[Proposal] = []

        def flag(title: str, severity: str, why: str, evidence: list[Evidence]) -> None:
            if title in flags:
                return
            out.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="flags[]",
                    proposed_value={
                        "title": title,
                        "severity": severity,
                        "status": "open",
                        "source": "gap audit",
                    },
                    rationale=why,
                    evidence=evidence,
                    claim_type=ClaimType.AI_GENERATED,
                    confidence=0.8,
                )
            )

        if layout_skipped:
            flag(
                "The company's own statements could not be read from its filings, so only the standard lines "
                "are shown: no company lines (such as deferred revenue), no revenue or cost split by product "
                "or service, no segment figures from the 10-K",
                "medium",  # visible, but the figures shown are right: approving is not blocked
                "Gap audit: reading the 10-K's statements failed ("
                + "; ".join(layout_skipped)[:300]
                + "). Run the agent again once SEC filings can be read; the figures shown are still right.",
                [
                    Evidence(source_type="sec", ref="filing request", locator=why[:300])
                    for why in layout_skipped
                ],
            )
        fy_ends, quarter_ends = calendar(companyfacts, years=5, quarters=8)
        for m in gaps.filed_measures(companyfacts, rows, _industry(ctx), fy_ends, quarter_ends):
            out.append(_measure_proposal(self.agent_id, m))
        for g in gaps.footing(rows, lines):
            fix = [
                {
                    "status": "approved",
                    **spec,
                    "edit": "move" if "parent" in spec else "rename",
                    "by": self.agent_id,
                    "note": "gap audit",
                }
                for spec in g.fix
            ]
            evidence = _row_evidence(
                [
                    r
                    for r in rows
                    if r.get("line_item") in gaps.CHECK_ITEMS[g.check] and r.get("period", "")[:3] == "FY "
                ]
            )
            if not fix:
                years = ", ".join(g.years)
                flag(
                    f"The income statement does not add up ({g.check.replace('_', ' ')}): {years}",
                    "medium",
                    "Gap audit: " + g.text,
                    evidence,
                )
            elif not _applied(fix, lines):
                out.append(
                    Proposal(
                        agent_id=self.agent_id,
                        target_path="lines[]",
                        proposed_value=fix,
                        rationale="Gap audit: " + g.text,
                        evidence=evidence,
                        claim_type=ClaimType.AI_GENERATED,
                        confidence=0.75,
                    )
                )
        for title, why in gaps.subtotal_gaps(rows, lines):
            flag(title, "medium", "Gap audit: " + why, [])
        partial = gaps.quarter_only(rows)
        if partial:
            names = "; ".join(f"{label} ({', '.join(ps)})" for label, ps in partial[:8])
            labels = {label for label, _ in partial}
            flag(
                f"{len(partial)} line(s) have quarter figures but no full year",
                "low",
                f"Gap audit: {names}. Full-year figures come from the 10-K or a broker model; import one so "
                "these lines can be compared and forecast by year.",
                _row_evidence([r for r in rows if str(r.get("line_label") or r.get("line_item")) in labels]),
            )
        return out


def _registrant_flag(agent_id: str, note: str, cik: str) -> Proposal:
    """A high flag when the company is a new registrant whose earlier filings could not be found: a history
    that starts with the new CIK would pass for the whole one."""
    return Proposal(
        agent_id=agent_id,
        target_path="flags[]",
        proposed_value={
            "title": "The history is incomplete: filings before a change of SEC registrant were not found",
            "severity": "high",
            "status": "open",
            "source": "SEC EDGAR filing list",
        },
        rationale=note,
        evidence=[Evidence(source_type="sec", ref=cik, locator="submissions")],
        claim_type=ClaimType.REPORTED_FACT,
        confidence=0.9,
    )


def _share_basis_proposals(
    agent_id: str, ctx: AgentContext, companyfacts: dict, facts: list[ReportedFact], cik: str
) -> list[Proposal]:
    """Stock splits, reverse splits and stock dividends the filings confirm (erw.ingest.share_splits): one
    proposal that puts them on the stage, which restates every share and per-share figure filed before
    them. What was seen but not confirmed becomes a flag, and nothing is restated for it."""
    report = ss.detect(companyfacts)
    payload = ctx.current_payload or {}
    out: list[Proposal] = []
    source = Evidence(source_type="xbrl", ref=cik, locator=COMPANYFACTS_URL.format(cik=cik))
    held = [(s.factor, s.switch) for s in ss.splits_of(payload.get("share_basis"))]
    if report.splits and [(s.factor, s.switch) for s in report.splits] != held:
        shown = []
        for key, word in (("diluted_shares", "diluted shares"), ("eps_diluted", "diluted EPS")):
            fy = [f for f in facts if f.key == key and f.period_type == "FY"]
            for f in fy[-2:]:
                k = ss.factor_at(report.splits, f.filed)
                if k != 1:
                    scale = SCALE.get(f.unit, 1)
                    new = ss.restate_value(f.value, f.unit, k) / scale
                    shown.append(f"{word} FY{f.end[:4]} {f.value / scale:,.2f} as filed -> {new:,.2f}")
        out.append(
            Proposal(
                agent_id=agent_id,
                target_path="share_basis",
                proposed_value={
                    **report.as_dict(),
                    "source": "SEC XBRL company facts",
                    "limits": ss.limits(),
                },
                rationale=(
                    "The filings confirm "
                    + "; ".join(f"a {s.label} ({' ; '.join(s.evidence)})" for s in report.splits)
                    + ". Figures filed before it are on the old share basis. Accepting restates every share "
                    "count and per-share figure filed before the first filing on the new basis, and keeps "
                    "the filed value on each figure"
                    + (": " + "; ".join(shown) if shown else "")
                    + ". "
                    + ss.limits()
                ),
                evidence=[source],
                claim_type=ClaimType.AI_GENERATED,
                confidence=0.9,
            )
        )
    if not report.splits and not report.unclear and not held:
        # a share count that moves by a third or more with no split behind it: say the filings were checked,
        # so the notice about two share bases can be cleared
        rows = [_fact_row(f) for f in facts] or payload.get("facts") or []
        gap = ss.carry_over({"facts": rows})
        if gap and not (payload.get("share_basis") or {}).get("checked"):
            out.append(
                Proposal(
                    agent_id=agent_id,
                    target_path="share_basis",
                    proposed_value={
                        "splits": [],
                        "unclear": [],
                        "checked": "SEC XBRL company facts",
                        "source": "SEC XBRL company facts",
                    },
                    rationale=(
                        gap["problem"].split(", and no stock split")[0]
                        + ". The filings confirm no stock split (no earlier share count was refiled on a new "
                        "basis and no split ratio is tagged), so the change is new or retired shares and "
                        "nothing is restated."
                    ),
                    evidence=[source],
                    claim_type=ClaimType.AI_GENERATED,
                    confidence=0.8,
                )
            )
    flags = {str(f.get("title")) for f in payload.get("flags", []) if isinstance(f, dict)}
    for text in report.unclear:
        title = "Possible stock split, not applied: " + text
        if title in flags:
            continue
        out.append(
            Proposal(
                agent_id=agent_id,
                target_path="flags[]",
                proposed_value={
                    "title": title,
                    "severity": "medium",
                    "status": "open",
                    "source": "share basis check",
                },
                rationale="A change of share basis is applied only when the filings confirm it twice.",
                evidence=[source],
                claim_type=ClaimType.AI_GENERATED,
                confidence=0.7,
            )
        )
    return out


def _filed_only(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The run's facts without those read from an earnings release (see ``erw.ingest.release_tables``)."""
    from erw.ingest.release_tables import MARK

    return [r for r in facts if MARK not in str(r.get("source") or "")]


def _superseded(agent_id: str, every: list[dict[str, Any]], proposals: list[Proposal]) -> list[Proposal]:
    """One flag when filed figures proposed in this run differ from the earnings-release figures the run
    holds for the same cells (the release was unaudited; a reclassification or a correction shows here)."""
    from erw.ingest.release_tables import MARK

    release = [
        r for r in every if MARK in str(r.get("source") or "") and r.get("status", "approved") != "rejected"
    ]
    if not release:
        return []
    new = [
        r
        for p in proposals
        if p.target_path == "facts[]" and isinstance(p.proposed_value, list)
        for r in p.proposed_value
        if isinstance(r, dict)
    ]
    if not new:
        return []
    diffs: list[tuple[dict[str, Any], float]] = []
    same = 0
    for row, old in zip(new, existing_values(release, new), strict=True):
        if old is None or not isinstance(row.get("value"), (int, float)):
            continue
        was, now = float(old[0]), float(row["value"])
        tol = 0.6 if row.get("unit") in ("USD", "shares") else 0.006
        if abs(was - now) > max(tol, 0.0005 * abs(now)):
            diffs.append((row, was))
        else:
            same += 1
    if not diffs and not same:
        return []
    if not diffs:
        return []  # the filing confirms the release: nothing to look at
    worst = max(abs(float(r["value"]) - was) / max(abs(was), 1e-9) for r, was in diffs)
    shown = "; ".join(
        f"{r.get('line_label') or r['line_item']} {r['period']}: release {was:,.2f}, "
        f"filed {float(r['value']):,.2f}"
        for r, was in diffs[:8]
    )
    return [
        Proposal(
            agent_id=agent_id,
            target_path="flags[]",
            proposed_value={
                "title": (
                    f"{len(diffs)} filed figure(s) differ from the earnings release they replace "
                    f"({same} agree): {shown}{' ...' if len(diffs) > 8 else ''}"
                ),
                "severity": "medium" if worst > 0.01 else "low",
                "status": "open",
                "source": str(diffs[0][0].get("source") or "").split(";")[0],
            },
            rationale=(
                "The run held these periods from the earnings release (unaudited). The 10-Q or 10-K now "
                "gives them; accepting the filed facts replaces the release figures. Differences are a "
                "reclassification, a rounding or a correction between the release and the filing."
            ),
            evidence=_row_evidence([r for r, _w in diffs]),
            claim_type=ClaimType.REPORTED_FACT,
            confidence=0.85,
        )
    ]


def _row_evidence(rows: list[dict[str, Any]], limit: int = 12) -> list[Evidence]:
    """Where the figures a finding rests on came from: the filing (form, accession, concept) or the
    document a figure was imported from."""
    out: list[Evidence] = []
    for r in rows[-limit:]:
        source = str(r.get("source") or "")
        parts = [p.strip() for p in source.split(";")]
        head = parts[0].split()
        filed = len(parts) >= 3 and len(head) >= 2
        out.append(
            Evidence(
                source_type=head[0] if filed else "document",
                ref=head[1] if filed else source[:200],
                page=parts[2] if filed else None,
                locator=f"{parts[1] if filed else r.get('line_item')} {r.get('period')}",
                quote=f"{r.get('line_label') or r.get('line_item')} {r.get('period')}: {r.get('value')}",
            )
        )
    return out


def _industry(ctx: AgentContext) -> str:
    from erw.ingest import kpi_vocab as kv

    business = ctx.input.effective().get("business")
    return kv.industry_of(business if isinstance(business, dict) else {}) or ""


def _applied(fix: list[dict[str, Any]], lines: list[dict[str, Any]]) -> bool:
    """Every edit of ``fix`` is already among the run's line edits (accepted earlier)."""
    keys = ("line_id", "statement", "parent", "label")
    have = [
        {k: ln.get(k) for k in keys if k in ln} for ln in lines if ln.get("status", "approved") != "rejected"
    ]
    return all({k: f[k] for k in keys if k in f} in have for f in fix)


def _measure_proposal(agent_id: str, m: gaps.FiledMeasure) -> Proposal:
    usd = m.unit == "USD"
    scale = 1_000_000 if usd else 1
    rows: list[dict[str, Any]] = [
        {
            "line_item": m.line_item or f"co.segments.filed.{m.concept}",
            "period": f.period,
            "value": round(f.value / scale, 4),
            "unit": "USD" if usd else "count",
            "scale": scale,
            "source": f"{f.form} {f.accession} filed {f.filed}; {f.concept}; {f.url}",
            "status": "approved",
            "line_label": m.line_label or m.family_label,
            "statement": "segments",
            "parent": "",
            "kind": "stock" if f.period.startswith("at ") else "flow",
            "style": "item",
            "sign": 1,
            **({"model_key": key} if (key := model_key("kpi", f"us-gaap:{m.concept}")) else {}),
        }
        for f in m.facts
    ]
    shown = ", ".join(f"{f.end}: {f.value / scale:,.0f}" for f in m.facts[-4:])
    return Proposal(
        agent_id=agent_id,
        target_path="facts[]",
        proposed_value=rows,
        rationale=(
            f"Gap audit: {m.family_label} is a measure of this company's industry and the company files it "
            f"({m.label}; {m.concept}), but the statements don't show its filed figures. {len(rows)} figures"
            + (" in $ millions" if usd else "")
            + f" ({shown}). "
            + (
                f"Accepting adds the filed history to the {m.line_label} line already read from a document."
                if m.line_item
                else "Accepting adds it to Segments & KPIs."
            )
        ),
        evidence=[_evidence(f) for f in m.facts[-6:]],
        claim_type=ClaimType.REPORTED_FACT,
        confidence=0.85,
    )


def _line_fields(line: CompanyLine) -> dict[str, object]:
    return {
        "line_label": line.label,
        "statement": line.statement,
        "parent": line.parent,
        "kind": line.kind,
        "style": line.style,
        "sign": line.sign,
        **line.tags(),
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
