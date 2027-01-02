# The current year's profit from the reported quarters

`src/erw/engine/year_in_progress.py`, for a company on the general model. Banks and software companies have
their own rules and are not changed by it.

**What it does.** When quarters of the first forecast year are reported, the year is those quarters plus an
estimate for the rest, for margins, interest and other items, tax, net income, shares and EPS. Before, only
revenue was; the rest was an annual average over the whole year, and the quarters to come absorbed the gap.

## The rule for a quarter still to come

- **Margin** = the median of the latest four quarters with the season taken out, plus that quarter's season.
  The season is the quarter's distance from its year's margin in both of the last two years: the smaller of
  the two, or zero if they disagree in sign. With one full year of quarters: half of that year's distance.
- **Interest and other items, minority interests**: the median of the latest four quarters. **Tax**: the median
  rate. **Shares**: the latest quarter's diluted count.
- **Company guidance** sets the margin or tax rate only when it is stated on the GAAP basis. Guidance on
  another basis, or whose basis is not stated, is shown beside ours and flagged, never used.
- **A one-off** stays in the year, because it was reported, and is not repeated. The quarter is named. The
  figures cannot say whether it was a one-off or a change in the business, and the text says that.
- **A line whose quarters are not all reported** keeps the annual default and is listed with the reason.

The rule was chosen on SEC history against the annual average, the latest quarter, the year to date, and last
year's quarter plus this year's change. The last one, the obvious choice, was among the least accurate.

## In the app

Stage 4, current year: each line so far, the rest, the basis used, a switch, and the margin and EPS the
forecast leaves for the quarters to come beside the company's range and guidance. That check also runs when
the switch is off. Editing a driver's first year in the grid keeps the edit. In the model the step from
operating income to net income that the drivers do not cover is the line "Other income (expense) and minority
interests, pre-tax": first year only.

## Back-test (2027-01-01)

40 companies at seven dates from the end of 2021 to the end of 2024, same companies and dates before and after.
Median absolute error, general-model forecasts made part-way through a year. "Not used" are the companies the
rule was not chosen on.

| | Before | After | Not used: before | after |
|---|---|---|---|---|
| Year 1 operating margin (points) | 1.98 | 1.16 | 1.60 | 0.99 |
| Year 1 net income | 23.3% | 15.4% | 21.7% | 17.7% |
| Year 1 diluted EPS | 23.5% | 14.9% | 20.5% | 17.6% |
| Year 2 operating margin (points) | 3.27 | 3.27 | 2.35 | 2.35 |
| Year 2 net income | 33.0% | 32.9% | 28.7% | 29.2% |
| Year 2 diluted EPS | 32.1% | 33.6% | 30.4% | 34.1% |

Both runs are on commit `2ba5989` with and without this change, so the table is this change alone. Together with
`1b2faeb` (companies with no operating income line), which landed in between, the medians against the same
"before" are: year 1 margin 1.14 points, EPS 13.6%; year 2 margin 2.92 points, EPS 29.5%. The gain in year 2
comes from that commit, not from this one.

- **Year 1 is better, not solved.** Of the forecasts that moved, about two thirds got closer (EPS: 76 of 112).
  A median EPS error of 15% is still large.
- **Year 2 does not improve, and its EPS is slightly worse.** Year 2 still starts from the annual defaults. Its
  share count is closer (error 2.1% to 1.7%), but the old share error had hidden part of the profit error.
- **It gets worse when the last quarters are a peak or a trough**: XOM in mid-2023 (EPS error 36% to 63%), LUV
  at the end of 2024 (33% to 150%, on a small profit).
- Retailers' year 1 margin error halved (0.40 to 0.20 points), but their median EPS error went from 14.5% to
  19.5% on only 21 forecasts, although 9 of the 14 that moved got closer.
- Reading a fourth quarter across a change of revenue tag (needed for Costco) changed two other forecasts, both
  Union Pacific, and both got slightly worse.

## Not covered

- A step between year 1 and year 2 when the current year is far from the annual average (Target: $11.30, then
  $9.70). Later years' margins are a separate piece of work.
- Software companies: their costs do not follow the reported quarters either.
- The back-test sees no guidance, earnings releases or analyst edits.
