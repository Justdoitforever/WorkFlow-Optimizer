# Terminal export: Street data from Bloomberg, Capital IQ or FactSet

The workbench values a company the way brokers do: a target multiple on forward earnings, checked against a
DCF, peers and the stock's own multiple history, and compared with the Street. SEC filings, Treasury.gov and
Damodaran cover everything except **forward consensus, peers' forward multiples, multiple history, the
Street target and ratings, and credit data**. Those come from files you export in the school lab. No paid
API is called: you export, then upload.

## Where to upload

| Where | Slot | What it is for |
|---|---|---|
| Stage 1 (or any stage's document drop) | Drop the file with your other documents | Recognised and imported like the slots below; a refused file says why |
| Stage 2, under the peer set | **Peers' forward multiples and growth** | Peers' forward P/E, EV/EBITDA, EV/Sales, P/B (banks P/TBV, ROTCE), growth, margins |
| Stage 5, Price target | **Street data (consensus, peers, history)** | Everything: consensus, target and ratings, peers, multiple history, beta |

Each slot has **How to export** (step by step for Bloomberg, Capital IQ and FactSet; the text is
`erw.ingest.terminal_guide.GUIDE`) and **Excel template**. Files add up: a peers export does not remove the
consensus you uploaded before; a new file of the same part (say, a newer consensus) replaces that part.
After an upload the slot lists **what was read** (peers, metrics, fiscal years and quarters, statistics,
GAAP or adjusted basis, each with its source and as-of date) and **what is still missing**, each with a
one-line fix: Stage 2 peers not in the file, model years without consensus, a basis not stated, columns
the valuation method needs (a P/B company's peers need book value and ROE).

Files are kept on this computer only (`data/street/terminal_<TICKER>.json`, outside git): the data is
licensed. Never commit an export.

## What the reader takes

1. **The filled template** ([`docs/templates/terminal_export_template.xlsx`](templates/terminal_export_template.xlsx)),
   any of its sheets.
2. **A consensus page exported as it is** (Bloomberg EE, Capital IQ Estimates > Consensus, FactSet
   Estimates): fiscal years across (FY2027, FY 2027, 2027E), metrics down, with Mean / Median / High / Low /
   # of Estimates rows under each metric or in its label ("Revenue - Median"). The basis is read from the
   label ("EPS Adj", "EPS Normalized", "EPS (GAAP)"). The file must name the company (the security line,
   e.g. `ADBE US Equity`, or the ticker in the file name): a consensus that does not say whose it is is not
   read, and one that names another company is refused.
3. **A comps table exported as it is** (Bloomberg RV or EQS, Capital IQ Comparable Companies, FactSet
   Comps): one row per peer, a ticker column (`ADBE US Equity`, `ADBE-US`) or a name with the ticker
   (`Adobe Inc. (NasdaqGS:ADBE)`), one or two header rows (Capital IQ's "NTM" above "P/E" is read).

What is **not** read, and said so in the "still missing" list:

- a multiple or estimate column whose header names no period ("P/E"): it could be trailing, so it is never
  taken as forward. Rename it "P/E NTM" (or BF, FY1, 2027E) or "P/E LTM";
- trailing columns (LTM, TTM) in the forward comps;
- money columns whose values cannot be $ millions and whose unit is not stated (a market cap of
  200,000,000,000): add "($mm)" to the header or "USD in millions" above the table;
- quarter columns in a raw export (they may be calendar quarters): use the template's FQ1-FQ4 columns with
  the "Fiscal quarter" row;
- summary rows (Median, Mean, High, Low).

A file that cannot be read at all, or holds nothing the reader takes, is refused with the reason, and
nothing from it is stored.

## The template, sheet by sheet

Fill it for **one company**, with its Stage 2 peers on the Peers sheet. Paste values (Home → Paste → Values)
before you leave the lab, so the numbers survive without the add-in.

Units: $ millions for money; $ per share for EPS, DPS, book value and prices; percentages as `12.5` or
`12.5%`. Leave a cell empty when the terminal has no value (never 0 or N/A).

### Company (one value per row)

| Row | Bloomberg (`=BDP("NVDA US Equity", field)`) | Capital IQ (`=CIQ("NasdaqGS:NVDA", field)`) | FactSet |
|---|---|---|---|
| ticker, source, as_of | type them | type them | type them |
| price | `PX_LAST` | `IQ_LASTSALEPRICE` | `P_PRICE` |
| shares_out, market_cap, enterprise_value | `EQY_SH_OUT`, `CUR_MKT_CAP`, `CURR_ENTP_VAL` | `IQ_SHARESOUTSTANDING`, `IQ_MARKETCAP`, `IQ_TEV` | `FF_COM_SHS_OUT`, `FF_MKT_VAL`, `FF_ENTRPR_VAL` |
| beta_adjusted, beta_raw | `EQY_BETA`, `EQY_BETA_RAW_OVERRIDABLE` (check BETA &lt;GO&gt;: 2Y weekly vs SPX) | `IQ_BETA_2YR` | Beta screen |
| rating_sp, rating_moodys | `RTG_SP_LT_LC_ISSUER_CREDIT`, `RTG_MOODY_LONG_TERM` | `IQ_SP_ISSUER_RATING`, `IQ_MOODYS_ISSUER_RATING` | Ratings |
| bond_yield, bond_description | pick a senior unsecured bond ~10 years out on DDIS &lt;GO&gt;, then `YAS_BOND_YLD`, `SECURITY_DES` | Fixed income → bond → YTM | Fixed income screen |
| target_price_mean / high / low, n_analysts | `BEST_TARGET_PRICE`, `BEST_TARGET_HI`, `BEST_TARGET_LO`; count on ANR &lt;GO&gt; | `IQ_PRICE_TARGET`, `IQ_HIGH_PRICE_TARGET`, `IQ_LOW_PRICE_TARGET`, `IQ_PRICE_TARGET_NUM` | Estimates → Price target |
| rating_buy / hold / sell, rating_score, rating_scale | `TOT_BUY_REC`, `TOT_HOLD_REC`, `TOT_SELL_REC`, `BEST_ANALYST_RATING` (5 = buy, 1 = sell); or read them off ANR &lt;GO&gt; | Broker recommendations (average: 1 = strong buy, 5 = sell) | Recommendations |

### Consensus (columns NTM, FY1-FY3, FQ1-FQ4, Statistic, Basis)

Put the fiscal years in the **Fiscal year** row (e.g. 2027, 2028, 2029 under FY1–FY3) and the quarters in
the **Fiscal quarter** row (e.g. Q1 FY2027 under FQ1): this is how the numbers line up with the Stage 4
model. A column without its label is not read.

- **Statistic**: Mean (blank means Mean), Median, High, Low or # Estimates; one row each. The template
  lists the rows for revenue, EBITDA, EPS and FCF. On Bloomberg the fields are the `BEST_` field with
  `_MEDIAN`, `_HI`, `_LO`, `_NUMEST` (e.g. `BEST_EPS_MEDIAN`): check each with FLDS &lt;GO&gt;.
- **Basis**: GAAP or Adjusted on the earnings rows (EBITDA, EBIT, net income, EPS, ROE), once per metric.
  Terminals quote adjusted earnings by default; a blank basis is shown as "basis not stated" and never
  compared with a GAAP or non-GAAP figure of the model.

| Metric | Bloomberg `BEST_` field | Capital IQ | FactSet |
|---|---|---|---|
| revenue | `BEST_SALES` | `IQ_REVENUE_EST` | `FE_ESTIMATE(SALES,MEAN,…)` |
| ebitda | `BEST_EBITDA` | `IQ_EBITDA_EST` | `FE_ESTIMATE(EBITDA,…)` |
| ebit | `BEST_EBIT` | `IQ_EBIT_EST` | `FE_ESTIMATE(EBIT,…)` |
| net_income | `BEST_NET_INCOME` | `IQ_NI_EST` | `FE_ESTIMATE(NET_INC,…)` |
| eps | `BEST_EPS` | `IQ_EPS_EST` | `FE_ESTIMATE(EPS,…)` |
| fcf | `BEST_ESTIMATE_FCF` | `IQ_FCF_EST` | `FE_ESTIMATE(FCF,…)` |
| dps | `BEST_DPS` | `IQ_DPS_EST` | `FE_ESTIMATE(DPS,…)` |
| capex | `BEST_CAPEX` | `IQ_CAPEX_EST` | `FE_ESTIMATE(CAPEX,…)` |
| bvps (banks, insurers) | `BEST_BPS` | `IQ_BV_SHARE_EST` | `FE_ESTIMATE(BPS,…)` |
| tbvps (banks) | check the field name with FLDS | check in the Formula Builder | check the formula lookup |
| roe | `BEST_ROE` | `IQ_RETURN_EQUITY_EST` | `FE_ESTIMATE(ROE,…)` |
| ffo_ps (REITs only) | FFO per share | `IQ_FFO_EST` | `FE_ESTIMATE(FFO_PS,…)` |

Periods: Bloomberg override `BEST_FPERIOD_OVERRIDE` = `BF` (NTM, blended forward), `1FY`, `2FY`, `3FY`,
quarters `1FQ` … `4FQ`; Capital IQ periods `IQ_NTM`, `IQ_FY+1` … `IQ_FY+3`, `IQ_FQ+1` …; FactSet `NTMA`,
`ANNUAL` +1/+2/+3, `QUARTERLY` +1 …. Example: `=BDP("NVDA US Equity","BEST_EPS","BEST_FPERIOD_OVERRIDE=BF")`.

### Peers (one row per peer; row 2 holds the column keys)

Use the **Stage 2 peers** (the app flags any other ticker). For each: price, market cap, EV, NTM revenue /
EBITDA / EBIT / EPS / FCF, FY1 and FY2 revenue and EPS, book value per share, ROE, net debt; banks also
tangible book value per share and ROTCE (P/TBV is computed). Forward multiples (P/E, EV/EBITDA, EV/Sales,
P/B, P/TBV) can be left blank: they are computed from price, EV and the estimates. You can also skip this
sheet and upload the RV / Comparable Companies / Comps screen as it is.

### MultipleHistory (Date, Ticker, then one column per multiple)

Weekly (or monthly) forward multiples for **the company**, 5 years if you can (peers optional, one ticker
per row). Bloomberg: `=BDH("NVDA US Equity","BEST_PE_RATIO","-5Y","","BEST_FPERIOD_OVERRIDE=BF","Per=W")`
and `BEST_EV_TO_BEST_EBITDA`, `PX_TO_BOOK_RATIO` the same way. Capital IQ: Valuation → Multiples history,
or `CIQRANGE` with `IQ_PE_NTM` / `IQ_TEV_EBITDA_FWD`. FactSet: Valuation → Multiples (NTM).

Vendors rename fields now and then: if one is not found, look it up in the add-in's formula builder
(Bloomberg FLDS &lt;GO&gt;, Capital IQ Formula Builder, FactSet Formula Lookup). The guide names only the
screens and fields we are confident of; where it says "check", the name varies.

## What the app does with it

| Data | Where it shows |
|---|---|
| Consensus FY1-FY3 (mean, median, high, low, count; basis) | Street chips in Stages 4 and 5 ("Bloomberg consensus", dated); the estimate-changes table (ours against consensus, like for like on the basis); Stage 6 "versus consensus" sentences |
| Quarterly consensus | The next four quarters against guidance and the Street (named "Bloomberg consensus", not a broker), used only where no broker note gives the quarter |
| Street target, ratings | Football field, the Stage 5 Street targets panel, the Stage 6 valuation section and market view ("Bloomberg consensus target $330.00 (mean, range …, 24 analysts); ratings 15 Buy, 8 Hold, 1 Sell") |
| Range of estimates | Without broker notes, Stage 6 drafts the key debates from where the Street is furthest apart (the highest and lowest estimate per metric), saying that the export gives the range, not the reasons |
| Peers' forward multiples and growth | Stage 5 Peer comps: table, median, multiple-vs-growth line and the multiple implied at this company's growth, which the price-target method reads |
| Multiple history | Stage 5 Multiple history: mean ± 1σ bands, the target multiple drawn on top |
| Beta, bond yield, rating | Street chips on the beta and cost of debt |

Checks on import: the file's ticker must match the run; a raw consensus must name the company; the as-of
date cannot be in the future (with none in the file, the upload date is used and said so); NTM EPS should
sit between FY1 and FY2; revenue should look like $ millions. Problems that do not block the import are
listed under the slot.
