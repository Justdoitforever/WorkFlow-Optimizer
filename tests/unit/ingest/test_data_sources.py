"""The free data sources: each provider's parser, the readings, and nothing when a source fails.

Fixtures in tests/fixtures/free_data were recorded from the live APIs on 2026-12-26 and cut down: BLS
(CPI), BTS (airline passengers), ClinicalTrials.gov and openFDA (Vertex Pharmaceuticals), USAspending
(Lockheed Martin). FRED, EIA, BEA, Census, Treasury and the New York Fed answers are written here in each
provider's documented format (FRED was not answering when the fixtures were recorded; EIA, BEA and Census
need a key). No network."""

from __future__ import annotations

import json
import urllib.parse
from datetime import date, timedelta
from pathlib import Path

import pytest

from erw.agents.stage2_packs import EXTERNAL_SCAN, PACKS
from erw.ingest import data_series as ds
from erw.ingest import industry_library as lib
from erw.ingest.sources import (
    KEYS,
    SERIES_PROVIDERS,
    Http,
    MissingKey,
    Obs,
    Series,
    SourceError,
    bea,
    bls,
    bts,
    census,
    clinicaltrials,
    eia,
    fred,
    key_status,
    nyfed,
    openfda,
    treasury,
    usaspending,
)
from erw.ingest.sources.base import core_name, same_company

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "free_data"
TODAY = date(2026, 12, 26)
START = TODAY - timedelta(days=ds.HISTORY_DAYS)


def fixture(name: str) -> bytes:
    return (FIX / name).read_bytes()


def weekly_csv(series_id: str, first: float = 2.0, step: float = 0.005, weeks: int = 150) -> bytes:
    """A FRED CSV download: a header naming the series, one row a week, "." for a day with no value."""
    rows = ["observation_date," + series_id]
    d = TODAY - timedelta(days=7 * weeks + 1)
    for i in range(weeks):
        d += timedelta(days=7)
        rows.append(f"{d.isoformat()},{'.' if i == 5 else f'{first + step * i:.3f}'}")
    return ("\n".join(rows) + "\n").encode()


class Web:
    """Answers by URL fragment; an answer may be bytes, an exception to raise, or a list used in order."""

    def __init__(self, routes: dict[str, object] | None = None) -> None:
        self.routes = dict(routes or {})
        self.calls: list[tuple[str, bytes | None]] = []

    def __call__(self, url: str, headers: dict[str, str], data: bytes | None) -> bytes:
        self.calls.append((url, data))
        self.headers = headers
        for part, answer in self.routes.items():
            if part in url or (data is not None and part.encode() in data):
                if isinstance(answer, list):
                    answer = answer.pop(0) if len(answer) > 1 else answer[0]
                if isinstance(answer, Exception):
                    raise answer
                return answer  # type: ignore[return-value]
        raise SourceError("HTTP 404")


def http_of(tmp_path: Path, web: Web) -> Http:
    return Http(cache_dir=tmp_path, fetch=web, sleep=lambda s: None)


@pytest.fixture(autouse=True)
def no_keys(monkeypatch):
    """No API key is set, whatever this computer's .env holds."""
    for var, _where, _req in KEYS.values():
        monkeypatch.setenv(var, "")


# ------------------------------------------------------------------ the catalog
def test_the_catalog_is_consistent():
    table = lib._raw()["data_series"]
    ids = {m.id for m in lib.modules()}
    assert set(table["modules"]) <= ids and lib.GENERIC_ID in table["modules"]
    for mid, keys in table["modules"].items():
        for k in keys:
            assert k in table["series"], f"{mid} lists unknown series {k}"
    used = {k for keys in table["modules"].values() for k in keys}
    assert used == set(table["series"]), "every series belongs to a module"
    for key in table["series"]:
        sp = ds.spec(key)
        assert sp is not None and sp.sources, key
        assert all(p in SERIES_PROVIDERS for p, _ in sp.sources), key
        assert sp.show in ("level", "yoy") and sp.change in ("pct", "points"), key
        assert sp.direction in ("+", "-", "mixed"), key
        sp.fmt.format(v=1234.5)
        # a series every one of whose providers needs a key could never be read out of the box
        assert any(not KEYS.get(p, ("", "", False))[2] for p, _ in sp.sources), f"{key} has no keyless source"
    for cfg in table["company_data"].values():
        assert set(cfg["modules"]) <= ids


