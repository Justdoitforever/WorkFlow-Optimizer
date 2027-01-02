# Industrials: does the cycle rule help? (back-test)

Verdict: **yes for revenue two to five years ahead, no change one year ahead, and no gain on operating
margin.** Two other parts that were built and tested did not beat the general model and are not used as
defaults: the order-book revenue build and incremental margins. Both are reported below.

Run on 2027-01-02 with `erw.services.backtest` (the forecast as of a past date from SEC company facts
filed by that date, scored against what was reported since; limits in `docs/backtest.md`). Cut-off dates:
the last day of 2019, 2020, 2021, 2022, 2023 and 2024, which puts the 2020 fall, the 2021 to 2023 rise and
the 2024 to 2025 fall in farm and truck demand on both sides of a cut-off. "General model" is the library
as it was at commit `906f555`; "with the rule" adds `growth_default` for the industrials module. Errors are
median absolute errors; "better / worse / same" counts the cases.

## What was chosen on four companies, and checked on four others

The rule's one free choice (how much of last year's growth to keep: none, a decaying half, or the general
model's straight-line fade) was made on CAT, DE, HON and ETN only. CMI, AGCO, EMR and PCAR were run once,
after the choice.

### Development set: CAT, DE, HON, ETN (24 forecasts)

| Measure | Year ahead | Cases | General model | With the rule | Better / worse / same |
|---|---|---|---|---|---|
| Revenue | 1 | 24 | 2.1% | 3.4% | 5 / 6 / 13 |
| Revenue | 2 | 24 | 9.1% | 7.8% | 15 / 9 / 0 |
| Revenue | 3 | 20 | 14.9% | 13.1% | 14 / 6 / 0 |
| Revenue | 4 | 16 | 21.1% | 19.6% | 15 / 1 / 0 |
| Revenue | 5 | 12 | 16.9% | 10.6% | 12 / 0 / 0 |
| Operating margin (points) | 1 | 15 | 0.8 | 0.8 | 3 / 3 / 9 |
| Operating margin (points) | 2 | 14 | 3.5 | 3.5 | 8 / 6 / 0 |
| Operating margin (points) | 3 | 12 | 3.8 | 3.8 | 8 / 4 / 0 |
| Operating margin (points) | 4 | 10 | 5.2 | 5.2 | 5 / 5 / 0 |
| Operating margin (points) | 5 | 7 | 4.2 | 4.2 | 2 / 5 / 0 |
| Net income | 1 | 24 | 8.8% | 8.8% | 5 / 6 / 13 |
| Net income | 2 | 24 | 20.4% | 21.8% | 12 / 12 / 0 |
| Net income | 3 | 20 | 26.2% | 27.8% | 11 / 9 / 0 |
| Net income | 4 | 16 | 32.2% | 28.1% | 13 / 3 / 0 |
| Net income | 5 | 12 | 41.7% | 30.1% | 10 / 2 / 0 |
| Diluted EPS | 1 | 18 | 8.6% | 8.8% | 5 / 4 / 9 |
| Diluted EPS | 2 | 18 | 27.9% | 27.1% | 8 / 10 / 0 |
| Diluted EPS | 3 | 15 | 40.4% | 40.0% | 8 / 7 / 0 |
| Diluted EPS | 4 | 12 | 38.7% | 38.1% | 9 / 3 / 0 |
| Diluted EPS | 5 | 9 | 52.0% | 44.5% | 8 / 1 / 0 |

### Held out: CMI, AGCO, EMR, PCAR (23 forecasts)

| Measure | Year ahead | Cases | General model | With the rule | Better / worse / same |
|---|---|---|---|---|---|
| Revenue | 1 | 23 | 4.4% | 4.4% | 7 / 1 / 15 |
| Revenue | 2 | 23 | 20.3% | 16.1% | 15 / 8 / 0 |
| Revenue | 3 | 19 | 25.5% | 22.6% | 16 / 3 / 0 |
| Revenue | 4 | 16 | 27.1% | 23.0% | 14 / 2 / 0 |
| Revenue | 5 | 12 | 24.1% | 18.6% | 9 / 3 / 0 |
| Operating margin (points) | 1 | 13 | 0.6 | 0.6 | 1 / 3 / 9 |
| Operating margin (points) | 2 | 13 | 2.2 | 2.2 | 9 / 4 / 0 |
| Operating margin (points) | 3 | 10 | 3.6 | 3.6 | 5 / 5 / 0 |
| Operating margin (points) | 4 | 8 | 3.6 | 3.6 | 3 / 5 / 0 |
| Operating margin (points) | 5 | 6 | 3.4 | 3.4 | 3 / 3 / 0 |
| Net income | 1 | 23 | 14.5% | 12.7% | 4 / 4 / 15 |
| Net income | 2 | 23 | 34.8% | 25.5% | 13 / 10 / 0 |
| Net income | 3 | 19 | 39.5% | 41.1% | 14 / 5 / 0 |
| Net income | 4 | 16 | 32.5% | 31.0% | 8 / 8 / 0 |
| Net income | 5 | 12 | 40.1% | 41.1% | 9 / 3 / 0 |
| Diluted EPS | 1 | 11 | 14.2% | 12.1% | 3 / 3 / 5 |
| Diluted EPS | 2 | 11 | 32.9% | 25.7% | 7 / 3 / 1 |
| Diluted EPS | 3 | 9 | 35.9% | 31.9% | 8 / 1 / 0 |
| Diluted EPS | 4 | 8 | 16.9% | 13.3% | 3 / 5 / 0 |
| Diluted EPS | 5 | 6 | 42.6% | 33.1% | 6 / 0 / 0 |

