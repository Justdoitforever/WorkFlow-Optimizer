# ruff: noqa: E501
"""The research-document reader on dissimilar companies (synthetic broker notes and call excerpts): NVDA
(semiconductors), ADBE (software), COST (retail), JPM (bank), XOM (oil & gas), a REIT and an insurer.

For each: the lines and KPIs that apply are recognised and nothing from another industry appears; every
value keeps its page and quote; reported actuals reconcile with the company's filing lines; a breakdown
adds up to its total or says what share it covers; and the driver ranking comes out sensible."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from erw.ingest import company_identity as ci
from erw.ingest import kpi_vocab as kv
from erw.ingest import line_match as lm
from erw.ingest import research_extract as rx
from erw.ingest.pdf_pages import read_text

PERIODS = ("FY24A", "FY25E", "FY26E")


def table(title: str, rows: list[tuple[str, tuple[str, ...]]]) -> list[str]:
    out = [f"{title:<36}" + "".join(f"{p:>12}" for p in PERIODS)]
    out += [f"{label:<36}" + "".join(f"{v:>12}" for v in vals) for label, vals in rows]
    return [*out, "Source: company reports, broker estimates", ""]


@dataclass
class Case:
    ticker: str
    name: str
    sic: str
    members: tuple[str, ...]
    rows: list[tuple[str, tuple[str, ...]]]
    expect: dict[str, str]  # metric -> unit
    forbidden: set[str]
    filed: dict[str, float]  # filing line label -> FY2024 value (reconciliation)
    breakdown: str = ""  # adds_up | partial | ""
    risk: str = ""
    extra_tables: list[tuple[str, list[tuple[str, tuple[str, ...]]]]] = field(default_factory=list)
    former: tuple[str, ...] = ()  # former registrant names (SEC submissions)

    def identity(self) -> ci.CompanyIdentity:
        return ci.CompanyIdentity(
            name=self.name, ticker=self.ticker, sic=self.sic, members=self.members, former_names=self.former
        )

    def note(self) -> str:
        lines = [
            "Example Securities Equity Research",
            f"{self.name} ({self.ticker})  12 September 2026",
            "Rating: Overweight. We raise our PT to $120 from $110, based on 20x CY27E EPS.",
            self.risk,
            "",
            *table("Key estimates ($m)", self.rows),
        ]
        for title, rows in self.extra_tables:
            lines += table(title, rows)
        return "\n".join(lines)


CASES = [
    Case(
        "NVDA",
        "NVIDIA CORP",
        "3674",
        ("Data Center", "Gaming", "Professional Visualization", "Automotive"),
        [
            ("Data Center", ("115,186", "180,000", "240,000")),
            ("Gaming", ("11,350", "13,000", "14,500")),
            ("Professional Visualization", ("1,878", "2,200", "2,500")),
            ("Automotive", ("1,694", "2,300", "3,000")),
            ("Revenue", ("130,108", "197,500", "260,000")),
            ("Gross margin (%)", ("75.0", "71.5", "72.0")),
            ("EPS", ("2.99", "4.50", "6.10")),
            ("Share price", ("140.0", "140.0", "140.0")),
        ],
        {
            "seg.data_center": "usd_m",
            "seg.gaming": "usd_m",
            "seg.professional_visualization": "usd_m",
            "seg.automotive": "usd_m",
            "revenue": "usd_m",
            "gross_margin": "pct",
            "eps": "usd",
        },
        {"kpi.arr", "kpi.comparable_sales", "kpi.net_interest_margin"},
        {"Data Center: Revenue": 115186.0, "Revenue": 130108.0},
        breakdown="adds_up",
        risk="Key risks include a slowdown in Data Center spending by hyperscalers.",
    ),
    Case(
        "ADBE",
        "ADOBE INC.",
        "7372",
        ("Digital Media", "Digital Experience", "Publishing and Advertising"),
        [
            ("Digital Media", ("15,860", "17,400", "18,900")),
            ("Digital Experience", ("5,370", "5,800", "6,250")),
            ("Publishing & Advertising", ("275", "260", "250")),
            ("Total revenue", ("21,505", "23,460", "25,400")),
            ("Total Adobe ARR", ("17,330", "19,200", "21,000")),
            ("RPO", ("19,960", "22,100", "24,000")),
            ("Non-GAAP EPS", ("18.42", "20.80", "23.10")),
        ],
        {
            "seg.digital_media": "usd_m",
            "seg.digital_experience": "usd_m",
            "seg.publishing_advertising": "usd_m",
            "revenue": "usd_m",
            "kpi.arr": "usd_m",
            "kpi.rpo": "usd_m",
            "eps": "usd",
        },
        {"kpi.comparable_sales", "fin.deposits", "kpi.production"},
        {"Digital Media: Revenue": 15860.0, "Revenue": 21505.0},
        breakdown="adds_up",
        risk="Downside risks include AI disruption of Digital Media seat growth.",
    ),
    Case(
        "COST",
        "COSTCO WHOLESALE CORP /NEW",
        "5331",
        ("United States", "Canada", "Other International"),
        [
            ("United States", ("185,000", "199,000", "212,000")),
            ("Canada", ("34,000", "36,500", "39,000")),
            ("Other International", ("30,600", "33,500", "36,000")),
            ("Membership fees", ("4,828", "5,300", "5,700")),
            ("Total revenue", ("254,428", "274,300", "292,700")),
            ("Comparable sales (%)", ("5.1", "6.0", "5.5")),
            ("Warehouses", ("890", "914", "940")),
            ("Paid members (mn)", ("76.2", "80.5", "84.0")),
            ("EPS", ("16.56", "18.10", "19.80")),
        ],
        {
            "seg.united_state": "usd_m",
            "seg.canada": "usd_m",
            "seg.other_international": "usd_m",
            "kpi.membership_fee_income": "usd_m",
            "revenue": "usd_m",
            "kpi.comparable_sales": "pct",
            "kpi.store_count": "count",
            "kpi.paid_members": "count",
            "eps": "usd",
        },
        {"kpi.arr", "kpi.net_interest_margin", "kpi.combined_ratio"},
        {"United States: Revenue": 185000.0, "Revenue": 254428.0},
        breakdown="partial",  # net sales by country; membership fees are the rest of revenue
        risk="Key risks include slower comparable sales and lower membership renewal.",
    ),
    Case(
        "JPM",
        "JPMORGAN CHASE & CO",
        "6021",
        ("Consumer & Community Banking", "Commercial & Investment Bank", "Asset & Wealth Management"),
        [
            ("Net interest income", ("92,583", "94,500", "96,000")),
            ("Noninterest revenue", ("85,000", "88,000", "91,000")),
            ("Total net revenue", ("177,583", "182,500", "187,000")),
            ("Provision for credit losses", ("10,678", "12,000", "12,500")),
            ("Net interest margin (%)", ("2.69", "2.60", "2.58")),
            ("CET1 ratio (%)", ("15.7", "15.5", "15.2")),
            ("Average deposits", ("2,380,000", "2,450,000", "2,520,000")),
            ("EPS", ("19.75", "20.10", "21.40")),
        ],
        {
            "fin.net_interest_income": "usd_m",
            "fin.noninterest_revenue": "usd_m",
            "revenue": "usd_m",
            "kpi.provisions": "usd_m",
            "kpi.net_interest_margin": "pct",
            "kpi.cet1_ratio": "pct",
            "fin.deposits": "usd_m",
            "eps": "usd",
        },
        {"kpi.arr", "kpi.comparable_sales", "kpi.store_count", "kpi.production"},
        {"Revenue": 177583.0, "Net interest income": 92583.0},
        risk="Key risks include lower rates compressing net interest income and higher credit costs.",
        extra_tables=[
            (
                "Net revenue by segment ($m)",
                [
                    ("Consumer & Community Banking", ("71,500", "73,000", "75,000")),
                    ("Commercial & Investment Bank", ("70,100", "72,000", "74,000")),
                    ("Asset & Wealth Management", ("21,600", "23,000", "24,500")),
                    ("Total net revenue", ("177,583", "182,500", "187,000")),
                ],
            )
        ],
        breakdown="partial",  # Corporate is the rest
    ),
    Case(
        "XOM",
        "EXXON MOBIL CORP",
        "2911",
        ("Upstream", "Energy Products", "Chemical Products", "Specialty Products"),
        [
            ("Upstream", ("25,000", "24,000", "26,000")),
            ("Energy Products", ("4,000", "4,500", "5,000")),
            ("Chemical Products", ("2,600", "2,800", "3,100")),
            ("Specialty Products", ("2,900", "3,000", "3,100")),
            ("Net income", ("33,680", "33,000", "35,500")),
            ("Production (kboe/d)", ("4,333", "4,700", "4,900")),
            ("Realized liquids price ($/bbl)", ("74.5", "68.0", "70.0")),
            ("EPS", ("7.84", "7.70", "8.40")),
        ],
        {
            "seg.upstream": "usd_m",
            "seg.energy_product": "usd_m",
            "seg.chemical_product": "usd_m",
            "seg.specialty_product": "usd_m",
            "net_income": "usd_m",
            "kpi.production": "count",
            "kpi.realized_price": "usd",
            "eps": "usd",
        },
        {"kpi.arr", "kpi.comparable_sales", "fin.deposits"},
        {"Upstream: Net income": 25000.0},
        breakdown="over",  # segments earn more than the group: corporate & financing costs are negative
        risk="Key risks include lower oil prices and weaker refining margins.",
    ),
    Case(
        "PLD",
        "PROLOGIS, INC.",
        "6798",
        (),
        [
            ("Revenue", ("8,200", "8,800", "9,400")),
            ("Core FFO per share", ("5.56", "5.85", "6.20")),
            ("AFFO", ("4,700", "5,000", "5,350")),
            ("Occupancy (%)", ("95.8", "95.5", "96.0")),
            ("Same-store NOI growth (%)", ("6.0", "4.5", "4.8")),
            ("EPS", ("3.98", "3.60", "3.90")),
        ],
        {
            "revenue": "usd_m",
            "kpi.ffo_per_share": "usd",
            "kpi.affo": "usd_m",
            "kpi.occupancy": "pct",
            "kpi.same_property_noi_growth": "pct",
            "eps": "usd",
        },
        {"kpi.arr", "kpi.comparable_sales", "kpi.net_interest_margin"},
        {"Revenue": 8200.0},
        risk="Key risks include lower occupancy and slower rent growth.",
    ),
    Case(
        "TRV",
        "TRAVELERS COMPANIES, INC.",
        "6331",
        (),
        [
            ("Net premiums written", ("42,000", "44,500", "46,800")),
            ("Combined ratio (%)", ("93.2", "92.5", "92.0")),
            ("Catastrophe losses", ("3,800", "3,500", "3,600")),
            ("Net investment income", ("3,500", "3,750", "3,900")),
            ("Book value per share", ("120.5", "131.0", "142.0")),
            ("EPS", ("21.47", "22.80", "24.10")),
        ],
        {
            "kpi.premiums_written": "usd_m",
            "kpi.combined_ratio": "pct",
            "kpi.catastrophe_losses": "usd_m",
            "fin.net_investment_income": "usd_m",
            "fin.book_value_per_share": "usd",
            "eps": "usd",
        },
        {"kpi.arr", "kpi.comparable_sales", "kpi.store_count", "fin.net_interest_income"},
        {},
        risk="Key risks include a rise in catastrophe losses and softer pricing.",
    ),
    # search & advertising: SIC 7370, segments from the 10-K, ad-auction measures
    Case(
        "GOOGL",
        "ALPHABET INC.",
        "7370",
        ("Google Services", "Google Cloud", "Other Bets"),
        [
            ("Google Services", ("304,930", "335,000", "366,000")),
            ("Google Cloud", ("43,229", "58,000", "76,000")),
            ("Other Bets", ("1,648", "1,700", "1,900")),
            ("Total revenue", ("350,018", "394,900", "444,100")),
            ("Paid clicks (%)", ("5.0", "6.0", "5.5")),
            ("Cost-per-click (%)", ("7.0", "4.0", "4.5")),
            ("Traffic acquisition costs", ("55,000", "59,500", "64,000")),
            ("Cloud backlog", ("106,000", "155,000", "200,000")),
            ("EPS", ("8.04", "10.20", "11.40")),
        ],
        {
            "seg.google_service": "usd_m",
            "seg.google_cloud": "usd_m",
            "seg.other_bet": "usd_m",
            "revenue": "usd_m",
            "kpi.paid_clicks": "pct",
            "kpi.cost_per_click": "pct",
            "kpi.traffic_acquisition_costs": "usd_m",
            "kpi.backlog": "usd_m",
            "eps": "usd",
        },
        {"kpi.arr", "kpi.net_revenue_retention", "kpi.comparable_sales", "fin.deposits"},
        {"Google Cloud: Revenue": 43229.0, "Revenue": 350018.0},
        breakdown="adds_up",  # hedging gains are the 0.06% left over
        risk="Key risks include AI answers cannibalising paid clicks and slower Google Cloud growth.",
    ),
    # social media: SIC 7370, users x ARPU, impressions x price per ad; a former name in the labels
    Case(
        "META",
        "META PLATFORMS, INC.",
        "7370",
        ("Family of Apps", "Reality Labs"),
        [
            ("Facebook Family of Apps", ("162,355", "196,000", "228,000")),
            ("Reality Labs", ("2,146", "2,300", "2,600")),
            ("Revenue", ("164,501", "198,300", "230,600")),
            ("Daily active people (bn)", ("3.35", "3.50", "3.62")),
            ("Average revenue per person ($)", ("49.63", "57.40", "64.10")),
            ("Ad impressions (%)", ("11.0", "10.0", "8.0")),
            ("Average price per ad (%)", ("10.0", "9.0", "7.0")),
            ("EPS", ("23.86", "27.90", "30.50")),
        ],
        {
            "seg.family_app": "usd_m",
            "seg.reality_lab": "usd_m",
            "revenue": "usd_m",
            "kpi.dau": "count",
            "kpi.arpu": "usd",
            "kpi.ad_impressions": "pct",
            "kpi.price_per_ad": "pct",
            "eps": "usd",
        },
        {"kpi.arr", "kpi.comparable_sales", "kpi.combined_ratio", "seg.cloud"},
        {"Family of Apps: Revenue": 162355.0, "Revenue": 164501.0},
        breakdown="adds_up",
        risk="Key risks include slower ad impressions growth and Reality Labs losses.",
        former=("FACEBOOK INC",),
    ),
]
IDS = [c.ticker for c in CASES]


def extract(case: Case) -> rx.Extraction:
    return rx.extract(read_text(case.note()).pages, f"{case.ticker}.txt", identity=case.identity())


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_the_lines_that_apply_and_nothing_else(case):
    ex = extract(case)
    assert ex.doc_type == "broker_report" and ex.scope == "company"
    got = {v.metric: v.unit for v in ex.values}
    for metric, unit in case.expect.items():
        assert metric in got, (metric, sorted(got))
        assert got[metric] == unit, (metric, got[metric])
    assert not case.forbidden & set(got)
    industry = kv.industry_of({"business_map": {"industry_sic": case.sic}})
    for metric in got:
        base = metric.removesuffix("_growth")
        assert kv.applies(base, industry, brokers=1).applies, (metric, industry)
    # the market price row is listed as unmatched, not made into a line
    assert not any(v.label.lower().startswith("share price") for v in ex.values)


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_every_value_keeps_its_page_and_quote(case):
    ex = extract(case)
    assert ex.values
    for v in ex.values:
        assert v.page >= 1 and v.quote and v.label.split()[0] in v.quote
        assert v.layer in ("filing", "template", "standard", "vocabulary", "generic")
    layers = {v.metric: v.layer for v in ex.values}
    for m in case.members:  # the company's own segments are recognised from its filing
        with rx.using(case.identity()):
            assert layers.get("seg." + rx.segment_slug(m)) == "filing", m


@pytest.mark.parametrize("case", [c for c in CASES if c.filed], ids=[c.ticker for c in CASES if c.filed])
def test_reported_actuals_reconcile_with_the_filing(case):
    ex = extract(case)
    facts = []
    for label, value in case.filed.items():
        if label == "Revenue":
            item = "revenue"
        elif ":" in label:
            item = "co.segments.segment.x." + rx.slug(label)
        else:
            item = "co.income." + rx.slug(label)
        facts.append(
            {
                "line_item": item,
                "line_label": label,
                "statement": "segments" if ":" in label else "income",
                "period": "FY 2024-01-01..2024-12-31",
                "value": value,
                "unit": "USD",
                "scale": 1_000_000,
            }
        )
    from dataclasses import asdict

    with rx.using(case.identity()):
        matches = lm.match([asdict(v) for v in ex.values], lm.filing_lines(facts))
    assert len(matches) == len(case.filed), [(m.metric, m.line_label) for m in matches]
    assert all(m.reconciles is True for m in matches), [(m.metric, m.compared) for m in matches]


@pytest.mark.parametrize(
    "case", [c for c in CASES if c.breakdown], ids=[c.ticker for c in CASES if c.breakdown]
)
def test_breakdowns_add_up_or_say_their_share(case):
    ex = extract(case)
    checks = [c for c in ex.checks if c["period"] == "FY2024"]
    assert checks, ex.checks
    assert {c["status"] for c in checks} == {case.breakdown}
    for c in checks:
        assert c["share"] == pytest.approx(c["sum"] / c["total"], abs=1e-4)
        if c["status"] == "partial":
            assert 0.5 < c["share"] < 1
    assert any("segment lines" in n for n in ex.notes)


def test_jpm_segments_compare_with_total_net_revenue():
    ex = extract(next(c for c in CASES if c.ticker == "JPM"))
    c = next(c for c in ex.checks if c["period"] == "FY2024")
    assert c["total_metric"] == "revenue" and c["share"] == pytest.approx(163200 / 177583, abs=1e-4)


def test_xom_segment_earnings_compare_with_net_income():
    ex = extract(next(c for c in CASES if c.ticker == "XOM"))
    c = next(c for c in ex.checks if c["period"] == "FY2024")
    assert c["total_metric"] == "net_income"


def test_transcripts_for_dissimilar_companies():
    def statements(case: Case, text: str) -> dict[str, Any]:
        call = (
            f"{case.name} Q3 2026 Earnings Call\nCompany Participants\nOperator: Welcome to the call.\n{text}"
        )
        ex = rx.extract(read_text(call).pages, "call.txt", identity=case.identity())
        return {s.metric: s for s in ex.statements}

    by = {c.ticker: c for c in CASES}
    cost = statements(
        by["COST"], "Comparable sales were 6.4% in the quarter. Paid members reached 81.0 million."
    )
    assert cost["kpi.comparable_sales"].value == pytest.approx(0.064)
    assert cost["kpi.paid_members"].value == pytest.approx(81_000_000)
    jpm = statements(by["JPM"], "Net interest income was $23.5 billion. The CET1 ratio was 15.4%.")
    assert jpm["fin.net_interest_income"].value == 23500
    assert jpm["kpi.cet1_ratio"].value == pytest.approx(0.154)
    nvda = statements(
        by["NVDA"], "Revenue for Data Center was $51.2 billion. Gaming revenue was $4.3 billion."
    )
    assert nvda["seg.data_center"].value == 51200 and nvda["seg.gaming"].value == 4300
    assert not any(k.startswith("kpi.") for k in nvda)
    meta = statements(
        by["META"],
        "Daily active people was 3.43 billion on average for September. Ad impressions increased 14%.",
    )
    assert meta["kpi.dau"].value == pytest.approx(3.43e9) and meta["kpi.dau"].unit == "count"
    assert meta["kpi.ad_impressions_growth"].value == pytest.approx(0.14)
    googl = statements(by["GOOGL"], "Paid clicks increased 7%. Google Cloud revenue was $15.2 billion.")
    assert googl["kpi.paid_clicks_growth"].value == pytest.approx(0.07)
    assert googl["seg.google_cloud"].value == 15200


def test_driver_ranking_is_sensible_for_a_segment_company(tmp_path, monkeypatch):
    """NVDA-like: Data Center (88% of revenue, modelled, named in the risks) outranks Automotive."""
    from erw.agents.base import AgentContext
    from erw.agents.stage4_forecast import ForecastAgent
    from erw.domain.models import StageId, StageInput
    from erw.engine.forecast import recalc
    from erw.services import driver_rank as svc
    from erw.services import research_docs as docs
    from erw.services.approvals import set_path

    case = next(c for c in CASES if c.ticker == "NVDA")
    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    docs.add_document("r", "nvda.txt", case.note().encode(), identity=case.identity())
    years = (2021, 2022, 2023, 2024)
    segs = {
        "datacenter": ("Data Center", (15000, 47500, 98000, 115186)),
        "gaming": ("Gaming", (9000, 10400, 10900, 11350)),
        "pv": ("Professional Visualization", (1500, 1550, 1700, 1878)),
        "auto": ("Automotive", (900, 1090, 1300, 1694)),
    }
    facts: list[dict[str, Any]] = []

    def f(item: str, vals: dict[int, float], **extra: Any) -> None:
        facts.extend(
            {
                "line_item": item,
                "period": f"FY {y}-01-01..{y}-12-31",
                "value": v,
                "unit": "USD",
                "scale": 1_000_000,
                "status": "approved",
                **extra,
            }
            for y, v in vals.items()
        )

    rev = {y: sum(s[1][i] for s in segs.values()) for i, y in enumerate(years)}
    f("revenue", rev)
    f("gross_profit", {y: v * 0.72 for y, v in rev.items()})
    f("operating_income", {y: v * 0.55 for y, v in rev.items()})
    f("net_income", {y: v * 0.48 for y, v in rev.items()})
    f("diluted_shares", {y: 24_500.0 for y in years}, unit="shares")
    for y in years:
        for item, v in (("cash", 40000.0), ("equity", 80000.0), ("debt", 8000.0)):
            facts.append(
                {
                    "line_item": item,
                    "period": f"at {y}-12-31",
                    "value": v,
                    "unit": "USD",
                    "scale": 1_000_000,
                    "status": "approved",
                }
            )
    for k, (label, vals) in segs.items():
        f(
            f"co.segments.product.revenues.nvda.{k}",
            dict(zip(years, vals, strict=True)),
            statement="segments",
            line_label=label,
            parent="co.segments.product.revenues",
            style="item",
        )
    ctx = AgentContext(
        run_id="", stage=StageId.FORECAST, input=StageInput(inherited={"history": {"facts": facts}})
    )
    payload: dict[str, Any] = {}
    for p in ForecastAgent().propose(ctx):
        payload = set_path(payload, p.target_path, p.proposed_value)
    res = svc.rank("r", recalc(payload), industry="semis_accelerated_compute")
    order = [c["key"] for c in res["candidates"]]
    assert order.index("seg.data_center") < order.index("seg.automotive")
    assert order.index("seg.data_center") < order.index("seg.professional_visualization")
    dc = next(c for c in res["candidates"] if c["key"] == "seg.data_center")
    assert dc["evidence"]["mentions"] and len(dc["evidence"]["brokers"]) == 1
    assert dc["evidence"]["share"] > 0.8 and dc["evidence"]["sensitivity"]["delta"] > 0
    assert "eps" not in order