def test_a_series_factor_never_takes_the_name_of_a_pack_factor():
    """The pack's "Jet fuel price" (from the 10-K) and the series' reading are two different items."""
    taken = {it.name.lower() for it in EXTERNAL_SCAN} | {it.name.lower() for p in PACKS for it in p.external}
    for key in lib._raw()["data_series"]["series"]:
        sp = ds.spec(key)
        assert sp is not None and sp.factor.lower() not in taken, sp.factor


def test_only_the_industrys_series_and_the_generic_set_are_asked_for():
    airline = [s.key for s in ds.specs_for(["airlines"])]
    assert airline[:4] == ["real_gdp_growth", "cpi_inflation", "unemployment_rate", "treasury_10y"]
    assert {"jet_fuel_spot", "airline_passengers", "airfare_prices"} <= set(airline)
    assert "bank_loans" not in airline and "retail_sales" not in airline
    bank = {s.key for s in ds.specs_for(["banks"])}
    assert {"yield_curve", "bank_loans", "fed_funds"} <= bank and "jet_fuel_spot" not in bank
    assert [s.key for s in ds.specs_for([])] == airline[:4]
    assert set(ds.company_data(["pharma_biotech"])) == {"clinical_trials", "fda_approvals"}
    assert ds.company_data(["banks"]) == {} and "federal_contracts" in ds.company_data(["industrials"])


# ------------------------------------------------------------------ readings
def monthly(values: list[float], last: date = date(2026, 11, 1)) -> Series:
    obs = []
    y, m = last.year, last.month
    for v in reversed(values):
        obs.append(Obs(f"{y}-{m:02d}-01", v))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return Series("fred", "X", tuple(reversed(obs)), "https://example.test/X", "Test")


def test_a_level_reading_says_the_value_the_change_and_the_trend():
    sp = ds.Spec(
        "k", "Policy rate", "The rate", "rates", "+", "level", "{v:.2f}%", "points", (("fred", "X"),)
    )
    r = ds.reading_of(sp, monthly([5.0] * 12 + [4.5, 4.5, 4.5, 4.25]))
    assert (r.value, r.date, r.period) == (4.25, "2026-11-01", "Nov 2026")
    assert r.change_1y == pytest.approx(-0.75) and r.trend == "falling"
    assert r.short == "4.25% (Nov 2026), down 0.75 points from a year earlier; falling over three months"
    assert r.text == "The rate: " + r.short and r.url == "https://example.test/X"


def test_a_growth_reading_says_the_change_from_a_year_earlier():
    sp = ds.Spec(
        "k", "Sales growth", "Sales", "demand", "+", "yoy", "${v:,.0f} million", "pct", (("fred", "X"),)
    )
    values = [100.0] * 12 + [101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111, 112]
    r = ds.reading_of(sp, monthly(values))
    assert r.change_1y == pytest.approx(0.12) and r.change_unit == "pct"
    assert r.short.startswith("up 12.0% from a year earlier (Nov 2026: $112 million), against +9.0% three")
    assert r.trend == "accelerating"


def test_a_growth_series_with_under_a_year_of_history_gives_no_reading():
    sp = ds.Spec("k", "Sales growth", "Sales", "demand", "+", "yoy", "{v}", "pct", (("fred", "X"),))
    with pytest.raises(SourceError, match="no observation a year before"):
        ds.reading_of(sp, monthly([100.0, 101.0, 102.0]))


# ------------------------------------------------------------------ series providers
def test_bls_reads_the_recorded_cpi(tmp_path):
    web = Web({"api.bls.gov": fixture("bls_cpi.json")})
    s = bls.series("CUSR0000SA0", START, http_of(tmp_path, web), TODAY)
    assert s.obs[-1] == Obs("2026-11-01", 337.196) and s.obs[0].date < "2025-01-01"
    assert s.url == "https://data.bls.gov/timeseries/CUSR0000SA0" and "Labor Statistics" in s.source
    r = ds.reading_of(ds.spec("cpi_inflation"), s)  # type: ignore[arg-type]
    assert r.short.startswith("up ") and "(Nov 2026: 337.2)" in r.short


