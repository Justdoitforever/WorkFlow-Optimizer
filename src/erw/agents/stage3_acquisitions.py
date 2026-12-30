"""Stage 3: growth that includes an acquisition or a divestiture (:mod:`erw.ingest.acquisitions`).

Called by the SEC history agent. It proposes, on the Segments & KPIs tab:

* each year's deal sizes as filed in XBRL, for the years where they are material against revenue;
* what the annual report says its acquisitions added to revenue and to the measures of the company's
  industry, and the organic or constant-currency growth the company states itself;
* a flag for a year with a material deal whose effect on revenue the filings do not quantify, and for a
  figure that was seen but not used.

Stage 4 reads these rows by their model key (:func:`erw.engine.history.organic`): organic growth becomes
the starting point of a driver where the rows give it; nothing is adjusted where they don't.
"""

from __future__ import annotations

from typing import Any

from erw.agents.base import AgentContext
from erw.domain.models import ClaimType, Evidence, Proposal
from erw.ingest import acquisitions as aq
from erw.ingest import industry_library
from erw.ingest.sec import SecError

PREFIX = "co.segments."
READ_YEARS = 2  # annual reports read for their text


def _row(
    line: str, key: str, label: str, period: str, value: float, unit: str, source: str
) -> dict[str, Any]:
    usd = unit == "USD"
    return {
        "line_item": PREFIX + line,
        "period": period,
        "value": round(value, 4),
        "unit": unit,
        "scale": 1_000_000 if usd else 1,
        "source": source,
        "status": "approved",
        "line_label": label,
        "statement": "segments",
        "parent": "",
        "kind": "stock" if period.startswith("at ") else "flow",
        "style": "ratio" if unit == "pure" else "item",
        "sign": 1,
        "model_key": key,
    }


