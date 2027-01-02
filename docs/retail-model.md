# Retail forecast template: how it works and what the back-test showed

**Verdict.** The template does not forecast better than the general model often enough to be the default, so it is
**off for every retailer and used on request** ("use the retail template" under Add inputs in Stage 4). Of ten
retailers tested it was closer on profit for one, Costco, and two other warehouse clubs, scored afterwards to check
that, did not repeat it. What it adds is the explanation: comparable sales, new stores, the 53rd week, membership
income and cost leverage as separate lines, with cases and sliders on each. The store figures of Stage 3 and their
exhibits are there for every retailer, whichever model is used.

Code: `erw.engine.retail_model`, `erw.engine.fiscal_calendar`, `erw.ingest.store_data`,
`erw.services.store_history`, `erw.export.retail_sheets`, `erw.exhibits.retail`. Constants and wordings: the
`retail` module of `industry_library.json` (`store_model`, `store_tables`).

## What it computes

1. **Sales, on 52-week years.** Last year's sales × (1 + comparable sales + growth from new stores and the rest).
   - By segment when segment sales add up to net sales and most of them have comparable sales.
   - Else stores × productivity when the store count grows at least 1% a year.
   - Else comparable sales plus one rate for everything else.
   - Online orders are inside comparable sales where the company counts them, and are never added again.
2. **The 53rd week.** The closing rule is inferred from the reported year ends. Long years, past and ahead, show
   the extra week on its own line: the company's own figure when it gives one, else one week in 52.
