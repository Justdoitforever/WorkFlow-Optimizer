"""Stock splits, reverse splits and stock dividends (erw.ingest.share_splits): found only when the
filings confirm them, applied to every share and per-share figure filed before them, and reported without
changing anything when the evidence is thin. Synthetic filings for an invented company; no network."""

from __future__ import annotations

from typing import Any

import pytest

from erw.agents.base import AgentContext
from erw.agents.stage3_history import HistoryAgent
from erw.domain.models import StageId, StageInput
from erw.domain.stages import STAGES
from erw.engine.history import base_year, history_table
from erw.ingest import share_splits as ss
from erw.ingest.sec import SecClient, SecError

DIL = "WeightedAverageNumberOfDilutedSharesOutstanding"
BASIC = "WeightedAverageNumberOfSharesOutstandingBasic"
EPS = "EarningsPerShareDiluted"
FY24, FY25 = ("2024-01-01", "2024-12-31"), ("2025-01-01", "2025-12-31")
Q1_25, Q1_26 = ("2025-01-01", "2025-03-31"), ("2026-01-01", "2026-03-31")


def row(span: tuple[str, str] | str, val: float, filed: str, form: str = "10-K") -> dict[str, Any]:
    out: dict[str, Any] = {
        "val": val,
        "form": form,
        "accn": f"0000000001-{filed[2:4]}-{filed[5:7]}",
        "filed": filed,
    }
    if isinstance(span, tuple):
        out["start"], out["end"] = span
    else:
        out["end"] = span
    return out


def facts(
    shares: dict[str, list[dict[str, Any]]],
    per_share: dict[str, list[dict[str, Any]]] | None = None,
    ratio=None,
):
    gaap: dict[str, Any] = {
        "Revenues": {"units": {"USD": [row(FY24, 800e6, "2025-02-20"), row(FY25, 900e6, "2026-02-20")]}},
        "StockholdersEquity": {"units": {"USD": [row("2025-12-31", 500e6, "2026-02-20")]}},
    }
    for concept, rows in shares.items():
        gaap[concept] = {"units": {"shares": rows}}
    for concept, rows in (per_share or {}).items():
        gaap[concept] = {"units": {"USD/shares": rows}}
    if ratio is not None:
        gaap[ss.RATIO_CONCEPT] = {"units": {"pure": ratio}}
    return {"cik": 1, "facts": {"us-gaap": gaap}}


def split_company(k: float = 4.0, tagged: float | None = 4.0) -> dict[str, Any]:
    """Filed FY24 and FY25 on the old basis; a split in April 2026; the Q1 2026 10-Q (May 2026) restates
    the prior-year quarter it shows. FY figures stay as filed in the 10-K."""
    return facts(
        {
            DIL: [
                row(FY24, 100e6, "2025-02-20"),
                row(FY25, 102e6, "2026-02-20"),
                row(Q1_25, 101e6, "2025-05-05", "10-Q"),
                row(Q1_25, 101e6 * k, "2026-05-05", "10-Q"),
                row(Q1_26, 103e6 * k, "2026-05-05", "10-Q"),
            ],
            BASIC: [
                row(Q1_25, 99e6, "2025-05-05", "10-Q"),
                row(Q1_25, 99e6 * k, "2026-05-05", "10-Q"),
            ],
        },
        {
            EPS: [
                row(FY24, 2.00, "2025-02-20"),
                row(FY25, 2.40, "2026-02-20"),
                row(Q1_25, 0.60, "2025-05-05", "10-Q"),
                row(Q1_25, round(0.60 / k, 2), "2026-05-05", "10-Q"),
                row(Q1_26, round(0.70 / k, 2), "2026-05-05", "10-Q"),
            ]
        },
        ratio=[row("2026-04-15", tagged, "2026-05-05", "10-Q")] if tagged else None,
    )


# ------------------------------------------------------------------------------------------------ detect
def test_forward_split_is_found_with_its_ratio_and_the_filing_that_switched() -> None:
    r = ss.detect(split_company())
    assert [(s.factor, s.switch, s.last_old, s.ratio_fact) for s in r.splits] == [
        (4.0, "2026-05-05", "2026-02-20", True)  # the 10-K of February is still on the old basis
    ]
    assert r.splits[0].label == "4-for-1 stock split"
    assert not r.unclear


