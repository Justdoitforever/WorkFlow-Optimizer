"""Stage 6 report editor: sections, claim tagging, checks, insert helpers, payload sync, PDF, wiring."""

from __future__ import annotations

import copy
import json

import pytest

from app.components import report_editor as ed
from app.pages import stage6_view as s6
from erw.domain.models import StageId
from erw.domain.stages import STAGES
from erw.export.report_pdf import report_pdf
from erw.services import report_doc as rd
from tests.fixtures_payloads import VALID

NVDA_STYLE = """# ACME: neutral at $50; value ~$55

*Demo note.*

**View.** Value of **$55** per share is +10% from $50.00. Neutral.

| Case | Value |
|---|---|
| Base | $55 |

**Risks.** Competition; rates.
"""

VALUATION = {
    "wacc_build": {"share_price": {"value": 50.0}},
    "football_field": [
        {"case": "base", "low": 50.0, "high": 60.0, "blended": 55.0},
        {"case": "upside", "blended": 80.0},
        {"case": "downside", "blended": 30.0},
        {"case": "probability-weighted", "blended": 55.0},
    ],
}
FORECAST = {
    "case_weights": {"base": 0.5, "upside": 0.25, "downside": 0.25},
    "statements": {
        "base": {"FY28": {"revenue": 1000.0, "ebit": 200.0}, "FY29": {"revenue": 1100.0, "ebit": 230.0}}
    },
}
HISTORY = {
    "facts": [
        {
            "line_item": "Revenue",
            "period": "FY25",
            "value": 800.0,
            "scale": 1_000_000,
            "status": "approved",
            "source": "10-K https://www.sec.gov/x",
        },
        {
            "line_item": "Revenue",
            "period": "FY26",
            "value": 900.0,
            "scale": 1_000_000,
            "status": "approved",
            "source": "10-K https://www.sec.gov/y",
        },
        {
            "line_item": "Net income",
            "period": "FY26",
            "value": 90.0,
            "scale": 1_000_000,
            "status": "approved",
        },
    ]
}


def inherited() -> dict:
    return {
        "brief": copy.deepcopy(VALID[StageId.BRIEF]),
        "history": HISTORY,
        "forecast": FORECAST,
        "valuation": VALUATION,
    }


# ------------------------------------------------------------------ sections
def test_split_bold_leads_and_reassemble():
    title, secs = rd.split_report_doc(NVDA_STYLE)
    assert title == "ACME: neutral at $50; value ~$55"
    assert [s["title"] for s in secs] == ["Summary", "View", "Risks"]
    assert [s["id"] for s in secs] == ["s1", "s2", "s3"]  # stable ids
    assert "| Base | $55 |" in secs[1]["body"]  # the table stays in its section
    again = rd.split_report_doc(NVDA_STYLE)[1]
    assert [s["id"] for s in again] == ["s1", "s2", "s3"]
    doc = rd.assemble({"report_title": title, "sections": secs})
    assert doc.startswith("# ACME") and "## View" in doc and "## Risks" in doc


def test_split_markdown_headings_and_default_outline():
    _, secs = rd.split_report_doc("# T\n\nIntro text.\n\n## Thesis\n\nA.\n\n## Risks\n\nB.")
    assert [s["title"] for s in secs] == ["Summary", "Thesis", "Risks"]
    v = rd.ensure_sections({}, "ACME (ACM)")
    assert [s["title"] for s in v["sections"]] == rd.DEFAULT_SECTIONS
    assert v["report_title"] == "ACME (ACM): research report"


def test_add_move_remove_sections_keep_doc_in_sync():
    v = rd.ensure_sections({"report_doc": NVDA_STYLE})
    v, sid = rd.add_section(v, "Catalysts", "Q4 results.")
    assert "## Catalysts" in v["report_doc"]
    v = rd.move_section(v, sid, -10)
    assert v["sections"][0]["id"] == sid
    v = rd.remove_section(v, sid)
    assert "Catalysts" not in v["report_doc"]


