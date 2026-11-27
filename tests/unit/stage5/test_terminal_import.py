"""Terminal exports as they come off the screen (Bloomberg RV / EE, Capital IQ comps, FactSet), the template's
statistics, basis and quarters, merging files, the read / missing report, and the carry-over into the
Street rows, the quarterly comparison and the Stage 6 draft. All files are small synthetic ones."""

from __future__ import annotations

import io
from datetime import date
from types import SimpleNamespace

import openpyxl
import pytest

from erw.engine import basis as bs
from erw.engine import comps as cp
from erw.exhibits import outlook
from erw.ingest import terminal_export as te
from erw.ingest import terminal_guide as tg
from erw.ingest import terminal_tables as tt
from erw.services import street


def xlsx(sheets: dict[str, list[list[object]]]) -> bytes:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for title, rows in sheets.items():
        ws = wb.create_sheet(title)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ layouts of peer tables
BBG_RV = [
    ["Relative Valuation", "ADBE US Equity"],
    [],
    [
        "Ticker",
        "Short Name",
        "Mkt Cap (USD mm)",
        "P/E BF",
        "EV/EBITDA BF",
        "P/E",
        "P/E LTM",
        "BEst Sales Growth FY1",
    ],
    ["ADBE US Equity", "ADOBE INC", 200000, 18.5, 14.0, 25, 30, 9.5],
    ["CRM US Equity", "SALESFORCE INC", 250000, "24.0x", "16.1x", 40, 45, 8.0],
    ["NOW US Equity", "SERVICENOW INC", 180000, 50.2, "#N/A N/A", 80, 95, 20.0],
    ["Median", "", None, 24.0, 15.0, None, None, None],
]


def test_bloomberg_rv_reads_forward_columns_and_leaves_out_unlabelled_or_trailing():
    t = tt.read_peers(BBG_RV)
    assert [p["ticker"] for p in t.peers] == ["ADBE", "CRM", "NOW"]
    crm = t.peers[1]
    assert crm["pe_ntm"] == 24.0 and crm["ev_ebitda_ntm"] == 16.1 and crm["market_cap"] == 250000
    assert crm["revenue_growth"] == pytest.approx(0.08)
    assert "ev_ebitda_ntm" not in t.peers[2]  # #N/A is no value, never 0
    assert t.periods["pe_ntm"] == "NTM" and t.periods["revenue_growth"] == "FY1"
    why = " ".join(t.unread)
    assert "P/E: no period in the header" in why  # could be trailing: not read as forward
    assert "P/E LTM: trailing" in why


CIQ_COMPS = [
    ["Comparable Companies"],
    ["Currency: USD in Millions"],
    [None, None, "NTM", "NTM", "LTM", None],
    ["Company Name", "Market Capitalization", "P/E", "TEV/EBITDA", "TEV/Total Revenue", "Return on Equity %"],
    ["Adobe Inc. (NasdaqGS:ADBE)", 200000, "18.5x", "14.0x", "9.0x", 35.0],
    ["Salesforce, Inc. (NYSE:CRM)", 250000, "24.0x", "NM", "7.0x", 10.2],
    ["Intuit Inc. (NasdaqGS:INTU)", 180000, "30.1x", "22.0x", "11.0x", 18.0],
    [],
    ["Mean", None, 24.2, 18.0, 9.0, 21.0],
    ["Median", None, 24.0, 18.0, 9.0, 18.0],
]


def test_capital_iq_two_row_header_and_name_with_ticker():
    t = tt.read_peers(CIQ_COMPS)
    assert [p["ticker"] for p in t.peers] == ["ADBE", "CRM", "INTU"]
    assert t.peers[2]["pe_ntm"] == 30.1 and t.peers[2]["ev_ebitda_ntm"] == 22.0
    assert t.peers[0]["roe"] == pytest.approx(0.35)
    assert "ev_ebitda_ntm" not in t.peers[1]  # NM
    assert "ev_sales_ntm" not in t.peers[0]  # LTM: trailing, kept out
    assert any("trailing" in u for u in t.unread)


