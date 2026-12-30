"""Where the target multiple comes from (SaaS rehearsal, gap 4), for any company: the source is recorded
with the multiple and stated; a DCF-implied multiple is labelled and never counts as an independent method;
and the agent takes the first independent source that has one (forward peers, brokers, the company's own
historical range, trailing peers) before falling back to the DCF-implied multiple. A source that cannot be
read proposes nothing and is named. Synthetic companies only."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from erw.agents.base import AgentContext
from erw.agents.stage5_valuation import method_proposals, starting_multiple
from erw.domain.models import Proposal, StageId, StageInput
from erw.engine import comps as cp
from erw.engine import valuation as v
from erw.ingest import market_data as md
from erw.services import scorecard as sc
from tests.unit.stage5.test_general_dcf_guards import forecast, inputs

CHOICE = {
    "primary": {"method": "ev_ebitda", "label": "EV/EBITDA", "reason": "test"},
    "cross_checks": [{"method": "dcf", "label": "DCF (cross-check)", "reason": "test"}],
    "profile": "general",
}
FC = forecast([0.2] * 5)


def weekly(start: str, weeks: int, price: float = 50.0) -> list[tuple[str, float]]:
    d0 = date.fromisoformat(start)
    return [((d0 + timedelta(weeks=i)).isoformat(), price) for i in range(weeks)]


def years(n: int = 5, shares: list[float] | None = None) -> list[dict]:
    """Fiscal years ending 31 December 2021 onwards: EBITDA 500, EPS 2.50, net debt 0, 100M shares."""
    shares = shares or [100.0] * n
    return [
        {
            "end": f"{2021 + i}-12-31",
            "revenue": 2000.0,
            "ebit": 400.0,
            "ebitda": 500.0,
            "fcf": 250.0,
            "eps": 2.5,
            "shares": shares[i],
            "equity": 1000.0,
            "debt": 300.0,
            "cash": 200.0,
            "securities": 100.0,
        }
        for i in range(n)
    ]


def priced(**target) -> dict:
    return v.compute(FC, inputs(method=CHOICE, target={"method": "ev_ebitda", **target}))


# ------------------------------------------------------------------ the company's own historical multiple
def test_own_history_multiple_is_each_weekly_price_against_the_last_reported_year():
    got = cp.own_history_multiple("ev_ebitda", weekly("2023-01-06", 150), years(), "test prices", 100.0)
    assert got["median"] == pytest.approx(50.0 * 100.0 / 500.0)  # net debt is nil
    assert got["basis"] == "trailing" and got["n"] == 150
    assert "test prices" in got["source"] and "SEC filings" in got["source"]
    pe = cp.own_history_multiple("pe", weekly("2023-01-06", 150), years(), "test prices", 100.0)
    assert pe["median"] == pytest.approx(20.0)


def test_a_share_count_that_jumps_like_a_split_gives_no_historical_multiple():
    split = cp.own_history_multiple(
        "pe", weekly("2023-01-06", 150), years(shares=[100, 100, 100, 400, 400]), "p", 400.0
    )
    assert "median" not in split and "stock split" in split["unavailable"]
    # a split after the last reported year shows only against today's share count
    late = cp.own_history_multiple("pe", weekly("2023-01-06", 150), years(), "p", 1000.0)
    assert "median" not in late and "stock split" in late["unavailable"]


def test_no_share_counts_too_few_years_or_prices_give_nothing():
    none = [{**y, "shares": None} for y in years()]
    assert "median" not in cp.own_history_multiple("pe", weekly("2023-01-06", 150), none)
    assert "median" not in cp.own_history_multiple("pe", weekly("2023-01-06", 150), years(2))
    assert "median" not in cp.own_history_multiple("pe", weekly("2023-01-06", 20), years())
    losses = [{**y, "eps": -1.0} for y in years()]
    assert "median" not in cp.own_history_multiple("pe", weekly("2023-01-06", 150), losses)
    assert "median" not in cp.own_history_multiple("p_ffo", weekly("2023-01-06", 150), years())


def test_trailing_peer_median_needs_three_peers_and_skips_context_only_ones():
    peers = [
        {"ticker": "AAA", "ev_ebitda_ttm": 10.0},
        {"ticker": "BBB", "ev_ebitda_ttm": 12.0},
        {"ticker": "CCC", "ev_ebitda_ttm": 20.0},
    ]
    got = cp.trailing_peer_multiple("ev_ebitda", peers)
    assert got["median"] == 12.0 and got["basis"] == "trailing" and "trailing" in got["source"]
    peers[2]["context_only"] = True
    assert "median" not in cp.trailing_peer_multiple("ev_ebitda", peers)
    assert "median" not in cp.trailing_peer_multiple("ev_ebitda", None)


def test_unadjusted_closes_are_read_when_asked():
    body = json.dumps(
        {
            "chart": {
                "result": [
                    {
                        "timestamp": [1700000000, 1700604800],
                        "indicators": {
                            "adjclose": [{"adjclose": [90.0, 99.0]}],
                            "quote": [{"close": [100.0, 101.0]}],
                        },
                        "meta": {},
                    }
                ]
            }
        }
    ).encode()
    assert [p for _, p in md.parse_chart(body)["points"]] == [90.0, 99.0]
    assert [p for _, p in md.parse_chart(body, adjusted=False)["points"]] == [100.0, 101.0]


# ------------------------------------------------------------------ the engine: stated, labelled, counted
def test_a_recorded_source_is_stated_while_the_multiple_is_the_one_it_was_recorded_for():
    src = {"kind": "own_history", "value": 10.0, "text": "five years of weekly closes"}
    pt = priced(multiple=10.0, multiple_source=src)["price_target"]
    assert pt["multiple_source"]["kind"] == "own_history" and pt["multiple_source"]["independent"]
    assert pt["dcf_only"] is False and "DCF-implied" not in pt["label"]
    changed = priced(multiple=14.0, multiple_source=src)["price_target"]
    assert changed["multiple_source"]["kind"] == "unrecorded"
    mine = priced(multiple=14.0, multiple_source=src, justification="In line with its peers.")
    assert mine["price_target"]["multiple_source"]["kind"] == "analyst"


def test_a_dcf_implied_multiple_is_labelled_and_never_an_independent_method():
    implied = priced(multiple=10.0)["price_target"]["dcf_implied_multiple"]
    src = {"kind": "dcf_implied", "value": round(implied, 1), "text": "the base-case DCF"}
    p = priced(multiple=round(implied, 1), multiple_source=src, weights={"ev_ebitda": 0.6, "dcf": 0.4})
    pt = p["price_target"]
    assert pt["label"].endswith("(DCF-implied multiple)")
    assert pt["dcf_only"] is True and pt["independent_weight"] == 0.0
    assert "100% DCF" in pt["independence_note"]
    assert [w.get("dcf_derived") for w in pt["weights"]] == [True, None]
    assert "(DCF-implied multiple)" in sc.price_target_label(p)
    check = next(c for c in p["checks"] if c["name"].startswith("Target multiple comes from a source"))
    assert check["status"] == "fail" and "own historical range" in check["detail"]


def test_a_multiple_equal_to_the_dcf_implied_one_is_recognised_without_a_record():
    implied = priced(multiple=10.0)["price_target"]["dcf_implied_multiple"]
    pt = priced(multiple=implied)["price_target"]
    assert pt["multiple_source"]["kind"] == "dcf_implied" and pt["dcf_only"] is True


def test_an_independent_multiple_weighted_with_the_dcf_says_how_much_is_independent():
    src = {"kind": "broker", "value": 10.0, "text": "median of two brokers"}
    p = priced(multiple=10.0, multiple_source=src, weights={"ev_ebitda": 0.6, "dcf": 0.4})
    pt = p["price_target"]
    assert pt["independent_weight"] == pytest.approx(0.6) and pt["dcf_only"] is False
    check = next(c for c in p["checks"] if c["name"].startswith("Target multiple comes from a source"))
    assert check["status"] == "pass" and "brokers" in check["detail"]


def test_a_target_that_is_all_dcf_by_weight_is_dcf_only():
    src = {"kind": "broker", "value": 10.0, "text": "median of two brokers"}
    pt = priced(multiple=10.0, multiple_source=src, weights={"dcf": 1.0})["price_target"]
    assert pt["dcf_only"] is True and "DCF alone" in pt["independence_note"]


# ------------------------------------------------------------------ the agent: first independent source
def ctx_for(facts: list[dict] | None = None) -> AgentContext:
    inherited = {
        "brief": {"company": {"ticker": "TEST"}, "as_of_date": "2026-11-20"},
        "business": {"business_map": {"industry_sic": "3559 Special industry machinery"}},
        "history": {"facts": facts or []},
        "forecast": FC,
    }
    return AgentContext(
        run_id="r",
        stage=StageId.VALUATION,
        input=StageInput(run_id="r", stage=StageId.VALUATION, inherited=inherited, user_inputs=[]),
        current_payload={},
    )


def stage3_facts() -> list[dict]:
    out = []
    for y in range(2021, 2026):
        flows = {"revenue": 2000.0, "operating_income": 160.0, "da": 40.0, "cfo": 300.0, "capex": 50.0}
        for item, value in flows.items():
            out.append(
                {"line_item": item, "period": f"FY {y}-01-01..{y}-12-31", "value": value, "scale": 1000000}
            )
        out.append(
            {
                "line_item": "diluted_shares",
                "period": f"FY {y}-01-01..{y}-12-31",
                "value": 100.0,
                "scale": 1000000,
            }
        )
    return out


def start(inp: dict, views=None, prices=None, facts=None) -> tuple[float | None, dict, list[str]]:
    tmp = v.compute(FC, {**inp, "target": {**(inp.get("target") or {}), "multiple": None, "weights": {}}})
    return starting_multiple(ctx_for(facts), inp, "ev_ebitda", tmp, CHOICE, False, views, prices)


BASE = inputs(method=CHOICE, target={"method": "ev_ebitda"})
BROKER = [{"broker": "Broker A", "valuation_method": "11x CY27 EV/EBITDA", "report_date": "2026-10-01"}]
PEERS = [{"ticker": t, "ev_ebitda_ttm": x} for t, x in (("AAA", 9.0), ("BBB", 12.0), ("CCC", 15.0))]


def history(ticker, adjusted=True):
    assert adjusted is False  # a past multiple needs the price as traded, not the dividend-adjusted one
    return {"points": weekly("2023-01-06", 150), "source": "test prices"}


def factor() -> float:
    """The synthetic company's forward / trailing EV/EBITDA today: what restates a trailing multiple."""
    fwd = v.compute(FC, BASE)["price_target"]["current_multiple"]
    trailing = (50.0 * 100.0 + 200.0 - 500.0) / 200.0  # price x shares + bridge net debt, on FY2025 EBITDA
    return fwd / trailing


