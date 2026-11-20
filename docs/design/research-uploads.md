# Uploaded research documents (broker reports, call transcripts, conference material)

Status: built 2026-11-20. One store per run, filled once at any stage, read by every stage's agent.

## Pipeline

1. **Upload** (every stage's "Add inputs" card, and Stage 2's report drop): `.pdf` / `.txt`.
2. **Read** (`erw.ingest.pdf_pages`): text layer via pypdfium2. Pages with no text (reports "printed to PDF"
   as images) go through OCR: the Windows built-in engine (`winocr`, ~0.5 s a page), or RapidOCR if
   installed. Licence banners ("provided for the exclusive use of ...") and analyst e-mails / phone numbers
   are dropped before anything is stored.
3. **Extract** (`erw.ingest.research_extract`, rules only, no AI service):
   - type: broker report (company or sector note), earnings call, conference transcript, industry report;
     broker, report date, company scope;
   - tables: period header (`FY26E`, `4Q26E`, `11/26E`, `2027E`, `CY28E`) + column roles from sub-headings
     (broker's own estimate, old estimate, consensus, guidance, actual, change). Columns are found from
     where the numbers sit, so a sub-heading OCR dropped means that column is skipped, not mislabelled;
   - view: rating, price target and prior, method, multiple and basis year, WACC, terminal growth, risks;
   - transcripts: company guidance by period (ranges kept as low/high) and reported KPIs (ARR, RPO,
     customer-group subscription revenue).
4. **Store** (`erw.services.research_docs`): one JSON per document in `data/documents/<run_id>/`
   (git-ignored): page text, extracted values with page numbers, quotes of at most ~200 characters. The
   original file is not copied.

## Who reads it

| Stage | Agent (`erw.agents.doc_agents`) | Proposes | Claim type |
|---|---|---|---|
| 2 | `stage2_research` | drivers, KPIs, talking points from the documents' text | analyst_judgment |
| 3 | `doc-extract` | KPI / segment lines not in XBRL (ARR, net new ARR, AI-first ARR, RPO) as `facts[]` on Segments & KPIs, same shape as the spreadsheet import; skips segments the filing already gives | reported_fact |
| 4 | `doc-street` | `street_estimates[]`: each forecast line with every broker's numbers by year, against your base case; `guidance_track[]` | consensus / guidance |
| 5 | `doc-valuation` | `street_views[]`: rating, PT (vs your share price), method, multiple, WACC, terminal growth | consensus |
| 4/5 chips | `erw.services.street` | `broker_estimates(ticker, run_id)` feeds the Street consensus chips | consensus |

Extra agents run after each stage's main agent (`erw.agents.base.register_extra`); a reader error is a
note in the run history, never a failed agent run.

## Known limits

- OCR misses: a column heading (DB's "Cons."), a multiple printed as a glyph (JPM's "•x EV/uFCF"),
  "~" read as "N" or "-". The proposal says when a value was not readable.
- Charts are not read. Multi-company sector notes are read only on pages / sentences naming the company.
- Fiscal vs calendar years: `CY` periods are kept but not mapped to fiscal years.
