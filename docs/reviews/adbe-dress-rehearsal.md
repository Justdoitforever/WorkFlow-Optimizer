# Dress rehearsal: one full Adobe (ADBE) run, 2026-11-22

Status: **complete**. Stages 1 to 5 were run through the browser on commit `bfa6952`, Stage 6, the exports and Coverage on `d5a0670`, all against a copy of the database. Scores and ranked gaps are at the end.
Findings are listed per stage as they were found. Broker reports are the user's own uploads; only ratings,
targets and a few words are quoted here.

Tested commit `bfa6952` on port 8061, database copy in the worktree
`.claude/worktrees/adbe-dress-rehearsal-4a3d9e/data/erw.db`. Test run id: `run_e6b20f1f6b9642c4` (ADBE,
created 2026-11-22). The older ADBE run `run_dd4e390a4632462e` in the copy is the user's own.

Environment limits (not app bugs): machine had 0.4 GB of 7.7 GB RAM free with ~35 sessions open, so the
test server was mostly paged out and UI timings are unreliable. The worktree has no `.env`, so SEC requests
went out without `ERW_SEC_USER_AGENT`: `www.sec.gov/files/company_tickers.json` returns 403, which changes
Stage 2 peer resolution (see below).

## Stage 1
- OK: run box "New run on ADBE" → brief pre-filled from EDGAR. Options took ~20 s to appear the first time.
- Dropping all 8 PDFs at once (52 MB) never finished: server grew to ~480 MB and stalled (machine paging).
  One at a time worked: 2-27 s each. OCR used on 6 files.
- Document profiling was right for all 8 (UBS Neutral PT 255 from 225; DB Hold 260; JPM OW 315 from 340;
  Wells Fargo UW from OW, PT 225 from 270; two transcripts; DB sector conference note; conference transcript).
