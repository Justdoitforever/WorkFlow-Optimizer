"""The document screen (erw.services.doc_screen): which company a sentence or table row is about, what kind
of text it is, and whether a cited sentence supports the item. Synthetic snippets that mimic the dress
rehearsal's failures (a sector note's peer sections, a price-target table read as guidance, survey and
ratings-key wording, a biography cited for capital allocation); no broker's text is copied."""

from __future__ import annotations

import json

import pytest

from erw.agents.stage2_packs import pack_by_id
from erw.agents.stage2_reports import analyze, pack_names
from erw.agents.stage2_research import Corpus, screened_docs
from erw.agents.stage2_sources import user_documents
from erw.ingest import kpi_vocab as kv
from erw.ingest import research_extract as rx
from erw.ingest.company_identity import from_names
from erw.services import doc_screen as ds
from erw.services import research_docs as docs

ME = from_names("Northwind Software Inc.", "NWND")
# a small stand-in for SEC's company list: core name -> ticker, ticker -> core names
LISTED = (
    {"contoso systems": "CTSO", "fabrikam networks": "FBKM", "northwind software": "NWND"},
    {"CTSO": ("contoso systems",), "FBKM": ("fabrikam networks",), "NWND": ("northwind software",)},
)

SECTOR_NOTE = """Software sector: takeaways from our investor tour
We met with Northwind Software, Contoso Systems and Fabrikam Networks, among others.
Demand for security software stayed strong across the group.
Northwind Software: management said seat growth accelerated to 12% in the quarter.
The company plans to raise list prices in the spring, its first increase in two years.
Contoso Systems (CTSO): backlog grew 20% and bookings were the best in the company's history.
Key drivers of growth are AI security and platform consolidation, management said.
The company expects net revenue retention of 125% next year.
Fabrikam Networks (FBKM) repurchased 5% of its shares this year.
Northwind Software also said churn was stable at 4%.
"""


def _verdicts(text: str, scope: str = "sector", listed=LISTED, doc_type: str = "broker_report"):
    screen = ds.Screen(ME, scope, doc_type, text, listed)
    return [(s, v) for _p, s, v in screen.walk([(1, text)])], screen


def _usable(text: str, **kw) -> list[str]:
    rows, _ = _verdicts(text, **kw)
    return [s for s, v in rows if v.usable]


# ------------------------------------------------------------------ which company
def test_sector_note_sentences_follow_the_company_named_last():
    kept = _usable(SECTOR_NOTE)
    assert any(s.startswith("Northwind Software: management said seat growth") for s in kept)
    # names nobody, but follows a Northwind sentence: Northwind's
    assert any(s.startswith("The company plans to raise list prices") for s in kept)
    assert any(s.startswith("Northwind Software also said churn") for s in kept)
    # a peer's section, including its unnamed sentences, is not the company's
    joined = " ".join(kept)
    for peer in ("backlog grew 20%", "AI security", "net revenue retention of 125%", "repurchased 5%"):
        assert peer not in joined
    # the list of companies and the industry sentence after it are about none in particular
    assert "We met with Northwind" not in joined and "Demand for security software" not in joined


def test_why_a_sentence_was_left_out():
    rows, _ = _verdicts(SECTOR_NOTE)

    def why(part: str) -> ds.Verdict:
        return next(v for s, v in rows if part in s)

    assert why("backlog grew 20%").about == ds.OTHER
    assert "CTSO" in why("backlog grew 20%").reason
    assert "list of companies" in why("We met with Northwind Software").reason
    assert why("Key drivers of growth").reason.startswith("about another company")


def test_without_the_company_list_a_sector_note_counts_only_sentences_that_name_the_company():
    # SEC's list cannot be read: nothing is carried over from an earlier sentence (no guessing), and the
    # screen says so
    rows, screen = _verdicts(SECTOR_NOTE, listed=None)
    kept = [s for s, v in rows if v.usable]
    assert kept and all("Northwind" in s for s in kept)
    assert not any("raise list prices" in s for s in kept)
    assert any("could not be read" in n for n in screen.notes)
    # tickers the note prints are still recognised
    assert any(v.about == ds.OTHER and "CTSO" in v.others for _s, v in rows)


def test_a_company_note_is_about_the_company_unless_a_sentence_names_only_a_peer():
    note = (
        "Northwind Software reported revenue growth of 11% in the quarter. "
        "Seat growth was 9% as larger customers added users. "
        "Contoso Systems (CTSO) cut prices by 20% in the quarter to win deals. "
        "Its gross margin fell by several points as a result. "
        "Northwind's churn was stable for the fourth quarter in a row."
    )
    rows, _ = _verdicts(note, scope="company")

    def about(part: str) -> str:
        return next(v.about for s, v in rows if part in s)

    assert about("Seat growth was 9%") == ds.COMPANY
    assert about("cut prices by 20%") == ds.OTHER
    assert about("Its gross margin fell") == ds.OTHER  # "Its" right after a peer sentence is the peer's
    assert about("Northwind's churn") == ds.COMPANY


