"""A report the analyst wrote is not a broker's view, even when it cites a broker (made-up text)."""

from __future__ import annotations

from erw.ingest import research_extract as rx
from erw.ingest.pdf_pages import read_text
from erw.services import research_docs as docs

MEMO = (
    "Widget Corp: investment memo\nPrepared for class, November 2026\n"
    "Rating: Buy. Price target $140, based on 22x FY27 EPS.\n"
    "Deutsche Bank expects revenue growth of 9%; Deutsche Bank sees risk to margins. "
    "According to Deutsche Bank, churn is rising. Key risks include slower seat growth."
)


def _extract(text: str, filename: str = "my memo.docx") -> rx.Extraction:
    return rx.extract(read_text(text).pages, filename, "Widget Corp", "WDGT")


def test_own_report_is_text_only():
    ex = _extract(MEMO)
    assert ex.doc_type == "own_report" and ex.broker == ""
    assert ex.view.rating == "" and ex.view.price_target is None and ex.values == []
    assert any("your own report" in n for n in ex.notes) and ex.points  # still usable as text


def test_what_makes_it_a_brokers_report():
    # the broker's name heading the page
    named = _extract("Deutsche Bank Research\n" + MEMO, "x.txt")
    assert named.doc_type == "broker_report" and named.broker == "Deutsche Bank"
    # a research report's certification / disclosures
    disclosed = _extract(MEMO + "\nAnalyst Certification", "x.txt")
    assert disclosed.doc_type == "broker_report" and disclosed.view.price_target == 140
    # a file named after the broker (scanned reports whose logo OCR cannot read)
    assert _extract(MEMO, "db 11.02.26.txt").doc_type == "broker_report"


def test_own_report_never_reaches_the_street_numbers(tmp_path, monkeypatch):
    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    rec = docs.add_document("r", "my memo.txt", MEMO.encode(), company="Widget Corp", ticker="WDGT")
    assert rec["doc_type"] == "own_report" and rec["broker"] == ""
    assert "Your own report or notes" in docs.summary(rec)
    assert docs.broker_views("r") == [] and docs.broker_estimates("WDGT", "r") == ([], [])
    assert docs.forecast_lines("r") == [] and docs.broker_history("r") == {}
    assert len(docs.user_docs("r")) == 1  # Stage 2 can still read it


def test_a_stored_mislabelled_report_is_corrected_on_read(tmp_path, monkeypatch):
    import json

    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    old = {
        "doc_id": "doc_memo",
        "filename": "my memo.docx",
        "company": "Widget Corp",
        "ticker": "WDGT",
        "doc_type": "broker_report",  # as an older reader stored it
        "broker": "Deutsche Bank",
        "scope": "company",
        "text": [MEMO],
        "values": [{"metric": "revenue", "label": "Revenue", "role": "own", "period": "FY2027", "value": 1}],
        "statements": [],
        "view": {"rating": "Buy", "price_target": 140, "page": 1, "quote": ""},
        "view_rules": 2,
    }
    (tmp_path / "r").mkdir()
    (tmp_path / "r" / "doc_memo.json").write_text(json.dumps(old), encoding="utf-8")
    (rec,) = docs.documents("r")
    assert rec["doc_type"] == "own_report" and rec["broker"] == "" and rec["values"] == []
    assert docs.broker_views("r") == [] and any("your own report" in n for n in rec["notes"])
