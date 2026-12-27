# SaaS dress rehearsal: CrowdStrike, Salesforce, Snowflake and Adobe, 2026-12-27

Status: **complete**. All four companies were run through the six stages on the SaaS forecast template and
the SaaS valuation, to see whether they hold up end to end. Each company tests one thing:

- **CRWD:** the ARR bridge (high growth, heavy SBC).
- **CRM:** the cRPO fallback, without inventing ARR.
- **SNOW:** usage-based revenue built from NRR, and a loss-maker.
- **ADBE:** the only one with broker notes, so it is scored against the four of them, before and after.

Small bugs were fixed with tests on the way, in ten commits (listed at the end). The bigger items are described
for the owner to decide; none of them is built.

## Method

- **Where it ran.**
  - Worktree on `origin/main`, test server on port 8067 with a copy of the database.
  - The SEC contact came from the main `.env` (allowed for test servers, never printed).
  - The server was restarted on each fix commit. The last runs were on `980e880`; the report checks were
    rescored with `bb4b108`.
  - Test runs, all created by `test-analyst` in the copy:
    - CRWD `run_8a2e6f953ca04390`
    - CRM `run_d0b8dc4f59804b9c`
    - SNOW `run_d7debbda38964fde`
    - ADBE `run_d5a8a7d75cf64ad3`
  - Nothing was created on the live site.
- **How the stages were driven.**
  - Each run was created in the browser.
  - Stages 2 to 6 used "Run all" (`erw.services.run_all.run`, one press per stage), the agents and the
    decisions the stage pages call, and the Stage 5 "Calculate valuation" button in the browser.
  - Analyst edits are listed under each company. Each is written down in the run with its reason.
- **ADBE documents.** The 8 uploads from the earlier ADBE run were reused: 4 broker notes (UBS,
  Deutsche Bank ×2, J.P. Morgan, Wells Fargo), 3 call transcripts and 1 conference presentation.
  - The document store keeps their extracted text, not the PDFs.
  - The 8 records were copied into the new run's folder in the worktree's `data/documents` (ignored by
    git), with the run id rewritten.
  - No PDF or extraction was put in the repo. The app has no button to carry documents to a new run.
