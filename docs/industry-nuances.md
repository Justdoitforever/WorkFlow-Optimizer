# Industry nuances

What we have learned about how each industry is modelled and valued, and where the app keeps it.
One section per module of the industry library (`src/erw/ingest/industry_library.json`), plus "All
industries" for rules that hold everywhere.

- Machine-usable knowledge goes in the industry library, keyed by module. This file explains it in words
  and records what a rehearsal found.
- Several sessions append here. Add to the section of the module you worked on; keep other sessions' lines.
- Nothing here is about one company. A company is named only as the case that showed the problem.

## All industries

### Terminal value when the final forecast year is not a normal year (general DCF)

- **Rule.** An exit multiple on EBIT, EBITDA or net income, or a perpetuity of free cash flow, needs a
  normal level of profit in the final forecast year. Below 5% of revenue (`THIN_MARGIN` in
  `erw.engine.valuation`) it is too thin: an early-stage company, a cyclical at a trough, a turnaround.
- **What the DCF then does, in this order** (`valuation.terminal_basis`):
  1. the analyst's own normalised operating margin, with its source (Stage 5, "Discount rate and terminal
     value");
  2. the company's own mid-cycle margin: the average of its reported operating margins, when Stage 4 holds
     at least five years and the average is itself above 5%;
  3. the median operating margin of at least three mature Stage 2 peers (revenue growth below 15% with an
     operating profit; peers marked context only do not count);
  4. for the exit-multiple method only, an EV / revenue exit multiple the analyst enters with its source;
  5. otherwise the method has no value, and the page and the report say why. The exit value is never
     negative.
- **How a normalised margin reaches cash flow.** Terminal EBIT = final-year revenue × the margin. The
  change in EBIT flows to free cash flow after tax, at the forecast's tax rate or, when that is zero (a
  loss-maker pays no tax), the marginal rate in the WACC inputs.
- **Nothing is guessed.** Two mature peers are not three: the margin is not used and the reason is shown
  ("2 of the 5 Stage 2 peers are mature, 3 needed"). Stage 2 warns about this before Stage 5 does.
- **Found on:** CRWD and SNOW (SaaS rehearsal, gap 7): an EV/EBIT exit multiple on a negative EBIT gave
  negative exit values and a "DCF value" of $3.83 a share.

### Cost of debt and capital structure

- **No debt: all-equity WACC.** A company with no debt has no cost of debt. Its industry's average
  leverage is not its own (`valuation.no_debt`).
- **Net cash, or no operating profit to cover interest: no rating from interest cover.** Interest cover
  measures credit only for a company that borrows against its earnings. For the others the agent proposes
  the yield on the company's own debt (interest expense / debt in the filings), labelled as a reported
  fact, and says a convertible's coupon understates the cost of straight debt. Without a usable figure it
  proposes nothing and says so.
- **Net cash: its own debt weight.** The industry-average target capital structure is proposed only for
  companies with net debt.
- **Sanity rule.** A pre-tax cost of debt at or above the cost of equity fails the DCF: lenders rank
  ahead of shareholders.
- **Found on:** CRWD and SNOW: a D rating read off negative interest cover gave a 23.5% cost of debt for
  two companies with billions of net cash.

### When the DCF may be shown as a cross-check

- A general DCF that fails the rules above is not shown as a value anywhere (Stage 5 tiles, the summary
  sentence, the exhibits). The report says in words why it is left out.
- Where an industry template has a DCF of its own (software: SBC as a cost, growth faded), that DCF is the
  cross-check. The general DCF never stands in for it, also not while the template's DCF waits for an
  input.
- Where the method choice leaves the DCF out (banks, insurers), nothing shows one.

### Where the target multiple comes from

A multiple is evidence only when it comes from outside the DCF. The Stage 5 agent takes the first source
that has one, records it with the multiple (`inputs.target.multiple_source`), and names the sources it
passed over and why:

1. Book-value methods (P/B, P/TBV): the justified multiple, (return on book - g) / (cost of equity - g).
2. The peers' forward multiples from a terminal export: the growth regression where the template has one,
   then the median of at least three peers.
3. The brokers' target multiples on the same measure in the uploaded notes (median).
4. The company's own historical range: each weekly close of the last five years (as traded, not
   dividend-adjusted) against the latest fiscal year reported 60 days or more before it. Trailing, and
   labelled so. It is not computed when the diluted share count changes 1.8x or more between two years or
   against today's count (a stock split: the price history is split-adjusted, the reported counts are not),
   with fewer than three reported years with a positive figure, or with under a year of prices.
5. The peers' trailing multiples from their SEC figures at the latest price (at least three peers that are
   not context only). Trailing, and labelled so.
6. Last, the multiple the DCF implies. It is labelled "(DCF-implied multiple)" wherever the target's basis
   is named, the method it prices counts as the DCF in the weights, the report says the target is in
   effect the DCF alone when nothing else is weighted, and a Stage 5 check fails until an independent
   multiple replaces it or the analyst overrides the check with a reason.

A multiple the analyst changes keeps a source only if they write the justification; otherwise it shows as
"no source recorded". No source of forward estimates has been added: forward multiples come only from a
terminal export or the brokers' notes the analyst uploads.

## Cyclical industries (airlines, autos, oil and gas, semiconductors, industrials, transport)

- **Practice.** Analysts value a cyclical company on mid-cycle earnings, not on the year the forecast
  happens to end in. A terminal value on a peak year overstates the business; on a trough year it
  understates it.
- **In the library.** Each of these modules has `terminal_value: {normalise: "mid_cycle", min_years: 5,
  why}`. `valuation_defaults.terminal_value_by_profile` gives the same rule to a cyclical or
  semiconductor company no module covers. Add an industry there, not in code.
- **Effect.** With the rule, the general DCF's terminal value uses the company's own average operating
  margin over its reported years in any year, peak or trough. The analyst can switch it off ("The
  forecast's own final year") or type a margin with a source.
- **Limit.** Stage 4 holds five to six reported years. A full commodity or semiconductor cycle can be
  longer; the source line names the years used so the reader can judge.

## Software & SaaS (`software_saas`)

- **Loss-makers are the normal case early on.** The software template's own DCF (SBC as a cost, growth
  faded to ten years, terminal FCF margin from mature peers after SBC) is the DCF for these companies.
  The general DCF is not shown next to it.
- **Mature peers decide the terminal margin**, so the peer set matters more here than elsewhere: three
  mature peers that report SBC are needed. See "Peer sets" below.

## Banks (`banks`)

- **No unlevered DCF.** Deposits and debt are the bank's raw material, so there is no WACC and no cost of
  debt; value rests on tangible book and the cost of equity. None of the DCF rules above apply, and the
  agent proposes no cost of debt or capital structure for a bank, an insurer or a broker.

## Pharma & biotech (`pharma_biotech`)

- **Early-stage companies have no revenue to normalise.** A pre-revenue biotech has no margin and no
  mature-peer margin that describes it: the general DCF says it has no value rather than producing one.
  Practitioners value these on risk-adjusted pipeline NPV, which the app does not build; this is listed
  as a follow-up, not hidden.