3. **Other income** (membership, credit, advertising or the income statement's own total): its own growth rate and
   no cost of goods, so a larger share lifts gross margin.
4. **Gross margin and operating costs** move from the latest level towards the company's five-year median, 30% of
   the distance each year. Costs also carry leverage: 35% is taken as fixed, so comparable sales under 3% raise
   the cost ratio. Both numbers are library assumptions, shown as such, and can be changed per run.
5. **Cash and balance sheet.** Inventory and payables in days; capital spending split by purpose where disclosed;
   buybacks paid out of free cash flow after the dividend.
6. **Leases.** Rent stays inside EBITDA, so operating lease liabilities are not debt and not in enterprise value.
   Leverage with leases added is shown beside it. The basis is stated on the page, in the workbook and in the
   report.

Comparable sales close half the distance each year to the company's own five-year median, held between 1% and 5%.
Cases move comparable sales by the company's own past swings and the operating margin by its own.

**Left out, with the reason shown:** anything the filings do not disclose (traffic, ticket, store count, capital
spending by purpose). Markdowns, shrink and freight are never modelled apart: filings give no figures for them.
Retailers that sell mostly online report no comparable sales and stay on the general model.

## Back-test

Cut-offs at 31 December of 2019 to 2024. Both models see only what was filed by the date, annual reports and
releases included, and both use the reported quarters of a year in progress. Each cell is the median absolute
error, **general → template**, in % (operating margin in points), one, two and three years ahead. There are at
most six dates per company, overlapping, and they include the pandemic: small differences mean nothing.

### Development companies (template forced on for all, to compare)

| Company | Revenue 1 / 2 / 3 y | Operating margin | Net income | Diluted EPS |
|---|---|---|---|---|
| COST | 0.9→0.9 / 3.5→3.9 / 4.4→2.2 | 0.1→0.1 / 0.3→0.1 / 0.4→0.2 | 2.7→2.7 / 11.3→9.0 / 6.8→7.3 | 2.7→2.7 / 11.2→8.8 / 7.5→6.7 |
| WMT | 0.2→0.2 / 1.6→1.4 / 1.0→1.9 | 0.1→0.1 / 0.4→0.1 / 0.3→0.2 | 19.7→19.7 / 5.8→8.6 / 10.9→2.6 | 19.5→19.1 / 6.5→10.4 / 11.6→4.9 |
| TGT | 0.9→0.9 / 4.7→6.7 / 10.2→13.2 | 0.2→0.2 / 1.9→1.7 / 2.1→2.2 | 6.5→6.5 / 27.2→33.6 / 80.7→70.5 | 5.5→5.5 / 17.2→39.4 / 42.0→43.9 (3, 3, 2 dates) |
| HD | 1.9→1.5 / 8.6→8.4 / 15.9→17.8 | 0.2→0.2 / 1.0→0.7 / 1.2→1.0 | 2.6→2.7 / 10.0→9.8 / 29.4→26.8 | 2.1→2.0 / 11.3→12.4 / 32.4→28.5 |
| DG | 0.8→0.8 / 5.4→4.2 / 7.9→5.1 | 0.3→0.3 / 1.6→2.0 / 2.3→2.3 | 4.2→4.2 / 31.2→33.7 / 48.4→45.0 | 3.7→3.9 / 29.9→34.1 / 43.3→38.1 |
| TJX | 1.8→1.8 / 3.8→2.7 / 2.7→0.2 | not scored | 9.5→12.3 / 34.7→37.4 / 28.3→34.1 | 5.2→7.9 / 37.4→40.7 / 23.5→29.5 (3, 3, 2 dates) |
| **All six** | 0.8→1.0 / 3.8→4.4 / 7.9→4.6 | 0.1→0.1 / 0.6→0.6 / 1.0→1.0 | 4.7→5.3 / 13.2→16.3 / 29.4→26.8 | 4.6→4.5 / 11.9→15.9 / 24.3→25.1 |

### Companies scored after the model's settings were frozen

| Company | Revenue 1 / 2 / 3 y | Operating margin | Net income | Diluted EPS |
|---|---|---|---|---|
| LOW | 1.2→1.2 / 11.5→9.2 / 19.0→16.6 | 0.1→0.2 / 2.1→3.1 / 1.4→2.1 | 4.0→4.0 / 11.2→20.0 / 11.2→21.7 | 1.5→1.5 / 2.6→11.9 / - (1, 1, 0 dates) |
| BJ | 0.9→0.9 / 8.0→6.9 / 7.6→9.5 | 0.1→0.1 / 0.1→0.5 / 0.2→0.7 | 4.3→4.3 / 11.4→6.6 / 3.0→22.8 | 5.8→5.8 / 5.3→7.3 / - (1, 1, 0 dates) |
| PSMT | 3.6→3.4 / 4.4→4.1 / 10.5→12.1 | 0.3→0.1 / 0.2→0.3 / 0.4→0.4 | 8.7→6.0 / 4.5→5.0 / 11.4→14.0 | 10.1→7.7 / 6.2→6.8 / 13.3→14.7 |

LOW and KSS were the two hold-outs. BJ and PSMT were added at the end to test the first default rule (on for
warehouse clubs), which failed and was dropped. KSS gave one usable date (comparable sales were disclosed in
usable form for one cut-off): it says nothing.

### What follows from it

- **The general model moved during this work.** Commit `08b1db1` made its margin start at the latest level and move
  to the average, and that alone took most of the lead the template had shown. Before it, net income errors at
  two and three years were 14.7 and 18.6% for Costco and 9.7 and 8.4% for Walmart. The tables above are after it.
- **Costco: closer.** Net income and EPS were closer two years ahead on 5 of 6 dates.
- **Walmart: no.** Revenue three years ahead was further off on all 5 dates and the operating margin closer on only
  1 of 5, so the better EPS there does not come from the operating forecast.
- **Warehouse clubs: no.** BJ's margins were further off two years ahead on 4 of 6 dates, PriceSmart's were no
  closer. The Costco result is one company's.
- **Lowe's: revenue better, profit worse.** Its margin was rising over these years, and a pull towards a
  five-year median holds it down. The same would happen to any retailer in a turnaround.
- **Cost leverage did not improve accuracy.** With the fixed share at 0 or 35% the errors were the same within
  noise. It is kept because it explains the margin and the analyst can test it.
- **The first year is nearly the same in both.** It comes from the quarters already reported.

Two reading fixes were made after the first scores, neither a setting: Costco's warehouse count and floor space are in
sentences, and clubs say "comparable club sales". BJ's and PriceSmart could not be scored before the second.

### Why Walmart used to show no EPS error

It was not accuracy: EPS was not scored at all. Walmart split 3 for 1 in February 2024, and the back-test skipped EPS
whenever the share basis changed inside the years compared. A confirmed split after the cut-off now puts the
forecast on the new share count. Walmart's EPS error is about 19% in year 1. Its operating
margin is within 0.1 points, so nearly all of that comes from below operating income (for example $2.4bn of losses on
repaying debt in the year to January 2022), which neither model forecasts.

## Where it is still simpler than a broker's model

- Traffic × ticket is shown in history where disclosed, but comparable sales is one driver, not two.
- Gross margin has no separate markdown, shrink, freight or mix-by-category lines.
- New stores use one productivity figure: no opening dates, no relocation or closure economics.
- Quarters are not modelled: the holiday quarter matters only through the quarters already reported.
- Advertising and marketplace income is its own line only where the company puts a figure on it each year.
