"""Stage 5 agent: discount-rate and price inputs with sources (blueprint 3.2, "valuation checks").

Deterministic, no AI. Proposes into ``inputs`` (the Stage 5 page's inputs, see erw.engine.valuation):

* ``inputs.risk_free``: the 10-year US Treasury yield on or before the brief's as-of date, from the US
  Treasury's daily par yield curve (public CSV, no key; FRED series DGS10 as a fallback), as a reported
  fact with the source link. If neither can be fetched, nothing is proposed and the run history says to
  enter it.
* ``inputs.erp`` and ``inputs.beta``: labelled analyst assumptions (the engine defaults, now with a stated
  basis) so they stop showing as unsourced defaults. Only proposed while the input is still a default.
* ``inputs.share_price``: only when you typed a price under Add inputs (e.g. "share price 159.20 on
  2026-11-17 from Nasdaq"); never looked up.
* Failed checks on the current draft are listed in the run history, not proposed.
"""

from __future__ import annotations

import csv
import io
import re
import urllib.request
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from erw.agents.base import AgentContext, register
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.engine import method_options as mo
from erw.engine import methods as mt
from erw.engine import valuation as val
from erw.engine.valuation import DEFAULT_INPUTS, DEFAULT_SOURCE_PREFIX

UA = {"User-Agent": "WorkFlow-Optimizer personal research tool"}
TREASURY_CSV = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
    "{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv"
)
TREASURY_PAGE = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView"
    "?type=daily_treasury_yield_curve&field_tdr_date_value={year}"
)
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10&cosd={start}&coed={end}"
FRED_PAGE = "https://fred.stlouisfed.org/series/DGS10"
PRICE_RE = re.compile(r"(?:share\s+)?price\D{0,12}?\$?\s*(\d{1,6}(?:\.\d{1,4})?)", re.I)
DATE_RE = re.compile(r"(20\d\d-\d\d-\d\d)")

# fetcher(as_of) -> (yield as a decimal, observation date, source name, source link) or None; injectable
RateQuote = tuple[float, str, str, str]
RateFetcher = Callable[[date], "RateQuote | None"]
SicFetcher = Callable[[dict[str, Any]], "tuple[str, str] | None"]
# brief -> (CIK, SEC company facts) or None
FactsFetcher = Callable[[dict[str, Any]], "tuple[str, dict[str, Any]] | None"]
PeerFetcher = Callable[[str], "dict[str, Any] | None"]  # ticker -> SEC fundamentals
# (SIC, Stage 2 peers [{ticker}]) -> fairness-opinion research (erw.ingest.fairness_opinions.research)
MethodResearcher = Callable[[str, "list[dict[str, Any]]"], "dict[str, Any]"]
# run id -> the uploaded broker reports' calls (erw.services.research_docs.broker_views)
ViewsLoader = Callable[["str | None"], "list[dict[str, Any]]"]


def _get(url: str, timeout: float) -> str | None:
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (fixed https URLs)
            return str(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None


def parse_treasury_csv(text: str, as_of: date) -> tuple[float, str] | None:
    """10-year yield from the Treasury daily par yield curve CSV: latest date on or before ``as_of``."""
    rows = list(csv.reader(io.StringIO(text)))
    if not rows or "10 Yr" not in rows[0]:
        return None
    col = rows[0].index("10 Yr")
    best: tuple[date, float] | None = None
    for r in rows[1:]:
        try:
            m, d, y = (int(x) for x in r[0].split("/"))
            day, value = date(y, m, d), float(r[col])
        except (ValueError, IndexError):
            continue
        if day <= as_of and (best is None or day > best[0]):
            best = (day, value)
    return (round(best[1] / 100, 5), best[0].isoformat()) if best else None


def treasury_10y(as_of: date, timeout: float = 8.0) -> RateQuote | None:
    for year in (as_of.year, as_of.year - 1):  # early January: last year's file has the latest date
        text = _get(TREASURY_CSV.format(year=year), timeout)
        got = parse_treasury_csv(text, as_of) if text else None
        if got:
            name = "US Treasury daily par yield curve, 10-year"
            return got[0], got[1], name, TREASURY_PAGE.format(year=year)
    return None


def fred_10y(as_of: date, timeout: float = 6.0) -> RateQuote | None:
    """Latest DGS10 observation on or before ``as_of`` (FRED public CSV). None on any failure."""
    text = _get(
        FRED_CSV.format(start=(as_of - timedelta(days=14)).isoformat(), end=as_of.isoformat()), timeout
    )
    got = parse_fred_csv(text) if text else None
    return (got[0], got[1], "FRED DGS10 (10-year Treasury constant maturity)", FRED_PAGE) if got else None


def ten_year(as_of: date) -> RateQuote | None:
    """Treasury first (primary source), FRED as a fallback."""
    return treasury_10y(as_of) or fred_10y(as_of)


def parse_fred_csv(text: str) -> tuple[float, str] | None:
    rows = [r for r in csv.reader(io.StringIO(text)) if len(r) >= 2]
    for day, value in reversed(rows[1:]):
        try:
            return round(float(value) / 100, 5), day
        except ValueError:
            continue  # "." = no observation that day
    return None


def _default(key: str, fallback: float) -> float:
    v = DEFAULT_INPUTS.get(key)
    value = v.get("value") if isinstance(v, dict) else None
    return float(value) if isinstance(value, (int, float)) else fallback


PLACEHOLDER_MARKS = ("replace with your", "a placeholder for")  # the agent's own stand-in sources


def _is_default(inputs: dict[str, Any], key: str) -> bool:
    """Still a default: no source, the engine's "Default: ..." source, or this agent's own placeholder
    (so real data replaces it on the next run)."""
    v = inputs.get(key)
    if not isinstance(v, dict):
        return True
    src = str(v.get("source", ""))
    return not src or src.startswith(DEFAULT_SOURCE_PREFIX) or any(m in src for m in PLACEHOLDER_MARKS)


def _as_of(ctx: AgentContext) -> date:
    brief = ctx.input.inherited.get(StageId.BRIEF.key) or {}
    try:
        return date.fromisoformat(str(brief.get("as_of_date") or "")[:10])
    except ValueError:
        return date.today()


def user_price(ctx: AgentContext) -> tuple[float, str, str] | None:
    """(price, date, the text it came from) from the newest Add-inputs entry that mentions a price."""
    for u in reversed(ctx.input.user_inputs):
        text = str(u.content)
        m = PRICE_RE.search(text)
        if m:
            d = DATE_RE.search(text)
            return float(m.group(1)), (d.group(1) if d else u.created_at.date().isoformat()), text[:200]
    return None


class ValuationAgent:
    agent_id = "valuation-inputs"
    stage = StageId.VALUATION

    def __init__(
        self,
        fetch_rate: RateFetcher | None = None,
        fetch_sic: SicFetcher | None = None,
        fetch_facts: FactsFetcher | None = None,
        market: Any = None,
        fetch_peer: PeerFetcher | None = None,
        research_methods: MethodResearcher | None = None,
        broker_views: ViewsLoader | None = None,
    ) -> None:
        self.fetch_rate = fetch_rate or ten_year
        self.research_methods = research_methods or sec_method_research
        self.broker_views = broker_views or uploaded_broker_views
        self.fetch_sic = fetch_sic or sec_sic
        self.fetch_facts = fetch_facts or sec_facts
        self.market = market  # None: erw.ingest.market_data (Damodaran, price history)
        self.fetch_peer = fetch_peer or sec_peer

    def method_proposals(
        self, ctx: AgentContext, inputs: dict[str, Any], pending: list[Proposal] | None = None
    ) -> list[Proposal]:
        from erw.ingest import market_data as md

        return method_proposals(
            ctx,
            inputs,
            self.fetch_sic,
            self.broker_views(ctx.run_id),
            (self.market or md).price_history,
            pending,
        )

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        inputs = (ctx.current_payload or {}).get("inputs") or {}
        out: list[Proposal] = []
        as_of = _as_of(ctx)

        if _is_default(inputs, "risk_free"):
            got = self.fetch_rate(as_of)
            if got is None:
                ctx.notes.append(
                    f"Risk-free rate: could not fetch the 10-year Treasury yield; enter it for {as_of}."
                )
            else:
                rate, day, name, link = got
                src = f"{name} on {day}: {link}"
                out.append(
                    Proposal(
                        agent_id=self.agent_id,
                        target_path="inputs.risk_free",
                        proposed_value={"value": rate, "source": src, "claim_type": "reported_fact"},
                        rationale=f"10-year Treasury yield {rate:.2%} on {day}, the last observation on or "
                        f"before the brief's as-of date {as_of}.",
                        confidence=0.9,
                        claim_type=ClaimType.REPORTED_FACT,
                        evidence=[Evidence(source_type="url", ref=name, page=link, locator=day)],
                    )
                )

        # with this pass's risk-free rate: the cost of debt is that rate plus a spread
        wacc = wacc_proposals(ctx, _with_pending(inputs, out), self.market, self.fetch_sic)
        covered = {p.target_path for p in wacc}
        out += wacc
        assumptions = {
            "erp": (
                _default("erp", 0.05),
                "Assumption: 5.0% US equity risk premium, inside the 4-6% range of published implied ERP "
                "estimates (e.g. Damodaran's monthly implied ERP); replace with your source.",
            ),
            "beta": (
                _default("beta", 1.2),
                "Assumption: 1.2 levered beta, a placeholder for a regression or bottom-up peer beta; "
                "replace with your estimate.",
            ),
        }
        for key, (value, basis) in assumptions.items():
            same = isinstance(inputs.get(key), dict) and inputs[key].get("source") == basis
            if _is_default(inputs, key) and f"inputs.{key}" not in covered and not same:
                out.append(
                    Proposal(
                        agent_id=self.agent_id,
                        target_path=f"inputs.{key}",
                        proposed_value={"value": value, "source": basis, "claim_type": "analyst_assumption"},
                        rationale=basis,
                        confidence=0.4,
                        claim_type=ClaimType.ANALYST_ASSUMPTION,
                    )
                )

        price = user_price(ctx)
        current_price = (
            (inputs.get("share_price") or {}).get("value")
            if isinstance(inputs.get("share_price"), dict)
            else None
        )
        if price and price[0] != current_price:
            value, day, text = price
            out.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="inputs.share_price",
                    proposed_value={"value": value, "date": day, "source": f"Your input: {text}"},
                    rationale=f"Share price ${value:,.2f} ({day}) from the price you added under Add inputs.",
                    confidence=0.95,
                    claim_type=ClaimType.REPORTED_FACT,
                    evidence=[Evidence(source_type="user_note", ref="Add inputs", quote=text)],
                )
            )
        elif not current_price and "inputs.share_price" not in covered:
            ctx.notes.append(
                "Share price: add it under Add inputs (e.g. “share price 159.20 on 2026-11-17”)."
            )

        # read before the method: its starting multiple is measured with this pass's price, bridge and peers
        bridge = bridge_proposals(ctx, _with_pending(inputs, out), self.fetch_facts)
        peers = peer_proposals(ctx, inputs, self.fetch_peer)
        out += self.method_proposals(ctx, inputs, [*out, *bridge, *peers])
        out += method_research_proposals(ctx, inputs, self.research_methods, self.fetch_sic)
        out += [*bridge, *peers]

        for c in (ctx.current_payload or {}).get("checks") or []:
            if isinstance(c, dict) and c.get("status") == "fail":
                ctx.notes.append(f"Check failed: {c.get('name', '')}. {c.get('detail', '')}".strip())
        return out


