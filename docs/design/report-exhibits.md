# Report exhibits: charts and tables in the research report

Status: on `main`. Code: `src/erw/exhibits/` (data, catalog, report, render, style),
`src/erw/export/report_pdf.py`, `src/erw/ingest/prices_yahoo.py`, `app/components/exhibit_view.py`,
the Exhibits tab in `app/components/report_editor.py`, and `app/pages/stage6_view.py`. Tests:
`tests/unit/exhibits/`.

## 1. What the reference reports do

Studied (outside the repo, licensed; nothing copied):

- **CFA Institute Research Challenge winners**, 2020 to 2026: Sydney (bank, airline), BI Norwegian (wind),
  Northern Illinois (comms equipment), Waterloo ×2 (software), Kozminski.
- **Sell-side notes on Adobe**: DB, JPM, UBS, Wells Fargo.
- **Sell-side notes on Delta Electronics**: GS, Citi, Daiwa, Macquarie, and an MS industry note with
  roughly 120 exhibits.

### Conventions everyone shares

- **Numbered exhibits whose titles state the finding.** GS, MS and the CFA reports use "Exhibit N";
  Citi and Macquarie use "Figure N". A GS title reads like "We expect … to grow 119% 2027-30E" rather
  than "Revenue". Under the title comes a units line ("US$mn", "x", "%"), then the chart, then a
  "Source: company data, <broker> estimates" line. Estimates are marked with E (2026E), and forecast
  bars are shaded or hatched.
- **A front page that summarises the call.**
  - Sell-side (the JPM Adobe note): the rating, price target and price at the top right; a narrow
    sidebar with key changes, quarterly or annual EPS estimates and key data; the summary text in the
    wide column.
  - CFA reports: a summary page with company statistics (price, market cap, 52-week range), a
    valuation-results table (method × weight → target), a financial summary table and a 5-year price
    chart with annotations.
- **Two exhibits per row** in sell-side notes, with the text spanning the page between them. CFA reports
  use a text column plus an exhibit column.
- **Consistent colours** within a report: one primary and two or three accents. The price is shown as a
  line, never as a series colour.

### Exhibit types by role

| Role | Typical exhibits | Seen in |
|---|---|---|
| Front page | key data / statistics table, valuation summary, financial summary, price chart (5y, with target) | all CFA, JPM, UBS |
| Business | revenue by segment / product / geography (stacked bars or pie), market share, market size and growth (TAM), unit × price builds | GS Delta ex. 1-14, Macquarie, CFA |
| Financials | revenue + growth (bar + line), margin trends, EPS trend, FCF / conversion, DuPont, net debt / EBITDA, dividends and buybacks | CFA 2021/2023, Citi |
| Estimates | estimate revisions (old vs new), ours vs consensus, P&L table, quarterly forecasts | GS ex. 15-18, Citi fig. 3/6 |
| Valuation | forward P/E band and P/B band with ±1σ, football field, DCF sensitivity grid, scenario values, WACC table, comps table / scatter, reverse DCF, Monte Carlo | GS ex. 19-22, Citi fig. 4-5, CFA |
| Risk | risk matrix (probability × impact), risk heat map, risks and mitigations table | every CFA report |
| Other | ESG scorecard, Porter's five forces, governance / ownership, catalyst timeline | CFA |

## 2. What the workbench builds

Each exhibit is a `ChartDef` in `erw.exhibits.catalog`. It declares:

- the data it needs, in plain words;
- `applies(data)`, which returns the reason it fits this company, or `None`;
- `build(data, options)`, which returns a Plotly figure or a table, a default takeaway title computed from
  the numbers, a units line and a source line.

**Generality rule:** an exhibit is offered only when its data exists and fits the company. Exhibits that
don't apply are left out, never drawn empty.

### Summary

| Exhibit | Needs | Not offered when |
|---|---|---|
| Share price performance | ≥26 weekly closes (free source, below) | prices off or unavailable |
| Key financials (table) | ≥2 years of revenue | — (for financials: ROE replaces margins and FCF) |
| Valuation summary (table) | Stage 5 method results | no valuation |

### Financials

