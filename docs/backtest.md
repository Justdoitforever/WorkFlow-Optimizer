# Forecast back-test

What would the workbench have forecast on a past date, and how far off was it? `erw.services.backtest`
answers that without any old forecast on file.

```powershell
uv run python scripts/backtest.py PGR XOM MSFT --as-of 2022-12-31 --as-of 2023-12-31
```

It reads SEC EDGAR company facts only, creates no run and changes nothing in the database. The report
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
- Diluted EPS when a split or other change of share basis falls inside the years compared.
- The reference when the year before the base year is not in the facts: none is invented.

## What it does not show

- **The analyst.** Every proposal is accepted unreviewed, so this scores the agent's defaults.
- **Anything but XBRL.** Uploaded documents, earnings releases, broker estimates, share prices and the
  company's own statement layout are not read: no filing date can be put on them here. A build that needs
  a figure from them (production, rate base, assets under management, an insurer's total investments)
  does not start, so those builds are **not tested** by this back-test yet.
- **Hindsight in the rules.** The industry library and the forecast rules are today's.
- **The price target.** Valuation is not back-tested: that needs prices as of the date and after it.
- **The industry then.** The SIC code is the one SEC shows today.
- In a year already in progress at the cut-off the workbench also used the reported quarters and the
  reference did not, which favours the workbench at one year ahead.

## What changed since the first run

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
