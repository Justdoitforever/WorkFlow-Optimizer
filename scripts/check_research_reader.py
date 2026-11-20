"""Check the research-document reader on real SEC data (free EDGAR, cached under data/cache/sec).

    uv run python scripts/check_research_reader.py NVDA COST JPM

For each ticker: the company identity from EDGAR (names, former names, SIC, template), its Stage 3 facts
from the history agent (XBRL statements and segments), then a broker-style note built from the company's
own reported figures is read and its lines reconciled with the filing lines. Needs ERW_SEC_USER_AGENT in
.env (never printed). Prints what was recognised, how each line matched, and the breakdown checks.
"""

from __future__ import annotations

import re
import sys
from dataclasses import asdict

from erw.agents.base import AgentContext
from erw.agents.stage3_history import HistoryAgent
from erw.domain.models import StageId, StageInput
from erw.engine.history import base_year, history_table
from erw.ingest import company_identity as ci
from erw.ingest import kpi_vocab as kv
from erw.ingest import line_match as lm
from erw.ingest import research_extract as rx
from erw.ingest.pdf_pages import read_text
from erw.ingest.sec import default_client

client = default_client()

for ticker in sys.argv[1:]:
    ident0 = ci.from_sec(ticker, client)
    assert ident0, ticker
    ctx = AgentContext(
        run_id="",
        stage=StageId.HISTORY,
        input=StageInput(inherited={"brief": {"company": {"ticker": ticker, "cik": ident0.cik}}}),
    )
    facts = []
    for p in HistoryAgent(client).propose(ctx):
        if p.target_path == "facts[]" and isinstance(p.proposed_value, list):
            facts += p.proposed_value
    ident = ident0.with_members(ci.segment_members(facts))
    t = history_table(facts)
    by = base_year(t) or {}
    segs = by.get("segments") or []
    fy = (by.get("label") or "").replace(" ", "")
    print(
        f"\n== {ticker}: {ident.display} | SIC {ident.sic} {ident.sic_description} | template "
        f"{(rx.kt.template_for_sic(ident.sic).id if rx.kt.template_for_sic(ident.sic) else 'generic')} | "
        f"industry {kv.industry_of({'business_map': {'industry_sic': ident.sic}})}"
    )
    print("   names:", ident.names[:4], "| former:", ident.former_names[:2])
    print("   members:", list(ident.members)[:10])
    print("   base year", fy, "segments:", [(s["label"], round(s["value"])) for s in segs])
    rev = by.get("revenue")
    year = int(re.sub(r"\D", "", fy)[-4:]) if fy else 0
    rows = [(s["label"], s["value"]) for s in segs] + [("Total revenue", rev)]
    yy = f"FY{str(year)[-2:]}A"
    lines = [
        "Example Securities Equity Research",
        f"{ident.display} ({ticker})  12 September 2026",
        "Rating: Overweight. PT $200.",
        "",
        f"{'Key estimates ($m)':<44}{yy:>12}{f'FY{str(year + 1)[-2:]}E':>12}",
    ]
    for label, v in rows:
        lines.append(f"{ident.display + ' ' + label:<44}{v:>12,.0f}{v * 1.1:>12,.0f}")
    lines.append("Source: Example Securities")
    ex = rx.extract(read_text("\n".join(lines)).pages, "n.txt", identity=ident)
    print("   lines read:", sorted({(v.metric, v.layer) for v in ex.values if v.role == "actual"}))
    with rx.using(ident):
        matches = lm.match([asdict(v) for v in ex.values], lm.filing_lines(facts))
    for m in matches:
        print(f"   {m.metric:<38} -> {m.line_key[:60]:<60} {m.how:<9} reconciles={m.reconciles}")
    print("   checks:", [(c["period"], c["status"], c["share"]) for c in ex.checks])
    print("   unmatched:", [u["label"] for u in ex.unmatched])
