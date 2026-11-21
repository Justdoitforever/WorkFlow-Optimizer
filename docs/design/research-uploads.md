# Uploaded research documents (broker reports, call transcripts, conference material)

Status: built 2026-11-20; document profiles, duplicates, broker history and industry fit added the same
day. One store per run, filled once at any stage, read by every stage's agent. Works for any company and
industry (see "Design principles" in `AGENTS.md`).

## Pipeline

1. **Upload** (every stage's "Add inputs" card, Stage 2's report drop, the call-sentiment and Stage 3
   import drops): `.pdf`, `.docx`, `.txt`, `.md`, `.xlsx`, `.xlsm`, `.csv` (`erw.ingest.doc_formats`; see
   `document-flow.md` for the stage-by-stage map and how later uploads flag stages).
2. **Read** (`erw.ingest.pdf_pages`): text layer via pypdfium2. Pages with no text (reports "printed to PDF"
   as images) go through OCR: the Windows built-in engine (`winocr`, ~0.5 s a page), or RapidOCR if
   installed. Licence banners ("provided for the exclusive use of ...") and analyst e-mails / phone numbers
   are dropped before anything is stored.
3. **Duplicates**: the same file (content hash) or the same report saved again (near-identical text: a
   bottom-k signature of 5-word shingles, similarity >= 0.9) is stored once; the second file name is linked
   to it and shown in the list ("Also uploaded as ...").
