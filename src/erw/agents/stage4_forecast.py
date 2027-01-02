"""Stage 4 agent: forecast starting points from approved history (blueprint 3.2, "forecast support").

Proposes, for the analyst to accept or edit:
* ``schedules.base``: the latest reported year and opening balance sheet (reported facts, with sources)
* ``schedules.base_rates``: historical growth, margins and ratios (derived from reported facts)
* one ``assumptions[]`` proposal per case (base, upside, downside): history-anchored defaults, labelled
  as assumptions; growth fades from the last reported year to 3%. Replace with guidance and your own
  driver build.
* ``schedules.case_shocks``: the named risks the upside and downside are built from, each sized on evidence
  (erw.engine.shocks, erw.services.case_evidence)
* ``case_weights``: 50 / 25 / 25
* ``schedules.current_year``: the first forecast year's reported quarters (and last year's), so that year is
  forecast as year-to-date actual + the guided or estimated remaining quarters (erw.engine.quarters)

It never writes statements: the engine recomputes those from whatever assumptions are accepted.
"""

from __future__ import annotations

import re
from typing import Any

from erw.agents.base import AgentContext, register
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.engine import bank_model, latest, model3, quarters, retail_model, saas_model, shocks
from erw.engine.forecast import CASES, DRIVERS, LATEST_DRIVERS, default_cases, required_drivers
from erw.engine.history import HistoryTable, base_gap, base_rates, base_year, history_table
from erw.ingest import share_splits