- doc-brief key questions quote raw page text with sidebar furniture mixed in ("...reinforce the Price
  (10 Sep 2026) growing view..."; "ab Adobe Systems Inc 10% Growth Reaffirm but Little Upside Summary In our
  view..."). Rejected 3 of 5.
- The company identity card sits under the group "Check numbers: figures that differ from SEC" though it is
  not a figure.
- Run box label still said "Stage 1 Research brief · Draft" after Stage 1 was approved.
- `research_run.created_by` is "analyst" although ERW_ANALYST=test-analyst.

## Stage 2
- "Suggest from sources": ~60 s, 59 suggestions.
- Peers (owner: peer-priority). With the SEC ticker list unreadable (403, no user agent) the SearchBook
  fallback is used and: (a) "ARR" in the Wells Fargo note became peer "ARR · Armour Residential REIT" (the
  ACRONYMS guard is only in TickerBook.find); (b) Google, Salesforce and Microsoft are shown as "Private or
  unlisted: no multiples"; (c) MSFT and CRM then appear a second time as pack-only peers; (d) nothing tells
  the analyst the ticker list could not be read. Brokers' comp tables (INTU, ADSK, WDAY, FIG...) not picked up.
- Drivers: "Mgmt" (a Palo Alto "AI security" sentence from the DB sector note), "Volume / units",
  "Backlog and bookings" (TYL sentence), "Net revenue retention" marked company-level though Adobe does not
  report it.
- KPIs are generic (ARR growth, RPO, FCF margin, EPS, EBITDA...). Adobe's own named KPIs are missing as
  KPIs: Digital Media ARR, net new ARR, Digital Experience subscription revenue, cRPO, customer-group
  subscription revenue, MAU.
- Factors: evidence sentence does not match the factor for "Customer concentration" (a revenue-recognition
  sentence) and "Capital allocation" (a director's biography). Research talking points include UBS survey
  boilerplate ("Relative to YOUR current earnings forecast..."), a ratings key ("OW = Overweight..."), and
  sentences about other companies in sector notes (TYL upgrade, PANW pricing), despite "only pages and
  sentences that name the company were used".
- The 59th suggestion (industry pack) is only in the closed agent panel; the gate says "Approval rule met"
  with it pending.
- Agent panel "Run agent" (a second, different agent run from "Suggest from sources") re-proposed 20+ items
  just rejected (ARR/Armour, Mgmt, NRR, Volume, Backlog, boilerplate, TYL, PANW...) and Canva (already
  accepted), plus new junk KPIs: "52-wk range US$367", "527 Adj", "ROE / ROTE", "Leverage".
- Peer accepted first in a batch (Canva) was lost: not in the approved peer set (may be my click landing
  while the page was busy; not reproduced).
- Decisions took 3-30 s each here (machine paging; offline the write path is 0.4 s and the redraw 1 s).
- Industry fit only arrives from "Run agent", not from "Suggest from sources". It found Digital Media,
  Digital Experience, Publishing and Advertising → Software & SaaS; 3 of 12 usual measures; flags "customer
  group subscription revenue" as uncovered.

## Stage 3
- Agent: 14 s, 51 proposals; 33 match SEC XBRL (399 figures) and "Accept verified" took them in one go
  after a confirmation dialog. Approved 402 facts, 5 years + 9 quarters, statements tie.
- Spot check against SEC companyfacts, all correct: FY2025 revenue 23,769, gross profit 21,218, operating
  income 8,706, net income 7,130, diluted EPS 16.70, diluted shares 427, CFO 10,031, capex 179, buybacks
  11,281, cash 5,431, total assets 29,496, equity 11,623.
- Growth rates extracted as levels from the calls (rejected): RPO Q3 FY2026 = 0.08 ("RPO grew 8%"), net
  new ARR = -0.36 (an analyst's "down 36%"), Firefly ARR = 0.5 ("grew about 50%"), BP&C traffic = 0.35.
- Duplicate proposals for "customer group subscription revenue" (both quarters); same line gets two names
  by letter case ("...consumers Subscription revenue" / "...consumers subscription revenue").
- Statements are thin next to a broker model: income statement has one "Total operating expenses" line (no
  R&D, S&M, G&A, amortisation) and no subscription / product / services revenue split; balance sheet has no
  deferred revenue. "Other income / (expense), net" (28) is total non-operating income, so with "Interest
  expense" (263) shown above it the lines do not foot to pre-tax income.
- Segments & KPIs: no annual data at all. No segment revenue (Digital Media / Digital Experience / Publishing
  and Advertising) from the 10-K; RPO is in SEC companyfacts (22,520 at FY2025) but the tab shows only the
  two quarters read from the calls and labels RPO "Not in the SEC data". Quarterly view skips Q4 FY2024.
- Line editor: rename worked (Total operating expenses → Operating expenses, with Undo). Its line picker
  does not list Segments & KPIs lines, so those names cannot be fixed. Typing goes nowhere until the search
  field inside the dropdown is clicked.

## Stage 4
- Agent run 33 s, then the stage redraw took 119 s with the server at 766 MB (paged out). After restarting
  the test server (memory back to normal) decisions took ~5 s and "Accept all shown" 9 s for 63 proposals.
  The uploads leave the server holding ~500 MB; on an 8 GB machine that alone makes the app crawl.
- 74 proposals: 3 case assumption sets, case weights, base year, base rates, 1 driver tree, 44 Street
  estimate lines, 23 guidance items. Bulk accept correctly refuses until "I have reviewed the assumptions"
  is ticked.
- Street estimates read from the four notes look right: FY2026 revenue 26,540-26,608 (company guidance
  26,576-26,626), non-GAAP EPS 24.4-24.5, FY2027 revenue 28,966-29,580.
- Guidance: Wells Fargo's price-target table is read as company guidance ("Adobe Inc. FY2027 $270m",
  CrowdStrike $235m, Figma $34m, Palo Alto $475m, ServiceNow $175m, Tyler $335m): 6 proposals, rejected.
- Street lines split and duplicate by basis without saying so: EPS three times (non-GAAP 24.5, GAAP 18.34),
  net income three times, EBITDA, FCF (identical twice), gross margin, tax rate, operating income twice.
  ROE mixes units (UBS 80.6, J.P. Morgan 0.833).
- GAAP vs non-GAAP: the model is GAAP (operating margin 36.6% in FY2025) but the Street chips are
  non-GAAP ("Operating expenses % revenue: Street 44.7%" next to history 52.6%; Street operating margin
  45%). Nothing on the chip says so, and the model has no non-GAAP EPS line to compare with the brokers'
  headline EPS (24.46 for FY2026).
- Revenue build: row "Street: Revenue growth" (unit %) shows revenue in $M (26603.5, 29145, 31562...). The
  slider chip has it right (Street 11.9%).
- Carry-over gap: the tree says "No operating driver is reported for this company (no ... ARR ...)" although
  Stage 3 approved Total ending ARR (27,100 / 27,500), customer-group subscription revenue and RPO, Stage 2
  accepted "ARR growth" and the fit says the company reports ARR; brokers' ARR and net new ARR forecasts
  are accepted too. Result: one total-revenue growth line, no segment or ARR build.
- Defaults are far from what a broker would start from: FY2026E revenue 25,913 (+9.0%) although three
  quarters are reported (19,776) and Q4 guidance (6,800-6,850) was accepted in the same run, which gives
  26,601; opex at the 3-year average (54.65%) cuts the operating margin to 34.1% from 36.6%.
- "Buyback price" defaults to 30x EPS = $501; the shares were $244 (UBS, 10 Sep 2026). No share price is
  fetched or read from the notes here.
- Slider number boxes ignored programmatic entry; the year-by-year grid took edits. Edits apply to the
  selected case only, so upside and downside keep the old defaults (margins, $501 buyback price) unless
  re-entered.
- Rank drivers: 6.7 s, sensible top 3 (revenue growth +$17.70/share per point, gross margin, operating
  margin). Noise lower down: "Minority interests", "Tax", "Non gaap", and "ROE" / "Minority interests"
  that I had rejected as Street lines still appear.
- My base case after edits: FY2026E revenue 26,598, operating margin 36.0%, GAAP EPS 18.95; FY2027E
  revenue 29,124, EPS 23.14; diluted shares 408 / 372 (brokers 400 / 373-381).

## Stage 5
- Agent 24 s, 16 proposals, good quality: method P/E on forward EPS with EV/FCF and DCF cross-checks;
  risk-free 4.92% (Treasury), ERP 4.41% and bottom-up beta 1.31 (Damodaran), share price $217.71 (Yahoo),
  bridge and diluted shares 389.6m from SEC XBRL, peer fundamentals from 10-Ks, four broker views with
  method (UBS 7x CY28E FCF, DB DCF WACC 12% g 2%, JPM EV/FCF multiple unreadable, WF 8x P/E).
- Default target 13.2x gave $368, "above every broker target; +43% vs median" (range $225-$315). I set 11x
  GAAP P/E with a justification: target $306.73; EV/FCF 9x cross-check $257; DCF $403 (WACC 10.3%, g 2.5%).
- Bug: scenario drivers print a dollar input as a percent: "Buyback price 50100.0% (+21000.0pp vs base)".
- Bull case is below base (target $334 vs $368; "Skew: bull upside is -0.2x the bear downside") because my
  Stage 4 edits applied to the base case only; nothing warns that upside < base.
- Peer comps table has growth, margin and ROE only: no multiples without a terminal export, median row empty.
- Reverse DCF says the price implies FY2026E revenue growth of -7.5% though FY2026 is 98% elapsed.
- Equity bridge uses the FY2025 year-end balance sheet (Nov 2025), not the latest 10-Q (Aug 2026).
- The check-override table was empty until "Calculate valuation" was pressed again.

## Changing an approved stage, and the Stage 3 freeze
- Stage 6 opened with the Buy-side memo template: the brief's framing defaults to buy-side and the choice is
  inside the collapsed "Give the research more direction". Changing it to sell-side with "Save as edit of
  approved" worked, but made Stages 2 to 5 STALE; each then needed a note and "Re-approve unchanged".
- **Stage 3 froze the browser tab every time it was opened after that** (7 of 7 tries, on `bfa6952` and
  `d5a0670`): renderer at 100% CPU, server idle. Stages 2, 4 and 5 opened normally. Narrowed in the browser:
  the freeze needs the stage's data field (`stage-payload`, 156 KB, 410 facts) to arrive; it still happens
  with every callback that reads the field answered "no update", and it stops when the field is left out of
  the main panel update. Offline, the tables, charts and panel for the same data build in about a second and
  look normal. Not diagnosed further. I re-approved Stage 3 with the field withheld from the page.
- The run box label lags the real state throughout ("Stage 3 Historical results - Stale" after the whole run
  was approved).

## Stage 6
- Agent: 47 proposals. Useful: the four broker views as cited claims, the market view, 11 exhibits.
  Weak: the "catalysts" are Stage 2 risk factors renamed (Macroeconomic conditions, Foreign exchange,
  Geopolitics...); risks are generic factor names plus verbatim broker sentences (survey boilerplate again);
  key-question answers are data dumps ending "TODO: your conclusion"; the report skeleton has five thin
  sections named for the buy-side memo (Summary & view, Earnings quality, Pre-mortem) although the template
  is sell-side, and accepting it makes the template's "section is empty" checks disappear.
- Carry-over bug, fixed (`46a8727`): "Use approved Stage 5 values" filled the 12-month price target with the
  probability-weighted DCF value (353.16) instead of the approved price target (306.73).
- The same confusion remains elsewhere: the skeleton title ("value ~$353.16"), the valuation-summary exhibit
  (DCF methods only, headline "Probability-weighted value $353.16, +62%"), the football-field and scenario
  exhibit titles, and the Coverage scorecard ("expected return +62.2%" beside "+41% vs $217.71").
- Fields only save on real keystrokes followed by leaving the field; there is no save indicator per field.
- The exhibit section picker kept the old section names after sections were renamed.
- Report checks (new): 0 errors, 4 fair warnings, 43 passed, 69 unverified. Two false errors blocked
  approval until I reworded: a broker's "12% WACC" read as ours ("the approved value is 10%"), and a case
  weight ("upside 25%") read as upside to the target. The checks did not notice exhibit titles showing
  $353.16 against a $306.73 target.
- Quality rubric (new): 81% of what can be checked (55.2 of 68), 8 specific gaps, each with a fix. Sensible.
- FinBERT (new): read the Q3 call automatically (net tone +0.24, 246 sentences). Its "most negative passage"
  is an analyst's question. Every page then shows "No earnings release found on SEC EDGAR: the company has
  furnished no 8-K Item 2.02..." which is wrong for Adobe; the request probably failed for lack of the SEC
  user agent, and the message should say it could not reach SEC.
- Exhibits: 22 offered, 19 placed, 18 drawn (the risk matrix needs ratings typed into its settings). None
  for segments, ARR or KPIs, peers' multiples, or estimate changes. Wrong labels in the discount-rate table:
  "Diluted shares m 38960.0%", "Net cash musd -77900.0%", "Equity investments musd 116400.0%". Broker-history
  chart repeats its month labels. Narrow sidebar tables wrap mid-word ("Weigh t", "$227.0 0").
- Exports: PDF (7 pages, 863 KB, about 15 s), Markdown (12 KB), Excel master model (66 KB, 12 sheets, 406
  formulas across IS, BS, CF, Schedules and Valuation). Coverage lists ADBE: Overweight, $306.73, model v1,
  one report, with the rubric line. Industry label reads "Software Saas".

## Uploaded documents: what was used
All eight were cited somewhere. The four broker notes fed Stages 1, 2, 4, 5 and 6; the Q3 call fed Stages
1 to 4 and FinBERT; the Q2 call Stage 3 and guidance; the conference transcript and the Deutsche Bank
sector note only Stage 2 (and the sector note mostly as noise). No document's charts or tables of segment
history were used.

## Scores against the four broker notes (1 = far below, 5 = on par)
| Area | Score | Evidence |
|---|---|---|
| Thesis and variant view | 2 | The app supplies fields, checks and a rubric, but drafts nothing usable: the thesis, debates and variant view were typed by hand. Brokers lead with what changed and why. |
| Business and segment description | 1 | No business or industry section, no segment revenue, no customer-group description. Brokers describe both customer groups and the AI products. |
| KPIs covered | 2 | Total ending ARR, customer-group subscription revenue and RPO for two quarters only, with no history, forecast or exhibit. Brokers tabulate ARR, net new ARR, cRPO and segment revenue by quarter. |
| Forecast detail and closeness | 3 | Linked three statements that tie; after manual edits FY2026 revenue is within 0.1% of the brokers' and GAAP EPS near UBS's. Defaults were 2.6% below guidance; one revenue line; GAAP only; annual only. |
| Valuation method and price target | 4 | Method choice matches broker practice, sourced WACC, two cross-checks, three sensitivities, broker comparison, reverse DCF. Weak: default multiple, peers without multiples, bull below base. |
| Risks and catalysts | 2 | Risks are factor names and quotes; catalysts had to be written by hand; no probability or impact unless typed into an exhibit setting. |
| Exhibits | 3.5 | 18 drawn, with takeaway titles and sources, comparable in count to a 12-page broker note. Missing the KPI, segment, comps and estimate-change exhibits; a few wrong labels. |
| Layout and polish | 4 | Page one reads like a broker note (banner, key data, sidebar exhibits). Field lists repeat the body text at the end; some table wrapping. |

## Top 10 gaps against the broker notes, ranked
1. No segment or ARR build: revenue is one growth line, and KPIs approved in Stage 3 do not reach Stage 4
   (driver-trees, neutral-extractor).
2. No non-GAAP earnings: the model cannot be compared with brokers' headline EPS, and Street chips mix
   bases without saying so (stage45-consensus, linked-3stmt-model).
3. No quarterly forecast or "our estimate vs guidance vs consensus" for the next quarter, and no table of
   estimate changes.
4. Statements too thin: one opex line, no revenue split, no deferred revenue; no segment history from the
   10-K (stage3-full-statements).
5. Report drafting: skeleton with TODOs in the wrong template; no business description, industry or
   competitive section; no thesis bullets (stage6-editor).
6. One price target everywhere: exhibits, skeleton and scorecard still show the DCF value (report-charts,
   broker-valuation, stage6-editor).
7. Peer comps without multiples: needs a data source (user decision).
8. Catalysts and risks: dated events and structured probability / impact instead of renamed risk factors.
9. Document hygiene: other companies' sentences, boilerplate and price-target tables read as Adobe facts.
10. Scenario coherence: edits apply to one case, so bull can end below base with no warning.

## Fixed in this session
- `46a8727` Stage 6: "Use approved Stage 5 values" takes the approved price target, not the DCF value (test
  added).
- Reported to the owner and already fixed on main by them: growth rates read as levels (`9a24fd8`).

## Not app bugs, but they shaped the run
- 7.7 GB machine with 0.4 to 0.7 GB free: uploads leave the server at ~500 MB and it reaches 700+ MB within
  15 minutes; decisions then take 20 s to 2 min until the server is restarted.
- No `.env` in a worktree, so no SEC user agent: `www.sec.gov` returned 403 (ticker list, 8-K search).
