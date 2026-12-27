"""Stage 5 agent: who is buying and selling the shares, as context for the valuation.

Proposes ``market_signals[]`` from free official sources (:mod:`erw.ingest.market_signals`): insider
transactions (SEC Form 4), institutional ownership (SEC Form 13F data sets) and short interest (FINRA).
A signal changes no number in the valuation; once accepted it is shown under Stage 5 and the Stage 6
draft can cite it.

Each source stands alone: one that cannot be read, or holds nothing usable for the company, proposes
nothing and is named in the run's notes with the reason. US-listed SEC filers only.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

from erw.agents.base import AgentContext, register_extra
from erw.agents.stage2_data import enabled
from erw.domain.models import ClaimType, Evidence, Proposal, StageId
from erw.ingest import market_signals as ms

SOURCE_TYPE = "public_data"


def latest(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """The accepted signals, the newest of each kind (a later reading replaces an earlier one)."""
    by_key: dict[str, dict[str, Any]] = {}
    for s in payload.get("market_signals") or []:
        if isinstance(s, dict) and s.get("key") and s.get("reading"):
            by_key[str(s["key"])] = s
    return list(by_key.values())


def shares_outstanding(client: Any, cik: str, today: date) -> float | None:
    """The share count on the cover of the latest filing (dei), when it is recent; None otherwise."""
    facts = (client.companyfacts(cik).get("facts") or {}).get("dei") or {}
    rows = ((facts.get("EntityCommonStockSharesOutstanding") or {}).get("units") or {}).get("shares") or []
    rows = [r for r in rows if r.get("end") and isinstance(r.get("val"), (int, float)) and r["val"] > 0]
    if not rows:
        return None
    last = max(rows, key=lambda r: str(r["end"]))
    return float(last["val"]) if (today - date.fromisoformat(str(last["end"])[:10])).days <= 200 else None


class SignalsAgent:
    agent_id = "stage5-signals"
    stage = StageId.VALUATION
    item_keys = {"market_signals": ("key",)}  # a re-run updates the signal still waiting

    def __init__(
        self, client: Any = None, http: Any = None, today: date | None = None, download: Any = None
    ) -> None:
        self.client, self.http, self.today, self.download = client, http, today, download

    def _proposal(self, s: ms.Signal) -> Proposal:
        return Proposal(
            agent_id=self.agent_id,
            target_path="market_signals[]",
            proposed_value=s.as_dict(),
            rationale=f"{s.name}, from {s.source}. Context for the valuation: it changes no number in it.",
            evidence=[
                Evidence(
                    source_type=SOURCE_TYPE,
                    ref=s.source,
                    page=s.url or None,
                    locator=f"As of {s.as_of}",
                    quote=s.reading[:500],
                )
            ],
            claim_type=ClaimType.REPORTED_FACT,
            confidence=0.8,
        )

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        company = (ctx.input.effective().get(StageId.BRIEF.key) or {}).get("company") or {}
        query = str(company.get("cik") or company.get("ticker") or "").strip()
        testing = self.client is not None  # tests pass their own stubs
        if not query or not (enabled() or testing):
            return []
        today = self.today or date.today()
        try:
            client = self.client
            if client is None:
                from erw.ingest.sec import default_client

                client = default_client()
            match = client.resolve(query)
            if match is None:
                raise RuntimeError(f"no EDGAR company matches {query!r}")
        except Exception as exc:  # noqa: BLE001 - reported; nothing is proposed
            ctx.notes.append(
                f"Market signals: could not identify the company on SEC EDGAR ({type(exc).__name__}: {exc}); "
                "no insider, ownership or short-interest signal proposed."
            )
            return []
        ticker = str(company.get("ticker") or match.ticker or "").strip().upper()
        http = self.http
        if http is None:
            from erw.ingest.sources.base import default_http

            http = default_http()

        def short() -> ms.Signal:
            try:
                outstanding = shares_outstanding(client, match.cik, today)
            except Exception:  # noqa: BLE001 - the share of shares outstanding is then left out
                outstanding = None
            return ms.short_interest(ticker, http, today, outstanding)

        readers: list[tuple[str, Callable[[], ms.Signal]]] = [
            ("Insider transactions (SEC Form 4)", lambda: ms.insider_transactions(match.cik, client, today)),
            (
                "Institutional ownership (SEC Form 13F)",
                lambda: ms.institutional_ownership(
                    match.name, client, download=self.download, background=not testing
                ),
            ),
            ("Short interest (FINRA)", short),
        ]
        have = {s["key"]: s.get("reading") for s in latest(ctx.current_payload or {})}
        out = []
        for label, reader in readers:
            try:
                s = reader()
            except ms.NoData as exc:
                ctx.notes.append(f"{label}: nothing proposed: {exc}.")
                continue
            except Exception as exc:  # noqa: BLE001 - reported; nothing is proposed for this signal
                ctx.notes.append(
                    f"{label}: could not be read ({type(exc).__name__}: {exc}); nothing proposed."
                )
                continue
            if have.get(s.key) != s.reading:
                out.append(self._proposal(s))
        return out


register_extra(SignalsAgent())