@pytest.mark.parametrize("tag", [10.0, 0.1])
def test_reverse_split_direction_comes_from_the_share_counts_not_the_tag(tag: float) -> None:
    r = ss.detect(split_company(k=0.1, tagged=tag))
    assert [round(s.factor, 6) for s in r.splits] == [0.1]
    assert r.splits[0].label == "1-for-10 reverse stock split"


def test_stock_dividend_without_a_ratio_fact_needs_two_restated_counts() -> None:
    r = ss.detect(split_company(k=1.05, tagged=None))
    assert [round(s.factor, 4) for s in r.splits] == [1.05]
    assert r.splits[0].label == "5% stock dividend"


def test_one_restated_count_alone_is_unclear_and_changes_nothing() -> None:
    cf = facts({DIL: [row(Q1_25, 101e6, "2025-05-05", "10-Q"), row(Q1_25, 150e6, "2026-05-05", "10-Q")]})
    r = ss.detect(cf)
    assert not r.splits
    assert len(r.unclear) == 1 and "left as filed" in r.unclear[0]


def test_a_tagged_split_no_filing_has_restated_for_is_unclear() -> None:
    cf = facts(
        {DIL: [row(FY24, 100e6, "2025-02-20"), row(FY25, 102e6, "2026-02-20")]},
        ratio=[row("2026-03-01", 4, "2026-02-20")],
    )
    r = ss.detect(cf)
    assert not r.splits
    assert len(r.unclear) == 1 and "left as filed" in r.unclear[0]


def test_a_tagged_split_dated_by_the_price_source_after_the_latest_filing_is_applied() -> None:
    cf = facts(
        {DIL: [row(FY24, 100e6, "2025-02-20"), row(FY25, 102e6, "2026-02-20")]},
        ratio=[row("2026-03-01", 4, "2026-02-20")],
    )
    r = ss.detect(cf, price_splits=[("2026-03-10", 4.0)])
    assert [(s.factor, s.switch, s.effective) for s in r.splits] == [(4.0, "2026-03-10", "2026-03-10")]
    assert not r.unclear


def test_the_price_source_alone_is_never_evidence() -> None:
    cf = facts({DIL: [row(FY24, 100e6, "2025-02-20"), row(FY25, 102e6, "2026-02-20")]})
    r = ss.detect(cf, price_splits=[("2026-03-10", 4.0)])
    assert not r.splits
    assert len(r.unclear) == 1 and "price source alone is not evidence" in r.unclear[0]


def test_a_split_tagged_before_any_filed_share_count_needs_nothing() -> None:
    cf = facts(
        {DIL: [row(FY24, 100e6, "2025-02-20"), row(FY25, 102e6, "2026-02-20")]},
        ratio=[row("2024-06-01", 3, "2025-02-20")],
    )
    r = ss.detect(cf)
    assert not r.splits and not r.unclear


def test_a_count_refiled_a_thousand_times_larger_is_a_scale_slip_not_a_split() -> None:
    cf = facts(
        {
            DIL: [row(Q1_25, 101e3, "2025-05-05", "10-Q"), row(Q1_25, 101e6, "2026-05-05", "10-Q")],
            BASIC: [row(Q1_25, 99e3, "2025-05-05", "10-Q"), row(Q1_25, 99e6, "2026-05-05", "10-Q")],
        }
    )
    assert not ss.detect(cf).splits


def test_two_splits_compound_for_a_figure_filed_before_both() -> None:
    cf = facts(
        {
            DIL: [
                row(("2022-01-01", "2022-12-31"), 10e6, "2023-02-20"),
                row(("2022-01-01", "2022-12-31"), 20e6, "2024-02-20"),
                row(("2023-01-01", "2023-12-31"), 21e6, "2024-02-20"),
                row(("2023-01-01", "2023-12-31"), 63e6, "2025-02-20"),
            ],
            BASIC: [
                row(("2022-01-01", "2022-12-31"), 9e6, "2023-02-20"),
                row(("2022-01-01", "2022-12-31"), 18e6, "2024-02-20"),
                row(("2023-01-01", "2023-12-31"), 20e6, "2024-02-20"),
                row(("2023-01-01", "2023-12-31"), 60e6, "2025-02-20"),
            ],
        }
    )
    splits = ss.detect(cf).splits
    assert [(s.factor, s.switch) for s in splits] == [(2.0, "2024-02-20"), (3.0, "2025-02-20")]
    assert ss.factor_at(splits, "2023-02-20") == 6.0
    assert ss.factor_at(splits, "2024-06-01") == 3.0
    assert ss.factor_at(splits, "2025-02-20") == 1.0


