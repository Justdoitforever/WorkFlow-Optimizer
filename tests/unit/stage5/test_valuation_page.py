"""Stage 5 page: form <-> inputs round trip, results view, charts and callback wiring."""

from __future__ import annotations

import json

from app.components import valuation_charts as charts
from app.pages import stage5_valuation as page
from erw.engine import valuation as v
from tests.unit.stage5.test_valuation_engine import BASE, INPUTS, forecast


def test_form_round_trip_keeps_inputs():
    f = forecast()
    out = v.compute(
        f, {**INPUTS, "peers": [{"ticker": "AMD", "multiple": "ev_ebit", "value": 20, "source": "s"}]}
    )
    form = page.form_values(out, f)
    assert form["price"] == 40.0 and form["w_perp"] == 60 and form["w_exit"] == 40
    rates = {r["key"]: r for r in form["rates"]}
    assert rates["risk_free"]["value"] == 4.0 and rates["beta"]["value"] == 1.2  # % shown, beta raw
    back = page.inputs_from_form(form)
    assert back["risk_free"]["value"] == 0.04 and back["beta"]["value"] == 1.2
    assert back["share_price"] == {"value": 40.0, "date": "2026-01-01", "source": "test"}
    assert back["peers"][0]["ticker"] == "AMD" and back["mid_year"] is False
    again = v.compute(f, back)
    assert again["football_field"] == out["football_field"]


def test_defaults_prefill_bridge_from_the_forecast_base_year():
    form = page.form_values({}, forecast())
    bridge = {r["key"]: r["value"] for r in form["bridge"]}
    assert bridge["cash"] == BASE["cash"] and bridge["debt"] == BASE["debt"]
    assert bridge["diluted_shares"] == BASE["diluted_shares"]
    assert form["price"] is None


def test_override_rows_list_failing_checks_with_reasons():
    raw = {**INPUTS, "risk_free": {"value": 0.04, "source": "Default: placeholder"}}
    out = v.compute(forecast(), raw)
    rows = page.override_rows(out)
    assert any(r["check"].startswith("Every discount-rate") and r["status"] == "fail" for r in rows)
    form = page.form_values(out, forecast())
    form["overrides"] = [{**r, "reason": "class exercise"} for r in rows]
    assert page.inputs_from_form(form)["check_overrides"]


def test_results_view_and_charts_render():
    out = v.compute(forecast(), INPUTS)
    text = json.dumps(page.results(out).to_plotly_json(), default=str)
    for part in (
        "Probability-weighted value",
        "Football field",
        "Value by method and case",
        "DCF detail",
        "Sensitivities",
        "Reverse DCF",
        "Discount rate (WACC build)",
        "Value bridge",
        "Checks",
    ):
        assert part in text
    rows = page.football_rows(out)
    assert rows[-1]["label"].startswith("Blended") and all(r["base"] for r in rows)
    fig = charts.football_field(rows, 40.0, 45.0)
    assert fig.data[0].error_x.array is not None
    grid = out["sensitivities"]["wacc_x_terminal_growth"]["grid"]
    assert charts.heatmap(grid, 40.0, "WACC", "g").data[0].zmid == 40.0
    assert "No valuation yet" in json.dumps(page.results({}).to_plotly_json(), default=str)
    detail = json.dumps(page.dcf_table(out, "upside").to_plotly_json(), default=str)
    assert "Explicit forecast" in detail and "Equity bridge" in detail


def test_bridge_chart_needs_a_previous_value():
    assert charts.bridge([{"step": "First valuation for this company", "value": 10.0}]) is None
    steps = [
        {"step": "Previous (v1)", "value": 10.0, "kind": "total"},
        {"step": "Forecast (Stage 4)", "delta": 2.0},
        {"step": "Discount rate", "delta": -1.0},
        {"step": "This valuation", "value": 11.0, "kind": "total"},
    ]
    fig = charts.bridge(steps)
    assert fig is not None and list(fig.data[0].text) == ["$10.00", "+$2.00", "−$1.00", "$11.00"]


