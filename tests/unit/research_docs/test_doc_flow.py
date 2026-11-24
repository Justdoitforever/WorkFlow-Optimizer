# ruff: noqa: E501
"""Documents carried through the whole workflow: any format into one store, every stage reads it, later
uploads flag the stages that already have a version (never made stale). Synthetic documents only."""

from __future__ import annotations

import io
import zipfile

import pytest

from erw.agents.base import AGENTS, EXTRA_AGENTS, AgentContext
from erw.agents.doc_agents_flow import DocBriefAgent, DocReportAgent
from erw.domain.models import ClaimType, Evidence, Proposal, StageId, StageInput, Status
from erw.ingest import doc_formats
from erw.services import agent_runs as ar
from erw.services import doc_flow
from erw.services import research_docs as docs
from tests.fixtures_payloads import VALID

NOTE = "\n".join(
    [
        "XYZ Securities Equity Research",
        "Widget Corp (WDGT)  12 September 2026",
        "Rating: Overweight",
        "We raise our PT to $120 from $110, based on 20x CY27E EPS.",
        "Key risks include slower seat growth and pricing pressure from new entrants.",
        "In our view the key debate is whether margin expansion can continue into FY27.",
        "",
        "Key Metrics (FYE Nov)  $ in millions",
        "                         FY25A     FY26E     FY27E",
        "Revenue                  1,000     1,100     1,210",
        "Adj. EPS                  4.00      4.50      5.10",
        "",
        "Analyst Certification",
    ]
)
NOTE2 = (
    NOTE.replace("XYZ Securities", "ABC Capital")
    .replace("Overweight", "Neutral")
    .replace("We raise our PT to $120 from $110", "We keep our PT at $95")
    .replace("12 September 2026", "30 September 2026")
)
CALL = "\n".join(
    [
        "Widget Corp Q3 2026 Earnings Call",
        "Company Participants",
        "Operator: Welcome.",
        "Total ending ARR of $1.3 billion, growing 11% year-over-year.",
        "For FY '26, we are targeting total revenue of $1.09 billion to $1.11 billion.",
    ]
)
OTHER = "Gizmo Inc (GZMO) 1 October 2026\nRating: Buy\nWe raise our PT to $50.\nGizmo sells gizmos."


def _docx(paragraphs: list[str]) -> bytes:
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = f'<?xml version="1.0"?><w:document xmlns:w="{ns}"><w:body>{body}</w:body></w:document>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


def _xlsx(rows: list[list[object]], title: str = "Model") -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = title
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(docs, "root", lambda: tmp_path)
    return tmp_path


def add(run_id, name, text, stage=1, company="Widget Corp", ticker="WDGT"):
    data = text if isinstance(text, bytes) else text.encode()
    return docs.add_document(run_id, name, data, company=company, ticker=ticker, stage=stage)


# ------------------------------------------------------------------ any document
def test_formats_word_sheet_and_text_read_as_pages(root):
    rec = add("r", "note.docx", _docx(NOTE.splitlines()))
    assert rec["file_kind"] == "word" and rec["doc_type"] == "broker_report"
    assert rec["view"]["price_target"] == 120 and rec["added_stage"] == 1
    sheet = add(
        "r",
        "model.xlsx",
        _xlsx([["Line", "FY2024", "FY2025"], ["Revenue", 900, 1000], ["Net income", 90, 110]]),
    )
    assert sheet["file_kind"] == "sheet" and sheet["sheets"]["Model"][1] == ["Revenue", "900", "1000"]
    assert sheet["values"] == [] and not sheet["broker"]  # a model is not "the Street"
    assert docs.summary(sheet).startswith("Spreadsheet (1 sheet)")
    tables = doc_flow.sheet_tables(sheet)
    assert tables and {line.label for line in tables[0].lines} >= {"Revenue", "Net income"}
    v2 = add(
        "r",
        "model v2.xlsx",
        _xlsx([["Line", "FY2024", "FY2025"], ["Revenue", 900, 1005], ["Net income", 90, 111]]),
    )
    assert not v2.get("duplicate")  # a second version of a model is a different document
    csv = add("r", "export.csv", b"Line,FY2024,FY2025\nRevenue,900,1000\n")
    assert csv["file_kind"] == "sheet"


def test_spreadsheets_are_routed_only_when_they_are_consensus_exports():
    from app.components.doc_store import looks_like_consensus

    model = {
        "DCF": [
            ["Revenue", "FY26E", "FY27E"],
            ["FY26E revenue, low end of target", "1"],
            ["High multiple", "2"],
        ]
    }
    assert not looks_like_consensus(model)  # a model's own forecasts never become "the Street"
    export = {
        "s": [
            ["", "FY2026", "FY2027"],
            ["Revenue"],
            ["Mean", "1", "2"],
            ["Median", "1", "2"],
            ["High", "1", "2"],
            ["# of Estimates", "9", "8"],
        ]
    }
    assert looks_like_consensus(export)
    md = add("r", "notes.md", CALL)
    assert md["doc_type"] == "earnings_call"


