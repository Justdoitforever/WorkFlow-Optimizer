"""SEC EDGAR ingest: lookup, caching, rate limit, profile and XBRL extraction. No network."""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path

import pytest

from erw.config import load_dotenv
from erw.ingest.company import lookup, profile_from_submissions
from erw.ingest.sec import SecClient, SecError, pad_cik
from erw.ingest.xbrl import balance_check, extract
from erw.services.approvals import set_path

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "sec"


def fixture(name: str) -> bytes:
    return (FIX / name).read_bytes()


class FakeSec:
    """Serves fixture JSON by URL and records calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: dict[str, str]) -> bytes:
        self.calls.append((url, headers))
        if "search-index" in url:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["keysTyped"][0].lower()
            return fixture("search_apple.json" if "apple" in q else "search_nvidia.json")
        if "submissions/CIK0001045810" in url:
            return fixture("submissions_nvda.json")
        if "companyfacts/CIK0001045810" in url:
            return fixture("companyfacts_nvda.json")
        raise SecError(f"SEC returned HTTP 404 for {url}")


@pytest.fixture
def fake() -> FakeSec:
    return FakeSec()


@pytest.fixture
def client(tmp_path, fake) -> SecClient:
    return SecClient(
        user_agent="Test Agent test@example.com", cache_dir=tmp_path, fetch=fake, sleep=lambda s: None
    )


def test_pad_cik():
    assert pad_cik("1045810") == "0001045810"
    assert pad_cik(320193) == "0000320193"
    with pytest.raises(SecError):
        pad_cik("abc")


def test_resolve_by_name_and_ticker(client, fake):
    assert client.resolve("nvidia").cik == "0001045810"
    nvda = client.resolve("NVDA")
    assert (nvda.cik, nvda.ticker) == ("0001045810", "NVDA")
    apple = client.resolve("apple")
    assert apple.ticker == "AAPL"  # listed company ranks first
    assert all(h["User-Agent"] == "Test Agent test@example.com" for _, h in fake.calls)


def test_responses_are_cached(client, fake):
    client.companyfacts("1045810")
    client.companyfacts("0001045810")
    assert sum("companyfacts" in u for u, _ in fake.calls) == 1


def test_rate_limit_waits_between_calls(tmp_path, fake):
    waits: list[float] = []
    now = [100.0]
    c = SecClient("UA", tmp_path, min_interval=0.12, fetch=fake, clock=lambda: now[0], sleep=waits.append)
    c.submissions("1045810")
    c.companyfacts("1045810")  # same clock instant: must wait the full interval
    assert waits and abs(waits[-1] - 0.12) < 1e-9


def test_http_403_explains_user_agent(tmp_path):
    def forbidden(url, headers):
        raise SecError("SEC returned HTTP 403 for x (SEC wants ERW_SEC_USER_AGENT with a contact email)")

    with pytest.raises(SecError, match="ERW_SEC_USER_AGENT"):
        SecClient("UA", tmp_path, fetch=forbidden, sleep=lambda s: None).submissions("1")


def test_profile(client):
    p = lookup(client, "nvidia")
    assert p.name == "NVIDIA CORP" and p.ticker == "NVDA" and p.fiscal_year_end
    assert p.sic == "3674"
    k = p.latest("10-K")
    assert k and k.url.startswith("https://www.sec.gov/Archives/edgar/data/1045810/")


def test_profile_without_filings():
    p = profile_from_submissions({"cik": "5", "name": "X CORP", "tickers": [], "filings": {"recent": {}}})
    assert p.cik == "0000000005" and p.ticker == "" and p.filings == []


def test_extract_nvda_history(client):
    facts = extract(client.companyfacts("1045810"))
    rev_fy = [f for f in facts if f.key == "revenue" and f.period_type == "FY"]
    assert len(rev_fy) == 4
    assert rev_fy[-1].end == "2026-01-25" and rev_fy[-1].value == 215_938_000_000
    assert rev_fy[-1].accession == "0001045810-26-000021"
    assert rev_fy[-1].url.endswith("/000104581026000021/")
    # cash flow is year-to-date in a 10-Q: the latest quarter end comes as 6M, not an old Q1
    cfo = [f for f in facts if f.key == "cfo" and f.period_type != "FY"]
    assert cfo[-1].period.startswith("6M") and cfo[-1].end == "2026-07-26"
    # the 10-for-1 split shows as a restated EPS
    assert any(f.key == "eps_diluted" and f.restated_from for f in facts)
    # balance sheet at every fiscal year end and every quarter end shown (Stage 3 annual + quarterly tabs)
    ends = {f.end for f in facts if f.key == "total_assets"}
    rev_q = {f.end for f in facts if f.key == "revenue" and f.period_type == "Q"}
    assert {f.end for f in rev_fy} <= ends and rev_q <= ends
    assert ends <= {f.end for f in rev_fy} | rev_q
    for key in ("cash", "inventory", "receivables", "payables", "equity", "total_liabilities"):
        assert {f.end for f in rev_fy} <= {f.end for f in facts if f.key == key}, key
    assert all(ok for _, ok, _ in balance_check(facts))


def _row(start: str | None, end: str, val: float, form: str, filed: str) -> dict[str, object]:
    row: dict[str, object] = {"end": end, "val": val, "form": form, "accn": f"acc-{end}", "filed": filed}
    if start:
        row["start"] = start
    return row


def test_quarters_come_from_recent_10qs_not_a_stale_revenue_concept():
    """JPMorgan tags ``Revenues`` for the full year but stopped using it in 10-Qs in 2014; the quarter
    columns (and quarterly balance sheets) must still be the latest quarters, not 2014."""
    revenues = [
        _row(f"{y}-01-01", f"{y}-12-31", 100.0 + y, "10-K", f"{y + 1}-02-15") for y in range(2020, 2026)
    ]
    revenues += [_row("2014-07-01", "2014-09-30", 25.0, "10-Q", "2014-11-01")]
    net_rev = [_row("2026-04-01", "2026-06-30", 40.0, "10-Q", "2026-08-01")]
    net_rev += [_row("2026-07-01", "2026-09-30", 41.0, "10-Q", "2026-11-01")]
    assets = [
        _row(None, e, 1000.0, "10-Q" if e.startswith("2026") else "10-K", "2026-11-01")
        for e in ("2014-09-30", "2024-12-31", "2025-12-31", "2026-06-30", "2026-09-30")
    ]
    cf = {
        "cik": 19617,
        "facts": {
            "us-gaap": {
                "Revenues": {"units": {"USD": revenues}},
                "NetIncomeLoss": {"units": {"USD": net_rev}},
                "Assets": {"units": {"USD": assets}},
            }
        },
    }
    facts = extract(cf, years=2, quarters=2)
    ta = sorted(f.end for f in facts if f.key == "total_assets")
    assert ta == ["2024-12-31", "2025-12-31", "2026-06-30", "2026-09-30"]
    assert not any(f.end.startswith("2014") for f in facts)


def test_set_path_append():
    p = set_path({"facts": [{"a": 1}]}, "facts[]", [{"b": 2}, {"c": 3}])
    assert p["facts"] == [{"a": 1}, {"b": 2}, {"c": 3}]
    assert set_path({}, "flags[]", {"x": 1}) == {"flags": [{"x": 1}]}
    assert set_path({"a": {"b": 1}}, "a.c", 2) == {"a": {"b": 1, "c": 2}}


def test_dotenv_never_overrides(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('# c\nERW_TEST_A="quoted value"\nERW_TEST_B=file\n', encoding="utf-8")
    monkeypatch.setenv("ERW_TEST_B", "real")
    monkeypatch.delenv("ERW_TEST_A", raising=False)
    load_dotenv(env)
    import os

    assert os.environ["ERW_TEST_A"] == "quoted value"
    assert os.environ["ERW_TEST_B"] == "real"
    monkeypatch.delenv("ERW_TEST_A")


def test_fixture_files_are_json():
    for f in FIX.glob("*.json"):
        json.loads(f.read_text(encoding="utf-8"))


def test_balance_check_adds_back_non_controlling_interests() -> None:
    # CrowdStrike, 2024-07-31 10-Q: assets - liabilities - parent equity = its $37.7M minority interest,
    # 0.52% of assets: over the 0.5% tolerance unless the interest is added back
    from erw.ingest.xbrl import ReportedFact

    def fact(key: str, value: float) -> ReportedFact:
        return ReportedFact(
            key, key, "at 2024-07-31", "I", "2024-07-31", value, "USD", key, "10-Q", "a", "", ""
        )

    facts = [fact("total_assets", 7_202_474_000), fact("total_liabilities", 4_311_884_000)]
    facts.append(fact("equity", 7_202_474_000 - 4_311_884_000 - 37_675_000))
    assert not balance_check(facts)[0][1]
    cf = {
        "facts": {
            "us-gaap": {
                "MinorityInterest": {
                    "units": {"USD": [{"end": "2024-07-31", "val": 37_675_000, "filed": "2024-08-29"}]}
                }
            }
        }
    }
    end, ok, detail = balance_check(facts, companyfacts=cf)[0]
    assert (
        ok
        and "non-controlling interests and temporary equity 37,675,000" in detail
        and detail.endswith("= 0")
    )


def _balance_case(filed: dict[str, float], facts: dict[str, float]) -> list[tuple[str, bool, str]]:
    from erw.ingest.xbrl import ReportedFact

    end = "2025-12-31"
    rows = [
        ReportedFact(k, k, f"at {end}", "I", end, v, "USD", k, "10-K", "a", "2026-02-10", "")
        for k, v in facts.items()
    ]
    gaap = {c: {"units": {"USD": [{"end": end, "val": v, "filed": "2026-02-10"}]}} for c, v in filed.items()}
    return balance_check(rows, companyfacts={"facts": {"us-gaap": gaap}})


def test_balance_check_without_a_total_liabilities_line_uses_the_subtotals() -> None:
    # an airline files current and noncurrent liabilities but no total: nothing was checked, and Stage 3
    # said "statements do not tie"
    parts = {"LiabilitiesCurrent": 30e9, "LiabilitiesNoncurrent": 31e9}
    ((_, ok, detail),) = _balance_case(parts, {"total_assets": 80e9, "equity": 19e9})
    assert ok and "current and noncurrent liabilities" in detail
    # the check is as strict as before: 1% of assets missing is not a tie
    ((_, ok, _detail),) = _balance_case(parts, {"total_assets": 80.8e9, "equity": 19e9})
    assert not ok


def test_balance_check_falls_back_to_the_filed_total_line_and_never_invents_one() -> None:
    total = {"LiabilitiesCurrent": 30e9, "LiabilitiesAndStockholdersEquity": 80e9}
    ((_, ok, detail),) = _balance_case(total, {"total_assets": 80e9, "equity": -3e9})
    assert ok and "no total liabilities line" in detail
    ((_, ok, _detail),) = _balance_case(total, {"total_assets": 90e9, "equity": -3e9})
    assert not ok
    # current liabilities alone say nothing about the whole: not checked, not passed
    assert _balance_case({"LiabilitiesCurrent": 30e9}, {"total_assets": 80e9, "equity": 19e9}) == []
