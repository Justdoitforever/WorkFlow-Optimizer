"""Market signals: insider transactions (Form 4), 13F ownership and FINRA short interest. Fixtures are a
real Form 4 sale and grant (Adobe, 2026) and a trimmed FINRA answer; the 13F data set is built here in
the SEC's column layout. No network."""

from __future__ import annotations

import json
import zipfile
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from erw.ingest import market_signals as ms
from erw.ingest.sec import SecError
from erw.ingest.sources import Http, SourceError

FIX = Path(__file__).resolve().parents[2] / "fixtures" / "free_data"
TODAY = date(2026, 12, 26)
CIK = "0000796343"
SALE = (FIX / "form4_sale.xml").read_text(encoding="utf-8")
GRANT = (FIX / "form4_grant.xml").read_text(encoding="utf-8")
# the sale turned into an open-market purchase under a trading plan: same layout, two fields changed
BUY = SALE.replace("<transactionCode>S<", "<transactionCode>P<").replace("Forusz Jillian", "Buyer Pat")
PLAN_SALE = SALE.replace("<aff10b5One>0<", "<aff10b5One>1<")
# the same purchase by a holder of more than 10% who is neither an officer nor a director
HOLDER_BUY = (
    BUY.replace("Buyer Pat", "BIG HOLDER INC")
    .replace("<isOfficer>1<", "<isOfficer>0<")
    .replace("<isTenPercentOwner>0<", "<isTenPercentOwner>1<")
)


class Edgar:
    """SEC client stub: a filing list and the Form 4 documents behind it."""

    def __init__(self, tmp: Path, docs: dict[str, Any], forms: list[tuple[str, str]] | None = None) -> None:
        self.cache_dir, self.docs, self.user_agent, self.calls = tmp, docs, "test", []
        self.forms = forms if forms is not None else [("4", "2026-08-01")] * len(docs)

    def submissions(self, cik: str) -> dict[str, Any]:
        names = list(self.docs) + ["x.xml"] * (len(self.forms) - len(self.docs))
        return {
            "filings": {
                "recent": {
                    "form": [f for f, _ in self.forms],
                    "filingDate": [d for _, d in self.forms],
                    "accessionNumber": [f"0000796343-26-{i:06d}" for i in range(len(self.forms))],
                    "primaryDocument": ["xslF345X06/" + n for n in names],
                }
            }
        }

    def fetch_raw(self, url: str) -> bytes:
        self.calls.append(url)
        for name, body in self.docs.items():
            if url.endswith("/" + name):
                if isinstance(body, Exception):
                    raise body
                return body.encode()
        raise SecError(f"SEC returned HTTP 404 for {url}")


# ------------------------------------------------------------------ insider transactions
def test_form4_sale_is_read_and_a_grant_is_not_a_trade() -> None:
    (t,) = ms.parse_form4(SALE, CIK)
    assert (t["code"], t["shares"], t["price"], t["date"], t["plan"]) == (
        "S",
        416.0,
        264.33,
        "2026-07-29",
        False,
    )
    assert t["owner"] == "Forusz Jillian" and t["insider"] is True
    assert ms.parse_form4(GRANT, CIK) == []


def test_form4_about_another_issuer_is_refused() -> None:
    with pytest.raises(ms.NoData, match="another issuer"):
        ms.parse_form4(SALE, "0000320193")


def test_insider_reading_sums_sales_and_purchases(tmp_path: Path) -> None:
    c = Edgar(tmp_path, {"a.xml": SALE, "b.xml": PLAN_SALE, "c.xml": BUY, "d.xml": GRANT})
    s = ms.insider_transactions(CIK, c, TODAY)
    sold = 2 * 416 * 264.33
    assert s.detail["sold_usd"] == pytest.approx(sold) and s.detail["bought_usd"] == pytest.approx(sold / 2)
    assert s.detail["sold_under_plans_usd"] == pytest.approx(sold / 2)
    assert s.value == pytest.approx(-sold / 2)
    assert (
        "officers and directors sold $219,923 of shares in the open market (1 person; $109,961 under"
        in s.reading
    )
    assert "bought $109,961 (1 person)" in s.reading and "from 4 Form 4 filings" in s.reading
    assert "holders of more than 10%" not in s.reading
    assert "type=4" in s.url and s.as_of == "2026-12-26"
    assert len(c.calls) == 4
    ms.insider_transactions(CIK, c, TODAY)
    assert len(c.calls) == 4  # the forms are kept on disk: a filed Form 4 does not change


