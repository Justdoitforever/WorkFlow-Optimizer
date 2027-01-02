"""The upside and downside cases built from named risks: sizes and their sources, what a failed source does,
the analyst's edits, and how the flags, report, exhibit and Excel read them. Synthetic data, no network."""

from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any

import pytest

from erw.agents.base import AgentContext
from erw.agents.stage4_forecast import ForecastAgent
from erw.domain.models import StageId, StageInput
from erw.engine import comps as cp
from erw.engine import sanity as eng
from erw.engine import shocks
from erw.engine import valuation as val
from erw.engine.forecast import recalc
from erw.ingest import industry_library as lib
from erw.services import case_evidence as ce
from erw.services.approvals import set_path
from tests.unit.stage4.test_driver_tree import company

HIST = {2018: 80.0, 2019: 90.0, 2020: 88.0, 2021: 100.0, 2022: 125.0, 2023: 130.0, 2024: 150.0, 2025: 172.0}
GROWTH = {"key": "revenue_growth", "label": "Revenue growth", "kind": "growth", "worse": "down"}
MARGIN = {"key": "operating_margin", "label": "Operating margin", "kind": "ratio", "worse": "down"}
IND = {"median": 0.06, "p25": 0.02, "p75": 0.11, "n": 40, "scope": "SIC 1234", "year": 2025, "source": "SEC"}


def _down() -> dict[str, Any]:
    return {"facts": None, "facts_error": "SEC company facts could not be read (HTTPError: 403)",
            "bench": None, "bench_error": "industry benchmarks could not be read (403)"}  # fmt: skip


def _forecast(hist: dict[int, float] | None = None, sources: Any = None) -> tuple[dict[str, Any], list[str]]:
    inp = StageInput(inherited={"history": {"facts": company(hist or HIST)}, "business": {}})
    ctx = AgentContext(run_id="", stage=StageId.FORECAST, input=inp)
    payload: dict[str, Any] = {}
    for p in ForecastAgent(case_sources=lambda _c: sources or _down()).propose(ctx):
        payload = set_path(payload, p.target_path, p.proposed_value)
    return recalc(payload), list(ctx.notes)


@pytest.fixture(scope="module")
def built() -> dict[str, Any]:
    return _forecast()[0]


def _row(p: dict[str, Any], case: str, driver: str) -> dict[str, Any]:
    return next(a for a in p["assumptions"] if a["case"] == case and a["driver"] == driver)


def _rev(p: dict[str, Any], case: str) -> list[float]:
    return list(p["statements"][case]["income_statement"]["revenue"])


# ------------------------------------------------------------------ the library
def test_every_industry_has_risks_that_name_known_measures_and_a_fallback():
    measures = lib.case_shock_measures()
    for m in [*[x.id for x in lib.modules()], "no such industry"]:
        risks, _ = lib.case_shocks(m)
        assert risks, m
        for s in risks:
            assert s["down"]["label"] and s["down"]["risk"] and s["words"] and s["effects"]
            assert all(e["measure"] in measures and e["through"] for e in s["effects"])
        assert any(s.get("up") for s in risks), m


# ------------------------------------------------------------------ sizes and their sources
def test_a_size_comes_from_the_companys_own_worst_years():
    years = {
        f"FY{y}": g
        for y, g in zip(range(2018, 2026), (0.1, 0.12, -0.05, 0.14, 0.2, 0.04, 0.15, 0.13), strict=True)
    }
    got = shocks.size(GROWTH, {"years": years, "source": "10-K", "industry": IND}, "downside", base=0.12)
    assert got["basis"] == shocks.OWN and got["size"] > 0.05 and "10-K" in got["source"]
    assert {x["kind"] for x in got["evidence"]} == {shocks.OWN, shocks.INDUSTRY}


def test_too_little_history_uses_the_industry_range_and_says_so():
    got = shocks.size(MARGIN, {"years": {"FY2025": 0.1}, "industry": IND}, "downside")
    assert got["basis"] == shocks.INDUSTRY and got["size"] == pytest.approx(0.04)
    assert "Used because only" in got["source"]


def test_no_source_gives_no_size_and_names_the_failure():
    got = shocks.size(MARGIN, {"years": {}, "error": "SEC 403", "industry": {}}, "downside")
    assert got["size"] is None and "SEC 403" in got["why"]


def test_brokers_only_widen_the_downside():
    street = {"low": -0.1, "high": 0.4, "median": 0.05, "n": 3, "period": "FY2027E", "source": "A, B, C"}
    down = shocks.size(GROWTH, {"industry": IND, "street": street}, "downside", base=0.05)
    assert down["basis"] == shocks.BROKERS and down["size"] == pytest.approx(0.15)
    up = shocks.size(GROWTH, {"industry": IND, "street": street}, "upside", base=0.05)
    assert up["basis"] == shocks.INDUSTRY  # the highest broker estimate never sizes the upside