def test_bls_refusing_the_request_is_an_error_and_is_not_cached(tmp_path):
    refused = json.dumps({"status": "REQUEST_NOT_PROCESSED", "message": ["daily threshold reached"]}).encode()
    web = Web({"api.bls.gov": refused})
    http = http_of(tmp_path, web)
    with pytest.raises(SourceError, match="daily threshold"):
        bls.series("CUSR0000SA0", START, http, TODAY)
    with pytest.raises(SourceError):
        bls.series("CUSR0000SA0", START, http, TODAY)
    assert len(web.calls) == 2, "the refused answer must not be served from the cache"


def test_bts_reads_the_recorded_passengers(tmp_path):
    web = Web({"data.bts.gov": fixture("bts_passengers.json")})
    s = bts.series("u_s_airline_traffic_total_non_seasonally_adjusted", START, http_of(tmp_path, web))
    assert s.obs[-1] == Obs("2026-08-01", 83531000.0)
    r = ds.reading_of(ds.spec("airline_passengers"), s)  # type: ignore[arg-type]
    assert "from a year earlier (Aug 2026: 83,531,000 passengers)" in r.short
    with pytest.raises(SourceError, match="not a BTS column"):
        bts.series("date; drop table", START, http_of(tmp_path, web))


def test_fred_csv_skips_missing_days_and_refuses_another_series(tmp_path):
    web = Web({"id=WJFUELUSGULF": weekly_csv("WJFUELUSGULF"), "id=NOPE": b"<html>Not found</html>"})
    http = http_of(tmp_path, web)
    s = fred.series("WJFUELUSGULF", START, http)
    assert len(s.obs) == 149 and s.url == "https://fred.stlouisfed.org/series/WJFUELUSGULF"
    r = ds.reading_of(ds.spec("jet_fuel_spot"), s)  # type: ignore[arg-type]
    assert r.short.startswith("$2.75 per gallon (week of ") and "from a year earlier" in r.short
    with pytest.raises(SourceError, match="no series NOPE"):
        fred.series("NOPE", START, http)


def test_fred_uses_the_api_when_a_key_is_set_and_never_stores_or_shows_it(tmp_path, monkeypatch):
    monkeypatch.setenv("ERW_FRED_API_KEY", "s3cret")
    body = {"observations": [{"date": "2026-12-01", "value": "4.1"}, {"date": "2026-12-02", "value": "."}]}
    web = Web({"api.stlouisfed.org": json.dumps(body).encode()})
    s = fred.series("DGS10", START, http_of(tmp_path, web))
    assert s.obs == (Obs("2026-12-01", 4.1),) and "api_key=s3cret" in web.calls[0][0]
    assert all("s3cret" not in p.name for p in (tmp_path / "sources").iterdir())
    web.routes = {"api.stlouisfed.org": SourceError("HTTP 500")}
    with pytest.raises(SourceError) as err:
        fred.series("OTHER", START, http_of(tmp_path, web))
    assert "s3cret" not in str(err.value) and "api_key=KEY" in str(err.value)


def test_keyed_providers_say_which_free_key_to_get(tmp_path):
    http = http_of(tmp_path, Web())
    for module, sid, var in (
        (eia, "petroleum/pri/spt:RWTC:daily", "ERW_EIA_API_KEY"),
        (bea, "T10101:1:Q", "ERW_BEA_API_KEY"),
        (census, "marts:44X72:SM:yes", "ERW_CENSUS_API_KEY"),
    ):
        with pytest.raises(MissingKey, match=var):
            module.series(sid, START, http)
    assert http.fetch.calls == []  # type: ignore[attr-defined]
    status = {k["provider"]: k for k in key_status()}
    assert status["eia"]["required"] and not status["eia"]["set"] and not status["fred"]["required"]