def _ticker(ctx: AgentContext) -> str:
    brief = ctx.input.inherited.get(StageId.BRIEF.key) or {}
    return str((brief.get("company") or {}).get("ticker") or "").strip().upper()


def _p(
    path: str, value: dict[str, Any], why: str, claim: ClaimType, conf: float, ev: list[Evidence]
) -> Proposal:
    return Proposal(
        agent_id=ValuationAgent.agent_id,
        target_path=path,
        proposed_value=value,
        rationale=why,
        confidence=conf,
        claim_type=claim,
        evidence=ev,
    )


MIN_R2 = 0.25  # below this the regression beta is noise: use the bottom-up industry beta
MAX_FILED_YIELD = 0.15  # interest expense / debt above this is not a borrowing cost (debt repaid in the year)


def wacc_proposals(
    ctx: AgentContext, inputs: dict[str, Any], market: Any = None, fetch_sic: SicFetcher | None = None
) -> list[Proposal]:
    """Discount-rate inputs from free sources, each labelled: Damodaran implied ERP and industry betas,
    a weekly regression beta (price history), cost of debt from the filings and a synthetic
    rating spread, a target capital structure, the statutory tax rate and the last close. Only for
    inputs still on defaults, and only when the brief names a ticker."""
    from erw.ingest import market_data as md

    m = market or md
    ticker = _ticker(ctx)
    if not ticker:
        return []
    out: list[Proposal] = []
    business = ctx.input.inherited.get(StageId.BUSINESS.key) or {}
    forecast = ctx.input.inherited.get(StageId.FORECAST.key) or {}
    facts = mt.facts_from(business, forecast)
    if not facts.sic and fetch_sic is not None:
        got = fetch_sic(ctx.input.inherited.get(StageId.BRIEF.key) or {})
        if got:
            facts.sic, facts.sic_description = got
    profile = mt.profile_of(facts)
    dcf_fits = mt.applies(mt.choose(facts).as_dict(), "dcf")
    base = (forecast.get("schedules") or {}).get("base") or {}

    if _is_default(inputs, "erp"):
        erp = m.damodaran_erp()
        if erp:
            src = f"{erp['source']}, {erp['measure']}, {erp['month'][:7]}: {erp['url']}"
            out.append(
                _p(
                    "inputs.erp",
                    {"value": round(erp["erp"], 4), "source": src, "claim_type": "consensus"},
                    f"Damodaran's implied US equity risk premium for {erp['month'][:7]}: {erp['erp']:.2%} "
                    "(trailing cash yield with a sustainable payout).",
                    ClaimType.CONSENSUS,
                    0.8,
                    [Evidence(source_type="url", ref=erp["source"], page=erp["url"], locator=erp["month"])],
                )
            )

    betas = m.damodaran_betas()
    ind_name = md.industry_for(facts.sic) if facts.sic else None
    bd: dict[str, Any] = betas or {}
    ind: dict[str, Any] = (bd.get("industries") or {}).get(ind_name or "") or {}
    price_val = val._num(inputs.get("share_price"))
    shares = val._num((inputs.get("bridge") or {}).get("diluted_shares")) or val._num(
        base.get("diluted_shares")
    )
    debt = val._num(base.get("debt")) or 0.0
    tax = 0.21
    mcap = price_val * shares if price_val and shares else None
    de_company = debt / mcap if mcap else None
    if _is_default(inputs, "beta"):
        reg = m.beta_from_prices(ticker)
        bottom_up = None
        if ind and ind.get("unlevered_cash_adj") is not None:
            de = de_company if de_company is not None else (ind.get("de") or 0.0)
            bottom_up = md.relever(ind["unlevered_cash_adj"], de, tax)
        if reg and reg["r2"] >= MIN_R2:
            v = round(reg["adjusted"], 2)
            src = (
                f"Regression vs S&P 500, weekly {reg['start']} to {reg['end']} ({reg['n']} weeks), raw "
                f"{reg['beta']:.2f}, Blume-adjusted, R² {reg['r2']:.2f}; prices from {reg['source']}"
            )
            why = src + (
                f". Bottom-up check: {ind_name} unlevered {ind['unlevered_cash_adj']:.2f} relevered "
                f"= {bottom_up:.2f} ({bd['source']}, {bd['as_of']})."
                if bottom_up
                else "."
            )
            out.append(
                _p(
                    "inputs.beta",
                    {"value": v, "source": src, "claim_type": "analyst_assumption"},
                    why,
                    ClaimType.ANALYST_ASSUMPTION,
                    0.6,
                    [Evidence(source_type="url", ref=reg["source"])],
                )
            )
        elif bottom_up is not None and betas:
            v = round(bottom_up, 2)
            de_txt = (
                f"company D/E {de_company:.1%} at market"
                if de_company is not None
                else f"industry D/E {ind['de']:.1%}"
            )
            src = (
                f"Bottom-up: {ind_name} unlevered beta {ind['unlevered_cash_adj']:.2f} (cash-adjusted, "
                f"{int(ind['n'] or 0)} firms, {bd['source']}, {bd['as_of']}) relevered at {de_txt}, "
                f"21% tax: {bd['url']}"
            )
            why = src + (
                f". The regression beta ({reg['adjusted']:.2f}, R² {reg['r2']:.2f}) is too noisy to use."
                if reg
                else "."
            )
            out.append(
                _p(
                    "inputs.beta",
                    {"value": v, "source": src, "claim_type": "analyst_assumption"},
                    why,
                    ClaimType.ANALYST_ASSUMPTION,
                    0.6,
                    [Evidence(source_type="url", ref=bd["source"], page=bd["url"])],
                )
            )

    if _is_default(inputs, "terminal_beta"):
        out.append(
            _p(
                "inputs.terminal_beta",
                {
                    "value": 1.0,
                    "source": "Assumption: beta converges to the market's 1.0 as growth matures (Blume 1975)",
                    "claim_type": "analyst_assumption",
                },
                "Mature companies trend toward the market beta of 1.0.",
                ClaimType.ANALYST_ASSUMPTION,
                0.5,
                [],
            )
        )
    if _is_default(inputs, "tax_rate"):
        out.append(
            _p(
                "inputs.tax_rate",
                {
                    "value": 0.21,
                    "source": "US federal statutory corporate rate, 21% "
                    "(26 U.S.C. §11(b)); marginal rate for the debt shield",
                    "claim_type": "reported_fact",
                },
                "The interest tax shield is worth the marginal (statutory) rate.",
                ClaimType.REPORTED_FACT,
                0.8,
                [],
            )
        )

    bridge = inputs.get("bridge") or {}
    b_debt = val._num(bridge.get("debt"))
    all_debt = (b_debt if b_debt is not None else debt) + (val._num(bridge.get("leases")) or 0.0)
    cash = (val._num(bridge.get("cash")) or val._num(base.get("cash")) or 0.0) + (
        val._num(bridge.get("investments")) or val._num(base.get("securities")) or 0.0
    )
    net_cash = cash > all_debt
    kd_from_cover = "synthetic rating from interest coverage" in str(
        (inputs.get("cost_of_debt") or {}).get("source")
        if isinstance(inputs.get("cost_of_debt"), dict)
        else ""
    )
    if (_is_default(inputs, "cost_of_debt") or kd_from_cover) and profile not in (
        "bank",
        "insurer",
        "broker",
    ):
        rf = val._num(inputs.get("risk_free")) or 0.045
        interest, ebit = val._num(base.get("interest_expense")), val._num(base.get("operating_income"))
        kd_debt = debt
        if not interest:
            # a company with a finance arm often prints no interest line of its own: the annual report's
            # split gives the product business's interest and debt (the arm's interest is an operating cost)
            interest, kd_debt, said = _product_interest(base, debt)
            if said:
                ctx.notes.append(said)
        filed = (abs(interest) / kd_debt) if interest and kd_debt else None
        cover = ebit / abs(interest) if interest and ebit is not None else None
        # interest cover says something about credit only for a company that borrows on its earnings: not
        # for one with net cash (cover measures a token debt) or with no operating profit to cover with
        cover_usable = cover is not None and cover > 0 and not net_cash and all_debt > 0
        spreads = m.damodaran_spreads() if cover_usable else None
        rating = md.synthetic_rating(cover, spreads) if spreads and cover_usable else None
        if not dcf_fits:
            ctx.notes.append(
                "Cost of debt: not proposed. This business is not valued on enterprise cash flow (borrowing "
                "is its raw material), so no WACC enters its value."
            )
        elif all_debt <= 0 and (b_debt is not None or base.get("debt") is not None):
            ctx.notes.append(
                "Cost of debt: the company has no debt, so the WACC is the cost of equity (all-equity) and "
                "no cost of debt is proposed."
            )
        elif not cover_usable and filed and 0 < filed <= MAX_FILED_YIELD:
            why_not = (
                "the company holds net cash"
                if net_cash
                else f"interest cover is {cover:.1f}x, with no operating profit to cover the interest"
                if cover is not None
                else "interest cover cannot be measured"
            )
            src = (
                f"Yield on the company's own debt: interest expense / debt in the base year "
                f"{base.get('label', '')} (SEC filings). No rating is read off interest cover because "
                f"{why_not}"
            )
            if kd_from_cover or _is_default(inputs, "cost_of_debt"):
                out.append(
                    _p(
                        "inputs.cost_of_debt",
                        {"value": round(filed, 4), "source": src, "claim_type": "reported_fact"},
                        src + ". A convertible's coupon understates what straight debt would cost: replace "
                        "it with the yield on the company's bonds or its credit rating's spread if you have "
                        "one.",
                        ClaimType.REPORTED_FACT,
                        0.6,
                        [],
                    )
                )
        elif not cover_usable:
            ctx.notes.append(
                "Cost of debt: not proposed. A rating read off interest cover does not apply ("
                + (
                    "the company holds net cash"
                    if net_cash
                    else "the approved history has no interest expense, so cover cannot be measured"
                    if not interest
                    else "no operating profit covers the interest"
                )
                + "), and the filings give no usable interest expense / debt"
                + (f" ({filed:.1%})" if filed else "")
                + ". Enter the yield on the company's debt or its rating's spread."
            )
        elif rating and spreads and not kd_from_cover:
            kd = rf + (rating["spread"] or 0.0)
            src = (
                f"Risk-free {rf:.2%} + {rating['rating']} default spread {rating['spread']:.2%} (synthetic "
                f"rating from interest coverage {rating['coverage']:.1f}x, {spreads['source']}, "
                f"{spreads['as_of']}): {spreads['url']}"
            )
            why = src + (
                f". Filings: interest expense / debt = {filed:.2%} (average cost of existing debt)."
                if filed
                else "."
            )
            out.append(
                _p(
                    "inputs.cost_of_debt",
                    {"value": round(kd, 4), "source": src, "claim_type": "analyst_assumption"},
                    why,
                    ClaimType.ANALYST_ASSUMPTION,
                    0.6,
                    [Evidence(source_type="url", ref=spreads["source"], page=spreads["url"])],
                )
            )
        elif filed and not kd_from_cover:
            src = f"Interest expense / debt in the base year {base.get('label', '')} (SEC filings)"
            out.append(
                _p(
                    "inputs.cost_of_debt",
                    {"value": round(filed, 4), "source": src, "claim_type": "reported_fact"},
                    src + ".",
                    ClaimType.REPORTED_FACT,
                    0.6,
                    [],
                )
            )

    if _is_default(inputs, "target_debt_weight") and ind and ind.get("de") is not None and betas:
        if not dcf_fits:
            pass  # no WACC enters this business's value: nothing to say about its capital structure
        elif all_debt <= 0 or net_cash:
            # the industry's average leverage is not this company's: its own (market) weights stand
            ctx.notes.append(
                "Target capital structure: not proposed from the industry average, because the company "
                + (
                    "has no debt (all-equity WACC)."
                    if all_debt <= 0
                    else "holds net cash; the debt weight is "
                )
                + ("" if all_debt <= 0 else "its own debt at market weights.")
            )
        elif profile not in ("bank", "insurer", "broker"):
            w = ind["de"] / (1 + ind["de"])
            src = (
                f"{ind_name} average D/E {ind['de']:.1%} -> D/(D+E) {w:.1%} ({bd['source']}, "
                f"{bd['as_of']}): target capital structure"
            )
            out.append(
                _p(
                    "inputs.target_debt_weight",
                    {"value": round(w, 4), "source": src, "claim_type": "analyst_assumption"},
                    src + ". Clear it to use market weights.",
                    ClaimType.ANALYST_ASSUMPTION,
                    0.4,
                    [],
                )
            )

    if not price_val and not user_price(ctx):
        h = m.price_history(ticker, "5d", "1d")
        if h and h.get("last"):
            src = f"{h['source']}, close {h['last_date']}"
            out.append(
                _p(
                    "inputs.share_price",
                    {"value": round(h["last"], 2), "date": h["last_date"], "source": src},
                    f"Last close ${h['last']:,.2f} on {h['last_date']} from {h['source']}; "
                    "check it against your terminal or exchange.",
                    ClaimType.REPORTED_FACT,
                    0.7,
                    [Evidence(source_type="url", ref=h["source"], locator=h["last_date"])],
                )
            )
    return out