def acquisition_proposals(
    agent_id: str, ctx: AgentContext, client: Any, cik: str, companyfacts: dict, facts: list[Any]
) -> list[Proposal]:
    payload = ctx.current_payload or {}
    have = {(r.get("line_item"), r.get("period")) for r in payload.get("facts", [])}
    flags = {str(f.get("title")) for f in payload.get("flags", []) if isinstance(f, dict)}
    fy = {f.end: f for f in facts if f.key == "revenue" and f.period_type == "FY"}
    out: list[Proposal] = []

    def flag(title: str, severity: str, why: str, evidence: list[Evidence]) -> None:
        if title not in flags:
            flags.add(title)
            out.append(
                Proposal(
                    agent_id=agent_id,
                    target_path="flags[]",
                    proposed_value={
                        "title": title,
                        "severity": severity,
                        "status": "open",
                        "source": "SEC EDGAR",
                    },
                    rationale=why,
                    evidence=evidence,
                    claim_type=ClaimType.AI_GENERATED,
                    confidence=0.7,
                )
            )

    # ---- deal sizes from XBRL, for the years where they are material against revenue
    by_end: dict[str, list[aq.Deal]] = {}
    for d in aq.deals(companyfacts, list(fy)):
        by_end.setdefault(d.end, []).append(d)
    material: dict[str, tuple[float, list[aq.Deal]]] = {}
    for end, ds in by_end.items():
        rev = fy[end].value / 1e6
        ok, share = aq.material({d.key: d.value for d in ds}, rev)
        if ok:
            material[end] = (share, ds)
            rows = [
                _row(
                    f"acquired.{d.key}",
                    f"acquired.{d.key}",
                    d.label,
                    fy[end].period,
                    d.value,
                    "USD",
                    f"{d.form} {d.accession} filed {d.filed}; us-gaap:{d.concept}; {fy[end].url}",
                )
                for d in ds
            ]
            rows = [r for r in rows if (r["line_item"], r["period"]) not in have]
            if rows:
                shown = ", ".join(f"{d.label.lower()} {d.value:,.0f}m" for d in ds)
                out.append(
                    Proposal(
                        agent_id=agent_id,
                        target_path="facts[]",
                        proposed_value=rows,
                        rationale=(
                            f"Deals in the year to {end}: {shown} ({share:.0%} of revenue at the largest), "
                            "from XBRL. Growth in that year includes them; accepting shows their size on "
                            "Segments & KPIs so Stage 4 can say so."
                        ),
                        evidence=[
                            Evidence(
                                source_type=d.form, ref=d.accession, locator=f"us-gaap:{d.concept} FY {end}"
                            )
                            for d in ds
                        ],
                        claim_type=ClaimType.REPORTED_FACT,
                        confidence=0.9,
                    )
                )

    # ---- what the annual reports say the deals added, and the company's own organic growth
    reading: aq.Reading | None = None
    module_id = None
    try:
        sub = client.submissions(cik)
        module = industry_library.module_for_sic(str(sub.get("sic") or ""))
        module_id = module.id if module else None
        reading = aq.read_company(client, cik, sub, module_id, annual=READ_YEARS)
    except (SecError, OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        ctx.notes.append(
            f"Acquisitions: the annual reports could not be read from SEC EDGAR ({exc}), so nothing was "
            "proposed about what acquisitions added to revenue or about organic growth, and no growth rate "
            "is adjusted. Run the agent again when EDGAR answers."
        )
    read_ends: set[str] = set()
    quantified: set[str] = set()
    if reading is not None:
        kinds = {
            "acquired": ("acquired.{m}", "Added by acquisitions: {label}"),
            "organic_growth": ("organic.{m}_growth", "Organic growth, as the company states it: {label}"),
            "cc_growth": ("cc.{m}_growth", "Constant-currency growth, as the company states it: {label}"),
        }
        groups: dict[tuple[str, str, str], list[aq.Stated]] = {}
        for s in reading.stated:
            groups.setdefault((s.kind, s.measure, s.period), []).append(s)
        for (kind, measure, end), items in groups.items():
            if end not in fy:
                continue  # the report's year is not one of the years held: nothing to attach it to
            read_ends.add(end)
            key, label = (x.format(m=measure, label=items[0].label) for x in kinds[kind])
            first = items[0]
            period = f"at {end}" if first.stock and kind == "acquired" else fy[end].period
            value = sum(s.value for s in items) if kind == "acquired" else first.value
            if kind != "acquired" and len(items) > 1:
                continue
            if measure == "revenue":
                quantified.add(end)
            names = ", ".join(s.deal for s in items if s.deal)
            row = _row(
                key,
                key,
                label + (f" ({names})" if names else ""),
                period,
                value,
                first.unit,
                f"{first.form} {first.accession} filed {first.filed}; text; {first.url}",
            )
            if (row["line_item"], row["period"]) in have:
                continue
            shown = (
                f"{value:+.1%}"
                if first.unit == "pure"
                else f"{value:,.0f}" + ("m" if first.unit == "USD" else "")
            )
            out.append(
                Proposal(
                    agent_id=agent_id,
                    target_path="facts[]",
                    proposed_value=[row],
                    rationale=(
                        f"{label}, year to {end}: {shown}, from the annual report's own words "
                        f'("{first.quote[:220]}"). Accepting lets Stage 4 start from growth without the '
                        "acquired part and show the acquired part beside it."
                    ),
                    evidence=[
                        Evidence(
                            source_type=s.form, ref=s.accession, page=s.url, locator="text", quote=s.quote
                        )
                        for s in items
                    ],
                    claim_type=ClaimType.REPORTED_FACT,
                    confidence=0.75,
                )
            )
        for u in reading.unclear:
            flag(
                f"Acquisition figure seen, not used: {u}",
                "low",
                "Two figures that do not agree are not reconciled.",
                [],
            )
    # ---- a material deal the filings do not quantify: say so, adjust nothing
    latest = sorted(fy)[-READ_YEARS:]
    for end, (share, ds) in sorted(material.items()):
        if end in quantified:
            continue
        sizes = ", ".join(f"{d.label.lower()} {abs(d.value):,.0f}m" for d in ds)
        kind = "a divestiture" if {d.key for d in ds} == {"divested"} else "an acquisition"
        if reading is None:
            why_not = "the annual report could not be read"
        elif end in latest:
            why_not = (
                "the annual report does not state what it added to revenue in a sentence that could be read"
            )
        else:
            why_not = "that year's annual report was not read (only the latest two are)"
        flag(
            f"Growth in the year to {end} includes {kind} ({sizes}; {share:.0%} of revenue): {why_not}, so "
            "growth is as reported and not adjusted",
            "medium" if end in latest else "low",
            "A year's growth that includes a deal is not a trend. Enter what the deal added on Segments & "
            "KPIs (or the organic growth) if you have it from another source.",
            [
                Evidence(source_type=d.form, ref=d.accession, locator=f"us-gaap:{d.concept} FY {end}")
                for d in ds
            ],
        )
    return out


__all__ = ["acquisition_proposals"]