def test_no_split_no_report() -> None:
    cf = facts(
        {DIL: [row(FY24, 100e6, "2025-02-20"), row(FY24, 100e6, "2026-02-20"), row(FY25, 98e6, "2026-02-20")]}
    )
    r = ss.detect(cf)
    assert not r.splits and not r.unclear
    assert ss.detect(None).splits == [] and ss.detect({}).unclear == []


# ----------------------------------------------------------------------------------------------- restate
SPLIT = ss.Split(factor=4.0, switch="2026-05-05", last_old="2026-02-20")


def fact(item: str, value: float, unit: str, filed: str = "2026-02-20", **more: Any) -> dict[str, Any]:
    src = f"10-K 0000000001-26-02 filed {filed}; us-gaap:X; https://sec.example/x" if filed else "import.csv"
    return {
        "line_item": item,
        "period": "FY 2025-01-01..2025-12-31",
        "value": value,
        "unit": unit,
        "scale": 1_000_000 if unit != "USD/shares" else 1,
        "source": src,
        "status": "approved",
        **more,
    }


def test_restate_multiplies_shares_divides_per_share_and_keeps_the_filed_value() -> None:
    rows = [
        fact("diluted_shares", 102.0, "shares"),
        fact("eps_diluted", 2.40, "USD/shares"),
        fact("revenue", 900.0, "USD"),
        fact("diluted_shares", 412.0, "shares", filed="2026-05-05"),  # already on the new basis
    ]
    out, info = ss.restate_rows(rows, [SPLIT])
    assert [r["value"] for r in out] == [408.0, 0.6, 900.0, 412.0]
    assert out[0]["reported_value"] == 102.0 and out[1]["reported_value"] == 2.40
    assert "4-for-1 stock split" in out[0]["adjustment"]["reason"]
    assert "reported_value" not in out[2] and "reported_value" not in out[3]
    assert info["restated"] == 2
    again, _ = ss.restate_rows(out, [SPLIT])
    assert again == out  # running it twice changes nothing
    back, _ = ss.restate_rows(out, [])
    assert back == rows  # taking the split away puts the filed values back


def test_restate_leaves_analyst_values_and_undated_figures_and_says_so() -> None:
    rows = [
        fact(
            "eps_diluted",
            0.61,
            "USD/shares",
            reported_value=2.4,
            adjustment={"reason": "mine", "source": "analyst"},
        ),
        fact("eps_diluted", 2.4, "USD/shares", filed=""),
    ]
    out, info = ss.restate_rows(rows, [SPLIT])
    assert out == rows
    assert info["analyst"] == 1 and len(info["undated"]) == 1


def test_documents_dated_around_a_split() -> None:
    assert ss.dated_before([SPLIT], "2026-01-15") == (4.0, True)
    assert ss.dated_before([SPLIT], "2026-06-01") == (1.0, True)
    assert ss.dated_before([SPLIT], "2026-04-01") == (1.0, False)  # between the two filings: cannot tell
    dated = ss.Split(factor=4.0, switch="2026-05-05", last_old="2026-02-20", effective="2026-04-15")
    assert ss.dated_before([dated], "2026-04-01") == (4.0, True)
    assert ss.dated_before([dated], "2026-04-20") == (1.0, True)


# ---------------------------------------------------------------------------------- Stage 3 and Stage 4
def test_the_stage_restates_on_save_and_the_model_base_year_follows() -> None:
    payload = {
        "facts": [
            fact("revenue", 900.0, "USD"),
            {**fact("equity", 500.0, "USD"), "period": "at 2025-12-31"},
            fact("diluted_shares", 102.0, "shares"),
            fact("eps_diluted", 2.40, "USD/shares"),
        ],
        "share_basis": {"splits": [SPLIT.as_dict()]},
    }
    saved = STAGES[StageId.HISTORY].prepare(payload)
    assert saved["share_basis"]["restated"] == 2
    base = base_year(history_table(saved["facts"]))
    assert base is not None
    assert base["diluted_shares"] == 408.0 and base["eps_diluted"] == 0.6
    assert STAGES[StageId.HISTORY].approval_issues({**saved, "statements_tie": True}) == []
    assert "4-for-1 stock split" in ss.note(saved["share_basis"])
    # a payload without a split is returned as it is
    plain = {"facts": payload["facts"]}
    assert STAGES[StageId.HISTORY].prepare(plain) is plain


