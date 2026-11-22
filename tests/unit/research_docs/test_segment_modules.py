# ruff: noqa: E501
"""The reader uses the industry match per segment from Stage 2 (``industry_fit``): a company whose
segments are in different industries gets each segment's measures; a segment (or company) no module fits
is read exactly as before, from the SEC SIC code's template."""

from __future__ import annotations

import re

from erw.ingest import company_identity as ci
from erw.ingest import kpi_templates as kt
from erw.ingest import research_extract as rx
from erw.ingest.pdf_pages import read_text
from erw.services import company_context as cc
from erw.services import industry_fit

PERIODS = ("FY24A", "FY25E", "FY26E")


def note(name: str, ticker: str, rows: list[tuple[str, tuple[str, ...]]]) -> str:
    lines = [
        "Example Securities Equity Research",
        f"{name} ({ticker})  12 September 2026",
        "Rating: Overweight. We raise our PT to $120 from $110, based on 20x CY27E EPS.",
        "",
        f"{'Key estimates':<36}" + "".join(f"{p:>12}" for p in PERIODS),
    ]
    lines += [f"{label:<36}" + "".join(f"{v:>12}" for v in vals) for label, vals in rows]
    return "\n".join([*lines, "Source: company reports, broker estimates", ""])


def read(text: str, ident: ci.CompanyIdentity) -> rx.Extraction:
    return rx.extract(read_text(text).pages, "example_note.txt", identity=ident)


# a retailer (SIC 5961) whose second segment sells advertising
RETAIL_ADS = ci.CompanyIdentity(
    name="Example Commerce Inc",
    ticker="EXCM",
    sic="5961",
    members=("Online Stores", "Advertising Services"),
)
RETAIL_ADS_FIT = [("Online Stores", "retail"), ("Advertising Services", "internet_platforms")]
RETAIL_ADS_ROWS = [
    ("Revenue", ("500,000", "550,000", "600,000")),
    ("Comparable sales (%)", ("5.0", "4.5", "4.0")),
    ("Paid clicks (%)", ("12.0", "10.0", "9.0")),
    ("Traffic acquisition costs", ("4,000", "4,400", "4,800")),
    ("EPS ($)", ("2.10", "2.40", "2.70")),
]


def layers(ex: rx.Extraction) -> dict[str, str]:
    return {v.metric: v.layer for v in ex.values}


def test_each_segments_industry_measures_are_template_lines():
    ex = read(note("Example Commerce", "EXCM", RETAIL_ADS_ROWS), RETAIL_ADS.with_modules(RETAIL_ADS_FIT))
    got = layers(ex)
    assert got["kpi.comparable_sales"] == "template"  # retail segment
    assert got["kpi.paid_clicks"] == "template"  # advertising segment
    assert got["kpi.traffic_acquisition_costs"] == "template"
    assert {v.metric: v.unit for v in ex.values}["kpi.traffic_acquisition_costs"] == "usd_m"
    assert ex.industry == "retail+internet_platforms"


def test_without_a_fit_the_reader_is_unchanged():
    """No accepted fit: the SIC template alone, the same values as before (the ad measures are known to
    the vocabulary only)."""
    plain = read(note("Example Commerce", "EXCM", RETAIL_ADS_ROWS), RETAIL_ADS)
    assert plain.industry == "retail"
    assert layers(plain)["kpi.comparable_sales"] == "template"
    assert layers(plain)["kpi.paid_clicks"] != "template"
    # a fit that only repeats the SIC industry changes nothing
    same = read(note("Example Commerce", "EXCM", RETAIL_ADS_ROWS), RETAIL_ADS.with_modules([("", "retail")]))
    assert [(v.metric, v.period, v.value, v.unit, v.layer) for v in same.values] == [
        (v.metric, v.period, v.value, v.unit, v.layer) for v in plain.values
    ]


