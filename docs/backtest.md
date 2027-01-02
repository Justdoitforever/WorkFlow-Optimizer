# Forecast back-test

What would the workbench have forecast on a past date, and how far off was it? `erw.services.backtest`
answers that without any old forecast on file.

```powershell
uv run python scripts/backtest.py PGR XOM MSFT --as-of 2022-12-31 --as-of 2023-12-31
```

It reads SEC EDGAR only (company facts, and for retailers the annual reports and year-end releases filed by
the date), creates no run and changes nothing in the database. The report
(Markdown) and the full results (JSON) go to `data/backtests/`, or to `--out`.

## How it works

1. **The facts as of the date.** Every XBRL fact in SEC company facts carries the date its filing was
   filed. `as_of` keeps the rows filed on or before the cut-off; of those the latest filing wins, as it
   would have then. A restatement filed later is not seen. A row without a filing date is dropped.
2. **The forecast.** The Stage 3 SEC reader and the Stage 4 agents (forecast defaults, then the revenue
   build) run on that view as they do in a run, and every proposal is accepted. Upside and downside are
   sized from the company's own history as of the date.
3. **The score.** The base case is compared with each later fiscal year as the company first filed it:
   revenue, operating income, operating margin, net income, diluted EPS. For revenue and operating income
   the report also says whether the reported figure fell between downside and upside.
4. **The reference.** Beside every error stands the error of the simplest forecast there is: last year's
   revenue growth and operating margin, held. A build earns its place by being closer than that.

A run is void (`LookAhead`) if any figure filed after the cut-off reaches the forecast; a test changes
every later figure and asserts the forecast does not move.

## What is not scored, and why it says so

- Nothing filed by the date, no base year, or no later year reported: no score, with the reason.
- A company EDGAR could not be read for: listed as not read, nothing scored.
- Diluted EPS when a split or an unexplained change of share count falls between the base year's report and the
  cut-off, or an unexplained one inside the years compared. A confirmed split after the cut-off is not a reason:
  the forecast is put on the new share count (Walmart, 3 for 1 in 2024, used to show no EPS error because of it).
- The reference when the year before the base year is not in the facts: none is invented.

## What it does not show

- **The analyst.** Every proposal is accepted unreviewed, so this scores the agent's defaults.
- **Anything but XBRL, except store figures.** For a retailer, comparable sales, store counts and membership
  income are read from the annual reports and releases filed by the cut-off; a document filed later stops the
  run with an error (`LookAhead`). Uploaded documents, other earnings releases, broker estimates, share prices and the
  company's own statement layout are not read: no filing date can be put on them here. A build that needs
  a figure from them (production, rate base, assets under management, an insurer's total investments)
  does not start, so those builds are **not tested** by this back-test yet.
- **Hindsight in the rules.** The industry library and the forecast rules are today's.
- **The price target.** Valuation is not back-tested: that needs prices as of the date and after it.
- **The industry then.** The SIC code is the one SEC shows today.
- In a year already in progress at the cut-off the workbench also used the reported quarters and the
  reference did not, which favours the workbench at one year ahead.

## What changed since the first run

- 2027-01-02: the retail template was scored against the general model on ten retailers and stays off by default;
  results by company in `retail-model.md`.
  EPS is scored through confirmed splits after the cut-off.
- 2027-01-01: the current year's profit follows the reported quarters. Year 1 operating margin, net income
  and EPS are closer; year 2 is not. Before and after on 40 companies: `year-in-progress.md`.

## First run (2026-12-31)

24 large companies across 15 industries, as of the end of 2021, 2022 and 2023: 72 forecasts, all scored.
The full report is `backtest-results-2026-12-31.md` beside this file; keep it as the baseline a change to
the forecast rules is compared with.

| Year ahead | Revenue: median abs. error | Reference | Workbench closer | Operating income error | Reported revenue inside downside..upside |
|---|---|---|---|---|---|
| 1 | 2.4% | 8.7% | 80% of 69 | 10.7% | 52% |
| 2 | 9.2% | 19.7% | 75% of 69 | 20.0% | 52% |
| 3 | 13.8% | 28.5% | 75% of 69 | 28.2% | 52% |
| 4 | 15.6% | 34.3% | 73% of 48 | 32.8% | 57% |
| 5 | 20.8% | 39.7% | 68% of 25 | 39.7% | 42% |

What it shows, and what to make of it:

- **Revenue beats the reference in every year**, but year 1 is flattered: 64 of the 72 forecasts had
  quarters of the first year already reported at the cut-off. Read year 2 onwards as the real test.
- **Profit is far weaker than revenue.** Net income is off by a median 22% one year ahead and over 30%
  from year 2; the operating margin is no better than holding last year's (2.3 against 2.5 points in
  year 1, worse than the reference by year 4). Margins are where the general model needs work.
- **The cases are too narrow.** If downside and upside were a fair range, the reported figure would fall
  inside it most of the time. It does about half the time for revenue and 37% for operating income one
  year ahead.
- **Weakest industries** (3 to 6 forecasts each, so read as cases, not as statistics): semiconductors
  (revenue 54% too low three years out), oil and gas (55% off), pharma (44%, and over 100% from year 4:
  a pandemic product's sales were carried forward), airlines (51%). Software, retail, staples and
  industrials stay within about 10% for three years.
- **A fault found by the run:** the "average balance x yield" build stopped the whole model for the two
  banks and the asset manager ("yield" is a word the formula parser reserved). Fixed with this change.
- **Not tested by this run:** the bank template and all six industry builds. They need lines or
  figures that are not XBRL facts, so the banks ran on the general model's balance build (revenue 22% off
  one year ahead, worse than the reference) and the insurers on a general build, not premiums and float.
