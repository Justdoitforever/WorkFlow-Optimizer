# Industrials dress rehearsal: Caterpillar and Eaton, 2027-01-02

Status: **complete**. Caterpillar (CAT, machinery with a finance arm) and Eaton (ETN, electrical equipment)
each went through all six stages on a copy of the database and are approved. The rehearsal found three
defects in the new industrials code, all fixed and tested the same day, and one misleading note.

**The result in one paragraph.** The workflow recognises both as industrials, separates Caterpillar's
finance arm, keeps a lender out of its peers, reads its backlog, and says plainly what it could not read
for Eaton. The forecasts are still not what a broker would publish. Growth beyond the year in progress is
a rule (the through-cycle rate plus half of this year's move), not a build from orders, end markets and
price. Margins are company-wide, not by segment. The valuation multiple is applied to forward earnings,
not to mid-cycle earnings. These are the first three gaps below.

There is **no Street benchmark**: the database copy holds uploaded broker notes for Adobe and Nvidia only,
none for Caterpillar or Eaton, so nothing here is compared with consensus.

## Method

- **Where it ran.** This worktree, a copy of the database (`scripts/copy_db.py`), a test server on port
  8061 at commit `583bbae` (later restarted with the fixes below). Nothing was created on the live site.
- **How the stages were driven.** Caterpillar's Stages 1 to 4 were clicked through in the browser: new run
  from the run box, Run all, "Accept all shown" after ticking the review box, Approve stage. From Stage 5
  on, and for all of Eaton, the stages were driven by script through the services those buttons call
  (`run_all.run`, `decide_proposals`, `approve_stage`, `valuation.compute`): the browser pane was too slow
  and unreliable on these pages with the app window in the background (screenshots timed out, one click
  in three did not land). Eaton was not clicked through by hand.
- **Not checked on screen.** Caterpillar's Stage 4 page was read in the browser (notes, model guide,
  sliders). The finished Stage 5 and Stage 6 pages of both runs were not: the pane stopped switching
  tabs. What is reported for those stages comes from the stored stage outputs and the exported files.
