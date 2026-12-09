"""The SaaS forecast template (erw.engine.saas_model): chosen by the industry module, revenue built from the
measure the company itself reports (ARR, net revenue retention, current RPO, else subscription revenue),
balanced, cases in order, and nothing the company does not report is estimated. CRWD (ARR), SNOW
(usage-based, NRR), CRM (cRPO, no ARR) and ADBE (ARR for one year only) companyfacts fixtures."""

from __future__ import annotations

from typing import Any

import pytest

from erw.agents.base import AgentContext
from erw.agents.stage4_forecast import ForecastAgent
from erw.domain.models import StageId, StageInput
from erw.engine import forecast as fc
from erw.engine import saas_model as sm
from erw.engine.history import base_rates, base_year, history_table
from erw.ingest import industry_library
from tests.unit.engine.saas_fixture import saas_facts

NAMES = {
    "crwd": "CrowdStrike Holdings, Inc.",
    "snow": "Snowflake Inc.",
    "crm": "Salesforce, Inc.",
    "adbe": "Adobe Inc.",
}
ALL_CHECKS = {
    "all_drivers_complete": True,
    "balance_sheet_balances": True,
    "cash_ties": True,
    "retained_earnings_roll_forward": True,
    "fcf_reconciles": True,
    "cash_never_negative": True,
}


def _model(
    ticker: str, facts: list[dict[str, Any]] | None = None, company: str | None = None
) -> dict[str, Any]:
    facts = saas_facts(ticker) if facts is None else facts
    t = history_table(facts)
    base = base_year(t)
    assert base is not None
    s = sm.saas_base(t, facts, base, NAMES.get(ticker, "") if company is None else company)
    base["template"], base["saas"] = sm.TEMPLATE, s
    sm.base_fields(t, s, base)
    rates = {**base_rates(t), **sm.saas_rates(t, s)}
    payload = {
        "schedules": {"base": base, "base_rates": rates},
        "assumptions": fc.default_cases(base, rates, {"value": 300.0, "date": "2026-12-01"}),
        "case_weights": {"base": 0.5, "upside": 0.25, "downside": 0.25},
    }
    return fc.recalc(payload)


@pytest.fixture(scope="module")
def models() -> dict[str, dict[str, Any]]:
    return {tk: _model(tk) for tk in NAMES}


def _saas(out: dict[str, Any], case: str = "base") -> dict[str, Any]:
    block: dict[str, Any] = out["statements"][case]["saas"]
    return block


def _not_reported(out: dict[str, Any]) -> set[str]:
    return {x["item"] for x in out["schedules"]["base"]["saas"]["not_reported"]}


def test_the_industry_library_picks_the_saas_template_for_software_saas_only() -> None:
    assert industry_library.forecast_template("software_saas") == "saas"
    for other in ("banks", "semiconductors", "retail", "software", "", None):
        assert industry_library.forecast_template(other) != "saas"


@pytest.mark.parametrize("ticker", list(NAMES))
def test_every_check_passes_and_the_cases_are_in_order(models: dict[str, Any], ticker: str) -> None:
    out = models[ticker]
    assert out["model_checks"] == ALL_CHECKS
    assert out["schedules"]["scenario_checks"] == []
    inc = {c: out["statements"][c]["income_statement"] for c in ("base", "upside", "downside")}
    for line in ("revenue", "operating_income", "eps_diluted"):
        up, base, down = (inc[c][line][-1] for c in ("upside", "base", "downside"))
        assert up > base > down, (ticker, line)
    st = out["statements"]["base"]
    assert st["template"] == "saas" and st["model"] == "linked-v1"


def test_crowdstrike_bridges_its_own_arr(models: dict[str, Any]) -> None:
    out = models["crwd"]
    s = out["schedules"]["base"]["saas"]
    assert s["revenue_mode"] == "arr" and s["revenue_line"] == "sub"
    arr = _saas(out)["arr"]
    assert arr["ending"][0] == pytest.approx(5252.751)  # the 10-K's ending ARR, $M
    assert arr["beginning"][1] == pytest.approx(arr["ending"][0])
    for i in range(1, len(arr["ending"])):
        # no gross retention reported: churn is not split out, expansion is net of it
        assert arr["churn"][i] is None
        assert arr["beginning"][i] + arr["new"][i] + arr["expansion"][i] == pytest.approx(
            arr["ending"][i], abs=0.5
        )
        assert arr["beginning"][i] + arr["net_new"][i] == pytest.approx(arr["ending"][i], abs=0.5)
    # recurring revenue = average ARR x the company's own conversion
    rev = _saas(out)["revenue"]
    for i in range(1, len(arr["ending"])):
        avg = (arr["beginning"][i] + arr["ending"][i]) / 2
        assert rev["subscription"][i] == pytest.approx(avg * arr["conversion"][i], rel=1e-3)
    assert s["mix"]["labels"] == {"sub": "Subscription", "svc": "Professional services"}
    # CrowdStrike reports no gross retention or RPO in these lines: not modelled, said so
    assert {"Gross revenue retention", "Current RPO", "RPO"} <= _not_reported(out)
    assert all(v is None for v in arr["grr"])


