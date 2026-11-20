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

    def __init__(self, fetch_rate: RateFetcher | None = None) -> None:
        self.fetch_rate = fetch_rate or ten_year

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

        for c in (ctx.current_payload or {}).get("checks") or []:
            if isinstance(c, dict) and c.get("status") == "fail":
                ctx.notes.append(f"Check failed: {c.get('name', '')}. {c.get('detail', '')}".strip())
        return out


register(ValuationAgent())
