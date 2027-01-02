"""The retail forecast template (erw.engine.retail_model): what it needs, the sales build by mode, the 53rd
week, other income and cost leverage, the order of the cases and the sliders. An invented retailer."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from erw.engine import discount, inputs_catalog
from erw.engine import forecast as fc
from erw.engine import retail_model as rm
from erw.engine.history import base_year, history_table
from tests.unit.engine.retail_fixture import ENDS, LONG, facts, model, sales, store_data
from tests.unit.engine.test_saas_model import ALL_CHECKS

MODES = ("stores", "segments", "comp")


@pytest.fixture(scope="module")
def models() -> dict[str, dict[str, Any]]:
    return {m: model(m) for m in MODES}


def _block(**over: Any) -> tuple[dict[str, Any] | None, str]:
    t = history_table(facts())
    base = base_year(t)
    assert base is not None
    return rm.retail_base(t, store_data(**over), base, "retail")


def _value(p: dict[str, Any], case: str, driver: str) -> dict[str, float]:
    return next(a["values"] for a in p["assumptions"] if a["case"] == case and a["driver"] == driver)


@pytest.mark.parametrize("mode", MODES)
def test_the_mode_follows_what_is_disclosed_and_the_model_checks(
    models: dict[str, dict[str, Any]], mode: str
) -> None:
    p = models[mode]
    assert p["schedules"]["base"]["retail"]["mode"] == mode
    for case, st in p["statements"].items():
        assert st["template"] == "retail", case
    assert p["model_checks"] == ALL_CHECKS


@pytest.mark.parametrize("mode", MODES)
def test_cases_are_in_order(models: dict[str, dict[str, Any]], mode: str) -> None:
    st = models[mode]["statements"]
    for line in ("revenue", "operating_income", "net_income", "eps_diluted"):
        down, base, up = (st[c]["income_statement"][line][1:] for c in ("downside", "base", "upside"))
        assert all(a < b < c for a, b, c in zip(down, base, up, strict=True)), line


@pytest.mark.parametrize("mode", MODES)
def test_sales_add_up(models: dict[str, dict[str, Any]], mode: str) -> None:
    st = models[mode]["statements"]["base"]
    r, rev = st["retail"], st["income_statement"]["revenue"]
    b = r["bridge"]
    for i in range(1, len(rev)):
        assert r["sales"][i] + r["other_income"][i] == pytest.approx(rev[i], abs=0.05)
        assert b["opening"][i] + b["comp_dollars"][i] + b["new_dollars"][i] == pytest.approx(
            b["underlying"][i], abs=0.05
        )
        assert b["underlying"][i] + b["week"][i] == pytest.approx(r["sales"][i], abs=0.05)
    if mode == "segments":
        parts = [s["sales"] for s in r["segments"].values()]
        assert [sum(x) for x in zip(*parts, strict=True)] == pytest.approx(r["sales"], abs=0.1)


def test_the_53rd_week_is_neither_growth_nor_decline() -> None:
    block, _ = _block()
    assert block is not None
    assert block["calendar"]["weeks"]["FY2024"] == 53
    # new stores and the rest gave 3 points every year, the long year and the one after it included
    assert list(block["noncomp"].values()) == pytest.approx([0.03] * 6, abs=0.0005)
    s = sales()[""]
    after = ENDS[ENDS.index(LONG) + 1]
    assert s[after] / s[LONG] - 1 < 0.03 < block["growth52"]["FY2025"]


def test_a_long_year_ahead_has_its_week_on_its_own_line(models: dict[str, dict[str, Any]]) -> None:
    st = models["comp"]["statements"]["base"]
    ahead = models["comp"]["schedules"]["base"]["retail"]["calendar"]["ahead"]
    week = st["retail"]["week"][1:]
    assert [bool(w) for w in week] == [x == 53 for x in ahead] and 53 in ahead


def test_other_income_lifts_gross_margin_only_through_its_share(models: dict[str, dict[str, Any]]) -> None:
    p = copy.deepcopy(models["comp"])
    flat = fc.recalc(p)["statements"]["base"]
    for a in p["assumptions"]:
        if a["driver"] == "other_income_growth":
            a["values"] = {k: v + 0.20 for k, v in a["values"].items()}
    more = fc.recalc(p)["statements"]["base"]
    assert more["retail"]["mix"][1] > flat["retail"]["mix"][1]
    # the same merchandise margin in both
    assert more["retail"]["merch_margin"][1:] == pytest.approx(flat["retail"]["merch_margin"][1:], abs=2e-4)


def test_weak_comparable_sales_raise_the_cost_ratio(models: dict[str, dict[str, Any]]) -> None:
    p = copy.deepcopy(models["comp"])
    at = p["schedules"]["base"]["periods"][0]
    want = _value(p, "base", "fixed_cost_share")[at] * (
        _value(p, "base", "leverage_point")[at] - _value(p, "base", "comp_sales")[at]
    )
    assert p["statements"]["base"]["retail"]["leverage"][1] == pytest.approx(1 + want, abs=1e-4)


def test_what_is_not_disclosed_is_left_out_with_the_reason() -> None:
    block, _ = _block(mode="comp", other=False)
    assert block is not None
    assert {"Other income", "New-store build", "Traffic and ticket"} <= {x["what"] for x in block["excluded"]}
    p = model("comp", other=False)
    assert "other_income_growth" not in {a["driver"] for a in p["assumptions"]}
    assert not any(p["statements"]["base"]["retail"]["other_income"])


def test_no_template_without_its_figures() -> None:
    block, why = _block(rows=[])
    assert block is None and "no comparable sales" in why


def test_the_store_format_decides_the_default_and_the_analyst_can_override_it() -> None:
    block, why = _block(use_template=None)
    assert block is None and "warehouse club" in why  # membership income
    block, why = _block(other=False, use_template=None)
    assert block is None and "big-box" in why
    rows = store_data(other=False)["rows"]
    small = [{**r, "value": r["value"] * 10} if r["key"] == "stores" else r for r in rows]
    block, why = _block(rows=small, use_template=None)
    assert block is None and "mid-size stores" in why and "sales a store" in why
    assert _block(rows=small, use_template=True)[0] is not None
    none = [r for r in rows if r["key"] != "stores"]
    block, why = _block(rows=none, use_template=None)
    assert block is None and "cannot be told" in why


def test_a_format_the_library_switches_on_gets_the_template_unasked(monkeypatch: Any) -> None:
    cfg = copy.deepcopy(rm.settings("retail"))
    cfg["formats"][0]["template"] = True
    monkeypatch.setattr(rm, "settings", lambda _m: cfg)
    assert _block(use_template=None)[0] is not None  # a warehouse club
    assert _block(other=False, use_template=None)[0] is None  # another format


def test_lease_figures_of_another_year_are_not_used() -> None:
    block, _ = _block(leases={"end": "2025-02-01", "operating_liability": 400.0})
    assert block is not None
    assert "operating_liability" not in block["leases"] and "not counted as debt" in block["leases"]["text"]
    block, _ = _block()
    assert block is not None
    assert block["leases"]["leverage_adjusted"] > block["leases"]["leverage"]


@pytest.mark.parametrize("mode", MODES)
def test_sliders_move_the_build(models: dict[str, dict[str, Any]], mode: str) -> None:
    p = models[mode]
    now = discount.read(p, "base")
    assert "retail_comp" in discount.available(p) and now["retail_comp"] is not None
    moved = fc.recalc(discount.write(p, "base", "retail_comp", now["retail_comp"] + 0.02))
    assert discount.read(moved, "base")["retail_comp"] == pytest.approx(now["retail_comp"] + 0.02, abs=1e-4)
    a, b = (x["statements"]["base"]["income_statement"]["revenue"] for x in (p, moved))
    assert b[1] > a[1]
    status = inputs_catalog.status(p)
    assert status["retail_comp"].state == "relevant"
    if mode != "stores":
        assert status["net_new_stores"].state == "na"
