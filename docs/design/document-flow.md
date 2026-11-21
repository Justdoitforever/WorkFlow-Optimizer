# Uploaded documents through the whole workflow

Status: built 2026-11-20. Companion to `research-uploads.md` (the store and the extractor). This page is
the stage-by-stage map: where documents come in, which agents read them, and what happens when one arrives
after a stage was drafted or approved.

## Where documents come in (all write to one store per run)

| Where | Box | Stored in |
|---|---|---|
| Every stage's "Add inputs" card (Stages 1, 3, 4, 5, 6) | "Research documents (shared by all stages)" (`app/components/doc_store.py`) | `research_docs` store |
| Stage 2 "Research reports & other inputs" | the Stage 2 drop, same file types | same store (`add_files`) |
| Stage 2 call sentiment | transcript drop | same store, and the sentiment reader |
| Stage 3 "Import financials" | .xlsx / .csv / .pdf | same store (listed), and the Stage 3 importer |
| Stage 4/5 "Import Capital IQ consensus", Stage 5 "Import terminal export" | their own buttons | Street files per ticker (unchanged) |

Any box takes PDF (text layer, OCR for scans; a scan with no OCR engine says so), Word (.docx), text
(.txt, .md) and spreadsheets (.xlsx, .xlsm, .csv). A spreadsheet dropped in a document box goes where it
belongs: a Capital IQ consensus or terminal export is imported for the Street chips (and listed, not
read twice); any other sheet (a broker model, your own export) is stored and its tables are offered in
Stage 3 ("from documents"). Other types are refused with what to do instead (`erw.ingest.doc_formats`).
Duplicates (same file, or the same report saved again) are stored once. A document about another company
is "context only" (Stage 2) or "not used", with the reason; Include / Exclude overrides it.

Every document in the list shows its type, broker, date, the company it is about, the stage it was added
at, the stages it can inform and the stages whose proposals cite it.

## Who reads it

| Stage | Before (2026-11-20 morning) | Now |
|---|---|---|
| 1 Brief | **gap**: EDGAR identity only | `doc-brief`: key questions from the brokers' split (to Stage 5), their debates and risks (to the stage that answers them), the company's guidance on a call (to Stage 4); cited, `analyst_judgment` |
| 2 Business | drivers, KPIs, talking points from the text; **citations had no page or doc id** | same, every citation now carries doc id, page and "uploaded at Stage N" (`doc_flow.cite_pages`, applied to every agent run) |
| 3 Statements | `doc-extract`: KPI / segment lines; importer reads PDFs | same; the importer also reads stored spreadsheets (broker models, exports) |
| 4 Forecast | `doc-street` estimates and guidance, driver trees, Street chips | unchanged |
| 5 Valuation | `doc-valuation` street views; Street chips | unchanged |
| 6 Report | **gap**: exhibits read broker history; no claims from documents | `doc-report`: market view (ratings, targets, vs the approved price), one cited consensus claim per broker, risks the brokers name |

## Documents added later

A document added after a stage has a version **flags** that stage; it does not make it STALE.

- STALE (`erw.services.stale`) means an approved input the version was built on changed; it forces
  re-approval down the chain. A new document changes no approved data: it is new evidence the analyst may
  or may not act on.
- So the agent panel of each stage that has a version and can use the document says "N new documents since
  this version (names): re-run the agent to use them. Approved data is not changed until you accept a
  proposal." (`doc_flow.pending` / `notice`; "since" = the stage's last agent run, else its current
  version). The upload message lists the flagged stages too.
- Which stages a document can inform comes from what was read in it (`doc_flow.stages_for`): any used
  document 1, 2, 6; reported figures 3; estimates or guidance 4; a rating, target or method 5; a related
  company's note 2 only; a Street export 4 and 5.
- Re-running proposes only what is new (proposals already pending or accepted are not repeated; values
  rejected before for the company are skipped).

## Code

- `erw.ingest.doc_formats`: file kinds, Word and spreadsheet pages, unsupported-file messages.
- `erw.services.doc_flow`: stages a document informs, citations by stage, new documents since a version,
  page citations, spreadsheet tables.
- `erw.agents.doc_agents_flow`: Stage 1 and Stage 6 document agents.
- Tests: `tests/unit/research_docs/test_doc_flow.py` (synthetic documents only).