- **Runs** in the copy: CAT `run_d480a599f1e24314` (buy-side memo, the copy's last framing), ETN
  `run_a8de24237e3c43d6` (sell-side report).
- **Analyst inputs**, each recorded with its source: terminal growth 2.5%; a written reason for the target
  multiple (the company's own trading history, as proposed); overrides with reasons for "terminal value
  above 75%" and "exit multiple on its default" (both), and "target more than 25% from the DCF" (Eaton);
  a position size for Caterpillar's memo ("no position").
- **Time** per stage, Run all only: CAT 169 s, 317 s, 166 s, 38 s, 5 s for Stages 2 to 6, with the browser
  polling and the earnings-call scoring running in the same server; ETN 46 s, 33 s, 12 s, 39 s, about 10 s,
  by script with nothing else running. Caterpillar's Stage 3 at 317 s is far over the 60 s target set in
  the cyclicals rehearsal; not investigated here.
- **Exports:** `C:\Users\rz648\WorkFlow-Optimizer-exports\industrials-rehearsal\`, a folder per company
  with the Excel model and the report as Markdown and PDF.

## What came out

| | Caterpillar | Eaton |
|---|---|---|
| Industry module | industrials (SIC 3531) | industrials (SIC 3590) |
| Share price, 2026-12-31 | $567.74 | $324.49 |
| Target, rating | $441.93 (-22%), Avoid | $421.18 (+30%), Buy |
| Method | 9.3x EV/EBITDA on forward EBITDA, finance arm apart | 26.8x P/E on forward GAAP EPS |
| DCF cross-check (perpetuity / exit) | $393 / $413 | $185 / $171 |
| Bear / base / bull | $251 / $442 / $631 | $199 / $421 / $557 |
| Revenue FY2025, $m | 67,589 | 27,448 |
| Base-case growth FY2026E to FY2030E | 21.0%, 12.0%, 7.5%, 5.3%, 4.1% | 22.2%, 13.2%, 8.3%, 5.7%, 4.1% |
| Operating margin FY2025, FY2026E, FY2027E | 16.5%, 18.7%, 19.1% | not reported, 17.5%, 17.6% |
| Backlog in Stage 3 | $30,100m at FY2025 (45% of revenue), 50% due in 12 months | none (69% due in 12 months, no amount) |
| Book-to-bill FY2025 (implied) | 1.22 | not available |
| Finance arm | debt $32,617m apart from $10,713m; valued at $7,476m | none |

FY2026 growth comes from the three quarters already reported (both companies grew about 21% to 22% over
the same quarters a year earlier), not from a forecast rule.

## Findings by stage

**Stage 1.** Both companies were found on SEC EDGAR and the brief pre-filled. Nothing to report.

**Stage 2.** Both map to the industrials module. Caterpillar's peers: Deere, Cummins, Wabtec and CNH are
used; Greenbrier (1/27 of the size), Wells Fargo and Hitachi Construction (over-the-counter only) are shown
as context. **Wells Fargo is excluded because it is a lender** (the new rule), with the reason given.
Six named competitors without SEC data (Komatsu, Epiroc and others) are listed as left out. Eaton's peers:
Emerson, Rockwell, Hubbell, Vertiv; one tiny company as context. The pack's KPIs for both are organic
growth, backlog, book-to-bill and segment margin.

**Stage 3.**
- Caterpillar: the finance arm's debt, interest, revenue, profit and assets, and the rest of the company's
  debt and interest, arrive as proposals from the annual report's tagged data. They are "not confirmed by
  SEC" in the review list because company facts hold consolidated values only; that is true and the card
  says so. The same finance-arm card appears three times in the attention list (one per year read), which
  reads as a duplicate.
- Caterpillar's backlog (the remaining performance obligation, labelled "RPO") comes in through the gap
  audit with its history, and the share due within twelve months (50%) from the annual report.
- Eaton: the share due within twelve months is read (69%), but **no backlog amount**. Eaton stopped tagging
  the amount after March 2024 (checked in SEC company facts), so Stage 3 holds no base-year figure. The
  amount is in the text of the annual report, which is not read.
- Eaton prints no operating income line, so Stage 4 builds costs from one margin.
- A flag on Eaton: 2021 growth includes an acquisition and that year's annual report was not read.

**Stage 4.**
- The notes state the growth rule, the finance arm ("interest below operating income is charged on the
  rest only, $502m; the arm's $1,359m is an operating cost") and the order book ("RPO 30,100 at FY2025,
  book-to-bill 1.23 ... offered as an alternative in the Revenue build panel, not the default").
- For Eaton the notes say "Backlog: no line with a base-year figure in Stage 3" and nothing is invented:
  no orders, no book-to-bill, no exhibit, no Excel sheet.
- **Misleading note, fixed:** beside that, the model-guide note said "Stage 3 has what it needs". It now
  says the build runs on what Stage 3 holds and names what is not there.
- The KPI inventory says of Caterpillar's RPO "not an operating driver the builds use", while the order
  book built from it is offered two lines below. The two sentences disagree; not fixed.
- Book-to-bill is 1.23 in the Stage 4 note (orders against the segment's revenue) and 1.22 on the
  exhibit and the Excel sheet (against company revenue). Both are right; the report shows one.
- The year after the year in progress is +12.0% (Caterpillar) and +13.2% (Eaton): the through-cycle rate
  plus half of this year's move above it. That is the rule the back-test chose, not a view on orders.
- The downside case takes 31 points off Caterpillar's growth in FY2027 (-18.6%), from its own record.
- Guidance: none read for either (Caterpillar's release gives none the reader could date; Eaton's table
  was found but its period could not be read).

**Stage 5.** Three defects, all in the finance-arm code added in `906f555`, all fixed:
1. **Net debt could be set to zero.** When the latest 10-Q gave a newer cash figure but no debt total, the
   bridge split "0" between the finance arm and the rest and wrote debt of 0. It now splits the Stage 4
   base-year debt, and writes nothing if there is no debt figure at all. After the fix: debt outside the
   arm $8,953m, the arm's $27,257m listed and not subtracted.
2. **No cost of debt was proposed** ("the approved history has no interest expense"), although the split
   holds the product business's interest and debt. It is now read from them: cover 22x, 5.61%.
3. **The cost-of-debt check compared with 1.4%**, the product business's interest over all debt. It now
   compares with that interest over the debt it is paid on (4.7%) and passes.

Also: Caterpillar's finance arm is valued at 10x profit after tax because the filing tags its assets but
not its book value. Eaton's target is 135% above its DCF, so the target rests entirely on the P/E its
shares have traded at. Pension is in Eaton's bridge ($623m); Caterpillar's bridge lists none.

**Stage 6.**
- Both reports carry the two new exhibits where the data exists (Caterpillar) and leave them out where it
  does not (Eaton), and Eaton's text says so: "Not in the filings read, and so not in these estimates:
  backlog and restructuring charges."
- Caterpillar's report has the finance-arm paragraph in the valuation section. It does **not** have the
  orders-and-backlog paragraph: that text is in the estimates section, which the buy-side memo does not
  have. The exhibits are there without the sentence that explains them.
- The Excel model for Caterpillar has the "Order book" sheet with live formulas and forecast revenue
  linked to the income statement sheet; Eaton's workbook has no such sheet.
- Eaton's KPI table shows "Customers 6,535" as a reported KPI, which looks like a misread; not traced.
- Wording: "Not shown for lack of data: orders, backlog and book-to-bill and operating margin and
  incremental margin" runs two exhibit names together.

## Where it falls short of a broker model, ranked

1. **The second forecast year is a momentum rule.** A broker builds it from orders, backlog, dealer
   inventory and end-market views. Here it is half of this year's move. Caterpillar's backlog rose from
   $30.1bn to $49.4bn in the nine months after the base year (SEC company facts), which Stage 3 holds by
   quarter and Stage 4 does not use: the order-book block reads fiscal year ends only.
2. **The multiple is applied to forward earnings, not mid-cycle earnings.** The method text says
   "applied to mid-cycle rather than peak or trough EBITDA", but the target uses the twelve months after
   the target date, in a model that has just grown 21% and 12%. No mid-cycle figure is computed.
3. **No segment margins, no price against cost.** Caterpillar's segment profit is in the filings;
   the model has one company margin. Its price realization is in Stage 3 as a KPI and is not used.
4. **Orders are implied, and only from the tagged obligation.** Neither company's own order or backlog
   figure from the earnings release is read. For Eaton that leaves nothing.
5. **The finance arm's value and debt are approximations.** Ten times profit where no book value is tagged;
   debt split at the base-year share of a model debt line ($36.2bn) that is smaller than the tagged total
   ($43.3bn), so the rest of the company shows $8,953m against $10,713m tagged.
6. **Working capital is the general days-based build.** Customer advances are not separate. Restructuring
   is not separated unless tagged (it was not for either).
7. **Volume, price and currency by segment** are not read (an MD&A table, not tagged).
8. **Guidance was not read** for either company.
9. **Eaton has no operating income in its history**, so no margin history, no incremental margin and a
   one-margin cost build.
10. **The buy-side memo lacks the orders paragraph**, and the KPI note contradicts the order-book note.
11. **Speed.** Caterpillar's Stage 3 took over five minutes in the browser session.

Honeywell, which is splitting itself up, was not rehearsed; a company changing its perimeter is the case
most likely to break the growth rule, as the back-test's one wrong Emerson year showed.