def test_a_large_holder_is_not_counted_as_an_officer_or_director(tmp_path: Path) -> None:
    assert ms.parse_form4(HOLDER_BUY, CIK)[0]["insider"] is False
    s = ms.insider_transactions(CIK, Edgar(tmp_path, {"a.xml": HOLDER_BUY, "b.xml": SALE}), TODAY)
    assert (
        "officers and directors sold $109,961" in s.reading
        and "and made no open-market purchase;" in s.reading
    )
    assert "holders of more than 10% bought $109,961 (1 holder)" in s.reading
    assert s.detail["bought_usd"] == 0 and s.detail["holders_bought_usd"] == pytest.approx(416 * 264.33)
    assert s.value == pytest.approx(-416 * 264.33) and s.detail["large_holders"] == ["BIG HOLDER INC"]


def test_insider_window_and_forms_other_than_4_are_left_out(tmp_path: Path) -> None:
    forms = [("4", "2026-01-05"), ("8-K", "2026-11-01"), ("4/A", "2026-11-02")]
    s = ms.insider_transactions(CIK, Edgar(tmp_path, {"a.xml": SALE}, forms), TODAY)
    assert "no Form 4 was filed" in s.reading and s.value == 0.0 and s.detail["filings"] == 0


def test_only_grants_says_no_open_market_trade(tmp_path: Path) -> None:
    s = ms.insider_transactions(CIK, Edgar(tmp_path, {"a.xml": GRANT}), TODAY)
    assert "no open-market purchase or sale" in s.reading and s.value == 0.0


def test_unreadable_form4_raises_instead_of_a_partial_total(tmp_path: Path) -> None:
    c = Edgar(tmp_path, {"a.xml": SALE, "b.xml": SecError("SEC returned HTTP 503")})
    with pytest.raises(SecError, match="503"):
        ms.insider_transactions(CIK, c, TODAY)


def test_more_filings_than_read_is_said(tmp_path: Path) -> None:
    c = Edgar(tmp_path, {"a.xml": SALE, "b.xml": SALE, "c.xml": SALE})
    s = ms.insider_transactions(CIK, c, TODAY, max_filings=2)
    assert "the most recent 2 of 3 filings read" in s.reading


# ------------------------------------------------------------------ short interest
def http(tmp: Path, answer: Any) -> Http:
    def fetch(url: str, headers: dict[str, str], data: bytes | None) -> bytes:
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, bytes) else json.dumps(answer).encode()

    return Http(cache_dir=tmp, fetch=fetch, min_interval=0, sleep=lambda s: None)


FINRA = json.loads((FIX / "finra_short_interest_adbe.json").read_text(encoding="utf-8"))


def test_short_interest_reading(tmp_path: Path) -> None:
    s = ms.short_interest("adbe", http(tmp_path, FINRA), TODAY, shares_outstanding=420e6)
    last = FINRA[-1]
    assert s.as_of == "2026-12-15" and s.value == last["currentShortPositionQuantity"]
    assert "sold short at the 2026-12-15 settlement" in s.reading and "% of shares outstanding" in s.reading
    assert "on the report before (2026-11-30)" in s.reading and "on a year earlier" in s.reading
    assert s.detail["share_of_outstanding"] == pytest.approx(last["currentShortPositionQuantity"] / 420e6)
    assert "ADBE" in s.source and "Adobe" in s.source


def test_short_interest_without_share_count_leaves_the_share_out(tmp_path: Path) -> None:
    s = ms.short_interest("ADBE", http(tmp_path, FINRA), TODAY)
    assert "shares outstanding" not in s.reading and s.detail["share_of_outstanding"] is None


def test_short_interest_other_symbol_rows_and_empty_answers_give_nothing(tmp_path: Path) -> None:
    with pytest.raises(ms.NoData, match="no short interest for ADB"):
        ms.short_interest("ADB", http(tmp_path / "a", FINRA), TODAY)  # rows are for ADBE: refused
    with pytest.raises(ms.NoData):
        ms.short_interest("ADBE", http(tmp_path / "b", []), TODAY)
    with pytest.raises(ms.NoData):
        ms.short_interest("ADBE", http(tmp_path / "c", b""), TODAY)  # FINRA answers 204 with no body


def test_short_interest_stale_or_failed_gives_nothing(tmp_path: Path) -> None:
    with pytest.raises(ms.NoData, match="too old"):
        ms.short_interest("ADBE", http(tmp_path / "a", FINRA[:5]), TODAY)
    with pytest.raises(SourceError):
        ms.short_interest("ADBE", http(tmp_path / "b", SourceError("HTTP 503")), TODAY)
    with pytest.raises(SourceError, match="unexpected answer"):
        ms.short_interest("ADBE", http(tmp_path / "c", {"statusCode": 400, "message": "Bad Request"}), TODAY)


