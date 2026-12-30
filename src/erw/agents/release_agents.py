"""Agents that read the company's own earnings release (the results 8-K's press-release exhibit on EDGAR).

A company reports a quarter or a year in its release weeks before the 10-Q or 10-K arrives. Until then the
release is the only source for the new period, so these agents read it (``erw.services.release_figures``):

* **Stage 3** (:class:`ReleaseAgent`, ``sec-earnings-release``):

  - the release's income statement, balance sheet and cash flow rows for the periods the run does not hold
    yet, as facts marked "earnings release, unaudited". A row is proposed only when one of its comparative
    columns equals a figure the company has already filed (that says which line it is, in which unit and
    sign); the rest are listed in the run notes with the reason. When the 10-Q or 10-K is filed, the
    history agent (``sec-xbrl-history``) proposes the filed figures over them and flags differences.
  - the values of the industry's measures (ARR, net revenue retention, net interest margin, comparable
    sales, production...; the industry library's wordings) from the latest releases and the MD&A text of
    the latest annual and quarterly reports, as KPI lines with their period end and source sentence.
  - a flag naming the model lines a release-based fiscal year lacks (the release prints fewer lines than
    the 10-K), so a base year built on it is read with that in mind.

* **Stage 4** (:class:`ReleaseGuidanceAgent`, ``release-guidance``): the newest release's guidance /
  targets / outlook into ``guidance_track[]`` (claim type ``guidance``), and, when the first forecast year
  has no reported quarter but the company guided it, the ``schedules.current_year`` block that sets the
  year from that guidance.

Nothing is written for one company or one industry, and nothing is guessed: when EDGAR cannot be read the
agents propose nothing and the notes say so.
"""

from __future__ import annotations

from typing import Any

from erw.agents.base import AgentContext, register_extra
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.engine.statements import already_present
from erw.ingest import release_tables as rt
from erw.ingest.sec import SecClient, SecError, default_client, pad_cik
from erw.services import release_figures as rf

TITLES = {
    "income": "income statement",
    "balance": "balance sheet",
    "cash_flow": "cash flow statement",
    "segments": "segments and KPIs",
}
KNOWN_NAMES = {"kpi.arr": "Total ending ARR", "kpi.net_new_arr": "Net new ARR", "kpi.rpo": "RPO"}
MAX_NOTES = 12


def _company(ctx: AgentContext) -> dict[str, Any]:
    return (ctx.input.effective().get("brief") or {}).get("company") or {}


def _cik(company: dict[str, Any], client: SecClient) -> str | None:
    if company.get("cik"):
        return pad_cik(company["cik"])
    query = company.get("ticker") or company.get("name")
    match = client.resolve(str(query)) if query else None
    return match.cik if match else None


def _industry(ctx: AgentContext) -> str:
    from erw.ingest import kpi_vocab as kv

    business = ctx.input.effective().get("business")
    return kv.industry_of(business if isinstance(business, dict) else {}) or ""


def _segments(rows: list[dict[str, Any]]) -> tuple[str, ...]:
    """The company's segment names, from the segment lines of its filings."""
    names = {
        str(r.get("line_label") or "")
        for r in rows
        if str(r.get("line_item") or "").startswith("co.segments.segment.")
        and str(r.get("line_item") or "").count(".") >= 4
    }
    return tuple(sorted(n for n in names if n))


def _evidence(rel: rf.Release, quote: str, locator: str = "") -> Evidence:
    return Evidence(source_type=rel.form, ref=rel.accession, page=rel.url, locator=locator, quote=quote[:240])