def test_snowflake_uses_net_revenue_retention_and_ignores_subset_customer_counts(
    models: dict[str, Any],
) -> None:
    out = models["snow"]
    s = out["schedules"]["base"]["saas"]
    assert s["revenue_mode"] == "retention"
    assert s["nrr"]["by_year"]["FY2026"] == pytest.approx(1.25)
    # "customers > $1M in trailing 12-month product revenue" is a subset, never the customer count
    assert s["customers"]["by_year"]["FY2026"] == pytest.approx(13_328)
    assert "ARR" in _not_reported(out) and not _saas(out)["arr"]


def test_salesforce_without_arr_builds_revenue_from_current_rpo(models: dict[str, Any]) -> None:
    out = models["crm"]
    s = out["schedules"]["base"]["saas"]
    assert s["revenue_mode"] == "crpo"
    assert s["crpo"]["by_year"]["FY2026"] == pytest.approx(35_100)
    assert "ARR" in _not_reported(out) and not _saas(out)["arr"]
    assert _saas(out)["rpo"]["crpo"][0] == pytest.approx(35_100)


def test_adobe_arr_for_one_year_is_read_but_not_bridged(models: dict[str, Any]) -> None:
    out = models["adbe"]
    s = out["schedules"]["base"]["saas"]
    assert s["arr"]["by_year"] == {"FY2025": pytest.approx(25_200)}  # "Total Adobe ARR"
    assert s["revenue_mode"] == "subscription"
    assert "ARR bridge" in _not_reported(out) and not _saas(out)["arr"]


def test_saas_lines_carry_through(models: dict[str, Any]) -> None:
    for ticker, out in models.items():
        blk = _saas(out)
        bill = blk["billings"]
        for i in range(1, len(bill["billings"])):
            assert bill["billings"][i] == pytest.approx(
                bill["revenue"][i] + bill["change_deferred"][i], abs=0.5
            )
        cash = blk["cash"]
        for f, s_, less in zip(cash["fcf"][1:], cash["sbc"][1:], cash["fcf_less_sbc"][1:], strict=True):
            assert less == pytest.approx(f - s_, abs=0.5), ticker
        for g, m, r40 in zip(
            cash["revenue_growth"][1:], cash["fcf_margin"][1:], cash["rule_of_40"][1:], strict=True
        ):
            assert r40 == pytest.approx(g + m, abs=1e-3), ticker
        sh = blk["shares"]
        assert all(v > 0 for v in sh["sbc_issued"][1:]), ticker  # SBC is paid in shares: they dilute
        inc = out["statements"]["base"]["income_statement"]
        assert {"subscription_revenue", "services_revenue", "sales_marketing", "general_admin"} <= set(inc)


def test_without_kpi_lines_no_arr_retention_or_rpo_is_made_up() -> None:
    for ticker in ("crwd", "snow", "crm"):
        out = _model(ticker, saas_facts(ticker, kpis=False))
        s = out["schedules"]["base"]["saas"]
        assert s["revenue_mode"] == "subscription", ticker
        assert not s.get("arr") and not s.get("nrr") and not s.get("crpo"), ticker
        assert {"ARR", "Net revenue retention", "Current RPO"} <= _not_reported(out), ticker
        blk = _saas(out)
        assert not blk["arr"] and all(v is None for v in blk["unit_economics"]["gross_retention"])
        assert out["model_checks"] == ALL_CHECKS


