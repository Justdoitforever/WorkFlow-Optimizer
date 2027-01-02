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
  The 5% is for a company with no record of living on less. A business whose reported operating margins
  are all positive and low (a warehouse club, a grocer, a distributor) is at its normal margin there: with
  at least three reported years, none a loss, the floor is half its own average (`valuation.thin_floor`).
  Found on COST: 3.9% in every year read as "too thin" and the whole DCF was dropped.
- **What the DCF then does, in this order** (`valuation.terminal_basis`):
  1. the analyst's own normalised operating margin, with its source (Stage 5, "Discount rate and terminal
     value");
  2. the company's own mid-cycle margin: the average of its reported operating margins, when Stage 4 holds
     at least five years and the average is itself above the floor;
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
   dividend-adjusted) against the latest fiscal year reported 60 days or more before it. It is not computed when the diluted share count changes 1.8x or more between two years or
   against today's count (a stock split: the price history is split-adjusted, the reported counts are not),
   with fewer than three reported years with a positive figure, or with under a year of prices.
5. The peers' trailing multiples from their SEC figures at the latest price (at least three peers that are
   not context only).

   Sources 4 and 5 are trailing multiples, and the target is built on a forward figure. A trailing multiple
   is never applied to a forward figure as it stands (for a company growing 25% a year that overstates the
   target by about that much; found on CRWD and SNOW). It is restated with the company's own ratio today,
   forward multiple / trailing multiple at the same price, share count and bridge
   (`stage5_valuation.forward_factor`), and the proposal shows both numbers. For the peers' median this
   assumes the peers grow as the company does, and says so. When the company's own trailing multiple cannot
   be measured (no positive reported figure), or the ratio is outside 0.2 to 1.5, the trailing source is
   named with its value and passed over.
6. Last, the multiple the DCF implies. It is labelled "(DCF-implied multiple)" wherever the target's basis
   is named, the method it prices counts as the DCF in the weights, the report says the target is in
   effect the DCF alone when nothing else is weighted, and a Stage 5 check fails until an independent
   multiple replaces it or the analyst overrides the check with a reason.

A multiple the analyst changes keeps a source only if they write the justification; otherwise it shows as
"no source recorded". No source of forward estimates has been added: forward multiples come only from a
terminal export or the brokers' notes the analyst uploads.

### Stock splits, reverse splits and stock dividends

- **Rule.** Every share count and per-share figure is on today's share basis. A figure filed before a
  split is multiplied (shares) or divided (per share) by the split's factor; what the filing printed is
  kept beside it. The basis of a figure is set by the date of the filing it came from, not by its period:
  after a split the same year can sit in the data on both bases (`erw.ingest.share_splits`).
- **Evidence needed.** The same period refiled on a new share basis, plus a second witness: another
  restated share count, the split-ratio fact, or restated EPS. A price source's split list is a
  cross-check only. A single unconfirmed count, or a ratio tag alone, becomes a flag and nothing is
  restated.
- **Traps found.** The split-ratio fact is filed in either direction (a 1-for-8 reverse split as 8 or as
  0.125). A filing tagged in thousands or units by mistake looks like a 1,000-for-1 split and is ignored
  unless the ratio fact agrees. A 5% stock dividend is a split with factor 1.05.
- **Carried.** Stage 3 statements and the Excel model (with "As filed" and "Adjustment" columns), the
  equity bridge's share counts and option strikes, broker per-share estimates and price targets dated
  before the split, and a Stage 5 check that model diluted shares x price is within 0.75x to 1.34x of the
  market cap used in enterprise value.
- **All stages or none.** A split accepted in Stage 3 reaches Stage 4 with the new base year (the splits
  travel on it as `base.share_basis`). Drivers set per share move too: a buyback price worked out from a
  share price dated before the split, and the default for new shares when the split was read as issuance.
  Stage 4 cannot be approved, or re-approved unchanged, on the old basis; Stage 5 fails a share price dated
  before the split. Where a run is still on two bases (every run made before splits were recorded) Stages
  3, 4 and 5 say so and list what to do in order (`share_splits.carry_over`). Without a recorded split it
  says "may be": an offering or a merger also moves the count, and the agent then records that the filings
  confirm no split.
- **Not handled, and said on the page.** Share classes with different economic rights, ADR ratio changes,
  tracking stocks.
- **Peers too.** A peer's share counts and EPS go through the same detection before any multiple is
  computed (`erw.ingest.peer_fundamentals`). Tiingo's split list is a second witness: it dates a split the
  filings show and, for one it lists that no filing confirms, stops the price multiples with the reason. It
  never restates a figure by itself. A split the filings leave unclear since the figures were filed also
  stops them; the row keeps its growth and margins.
- **Found on:** CRWD (4-for-1): the 10-K years stayed on the old basis while the latest quarters were on
  the new one, so diluted EPS and the share count were four times apart inside one history.

### Growth that includes an acquisition or a divestiture

- **Practice.** A year's growth that includes a bought business is not a trend. Analysts start from
  organic growth: this year less what deals added, over last year.
- **What is read** (`erw.ingest.acquisitions`). Deal sizes from XBRL facts every filer tags (goodwill
  acquired, cash paid for businesses, divestiture proceeds): they show that a year has a deal and how
  large, material at 5% of revenue. What the deal added comes only from the annual report's sentences
  ("the acquisition of X contributed approximately $399 million of revenue"), as does the company's own
  organic or constant-currency growth. The XBRL company file leaves out per-deal facts.