def test_factset_csv_with_raw_dollar_market_cap_refuses_money_columns_not_multiples():
    rows = [
        ["Symbol", "Company", "Market Cap", "P/E NTM", "EV/Sales NTM"],
        ["ADBE-US", "Adobe", 200_000_000_000, 18.5, 9.0],
        ["CRM-US", "Salesforce", 250_000_000_000, 24.0, 7.0],
    ]
    t = tt.read_peers(rows)
    assert [p["ticker"] for p in t.peers] == ["ADBE", "CRM"]
    assert t.peers[1]["pe_ntm"] == 24.0
    assert "market_cap" not in t.peers[1]  # not rescaled by a guess
    assert any("cannot be $ millions" in u for u in t.unread)


def test_company_names_are_never_read_as_tickers():
    rows = [["Name", "P/E NTM", "EV/EBITDA NTM"], ["Apple Inc.", 30, 22], ["Oracle", 25, 18]]
    assert tt.read_peers(rows).peers == []


# ------------------------------------------------------------------ raw consensus pages
BBG_EE = [
    ["ADBE US Equity", "Earnings & Estimates"],
    ["As of 11/20/2026"],
    ["", "FY 2027", "FY 2028", "FY 2029"],
    ["Revenue", 26500, 29000, 31500],
    ["Mean", 26500, 29000, 31500],
    ["Median", 26450, 28900, 31400],
    ["High", 27100, 30200, 33000],
    ["Low", 25800, 27600, 29900],
    ["# of Estimates", 28, 27, 15],
    ["EPS Adj", 24.1, 26.5, 29.0],
    ["High", 25.0, 28.0, 31.0],
    ["Low", 23.0, 24.5, 26.0],
    ["# of Estimates", 30, 29, 16],
    ["Bloomberg BEst"],
]


def test_bloomberg_ee_export_reads_statistics_basis_and_source():
    got = te.parse(xlsx({"EE": BBG_EE}), "adbe_ee.xlsx", "ADBE", "Adobe Inc.")
    assert not got["errors"], got["errors"]
    assert got["source"] == "Bloomberg" and got["as_of"] == "2026-11-20"
    rev = next(e for e in got["estimates"] if e["metric"] == "revenue" and e["period"] == "FY2027")
    assert (rev["mean"], rev["median"], rev["high"], rev["low"], rev["n"]) == (26500, 26450, 27100, 25800, 28)
    eps = next(e for e in got["estimates"] if e["metric"] == "eps" and e["period"] == "FY2027")
    assert eps["basis"] == bs.NON_GAAP and eps["high"] == 25.0
    row = next(r for r in got["rows"] if r["metric"] == "eps" and r["period"] == "FY2027")
    assert row["broker"] == "Bloomberg consensus" and row["source_kind"] == "aggregator"
    assert row["report_date"] == "2026-11-20" and row["basis"] == bs.NON_GAAP
    assert row["value"] == 24.1 and row["stat"] == "mean" and row["n_analysts"] == 30


def test_raw_consensus_that_does_not_name_the_company_is_not_read():
    rows = [r for r in BBG_EE if r and r[0] != "ADBE US Equity"]
    got = te.parse(xlsx({"Sheet1": rows}), "export.xlsx", "ADBE")
    assert got["errors"] and not got.get("estimates")
    assert any("does not say which company" in u for u in got["unread"])


def test_raw_consensus_for_another_company_is_refused():
    rows = [["MSFT US Equity"], *BBG_EE[1:]]
    got = te.parse(xlsx({"EE": rows}), "export.xlsx", "ADBE")
    assert any("names MSFT, not ADBE" in e for e in got["errors"])