# ------------------------------------------------------------------ institutional ownership
SUB = "ACCESSION_NUMBER\tFILING_DATE\tSUBMISSIONTYPE\tCIK\tPERIODOFREPORT"
COVER = "ACCESSION_NUMBER\tREPORTCALENDARORQUARTER\tISAMENDMENT\tFILINGMANAGER_NAME"
INFO = "\t".join(
    (
        "ACCESSION_NUMBER INFOTABLE_SK NAMEOFISSUER TITLEOFCLASS CUSIP FIGI VALUE SSHPRNAMT SSHPRNAMTTYPE "
        "PUTCALL"
    ).split()
)
WRONG_VALUE: dict[tuple[str, str], int] = {}  # (period, manager CIK) -> a value that fits no share price
ADBE, OTHER = "00724F101", "00724X999"  # the second: another issuer whose name also starts "ADOBE"
PAGE = (
    '<a href="/files/data/form-13f-data-sets/01sep2026-30nov2026_form13f.zip">2026 Q3</a>'
    '<a href="/files/data/form-13f-data-sets/01jun2026-31aug2026_form13f.zip">2026 Q2</a>'
)


def data_set(path: Path, period: str, holdings: dict[str, list[tuple[str, str, int, str]]]) -> None:
    """holdings: manager CIK -> [(issuer name, cusip, shares, put/call)]. Every manager files a 13F-HR."""
    subs, cover, info = [SUB], [COVER], [INFO]
    for i, (cik, rows) in enumerate(holdings.items()):
        acc = f"{cik}-26-{i:06d}"
        subs.append(f"{acc}\t10-NOV-2026\t13F-HR\t{cik}\t{period}")
        cover.append(f"{acc}\t{period}\tN\tMANAGER {cik[-1]} LLC")
        for j, (n, cu, sh, pc) in enumerate(rows):
            value = WRONG_VALUE.get((period, cik), sh * 500)  # every manager values a share at $500
            info.append(f"{acc}\t{j}\t{n}\tCOM\t{cu}\t\t{value}\t{sh}\tSH\t{pc}")
    # an amendment for an older quarter and its holdings: left out
    subs.append(f"amend-1\t11-NOV-2026\t13F-HR/A\t0000000001\t{period}")
    info.append(f"amend-1\t99\tADOBE INC\tCOM\t{ADBE}\t\t1\t999999999\tSH\t")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("SUBMISSION.tsv", "\n".join(subs) + "\n")
        z.writestr("COVERPAGE.tsv", "\n".join(cover) + "\n")
        z.writestr("INFOTABLE.tsv", "\n".join(info) + "\n")


def managers(shares: dict[int, int], name: str = "ADOBE INC") -> dict[str, list[tuple[str, str, int, str]]]:
    out = {f"000000000{m}": [(name, ADBE, sh, "")] for m, sh in shares.items()}
    out["0000000001"] = out.get("0000000001", []) + [
        ("ADOBE INC", ADBE, 5000, "Put")
    ]  # an option: not shares
    return out


class Sec13F:
    def __init__(self, tmp: Path, q3: dict[str, Any], q2: dict[str, Any], page: Any = PAGE) -> None:
        self.cache_dir, self.user_agent, self.page, self.downloads = tmp, "test", page, 0
        self.sets = {"01sep2026": ("30-SEP-2026", q3), "01jun2026": ("30-JUN-2026", q2)}

    def fetch_raw(self, url: str) -> bytes:
        if isinstance(self.page, Exception):
            raise self.page
        return self.page.encode()

    def download(self, url: str, dest: Path) -> None:
        self.downloads += 1
        period, holdings = self.sets[url.rsplit("/", 1)[1][:9]]
        if isinstance(holdings, Exception):
            raise holdings
        data_set(dest, period, holdings)


Q2 = managers({1: 100, 2: 200, 3: 300, 4: 400, 5: 500, 6: 600})
Q3 = managers({1: 150, 2: 200, 3: 100, 4: 400, 5: 500, 7: 50, 8: 70})  # 6 sold out; 7 and 8 are new filers
Q3["0000000006"] = [("OTHER CO", "999999999", 10, "")]  # still files, no longer holds Adobe
Q3["0000000002"].append(("ADOBE SYS INC", ADBE, 25, ""))  # the same security under another spelling


def test_13f_like_for_like_change_and_counts(tmp_path: Path) -> None:
    c = Sec13F(tmp_path, Q3, Q2)
    s = ms.institutional_ownership("ADOBE INC.", c, download=c.download)
    d = s.detail
    assert (d["cusip"], d["period"], d["previous_period"]) == (ADBE, "2026-09-30", "2026-06-30")
    assert d["holders"] == 7 and d["shares"] == 150 + 225 + 100 + 400 + 500 + 50 + 70
    # managers 1 to 6 filed in both quarters: 2,100 before, 1,375 now
    assert d["like_for_like_change"] == pytest.approx(1375 / 2100 - 1)
    assert (d["opened"], d["added"], d["reduced"], d["sold_out"]) == (0, 2, 1, 1)
    assert "7 13F filers held 1,495 shares at 2026-09-30" in s.reading and "against 2026-06-30" in s.reading
    assert "options and amendments left out" in s.reading and ADBE in s.source
    assert c.downloads == 2
    ms.institutional_ownership("Adobe Inc", c, download=c.download)
    assert c.downloads == 2  # the index is built once per data set
    assert not list((tmp_path / "sec" / "13f").glob("*.zip"))  # the 100 MB download is not kept