- **Which measures besides revenue** is per industry: `acquired_measures` in the library.
- **Rules.** A figure for a part of a measure is not the measure. Two figures that disagree are not
  reconciled. A sentence covering two periods (a 10-Q's "three and nine months") is not a year. A material
  deal with no usable sentence is flagged and growth stays as reported. Cash paid can be negative in a
  stock deal (cash acquired exceeds cash paid): size is read as an absolute value.
- **Effect.** Stage 4 starts each growth driver from the organic rate when the latest year has one
  (`history.prefer_organic`); the history keeps growth as reported, and the note shows both.
- **A figure for the whole only.** Some filings give what a deal added to a larger balance and not to the part
  a driver grows: total remaining performance obligation, not the current part. Nothing is taken out. The
  driver is flagged (⚑ in the Stage 4 table, and under Reasonableness check) with the amount and the range
  its growth is in: at the lowest if all of the balance fell in the part, as reported if none did. Which
  measure is a part of which is `part_of` in `acquired_measures`. A material deal with no figure at all flags
  the driver too. The flag goes when the analyst sets the driver.
- **Balances in a revenue build.** A build that grows a level (stores, restaurants, ARR, loans, deposits)
  starts from the growth without what was bought, and keeps the bought part in the opening level. The
  measure's `series` in the library says which level it is. A quarterly run-rate of net new ARR is not
  netted, because the annual report does not say in which quarter the balance came; its method says so.
- **Limits.** Only the latest two annual reports are read. Acquired balances that appear only in a
  purchase-price table are not read. Constant-currency growth is shown, not used as the default.
- **Found on:** CRM: revenue growth of 9.6% included $399m from an acquisition (8.5% organic). Its
  current RPO growth of 16.2% includes an unknown part of $2.2bn acquired in total RPO: 8.9% to 16.2%.

### Units in imported files

- A CSV or Excel import states its unit in a table heading ("In percent", "In millions of USD"), a Unit
  column, a bracket in the label ("Gross margin (%)") or a block heading. The import reads all four
  (`erw.ingest.user_import.parse_unit`); percentages and basis points are stored as fractions. A single
  letter in brackets is a footnote, not a unit.

### Earnings releases: what is read before the 10-K or 10-Q is filed

- **Practice.** Analysts update the model from the release on the day, then true it up to the filing.
  The release is unaudited and often recast, so its figures are marked and the filing replaces them.
- **Statements** (`erw.ingest.release_tables`). A release row becomes a Stage 3 fact only when one of its
  comparative columns equals a figure the company has filed (to half a printed unit). That proves which
  line the row is, without matching labels. Then only the new periods are proposed: the quarter, and the
  fiscal year when the release closes it. Source text: "earnings release, unaudited".
  - A row whose comparatives equal no filed figure (a recast prior year), or equal two filed lines, is
    left out and listed. Rows with one label (current and long-term "Debt") are read as their sum when
    the filed line is the sum.
  - Releases print the fourth quarter and the year for the income statement, but usually only the year
    to date for cash flow. A fiscal-year cash flow line missing from the release is the filed nine months
    plus the release's fourth quarter, and says so.
  - When the 10-K / 10-Q arrives, its figures replace the release's, and one flag lists every figure that
    differs (medium above 1%).
- **Guidance** (`erw.ingest.release_guidance`). Three layouts cover the releases checked: a column per
  period; one period named in the sentence above the table; label and figure side by side under each
  period. Basis (GAAP / non-GAAP) comes from the label or from a prefix inside the cell. A figure without
  a printed scale, or a table whose period cannot be read, is left out and listed.
  - "Full year" in a release that closes the fiscal year can mean the year just ended or the next one:
    it is read only when the year is printed.
  - A fiscal year with no reported quarter is set from the guided revenue range (mid, top and bottom
    for the three cases) and split by last year's quarters; the reasonableness check then flags a base
    case outside the range. Non-GAAP EPS guidance is never compared with a GAAP line.
- **Not read.** Financial supplements above 1.5 MB (large banks file them as a second exhibit),
  infographic cells, and guidance given only on the call.

### News alerts: which filings and releases count as major

The news check (`src/erw/services/news.py`, rules in `src/erw/ingest/news_events.py`) reads SEC EDGAR and,
where a company's robots.txt and terms of use allow it, its investor-relations site. The rules are the same
for every company:

- An 8-K is classified by its item numbers first (2.02 results, 2.01 acquisition or disposal, 5.02 officer
  and director changes, 4.01 auditor, 4.02 restatement, 2.06 impairment, 1.01 material agreement, 1.03
  bankruptcy, 1.05 cyber incident), then refined by the headline of the attached release (guidance, a
  split, a financing, a buyback). Items 7.01, 8.01 and 9.01 alone say nothing about the event, so those
  filings are classified by the release's headline only, and stay "Company disclosure" (notable, not
  counted in the badge) when no rule matches.
