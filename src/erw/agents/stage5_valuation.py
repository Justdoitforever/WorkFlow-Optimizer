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


def _is_default(inputs: dict[str, Any], key: str) -> bool:
    v = inputs.get(key)
    if not isinstance(v, dict):
        return True
    return not v.get("source") or str(v.get("source", "")).startswith(DEFAULT_SOURCE_PREFIX)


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
    ) -> None:
        self.fetch_rate = fetch_rate or ten_year
        self.fetch_sic = fetch_sic or sec_sic
        self.fetch_facts = fetch_facts or sec_facts

    def method_proposals(self, ctx: AgentContext, inputs: dict[str, Any]) -> list[Proposal]:
        return method_proposals(ctx, inputs, self.fetch_sic)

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
            if _is_default(inputs, key):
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
        elif not current_price:
            ctx.notes.append(
                "Share price: add it under Add inputs (e.g. “share price 159.20 on 2026-11-17”)."
            )

        out += self.method_proposals(ctx, inputs)
        out += bridge_proposals(ctx, inputs, self.fetch_facts)

        for c in (ctx.current_payload or {}).get("checks") or []:
            if isinstance(c, dict) and c.get("status") == "fail":
                ctx.notes.append(f"Check failed: {c.get('name', '')}. {c.get('detail', '')}".strip())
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
    if new == old and not dil.get("diluted"):
        return []
    forecast = ctx.input.inherited.get(StageId.FORECAST.key) or {}
    sbc = val._num(((forecast.get("schedules") or {}).get("base") or {}).get("sbc"))
    if dil.get("diluted"):
        dil["sbc_dilution"] = sb.sbc_dilution(sbc, price, dil["diluted"])
    periods = sorted({str(i.get("period")) for i in items if i.get("period")})
    proposed = {k: v for k, v in current.items() if k != "items"}
    proposed["items"] = [{**i, "include": i.get("include", True)} for i in items]
    if dil.get("diluted"):
        proposed["diluted_shares"] = round(dil["diluted"], 3)
        proposed["dilution"] = dil
    proposed["source"] = (
        "SEC XBRL company facts"
        + (f", balance sheet at {periods[-1]}" if periods else "")
        + "; cash and debt from the Stage 4 base year"
    )
    lines = [f"{i['label']} {i['value']:,.0f}M ({i['period']}, {i['form']})" for i in items]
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


def method_proposals(
    ctx: AgentContext, inputs: dict[str, Any], fetch_sic: SicFetcher | None = None
) -> list[Proposal]:
    """The valuation method that fits the business (primary, cross-checks, exclusions, industry inputs),
    and a starting target multiple when none is set yet."""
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
    out: list[Proposal] = []
    current = inputs.get("method") or {}
    cur_primary = (current.get("primary") or {}).get("method")
    if not current or (current.get("profile") != choice.profile and not current.get("analyst_override")):
        why = "; ".join(choice.signals) or "no industry signal: generic fallback"
        excl = "; ".join(f"{e['label']}: {e['reason']}" for e in choice.excluded)
        out.append(
            Proposal(
                agent_id=ValuationAgent.agent_id,
                target_path="inputs.method",
                proposed_value=choice.as_dict(),
                rationale=f"{choice.label}: {choice.primary['label']} as the primary method. "
                f"{choice.primary['reason']} Cross-checks: "
                + ", ".join(c["label"] for c in choice.cross_checks)
                + (f". Excluded: {excl}" if excl else "")
                + f". Based on: {why}.",
                confidence=0.7,
                claim_type=ClaimType.ANALYST_JUDGMENT,
                evidence=[Evidence(source_type="industry_pack", ref=s) for s in choice.signals[:3]],
            )
        )
    target = inputs.get("target") or {}
    method = target.get("method") or cur_primary or choice.primary["method"]
    if target.get("multiple") is None and method in mt.MULTIPLE_METHODS and forecast.get("statements"):
        try:
            tmp = val.compute(forecast, {**inputs, "method": current or choice.as_dict()})
        except Exception:  # a forecast the engine cannot read: nothing to suggest
            tmp = {}
        pt = tmp.get("price_target") or {}
        x = pt.get("dcf_implied_multiple")
        if isinstance(x, int | float) and x > 0:
            x = round(float(x), 1)
            out.append(
                Proposal(
                    agent_id=ValuationAgent.agent_id,
                    target_path="inputs.target",
                    proposed_value={**target, "method": method, "multiple": x, "horizon_months": 12},
                    rationale=f"Starting target multiple {x:.1f}x {mt.METHODS[method][0]}: the multiple the "
                    "base-case DCF implies at the target date. Replace it with one justified by the stock's "
                    "own history and peers (import them on this page), and write why.",
                    confidence=0.4,
                    claim_type=ClaimType.ANALYST_ASSUMPTION,
                )
            )
    return out


register(ValuationAgent())
