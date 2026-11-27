# Dress rehearsal 2: Adobe (ADBE) again, then JPMorgan Chase (JPM), 2026-11-24

Status: **complete**. A repeat of the first review (`docs/reviews/adbe-dress-rehearsal.md`, 2026-11-22),
scored the same way against the same four broker notes, plus a shorter run on a bank to check that what
does not apply is left out. Thirteen small bugs were fixed with tests on the way (commits at the end).

## Method

- Worktree on `origin/main` at `c7748d3`, test server on port 8061 with a copy of the database
  (`scripts/copy_db.py`) and the SEC contact loaded from the main `.env` (allowed for test servers). The
  server was restarted on each fix commit; the last runs were on `cf9d6b7`.
- ADBE test run `run_02d4eb4f270c4d74`, JPM test run `run_4e0130151fd04367`, both created by
  `test-analyst` in the copy. Nothing was created on the live site.
- Same scoring as the first review: each area 1 to 5 against the four broker notes (UBS, Deutsche Bank,
  JPMorgan, Wells Fargo on Adobe), the app's own sell-side and CFA rubrics, and the first review's top 10
  checked one by one. Broker notes are the user's uploads; nothing is quoted from them here beyond method
  names.
- Deviation: the four broker PDFs and the Q3 call were not uploaded again. Their stored extractions were
  attached to the new run with a script, so upload and OCR timings were not measured this time.
- Environment: about 0.8 GB of 7.7 GB RAM free; the test server stayed at 130 to 240 MB. Decisions took
  0.3 to 5 s (first run 3 to 30 s, mostly paging), so timings are now usable.