def test_a_segment_no_module_fits_keeps_the_sic_template():
    ident = RETAIL_ADS.with_modules([("Advertising Services", "internet_platforms")])
    with rx.using(ident):
        ids = [t.id for t in rx.company_templates("Comparable sales")]
    assert ids == ["internet_platforms", "retail"]  # the SIC template stays as the fallback


def test_the_segment_a_label_names_is_tried_first():
    """A bank with an insurance arm: "NII" is net interest income for the bank, but a row that names the
    insurance segment is read with the insurer's template first."""
    ident = ci.CompanyIdentity(
        name="Example Financial Corp",
        ticker="EXFC",
        sic="6022",
        members=("Consumer Banking", "Insurance Solutions"),
    ).with_modules([("Consumer Banking", "banks"), ("Insurance Solutions", "insurance")])
    with rx.using(ident):
        assert [t.id for t in rx.company_templates("NII")] == ["banks", "insurance"]
        assert [t.id for t in rx.company_templates("Insurance Solutions NII")][0] == "insurance"
        assert rx.metric_of("NII")[0] == "fin.net_interest_income"
        assert rx.metric_of("Combined ratio (%)")[0] == "kpi.combined_ratio"


def test_the_largest_segment_decides_a_shared_wording():
    """The same word in two modules ("members": paid members for a retailer, policies for an insurer)
    takes the meaning of the company's largest segment."""
    business = {
        "industry_fit": {
            "modules": [
                {"segment": "Insurance", "module_id": "insurance", "revenue_share": 0.2},
                {"segment": "Warehouse Clubs", "module_id": "retail", "revenue_share": 0.8},
            ]
        }
    }
    pairs = cc.modules_from_business(business)
    assert pairs == [("Warehouse Clubs", "retail"), ("Insurance", "insurance")]
    ident = ci.CompanyIdentity(name="Example Clubs", ticker="EXCL", members=("Warehouse Clubs", "Insurance"))
    with rx.using(ident.with_modules(pairs)):
        tpl = rx.current_template("Members")
        assert tpl is not None and tpl.match("Members") is not None
        assert tpl.match("Members").key == "kpi.paid_members"


def test_modules_come_from_the_stage2_payload():
    business = {
        "industry_sic": "5961 Retail-Catalog & Mail-Order Houses",
        "industry_fit": {
            "modules": [
                {"segment": "Online Stores", "module_id": "retail", "revenue_share": 0.7},
                {"segment": "Advertising Services", "module_id": "internet_platforms", "revenue_share": 0.1},
                {"segment": "Other", "module_id": "", "revenue_share": 0.2},
            ]
        },
    }
    parts = {"run": {"title": "Example Commerce", "ticker": "EXCM"}, "business": business}
    ident = cc.identity_from_payloads(parts, sec=False)
    assert ident.module_ids() == ("retail", "internet_platforms")
    assert ident.module_ids("advertising services") == ("internet_platforms",)
    assert ident.module_ids("Other") == ()


def test_no_fit_falls_back_to_the_stage2_industry():
    assert cc.modules_from_business({"industry_pack_id": "banks"}) == [("", "banks")]
    assert cc.modules_from_business({}) == []
    assert cc.modules_from_business(None) == []


def test_a_fit_worked_out_by_industry_fit_reaches_the_reader():
    segs = [
        industry_fit.Segment(
            "Retail Stores", revenue=400.0, share=0.8, description="retail stores and e-commerce"
        ),
        industry_fit.Segment(
            "Advertising", revenue=100.0, share=0.2, description="advertising and search ads"
        ),
    ]
    result = industry_fit.fit(segs, sic="5961")
    business = {"industry_fit": result.to_dict()}
    pairs = cc.modules_from_business(business)
    assert ("Advertising", "internet_platforms") in pairs, pairs
    ident = ci.CompanyIdentity(
        name="Example Commerce", ticker="EXCM", sic="5961", members=("Retail Stores", "Advertising")
    )
    ex = read(note("Example Commerce", "EXCM", RETAIL_ADS_ROWS), ident.with_modules(pairs))
    assert layers(ex)["kpi.paid_clicks"] == "template"


