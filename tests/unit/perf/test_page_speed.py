"""Speed regression checks (docs/perf/README.md).

The page felt slow because of how much work each action handed the browser, not because the server was
slow. So most checks here are about shape (how many properties one callback touches, how many stage
panels a tab change redraws), which does not depend on how busy the computer is. The timed check uses a
generous limit: it catches a model or page that became many times slower, not small drifts.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import dash
import plotly.utils
import pytest
from dash import no_update

from app.pages import research
from app.pages import stage4_forecast as fc
from erw.agents.stage3_history import _fact_row
from erw.domain.models import StageId
from erw.engine.forecast import default_cases, recalc
from erw.engine.history import base_rates, base_year, history_table
from erw.ingest.xbrl import extract

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "sec" / "companyfacts_nvda.json"

# One callback may touch at most this many component properties. Dash's page engine walks every
# property a pending callback could change, and everything those could trigger in turn, before it runs
# anything; Stage 4's sync callback once touched about 500 and every action near it took seconds.
MAX_PROPERTIES_PER_CALLBACK = 150


@pytest.fixture(scope="module")
def forecast() -> dict[str, Any]:
    facts = [_fact_row(f) for f in extract(json.loads(FIX.read_text(encoding="utf-8")))]
    table = history_table(facts)
    base, rates = base_year(table), base_rates(table)
    return recalc(
        {"schedules": {"base": base, "base_rates": rates}, "assumptions": default_cases(base, rates)}
    )


def test_dash_has_the_redraw_fix():
    """Dash 4.5.0 froze the browser for tens of seconds when a long list was redrawn; 4.5.1 fixed it."""
    version = tuple(int(part) for part in dash.__version__.split(".")[:3])
    assert version >= (4, 5, 1), dash.__version__


def test_only_the_stage_on_screen_is_redrawn():
    # opening a run, changing the stage tab or loading the page (kind None): the selected stage only
    assert research.refresh_needed(None, StageId.HISTORY, "3", None)
    for stage in StageId:
        if stage != StageId.HISTORY:
            assert not research.refresh_needed(None, stage, "3", None), stage
    # something that happened inside a stage always redraws it, on screen or not
    assert research.refresh_needed("save", StageId.FORECAST, "1", None)
    assert research.refresh_needed("approve", StageId.FORECAST, "1", None)
    assert research.refresh_needed("agent-tick", StageId.FORECAST, "1", {"ok": True, "msg": "x"})
    # an empty tick (the store's first value) or a filter of a stage that is not on screen does not
    assert not research.refresh_needed("agent-tick", StageId.FORECAST, "1", None)
    assert not research.refresh_needed("flt-type", StageId.FORECAST, "1", None)
    assert research.refresh_needed("flt-type", StageId.FORECAST, "4", None)


def test_document_list_follows_the_stage_that_is_drawn():
    """One store per run: a stage's list is re-read whenever its panel is drawn for the open run (so a
    document added at an earlier stage is there), and not for stages that are not on screen."""
    from app.components.doc_store import list_needed

    assert list_needed(None, "run_a", "run_a")  # the stage was just drawn for the open run
    assert list_needed({"type": "stage-shown-run", "stage": 3}, "run_a", "run_a")
    assert not list_needed(None, None, "run_a")  # never drawn (not on screen since the page loaded)
    assert not list_needed(None, "run_a", "run_b")  # still drawn for the run that was open before
    assert list_needed(None, None, None)  # no run: the "pick a run" text
    # an upload or an include/exclude click in the stage always redraws its list
    assert list_needed({"type": "stage-doc-tick", "stage": 3}, None, "run_a")
    assert list_needed({"type": "stage-doc-tick", "stage": 3}, "run_a", "run_b")


def _layout_ids(layout: Any) -> tuple[set[str], list[dict[str, Any]]]:
    plain: set[str] = set()
    keyed: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            if "props" in node and "type" in node:
                cid = node["props"].get("id")
                if isinstance(cid, str):
                    plain.add(cid)
                elif isinstance(cid, dict):
                    keyed.append(cid)
            for value in node.values():
                walk(value)

    walk(layout)
    return plain, keyed


def _properties_touched(output_key: str, plain: set[str], keyed: list[dict[str, Any]]) -> int:
    """How many component properties a callback's outputs resolve to in the page as first served
    (a MATCH pattern counts once: the callback runs once per match)."""
    body = output_key[2:-2] if output_key.startswith("..") else output_key
    total = 0
    for part in body.split("..."):
        cid = part.split("@")[0].rpartition(".")[0]
        if not cid.startswith("{"):
            total += cid in plain
            continue
        pattern = json.loads(cid)
        if any(v == ["MATCH"] for v in pattern.values()):
            total += 1
            continue
        total += sum(
            1
            for have in keyed
            if set(have) == set(pattern)
            and all(isinstance(v, list) or have[k] == v for k, v in pattern.items())
        )
    return total


def test_no_callback_touches_hundreds_of_properties(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.main import create_app
    from app.services import _factory

    _factory.cache_clear()
    try:
        app = create_app()
        layout = json.loads(json.dumps(app.layout(), cls=plotly.utils.PlotlyJSONEncoder))
        plain, keyed = _layout_ids(layout)
        widths = {key: _properties_touched(key, plain, keyed) for key in app.callback_map}
        # a per-stage callback that listens to the run or the stage tab runs once for each of the six
        # stages on every change: only the stage callback may, and it returns early (refresh_needed)
        fan_out = [
            key
            for key, cb in app.callback_map.items()
            if '["MATCH"]' in key
            and "stage-status" not in key
            and any(i["id"] in ("research-run", "research-stage-tabs") for i in cb["inputs"])
        ]
    finally:
        _factory.cache_clear()
    assert len(plain) > 100 and len(keyed) > 300  # the page was really read
    assert fan_out == [], fan_out
    widest = max(widths, key=lambda key: widths[key])
    assert widths[widest] <= MAX_PROPERTIES_PER_CALLBACK, (
        f"{widths[widest]} properties in one callback ({widest[:160]}...): split it, or send what "
        "nothing listens to with set_props (see stage4_forecast.unsent)"
    )


def test_stage4_row_settings_are_sent_once_then_only_when_they_change(forecast):
    def state(payload: dict[str, Any]) -> tuple[Any, ...]:
        _sl, _bx, hints = fc.input_values(payload, "base")
        return fc.add_menu(payload), hints, fc.row_styles(payload), fc.slider_props(payload, "base")

    def key_of(component_id: dict[str, str]) -> str:
        return json.dumps(component_id, sort_keys=True)

    menu, updates, sent = fc.unsent(*state(forecast), None)
    assert menu is not no_update
    assert len(updates) == 5 * len(fc.KEYS)  # hint, row, slider, box, label for every input
    by_id = {key_of(cid): props for cid, props in updates}
    _sl, _bx, hints = fc.input_values(forecast, "base")
    styles, props = fc.row_styles(forecast), fc.slider_props(forecast, "base")
    for i, key in enumerate(fc.KEYS):  # what is sent is exactly what the callback used to output
        assert by_id[key_of({"type": fc.SL, "key": key})] == {
            n: props[n][i] for n in ("min", "max", "step", "marks", "disabled")
        }
        assert by_id[key_of({"type": fc.BX, "key": key})] == {"disabled": props["disabled"][i]}
        assert by_id[key_of({"type": fc.LBL, "key": key})] == {"children": props["label"][i]}
        assert by_id[key_of({"type": fc.HINT, "key": key})] == {"children": hints[i]}
        assert by_id[key_of({"type": fc.ROW, "key": key})] == {"style": styles[i]}

    # the same model again (a slider step that changes no row setting): nothing to send
    menu, updates, sent_again = fc.unsent(*state(forecast), sent)
    assert menu is no_update and updates == [] and sent_again == sent

    # the store survives the JSON round trip through the browser
    menu, updates, _ = fc.unsent(*state(forecast), json.loads(json.dumps(sent)))
    assert menu is no_update and updates == []

    # one row's settings change: that row is sent, the others are not
    menu_now, hints, styles, props = state(forecast)
    hints = list(hints)
    hints[0] = "changed hint"
    _, updates, _ = fc.unsent(menu_now, hints, styles, props, sent)
    assert {cid["key"] for cid, _ in updates} == {fc.KEYS[0]} and len(updates) == 5


def test_stage4_values_the_browser_already_shows_are_not_resent():
    assert fc._same_value(0.05, 0.05) and fc._same_value(None, None)
    assert not fc._same_value(0.05, 0.06)
    assert not fc._same_value(None, 0.0) and not fc._same_value(5.0, None)
    assert not fc._same_value(5.0, 5)  # the browser may hold what was typed: send the model's value


@pytest.mark.slow
def test_model_and_stage4_page_stay_fast(forecast):
    """A slider step recalculates the three statements and redraws the Stage 4 tables: tens of
    milliseconds on the development laptop. The limit only catches a many-fold slowdown."""
    recalc(forecast)  # warm any caches
    start = time.perf_counter()
    for _ in range(5):
        fresh = recalc(forecast)
        fc.grid_rows(fresh, "base")
        fc.render(fresh, "base")
        fc.input_values(fresh, "base")
        fc.slider_props(fresh, "base")
    per_step = (time.perf_counter() - start) / 5
    assert per_step < 2.0, f"{per_step:.2f} s per slider step on the server"
