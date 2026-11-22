"""Industry modules matched per segment, and the fit check (made-up companies of different kinds)."""

from __future__ import annotations

from erw.services import company_measures as cm
from erw.services import industry_fit as fit


def seg_fact(member: str, value: float, year: int = 2025, axis: str = "segment") -> dict:
    slug = member.lower().replace(" ", "").replace("&", "")
    return {
        "line_item": f"co.segments.{axis}.revenues.acme.{slug}member",
        "line_label": member,
        "statement": "segments",
        "period": f"FY{year}",
        "value": value,
    }


def kpi_fact(label: str) -> dict:
    slug = label.lower().replace(" ", "_")
    return {
        "line_item": f"doc.segments.{slug}",
        "line_label": label,
        "statement": "segments",
        "period": "FY2025",
    }


def by_segment(result: fit.Fit) -> dict[str, str]:
    return {m.segment: m.module_id for m in result.modules}


def kinds(result: fit.Fit) -> set[str]:
    return {f["kind"] for f in result.flags}


def test_segments_come_from_the_companys_own_filing():
    facts = [
        seg_fact("Stores", 700, 2024),
        seg_fact("Stores", 800),
        seg_fact("Cloud Services", 200),
        seg_fact("Total", 1000),
        seg_fact("Corporate and Other", 5),
        seg_fact("Fresh Food", 300, axis="product"),  # products are used only when there is one segment
    ]
    segs = fit.segments_from_facts(facts)
    # the latest year, largest first; totals and "corporate and other" are not businesses
    assert [(s.name, s.revenue) for s in segs] == [("Stores", 800), ("Cloud Services", 200)]
    assert segs[0].share == 0.8


def test_segment_names_from_the_10k_wording_before_stage_3():
    text = "We have three reportable segments: Consumer Banking, Wealth Management and Insurance Services."
    assert [s.name for s in fit.segments_from_text(text)] == [
        "Consumer Banking",
        "Wealth Management",
        "Insurance Services",
    ]
    assert fit.segments_from_text("We operate in one segment.") == []


def test_a_company_with_several_businesses_gets_a_module_per_segment():
    # filed under a retail SIC code, but 60% of revenue is a bank-like business
    segs = fit.segments_from_facts([seg_fact("Consumer Banking", 600), seg_fact("Retail Stores", 400)])
    result = fit.fit(segs, sic="5311")
    assert by_segment(result) == {"Consumer Banking": "banks", "Retail Stores": "retail"}
    assert result.primary == "banks"  # the largest segment, not the SIC code
    assert "sic_disagrees" in kinds(result)
    assert any("40%" in f["text"] for f in result.flags)
    why = next(m for m in result.modules if m.segment == "Consumer Banking").why
    assert any("name says" in w and "bank" in w for w in why)


def test_a_stale_sic_code_is_flagged():
    # registered as a retailer long ago; its segments are software now
    segs = fit.segments_from_facts(
        [seg_fact("Subscription Software", 900), seg_fact("Platform Services", 100)]
    )
    result = fit.fit(segs, sic="5940")
    assert set(by_segment(result).values()) == {"software_saas"}
    assert "sic_disagrees" in kinds(result) and "out of date" in next(iter(result.flags))["text"]


def test_no_module_no_guess():
    segs = fit.segments_from_facts([seg_fact("Gold Mining", 900), seg_fact("Royalty Streams", 100)])
    result = fit.fit(segs, sic="1040")  # no module covers gold mining
    assert set(by_segment(result).values()) == {""}
    assert result.primary == "" and "no_module" in kinds(result)
    assert "only what the company reports" in result.flags[-1]["text"]


def test_one_business_and_only_a_sic_code():
    result = fit.fit([], sic="6021")  # no segments, no measures: the code decides
    (m,) = result.modules
    assert (m.segment, m.module_id) == ("", "banks") and "SIC code" in m.why[0]
    assert fit.fit([], sic="1040").modules[0].module_id == ""  # ... unless no module covers the code


def test_the_segments_description_and_measures_count():
    # names say nothing; the business section and the measures the company reports do
    segs = [
        fit.Segment("North America", 700, 0.7, source="filing"),
        fit.Segment("International", 300, 0.3, source="filing"),
    ]
    text = (
        "North America\nWe operate membership warehouses and e-commerce sites selling merchandise.\n\n"
        "International\nOur warehouses and stores outside North America sell grocery and merchandise.\n"
    )
    measures = cm.build([kpi_fact("Comparable sales"), kpi_fact("Store count")])
    result = fit.fit(segs, measures, sic="", business_text=text)
    assert by_segment(result) == {"North America": "retail", "International": "retail"}
    assert result.coverage["retail"]["reported"] >= 2
    assert result.flags == []