- **KPI figures typed in.** Stage 3 does not read ARR, NRR or cRPO from filings (gap 3), so each was
  typed in from the 10-K as an analyst would, as a CSV through the Stage 3 import (in
  `WorkFlow-Optimizer-exports\saas-rehearsal\inputs\`):
  - CRWD: ARR FY22–26.
  - CRM: cRPO FY25–26, Note 2.
  - SNOW: NRR FY25–26.
- **Synthetic data.** Synthetic peer exports were used only to check the growth-regression mechanics
  (below). No synthetic figure is in any run.
- **Timings and memory.**
  - About 0.6 to 0.8 GB of 7.7 GB was free, with other sessions running. Timings are indicative.
  - Run all, by stage: Stage 2 16 to 33 s (agent and EDGAR reads), Stage 3 15 to 17 s, Stage 4 under
    5 s, Stage 5 19 to 24 s (the 13F index download note appears the first time), Stage 6 about 1 s.
  - Approvals 0.0 to 0.5 s.
  - Exports: Excel about 2 s, Markdown under 1 s, PDF 6 to 7 s.
- **Exports:** `C:\Users\rz648\WorkFlow-Optimizer-exports\saas-rehearsal\`. For each company: the
  Excel model, the report as Markdown and PDF, and the Coverage scorecard text.

## CrowdStrike (CRWD): the ARR bridge

- **Revenue build.** The ARR bridge: ending ARR × conversion. Revenue goes 4,812 → 6,093 → 7,335 →
  8,671 → 10,063 → 11,462 (FY26–31E).
  - FY27E is set from the three reported quarters plus Q4 grown at the year-to-date rate.
  - Later years convert ARR at the base case's year-to-date ratio (fixed; at first the downside
    converted more ARR than the base).
  - Billings were inflated from 27% to 35% growth because a quarter-end deferred revenue balance stood in
    for the fiscal year end (fixed, `07c8e27`).
- **Not reported.** NRR, GRR, cRPO and headcount are marked "not reported in Stage 3". That is true of
  Stage 3, which does not read them from filings (gap 3); CrowdStrike does report NRR and RPO.
- **Scenarios.** Upside > base > downside: FY31E revenue 15,744 / 11,462 / 8,174.
  - The downside is wide (FY28 growth 5.4%).
  - In the downside, NRR falls from 115% to 102%.
- **Margins.** S&M, R&D and G&A now gain operating leverage toward mature software levels (`1cb616d`,
  `f266b8a`).
  - Without it the operating margin stayed at about −6%, and the DCF gave $5.42 (−98%).
  - Now the operating margin goes from −6.1% to +4.9% by FY31E.
- **Valuation.**
  - **Primary method:** EV/NTM revenue against growth. It has no forward peer multiple, so it is left
    out and said so.
  - **SaaS DCF:** SBC is counted as a cost, once. Only 2 mature peers (FTNT, OKTA) have FCF and SBC
    margins, and 3 are needed, so the DCF now says it has no terminal margin (`4a06b8b`).
  - **Before that fix,** it used the model's own last-year margin (0.7%), and the general DCF stood in
    for it.
  - **Analyst terminal FCF margin after SBC:** 20%.
  - **Target:** $27.75, Sell (−89%), 100% SaaS DCF.
  - **Split.** The 4:1 split of 2026-06-03 is not applied to the Stage 4 share count (250M against
    1,034M), so EPS and the NTM multiples are 4× off (gap 2).
- **Report.**
  - Checks after the fixes: 1 error, then 0 once the analyst reworded a sentence the first draft had
    garbled ("SBC took FCF from $1,310m to $214m").
  - Rubrics: sell-side 90% (Coverage shows 95% after approval), CFA 81%, buy-side 75%.
  - "No broker notes" is said in the debates (fixed, `980e880`). The market view was typed by the analyst
    from the reverse DCF.
- **SaaS exhibits included:** EV/NTM revenue against growth, Rule of 40, margin bridge, FCF and SBC.
- **Excel:** 15 sheets, 551 formulas; the SaaS sheet has 95 live formulas (ARR bridge, mix, billings,
  FCF less SBC, Rule of 40).

## Salesforce (CRM): cRPO without ARR

- **Revenue build.** Revenue = opening cRPO / coverage (75.1%). cRPO grows from 35,100 at 14.9%, fading.
  Revenue goes 41,525 → 46,707 → 53,671 → 60,959 → 68,433 → 75,919.
  - **No ARR is invented:** the model, the exhibits and the report say Salesforce does not report ARR.
  - Revenue growth rises from 12.5% (FY27E, from quarters) to 14.9% (FY28E) because cRPO growth of 16.2%
    includes about $2.2bn from the Informatica acquisition (the 10-K says so in Note 2; gap 6).
- **Not reported.** ARR, NRR, GRR and headcount are listed with their reasons. All true: CRM reports
  none of them as a number.
- **Scenarios.** FY31E revenue 85,930 / 75,919 / 66,803.
- **Margins.** S&M leverage (34.5% → 25.0%) takes the GAAP operating margin to 29.4% by FY31E, above the
  company's own 20.1% high. The flag says so, and the leverage path carries its reason.
- **Valuation.**
  - **Method:** the scaled-and-profitable profile, EV/NTM FCF 40% + P/E on non-GAAP EPS 30% + DCF 30%.
  - **P/E** is left out: the 23.3x peer median is trailing, so it is shown, not applied.
  - **The 13.0x EV/FCF** is the starting multiple the app's own DCF implies, so the target is the DCF
    twice (gap 4).
  - **Target:** $330.19, Buy (+111%). The reverse DCF says the $156.67 price implies −2.7% growth.
  - **Label.** The target is now named by the methods that make it, "57% 13.0x EV/FCF + 43% DCF"
    (`980e880`).
- **Report.**
  - Checks: 5 errors, all one checker misread. "Cash and investments of $9,565m" was checked against
    cash ($7,327m), when it is cash plus securities (fixed, `bb4b108`); 0 errors after.
  - Rubrics: sell-side 92% (94% on Coverage), CFA 81%, buy-side 78%.
  - "No broker reports are uploaded" is said in the debates.
- **Excel:** 16 sheets, 581 formulas; the SaaS sheet has 80 live formulas (cRPO → revenue, mix,
  billings, cash).

## Snowflake (SNOW): NRR and a loss-maker

- **Revenue build.** Product revenue = last year's × (NRR + new customers %). NRR is 125% FY26, fading
  with growth (the fade now carries its reason, so it no longer blocks approval; `bb4b108`).
  - Revenue goes 4,684 → 6,438 → 7,951 → 9,613 → 11,373 → 13,160.
  - FY27E (+37.4%) comes from the quarters, with the whole year-to-date gap put on new customers. That
    driver then drops from 15.7% to 3.4% in FY28E (gap 8).
  - Subset customer counts (> $1M) are not read as the customer count.
- **Not reported.** ARR, GRR, cRPO, cost of revenue by type and headcount, each with its reason.
  - Snowflake's 10-K gives RPO ($9.8bn) and the share due in 12 months (46%), so cRPO could be derived.
    It is "not reported in Stage 3", which is worded truthfully.
- **Scenarios.** FY31E revenue 18,241 / 13,160 / 9,244.
- **Margins.** The S&M leverage the brief asked about works: 44.0% → 28.1% of revenue. R&D gains little
  (42.0% → 39.5%; its own R&D did not fall).
  - SBC is held at 39% of revenue, so the GAAP operating margin is still −7.9% in FY31E.
  - The tax rate is 0%, correct for a loss-maker.
- **Valuation.**
  - **Method:** EV/NTM revenue against growth (60%) + SaaS DCF (40%). EV/NTM revenue has no forward
    multiple.
  - **Terminal margin:** only 2 mature peers (AMZN, CRM), so there is none.
  - **Analyst terminal margin:** 20%.
  - **Target:** $85.51, Sell (−71%), 100% SaaS DCF. The general DCF's base value is $10.40, and the
    exit-multiple values are negative (EV/EBIT on a loss-maker; gap 7).
  - **Peers.** Stage 2 proposed AMZN, MSFT and GOOGL (management names them, correctly). As valuation
    peers they are hyperscalers.
- **Report.**
  - Checks: 0 errors, 11 warnings after the fixes (an exhibit-title false alarm and the rating-bands
    false alarm were fixed in `bb4b108`).
  - Rubrics: sell-side 92% (95% on Coverage), CFA 82%, buy-side 79%.
- **Excel:** 15 sheets, 501 formulas; the SaaS sheet has 60 live formulas.

## Adobe (ADBE): scored against four broker notes

- **Stage 2.** 81 proposals, peers from analysts: GOOGL, CRM, SAP, MSFT, Canva (private).
  - The new reverse-competitor search (`d85ca35`) added companies whose 10-K names Adobe. DocuSign,
    Dropbox, Braze, OneSpan and Klaviyo are fair.
  - It also added a shell company (VisitIQ), OCULUS, Getty Images (GETYQ, bankrupt), and ON24 (not
    listed). The analyst rejected those (gap 5).
- **Stage 3.** Quarterly ARR, RPO and segment KPIs come from the transcripts (Q2 and Q3 FY2026).
  - No fiscal-year ARR: the FY2025 10-K figure (25.2bn) and the release's FY2026 ARR (28.1bn) are not read.
- **Stage 4.**
  - **Revenue mode.** Subscription growth: ARR exists only for two quarters, so the bridge is not used,
    and the model says why. Dress rehearsal 2 had an ARR roll-forward driving revenue: this is a step
    back (gap 3).
  - **Base year.** FY2025. FY2026E = Q1–Q3 + Wells Fargo's guidance figure = 26,601.
  - **What the Q4 release says.** The Q4 FY2026 release (8-K, 2026-12-09) gives FY2026 actual revenue of
    26,642, and FY2027 targets of revenue $27.9–28.1bn and GAAP EPS $21.25–21.45. The app stores that
    release for tone only (5,273 characters, no figures), so none of it reaches the model (gap 1).
  - **Analyst edit.** The analyst set FY2027E subscription growth to the revenue target midpoint, $28.0bn,
    with the source written in.
  - **Still above guidance:**
    - GAAP EPS $23.43, against a target of $21.25–21.45.
    - Non-GAAP EPS $29.13, against $28.00–28.20.
    - Non-GAAP operating margin 48.0%, against about 45%.
    - G&A is held at FY25's 6.6% of revenue, where FY26 actual is 7.4%.
- **Stage 5.**
  - **Method:** EV/NTM FCF + P/E + DCF (SBC as a cost).
  - **Starting multiple:** 10.6x EV/FCF (the DCF's own), giving $385.86.
  - **Analyst multiples:** 8.5x EV/FCF (today 7.1x) and P/E 9.0x on non-GAAP EPS (as in dress rehearsal 2).
  - **Target:** $336.77, Buy (+61%).
  - **SaaS DCF: $410.** Terminal margin 23.6%, from 4 mature peers (CRM, DBX, DOCU, OSPN) after their SBC.
    SAP is left out, named, because its filings carry no SBC.
  - **Brokers.** Targets $225–315 (median $258): JPM Overweight, Deutsche Bank and UBS Hold, Wells Fargo
    Underweight. Their methods are read (EV/FCF, DCF, P/E).
- **Stage 6.**
  - The market view names the four brokers' ratings and target range.
  - The variant view quantifies the gap to the broker median (+30.8%) and to Deutsche Bank's margin.
  - The debates quote broker sentences (one still carries a page header).
  - Checks: 0 errors, 17 warnings (FY label styles, consensus claims without an "as of" date).
  - Rubrics: sell-side 94% (95% on Coverage), CFA 84%, buy-side 82%.
- **Excel:** 16 sheets, 621 formulas; the SaaS sheet has 75 live formulas.

### ADBE before and after (same areas and scale as the earlier reviews; 1 = far below, 5 = on par)

| Area | First run | DR2 | Now | Evidence |
|---|---|---|---|---|
| Thesis and variant view | 2 | 3 | 3 | The variant view now measures the gap to the broker median and to a broker's margin. The debates quote brokers, but one quote is page furniture. |
| Business and segment description | 1 | 3 | 3 | Unchanged. The business-model sentence comes from the industry pack ("customers × ARPU, NRR, bookings/RPO"), not from the model's own build. |
| KPIs covered | 2 | 4 | 3 | Billings, FCF less SBC and the Rule of 40 are added. The ARR roll-forward is lost (fiscal-year ARR is not in Stage 3), and the release's FY26 ARR is not read. |
| Forecast detail and closeness | 3 | 4 | 3.5 | Operating leverage. FY27E revenue was set to the company's target by hand, because the release's guidance is not read. EPS and margin stay above the company's FY27 targets. |
| Valuation method and price target | 4 | 4 | 3.5 | The software-standard mix (EV/FCF + P/E + DCF with SBC as a cost) and a peer-based terminal margin with SBC deducted. The starting multiple is the DCF's own, and the DCF ($410) pulls the target above all four brokers. |
| Risks and catalysts | 2 | 3 | 3 | Unchanged: 10-K risks rated, broker risks, dated results and AGM. |
| Exhibits | 3.5 | 4 | 4 | 13 exhibits with the SaaS set (EV/NTM vs growth, Rule of 40, margin bridge, FCF and SBC) and a football field. Every exhibit is referenced. |
| Layout and polish | 4 | 4 | 4 | Sell-side template, 0 check errors, a 677 KB PDF. Mixed FY label styles remain. |

Rubrics (ADBE):

| Rubric | DR2 | Now |
|---|---|---|
| Sell-side | 94% | 94% (95% after approval) |
| CFA | 82% | 84% |
| Buy-side | not measured | 82% |

### CRWD, CRM and SNOW (no broker notes, so no Street benchmark)

These three runs have no broker notes, so nothing can be scored "against the Street". The scores below
are correctness and completeness on the same 1–5 scale, plus the app's rubrics.

| Company | Correctness | Completeness | Sell-side / CFA / buy-side | What holds it back |
|---|---|---|---|---|
| CRWD | 2 | 3.5 | 95% / 81% / 75% | The stock split is not handled (EPS and NTM multiples 4× off); the target is DCF-only on an analyst margin |
| CRM | 3 | 3.5 | 94% / 81% / 78% | Acquisition-inflated cRPO growth; the multiple is the DCF's own |
| SNOW | 3 | 3.5 | 95% / 82% / 79% | DCF-only on an analyst margin; the new-customer driver falls off a cliff after the current year; junk key-metric names |

What worked in all three:

- Nothing is made up. ARR, NRR and cRPO appear only where the company reports them.
- "No broker notes" is said plainly and nothing is proposed in its place.
- SBC is counted once.
- Upside > base > downside.
- The target matches its methods.
- The SaaS exhibits are drawn or left out with a reason.
- The Excel SaaS sheet carries live formulas.

### The growth-adjusted multiple (synthetic peers, mechanics only)

- **Real runs.** With the real peer sets the regression is shown but not used in every run. Multiples
  and growth are trailing, and there are 4 or 5 peers with a poor fit (R² 0.12 for ADBE).
- **Synthetic check.** On SNOW's approved model, a made-up export of 6 peers with NTM figures gave a
  usable fit: R² 1.00, implied 13.4x.
- **Target.** The target uses the implied multiple only once the analyst (or the agent, from an export)
  enters it. That is by design: nothing is read off a line silently.
- **Unit tests.** They already cover 7 peers, too few peers, a poor fit and trailing multiples
  (`tests/unit/stage5/test_saas_valuation.py`). The synthetic export was not saved.

## Top 10 gaps, ranked

1. **The latest year's results and next year's guidance in the Q4 earnings release are not read.**
   - The release (8-K Item 2.02) is fetched and stored for its tone only (ADBE: 5,273 characters, no
     figures).
   - Until the 10-K is filed (5 to 8 weeks for every company, every year), the base year is a year old.
     The current year is rebuilt from quarters plus whatever guidance a broker cites.
   - The company's own targets for next year never reach the model. ADBE's FY27E EPS sits 10% above the
     company's own target.
   - **Decision:** read the release's statements and its targets table as Stage 3 facts and Stage 4
     guidance.
2. **Stock splits are not applied.**
   - CRWD split 4:1 on 2026-06-03 (us-gaap StockholdersEquityNoteStockSplitConversionRatio1).
   - Stage 3 and 4 keep the pre-split 250M shares, so EPS is 4× too high, and EV for the NTM multiples
     uses 253M shares (EV $60bn against about $263bn).
   - The bridge uses the post-split 1,034M.
   - **Decision:** restate history and the forecast from the split ratio fact.
3. **Stage 3 does not read the SaaS KPIs from filings.**
   - ARR, NRR, cRPO and RPO had to be typed in from the 10-K for CRWD, CRM and SNOW.
   - ADBE's fiscal-year ARR (10-K FY25, release FY26) is not read, so its ARR roll-forward from dress
     rehearsal 2 is gone and revenue falls back to subscription growth.
   - **Decision:** extend the filing KPI reader to these measures, with their fiscal-year-end dates.
4. **There are no forward peer multiples without a terminal export.**
   - The primary multiple is either the app's own DCF-implied multiple (CRM 13.0x, ADBE 10.6x), which
     makes the target the DCF twice, or absent (CRWD and SNOW EV/NTM revenue), which makes the target
     100% DCF.
   - The growth regression never qualifies on real data.
   - **Decision:** a free source of forward estimates, or require a terminal export for SaaS names. Until
     then, the page could say plainly that the starting multiple is the DCF's.
5. **Peer sets for SaaS.**
   - The terminal margin needs 3 mature peers with SBC. CRWD and SNOW had 2 each.
   - Stage 2 offers the industry pack's generic names (CRWD), hyperscalers (SNOW), and, from the new
     reverse-competitor search, a shell company, a bankrupt company and an unlisted one (ADBE).
   - A cybersecurity or data-platform list in the industry library, plus a size or listing filter on
     reverse-competitor peers, would fix most of it. The latter is the Stage 2 peers session's area.
6. **cRPO growth includes acquisitions.**
   - CRM's 16.2% includes about $2.2bn of Informatica RPO (Note 2), so revenue growth rises in FY28E.
   - The template should take cRPO growth net of acquired RPO when the filing states it, or say that it
     does not.
7. **The general DCF for loss-makers.**
   - The exit multiple is EV/EBIT on a near-zero or negative EBIT (CRWD $9.95, SNOW $3.83, with negative
     exit values).
   - The cost of debt comes from a synthetic rating on negative interest cover for net-cash companies
     (CRWD 23.5%).
   - These values still appear as the "probability-weighted DCF value" cross-check in the summary.
8. **Template details.**
   - The current year's whole gap goes on one driver: SNOW's new-customer share is 15.7% in FY27E and
     3.4% in FY28E.
   - Two FCF definitions are mixed in the FCF and SBC exhibit: Stage 3 uses CFO − capex, the template
     also deducts capitalised software.
   - NRR in the downside falls to 102% (CRWD).
   - G&A is held at the base year's ratio while the current year's actual is higher (ADBE).
9. **Report prose that does not follow the model.**
   - The business-model sentence comes from the industry pack, not the template's build (all four).
   - The risk mitigant is the same sentence under five risks (CRM).
   - Key-metric names are sentence fragments ("inherently variable at our customers' discretion",
     "As of October").
   - Risk titles are 10-K fragments ("Failure to -scale").
   - One broker quote is page furniture.
   - Re-running the Stage 6 agent does not redraft sections already decided, so earlier wording stays
     (CRWD).
10. **Small input issues.**
    - The Stage 3 CSV import ignores an "In percent" header: NRR typed as 126 is stored as USD millions.
      It works only because the template reads 50–300 as a percentage.
    - The price source is Yahoo's unofficial chart (terms; it was already on the list).
    - Stage 5 has no stored valuation until "Calculate" is pressed in the browser, so Run all cannot finish
      Stage 5 on its own.

## Fixed in this session (each with a test that fails without it)

| Commit | Fix |
|---|---|
| `1cb616d` | SaaS template: S&M falls with scale toward a mature level from the industry library; high growth fades over ten years; the current year is set from the reported quarters |
| `e0afaa6` | Stage 3 balance check adds back non-controlling interests and temporary equity |
| `5a7f87f` | Report check: "free cash flow less stock compensation" is FCF less SBC, not FCF |
| `f7828c0` | Line-length fixes for the above |
| `07c8e27` | SaaS template: deferred revenue, RPO and KPI history at fiscal year ends only (a quarter end inflated CRWD's billings from 27% to 35%) |
| `2d72922` | SaaS template: later years of every case use the base case's calibrated ratio (the downside converted more ARR than the base); template defaults outside the company's range carry their reason, so Stage 4 can be approved |
| `f266b8a` | SaaS template: R&D and G&A also gain operating leverage (industry library keys `rd_pct`, `ga_pct`) |
| `4a06b8b` | SaaS DCF: no terminal margin from fewer than three mature peers that report SBC (peers without SBC are named and left out), and no general DCF standing in for it. Agreed with the SaaS valuation session, to its four conditions |
| `980e880` | Stage 6: the target label names the methods that make it; net new ARR is not ARR; "FCF after SBC" is read as itself; no broker notes is said plainly |
| `bb4b108` | Report checks: cash and investments = cash + securities; a title that leads with the target may name the DCF cross-check; the rating-bands sentence is not the rating. SaaS template: the NRR fade carries its reason |

## Bigger items for the owner to decide (not built)

- **Read the Q4 earnings release (gap 1).** Read its statements as Stage 3 facts for the new fiscal year,
  marked "earnings release, unaudited, until the 10-K", and its targets table as company guidance for
  Stage 4.
- **Stock splits (gap 2).** Restate share counts and per-share history from the split-ratio fact, and
  check the NTM EV and EPS against the bridge's diluted shares.
- **SaaS KPIs from filings (gap 3).** Extend the filing KPI reader to ARR, NRR, cRPO and RPO, with
  fiscal-year-end dates, so the ARR and cRPO builds work without typing.
- **Forward multiples (gap 4).** Choose a forward-estimate source, or require an export for SaaS names.
  Until then, say on the page and in the report that the starting multiple is the DCF's.
- **SaaS peer lists (gap 5).** Add cybersecurity, data-platform and creative-software lists to the
  industry library, and a listing and size filter for reverse-competitor peers.
- **Loss-makers (gap 7).** Use an EV/revenue exit multiple, or none, for loss-makers in the general DCF.
  Do not show the general DCF as the cross-check when the SaaS DCF is the method.

## Left for later

- **Not checked:** whether the four Excel files open in Excel itself. They load in openpyxl with all
  formulas, and no broken characters were found.
- **Not re-run:** the CRWD report body was drafted before `980e880`. Re-running the agent did not
  redraft accepted sections, so its exported Markdown still says "the uploaded broker reports have no
  sentences" in the debates.