def test_13f_filer_whose_value_does_not_fit_the_share_price_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # manager 9 reported 90,000 shares worth $90 in the second quarter (shares and value swapped), and a
    # plausible 60 shares in the third: counted, it would show the managers selling almost everything
    monkeypatch.setitem(WRONG_VALUE, ("30-JUN-2026", "0000000009"), 90)
    q2 = {**Q2, "0000000009": [("ADOBE INC", ADBE, 90000, "")]}
    q3 = {**Q3, "0000000009": [("ADOBE INC", ADBE, 60, "")]}
    c = Sec13F(tmp_path, q3, q2)
    s = ms.institutional_ownership("Adobe Inc.", c, download=c.download)
    assert s.detail["filers_left_out"] == 1 and s.detail["holders"] == 7
    assert s.detail["like_for_like_change"] == pytest.approx(1375 / 2100 - 1)
    assert "1 filer(s) whose reported value does not fit the share price" in s.reading


def test_13f_value_in_thousands_keeps_the_filer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(WRONG_VALUE, ("30-SEP-2026", "0000000004"), 400 * 500 // 1000)  # the old unit
    c = Sec13F(tmp_path, Q3, Q2)
    s = ms.institutional_ownership("Adobe Inc.", c, download=c.download)
    assert s.detail["filers_left_out"] == 0 and s.detail["holders"] == 7


def test_13f_new_cusip_is_not_compared_with_the_quarter_before(tmp_path: Path) -> None:
    # after a reorganisation the shares carry a new CUSIP: the quarter before shows almost no holder
    q2 = {**managers({1: 100}), **{f"000000000{m}": [("OLD CO", "111111111", 100, "")] for m in range(2, 7)}}
    c = Sec13F(tmp_path, Q3, q2)
    s = ms.institutional_ownership("Adobe Inc.", c, download=c.download)
    assert s.detail["like_for_like_change"] is None and s.detail["comparable"] is False
    assert "no comparison with 2026-06-30" in s.reading and "Largest" not in s.reading
    assert "7 13F filers held 1,495 shares" in s.reading


def test_13f_name_that_fits_two_issuers_is_refused(tmp_path: Path) -> None:
    q3 = {k: list(v) for k, v in Q3.items()}
    for m in ("0000000003", "0000000004", "0000000005"):
        q3[m].append(("ADOBE INC", OTHER, 10, ""))
    c = Sec13F(tmp_path, q3, Q2)
    with pytest.raises(ms.NoData, match="more than one issuer"):
        ms.institutional_ownership("Adobe Inc.", c, download=c.download)


def test_13f_unknown_name_and_too_few_holders_give_nothing(tmp_path: Path) -> None:
    c = Sec13F(tmp_path, Q3, Q2)
    with pytest.raises(ms.NoData, match="no 13F holding is reported under"):
        ms.institutional_ownership("Zebra Unlisted Corp", c, download=c.download)
    with pytest.raises(ms.NoData, match="too few"):
        ms.institutional_ownership("Other Co", c, download=c.download)


def test_13f_download_failure_and_missing_list_raise(tmp_path: Path) -> None:
    c = Sec13F(tmp_path / "a", Q3, SecError("SEC returned HTTP 503"))
    with pytest.raises(SecError, match="503"):
        ms.institutional_ownership("Adobe Inc.", c, download=c.download)
    assert not list((tmp_path / "a" / "sec" / "13f").glob("*.zip"))
    for page in ("<html>moved</html>", SecError("SEC returned HTTP 403")):
        c = Sec13F(tmp_path / str(len(str(page))), Q3, Q2, page=page)
        with pytest.raises(SecError):
            ms.institutional_ownership("Adobe Inc.", c, download=c.download)


def test_13f_in_background_says_it_is_being_prepared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[list[str]] = []
    monkeypatch.setattr(ms, "prepare_in_background", lambda client, urls, download: started.append(urls))
    c = Sec13F(tmp_path, Q3, Q2)
    with pytest.raises(ms.NoData, match="being downloaded and indexed"):
        ms.institutional_ownership("Adobe Inc.", c, download=c.download, background=True)
    assert len(started) == 1 and c.downloads == 0
