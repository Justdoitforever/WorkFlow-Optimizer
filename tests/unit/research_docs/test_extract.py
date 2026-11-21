# ruff: noqa: E501
"""Uploaded research documents: table, view and transcript extraction (synthetic snippets only)."""

from __future__ import annotations

from erw.ingest import research_extract as rx
from erw.ingest.pdf_pages import Page, Row, Word, group_rows, read_text, scrub


def W(x: float, text: str, y: float = 0.0, h: float = 10.0) -> Word:  # noqa: N802
    return Word(x, x + 6 * len(text), y, h, text)


def page_of(lines: list[list[tuple[float, str]]], no: int = 4) -> Page:
    rows = [Row(i * 14.0, [W(x, t, i * 14.0) for x, t in ln]) for i, ln in enumerate(lines)]
    return Page(no, rows, False, 900.0)


def test_numbers_and_periods():
    assert rx.parse_num("1,941").value == 1941
    assert abs(rx.parse_num("+13.0%").value - 0.13) < 1e-9
    assert rx.parse_num("(0.9%)").value < 0
    n = rx.parse_num("6,800-6,850")
    assert (n.low, n.high, n.value) == (6800, 6850, 6825)
    assert rx.parse_num("$26,576-626").high == 26626  # shorthand range
    assert rx.parse_num("14.60/0").pct  # OCR "%" as "0/0"
    assert rx.parse_num("8x").mult
    assert rx.parse_period("4Q26E").key == "Q4 FY2026"
    assert rx.parse_period("FY27E").estimate is True
    assert rx.parse_period("11/25").key == "FY2025"
    assert rx.parse_period("Q4:26E").key == "Q4 FY2026"
    assert rx.parse_period("CY28E").calendar
    assert rx.parse_period("Revenue") is None


def test_metric_names():
    assert rx.metric_of("Total Revenue")[0] == "revenue"
    assert rx.metric_of("Non-GAAP EPS") == ("eps", "non_gaap")
    assert rx.metric_of("Non-GAAP OM (%)")[0] == "operating_margin"
    assert rx.metric_of("Incremental Total ARR")[0] == "kpi.net_new_arr"
    assert rx.metric_of("EBIT Growth Y/Y")[0] == "operating_income_growth"
    assert rx.metric_of("Widgets Pros subscription revenue")[0] == "seg.widget_professional"
    assert rx.segment_slug("Widgets Pros and Consumer") == rx.segment_slug("widgets professional & consumers")


def test_estimate_table_with_roles_and_a_missing_heading():
    # periods over groups of columns; the sub-heading of the third column (consensus) is missing,
    # as when OCR drops it: that column is skipped instead of being given a neighbour's role
    p = page_of(
        [
            [(100, "Figure 2: Estimate Revisions")],
            [(100, "In $mn except EPS")],
            [(400, "4Q26E"), (700, "FY26E")],
            [(345, "Old"), (745, "Old")],
            [(250, "XYZe"), (340, "estimates"), (520, "guidance"), (650, "XYZe"), (740, "estimates")],
            [
                (20, "Widget Pros"),
                (250, "1,941"),
                (340, "1,950"),
                (430, "1,950"),
                (520, "1,930-1,950"),
                (650, "7,486"),
                (740, "7,464"),
            ],
            [
                (30, "Y/Y Growth"),
                (250, "+13.0%"),
                (340, "+13.5%"),
                (430, "+13.5%"),
                (650, "+15.3%"),
                (740, "+14.9%"),
            ],
            [
                (20, "Total Revenue"),
                (250, "6,829"),
                (340, "6,860"),
                (430, "6,848"),
                (520, "6,800-6,850"),
                (650, "26,605"),
                (740, "26,565"),
            ],
            [
                (20, "Non-GAAP EPS"),
                (250, "$6.30"),
                (340, "$6.32"),
                (430, "$6.30"),
                (520, "$6.30-6.35"),
                (650, "$24.46"),
                (740, "$24.41"),
            ],
            [(20, "Source: XYZ Research")],
        ]
    )
    rx.OWN_TAGS["XYZ Bank"] = ("xyze",)
    try:
        vals = rx.read_tables(p, "XYZ Bank")
    finally:
        rx.OWN_TAGS.pop("XYZ Bank")
    got = {(v.metric, v.period, v.role): v.value for v in vals}
    assert got[("revenue", "Q4 FY2026", "own")] == 6829
    assert got[("revenue", "Q4 FY2026", "old")] == 6860
    assert got[("revenue", "Q4 FY2026", "guidance")] == 6825
    assert got[("revenue", "FY2026", "own")] == 26605
    assert got[("eps", "FY2026", "own")] == 24.46
    assert got[("seg.widget_professional", "Q4 FY2026", "own")] == 1941  # rows above total revenue
    assert abs(got[("seg.widget_professional_growth", "FY2026", "own")] - 0.153) < 1e-9
    assert not any(v.value == 6848 for v in vals)  # the unlabelled consensus column
    assert all(v.page == 4 and v.quote for v in vals)