class Client(SecClient):
    def __init__(self, cf: dict[str, Any] | None) -> None:
        super().__init__(user_agent="test", cache_dir=None)  # type: ignore[arg-type]
        self.cf = cf

    def companyfacts(self, cik: str) -> dict[str, Any]:  # type: ignore[override]
        if self.cf is None:
            raise SecError("SEC returned HTTP 503")
        return self.cf

    def submissions(self, cik: str, max_age_s: float = 0) -> dict[str, Any]:  # type: ignore[override]
        raise SecError("no filing index in this test")


def ctx(payload: dict[str, Any] | None = None) -> AgentContext:
    brief = {"brief": {"company": {"cik": "1", "ticker": "TEST", "name": "Test Co"}}}
    return AgentContext(
        run_id="r", stage=StageId.HISTORY, input=StageInput(inherited=brief), current_payload=payload or {}
    )


def test_the_agent_proposes_the_split_once_with_before_and_after() -> None:
    agent = HistoryAgent(Client(split_company()))
    proposals = agent.propose(ctx())
    basis = [p for p in proposals if p.target_path == "share_basis"]
    assert len(basis) == 1
    assert basis[0].proposed_value["splits"][0]["factor"] == 4.0
    assert "diluted shares FY2025 102.00 as filed -> 408.00" in basis[0].rationale
    assert "diluted EPS FY2025 2.40 as filed -> 0.60" in basis[0].rationale
    # the facts are proposed as filed: the stage restates them when the split is accepted
    filed = [r for p in proposals if p.target_path == "facts[]" for r in p.proposed_value]
    assert {
        r["value"] for r in filed if r["line_item"] == "diluted_shares" and r["period"].startswith("FY")
    } == {
        100.0,
        102.0,
    }
    held = {"share_basis": basis[0].proposed_value}
    assert not [p for p in agent.propose(ctx(held)) if p.target_path == "share_basis"]


def test_unclear_evidence_becomes_a_flag_and_no_restatement() -> None:
    cf = facts(
        {DIL: [row(FY24, 100e6, "2025-02-20"), row(FY25, 102e6, "2026-02-20")]},
        ratio=[row("2026-03-01", 4, "2026-02-20")],
    )
    proposals = HistoryAgent(Client(cf)).propose(ctx())
    assert not [p for p in proposals if p.target_path == "share_basis"]
    flags = [
        p for p in proposals if p.target_path == "flags[]" and "stock split" in p.proposed_value["title"]
    ]
    assert len(flags) == 1 and flags[0].proposed_value["severity"] == "medium"


def test_a_share_count_that_jumps_with_no_split_in_the_filings_is_recorded_as_checked() -> None:
    cf = facts({DIL: [row(FY24, 100e6, "2025-02-20"), row(FY25, 180e6, "2026-02-20")]})
    ctx = AgentContext("run", StageId.HISTORY, StageInput(inherited={"brief": {"company": {"cik": "1"}}}), {})
    found = [p for p in HistoryAgent(Client(cf)).propose(ctx) if p.target_path == "share_basis"]
    assert len(found) == 1 and found[0].proposed_value["splits"] == []
    assert "no stock split" in found[0].rationale
    ctx.current_payload = {"share_basis": found[0].proposed_value}
    again = HistoryAgent(Client(cf)).propose(ctx)
    assert not [p for p in again if p.target_path == "share_basis"]


def test_when_edgar_cannot_be_read_no_split_is_proposed() -> None:
    context = ctx()
    assert HistoryAgent(Client(None)).propose(context) == []
    assert any("could not be read" in n for n in context.notes)