def test_management_on_a_call_speaks_for_the_company_whoever_it_names():
    call = "We are extending our app to the Contoso Systems (CTSO) platform, which broadens our reach."
    rows, _ = _verdicts(call, scope="company", doc_type="earnings_call")
    assert rows[0][1].usable


def test_own_products_named_after_the_company_are_not_other_companies():
    listed = ({**LISTED[0], "firefly": "FFLY"}, {**LISTED[1], "FFLY": ("firefly",)})
    text = (
        "Northwind Firefly grew users 40%. Firefly is now in every plan. Firefly adoption was strong. "
        "Firefly drove upsell."
    )
    rows, _ = _verdicts(text, scope="company", listed=listed)
    assert all(v.about == ds.COMPANY for _s, v in rows)


def test_one_ordinary_word_or_generic_words_are_not_a_company_without_its_ticker():
    listed = (
        {**LISTED[0], "target": "TGT", "global ai": "GLAI"},
        {**LISTED[1], "TGT": ("target",), "GLAI": ("global ai",)},
    )
    text = "Global AI Accelerator Market Report. Target pricing was raised. We see a price target of $50."
    screen = ds.Screen(ME, "company", "broker_report", text, listed)
    assert screen.others_in("Global AI Accelerator Market Report 2026 shows demand.") == []
    assert screen.others_in("Target pricing was raised by Northwind.") == []


# ------------------------------------------------------------------ what kind of text
@pytest.mark.parametrize(
    ("sentence", "kind"),
    [
        ("OW = Overweight, EW = Equal Weight, UW = Underweight, NR = Not Rated.", ds.BOILERPLATE),
        (
            "Relative to YOUR current earnings forecast, is there greater risk at the next result?",
            ds.BOILERPLATE,
        ),
        ("Is there an upcoming catalyst for the company over the next three months?", "question"),
        (
            "Before that, Mr. Smith previously worked at Northwind as a general manager in Europe.",
            ds.BOILERPLATE,
        ),
        ("Revenues 1,000 1,100 1,210 1,330 EBIT 300 330 360 400 EPS 4.00 4.50 5.10 5.60", ds.TABLE_ROW),
        ("Exhibit 4 - Survey results by vendor and spend intention for the next year", ds.TABLE_ROW),
        ("Prior NWND UW ow $225.00 $270.00 CTSO ow $400.00 $335.00", ds.TABLE_ROW),
        ("Jane Doe, CFA (1-212) 555-0100 Equity Research 11 September 2026 Investment Thesis", ds.TABLE_ROW),
        ("Risk governance Page Strategic Risk88 Capital Risk89-99 Liquidity Risk100-107", ds.TABLE_ROW),
        ("For a reconciliation of results to the managed basis, refer to page 6.", ds.BOILERPLATE),
        (
            "Market data provider and its suppliers shall have no liability for errors in this transcript.",
            ds.BOILERPLATE,
        ),
        (
            "The statements below are forward-looking statements within the meaning of the safe harbor.",
            ds.BOILERPLATE,
        ),
        ("Seat growth accelerated to 12% in the quarter as pricing held.", ds.FACT),
        ("We expect revenue growth of 10% next year on stronger seat adds.", ds.FORECAST),
        ("We believe the market underestimates the pricing lever.", ds.OPINION),
    ],
)
def test_kinds(sentence, kind):
    v, _ = ds.Screen(ME, "company", "broker_report", sentence, LISTED).sentence(sentence, ds.COMPANY)
    assert v.kind == kind, v
    assert v.usable == (kind in ds.PROSE)


def test_management_guidance_on_a_call():
    s = "For fiscal 2027, we are targeting total revenue of $1.2 billion to $1.25 billion."
    v, _ = ds.Screen(ME, "company", "earnings_call", s, LISTED).sentence(s, ds.COMPANY)
    assert v.kind == ds.GUIDANCE and v.usable
    # a transcript's page footer run into the sentence does not hide the guidance in it
    s2 = "We expect a non-GAAP tax rate of approximately 18%. © COPYRIGHT 2026, TRANSCRIPT VENDOR LP."
    v2, _ = ds.Screen(ME, "company", "earnings_call", s2, LISTED).sentence(s2, ds.COMPANY)
    assert v2.usable


