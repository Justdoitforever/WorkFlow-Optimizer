# Company-first KPIs, with industry knowledge as a per-segment library

Status: design, 2026-11-20. **Steps 1 to 4 and 6 are built, and most of step 5** (`erw.services.company_measures`,
`erw.ingest.filing_kpis`; `erw.ingest.industry_library`, `erw.services.industry_fit`; see Rollout); steps 5-6 are not.
Rule it serves (`AGENTS.md`, Design principles): any company, any industry; recognise what applies,
exclude what doesn't, and say why.

## Problem

Industry knowledge is chosen today as **one template per company, from its SEC SIC code**. That breaks
down when:

| Case | What goes wrong |
|---|---|
| The SIC code is stale (assigned at registration, rarely updated) | The company gets the drivers and KPIs of the business it used to be |
| The company has several businesses (retail + cloud, industrial + finance arm, media + parks) | One template describes one segment; the others get nothing, or the wrong measures |
| Business models differ inside one code (subscription vs licence software) | Template KPIs the company never reports; the ones it does report are missing |
| No template covers the industry (airlines, utilities, insurers' brokers, restaurants...) | "General": generic drivers, and the strict fallback in the document reader |

Packs never create numbers (figures come from filings, transcripts and broker reports, and every item is
reviewed), so the harm is **framing and omission**: the forecast is built on the wrong drivers, a KPI that
matters is never proposed, peers are wrong. These are the errors a reviewer is least likely to notice.

## Principle

1. **The company says which measures matter.** What it reports (XBRL segments and company-specific
   concepts, the KPIs its 10-K / 10-Q MD&A discusses, the operating metrics in its earnings release, what
   it repeats on calls) always applies, whatever the industry code says.
2. **Industry knowledge is a library, matched per segment.** Each reportable segment gets the library
   module(s) that fit it; a company can have several, or none.
3. **The SIC code is a starting guess,** used only when the company's own words don't decide.
4. **Fit is checked and shown.** When a module's measures don't appear in what the company reports, the
   workbench says so instead of proposing them silently.

## What exists (verified in the code, 2026-11-20)

- `erw.agents.stage2_packs`: 9 Python packs + General, chosen by SIC prefix: revenue / cost drivers, KPIs,
  external factors, sample peers. Stage 2 (`stage2_research`) proposes from the pack and looks for each
  item's keywords in the 10-K to add the company's own passage as a second source.
- `erw.agents.stage2_sources.sections`: splits a 10-K into Item 1 (Business), 1A (Risk Factors) and 7
  (MD&A).
- `erw.ingest.kpi_templates` + `kpi_templates.json`: industry templates for the document reader, chosen by
  SIC (banks, insurance, REITs, oil & gas, retail, software, semiconductors): measure key, broker wordings,
  unit, stock / flow / rate, and the total a segment breaks down. Data, not code.
- `erw.ingest.kpi_vocab`: KPI families tagged with industries (takes in the templates' measures);
  `applies()` decides industry fit for the document reader.
- `erw.ingest.company_identity`: registrant name, former names, tickers, SIC from EDGAR; the company's
  segment / product members from Stage 3.
- `erw.ingest.segments`: segment, product and geography lines from the company's XBRL members, with each
  member's figures (revenue shares are available).
- `erw.ingest.company_lines`: every line of the company's own statements, including company extension
  concepts (`nvda:...`).
- `erw.ingest.line_match` / `research_docs.filing_matches`: broker lines matched to the company's own
  filing lines by label or by figures.

Gaps: (a) three overlapping industry lists (packs, templates, vocabulary families), each chosen by one SIC
code for the whole company; (b) nothing reads the KPIs management names in MD&A ("Key metrics", "Key
performance indicators", operating-metric tables) or in the quarterly earnings release (8-K exhibit 99.1);
(c) no per-segment matching and no fit check.

## Design

### 1. The company's measure set (`erw.services.company_measures`)

One list per run of the measures the company itself reports, each with where it was seen:

```
{key, label, unit, kind (stock|flow|rate), segment (member or "" for the company),
 sources: [{source: xbrl_segment|xbrl_extension|mdna_kpi|earnings_release|call|deck, doc, period, quote}],
 periods: [...], first_seen, last_seen}
```

Sources, strongest first:

1. **XBRL**: segment / product / geography members and their measures (`segments`), company extension
   concepts that are operating measures, not financial lines (`company_lines`; e.g. a carmaker's
   deliveries, a REIT's occupancy where tagged).
2. **MD&A key metrics** (new reader): in the latest 10-K and 10-Qs, sections and tables headed "Key
   metrics", "Key performance indicators", "Operating metrics", "Key operating data", and sentences where
   management says it uses a measure ("we use ... to evaluate", "key metrics we use"). The SEC asks
   companies to discuss the KPIs they use in MD&A, so this is the most direct statement of what matters.
3. **Earnings release** (new reader): the operating-metrics table in 8-K exhibit 99.1 for recent quarters.
4. **Uploaded calls and decks**: the statements the document reader already extracts.

The key comes from the shared vocabulary (`kpi_vocab.canonical`), so the same measure has the same key
in Stage 2, 3, 4 and the document reader. A measure seen in one source once is "mentioned"; in XBRL, in
MD&A, or in two quarters it is "reported". **This set defines "the company reports it" everywhere**
(today each reader approximates it from what it happens to see).

### 2. One industry library (data)

Merge the three lists into one data file, `src/erw/ingest/industry_library.json` (extending
`kpi_templates.json`), with one **module** per industry or business model:

```
{id, label, sic_prefixes, segment_words (words that identify a segment of this kind),
 measures: [{key, label, wordings, unit, kind, breakdown_of, role: kpi|driver_input}],
 revenue_drivers, cost_drivers (with the measures they use), external_factors, sample_peers}
```

- Modules describe business models, not whole companies: "Cloud infrastructure", "Advertising",
  "Subscription software", "Store retail", "E-commerce", "Payments", "Airline", "Regulated utility",
  "P&C insurance", "Restaurants", "Managed care", "Asset management"...
- `stage2_packs.pack_for_sic` / `pack_by_id`, `kpi_templates` and `kpi_vocab.FAMILIES` read the library,
  so existing callers keep working (a compatibility layer, then retire the Python pack definitions).
- Adding an industry = adding a module to the file (no code), with a test fixture (see Safeguards).

### 3. Matching modules to segments (`erw.services.industry_fit`)

For each reportable segment (XBRL business-segment members, with revenue share), and for the company as a
whole, score each module on evidence, not the code alone:

| Evidence | Weight |
|---|---|
| The segment's own measures (from the measure set) that are module measures | strongest |
| Segment name and its Item 1 description containing the module's `segment_words` | strong |
| The MD&A KPIs of the company overall | medium |
| SIC prefix | prior only (decides ties, or when nothing else is known) |

Output, kept in the Stage 2 payload:

```
industry_modules: [{segment, module_id, score, revenue_share, why: [evidence...], chosen_by: rules|analyst}]
industry_pack_id: <the module of the largest segment>   # kept for existing readers
```

A segment with no module above the threshold gets none: its measures come from the company's own set
only (company-first), never from a module that doesn't fit.

### 4. Fit check (shown in Stage 2)

Per assigned module:

- **coverage**: share of the module's KPIs that appear in the company's measure set;
- **unexplained**: company-reported measures no assigned module knows.

Flags, each with its evidence:

- "Pack may not fit": coverage low, and the company reports measures of another module;
- "Company reports measures no module covers": they are used anyway (company-first) and listed as
  candidates for a new module;
- "SIC code disagrees with the segments": the code's module covers less than a set share of revenue.

The analyst accepts, replaces or adds modules (proposals on `industry_modules[]`, like other Stage 2
items).

### 5. Who uses it

| Reader | Today | With this design |
|---|---|---|
| Stage 2 drivers and KPIs | the SIC pack's items, 10-K keyword passages as a second source | the company's measures first (sourced, claim type reported); module items per segment second (analyst_assumption), each tagged with its segment; fit flags |
| Document reader (`kpi_vocab.applies`, `research_docs.relevance`) | the run's one industry; strict fallback without it | applies if in the company's measure set, or a module measure of any assigned segment; strict fallback only when neither exists |
| Stage 3 Segments & KPIs | XBRL segments + uploads | + MD&A / earnings-release KPIs from the measure set |
| Stage 4 driver trees | industry from Stage 2 | per segment: the segment's module driver template over the company's own measures |
| Stage 5 peers / multiples | pack sample peers | peers per segment module, weighted by revenue share (a sum-of-the-parts hint for multi-business companies) |
| Stage 6 report | generic KPI wording when the pack is General | names each segment's own KPIs |

### 6. Safeguards

- No module, no guess: a segment without a fitting module uses only what the company reports.
- Every proposed item carries its source: the company's filing / call (with quote and period) or the
  module (named), so a reviewer sees which kind it is.
- Tests per module: a short made-up company per module (segments, a few MD&A sentences, an earnings-release
  table) checks matching, coverage and that another module's measures are not proposed. Plus mixed
  companies (two segments, two modules), a stale-SIC case, and a no-module case.
- The existing guard test (`tests/unit/research_docs/test_kpi_guard.py`) stays: standard rows brokers print
  for every company never become KPIs.
- A library change bumps `kpi_vocab.RULES_VERSION`, so stored documents are re-keyed.

## Rollout (each step ships on its own)

1. **Measure set from what exists** (built 2026-11-20): XBRL segments and extension concepts + uploaded calls ->
   `company_measures`; `kpi_vocab.applies` / `research_docs.relevance` use it for "company reports it".
   Removes most strict-fallback misses at once.
   As built: `company_measures.build(facts, recs)` gives each measure its key, label, where it was seen
   and `reported` / `mentioned`; `research_docs.relevance` takes "the company reports it" from it (a
   reported measure also brings its family: "Vehicle deliveries" filed makes a broker's "Deliveries"
   apply) and reads the run's Stage 3 facts itself when a caller passes none;
   `research_docs.company_measures(run_id)` lists the set; `CompanyIdentity.measures` carries the keys.
2. **MD&A and earnings-release KPI reader** (10-K, 10-Q, 8-K exhibit 99.1 through the existing SEC
   client, cached like other filings).
   As built (2026-11-20): `filing_kpis.scan` finds measures management *names* ("X was the key performance
   metric", "key metrics we use include...", "we use X to evaluate", rows under a "Key Metrics" heading),
   operating-measure *table* rows, and measures a sentence *states*. Named and table measures count as
   reported; a stated one needs to be a known measure or to come up twice. `filing_kpis.refresh` reads the
   latest annual report, two quarterly reports and two earnings releases when the Stage 3 agent runs and
   caches the result per company (re-read only when a new filing arrives); every other reader uses the
   cache. EDGAR serves filing documents only with a contact e-mail in `ERW_SEC_USER_AGENT`; without it
   the agent leaves a note and the other sources still count. Not built: proposing the KPI *values* from
   these tables as Stage 3 lines (only that the company reports the measure, with the quote).
3. **One library file**: move packs, templates and families into `industry_library.json` behind the
   current functions (no behaviour change; tests prove it).
   As built (2026-11-20): `src/erw/ingest/industry_library.json`, read through
   `erw.ingest.industry_library` (`modules()`, `module_for_sic`, `module_by_id`, `families()`). Each
   module has `sic`, `measures` (the former `kpi_templates.json`) and `pack` (the former Python packs;
   `null` where none is written); the vocabulary's families are the file's `families` list.
   `stage2_packs`, `kpi_templates` and `kpi_vocab` keep their functions and build their objects from it.
   Content is unchanged (checked object by object against the old lists). One deliberate change: each
   module has **one SIC list** (the union of the pack's and the template's, longest prefix wins), so a SIC
   code is the same industry to every reader. Stage 2 packs gain the wider bank, oil & gas, retail
   (52-59, so restaurants) and semiconductor codes; SIC 7370 / 7375 are Internet platforms for both
   (the document reader had them as Software). Still a gap, filled by writing data: Insurance has
   measures but no Stage 2 pack; Internet, Pharma and Autos have packs but no measures.
4. **Segment matching and fit check** in Stage 2 (payload `industry_modules`, flags, analyst override).
   As built (2026-11-20): `erw.services.industry_fit.fit(segments, measures, sic, business_text)`.
   Segments come from the company's XBRL members in the Stage 3 facts (latest year, with revenue shares),
   else from the 10-K's own wording ("three reportable segments: A, B and C"), else the company is
   matched as a whole. Each module in the library has `segment_words`; a segment scores 3 points when
   its name carries them, 1 per word in its 10-K description (up to 3), 2 per measure the segment
   reports, 1 per company-wide measure of the module (only where the name or description already
   points there, or there is one segment), and 1 for the SIC code; 3 points assign a module, fewer
   assign none. Flags: pack may not fit, measures no module covers, SIC code disagrees (not among the
   segments, or under half of segment revenue), no module for a segment. The Stage 2 extra agent
   `industry-fit` proposes the result as one payload field, `industry_fit` (not `industry_modules`):
   `{modules: [{segment, module_id, module, score, revenue_share, why, chosen_by}], primary, sic,
   sic_module, coverage, uncovered, flags, segments_from, measures_known}`, and the pack of the largest
   segment for `industry_pack_id` when that differs from the pack in use. A card on the Stage 2 page
   shows the accepted fit. A row with `chosen_by: analyst` is kept as it is. `modules_for(business,
   segment=None)` gives the accepted module ids. Not built: an in-page control to change a row's module
   (edit the stage output for now).
5. **Readers switch**: document reader, driver trees, peers and the report read the modules per segment.
   As built so far (2026-11-21):
   - Document reader (neutral-extractor, 7574c7a): `CompanyIdentity.modules` is filled from the accepted
     fit and `research_extract.current_template(label)` combines the modules of the segment a row names,
     then all of the fit's modules, then the SIC template.
   - Industry filter: `kpi_vocab.industry_of(business)` returns every segment's module joined with "+"
     (largest segment first) once a fit is accepted, and `applies()` takes that: a measure of any of the
     company's businesses applies. Every caller that passes `industry_of(...)` on gets this unchanged.
   - Peers: the `industry-fit` agent proposes starter peers for each segment whose module is not the
     pack in use (up to 3 per module), each tagged with its segment and revenue share.
   - Not built: driver trees taking each segment's driver template from its own module (the driver-trees
     session's code; `industry_fit.modules_for(business, segment)` is there for it), a blended or
     per-segment peer set for multiples in Stage 5, and segment KPI names in the Stage 6 report.
6. **New modules for common US sectors**: industrials / capital goods, airlines, utilities, P&C and life
   insurance, restaurants, media and entertainment, telecom, healthcare services / managed care, payments,
   asset managers, transport and logistics, consumer staples. Each with its test company.
   As built (2026-11-21), data only, in `industry_library.json`: Airlines, Transport & logistics,
   Regulated utilities, Telecom & cable, Media & entertainment, Restaurants, Managed care, Healthcare
   providers & services, Payments, Asset managers, Industrials & capital goods and Consumer staples, each
   with SIC codes, segment words, the measures brokers model and a Stage 2 pack (drivers, KPIs, external
   factors, starter peers). Insurance gained its Stage 2 pack. SIC 6324 (health plans) moved from
   Insurance to Managed care; restaurants (5810 / 5812) take precedence over Retail's "58".
   `tests/unit/research_docs/test_sector_modules.py` runs a made-up company of each kind. Rules the tests
   enforce when adding a module: a measure's key must not end in `_growth` (that suffix means "growth of
   a measure"); avoid a bare everyday word as a wording or a one-word label ("volume", "orders",
   "attendance"), because every wording also names the measure for companies outside the module.
   Not covered yet: Visa / Mastercard-type companies file under SIC 7389 (business services), too broad
   to give to Payments, so they reach it through their segments and measures instead; brokers and
   investment banks (6211), homebuilders, hotels and lodging, mining and chemicals have no module;
   Pharma and Autos still have a pack but no broker measures.

## Who builds what

Several sessions own the code this touches; agree each step with them before editing their files:

- Stage 2 (packs, research agent, payload): the Stage 2 sessions.
- `kpi_templates`, `company_identity`, `line_match` (filing-first reader): the session that built them
  (neutral-extractor).
- `kpi_vocab`, `doc_profile`, `research_docs`, `doc_agents`: research-docs (this design's author).
- Driver trees (Stage 4) and peers / valuation (Stage 5): their sessions read `industry_modules` once
  step 4 lands.

## Interfaces agreed with neutral-extractor (2026-11-20)

- Step 1: the company's measures go in a new field on `CompanyIdentity`, next to `members` (not in
  `members`, which drives `seg.*` naming). MD&A / earnings-release measures plug into
  `line_match.match` as extra filing lines.
- Step 3: the new library file sits behind the existing API, unchanged: `kpi_templates.template_for_sic`,
  `template_by_id`, `measure_for_key`, `all_measures`, `Template.match` / `measure`, the `Measure` fields
  (key, wordings, unit, kind, breakdown_of, industry), and `kpi_vocab.all_families()`.
- Step 5: provide `modules_for(identity)` and a per-member lookup; neutral-extractor switches
  `research_extract.current_template()` to "the modules of the line's segment".
- Key changes bump `research_extract.EXTRACT_VERSION` or `kpi_vocab.RULES_VERSION` (both re-key stored
  documents).
- Steps 1-2 need no change to neutral-extractor's modules; agree steps 3 and 5 with that session before
  editing `kpi_templates`, `company_identity` or `line_match`.

## Open questions for the owner

1. Is reading 10-Q MD&A and 8-K earnings releases (more SEC requests, cached) fine? It is the same SEC
   data the workbench already uses.
2. Should module choice in Stage 2 be shown as a table (segment, module, revenue share, fit), with the
   override there?
3. Peers per segment: propose a blended peer set, or one set per segment for a sum-of-the-parts view?