def test_eia_bea_and_census_parse_their_documented_answers(tmp_path, monkeypatch):
    for var in ("ERW_EIA_API_KEY", "ERW_BEA_API_KEY", "ERW_CENSUS_API_KEY"):
        monkeypatch.setenv(var, "k")
    eia_body = {
        "response": {
            "data": [{"period": "2026-12-11", "value": "2.1"}, {"period": "2026-12-18", "value": 2.2}]
        }
    }
    bea_rows = [
        {"LineNumber": "1", "TimePeriod": "2026Q2", "DataValue": "2.4"},
        {"LineNumber": "1", "TimePeriod": "2026Q3", "DataValue": "3.1"},
        {"LineNumber": "2", "TimePeriod": "2026Q3", "DataValue": "9.9"},
    ]
    census_table = [
        ["cell_value", "time_slot_id", "error_data", "time", "us"],
        ["730,100", "0", "no", "2026-10", "1"],
        ["0.5", "0", "yes", "2026-10", "1"],
        ["734,200", "0", "no", "2026-11", "1"],
    ]
    web = Web(
        {
            "api.eia.gov": json.dumps(eia_body).encode(),
            "apps.bea.gov": json.dumps({"BEAAPI": {"Results": {"Data": bea_rows}}}).encode(),
            "api.census.gov": json.dumps(census_table).encode(),
        }
    )
    http = http_of(tmp_path, web)
    assert eia.series("petroleum/pri/spt:RWTC:weekly", START, http).obs[-1] == Obs("2026-12-18", 2.2)
    assert bea.series("T10101:1:Q", START, http, TODAY).obs == (
        Obs("2026-04-01", 2.4),
        Obs("2026-07-01", 3.1),
    )
    got = census.series("marts:44X72:SM:yes", START, http).obs
    assert got == (Obs("2026-10-01", 730100.0), Obs("2026-11-01", 734200.0))


def test_census_answering_with_a_web_page_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("ERW_CENSUS_API_KEY", "bad")
    web = Web({"api.census.gov": b"<html><title>Invalid Key</title></html>"})
    with pytest.raises(SourceError, match="no table"):
        census.series("marts:44X72:SM:yes", START, http_of(tmp_path, web))


def test_treasury_yields_and_the_spread(tmp_path):
    def year_file(year: int) -> bytes:
        return f'Date,"1 Mo","2 Yr","10 Yr"\n12/24/{year},4.0,4.85,5.04\n12/23/{year},4.0,N/A,5.00\n'.encode()

    web = Web({f"/{y}/all": year_file(y) for y in (2023, 2024, 2025, 2026)})
    http = http_of(tmp_path, web)
    ten = treasury.series("10 Yr", START, http, TODAY)
    assert ten.obs[-1] == Obs("2026-12-24", 5.04) and len(ten.obs) == 7 and "2026" in ten.url
    spread = treasury.series("10 Yr-2 Yr", START, http, TODAY)
    assert spread.obs[-1].value == pytest.approx(0.19) and len(spread.obs) == 4  # the N/A days are skipped
    with pytest.raises(SourceError, match="no column"):
        treasury.series("7 Yr", START, http, TODAY)


def test_new_york_fed_rate(tmp_path):
    body = {
        "refRates": [
            {"effectiveDate": "2026-12-23", "percentRate": 4.14},
            {"effectiveDate": "2026-12-22", "percentRate": 4.13},
        ]
    }
    web = Web({"markets.newyorkfed.org": json.dumps(body).encode()})
    s = nyfed.series("effr", START, http_of(tmp_path, web), TODAY)
    assert s.obs[-1] == Obs("2026-12-23", 4.14) and "unsecured/effr" in web.calls[0][0]
    with pytest.raises(SourceError, match="not a New York Fed rate"):
        nyfed.series("libor", START, http_of(tmp_path, web), TODAY)


# ------------------------------------------------------------------ choosing a provider, and failing
def test_the_first_usable_provider_is_read_and_named(tmp_path, monkeypatch):
    sp = ds.spec("jet_fuel_spot")
    assert sp is not None and [p for p, _ in sp.sources] == ["eia", "fred"]
    web = Web({"id=WJFUELUSGULF": weekly_csv("WJFUELUSGULF")})
    r = ds.read(sp, http_of(tmp_path, web), TODAY)  # no EIA key: FRED's copy of the EIA series
    assert (r.provider, r.series_id) == ("fred", "WJFUELUSGULF") and "St. Louis" in r.source
    monkeypatch.setenv("ERW_EIA_API_KEY", "k")
    rows = [{"period": (TODAY - timedelta(days=7 * i)).isoformat(), "value": 2.0} for i in range(60, -1, -1)]
    web2 = Web({"api.eia.gov": json.dumps({"response": {"data": rows}}).encode()})
    r2 = ds.read(sp, http_of(tmp_path / "b", web2), TODAY)
    assert r2.provider == "eia" and "Energy Information" in r2.source