PCAR is in the `autos` module by its SIC code (3711); it was run with the industrials module chosen, as an
analyst would in Stage 2. One reported year is left out of the held-out table: EMR FY2022, where the
back-test read $1,660m as reported revenue (the real figure is about $19.6bn; a mis-tagged fact in SEC
company facts, not a forecast error). With it the medians are the same to within a point.

### Revenue by company (median error, general to rule, cases in brackets)

| Company | Revenue yr 1 | yr 2 | yr 3 | yr 4 | yr 5 |
|---|---|---|---|---|---|
| CAT | 2% to 2% (6) | 13% to 11% (6) | 11% to 12% (5) | 12% to 4% (4) | 11% to 10% (3) |
| DE | 8% to 12% (6) | 23% to 17% (6) | 49% to 42% (5) | 49% to 32% (4) | 30% to 17% (3) |
| ETN | 4% to 4% (6) | 9% to 11% (6) | 13% to 13% (5) | 21% to 20% (4) | 14% to 11% (3) |
| HON | 2% to 2% (6) | 7% to 4% (6) | 9% to 5% (5) | 13% to 3% (4) | 19% to 10% (3) |

| Company | Revenue yr 1 | yr 2 | yr 3 | yr 4 | yr 5 |
|---|---|---|---|---|---|
| AGCO | 3% to 3% (6) | 14% to 13% (6) | 20% to 18% (5) | 39% to 31% (4) | 19% to 18% (3) |
| CMI | 6% to 6% (6) | 13% to 11% (6) | 14% to 10% (5) | 21% to 8% (4) | 24% to 10% (3) |
| EMR | 15% to 10% (5) | 27% to 20% (5) | 27% to 23% (4) | 27% to 24% (4) | 24% to 21% (3) |
| PCAR | 3% to 3% (6) | 26% to 24% (6) | 35% to 30% (5) | 31% to 22% (4) | 33% to 19% (3) |

## Reading it

- **Years 2 to 5: better.** Held out, median revenue error falls from 20.3% to 16.1% (year 2), 25.5% to
  22.6%, 27.1% to 23.0% and 24.1% to 18.6%, and the rule wins 54 of 70 cases. The general model carries
  last year's growth forward in a straight line to 3%; after a boom or a bust year that compounds.
- **Year 1: the same where quarters are reported** (most cases: the year is set from the quarters on
  file). Where no quarter of the year is on file (DE, fiscal year to October), it is mixed: three better,
  three worse. The rule keeps half of last year's growth; it knows nothing about guidance given with
  fourth-quarter results.
- **Operating margin: no change.** The rule moves revenue only. Net income and EPS improve where revenue
  does (held out: EPS better in 27 of 45 cases, worse in 12) but stay far from reported in years 3 to 5.
- **Still wrong at turns.** No rule on reported figures saw DE's revenue fall 16% in fiscal 2024 (forecast
  +11%) or PCAR's double between 2020 and 2023. The ranges are medians of large errors.

## Built, tested, and not made the default

- **Order book** (revenue = (opening backlog + orders) x share delivered, orders implied from revenue and
  the change in the tagged remaining performance obligation). It can start only where that backlog is at
  least 25% of revenue with two year ends on file: HON at five cut-offs and ETN at three; not CAT before
  2025 (tagged backlog 19% to 22% of revenue), DE, CMI, AGCO or PCAR. Against growth at the through-cycle
  rate on HON and ETN (12 forecasts, 8 of them with the order book), median revenue error was 5.4% against
  8.6% in year 2, 7.0% against 11.0% in year 3 and 11.2% against 16.5% in year 4: worse in most cases. It
  is offered as an alternative in the Revenue build panel and the notes state backlog and book-to-bill.
  Why it likely fails here: the tagged figure leaves out short contracts, implied orders carry currency
  and deals, and the build starts from the fiscal year-end backlog even when later quarters are on file.
- **Incremental margins** (last year's operating profit plus 30% of the change in revenue, against the
  general model's averages), on the development set with the model's own revenue: median margin error 1.3
  against 1.7 points in year 1 and 3.4 against 4.7 in year 2, but the mean is no better in years 2 to 5
  (4.0 against 3.9, 4.8 against 4.4, 6.4 against 5.4, 6.4 against 5.1) on 12 to 4 cases, mostly from two
  companies (the other two lack an operating income line in part of the period). Not a reliable gain, so margins stay on the general rule.

## What the back-test cannot test

- **The finance arm.** The split of debt, interest and profit is read from the annual report's tagged
  data (`erw.ingest.captive_finance`); the back-test reads SEC company facts only, which carry no such
  split. In the back-test a company with a finance arm and no consolidated interest line is charged the
  default rate on all its debt: CAT at the 2021 cut-off is charged $1,261m of interest for 2021 against
  $488m reported outside Financial Products, about $770m too much before tax. A live run reads the split and
  charges the rest of the company's interest only.
- **Backlog due within twelve months** comes from the same annual report data and is not read either.
- **Guidance and orders the company reports outside XBRL** are not in the back-test.
- **The year in progress is not applied for some companies** although three quarters are on file, because
  the quarterly and annual revenue tags differ and no full year of quarters proves they are the same
  measure (ETN 2020 and 2021, HON 2019, CMI 2020: year-1 revenue errors of 16% to 21%). This is the general
  model's guard, unchanged here.

## Regression

Adobe, JPMorgan, Costco, Exxon and Microsoft at the same six cut-off dates (30 forecasts): every score,
note and revenue build is identical before the industrials work and after all of it, the carry-over and
the rehearsal fixes included (checked 2027-01-02 on the commit that added this section).
