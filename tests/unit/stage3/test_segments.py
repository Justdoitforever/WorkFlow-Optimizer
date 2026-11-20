"""Segment / product / geography lines from dimensional XBRL facts (erw.ingest.segments). No network."""

from __future__ import annotations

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
