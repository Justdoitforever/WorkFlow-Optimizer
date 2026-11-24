"""Estimate changes (dress rehearsal 2, gap 6): ours now vs our last approved estimates, and consensus."""

from __future__ import annotations

import copy
import io
from typing import Any

import openpyxl
import pytest

from erw.domain.models import StageId
from erw.engine import estimate_changes as ec
from erw.services import estimate_history
from tests.fixtures_payloads import VALID

YEARS = (2026, 2027, 2028)


def forecast(
    rev: float, oi: float, eps: float, *, ng_eps: float | None = None, ni: float | None = None
) -> dict:
    """A linked-model Stage 4 payload: revenue grows 10% a year from ``rev``; margins held."""
    n = len(YEARS)
    revs = [rev * 1.1**i for i in range(n)]
    ois = [oi * 1.1**i for i in range(n)]
    st: dict[str, Any] = {
        "periods": ["FY2025A", *[f"FY{y}E" for y in YEARS]],
        "income_statement": {
            "revenue": [rev / 1.1, *revs],
            "operating_income": [oi / 1.1, *ois],
            "net_income": [None, *[(ni or oi * 0.8) * 1.1**i for i in range(n)]],
            "eps_diluted": [None, *[eps * 1.1**i for i in range(n)]],
        },
        "cash_flow": {
            "cash_from_operations": [None, *[o * 0.9 for o in ois]],
            "capex": [None, *[-r * 0.03 for r in revs]],
        },
    }
    out: dict[str, Any] = {"statements": {"base": st}}
    if ng_eps is not None:
        st["non_gaap"] = {
            "periods": st["periods"],
            "eps": [None, *[ng_eps * 1.1**i for i in range(n)]],
            "operating_margin": [None, *[(o / r) + 0.08 for o, r in zip(ois, revs, strict=True)]],
        }
        out["schedules"] = {"non_gaap": {"use": True}}
    return out


def valuation(target: float) -> dict:
    return {**VALID[StageId.VALUATION], "price_target": {"target": target, "earnings_basis": "gaap"}}


def street(metric: str, value: float, *, basis: str = "", broker: str = "Broker A", year: int = 2026) -> dict:
    unit = {"revenue": "usd_m", "eps": "usd", "fcf": "usd_m"}.get(metric, "pct")
    return {
        "broker": broker,
        "source_kind": "broker",
        "doc_id": f"doc-{broker}",
        "report_date": "2026-10-01",
        "metric": metric,
        "period": f"FY{year}",
        "value": value,
        "unit": unit,
        "basis": basis,
    }


# ------------------------------------------------------------------------------------ pure table
def test_headline_reads_the_base_case_and_target():
    hl = ec.headline(forecast(10_000, 3_000, 10.0), valuation(500))
    assert hl["years"] == [2026, 2027, 2028]
    assert hl["values"]["revenue"][2026] == pytest.approx(10_000)
    assert hl["values"]["operating_margin"][2026] == pytest.approx(0.30)
    assert hl["values"]["fcf"][2026] == pytest.approx(3_000 * 0.9 - 300)
    assert hl["price_target"] == 500
    assert "eps_non_gaap" not in hl["values"]  # no layer: nothing made up


def test_first_version_shows_new_vs_consensus_only():
    cur = ec.headline(forecast(10_000, 3_000, 10.0), valuation(500))
    t = ec.compare(cur, None, street_rows=[street("revenue", 9_800)])
    assert t.first and t.notes[0].startswith("First approved estimates")
    head = ec.grid(t)[0]
    assert "Previous" not in head and "Change" not in head and "Consensus" in head
    assert all(r.prev is None for r in t.rows)
    said = " ".join(ec.sentences(t))
    assert "first published estimates" in said
    assert "raise" not in said and "lower" not in said
    assert "Our FY26E revenue estimate is $10.0bn, 2% above consensus." in said
    # a "raise" sentence in the report has nothing to compare with: flagged
    bad = ec.check_text("We raise FY26E revenue 3% to $10.0bn.", t)
    assert bad and "no previous estimate" in bad[0]["expected"]