class ReleaseAgent:
    agent_id = "sec-earnings-release"
    stage = StageId.HISTORY

    def __init__(self, client: SecClient | None = None) -> None:
        self.client = client

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        from erw.agents.stage3_history import _fact_row, _line_fields
        from erw.ingest.company_lines import company_statements
        from erw.ingest.xbrl import extract

        client = self.client or default_client()
        company = _company(ctx)
        current = list((ctx.current_payload or {}).get("facts") or [])
        try:
            cik = _cik(company, client)
            if not cik:
                return []
            companyfacts = client.companyfacts(cik)
            yardstick: list[dict[str, Any]] = [
                _fact_row(f) for f in extract(companyfacts, years=5, quarters=8)
            ]
        except SecError as exc:
            ctx.notes.append(
                f"SEC EDGAR could not be read ({exc}), so the earnings release was not read: no release "
                "figure or KPI is proposed, and nothing was filled in from another source."
            )
            return []
        try:
            cs = company_statements(client, cik, companyfacts, years=5, quarters=8)
            for line, f in cs.facts:
                yardstick.append(
                    {
                        **_fact_row(f),
                        "line_item": line.line_id,
                        **({} if line.standard else _line_fields(line)),
                    }
                )
        except SecError as exc:
            ctx.notes.append(
                f"The company's own statement lines could not be read ({exc}): release rows are tied to "
                "the standard lines only."
            )
        yardstick += [r for r in current if r.get("status", "approved") != "rejected"]
        fig = rf.read(
            client,
            cik,
            companyfacts,
            yardstick,
            industry=_industry(ctx),
            company=str(company.get("name") or ""),
            segments=_segments(yardstick),
        )
        if fig.error:
            ctx.notes.append(fig.error)
            return []
        ctx.notes.extend(fig.notes)
        proposals = self._statements(ctx, fig, current, yardstick)
        proposals += self._kpis(ctx, fig, current)
        return proposals

    # -------------------------------------------------------------- statements
    def _statements(
        self,
        ctx: AgentContext,
        fig: rf.Figures,
        current: list[dict[str, Any]],
        yardstick: list[dict[str, Any]],
    ) -> list[Proposal]:
        out: list[Proposal] = []
        for rel in fig.releases:
            if not rel.facts:
                continue
            present = already_present(current, rel.facts)
            keep = [r for r, have in zip(rel.facts, present, strict=True) if not have]
            if not keep:
                continue
            known = rt.filed(yardstick)
            by: dict[str, list[dict[str, Any]]] = {}
            for r in keep:
                info = known.info.get(str(r["line_item"])) or {}
                by.setdefault(str(r.get("statement") or info.get("statement") or "other"), []).append(r)
            periods = sorted({str(r["period"]) for r in keep})
            for statement, rows in by.items():
                names = list(dict.fromkeys(_how(r).split(" (tied to")[0] for r in rows))
                shown = ", ".join(names[:6]) + (" ..." if len(names) > 6 else "")
                out.append(
                    Proposal(
                        agent_id=self.agent_id,
                        target_path="facts[]",
                        proposed_value=rows,
                        rationale=(
                            f"{len(rows)} figures for the {TITLES.get(statement, statement)} from the "
                            "earnings "
                            f"release filed {rel.filed} ({rt.MARK}): {shown}. Periods: {', '.join(periods)}. "
                            "Each row was matched to its line because a comparative column of the release "
                            "equals the figure already filed for that line. The 10-Q or 10-K replaces these "
                            "when it is filed, and any difference is flagged."
                        ),
                        evidence=[
                            _evidence(rel, f"{_how(r)}: {r['value']:,.2f}", str(r["period"]))
                            for r in rows[:12]
                        ],
                        claim_type=ClaimType.REPORTED_FACT,
                        confidence=0.8,
                    )
                )
            missing = _missing_lines(rel, keep, known)
            if missing:
                end = rel.period.end if rel.period else ""
                listed = ", ".join(missing[:10]) + (" ..." if len(missing) > 10 else "")
                out.append(
                    Proposal(
                        agent_id=self.agent_id,
                        target_path="flags[]",
                        proposed_value={
                            "title": (
                                f"The fiscal year ended {end} comes from the "
                                f"earnings release, which does not give {len(missing)} line(s) the last "
                                "annual "
                                f"report did: {listed}. "
                                "They stay empty for that year until the 10-K is filed"
                            ),
                            "severity": "medium",
                            "status": "open",
                            "source": rel.source,
                        },
                        rationale=(
                            "A release prints fewer lines than the annual report. A model base year built on "
                            "it has no figure for these lines; nothing was estimated in their place."
                        ),
                        evidence=[_evidence(rel, "Lines not in the release: " + ", ".join(missing[:10]))],
                        claim_type=ClaimType.REPORTED_FACT,
                        confidence=0.8,
                    )
                )
            if rel.left_out:
                shown_n = [x for x in rel.left_out if not x.startswith(("KPI:", "guidance:"))]
                if shown_n:
                    ctx.notes.append(
                        f"Earnings release filed {rel.filed}: {len(shown_n)} statement row(s) were not read "
                        "because they could not be tied to one filed line: "
                        + "; ".join(x.split(": ", 1)[-1] for x in shown_n[:MAX_NOTES])
                        + (" ..." if len(shown_n) > MAX_NOTES else "")
                    )
        return out

    # -------------------------------------------------------------- KPIs
    def _kpis(self, ctx: AgentContext, fig: rf.Figures, current: list[dict[str, Any]]) -> list[Proposal]:
        from erw.ingest import kpi_vocab as kv

        pairs = fig.kpis
        if not pairs:
            left = [x[5:] for r in fig.releases for x in r.left_out if x.startswith("KPI: ")]
            if left:
                ctx.notes.append(
                    "Industry measures in the releases and filings that were not read: "
                    + "; ".join(list(dict.fromkeys(left))[:MAX_NOTES])
                )
            return []
        # a measure the run already has a line for (from XBRL, an upload) goes onto that line
        lines: dict[str, dict[str, Any]] = {}
        for f in current:
            if f.get("status", "approved") == "rejected" or not f.get("line_label"):
                continue
            if str(f.get("line_item") or "").startswith("co.") and f.get("statement") != "segments":
                continue
            fam = kv.family_of(str(f["line_label"]))
            if fam is not None:
                lines.setdefault(fam.key, f)
        names = {v.key: KNOWN_NAMES.get(v.key, v.label) for _r, v in pairs}
        rows = rf.kpi_fact_rows(fig, names)
        by_line: dict[str, list[tuple[dict[str, Any], rf.Release, Any]]] = {}
        for row, (rel, v) in zip(rows, pairs, strict=True):
            have = lines.get(v.key)
            if have is not None and have.get("unit") == row["unit"]:
                row["line_item"] = have["line_item"]
                for k in ("line_label", "statement", "parent", "style"):
                    if have.get(k) is not None:
                        row[k] = have[k]
            by_line.setdefault(str(row["line_item"]), []).append((row, rel, v))
        out: list[Proposal] = []
        for items in by_line.values():
            cand = [r for r, _rel, _v in items]
            present = already_present(current, cand)
            keep = [it for it, have in zip(items, present, strict=True) if not have]
            if not keep:
                continue
            keep.sort(key=lambda it: it[2].end)
            label = str(keep[0][0]["line_label"])
            measure = keep[0][2].label
            unit = keep[0][2].unit
            shown = ", ".join(f"{v.period}: {_fmt(v.value, unit)}" for _r, _rel, v in keep[-6:])
            docs = list(dict.fromkeys(rel.title for _r, rel, _v in keep))
            out.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="facts[]",
                    proposed_value=[r for r, _rel, _v in keep],
                    rationale=(
                        f"{label} as the company states it, from {docs[0]}"
                        + (f" and {len(docs) - 1} more document(s)" if len(docs) > 1 else "")
                        + f": {shown}. Read with the industry library's wordings for {measure}; each "
                        "value carries its period end and the sentence or table row it came from. Shown on "
                        "the Segments & KPIs tab."
                    ),
                    evidence=[_evidence(rel, v.quote, v.period) for _r, rel, v in keep[-8:]],
                    claim_type=ClaimType.REPORTED_FACT,
                    confidence=0.8,
                )
            )
        left = [x[5:] for r in fig.releases for x in r.left_out if x.startswith("KPI: ")]
        if left:
            ctx.notes.append(
                "Industry measures in the releases and filings that were not read: "
                + "; ".join(list(dict.fromkeys(left))[:MAX_NOTES])
            )
        return out