- 10-K, 10-Q and proxy statements are major; amendments and late-filing notices are listed as such.
- A Form 4 is ranked against the size of the company, not a flat amount. Market value is the trade's
  own price times the shares outstanding on the cover of the latest 10-K or 10-Q (SEC's XBRL data). A sale
  is major from 0.01% of market value (never below $1 million or above $25 million), or when it is half of
  what the insider held. An open-market purchase by an officer or director is major from 0.001% of market
  value (between $100,000 and $1 million); a purchase by a holder who is neither is ranked like a sale.
  Sales under a Rule 10b5-1 plan, and sales on the day options were exercised for no more shares than
  exercised, are routine at any size; grants, exercises and tax withholding are not trades. When SEC gives
  no single share count (several share classes, or the data cannot be read), the floors are used and the
  item says so.
- Three or more officers or directors trading the same way within 14 days, outside plans and option
  exercises, are one major item (the cluster); their own trades are listed as notable under it.
- A new Schedule 13D is major. A new Schedule 13G is major unless the filing says it is made under Rule
  13d-1(b) (a bank, adviser or fund holding in the ordinary course: what index and other asset managers
  file under) or 13d-1(d) (an exempt holder, usually from before the listing): those are notable. A
  schedule that names no paragraph is not assumed to be routine. An amendment is major when the stake
  moved two points of the class or more against the holder's previous schedule read here, otherwise
  routine (13G) or notable (13D); when no earlier schedule was read, no change is claimed. No list of
  manager names is used.
- The same event filed as an 8-K and published as a press release is one item (same event type, dates
  within three days, similar headline); the EDGAR filing is kept as the source.
- Importance: critical (bankruptcy, restatement), major, notable, routine. Only unread critical and major
  items are counted in the badge.

Industry-specific event types are not in code: each library module may carry `news_events`, a list of
`{key, label, importance, words, affects}`, matched against the headline and the filing's own item text
(for example monthly traffic for airlines, a regulator's decision on a drug, a rate case for a utility,
stress-test results for a bank). A company whose industry has no module gets the general rules only.

What is not read is said: a site whose terms forbid automated reading, a page that returns an error, or a
release list drawn by JavaScript is named in "About this check" under the company, and a company whose
check failed is shown as "Could not be checked", never as "no news".

### Industry measures: read with the library's wordings

- **One reader** (`erw.ingest.kpi_values`) reads every measure of the company's module from release text
  and tables and from the MD&A of the latest 10-K and 10-Qs. A new name for a measure is a wording in
  the library, never code.
- **Period rules.** A level needs a date or a document period ("as of", or the release's own quarter
  end). A flow in a release that closes the year must say quarter or year. "Currently" and "to date"
  are the day of the release, not a period end: not read.
- **What is never the measure.** A part of it ("AI-first ARR", "customers over $100k"), a segment's
  figure, a product's figure ("$100 million in ARR"), an amount "of" it that moved ("$5.6 billion of
  loans were realigned"), guidance, a definition, an earlier period given for comparison, a growth rate
  for a measure that is a level, and an adjusted version in a table of adjusted figures.
- **Two different figures for one measure and period: neither is used.** This is common where a segment
  repeats a firmwide label; passing the segment names lets the reader keep them apart.
- **Units in row labels** are read: "(cents)", "(millions)", "MBoed", "MMBoe", "($ per Bbl)".
- **Not read yet.** Tables inside the 10-K / 10-Q (text only), and a measure given only as a growth
  rate ("cRPO grew 11%").
### Driver defaults: latest twelve months, the year in progress, and case ranges

- **Flow ratios start from the latest twelve months.** A margin, a cost share or a tax rate defaults to
  the twelve months to the latest reported quarter when the quarters are filed (`erw.engine.latest`), not
  to the last fiscal year, and the note shows both ("Latest twelve months to …: 7.4% (FY2025: 6.6%)").
  A ratio on balances (days of sales, leverage) keeps the fiscal year end: quarter-end balances are
  seasonal. When a quarter is missing no twelve-month figure is made, and the fiscal year is used and named.
- **A year in progress is one fact shared by its drivers.** When the current year is set by the quarters
  already reported, every driver of that year is solved together to the same total, in proportion to what
  each was before (`erw.engine.calibration.share`); no one driver takes the whole difference.
- **No cliff after the first year.** From the calibrated year a driver glides to its long-run value in
  equal steps (`calibration.glide`). A year-on-year move larger than 1.5x the path's typical move and 1.5x
  the largest move the company has reported is flagged (`history.jump.<driver>`); with fewer than three
  reported years only a move of 3x the typical one is flagged, and the flag says history was not used.
- **Upside and downside stay inside a stated range** (`calibration.case_range`): the company's own
  reported range widened by its spread, cut to the industry's `driver_ranges` in the library where the
  module has them. A value that was held shows what it was held to and why. With fewer than three reported
  values only the industry range is used; with neither, the case is not held and that is said.

### Upside and downside cases are built from named risks

- Each industry's entry in `industry_library.json` lists its risks under `case_shocks`, most important first:
  a downside and an upside wording, the words that find the matching 10-K risk factor, and the measures each
  moves (`case_shock_measures`) through the model's own drivers. Adding an industry needs an entry, not code; an
  industry without one uses the generic list.
- The case is the finished base case with those moves added (`erw.engine.shocks`), so a change to the base
  carries into both cases. When the wanted driver is not in the model (fuel cost, comparable sales), the nearest
  one is used and the evidence says so.
- **Size.** First the company's own record: the typical year among its worst quarter of years (its weakest growth,
  or how much growth it lost in a slowdown; the yearly falls in a margin). Under four yearly observations, or no
  bad year on record: the industry's median to its weaker quartile. A wider broker range replaces either in
  the downside. No source: the risk is left out, with the reason. The upside is sized the same way on the best
  quarter of the record, on its own evidence: it is not held at the downside's size (the back-test showed reported
  figures above a held upside far more often than the one case in four it stands for; `docs/backtest.md`). No size
  is set, or changed, to reach a value or the share price.
- **Shape.** The risk lands in the first year that is still mostly unreported. A risk marked `recovers` (credit
  losses, fuel, commodity prices) is one bad year; the others narrow over the forecast (growth) or stay (margin). In the upside a margin gain is
  kept even where the downside recovers: companies regained a bad margin year within about four years and kept a
  good one (`shocks.recovers`).
- **The method's track record** (`erw.engine.track_record`, Stage 4 reasonableness panel) is an internal check,
  not research output: how far forecasts built this way were from what was reported, beside the run's cases, and
  a flag when the cases span less than the typical miss. Analysts publish scenarios with probabilities, not error
  bands, so none of it goes into the report or the Excel model.
- **Multiples move too** (`erw.engine.comps.case_factors`): from the median to the lower and upper quartile of the
  company's own trailing multiple, else the peers', else the brokers' range. Book-value multiples follow the
  return each case earns instead.
- **Rows the analyst edited stay theirs**, and are listed on Stage 4 with "Follow the risks again".
- The reasonableness check flags a downside above the share price, an upside below it, a case that barely differs
  from the base, and cases that disagree with the rating. It only warns. A retailer with very steady margins is
  expected to raise the margin flag: justify it, or change the size with a reason.

### Report text is read from the model, not from the industry pack

- **How revenue is modelled** is one sentence read from the approved Stage 4 model
  (`erw.services.report_draft.build`): the build that is switched on, with the base case's first-year
  drivers. The industry pack's driver names describe the industry, not this company's model, and are
  named as Stage 2's only when no forecast is approved.
- **A mitigant belongs to its risk.** A 10-K sentence is offered as a risk's mitigant only when it shares
  that risk's own words; it is used for one risk only; a description of an accounting policy is not a
  mitigant. Where none is found the draft says so. What limits the damage from any risk (net cash, the
  operating margin) is said once for all of them, and an operating loss is never called a cushion.
- **Names are names** (`erw.ingest.name_check`). A KPI label or a risk title lifted from a sentence must
  be a noun phrase: not a clause, a date, a fragment cut at a hyphen, or words that start or end on a
  connecting word. A risk title is repaired from its heading's own grammar ("We may not scale X" becomes
  "Failure to scale X"; "Our success depends on X" becomes "Dependence on X"); when it cannot be, the
  risk is left out and listed. Risk-factor headings are written as full sentences in every industry, so
  this is general.
- **Broker quotes are sentences, not page furniture.** Every quote passes the document screen
  (`doc_screen.prose`, then `doc_screen.clean_quote`): no bullet sign, contact line, footer or sidebar
  heading run into the sentence, and hyphens split by a line break are joined.
