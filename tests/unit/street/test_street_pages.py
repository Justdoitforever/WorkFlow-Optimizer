"""Street chips on the Stage 4 and Stage 5 pages: values, highlight and the empty state."""

from __future__ import annotations

from datetime import date

from app.components import street_chip
from app.pages import stage4_forecast as s4
from app.pages import stage5_valuation as s5
from erw.engine import consensus as cons

AS_OF = date(2026, 11, 20)


def _payload():
    periods = ["FY2026E", "FY2027E"]
    return {
        "schedules": {"base": {"periods": periods, "revenue": 23_769.0, "gross_profit": 21_000.0}},
        "assumptions": [
            {"driver": "revenue_growth", "case": "base", "values": {"FY2026E": 0.15, "FY2027E": 0.08}},
            {"driver": "gross_margin", "case": "base", "values": {"FY2026E": 0.89, "FY2027E": 0.89}},
        ],
    }


ROWS = [
    {
        "broker": b,
        "metric": "revenue_growth",
        "period": "FY2026",
        "value": v,
        "report_date": "2026-10-01",
        "doc_title": f"{b} note",
        "page": 2,
    }
    for b, v in (("UBS", 0.10), ("J.P. Morgan", 0.11))
] + [
    {
        "broker": "UBS",
        "metric": "gross_margin",
        "period": "FY2026",
        "value": 0.888,
        "report_date": "2026-10-01",
    }
]


def _text(x):
    if isinstance(x, (list, tuple)):
        return " ".join(_text(i) for i in x)
    if hasattr(x, "children"):
        return _text(x.children)
    return "" if x is None else str(x)


def test_stage4_chips_flag_inputs_far_from_street():
    chips, classes, bodies = s4.street_views(_payload(), "base", ROWS, AS_OF)
    by = dict(zip(s4.STREET_KEYS, zip(chips, classes, bodies, strict=True), strict=True))
    ch, cls, body = by["growth_y1"]
    assert "Street 10.5%" in _text(ch) and "erw-street-off" in cls  # 15% vs 10.5%
    assert "above the Street" in _text(body) and "J.P. Morgan note" in _text(body)
    assert "erw-street-consensus" in by["gross_margin"][1]  # 89.0% vs 88.8%: within threshold
    assert "erw-street-none" in by["capex_pct"][1]
    assert "upload broker reports" in _text(by["capex_pct"][2])


def test_stage4_works_with_no_model_and_no_data():
    chips, classes, _ = s4.street_views({}, "base", [], AS_OF)
    assert len(chips) == len(s4.STREET_KEYS) and all("none" in c for c in classes)


def test_stage5_chips_wacc_and_targets_panel():
    rows = [
        {"key": "risk_free", "value": 4.5},
        {"key": "erp", "value": 5.0},
        {"key": "beta", "value": 1.2},
        {"key": "terminal_growth", "value": 3.0},
    ]
    street_rows = [
        {"broker": "UBS", "metric": "wacc", "value": 0.095, "report_date": "2026-09-15"},
        {"broker": "UBS", "metric": "terminal_growth", "value": 0.03, "report_date": "2026-09-15"},
    ]
    chips, classes, bodies = s5.street_views(rows, street_rows, AS_OF)
    by = dict(zip(s5.STREET_KEYS, zip(chips, classes, bodies, strict=True), strict=True))
    assert "Street 9.5%" in _text(by["wacc"][0])
    assert "Street 3.0%" in _text(by["terminal_growth"][0])
    assert "none" in by["exit_multiple"][1]
    views = [
        {
            "broker": "UBS",
            "report_date": "2026-09-15",
            "price_target": 300,
            "rating": "Neutral",
            "valuation_method": "DCF",
            "page": 1,
            "doc_title": "UBS note",
        }
    ]
    panel = _text(s5.street_targets({"results": {"weighted_value": 250, "share_price": 224}}, views, AS_OF))
    assert "$300" in panel and "below every broker target" in panel and "DCF" in panel
    empty = _text(s5.street_targets({}, [], AS_OF))
    assert "No consensus available" in empty


def test_layout_order_mapping():
    views = (["a", "b"], ["ca", "cb"], ["ba", "bb"])
    out_ids = [{"id": {"key": "y"}}, {"id": {"key": "x"}}]
    assert street_chip.in_layout_order(["x", "y"], views, out_ids) == (["b", "a"], ["cb", "ca"], ["bb", "ba"])
    assert cons.STAGE4  # keys exist


def test_target_panel_labels_mean_or_median_by_what_the_source_gives():
    mean_only = {
        "broker": "Bloomberg consensus",
        "source_kind": "aggregator",
        "price_target": 300.0,
        "low": 200.0,
        "high": 400.0,
        "n_analysts": 30,
        "report_date": "2026-11-18",
    }
    panel = _text(s5.street_targets({}, [mean_only], AS_OF))
    assert "Street mean target" in panel and "mean of 30 analysts" in panel
    with_median = {**mean_only, "broker": "S&P Capital IQ consensus", "median": 300.0}
    panel = _text(s5.street_targets({}, [with_median], AS_OF))
    assert "Street median target" in panel and "median of 30 analysts" in panel
