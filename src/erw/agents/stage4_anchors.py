"""Stage 4 agent: optional reference points for the forecast's drivers, each with its source.

Proposes ``driver_anchors[]``. An anchor changes no number in the model: it is an outside figure to hold
an assumption against, shown under the forecast once accepted.

* **Series anchors** carry Stage 2's work forward: every external factor the analyst approved there that is
  measured by a public data series and names a driver (jet fuel -> fuel cost per gallon, bank loan growth
  -> the bank's own loan growth) becomes an anchor with the approved reading. No source is read again.
* **Industry benchmarks** (:mod:`erw.ingest.industry_benchmarks`): the median and middle half of growth,
  margins and cost ratios across the filers of the company's SIC code, from SEC XBRL frames.

Only what applies is proposed: the series are the ones the industry library maps to the company's
industry, and a benchmark that does not fit the industry (gross margin for a bank) is left out by the
benchmarks table. When SEC EDGAR cannot be read there are no benchmark anchors, and the notes say so.
"""

from __future__ import annotations

from typing import Any

from erw.agents.base import AgentContext, register_extra
from erw.domain.models import ClaimType, Evidence, Proposal, StageId

SOURCE_TYPE = "public_data"


def series_anchor(factor: dict[str, Any]) -> dict[str, Any] | None:
    """The anchor an approved Stage 2 external factor gives, or None when it has no series or no driver."""
    s = factor.get("series") or {}
    if not (isinstance(s, dict) and s.get("anchor") and s.get("key")):
        return None
    return {
        "key": f"series:{s['key']}",
        "kind": "series",
        "driver": str(s["anchor"]),
        "name": str(factor.get("factor") or s.get("label") or s["key"]),
        "reading": str(factor.get("sensitivity") or ""),
        "value": s.get("value"),
        "change_1y": s.get("change_1y"),
        "as_of": str(s.get("date") or ""),
        "source": f"{s.get('source') or ''} ({s.get('provider')}:{s.get('series_id')})".strip(),
        "url": str(s.get("url") or ""),
        "from": "Stage 2 external factor",
    }


def _lower_first(text: str) -> str:
    """ "Operating margin" -> "operating margin"; an abbreviation keeps its capitals ("R&D", "SG&A")."""
    return text[:1].lower() + text[1:] if text[1:2].islower() else text


def benchmark_anchor(m: Any) -> dict[str, Any]:
    """An industry benchmark (:class:`erw.ingest.industry_benchmarks.Benchmark`) as an anchor."""
    return {
        "key": f"benchmark:{m.key}",
        "kind": "benchmark",
        "driver": m.label,
        "name": f"Industry {_lower_first(m.label)}",
        "reading": (
            f"Median {m.median:.1%}; middle half {m.p25:.1%} to {m.p75:.1%}; 10th to 90th percentile "
            f"{m.p10:.1%} to {m.p90:.1%} ({m.n} filers, {m.scope}, {m.year})"
        ),
        "value": m.median,
        "low": m.p25,
        "high": m.p75,
        "as_of": str(m.year),
        "source": "SEC EDGAR XBRL frames: " + ", ".join(m.concepts),
        "url": m.urls[0] if m.urls else "",
        "urls": list(m.urls),
        "from": "SEC XBRL frames",
    }


class AnchorAgent:
    agent_id = "stage4-anchors"
    stage = StageId.FORECAST
    item_keys = {"driver_anchors": ("key",)}  # a re-run updates the anchor still waiting

    def __init__(self, client: Any = None, benchmarks: Any = None) -> None:
        self.client = client
        self.benchmarks = benchmarks  # (sic, client) -> IndustryBenchmarks; tests pass a stub

    def _proposal(self, a: dict[str, Any]) -> Proposal:
        return Proposal(
            agent_id=self.agent_id,
            target_path="driver_anchors[]",
            proposed_value=a,
            rationale=f"Reference point for {_lower_first(a['driver'])}".rstrip(".")
            + f" (from {a['from']}). It changes no number in the model.",
            evidence=[
                Evidence(
                    source_type=SOURCE_TYPE,
                    ref=a["source"] or a["key"],
                    page=a["url"] or None,
                    locator=f"As of {a['as_of']}",
                    quote=f"{a['name']}: {a['reading']}"[:500],
                )
            ],
            claim_type=ClaimType.REPORTED_FACT,
            confidence=0.8,
        )

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        eff = ctx.input.effective()
        have = {
            str(a.get("key"))
            for a in (ctx.current_payload or {}).get("driver_anchors") or []
            if isinstance(a, dict)
        }
        anchors: list[dict[str, Any]] = []
        business = eff.get(StageId.BUSINESS.key) or {}
        for f in business.get("external_factors") or []:
            a = series_anchor(f) if isinstance(f, dict) else None
            if a:
                anchors.append(a)
        anchors += self._benchmarks((eff.get(StageId.BRIEF.key) or {}).get("company") or {}, ctx.notes)
        return [self._proposal(a) for a in anchors if a["key"] not in have]

    def _benchmarks(self, company: dict[str, Any], notes: list[str]) -> list[dict[str, Any]]:
        from erw.agents.stage2_data import enabled

        query = str(company.get("cik") or company.get("ticker") or "").strip()
        if not query or not (enabled() or self.benchmarks is not None):
            return []
        try:
            client = self.client
            if client is None:
                from erw.ingest.sec import default_client

                client = default_client()
            match = client.resolve(query)
            if match is None:
                raise RuntimeError(f"no EDGAR company matches {query!r}")
            sic = str(client.submissions(match.cik).get("sic") or "")
        except Exception as exc:  # noqa: BLE001 - reported; no benchmark is proposed
            notes.append(
                f"Industry benchmarks: could not read the company's SIC code from SEC EDGAR "
                f"({type(exc).__name__}: {exc}); no benchmark anchors proposed."
            )
            return []
        if self.benchmarks is not None:
            b = self.benchmarks(sic, client)
        else:
            from erw.ingest.industry_benchmarks import industry_benchmarks

            b = industry_benchmarks(sic, client=client)
        if b.problems:
            notes.append("Industry benchmarks, not read: " + " ".join(b.problems))
        short = [u["label"] for u in b.unavailable if "Only" in u["reason"]]
        if short:
            notes.append(
                f"Industry benchmarks left out (fewer than 5 filers of size in {b.scope} report them): "
                + ", ".join(short)
                + "."
            )
        return [benchmark_anchor(m) for m in b.metrics.values()]


register_extra(AnchorAgent())
