"""The SaaS forecast template (erw.engine.saas_model): chosen by the industry module, revenue built from the
measure the company itself reports (ARR, net revenue retention, current RPO, else subscription revenue),
balanced, cases in order, and nothing the company does not report is estimated. CRWD (ARR), SNOW
(usage-based, NRR), CRM (cRPO, no ARR) and ADBE (ARR for one year only) companyfacts fixtures."""

from __future__ import annotations

import copy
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


def test_a_retention_fade_below_the_own_range_says_why_and_never_blocks_approval(
    models: dict[str, Any],
) -> None:
    # NRR fades with growth by design, so later years fall below the company's own reported range; the
    # outlier check flagged it with no reason and Stage 4 could not be approved (Snowflake, CrowdStrike)
    seen = 0
    for ticker in ("snow", "crwd"):
        for a in models[ticker]["assumptions"]:
            if a["driver"] in ("rev_nrr", "arr_nrr"):
                seen += 1
                assert "Retention fades with growth by design" in a["outlier_justification"], ticker
                if a["is_outlier"]:
                    assert a["outlier_justification"].startswith("Last NRR"), (ticker, a["case"])
    assert seen >= 6  # three cases for each company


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


def _sm(out: dict[str, Any], case: str = "base") -> dict[str, Any]:
    return next(a for a in out["assumptions"] if a["driver"] == "sm_pct" and a["case"] == case)


def test_sales_and_marketing_falls_with_scale_toward_a_mature_level(models: dict[str, Any]) -> None:
    # Snowflake spent 44% of revenue on S&M in FY2026, falling about 3 points a year: practice is operating
    # leverage at that pace, not the FY2026 ratio held for five years (which widened the loss every year)
    snow = models["snow"]
    row = _sm(snow)
    vals = list(row["values"].values())
    last = snow["schedules"]["base_rates"]["sm_pct"]["last"]
    assert vals[0] < last and all(b < a for a, b in zip(vals, vals[1:], strict=False))
    assert vals[-1] >= 0.25 and "Operating leverage" in row["method"] and "own S&M fell" in row["method"]
    inc = snow["statements"]["base"]["income_statement"]
    margins = [o / r for o, r in zip(inc["operating_income"], inc["revenue"], strict=True)]
    assert all(b > a for a, b in zip(margins, margins[1:], strict=False))
    # Salesforce falls faster than five years allow before the floor: it stops at the mature level
    assert list(_sm(models["crm"])["values"].values())[-1] == pytest.approx(0.25)
    # the cases keep their margin shift around the base path
    up, down = _sm(snow, "upside")["values"], _sm(snow, "downside")["values"]
    assert all(up[p] < row["values"][p] < down[p] for p in row["values"])


def test_sales_and_marketing_already_at_a_mature_level_or_without_defaults_is_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rates = {"sm_pct": {"by_year": {"FY2024": 0.22, "FY2025": 0.21}, "last": 0.21}}
    assert sm.sm_leverage(rates, ["FY2026E", "FY2027E"]) is None
    high = {"sm_pct": {"by_year": {"FY2024": 0.42, "FY2025": 0.40}, "last": 0.40}}
    vals, method, _ = sm.sm_leverage(high, ["FY2026E", "FY2027E"]) or ([], "", "")
    assert vals == [pytest.approx(0.38), pytest.approx(0.36)] and "fell 2.0%" in method
    monkeypatch.setattr(industry_library, "operating_leverage", lambda module_id: {})
    assert sm.sm_leverage(high, ["FY2026E", "FY2027E"]) is None  # no industry defaults: last year is held


def test_research_and_admin_costs_also_gain_leverage_toward_mature_levels(models: dict[str, Any]) -> None:
    # CRWD R&D 28.8% has been rising: it still falls at the library's slowest pace, 0.5% a year; CRM's R&D
    # (14.4%) and G&A (7.2%) are already at mature software levels and are held
    def row(tk: str, drv: str) -> dict[str, Any]:
        return next(a for a in models[tk]["assumptions"] if a["driver"] == drv and a["case"] == "base")

    rd = list(row("crwd", "rd_pct")["values"].values())
    assert rd[0] == pytest.approx(0.2828, abs=1e-3) and rd[-1] == pytest.approx(0.2628, abs=1e-3)
    assert "did not fall" in row("crwd", "rd_pct")["method"] and "R&D" in row("crwd", "rd_pct")["method"]
    ga = list(row("crwd", "ga_pct")["values"].values())
    assert ga[-1] < ga[0]
    for drv in ("rd_pct", "ga_pct"):
        assert row("crm", drv)["method"].startswith("Last year")
    adbe = list(row("adbe", "rd_pct")["values"].values())
    assert adbe[-1] == pytest.approx(0.16)  # stops at the mature level
    inc = models["crwd"]["statements"]["base"]["income_statement"]
    margins = [o / r for o, r in zip(inc["operating_income"], inc["revenue"], strict=True)]
    assert margins[-1] > margins[1] + 0.05  # scale shows in the GAAP margin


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