def test_forward_peer_multiples_come_first():
    med = {"ev_ebitda": {"median": 13.0, "n": 4, "basis": "forward", "source": "terminal export"}}
    inp = {**BASE, "target": {"method": "ev_ebitda", "peer_medians": med}, "peer_set": PEERS}
    x, src, passed = start(inp, BROKER, history, stage3_facts())
    assert (x, src["kind"], passed) == (13.0, "peer_forward", [])


def test_brokers_come_before_the_companys_own_history():
    x, src, passed = start({**BASE, "peer_set": PEERS}, BROKER, history, stage3_facts())
    assert (x, src["kind"]) == (11.0, "broker") and "Broker A" in src["text"]
    assert len(passed) == 1 and passed[0].startswith("forward peer multiples")


def test_own_history_comes_before_trailing_peers_and_is_labelled_trailing():
    x, src, passed = start({**BASE, "peer_set": PEERS}, None, history, stage3_facts())
    assert src["kind"] == "own_history" and x == pytest.approx(50.0 * 100.0 / 200.0 * factor())
    assert 0.2 < factor() < 1.0  # the company grows: its forward multiple is below its trailing one
    assert "trailing" in src["text"] and "restated on the forward figure" in src["text"]
    assert "test prices" in src["text"]
    assert [p.split(":")[0] for p in passed] == ["forward peer multiples", "brokers"]