def _with_kpi(ticker: str, label: str, status: str = "approved") -> list[dict[str, Any]]:
    facts = saas_facts(ticker, kpis=False)
    for date, v in (("2025-01-31", 4000.0), ("2026-01-31", 5000.0)):
        facts.append(
            {
                "line_item": "doc.segments.custom",
                "line_label": label,
                "statement": "segments",
                "period": f"at {date}",
                "value": v,
                "unit": "USD",
                "scale": 1_000_000,
                "status": status,
                "source": "test",
            }
        )
    return facts


@pytest.mark.parametrize(
    "label",
    ["AI-first ending ARR", "Digital Media ARR", "Net new ARR", "Total Adobe ARR", "ARR per customer"],
)
def test_a_subset_or_another_companys_arr_is_never_the_companys_arr(label: str) -> None:
    facts = _with_kpi("crwd", label)
    t = history_table(facts)
    got = sm.kpi_series(t, facts, list(t.fy_ends), "CrowdStrike Holdings, Inc.")
    assert "arr" not in got


def test_an_unapproved_kpi_is_not_used() -> None:
    facts = _with_kpi("crwd", "Ending ARR", status="proposed")
    t = history_table(facts)
    assert "arr" not in sm.kpi_series(t, facts, list(t.fy_ends), "CrowdStrike Holdings, Inc.")
    facts = _with_kpi("crwd", "Ending ARR")
    t = history_table(facts)
    assert sm.kpi_series(t, facts, list(t.fy_ends), "CrowdStrike Holdings, Inc.")["arr"]["values"] == {
        "2025-01-31": pytest.approx(4000.0),
        "2026-01-31": pytest.approx(5000.0),
    }


def test_singular_and_plural_wordings_match() -> None:
    assert sm._norm("Current remaining performance obligations") == sm._norm(
        "Current remaining performance obligation"
    )
    assert sm._norm("Total ending ARR") == "arr"


def test_a_loss_making_upside_does_not_lose_more_than_the_base(models: dict[str, Any]) -> None:
    out = models["snow"]
    inc = {c: out["statements"][c]["income_statement"] for c in ("base", "upside", "downside")}
    for i in range(1, len(inc["base"]["revenue"])):
        assert inc["upside"]["operating_income"][i] > inc["base"]["operating_income"][i]
        assert inc["upside"]["eps_diluted"][i] > inc["base"]["eps_diluted"][i]
        assert inc["downside"]["eps_diluted"][i] < inc["base"]["eps_diluted"][i]


def test_buybacks_default_to_no_more_than_free_cash_flow(models: dict[str, Any]) -> None:
    # Snowflake bought back more than its FCF in FY2025 (from its cash pile): not a run-rate
    vals = [a for a in models["snow"]["assumptions"] if a["driver"] == "buyback_fcf_pct"]
    assert vals and all(v <= 1.0 for a in vals for v in a["values"].values())


# ------------------------------------------------------------------ the agent
def _ctx(pack: str, facts: list[dict[str, Any]], name: str = "") -> AgentContext:
    inp = StageInput(
        inherited={
            "brief": {"company": {"ticker": "", "name": name}},
            "business": {"industry_pack_id": pack},
            "history": {"facts": facts, "lines": []},
        }
    )
    return AgentContext(run_id="r", stage=StageId.FORECAST, input=inp)


def _proposed(props: list[Any], path: str) -> Any:
    return next((p.proposed_value for p in props if p.target_path == path), None)


def test_agent_uses_the_saas_template_for_software_saas_and_says_what_is_not_reported() -> None:
    ctx = _ctx("software_saas", saas_facts("crwd"), NAMES["crwd"])
    props = ForecastAgent(price_fetch=lambda *a, **k: []).propose(ctx)
    base = _proposed(props, "schedules.base")
    assert base["template"] == "saas" and base["saas"]["revenue_mode"] == "arr"
    drivers = {a["driver"] for p in props if p.target_path == "assumptions[]" for a in p.proposed_value}
    assert {"arr_nrr", "new_logo_pct", "arr_conversion", "sm_pct", "ga_pct", "deferred_pct"} <= drivers
    assert "revenue_growth" not in drivers
    assert any(
        "Not reported, so not modelled or estimated" in n and "Gross revenue retention" in n
        for n in ctx.notes
    )


def test_agent_keeps_the_general_model_for_other_industries() -> None:
    props = ForecastAgent(price_fetch=lambda *a, **k: []).propose(_ctx("semiconductors", saas_facts("crwd")))
    base = _proposed(props, "schedules.base")
    assert "template" not in base and "saas" not in base