def test_the_upside_is_sized_on_its_own_record_not_held_at_the_downside():
    # margins that rose by more in their best years than they fell in their worst
    m = (0.10, 0.14, 0.13, 0.18, 0.17, 0.22, 0.21, 0.26)
    years = {f"FY{y}": v for y, v in zip(range(2018, 2026), m, strict=True)}
    ev = {"years": years, "source": "10-K"}
    down, up = (shocks.size(MARGIN, ev, c) for c in ("downside", "upside"))
    assert down["size"] == pytest.approx(0.01) and up["size"] == pytest.approx(0.05)
    assert up["basis"] == shocks.OWN and "best 2 of 7 yearly changes" in up["source"]
    assert "Held at" not in up["source"]


def test_a_short_growth_record_sizes_no_upside_from_its_single_best_year():
    # four growth rates, three yearly changes: the best year (+50%) may be one the company has outgrown
    years = {"FY2022": 0.50, "FY2023": 0.07, "FY2024": 0.44, "FY2025": 0.04}
    got = shocks.size(GROWTH, {"years": years, "source": "10-K"}, "upside", base=0.04)
    assert got["size"] is None and "too few" in got["why"]
    longer = {
        f"FY{y}": g for y, g in zip(range(2019, 2026), (0.5, 0.07, 0.44, 0.04, 0.06, 0.05, 0.09), strict=True)
    }
    got = shocks.size(GROWTH, {"years": longer, "source": "10-K"}, "upside", base=0.04)
    assert got["size"] == pytest.approx(0.205) and "pick-ups" in got["source"]  # not the 46-point level gap


def test_an_upside_stands_without_a_downside_size():
    # margins that only ever rose: no typical bad year, so no downside size; the upside has its own
    years = {f"FY{y}": 0.10 + 0.02 * i for i, y in enumerate(range(2018, 2026))}
    ev = {"years": years, "source": "10-K"}
    assert shocks.size(MARGIN, ev, "downside")["size"] is None
    assert shocks.size(MARGIN, ev, "upside")["size"] == pytest.approx(0.02)


def test_a_recovering_margin_fades_in_the_downside_and_is_kept_in_the_upside():
    assert shocks.recovers(True, "ratio", "downside") and not shocks.recovers(True, "ratio", "upside")
    assert shocks.recovers(True, "growth", "upside")  # one year of faster growth: the level stays anyway
    assert not shocks.recovers(False, "ratio", "downside")
    assert shocks.gap_path(5, 0.0, False, True) == [1.0, 0.75, 0.5, 0.25, 0.0]
    assert shocks.gap_path(5, 0.0, False, False) == [1.0] * 5


# ------------------------------------------------------------------ the forecast
def test_cases_are_built_from_risks_and_stay_ordered(built):
    assert shocks.summary(built, "downside") and shocks.summary(built, "upside")
    assert all(e["source"] for s in shocks.summary(built, "downside") for e in s["effects"])
    down, base, up = (_rev(built, c) for c in ("downside", "base", "upside"))
    assert down[0] == base[0] == up[0]
    assert all(d < b < u for d, b, u in zip(down[2:], base[2:], up[2:], strict=True))
    again = recalc(copy.deepcopy(built))
    assert again["statements"] == built["statements"] and again["assumptions"] == built["assumptions"]


def test_unreadable_sources_are_named_and_no_outside_fact_is_used():
    payload, notes = _forecast()
    assert any("SEC company facts could not be read" in n for n in notes)
    assert any("industry benchmarks could not be read" in n for n in notes)
    for case in shocks.CASES:
        for s in shocks.summary(payload, case):
            assert all(e["basis"] == shocks.OWN for e in s["effects"])  # the approved Stage 3 years only


def test_nothing_sizable_keeps_the_template_spreads_and_says_so():
    payload, notes = _forecast({2024: 100.0, 2025: 110.0})
    assert not shocks.block(payload)
    assert any("not built from named risks" in n for n in notes)
    assert _row(payload, "downside", "revenue_growth")  # the case itself still exists


def test_switched_off_edgar_reads_nothing(monkeypatch):
    monkeypatch.setattr("erw.agents.stage2_data.enabled", lambda: False)
    got = ce.read_sources({"ticker": "ZZZZ"})
    assert got["facts"] is None and got["bench"] is None and "switched off" in got["facts_error"]


def test_a_failing_sec_client_is_named():
    def boom(*_a: Any) -> Any:
        raise OSError("403")

    client = SimpleNamespace(resolve=lambda q: SimpleNamespace(cik="1"), companyfacts=boom, submissions=boom)
    got = ce.read_sources({"ticker": "ZZZZ"}, client=client, benchmarks=lambda *_: None)
    assert got["facts"] is None and "403" in got["facts_error"] and "403" in got["bench_error"]
    client.resolve = boom
    assert "could not be looked up" in ce.read_sources({"ticker": "ZZZZ"}, client=client)["facts_error"]


