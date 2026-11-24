"""The analyst's line edits on the Stage 3 statements (erw.services.line_edits)."""

from __future__ import annotations

import pytest

from erw.domain.stages.stage3_history import HistoryStage
from erw.engine import statements as S
from erw.services import line_edits as E

SRC = "10-K 0001045810-26-000021 filed 2026-02-25; us-gaap:Revenues; https://www.sec.gov/Archives/x/"


def fact(item, period, value, **kw):
    return {
        "line_item": item,
        "period": period,
        "value": value,
        "unit": "USD",
        "scale": 1_000_000,
        "source": SRC,
        "status": "approved",
        **kw,
    }


def payload():
    return {
        "facts": [
            fact("revenue", "FY 2024-01-29..2025-01-26", 130_497),
            fact("revenue", "FY 2025-01-27..2026-01-25", 215_938),
            fact("cogs", "FY 2025-01-27..2026-01-25", 62_475),
            fact("cash", "at 2026-01-25", 10_605),
            fact("total_assets", "at 2026-01-25", 206_803),
            fact(
                "co.income.x.interest",
                "FY 2025-01-27..2026-01-25",
                2_300,
                line_label="Interest income",
                statement="income",
                kind="flow",
            ),
        ],
        "lines": [
            {"line_id": "revenue", "statement": "income", "label": "Revenue", "order": 0, "depth": 0},
            {"line_id": "cogs", "statement": "income", "label": "Cost of revenue", "order": 1, "depth": 0},
            {
                "line_id": "co.income.x.interest",
                "statement": "income",
                "label": "Interest income",
                "order": 2,
                "depth": 0,
            },
        ],
    }


def rows(p, statement="income", basis="annual"):
    return S.build(p["facts"], basis, lines=p["lines"])[statement]


def test_rename_keeps_the_company_order():
    p = E.rename(payload(), "revenue", "Net revenue")
    st = rows(p)
    assert [r.label for r in st.rows[:3]] == ["Net revenue", "Cost of revenue", "Interest income"]
    assert p["lines"][-1]["edit"] == "rename" and p["lines"][-1]["by"] == "analyst"
    with pytest.raises(E.EditError):
        E.rename(payload(), "revenue", "  ")


def test_move_under_a_parent_and_to_another_statement():
    p = E.move(payload(), "co.income.x.interest", "income", parent="revenue")
    keys = [(r.key, r.depth) for r in rows(p).rows]
    assert keys[:3] == [("revenue", 0), ("co.income.x.interest", 1), ("cogs", 0)]
    p = E.move(payload(), "co.income.x.interest", "segments")
    assert rows(p).row("co.income.x.interest") is None
    assert rows(p, "segments").row("co.income.x.interest") is not None
    with pytest.raises(E.EditError):
        E.move(payload(), "revenue", "income", parent="revenue")


def test_hide_and_show():
    p = E.hide(payload(), "cogs")
    assert rows(p).row("cogs") is None
    p = E.hide(p, "cogs", hidden=False)
    assert rows(p).row("cogs") is not None


def test_add_line_then_give_it_values():
    p, line_id = E.add_line(payload(), "Adjusted EBITDA", "income", parent="revenue")
    assert line_id == "user.income.adjusted_ebitda"
    assert rows(p).row(line_id) is None  # no values yet
    p = E.adjust(p, line_id, "FY2026", 140_000, "Company definition, Q4 FY26 release")
    r = rows(p).row(line_id)
    assert r is not None and r.label == "Adjusted EBITDA" and r.value(rows(p).columns[-1]) == 140_000
    p2, second = E.add_line(p, "Adjusted EBITDA", "income")
    assert second == "user.income.adjusted_ebitda_2"


def test_adjust_keeps_the_reported_value_and_needs_a_reason():
    with pytest.raises(E.EditError, match="why"):
        E.adjust(payload(), "revenue", "FY2026", 215_000, "")
    p = E.adjust(payload(), "revenue", "FY2026", 215_000, "Exclude one-off licence")
    new = p["facts"][-1]
    assert new["reported_value"] == 215_938 and new["value"] == 215_000
    # the filing's dated period, so Stage 4's history table picks the adjustment up
    assert new["period"] == "FY 2025-01-27..2026-01-25"
    from erw.engine.history import history_table

    assert history_table(p["facts"]).flows["revenue"]["2026-01-25"] == 215_000
    assert (
        new["adjustment"]["reason"] == "Exclude one-off licence"
        and "10-K" in new["adjustment"]["replaced_source"]
    )
    st = rows(p)
    assert st.row("revenue").value(st.columns[-1]) == 215_000  # type: ignore[union-attr]
    # balance sheet values are point-in-time facts
    p = E.adjust(payload(), "cash", "FY2026", 11_000, "Restricted cash reclassified")
    assert p["facts"][-1]["period"] == "at 2026-01-25"
    assert (
        S.build(p["facts"], lines=p["lines"])["balance"]
        .row("cash")
        .value(  # type: ignore[union-attr]
            S.build(p["facts"], lines=p["lines"])["balance"].columns[-1]
        )
        == 11_000
    )
    with pytest.raises(E.EditError, match="No FY2030"):
        E.adjust(payload(), "revenue", "FY2030", 1, "x")
    # an adjusted value with a reason passes the approval rule; one without is blocked
    assert not [
        i
        for i in HistoryStage().rule_issues(HistoryStage().parse({**p, "statements_tie": True}))
        if "without a reason" in i
    ]
    bad = {**p, "statements_tie": True}
    bad["facts"] = [*p["facts"][:-1], {**p["facts"][-1], "adjustment": {}}]
    assert any("without a reason" in i for i in HistoryStage().rule_issues(HistoryStage().parse(bad)))