def test_model_page_actuals_and_change_columns():
    text = "\n".join(
        [
            "Income Statement (US$m)   11/24   11/25   11/26E    %ch   11/27E",
            "Revenues                 21,505  23,769   26,608   11.9   29,145",
            "EBIT (UBS)               10,019  10,985   11,983    9.1   13,053",
            "EBIT margin %              46.6    46.2     45.0      -     44.8",
        ]
    )
    vals = rx.read_tables(read_text(text).pages[0])
    got = {(v.metric, v.period): (v.role, v.value) for v in vals}
    assert got[("revenue", "FY2025")] == ("actual", 23769)
    assert got[("revenue", "FY2026")] == ("own", 26608)
    assert got[("operating_income", "FY2027")] == ("own", 13053)
    assert got[("operating_margin", "FY2026")][1] == 0.45
    assert not any(v.value == 11.9 for v in vals)  # % change column


def test_view_rating_target_and_method():
    text = (
        "XYZ Securities\nWidget Corp\nRating: Neutral\n"
        "Given peer re-rating we raise our PT to $255 from $225, based on an assumed CY28e FCF multiple of 7x. "
        "Our DCF uses a WACC of 9.5% and a terminal growth rate of 3%. "
        "Downside risks include slower seat growth and pricing pressure."
    )
    pages = read_text(text).pages
    ex = rx.extract(pages, "note.txt", "Widget Corp", "WDGT")
    v = ex.view
    assert (v.rating, v.rating_norm) == ("Neutral", "hold")
    assert (v.price_target, v.prior_price_target) == (255, 225)
    assert v.multiple == 7 and v.multiple_basis == "CY2028E FCF"
    assert v.valuation_method.startswith("DCF") and "EV/FCF" in v.valuation_method
    assert v.wacc == 0.095 and v.terminal_growth == 0.03
    assert any(p["kind"] == "risk" for p in ex.points)


def test_sector_note_reads_only_the_company():
    text = (
        "XYZ Securities\nSoftware Sector Update\nRatings and targets across our coverage.\n"
        "OTHR: Upgrading to Overweight; Raise PT to $400 (from $335).\n"
        "THRD: Reiterate Equal Weight; PT $90.\n"
        "WDGT: Downgrading to Underweight; Lower PT to $225 (from $270). "
        "Our new $225 (was $270) PT is derived from ~8x P/E on our NTM estimates."
    )
    ex = rx.extract(read_text(text).pages, "sector.txt", "Widget Corp", "WDGT")
    assert ex.scope == "sector"
    assert ex.view.rating == "Underweight" and ex.view.price_target == 225
    assert ex.view.prior_price_target == 270
    assert ex.view.valuation_method == "P/E" and ex.view.multiple == 8


def test_transcript_guidance_and_reported_kpis():
    text = (
        "Q3 2026 Earnings Call\nCompany Participants\nOperator: Welcome to the call.\n"
        "Total ending ARR of $27.5 billion, growing 11% year-over-year; RPO of $22.16 billion. "
        "Subscription revenue for widget professionals and consumers was $1.91 billion. "
        "For Q4 FY '26, we are targeting total revenue of $6.8 billion to $6.85 billion; "
        "widget professionals and consumer subscription revenue of $1.93 billion to $1.95 billion; "
        "non-GAAP EPS of $6.30 to $6.35. "
        "For Q4, we assume non-GAAP operating margin of approximately 44%."
    )
    ex = rx.extract(read_text(text).pages, "call.txt", "Widget Corp", "WDGT")
    assert ex.doc_type == "earnings_call"
    st = {(s.kind, s.metric, s.period): s for s in ex.statements}
    rev = st[("guidance", "revenue", "Q4 FY2026")]
    assert (rev.low, rev.high, rev.unit) == (6800, 6850, "usd_m")
    assert st[("guidance", "seg.professional_consumer", "Q4 FY2026")].high == 1950
    assert st[("guidance", "eps", "Q4 FY2026")].value == 6.325
    assert st[("reported", "kpi.arr", "Q3 FY2026")].value == 27500
    assert st[("reported", "kpi.rpo", "Q3 FY2026")].value == 22160
    assert st[("reported", "seg.professional_consumer", "Q3 FY2026")].value == 1910


def test_banners_and_contacts_are_dropped():
    rows = group_rows(
        [
            W(0, "This", 0),
            W(30, "document", 0),
            W(90, "is", 0),
            W(110, "provided", 0),
            W(170, "for", 0),
            W(200, "the", 0),
            W(230, "exclusive", 0),
            W(290, "use", 0),
            W(320, "of", 0),
            W(340, "A", 0),
            W(0, "Analyst", 20),
            W(60, "jane.doe@example.com", 20),
            W(0, "Revenue", 40),
            W(80, "100", 40),
        ]
    )
    text = " ".join(r.text for r in scrub(rows))
    assert "exclusive" not in text and "@" not in text and "Revenue 100" in text


def test_dcf_inputs_from_any_sentence_with_their_own_page():
    text = (
        "XYZ Securities\nWidget Corp (WDGT)\nRating: Hold\nPrice target $260\n\f"
        "We maintain our Hold rating and our DCF-derived $260 target price. Our DCF is based on a WACC "
        "of 12% and a terminal RFR of 4%. We use a terminal growth rate of 2%, reflecting sub-sector "
        "growth assumptions."
    )
    ex = rx.extract(read_text(text).pages, "x.txt", "Widget Corp", "WDGT")
    v = ex.view
    assert (v.wacc, v.terminal_growth) == (0.12, 0.02)
    assert v.page == 1 and v.field_pages["wacc"] == 2 and v.field_pages["terminal_growth"] == 2
    assert "terminal growth rate of 2%" in v.field_quotes["terminal_growth"]