def test_a_high_growth_company_fades_over_ten_years_not_five(models: dict[str, Any]) -> None:
    # CrowdStrike's ARR grew 23.8% in FY2026: practitioners fade that over about ten years (the Stage 5 SaaS
    # DCF continues the fade after the explicit years), not to 3% within five
    rows = {
        a["driver"]: list(a["values"].values())
        for a in models["crwd"]["assumptions"]
        if a["case"] == "base" and a["driver"] in ("arr_nrr", "new_logo_pct")
    }
    growth = [n - 1 + new for n, new in zip(rows["arr_nrr"], rows["new_logo_pct"], strict=True)]
    assert growth[0] == pytest.approx(0.238 - (0.238 - 0.03) / 10, abs=0.002)
    assert growth[-1] > 0.12
    nrr = next(a for a in models["crwd"]["assumptions"] if a["driver"] == "arr_nrr" and a["case"] == "base")
    assert "over 10 years" in nrr["method"]
    # Adobe's subscription revenue grows below the high-growth rate: it reaches 3% by the last forecast year
    adbe = next(
        a
        for a in models["adbe"]["assumptions"]
        if a["driver"] == "subscription_growth" and a["case"] == "base"
    )
    assert list(adbe["values"].values())[-1] == pytest.approx(0.03)
    assert "by the last forecast year" in adbe["method"]


def test_the_current_year_sets_the_first_year_from_the_reported_quarters(models: dict[str, Any]) -> None:
    # CrowdStrike FY2027: Q1-Q3 reported 4,440; the ARR build alone gave a fourth quarter below the third
    out = copy.deepcopy(models["crwd"])
    out["schedules"]["current_year"] = {
        "fy": "FY2027",
        "period": "FY2027E",
        "line": "revenue",
        "apply": True,
        "quarters": {"Q1 FY2027": 1385.629, "Q2 FY2027": 1470.897, "Q3 FY2027": 1583.419},
        "prior": {"Q1 FY2026": 1103.434, "Q2 FY2026": 1168.952, "Q3 FY2026": 1234.244, "Q4 FY2026": 1305.375},
    }
    arr_before = _saas(out)["arr"]["ending"]
    new = fc.recalc(out)
    ytd = 1385.629 + 1470.897 + 1583.419
    q4 = 1305.375 * (ytd / (1103.434 + 1168.952 + 1234.244))
    for case, k in (("base", 1.0), ("upside", 1.02), ("downside", 0.98)):
        rev = new["statements"][case]["income_statement"]["revenue"][1]
        assert rev == pytest.approx(ytd + q4 * k, rel=1e-4), case
    assert _saas(new)["arr"]["ending"] == pytest.approx(arr_before)  # ARR growth stays the lever
    row = next(a for a in new["assumptions"] if a["driver"] == "arr_conversion" and a["case"] == "base")
    assert row["method"].startswith("Current year from reported quarters")
    conv = list(row["values"].values())
    assert all(v == pytest.approx(conv[0]) for v in conv)  # the ratio holds: no second-year dip in growth
    growth = new["statements"]["base"]["saas"]["cash"]["revenue_growth"]
    assert growth[2] > growth[3] - 0.01
    # later years of every case convert ARR at the base case's level: less ARR, less revenue
    for case in ("upside", "downside"):
        r = next(a for a in new["assumptions"] if a["driver"] == "arr_conversion" and a["case"] == case)
        later = list(r["values"].values())[1:]
        assert all(v == pytest.approx(conv[0]) for v in later), case
        assert r["outlier_justification"].startswith("FY2027E is set by the quarters reported so far")
    rev = {c: new["statements"][c]["income_statement"]["revenue"] for c in ("upside", "base", "downside")}
    assert rev["upside"][-1] > rev["base"][-1] > rev["downside"][-1]
    # a default the template chose for a stated reason is never left as an unexplained outlier
    for a in new["assumptions"]:
        if a["is_outlier"] and a["driver"] in ("arr_conversion", "sm_pct"):
            assert a["outlier_justification"].strip(), (a["case"], a["driver"])
    up_sm = next(a for a in new["assumptions"] if a["driver"] == "sm_pct" and a["case"] == "upside")
    assert up_sm["is_outlier"] and up_sm["outlier_justification"].startswith("Operating leverage")
    assert new["schedules"]["quarters"]["base"]["rows"][0]["revenue"] == pytest.approx(q4, rel=1e-4)
    # off: the annual drivers set the year again
    out2 = copy.deepcopy(new)
    out2["schedules"]["current_year"]["apply"] = False
    assert fc.recalc(out2)["statements"]["base"]["income_statement"]["revenue"][1] == pytest.approx(
        out["statements"]["base"]["income_statement"]["revenue"][1], rel=0.05
    )


