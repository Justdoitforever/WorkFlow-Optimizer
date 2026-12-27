"""Industry benchmarks from SEC XBRL frames: medians with sources, and nothing when a source fails.

Fixtures (tests/fixtures/free_data): EDGAR's company list for SIC 4512 cut to eight airlines, and the CY2025
/ CY2024 frames cut to those companies, as recorded from data.sec.gov. No network."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import pytest

from erw.ingest import industry_benchmarks as ib
from erw.ingest import industry_library as lib
from erw.ingest.sec import SecClient, SecError

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "free_data"
FRAMES = json.loads((FIX / "frames_sic4512.json").read_text(encoding="utf-8"))
BROWSE = (FIX / "browse_sic4512.xml").read_bytes()
TODAY = date(2026, 12, 26)


class FakeEdgar:
    """Serves the recorded company list and frames; ``fail`` maps a URL fragment to an error."""

    def __init__(self, fail: dict[str, str] | None = None, browse: bytes = BROWSE) -> None:
        self.calls: list[str] = []
        self.fail = fail or {}
        self.browse = browse

    def __call__(self, url: str, headers: dict[str, str]) -> bytes:
        self.calls.append(url)
        for part, error in self.fail.items():
            if part in url:
                raise SecError(error)
        if "browse-edgar" in url:
            first = "SIC=4512&" in url and "start=0&" in url  # SIC 4522 (the module's other code): empty
            return self.browse if first else b'<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
        m = re.search(r"/frames/us-gaap/(\w+)/USD/(\w+)\.json", url)
        if m and f"{m.group(1)}_USD_{m.group(2)}" in FRAMES:
            return json.dumps(FRAMES[f"{m.group(1)}_USD_{m.group(2)}"]).encode()
        raise SecError(f"SEC returned HTTP 404 for {url}")


def client(tmp_path: Path, fake: FakeEdgar) -> SecClient:
    return SecClient(user_agent="Test test@example.com", cache_dir=tmp_path, fetch=fake, sleep=lambda s: None)


def run(tmp_path: Path, fake: FakeEdgar, sic: str = "4512") -> ib.IndustryBenchmarks:
    return ib.industry_benchmarks(sic, client=client(tmp_path, fake), today=TODAY)


def test_medians_come_with_the_frames_they_were_computed_from(tmp_path):
    b = run(tmp_path, FakeEdgar())
    assert (b.module_id, b.year, b.filers, b.problems) == ("airlines", 2025, 8, [])
    # seven airlines of size is under MIN_COHORT, so the cohort widens to the module's SIC codes and says so
    assert b.scope.startswith("Airlines (SIC 4512, 4522); widened because SIC 4512 has 7 filer(s)")
    op = b.metrics["operating_margin"]
    assert op.n == 7  # the company below $100m of revenue is left out
    assert op.p10 <= op.p25 <= op.median <= op.p75 <= op.p90
    assert -0.1 < op.median < 0.15
    assert "us-gaap:OperatingIncomeLoss" in op.concepts
    assert all(u.startswith("https://data.sec.gov/api/xbrl/frames/us-gaap/") for u in op.urls)
    assert any("OperatingIncomeLoss/USD/CY2025.json" in u for u in op.urls)
    growth = b.metrics["revenue_growth"]
    assert any("CY2024" in u for u in growth.urls) and any("CY2025" in u for u in growth.urls)
    # the middle of seven values is the fourth: check one median by hand against the fixture
    rev = {r["cik"]: r["val"] for k in ("Revenues_USD_CY2025",) for r in FRAMES[k]["data"]}
    rev |= {
        r["cik"]: r["val"]
        for r in FRAMES["RevenueFromContractWithCustomerExcludingAssessedTax_USD_CY2025"]["data"]
        if r["cik"] not in rev
    }
    opi = {r["cik"]: r["val"] for r in FRAMES["OperatingIncomeLoss_USD_CY2025"]["data"]}
    ratios = sorted(opi[c] / rev[c] for c in opi if rev.get(c, 0) >= ib.MIN_REVENUE)
    assert op.median == pytest.approx(ratios[len(ratios) // 2])


def test_what_does_not_apply_to_the_industry_is_excluded_with_the_reason(tmp_path):
    b = run(tmp_path, FakeEdgar())
    excluded = {e["key"]: e["reason"] for e in b.excluded}
    assert "rd_pct_revenue" in excluded and "efficiency_ratio" in excluded
    assert "Airlines" in excluded["rd_pct_revenue"]
    assert "rd_pct_revenue" not in b.metrics and "efficiency_ratio" not in b.metrics
    # airlines tag no gross profit: too few filers is said, not papered over
    gm = next(u for u in b.unavailable if u["key"] == "gross_margin")
    assert "Only 0 filer(s)" in gm["reason"]


def test_filer_list_unreadable_gives_no_benchmark_and_says_so(tmp_path):
    fake = FakeEdgar(fail={"browse-edgar": "SEC returned HTTP 403 for the company list"})
    b = run(tmp_path, fake)
    assert b.metrics == {}
    assert len(b.problems) == 1 and "HTTP 403" in b.problems[0] and "SIC 4512" in b.problems[0]
    assert not list((tmp_path / "sec").glob("benchmarks_*")), "a failed result must not be cached"


def test_a_frame_that_cannot_be_read_drops_only_the_metrics_that_need_it(tmp_path):
    fake = FakeEdgar(fail={"OperatingIncomeLoss": "SEC returned HTTP 500 for the frame"})
    b = run(tmp_path, fake)
    assert "operating_margin" not in b.metrics
    reason = next(u["reason"] for u in b.unavailable if u["key"] == "operating_margin")
    assert "HTTP 500" in reason
    assert "net_margin" in b.metrics and any("HTTP 500" in p for p in b.problems)
    assert not list((tmp_path / "sec").glob("benchmarks_*"))


def test_revenue_unreadable_gives_no_benchmark(tmp_path):
    b = run(tmp_path, FakeEdgar(fail={"/Revenues/": "Could not reach SEC EDGAR: timed out"}))
    assert b.metrics == {} and any("timed out" in p for p in b.problems)


def test_a_list_answering_for_another_sic_code_is_refused(tmp_path):
    other = BROWSE.replace(b"<sic>4512</sic>", b"<sic>7372</sic>", 1)
    b = run(tmp_path, FakeEdgar(browse=other))
    assert b.metrics == {} and "returned companies of SIC 7372" in b.problems[0]


def test_no_sic_code_no_benchmark(tmp_path):
    fake = FakeEdgar()
    b = run(tmp_path, fake, sic="")
    assert b.metrics == {} and "No four-digit SEC SIC code" in b.problems[0] and fake.calls == []


def test_second_call_reads_the_cache(tmp_path):
    fake = FakeEdgar()
    first = run(tmp_path, fake)
    n = len(fake.calls)
    again = run(tmp_path, fake)
    assert len(fake.calls) == n
    assert again.metrics == first.metrics and again.scope == first.scope


def test_position_names_the_band_and_the_range(tmp_path):
    op = run(tmp_path, FakeEdgar()).metrics["operating_margin"]
    assert ib.position(op.p90 + 0.2, op)["band"] == "above_p90"
    assert ib.position(op.p10 - 0.2, op)["band"] == "below_p10"
    mid = ib.position(op.median, op)
    assert mid["band"] == "p25_p75" and "SIC 4512, 4522" in mid["text"] and "2025" in mid["text"]


def test_default_year_waits_for_the_10_ks():
    assert ib.default_year(date(2026, 12, 26)) == 2025
    assert ib.default_year(date(2026, 2, 1)) == 2024


def test_the_benchmarks_table_is_consistent():
    table = lib._raw()["benchmarks"]
    items, ids = table["items"], {m.id for m in lib.modules()}
    for name, spec in items.items():
        for ref in list(spec.get("sum") or []) + list(spec.get("else_minus") or []):
            assert ref in items, f"{name} refers to unknown item {ref}"
        if not spec.get("sum"):
            assert ib._concepts(spec), f"{name} has no concepts"
    for m in table["metrics"]:
        for ref in (m.get("num"), m.get("den"), m.get("growth")):
            assert ref is None or ref == "@revenue" or ref in items, f"{m['key']}: unknown item {ref}"
        for mid in list(m.get("only") or []) + list(m.get("exclude") or []):
            assert mid in ids, f"{m['key']}: unknown module {mid}"