def test_a_copy_that_stopped_updating_is_not_shown_as_the_current_value(tmp_path):
    # live, FRED's copy of the EIA jet fuel price ended in September when checked in December
    sp = ds.spec("jet_fuel_spot")
    rows = ["observation_date,WJFUELUSGULF"]
    d = TODAY - timedelta(days=113 + 7 * 150)
    for i in range(150):
        d += timedelta(days=7)
        rows.append(f"{d.isoformat()},{2.0 + 0.005 * i:.3f}")
    web = Web({"fredgraph.csv?id=WJFUELUSGULF": "\n".join(rows).encode()})
    with pytest.raises(SourceError, match="too old to show as the current value"):
        ds.read(sp, http_of(tmp_path, web), TODAY)


def test_a_series_no_provider_can_serve_gives_no_reading_and_says_why(tmp_path):
    web = Web({"fred.stlouisfed.org": SourceError("could not connect (TimeoutError)")})
    found, problems = ds.readings(["airlines"], http_of(tmp_path, web), TODAY)
    assert found == []
    by_factor = {p.split(":")[0]: p for p in problems}
    assert len(problems) == len(ds.specs_for(["airlines"]))
    jet = by_factor["Jet fuel spot price"]
    assert "EIA needs a free API key (ERW_EIA_API_KEY" in jet and "FRED series WJFUELUSGULF" in jet
    assert "could not connect" in jet or "did not answer earlier in this run" in jet
    # FRED is asked once in the run, not once per series
    assert sum("fred.stlouisfed.org" in url for url, _ in web.calls) == 1
    assert "BTS series" in by_factor["US airline passenger growth"]


def test_a_series_that_does_not_exist_is_reported_not_replaced(tmp_path):
    sp = ds.Spec("k", "Made-up", "Made-up", "macro", "+", "level", "{v}", "pct", (("eia", "a:b:c"),))
    with pytest.raises(MissingKey):
        ds.read(sp, http_of(tmp_path, Web()), TODAY)
    sp2 = ds.Spec("k", "Made-up", "Made-up", "macro", "+", "level", "{v}", "pct", (("fred", "NOSUCH"),))
    with pytest.raises(SourceError, match="FRED series NOSUCH: HTTP 404"):
        ds.read(sp2, http_of(tmp_path, Web()), TODAY)


# ------------------------------------------------------------------ the HTTP layer
def test_requests_are_cached_paced_per_provider_and_carry_a_generic_client_name(tmp_path):
    now = [100.0]
    waits: list[float] = []
    web = Web({"a.test": b"A", "b.test": b"B"})
    http = Http(cache_dir=tmp_path, fetch=web, clock=lambda: now[0], sleep=waits.append)
    assert http.get("https://a.test/1", provider="fred", max_age_s=60) == b"A"
    assert http.get("https://a.test/1", provider="fred", max_age_s=60) == b"A"
    assert len(web.calls) == 1, "the second call is served from the cache"
    http.get("https://a.test/2", provider="fred", max_age_s=60)
    http.get("https://b.test/1", provider="bts", max_age_s=60)
    assert waits == [3.0], "FRED is asked slowly; another provider does not wait for it"
    assert "@" not in web.headers["User-Agent"] and "research" in web.headers["User-Agent"]


def test_a_server_error_is_tried_again_and_then_reported(tmp_path):
    web = Web({"flaky.test": [SourceError("HTTP 503"), SourceError("HTTP 500"), b"ok"]})
    assert http_of(tmp_path, web).get("https://flaky.test/x", provider="bts", max_age_s=60) == b"ok"
    assert len(web.calls) == 3
    down = Web({"down.test": SourceError("HTTP 503")})
    with pytest.raises(SourceError, match="HTTP 503 for https://down.test/x"):
        http_of(tmp_path, down).get("https://down.test/x", provider="bts", max_age_s=60)
    assert len(down.calls) == 3
    missing = Web()
    with pytest.raises(SourceError, match="HTTP 404"):
        http_of(tmp_path, missing).get("https://gone.test/x", provider="bts", max_age_s=60)
    assert len(missing.calls) == 1, "a 404 is an answer, not an overload"


