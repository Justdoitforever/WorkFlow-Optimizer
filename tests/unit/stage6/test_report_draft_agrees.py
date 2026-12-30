"""What the drafting engine writes agrees with itself, for each kind of company the fixtures hold, and the
findings of the check reach the attention list, the approval checklist and the quality score."""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any

import pytest

from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.domain.stages.stage6_templates import template_for
from erw.engine import estimate_changes as ec
from erw.exhibits import catalog
from erw.exhibits.data import gather
from erw.services import attention, scorecard
from erw.services import report_checks as rc
from erw.services import report_draft as rdft
from erw.services import report_quality as rq
from erw.services.check_result import FAIL, PARTIAL, PASS
from erw.services.report_draft import watch
from tests.unit.exhibits.test_exhibits import bank, industrial
from tests.unit.stage6 import test_report_draft_saas as saas
from tests.unit.stage6.test_report_consistency import inherited as small


def _draft(inh: dict[str, Any], kpis: list[str] | None = None) -> rdft.Draft:
    if kpis is not None:
        inh[StageId.BUSINESS.key] = {
            **(inh.get(StageId.BUSINESS.key) or {}),
            "kpis": [{"name": k} for k in kpis],
        }
    src = rdft.load(None, inh, {}, context={}, edgar=False)
    return rdft.draft(src, template_for("sell_side", "cfa_research_challenge"))


def _view(d: rdft.Draft) -> dict[str, Any]:
    return {
        "sections": [{"id": f"s{i}", "title": s.title, "body": s.body} for i, s in enumerate(d.sections)],
        "exhibits": [{"id": "k", "chart": "key_financials"}, {"id": "v", "chart": "valuation_summary"}],
    }


CASES = {
    "industrial": lambda: (industrial(), ["Order backlog", "Operating margin"]),
    "bank": lambda: (bank(), ["Net interest margin", "CET1 ratio"]),
    "software with ARR": lambda: (saas._inh("crwd"), ["ARR growth", "Net revenue retention", "RPO"]),
    "software without ARR": lambda: (saas._inh("crm"), ["ARR growth", "Net revenue retention", "RPO"]),
}


@pytest.mark.parametrize("case", list(CASES))
def test_a_fresh_draft_does_not_contradict_itself(case: str):
    inh, kpis = CASES[case]()
    d = _draft(inh, kpis)
    found = [i for i in rc.run(_view(d), inh).items if i.group == "contradictions" and i.level != "pass"]
    assert found == [], [(i.where, i.text) for i in found]


# ------------------------------------------------------------------ the causes, in the drafting engine
def _ctx(inh: dict[str, Any]) -> Any:
    d = SimpleNamespace(
        business=inh.get("business"),
        forecast=inh.get("forecast"),
        valuation=inh.get("valuation"),
        kpis=[{"label": "RPO"}],
    )
    f = SimpleNamespace(
        is_bank=False,
        financial=False,
        non_gaap=None,
        f=lambda k, i=0: {"growth": 0.1, "op_margin": 0.2}.get(k),
    )
    return SimpleNamespace(d=d, f=f, src=SimpleNamespace(inherited=inh), notes=[], _numbers=None, _watch=None)


def test_only_measures_with_a_path_are_held_against_it_and_the_rest_is_listed():
    inh = small(business={"kpis": [{"name": n} for n in ("ARR growth", "RPO", "Free cash flow")]})
    c = _ctx(inh)
    w = watch.measures(c)
    assert w.modelled[0] == "Free cash flow" and "ARR growth" not in w.named
    assert w.followed == ["RPO"] and w.left == ["ARR growth"]
    assert len(w.modelled) >= 2  # a line every model has fills the gap
    assert "ARR growth" in c.notes[0] and "Stage 3" in c.notes[0]


def test_a_debate_is_answered_with_its_own_measure_or_not_at_all():
    c = _ctx(small())
    eps = watch.stance(c, "EPS")
    assert "$2.30" in eps and "revenue" not in eps
    assert "does not forecast ARR" in watch.stance(c, "ARR")
    assert watch.stance(c, "Competition") == ""


def test_growth_is_compared_with_last_years_growth_not_the_compound_rate():
    said = []
    for inh in (industrial(), saas._inh("crwd"), saas._inh("crm")):
        text = " ".join(s.body for s in _draft(inh).sections)
        m = re.search(
            r"compound rate over [^;]*? and (-?[\d.]+)% in FY\d\d; "
            r"in our base case growth (\w+) (?:to|at) (-?[\d.]+)%",
            text,
        )
        assert m, text[:400]
        last, verb, nxt = float(m[1]), m[2], float(m[3])
        assert verb == ("holds" if nxt == last else "accelerates" if nxt > last else "slows"), m[0]
        said.append(verb)
    assert len(set(said)) > 1  # the fixtures cover more than one direction