def test_second_version_with_changes():
    old = ec.headline(forecast(10_000, 3_000, 10.0), valuation(500))
    new = ec.headline(forecast(10_300, 3_000, 9.5), valuation(525))
    t = ec.compare(new, old, street_rows=[street("revenue", 10_000), street("eps", 9.0)], prev_label="E1")
    rev = t.row("revenue", 2026)
    assert rev is not None and rev.chg == pytest.approx(0.03) and rev.vs_street == pytest.approx(0.03)
    om = t.row("operating_margin", 2026)
    assert om is not None and om.chg == pytest.approx(3_000 / 10_300 - 0.30)  # margins change in points
    cells = ec.grid(t)
    assert cells[0][3:5] == ["Previous", "Change"]
    assert next(r for r in cells if r[0] == "Operating margin, GAAP" and r[1] == "FY26E")[4].endswith("bp")
    said = ec.sentences(t)
    assert "We raise FY26E revenue 3% to $10.3bn (from $10.0bn), 3% above consensus." in said
    assert "We lower FY26E GAAP EPS 5% to $9.50 (from $10.00), 6% above consensus." in said
    assert any(s.startswith("We raise our price target 5% to $525.00 (from $500.00)") for s in said)
    # the report check reads our own sentences back without complaint, and catches a wrong one
    assert ec.check_text(" ".join(said), t) == []
    bad = ec.check_text("We raise FY26E revenue 5% to $10.3bn.", t)
    assert bad and "3%" in bad[0]["expected"]
    bad = ec.check_text("We raise FY26E GAAP EPS 5% to $9.50.", t)
    assert bad and bad[0]["expected"].startswith("lower")


def test_non_gaap_basis_is_labelled_and_compared_like_with_like():
    old = ec.headline(forecast(10_000, 3_000, 10.0, ng_eps=20.0))
    new = ec.headline(forecast(10_000, 3_000, 10.0, ng_eps=20.6))
    rows = [street("eps", 20.2, basis="non_gaap"), street("eps", 20.0, basis="non_gaap", broker="Broker B")]
    t = ec.compare(new, old, street_rows=rows)
    assert t.eps_basis == "non_gaap"
    labels = {r[0] for r in ec.grid(t)[1:]}
    assert {"EPS, GAAP ($)", "EPS, non-GAAP ($)"} <= labels  # every EPS figure carries its basis
    gaap = t.row("eps_gaap", 2026)
    assert gaap is not None and gaap.street is None  # the Street's non-GAAP EPS is never set against GAAP
    ng = t.row("eps_non_gaap", 2026)
    assert ng is not None and ng.street == pytest.approx(20.1) and ng.street_n == 2
    said = ec.sentences(t)
    assert "We raise FY26E non-GAAP EPS 3% to $20.60 (from $20.00), 2% above consensus." in said
    assert ec.check_text(" ".join(said), t) == []


def test_unstated_basis_is_not_compared():
    cur = ec.headline(forecast(10_000, 3_000, 10.0, ng_eps=20.0))
    rows = [street("eps", 20.0, basis="non_gaap", broker="Broker A"), street("eps", 19.0, broker="Broker B")]
    t = ec.compare(cur, None, street_rows=rows)
    gaap = t.row("eps_gaap", 2026)
    assert gaap is not None and gaap.street is None
    assert any("basis is not stated" in n for n in t.notes)


def test_missing_consensus():
    old = ec.headline(forecast(10_000, 3_000, 10.0), valuation(500))
    new = ec.headline(forecast(10_200, 3_100, 10.2), valuation(510))
    t = ec.compare(new, old, street_rows=[], views=[])
    assert all(r.street is None for r in t.rows)
    assert any("No Street consensus" in n for n in t.notes)
    assert all(row[-1] == "-" for row in ec.grid(t)[1:])
    said = " ".join(ec.sentences(t))
    assert "consensus" not in said and "We raise FY26E revenue 2% to $10.2bn (from $10.0bn)." in said