# ------------------------------------------------------------------ company records
def test_company_names_match_only_the_company():
    assert core_name("Pfizer Inc") == "pfizer" and core_name("Lockheed Martin Corp") == "lockheed martin"
    assert core_name("VERTEX PHARMACEUTICALS INC / MA") == "vertex pharmaceuticals"
    assert core_name("The Boeing Company") == "boeing"
    assert same_company("Pfizer Laboratories Div Pfizer Inc", "pfizer")
    assert same_company("LOCKHEED MARTIN CORPORATION", "lockheed martin")
    assert not same_company("Pfizerton Ltd", "pfizer") and not same_company(
        "Sikorsky Aircraft", "lockheed martin"
    )
    assert not same_company("ABM Industries", "ab"), "a very short name matches only itself"


def test_clinical_trials_counts_only_trials_the_company_leads(tmp_path):
    data = json.loads(fixture("clinicaltrials_vertex.json"))
    other = json.loads(json.dumps(data["studies"][0]))
    other["protocolSection"]["sponsorCollaboratorsModule"]["leadSponsor"]["name"] = "Vertex Group Hospital"
    other["protocolSection"]["identificationModule"]["nctId"] = "NCT00000000"
    data["studies"].append(other)
    web = Web({"clinicaltrials.gov": json.dumps(data).encode()})
    p = clinicaltrials.pipeline("Vertex Pharmaceuticals Inc", http_of(tmp_path, web), TODAY)
    assert len(p.trials) == 14 and p.other_sponsors == 1
    assert p.sponsors == ["Vertex Pharmaceuticals Incorporated"]
    assert sum(p.by_phase().values()) <= 14 and p.by_phase()["PHASE3"] >= 1
    nxt = p.next_readouts()
    assert nxt and all(t.phase == "PHASE3" and t.completion >= "2026-12" for t in nxt)
    assert nxt[0].url.startswith("https://clinicaltrials.gov/study/NCT")
    assert "query.lead=vertex+pharmaceuticals" in web.calls[0][0]


def test_fda_approvals_match_the_abbreviated_sponsor_name(tmp_path):
    assert openfda.sponsor_matches("VERTEX PHARMS INC", "vertex pharmaceuticals")
    assert not openfda.sponsor_matches("VERTEX LABS", "vertex pharmaceuticals")
    web = Web({"api.fda.gov": fixture("openfda_vertex.json")})
    a = openfda.approvals("Vertex Pharmaceuticals Inc", http_of(tmp_path, web), TODAY)
    assert a.applications == 10 and a.sponsors == ["VERTEX PHARMS", "VERTEX PHARMS INC"]
    assert [(x.date, x.brand) for x in a.new_drugs()] == [
        ("2025-01-30", "JOURNAVX"),
        ("2024-12-20", "ALYFTREK"),
    ]
    assert "sponsor_name:VERTEX*" in urllib.parse.unquote(web.calls[0][0])
    assert a.new_drugs()[0].url.endswith(
        "ApplNo=" + "".join(c for c in a.new_drugs()[0].application if c.isdigit())
    )


def test_fda_no_match_is_empty_and_an_outage_is_an_error(tmp_path):
    none = openfda.approvals("Zzz Nosuch Inc", http_of(tmp_path, Web()), TODAY)  # openFDA answers 404
    assert none.applications == 0 and none.recent == []
    down = Web({"api.fda.gov": SourceError("HTTP 503")})
    with pytest.raises(SourceError, match="HTTP 503"):
        openfda.approvals("Vertex Pharmaceuticals Inc", http_of(tmp_path / "b", down), TODAY)


def test_federal_contracts_sum_the_companys_recipients_by_fiscal_year(tmp_path):
    web = Web(
        {
            "2026-09-30": fixture("usaspending_lockheed_fy2026.json"),
            "2025-09-30": fixture("usaspending_lockheed_fy2025.json"),
        }
    )
    c = usaspending.contracts("Lockheed Martin Corp", http_of(tmp_path, web), TODAY)
    assert sorted(c.by_year) == [2025, 2026]
    rows = json.loads(fixture("usaspending_lockheed_fy2026.json"))["results"]
    mine = [r for r in rows if r["name"].startswith("LOCKHEED MARTIN")]
    assert len(mine) < len(rows), "the fixture holds a recipient under another name (left out)"
    assert c.by_year[2026] == pytest.approx(sum(r["amount"] for r in mine))
    assert all(n.startswith("LOCKHEED MARTIN") for n in c.recipients)
    assert usaspending.latest_fiscal_year(date(2026, 9, 30)) == 2025