- **A decided section goes stale when its figures change.** The drafted sentences still standing exactly
  as drafted are compared with a fresh draft; where only the figures differ a redraft is proposed showing
  was and now. Accepting replaces those sentences only. A sentence the analyst edited is theirs and is
  never proposed for replacement.
- **One fiscal-year style, and dated consensus.** Everything the engine writes uses the short style
  (FY26, FY26E). A consensus claim records the date its consensus was taken (the newest cited broker
  note, else the run's as-of date); with no date the report check warns.

### Businesses not valued on enterprise cash flow (banks, insurers, brokers)

- **Rule.** Where the method choice excludes the DCF, the forecast carries no debt figure (deposits and
  borrowings are the raw material). Nothing then says the company "has no debt" or an "all-equity WACC":
  the capital-structure line reads "Not used", and no cost of debt or target structure is proposed.
- **Found on:** JPM, whose WACC line read "No debt on the balance sheet".

### A finance arm beside a product business (captive finance)

Any company that lends to its own customers (machinery, trucks, cars), not one industry. Rules in the
library: `captive_finance` (`erw.ingest.captive_finance`, `erw.engine.captive`).

- **Read, never estimated (Stage 3).** The split comes from the annual report's own tagged data: the
  figures reported for a member that names the finance arm ("Financial Products", "Financial Services",
  "… Credit") on the product, segment, consolidation or legal-entity axis. The arm's debt is the sum of
  its debt lines; the rest is the other businesses' lines or consolidated debt less the arm's. Rows go on
  Segments & KPIs with model keys `captive.finance.*`, `captive.product.*` and `captive.consolidated.debt`.
- **When it is not used.** The parts must fit the consolidated lines (2%); debt tagged to the arm must
  include long-term debt (commercial paper alone is part of its debt); interest reported outside the arm
  with no debt outside it means the split is incomplete. A report that names a finance arm but does not
  tag its debt (its split is only in the untagged supplemental consolidating data) gets a Stage 3 flag,
  and Stages 4 and 5 keep the consolidated treatment and say so. An unreadable filing proposes nothing.
  A company where the "arm" is more than half of revenue is a lender, not a captive.
- **Interest (Stage 4).** The arm's interest is already an operating cost. The rate charged below
  operating income is the rest of the company's interest over all debt, so interest is not counted twice.
- **Valuation (Stage 5).** Three treatments, chosen in this order; `inputs.industry.captive_treatment`
  overrides:
  - `separate`: the product business on EBITDA without the arm's profit and on net debt without the arm's
    debt; the arm added at 1.0x book equity where the report tags its assets and liabilities, else at 10x
    its profit after tax. Both multiples are library defaults the analyst can change.
  - `funding`: the arm's debt left out of net debt, its profit (after its own interest) kept in EBITDA.
    Used when the report gives the arm's debt but no profit or value.
  - `consolidated`: nothing separated (no split on file, or the analyst's choice).
  The DCF and P/E run on consolidated cash flow and earnings: they take the funding view of debt and never
  add the arm's value a second time. The bridge lists the arm's debt beside the debt line, not subtracted.
  The company's own historical multiples are restated to the same basis.
- **Limits.** The arm is not forecast on its own: its debt keeps its base-year share of debt and its
  profit its base-year share of revenue. The split is read from the latest two annual reports, so history
  is restated at the base year's shares. Cash is consolidated unless the report tags it by business. The
  arm's depreciation on leased equipment is not taken out of EBITDA.
- **Cost of debt and the bridge follow the same split.** A company with a finance arm often prints no
  interest line of its own, so Stage 5 reads the cost of debt on the rest of the company: its interest
  over its debt, both from the annual report's split (interest cover, then the rating's spread). The
  check "cost of debt within 3% of the forecast's interest rate" compares with that same rate, not with
  Stage 4's rate on all debt. In the bridge, the debt that is split is the latest filing's where it
  gives one, else the Stage 4 base year's; with no debt figure at all nothing is split and no debt is
  written (a 10-Q that tags cash but no debt total is not "no debt").

### Broker targets read backwards (any industry)

The Broker targets tab (`docs/target-decoder.md`) rebuilds a report's stated method and reads the target in
value drivers and a forecast period. The multiples it recognises are a table in
`erw.ingest.target_method.METHODS`; add a measure there, not in the logic. The enterprise cash flow reading
follows Stage 5's method choice: for a bank, insurer or broker it is not run, the page says why, and only the
analyst's arithmetic (P/E, P/B, P/TBV) is shown. Nothing is specific to a company or a broker.

### Peer sets

Who is proposed, in order (Stage 2): competitors management names (its filings and calls, and rivals whose
own 10-K names the company), competitors and comps the analysts name, then the company's own
**sub-industry** from the industry library (`peer_groups` on each module), and only then the industry's
generic starter list. A company is placed in a sub-industry when it is itself one of the group's
representative tickers, or when its 10-K business description uses the group's wordings (two different
wordings or three uses, and more than any other group). When nothing places it, or two groups tie, no
sub-industry peer is proposed. A library ticker is proposed only when SEC's company list still has it
(acquired and renamed companies drop out by themselves), and never when that list cannot be read.

Which peers may set a multiple (`erw.services.peer_quality`), on every source including the analyst's
own additions:

- common stock of an operating company: no fifth-letter Q (bankruptcy), W, R or U tickers, no blank-check
  company by name or SIC 6770;