def test_a_quarter_end_balance_never_stands_in_for_the_fiscal_year() -> None:
    """CRWD's year ends in January: Oct 2026 (Q3 FY2027) and Jan 2026 (FY2026) both start "2026". The yearly
    deferred revenue (and RPO, KPI) history keeps the fiscal year end, so the deferred ratio and billings
    start from the same balance as the base year."""
    facts = saas_facts("crwd")
    row = next(
        x
        for x in facts
        if x["line_item"].endswith("contractwithcustomerliabilitycurrent") and "2026-01-31" in x["period"]
    )
    facts.append({**row, "period": "at 2026-10-31", "value": 3651.063})
    out = _model("crwd", facts)
    d = out["schedules"]["base"]["saas"]["deferred"]
    assert d["current"] == pytest.approx(3421.051)
    assert d["history"]["current"]["FY2026"] == pytest.approx(3421.051)
    rate = out["schedules"]["base_rates"]["deferred_pct"]["by_year"]["FY2026"]
    assert rate == pytest.approx(3421.051 / out["schedules"]["base"]["revenue"], rel=1e-3)


def test_a_year_in_progress_block_for_another_year_is_never_applied(models: dict[str, Any]) -> None:
    # the first forecast year is FY2027E; a block left from FY2026 (the base year moved on) would set
    # FY2027E to FY2026's estimate. It is taken out, the year stays with the annual drivers, a note says so
    from erw.engine import quarters as qt

    plain = fc.recalc(copy.deepcopy(models["crwd"]))
    out = copy.deepcopy(models["crwd"])
    first = out["schedules"]["base"]["periods"][0]
    assert first == "FY2027E"
    out["schedules"]["current_year"] = {
        "fy": "FY2026",
        "period": "FY2026E",
        "line": "revenue",
        "apply": True,
        "quarters": {"Q1 FY2026": 1103.434, "Q2 FY2026": 1168.952, "Q3 FY2026": 1234.244},
        "prior": {"Q1 FY2025": 921.0, "Q2 FY2025": 963.9, "Q3 FY2025": 1010.2, "Q4 FY2025": 1058.5},
    }
    new = fc.recalc(out)
    assert "current_year" not in new["schedules"] and "quarters" not in new["schedules"]
    note = new["schedules"][qt.RETIRED]
    assert note["fy"] == "FY2026" and note["first"] == first
    assert "FY2026" in note["reason"] and "not applied to FY2027E" in note["reason"]
    for case in new["statements"]:
        assert new["statements"][case]["income_statement"]["revenue"] == pytest.approx(
            plain["statements"][case]["income_statement"]["revenue"]
        ), case
    assert [a["values"] for a in new["assumptions"]] == [a["values"] for a in plain["assumptions"]]
    # the note stays while the year has no block of its own, and goes when one is in place
    assert qt.RETIRED in fc.recalc(new)["schedules"]
    new["schedules"]["current_year"] = {"fy": "FY2027", "period": "FY2027E", "quarters": {}, "apply": False}
    assert qt.RETIRED not in fc.recalc(new)["schedules"]


def test_a_block_that_names_no_year_is_left_alone() -> None:
    from erw.engine import quarters as qt

    base = {"periods": ["FY2027E", "FY2028E"]}
    assert qt.same_year({"quarters": {"Q1": 1.0}}, base) and qt.same_year({}, base)
    assert qt.same_year({"fy": "FY2027"}, base) and not qt.same_year({"fy": "FY2026"}, base)
    assert not qt.same_year({"period": "FY2026E", "fy": "FY2026"}, base)
    payload = {"schedules": {"base": base, "current_year": {"quarters": {"Q1": 1.0}}}}
    assert qt.retire_stale(payload) is payload
    assert qt.retire_stale({"schedules": {"current_year": {"fy": "FY2026"}}})["schedules"]["current_year"]