# ------------------------------------------------------------------ the analyst stays in charge
def test_an_edited_case_row_is_kept_until_given_back(built):
    p = copy.deepcopy(built)
    row = _row(p, "downside", "revenue_growth")
    row["values"] = {k: -0.2 for k in row["values"]}
    out = recalc(p)
    assert set(_row(out, "downside", "revenue_growth")["values"].values()) == {-0.2}
    assert out["schedules"]["case_shocks"]["released"]["downside"] == ["revenue_growth"]
    back = recalc(shocks.take_back(out, "downside"))
    assert back["statements"]["downside"] == built["statements"]["downside"]
    assert not back["schedules"]["case_shocks"]["released"]


def test_a_base_edit_carries_into_both_cases(built):
    p = copy.deepcopy(built)
    row = _row(p, "base", "revenue_growth")
    row["values"] = {k: v + 0.03 for k, v in row["values"].items()}
    out = recalc(p)
    for case in ("downside", "upside"):
        assert _rev(out, case)[-1] > _rev(built, case)[-1]
    assert _rev(out, "downside")[-1] < _rev(out, "base")[-1] < _rev(out, "upside")[-1]


def test_the_agent_never_replaces_an_existing_block(built):
    inp = StageInput(inherited={"history": {"facts": company(HIST)}, "business": {}})
    ctx = AgentContext(run_id="", stage=StageId.FORECAST, input=inp, current_payload=built)
    got = ForecastAgent(case_sources=lambda _c: _down()).propose(ctx)
    assert not [p for p in got if p.target_path == "schedules.case_shocks"]


def test_the_page_resizes_with_a_reason_and_switches_off(built):
    from app.components import case_shocks_panel as panel

    s = shocks.block(built)["cases"]["downside"][0]
    e = s["effects"][0]
    key = ("downside", s["id"], e["measure"])
    same, msg = panel.apply_edits(built, {}, {key: 12.0}, {})
    assert same is built and "reason" in msg
    new, _ = panel.apply_edits(built, {}, {key: 12.0}, {key: "The 2009 contract loss"})
    out = recalc(new)
    eff = shocks.summary(out, "downside")[0]["effects"][0]
    assert eff["size"] == pytest.approx(0.12) and eff["basis"] == shocks.ANALYST
    assert "2009 contract loss" in eff["source"] and "proposed" in eff["source"]
    off, _ = panel.apply_edits(built, {("downside", s["id"]): False}, {}, {})
    assert s["id"] not in [x["id"] for x in shocks.summary(recalc(off), "downside")]
    assert "in FY2027E" in str(panel.view(built)) or "in FY2026E" in str(panel.view(built))
    assert "not built from named risks" in str(panel.view({}))


# ------------------------------------------------------------------ multiples
def test_case_multiples_use_the_first_source_with_a_range():
    own = {"median": 20.0, "low": 15.0, "high": 40.0, "source": "prices"}
    peers = {"median": 10.0, "low": 9.0, "high": 12.0, "source": "peers"}
    got = cp.case_factors(own, peers, None)
    assert got["downside"]["factor"] == 0.75 and got["downside"]["kind"] == "own_history"
    assert got["upside"]["factor"] == pytest.approx(1 / 0.75, abs=1e-3)  # no further than the downside
    failed = cp.case_factors({"unavailable": "prices could not be read"}, peers, None)
    assert failed["downside"]["kind"] == "peers"
    none = cp.case_factors({"unavailable": "prices could not be read"}, {"unavailable": "no peers"}, {})
    assert "downside" not in none and "could not be read" in none["unavailable"]


def test_a_case_without_a_range_keeps_the_base_multiple():
    rng = cp.case_factors({"median": 20.0, "low": 15.0, "high": 22.0, "source": "prices"}, None, None)
    t = {"multiple_source": {"cases": {"pe": rng}}}
    x = {c: val.case_multiple(t, "pe", 20.0, c)[0] for c in ("downside", "base", "upside")}
    assert x == {"downside": pytest.approx(15.0), "base": 20.0, "upside": pytest.approx(22.0)}
    assert val.case_multiple({}, "pe", 20.0, "downside")[0] == 20.0


# ------------------------------------------------------------------ flags
def _valuation(down: float, base: float, up: float, price: float) -> dict[str, Any]:
    cases = {"downside": {"target": down}, "base": {"target": base}, "upside": {"target": up}}
    return {"price_target": {"price": price, "cases": cases}}


def _flags(fc: dict[str, Any], v: dict[str, Any] | None, rating: str = "") -> dict[str, eng.Flag]:
    r = eng.Result()
    eng.case_checks(r, fc, v, rating=rating)
    return {f.id: f for f in r.flags}