- listed on a US exchange (the SEC record's exchanges; over-the-counter only fails);
- not a lender when the company is not a financial company: a bank named as a competitor competes with
  the company's customer financing, and is valued on book value and earnings, not on enterprise value
  (`captive_finance.lender_modules` in the library; checked on the peers Stage 2 proposes);
- revenue within 20x of the company's, either way (checked in Stage 5 against the forecast's base year,
  and on the Stage 2 page once both companies' figures are loaded).

A peer that fails is **context only**: kept as a named competitor with the reason, shown in the comps
table, and left out of every median, regression and mature-peer margin. "Use in comps" on its Stage 2 row
puts it back, and it is not marked again. What could not be read (an SEC record, a size) is reported as
not checked and never counted against the peer.

Stage 2 warns while the peer set is being built when a Stage 5 method will lack peers: fewer than 3 usable
peers for a median, fewer than 5 for the growth regression (industries whose library module values on
one), fewer than 3 mature peers (growth below 15% with an operating profit) for the terminal margin of a
company that is growing fast or thinly profitable. Each warning names companies from the sub-industry
group that are not in the set yet.

Sub-industries the library holds, by module: banks (money-centre, super-regional, regional and community,
card and consumer lenders, trust and custody), insurance (personal lines, commercial and specialty, life
and retirement, brokers, reinsurance), REITs (by property type), oil and gas (integrated, independent
E&P, refiners, midstream, services), retail (warehouse clubs and mass merchants, dollar stores, department
stores, off-price, home improvement, apparel, grocery, e-commerce, auto parts), software (cybersecurity,
data platforms, creative and design, enterprise applications, infrastructure, vertical), semiconductors
(compute, analog, memory, equipment, design software), and the equivalent splits for internet platforms,
pharma and biotech, autos, airlines, transport, utilities, telecom, media, restaurants, managed care,
healthcare services, payments, asset managers, industrials and consumer staples. Tickers are
representative, not exhaustive, and belong in the library file, not in code.

## Model guides and industry builds (insurance, REITs, oil and gas, utilities, pharma, asset managers)

- **What a guide is.** `src/erw/ingest/industry_model_guides.json` holds, per module of the industry
  library, how the industry is normally modelled and valued: the build line by line, the figures the build
  reads and where the company publishes each, the metrics to watch, the valuation methods (primary,
  cross-checks, excluded with the reason, and the ones practitioners use that the workbench does not
  compute, said so), what misleads, and what the build does not do. `erw.engine.model_guide.resolve` turns
  it into the panel shown on Stage 2 (once the industry is known), Stage 4 (with what Stage 3 has and which
  build is in use) and Stage 5 (the valuation part).
- **The builds are options of the general model**, not templates of their own: revenue builds in
  `erw.engine.driver_tree.PATTERNS`, chosen by the Stage 4 revenue-build agent when Stage 3 has what they
  read, the guide's builds before the general ones.

  | Industry | Build | Starts when Stage 3 has | Not in XBRL, so the analyst adds it |
  |---|---|---|---|
  | Insurance | `premiums_float`: premiums + yield on invested assets; with a combined ratio also the operating margin | premiums earned, total investments, net investment income (all filed) | combined ratio |
  | Asset managers | `aum_flows`: AUM x (1 + net flows + market movement) x fee rate | AUM and net flows | both |
  | Utilities | `rate_base`: rate base + net additions, x revenue per $ of rate base | rate base | rate base, allowed ROE |
  | Oil and gas | `units_price` (default), `production_decline` (offered) | production | production; decline and new-well volumes are always the analyst's |
  | REITs | `property_noi`: same-property growth + net investment x initial yield | same-property NOI growth with its unit | same-property growth, net investment, yield |
  | Pharma | `components` when products are filed; `marketed_pipeline` (offered) | product revenue lines | patent expiries, pipeline sales, probabilities |

- **Nothing is assumed where a filing gives no figure.** A decline rate, a probability of approval, an
  initial yield or acquisitions have no default from history: the node is empty ("enter your own") or zero
  with "None assumed", and an incomplete build writes no revenue row. A market movement is the average of
  the reported years and needs three. A rate whose unit is not stated (4.0: 4% or 400%?) is not used; a
  combined ratio is read either way (0.93 or 93).
- **Margin from a build.** Only `premiums_float` gives a margin: (1 - combined ratio) x premiums +
  investment income, over revenue, plus the base-year gap to the reported margin held constant
  (`driver_tree.build_margin`). The combined ratio's default is its 3-year average, as for margins: one
  light catastrophe year is not the run rate. Without a combined ratio the margin row is left as it was.
- **Guide and Stage 5 agree.** `tests/unit/stage4/test_industry_builds.py` asserts the guide's primary
  method, cross-checks and exclusions equal what `erw.engine.methods.choose` proposes for the industry's
  SIC code. Change both or neither.
- **Found on real filings** (database copy, 2026-12-30; one company per industry, named only as the case):
  - PGR: the insurance build starts from filed figures alone once two Stage 3 gaps were closed: (1)
    "Accrued Investment Income Receivable" stood for net investment income in the gap audit, so the real
    line was never proposed (`gap_audit.NOT_THE_MEASURE` now excludes accrued items); (2) figures filed in
    XBRL for an industry measure (`co.segments.filed.*`) were skipped by the revenue-build agent with the
    segment lines.
  - EOG, PLD, DUK: the build cannot start from EDGAR alone (production, same-property NOI and rate base
    are not XBRL figures). The guide says which figure is missing and where the company publishes it.
  - Not fixed here: DUK and BLK stop at Stage 3 (statements do not tie; BLK also has a new CIK since its
    2024 reorganisation and SIC 6211, so it is not recognised as an asset manager); PLD stops at Stage 4
    (cash goes negative in the general model: a REIT funds growth with debt and equity). The filed-measure
    step takes the largest concept of a family, so PGR's "Net premiums earned" is direct premiums earned
    (1.4% above net).
- **Still open.** No build covers costs by line outside insurance; AFFO, reserve NAV, rNPV, DDM and
  embedded value are named in the guides and not computed; life and health insurers, integrated oil
  companies and unregulated utility businesses are outside what the builds were written for.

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
- **Checked on real companies** (an airline, a machinery maker and an integrated oil company, December
  2026). The mid-cycle margin sat below the forecast's final-year margin for the first two and above it for
  the third, so the rule moves the value both ways.
- **A strong year is a step, not a trend.** Where prices set revenue (`current_year_growth` in the library:
  oil and gas, airlines, transport), this year's growth is not carried into later years, and bull and bear
  cases move the level for two years instead of compounding a spread for five.
- **Payouts.** Default buybacks stop at what free cash flow (net income where capex is not filed) leaves
  after the dividend. Held at last year's share of net income, they emptied a heavy investor's cash.
- **Limit of the target multiple.** The company's own multiple history is a trailing multiple across the
  cycle. It is restated to forward earnings, but it is not applied to mid-cycle earnings: near a peak, the
  target is still a multiple on high EBITDA. The analyst has to judge that.

## Software & SaaS (`software_saas`)

- **Loss-makers are the normal case early on.** The software template's own DCF (SBC as a cost, growth
  faded to ten years, terminal FCF margin from mature peers after SBC) is the DCF for these companies.
  The general DCF is not shown next to it.