def test_raw_quarter_columns_are_not_read_as_fiscal_quarters():
    rows = [
        ["ADBE US Equity"],
        ["", "Q1 2027", "Q2 2027", "FY 2027", "FY 2028"],
        ["Revenue", 6000, 6500, 26500, 29000],
        ["Mean", 6000, 6500, 26500, 29000],
        ["High", 6100, 6600, 27000, 30000],
        ["Low", 5900, 6400, 26000, 28000],
        ["EPS", 5.5, 6.0, 24.1, 26.5],
    ]
    got = te.parse(xlsx({"EE": rows}), "adbe.xlsx", "ADBE")
    assert not any(str(e["period"]).startswith("Q") for e in got["estimates"])
    assert any("calendar quarters" in u for u in got["unread"])


def test_unreadable_file_says_why_and_reads_nothing():
    got = te.parse(b"not a workbook", "x.xlsx", "ADBE")
    assert got["errors"] and "Not a readable" in got["errors"][0]


# ------------------------------------------------------------------ the template: statistics, basis, quarters
def template(ticker="JPM") -> bytes:
    wb = openpyxl.load_workbook(io.BytesIO(te.make_template()))
    ws = wb["Company"]
    vals = {
        "ticker": ticker,
        "source": "Bloomberg",
        "as_of": "2026-11-20",
        "price": 300.0,
        "target_price_mean": 330.0,
        "target_price_high": 380.0,
        "target_price_low": 260.0,
        "n_analysts": 24,
        "rating_buy": 15,
        "rating_hold": 8,
        "rating_sell": 1,
    }
    for row in ws.iter_rows(min_row=2):
        if row[0].value in vals:
            row[1].value = vals[row[0].value]
    ws = wb["Consensus"]
    head = [c.value for c in ws[1]]
    col = {h: i for i, h in enumerate(head)}
    for row in ws.iter_rows(min_row=2):
        k, stat = row[0].value, row[col["Statistic"]].value
        if k == "Fiscal year":
            row[col["FY1"]].value, row[col["FY2"]].value = 2027, 2028
        if k == "Fiscal quarter":
            row[col["FQ1"]].value, row[col["FQ2"]].value = "Q1 FY2027", "Q2 FY27"
        if k == "eps" and stat == "Mean":
            row[col["FY1"]].value, row[col["FY2"]].value, row[col["FY3"]].value = 21.5, 23.0, 25.0
            row[col["FQ1"]].value, row[col["FQ2"]].value = 5.3, 5.4
            row[col["Basis"]].value = "GAAP"
        if k == "eps" and stat == "High":
            row[col["FY1"]].value = 24.0
        if k == "eps" and stat == "Low":
            row[col["FY1"]].value = 19.0
        if k == "eps" and stat == "# Estimates":
            row[col["FY1"]].value = 22
        if k == "revenue" and stat == "Mean":
            row[col["FY1"]].value, row[col["FY2"]].value = 182000, 190000
        if k == "bvps" and stat == "Mean":
            row[col["FY1"]].value = 125.0
    ws = wb["Peers"]
    keys = [c.value for c in ws[2]]
    for t, price, bvps, tbvps, roe, rotce in (
        ("BAC", 45.0, 38.0, 29.0, 10.5, 13.8),
        ("WFC", 75.0, 50.0, 44.0, 11.0, 13.0),
        ("C", 90.0, 105.0, 92.0, 7.0, 8.5),
    ):
        r = [None] * len(keys)
        for k, v in (
            ("ticker", t),
            ("price", price),
            ("bvps", bvps),
            ("tbvps", tbvps),
            ("roe", roe),
            ("rotce", rotce),
        ):
            r[keys.index(k)] = v
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_template_reads_statistics_basis_quarters_ratings_and_bank_multiples():
    got = te.parse(template(), "jpm_bbg.xlsx", "JPM")
    assert not got["errors"], got["errors"]
    eps = next(e for e in got["estimates"] if e["metric"] == "eps" and e["period"] == "FY2027")
    assert (eps["mean"], eps["high"], eps["low"], eps["n"], eps["basis"]) == (21.5, 24.0, 19.0, 22, bs.GAAP)
    quarters = {
        e["period"]: e["mean"] for e in got["estimates"] if e["metric"] == "eps" and e["period"][0] == "Q"
    }
    assert quarters == {"Q1 FY2027": 5.3, "Q2 FY2027": 5.4}
    assert any("FY3" in u for u in got["unread"])  # a value under FY3 with no fiscal year: not read
    view = got["views"][0]
    assert view["ratings"] == {"Buy": 15, "Hold": 8, "Sell": 1} and view["target_stat"] == "mean"
    bac = next(p for p in got["peers"] if p["ticker"] == "BAC")
    assert bac["p_tbv"] == pytest.approx(45 / 29) and bac["rotce"] == pytest.approx(0.138)
    comps = cp.build(got, None, {}, "JPM", ["BAC", "WFC", "C"])
    assert comps["stats"]["p_tbv"]["n"] == 3 and comps["stats"]["p_b"]["n"] == 3