# ------------------------------------------------------------------ table rows
@pytest.mark.parametrize(
    ("label", "table", "usable"),
    [
        ("Contoso Systems, Inc. (CTSO)* ow", "", False),  # a peer's row of a price-target table
        ("Northwind Software Inc. (NWND)", "", False),  # the company's own row of the same table
        ("Total revenue", "Price target history", False),
        ("Total revenue", "Estimates vs guidance", True),
        ("Northwind Digital Media revenue", "", True),  # a line of the company's accounts
    ],
)
def test_table_rows(label, table, usable):
    v = ds.Screen(ME, "sector", "broker_report", "Contoso Systems (CTSO) and Fabrikam (FBKM)", LISTED).row(
        label, table
    )
    assert (v.kind != ds.TABLE_ROW) == usable, v


# ------------------------------------------------------------------ evidence supports the claim
@pytest.mark.parametrize(
    ("topic", "keywords", "sentence", "ok"),
    [
        (
            "Customer concentration",
            ("accounted for", "% of revenue"),
            "Whether services are distinct obligations to be accounted for separately takes judgment.",
            False,
        ),
        (
            "Customer concentration",
            ("accounted for", "% of revenue"),
            "Our largest customer accounted for 14% of revenue in fiscal 2025.",
            True,
        ),
        (
            "Capital allocation",
            ("repurchase", "dividend", "acquisition"),
            "We focus on new user acquisition.",
            False,
        ),
        (
            "Capital allocation",
            ("repurchase", "dividend", "acquisition"),
            "The acquisition of Fabrikam closed in the second quarter.",
            True,
        ),
        (
            "Capital allocation",
            ("repurchase", "dividend", "acquisition"),
            "Before that, Mr. Smith previously worked at Northwind, joining via the acquisition of Widgets.",
            False,
        ),
        (
            "Supply and capacity commitments",
            ("purchase obligations", "capacity"),
            "The rule changed the total loss-absorbing capacity requirement.",
            False,
        ),
        (
            "Supply and capacity commitments",
            ("purchase obligations", "capacity"),
            "We committed to additional data center capacity through 2028.",
            True,
        ),
        (
            "Geopolitics",
            ("geopolitical", "war", "conflict"),
            "The firm may have a conflict of interest.",
            False,
        ),
        (
            "Cybersecurity",
            ("cyber", "breach"),
            "Breaches in risk appetite are escalated to the board.",
            False,
        ),
        ("Cybersecurity", ("cyber", "breach"), "A breach of our systems could expose customer data.", True),
        (
            "Supply chain",
            ("supply chain", "supplier"),
            "Our content supply chain product grew quickly.",
            False,
        ),
        ("Foreign exchange", ("exchange rate", "currency"), "Revenue in constant currency grew 9%.", False),
        (
            "Foreign exchange",
            ("exchange rate", "currency"),
            "Currency fluctuations reduced revenue by 2%.",
            True,
        ),
    ],
)
def test_evidence_must_support_the_item(topic, keywords, sentence, ok):
    assert ds.evidence_check(topic, keywords)(sentence) is ok


# ------------------------------------------------------------------ Stage 2 reads only screened sentences
def test_stage2_research_reader_ignores_peer_sections_survey_and_ratings_key():
    survey = (
        "OW = Overweight, EW = Equal Weight, UW = Underweight. "
        "Relative to YOUR current earnings forecast, is there a greater risk of a miss? "
        "Is there an upcoming catalyst for the company over the next three months?"
    )
    raw = user_documents(
        [{"input_id": "u1", "kind": "sell_side_report", "content": SECTOR_NOTE + survey}], fetch=False
    )
    c = Corpus(company="Northwind Software Inc.", tickers=["NWND"], docs=raw)
    pack = pack_by_id("generic")
    found = analyze(screened_docs(c), pack, pack_names(pack))
    cited = [
        s.quote
        for item in (*found.drivers, *found.kpis, *found.external, *found.internal)
        for s in item.sources
    ]
    text = " ".join(cited)
    assert "backlog grew 20%" not in text and "AI security" not in text and "125%" not in text
    assert "YOUR" not in text and "Overweight" not in text and "upcoming catalyst" not in text
    # unscreened, the same document proposes the peer's drivers: the screen is what removes them
    unscreened = analyze(raw, pack, pack_names(pack))
    assert "AI security" in {d.name for d in unscreened.drivers}
    assert "AI security" not in {d.name for d in found.drivers}


# ------------------------------------------------------------------ the store: every reader gets the screen
def _store(root, run_id: str, rec: dict) -> None:
    folder = root / run_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{rec['doc_id']}.json").write_text(json.dumps(rec), encoding="utf-8")


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    return tmp_path