def test_unsupported_and_empty_files_say_why(root, monkeypatch):
    with pytest.raises(doc_formats.UnsupportedFile, match="Save it as PDF"):
        add("r", "deck.pptx", b"PK\x03\x04")
    with pytest.raises(doc_formats.UnsupportedFile, match="Word file"):
        add("r", "broken.docx", b"not a zip")
    with pytest.raises(ValueError, match="No text found"):
        add("r", "blank.txt", b"   \n  ")
    import pypdfium2 as pdfium

    from erw.ingest import pdf_pages

    pdf = pdfium.PdfDocument.new()
    pdf.new_page(612, 792)
    buf = io.BytesIO()
    pdf.save(buf)
    monkeypatch.setattr(pdf_pages, "ocr_engine", lambda: "")
    with pytest.raises(ValueError, match="images \\(a scan\\) and no OCR engine"):
        add("r", "scan.pdf", buf.getvalue())
    assert docs.documents("r") == []  # nothing half-stored


def test_duplicates_and_other_companies(root):
    add("r", "a.txt", NOTE)
    assert add("r", "a copy.txt", NOTE, stage=4)["duplicate"]
    other = add("r", "gizmo.txt", OTHER)
    assert docs.status(other)[0] != "used"
    assert doc_flow.stages_for(other) in ([], [2])  # never the company's numbers
    assert len(docs.documents("r")) == 2


# ------------------------------------------------------------------ which stages can use what
def test_stages_for_follows_what_was_read(root):
    note = add("r", "xyz.txt", NOTE)
    call = add("r", "call.txt", CALL)
    assert doc_flow.stages_for(note) == [1, 2, 3, 4, 5, 6]  # actuals, estimates and a target
    assert 3 in doc_flow.stages_for(call) and 4 in doc_flow.stages_for(call)
    assert 5 not in doc_flow.stages_for(call)  # a call has no price target
    docs.set_routed("r", note["doc_id"], "a Capital IQ consensus export")
    routed = next(r for r in docs.documents("r") if r["doc_id"] == note["doc_id"])
    assert doc_flow.stages_for(routed) == [4, 5] and docs.status(routed)[0] == "excluded"


# ------------------------------------------------------------------ Stage 1 and Stage 6 agents
def test_stage1_key_questions_cite_documents(root):
    add("r", "xyz.txt", NOTE)
    add("r", "abc.txt", NOTE2)
    add("r", "call.txt", CALL)
    props = DocBriefAgent().propose(AgentContext("r", StageId.BRIEF, StageInput(), {}))
    assert props and all(p.target_path == "key_questions[]" for p in props)
    assert all(p.evidence and p.evidence[0].doc_id and p.evidence[0].page for p in props)
    street = props[0].proposed_value
    assert street["stage"] == 5 and "1 Buy, 1 Hold" in street["question"] and "$95-$120" in street["question"]
    assert any(p.proposed_value["stage"] == 4 and "guidance" in p.proposed_value["question"] for p in props)
    assert all(p.claim_type == ClaimType.ANALYST_JUDGMENT for p in props)
    # questions already in the brief are not proposed again
    payload = {"key_questions": [p.proposed_value for p in props]}
    again = DocBriefAgent().propose(AgentContext("r", StageId.BRIEF, StageInput(), payload))
    asked = {q["question"] for q in payload["key_questions"]}
    assert not [p for p in again if p.proposed_value["question"] in asked]


def test_stage6_market_view_claims_and_risks(root):
    add("r", "xyz.txt", NOTE)
    add("r", "abc.txt", NOTE2)
    inp = StageInput(inherited={"valuation": {"inputs": {"share_price": 100.0}}})
    props = DocReportAgent().propose(AgentContext("r", StageId.VIEW, inp, {}))
    by = {}
    for p in props:
        by.setdefault(p.target_path, []).append(p)
    (mv,) = by["market_view"]
    assert "median" not in mv.proposed_value and "vs the $100.00 share price" in mv.proposed_value
    assert mv.claim_type == ClaimType.CONSENSUS and len(mv.evidence) == 2
    claims = by["claims[]"]
    assert len(claims) == 2 and all(
        c.proposed_value["evidence_ids"] == [c.evidence[0].evidence_id] for c in claims
    )
    assert any("$120 price target" in c.proposed_value["text"] for c in claims)
    assert by["risks[]"] and "p." in by["risks[]"][0].proposed_value
    # Stage 5 stores the price with its date and source: it is read the same way
    stored = {"share_price": {"value": 100.0, "date": "2026-11-23", "source": "exchange close"}}
    inp = StageInput(inherited={"valuation": {"inputs": stored}})
    (mv,) = [
        p
        for p in DocReportAgent().propose(AgentContext("r", StageId.VIEW, inp, {}))
        if p.target_path == "market_view"
    ]
    assert "vs the $100.00 share price" in mv.proposed_value and "No approved share price" not in mv.rationale