def test_bank_gets_what_applies():
    old = ec.headline(forecast(150_000, 60_000, 18.0, ni=50_000), valuation(250))
    new = ec.headline(forecast(152_000, 61_000, 18.5, ni=51_000), valuation(260))
    t = ec.compare(new, old, financial=True)
    keys = {r.key for r in t.rows}
    assert {"revenue", "net_income", "eps_gaap", "price_target"} <= keys
    assert not keys & {"operating_income", "operating_margin", "fcf"}
    assert {name for name, _ in t.left_out} >= {"Operating margin, GAAP", "Free cash flow (CFO - capex)"}
    # and a company that is not a bank shows no net income line (operating income is its profit line)
    assert "net_income" not in {r.key for r in ec.compare(new, old).rows}


def test_later_years_roll_on_and_baseline():
    old = ec.headline(forecast(10_000, 3_000, 10.0))
    rolled = copy.deepcopy(forecast(11_000, 3_300, 11.0))
    st = rolled["statements"]["base"]
    st["periods"] = ["FY2026A", "FY2027E", "FY2028E", "FY2029E"]
    new = ec.headline(rolled)
    t = ec.compare(new, old, baseline=old, base_label="E1")
    assert [r.year for r in t.rows if r.key == "revenue"] == [2027, 2028, 2029]
    assert t.row("revenue", 2029).prev is None  # a year the previous version did not have: no "previous"
    assert t.row("revenue", 2027).prev == pytest.approx(11_000)
    assert "Baseline" in ec.grid(t)[0]
    assert ec.baseline_code("baseline: e2") == "E2" and ec.baseline_code("") == ""
    assert ec.fmt_change(-0.0001, "usd_m") == "0.0%" and ec.fmt_change(-0.00001, "pct") == "0 bp"


# ------------------------------------------------------------------------------------ version history
def _approve(wf, run_id, stage, payload):
    wf.create_draft(run_id, stage, payload)
    wf.submit(run_id, stage)
    return wf.approve(run_id, stage)


@pytest.fixture
def two_versions(wf, runs, session_factory):
    run_id = runs.start("COST update", "COST").run_id
    for s in (StageId.BRIEF, StageId.BUSINESS, StageId.HISTORY):
        _approve(wf, run_id, s, VALID[s])
    f1 = _approve(wf, run_id, StageId.FORECAST, forecast(10_000, 3_000, 10.0))
    v1 = _approve(wf, run_id, StageId.VALUATION, valuation(500))
    # one edit in between: revenue up 3%, then the target re-approved on the new forecast
    f2 = wf.edit_approved(run_id, StageId.FORECAST, forecast(10_300, 3_000, 10.0), note="higher revenue")
    v2 = _approve(wf, run_id, StageId.VALUATION, valuation(520))
    return run_id, f1, v1, f2, v2


def test_versions_read_back_every_approval(two_versions, session_factory, wf):
    run_id, f1, v1, f2, v2 = two_versions
    found = estimate_history.versions(session_factory, "cost")
    assert [v.code for v in found] == ["E1", "E2"]
    assert found[0].key == (f1.output_id, v1.output_id) and found[1].key == (f2.output_id, v2.output_id)
    assert found[0].headline["price_target"] == 500 and found[1].headline["price_target"] == 520
    # the report's current version compares with the one before it, not with itself
    hist = estimate_history.history_for(session_factory, "COST", run_id)
    assert hist["current"] == [f2.output_id, v2.output_id]
    prev = ec.previous_of(hist["versions"], hist["current"])
    assert prev is not None and prev["code"] == "E1"
    t = ec.table_from_history(hist, f2.payload, v2.payload)
    assert t is not None and not t.first and t.row("revenue", 2026).chg == pytest.approx(0.03)
    assert t.row("price_target").chg == pytest.approx(0.04)
    # a new draft forecast compares with the latest approved version
    draft = wf.create_draft(run_id, StageId.FORECAST, forecast(10_500, 3_000, 10.0))
    assert ec.previous_of(hist["versions"], [draft.output_id, ""])["code"] == "E2"