# ------------------------------------------------------------------ claims
def test_tag_claim_requires_exact_text_and_highlight_escapes_html():
    v = rd.ensure_sections({"report_doc": NVDA_STYLE})
    v2, err = rd.tag_claim(v, "s2", "not in the text", "reported_fact", [])
    assert err and v2 is v
    v2, err = rd.tag_claim(v, "s2", "Neutral.", "analyst_judgment", ["stage5:valuation", "https://x.test/a"])
    assert not err
    c = v2["claims"][-1]
    assert (
        c["section_id"] == "s2"
        and c["object_refs"] == ["stage5:valuation"]
        and c["evidence_ids"] == ["https://x.test/a"]
    )
    out = rd.highlight("a <script>x</script> Neutral. b", [c])
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert '<mark class="erw-hl erw-hl-analyst_judgment"' in out
    # edit the text away: the claim is reported as no longer anchored
    v2["sections"][1]["body"] = "Changed."
    assert rd.unanchored_claims(v2) == [len(v2["claims"]) - 1]


# ------------------------------------------------------------------ checks
def test_number_mismatch_and_checks_match_approval_rule():
    v = rd.ensure_sections({"report_doc": "# T\n\n**View.** Fair value is $57 per share vs a $50 price."})
    mism = rd.number_mismatches(v, VALUATION, FORECAST)
    assert mism == [("View", 57.0)]  # $50 matches the price; $57 matches nothing approved
    view = copy.deepcopy(VALID[StageId.VIEW])
    view["claims"].append({"text": "AI says so", "claim_type": "ai_generated"})
    checks = rd.editor_checks(rd.ensure_sections(view), inherited())
    blocking = [c.text for c in checks.blocking]
    assert blocking == STAGES[StageId.VIEW].approval_issues(rd.ensure_sections(view))
    assert any("AI-generated" in t for t in blocking)


def test_checks_ready_when_nothing_blocks():
    checks = rd.editor_checks(rd.ensure_sections(copy.deepcopy(VALID[StageId.VIEW])), inherited())
    assert not checks.blocking and checks.items[0].level == "ok"


# ------------------------------------------------------------------ insert helpers
def test_insert_helpers_use_only_approved_numbers():
    text, claims = rd.valuation_table(inherited())
    assert "$55.00" in text and "$80.00" in text and "| Base | 50% |" in text
    assert claims and claims[0]["object_refs"] == ["stage5:valuation"]
    text, claims = rd.key_financials(inherited())
    assert "| Revenue | 800 | 900 |" in text and claims[0]["claim_type"] == "reported_fact"
    assert "https://www.sec.gov/y" in claims[0]["evidence_ids"]
    text, claims = rd.scenario_table(inherited())
    assert "1,000" in text and claims[0]["object_refs"] == ["stage4:forecast"]
    v = rd.insert_block(rd.ensure_sections({}), "Valuation", *rd.valuation_table(inherited()))
    sec = rd.section_by_title(v, "Valuation")
    assert sec and "$55.00" in sec["body"] and v["claims"][0]["section_id"] == sec["id"]
    assert rd.valuation_table({}) == ("", [])


# ------------------------------------------------------------------ payload sync
def test_apply_edits_round_trip_and_no_invented_answers():
    inh = inherited()
    view = s6.editor_view(json.dumps({"report_doc": NVDA_STYLE}), inh)
    fields = s6.field_values(view)
    f = dict(zip([k for _, k in ed.FIELDS], fields, strict=True))
    f.update(
        rating_or_conviction="Own — medium conviction",
        price_target="55",
        fair_value_range_low="30",
        fair_value_range_high="80",
        catalysts="Q4 results | 2027-02-24\nCEO named",
        risks="Competition\n\nRates",
    )
    new = s6.apply_edits(
        view,
        inh["brief"],
        {"s2": {"title": "View", "body": "Own it. Value $55."}},
        [f[k] for _, k in ed.FIELDS],
        [],
        [],
    )
    assert new["price_target"] == 55.0 and new["fair_value_range"] == [30.0, 80.0]
    assert new["catalysts"] == [
        {"event": "Q4 results", "date": "2027-02-24"},
        {"event": "CEO named", "date": ""},
    ]
    assert new["risks"] == ["Competition", "Rates"]
    assert "Own it. Value $55." in new["report_doc"]
    assert new["key_question_answers"] == []  # empty rows are not saved as (blocking) empty answers
    # an answer typed in the Key questions tab is saved with its evidence split into URLs / object refs
    kq = [
        ("Yes, renewal ~90%.", "reported_fact", ["stage3:history", "https://x.test"]),
        ("", "analyst_judgment", []),
    ]
    new2 = s6.apply_edits(new, inh["brief"], {}, s6.field_values(new), kq, [])
    (ans,) = new2["key_question_answers"]
    assert ans["question"] == "Is the membership model durable?"
    assert ans["object_refs"] == ["stage3:history"] and ans["evidence_ids"] == ["https://x.test"]
    assert STAGES[StageId.VIEW].payload_model.model_validate(new2)  # still a valid ViewOutput