def test_edits_list_and_undo():
    p = E.rename(payload(), "cogs", "Cost of sales")
    p = E.hide(p, "co.income.x.interest")
    p = E.adjust(p, "revenue", "FY2026", 215_000, "One-off")
    listed = E.edits(p)
    texts = " | ".join(e["text"] for e in listed)
    assert "Renamed" in texts and "Hid Interest income" in texts and "was 215,938.00" in texts
    assert len(listed) == 3
    hide_edit = next(e for e in listed if e["text"].startswith("Hid"))
    p = E.remove_edit(p, "line", hide_edit["index"])
    assert rows(p).row("co.income.x.interest") is not None
    with pytest.raises(E.EditError, match="Only your own"):
        E.remove_edit(p, "line", 0)  # the company layout from the filing
    with pytest.raises(E.EditError, match="Only your own"):
        E.remove_edit(p, "fact", 0)  # a reported fact


def test_page_editor_options_apply_and_list():
    import json

    from app.pages import stage3_history as page

    data = payload()
    lines, parents, periods = page.editor_options(data, "income")
    values = [o["value"] for o in lines]
    assert "revenue" in values and "co.income.x.interest" in values and "cash" in values
    assert "gross_margin" not in values  # derived ratios are not edited
    assert [p["value"] for p in parents][:3] == ["revenue", "cogs", "co.income.x.interest"]
    assert periods[0]["value"] == "FY2026"
    new, msg = page.apply_edit(
        data, "adjust", "revenue", None, None, None, "FY2026", 215_000, "One-off", "rz"
    )
    assert "was 215,938.00" in msg and new["facts"][-1]["adjustment"]["by"] == "rz"
    new, _ = page.apply_edit(new, "hide", "cogs", None, None, None, None, None, None)
    lines2, _, _ = page.editor_options(new, "income")
    assert any(o["value"] == "cogs" and "(hidden)" in o["label"] for o in lines2)
    listed = json.dumps(page.edits_list(new).to_plotly_json(), default=str)
    assert "Undo" in listed and "Hid Cost of revenue" in listed
    with pytest.raises(E.EditError):
        page.apply_edit(data, "add", None, "", "income", None, None, None, None)
    assert page.edits_list(payload()) is None


def test_picker_lists_quarter_only_lines():
    """A KPI read from an earnings call has a quarter figure only; it can still be renamed or moved."""
    from app.pages import stage3_history as page

    data = payload()
    data["facts"].append(
        fact(
            "doc.segments.arr",
            "3M 2025-10-27..2026-01-25",
            25.0,
            line_label="Total ARR",
            statement="segments",
        )
    )
    lines, parents, _ = page.editor_options(data, "segments")
    assert "doc.segments.arr" in [o["value"] for o in lines]
    assert "doc.segments.arr" in [p["value"] for p in parents]
    assert len({o["value"] for o in lines}) == len(lines)  # each line listed once


def test_picker_names_the_line_a_repeated_label_sits_under():
    """ "Digital Media" under revenue and under cost by segment are two lines; the picker says which."""
    from app.pages import stage3_history as page

    data = payload()
    for key, label, parent in [
        ("co.segments.segment.revenues", "Revenue by segment:", ""),
        ("co.segments.segment.revenues.x.dm", "Digital Media", "co.segments.segment.revenues"),
        ("co.segments.segment.cost", "Cost by segment", ""),
        ("co.segments.segment.cost.x.dm", "Digital Media", "co.segments.segment.cost"),
    ]:
        style = "heading" if not parent else "item"
        data["lines"].append(
            {
                "line_id": key,
                "statement": "segments",
                "label": label,
                "order": len(data["lines"]),
                "depth": 1 if parent else 0,
                "style": style,
            }
        )
        if parent:
            data["facts"].append(
                fact(
                    key,
                    "FY 2025-01-27..2026-01-25",
                    10.0,
                    line_label=label,
                    statement="segments",
                    parent=parent,
                )
            )
    lines, _, _ = page.editor_options(data, "segments")
    labels = {o["value"]: o["label"] for o in lines}
    assert labels["co.segments.segment.revenues.x.dm"].startswith("Digital Media (Revenue by segment) ")
    assert labels["co.segments.segment.cost.x.dm"].startswith("Digital Media (Cost by segment) ")
    assert labels["revenue"].startswith("Revenue \u00b7")  # a label used once is shown as it is