def _how(row: dict[str, Any]) -> str:
    """The release's own wording of a fact row ("Total revenue (tied to ...)"), from its source."""
    src = str(row.get("source") or "")
    if rt.MARK not in src:
        return str(row.get("line_label") or row.get("line_item") or "")
    return src.split(f"{rt.MARK}: ", 1)[-1].rsplit(";", 1)[0].strip()


def _fmt(v: float, unit: str) -> str:
    if unit == "pct":
        return f"{v:.1%}"
    if unit == "usd_m":
        return f"${v:,.0f}m"
    if unit == "usd":
        return f"${v:,.2f}"
    return f"{v:,.0f}"


def _missing_lines(rel: rf.Release, rows: list[dict[str, Any]], known: rt.Filed) -> list[str]:
    """Standard lines the last annual report gave that a release-based fiscal year does not have."""
    if rel.period is None or not rel.closes_year:
        return []
    from erw.engine.statements import STATEMENTS

    end = rel.period.end
    got = {str(r["line_item"]) for r in rows if str(r["period"]).endswith(end)}
    if not any(str(r["period"]).startswith("FY") and str(r["period"]).endswith(end) for r in rows):
        return []
    prior = sorted(e for (_ln, k, e) in known.cells if k == "FY" and e < end)
    if not prior:
        return []
    last = prior[-1]
    out = []
    for _name, (_title, defs) in STATEMENTS.items():
        for d in defs:
            had = (d.key, "FY", last) in known.cells or (d.key, "I", last) in known.cells
            if had and d.key not in got and d.label not in out:
                out.append(d.label)
    return out