def test_old_payload_loads_unchanged_until_edited():
    view = copy.deepcopy(VALID[StageId.VIEW])
    view["report_doc"] = NVDA_STYLE
    ev = s6.editor_view(json.dumps(view), inherited())
    assert ev["claims"] == view["claims"] and ev["key_question_answers"] == view["key_question_answers"]
    same = s6.apply_edits(ev, inherited()["brief"], {}, s6.field_values(ev), [], [])

    def meaning(rows):  # empty lists and defaults don't change meaning
        return [{k: v for k, v in r.items() if v not in ([], "", None)} for r in rows]

    assert meaning(same["key_question_answers"]) == meaning(view["key_question_answers"])
    assert meaning(same["claims"]) == meaning(view["claims"])
    # re-saving through the evidence picker keeps "ev_1" an evidence id, not an object ref
    kq = [
        ("Yes: renewal has held near 90% for a decade.", "reported_fact", ["ev_1"]),
        ("Roughly the base case.", "analyst_judgment", []),
    ]
    again = s6.apply_edits(
        ev, inherited()["brief"], {}, s6.field_values(ev), kq, [("reported_fact", ["ev_1"])]
    )
    assert again["key_question_answers"][0]["evidence_ids"] == ["ev_1"]
    assert again["claims"][0]["evidence_ids"] == ["ev_1"] and again["claims"][0]["object_refs"] == []


def test_from_valuation_fills_target_and_range():
    v, note = s6.from_valuation({}, inherited())
    assert v["price_target"] == 55.0 and v["fair_value_range"] == [30.0, 80.0]
    assert "+10%" in note
    assert s6.from_valuation({}, {})[1].startswith("No approved")


def test_from_valuation_takes_the_approved_price_target_over_the_dcf_value():
    """Stage 5 approves a price target on its primary method (a multiple); the DCF is a cross-check. The
    report's 12-month price target must be that target, not the probability-weighted DCF value."""
    inh = inherited()
    approved = {"target": 47.5, "method": "pe"}
    inh[StageId.VALUATION.key] = {**inh[StageId.VALUATION.key], "price_target": approved}
    v, note = s6.from_valuation({}, inh)
    assert v["price_target"] == 47.5
    assert v["fair_value_range"] == [30.0, 80.0]  # the range still spans the cases
    assert "price target 47.50" in note and "-5%" in note
    # a target that is missing or not a positive number falls back to the weighted value
    for bad in ({}, {"target": None}, {"target": 0}, {"target": "n/a"}):
        inh[StageId.VALUATION.key]["price_target"] = bad
        assert s6.from_valuation({}, inh)[0]["price_target"] == 55.0


# ------------------------------------------------------------------ PDF
@pytest.mark.slow
def test_pdf_export_handles_tables_claims_and_unicode():
    view = rd.ensure_sections({"report_doc": NVDA_STYLE + "\n\n**Notes.** Margin ≥ 70% → fine — “quoted”."})
    view, _ = rd.tag_claim(view, "s2", "Neutral.", "analyst_judgment", [])
    pdf = report_pdf(view, "ACME Corp", "ACM")
    assert pdf.startswith(b"%PDF") and len(pdf) > 1500


# ------------------------------------------------------------------ wiring
def test_editor_layout_and_callbacks_wire(db_url, monkeypatch):
    monkeypatch.setenv("ERW_DB_URL", db_url)
    from app.main import create_app
    from app.services import _factory

    _factory.cache_clear()
    app = create_app()
    text = json.dumps(app.layout().to_plotly_json(), default=str)
    for i in (
        "rep-outline",
        "rep-sections",
        "rep-checks",
        "rep-tag-btn",
        "rep-exp-pdf",
        "view-preview",
        ed.fid("rating"),
    ):
        assert i in text
    outputs = " ".join(app.callback_map)
    assert "rep-download.data" in outputs and "rep-checks.children" in outputs
    _factory.cache_clear()
