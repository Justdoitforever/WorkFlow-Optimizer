"""Growth that includes an acquisition (erw.ingest.acquisitions): what the filings quantify is split out,
what they don't is flagged and left alone, and a filing that cannot be read gives no figure. Synthetic
filings for invented companies; no network."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from erw.agents.base import AgentContext
from erw.agents.stage3_history import HistoryAgent
from erw.domain.models import StageId, StageInput
from erw.engine import history as h
from erw.ingest import acquisitions as aq
from erw.ingest.sec import SecClient, SecError

BOUGHT = "In November 2025, the Company acquired all outstanding stock of Datavia, Inc. (“Datavia”)."
META = {"form": "10-K", "accession": "0000000001-26-02", "filed": "2026-02-20", "period": "2025-12-31"}


def test_what_an_acquisition_added_to_revenue_is_read_once() -> None:
    text = (
        f"{BOUGHT} Datavia contributed approximately $0.4 billion of revenue in fiscal 2025. "
        "The acquisition of Datavia in November 2025 contributed approximately $399 million of revenue "
        "in fiscal 2025."
    )
    r = aq.scan(text, **META)
    assert [(s.kind, s.measure, s.value, s.deal) for s in r.stated] == [
        ("acquired", "revenue", 399.0, "Datavia")
    ]
    assert not r.unclear


def test_a_part_of_revenue_is_not_revenue_and_two_periods_are_not_a_year() -> None:
    text = (
        f"{BOUGHT} Platform revenue includes $388 million in subscription and support revenue from Datavia. "
        "The acquisition of Datavia contributed approximately $470 million and $1.4 billion of total "
        "revenues for the three and nine months ended October 31, 2026, respectively."
    )
    assert not aq.scan(text, **META).stated


def test_figures_that_disagree_are_not_reconciled() -> None:
    text = (
        f"{BOUGHT} The acquisition of Datavia contributed $399 million of revenue. "
        "Datavia contributed approximately $250 million of revenue."
    )
    r = aq.scan(text, **META)
    assert not r.stated
    assert "more than one figure" in r.unclear[0]


def test_a_sentence_that_is_not_about_a_deal_gives_nothing() -> None:
    text = "Revenue includes $50 million of revenue from a new contract. Sales added $9 million to revenue."
    r = aq.scan(text, **META)
    assert not r.stated and not r.unclear


def test_organic_and_constant_currency_growth_as_the_company_states_them() -> None:
    text = (
        "Organic revenue growth was 6.5% in 2025. Net sales increased 9% in constant currency. "
        "We continue to invest in organic innovation."
    )
    got = {(s.kind, s.measure): s.value for s in aq.scan(text, **META).stated}
    assert got == {("organic_growth", "revenue"): 0.065, ("cc_growth", "revenue"): 0.09}
    down = aq.scan("Organic sales declined 2% in the year.", **META).stated
    assert down[0].value == -0.02
    two = aq.scan("Organic revenue growth was 6% in Flow. Organic revenue growth was 11% in Motion.", **META)
    assert not two.stated and "more than one figure" in two.unclear[0]


def test_industry_measures_come_from_the_library() -> None:
    text = (
        "On May 18, 2025 we completed the acquisition of Harbor Financial. The fair value of total "
        "identifiable assets acquired was $168.6 billion, which included $108.2 billion of loans held for "
        "investment. The acquisition added $90.5 billion to total deposits."
    )
    bank = {s.measure: (s.value, s.stock) for s in aq.scan(text, aq.measures("banks"), **META).stated}
    assert bank == {"loans": (108200.0, True), "deposits": (90500.0, True)}
    # a company outside that industry is not read for loans
    assert not aq.scan(text, aq.measures(None), **META).stated
    saas = aq.scan(
        f"{BOUGHT} (1) Includes approximately $2.2 billion of remaining performance obligation related to "
        "Datavia.",
        aq.measures("software_saas"),
        **META,
    ).stated
    assert [(s.measure, s.value) for s in saas] == [("rpo", 2200.0)]
    shops = aq.scan(
        "The acquisition of Corner Markets added 120 stores.", aq.measures("retail"), **META
    ).stated
    assert [(s.measure, s.value, s.unit) for s in shops] == [("stores", 120.0, "count")]


# ------------------------------------------------------------------------------------------ XBRL
def usd(start: str, end: str, val: float, filed: str) -> dict[str, Any]:
    return {
        "start": start,
        "end": end,
        "val": val,
        "form": "10-K",
        "accn": f"0000000001-{filed[2:4]}-02",
        "filed": filed,
    }


def company(goodwill: float = 0.0, paid: float = 0.0, sold: float = 0.0) -> dict[str, Any]:
    gaap: dict[str, Any] = {
        "Revenues": {
            "units": {
                "USD": [
                    usd("2024-01-01", "2024-12-31", 8000e6, "2025-02-20"),
                    usd("2025-01-01", "2025-12-31", 9200e6, "2026-02-20"),
                ]
            }
        },
        "StockholdersEquity": {
            "units": {
                "USD": [
                    {
                        "end": "2025-12-31",
                        "val": 5e9,
                        "form": "10-K",
                        "accn": "0000000001-26-02",
                        "filed": "2026-02-20",
                    }
                ]
            }
        },
    }
    for concept, v in (
        ("GoodwillAcquiredDuringPeriod", goodwill),
        ("PaymentsToAcquireBusinessesNetOfCashAcquired", paid),
        ("ProceedsFromDivestitureOfBusinesses", sold),
    ):
        if v:
            gaap[concept] = {"units": {"USD": [usd("2025-01-01", "2025-12-31", v, "2026-02-20")]}}
    return {"cik": 1, "facts": {"us-gaap": gaap}}


def test_deal_sizes_and_materiality() -> None:
    ds = aq.deals(company(goodwill=900e6, paid=-300e6))
    assert {(d.key, d.value, d.end) for d in ds} == {
        ("goodwill", 900.0, "2025-12-31"),
        ("cash_paid", -300.0, "2025-12-31"),
    }
    assert aq.material({d.key: d.value for d in ds}, 9200.0)[0]
    assert not aq.material({"cash_paid": 100.0}, 9200.0)[0]  # about 1% of revenue
    assert not aq.material({"cash_paid": 100.0}, None)[0]  # revenue unknown: not judged
    assert aq.deals(company()) == []


# ------------------------------------------------------------------------------------------ Stage 3
class Client(SecClient):
    def __init__(self, cf: dict[str, Any], tmp: Path, text: str | None, sic: str = "3559") -> None:
        super().__init__(user_agent="test", cache_dir=tmp)
        self.cf, self.text, self.sic = cf, text, sic
        self.fetch = self._page  # type: ignore[assignment]
        self.sleep = lambda s: None  # type: ignore[assignment]

    def _page(self, url: str, headers: dict[str, str]) -> bytes:
        if self.text is None:
            raise SecError("SEC returned HTTP 403")
        return f"<html><body><p>{self.text}</p></body></html>".encode()

    def companyfacts(self, cik: str) -> dict[str, Any]:  # type: ignore[override]
        return self.cf

    def submissions(self, cik: str, max_age_s: float = 0) -> dict[str, Any]:  # type: ignore[override]
        return {
            "sic": self.sic,
            "filings": {
                "recent": {
                    "form": ["10-K"],
                    "accessionNumber": ["0000000001-26-02"],
                    "filingDate": ["2026-02-20"],
                    "reportDate": ["2025-12-31"],
                    "primaryDocument": ["annual.htm"],
                    "items": [""],
                }
            },
        }


def ctx(payload: dict[str, Any] | None = None) -> AgentContext:
    brief = {"brief": {"company": {"cik": "1", "ticker": "TEST", "name": "Test Co"}}}
    return AgentContext(
        run_id="r", stage=StageId.HISTORY, input=StageInput(inherited=brief), current_payload=payload or {}
    )


def rows_of(proposals: list[Any]) -> dict[str, dict[str, Any]]:
    return {
        r["model_key"]: r
        for p in proposals
        if p.target_path == "facts[]"
        for r in p.proposed_value
        if str(r.get("model_key", "")).split(".")[0] in ("acquired", "organic", "cc")
    }


def flags_of(proposals: list[Any]) -> list[str]:
    return [p.proposed_value["title"] for p in proposals if p.target_path == "flags[]"]


def test_quantified_deal_reaches_stage_3_and_organic_growth_reaches_the_rates(tmp_path: Path) -> None:
    text = f"{BOUGHT} The acquisition of Datavia contributed approximately $400 million of revenue in 2025."
    agent = HistoryAgent(Client(company(goodwill=900e6, paid=1500e6), tmp_path, text))
    c = ctx()
    proposals = agent.propose(c)
    rows = rows_of(proposals)
    assert rows["acquired.revenue"]["value"] == 400.0
    assert rows["acquired.revenue"]["period"] == "FY 2025-01-01..2025-12-31"
    assert "Datavia" in rows["acquired.revenue"]["line_label"]
    assert rows["acquired.cash_paid"]["value"] == 1500.0 and rows["acquired.goodwill"]["value"] == 900.0
    assert not [f for f in flags_of(proposals) if "includes an acquisition" in f]
    # accepted, the rows give Stage 4 an organic rate: (9200 - 400) / 8000 - 1 = 10%, against 15% reported
    facts = [r for p in proposals if p.target_path == "facts[]" for r in p.proposed_value]
    t = h.history_table(facts)
    rates = h.base_rates(t)
    assert rates["revenue_growth"]["last"] == 0.15
    assert rates["revenue_growth_organic"]["by_year"] == {"FY2025": 0.1}
    notes = h.prefer_organic(rates)
    assert rates["revenue_growth"]["last"] == 0.1 and rates["revenue_growth"]["reported_last"] == 0.15
    assert rates["revenue_growth"]["by_year"]["FY2025"] == 0.15  # the history stays as reported
    assert "+15.0% as reported, +10.0% organic (400m" in notes[0]
    assert h.prefer_organic(rates) == []  # once
    assert not h.deal_notes(t, rates)  # quantified: nothing left to warn about
    # a second run proposes nothing again
    held = {"facts": facts, "flags": [{"title": f} for f in flags_of(proposals)]}
    assert not rows_of(agent.propose(ctx(held)))


def test_a_deal_the_filing_does_not_quantify_is_flagged_and_growth_is_left_alone(tmp_path: Path) -> None:
    agent = HistoryAgent(
        Client(company(goodwill=900e6, paid=1500e6), tmp_path, "We acquired a business this year.")
    )
    proposals = agent.propose(ctx())
    rows = rows_of(proposals)
    assert set(rows) == {"acquired.cash_paid", "acquired.goodwill"}
    flag = next(f for f in flags_of(proposals) if "includes an acquisition" in f)
    assert "does not state what it added to revenue" in flag and "not adjusted" in flag
    t = h.history_table([r for p in proposals if p.target_path == "facts[]" for r in p.proposed_value])
    rates = h.base_rates(t)
    assert "revenue_growth_organic" not in rates
    assert h.prefer_organic(rates) == [] and rates["revenue_growth"]["last"] == 0.15
    note = h.deal_notes(t, rates)[0]
    assert "FY2025 includes an acquisition" in note and "as reported" in note and "revenue growth" in note


def test_a_divestiture_is_named_as_one(tmp_path: Path) -> None:
    proposals = HistoryAgent(Client(company(sold=2000e6), tmp_path, "Nothing here.")).propose(ctx())
    assert set(rows_of(proposals)) == {"acquired.divested"}
    assert any("includes a divestiture" in f for f in flags_of(proposals))


def test_an_annual_report_that_cannot_be_read_gives_no_figure_and_says_so(tmp_path: Path) -> None:
    agent = HistoryAgent(Client(company(goodwill=900e6, paid=1500e6), tmp_path, None))
    c = ctx()
    proposals = agent.propose(c)
    assert not [
        k for k in rows_of(proposals) if k.split(".")[0] in ("organic", "cc") or k == "acquired.revenue"
    ]
    assert any("could not be read from SEC EDGAR" in n and "HTTP 403" in n for n in c.notes)
    flag = next(f for f in flags_of(proposals) if "includes an acquisition" in f)
    assert "could not be read" in flag


def test_no_deal_no_rows_no_flags(tmp_path: Path) -> None:
    proposals = HistoryAgent(Client(company(), tmp_path, "Organic innovation matters to us.")).propose(ctx())
    assert not rows_of(proposals)
    assert not [f for f in flags_of(proposals) if "acquisition" in f.lower() or "divestiture" in f.lower()]


def test_stated_organic_growth_wins_and_balances_use_the_acquired_balance() -> None:
    t = h.HistoryTable(fy_ends=["2024-12-31", "2025-12-31"])
    t.stocks = {"acquired.loans": {"2025-12-31": 100.0}}
    t.flows = {"organic.revenue_growth": {"2025-12-31": 0.07}, "acquired.revenue": {"2025-12-31": 50.0}}
    g, added, basis = h.organic(t, "loans", "2025-12-31", 330.0, 200.0) or (0, 0, "")
    assert (round(g, 6), added, basis) == (0.15, 100.0, "derived")
    assert h.organic(t, "revenue", "2025-12-31", 1150.0, 1000.0) == (0.07, 50.0, "stated")
    assert h.organic(t, "deposits", "2025-12-31", 500.0, 400.0) is None