- **Mature peers decide the terminal margin**, so the peer set matters more here than elsewhere: three
  mature peers that report SBC are needed. See "Peer sets" above.

- **Deals change cRPO, RPO and ARR, not only revenue** (`acquired_measures`). A filing often gives the
  acquired amount for total RPO only. That is not the current part: cRPO growth is then left as reported
  and the note says a deal is in it. Found on CRM (about $2.2bn of RPO from an acquisition).
- **Retention figures arrive as 126 or as 1.26.** The import now reads the stated unit; the template still
  reads a plain number between 50 and 300 as a percentage, because runs already hold such figures.

- **ARR is a year-end level, read at each period end.** Releases state it as "ARR was $X as of <date>";
  the 10-K repeats the year-end figure. Read at fiscal year ends, it lets the ARR bridge run again
  (found on ADBE: 25.2bn and 28.1bn, where the model had fallen back to subscription growth).
- **Names differ.** "Total <Company> ARR", "ending ARR", "annualized recurring revenue": the company's
  own name is read past; other qualifiers make it a part. Net new ARR is a flow of the quarter or year.
- **Guidance often includes ARR or net new ARR**, not only revenue and EPS. It is stored under the
  library measure's key and is not compared with a statement line.
- **Retention and new business move together in a year in progress.** When reported quarters set the
  year, net retention and new-customer revenue share the difference in proportion; putting all of it on
  new customers made the next year fall off a cliff (found on SNOW: 15.7% new-customer revenue, then 3.4%).
- **Deferred revenue and billings are seasonal** (renewals bunch in the fiscal fourth quarter), so their
  ratios keep the fiscal year end; cost shares (S&M, R&D, G&A, SBC) start from the latest twelve months.
- **`driver_ranges`** holds the range a case value stays inside for net and gross retention (on ARR
  and on revenue). They are library defaults, wide on purpose, each with its source text.
- **The report names the build that is on**: ARR growth and conversion to revenue, net retention plus new
  customers, cRPO growth and coverage, customers times revenue per customer, or subscription growth.
  Four software companies had the same sentence before; each has its own now.

## Banks (`banks`)

- **No unlevered DCF.** Deposits and debt are the bank's raw material, so there is no WACC and no cost of
  debt; value rests on tangible book and the cost of equity. None of the DCF rules above apply, and the
  agent proposes no cost of debt or capital structure for a bank, an insurer or a broker.

- **Deals change loans and deposits** (`acquired_measures`). Organic loan and deposit growth is the
  default when the annual report states the acquired balance in a sentence. Bank deals are usually paid in
  stock, so "cash paid for acquisitions" is negative (cash acquired); goodwill acquired is the better size
  measure. Found on COF: $108.2bn of acquired loans; 2025 revenue growth of 36.6% is flagged, not adjusted,
  because the filing does not state what the deal added to revenue.

- **Releases repeat one label per segment.** "Net charge-offs", "provision" and "net interest income"
  appear for the firm and for each line of business. Unless the segment names are known, the figures
  conflict and none is used.
- **Capital ratios are often in an infographic or the supplement**, not in a sentence: CET1 was not
  readable from the release checked (JPM). XBRL does not tag it either. It stays a typed input.
- **"Client assets" is not AUM.** The wording was removed from `kpi.aum`.
- **Release statements are short.** A bank's release gives a summary income statement; most balance
  sheet lines are in the supplement. Few rows tie, and the rest wait for the 10-Q.
- **Ratios on average balances keep the fiscal year.** Net interest margin, yields and costs of funds are
  on average balances and are not taken from a twelve-month sum of quarters. The efficiency ratio, the
  fee growth base and the tax rate start from the latest twelve months.
- **`driver_ranges`** holds the range a case value stays inside for the efficiency ratio, net interest
  margin, the net charge-off rate and the credit cost (library defaults, wide on purpose).
- **The report says which build is on**: net interest income built from the balance sheet (yields and
  funding costs on average balances), or average earning assets times an assumed margin, plus fee income.
- **The year in progress has several lines, each read its own way** (`erw.engine.bank_year`). Net interest
  income, interest income and interest expense: the latest quarter's run-rate for what is left. Fees and
  noninterest expense: last year's quarter at the median growth of the reported quarters. Provision: the
  average reported quarter. Loans and deposits: the latest quarter-end balance, then the default pace. The
  model solves the yields, funding costs, fee growth, efficiency ratio and charge-offs that give those
  figures. A line without every quarter so far keeps its annual default and is named.
- **One quarter's gain is not a pace.** The median keeps it out of the quarters still to come, and a flag
  names the quarter and the amount, because later years grow from a year that includes it. Found on JPM:
  noninterest income of $31.8bn in Q2 2026, about $7.7bn above the pace of the other quarters.
- **Many banks file no revenue total.** They tag net interest income and noninterest income only, and an old
  revenue tag (or fee revenue under the revenue-from-customers standard) stays in the company file. Revenue
  is then the sum of the two, and a tag the company stopped using does not set the fiscal years. Found on RF
  (its "latest" year was 2021), WFC (2019) and MS (2014).

## Pharma & biotech (`pharma_biotech`)

- **Early-stage companies have no revenue to normalise.** A pre-revenue biotech has no margin and no
  mature-peer margin that describes it: the general DCF says it has no value rather than producing one.
  Practitioners value these on risk-adjusted pipeline NPV, which the app does not build; this is listed
  as a follow-up, not hidden.
- **Large pharma: GAAP earnings are the wrong base.** Amortisation of acquired products and impairments cut
  the GAAP margin by a third or more and move it from year to year. Analysts use adjusted EPS from the
  company's reconciliation. Without it, trailing and forward multiples are too far apart to restate, and no
  independent target multiple is found.
- **The revenue build is by product, with patent expiries and launches.** A growth rate for the whole
  company cannot show a loss of exclusivity. The app has no such build.

## Retail (`retail`) and restaurants (`restaurants`)

- **Deals add stores or restaurants.** `acquired_measures` reads a sentence such as "the acquisition of X
  added 120 stores" as a count. No forecast driver uses it yet: it is shown on Segments & KPIs.
