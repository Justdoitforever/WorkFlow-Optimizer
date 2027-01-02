# Cyclicals dress rehearsal: Delta, Caterpillar and Exxon (and Pfizer as far as it goes), 2026-12-30

Status: **complete**. Delta (DAL), Caterpillar (CAT) and Exxon (XOM) all failed at `8c5408e`. All three now
go through the six stages and are approved. Pfizer (PFE) goes through Stage 4 and stops at Stage 5.

**The result in one paragraph.** The workflow no longer breaks on these companies, and every figure in the
reports traces to its source. The forecasts are not yet good enough to publish. Current-year **revenue** follows
the quarters already reported, but current-year **margins and interest** do not, so FY26 EPS is clearly wrong
for all three (gap 1). None of the three has the revenue and cost build an analyst would use for its industry.
The rubric scores (93% to 95% sell-side) measure whether the report is complete and well formed, not whether
the forecast is right.

There is **no Street benchmark**: no broker notes were uploaded for any of the four.

## The three failures, before and after

| Company | Before (`8c5408e`) | Cause | Now |
|---|---|---|---|
| DAL | Stage 3 approval blocked: "statements do not tie" | Delta files no total liabilities line, and the check needed one | Checked with current plus noncurrent liabilities at the same 0.5% tolerance. A date with neither is "not checked", not "does not tie" |
| CAT | Stage 3 ran over 15 minutes of CPU without finishing | A table-row pattern backtracked exponentially on wide segment tables | Stage 3 takes 7 to 10 s alone, 20 to 52 s with other work running. **Target: under 60 s.** `tests/unit/perf/test_regex_speed.py` times every pattern in `erw.ingest` and `erw.nlp` |
| XOM | Stage 4 built no forecast with every proposal accepted, and did not say why | Exxon got a new SEC number when it reorganised (8-K12B), so the history was a stub, and it prints no operating income line | The predecessor's filings are joined after figures filed by both match; operating income is derived. Stage 4 says why whenever there is no forecast, and an empty forecast cannot be approved |

## Method

- **Where it ran.** A worktree with a copy of the database, and a test server on port 8062. Nothing was created
  on the live site.
- **How the stages were driven.** By script, through the services the pages call: "Run all" once per stage,
  its proposals accepted, then approval. The finished runs' Stage 4, 5 and 6 pages were then opened in the
  browser and load without errors. The stages were not clicked through by hand.
- **Final runs**, all by `test-analyst` in the copy: DAL `run_6f8ad86b6a0a4ab3`, CAT `run_1f504da699364544`,
  XOM `run_03fb116271654931`, PFE `run_ba9aeb706cef4ddc` (an earlier build).
- **Analyst inputs** (each recorded in the run with its source):
  - Cost of debt: DAL 6.18% (Baa2) and CAT 5.85% (mid-A), from the rating in each 10-K and Damodaran's spreads.
  - Terminal growth 2.5%.
  - Exit EV/EBIT from each company's own history: DAL 10.3x, CAT 17.1x (lower quartile), XOM 10.0x.
  - A written reason for the target multiple, and overrides with reasons for the checks that failed: terminal
    value above 75% (all), implied exit multiple (CAT), DCF gap and cost of debt (XOM).
