"""Stage 4 agent: forecast starting points from approved history (blueprint 3.2, "forecast support").

Proposes, for the analyst to accept or edit:
* ``schedules.base``: the latest reported year and opening balance sheet (reported facts, with sources)
* ``schedules.base_rates``: historical growth, margins and ratios (derived from reported facts)
* one ``assumptions[]`` proposal per case (base, upside, downside): history-anchored defaults, labelled
  as assumptions; growth fades from the last reported year to 3%. Replace with guidance and your own
  driver build.
* ``case_weights``: 50 / 25 / 25
* ``schedules.current_year``: the first forecast year's reported quarters (and last year's), so that year is
  forecast as year-to-date actual + the guided or estimated remaining quarters (erw.engine.quarters)

It never writes statements: the engine recomputes those from whatever assumptions are accepted.
"""

from __future__ import annotations

from typing import Any

from erw.agents.base import AgentContext, register
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.engine import quarters
from erw.engine.forecast import CASES, DRIVERS, default_cases, required_drivers
from erw.engine.history import HistoryTable, base_rates, base_year, history_table


class ForecastAgent:
    agent_id = "engine-forecast-defaults"
    stage = StageId.FORECAST

    def __init__(self, price_fetch: Any = None) -> None:
        self.price_fetch = price_fetch  # a stub for prices_yahoo.fetch_raw (tests)

    def share_price(self, ctx: AgentContext) -> dict[str, Any] | None:
        """The current share price for the buyback default: the one typed under Add inputs, else the last
        close from the price source. None, with a note naming the source, when neither can be read."""
        from erw.agents.stage5_valuation import user_price

        typed = user_price(ctx)
        if typed:
            return {"value": typed[0], "date": typed[1], "source": "your input"}
        brief = ctx.input.inherited.get(StageId.BRIEF.key) or {}
        ticker = str((brief.get("company") or {}).get("ticker") or "").strip().upper()
        if ticker:
            from erw.config import settings
            from erw.ingest import prices_yahoo

            try:
                prices = prices_yahoo.load(ticker, settings().cache_dir, fetch=self.price_fetch)
            except Exception:  # noqa: BLE001 - a price source problem must not block the forecast
                prices = []
            if prices:
                day, close = prices[-1]
                return {"value": close, "date": day, "source": prices_yahoo.SOURCE}
        ctx.notes.append(
            "Buyback price: no share price could be read"
            + (f" for {ticker} from Yahoo Finance (unofficial)" if ticker else " (no ticker in the brief)")
            + ", so the default is a labelled placeholder. Add the price under Add inputs and run the agent "
            "again."
        )
        return None

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        history = ctx.input.effective().get("history", {})
        table = history_table(history.get("facts", []))
        base = base_year(table)
        if base is None:
            return []
        rates = base_rates(table)
        current = ctx.current_payload or {}
        have = {(a.get("case"), a.get("driver")) for a in current.get("assumptions", [])}
        evidence = [
            Evidence(source_type="stage3", ref=item, locator=src.split(";")[0], page=src.rsplit("; ", 1)[-1])
            for item, src in base.get("sources", {}).items()
        ]
        proposals = [
            Proposal(
                agent_id=self.agent_id,
                target_path="schedules.base",
                proposed_value=base,
                rationale=(
                    f"Base year {base['label']} (ended {base['fy_end']}) from approved Stage 3 facts: "
                    f"revenue {base['revenue']:,.0f}, cash {base['cash']:,.0f}, debt {base['debt']:,.0f}, "
                    f"equity {base['equity']:,.0f} ($ millions). "
                    f"Forecast years {base['periods'][0]} to {base['periods'][-1]}."
                ),
                evidence=evidence,
                claim_type=ClaimType.REPORTED_FACT,
                confidence=0.95,
            ),
            Proposal(
                agent_id=self.agent_id,
                target_path="schedules.base_rates",
                proposed_value=rates,
                rationale="Historical ratios: "
                + "; ".join(
                    f"{DRIVERS.get(k, (k,))[0]} avg {v['avg3']:.1%} (last {v['last']:.1%})"
                    for k, v in rates.items()
                ),
                evidence=evidence[:1],
                claim_type=ClaimType.REPORTED_FACT,
                confidence=0.9,
            ),
        ]
        proposals += _current_year(table, history.get("facts", []), base, current, evidence, ctx.notes)
        needs_price = "buyback_price" in required_drivers(base) and not any(
            d == "buyback_price" for _, d in have
        )
        defaults = default_cases(base, rates, self.share_price(ctx) if needs_price else None)
        for case in CASES:
            rows = [a for a in defaults if a["case"] == case and (case, a["driver"]) not in have]
            if not rows:
                continue
            growth = next((a for a in rows if a["driver"] == "revenue_growth"), None)
            path = ", ".join(f"{v:.1%}" for v in growth["values"].values()) if growth else ""
            proposals.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="assumptions[]",
                    proposed_value=rows,
                    rationale=f"{case.capitalize()} case, {len(rows)} drivers. Revenue growth {path}. "
                    + rows[0]["rationale"].split(".")[0]
                    + ". Defaults anchored on history; edit them before approving.",
                    evidence=evidence[:1],
                    claim_type=ClaimType.ANALYST_ASSUMPTION,
                    confidence=0.5,
                )
            )
        if not current.get("case_weights"):
            proposals.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="case_weights",
                    proposed_value={"base": 0.5, "upside": 0.25, "downside": 0.25},
                    rationale="Default probability weights 50% base, 25% upside, 25% downside.",
                    evidence=[],
                    claim_type=ClaimType.ANALYST_ASSUMPTION,
                    confidence=0.5,
                )
            )
        return proposals


def _current_year(
    table: HistoryTable,
    facts: list[dict[str, Any]],
    base: dict[str, Any],
    current: dict[str, Any],
    evidence: list[Evidence],
    notes: list[str],
) -> list[Proposal]:
    """``schedules.current_year`` when Stage 3 has quarters of the first forecast year (and the block differs
    from the accepted one); otherwise a note saying why the year is left to the annual drivers."""
    block = quarters.current_year_block(facts, base, table.fy_ends)
    if not block:
        return []
    if not block.get("quarters"):
        notes.append(str(block.get("reason") or ""))
        return []
    have = (current.get("schedules") or {}).get("current_year") or {}
    if have.get("quarters") == block["quarters"] and have.get("prior") == block["prior"]:
        return []
    if have and "apply" in have:
        block["apply"] = bool(have["apply"]) and block["apply"]
    est = quarters.estimate(block, current.get("guidance_track") or [], "base") or {}
    q_txt = ", ".join(f"{q} {v:,.0f}" for q, v in block["quarters"].items())
    how = (
        est.get("method")
        or est.get("reason")
        or block.get("reason")
        or "the remaining quarters need guidance or last year's quarters"
    )
    return [
        Proposal(
            agent_id=ForecastAgent.agent_id,
            target_path="schedules.current_year",
            proposed_value=block,
            rationale=(
                f"{block['fy']} is partly reported: {q_txt} (revenue, $ millions, from Stage 3). "
                f"The model sets {block['period']} from them: {how.rstrip('.')}. Accepted guidance for "
                "the remaining quarters is used when the model recalculates."
            ),
            evidence=[
                Evidence(source_type="stage3", ref="revenue", locator=str(src).split(";")[0][:200])
                for src in list((block.get("sources") or {}).values())[:4]
            ]
            or evidence[:1],
            claim_type=ClaimType.REPORTED_FACT,
            confidence=0.9,
        )
    ]


register(ForecastAgent())
