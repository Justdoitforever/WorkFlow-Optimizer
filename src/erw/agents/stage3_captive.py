"""Stage 3: a captive finance arm apart from the product business, and the delivery timing of the filed
backlog (:mod:`erw.ingest.captive_finance`, :mod:`erw.ingest.order_book`).

Called by the SEC history agent for every company; it proposes nothing for a company whose annual report
names no finance arm and gives no delivery share. On the Segments & KPIs tab it proposes:

* the finance arm's debt, interest, revenue, profit, assets, liabilities, equity and receivables, and the
  product business's debt, interest and cash, as the annual report tags them (model keys ``captive.*``);
* a flag when the report names a finance arm but does not tag its debt apart: Stage 4 and Stage 5 then keep
  the consolidated treatment and say so;
* the share of the remaining performance obligation due within the stated months (``rpo_due_share``,
  ``rpo_due_months``).

A filing that cannot be read is named in the notes and nothing is proposed for it.
"""

from __future__ import annotations

from typing import Any

from erw.agents.base import AgentContext
from erw.domain.models import ClaimType, Evidence, Proposal
from erw.ingest import captive_finance as cf
from erw.ingest import filing, order_book
from erw.ingest.sec import SecError, filing_url, pad_cik

PREFIX = "co.segments."
ANNUAL = ("10-K", "10-K/A")
READ_REPORTS = 2  # each annual report gives two balance-sheet dates
LABELS = {
    ("finance", "debt"): "{arm}: debt",
    ("finance", "interest"): "{arm}: interest expense (an operating cost)",
    ("finance", "revenue"): "{arm}: revenue",
    ("finance", "profit"): "{arm}: profit",
    ("finance", "assets"): "{arm}: assets",
    ("finance", "liabilities"): "{arm}: liabilities",
    ("finance", "equity"): "{arm}: equity (assets less liabilities)",
    ("finance", "receivables"): "{arm}: finance receivables",
    ("product", "debt"): "Debt excluding {arm}",
    ("product", "interest"): "Interest expense excluding {arm}",
    ("product", "cash"): "Cash excluding {arm}",
    ("consolidated", "debt"): "Total debt, both businesses",
}
STOCKS = {"debt", "assets", "liabilities", "equity", "receivables", "cash"}


def _row(
    line: str, label: str, period: str, value: float, unit: str, source: str, stock: bool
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
        "kind": "stock" if stock else "flow",
        "style": "item" if usd else "ratio",
        "sign": 1,
        "model_key": line,
    }


def _instance_bytes(client: Any, cik: str, accession: str) -> bytes:
    files = filing.filing_files(client, cik, accession)
    name = filing._pick(files, "_htm.xml")
    if not name:
        raise SecError(f"{accession} has no XBRL instance document")
    return filing._get(client, cik, accession, name)