- Exports for both companies are in `C:\Users\rz648\WorkFlow-Optimizer-exports\dress-rehearsal-2\`.

## ADBE, stage by stage

**Stage 1.** Agent 2.8 s, 6 proposals. Two key questions were UBS page furniture (the sidebar's company line
and price box) and were rejected. Framing still defaults to a buy-side memo; the sell-side choice sits under
"Give the research more direction". Unsaved form edits are lost when a proposal is accepted (the form
redraws). The run was recorded as created by "analyst" (fixed, `8b551c3`).

**Stage 2.** "Suggest from sources" 8.6 s, 56 proposals (first run 60 s, 59). With the SEC contact, peers
resolve correctly (Canva as private, GOOGL, CRM, SAP, MSFT, ORCL); no ARR → Armour Residential. Broker comp
tables (INTU, ADSK and others) are still not read as peers. Document hygiene is unchanged: a "Mgmt" KPI from a
Palo Alto Networks sentence, "Volume" and "Backlog" from Tyler Technologies, a ratings key, a UBS survey
line, PANW catalyst sentences. Factor evidence is mismatched (customer concentration shows a revenue
recognition sentence, capital allocation an executive biography). A second "Run agent" (5.5 s, 13
proposals) now skips rejected values, but proposed "52-wk range US$367" and "527 Adj" as KPIs (fixed,
`fdc749c`). The business map, industry pack and industry fit appear only in the collapsed agent panel; the
gate now shows "3 of 4 done" while they are pending (first run: "rule met"). No ESG or governance notes.

**Stage 3.** Agent 14.7 s, 58 proposals, 35 verified; bulk accept of 713 figures 3 s. The company's own
layouts (income statement 31 lines, balance sheet 41, cash flow 43) with the subscription / product /
services split, R&D, S&M, G&A, amortisation and non-operating lines; 1,391 facts, 90 of 90 subtotals tie,
5 years and 11 quarters. Segments tab: Digital Media, Digital Experience, Publishing & Advertising revenue
and gross profit FY21-25, product and geography splits, RPO 13,990 → 22,520 (plus noise such as goodwill FX
by segment). Growth figures are tagged as growth. Stage 3 did not freeze. "Left out" lists show raw ids
(for example `fin.crowdstrike_holdings_inc_ow`).

**Stage 4.** Agent 7 s, 78 proposals: segment build, current year (FY2026E = 19,776 year to date + Q4
guidance 6,825 = 26,601), an ARR roll-forward that drives revenue, the next four quarters against guidance
and consensus, the non-GAAP reconciliation, a KPI schedule, Street lines labelled by basis. Still wrong: the
Wells Fargo price-target table read as guidance (5 rejected), ROE from UBS in $ millions, buyback price
default $501 (30x EPS), net new ARR flat at 1,600 against a Street 2.2 to 2.6bn, the company-wide ARR growth
applied to every segment (including the shrinking Publishing & Advertising), the ARR text saying 26,746
where the row shows 26,601, a self-contradicting debt-rate note, and upside / downside revenue within 0.4%
of base once the ARR build is on (only margins differ). After edits (buyback price 244, buybacks 110% of
net income, net new ARR 2,300 to 2,000): FY27E revenue 28,670 (Street 29,145), non-GAAP operating margin
45.9% (Street 45.0%), cases in order (FY27 EPS upside 23.63, downside 20.00). Typing in boxes works (first
run: it did not), and "Base edits move upside and downside too" works. Approve 6.6 s.

**Stage 5.** Agent 9.7 s, 16 proposals. Bridge from the latest 10-Q (fixed since the first run). Peer comps
now carry trailing P/E, EV/EBITDA, EV/Sales and P/B from 10-K data plus price (median P/E 24.9x; SAP has
none). Default 10.3x non-GAAP EPS of $33.17 (the DCF-implied multiple); set to 9.0x with bull 10.5x and
bear 7.5x and a written justification: target $298.53, bull $371.35, bear $224.55, cases coherent. DCF
cross-check $373.24. Broker views read correctly (UBS free-cash-flow multiple, Deutsche Bank DCF, JPMorgan
multiple unreadable and said so, Wells Fargo P/E). Open: the Street panel's "Your value" is still the DCF
($389), the EV/FCF cross-check and SOTP are empty.

**Stage 6.** Agent 7 s, 56 proposals: all ten sell-side sections, rating Buy, dated catalysts (results
around 2026-12-09 and 2027-03-11, AGM around 2027-04-14), six 10-K risks rated plus three broker risks,
14 exhibits including segment, KPI-driver and risk-matrix exhibits. Running the agent again added the same
14 exhibits, 4 claims and the market view as new pending items. A thesis break "FY26E growth 11.9% vs
11.8%" is meaningless (FY2026 is mostly reported). Three key questions get the same Stage 5 answer. Business
prose leans on the company's marketing language; risk names are 10-K headline fragments. Checks: 0 errors,
25 warnings, 255 passed. Quality: sell-side 94% (63.8 of 68; gaps: the text references 0 of 14 exhibits, no
estimates-vs-consensus exhibit); CFA rubric on the sell-side layout 82% (50.8 of 62; missing the ESG
section). The summary said "Our downside case values the shares at $340.94" (the DCF) and the brief's Avoid
rule was measured on that DCF downside (+52%) rather than the bear target (fixed, `7238285`). Approve 13.7 s.

**Exports (ADBE).** Excel: 13 sheets, 516 formulas (first run 12, 406), with a non-GAAP sheet and segment,
R&D and SG&A lines; it would not open in Excel because a broker PDF's broken hyphen (U+FFFE) reached a cell
(fixed, `2f4542c`; regenerated and checked). Markdown 4,636 words (first run 2,107). PDF 16 pages (first
run 7), 11 s. Coverage showed "Software Saas" (fixed, `cf81990`).

## JPM (bank), what applied and what did not

Run end to end on the same day: Stage 2 suggest 13.8 s (29 proposals), Stage 3 agent about 45 s (30
proposals, 1,871 facts, 60 of 60 subtotals tie, 5 years and 11 quarters), Stage 4 agent 10.4 s (11), Stage 5
agent 6.6 s (10), Stage 6 agent 6.8 s (43). Bulk accepts 1.2 to 13 s, approvals 1.4 to 9.5 s.

Left out correctly:
- Industry pack Banks from SIC 6021; KPIs net interest margin, CET1, net charge-off rate, ROTE; drivers net
  interest margin x earning assets, fee income, credit losses, efficiency, deposit cost. No ARR, no SaaS
  measures, no gross margin.
- Peers BAC, WFC, C, USB, PNC, each flagged as from the pack's starter list with no source naming it.
- Stage 3 segments: Commercial & Investment Bank, Consumer & Community Banking, Asset & Wealth Management;
  Stage 4 builds each from net interest income plus fees.
- Non-GAAP: no EPS reconciliation in the two 8-K results releases, so GAAP is used and the layer stays off.
  (JPM does publish managed-basis revenue and ROTE / TBVPS as non-GAAP measures; the reader does not look
  for those, which is acceptable but worth knowing.)
- Stage 5: P/B against ROE as the primary method (justified P/B at a 17.4% forward ROE), residual income and
  forward P/E as cross-checks; EV/EBITDA, EV/Sales and the DCF listed as not used, each with its reason.

Still applied where it does not fit (found here, fixed unless marked open):
- Stage 5 could not be approved: the cost of debt was checked against the forecast's debt rate, and the exit
  multiple and the debt-shield tax rate had to be sourced (`91d2378`). Terminal growth still needs a source,
  correctly: it sets the justified P/B.
- The scenario table showed a DCF value per case ($421 to $620 next to a $318 target) (`91d2378`).
- Stage 6 proposed a "DCF sensitivity: WACC x terminal growth" exhibit and a valuation summary of DCF values
  (`cb17b1a`); the scenario exhibit showed DCF values and the football-field caption a "probability-weighted
  DCF value" (`7238285`).
- The draft said "the probability-weighted DCF value of $530.78 is the cross-check", "The DCF discounts at a
  WACC of 9.5%", and applied 1.9x P/B to "forward earnings" (`648b2e8`); the Stage 5 key-question answer
  quoted the DCF too (`76a1ed0`). The exported JPM report was drafted before these two commits, so its prose
  still has those sentences; the exhibits, scorecard and rules in it are on the fixed basis.
- The Stage 4 non-GAAP tab raised a Dash "nonexistent object" error on every page for a GAAP-only company
  (`cf9d6b7`).
- Open: Stage 4 and the Excel model use the industrial template for the bank (EBIT, EBITDA, working-capital
  days, interest on opening cash, debt 0, cash 343bn); the bank driver tree from Stage 2 does not drive the
  forecast. The Excel Valuation sheet still shows the WACC build, reverse DCF and DCF sensitivities.
- Open: Stage 5's industry inputs (CET1, tangible book value) are empty though tangible book can be computed
  from Stage 3 equity, goodwill and intangibles; bull and bear multiples default to the base multiple; the
  WACC, cost-of-debt and exit-multiple controls are still shown.
- Open: Stage 4 does not use FY2026 year to date because the quarters are tagged
  `RevenuesNetOfInterestExpense` and the years `Revenues` (correctly refusing to mix concepts), but nothing
  warns that FY2026E 197.4bn implies a fourth quarter of 40bn against about 52bn a quarter so far.
- Open: Stage 2 factors keyword-counted from Item 1A include "Supply chain" for a bank, and the evidence
  sentences are mismatched (customer concentration shows a loans-table sentence, capital commitments a TLAC
  sentence).
- Open: Stage 6 risk names are the first words of the 10-K sentences ("All of these outcomes", "Although more
  likely in times of stress"). With no broker notes the market view is empty and blocks approval until typed
  (right: nothing was guessed), and Key debates says no debate could be drafted.

JPM quality: sell-side 94% (4 gaps), Hold at $318.03 (+0%), range $239.70 to $378.53, Avoid rule on the bear
target (-24%). Exports: Excel 12 sheets, 416 formulas, 125 KB; Markdown 2,692 words; PDF 10 pages in 25 s.

## Scores against the four broker notes (1 = far below, 5 = on par)

| Area | First run | Now | Evidence |
|---|---|---|---|
| Thesis and variant view | 2 | 3 | Thesis, variant view and debates are drafted from the model and the broker notes; the prose is generic and three key questions share one answer. |
| Business and segment description | 1 | 3 | Business and industry sections, segment revenue and gross profit FY21-25, product and geography exhibits. Prose repeats the company's marketing. |
| KPIs covered | 2 | 4 | ARR roll-forward driving revenue, RPO history, KPI schedule and exhibit. Weak default for net new ARR. |
| Forecast detail and closeness | 3 | 4 | Segment build, non-GAAP layer against Street non-GAAP EPS, current year from guidance, next four quarters vs guidance vs consensus. No estimate-changes table; bull and bear revenue collapse onto base with the ARR build on. |
| Valuation method and price target | 4 | 4 | Non-GAAP P/E with written bull and bear multiples, trailing peer multiples, broker methods read. Forward peer multiples need a data source; "Your value" on the Street panel is still the DCF. |
| Risks and catalysts | 2 | 3 | Dated catalysts, rated 10-K and broker risks, risk matrix. Names are 10-K headline fragments; catalysts are only results dates and the AGM. |
| Exhibits | 3.5 | 4 | 14 exhibits including segment, KPI-driver and risk-matrix. The text references none of them; no comps or estimates-vs-consensus exhibit. |
| Layout and polish | 4 | 4 | Sell-side template, 16-page PDF. Some meta sentences labelled as fact, "-0.0%", mixed FY styles. |

Rubrics (ADBE): sell-side 81% → 94% (first run 81%; the gap-5 baseline was 78%); CFA rubric 58% → 82%,
measured on the sell-side layout this time (the CFA layout scored 95% in the gap-5 work). JPM sell-side 94%.

## The first review's top 10, now

| # | Gap | Status | Evidence |
|---|---|---|---|
| 1 | Segment / ARR build | Largely fixed | Segment build, ARR roll-forward drives revenue, KPIs reach Stage 4. Left: every segment gets the company's ARR growth; net new ARR default flat; scenario revenue spread collapses. |
| 2 | Non-GAAP | Fixed | Non-GAAP layer from the company's reconciliation, Street lines tagged by basis, non-GAAP EPS against Street. JPM correctly falls back to GAAP. |
| 3 | Quarterly, guidance, consensus | Mostly fixed | Current year from year to date plus guidance, next four quarters vs guidance vs consensus. The estimate-changes table is open. |
| 4 | Thin statements | Fixed | The company's own layouts, revenue split, opex lines, deferred revenue, segment history. |
| 5 | Report drafting | Fixed | Sell-side template, all ten sections drafted. Prose quality and exhibit references remain (new gap 4). |
| 6 | One price target everywhere | Mostly fixed | This session: value range, case values, scenario exhibit, decision rules and the summary's downside sentence now use the target's bull and bear cases; bank drafts say nothing about the DCF. Left: Stage 5 Street panel "Your value", the Excel Valuation sheet. |
| 7 | Peer multiples | Partly | Trailing multiples from 10-K data plus price; forward multiples need a data source (decision). |
| 8 | Catalysts and risks | Largely fixed | Dated, rated. Catalysts are generic results dates; risk names are sentence fragments. |
| 9 | Document hygiene | Open | Price-target tables read as guidance, other companies' sentences as KPIs and catalysts, mismatched factor evidence (both companies). |
| 10 | Scenario coherence | Fixed | Base edits move upside and downside; bull > base > bear. New issue: the ARR build flattens the revenue spread (in new gap 3). |

## Top 10 gaps now, ranked

1. **Document hygiene.** Broker tables and other companies' sentences still become guidance, KPIs and
   catalysts (Wells Fargo target table as guidance; PANW, TYL lines as Adobe KPIs), and Stage 2 factor
   evidence picks unrelated sentences for both companies. Needs a per-sentence "is this about the run's
   company, and is it a forecast or a table row" step before anything is proposed.
2. **Financials are modelled as industrials.** For a bank, Stage 4 and the Excel model are an EBIT / EBITDA /
   working-capital model with debt 0; the Stage 2 bank driver tree (earning assets x NIM, provisions,
   efficiency) does not drive the forecast; Stage 5 bank inputs (CET1, tangible book) are empty and the WACC
   controls stay on screen. A bank forecast template keyed off the industry library is a bigger item.
   **Closed** (session bank-template, `8ee99d2` and the Stage 6 commit after it): the `banks` module's
   `forecast_template: "bank"` switches Stage 4 to `erw.engine.bank_model` (NIM x average earning assets,
   fees, efficiency ratio, provisions from charge-offs and the reserve build, a balanced balance sheet,
   ROTCE, TBVPS, CET1 from the analyst's input with buybacks held to the target); Stage 5 prices it on
   P/TBV against ROTCE with the cost of equity; the Excel model gets bank sheets with live formulas;
   Stage 6 writes NIM, provisions, CET1 and ROTCE instead of margins. CET1 and RWA are not in SEC XBRL:
   without the analyst's figures capital is reported as not modelled. Insurers: same mechanism, not built.
   Since then net interest income is the standard spread build, not a flat NIM: yields on loans and on
   other earning assets less the cost of interest-bearing deposits and of borrowings, on average balances,
   each from the bank's own reported interest (USB and PNC report all of it; JPM's statements give
   interest income and expense only, so one yield and one cost of funds, and the page says so). The
   Stage 4 page shows the bank's driver tree in place of segment builds and drops the minimum-cash and
   interest-basis settings, which a bank model does not have.
3. **ARR and segment defaults, and scenario spread.** Company-wide ARR growth is applied to every segment;
   net new ARR defaults flat at the last quarter's run rate; upside and downside revenue end within 0.4% of
   base when the ARR build is on, so only margins separate the cases.
4. **Prose and exhibit references.** The text references 0 of 14 exhibits, three key questions share one
   answer, risk names are 10-K sentence fragments, business prose repeats marketing. An optional AI rewrite
   of drafted sections (labelled, with every number re-checked) is the user's decision.
5. **Street data without broker notes.** Forward peer multiples and a consensus line need a data source; JPM,
   with no notes uploaded, had no market view and no key debates. One decision covers both.
6. **Estimate-changes table** (ours now vs at the last report, and vs consensus), the first broker exhibit
   still missing.
7. **ESG and governance** (CFA rubric: the 8-point section), with nothing recorded in Stage 2.
8. **Re-running the Stage 6 agent duplicates** exhibits, claims and the market view as new pending items.
9. **Hidden or misplaced choices.** Stage 1 framing defaults to buy-side and sits under "more direction";
   the industry pack and fit are only in the collapsed agent panel; unsaved Stage 1 edits are lost on accept;
   Stage 5 shows DCF controls for a bank.
10. **Default and wording slips.** Buyback price default 30x EPS ($501); a thesis break on a mostly reported
    year; the ARR text's FY26E differing from the row; ROE read in $ millions; FY2026 year-to-date mismatch
    not warned for JPM; "Left out" lists showing raw ids.

## Fixed in this session (each with a test that fails without it)

- `fdc749c` Stage 2: a broker's price box or table row after "key metrics" is not a KPI.
- `8b551c3` Runs record who started them (`ERW_ANALYST`), not "analyst".
- `f3fc156` Earnings call reader: a transcript uploaded while the job runs is read on the next check.
- `e680c9c` Broker views read the approved share price as Stage 5 stores it.
- `ae29b3b` Stage 6 draft: the value range is the target's bear and bull cases.
- `cf81990` Coverage names the industry as the industry library does ("Software & SaaS").
- `2f4542c` Excel master model: drop characters an .xlsx cannot hold (the ADBE workbook would not open).
- `91d2378` Stage 5: a bank valued on book is not blocked by checks only a DCF needs, and shows no DCF per case.
- `cb17b1a` Report exhibits: no DCF sensitivity, reverse DCF or DCF valuation summary when the DCF is excluded.
- `7238285` One target basis: case values, the scenario exhibit and the case rules use the target's bull and
  bear cases.
- `cf9d6b7` Stage 4 non-GAAP tab: a GAAP-only company no longer raises a Dash input error on every page.
- `648b2e8` Report draft: no DCF, WACC or reverse-DCF sentences when the DCF is excluded; P/B is applied to
  forward book value.
- `76a1ed0` Stage 5 key-question summary: a bank's quotes the target's cases, not the DCF.

## Bigger items for the owner to decide (not built)

- A data source for forward peer multiples and consensus (gap 5; same decision as the first review's gap 7).
- An insurer forecast template (gap 2's bank template is built; insurers reuse its dispatch).
- An optional AI model to rewrite drafted prose, with every number re-checked against the model (gap 4).
- The estimate-changes table and the document-hygiene step (gaps 6 and 1) are build work without a decision.