4. **Extract** (`erw.ingest.research_extract`, rules only, no AI service):
   - type: broker report (company or sector note), earnings call, conference transcript, industry report;
     broker, report date, company scope;
   - tables: period header (`FY26E`, `4Q26E`, `11/26E`, `2027E`, `CY28E`) + column roles from sub-headings
     (broker's own estimate, old estimate, consensus, guidance, actual, change). Columns are found from
     where the numbers sit, so a sub-heading OCR dropped means that column is skipped, not mislabelled.
     Standard lines get standard keys (`revenue`, `eps`, margins, ...); every other labelled row is kept as
     `kpi.<name>` (operating measure) or `fin.<name>` (financial-statement line), named after its label;
   - view: rating (and the rating before, for an upgrade / downgrade), price target and prior (any
     currency, "PT" or "TP"), method, multiple and basis year, WACC, terminal growth, risks;
   - transcripts: company guidance by period (ranges kept as low/high) and any measure the company states
     ("comparable sales grew 4.2%", "net interest margin was 3.12%", "paid memberships reached 301.6
     million").
5. **Profile** (`erw.ingest.doc_profile`), worked out again from the stored text when the rules change:
   - note type: initiation, rating change, earnings preview / review, company update, read-through,
     conference / meeting takeaways, industry deep-dive, earnings-call / conference transcript, company
     presentation; a weight = type weight x recency (halves every 180 days);
   - subject: the company(ies) in the title block (name and ticker) and how the document relates to the
     run's company: **used** (about it, or a sector note covering it), **context only** (about a supplier,
     customer, group company or peer that mentions it: Stage 2 reads it, its numbers are never read as
     the company's) or **not used** (doesn't mention it). The reason is shown; "Include" / "Exclude" in
     the list overrides it.
6. **Store** (`erw.services.research_docs`): one JSON per document in `data/documents/<run_id>/`
   (git-ignored): page text, extracted values with page numbers, quotes of at most ~200 characters. The
   original file is not copied.

## Industry fit (`erw.ingest.kpi_vocab`)

KPI families give common names one key (comps = same-store sales = comparable sales) and say which
industries a measure belongs to (the Stage 2 industry packs, chosen from the SEC SIC code). A measure
applies when it is an any-industry measure (RPO, backlog, headcount), belongs to the run's industry, or
the company reports it itself (its call or deck, or its filings in Stage 3). A measure that belongs to
other industries is left out with the reason ("ARR is a Software & SaaS measure; the company is in Banks
and does not report it"). A measure no family knows is kept when a broker forecasts it or the company
states it at least twice. Add a family when a new industry's measures show up under several names.

"The company reports it" is decided in one place, `erw.services.company_measures`: the company's
filing lines in Stage 3 (its XBRL segments and company lines, and lines the analyst accepted), the key
metrics its 10-K / 10-Q MD&A and earnings releases name (`erw.ingest.filing_kpis`), and what it states in
its own calls and decks; never a broker's table. A measure it reports applies whatever the
industry, and brings the other wordings of its family with it.

Keeping it general (so one company's reports don't shape what another gets):

- An unknown label is a financial line (`fin.*`) by default; it is a KPI only when it reads like an
  operating measure (users, stores, deliveries, volume, occupancy...). Standard rows brokers print for every
  company (book value per share, FCF yield, net debt, receivables...) never become KPIs;
  `tests/unit/research_docs/test_kpi_guard.py` lists them. When a false KPI shows up on a new company's
  reports, add its label there and fix `kpi_vocab` until the test passes.
- A measure tied to an industry (bank, REIT, retail...) needs the run's industry or the company's own
  reporting; a broker printing it is not enough, also when the industry is not set yet.
- Stored documents carry the naming-rules version (`kpi_vocab.RULES_VERSION`); bump it with a rule change
  and every stored document is re-keyed from its printed labels on the next read (numbers are not re-read).

## Who reads it

| Stage | Agent (`erw.agents.doc_agents`) | Proposes | Claim type |
|---|---|---|---|
| 1 | `doc-brief` (`erw.agents.doc_agents_flow`) | key questions from the brokers' split, debates, risks and guidance | analyst_judgment |
| 2 | `stage2_research` | drivers, KPIs, talking points from the documents' text (related-company notes labelled "context only") | analyst_judgment |
| 3 | `doc-extract` | KPI / segment lines not in XBRL, for the company's industry, as `facts[]` on Segments & KPIs, same shape as the spreadsheet import; skips segments the filing already gives | reported_fact |
| 4 | `doc-street` | `street_estimates[]`: each forecast line with every broker's numbers by year, against your base case, sources with note type and weight; `guidance_track[]` | consensus / guidance |
| 5 | `doc-valuation` | `street_views[]`: each broker's latest rating, PT (vs your share price), upgrade / downgrade, history, staleness, method, multiple, WACC, terminal growth | consensus |
| 6 | `doc-report` (`erw.agents.doc_agents_flow`) | market view, one consensus claim per broker, risks the brokers name | consensus |
| 4/5 chips | `erw.services.street` | `broker_estimates(ticker, run_id)` feeds the Street consensus chips | consensus |

Each agent leaves run-history notes for uploads not used (and why) and measures left out for industry
fit. Extra agents run after each stage's main agent (`erw.agents.base.register_extra`); a reader error is
a note in the run history, never a failed agent run.

## Data shape for other sessions

- `broker_estimates(ticker, run_id) -> (rows, views)`: rows and views as agreed with the Street chips
  (see `erw.engine.consensus`), plus `note_type` and `weight` on each; views also carry `prior_rating`,
  `rating_action`, `pt_action`, `age_days`, `stale`, `stale_reason` and `history` (`[{report_date,
  rating, price_target, doc_id}]`). Only documents about the run's company are read.
- `forecast_lines(run_id, industry=..., reported=...)`: `{metric, basis, label, unit, brokers: {broker:
  {period: value}}, sources: [{broker, doc_id, doc_title, report_date, page, quote, note_type, weight}]}`.
  Metrics: the standard keys, `kpi.*`, `seg.*`, and `fin.*` lines two or more brokers forecast.
- `broker_history(run_id)`: `{broker: [{report_date, rating, prior_rating, rating_action, price_target,
  prior_price_target, pt_action, prior_inferred, note_type, weight, ...}]}`, oldest first.
- `relevance(run_id, industry)` / `excluded_measures(...)`: which measures apply, and why not.

## Known limits

- OCR misses: a column heading (DB's "Cons."), a multiple printed as a glyph (JPM's "•x EV/uFCF"),
  "~" read as "N" or "-". The proposal says when a value was not readable.
- Charts are not read. Multi-company sector notes are read only on pages / sentences naming the company.
- Fiscal vs calendar years: `CY` periods are kept but not mapped to fiscal years.
- Subject detection needs a "Name (TICKER)" in the title block or the company's name in the title; a note
  with neither is judged by how often it names the company.
- US equities only for now: currencies other than USD are read in targets but not converted.

## Recognising what applies (any company, any industry)

The reader is told who the company is (`erw.ingest.company_identity`: registrant name, former names,
tickers and SIC from EDGAR submissions, short names derived from them, and the company's own segment /
product members from Stage 3). The company's names are stripped before any line is named, so "Total
Acme ARR" and "Total ARR" are one line. Lines are then recognised in three layers, most specific first;
each stored value carries `layer`:

1. **filing**: a label naming one of the company's members is that segment; `research_docs.filing_matches`
   maps document lines to the company's Stage 3 lines by label or by figures (every shared fiscal year
   within 0.5%) and reports whether reported actuals reconcile (`erw.ingest.line_match`);
2. **template**: the industry template chosen by SIC (`src/erw/ingest/industry_library.json`: banks,
   insurance, REITs, oil & gas, retail, software, semiconductors; key, wordings, unit, stock / flow /
   rate, and the total a segment breaks down). Add an industry by adding a template, not code;
3. **standard / vocabulary / generic**: standard lines, known measures of any industry
   (`kpi_vocab`, which also takes in the templates' measures), then any other labelled row with its unit
   read from the label. Rows that are not lines are kept in `rec["unmatched"]` with the reason and listed
   in the document's notes.

Breakdowns are checked per table, period and column (`rec["checks"]`): segments add up to their total,
or the note says what share of the total they cover.