@pytest.mark.parametrize("failing", ["none", "raises", "empty"])
def test_an_unreadable_price_history_proposes_no_own_history_multiple_and_says_so(failing):
    def broken(ticker, adjusted=True):
        if failing == "raises":
            raise OSError("price source down")
        return None if failing == "none" else {"points": [], "source": "test prices"}

    x, src, passed = start({**BASE, "peer_set": PEERS}, None, broken, stage3_facts())
    assert src["kind"] == "peer_trailing" and x == pytest.approx(12.0 * factor())
    assert "12.0x trailing" in src["text"] and "restated on the forward figure" in src["text"]
    assert any(p.startswith("own history: the price history could not be read") for p in passed)


def test_with_no_independent_source_the_dcf_implied_multiple_is_labelled_as_such():
    x, src, passed = start(BASE, None, None, None)
    assert src["kind"] == "dcf_implied" and x and x > 0
    assert [p.split(":")[0] for p in passed] == [
        "forward peer multiples",
        "brokers",
        "own history",
        "trailing peer multiples",
    ]


def test_a_trailing_multiple_is_never_applied_to_a_forward_figure_unrestated():
    """No reported year to measure the company's own trailing multiple on: the trailing sources are named
    and passed over, never applied as they are."""
    x, src, passed = start({**BASE, "peer_set": PEERS}, None, history, None)
    assert src["kind"] == "dcf_implied"
    assert any(p.startswith("trailing peer multiples: a median of 12.0x, not applied") for p in passed)
    assert any(p.startswith("own history") for p in passed)