def sec_sic(brief: dict[str, Any]) -> tuple[str, str] | None:
    """(SIC code, description) from SEC EDGAR submissions for the brief's company (cached by the client)."""
    from erw.ingest.sec import default_client

    co = brief.get("company") or {}
    try:
        client = default_client()
        cik = co.get("cik") or (client.resolve(str(co.get("ticker") or "")) or None)
        cik = getattr(cik, "cik", cik)
        if not cik:
            return None
        sub = client.submissions(str(cik))
    except Exception:  # offline or not found: the method choice falls back to the industry pack
        return None
    sic = str(sub.get("sic") or "")
    return (sic, str(sub.get("sicDescription") or "")) if sic else None


def sec_facts(brief: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """(CIK, SEC XBRL company facts) for the brief's company; None offline or when not found."""
    from erw.ingest.sec import default_client

    co = brief.get("company") or {}
    try:
        client = default_client()
        cik = co.get("cik")
        if not cik:
            m = client.resolve(str(co.get("ticker") or ""))
            cik = m.cik if m else ""
        return (str(cik), client.companyfacts(str(cik))) if cik else None
    except Exception:  # offline: the bridge keeps the Stage 4 totals
        return None


def bridge_proposals(
    ctx: AgentContext, inputs: dict[str, Any], fetch_facts: FactsFetcher | None
) -> list[Proposal]:
    """Bridge items and treasury-stock diluted shares from the latest filing, each with its source."""
    from erw.ingest import sec_bridge as sb

    if fetch_facts is None:
        return []
    brief = ctx.input.inherited.get(StageId.BRIEF.key) or {}
    got = fetch_facts(brief)
    if not got:
        ctx.notes.append("Equity bridge: SEC company facts not available; the Stage 4 totals stay.")
        return []
    cik, cf = got
    items = sb.bridge_items(cf, cik)
    sp = inputs.get("share_price")
    price = val._num(sp)
    dil = sb.dilution(cf, price, cik)
    current = dict(inputs.get("bridge") or {})
    old = {(i.get("key"), i.get("period"), i.get("value")) for i in current.get("items") or []}
    new = {(i.get("key"), i.get("period"), i.get("value")) for i in items}
    forecast = ctx.input.inherited.get(StageId.FORECAST.key) or {}
    base_end = str(((forecast.get("schedules") or {}).get("base") or {}).get("fy_end") or "")
    # a balance sheet filed since the Stage 4 base year (a 10-Q): cash and debt as of that date
    bal = sb.latest_balances(cf, cik, base_end) if base_end else {}
    bal_new = any(abs((val._num(current.get(k)) or 0.0) - v["value"]) > 0.5 for k, v in bal.items()) or (
        bool(bal) and current.get("balance_date") != next(iter(bal.values()))["period"]
    )
    if new == old and not dil.get("diluted") and not bal_new:
        return []
    sbc = val._num(((forecast.get("schedules") or {}).get("base") or {}).get("sbc"))
    if dil.get("diluted"):
        dil["sbc_dilution"] = sb.sbc_dilution(sbc, price, dil["diluted"])
    periods = sorted({str(i.get("period")) for i in items if i.get("period")})
    proposed = {k: v for k, v in current.items() if k != "items"}
    sources = ((forecast.get("schedules") or {}).get("base") or {}).get("sources") or {}
    debt_src, ebit_src = str(sources.get("debt", "")), str(sources.get("operating_income", ""))
    in_debt = "lease" in debt_src.lower()  # the model's debt tag already includes finance leases
    from erw.engine.history import EBIT_SOURCE

    already: dict[str, str] = {}
    if in_debt:
        already["finance_leases"] = (
            "Already in the model's debt (" + debt_src.split(";")[0] + "): not subtracted again."
        )
    if ebit_src == EBIT_SOURCE:  # built up from pre-tax income, which holds the affiliates' income
        already["equity_investments"] = (
            "Not added: the company prints no operating income, so the model's is pre-tax income plus "
            "interest, and that includes the income of these investments."
        )
    proposed["items"] = [
        {**i, "include": False, "note": already[str(i.get("key"))]}
        if i.get("key") in already
        else {**i, "include": i.get("include", True)}
        for i in items
    ]
    if dil.get("diluted"):
        proposed["diluted_shares"] = round(dil["diluted"], 3)
        proposed["dilution"] = dil
    proposed["source"] = (
        "SEC XBRL company facts"
        + (f", balance sheet at {periods[-1]}" if periods else "")
        + "; cash and debt from the Stage 4 base year"
    )
    lines = [f"{i['label']} {i['value']:,.0f}M ({i['period']}, {i['form']})" for i in items]
    if bal:
        when = next(iter(bal.values()))
        for k, v in bal.items():
            proposed[k] = round(v["value"], 3)
        if "securities" in bal:
            proposed["investments"] = round(bal["securities"]["value"], 3)
        proposed["balance_date"] = when["period"]
        proposed["balances"] = bal
        proposed["source"] = (
            f"SEC XBRL company facts, {when.get('form', '10-Q')} balance sheet at {when['period']} "
            f"(newer than the Stage 4 base year {base_end})"
        )
        lines.insert(
            0,
            ", ".join(f"{k} {v['value']:,.0f}M" for k, v in bal.items())
            + f" at {when['period']} ({when.get('form', '')}), replacing the {base_end} year-end balances",
        )
    lines += _captive_bridge(forecast, inputs, proposed)
    if dil.get("diluted"):
        lines.append(f"diluted shares {dil['diluted']:,.1f}M by the treasury-stock method")
    return [
        Proposal(
            agent_id=ValuationAgent.agent_id,
            target_path="inputs.bridge",
            proposed_value=proposed,
            rationale="Equity bridge from the latest filing: "
            + "; ".join(lines or ["no extra items reported"])
            + ". Operating leases are listed but not subtracted (US GAAP EBITDA is after lease cost).",
            confidence=0.85,
            claim_type=ClaimType.REPORTED_FACT,
            evidence=[
                Evidence(
                    source_type="10-K" if i.get("form") == "10-K" else "url",
                    ref=i["source"],
                    page=i.get("url", ""),
                    locator=str(i.get("period", "")),
                )
                for i in [*items, *dil.get("items", [])][:8]
            ],
        )
    ]


def _product_interest(base: dict[str, Any], debt: float) -> tuple[float | None, float, str]:
    """(interest, debt, note) of the business without its finance arm, from Stage 4's split
    (erw.engine.captive), for the cost of debt of a company whose history has no interest line. Without a
    split on file, or without both figures in it: (None, the debt given, "") and nothing is read."""
    from erw.engine import captive

    if not captive.available(base):
        return None, debt, ""
    c = captive.block(base)
    product = c.get("product") or {}
    interest, own = val._num(product.get("interest")), val._num(product.get("debt"))
    if not interest or not own or own <= 0:
        return None, debt, ""
    label = c.get("label") or "the finance arm"
    return (
        interest,
        own,
        f"Cost of debt is read on the company without {label}: interest ${abs(interest):,.0f}m on debt "
        f"${own:,.0f}m at {c.get('end') or 'the base year end'} (the annual report's split; {label}'s own "
        "interest is an operating cost and its debt funds its receivables).",
    )


def _captive_bridge(forecast: dict[str, Any], inputs: dict[str, Any], proposed: dict[str, Any]) -> list[str]:
    """A captive finance arm in the bridge (erw.engine.captive): debt becomes the rest of the company's
    debt and the arm's debt is listed beside it, not subtracted. Returns the sentences for the rationale.
    A finance arm the filing does not split leaves the bridge as it is and says so."""
    from erw.engine import captive

    base = (forecast.get("schedules") or {}).get("base") or {}
    c = captive.block(base)
    if not c:
        return []
    chosen = str((inputs.get("industry") or {}).get("captive_treatment") or "")
    how = captive.treatment(base, chosen, captive.tax_of(forecast))
    if how == captive.CONSOLIDATED:
        why = str(c.get("why") or "the analyst chose the consolidated treatment")
        proposed["captive"] = {"treatment": how, "why": why}
        return [f"finance arm not separated ({why}): all debt is subtracted"]
    share = captive.debt_share(base)
    # the latest filing's debt where the bridge holds one, else the Stage 4 base year's (a 10-Q that
    # tags cash but no debt total leaves the bridge without a debt figure: that is not "no debt")
    whole = val._num(proposed.get("debt"))
    if whole is None:
        whole = val._num(base.get("debt"))
    if whole is None:
        return [f"{c.get('label') or 'the finance arm'}: no debt figure to split, so the bridge is unchanged"]
    arm = round(whole * share, 3)
    proposed["debt"] = round(whole - arm, 3)
    label = c.get("label") or "the finance arm"
    value = captive.finance_value(c, captive.tax_of(forecast)) if how == captive.SEPARATE else {}
    proposed["captive"] = {
        "treatment": how,
        "label": label,
        "finance_debt": arm,
        "debt_share": round(share, 4),
        "value": value.get("value"),
        "text": value.get("text", ""),
    }
    proposed["items"] = [i for i in proposed.get("items") or [] if i.get("key") != "captive_finance_debt"] + [
        {
            "key": "captive_finance_debt",
            "label": f"Debt of {label} (funds its receivables)",
            "value": arm,
            "sign": "-",
            "include": False,
            "note": "Left out of net debt: it is repaid by the arm's receivables, and its interest is an "
            "operating cost. Already taken out of the debt line above.",
            "source": str(c.get("source") or "Stage 3 finance-arm rows"),
            "period": str(c.get("end") or ""),
            "form": "10-K",
            "url": "",
        }
    ]
    out = [
        f"debt without {label}: {proposed['debt']:,.0f}M ({label}'s {arm:,.0f}M, {share:.0%} of debt, "
        "funds its receivables and is left out)"
    ]
    if value:
        out.append(f"for EV multiples, {value['text']}, adding {value['value']:,.0f}M")
    return out


def sec_peer(ticker: str) -> dict[str, Any] | None:
    """One peer's row for the comps table, from its per-company file (erw.services.peer_data): Stage 2
    loads it in the background when the peer is added, so this is usually a file read. The row has the
    latest annual results and, where a share price is available and comparable, trailing multiples
    (``peer_fundamentals.with_trailing_multiples``)."""
    from erw.services import peer_data

    try:
        return peer_data.comps_row_for(ticker)
    except Exception:  # offline or not an SEC filer
        return None


def _basis_moved(row: dict[str, Any], fetch_peer: PeerFetcher) -> bool:
    """Whether the filings now show a change of share basis that the stored peer row does not have. A peer
    that cannot be read again keeps its row."""
    if row.get("basis_checked"):
        return False
    fresh = fetch_peer(str(row.get("ticker") or "").upper()) or {}
    return any(fresh.get(k) and fresh[k] != row.get(k) for k in ("basis_note", "basis_unclear"))


def peer_proposals(
    ctx: AgentContext, inputs: dict[str, Any], fetch_peer: PeerFetcher | None
) -> list[Proposal]:
    """SEC fundamentals (growth, margins, ROE, net debt) for the approved Stage 2 peers, for the comps table.
    Forward multiples come from the terminal export."""
    business = ctx.input.inherited.get(StageId.BUSINESS.key) or {}
    from erw.domain.stages.stage2_business import has_financials

    peers = [p for p in business.get("peers") or [] if isinstance(p, dict)]
    tickers = [str(p.get("ticker") or "").upper() for p in peers if has_financials(p)]
    unlisted = [str(p.get("name") or "") for p in peers if not has_financials(p) and p.get("name")]
    if unlisted:
        ctx.notes.append(
            "Named competitors with no public financial data, left out of the comps: "
            + ", ".join(unlisted)
            + "."
        )
    reason = str(business.get("peer_set_reason") or "").strip()
    if len(tickers) < 3:
        ctx.notes.append(
            f"{len(tickers)} public peer(s) from Stage 2: too few for a peer median, so multiples are "
            "shown but not used automatically." + (f" Stage 2's reason: {reason}" if reason else "")
        )
    if not tickers or fetch_peer is None:
        return []
    from erw.services import peer_quality as pq

    base = ((ctx.input.inherited.get(StageId.FORECAST.key) or {}).get("schedules") or {}).get("base") or {}
    own = {"revenue": val._num(base.get("revenue"))}
    stage2 = {str(p.get("ticker") or "").upper(): p for p in peers}

    def marked(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The rows with the peer-quality verdict: context only as Stage 2 marked it, or for a size outside
        the band of the company's own revenue (unless the analyst put the peer back in Stage 2)."""
        out = []
        for r in rows:
            p = stage2.get(str(r.get("ticker") or "").upper()) or {}
            r = {k: v for k, v in r.items() if k not in ("context_only", "context_reason")}
            why = str(p.get("context_reason") or "") if pq.flagged(p) else ""
            if not why and not p.get("quality_override"):
                why = pq.size_reason(val._num(r.get("revenue")), own["revenue"]) or ""
            if why:
                r["context_only"], r["context_reason"] = True, why
            out.append(r)
        return out

    def say(rows: list[dict[str, Any]]) -> None:
        aside = [f"{r['ticker']} ({r['context_reason']})" for r in rows if r.get("context_only")]
        if aside:
            ctx.notes.append(
                "Context only (shown in the comps table, left out of every median, regression and "
                "mature-peer margin): " + "; ".join(aside) + ". Put one back with Use in comps in Stage 2."
            )
        if own["revenue"] is None:
            ctx.notes.append(
                "Peer size was not checked: the Stage 4 forecast gives no base-year revenue to compare with."
            )

    current = inputs.get("peer_set") or []
    have = {str(p.get("ticker")).upper(): p.get("fy_end") for p in current}
    # rows saved before trailing multiples existed have no "priced" mark: fetch them once more
    same = set(have) == set(tickers) and all(have.values()) and all("priced" in p for p in current)
    # rows saved before peers' splits were read: fetched again when a filing shows one since (their share
    # count, EPS and price multiples are then on two bases)
    if same and not any(_basis_moved(p, fetch_peer) for p in current):
        again = marked(current)
        if again == current:
            return []
        say(again)
        return [
            Proposal(
                agent_id=ValuationAgent.agent_id,
                target_path="inputs.peer_set",
                proposed_value=again,
                rationale="The peer rows with the peer-quality check applied: a peer that is not a "
                "US-listed operating company of a comparable size is kept as context only.",
                confidence=0.85,
                claim_type=ClaimType.ANALYST_JUDGMENT,
            )
        ]
    rows, missing = [], []
    for t in tickers:
        f = fetch_peer(t)
        if f:
            rows.append(f)
        else:
            missing.append(t)
    if missing:
        ctx.notes.append(f"Peers without SEC annual data (foreign filers or private): {', '.join(missing)}.")
    if not rows:
        return []
    rows = marked(rows)
    say(rows)
    for key, lead in (("basis_note", "Peers restated for a stock split"), ("price_note", "Peer multiples")):
        said = [f"{r['ticker']} ({str(r[key]).rstrip('.')})" for r in rows if r.get(key)]
        if said:
            ctx.notes.append(f"{lead}: " + "; ".join(said) + ".")
    return [
        Proposal(
            agent_id=ValuationAgent.agent_id,
            target_path="inputs.peer_set",
            proposed_value=rows,
            rationale=f"Latest annual results for the Stage 2 peers ({', '.join(r['ticker'] for r in rows)}) "
            "from their own annual reports on SEC EDGAR: revenue growth, margins, ROE, cash flow, net debt; "
            "trailing multiples at the latest share price where one is available. Forward multiples come "
            "from the terminal export on this page.",
            confidence=0.85,
            claim_type=ClaimType.REPORTED_FACT,
            evidence=[
                Evidence(source_type="10-K", ref=r["source"], locator=str(r.get("accn", ""))) for r in rows
            ],
        )
    ]


def _basis_key(choice: dict[str, Any], views: list[dict[str, Any]] | None) -> str:
    """What a method proposal rests on: a new proposal is made when this changes (a new industry profile or
    stage, other broker methods), never when the analyst chose the method."""
    stage = (choice.get("stage") or {}).get("id", "")
    brokers = sorted({f"{e['broker']}:{e['method']}" for e in mo.broker_entries(views)})
    primary = (choice.get("primary") or {}).get("method", "")
    # a terminal-value rule from the industry library joins the key only when there is one, so method
    # choices stored before the rule existed are proposed again for those industries and no others
    tv = str((choice.get("terminal_value") or {}).get("normalise") or "")
    return f"{choice.get('profile', '')}|{primary}|{stage}|{','.join(brokers)}" + (f"|tv:{tv}" if tv else "")


def _broker_evidence(views: list[dict[str, Any]] | None) -> list[Evidence]:
    return [
        Evidence(
            doc_id=v.get("doc_id") or None,
            source_type="upload",
            ref=str(v.get("doc_title") or v.get("broker") or ""),
            page=str(v["page"]) if v.get("page") else None,
            locator=f"p.{v['page']}" if v.get("page") else "",
            quote=str(v.get("quote") or "")[:240],
        )
        for v in mo.latest_per_broker(views)
        if v.get("valuation_method") or v.get("quote")
    ]


def _with_pending(inputs: dict[str, Any], pending: list[Proposal]) -> dict[str, Any]:
    """``inputs`` as they will read once this pass's proposals are accepted (whole inputs only)."""
    out = dict(inputs)
    for p in pending:
        head, _, key = p.target_path.partition(".")
        if head == "inputs" and key and "." not in key:
            out[key] = p.proposed_value
    return out


def method_proposals(
    ctx: AgentContext,
    inputs: dict[str, Any],
    fetch_sic: SicFetcher | None = None,
    views: list[dict[str, Any]] | None = None,
    price_history: Callable[..., dict[str, Any] | None] | None = None,
    pending: list[Proposal] | None = None,
) -> list[Proposal]:
    """The valuation method that fits the business (primary, cross-checks, exclusions, industry inputs),
    weighed against the methods the uploaded broker reports use, and a starting target multiple when none is
    set yet, when the proposed primary method changes, or when the one set has no recorded source and no
    written justification. The multiple comes from the first source that has one (``starting_multiple``),
    and its source is stored with it (``target.multiple_source``). ``pending``: what the same pass proposes
    for the price, the bridge and the peers. Those are not in ``inputs`` yet, and without them every source
    but the DCF looks unreadable."""
    business = ctx.input.inherited.get(StageId.BUSINESS.key) or {}
    forecast = ctx.input.inherited.get(StageId.FORECAST.key) or {}
    facts = mt.facts_from(business, forecast)
    if not facts.sic and fetch_sic is not None:
        got = fetch_sic(ctx.input.inherited.get(StageId.BRIEF.key) or {})
        if got:
            facts.sic, facts.sic_description = got
            facts_note = f"SIC from SEC EDGAR: {got[0]} {got[1]}"
            ctx.notes.append(facts_note)
    choice = mt.choose(facts)
    proposed = choice.as_dict()
    rec = mo.recommend_primary(views, proposed)
    if rec and rec[0] != choice.primary["method"]:
        proposed = mo.with_primary(
            proposed, rec[0], f"{rec[1]} {(mo.info(rec[0]).get('why') or [''])[0]}", False
        )
        proposed["label"] = f"{choice.label}, as your brokers value it"
    proposed["basis_key"] = _basis_key(proposed, views)
    brokers_line = mo.broker_summary(views)
    out: list[Proposal] = []
    current = inputs.get("method") or {}
    cur_primary = (current.get("primary") or {}).get("method")
    new_method = False
    if not current or (
        not current.get("analyst_override") and current.get("basis_key") != proposed["basis_key"]
    ):
        why = "; ".join(choice.signals) or "no industry signal: generic fallback"
        excl = "; ".join(f"{e['label']}: {e['reason']}" for e in proposed.get("excluded") or [])
        rule = (
            f" The industry rule alone would lead with {choice.primary['label']}."
            if proposed["primary"]["method"] != choice.primary["method"]
            else ""
        )
        out.append(
            Proposal(
                agent_id=ValuationAgent.agent_id,
                target_path="inputs.method",
                proposed_value=proposed,
                rationale=f"{proposed['label']}: {proposed['primary']['label']} as the primary method. "
                f"{proposed['primary']['reason']}{rule} Cross-checks: "
                + ", ".join(c["label"] for c in proposed.get("cross_checks") or [])
                + (f". Excluded: {excl}" if excl else "")
                + (f". Your broker reports: {brokers_line}" if brokers_line else "")
                + f". Based on: {why}. Every method the sources name, with the reasons, is under 'Valuation "
                "methods to choose from' on this page.",
                confidence=0.7,
                claim_type=ClaimType.ANALYST_JUDGMENT,
                evidence=[Evidence(source_type="industry_pack", ref=s) for s in choice.signals[:3]]
                + _broker_evidence(views),
            )
        )
        new_method = bool(current) and proposed["primary"]["method"] != cur_primary
    if new_method and (inputs.get("target") or {}).get("method") in (None, "", cur_primary):
        # the target followed the old primary method: its multiple belongs to that method
        inputs = {
            **inputs,
            "target": {
                k: v
                for k, v in (inputs.get("target") or {}).items()
                if k not in ("multiple", "bull_multiple", "bear_multiple", "method", "weights")
            },
        }
        cur_primary = proposed["primary"]["method"]
        current = {}
    choice_d = proposed
    target = inputs.get("target") or {}
    method = target.get("method") or cur_primary or choice_d["primary"]["method"]
    use_choice = current if current.get("stage") or current.get("analyst_override") else choice_d
    stage = (use_choice or {}).get("stage") or {}
    staged: dict[str, Any] = {}
    if stage and not target.get("weights") and method == stage.get("primary"):
        staged["weights"] = dict(stage.get("weights") or {})
        if stage.get("fcf_basis"):
            staged["fcf_basis"] = stage["fcf_basis"]
        if stage.get("earnings_basis") and not target.get("earnings_basis"):
            staged["earnings_basis"] = stage["earnings_basis"]
    unsourced = (
        target.get("multiple") is not None
        and not str(target.get("justification") or "").strip()
        and not val.multiple_source(target, val._num(target.get("multiple"))).get("independent")
    )
    if (
        (target.get("multiple") is None or unsourced)
        and method in mt.MULTIPLE_METHODS
        and forecast.get("statements")
    ):
        seen = _with_pending(inputs, pending or [])
        try:
            tmp = val.compute(
                forecast,
                {
                    **seen,
                    "method": use_choice,
                    "target": {**target, **staged, "multiple": None, "weights": {}},
                },
            )
        except Exception:  # a forecast the engine cannot read: nothing to suggest
            tmp = {}
        x, src, passed = starting_multiple(
            ctx, seen, method, tmp, use_choice, bool(stage), views, price_history
        )
        old = val._num(target.get("multiple"))
        if x is not None and unsourced and src["kind"] == "dcf_implied" and old is not None:
            x = None  # nothing better than what is there: the Stage 5 check already says it has no source
        if x is not None:
            x = round(float(x), 1)
            src = {**src, "value": x}
            tried = (" Looked at first, and not used: " + "; ".join(passed) + ".") if passed else ""
            lead = (
                f"Target multiple {x:.1f}x {mt.METHODS[method][0]} in place of {old:.1f}x, which has no "
                "recorded source and no written justification"
                if old is not None
                else f"Starting target multiple {x:.1f}x {mt.METHODS[method][0]}"
            )
            tail = (
                " This is the DCF's own value restated as a multiple, not an independent method: the "
                "report labels it DCF-implied until a multiple from peers, brokers or the stock's own "
                "history replaces it."
                if src["kind"] == "dcf_implied"
                else " Check it against the stock's own history and peers on this page, and write why."
            )
            out.append(
                Proposal(
                    agent_id=ValuationAgent.agent_id,
                    target_path="inputs.target",
                    proposed_value={
                        **target,
                        **staged,
                        "method": method,
                        "multiple": x,
                        "multiple_source": src,
                        "horizon_months": int(val._num(target.get("horizon_months")) or 12),
                    },
                    rationale=f"{lead}: {src['text']}.{tail}{tried}"
                    + _broker_multiples_text(views, method)
                    + (f" {_weights_text(stage)}" if staged.get("weights") else ""),
                    confidence=0.4,
                    claim_type=ClaimType.ANALYST_ASSUMPTION,
                )
            )
            staged = {}
        elif passed and target.get("multiple") is None:
            ctx.notes.append(
                f"No starting {mt.METHODS[method][0]} multiple proposed. Looked at: "
                + "; ".join(passed)
                + "."
            )
    mult = next(
        (
            p.proposed_value
            for p in out
            if p.target_path == "inputs.target" and "multiple" in p.proposed_value
        ),
        None,
    )
    ranges, moved = _case_ranges(ctx, inputs, mult or {**target, **staged}, method, views, price_history)
    if mult is not None and ranges:
        mult["multiple_source"] = {**(mult.get("multiple_source") or {}), "cases": ranges}
        prop = next(p for p in out if p.proposed_value is mult)
        prop.rationale += f" {moved}"
    elif ranges and any("downside" in r for r in ranges.values()):
        recorded = target.get("multiple_source")
        source = recorded if isinstance(recorded, dict) else {}
        out.append(
            Proposal(
                agent_id=ValuationAgent.agent_id,
                target_path="inputs.target",
                proposed_value={
                    **target,
                    **staged,
                    "method": method,
                    "multiple_source": {**source, "cases": ranges},
                },
                rationale=moved + (f" {_weights_text(stage)}" if staged.get("weights") else ""),
                confidence=0.5,
                claim_type=ClaimType.ANALYST_ASSUMPTION,
            )
        )
        staged = {}
    if staged:
        out.append(
            Proposal(
                agent_id=ValuationAgent.agent_id,
                target_path="inputs.target",
                proposed_value={**target, **staged, "method": method},
                rationale=_weights_text(stage),
                confidence=0.6,
                claim_type=ClaimType.ANALYST_JUDGMENT,
            )
        )
    return out


def _case_ranges(
    ctx: AgentContext,
    inputs: dict[str, Any],
    target: dict[str, Any],
    method: str,
    views: list[dict[str, Any]] | None,
    price_history: Callable[..., dict[str, Any] | None] | None,
) -> tuple[dict[str, Any], str]:
    """(method -> how far its multiple moves in the downside and upside, one sentence on it) for the target
    method and every weighted multiple. Book-value methods are left out: their case multiples follow the
    return each case earns. ({}, "") without a multiple, or when the ranges are recorded already."""
    from erw.engine import comps as cp

    if val._num(target.get("multiple")) is None:
        return {}, ""
    rec = target.get("multiple_source") if isinstance(target.get("multiple_source"), dict) else {}
    have = (rec or {}).get("cases") or {}
    names = [method, *[m for m, w in (target.get("weights") or {}).items() if m != method and val._num(w)]]
    todo = [
        m
        for m in names
        if m in mt.MULTIPLE_METHODS and m not in ("p_b", "p_tbv") and "downside" not in (have.get(m) or {})
    ]
    if not todo:
        return {}, ""
    base = ((ctx.input.inherited.get(StageId.FORECAST.key) or {}).get("schedules") or {}).get("base") or {}
    shares = val._num((inputs.get("bridge") or {}).get("diluted_shares")) or val._num(
        base.get("diluted_shares")
    )
    ticker, hist, err = _ticker(ctx), None, "no price history source"
    if price_history is not None and ticker:
        try:
            hist = price_history(ticker, adjusted=False)
            err = "the price history could not be read"
        except Exception as exc:  # noqa: BLE001 - named; the peers' range is looked at next
            err = f"the price history could not be read ({type(exc).__name__})"
    years = _history_years(ctx)
    brokers = target.get("broker_multiples") or cp.broker_multiples(views)
    out = {k: v for k, v in have.items()}
    bits = []
    for m in todo:
        own: dict[str, Any] = {"unavailable": err}
        if hist and hist.get("points"):
            own = cp.own_history_multiple(m, hist["points"], years, str(hist.get("source") or ""), shares)
        bm = brokers.get(m) or {}
        xs = [float(b["multiple"]) for b in bm.get("brokers") or [] if val._num(b.get("multiple"))]
        rng: dict[str, Any] = {"unavailable": "fewer than two in the uploaded notes"}
        if len(xs) >= 2:
            who = ", ".join(str(b.get("broker")) for b in bm["brokers"])
            rng = {"median": bm.get("median"), "low": min(xs), "high": max(xs), "source": who}
        got = cp.case_factors(own, cp.trailing_peer_multiple(m, inputs.get("peer_set")), rng)
        out[m] = got
        name = mt.METHODS[m][0]
        if "downside" in got:
            d, u = got["downside"], got["upside"]
            bits.append(
                f"{name} times {d['factor']:.2f} in the downside ({d['text']}) and times {u['factor']:.2f} "
                "in the upside"
            )
        else:
            bits.append(
                f"{name} the same in every case, because no range could be read ({got['unavailable']})"
            )
    return out, "Multiples move with the cases: " + "; ".join(bits) + "."


def _history_years(ctx: AgentContext) -> list[dict[str, Any]]:
    """The reported fiscal years from the approved Stage 3 facts, for the company's own historical multiple:
    ``end`` plus revenue, ebit, ebitda, fcf (cash from operations - capex, less the capitalised software the
    SaaS template deducts), eps, shares and the year-end equity, debt, cash and securities."""
    from erw.engine.history import history_table
    from erw.engine.saas_model import cap_software_by_year

    hist = ctx.input.inherited.get(StageId.HISTORY.key) or {}
    t = history_table([f for f in hist.get("facts") or [] if isinstance(f, dict)])
    cap = cap_software_by_year(ctx.input.inherited.get(StageId.FORECAST.key) or {})
    rows: list[dict[str, Any]] = []
    for e in t.fy_ends:
        ebit, da = t.flow("operating_income", e), t.flow("da", e)
        cfo, capex = t.flow("cfo", e), t.flow("capex", e)
        rows.append(
            {
                "end": e,
                "revenue": t.flow("revenue", e),
                "ebit": ebit,
                "ebitda": ebit + da if ebit is not None and da is not None else None,
                "fcf": cfo - abs(capex) - cap.get(int(str(e)[:4]), 0.0)
                if cfo is not None and capex is not None
                else None,
                "eps": t.flow("eps_diluted", e),
                "net_income": t.flow("net_income", e),
                "shares": t.flow("diluted_shares", e),
                "equity": t.stock("equity", e),
                "debt": t.stock("debt", e),
                "cash": t.stock("cash", e),
                "securities": t.stock("securities", e),
            }
        )
    # a captive finance arm: the history on the basis the forecast is valued on (erw.engine.captive)
    from erw.engine import captive

    forecast = ctx.input.inherited.get(StageId.FORECAST.key) or {}
    chosen = str(
        (((ctx.current_payload or {}).get("inputs") or {}).get("industry") or {}).get("captive_treatment")
        or ""
    )
    rows, note = captive.history_view(forecast, chosen, rows)
    if note and note not in ctx.notes:
        ctx.notes.append(note)
    return rows


FORWARD_FACTOR_RANGE = (0.2, 1.5)  # outside this a forward / trailing ratio is a data problem, not growth


def forward_factor(
    method: str,
    years: list[dict[str, Any]],
    inputs: dict[str, Any],
    forward_now: Any,
    shares_now: float | None,
) -> tuple[float | None, str]:
    """(forward multiple today / trailing multiple today for the company itself, how it was measured), to
    restate a trailing multiple on the forward figure the target is built on. Both sides use today's price,
    today's share count and the Stage 5 bridge, so a stock split does not enter. (None, why) when either
    side is missing or the ratio is implausible: a trailing multiple is then not applied to a forward
    figure at all."""
    from erw.engine import target as tg

    price = val._num(inputs.get("share_price"))
    fwd = val._num(forward_now)
    last = next((y for y in reversed(years) if y.get("end")), None)
    if not price or not shares_now or not fwd or fwd <= 0 or last is None:
        return None, "the company's own forward and trailing multiples today could not both be measured"
    key, on_ev = {**cp_metric(), "pe": ("net_income", False), "p_b": ("equity", False)}.get(
        method, ("", False)
    )
    fig = val._num(last.get(key)) if key else None
    if not fig or fig <= 0:
        return None, f"the company's latest reported {key.replace('_', ' ') or 'figure'} is not positive"
    value = price * shares_now + (tg.bridge_net_debt(inputs) if on_ev else 0.0)
    trailing = value / fig
    factor = fwd / trailing if trailing > 0 else None
    if factor is None or not (FORWARD_FACTOR_RANGE[0] <= factor <= FORWARD_FACTOR_RANGE[1]):
        return (
            None,
            "the company's forward and trailing figures are too far apart to restate one on the other",
        )
    return factor, (
        f"restated on the forward figure the target uses, with the company's own ratio today "
        f"({trailing:.1f}x trailing, {fwd:.1f}x forward: x{factor:.2f})"
    )


def cp_metric() -> dict[str, tuple[str, bool]]:
    from erw.engine import comps as cp

    return dict(cp.OWN_HISTORY_METRIC)


TRAILING_NAME = {
    "pe": "P/E",
    "p_b": "P/B",
    "ev_sales": "EV/revenue",
    "ev_ebitda": "EV/EBITDA",
    "ev_ebit": "EV/EBIT",
    "ev_fcf": "EV/FCF",
}


def starting_multiple(
    ctx: AgentContext,
    inputs: dict[str, Any],
    method: str,
    tmp: dict[str, Any],
    choice: dict[str, Any],
    staged: bool,
    views: list[dict[str, Any]] | None,
    price_history: Callable[..., dict[str, Any] | None] | None,
) -> tuple[float | None, dict[str, Any], list[str]]:
    """(multiple, ``{kind, text}``, the sources passed over and why) for the target method. The first source
    that has a multiple wins, in this order: for book-value methods the justified multiple from the return
    on book; the peers' forward multiples (the growth regression, then the median, both from a terminal
    export); the brokers' target multiples in the uploaded notes; the company's own historical range (price
    history against its reported figures, trailing); the peers' trailing multiples (SEC figures at the
    latest price); and last the multiple the DCF implies, labelled as such. A source that cannot be read
    proposes nothing and is named in the list."""
    from erw.engine import comps as cp

    pt = tmp.get("price_target") or {}
    target = inputs.get("target") or {}
    name = mt.METHODS[method][0]
    passed: list[str] = []
    if method in ("p_b", "p_tbv"):
        j = pt.get("justified_pb")
        if isinstance(j, int | float) and j > 0:
            ret = pt.get("return_label") or "ROE"
            what = "P/TBV" if method == "p_tbv" else "P/B"
            return (
                float(j),
                {
                    "kind": "justified",
                    "text": f"the justified {what} ({ret} - g) / (cost of equity - g) at forward {ret} "
                    f"{pt.get('roe_fwd') or 0:.1%}, with the cost of equity and terminal growth on this page",
                },
                passed,
            )
        passed.append("justified multiple: no positive forward return on book to compute it from")
    reg = ((tmp.get("saas") or {}).get("regression")) or {}
    if method == "ev_sales" and reg.get("usable"):
        return (
            float(reg["implied"]),
            {
                "kind": "regression",
                "text": f"the peers' EV/NTM revenue line read at the company's figure ({reg['reason']})",
            },
            passed,
        )
    med = (((tmp.get("saas") or {}).get("peer_medians")) or {}).get(method) or {}
    if not (staged and method in ("ev_sales", "ev_fcf")):
        med = {}
    pm = (target.get("peer_medians") or {}).get(method) or {}
    if not med and pm.get("basis", "forward") != "trailing":
        med = pm
    if val._num(med.get("median")) and int(val._num(med.get("n")) or 0) >= val.MIN_PEERS_FOR_MEDIAN:
        why = f"the median forward multiple of {int(med['n'])} peers" + (
            f" ({med['source']})" if med.get("source") else " (terminal export)"
        )
        if method == "ev_sales" and reg.get("reason"):
            why += f"; the growth regression is not used: {reg['reason']}"
        return float(med["median"]), {"kind": "peer_forward", "text": why}, passed
    passed.append(
        f"forward peer multiples: {int(val._num(med.get('n')) or 0)} peer(s) with a forward {name} from a "
        f"terminal export, {val.MIN_PEERS_FOR_MEDIAN} needed"
    )
    bm = (target.get("broker_multiples") or cp.broker_multiples(views)).get(method) or {}
    if val._num(bm.get("median")):
        names = ", ".join(f"{b.get('broker')} {b.get('multiple'):g}x" for b in (bm.get("brokers") or [])[:4])
        return (
            float(bm["median"]),
            {
                "kind": "broker",
                "text": f"the median of the target multiples {int(bm.get('n') or 0)} broker(s) put on the "
                f"same measure in your uploaded notes ({names})",
            },
            passed,
        )
    passed.append(f"brokers: no target {name} multiple readable in the uploaded notes")
    # the two sources left are trailing multiples; the target is built on a forward figure, so each is
    # restated with the company's own forward / trailing ratio today, or not used
    f_base = ((ctx.input.inherited.get(StageId.FORECAST.key) or {}).get("schedules") or {}).get("base") or {}
    now_shares = val._num((inputs.get("bridge") or {}).get("diluted_shares")) or val._num(
        f_base.get("diluted_shares")
    )
    years = _history_years(ctx)
    factor, factor_how = forward_factor(method, years, inputs, pt.get("current_multiple"), now_shares)
    if method not in cp.OWN_HISTORY_METRIC:
        passed.append(f"own history: no reported figure to measure {name} on")
    elif price_history is None:
        passed.append("own history: no price history source")
    else:
        ticker = _ticker(ctx)
        try:
            h = price_history(ticker, adjusted=False) if ticker else None
        except Exception as exc:  # noqa: BLE001 - an unreadable price source proposes nothing
            h, err = None, f" ({type(exc).__name__})"
        else:
            err = ""
        if not h or not h.get("points"):
            passed.append(
                f"own history: the price history could not be read{err}"
                if ticker
                else "own history: the brief names no ticker"
            )
        else:
            own = cp.own_history_multiple(method, h["points"], years, str(h.get("source") or ""), now_shares)
            if own.get("median") and factor:
                return (
                    float(own["median"]) * factor,
                    {
                        "kind": "own_history",
                        "text": f"the median trailing {TRAILING_NAME.get(method, name)} the company's own "
                        "shares have traded at "
                        f"({own['median']:.1f}x; middle half {own['low']:.1f}x to {own['high']:.1f}x; "
                        f"{own['last']:.1f}x now), {factor_how}: {own['source']}",
                    },
                    passed,
                )
            passed.append(
                f"own history: a trailing median of {own['median']:.1f}x, not applied to a forward figure "
                f"because {factor_how}"
                if own.get("median")
                else f"own history: {str(own.get('unavailable') or '').rstrip('.')}"
            )
    tr = cp.trailing_peer_multiple(method, inputs.get("peer_set"))
    if not tr.get("median") and pm.get("basis") == "trailing":
        if val._num(pm.get("median")) and int(val._num(pm.get("n")) or 0) >= val.MIN_PEERS_FOR_MEDIAN:
            tr = {
                "median": pm["median"],
                "source": f"median trailing multiple of {int(pm['n'])} peers ({pm.get('source') or 'comps'})",
            }
    if tr.get("median") and factor:
        return (
            float(tr["median"]) * factor,
            {
                "kind": "peer_trailing",
                "text": f"the {tr['source']}: {float(tr['median']):.1f}x trailing, {factor_how}, which "
                "assumes the peers' results grow as the company's do",
            },
            passed,
        )
    passed.append(
        f"trailing peer multiples: a median of {float(tr['median']):.1f}x, not applied to a forward figure "
        f"because {factor_how}"
        if tr.get("median")
        else f"trailing peer multiples: {str(tr.get('unavailable') or 'none').rstrip('.')}"
    )
    imp = pt.get("dcf_implied_multiple")
    if mt.applies(choice, "dcf") and isinstance(imp, int | float) and imp > 0:
        return (
            float(imp),
            {"kind": "dcf_implied", "text": "the multiple the base-case DCF implies at the target date"},
            passed,
        )
    passed.append("DCF-implied multiple: the DCF has no value to imply one")
    return None, {}, passed


def _broker_multiples_text(views: list[dict[str, Any]] | None, method: str) -> str:
    """' Your brokers on this method: UBS 7x CY28E FCF; J.P. Morgan (multiple not readable).'"""
    rows = [e for e in mo.broker_entries(views) if e["method"] == method]
    if not rows:
        return ""
    bits = []
    for e in rows:
        if e.get("multiple"):
            b = f"{e['broker']} {e['multiple']:g}x" + (f" {e['basis']}" if e.get("basis") else "")
            if e.get("multiple_check"):
                b += " (check the page: scanned text)"
        else:
            b = f"{e['broker']} (multiple not readable)"
        bits.append(b)
    return (
        " Your brokers on this method: "
        + "; ".join(bits)
        + " (their basis year may differ from the 12 months used here)."
    )


def method_research_proposals(
    ctx: AgentContext,
    inputs: dict[str, Any],
    research: MethodResearcher | None,
    fetch_sic: SicFetcher | None = None,
) -> list[Proposal]:
    """The valuation methods financial advisers used for the Stage 2 peers and same-industry companies, from
    fairness opinions in SEC merger filings. Re-run when the SIC or the peers change or after 30 days. When
    EDGAR cannot be read nothing is proposed and the note names the source and the error."""
    if research is None:
        return []
    business = ctx.input.inherited.get(StageId.BUSINESS.key) or {}
    forecast = ctx.input.inherited.get(StageId.FORECAST.key) or {}
    sic = mt.facts_from(business, forecast).sic
    if not sic and fetch_sic is not None:
        got = fetch_sic(ctx.input.inherited.get(StageId.BRIEF.key) or {})
        sic = got[0] if got else ""
    peers = [
        {"ticker": str(p.get("ticker") or "").upper()}
        for p in business.get("peers") or []
        if isinstance(p, dict) and p.get("ticker") and p.get("listed", True)
    ]
    key = f"{sic}|{','.join(sorted(p['ticker'] for p in peers))}"
    have = inputs.get("method_research") or {}
    fresh = have.get("as_of", "") >= (date.today() - timedelta(days=30)).isoformat()
    if have.get("key") == key and fresh:
        return []
    if not sic and not peers:
        ctx.notes.append("Valuation methods in SEC merger filings: no SIC code or Stage 2 peer to search on.")
        return []
    try:
        res = research(sic, peers)
    except Exception as exc:  # noqa: BLE001 - any failure: report it, propose nothing
        res = {"error": f"{type(exc).__name__}: {exc}"}
    if res.get("error"):
        ctx.notes.append(
            "Valuation methods in SEC merger filings: could not be read "
            f"({res.get('source') or 'SEC EDGAR'}: "
            f"{res['error']}). Nothing was proposed from them."
        )
        return []
    filings = res.get("filings") or []
    if not filings:
        why = "; ".join(f"{s['company']}: {s['why']}" for s in (res.get("skipped") or [])[:3])
        ctx.notes.append(
            "Valuation methods in SEC merger filings: no fairness opinion with adviser analyses found for "
            f"SIC {sic or '-'} or the Stage 2 peers in the last 5 years" + (f" ({why})" if why else "") + "."
        )
        return []
    from erw.ingest import fairness_opinions as fo

    value = {**res, "key": key}
    lines = []
    for f in filings[:6]:
        kinds = []
        for a in f.get("analyses") or []:
            if a.get("multiples"):
                kinds += [
                    f"{m['label']}"
                    + (f" {m['period']}" if m.get("period") else "")
                    + (f" {m['range'][0]:g}-{m['range'][1]:g}x" if m.get("range") else "")
                    for m in a["multiples"]
                ]
            elif a.get("method"):
                kinds.append(mo.label(a["method"]))
        adv = sorted({a["advisor"] for a in f.get("analyses") or [] if a.get("advisor")})
        lines.append(
            f"{f['company']} ({f['form']} {f['date']}{', a Stage 2 peer' if f.get('peer') else ''}"
            f"{'; ' + ', '.join(adv) if adv else ''}): {', '.join(dict.fromkeys(kinds))}"
        )
    return [
        Proposal(
            agent_id=ValuationAgent.agent_id,
            target_path="inputs.method_research",
            proposed_value=value,
            rationale=f"{fo.summary_text(res)}. "
            + " | ".join(lines)
            + f". {res.get('note', '')} Accept to list "
            "these methods, with their filings, under 'Valuation methods to choose from'.",
            confidence=0.7,
            claim_type=ClaimType.REPORTED_FACT,
            evidence=[
                Evidence(
                    source_type="url",
                    ref=f"{f['company']} {f['form']} {f['date']}",
                    page=f["url"],
                    locator=", ".join(a.get("heading", "") for a in f.get("analyses") or [])[:200],
                    quote=str(((f.get("analyses") or [{}])[0]).get("quote", ""))[:240],
                )
                for f in filings
            ],
        )
    ]


def sec_method_research(sic: str, peers: list[dict[str, Any]]) -> dict[str, Any]:
    """Fairness-opinion research on SEC EDGAR, the peers' tickers resolved to CIKs (cached by the client)."""
    from erw.ingest import fairness_opinions as fo
    from erw.ingest.sec import default_client

    client = default_client()
    rows = []
    for p in peers:
        try:
            got = client.resolve(p["ticker"])
        except Exception:  # noqa: BLE001 - a peer that cannot be resolved is searched by SIC only
            got = None
        cik = getattr(got, "cik", None)
        if cik:
            rows.append({"ticker": p["ticker"], "cik": str(cik)})
    return fo.research(client, sic=sic, peers=rows)


def uploaded_broker_views(run_id: str | None) -> list[dict[str, Any]]:
    """The uploaded broker reports' calls for the run; [] when there are none or they cannot be read."""
    if not run_id:
        return []
    try:
        from erw.services import research_docs

        return research_docs.broker_views(run_id)
    except Exception:  # noqa: BLE001 - uploaded reports are optional
        return []


def _weights_text(stage: dict[str, Any]) -> str:
    """One line: the stage, the price-target weights and the bases, as the analyst sees them."""
    bases = []
    if stage.get("fcf_basis") == "pre_sbc":
        bases.append("EV/FCF on FCF before SBC, the basis peers' FCF is quoted on (the DCF deducts SBC)")
    if stage.get("earnings_basis") == "non_gaap":
        bases.append("P/E on non-GAAP EPS, labelled non-GAAP")
    return f"Price-target weights for {stage.get('reason', '')}" + (
        f" Bases: {'; '.join(bases)}." if bases else ""
    )


register(ValuationAgent())
