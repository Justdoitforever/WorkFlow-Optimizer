"""The forecast back-test (erw.services.backtest): the SEC facts as of a past date, the forecast built on
them, and its error against what was then reported. Synthetic filers only."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from erw.ingest.xbrl import LINE_ITEMS
from erw.services import backtest as bt

CONCEPT = {key: (concepts[0], kind, unit) for key, _label, concepts, kind, unit in LINE_ITEMS}
REVENUE = {2018: 800.0, 2019: 880.0, 2020: 960.0, 2021: 1050.0, 2022: 1150.0, 2023: 1300.0, 2024: 1500.0}


def _row(year: int, value: float, kind: str, filed: str | None = None, form: str = "10-K") -> dict[str, Any]:
    row = {
        "end": f"{year}-12-31",
        "val": value,
        "form": form,
        "accn": f"0000000001-{(int((filed or str(year + 1))[:4])) % 100:02d}-000001",
        "filed": filed or f"{year + 1}-02-15",
        "fy": year,
        "fp": "FY",
    }
    if kind == "flow":
        row["start"] = f"{year}-01-01"
    return row


def filer(revenue: dict[int, float] | None = None, shares: dict[int, float] | None = None) -> dict[str, Any]:
    """A filer with a 10-K each February: revenue, 60% gross margin, 20% operating margin, 15% net."""
    revenue = revenue or REVENUE
    series = {
        "revenue": {y: v * 1e6 for y, v in revenue.items()},
        "gross_profit": {y: v * 0.6e6 for y, v in revenue.items()},
        "operating_income": {y: v * 0.2e6 for y, v in revenue.items()},
        "net_income": {y: v * 0.15e6 for y, v in revenue.items()},
        "diluted_shares": {y: (shares or {}).get(y, 100.0) * 1e6 for y in revenue},
        "eps_diluted": {y: v * 0.15 / (shares or {}).get(y, 100.0) for y, v in revenue.items()},
        "total_assets": {y: v * 2e6 for y, v in revenue.items()},
        "total_liabilities": {y: v * 1e6 for y, v in revenue.items()},
        "equity": {y: v * 1e6 for y, v in revenue.items()},
        "cash": {y: 300e6 for y in revenue},
    }
    gaap: dict[str, Any] = {}
    for key, values in series.items():
        concept, kind, unit = CONCEPT[key]
        gaap[concept] = {"label": key, "units": {unit: [_row(y, v, kind) for y, v in values.items()]}}
    return {"cik": 1, "entityName": "Synthetic Filer Inc", "facts": {"us-gaap": gaap}}


def _rev_rows(cf: dict[str, Any]) -> list[dict[str, Any]]:
    concept, _kind, unit = CONCEPT["revenue"]
    return cf["facts"]["us-gaap"][concept]["units"][unit]


# ------------------------------------------------------------------ the view as of a date
def test_the_view_holds_only_what_was_filed_by_the_date():
    cf = filer()
    _rev_rows(cf).append({**_row(2021, 1.0, "flow"), "filed": None})  # no filing date: never assumed old
    view, counts = bt.as_of(cf, "2022-12-31")
    ends = {r["end"] for r in _rev_rows(view)}
    assert ends == {f"{y}-12-31" for y in (2018, 2019, 2020, 2021)}  # the 2022 10-K came in February 2023
    assert counts["latest_filing"] == "2022-02-15" and counts["undated"] == 1 and counts["after_cutoff"] > 0
    assert _rev_rows(cf)[-1]["filed"] is None and len(_rev_rows(cf)) == 8  # the original is untouched
    # the day of the filing counts; the day before does not
    assert f"{2022}-12-31" in {r["end"] for r in _rev_rows(bt.as_of(cf, "2023-02-15")[0])}
    assert f"{2022}-12-31" not in {r["end"] for r in _rev_rows(bt.as_of(cf, "2023-02-14")[0])}


def test_a_restatement_filed_after_the_date_is_not_seen():
    cf = filer()
    _rev_rows(cf).append(_row(2021, 999e6, "flow", filed="2024-02-15"))  # 2021 restated in the 2023 10-K
    rows = bt.stage3_facts(bt.as_of(cf, "2022-12-31")[0], "")
    seen = next(r for r in rows if r["line_item"] == "revenue" and "2021-12-31" in r["period"])
    assert seen["value"] == 1050.0 and "filed 2022-02-15" in seen["source"]


def test_nothing_filed_after_the_date_can_change_the_forecast():
    """The guarantee the test rests on: change every later figure and the forecast is the same."""
    cf = filer()
    later = copy.deepcopy(cf)
    for concepts in later["facts"].values():
        for body in concepts.values():
            for rows in body["units"].values():
                for r in rows:
                    if r["filed"] > "2022-12-31":
                        r["val"] = r["val"] * 3
    a, b = bt.run(cf, "2022-12-31"), bt.run(later, "2022-12-31")
    assert a["scored"] and len(a["scored"]) == len(b["scored"])
    for x, y in zip(a["scored"], b["scored"], strict=True):
        assert x["revenue"]["forecast"] == y["revenue"]["forecast"]
        assert y["revenue"]["actual"] == pytest.approx(x["revenue"]["actual"] * 3)
        assert x["net_income"]["forecast"] == y["net_income"]["forecast"]


def test_a_late_figure_reaching_the_forecast_voids_the_run(monkeypatch):
    cf = filer()
    real = bt.stage3_facts

    def leaky(view: dict[str, Any], module: str) -> list[dict[str, Any]]:
        rows = real(view, module)
        return [*rows, {**rows[0], "source": "10-K 0000000001-24-000001 filed 2024-02-15; us-gaap:X; url"}]

    monkeypatch.setattr(bt, "stage3_facts", leaky)
    with pytest.raises(bt.LookAhead, match="filed 2024-02-15"):
        bt.run(cf, "2022-12-31")


# ------------------------------------------------------------------ scoring
def test_the_forecast_is_scored_against_each_later_year_as_first_filed():
    cf = filer()
    _rev_rows(cf).append(_row(2022, 1111e6, "flow", filed="2024-02-15"))  # 2022 restated a year later
    r = bt.run(cf, "2022-12-31", sic="3990 Miscellaneous manufacturing")
    assert r["base_year"] == "FY2021A" and r["build"] == "growth" and not r["year_in_progress"]
    assert [row["year"] for row in r["scored"]] == ["FY2022", "FY2023", "FY2024"]
    first = r["scored"][0]
    assert first["horizon"] == 1 and first["filed"] == "2023-02-15"
    rev = first["revenue"]
    assert rev["actual"] == 1150.0  # as first filed, not the restated 1,111
    assert rev["error"] == pytest.approx(rev["forecast"] / 1150.0 - 1)
    # the reference holds FY2021's growth (1050 / 960) and its 20% margin
    assert rev["reference_error"] == pytest.approx(1050.0 * (1050.0 / 960.0) / 1150.0 - 1)
    assert first["operating_margin"]["reference_error"] == pytest.approx(0.0, abs=1e-9)
    assert first["operating_margin"]["error"] == pytest.approx(
        first["operating_income"]["forecast"] / rev["forecast"] - 0.2
    )
    assert isinstance(rev["in_range"], bool) and "eps_diluted" in first
    # the cases are kept with the figure, so a report can show how wide they were
    assert rev["downside"] <= rev["forecast"] <= rev["upside"]
    assert rev["in_range"] == (rev["downside"] <= rev["actual"] <= rev["upside"])
    assert {"downside", "upside", "in_range"} <= set(first["operating_margin"]) and "in_range" in first[
        "net_income"
    ]
    assert first["eps_diluted"]["actual"] == pytest.approx(1150.0 * 0.15 / 100.0)
    assert r["limits"] == list(bt.LIMITS) and r["facts"]["latest_filing"] == "2022-02-15"


def test_nothing_filed_by_the_date_gives_no_forecast_and_says_so():
    r = bt.run(filer(), "2010-01-01")
    assert r["scored"] == [] and "nothing filed on or before 2010-01-01" in r["why"]
    assert "base_year" not in r


def test_no_later_year_reported_gives_no_score():
    r = bt.run(filer(), "2025-06-30")
    assert r["scored"] == [] and r["base_year"] == "FY2024A"
    assert "No fiscal year after FY2024A has been reported yet" in r["why"]


def test_one_year_of_history_has_no_reference_and_none_is_invented():
    cf = filer({2021: 1050.0, 2022: 1150.0, 2023: 1300.0})
    view, _ = bt.as_of(cf, "2022-12-31")
    rows = bt.stage3_facts(view, "")
    assert bt.naive({"fy_end": "2021-12-31", "periods": ["FY2022E"]}, rows) == {}
    r = bt.run(cf, "2022-12-31")
    for row in r["scored"]:
        assert "reference_error" not in row.get("revenue", {})


def _split_filer() -> dict[str, Any]:
    """A 4-for-1 split in 2023, confirmed by the restated years of the 2023 annual report."""
    shares = {y: (100.0 if y < 2023 else 400.0) for y in REVENUE}
    cf = filer(shares=shares)
    # the 2023 10-K restates the earlier years on the new basis, which is how a split is confirmed
    sc, _k, su = CONCEPT["diluted_shares"]
    ec, _k2, eu = CONCEPT["eps_diluted"]
    for y in (2021, 2022):
        cf["facts"]["us-gaap"][sc]["units"][su].append(_row(y, 400e6, "flow", filed="2024-02-15"))
        cf["facts"]["us-gaap"][ec]["units"][eu].append(
            _row(y, REVENUE[y] * 0.15 / 400.0, "flow", filed="2024-02-15")
        )
    return cf


def test_eps_after_a_confirmed_split_is_scored_on_the_new_shares():
    """Forecast EPS is on the old shares and reported EPS on the new: the known factor joins them, so the
    EPS error is the net income error (the share count itself does not change)."""
    r = bt.run(_split_filer(), "2022-12-31")
    plain = bt.run(filer(), "2022-12-31")
    last, same = r["scored"][-1], plain["scored"][-1]
    assert last["eps_diluted"]["actual"] == pytest.approx(same["eps_diluted"]["actual"] / 4)
    assert last["eps_diluted"]["error"] == pytest.approx(same["eps_diluted"]["error"], abs=1e-6)
    assert any("put on the new shares" in n for n in r["notes"])


def test_eps_is_not_scored_when_the_change_of_share_basis_is_not_confirmed():
    """One restated count with no ratio fact and no restated EPS: no factor is known, so nothing is scored."""
    cf = _split_filer()
    sc, _k, su = CONCEPT["diluted_shares"]
    ec, _k2, eu = CONCEPT["eps_diluted"]
    gaap = cf["facts"]["us-gaap"]
    gaap[ec]["units"][eu] = gaap[ec]["units"][eu][: len(REVENUE)]
    gaap[sc]["units"][su] = [
        r for r in gaap[sc]["units"][su] if not (r["filed"] == "2024-02-15" and r["fy"] == 2021)
    ]
    r = bt.run(cf, "2022-12-31")
    assert r["scored"] and all("eps_diluted" not in row for row in r["scored"])
    assert all("net_income" in row for row in r["scored"])
    assert any("Diluted EPS is not scored" in n for n in r["notes"])


def test_an_unknown_industry_is_said_and_the_general_build_is_used():
    r = bt.run(filer(), "2022-12-31", sic="")
    assert r["industry"] == "" and "not known" in r["industry_from"] and r["build"] == "growth"


# ------------------------------------------------------------------ the summary and the report
def _result(build: str, errors: list[tuple[float, float, bool]]) -> dict[str, Any]:
    return {
        "company": "X",
        "ticker": "X",
        "cutoff": "2022-12-31",
        "build": build,
        "industry": "retail",
        "base_year": "FY2021A",
        "why": "",
        "scored": [
            {
                "year": f"FY{2022 + i}",
                "horizon": i + 1,
                "fy_end": "",
                "filed": "",
                "revenue": {
                    "forecast": 100.0,
                    "actual": 100.0,
                    "error": e,
                    "reference_error": n,
                    "in_range": ok,
                },
            }
            for i, (e, n, ok) in enumerate(errors)
        ],
    }


def test_the_summary_compares_like_with_like_and_counts_the_range():
    results = [
        _result("growth", [(0.10, 0.20, True)]),
        _result("growth", [(-0.30, 0.10, False)]),
        _result("units_price", [(0.02, 0.05, True)]),
    ]
    del results[2]["scored"][0]["revenue"]["reference_error"]
    one = next(s for s in bt.summarize(results) if s["horizon"] == 1 and s["metric"] == "revenue")
    assert one["n"] == 3 and one["median_abs_error"] == pytest.approx(0.10)
    assert one["median_error"] == pytest.approx(0.02)
    # the reference is compared only where both exist
    assert one["n_with_reference"] == 2 and one["median_abs_error_same"] == pytest.approx(0.20)
    assert one["reference_median_abs_error"] == pytest.approx(0.15)
    assert one["closer_than_reference"] == 0.5 and one["in_range"] == pytest.approx(2 / 3)
    by = {s["group"]: s for s in bt.summarize(results, "build")}
    assert by["growth"]["n"] == 2 and by["units_price"]["closer_than_reference"] is None


def test_the_report_lists_what_was_not_scored_and_the_limits():
    results = [bt.run(filer(), "2022-12-31"), bt.run(filer(), "2010-01-01")]
    text = bt.report(results, [{"ticker": "ZZZ", "why": "SecError: HTTP 403"}])
    assert "1 of 2 company and cut-off pairs scored; 1 could not be read from SEC EDGAR" in text
    assert "## Not scored" in text and "nothing filed on or before 2010-01-01" in text
    assert "ZZZ: could not be read (SecError: HTTP 403). Nothing was scored for it." in text
    assert all(limit in text for limit in bt.LIMITS)
    assert "| growth | 1 | Revenue |" in text


# ------------------------------------------------------------------ the command
class _Match:
    cik, name, ticker = "0000000001", "Synthetic Filer Inc", "SYN"


class _Client:
    def __init__(self, sic_fails: bool = False) -> None:
        self.sic_fails = sic_fails

    def resolve(self, q: str) -> Any:
        if q == "DOWN":
            raise RuntimeError("HTTP 403")
        return None if q == "NOPE" else _Match()

    def companyfacts(self, _cik: str) -> dict[str, Any]:
        return filer()

    def submissions(self, _cik: str) -> dict[str, Any]:
        if self.sic_fails:
            raise RuntimeError("HTTP 503")
        return {"sic": "3990", "sicDescription": "Miscellaneous manufacturing"}


def _main(args: list[str], client: Any, out: Any) -> int:
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / "scripts" / "backtest.py"
    spec = importlib.util.spec_from_file_location("backtest_script", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return int(module.main([*args, "--out", str(out)], client=client))


def test_the_command_reports_companies_it_could_not_read_and_scores_the_rest(tmp_path, capsys):
    code = _main(["SYN", "NOPE", "DOWN", "--as-of", "2022-12-31"], _Client(), tmp_path)
    assert code == 0
    text = next(tmp_path.glob("backtest-*.md")).read_text(encoding="utf-8")
    assert "1 of 1 company and cut-off pairs scored; 2 could not be read" in text
    assert "NOPE: could not be read (no SEC filer matches it)" in text
    assert "DOWN: could not be read (RuntimeError: HTTP 403)" in text
    assert "SYN as of 2022-12-31: 3 year(s) scored" in capsys.readouterr().out
    assert next(tmp_path.glob("backtest-*.json")).stat().st_size > 0


def test_an_unreadable_industry_is_not_guessed_and_nothing_read_exits_nonzero(tmp_path):
    import json

    assert _main(["SYN", "--as-of", "2022-12-31"], _Client(sic_fails=True), tmp_path) == 0
    data = json.loads(next(tmp_path.glob("backtest-*.json")).read_text(encoding="utf-8"))
    assert data["results"][0]["industry"] == "" and "not known" in data["results"][0]["industry_from"]
    assert _main(["DOWN", "--as-of", "2022-12-31"], _Client(), tmp_path / "none") == 1


def test_the_command_reads_store_figures_as_of_the_cut_off(tmp_path, monkeypatch) -> None:
    from erw.services import store_history

    asked: list[str] = []
    monkeypatch.setattr(store_history, "payload", lambda c, cf, m, name, day: asked.append(day) or {})
    assert _main(["SYN", "--as-of", "2022-12-31"], _Client(), tmp_path) == 0
    assert asked == ["2022-12-31"]