def test_modules_are_stored_with_the_identity():
    ident = RETAIL_ADS.with_modules(RETAIL_ADS_FIT)
    back = ci.CompanyIdentity.from_dict(ident.to_dict())
    assert back == ident and back.modules == tuple(RETAIL_ADS_FIT)
    # a document stored before this change has no modules: read as before
    old = RETAIL_ADS.to_dict()
    old.pop("modules")
    assert ci.CompanyIdentity.from_dict(old).modules == ()
    # members and measures survive with_members / with_measures
    assert ident.with_members(["Online Stores"]).modules == ident.modules
    assert ident.with_measures(["kpi.dau"]).modules == ident.modules
    merged = ci.merge(ident, ci.CompanyIdentity(name="Example Commerce Inc", sic="5961"))
    assert merged.modules == ident.modules


def test_combined_templates_keep_the_first_key():
    banks, ins = kt.template_by_id("banks"), kt.template_by_id("insurance")
    assert banks is not None and ins is not None
    both = kt.combine([banks, ins])
    assert both is not None and both.id == "banks+insurance"
    assert both.match("NII").key == "fin.net_interest_income"
    assert kt.combine([ins, banks]).match("NII").key == "fin.net_investment_income"
    assert both.match("Combined ratio") is not None  # an insurer's measure, matched with its own pattern
    assert kt.combine([banks]) is banks and kt.combine([]) is None


def test_wordings_with_symbols_and_prefixes_find_their_own_measure():
    oil = kt.template_by_id("oil_gas_ep")
    saas = kt.template_by_id("software_saas")
    reits = kt.template_by_id("reits")
    assert oil is not None and saas is not None and reits is not None
    assert oil.match("E&P").key == "seg.upstream"
    assert saas.match("Customers >$100K").key == "kpi.customers"
    # a printed wording beats one reached by dropping a prefix: "Adjusted FFO" is AFFO
    assert reits.match("Adjusted FFO").key == "kpi.affo"
    assert reits.match("Adj. FFO per share") is None or reits.match("Adj. FFO per share").key != "kpi.ffo"
    assert reits.match("Total FFO").key == "kpi.ffo"


def test_an_analysts_question_is_not_a_reported_figure():
    ident = ci.CompanyIdentity(name="Example Software Inc", ticker="EXSW", sic="7372")
    with rx.using(ident):
        assert rx.general_kpis("And net new ARR was down 36% versus last year, right?", "Q3 FY2026", 7) == []
        got = rx.general_kpis("Net new ARR was down 36% versus last year.", "Q3 FY2026", 7)
    assert [(s.metric, s.value, s.unit) for s in got] == [("kpi.net_new_arr_growth", -0.36, "pct")]


def test_ratings_keys_and_survey_instructions_are_not_talking_points():
    text = "\n".join(
        [
            "Key risks include slower seat growth and pricing pressure from new entrants.",
            "Key risks: OW = Overweight, EW = Equal-weight, UW = Underweight.",
            "Relative to YOUR current earnings forecast, do you see downside risks?",
        ]
    )
    pts = rx._points(read_text(text).pages, re.compile(r"$^"), sector=False)
    assert [p["text"] for p in pts] == [
        "Key risks include slower seat growth and pricing pressure from new entrants."
    ]


def test_a_period_in_front_of_a_measure_is_not_part_of_its_name():
    ident = ci.CompanyIdentity(name="Example Software Inc", ticker="EXSW", sic="7372")
    with rx.using(ident):
        cases = {
            "In the quarter RPO grew 8% year over year.": "kpi.rpo_growth",
            "This quarter net new ARR was $480 million.": "kpi.net_new_arr",
            "For the full year, paid seats grew 11%.": "kpi.paid_seats_growth",
        }
        for sentence, key in cases.items():
            got = [s.metric for s in rx.general_kpis(sentence, "Q3 FY2026", 1)]
            assert got == [key], (sentence, got)