def test_no_documents_or_another_company_proposes_nothing(root):
    # a dissimilar company (a bank) with a generic, unrelated note: nothing is proposed anywhere
    docs.add_document("bank", "gizmo.txt", OTHER.encode(), company="Big Bank Corp", ticker="BBK", stage=1)
    for agent, stage in ((DocBriefAgent(), StageId.BRIEF), (DocReportAgent(), StageId.VIEW)):
        assert agent.propose(AgentContext("bank", stage, StageInput(), {})) == []
        assert agent.propose(AgentContext("empty", stage, StageInput(), {})) == []


def test_stage1_and_stage6_agents_are_registered():
    assert any(a.agent_id == "doc-brief" for a in EXTRA_AGENTS[StageId.BRIEF])
    assert any(a.agent_id == "doc-report" for a in EXTRA_AGENTS[StageId.VIEW])


# ------------------------------------------------------------------ citations
def test_cite_pages_fills_doc_id_page_and_stage(root):
    rec = add("r", "xyz.txt", NOTE + "\f" + "Page two says pricing power is the key swing factor.", stage=1)
    p = Proposal(
        agent_id="x",
        target_path="drivers[]",
        proposed_value="pricing",
        claim_type=ClaimType.ANALYST_JUDGMENT,
        evidence=[
            Evidence(
                source_type="analyst_report",
                ref=rec["doc_id"],
                locator="Your Stage 2 input (document)",
                quote="pricing power is the key swing factor",
            )
        ],
    )
    assert doc_flow.cite_pages("r", [p]) == 1
    ev = p.evidence[0]
    assert (
        ev.doc_id == rec["doc_id"]
        and ev.page == "2"
        and ev.locator == "p.2 · uploaded at Stage 1"
        and ev.ref == "xyz.txt"
    )


# ------------------------------------------------------------------ later uploads register
class NullAgent:
    agent_id = "null"
    stage = StageId.BRIEF

    def propose(self, ctx):
        return []


def test_later_upload_flags_stages_without_making_them_stale(root, wf, runs, monkeypatch):
    run_id = runs.start("Widget idea", "WDGT").run_id
    monkeypatch.setitem(AGENTS, StageId.BRIEF, NullAgent())  # no SEC look-up in tests
    wf.create_draft(run_id, StageId.BRIEF, VALID[StageId.BRIEF])
    wf.submit(run_id, StageId.BRIEF)
    wf.approve(run_id, StageId.BRIEF)
    wf.create_draft(run_id, StageId.BUSINESS, VALID[StageId.BUSINESS])
    assert doc_flow.pending(wf, run_id) == {}

    note = add(run_id, "xyz.txt", NOTE, stage=1)  # added after Stages 1 and 2 have versions
    flagged = doc_flow.pending(wf, run_id)
    assert set(flagged) == {1, 2}  # 3-6 have no version yet: they read it on their first run
    assert "1 new document since this version (xyz.txt)" in doc_flow.notice(flagged[1])

    ar.run_agent(wf, run_id, StageId.BRIEF)  # re-run: the Stage 1 document agent proposes key questions
    assert any(p.agent_id == "doc-brief" for p in wf.current(run_id, StageId.BRIEF).proposals)
    assert doc_flow.used_by(wf, run_id) == {note["doc_id"]: [1]}
    assert set(doc_flow.pending(wf, run_id)) == {2}  # Stage 1 has seen it now

    call = add(run_id, "call.txt", CALL, stage=4)  # one more, added at Stage 4
    flagged = doc_flow.pending(wf, run_id)
    assert [r["doc_id"] for r in flagged[1]] == [call["doc_id"]]
    assert {r["doc_id"] for r in flagged[2]} == {note["doc_id"], call["doc_id"]}
    approved = wf.approved(run_id, StageId.BRIEF)
    assert approved is not None and approved.status == Status.APPROVED  # flagged, never made stale
    assert wf.current(run_id, StageId.BUSINESS).status != Status.STALE
    # every stage's list reads the same store, with the stage each document was added at
    assert [r.get("added_stage") for r in docs.documents(run_id)] == [1, 4]


OWN = "\n".join(
    [
        "Widget Corp (WDGT) - my investment memo, 20 November 2026",
        "Rating: Buy. Price target $140.",
        "In our view the key debate is whether seat growth can reaccelerate next year.",
        "Key risks include churn among small customers.",
    ]
)


def test_own_report_is_not_quoted_as_a_broker(root):
    rec = add("r", "my memo.txt", OWN)
    assert rec["doc_type"] == "own_report" and not rec["broker"]
    stage1 = DocBriefAgent().propose(AgentContext("r", StageId.BRIEF, StageInput(), {}))
    stage6 = DocReportAgent().propose(AgentContext("r", StageId.VIEW, StageInput(), {}))
    assert stage1 == [] and stage6 == []  # no broker view, and your own debates and risks are not cited back