- **Time.** Stages 1 to 5 took 49 s (CAT) and 62 s (XOM) with other work running, 25 to 36 s alone.
- **Exports:** `C:\Users\rz648\WorkFlow-Optimizer-exports\cyclicals-rehearsal\`, one folder per company with
  the Excel model and the report as Markdown and PDF.

## Delta (DAL): airlines

- **Stage 2.** Peers are now airlines: AAL, UAL, ALK, JBLU, LUV, ALGT, ULCC. Before, other
  airlines' names had been matched to a tobacco company and a blank-check company with the same first word.
- **Stage 3.** Statements tie. ASM, RPM, yield, RASM and load factor are read from the release table. The
  adjusted TRASM and CASM-ex table is not read. Interest is filed only as a net figure and is not read.
- **Stage 4.**
  - Revenue is traffic (RPM) × revenue per mile for the airline and a growth rate for the refinery. Revenue
    goes 63.4 → 74.7 → 76.0 → 82.1bn (FY25, 26, 27, 30).
  - Operating margin is one number, 8.8% in every year. There is no fuel or unit-cost driver.
  - **FY26 EPS is $7.08, which cannot be right.** Nine months gave $3.15 and the company guides Q4 to $1.15 to
    $1.65. That is about $4.30 to $4.80 for the year. (Full-year guidance of $5.10 to $5.60 is on an unstated
    basis.) The model needs $3.93 in Q4.
  - Q4 revenue growth guidance of 20% is read but not used; the model has 17.8%.
- **Stage 5.** Target $79.53 against $83.14 (−4%, Hold): 5.7x EV/EBITDA from its own history. Cases $115.11 /
  $79.53 / $50.72. DCF $70.42; P/E check $88.99. The mid-cycle margin (8.4%) is below the forecast's 8.8%.
- **Stage 6.** 0 errors, 7 warnings, 85 statements not verified automatically.

## Caterpillar (CAT): industrials

- **Stage 2.** Machinery peers (DE, CMI, CNH, WAB, GBX), but also Wells Fargo, which competes with the finance
  arm, and AGKO for "Aggreko", which needs checking: the competitor is a UK company.
- **Stage 3.** Total interest expense is not found (it is split between the finance arm and the rest).
- **Stage 4.**
  - Revenue is a growth rate on two lines, Machinery, Power & Energy and Financial Products, not on the
    machinery segments: 67.6 → 81.8 → 95.3 → 118.2bn. The current year's 21% fades over four
    years. Backlog is $51.2bn against $30.0bn a year earlier, which supports 2027, but no driver reads it.
    118bn by FY30 looks aggressive.
  - Operating margin is 19.1% in every year, near the top of its five-year range (13.3% to 20.2%).
  - **Interest is charged twice.** The model takes 4.5% of all debt ($1.6bn) below operating income, but most of
    that debt belongs to the finance arm, whose interest is already an operating cost. FY26 EPS is $23.70; nine
    months gave $20.37 and Q3 alone $7.13.
- **Stage 5.** Target $522.61 against $584.00 (−11%, Sell): 11.5x EV/EBITDA. Cases $734.55 / $522.61 /
  $251.99. DCF $438.13; P/E check $442.26. The bridge subtracts all $36.2bn of debt, finance arm included, which
  understates the value. The mid-cycle margin is 16.6% against 19.1%.
- **Stage 6.** 0 errors, 7 warnings, 80 not verified.

## Exxon (XOM): integrated oil

- **Stage 2.** Peers CVX, COP, EOG, OXY. The European majors are not SEC 10-K filers.
- **Stage 3.** The history joins two SEC numbers. No volumes or realised prices are read, and there is no
  usable guidance.
- **Stage 4.**
  - Revenue is a growth rate on three revenue types: sales, income from affiliates, other income. That is how
    Exxon tags it; it is not how anyone forecasts it. Revenue goes 332 → 418 → 411 → 429bn. The price-driven
    26% of FY26 is treated as a step, not a trend.
  - Operating margin is 13.7% every year. Nine months ran at about 15%. FY26 EPS is $9.68; nine months gave
    $8.20 and Q3 alone $3.72, so it is too low.
- **Stage 5.** Target $112.98 against $162.84 (−31%, Sell): 5.8x EV/EBITDA. Cases $178.08 / $112.98 / $70.26.
  DCF $156.69; P/E check about $107. The two methods disagree by 39%, so the Sell rests on the multiple. The
  mid-cycle margin (14.5%) is **above** the forecast's 13.7%.
- **Stage 6.** 0 errors, 7 warnings, 58 not verified. The first draft was blocked by our own wording tagged as a
  reported fact (fixed).

## Pfizer (PFE): where it stops

Stages 1 to 4 pass. **Stage 5 cannot be approved**, and that is the right outcome:

- **No independent multiple.** Its own P/E history (17.6x) and the peers' (23.6x) are trailing. Trailing and
  forward GAAP earnings are too far apart to restate one into the other, so the agent falls back to the DCF's
  own multiple and a check fails.
- **GAAP earnings are the wrong base.** Amortisation and impairments take the operating margin from 16.3% to
  10.8% and EPS to $0.71. The company's adjusted EPS is not read.
- **The downside target is negative** (−$6.80).
- **No product build.** Patent expiries and the pipeline do not appear in the forecast.

It was not pushed past this with overrides.

## What was checked against industry practice

| Question | Airlines (DAL) | Industrials (CAT) | Oil and gas (XOM) |
|---|---|---|---|
| Revenue build | Close: traffic × yield, not capacity × TRASM | Not met: two growth rates; backlog read, not used | Not met: no volume × price |
| Costs | Not met: one margin, no fuel or CASM-ex | Not met: one margin, no segment margins | Not met: one margin |
| Bull > base > bear | Yes | Yes | Yes |
| Cases named for what drives the industry | Fares, fuel | Orders | Oil and gas prices |
| EV/EBITDA as the main method | Yes | Yes | Yes |
| On mid-cycle earnings | DCF yes, multiple no | DCF yes, multiple no | DCF yes, multiple no |
| Cash stays positive, payouts affordable | Yes | Yes | Yes |

**Mid-cycle terminal value (`7095b6d`).** It works on real filings: five reported years are averaged, the source
line names them, and it moves the value in both directions.

## Scores

1 to 5; correctness is whether the numbers are right, completeness is whether the parts are there.

| Company | Correctness | Completeness | Sell-side / CFA / buy-side | What holds it back |
|---|---|---|---|---|
| DAL | 2.5 | 3.5 | 95% / 84% / 81% | FY26 EPS about 50% too high; no fuel or unit cost |
| CAT | 2 | 3 | 93% / 82% / 80% | Finance arm: interest twice, all its debt in the bridge; growth aggressive |
| XOM | 2.5 | 2.5 | 93% / 81% / 80% | No volume × price; FY26 EPS too low; methods 39% apart |
| PFE | 2 | 2 | not reached | No adjusted earnings, no product build |

## Gaps, ranked

1. **The current year's costs do not follow the quarters already reported.** *Fixed 2027-01-01 for the first
   forecast year (`docs/year-in-progress.md`): FY26 EPS is now DAL $4.72, CAT $27.01, XOM $10.35. The figures in
   the rest of this review are from before the fix.*
   - Revenue for FY26 is the reported nine months plus one quarter. The margin is the average of the last two
     years and the latest twelve months, applied to the whole year. Interest and tax are handled the same way.
   - EPS the last quarter would need, against Q3 actual: DAL $3.93 against $1.15; CAT $3.33 against $7.13; XOM
     $1.48 against $3.72.
   - It affects any company outside the bank and software templates that is part-way through a year. Price
     targets move little, because they rest on the following twelve months, but the headline EPS is wrong.
   - The company's own margin and EPS guidance for the last quarter should set the rest of the year when it is
     read. The report should also compare our EPS with it.
2. **Captive finance is not separated** (CAT, and DE and CNH among its peers). Interest is counted twice, the
   finance arm's debt is subtracted in full, and peers with the same structure have no enterprise value.
3. **No volume × realised price build for oil and gas**, and no price deck.
4. **No capacity × unit revenue less fuel and CASM-ex build for airlines.** The TRASM and CASM-ex tables are
   not read.
5. **The own-history multiple can be far from today's.** It is now read on the first pass, as designed. For a
   stock that has been re-rated it gives an extreme start: ADBE 20.4x EV/FCF against 6.6x today, COST 50.9x P/E.
   A check blocks approval until the analyst decides, but the number shown first is not credible. Near a cycle
   peak it is also applied to high EBITDA instead of mid-cycle EBITDA.
6. **Backlog is read but drives nothing** (industrials).
7. **Pharma:** adjusted EPS from the reconciliation, and a product build with patent expiries.
8. **No forward peer multiples** without a terminal export. This was already gap 4 of the SaaS review.
9. **Growth guidance is not turned into a quarter's revenue**, so the report quotes it but the model ignores it.
10. **Smaller items.**
    - Net-only interest is not read (DAL).
    - `EnergyRelatedInventory` is not read (XOM).
    - Costco's cost of debt is its old coupon, 2.35%, below the risk-free rate.
    - Wells Fargo appears as a Caterpillar peer.
    - Risk titles can still be cut short ("Ability to maintain oil").
    - "No approved Stage 5 peer comparison" is printed although a peer set exists.
    - A re-run of Stage 6 keeps sections already accepted, so earlier wording stays until a new run or a manual
      redraft.

## Templates for the owner to decide (described, not built)

- **Airline.** Capacity (ASM) growth × TRASM; fuel = gallons per ASM × price; CASM-ex × ASM; other businesses
  (refinery, loyalty) apart. Inputs: the operating statistics table, which is mostly read already, and the
  adjusted reconciliation, which is not. *Smallest step, since the statistics are there.*
- **Industrial with a captive finance arm.** Segment sales checked against orders and backlog; segment margins;
  the finance arm forecast on its receivables and valued on book, its debt and interest kept out of the
  industrial bridge. Inputs: segment tables and the supplemental consolidating data. *Fixes a wrong number,
  not only a missing one.*
- **Oil and gas.** Production by product × realised price on a stated deck; unit costs per barrel; refining and
  chemicals on margin per unit; capital spending against depletion. Inputs: the operating statistics in the
  release, and a price deck the analyst types or a free public futures curve.
- **Pharma.** Product sales with patent-expiry and launch dates, adjusted EPS, a pipeline value weighted by
  probability. *Largest; needs the most analyst input.*

Recommended order: gap 1 first, because it affects every industry. Then captive finance, airlines, oil and gas,
pharma.

## Regression check: ADBE, CRWD, JPM, COST

Each was run through Stages 1 to 5 on `0f04e2b` (the commit under all of these fixes) and on this branch, with
the same database copy and the same day's prices.

| Company | What changed | Why |
|---|---|---|
| ADBE | Forecast unchanged. DCF base $449.43 → $447.80. Starting multiple 12.1x (the DCF's own) → 20.4x (own history); proposed target $442 → $613 | The first pass now sees the price and risk-free rate it proposes: cost of debt on 5.07%, not the default 4.5%. The multiple follows the documented source order. See gap 5 |
| CRWD | Forecast unchanged. Target none → $150.83 | A multiple is now found: 16.5x EV/NTM revenue from its own history |
| JPM | Forecast unchanged after the fix below. P/TBV 2.7x → 2.9x; target $390 → $418 | The justified multiple now uses the cost of equity shown on the page, not the default rates. **One real regression was found here**: short-term borrowings had been read as all of the bank's debt. Fixed (`ccf672c`) |
| COST | Debt $3.9bn → $6.2bn; net income −0.3% to −0.4%; DCF base $274.80 → $272.43. Proposed multiple 13.0x → 50.9x P/E; target $290 → $1,116 | The current portion of debt was left out before. Receivables are now read. The multiple: see gap 5 |

ADBE and COST stay blocked at Stage 5 until the analyst decides on the multiple, before and after.

## Fixed in this session (each with tests)

| Commit | Fix |
|---|---|
| `b681b8a` | The three failures above. Also: total debt includes its current part; price-set revenue is a step, not a trend |
| `668745e` | Bull and bear cases that differ in level; payouts the company can pay; peers matched by full name |
| `476a347` | Default buybacks held to free cash flow; two merge fixes |
| `ce0991f` | Stage 5's starting multiple reads the price, bridge and peers proposed in the same pass; peer debt from its parts |
| `34c28d4` | Stage 5's cost of debt and options use the rate and price proposed in the same pass; affiliates not counted twice |
| `a3f40ac` | Report text: units, growth compared within one year, guided growth as a percentage, our own wording not tagged as fact |
| `ccf672c` | A bank's short-term borrowings are not its total debt |
| `5bf20e9` | `docs/industry-nuances.md`: airlines, industrials, integrated oil, large pharma, cyclicals |