class ReleaseGuidanceAgent:
    agent_id = "release-guidance"
    stage = StageId.FORECAST

    def __init__(self, client: SecClient | None = None) -> None:
        self.client = client

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        client = self.client or default_client()
        company = _company(ctx)
        current = ctx.current_payload or {}
        try:
            cik = _cik(company, client)
            if not cik:
                return []
            companyfacts = client.companyfacts(cik)
        except SecError as exc:
            ctx.notes.append(
                f"SEC EDGAR could not be read ({exc}), so the earnings release's guidance was not read: no "
                "guidance is proposed from it."
            )
            return []
        fig = rf.read(
            client,
            cik,
            companyfacts,
            [],
            industry=_industry(ctx),
            company=str(company.get("name") or ""),
            releases=1,
            filings=False,
        )
        if fig.error:
            ctx.notes.append(fig.error.replace("no release figure, KPI or guidance", "no guidance"))
            return []
        rel = fig.latest
        rows = fig.guidance
        if rel is None or not rows:
            ctx.notes.append(
                "The latest earnings release gives no guidance the reader could date and put a unit on"
                + (f" (release filed {rel.filed})." if rel else ".")
            )
            return []
        tracked = current.get("guidance_track") or []
        have = {_gkey(g) for g in tracked if isinstance(g, dict)}
        proposals: list[Proposal] = []
        fresh: list[dict[str, Any]] = []
        for g in rows:
            if _gkey(g) in have:
                continue
            fresh.append(g)
            unit = str(g["unit"])
            rng = (
                f"{_fmt(g['low'], unit)} to {_fmt(g['high'], unit)}"
                if g["low"] != g["high"]
                else _fmt(g["value"], unit)
            )
            basis = {"gaap": " (GAAP)", "non_gaap": " (non-GAAP)"}.get(str(g.get("basis") or ""), "")
            proposals.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="guidance_track[]",
                    proposed_value={
                        k: g.get(k)
                        for k in (
                            "metric",
                            "basis",
                            "label",
                            "period",
                            "value",
                            "unit",
                            "low",
                            "high",
                            "report_date",
                            "doc_title",
                            "page",
                            "cited_by",
                        )
                    },
                    rationale=(
                        f"Company guidance in the earnings release filed {rel.filed}: {g['label']}{basis} "
                        f"{g['period']} {rng}. Once accepted it sets the guided year and quarters in the "
                        "forecast, and the reasonableness check flags a base case outside this range."
                    ),
                    evidence=[_evidence(rel, str(g.get("quote") or ""), str(g["period"]))],
                    claim_type=ClaimType.GUIDANCE,
                    confidence=0.85,
                )
            )
        left = [x[10:] for x in rel.left_out if x.startswith("guidance: ")]
        if left:
            ctx.notes.append(
                f"Guidance in the release filed {rel.filed} that was not read: " + "; ".join(left[:MAX_NOTES])
            )
        proposals += self._guided_year(ctx, current, [*tracked, *fresh], rel)
        return proposals

    def _guided_year(
        self, ctx: AgentContext, current: dict[str, Any], guidance: list[dict[str, Any]], rel: rf.Release
    ) -> list[Proposal]:
        """``schedules.current_year`` set from guidance when the first forecast year has no reported
        quarter (the release that closed last year guided this one)."""
        from erw.engine import quarters
        from erw.engine.history import history_table

        base = (current.get("schedules") or {}).get("base")
        have = (current.get("schedules") or {}).get("current_year") or {}
        history = ctx.input.effective().get("history") or {}
        facts = history.get("facts") or []
        if not base or not facts:
            return []
        table = history_table(facts)
        # the accepted base year is last year's until the Stage 4 agent's new base year (proposed in the
        # same pass) is accepted, and so is the block held for it: read the forecast years Stage 3 gives now
        fresh = quarters.rolled_periods(facts, list(base.get("periods") or []))
        if fresh != list(base.get("periods") or []):
            base = {**base, "periods": fresh}
        if not quarters.same_year(have, base):
            have = {}  # held for a year that is history now: not this year's block
        if have.get("quarters") or have.get("guided"):
            return []
        block = quarters.current_year_block(facts, base, table.fy_ends, guidance)
        if not block or block.get("quarters") or not block.get("guided"):
            return []
        est = quarters.estimate(block, guidance, "base") or {}
        return [
            Proposal(
                agent_id=self.agent_id,
                target_path="schedules.current_year",
                proposed_value=block,
                rationale=(
                    f"{block['fy']} has no reported quarter yet, and the release filed {rel.filed} guides "
                    "it. "
                    f"With the guidance above accepted, {block['period']} revenue is set from it: "
                    f"{str(est.get('method') or '').rstrip('.')}. Upside and downside take the top and "
                    "bottom "
                    "of the range. Without the guidance the year stays with the annual drivers."
                ),
                evidence=[_evidence(rel, str(block.get("reason") or ""))],
                claim_type=ClaimType.GUIDANCE,
                confidence=0.8,
            )
        ]


def _gkey(g: dict[str, Any]) -> tuple[Any, ...]:
    return (
        g.get("metric"),
        g.get("basis") or "",
        str(g.get("period") or "").replace(" ", ""),
        g.get("low"),
        g.get("high"),
    )


register_extra(ReleaseAgent())
register_extra(ReleaseGuidanceAgent())
