"""Reasonableness check for a run (erw.services.sanity) and its panel (app.components.sanity_panel)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.components import sanity_panel
from erw.domain.models import StageId
from erw.engine import benchmarks as bm
from erw.engine import sanity as eng
from erw.ingest import industry_benchmarks as ib
from erw.ingest.sec import SecClient, SecError
from erw.services import peer_data, sanity
from tests.unit.engine.test_sanity import forecast, valuation
from tests.unit.test_pipeline import approve_through


@pytest.fixture(autouse=True)
def _no_industry_source(monkeypatch):
    """No registered source, and no SEC industry ranges stored (a test that wants them stores its own)."""
    sanity.set_industry_source(None)
    monkeypatch.setattr(ib, "cached", lambda sic, **kw: None)
    yield
    sanity.set_industry_source(None)


def peer_file(tmp_path, cik: str, ticker: str, **figures: Any) -> None:
    rec = {
        "cik": cik,
        "ticker": ticker,
        "v": peer_data.RECORD_VERSION,
        "status": "loaded",
        "fetched": 0,
        "data": {"ticker": ticker, "fy_end": "2025-12-31", "source": "SEC", **figures},
        "market": {},
    }
    path = tmp_path / "peers" / f"{cik.zfill(10)}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec), encoding="utf-8")


@pytest.fixture
def peers_on_disk(tmp_path, monkeypatch):
    """Three Stage 2 peers with files on this computer, one without, one private."""

    class Client:
        cache_dir = tmp_path

    monkeypatch.setattr(peer_data, "_client", lambda: Client())
    peer_data.reset()
    for cik, t, om, g in (("11", "AAA", 0.10, 0.05), ("12", "BBB", 0.14, 0.08), ("13", "CCC", 0.12, 0.30)):
        peer_file(
            tmp_path,
            cik,
            t,
            operating_margin=om,
            revenue_growth=g,
            gross_margin=0.5,
            net_margin=0.08,
            capex=40.0,
            revenue=1000.0,
            sbc_margin=0.03,
        )
    return {
        "industry_pack_id": "retail",
        "business_map": {"industry_sic": "5331 Retail-Variety Stores"},
        "peers": [
            {"ticker": "AAA", "cik": "11"},
            {"ticker": "BBB", "cik": "12"},
            {"ticker": "CCC", "cik": "13"},
            {"ticker": "DDD", "cik": "14"},  # no file yet
            {"ticker": "", "name": "Private Co", "listed": False},
        ],
    }


def test_peer_range_is_the_first_benchmark_and_names_its_peers(peers_on_disk):
    rows = sanity.peer_rows(peers_on_disk)
    assert sorted(r["ticker"] for r in rows) == ["AAA", "BBB", "CCC"]
    b = sanity.industry_benchmarks(peers_on_disk, rows)
    om = b["operating_margin"]
    assert om.ok and (om.low, om.high, om.n) == (0.10, 0.14, 3)
    assert "AAA, BBB, CCC" in om.source and "Stage 2 peers" in om.basis
    assert b["capex_pct_revenue"].median == pytest.approx(0.04)
    assert not b["rd_pct_revenue"].ok and "hold no such figure" in b["rd_pct_revenue"].unavailable


def test_review_flags_against_the_peer_range_and_reports_what_peers_lack(peers_on_disk):
    r = sanity.review({"business": peers_on_disk, "brief": {}}, forecast(), None)
    flag = r.flag("industry.operating_margin")  # the forecast's 20% against peers at 10% to 14%
    assert flag is not None and "10.0% to 14.0%" in flag.benchmark and "AAA" in flag.source
    assert any(u["id"] == "industry.rd_pct_revenue" for u in r.unavailable)
    assert any(u["id"] == "street.revenue.2026" for u in r.unavailable)  # no ticker: Street not loaded


def test_no_peer_files_means_no_benchmark_and_no_flag(tmp_path, monkeypatch):
    class Client:
        cache_dir = tmp_path

    monkeypatch.setattr(peer_data, "_client", lambda: Client())
    peer_data.reset()
    business = {"peers": [{"ticker": "AAA", "cik": "11"}]}
    r = sanity.review({"business": business}, forecast(), None)
    assert not [f for f in r.flags if f.group == eng.INDUSTRY]
    assert any("no peer figures on this computer yet" in u["reason"] for u in r.unavailable)
    r = sanity.review({"business": {"peers": []}}, forecast(), None)
    assert any("no public peers" in u["reason"] for u in r.unavailable)


def test_industry_source_wins_where_it_has_figures_and_peers_fill_the_rest(peers_on_disk):
    calls: list[Any] = []

    def source(sic, *, measures, fiscal_year):
        calls.append((sic, fiscal_year))
        return {
            "operating_margin": bm.BenchmarkRange(
                "operating_margin",
                0.01,
                0.06,
                0.25,
                140,
                "FY2025",
                "10th-90th percentile of SIC 5331 filers",
                "SEC XBRL frames",
            ),
            "gross_margin": {
                "low": None,
                "median": None,
                "high": None,
                "n": 0,
                "unavailable": "frames API: HTTP 500",
                "source": "SEC XBRL frames",
            },
        }

    sanity.set_industry_source(source)
    rows = sanity.peer_rows(peers_on_disk)
    b = sanity.industry_benchmarks(peers_on_disk, rows, 2025)
    assert calls == [("5331", 2025)]
    assert b["operating_margin"].n == 140 and b["operating_margin"].source == "SEC XBRL frames"
    assert b["gross_margin"].ok and "Stage 2 peers" in b["gross_margin"].basis  # the peers' range instead
    assert b["net_margin"].ok  # a measure the source did not return


def test_industry_source_that_fails_falls_back_to_peers_or_says_unavailable(peers_on_disk):
    def broken(sic, *, measures, fiscal_year):
        raise OSError("SEC frames: HTTP 403")

    sanity.set_industry_source(broken)
    b = sanity.industry_benchmarks(peers_on_disk, sanity.peer_rows(peers_on_disk))
    assert b["operating_margin"].ok and "Stage 2 peers" in b["operating_margin"].basis
    b = sanity.industry_benchmarks({"peers": []}, [])
    assert not b["operating_margin"].ok and "HTTP 403" in b["operating_margin"].unavailable
    r = sanity.review({"business": {"peers": []}}, forecast(), None)
    assert not [f for f in r.flags if f.group == eng.INDUSTRY]  # nothing flagged on a failed source


def test_net_margin_history_comes_from_stage_3_facts():
    facts = []
    for year, rev, ni in ((2022, 900.0, 90.0), (2023, 1000.0, 120.0), (2024, 1100.0, 110.0)):
        period = f"FY {year - 1}-12-31..{year}-12-30"
        facts += [
            {"line_item": "revenue", "period": period, "value": rev, "unit": "USD", "scale": 1_000_000},
            {"line_item": "net_income", "period": period, "value": ni, "unit": "USD", "scale": 1_000_000},
        ]
    got = sanity.net_margin_history({"facts": facts})
    assert got == {
        "FY2022": pytest.approx(0.10),
        "FY2023": pytest.approx(0.12),
        "FY2024": pytest.approx(0.10),
    }
    r = sanity.review({"history": {"facts": facts}}, forecast(), None)
    assert r.flag("history.net_margin") is not None  # 15% forecast against a 10% to 12% record


def test_rating_bands_of_the_template_give_the_expected_rating():
    ctx = sanity.rating_context("sell_side", valuation(), {"rating_or_conviction": "Sell"})
    assert ctx["rating"] == "Sell" and ctx["expected_rating"] == "Buy" and "+15%" in ctx["rating_rule"]
    r = sanity.review({}, forecast(), valuation(), view={"rating_or_conviction": "Sell"})
    assert r.flag("valuation.rating") is not None


# ------------------------------------------------------------------------------------ a run
@pytest.fixture
def run_with_forecast(wf, runs):
    run_id = runs.start("COST new idea", "COST").run_id
    approve_through(wf, run_id, StageId.HISTORY)
    f = forecast(income={"operating_income": [200.0, 250.0, 330.0, 400.0]})
    f = {k: v for k, v in f.items() if k != "assumptions"}  # a hand-built forecast: no engine recalculation
    wf.create_draft(run_id, StageId.FORECAST, f)
    return run_id


def test_attention_lists_open_flags_and_drops_justified_ones(wf, run_with_forecast):
    run_id = run_with_forecast
    items = sanity.attention(wf, run_id)
    item = next(i for i in items if i["id"] == "history.operating_margin")
    assert item["stage"] == 4 and item["value"] == "31.8%" and item["benchmark"] and item["source"]
    flag = sanity.for_run(wf, run_id).flag("history.operating_margin")
    payload = sanity.justify(wf.current(run_id, StageId.FORECAST).payload, flag, "Mix shift to services.")
    wf.update_draft(run_id, StageId.FORECAST, payload)
    assert "history.operating_margin" not in {i["id"] for i in sanity.attention(wf, run_id)}
    stored = wf.current(run_id, StageId.FORECAST).payload[eng.NOTES_KEY]["history.operating_margin"]
    assert stored["note"] == "Mix shift to services." and stored["shown"] == "31.8%" and stored["at"]


def test_flags_do_not_block_approval_and_notes_reach_the_next_stages(wf, run_with_forecast):
    run_id = run_with_forecast
    assert sanity.attention(wf, run_id)  # open flags
    flag = sanity.for_run(wf, run_id).flag("history.operating_margin")
    wf.update_draft(
        run_id, StageId.FORECAST, sanity.justify(wf.current(run_id, StageId.FORECAST).payload, flag, "Mix.")
    )
    wf.approve_stage(run_id, StageId.FORECAST)  # the other open flags do not stop it
    inherited = wf.preview_input(run_id, StageId.VALUATION).inherited
    assert inherited["forecast"][eng.NOTES_KEY]["history.operating_margin"]["note"] == "Mix."
    pairs = sanity.support(sanity.review(inherited, None, None))
    assert [f.id for f, _s in pairs] == ["history.operating_margin"] and pairs[0][1].endswith("because mix.")


# ------------------------------------------------------------------------------------ panel
def _text(node: Any) -> str:
    return json.dumps(node, default=lambda o: o.to_plotly_json())


def test_panel_shows_number_benchmark_source_and_both_responses():
    f = forecast(income={"operating_income": [200.0, 250.0, 330.0, 400.0]})
    result = eng.review(f, valuation(tv_share=0.9))
    text = _text(sanity_panel.view(result, StageId.FORECAST))
    assert "31.8%" in text and "19.0% to 21.0%" in text and "Benchmark source" in text
    assert "Change the number" in text and "justify it" in text
    assert (
        "history.operating_margin" in text and "valuation.tv_share" not in text
    )  # Stage 5's flag is not here
    assert "1 more flag on Stage 5 (valuation), 1 open" in text
    assert "Could not be checked" in text and "Does not apply to this company" in text
    assert "valuation.tv_share" in _text(sanity_panel.view(result, StageId.VALUATION))
    assert sanity_panel.count_text(result, StageId.VALUATION) == "1 open · 0 justified"


def test_panel_saves_notes_into_the_stage_payload_and_marks_a_changed_figure():
    f = forecast(income={"operating_income": [200.0, 250.0, 330.0, 400.0]})
    result = eng.review(f)
    f2, changed = sanity_panel.apply_notes(
        StageId.FORECAST,
        f,
        result,
        {"history.operating_margin": "Mix shift.", "valuation.tv_share": "not here"},
    )
    assert changed == 1 and list(f2[eng.NOTES_KEY]) == ["history.operating_margin"]
    assert (
        sanity_panel.apply_notes(
            StageId.FORECAST, f2, eng.review(f2), {"history.operating_margin": "Mix shift."}
        )[1]
        == 0
    )
    f2["statements"]["base"]["income_statement"]["operating_income"] = [200.0, 250.0, 330.0, 450.0]
    text = _text(sanity_panel.view(eng.review(f2), StageId.FORECAST))
    assert "Justified" in text and "written when the figure was 31.8%" in text


def test_panel_is_on_both_pages_and_its_callbacks_are_registered(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app import services
    from app.main import create_app

    services._factory.cache_clear()
    app = create_app()
    layout = _text(app.layout() if callable(app.layout) else app.layout)
    for stage in (4, 5):
        assert f"sanity-{stage}-out" in layout
        assert any(f"sanity-{stage}-out.children" in k for k in app.callback_map)
    services._factory.cache_clear()


# ------------------------------------------------------------------------------------ SEC industry ranges
def sec_ranges(**metrics: tuple[float, float, float]) -> ib.IndustryBenchmarks:
    out = ib.IndustryBenchmarks(sic="5331", module_id="retail", module="Retail", year=2025, scope="SIC 5331")
    for key, (p10, median, p90) in metrics.items():
        out.metrics[key] = ib.Benchmark(
            key=key,
            label=key,
            n=41,
            p10=p10,
            p25=(p10 + median) / 2,
            median=median,
            p75=(median + p90) / 2,
            p90=p90,
            year=2025,
            scope="SIC 5331",
            concepts=("us-gaap:OperatingIncomeLoss",),
            urls=("https://data.sec.gov/api/xbrl/frames/us-gaap/OperatingIncomeLoss/USD/CY2025.json",),
        )
    out.unavailable.append(
        {"key": "gross_margin", "label": "Gross margin", "reason": "only 3 filers report it"}
    )
    return out


def test_stored_sec_industry_ranges_are_the_benchmark_and_name_their_frames(peers_on_disk, monkeypatch):
    monkeypatch.setattr(ib, "cached", lambda sic, **kw: sec_ranges(operating_margin=(0.01, 0.05, 0.12)))
    b = sanity.industry_benchmarks(peers_on_disk, sanity.peer_rows(peers_on_disk), 2025)
    op = b["operating_margin"]
    assert (op.low, op.median, op.high, op.n, op.period) == (0.01, 0.05, 0.12, 41, "CY2025")
    assert op.basis == "10th to 90th percentile of 41 SEC filers in SIC 5331"
    assert op.url and op.url.endswith("OperatingIncomeLoss/USD/CY2025.json")
    assert "Stage 2 peers" in b["gross_margin"].basis  # too few filers in the frames: the peers' range
    r = sanity.review({"business": peers_on_disk}, forecast(), None)
    flag = r.flag("industry.operating_margin")
    assert flag is not None and "SEC filers in SIC 5331" in flag.benchmark and flag.url == op.url
    assert sanity.industry_status(peers_on_disk)["loaded"] is True


def test_sec_ranges_not_loaded_says_so_and_never_downloads_on_a_render(peers_on_disk):
    b = sanity.industry_benchmarks(peers_on_disk, sanity.peer_rows(peers_on_disk))
    assert "Stage 2 peers" in b["operating_margin"].basis  # the peers stand in
    rd = b["rd_pct_revenue"]  # neither source has it: both reasons, no number
    assert not rd.ok and "not on this computer yet" in rd.unavailable and "peers:" in rd.unavailable
    status = sanity.industry_status(peers_on_disk)
    assert (
        status == {"sic": "5331", "loaded": False, "text": status["text"]} and "not loaded" in status["text"]
    )
    assert sanity.industry_status({})["sic"] == ""


def test_loading_the_ranges_when_edgar_cannot_be_read_stores_nothing(peers_on_disk, tmp_path, monkeypatch):
    monkeypatch.undo()  # the real cache reader, on an empty folder
    calls: list[str] = []

    def refused(url: str, headers: dict[str, str]) -> bytes:
        calls.append(url)
        raise SecError("SEC returned HTTP 403")

    client = SecClient(
        user_agent="Test test@example.com", cache_dir=tmp_path, fetch=refused, sleep=lambda s: None
    )
    got = sanity.load_industry(peers_on_disk, client=client)
    assert calls and got["ok"] is False and "403" in got["text"]
    assert ib.cached("5331", cache_dir=tmp_path) is None  # nothing stored, so nothing to compare with
    assert sanity.load_industry({}, client=client)["ok"] is False


def test_cached_reads_what_was_stored_and_nothing_else(tmp_path, monkeypatch):
    monkeypatch.undo()  # the real cache reader
    stored = sec_ranges(operating_margin=(0.01, 0.05, 0.12))
    path = ib._cache_path(tmp_path, "5331", 2025, ib.MIN_REVENUE)  # noqa: SLF001
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(stored.as_dict()), encoding="utf-8")
    got = ib.cached("5331 Retail-Variety Stores", cache_dir=tmp_path)
    assert got is not None and got.metrics["operating_margin"].median == 0.05
    assert ib.cached("7372", cache_dir=tmp_path) is None and ib.cached("", cache_dir=tmp_path) is None
    path.write_text("{not json", encoding="utf-8")
    assert ib.cached("5331", cache_dir=tmp_path) is None