- **Comparable sales is a change, not a level.** "Comparable sales increased 6.4%" is the measure; a
  decrease is negative. Releases give it in a small table with no dated heading ("12 Weeks", "Fiscal
  Year"): the first column is the release's own period.
- **Two versions.** Reported, and excluding gasoline prices and foreign exchange. The reported one is
  read; the adjusted table is listed as not read.
- **Fiscal quarters are not three months.** Some retailers report 12, 12, 12 and 16 or 17 weeks. Periods
  keep the real dates.
- **Store counts stated "currently"** are as of the release date, not the quarter end: not read.
- **The store figures of Stage 3** (`store_data`, read by `erw.services.store_history` from the last four annual
  reports and five year-end releases; the wordings are in the library's `store_tables`): comparable sales, traffic,
  ticket, stores, selling space, segment sales, membership, credit and other income, the 53rd week's sales. Whole
  fiscal years only. Quarters, outlooks, two-year stacks and "open-only" comparisons are not the year's figure.
  Two figures for one year leave both out.
- **An average ticket in dollars is not its growth.** "$58.96" was read as 58.96%; a row printed in dollars is
  no longer read for a measure that is a percentage.
- **The 53rd week.** Years close on a weekday ("the Saturday nearest January 31"), so every fifth or sixth one is
  long. The rule is inferred from the reported year ends (`erw.engine.fiscal_calendar`) and never guessed: growth is
  on 52-week years, and the extra week has its own line. A calendar year end has no long year.
- **The retail template is used on request**, for no store format by default: the back-test on ten retailers did not
  favour it for any format (`retail-model.md`). "use the retail template" under Add inputs in Stage 4 turns it on,
  "use the general model" turns it off. The library's `formats` can switch a format on when the evidence is there.
- **Warehouse clubs say "comparable club sales"** or "comparable net merchandise sales". The merchandise-only,
  gasoline and constant-currency figures beside them are not the company's figure.
- **No comparable sales in years of closed stores.** Several retailers gave none, or an "open-only" figure, for
  fiscal 2020 and 2021. Those years are empty, not estimated.
- **Leases: one basis.** Rent is an operating cost inside EBITDA, so operating lease liabilities are not in debt or
  enterprise value. Leverage with leases is shown beside it as a memo.
- **Not split:** markdowns, shrink and freight. Filings describe their effect on gross margin in words.

## Airlines (`airlines`)

- **Operating statistics come as a table** with the unit in the label: ASMs and RPMs in millions, yield,
  TRASM and CASM in cents, load factor in percent. The reader applies the unit.
- **CASM is not CASM-ex.** "CASM" was removed from `kpi.casm_ex_fuel`; "non-fuel CASM" was added.
  Adjusted TRASM and CASM-ex sit in a reconciliation table and are listed as not read.
- **Guidance is given as growth and margin** (revenue growth, operating margin, EPS, free cash flow),
  often without stating GAAP or non-GAAP. The basis is left empty, and EPS guidance without a basis is
  not compared with the GAAP line.
- **What analysts model.** Capacity (ASM) growth × unit revenue (TRASM), less fuel (gallons × price) and
  unit cost excluding fuel (CASM-ex) × capacity. The app's nearest build is traffic (RPM) × revenue per
  mile; it has no fuel or unit-cost driver, so a fuel shock acts through the operating margin.
- **Ancillary businesses.** A refinery or loyalty line has its own economics: sales to third parties add
  revenue at almost no margin and dilute the reported margin.
- **Interest.** Some airlines file only net interest (`InterestIncomeExpenseNonoperatingNet`). It is not
  read as interest expense, so interest cover and a synthetic rating are not available.
- **Statements.** Some file no total liabilities line. The balance check then uses current plus noncurrent
  liabilities, or the "total liabilities and equity" line.

## Oil & gas E&P (`oil_gas_ep`)

- **Volumes and prices come in a statistics table** by quarter and year ("1st Qtr ... Year" under a
  year), with a section heading that is the measure and a "Total" row under it. Units: MBbld, MMcfd,
  MBoed. The total in barrels of oil equivalent is read as production.
- **Names differ.** "Crude oil equivalent volumes" and "average crude oil and condensate prices" were
  added to the library.
- **The release's statements did not tie** on the company checked (EOG), as of the day before its
  10-Q. Nothing was read from them. Why they do not tie has not been established.
- **Integrated companies print no operating income line.** It is derived as pre-tax income plus interest.
  That figure holds income from affiliates, so the equity investments are not added again in the bridge.
- **Revenue is not tagged by volume and price.** Integrated companies tag revenue by type (sales,
  affiliates, other income), so the build is a growth rate on each. Analysts use production × realised price
  by segment, on a price deck.
- **Interest.** Large projects capitalise most of the interest. Interest expense / debt then understates
  the cost of debt.
- **Reorganisations.** A holding-company reorganisation gives the company a new SEC number (8-K12B). The
  predecessor's filings are joined only when figures filed by both agree.

## Industrials & capital goods (`industrials`)

- **What analysts model.** Segment sales as volume, price and currency; orders and backlog for the next
  year; segment margins; a finance arm apart. The model guide (`industry_model_guides.json`, `industrials`)
  names the build "Orders and backlog, then the cycle".
- **Growth is not extrapolated** (`growth_default` in the library, kind `through_cycle`; any module can
  carry the rule). The default growth path starts from the median of the reported years' growth, kept
  inside 0% to 6%, fading to 3%. Last year's growth is where the cycle stands: half of its distance from
  that rate is kept in year 1, a quarter in year 2 (`carry` 0.5). When the first forecast year is set from
  reported quarters, later years keep the same decaying share of that year's move. Fewer than three
  reported years of growth: 3% a year, and the method says so. Back-test: `docs/backtest-industrials.md`
  (revenue error falls in years 2 to 5; year 1 is unchanged where quarters are reported).
- **Order book** (revenue build `order_book` in `erw.engine.driver_tree`): revenue = (opening backlog +
  orders) x the share delivered in the year; ending backlog = opening backlog + orders - revenue. Orders
  are the year's revenue plus the change in backlog. It is offered only where the industry's model guide
  names it (every company with contracts tags a remaining performance obligation; elsewhere the figure
  stays a KPI for reference), only with backlog at the base year end and the year before, and only when
  backlog is at least 25% of the year's revenue (`order_book.min_cover`). When it is not offered, the
  Stage 4 notes say which of these failed. **It is an alternative in the Revenue build panel, not the
  default**: in the back-test it did not beat growth at the through-cycle rate. The notes state backlog,
  its share of revenue and book-to-bill either way. A company with segments keeps its segment builds.
- **Carried to every later step** (`erw.engine.industrial`; the block is `schedules.base.industrial`, for
  any industry whose model guide names the order book). Stage 4's base year holds backlog, orders,
  book-to-bill, the share delivered, backlog against revenue, the share due within twelve months where
  the annual report tags one, incremental margin by year and restructuring where tagged. Exhibits:
  "Orders, backlog and book-to-bill" (history, then what our revenue forecast implies at the base year's
  delivery share) and "Operating margin and incremental margin". Excel: an "Order book" sheet with live
  formulas, its forecast revenue linked to the income statement sheet. Report: a paragraph in the
  estimates section, and the finance arm's treatment in the valuation section. What Stage 3 does not hold
  (orders, restructuring, the due share, backlog itself) is listed in the Stage 4 notes and in the report,
  never estimated. Price against input cost and dealer inventory are not tagged figures: they are model
  guide needs the analyst adds as Stage 3 lines, and no exhibit is drawn without them.
- **Margins stay on the general rule** (cost lines from the latest twelve months and the three-year
  average). An incremental-margin rule (last year's operating profit plus 30% of the change in revenue)
  was tested and did not beat it reliably, so it is not a driver.
- **Which companies.** SIC 351 (engines and turbines) and 3600 (electrical equipment) now map to this
  module. A truck maker filed under SIC 3711 is in `autos` by its SEC code: pick the industrials pack in
  Stage 2 to model it as machinery.
- **Captive finance.** A maker that lends to its customers carries the finance arm's debt. The finance
  arm is read from the annual report's tagged data and valued apart: see "A finance arm beside a product
  business" above. Where the report does not tag the split (the supplemental consolidating data only),
  the consolidated treatment stays with a flag.
- **Peers.** A bank that lends to the same customers can appear as a competitor (of the finance arm). It is
  kept as context and left out of the multiples (see "Peer sets").
- **Backlog timing.** The share of the remaining performance obligation due within the stated months is
  read from the annual report where it gives one share with one period (`rpo_due_share`, `rpo_due_months`).
- **Speed.** Wide segment tables made one table pattern backtrack exponentially (over 15 minutes). Every
  pattern in `erw.ingest` and `erw.nlp` is now timed by a test (`tests/unit/perf/test_regex_speed.py`).

### Sub-industries not built yet: what each needs beyond the shared core

Described, not built. Ranked from least to most work. "Core" means what every industrial gets today: the
cycle rule for growth, orders and backlog where Stage 3 holds a backlog line, the finance-arm split where
the annual report tags one, and the general model for margins, cash and valuation.

1. **Multi-industry and electrical equipment** (Honeywell, Eaton, Emerson; SIC 3590, 3600, 3724: already in
   the industrials module). Least work: the core fits, and in the back-test the cycle rule already helps
   these from the second year on. Missing:
   - Organic growth by segment (volume, price, currency, acquisitions and disposals). Companies print it in
     a table in the results discussion, not as tagged data, so it needs a table reader on the 10-K and the
     earnings release, with "not disclosed" as an outcome.
   - History restated for portfolio changes. These companies buy, sell and spin off businesses often, and
     the tagged history mixes perimeters (the back-test read one Emerson year at a fraction of its revenue).
     Growth rates and margins need the restated comparatives from the latest filing, or the year dropped
     with a note.
   - Segment profit on the company's own basis, with its reconciliation to operating income, and
     amortisation of acquired intangibles shown apart (the existing non-GAAP layer can carry it).
   - Short-cycle against long-cycle segments: the order book belongs to the long-cycle segments only, so the
     backlog line has to be matched to a segment, not to the group.
2. **Building products** (Carrier, Trane, Masco, Owens Corning; SIC 3585 is in the module, 2430, 3290 and
   3822 are not and fall back to the general model). Medium. Missing:
   - Demand drivers that are not in any filing: housing starts, repair and remodel spending, non-residential
     construction. With SEC EDGAR as the only online source these have to be series the analyst enters, with
     source and date, which Stage 4 then uses; without them the cycle rule is all there is.
   - Price against input cost (steel, copper, resin, freight) as a margin bridge. Not tagged; needs the
     analyst's Stage 3 lines or the table reader above.
   - Residential against commercial and new-build against replacement mix by segment, and seasonality for
     the year in progress (the second and third quarters carry the year).
   - The SIC codes above added to the module, after a back-test says the cycle rule helps them.
3. **Environmental services** (Waste Management, Republic Services; SIC 4953, not in any module today, so
   they get the general model, which is right for now: they are not cyclical and the cycle rule must not
   reach them). Medium to large, because it is its own module, not an option of this one:
   - Revenue from price (core price, yield) and volume by line of business, plus fuel and recycled-commodity
     surcharges; printed in the earnings release, not tagged.
   - Landfill accounting: airspace amortisation, closure and post-closure liabilities with their accretion,
     which belong in the enterprise-value bridge.
   - Acquisitions as a steady part of growth (the acquired-measures mechanism applies), capital intensity,
     and valuation on EV/EBITDA and free cash flow yield without a mid-cycle adjustment.
4. **Aerospace and defence** (Boeing, Lockheed Martin, RTX, General Dynamics; SIC 3721, 3724 and 3760 are in
   the module, 3730 is not). Most work:
   - Revenue by programme: deliveries times price for commercial aircraft and engines, flight hours and shop
     visits for the aftermarket, funded and unfunded backlog and budget authority for defence. The order
     book build fits best here (backlog is several years of revenue), but it needs the backlog split over
     more than one year, which the current one-rate build does not have.
   - Contract accounting: revenue over time, changes in estimated profit on contracts (cumulative catch-up)
     and forward losses, which move margins in ways no margin rule predicts and must be shown apart.
   - Pensions: the difference between the accounting cost and the cost recovered under government contracts
     moves EPS, and the deficit belongs in the bridge.
   - Working capital driven by contract assets, contract liabilities and customer advances, and a valuation
     that leans on free cash flow per share as much as on earnings.