def captive_proposals(
    agent_id: str, ctx: AgentContext, client: Any, cik: str, facts: list[Any]
) -> list[Proposal]:
    payload = ctx.current_payload or {}
    have = {(r.get("line_item"), r.get("period")) for r in payload.get("facts", [])}
    flags = {str(f.get("title")) for f in payload.get("flags", []) if isinstance(f, dict)}
    fy = {f.end: f.period for f in facts if f.key == "revenue" and f.period_type == "FY"}
    revenue = {f.end: f.value / 1e6 for f in facts if f.key == "revenue" and f.period_type == "FY"}
    c = pad_cik(cik)
    try:
        sub = client.submissions(c)
        reports = filing.latest_filings(sub, ANNUAL, READ_REPORTS)
    except (SecError, OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        ctx.notes.append(
            f"Finance arm and backlog timing: the list of annual reports could not be read from SEC EDGAR "
            f"({exc}), so nothing was proposed about a finance arm. Whether the company has one was not "
            "checked; run the agent again when EDGAR answers."
        )
        return []
    out: list[Proposal] = []
    splits: dict[str, tuple[cf.Split, str, str]] = {}
    timings: dict[str, tuple[order_book.Timing, str, str]] = {}
    unread: list[str] = []
    for accn, form in reports:
        try:
            inst = filing.filing_instance(client, c, accn)
            labels = filing.filing_labels(client, c, accn)
            raw = _instance_bytes(client, c, accn)
        except (SecError, OSError, ValueError) as exc:
            unread.append(f"{form} {accn} ({exc})")
            continue
        for end, s in cf.read(inst, labels).items():
            splits.setdefault(end, (s, form, accn))  # the later report wins a date both show
        try:
            for t in order_book.timing(raw):
                timings.setdefault(t.end, (t, form, accn))
        except Exception as exc:  # noqa: BLE001 - a malformed instance: named, nothing proposed from it
            unread.append(f"{form} {accn} backlog timing ({type(exc).__name__})")
    if unread:
        ctx.notes.append(
            "Finance arm and backlog timing: could not be read from " + "; ".join(unread) + ". Nothing was "
            "proposed from those reports, and what they would have shown is not assumed."
        )
    latest = cf.latest({e: s for e, (s, _f, _a) in splits.items()})
    if latest is not None and not cf.is_lender_arm(latest, revenue.get(latest.end)):
        splits = {}  # lending is the business (a bank, a finance company), not an arm of a maker
    for end, (s, form, accn) in sorted(splits.items()):
        url = filing_url(c, accn)
        src = f"{form} {accn}; tagged to {s.label}; {url}"
        if not s.available:
            title = f"Finance arm at {end} is not separated: {s.why}"
            if end == max(splits) and title not in flags:
                out.append(
                    Proposal(
                        agent_id=agent_id,
                        target_path="flags[]",
                        proposed_value={
                            "title": title,
                            "severity": "medium",
                            "status": "open",
                            "source": f"{form} {accn}",
                        },
                        rationale=(
                            "Consolidated debt includes the debt that funds the finance arm's receivables, "
                            "and its interest is already an operating cost. Without the split, Stage 4 "
                            "charges interest on all debt and Stage 5 subtracts all of it. Enter the "
                            "finance arm's debt on Segments & KPIs (line "
                            "'co.segments.captive.finance.debt') from the report's supplemental "
                            "consolidating data if you have it."
                        ),
                        evidence=[Evidence(source_type=form, ref=accn, page=url, locator="XBRL instance")],
                        claim_type=ClaimType.AI_GENERATED,
                        confidence=0.8,
                    )
                )
            continue
        rows: list[dict[str, Any]] = []
        for side, block in (("finance", s.finance), ("product", s.product), ("consolidated", s.consolidated)):
            for key, value in block.items():
                label = LABELS.get((side, key))
                if label is None:
                    continue
                stock = key in STOCKS
                period = f"at {end}" if stock else fy.get(end)
                if period is None:
                    continue  # a flow of a year the run does not hold
                rows.append(
                    _row(f"captive.{side}.{key}", label.format(arm=s.label), period, value, "USD", src, stock)
                )
        rows = [r for r in rows if (r["line_item"], r["period"]) not in have]
        if not rows:
            continue
        fin_debt, prod_debt = s.finance.get("debt", 0.0), s.product.get("debt", 0.0)
        out.append(
            Proposal(
                agent_id=agent_id,
                target_path="facts[]",
                proposed_value=rows,
                rationale=(
                    f"{s.label} is a finance arm the annual report tags apart. At {end}: its debt "
                    f"${fin_debt:,.0f}m, debt of the rest of the company ${prod_debt:,.0f}m"
                    + (
                        f"; its interest ${s.finance['interest']:,.0f}m is an operating cost"
                        if "interest" in s.finance
                        else ""
                    )
                    + (
                        f", interest on the rest ${s.product['interest']:,.0f}m"
                        if "interest" in s.product
                        else ""
                    )
                    + ". Accepting lets Stage 4 charge interest on the product business's debt only and "
                    "Stage 5 value the two apart. " + " ".join(s.notes)
                ).strip(),
                evidence=[
                    Evidence(source_type=form, ref=accn, page=url, locator=f"XBRL member {m}")
                    for m in s.members[:3]
                ],
                claim_type=ClaimType.REPORTED_FACT,
                confidence=0.85,
            )
        )
    for end, (t, form, accn) in sorted(timings.items()):
        url = filing_url(c, accn)
        src = f"{form} {accn}; us-gaap:{order_book.PERCENT}; {url}"
        rows = [
            _row(
                "rpo_due_share",
                "Backlog (remaining performance obligation) due within the stated months",
                f"at {end}",
                t.share,
                "pure",
                src,
                True,
            ),
            _row(
                "rpo_due_months",
                "Months the due share covers",
                f"at {end}",
                float(t.months),
                "count",
                src,
                True,
            ),
        ]
        rows = [r for r in rows if (r["line_item"], r["period"]) not in have]
        if rows:
            out.append(
                Proposal(
                    agent_id=agent_id,
                    target_path="facts[]",
                    proposed_value=rows,
                    rationale=(
                        f"At {end} the company expects to deliver {t.share:.0%} of its remaining "
                        f"performance obligation within {t.months} months (the annual report's own "
                        "statement, tagged). Accepting lets Stage 4 check next year's revenue against it."
                    ),
                    evidence=[Evidence(source_type=form, ref=accn, page=url, locator=order_book.PERCENT)],
                    claim_type=ClaimType.REPORTED_FACT,
                    confidence=0.85,
                )
            )
    return out


__all__ = ["captive_proposals"]
