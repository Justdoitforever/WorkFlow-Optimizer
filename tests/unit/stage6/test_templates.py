"""Stage 6 report templates: buy-side memo vs sell-side report."""

from __future__ import annotations

from erw.domain.models import Framing
from erw.domain.stages.stage6_templates import BUY_SIDE, SELL_SIDE, framing_of, template_for


def _sections(template, filled=True):
    return [
        {"id": f"s{i}", "title": t, "body": "text" if filled else ""}
        for i, t in enumerate(template.section_titles())
    ]


SELL_VIEW = {
    "rating_or_conviction": "Overweight",
    "price_target": 190.0,
    "risks": ["Custom ASICs take share", "Export controls widen"],
    "catalysts": [{"event": "Q4 results", "date": ""}],
    "market_view": "Consensus FY28 revenue growth ~30%",
}
BUY_VIEW = {
    "rating_or_conviction": "Neutral (no position) — low conviction",
    "position_size": "0% now; 1-2% below $140",
    "variant_view": "AI capex growth fades faster than priced",
    "thesis_breaks": ["Q4 revenue below $126B"],
    "premortem": "Too cautious if FY28 growth stays above 40%",
    "kpis_to_monitor": ["Data Center revenue growth"],
}


def test_framing_picks_the_template():
    assert template_for("sell_side") is SELL_SIDE and template_for(Framing.BUY_SIDE) is BUY_SIDE
    assert template_for("") is BUY_SIDE and template_for(None) is BUY_SIDE
    assert framing_of({"brief": {"framing": "sell_side"}}) == "sell_side"
    assert framing_of({}) == "buy_side"


def test_templates_differ_where_the_readers_differ():
    assert "Valuation and price target basis" in SELL_SIDE.section_titles()
    assert "Disclosures and analyst certification" in SELL_SIDE.section_titles()
    assert "Variant view" in BUY_SIDE.section_titles() and "Pre-mortem" in BUY_SIDE.section_titles()
    assert "Buy" in SELL_SIDE.rating_options and "Own — high conviction" in BUY_SIDE.rating_options
    assert SELL_SIDE.label("price_target") == "12-month price target"
    assert BUY_SIDE.label("price_target").startswith("Value per share")
    assert SELL_SIDE.guidance("valuation AND price target basis")  # matching ignores case and "&"


def test_complete_reports_pass_their_own_template():
    assert SELL_SIDE.issues({**SELL_VIEW, "sections": _sections(SELL_SIDE)}) == []
    assert BUY_SIDE.issues({**BUY_VIEW, "sections": _sections(BUY_SIDE)}) == []
    assert BUY_SIDE.issues(BUY_VIEW) == []  # no sections (older single-document reports): fields only


def test_sell_side_checks():
    issues = SELL_SIDE.issues(
        {**SELL_VIEW, "rating_or_conviction": "Own — high conviction", "risks": ["one"]}
    )
    assert any("rating must be one of" in i for i in issues)
    assert any("risks to the price target needs at least 2" in i for i in issues)
    issues = SELL_SIDE.issues({**SELL_VIEW, "price_target": None})
    assert any("12-month price target is empty" in i for i in issues)
    sections = _sections(SELL_SIDE)
    sections = [s for s in sections if s["title"] != "Disclosures and analyst certification"]
    issues = SELL_SIDE.issues({**SELL_VIEW, "sections": sections})
    assert issues == ["Sell-side report: section 'Disclosures and analyst certification' is missing"]


def test_buy_side_checks():
    issues = BUY_SIDE.issues(
        {**BUY_VIEW, "rating_or_conviction": "Buy", "position_size": "", "thesis_breaks": []}
    )
    assert any("recommendation and conviction must be one of" in i for i in issues)
    assert any("position size is empty" in i for i in issues)
    assert any("thesis breaks / exit triggers needs at least one" in i for i in issues)
    issues = BUY_SIDE.issues({**BUY_VIEW, "sections": _sections(BUY_SIDE, filled=False)})
    assert "Buy-side memo: section 'Variant view' is empty" in issues
    assert not any("Pre-mortem" in i for i in issues)  # optional sections may stay empty


def test_stage6_card_shows_the_framing_template():
    import json

    from app.components.plan_view import plan_card

    def text(framing):
        return json.dumps(plan_card(6, {"brief": {"framing": framing}}).to_plotly_json(), default=str)

    sell, buy = text("sell_side"), text("buy_side")
    assert "Report template: Sell-side report" in sell and "Valuation and price target basis" in sell
    assert "Report template: Buy-side memo" in buy and "Variant view" in buy
    assert "Sell-side report" not in buy