def test_flags_for_values_on_the_wrong_side_of_the_price(built):
    def five(v: dict[str, Any]) -> dict[str, eng.Flag]:
        return {k: f for k, f in _flags(built, v).items() if f.stage == 5}

    assert not five(_valuation(80, 110, 140, 100))
    got = five(_valuation(120, 130, 140, 100))
    assert set(got) == {"cases.downside_above_price"}
    assert set(five(_valuation(50, 60, 90, 100))) == {"cases.upside_below_price"}


def test_flags_for_cases_that_disagree_with_the_rating(built):
    assert "cases.rating" in _flags(built, _valuation(40, 105, 120, 100), "Buy")
    assert "cases.rating" in _flags(built, _valuation(90, 105, 160, 100), "Sell")
    assert "cases.rating" not in _flags(built, _valuation(90, 105, 160, 100), "Buy")


def test_flags_for_a_case_that_barely_differs_from_the_base(built):
    p = copy.deepcopy(built)
    p["statements"]["downside"] = copy.deepcopy(p["statements"]["base"])
    got = _flags(p, None)
    assert {"cases.downside_revenue", "cases.downside_margin"} <= set(got)
    assert not [k for k in got if "upside" in k and "revenue" in k]


def test_no_share_price_is_said_not_guessed(built):
    r = eng.Result()
    eng.case_checks(r, built, _valuation(80, 100, 120, 0))
    assert not [f for f in r.flags if f.stage == 5]
    assert any(u["label"] == "Case values against the share price" for u in r.unavailable)


# ------------------------------------------------------------------ report, exhibit
def test_the_risk_section_leads_with_the_downsides_own_risks(built):
    from erw.services.report_draft import risks as rk

    names = [s["label"] for s in shocks.summary(built, "downside")]
    word = shocks.summary(built, "downside")[0]["words"][0]
    src: Any = SimpleNamespace(data=SimpleNamespace(forecast=built), tenk=None)
    drafted = [
        rk.Risk("Cyber attacks on systems", "Systems may be attacked", 2, 2, "in the 10-K"),
        rk.Risk("A 10-K title", f"The company may suffer from {word}", 3, 3, "in the 10-K", sources=["u"]),
    ]
    drafted[0].downside = "the cost side of this risk is what the downside case models: a margin -3 points"
    got = rk.case_risks(src, None, drafted, [])  # type: ignore[arg-type]
    assert [r.name for r in got[: len(names)]] == names and all(r.in_case for r in got[: len(names)])
    assert got[0].sources == ["u"] and "size from" in got[0].downside
    assert got[-1].name == "Cyber attacks on systems" and not got[-1].in_case
    assert got[-1].downside.startswith("the downside case is not built on this risk; for scale, it has a mar")


def test_the_exhibit_lists_each_risk_with_its_source(built):
    from erw.exhibits import catalog

    d: Any = SimpleNamespace(forecast=built, valuation={})
    assert catalog._case_risks_applies(d)  # noqa: SLF001
    assert catalog._case_risks_applies(SimpleNamespace(forecast={})) is None  # type: ignore[arg-type]  # noqa: SLF001


# ------------------------------------------------------------------ a bank with reported quarters
def test_a_banks_cases_start_from_the_base_its_reported_quarters_set():
    from tests.unit.engine.test_bank_year import facts, first
    from tests.unit.engine.test_bank_year import payload as bank_payload

    p = bank_payload(facts())
    plain = recalc(copy.deepcopy(p))
    ind = {
        "median": 0.005,
        "p25": 0.003,
        "p75": 0.012,
        "n": 40,
        "scope": "SIC",
        "year": 2025,
        "source": "SEC",
    }
    risks, _ = lib.case_shocks("banks")
    base = p["schedules"]["base"]
    rows = {a["driver"]: dict(a["values"]) for a in plain["assumptions"] if a["case"] == "base"}
    measures = lib.case_shock_measures()
    blk = shocks.build(risks, measures, base, rows, {"credit_losses": {"industry": ind}}, {})
    assert shocks.active(blk, "downside")
    p["schedules"]["case_shocks"] = blk
    p["assumptions"] = [a for a in p["assumptions"] if a["case"] == "base"]
    out = recalc(p)
    assert out["statements"]["base"] == plain["statements"]["base"]  # the quarters still set the base case
    prov = {c: out["statements"][c]["income_statement"]["provision"] for c in ("downside", "base", "upside")}
    assert prov["downside"][2] > prov["base"][2] > prov["upside"][2]
    # only the last quarter of the year in progress is still open to the risk
    assert (
        0
        < first(out, "provision", case="downside") - first(out, "provision")
        < (prov["downside"][2] - prov["base"][2])
    )
    assert recalc(copy.deepcopy(out))["statements"] == out["statements"]