- Diluted EPS was left unscored for 7 companies whose share basis changed or may have changed.

## Found by a wider run (50 companies, six year-end dates, 2027-01-01)

- **Gross profit without operating income.** A company that files gross profit and no operating income
  (integrated oil companies file cost of purchases, and no total of production, exploration and other
  operating costs) was modelled as gross margin less the few cost lines it does file, which left most
  operating costs out: net income came out at two to five times what was reported, in every year. Such a
  company is now built from one margin on revenue (the pre-tax margin where no operating margin exists),
  with no interest added on top, and the forecast agent says so (`history.NO_OPERATING_INCOME`). Median
  net income error two years ahead fell from 33.4% to 30.1% on the 300 forecasts.
- Result cells now keep the downside and upside beside the forecast, and the operating margin and net
  income also say whether the reported figure fell inside them.

## Cases against what was reported (2027-01-02)

A case is a scenario built from named risks, each with a stated probability (a quarter by default, the
rule of thumb analysts use: half for the base case, a quarter each for upside and downside). So about one
reported figure in four should come in below the downside and one in four above the upside. On the 300
forecasts (50 companies, year-ends 2018 to 2023), share of reported figures below the downside / above
the upside:

| | 1 year ahead | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|
| Revenue, before | 19% / 33% | 16% / 36% | 17% / 39% | 17% / 42% | 11% / 48% |
| Revenue, now | 19% / 25% | 16% / 27% | 17% / 32% | 17% / 38% | 11% / 43% |
| Operating margin, before | 28% / 28% | 25% / 31% | 25% / 36% | 31% / 42% | 34% / 43% |
| Operating margin, now | 25% / 18% | 24% / 22% | 24% / 28% | 31% / 31% | 34% / 28% |
| Operating income, before | 22% / 26% | 18% / 31% | 16% / 36% | 20% / 39% | 20% / 46% |
| Operating income, now | 22% / 20% | 19% / 22% | 17% / 25% | 18% / 28% | 20% / 29% |

Two defects in the upside, both fixed in `erw.engine.shocks`:

- **The upside was held at the downside's size.** It is now sized on its own evidence, the best quarter
  of the company's record, as the downside is on the worst. An upside also no longer needs the downside
  to have a size.
- **A margin gain faded away like a bad year recovers.** On the same 50 companies, after the worst
  quarter of a company's yearly operating-margin moves the median company had regained 42% one year
  later, 45% after two, 85% after three and 96% after four. After the best quarter it had given back 5%
  one year later and nothing by the fourth. So a risk the library marks as recovering still fades in the
  downside, and is kept in the upside (`shocks.recovers`).

One guard came with it. Sized on its own record, an upside could take a single old growth rate as its
size (one year of +50% among four). A growth upside is now sized only when the record has at least four
yearly changes in growth, and then on the smaller of the best growth levels and the best pick-ups; with
fewer, the record sizes none and the industry's range, or the plain spread, stands.

Left as it is, with the reason:

- **Revenue still comes in above the upside too often three to five years out** (32 to 43%). That is
  the base case, not the upside: growth fades to 3%, and 2018 to 2025 had an inflation surge that lifted
  nominal revenue. One period is not enough to raise the fade.
- **The downside margin is a little narrow four and five years out** (31 and 34% below it). The
  recovery it assumes is what the median company did; a quarter of them regained nothing.

## The margin after the year in progress (2027-01-02)

The first forecast year follows the quarters already reported (`docs/year-in-progress.md`). The years
after it used the three-period average, flat, so the margin could jump between the first and second year.
The margin the model is built on (gross margin, or the operating margin where no gross profit is
reported) now starts at the latest reported level and moves in equal steps to that average, reached in
the final year (`forecast.margin_path`).

This removes the jump; it is **not an accuracy gain**. Median error on the 300 forecasts, flat average
against the new path: operating margin 1.1 / 3.4 / 4.1 / 4.7 / 3.8 points against 1.0 / 3.2 / 3.8 / 4.7 /
3.8; operating income 7.0 / 24.6 / 26.8 / 30.0 / 30.7% against 6.2 / 24.2 / 27.8 / 31.2 / 30.7%. A third
rule (keep a margin above its average, recover one below it over four years) was no better. From the
second year on, no margin rule tried so far beats another by more than noise: the error there is the
company's, not the rule's, which is what the cases are for.

## The track record in the app (an internal check)

`scripts/backtest.py … --track-record` saves the run as `src/erw/engine/track_record.json`: per industry
of the library and for all together, by years ahead, the typical (median) miss, the miss one forecast in
four exceeded, and the number of forecasts behind each. The Stage 4 reasonableness panel shows it beside
the run's own downside and upside, and flags revenue or operating-margin cases that span less, either
side of base, than the typical miss (with a quarter each, about half of outcomes should fall between the
cases; cases narrower than the typical miss would leave more than half outside).

It is a check for the analyst, not research output. Analysts publish scenarios with probabilities and
are judged on their track record; they do not print an error band beside a forecast. So the record
changes no number, and neither the table, the flag nor the note written against it goes into the report
or the Excel model. An industry with fewer than 20 forecasts at a distance uses all industries together
and says so; with no record, or one that cannot be read, nothing is shown or flagged and the panel says
why. It measures the agent's unreviewed proposals on large companies over one period, so it is a loose
guide for a reviewed model or an unusual company: the flag asks for a reason, it does not force wider
cases.