def test_unstated_basis_is_never_read_as_gaap():
    rows = [
        {
            **te.estimate_row(
                {"metric": "eps", "period": "FY2027", "mean": 24.1, "unit": "usd"},
                "Bloomberg consensus",
                "f.xlsx",
                "2026-11-20",
            )
        }
    ]
    cleaned = bs.clean(rows)
    assert cleaned[0]["basis"] == bs.UNKNOWN and "does not say" in cleaned[0]["basis_note"]


# ------------------------------------------------------------------ merging files, the report
def test_files_add_up_part_by_part(tmp_path):
    street.import_terminal("ADBE", xlsx({"EE": BBG_EE}), "adbe_ee.xlsx", base=tmp_path)
    snap = street.import_terminal("ADBE", xlsx({"RV": BBG_RV}), "adbe_rv.xlsx", base=tmp_path)
    assert snap["read_now"] == ["peers"]
    assert snap["estimates"] and {p["ticker"] for p in snap["peers"]} == {"ADBE", "CRM", "NOW"}
    assert snap["labels"]["consensus"] == "Bloomberg as of 2026-11-20"
    assert [f["filename"] for f in snap["files"]] == ["adbe_ee.xlsx", "adbe_rv.xlsx"]
    data = street.load("ADBE", use_yahoo=False, street_base=tmp_path)
    assert any(r["metric"] == "eps" for r in data.rows) and len(data.sources) == 2


def test_refused_file_stores_nothing(tmp_path):
    with pytest.raises(ValueError, match="names MSFT"):
        street.import_terminal(
            "ADBE", xlsx({"EE": [["MSFT US Equity"], *BBG_EE[1:]]}), "x.xlsx", base=tmp_path
        )
    assert street.load_terminal("ADBE", tmp_path) is None


def test_report_lists_what_was_read_and_what_is_missing_with_fixes(tmp_path):
    snap = street.import_terminal("JPM", template(), "jpm.xlsx", base=tmp_path)
    rep = tg.report(
        snap,
        stage2_peers=["BAC", "WFC", "C", "USB"],
        model_years=["FY2027", "FY2028", "FY2029"],
        methods=["p_b", "pe"],
    )
    read = " ".join(rep["read"])
    assert (
        "EPS Q1 FY2027, Q2 FY2027, FY2027, FY2028" in read
        and "GAAP" in read
        and "BAC, WFC, C" in read
        and "15 Buy" in read
    )
    missing = {what: fix for what, fix in rep["missing"]}
    assert any("USB" in w for w in missing)
    assert any("FY2029" in w for w in missing)
    assert any("forward P/E" in w for w in missing)  # pe is a method and no peer has a forward P/E
    assert not any("ROTCE" in w for w in missing)  # banks' P/TBV and ROTCE are there
    assert all(fix for fix in missing.values())


def test_report_names_an_unstated_basis():
    snap = te.parse(
        xlsx({"EE": [r if r[:1] != ["EPS Adj"] else ["EPS", *r[1:]] for r in BBG_EE]}), "a.xlsx", "ADBE"
    )
    rep = tg.report(snap)
    assert any("EPS has no GAAP / adjusted basis" in w for w, _ in rep["missing"])