def test_the_proposal_carries_the_source_and_the_engine_reads_it_back():
    ctx = ctx_for(stage3_facts())
    inp = {**BASE, "method": {**CHOICE, "analyst_override": True}}
    props = [p for p in method_proposals(ctx, inp, None, None, history) if p.target_path == "inputs.target"]
    assert len(props) == 1
    t = props[0].proposed_value
    assert t["multiple_source"]["kind"] == "own_history" and t["multiple_source"]["value"] == t["multiple"]
    assert "Looked at first, and not used" in props[0].rationale
    pt = v.compute(FC, {**inp, "target": t})["price_target"]
    assert pt["multiple_source"]["kind"] == "own_history" and pt["dcf_only"] is False


def test_a_multiple_with_no_source_and_no_justification_is_proposed_again_only_from_a_real_source():
    ctx = ctx_for(stage3_facts())
    inp = {
        **BASE,
        "method": {**CHOICE, "analyst_override": True},
        "target": {"method": "ev_ebitda", "multiple": 7.0},
    }
    again = [p for p in method_proposals(ctx, inp, None, None, history) if p.target_path == "inputs.target"]
    assert again and again[0].proposed_value["multiple_source"]["kind"] == "own_history"
    assert "in place of 7.0x" in again[0].rationale
    # nothing but the DCF to go on: the unsourced multiple stays, and no DCF-implied one replaces it
    none = [p for p in method_proposals(ctx, inp, None, None, None) if p.target_path == "inputs.target"]
    assert none == []
    # the analyst wrote why: theirs, left alone
    mine = {**inp, "target": {**inp["target"], "justification": "Peers trade at seven times."}}
    assert [
        p for p in method_proposals(ctx, mine, None, None, history) if p.target_path == "inputs.target"
    ] == []


def test_the_stage5_form_carries_the_source_through_a_calculate():
    from app.pages import stage5_valuation as page

    assert len(page.FORM_IDS) == len(page.FORM_KEYS)
    src = {"kind": "broker", "value": 11.0, "text": "median of one broker"}
    inp = v.merge_inputs(
        {**BASE, "target": {"method": "ev_ebitda", "multiple": 11.0, "multiple_source": src}}
    )
    form = page.target_form(inp)
    assert form["pt_source"] == src
    assert page.target_inputs(form)["target"]["multiple_source"] == src


def test_run_all_reads_the_price_and_bridge_it_proposes_in_the_same_pass():
    """One pass proposes the price, the bridge, the peers and the multiple. None of them is accepted yet, so
    the multiple has to read the others as proposed, or every company starts on the DCF's own multiple."""
    ctx = ctx_for(stage3_facts())
    whole = {**BASE, "method": {**CHOICE, "analyst_override": True}}
    pending = [
        Proposal(agent_id="a", target_path=f"inputs.{k}", proposed_value=whole[k], rationale="r")
        for k in ("share_price", "bridge")
    ]
    empty = {k: x for k, x in whole.items() if k not in ("share_price", "bridge")}

    def kind(rows: list[Proposal]) -> str:
        got = method_proposals(ctx, empty, None, None, history, rows)
        kinds = [p.proposed_value["multiple_source"]["kind"] for p in got if p.target_path == "inputs.target"]
        return kinds[0] if kinds else "none proposed"

    assert kind(pending) == "own_history"
    assert kind([]) in ("dcf_implied", "none proposed")  # no price: a trailing multiple cannot be restated