def test_a_general_company_has_no_saas_drivers_or_lines() -> None:
    t = history_table(saas_facts("adbe", kpis=False))
    base, rates = base_year(t), base_rates(t)
    assert base is not None
    out = fc.recalc(
        {"schedules": {"base": base, "base_rates": rates}, "assumptions": fc.default_cases(base, rates)}
    )
    drivers = {a["driver"] for a in out["assumptions"]}
    assert not drivers & set(sm.SPECS) and not drivers & {"deferred_pct", "buyback_fcf_pct"}
    st = out["statements"]["base"]
    assert "saas" not in st and "deferred_revenue" not in st["balance_sheet"]


# ------------------------------------------------------------------ sliders
def test_sliders_shown_follow_the_saas_build(models: dict[str, Any]) -> None:
    from erw.engine import discount as disc
    from erw.engine import inputs_catalog as catalog

    crwd = set(catalog.shown(models["crwd"]))
    # one slider each for the build's growth driver, retention and conversion (set on CrowdStrike's own
    # drivers: new-logo ARR, ARR NRR, revenue / average ARR)
    assert {"saas_growth", "saas_retention", "saas_coverage", "sm_pct", "ga_pct", "deferred_pct"} <= crwd
    assert {"buyback_fcf_pct", "subscription_gm", "services_gm", "tax_rate"} <= crwd
    # no growth_y1 (revenue is built from ARR), no S&G&A total, no measure CrowdStrike does not report
    assert not crwd & {"growth_y1", "opex_pct", "sga_pct", "arr_grr", "crpo_growth", "loan_growth", "nim"}
    crm = set(catalog.shown(models["crm"]))
    assert {"saas_growth", "saas_coverage"} <= crm and "saas_retention" not in crm  # CRM reports no NRR
    assert disc.read(models["crm"], "base")["saas_growth"] == pytest.approx(
        fc._drivers_by_case(models["crm"]["assumptions"])["base"]["crpo_growth"][
            models["crm"]["schedules"]["base"]["periods"][0]
        ]
    )


def test_a_growth_slider_moves_the_first_year_and_keeps_the_fade(models: dict[str, Any]) -> None:
    from erw.engine import discount as disc

    out = models["crwd"]
    periods = out["schedules"]["base"]["periods"]
    before = fc._drivers_by_case(out["assumptions"])["base"]["arr_nrr"]
    moved = fc.recalc(disc.write(out, "base", "saas_retention", 1.25))  # CrowdStrike: ARR NRR
    vals = fc._drivers_by_case(moved["assumptions"])["base"]["arr_nrr"]
    assert vals[periods[0]] == pytest.approx(1.25) and vals[periods[-1]] == pytest.approx(before[periods[-1]])
    a0 = _saas(out)["arr"]["ending"][1]
    assert _saas(moved)["arr"]["ending"][1] > a0
    assert (
        moved["statements"]["base"]["income_statement"]["revenue"][1]
        > (out["statements"]["base"]["income_statement"]["revenue"][1])
    )
    # S&M is a flat rate: every year moves, operating income falls
    more_sm = fc.recalc(disc.write(out, "base", "sm_pct", 0.5))
    assert all(
        v == pytest.approx(0.5)
        for v in fc._drivers_by_case(more_sm["assumptions"])["base"]["sm_pct"].values()
    )
    assert (
        more_sm["statements"]["base"]["income_statement"]["operating_income"][1]
        < out["statements"]["base"]["income_statement"]["operating_income"][1]
    )
    assert more_sm["model_checks"]["balance_sheet_balances"]


def test_arr_only_for_later_quarters_is_not_used_and_the_note_says_what_stage3_holds() -> None:
    facts = saas_facts("crwd", kpis=False)
    for q, v in (("Q2 FY2027", 5800.0), ("Q3 FY2027", 6000.0)):
        facts.append(
            {
                "line_item": "doc.segments.arr",
                "line_label": "Total ending ARR",
                "statement": "segments",
                "period": q,
                "value": v,
                "unit": "USD",
                "scale": 1_000_000,
                "status": "approved",
                "source": "test",
            }
        )
    out = _model("crwd", facts)
    s = out["schedules"]["base"]["saas"]
    assert s["revenue_mode"] != "arr" and not s.get("arr")
    why = next(x["why"] for x in s["not_reported"] if x["item"] == "ARR")
    assert "Q2 FY2027" in why and "not at a fiscal year end" in why
    assert "no ARR line" not in why