# ------------------------------------------------------------------ carry-over
def test_quarterly_consensus_reaches_the_quarter_comparison_named_as_consensus(tmp_path):
    street.import_terminal("JPM", template(), "jpm.xlsx", base=tmp_path)
    lines = street.quarter_lines("JPM", tmp_path)
    q = outlook.street_q(lines, "eps", "Q1 FY2027")
    assert q and q[0].median == 5.3 and q[0].basis == bs.GAAP
    assert q[0].who.startswith("Bloomberg consensus") and "broker" not in q[0].who
    broker = {"metric": "eps", "basis": bs.GAAP, "brokers": {"MS": {"Q1 FY2027": 5.1}}, "sources": []}
    assert outlook.street_q([broker, *lines], "eps", "Q1 FY2027")[0].brokers == ["MS"]  # brokers first


def _src(rows, views):
    from erw.services.report_draft.sources import Sources

    data = SimpleNamespace(street_rows=rows, broker_views=views, target=None, valuation={})
    return Sources(company="JPMorgan Chase", ticker="JPM", as_of=date(2026, 11, 25), data=data)


def test_draft_names_the_consensus_target_and_debates_the_spread_without_broker_notes():
    from erw.services.report_draft import analysis

    snap = te.parse(template(), "jpm.xlsx", "JPM")
    src = _src(snap["rows"], snap["views"])
    assert analysis.broker_targets(src)["n"] == 0  # a consensus target is not "1 broker"
    st = analysis.street_target(src)
    assert st and st.value == 330.0 and st.stat == "mean" and st.n == 24
    assert "Bloomberg consensus target $330.00 (mean, range $260.00 to $380.00, 24 analysts" in st.text
    assert st.ratings_text == "15 Buy, 8 Hold, 1 Sell"
    deb = analysis.street_debates(src)
    assert deb and deb[0].kind == "spread" and "FY2027 GAAP EPS" in deb[0].topic
    assert "$24.00" in deb[0].bull[0].text and "$19.00" in deb[0].bear[0].text


def test_no_terminal_no_spread_debate():
    from erw.services.report_draft import analysis

    assert analysis.street_debates(_src([], [])) == []


# ------------------------------------------------------------------ the Stage 1 document drop
def test_document_drop_routes_raw_exports_and_says_why_one_is_refused(tmp_path, monkeypatch):
    from app.components import doc_store

    monkeypatch.setattr(street, "street_dir", lambda: tmp_path)
    got = doc_store.route_sheet("ADBE", xlsx({"RV": BBG_RV}), "adbe_rv.xlsx", "Adobe Inc.")
    assert got.startswith("a Bloomberg export (peers)")
    got = doc_store.route_sheet("ADBE", xlsx({"EE": BBG_EE}), "adbe_ee.xlsx", "Adobe Inc.")
    assert "consensus" in got and street.load_terminal("ADBE", tmp_path)["peers"]  # both parts kept
    refused = doc_store.route_sheet("ADBE", xlsx({"EE": [["MSFT US Equity"], *BBG_EE[1:]]}), "x.xlsx")
    assert refused.startswith("!") and "MSFT" in refused


def test_document_drop_keeps_a_model_with_a_comps_tab_as_a_document(tmp_path, monkeypatch):
    from app.components import doc_store

    monkeypatch.setattr(street, "street_dir", lambda: tmp_path)
    model = {
        "Income statement": [["", "FY2025", "FY2026"], ["Revenue", 21000, 23000], ["Net income", 5500, 6200]],
        "Comps": BBG_RV,
    }
    assert doc_store.route_sheet("ADBE", xlsx(model), "adbe_model.xlsx") == ""
    assert street.load_terminal("ADBE", tmp_path) is None


def test_company_rotce_only_from_a_bank_model():
    bank = {
        "statements": {
            "base": {"template": "bank", "periods": ["FY2025A", "FY2026E"], "ratios": {"rotce": [0.2, 0.19]}}
        }
    }
    assert cp._rotce(bank) == 0.19
    other = {"statements": {"base": {"periods": ["FY2025A", "FY2026E"], "ratios": {"rotce": [0.2, 0.19]}}}}
    assert cp._rotce(other) is None and cp._rotce({}) is None