| Exhibit | Needs | Not offered when |
|---|---|---|
| Revenue and growth | ≥3 years of revenue (+ forecast) | — |
| Revenue by segment / product line / geography | ≥2 lines adding up to revenue within 5%, none above 95%, ≥2 years | single-segment company, or a split dominated by one line |
| Margin trends | 2 of gross / operating / net margins, ≥3 years | financials (bank, insurer) |
| Return on equity | net income + equity, ≥3 years | — |
| EPS trend | ≥3 years of diluted EPS (+ forecast) | — |
| Free cash flow and conversion | CFO and capex, ≥3 years | financials |
| Shareholder returns | dividends or buybacks in ≥3 years | none paid |
| Reported KPI trend | a company KPI with ≥3 periods from uploaded documents (e.g. ARR) | no such KPI |
| Revenue scenarios | ≥2 approved forecast cases | — |
| Revenue build (driver tree) | an active Stage 4 driver tree with operating drivers (units × price, stores × sales, subscribers × ARPU …) | growth-% trees, inactive trees |

### Street

| Exhibit | Needs | Not offered when |
|---|---|---|
| Our estimates vs consensus (table) | Street consensus (uploads, Capital IQ, Yahoo) + forecast | no Street data |
| Street price targets over time | ≥2 dated broker targets (aggregator views such as Capital IQ / Yahoo excluded) | the rating / target history chart applies |
| Broker rating and price-target history | ≥2 dated broker notes with a price target in the uploaded reports (`research_docs.broker_history`) | fewer notes |

### Valuation

| Exhibit | Needs | Not offered when |
|---|---|---|
| Football field | Stage 5's own rows when present: `football_field` methods (price-target method first, cross-checks pale) then `football_extra` (broker, consensus, 52-week); else methods across cases (+ 52-week range, broker targets) | one method, one value |
| Scenario values vs price | ≥2 case values | — |
| Price target: target multiple × forward estimate | Stage 5 `sensitivities.target_multiple_x_metric` | grid absent |
| Sensitivity grids (WACC × g, exit multiple × WACC, growth × margin) | the Stage 5 grid | grid absent |
| Reverse DCF | Stage 5 reverse DCF | not solved |
| Trailing P/E band (±1σ) | ≥52 weekly prices + ≥3 years of positive EPS | financials (P/B instead), no prices |
| P/B band (±1σ) | prices + equity and shares | non-financials (unless Stage 5 provides a P/B history) |
| EV/EBITDA, EV/Sales, EV/FCF, P/FFO bands (±1σ) | Stage 5 `multiple_bands.<key>` (offered by default only as extras; the reason says when it is the price-target multiple) | not provided |

Bands prefer Stage 5's `multiple_bands` (e.g. from a terminal export) over the computed trailing series.
| Peer multiples | ≥3 peers on the price-target multiple in Stage 5 `comps.rows` (peers outside the Stage 2 set left out), else hand-entered `inputs.peers` | — |
| Peer multiple vs growth | Stage 5 `comps.fits[method]` with ≥3 points: peers, least-squares line, the company at its own growth and the implied multiple | no fit |
| Discount-rate build (table) | ≥3 WACC inputs | — |

### Risk

| Exhibit | Needs | Not offered when |
|---|---|---|
| Risk matrix | ≥2 risks, each rated 1-5 for probability and impact by the analyst | ratings missing (shows a prompt instead) |
| Catalyst timeline | ≥2 catalysts with dates | — |

### Checked on real runs (DB copy, agents run on SEC data)

| Company | Gets | Left out |
|---|---|---|
| NVDA (semis) | product-line split (Data Center 90%), segments, geography, margins, FCF, P/E band | — |
| ADBE (software) | segments and geography (its subscription split is >95% of revenue, so not shown), margins, FCF, P/E band, reverse DCF | product split |
| COST (retail) | geography split, thin operating margin, FCF, shareholder returns, P/E band | product split (net sales 98%) |
| JPM (bank) | lines of business and geography, ROE, P/B band, shareholder returns | margins, FCF, P/E band, reverse DCF |

### Not built yet

All of these are data-gated, so they can be added without touching the report:

- **Estimate revisions (old vs new):** needs a previous approved forecast.
- **Quarterly estimates:** the model is annual.
- **Market size / TAM charts:** the revenue-build exhibit charts a market × share tree; a standalone TAM chart needs market data.
- **Comps scatter (EV/Sales vs growth):** needs peer growth.
- **ESG scorecard and Porter's five forces:** qualitative; no structured data yet.
- **Monte Carlo.**
- **Excel chart sheets:** the PDF and the app carry the charts.