def test_fit_check_flags_a_pack_that_does_not_fit_and_uncovered_measures():
    # one business, SIC says software, but everything it reports is a bank's; plus a measure of its own
    measures = cm.build(
        [
            kpi_fact("Net interest margin"),
            kpi_fact("CET1 ratio"),
            kpi_fact("Efficiency ratio"),
            kpi_fact("Pallet turns"),
        ]
    )
    result = fit.fit([fit.Segment("Platform", 100, 1.0, source="filing")], measures, sic="7372")
    # the measures the company reports outweigh the code
    assert by_segment(result) == {"Platform": "banks"}
    assert {"sic_disagrees"} <= kinds(result)
    forced = fit.fit(
        [fit.Segment("Platform", 100, 1.0, source="filing")],
        measures,
        sic="7372",
        chosen=[{"segment": "Platform", "module_id": "software_saas", "chosen_by": "analyst"}],
    )
    assert by_segment(forced) == {"Platform": "software_saas"} and forced.modules[0].chosen_by == "analyst"
    assert "pack_may_not_fit" in kinds(forced)
    text = next(f["text"] for f in forced.flags if f["kind"] == "pack_may_not_fit")
    assert "Software" in text and "Banks" in text and "Net interest margin" in text


def test_measures_no_module_covers_are_listed_and_still_used():
    measures = cm.build([kpi_fact("Mine output"), kpi_fact("Comparable sales")])
    result = fit.fit([fit.Segment("Retail Stores", 100, 1.0, source="filing")], measures, sic="5311")
    assert [u["label"] for u in result.uncovered] == ["Mine output"]
    assert "uncovered_measures" in kinds(result)


def test_modules_for_a_payload():
    business = {
        "industry_fit": {
            "modules": [
                {"segment": "Consumer Banking", "module_id": "banks"},
                {"segment": "Retail Stores", "module_id": "retail"},
                {"segment": "Other", "module_id": ""},
            ]
        }
    }
    assert fit.modules_for(business) == ["banks", "retail"]
    assert fit.modules_for(business, "Retail Stores") == ["retail"]
    # before a per-segment list is accepted: the run's single industry
    assert fit.modules_for({"industry_pack_id": "banks"}) == ["banks"]
    assert fit.modules_for({"business_map": {"industry_sic": "5311 RETAIL"}}) == ["retail"]
    assert fit.modules_for({}) == []


def test_segment_lists_keep_an_and_inside_a_name():
    def names(text: str) -> list[str]:
        return [s.name for s in fit.segments_from_text(text)]

    assert names(
        "three reportable segments: Digital Media, Digital Experience and Publishing and Advertising."
    ) == [
        "Digital Media",
        "Digital Experience",
        "Publishing and Advertising",
    ]
    assert names("two reportable segments: Upstream, and Refining and Marketing.") == [
        "Upstream",
        "Refining and Marketing",
    ]
    assert names("Our operating segments are Stores and Cloud Services.") == ["Stores", "Cloud Services"]


def test_coverage_is_only_judged_once_measures_are_known():
    result = fit.fit([fit.Segment("Retail Stores", 100, 1.0, source="filing")], [], sic="5311")
    assert result.measures_known == 0 and result.flags == []
    known = fit.fit(
        [fit.Segment("Retail Stores", 100, 1.0, source="filing")],
        cm.build([kpi_fact("Comparable sales")]),
        sic="5311",
    )
    assert known.measures_known == 1 and known.coverage["retail"]["reported"] == 1


def test_one_everyday_word_in_a_name_does_not_decide():
    # "Production" alone is not an oil company; "Cloud" alone is not an internet platform
    for name in ("Production", "Cloud", "Office"):
        result = fit.fit(
            [
                fit.Segment(name, 100, 0.5, source="filing"),
                fit.Segment("Other Things", 100, 0.5, source="filing"),
            ]
        )
        assert by_segment(result)[name] == "", name
        assert "weak on its own" in " ".join(result.modules[0].why) or result.modules[0].why[0].startswith(
            "no module"
        )
    # ... but it counts with other evidence: a second word, or the description, or what the company reports
    assert by_segment(fit.fit([fit.Segment("Retail Stores", 1, 1.0)]))["Retail Stores"] == "retail"
    described = fit.Segment(
        "Production", 1, 1.0, description="Upstream exploration of crude oil and natural gas."
    )
    assert by_segment(fit.fit([described]))["Production"] == "oil_gas_ep"
    assert by_segment(fit.fit([fit.Segment("Consumer Banking", 1, 1.0)]))["Consumer Banking"] == "banks"


def test_modules_for_a_segment_the_fit_does_not_list():
    business = {
        "industry_pack_id": "retail",
        "industry_fit": {
            "modules": [
                {"segment": "Consumer Banking", "module_id": "banks"},
                {"segment": "Other", "module_id": ""},
            ]
        },
    }
    assert fit.modules_for(business, "consumer banking") == ["banks"]  # any case
    assert fit.modules_for(business, "Unlisted Segment") == []  # never the joined "banks+retail"
    assert fit.modules_for(business, "Other") == []
    assert all("+" not in i for i in fit.modules_for(business))
