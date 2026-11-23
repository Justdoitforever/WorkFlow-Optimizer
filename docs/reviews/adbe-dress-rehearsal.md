# Dress rehearsal: one full Adobe (ADBE) run, 2026-11-22

Status: **interim**. Stages 1 to 5 were run through the browser on commit `bfa6952` against a copy of the
database; Stage 6, the exports, Coverage and the grading against the broker reports are still to come.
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

## Stage 5 (approved as v1, then made STALE by the Stage 1 edit below)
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

## Stage 6 (NOT DONE) and the blocker
- Stage 6 opened with the Buy-side memo template (brief framing defaults to buy-side; the choice is inside
  the collapsed "Give the research more direction"). 9 blocking issues, all empty buy-side fields.
- I changed framing to sell-side in Stage 1 with "Save as edit of approved" (worked; stages 2-5 went STALE)
  and re-approved Stage 2 unchanged (worked).
- BLOCKER: opening Stage 3 now freezes the browser tab every time (3 of 3 tries after reload): renderer at
  100% CPU, server idle, last request a /_dash-component-suite GET. Stage 3 opened fine earlier in the run
  (before the test server restart and before it was STALE). Not diagnosed. Stages 3, 4, 5 are still STALE in
  run_e6b20f1f6b9642c4, so Stage 6, the PDF/Excel exports, Coverage and the grading are not done.
- Also seen: the test server's memory grows to 700+ MB within ~15 minutes of use after a restart; the run
  box label lags the real stage ("Stage 4 Forecast - Draft" when Stage 5 was approved).
- Next step for whoever resumes: reproduce `_statements` / `_chart` in app/pages/stage3_history.py for this
  run's Stage 3 payload outside the browser and look for a figure or table that hangs the client.