def test_no_history_for_a_new_company(session_factory, runs):
    runs.start("NEW idea", "ZZZZ")
    assert estimate_history.versions(session_factory, "ZZZZ") == []
    t = ec.table_from_history({"versions": [], "current": ["", ""]}, forecast(1_000, 100, 1.0), None)
    assert t is not None and t.first


# ------------------------------------------------------------------------------------ report and Excel
def test_report_data_without_history_draws_no_table_and_claims_no_first_version():
    from erw.exhibits import catalog
    from erw.exhibits.data import gather

    inherited = {StageId.FORECAST.key: forecast(10_000, 3_000, 10.0), StageId.VALUATION.key: valuation(500)}
    d = gather(inherited)
    assert d.estimate_table() is None  # not loaded: never "first version"
    assert catalog.CATALOG["estimate_changes"].applies(d) is None
    d = gather(inherited, estimates={"versions": [], "current": ["", ""]})
    assert "first approved estimates" in (catalog.CATALOG["estimate_changes"].applies(d) or "")
    built = catalog.build("estimate_changes", d, {"settings": ""})
    assert built.table and built.table[0][:3] == ["", "Period", "New"]


def test_draft_paragraph_and_report_check(two_versions, session_factory):
    from erw.exhibits import catalog
    from erw.exhibits.data import gather
    from erw.services import report_checks as rc

    run_id, f1, v1, f2, v2 = two_versions
    hist = estimate_history.history_for(session_factory, "COST", run_id)
    inherited = {StageId.FORECAST.key: f2.payload, StageId.VALUATION.key: v2.payload}
    d = gather(inherited, estimates=hist)
    built = catalog.build("estimate_changes", d, {"settings": "baseline: E1"})
    assert built.takeaway.startswith("We raise FY26E revenue 3%")
    assert "Previous" in built.table[0] and "Baseline" in built.table[0]
    good = " ".join(ec.sentences(d.estimate_table()))
    view = {"sections": [{"id": "est", "title": "Estimates", "body": good}]}
    ctx = rc.Context(data=d)
    assert rc.estimate_change_items(view, ctx) == []
    view = {
        "sections": [{"id": "est", "title": "Estimates", "body": "We lower FY26E revenue 3% to $10.3bn."}]
    }
    items = rc.estimate_change_items(view, ctx)
    assert items and items[0].level == rc.ERROR and items[0].id == "consistency.estimate_change"


def test_drafting_reports_an_unreadable_history_instead_of_guessing():
    from types import SimpleNamespace

    from erw.exhibits.data import gather
    from erw.services.report_draft import sections
    from erw.services.report_draft.writer import Writer

    d = gather(
        {StageId.FORECAST.key: forecast(10_000, 3_000, 10.0)}, estimates_error="OperationalError: locked"
    )
    c = SimpleNamespace(src=SimpleNamespace(data=d), notes=[], r=lambda *s: [])
    c.d = d
    w = Writer()
    sections._estimate_changes(c, w)  # type: ignore[arg-type]
    w.end()
    assert not w.blocks and "could not be read" in c.notes[0]


def test_excel_sheet_has_live_change_formulas():
    from openpyxl import Workbook

    from erw.export.excel import _estimate_changes

    old = ec.headline(forecast(10_000, 3_000, 10.0), valuation(500))
    new = ec.headline(forecast(10_300, 3_000, 10.0), valuation(520))
    t = ec.compare(new, old, street_rows=[street("revenue", 10_000)])
    wb = Workbook()
    ws = wb.active
    _estimate_changes(ws, t)
    wb2 = openpyxl.load_workbook(io.BytesIO(_save(wb)))
    ws = wb2.active
    header = [c.value for c in ws[4]]
    assert header[:5] == ["Line", "Period", "New", "Previous", "Change"]
    rev = next(r for r in ws.iter_rows(min_row=5) if r[0].value == "Revenue ($m)")
    assert rev[4].value == '=IF(D5=0,"",C5/D5-1)'
    # unreadable history: the sheet says so and shows no table
    ws2 = Workbook().active
    _estimate_changes(ws2, "OperationalError: locked")
    assert "could not be read" in ws2["A4"].value


def _save(wb) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
