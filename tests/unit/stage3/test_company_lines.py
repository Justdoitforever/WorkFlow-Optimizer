"""Each company's own statements from its filing (erw.ingest.company_lines), the Stage 3 agent's layout
proposals, and the engine laying statements out in the company's order. No network."""

from __future__ import annotations

import json
from pathlib import Path

from erw.agents.base import AgentContext
from erw.agents.stage3_history import HistoryAgent
from erw.domain.models import ClaimType, StageId, StageInput
from erw.engine import statements as S
from erw.ingest.company_lines import company_statements
from erw.ingest.sec import SecClient, SecError
from erw.services.approvals import set_path

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "sec" / "filing"
CIK = "0000000001"
ACCN = "0000000001-26-000001"


def _row(start, end, val, form="10-K", accn=ACCN, filed="2026-02-20"):
    row = {"end": end, "val": val, "form": form, "accn": accn, "filed": filed}
    if start:
        row["start"] = start
    return row


COMPANYFACTS = {
    "cik": 1,
    "facts": {
        "us-gaap": {
            "Revenues": {
                "units": {
                    "USD": [
                        _row("2024-01-01", "2024-12-31", 800e6, filed="2025-02-20"),
                        _row("2025-01-01", "2025-12-31", 900e6),
                    ]
                }
            },
            "CashAndCashEquivalentsAtCarryingValue": {
                "units": {"USD": [_row(None, "2024-12-31", 90e6), _row(None, "2025-12-31", 100e6)]}
            },
            "Assets": {"units": {"USD": [_row(None, "2024-12-31", 130e6), _row(None, "2025-12-31", 150e6)]}},
        }
    },
}
SUBMISSIONS = {
    "cik": "1",
    "name": "ACME CORP",
    "filings": {"recent": {"accessionNumber": [ACCN], "form": ["10-K"], "filingDate": ["2026-02-20"]}},
}


def fetch(url: str, headers: dict[str, str]) -> bytes:
    if "submissions/" in url:
        return json.dumps(SUBMISSIONS).encode()
    if "companyfacts/" in url:
        return json.dumps(COMPANYFACTS).encode()
    path = FIX / url.rsplit("/", 1)[-1]
    if not path.is_file():
        raise SecError(f"SEC returned HTTP 404 for {url}")
    return path.read_bytes()


def client(tmp_path) -> SecClient:
    return SecClient("Test test@example.com", tmp_path, fetch=fetch, sleep=lambda s: None)


def test_company_statements_keep_the_filing_layout(tmp_path):
    cs = company_statements(client(tmp_path), CIK, COMPANYFACTS, years=2, quarters=0)
    bs = cs.lines["balance"]
    assert [(ln.line_id, ln.style, ln.depth) for ln in bs] == [
        ("co.balance.us-gaap.assetsabstract", "heading", 0),
        ("cash", "item", 1),  # a standard line keeps its key (Stages 4/5) and takes the company's label
        ("co.balance.acme.widgetinventory", "item", 1),
        ("total_assets", "subtotal", 1),
        ("co.balance.us-gaap.liabilities", "item", 0),
        ("co.balance.us-gaap.stockholdersequity", "item", 0),
        ("co.balance.us-gaap.liabilitiesandstockholdersequity", "subtotal", 0),
    ]
    widgets = bs[2]
    assert widgets.extension and widgets.label == "Widget inventory" and widgets.parent == bs[0].line_id
    # the extension concept is not in companyfacts: its value comes from the filing's own instance
    vals = [(f.end, f.value) for ln, f in cs.facts if ln.line_id == widgets.line_id]
    assert vals == [("2025-12-31", 50_000_000)]
    assert cs.reports["balance"].endswith("/R2.htm")
    assert [ln.line_id for ln in cs.lines["income"]] == ["revenue", "co.income.us-gaap.netincomeloss"]
    assert any("cash flow" in n for n in cs.notes)  # the fixture filing has no cash flow statement


def test_agent_proposes_layout_and_company_values(tmp_path):
    agent = HistoryAgent(client(tmp_path))
    inp = StageInput(inherited={"brief": {"company": {"ticker": "ACME", "cik": CIK}}})
    props = agent.propose(AgentContext("r", StageId.HISTORY, inp, {}))
    layouts = [p for p in props if p.target_path == "lines[]"]
    assert {p.proposed_value[0]["statement"] for p in layouts} == {"balance", "income"}
    assert all(p.claim_type == ClaimType.REPORTED_FACT and p.evidence[0].ref == ACCN for p in layouts)
    company = [
        p for p in props if p.target_path == "facts[]" and p.proposed_value[0]["line_item"].startswith("co.")
    ]
    assert company and company[0].proposed_value[0]["line_label"] == "Widget inventory"
    payload: dict = {}
    for p in props:
        payload = set_path(payload, p.target_path, p.proposed_value)
    st = S.build(payload["facts"], lines=payload["lines"])
    rows = [(r.key, r.depth) for r in st["balance"].rows]
    assert rows[:4] == [
        ("co.balance.us-gaap.assetsabstract", 0),  # the heading shows: lines under it have numbers
        ("cash", 1),
        ("co.balance.acme.widgetinventory", 1),
        ("total_assets", 1),
    ]
    assert st["balance"].row("cash").label == "Cash and cash equivalents"  # type: ignore[union-attr]
    assert st["balance"].row("co.balance.acme.widgetinventory").value(st["balance"].columns[-1]) == 50.0  # type: ignore[union-attr]
    # running again proposes nothing new
    again = agent.propose(AgentContext("r", StageId.HISTORY, inp, payload))
    assert not [p for p in again if p.target_path in ("lines[]", "facts[]")]


def test_engine_company_order_headings_and_signs():
    facts = [
        {
            "line_item": "revenue",
            "period": "FY 2025-01-01..2025-12-31",
            "value": 900,
            "unit": "USD",
            "scale": 1_000_000,
            "status": "approved",
        },
        {
            "line_item": "co.cash_flow.x.decrease",
            "period": "FY 2025-01-01..2025-12-31",
            "value": 40,
            "unit": "USD",
            "scale": 1_000_000,
            "status": "approved",
        },
    ]
    lines = [
        {
            "line_id": "co.income.x.salesabstract",
            "statement": "income",
            "label": "Sales",
            "style": "heading",
            "order": 0,
            "depth": 0,
        },
        {"line_id": "revenue", "statement": "income", "label": "Net sales", "order": 1, "depth": 1},
        {
            "line_id": "co.income.x.emptyabstract",
            "statement": "income",
            "label": "Nothing here",
            "style": "heading",
            "order": 2,
            "depth": 0,
        },
        {
            "line_id": "co.cash_flow.x.decrease",
            "statement": "cash_flow",
            "label": "Increase in receivables",
            "order": 0,
            "depth": 1,
            "sign": -1,
            "kind": "flow",
        },
    ]
    st = S.build(facts, lines=lines)
    inc = st["income"]
    assert [(r.key, r.label, r.depth) for r in inc.rows[:2]] == [
        ("co.income.x.salesabstract", "Sales", 0),
        ("revenue", "Net sales", 1),
    ]
    assert inc.row("co.income.x.emptyabstract") is None  # a heading with nothing under it is dropped
    cf = st["cash_flow"].row("co.cash_flow.x.decrease")
    assert cf is not None and S.display_value(cf, cf.value(st["cash_flow"].columns[0])) == -40
