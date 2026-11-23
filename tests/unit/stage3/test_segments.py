"""Segment / product / geography lines from dimensional XBRL facts (erw.ingest.segments). No network."""

from __future__ import annotations

import pytest

from erw.engine import statements as S
from erw.ingest.filing import InstanceFact
from erw.ingest.segments import Report, clean_label, nesting, segment_dim, segments

PRODUCT = "srt:ProductOrServiceAxis"
SEGMENT = "us-gaap:StatementBusinessSegmentsAxis"
MARKER = ("srt:ConsolidationItemsAxis", "us-gaap:OperatingSegmentsMember")
REV = "us-gaap:Revenues"
FY = {2024: ("2023-01-30", "2024-01-28"), 2025: ("2024-01-29", "2025-01-26")}


def fact(concept, member, value, year=2025, axis=PRODUCT, marker=False, unit="USD"):
    dims = ((axis, member),) + ((MARKER,) if marker else ())
    start, end = FY[year]
    return InstanceFact(concept, value, unit, start, end, tuple(sorted(dims)))


def report(*facts):
    return Report("0001-26-1", "10-K", "2026-02-25", list(facts))


def test_segment_dim_ignores_the_operating_segments_marker():
    assert segment_dim(fact(REV, "x:AMember", 1, axis=SEGMENT, marker=True)) == (SEGMENT, "x:AMember")
    two = InstanceFact(REV, 1, "USD", "a", "b", ((PRODUCT, "x:A"), ("srt:StatementGeographicalAxis", "x:B")))
    assert segment_dim(two) is None


def test_clean_label():
    assert clean_label("Data Center [Member]") == "Data Center"
    assert clean_label("Compute & Networking Segment") == "Compute & Networking"


def test_nesting_finds_parents_that_are_sums():
    vals = {"dc": 115.0, "compute": 102.0, "networking": 13.0, "gaming": 11.0, "auto": 2.0}
    assert nesting(list(vals), vals) == {"dc": ["compute", "networking"]}
    assert nesting(["a", "b"], {"a": 5.0, "b": 3.0}) == {}


def test_segments_lines_values_and_checks():
    labels = {
        "nvda:DataCenterMember": {"label": "Data Center [Member]"},
        "nvda:ComputeMember": {"label": "Compute [Member]"},
        "nvda:NetworkingMember": {"label": "Networking [Member]"},
        "nvda:GamingMember": {"label": "Gaming [Member]"},
        "nvda:OldMember": {"label": "Discontinued [Member]"},
        REV: {"terseLabel": "Revenue"},
    }
    rep = report(
        fact(REV, "nvda:DataCenterMember", 115e9),
        fact(REV, "nvda:ComputeMember", 102e9),
        fact(REV, "nvda:NetworkingMember", 13e9),
        fact(REV, "nvda:GamingMember", 15e9),
        fact(REV, "nvda:DataCenterMember", 47e9, year=2024),
        fact(REV, "nvda:OldMember", 1e9, year=2024),  # no figure for the latest year: left out
        fact(REV, "nvda:CNMember", 100e9, axis=SEGMENT, marker=True),
        fact(REV, "nvda:GraphicsMember", 30e9, axis=SEGMENT, marker=True),
        fact("us-gaap:OperatingIncomeLoss", "nvda:CNMember", 80e9, axis=SEGMENT, marker=True),
        fact("us-gaap:OperatingIncomeLoss", "nvda:GraphicsMember", 9e9, axis=SEGMENT, marker=True),
        InstanceFact(
            REV, 9e9, "USD", "", "2025-01-26", ((PRODUCT, "nvda:GamingMember"),)
        ),  # instant: skipped
    )
    seg = segments([rep], labels, ["2024-01-28", "2025-01-26"], [], 1045810, {"2025-01-26": 130e9})
    shown = [(ln.label, ln.depth, ln.style) for ln in seg.lines]
    assert shown[:3] == [("Revenue by segment", 0, "heading"), ("CN", 1, "item"), ("Graphics", 1, "item")]
    assert ("Operating Income Loss by segment", 0, "heading") in shown
    i = shown.index(("Revenue by product or service", 0, "heading"))
    assert shown[i + 1 :] == [
        ("Data Center", 1, "subtotal"),
        ("Compute", 2, "item"),
        ("Networking", 2, "item"),
        ("Gaming", 1, "item"),
    ]
    dc = next(ln for ln in seg.lines if ln.label == "Data Center")
    assert dc.line_id == "co.segments.product.revenues.nvda.datacentermember"
    compute = next(ln for ln in seg.lines if ln.label == "Compute")
    assert compute.parent == dc.line_id
    assert [(f.end, f.value) for ln, f in seg.facts if ln is dc] == [
        ("2024-01-28", 47e9),
        ("2025-01-26", 115e9),
    ]
    assert "Revenue by product or service: the 2 lines add up to 100.0%" in " ".join(seg.checks)
    assert "1 of them split further below" in " ".join(seg.checks)
    # laid out by the engine on the Segments & KPIs tab
    facts = [
        {
            "line_item": ln.line_id,
            "period": f.period,
            "value": f.value / 1e6,
            "unit": "USD",
            "scale": 1_000_000,
            "status": "approved",
            "line_label": ln.label,
            "statement": "segments",
            "parent": ln.parent,
            "style": ln.style,
            "kind": "flow",
        }
        for ln, f in seg.facts
    ]
    lines = [
        {
            "line_id": ln.line_id,
            "statement": "segments",
            "label": ln.label,
            "style": ln.style,
            "depth": ln.depth,
            "order": i,
        }
        for i, ln in enumerate(seg.lines)
    ]
    st = S.build(facts, lines=lines)["segments"]
    labels_shown = [(r.label, r.depth) for r in st.rows]
    assert ("Data Center", 1) in labels_shown and ("Compute", 2) in labels_shown
    assert st.row(dc.line_id).value(st.columns[-1]) == 115_000  # type: ignore[union-attr]