## 3. House style (`erw.exhibits.style`)

- **Look:** the app's "Research Note" theme. Ink text, a recessive grid, Source Sans 3 / Segoe UI, no
  chart titles inside the figure (the report sets the number, title, units and source around it).
- **Palette:** ink blue, orange and teal, then ochre, plum, olive and grey. Blue and orange stay distinct
  for the common colour-vision deficiencies.
- **Forecasts** reuse the series colour at 45% opacity, on a light "Estimates" band.
- **Reference values** (price, target) are ink or orange lines.
- **Sensitivity grids** use a diverging scale centred on the share price: red below, blue above.
- **Numbers:** $m switches to $bn at $10bn; percentages are rounded; per-share values show 2 decimals.
  Periods read FY25 / FY26E.

## 4. In the report

**Payload.** `ViewOutput.exhibits: [{id, chart, section_id, title, caption, settings}]`.

- Figures are not stored. They are rebuilt from the approved stages on every render, so they always
  match.
- An exhibit sits at the end of its section. Numbers follow reading order.
- Text refers to an exhibit with `[[ex_1a2b]]`, which renders as "Exhibit N" in the preview, Coverage,
  `report_doc`, Markdown and the PDF.
- A tag whose exhibit was removed renders as "Exhibit ?" and shows a warning in Checks. Exhibits whose
  section was deleted are removed with it.

**Editor, Exhibits tab.**

- **In the report:** each exhibit shows its number, its tag, a section picker, the takeaway title (empty
  means the computed one), a caption, settings (risk ratings), move up/down (across sections), remove, and
  a live preview.
- **Suggested for this company:** every applicable exhibit, with the reason it applies and the section it
  goes in.
- **"Add the suggested set"** adds the default set directly.
- The **Write** tab lists each section's exhibits and tags under its text box.

**Agent.** The Stage 6 agent proposes the default set as `exhibits[]` proposals: one per exhibit, each with
its reason and the source stages as evidence, reviewed like any other proposal.

- **Default set:** front section gets price, key financials and valuation summary; business and estimates
  get revenue, one revenue split, margins or ROE, EPS and FCF; valuation gets the football field,
  scenarios, the WACC × g grid and the P/E or P/B band; risks get the catalyst timeline.
- At most four per section.
- On an empty report, exhibits go into the sections of the skeleton proposed in the same run.

## 5. Export

**PDF** (reportlab):

- **Front page:** a header band (company, rating, target, price, implied return). The wide column holds
  the title and the summary section. The sidebar holds key data (price, implied return, market cap,
  52-week range) and the summary section's exhibits.
- **Body:** two columns; the section text, then its exhibits.
- **Appendix:** one column with catalysts, risks, key questions, claims and evidence, and the disclaimer.
- Every page has a running header and footer.

**Why reportlab plus kaleido:**

- reportlab is already a dependency, is pure Python and installs from a wheel on Windows and Linux.
- WeasyPrint needs the GTK/Pango DLLs on Windows. Playwright needs a separate ~150 MB Chromium download.
- kaleido (MIT, free) turns the same Plotly figure into a PNG through the installed Chrome or Edge, so
  the PDF shows what the app shows. A whole report renders in one browser session (~5 s start-up).
- Without a browser, each chart prints as a small data table.

**Markdown export:** keeps the text. Each exhibit becomes a numbered title, units, the table (or a pointer
to the PDF for charts), source and caption.

## 6. Data sources

- Only the run's approved Stage 2-5 outputs.
- **Optional context** is labelled in each source line:
  - Street consensus and broker views (`erw.services.street`, `erw.services.research_docs`), and each broker's dated rating / target notes (`research_docs.broker_history`);
  - reported KPIs from uploaded documents;
  - share prices.
- **Share prices:** weekly split-adjusted closes from Yahoo Finance's public chart JSON. It is free and
  keyless, but unofficial and for personal use only. Cached for a day under `data/cache/prices/`, labelled
  "Yahoo Finance (unofficial)", and switched off with `ERW_PRICES_YAHOO=0`. With `ERW_TIINGO_KEY` set, Tiingo
  is the main source (`erw.ingest.prices_tiingo`) and Yahoo only stands in, saying why. Tests set it off.
- No paid source or API key.