def test_page_wires_into_the_app(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.main import create_app
    from app.services import _factory

    _factory.cache_clear()
    app = create_app()
    layout = json.dumps(app.layout().to_plotly_json(), default=str)
    for name, _ in page.FORM_IDS:
        assert f"val-{name}" in layout
    assert "val-calc" in layout and "val-results" in layout
    outputs = " ".join(app.callback_map)
    assert "val-results.children" in outputs and "val-msg.children" in outputs
    _factory.cache_clear()


def test_form_records_only_changed_inputs_as_overrides():
    f = forecast()
    f["discount_inputs"] = {
        "beta": {"value": 1.5, "source": "Stage 4 slider", "claim_type": "analyst_assumption"}
    }
    form = page.form_values({}, f)
    assert {r["key"]: r for r in form["rates"]}["beta"]["value"] == 1.5  # prefilled from Stage 4
    assert page.inputs_from_form(form, f)["override_keys"] == []
    for r in form["rates"]:
        if r["key"] == "erp":
            r["value"], r["source"] = 6.0, "my ERP"
    assert page.inputs_from_form(form, f)["override_keys"] == ["erp"]


# ------------------------------------------------------------------ discount-rate sliders
def test_rate_sliders_cover_every_discount_input():
    from app.pages import stage5_valuation as page
    from erw.engine import discount as disc

    assert set(page.RATE_KEYS) == set(page.RATE_ROWS)
    for key, (_, unit) in page.RATE_ROWS.items():  # slider units match the table's units
        spec = disc.RATE_SPEC[key]
        assert (spec.scale == 100.0) == (unit == "%"), key
    assert disc.clamp_rate("beta", 9) == 3.0 and disc.clamp_rate("erp", "x") is None


def test_set_rate_updates_table_and_readout():
    from app.pages import stage5_valuation as page
    from erw.engine import valuation as val

    rows = page.rate_rows(val.merge_inputs({}, None, None))
    rows = page.set_rate(rows, "beta", 1.5)
    rows = page.set_rate(rows, "risk_free", 4.0)
    rows = page.set_rate(rows, "erp", 5.0)
    values = dict(zip(page.RATE_KEYS, page.rate_values(rows), strict=True))
    assert values["beta"] == 1.5 and values["risk_free"] == 4.0
    text = " ".join(str(c.to_plotly_json()) for c in page.rate_readout(rows))
    assert "11.50%" in text  # 4% + 1.5 x 5% (no size premium by default)
    blank = page.set_rate(rows, "target_debt_weight", None)
    assert page.rate_values(blank)[page.RATE_KEYS.index("target_debt_weight")] is None


# ------------------------------------------------------------------ live recompute
def _form_from(payload, forecast):
    from app.pages import stage5_valuation as page

    return page.form_values(payload, forecast)


def test_recompute_writes_valuation_then_settles():
    from app.pages import stage5_valuation as page
    from tests.unit.stage5.test_valuation_engine import forecast

    f = forecast()
    form = _form_from({}, f)
    form["price"], form["price_date"], form["price_source"] = 40.0, "2026-01-01", "test"
    first, msg = page.recompute(form, {}, f)
    assert first is not None and first["results"] and msg.startswith("Updated.")
    # round trip: the form rebuilt from the new payload gives the same valuation -> no write (no loop)
    again, _ = page.recompute(_form_from(first, f), first, f)
    assert again is None


def test_recompute_reacts_to_a_slider_change():
    from app.pages import stage5_valuation as page
    from tests.unit.stage5.test_valuation_engine import forecast

    f = forecast()
    form = _form_from({}, f)
    form["price"], form["price_date"], form["price_source"] = 40.0, "2026-01-01", "test"
    base, _ = page.recompute(form, {}, f)
    form = _form_from(base, f)
    form["rates"] = page.set_rate(form["rates"], "beta", 1.8)  # what the beta slider does
    higher, _ = page.recompute(form, base, f)
    assert higher is not None
    assert higher["inputs"]["beta"]["value"] == 1.8
    assert higher["results"]["weighted_value"] < base["results"]["weighted_value"]  # higher beta, lower value


def test_recompute_without_forecast_explains():
    from app.pages import stage5_valuation as page

    merged, msg = page.recompute({}, {}, {})
    assert merged is None and "approve Stage 4" in msg


def test_live_callback_is_wired(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.main import create_app
    from app.services import _factory

    _factory.cache_clear()
    app = create_app()
    live = [
        cb
        for cb in app.callback_map.values()
        if any(i["id"] == "val-rates" for i in cb["inputs"])
        and any(i["id"] == "val-price" for i in cb["inputs"])
    ]
    assert live, "no callback recomputes on input changes"
    _factory.cache_clear()