# ------------------------------------------------------------------ stable, company-specific order
DA = "us-gaap:DepreciationDepletionAndAmortization"
OTHER = "us-gaap:SegmentReportingOtherItemAmount"
OPINC = "us-gaap:OperatingIncomeLoss"


def seg_report(*concepts):
    """Two reportable segments, measures tagged in the given order (as in the company's segment note)."""
    facts = []
    for c in (REV, *concepts):
        facts += [
            fact(c, "x:AMember", 10e9, axis=SEGMENT, marker=True),
            fact(c, "x:BMember", 4e9, axis=SEGMENT, marker=True),
        ]
    return report(*facts)


def headings(seg):
    return [ln.concept for ln in seg.lines if ln.style == "heading"]


def test_extra_measures_follow_the_company_s_own_order():
    # NVDA-like: D&A then "other segment items"; another company tags them the other way round
    nvda = segments([seg_report(OPINC, DA, OTHER)], {}, ["2025-01-26"], [], 1)
    other = segments([seg_report(OTHER, OPINC, DA)], {}, ["2025-01-26"], [], 1)
    assert headings(nvda) == [REV, OPINC, DA, OTHER]
    # revenue and the common P&L measures keep their analytical order; the company's own extras follow it
    assert headings(other) == [REV, OPINC, OTHER, DA]


def test_bank_segments_get_bank_measures_and_ratios():
    bank = report(
        *[
            fact(c, m, v, axis=SEGMENT, marker=True, unit=u)
            for c, u, vals in (
                ("us-gaap:RevenuesNetOfInterestExpense", "USD", (70e9, 60e9)),
                ("us-gaap:InterestIncomeExpenseNet", "USD", (55e9, 25e9)),
                ("us-gaap:NoninterestExpense", "USD", (35e9, 30e9)),
                ("us-gaap:NetIncomeLoss", "USD", (20e9, 21e9)),
                ("jpm:ReturnOnEquity", "pure", (0.34, 0.20)),
            )
            for m, v in zip(("jpm:CCBMember", "jpm:CIBMember"), vals, strict=True)
        ]
    )
    seg = segments([bank], {}, ["2025-01-26"], [], 19617)
    assert headings(seg) == [
        "us-gaap:RevenuesNetOfInterestExpense",
        "us-gaap:InterestIncomeExpenseNet",
        "us-gaap:NoninterestExpense",
        "us-gaap:NetIncomeLoss",
        "jpm:ReturnOnEquity",
    ]
    assert {ln.style for ln in seg.lines if ln.concept == "jpm:ReturnOnEquity" and ln.member} == {"ratio"}


def test_equal_members_keep_the_filing_s_order():
    rep = report(
        fact(REV, "x:ZuluMember", 5e9),
        fact(REV, "x:AlphaMember", 5e9),
        fact(REV, "x:MikeMember", 9e9),
    )
    seg = segments([rep], {}, ["2025-01-26"], [], 1)
    assert [ln.member for ln in seg.lines if ln.member] == ["x:MikeMember", "x:ZuluMember", "x:AlphaMember"]


@pytest.mark.slow
def test_segment_lines_are_the_same_under_any_hash_seed():
    """The order used to depend on Python's per-process string hashing (a set of concept names)."""
    import os
    import subprocess
    import sys

    code = (
        "from tests.unit.stage3.test_segments import seg_report, DA, OTHER, OPINC;"
        "from erw.ingest.segments import segments;"
        "seg = segments([seg_report(OTHER, DA, OPINC, 'x:Thing', 'x:Widget')], {}, ['2025-01-26'], [], 1);"
        "print('|'.join(ln.line_id for ln in seg.lines))"
    )
    outs = set()
    for seed in ("0", "1", "2", "123", "4242"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        res = subprocess.run(
            [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True
        )
        outs.add(res.stdout.strip())
    assert len(outs) == 1 and outs.pop()