# ------------------------------------------------------------------- Stage 5: bridge, check, the Street
def test_the_equity_bridge_puts_counts_from_older_filings_on_todays_basis() -> None:
    from erw.ingest import sec_bridge as sb

    cf = split_company()
    cf["facts"]["dei"] = {
        "EntityCommonStockSharesOutstanding": {
            "units": {"shares": [row("2026-04-30", 410e6, "2026-05-05", "10-Q")]}
        }
    }
    gaap = cf["facts"]["us-gaap"]
    gaap[sb.SBA + "EquityInstrumentsOtherThanOptionsNonvestedNumber"] = {
        "units": {"shares": [row("2025-12-31", 5e6, "2026-02-20")]}
    }
    gaap[sb.SBA + "OptionsOutstandingNumber"] = {"units": {"shares": [row("2025-12-31", 2e6, "2026-02-20")]}}
    gaap[sb.SBA + "OptionsOutstandingWeightedAverageExercisePrice"] = {
        "units": {"USD/shares": [row("2025-12-31", 40.0, "2026-02-20")]}
    }
    d = sb.dilution(cf, price=20.0)
    # cover page (after the split) 410 + RSUs 5 x 4 + options 2 x 4 x (1 - (40 / 4) / 20) = 434
    assert d["diluted"] == pytest.approx(434.0)
    by_key = {i["key"]: i for i in d["items"]}
    assert "restated_for_split" not in by_key["basic"]
    assert by_key["rsus"]["restated_for_split"] and "restated x 4" in by_key["rsus"]["label"]
    assert "4-for-1 stock split" in d["share_basis"]


def test_stage5_check_fails_when_model_and_bridge_shares_are_on_different_bases() -> None:
    from erw.engine import valuation as v

    forecast = {"schedules": {"base": {"label": "FY2025A", "diluted_shares": 102.0}}}
    bad = v.share_count_tie({"bridge": {"diluted_shares": 434.0}, "share_price": 20.0}, forecast)
    assert bad is not None and bad[0] is False
    assert "$2,040M" in bad[1] and "$8,680M" in bad[1] and "stock split" in bad[1]
    good = v.share_count_tie(
        {"bridge": {"diluted_shares": 434.0}, "share_price": 20.0},
        {"schedules": {"base": {"label": "FY2025A", "diluted_shares": 408.0}}},
    )
    assert good is not None and good[0] is True
    assert v.share_count_tie({"bridge": {}}, forecast) is None  # nothing to compare: no check, no guess


def test_broker_figures_dated_before_a_split_are_adjusted_and_the_window_is_flagged() -> None:
    from erw.services import street

    data = street.StreetData(
        rows=[
            {"broker": "A", "metric": "eps", "unit": "usd", "value": 2.8, "report_date": "2026-01-10"},
            {
                "broker": "A",
                "metric": "revenue",
                "unit": "usd_m",
                "value": 990.0,
                "report_date": "2026-01-10",
            },
            {"broker": "B", "metric": "eps", "unit": "usd", "value": 0.72, "report_date": "2026-06-01"},
            {"broker": "C", "metric": "eps", "unit": "usd", "value": 2.9, "report_date": "2026-04-01"},
        ],
        views=[{"broker": "A", "price_target": 120.0, "report_date": "2026-01-10"}],
        peer_rows=[
            {"broker": "A", "metric": "eps", "unit": "usd", "value": 9.0, "report_date": "2026-01-10"}
        ],
    )
    out = street.on_share_basis(data, [SPLIT])
    assert [r["value"] for r in out.rows] == [0.7, 990.0, 0.72, 2.9]
    assert out.rows[0]["split_adjusted"] == {"factor": 4.0, "as_published": {"value": 2.8}}
    assert out.rows[3]["share_basis_unclear"] is True  # dated between the two filings: left as published
    assert out.views[0]["price_target"] == 30.0
    assert out.peer_rows[0]["value"] == 9.0  # a peer has its own share basis
    assert any("put on today's share basis" in s for s in out.sources)
    assert any("check their share basis" in s for s in out.sources)
    again = street.on_share_basis(out, [SPLIT])
    assert [r["value"] for r in again.rows] == [0.7, 990.0, 0.72, 2.9]  # not divided twice
    untouched = street.StreetData(rows=[{"unit": "usd", "value": 2.8, "report_date": "2026-01-10"}])
    assert street.on_share_basis(untouched, []).rows[0]["value"] == 2.8


def test_a_filing_made_just_before_the_split_narrows_the_window() -> None:
    cf = split_company()
    # a 10-K/A-style extra filing in March 2026, still on the old basis: its own latest period at 102M
    cf["facts"]["us-gaap"][DIL]["units"]["shares"].append(
        row(("2025-10-01", "2025-12-31"), 102.5e6, "2026-03-20", "10-Q")
    )
    s = ss.detect(cf).splits[0]
    assert (s.last_old, s.switch) == ("2026-03-20", "2026-05-05")
    assert ss.dated_before([s], "2026-03-01") == (4.0, True)