class ForecastAgent:
    agent_id = "engine-forecast-defaults"
    stage = StageId.FORECAST

    def __init__(self, price_fetch: Any = None, case_sources: Any = None) -> None:
        self.price_fetch = price_fetch  # a stub for prices_yahoo.fetch_raw (tests)
        self.case_sources = case_sources  # company -> services.case_evidence.read_sources' result (tests)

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
            from erw.ingest import prices_tiingo

            try:
                prices, source = prices_tiingo.weekly(ticker, settings().cache_dir, self.price_fetch)
            except Exception:  # noqa: BLE001 - a price source problem must not block the forecast
                prices, source = [], ""
            if prices:
                day, close = prices[-1]
                return {"value": close, "date": day, "source": source}
        ctx.notes.append(
            "Buyback price: no share price could be read"
            + (f" for {ticker} from Tiingo or Yahoo Finance" if ticker else " (no ticker in the brief)")
            + ", so the default is a labelled placeholder. Add the price under Add inputs and run the agent "
            "again."
        )
        return None

    def _template(
        self,
        ctx: AgentContext,
        table: HistoryTable,
        history: dict[str, Any],
        base: dict[str, Any],
        rates: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Switch ``base`` (and ``rates``) to the forecast template the run's industry module asks for
        (``industry_library.json`` ``forecast_template``). A bank whose filings lack a line the template
        needs keeps the general model, with a note naming the lines. Returns the CET1 / RWA input, if any."""
        from erw.ingest import industry_library

        pack = _pack_id(ctx)
        template = industry_library.forecast_template(pack)
        if template == saas_model.TEMPLATE:
            self._saas(ctx, table, history, base, rates, pack)
            return None
        if template == retail_model.TEMPLATE:
            self._retail(ctx, table, history, base, rates, pack)
            return None
        if template != bank_model.TEMPLATE:
            return None
        missing = bank_model.missing_lines(table)
        if missing:
            ctx.notes.append(
                f"The {pack} industry module asks for the bank forecast template, but the approved "
                f"Stage 3 facts have no {', '.join(missing)} for {base['label']}: the general "
                "three-statement model is used instead. Approve those lines in Stage 3 and run the agent "
                "again."
            )
            return None
        bank = bank_model.bank_base(table, history.get("lines") or [])
        if not bank:
            return None
        base["template"] = bank_model.TEMPLATE
        base["template_from"] = pack
        base["bank"] = bank
        rates.update(bank_model.bank_rates(table))
        capital = _capital_input(ctx)
        if not capital:
            ctx.notes.append(
                "Bank template: CET1 and risk-weighted assets are not in SEC XBRL, so capital is not "
                "modelled and buybacks are not limited by a CET1 target. Add both under Add inputs (for "
                "example 'CET1 15.0%, RWA $1.85 trillion, 10-K 2025 regulatory capital note') and run the "
                "agent again."
            )
        return capital

    @staticmethod
    def _company(ctx: AgentContext) -> str:
        """The company's name from the brief (to read "Total <Name> ARR" as the company's ARR)."""
        brief = ctx.input.inherited.get(StageId.BRIEF.key) or {}
        c = brief.get("company") or {}
        return str(c.get("name") or c.get("company_name") or "")

    def _saas(
        self,
        ctx: AgentContext,
        table: HistoryTable,
        history: dict[str, Any],
        base: dict[str, Any],
        rates: dict[str, Any],
        pack: str,
    ) -> None:
        """The SaaS template (erw.engine.saas_model): the revenue build the company's own facts support,
        the mix, deferred revenue, S&M / G&A, capitalised software; what is not reported is noted."""
        if not model3.is_detailed(base):
            ctx.notes.append(
                f"The {pack} industry module asks for the SaaS forecast template, but the base year has no "
                "balance-sheet detail: the general model is used. Re-accept the Stage 3 base year."
            )
            return
        saas = saas_model.saas_base(table, history.get("facts") or [], base, self._company(ctx))
        base["template"] = saas_model.TEMPLATE
        base["template_from"] = pack
        base["saas"] = saas
        saas_model.base_fields(table, saas, base)
        rates.update(saas_model.saas_rates(table, saas))
        missing = "; ".join(f"{x['item']} ({x['why']})" for x in saas.get("not_reported") or [])
        ctx.notes.append(
            f"SaaS template: revenue from {saas['mode_label'].lower()}. "
            + " ".join(saas.get("uses") or [])
            + (f" Not reported, so not modelled or estimated: {missing}." if missing else "")
        )

    @staticmethod
    def _captive(
        ctx: AgentContext, table: HistoryTable, history: dict[str, Any], base: dict[str, Any]
    ) -> None:
        """A captive finance arm (erw.engine.captive), for any company whose Stage 3 holds the split: the
        base year carries it, so interest is charged on the rest of the company's debt only and Stage 5
        values the two apart. A finance arm the filing does not split is carried as "not separated", with
        the reason, and the consolidated treatment stays."""
        from erw.engine import captive

        flags = [
            str(f.get("title") or "")
            for f in history.get("flags") or []
            if isinstance(f, dict) and f.get("status", "open") != "dismissed"
        ]
        split = captive.from_history(table, str(base["fy_end"]), flags)
        if not split:
            return
        base["captive"] = split
        if split.get("available"):
            fin, prod = split["finance"], split["product"]
            ctx.notes.append(
                f"Finance arm ({split['label']}): its debt ${fin['debt']:,.0f}m is apart from the rest of "
                f"the company's ${prod['debt']:,.0f}m at {split['end']}. Interest below operating income "
                "is charged on the rest only"
                + (
                    f" (${prod['interest']:,.0f}m; the arm's ${fin['interest']:,.0f}m is an operating cost)"
                    if "interest" in prod and "interest" in fin
                    else " where the filing gives that interest"
                )
                + ", and Stage 5 leaves the arm's debt out of net debt."
            )
        else:
            ctx.notes.append(
                "Finance arm not separated: "
                + str(split.get("why") or "the split is not on file")
                + ". Interest is charged on all debt and Stage 5 subtracts all of it (the consolidated "
                "treatment), which overstates both for a company that lends to its customers."
            )

    @staticmethod
    def _industrial(ctx: AgentContext, table: HistoryTable, base: dict[str, Any]) -> None:
        """Orders, backlog and operating leverage (erw.engine.industrial) for a company whose industry's
        model guide names the order-book build: the block the exhibits, the Excel sheet and the report
        read. What Stage 3 does not hold is listed in the notes, never estimated."""
        from erw.engine import industrial
        from erw.ingest import industry_library

        if not industrial.applies(industry_library.model_guide(_pack_id(ctx))):
            return
        block = industrial.block(table, base)
        base["industrial"] = block
        if block.get("not_reported"):
            ctx.notes.append("Orders and backlog: " + "; ".join(block["not_reported"]) + ".")

    @staticmethod
    def _retail(
        ctx: AgentContext,
        table: HistoryTable,
        history: dict[str, Any],
        base: dict[str, Any],
        rates: dict[str, Any],
        pack: str,
    ) -> None:
        """The retail template (erw.engine.retail_model), when the store figures of Stage 3 hold what it
        needs; otherwise the general model stays, and the note says what is missing."""
        block, why = retail_block(ctx, table, history, base, pack)
        if block is None and not why:
            ctx.notes.append(
                "The general model is used, as asked under Add inputs (not the retail template)."
            )
            return
        if block is None:
            ctx.notes.append(
                f"The {pack} industry module asks for the retail forecast template, but {why}: the general "
                "three-statement model is used instead. Retailers that sell mostly online report no "
                "comparable sales and stay on it."
                + (
                    " To use the retail template all the same, type 'use the retail template' "
                    "under Add inputs "
                    "and run the agent again."
                    if "its format is" in why
                    else ""
                )
            )
            return
        base["template"] = retail_model.TEMPLATE
        base["template_from"] = pack
        base["retail"] = block
        rates.update(retail_model.retail_rates(block, rates))
        left = "; ".join(f"{x['what']} ({x['why']})" for x in block["excluded"])
        ctx.notes.append(
            f"Retail template. {retail_model.MODES[block['mode']]}. Comparable sales {block['comp_from']}."
            + (f" Left out: {left}." if left else "")
            + f" {block['leases']['text']}"
        )

    def _latest(
        self,
        ctx: AgentContext,
        table: HistoryTable,
        history: dict[str, Any],
        base: dict[str, Any],
        rates: dict[str, Any],
    ) -> None:
        """Add the latest twelve months to the history ratios (``erw.engine.latest``), so ratio defaults
        start from the latest reported period and not from a fiscal year that is three quarters old. The
        same history function as the template's own computes them; a line without all the quarters keeps
        the last fiscal year, and the note says how many drivers were updated."""
        facts = history.get("facts") or []
        got = latest.ttm_facts(facts, list(table.fy_ends))
        if got is None:
            return
        facts2, info = got
        t2 = history_table(facts2)
        if not t2.fy_ends or t2.fy_ends[-1] != info["end"]:
            return
        r2 = base_rates(t2)
        allowed = set(LATEST_DRIVERS)
        try:
            if bank_model.is_bank(base):
                r2.update(bank_model.bank_rates(t2))
                allowed = set(bank_model.LATEST_DRIVERS)
            elif saas_model.is_saas(base):
                base2 = base_year(t2)
                if base2 is not None:
                    saas2 = saas_model.saas_base(t2, facts2, base2, self._company(ctx))
                    r2.update(saas_model.saas_rates(t2, saas2))
                    allowed |= set(saas_model.LATEST_DRIVERS)
        except Exception as exc:  # noqa: BLE001 - the template's ratios keep the fiscal year, and say so
            ctx.notes.append(
                f"Latest twelve months: the template's own ratios could not be computed for the "
                f"{info['period']} ({type(exc).__name__}: {exc}); they start from {info['base']}."
            )
        done = latest.attach(rates, r2, info, allowed)
        if done:
            ctx.notes.append(
                f"Ratio defaults start from the {info['period']} ({info['base']} + {info['quarters']} "
                f"reported quarter{'s' if info['quarters'] > 1 else ''} - the same a year earlier), not "
                f"from {info['base']}: {len(done)} cost, margin or payout "
                f"ratio{'s' if len(done) > 1 else ''}. Balance-sheet ratios "
                "and rates on opening balances keep the fiscal year end (quarter-end balances are seasonal)."
            )

    def _case_shocks(
        self,
        ctx: AgentContext,
        base: dict[str, Any],
        rates: dict[str, Any],
        defaults: list[dict[str, Any]],
        proposals: list[Proposal],
        capital: dict[str, Any] | None,
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """(the ``case_shocks`` block, the default rows with the upside and downside derived from it), or
        (None, defaults) when the forecast has one already (the analyst's from then on) or nothing can be
        sized, which the notes say. A failure to build it is a note: the forecast never waits on it."""
        from erw.engine.forecast import recalc
        from erw.services import case_evidence, street

        current = ctx.current_payload or {}
        sched = current.get("schedules") or {}
        if shocks.block(sched):
            return None, defaults
        company = (ctx.input.effective().get(StageId.BRIEF.key) or {}).get("company") or {}
        stored = list(current.get("assumptions") or [])
        have = {a.get("driver") for a in stored if a.get("case", "base") == "base"}
        year = next((p.proposed_value for p in proposals if p.target_path == "schedules.current_year"), None)
        temp = {
            **current,
            "assumptions": stored + [a for a in defaults if a["case"] == "base" and a["driver"] not in have],
            "schedules": {
                **sched,
                "base": base,
                "base_rates": rates,
                **({"current_year": year} if year else {}),
                **({"bank_capital": capital} if capital else {}),
            },
        }
        ticker = str(company.get("ticker") or "").strip().upper()
        try:
            rows = list(street.load(ticker, ctx.run_id, use_yahoo=False).rows) if ticker else []
        except Exception as exc:  # noqa: BLE001 - reported; the brokers' range is then not used
            rows = []
            ctx.notes.append(f"Case risks: broker estimates could not be read ({type(exc).__name__}: {exc}).")
        try:
            sources = (self.case_sources or case_evidence.read_sources)(company)
            blk = case_evidence.propose_block(
                temp, _pack_id(ctx), company, defaults, street_rows=rows, sources=sources
            )
            if blk is not None:
                done = recalc({**temp, "schedules": {**temp["schedules"], "case_shocks": blk}})
        except Exception as exc:  # noqa: BLE001 - reported; the cases keep the template's spreads
            ctx.notes.append(
                f"Upside and downside are not built from named risks: {type(exc).__name__}: {exc}. They are "
                "the template's spreads around the base case."
            )
            return None, defaults
        if blk is None:
            ctx.notes.append(
                "Upside and downside are not built from named risks: no source gives a size for any of the "
                "industry's risks (no SEC history, industry range or broker range). They are the template's "
                "spreads around the base case."
            )
            return None, defaults
        for key in ("facts_error", "bench_error"):
            if sources.get(key):
                ctx.notes.append(f"Case risks: {sources[key]}.")
        blk = done["schedules"]["case_shocks"]
        for case, drivers in (blk.get("released") or {}).items():
            ctx.notes.append(
                f"{shocks.NAMES[case]} case: {len(drivers)} row{'s' if len(drivers) > 1 else ''} "
                "differ from the program's defaults, so they were left as they are. Use “Follow the "
                "risks again” on the case to replace them."
            )
        return blk, [a for a in defaults if a["case"] == "base" or not shocks.active(blk, a["case"])] + [
            a for a in done["assumptions"] if a["case"] != "base" and shocks.active(blk, a["case"])
        ]

    def _shock_proposal(self, blk: dict[str, Any], evidence: list[Evidence]) -> Proposal:
        left = "; ".join(f"{s['label']}: {s['why']}" for s in blk.get("skipped") or [])
        return Proposal(
            agent_id=self.agent_id,
            target_path="schedules.case_shocks",
            proposed_value=blk,
            rationale=". ".join(
                f"{shocks.NAMES[c]}: {_shock_text(blk, c)}" for c in shocks.CASES if shocks.active(blk, c)
            )
            + ". Each size comes from evidence shown on the page; change a size, switch a risk off, or edit "
            "the rows." + (f" Left out: {left}." if left else ""),
            evidence=evidence[:1],
            claim_type=ClaimType.ANALYST_ASSUMPTION,
            confidence=0.5,
        )

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        history = ctx.input.effective().get("history", {})
        table = history_table(history.get("facts", []))
        base = base_year(table)
        if base is None:
            ctx.notes.append("No forecast was built. " + base_gap(table))
            return []
        rates = base_rates(table)
        current = ctx.current_payload or {}
        split_note = share_splits.note(history.get("share_basis"))
        if split_note:
            # carried with the base year: the model, the Excel export and Stage 5 read it from there
            base["share_basis_note"] = split_note
            splits = share_splits.splits_of(history.get("share_basis"))
            base["share_basis"] = {"splits": [s.as_dict() for s in splits]}
            ctx.notes.append(split_note)
        if base.get("cost_build_note"):
            ctx.notes.append(str(base["cost_build_note"]))
        self._captive(ctx, table, history, base)
        self._industrial(ctx, table, base)
        capital = self._template(ctx, table, history, base, rates)
        self._latest(ctx, table, history, base, rates)
        if retail_model.is_retail(base):
            base["retail"]["first_year_reported"] = any("latest" in r for r in rates.values())
        from erw.ingest import industry_library

        rule = industry_library.current_year_rule(_pack_id(ctx))
        if rule:
            base["current_year_rule"] = rule  # read when the current year is set from reported quarters
        grow = industry_library.growth_default(_pack_id(ctx))
        if grow:
            base["growth_rule"] = grow  # the default growth path of a cyclical industry (driver_tree)
            ctx.notes.append(
                "Growth defaults: " + str(grow.get("why") or "the industry follows a cycle") + ". Later "
                "years start from the median of the reported years' growth, not from last year's."
            )
        # growth that includes a deal (erw.ingest.acquisitions): organic growth is the starting point where
        # the filings give it; where they don't, growth stays as reported and the note says a deal is in it
        from erw.engine import history as history_engine

        growth_notes = (
            history_engine.prefer_organic(rates)
            + history_engine.mark_deals(table, rates)
            + history_engine.deal_notes(table, rates)
        )
        if growth_notes:
            base["growth_notes"] = growth_notes
            ctx.notes.extend(growth_notes)
        have = {(a.get("case"), a.get("driver")) for a in current.get("assumptions", [])}
        evidence = [
            Evidence(source_type="stage3", ref=item, locator=src.split(";")[0], page=src.rsplit("; ", 1)[-1])
            for item, src in base.get("sources", {}).items()
        ]
        if bank_model.is_bank(base):
            b = base["bank"]
            base_text = (
                f"Bank template (industry module {base.get('template_from')}). Base year {base['label']} "
                f"(ended {base['fy_end']}) from approved Stage 3 facts: net interest income "
                f"{b['net_interest_income']:,.0f}, fees {b['fee_income']:,.0f}, loans {b['loans']:,.0f}, "
                f"deposits {b['deposits']:,.0f}, common equity {b['common_equity']:,.0f} ($ millions). "
                f"Forecast years {base['periods'][0]} to {base['periods'][-1]}."
            )
        elif saas_model.is_saas(base):
            s = base["saas"]
            base_text = (
                f"SaaS template (industry module {base.get('template_from')}). Base year {base['label']} "
                f"(ended {base['fy_end']}) from approved Stage 3 facts: revenue {base['revenue']:,.0f}, cash "
                f"{base['cash']:,.0f}, debt {base['debt']:,.0f} ($ millions). Revenue: {s['mode_label']}. "
                + " ".join(s.get("uses") or [])
                + f" Forecast years {base['periods'][0]} to {base['periods'][-1]}."
            )
        elif retail_model.is_retail(base):
            r = base["retail"]
            base_text = (
                f"Retail template (industry module {base.get('template_from')}). Base year {base['label']} "
                f"(ended {base['fy_end']}, "
                f"{r['calendar']['weeks'].get('FY' + base['fy_end'][:4], 52)} weeks) from "
                f"approved Stage 3 facts: revenue {base['revenue']:,.0f}, cash {base['cash']:,.0f}, debt "
                f"{base['debt']:,.0f} ($ millions). {retail_model.MODES[r['mode']]}; comparable sales "
                f"{r['comp_from']}. Forecast years {base['periods'][0]} to {base['periods'][-1]}."
            )
        else:
            base_text = (
                f"Base year {base['label']} (ended {base['fy_end']}) from approved Stage 3 facts: "
                f"revenue {base['revenue']:,.0f}, cash {base['cash']:,.0f}, debt {base['debt']:,.0f}, "
                f"equity {base['equity']:,.0f} ($ millions). "
                f"Forecast years {base['periods'][0]} to {base['periods'][-1]}."
            )
        proposals = [
            Proposal(
                agent_id=self.agent_id,
                target_path="schedules.base",
                proposed_value=base,
                rationale=base_text,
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
        if capital and capital != (current.get("schedules") or {}).get("bank_capital"):
            proposals.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="schedules.bank_capital",
                    proposed_value=capital,
                    rationale=f"CET1 {capital['cet1_ratio']:.1%} on risk-weighted assets of "
                    f"${capital['rwa']:,.0f}M, from {capital['source']}. The bank template moves RWA with "
                    "total assets and limits buybacks to what keeps CET1 at the target.",
                    evidence=[],
                    claim_type=ClaimType.REPORTED_FACT,
                    confidence=0.8,
                )
            )
        needs_price = "buyback_price" in required_drivers(base) and not any(
            d == "buyback_price" for _, d in have
        )
        have_capital = capital or (current.get("schedules") or {}).get("bank_capital")
        defaults = default_cases(base, rates, self.share_price(ctx) if needs_price else None, have_capital)
        blk, derived = self._case_shocks(ctx, base, rates, defaults, proposals, capital)
        if blk is not None:
            proposals.append(self._shock_proposal(blk, evidence))
            defaults = derived
        for case in CASES:
            rows = [a for a in defaults if a["case"] == case and (case, a["driver"]) not in have]
            if not rows:
                continue
            lever = saas_model.lever(base) if saas_model.is_saas(base) else ""
            if retail_model.is_retail(base):
                lever = retail_model.comp_drivers(base)[0]
            growth = next((a for a in rows if a["driver"] in ("revenue_growth", "loan_growth", lever)), None)
            path = ", ".join(f"{v:.1%}" for v in growth["values"].values()) if growth else ""
            what = (
                "Loan growth"
                if growth and growth["driver"] == "loan_growth"
                else (
                    model3.spec(lever, base).label
                    if growth and growth["driver"] == lever
                    else "Revenue growth"
                )
            )
            proposals.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="assumptions[]",
                    proposed_value=rows,
                    rationale=f"{case.capitalize()} case, {len(rows)} drivers. {what} {path}. "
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


def _shock_text(blk: dict[str, Any], case: str) -> str:
    return "; ".join(
        f"{s['label']} ("
        + ", ".join(
            f"{e['label'].lower()} by {e['size'] * 100:.2g} points, from {shocks.BASIS_NAME[e['basis']]}"
            for e in s["effects"]
        )
        + ")"
        for s in shocks.active(blk, case)
    )


def _pack_id(ctx: AgentContext) -> str:
    business = ctx.input.effective().get(StageId.BUSINESS.key) or {}
    return str(business.get("industry_pack_id") or "")


def retail_block(
    ctx: AgentContext, table: HistoryTable, history: dict[str, Any], base: dict[str, Any], pack: str
) -> tuple[dict[str, Any] | None, str]:
    """(``schedules.base.retail``, "") when the run's forecast is the retail template, else (None, why not);
    why is "" when the analyst asked for the general model."""
    data = history.get("store_data") or {}
    choice = _template_choice(ctx)
    if choice is False:
        return None, ""
    if choice:
        data = {**data, "use_template": True}
    if not model3.is_detailed(base):
        return None, "the base year has no balance-sheet detail"
    if not data.get("rows"):
        problems = data.get("problems") or []
        return None, (
            "its filings could not be read: " + "; ".join(str(p) for p in problems)
            if problems
            else "no store figures (comparable sales, store counts) were read or accepted in Stage 3"
        )
    return retail_model.retail_base(table, data, base, pack)


def _template_choice(ctx: AgentContext) -> bool | None:
    """The analyst's own choice under Add inputs: True for the retail template, False for the general model,
    None when nothing was typed. The newest entry wins."""
    for u in reversed(ctx.input.user_inputs):
        m = re.search(r"\buse the (retail|general) (?:forecast )?(?:template|model)\b", str(u.content), re.I)
        if m:
            return m.group(1).lower() == "retail"
    return None


def _capital_input(ctx: AgentContext) -> dict[str, Any] | None:
    """CET1 ratio and RWA from the newest Add-inputs entry that gives both (the analyst's own figures)."""
    for u in reversed(ctx.input.user_inputs):
        got = bank_model.parse_capital(str(u.content))
        if got:
            return got
    return None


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
    guidance = current.get("guidance_track") or []
    block = quarters.current_year_block(facts, base, table.fy_ends, guidance)
    if not block:
        return []
    have = (current.get("schedules") or {}).get("current_year") or {}
    if not quarters.same_year(have, base):
        have = {}  # held for a year that is history now: neither its figures nor its on/off switch carry
    if not block.get("quarters"):
        notes.append(str(block.get("reason") or ""))
        if not block.get("guided") or (have.get("guided") and have.get("prior") == block["prior"]):
            return []
        # no quarter reported yet, but the company guided the year (accepted guidance): the year is the
        # guidance, not last year's growth rate carried on
        if have and "apply" in have:
            block["apply"] = bool(have["apply"])
        est = quarters.estimate(block, guidance, "base") or {}
        return [
            Proposal(
                agent_id=ForecastAgent.agent_id,
                target_path="schedules.current_year",
                proposed_value=block,
                rationale=(
                    f"{block['fy']} has no reported quarter yet, and the company has guided it. The model "
                    f"sets {block['period']} revenue from the accepted guidance: "
                    f"{str(est.get('method') or block.get('reason') or '').rstrip('.')}. Upside and downside "
                    "take the top and bottom of the range unless they are built from named risks. Switch it "
                    "off on the driver page to leave the year to the annual drivers."
                ),
                evidence=evidence[:1],
                claim_type=ClaimType.GUIDANCE,
                confidence=0.8,
            )
        ]
    if block.get("parts") and (block.get("bank") or {}).get("missing"):
        notes.append(
            f"{block['fy']} so far: not read by quarter, so these drivers keep the annual default: "
            + "; ".join(block["bank"]["missing"])
            + "."
        )
    profit, had = block.get("profit") or {}, have.get("profit") or {}
    if profit.get("missing"):
        notes.append(
            f"{block['fy']} so far: not read by quarter, so these lines keep the annual default: "
            + "; ".join(profit["missing"])
            + "."
        )
    same_profit = all(had.get(k) == profit.get(k) for k in ("lines", "missing"))
    if same_profit and all(have.get(k) == block.get(k) for k in ("quarters", "prior", "parts", "bank")):
        return []
    if had.get("lines") and profit.get("lines"):
        profit["apply"] = bool(had.get("apply"))  # the analyst's switch
    # a block the app itself left off (it could not use the quarters then) is not the analyst's switch
    app_off = not have.get("apply") and have.get("reason") and not have.get("guided")
    if have and "apply" in have and not app_off:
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
                + (
                    " Margins, interest, tax and shares also start from the reported quarters; the quarters "
                    "still to come follow the latest four, with the company's seasonal pattern."
                    if profit.get("apply")
                    else ""
                )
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