def test_the_forecast_fcf_row_is_operating_cash_flow_less_capex():
    d = gather(saas._inh("crwd"))
    table = catalog.build("key_financials", d).table or []
    row = {r[0].split(" (")[0]: r for r in table}
    sbc = [
        float(a.replace(",", "")) - float(b.replace(",", ""))
        for a, b in zip(row["Free cash flow"][-3:], row["FCF less SBC"][-3:], strict=True)
    ]
    assert all(s > 500 for s in sbc)  # stock compensation, on one basis in both rows


def test_a_template_dcf_hides_the_general_dcfs_methods():
    v: dict[str, Any] = {
        "methods": [{"method": "perpetuity", "case": "base", "value_per_share": 9.49}],
        "price_target": {"method": "dcf", "weights": [{"method": "dcf", "label": "DCF", "weight": 1}]},
        "saas": {"dcf": {"base": {"per_share": 27.75}}},
    }
    assert scorecard.template_dcf(v) == {"base": 27.75} and not scorecard.general_dcf_is_ours(v)
    v["saas"]["dcf"]["base"]["per_share"] = 9.49
    assert scorecard.general_dcf_is_ours(v) == scorecard.dcf_used(v)
    v.pop("saas")
    assert scorecard.general_dcf_is_ours(v) == scorecard.dcf_used(v)


def test_a_smaller_loss_is_a_raise_with_no_percentage():
    row = ec.Row("eps_diluted", "EPS, GAAP", "usd", 2027, -0.36, -0.60)
    assert row.verb == "raise" and row.size == "" and row.chg is None
    assert ec.Row("eps_diluted", "EPS, GAAP", "usd", 2027, 1.10, 1.00).size == " 10%"
    assert ec.Row("eps_diluted", "EPS, GAAP", "usd", 2027, 0.90, 1.00).verb == "lower"
    assert ec.Row("eps_diluted", "EPS, GAAP", "usd", 2027, 1.00, 1.00).verb == "keep"


# ------------------------------------------------------------------ where the analyst sees it
SOFT = {
    "sections": [{"id": "a", "title": "Thesis", "body": "Watch renewal rate against the base-case path."}]
}
HARD = {
    "sections": [{"id": "a", "title": "Thesis", "body": "SBC was $50m in FY2025. SBC was $62m in FY2025."}]
}


def _wf(payload: dict[str, Any], status: str = "draft") -> Any:
    out = SimpleNamespace(
        payload=payload, status=SimpleNamespace(value=status), input=SimpleNamespace(inherited=small())
    )
    return SimpleNamespace(current=lambda run, stage: out if stage == StageId.VIEW else None)


def test_warnings_are_on_the_attention_list_and_errors_on_the_checklist():
    (item,) = rc.attention(_wf(SOFT), "r")
    assert item["stage"] == 6 and "Renewal rate" in item["text"] and "Thesis" in item["where"]
    assert rc.attention(_wf(HARD), "r") == []  # an error blocks approval, so the checklist has it
    assert rc.attention(_wf(SOFT, "approved"), "r") == []
    assert attention.REPORT_SOURCE not in attention.FLAG_SOURCES


def test_a_contradiction_fails_its_own_line_of_the_approval_checklist():
    spec = STAGES[StageId.VIEW]

    def line(view: dict[str, Any]) -> Any:
        rows = spec.checklist(spec.approval_issues(view, small()))
        return next(c for c in rows if "agrees with itself" in c.label)

    assert line(SOFT).done and not line(HARD).done
    assert "$62m" in " ".join(line(HARD).issues)


@pytest.mark.parametrize("rubric", ["sell_side_note", "cfa_research_challenge", "buy_side_memo"])
def test_contradictions_lower_the_quality_score(rubric: str):
    fine = {"sections": [{"id": "a", "title": "Thesis", "body": "Revenue was $1,000m in FY2025."}]}

    def of(view: dict[str, Any]) -> Any:
        q = rq.evaluate(view, small(), rubric=rubric)
        crits = [c for k in q.categories for c in k.criteria]
        own = next(c for c in crits if c.id.endswith(".contradictions"))
        model = next(c for c in crits if c.id.endswith(".consistency"))
        assert not [x for x in model.checks if "agrees with itself" in x.group]  # counted once
        return own

    good, soft, hard = of(fine), of(SOFT), of(HARD)
    assert (good.status, soft.status, hard.status) == (PASS, PARTIAL, FAIL)
    assert "$62m" in hard.checks[0].fix