def _rec(**over) -> dict:
    page = (
        "XYZ Securities\nEquity Research\n"
        "Software sector note. Northwind Software (NWND): lowering PT to $225 (from $270); Underweight.\n"
        "Contoso Systems (CTSO): raising PT to $400 (from $335).\n"
        "Exhibit 2 - Estimates vs guidance\n"
    )
    rec = {
        "doc_id": "doc_sector1",
        "run_id": "r",
        "filename": "sector note.pdf",
        "doc_type": "broker_report",
        "scope": "sector",
        "broker": "XYZ Securities",
        "report_date": "2026-10-12",
        "company": "Northwind Software Inc.",
        "ticker": "NWND",
        "include": True,
        "text": [page],
        "content_pages": [1],
        "values": [
            _val("Contoso Systems, Inc. (CTSO)* ow", "fin.contoso_systems_inc_ow", "FY2027", 335.0),
            _val("Northwind Software Inc. (NWND)", "fin.northwind", "FY2027", 270.0),
            _val("Total Revenue", "revenue", "FY2026", 1100.0, table="Exhibit 2 - Estimates vs guidance"),
        ],
        "statements": [],
        "points": [
            {"kind": "upside", "text": "Contoso Systems (CTSO): raising PT to $400 (from $335).", "page": 1},
        ],
        "view": {},
        "notes": [],
        # stored by the current reader: nothing is re-read from the text on load
        "kpi_rules": kv.RULES_VERSION,
        "view_rules": rx.VIEW_RULES,
        "extract_version": rx.EXTRACT_VERSION,
    }
    rec.update(over)
    return rec


def _val(label, metric, period, value, table=""):
    return {
        "page": 1,
        "table": table,
        "label": label,
        "metric": metric,
        "basis": "",
        "period": period,
        "period_label": period,
        "role": "guidance",
        "value": value,
        "unit": "usd_m",
        "low": None,
        "high": None,
        "estimate": True,
        "quote": f"{label}: {period} guidance {value}",
        "layer": "",
    }


def test_a_price_target_table_is_never_read_as_guidance(root):
    _store(root, "r", _rec())
    got = docs.guidance("r")
    assert [(g["metric"], g["value"]) for g in got] == [("revenue", 1100.0)]
    (rec,) = docs.documents("r", with_text=False)
    reasons = {x["text"]: x["reason"] for x in rec["screened_out"]}
    assert "another company" in reasons["Contoso Systems, Inc. (CTSO)* ow"]
    assert "comp or price-target table" in reasons["Northwind Software Inc. (NWND)"]
    # the peer's talking point is left out too, and the document says what was left out
    assert rec["points"] == []
    assert any(n.startswith("Left out as not the company's own") for n in rec["notes"])
    # the stored file is unchanged: the screen applies when it is read
    stored = json.loads((root / "r" / "doc_sector1.json").read_text(encoding="utf-8"))
    assert len(stored["values"]) == 3 and len(stored["points"]) == 1


def test_a_sector_notes_view_read_from_a_peers_passage_is_dropped(root):
    view = {
        "rating": "Overweight",
        "price_target": 400.0,
        "rating_quote": "Contoso Systems (CTSO): raising PT to $400 (from $335).",
        "field_quotes": {"price_target": "Contoso Systems (CTSO): raising PT to $400 (from $335)."},
        "page": 1,
    }
    _store(root, "r", _rec(view=view))
    (rec,) = docs.documents("r", with_text=False)
    assert rec["view"] == {}
    assert any(x["what"] == "broker view" for x in rec["screened_out"])
    # the same view read from the company's own passage stays
    ok = {**view, "rating": "Underweight", "price_target": 225.0}
    ok["rating_quote"] = ok["field_quotes"]["price_target"] = (
        "Northwind Software (NWND): lowering PT to $225."
    )
    _store(root, "r", _rec(view=ok))
    (rec,) = docs.documents("r", with_text=False)
    assert rec["view"].get("price_target") == 225.0


def test_the_companys_own_release_is_screened_as_its_own_voice(root):
    text = (
        "Northwind Software reports third-quarter results. Revenue rose 11%. "
        "Demand from Contoso Systems (CTSO) and Fabrikam Networks (FBKM) customers stayed strong. "
        "Rising interest rates and inflation continue to shape the outlook."
    )
    rec = _rec(
        doc_id="doc_release",
        doc_type="company_presentation",
        scope="sector",  # the extractor saw two tickers: still the company's own document
        text=[text],
        values=[],
        points=[],
        auto_source={"origin": "edgar", "kind": "press_release"},
    )
    _store(root, "r", rec)
    (got,) = docs.documents("r")
    assert any("interest rates" in s for _p, s in got["usable"])
