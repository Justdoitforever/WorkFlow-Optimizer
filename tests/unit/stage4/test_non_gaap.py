"""Non-GAAP: the company's own reconciliation (8-K EX-99.1), failure paths, and the forecast layer.

Fixtures are the reconciliation tables of real results releases (Adobe Q4 FY2025, NVIDIA Q4 FY2026 and
Q3 FY2027, Costco Q1 FY2026), trimmed to their tables."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from erw.agents.base import AgentContext
from erw.agents.stage4_non_gaap import NonGaapAgent
from erw.domain.models import StageId, StageInput
from erw.engine import non_gaap as ng
from erw.ingest import non_gaap_recon as nr
from erw.ingest.sec import SecError

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "sec" / "non_gaap"
ADBE = {
    "FY2025": {
        "fy_end": "2025-11-28",
        "operating_income": 8706.0,
        "net_income": 7130.0,
        "eps_diluted": 16.70,
    },
    "FY2024": {
        "fy_end": "2024-11-29",
        "operating_income": 6741.0,
        "net_income": 5560.0,
        "eps_diluted": 12.36,
    },
}
NVDA = {
    "FY2026": {
        "fy_end": "2026-01-25",
        "operating_income": 130387.0,
        "net_income": 120067.0,
        "eps_diluted": 4.90,
    },
}


def html(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


# ------------------------------------------------------------------ the reader
def test_adobe_reconciliation_read_and_ties() -> None:
    years = {y.period: y for y in nr.read(html("adbe_q4fy25_ex991.htm"), ADBE, {"exhibit": "ex99.1"})}
    y = years["FY2025"]
    assert (y.gaap_operating_income, y.non_gaap_operating_income) == (8706.0, 10986.0)
    assert (y.gaap_eps, y.non_gaap_eps) == (16.70, 20.94)
    lines = {a.line: a.value for a in y.adjustments}
    assert lines["sbc"] == 1973.0 and lines["amortization_intangibles"] == 306.0
    assert lines["investment_gains"] == -43.0 and lines["tax_effect"] == -426.0
    assert y.gaap_operating_income + y.total("operating_income") == y.non_gaap_operating_income
    assert y.gaap_net_income + sum(a.value for a in y.adjustments) == pytest.approx(y.non_gaap_net_income)
    fy24 = {a.line: a.value for a in years["FY2024"].adjustments}
    assert fy24["acquisition_costs"] == 1007.0 and fy24["litigation"] == -44.0 and fy24["impairment"] == 100.0


def test_nvidia_layout_cost_and_opex_sections() -> None:
    (y,) = nr.read(html("nvda_q4fy26_ex991.htm"), NVDA)
    assert (y.gaap_operating_income, y.non_gaap_operating_income) == (130387.0, 137300.0)
    lines = {a.line: a.value for a in y.adjustments if a.section == "operating_income"}
    assert lines == {"sbc": 6386.0, "acquisition_costs": 471.0, "other": 56.0}  # cost of revenue + opex
    assert y.non_gaap_eps == 4.77
    assert y.gaap_net_income + sum(a.value for a in y.adjustments) == pytest.approx(y.non_gaap_net_income)


def test_a_definition_change_is_seen_in_the_newest_release() -> None:
    assert "sbc" in nr.lines_in(html("nvda_q4fy26_ex991.htm"))
    assert "sbc" not in nr.lines_in(html("nvda_q3fy27_ex991.htm"))  # NVIDIA now keeps SBC in non-GAAP


def test_no_reconciliation_and_unmatched_columns_give_nothing() -> None:
    assert nr.read(html("cost_q1fy26_ex991.htm"), ADBE) == []
    assert nr.lines_in(html("cost_q1fy26_ex991.htm")) == []
    wrong = {"FY2025": {**ADBE["FY2025"], "operating_income": 9999.0, "net_income": 1.0, "eps_diluted": 1.0}}
    assert nr.read(html("adbe_q4fy25_ex991.htm"), wrong) == []  # never a column that is not the 10-K's


# ------------------------------------------------------------------ fetching, with failures
class Client:
    """SEC client stand-in: serves files from a dict; a missing name raises SecError (refused)."""

    def __init__(self, tmp: Path, files: dict[str, str], subs: Any = None) -> None:
        self.cache_dir = tmp
        self.files = files
        self.subs = subs

    def submissions(self, cik: str) -> dict[str, Any]:
        if isinstance(self.subs, Exception):
            raise self.subs
        return self.subs

    def fetch_raw(self, url: str) -> bytes:
        name = url.rsplit("/", 1)[-1]
        if name not in self.files:
            raise SecError(f"403 Forbidden for {url}")
        return self.files[name].encode("utf-8")


def subs(*filings: tuple[str, str]) -> dict[str, Any]:
    return {
        "filings": {
            "recent": {
                "form": ["8-K"] * len(filings),
                "items": ["2.02,9.01"] * len(filings),
                "filingDate": [f for f, _ in filings],
                "accessionNumber": [a for _, a in filings],
                "primaryDocument": ["x.htm"] * len(filings),
            }
        }
    }


def index(name: str) -> str:
    return (
        f"<table><tr><td>1</td><td>Press release</td><td><a href='/{name}'>{name}</a></td>"
        f"<td>EX-99.1</td><td>1000</td></tr></table>"
    )


def test_unreadable_sec_proposes_nothing(tmp_path: Path) -> None:
    r = nr.company_reconciliation(Client(tmp_path, {}, SecError("403")), "1", ADBE)
    assert r.status == "unreadable" and not r.years and "Could not read" in r.message
    # the filings list loads, the exhibits are refused: still "could not read", never "no reconciliation"
    acc = "0000796343-25-000135"
    client = Client(tmp_path, {f"{acc}-index.htm": index("adbe.htm")}, subs(("2025-12-10", acc)))
    r = nr.company_reconciliation(client, "796343", ADBE)
    assert r.status == "unreadable" and not r.years and "403" in r.error


def test_company_none_and_unmatched(tmp_path: Path) -> None:
    acc = "0000796343-25-000135"
    files = {f"{acc}-index.htm": index("adbe.htm"), "adbe.htm": html("adbe_q4fy25_ex991.htm")}
    r = nr.company_reconciliation(Client(tmp_path / "a", files, subs(("2025-12-10", acc))), "796343", ADBE)
    assert r.status == "company" and [y.period for y in r.years] == ["FY2024", "FY2025"]
    assert r.years[0].source["url"].endswith("adbe.htm")
    wrong = {"FY2025": {**ADBE["FY2025"], "operating_income": 1.0, "net_income": 1.0, "eps_diluted": 0.1}}
    r = nr.company_reconciliation(Client(tmp_path / "b", files, subs(("2025-12-10", acc))), "796343", wrong)
    assert r.status == "unmatched" and not r.years
    cost = {f"{acc}-index.htm": index("cost.htm"), "cost.htm": html("cost_q1fy26_ex991.htm")}
    r = nr.company_reconciliation(Client(tmp_path / "c", cost, subs(("2025-12-10", acc))), "909832", ADBE)
    assert r.status == "none" and "GAAP earnings only" in r.message


# ------------------------------------------------------------------ the layer
def statements(periods: list[str]) -> dict[str, Any]:
    n = len(periods)
    return {
        "periods": periods,
        "income_statement": {
            "revenue": [23769.0, 26600.0, 29100.0][:n],
            "operating_income": [8706.0, 9600.0, 10700.0][:n],
            "net_income": [7130.0, 7700.0, 8600.0][:n],
            "sbc": [1973.0, 2100.0, 2250.0][:n],
            "diluted_shares": [427.0, 405.0, 380.0][:n],
            "eps_diluted": [16.70, 19.01, 22.63][:n],
        },
        "schedules": {"intangibles": {"amortization": [None, 250.0, 200.0][:n]}},
    }


def adobe_cfg(latest: list[str] | None = None) -> dict[str, Any]:
    years = nr.read(html("adbe_q4fy25_ex991.htm"), ADBE)
    base = {"periods": ["FY2026E", "FY2027E"], "sbc": 1973.0, "intangibles": 800.0, "revenue": 23769.0}
    return ng.setup(
        "company",
        "note",
        ng.history_rows(years),
        base,
        {"basis": "non_gaap", "label": "non-GAAP", "why": "UBS quotes non-GAAP."},
        latest,
        {"filed": "x"},
    )


def test_layer_reconciles_each_year() -> None:
    cfg = adobe_cfg()
    lines = {c["line"]: c for c in cfg["lines"]}
    assert (
        lines["sbc"]["method"] == "model_sbc"
        and lines["amortization_intangibles"]["method"] == "model_amortization"
    )
    assert lines["acquisition_costs"]["values"] == {"FY2026E": 0.0, "FY2027E": 0.0}  # one-off: none assumed
    assert cfg["tax_rate"]["value"] == pytest.approx(426 / (1973 + 306 + 1 - 43), abs=1e-4)
    layer = ng.build(cfg, statements(["FY2025A", "FY2026E", "FY2027E"]))
    assert layer is not None
    assert layer["operating_income"][0] == 10986.0 and layer["eps"][0] == 20.94  # company's own base year
    assert layer["operating_income"][1] == pytest.approx(
        9600 + 2100 + 306
    )  # amortisation starts at the reported 306
    pre = 2100 + 306
    assert layer["lines"][1]["values"][2] == pytest.approx(306 * 200 / 250)  # then the schedule run-off
    assert layer["net_income"][1] == pytest.approx(7700 + pre - cfg["tax_rate"]["value"] * pre, abs=0.01)
    assert layer["eps"][1] == pytest.approx(layer["net_income"][1] / 405, abs=0.01)


def test_sbc_not_added_back_once_the_company_stops_excluding_it() -> None:
    cfg = adobe_cfg(latest=["amortization_intangibles", "acquisition_costs"])
    sbc = next(c for c in cfg["lines"] if c["line"] == "sbc")
    assert sbc["include"] is False and "no longer" in sbc["note"]
    layer = ng.build(cfg, statements(["FY2025A", "FY2026E"]))
    assert layer is not None and layer["operating_income"][1] == pytest.approx(9600 + 306)


def test_layer_off_for_a_gaap_only_company() -> None:
    cfg = ng.setup("none", "Read 3 releases", [], {"periods": ["FY2026E"], "revenue": 1.0}, {"basis": "gaap"})
    assert cfg["use"] is False and cfg["lines"] == []
    assert ng.build(cfg, statements(["FY2025A", "FY2026E"])) is None
    assert ng.eps_basis(cfg) == "gaap"
    assert ng.eps_basis(adobe_cfg()) == "non_gaap"


def test_recurring_item_is_held() -> None:
    hist = [
        {"period": f"FY{y}", "adjustments": [{"line": "acquisition_costs", "value": v}]}
        for y, v in ((2024, 583.0), (2025, 602.0), (2026, 471.0))
    ]
    cfg = ng.setup("company", "", hist, {"periods": ["FY2027E"], "revenue": 1.0})
    assert cfg["lines"][0]["values"] == {"FY2027E": 471.0}


# ------------------------------------------------------------------ the agent
def ctx() -> AgentContext:
    facts = []
    for end, rev, oi, ni, eq in (
        ("2024-11-29", 21505.0, 6741.0, 5560.0, 14105.0),
        ("2025-11-28", 23769.0, 8706.0, 7130.0, 11623.0),
    ):
        start = f"{int(end[:4]) - 1}{end[4:]}"
        for key, v in (("revenue", rev), ("operating_income", oi), ("net_income", ni)):
            facts.append({"line_item": key, "period": f"FY {start}..{end}", "value": v, "status": "approved"})
        facts.append({"line_item": "equity", "period": f"at {end}", "value": eq, "status": "approved"})
        facts.append({"line_item": "cash", "period": f"at {end}", "value": 5000.0, "status": "approved"})
    inherited = {"history": {"facts": facts}, "brief": {"company": {"cik": "796343", "ticker": "ADBE"}}}
    return AgentContext(run_id="r", stage=StageId.FORECAST, input=StageInput(inherited=inherited))


def test_agent_unreadable_proposes_nothing_and_says_so(tmp_path: Path) -> None:
    c = ctx()
    agent = NonGaapAgent(client=Client(tmp_path, {}, SecError("403 Forbidden")), street=lambda *a: {})
    assert agent.propose(c) == []
    assert any("Could not read" in n and "403" in n for n in c.notes)


def test_agent_proposes_company_reconciliation(tmp_path: Path) -> None:
    acc = "0000796343-25-000135"
    files = {f"{acc}-index.htm": index("adbe.htm"), "adbe.htm": html("adbe_q4fy25_ex991.htm")}
    street = {"basis": "non_gaap", "label": "non-GAAP", "why": "UBS, JPM quote non-GAAP earnings."}
    agent = NonGaapAgent(client=Client(tmp_path, files, subs(("2025-12-10", acc))), street=lambda *a: street)
    (p,) = agent.propose(ctx())
    assert p.target_path == "schedules.non_gaap" and p.proposed_value["use"] is True
    assert [h["period"] for h in p.proposed_value["history"]] == ["FY2024", "FY2025"]
    assert "10,986" in p.rationale and p.evidence[0].ref == acc


# ------------------------------------------------------------------ the Stage 4 tab
def test_tab_renders_and_edits() -> None:
    from app.components import non_gaap_panel as panel

    cfg = adobe_cfg()
    st = statements(["FY2025A", "FY2026E", "FY2027E"])
    st["non_gaap"] = ng.build(cfg, st)
    payload = {
        "schedules": {"base": {"periods": ["FY2026E", "FY2027E"]}, "non_gaap": cfg},
        "statements": {"base": st},
    }
    text = str(panel.view(payload, "base"))
    assert "Non-GAAP diluted EPS" in text and "10,986" in text and "Street basis" in text
    rows, _cols = panel.grid(cfg, ["FY2026E", "FY2027E"])
    acq = next(r for r in rows if r["line"] == "acquisition_costs")
    acq["FY2026E"] = 50
    new = panel.apply_grid(payload, rows)
    line = next(c for c in new["schedules"]["non_gaap"]["lines"] if c["line"] == "acquisition_costs")
    assert line["values"]["FY2026E"] == 50.0
    off = panel.apply_settings(payload, False, 21)
    assert (
        off["schedules"]["non_gaap"]["use"] is False
        and off["schedules"]["non_gaap"]["tax_rate"]["value"] == 0.21
    )
    street = [
        {
            "broker": "UBS",
            "metric": "eps",
            "period": "FY2026",
            "value": 24.46,
            "basis": "non_gaap",
            "report_date": "2026-09-15",
        },
        {
            "broker": "DB",
            "metric": "eps",
            "period": "FY2026",
            "value": 18.34,
            "basis": "gaap",
            "report_date": "2026-09-15",
        },
        {"broker": "WF", "metric": "eps", "period": "FY2026", "value": 24.0, "report_date": "2026-09-15"},
    ]
    cmp = str(panel.street_view(payload, "base", street))
    assert "EPS ($), non-GAAP" in cmp and "Street 24.46" in cmp and "Street 18.34" in cmp
    assert "1 Street figure(s) do not say" in cmp
    assert "No non-GAAP reconciliation yet" in str(panel.view({"schedules": {}}, "base"))


def _ids(component) -> set[str]:  # type: ignore[no-untyped-def]
    out = {component.id} if isinstance(getattr(component, "id", None), str) else set()
    kids = getattr(component, "children", None)
    for c in kids if isinstance(kids, list) else [kids] if kids is not None else []:
        out |= _ids(c)
    return out


def test_gaap_only_company_still_renders_every_input_of_the_edit_callback() -> None:
    """Dress rehearsal 2 (JPM, GAAP only): the tab showed the switch and the tax box but no grid, and Dash
    raised "A nonexistent object was used in an Input" (fc-ng-grid) on every page of the run."""
    from app.components import non_gaap_panel as panel

    gaap_only = {
        "status": "none",
        "use": False,
        "street": {"basis": "gaap"},
        "note": "GAAP only.",
        "lines": [],
    }
    ids = _ids(panel.view({"schedules": {"base": {"periods": ["FY2026E"]}, "non_gaap": gaap_only}}, "base"))
    assert {panel.GRID, panel.USE, panel.TAX} <= ids
