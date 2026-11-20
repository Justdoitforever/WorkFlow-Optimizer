# Terminal export: what to pull in the lab for Stage 5

Stage 5 values a company the way brokers do: a target multiple on forward earnings, checked against a DCF,
peers and the stock's own multiple history. SEC filings, Treasury.gov and Damodaran cover everything except
**forward consensus, peers' forward multiples, multiple history and credit data**. Those come from one file
you fill in the school lab with Bloomberg, Capital IQ or FactSet.

1. Download the template: Stage 5 → Price target → **Template** (or
   [`docs/templates/terminal_export_template.xlsx`](templates/terminal_export_template.xlsx)).
2. Fill it for **one company**, with its Stage 2 peers on the Peers sheet.
3. Paste values (Home → Paste → Values) before you leave the lab, so the numbers survive without the add-in.
4. Upload it: Stage 5 → **Import terminal export**. The file is checked (ticker, dates, periods, units)
   and kept only on this computer (`data/street/terminal_<TICKER>.json`, outside git), because the data is
   licensed. Each number is labelled with its source and as-of date wherever it shows.

Units: $ millions for money; $ per share for EPS, DPS, book value and prices; percentages as `12.5` or
`12.5%`. Leave a cell empty when the terminal has no value (never 0 or N/A).

## Sheet by sheet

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

### Consensus (columns NTM, FY1, FY2, FY3)

Put the fiscal years in the **Fiscal year** row (e.g. 2027, 2028, 2029 under FY1–FY3): this is how the
numbers line up with the Stage 4 model's years.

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
| ffo_ps (REITs only) | FFO per share | `IQ_FFO_EST` | `FE_ESTIMATE(FFO_PS,…)` |

Periods: Bloomberg override `BEST_FPERIOD_OVERRIDE` = `BF` (NTM, blended forward), `1FY`, `2FY`, `3FY`;
Capital IQ periods `IQ_NTM`, `IQ_FY+1`, `IQ_FY+2`, `IQ_FY+3`; FactSet `NTMA` and `ANNUAL` +1/+2/+3.
Example: `=BDP("NVDA US Equity","BEST_EPS","BEST_FPERIOD_OVERRIDE=BF")`.

### Peers (one row per peer; row 2 holds the column keys)

Use the **Stage 2 peers** (the app flags any other ticker). For each: price, market cap, EV, NTM revenue /
EBITDA / EBIT / EPS / FCF, FY1 and FY2 revenue and EPS, book value per share, ROE, net debt. Forward
multiples (P/E, EV/EBITDA, EV/Sales, P/B) can be left blank: they are computed from price, EV and the
estimates. On Bloomberg, RV &lt;GO&gt; (relative value) or EQS can export the whole table; on Capital IQ,
the Comparable Companies screen exports to Excel.

### MultipleHistory (Date, Ticker, then one column per multiple)

Weekly (or monthly) forward multiples for **the company**, 5 years if you can (peers optional, one ticker
per row). Bloomberg: `=BDH("NVDA US Equity","BEST_PE_RATIO","-5Y","","BEST_FPERIOD_OVERRIDE=BF","Per=W")`
and `BEST_EV_TO_BEST_EBITDA`, `PX_TO_BOOK_RATIO` the same way. Capital IQ: Valuation → Multiples history,
or `CIQRANGE` with `IQ_PE_NTM` / `IQ_TEV_EBITDA_FWD`. FactSet: Valuation → Multiples (NTM).

Vendors rename fields now and then: if one is not found, look it up in the add-in's formula builder
(Bloomberg FLDS &lt;GO&gt;, Capital IQ Formula Builder, FactSet Formula Lookup).

## What the app does with it

| Data | Where it shows |
|---|---|
| Consensus NTM / FY1-3 | Street chips in Stages 4 and 5 ("Bloomberg consensus", dated) |
| Peers' forward multiples and growth | Stage 5 Peer comps: table, median, multiple-vs-growth line and the multiple implied at this company's growth |
| Multiple history | Stage 5 Multiple history: mean ± 1σ bands, the target multiple drawn on top |
| Beta, bond yield, rating | Street chips on the beta and cost of debt |
| Street target price (mean, high, low) | Football field and the Street targets panel |

Checks on import: the file's ticker must match the run; the as-of date cannot be in the future; at least
one sheet must have data; NTM EPS should sit between FY1 and FY2; revenue should look like $ millions.
Problems that do not block the import are listed as warnings in the status line.
