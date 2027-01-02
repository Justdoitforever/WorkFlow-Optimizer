# Broker targets: a price target reverse-engineered

The **Broker targets** tab takes each uploaded sell-side report and answers two questions about its price
target: what arithmetic produced it, and what the company must deliver to justify it. It gives flags, not a
recommendation. The method for the second question is the shareholder-value arithmetic of *Expectations
Investing* (Mauboussin and Rappaport), read backwards.

It needs no research run: the report, SEC filings and a share price are enough. Where the company has a
research run, its approved work is used instead (Stage 3 history, Stage 5 cost of capital, balance sheet and
share price), and the run's own Stage 4 forecast is shown beside the target.

## Where it is

- The **Broker targets** tab: pick a company, see every stored report side by side, open one for its
  one-page summary, download it as Excel.
- **Decode target** beside every broker report in a stage's document list, and in Stage 5's broker target
  table, opens that report on the tab.
- A report can be added on the tab with only a ticker (stored under `data/documents/tgt_<TICKER>`). The
  company's name comes from SEC EDGAR; when SEC cannot confirm the ticker the report is not stored.

## What a summary holds

1. **What the report states**: target, prior target, rating, target date or horizon, the valuation method,
   each with its page and a short quote.
2. **The analyst's arithmetic, rebuilt**: the stated method applied to the report's own figures and
   compared with the printed target. Within 3% counts as reproduced (targets are rounded).
3. **What the target needs the business to deliver**: the forecast period and the growth the target
   implies, beside the same for today's share price, the filed history and the user's model.
4. **Flags**: observations with their evidence.
5. **What could not be read**, with a box to type each input.

Every figure carries its origin: **Stated** (printed in the report, with page and quote), **Filings**,
**Market**, **Implied** (solved here; never shown as the analyst's view), **Yours** (typed), **Your model**,
**Convention** (an assumption the page names).

## Layer 1: the analyst's arithmetic

`erw.ingest.target_method` reads the sentences that set the target and returns a recipe:

| Kind | What is read | How it is rebuilt |
|---|---|---|
| A multiple | the multiple, its measure (P/E, EV/EBITDA, EV/FCF, EV/Sales, P/FCF, P/B ...), the year it is on | multiple x the report's estimate for that year; enterprise multiples add net cash and divide by shares |
| A blend | each multiple and the weights | weighted sum; equal weights when none are stated, and a flag says so |
| A DCF | discount rate, terminal growth or exit multiple | the free cash flow years the report prints, discounted from the report's date, plus the terminal value |
| DCF blended with multiples | both | weighted sum |
| Sum of the parts | each part's value per share | the sum |

The estimate comes from the sentence when it is printed there, else from the report's own estimate table
(a fiscal year, a calendar year blended from two fiscal years, or the next twelve months). Share count and
net cash are the report's projection for the year nearest the target date when it prints one, else the
latest filing.

Where the shares *trade* is never taken for the multiple behind the target.

When a piece is missing the method is **not rebuilt**, and the page says which piece. What the target
would need is then solved and labelled Implied: the multiple the target needs when the multiple was not
read, the estimate it needs when the estimate is not printed, or the cash flow growth a DCF needs after the
printed years. A report with a target and no stated method is "not decoded"; the multiples the target
stands at on the report's own estimates are listed for orientation.

## Layer 2: implied expectations

`erw.engine.expectations` is the book's arithmetic:

- NOPAT = sales x operating margin x (1 - cash tax rate)
- free cash flow = NOPAT - added sales x (fixed-capital rate + working-capital rate)
- continuing value = NOPAT x (1 + g) / (cost of capital - g), with g from the chosen method (perpetuity,
  inflation, partial inflation, decline)
- shareholder value = PV of free cash flow + PV of continuing value + non-operating assets - debt

The book's worked example (sales 100, growth 10%, margin 15%, cash tax 25%, investment 15% and 10% of added
sales, cost of capital 8%, five years, 2% inflation) gives 257.07, and the engine's test reproduces it.

Read backwards, two ways:

- **Forecast period implied**: the drivers are held and the number of years is solved at which value equals
  the price. Most US stocks sit between 5 and 15 years.
- **Growth needed**: the period is fixed (10 years by default) and one constant sales growth rate is solved.
  The margin needed is solved the same way.

Where each held driver comes from, in order:

| Driver | Source |
|---|---|
| Sales growth | the report's own sales estimates, then the last of them held |
| Operating margin | the report's operating profit estimates, moved onto the filed basis by the gap in the last filed year; else the last filed margin |
| Cash tax rate | income taxes paid over operating profit, last three filed years |
| Investment rates | (capital spending - depreciation) and the change in working capital, per dollar of added sales, over the filed history |
| Cost of capital | the Stage 5 build (risk-free rate, equity risk premium, beta, cost of debt, weights) |
| Continuing value | perpetuity with partial inflation: 2% inflation, half passed on |

The target is first discounted to today at the cost of equity over the months to its date, so that it is
compared with today's price on the same footing.

The cost of capital is shown with one point either side. The page also gives the threshold margin (below
it, growth destroys value) and ranks the drivers by how much their filed range moves value.

### Stage 5's reverse DCF

Stage 5 already has a "Reverse DCF: what the price implies". It answers a different question: it scales
the growth path of the run's own Stage 4 model until the DCF equals the price, so its answer depends on that
model. The reading here holds the drivers and solves the period, and needs no model. Both are kept; Stage
5's is unchanged, and Stage 5 links each broker report to this tab.

## When something cannot be read

- No target, no stated method, a multiple lost to the scan, an estimate the report does not print: said on
  the page, with what was read. Nothing is filled in.
- SEC EDGAR unreadable: no history, no balance sheet; the expectations are not run. A per-share method
  (P/E) is still rebuilt, because it needs only the report.
- No source for the risk-free rate, equity risk premium or beta: no cost of capital is built. The engine's
  placeholder rates are never used.
- No share price: the target is still read; today's expectations are not shown.
- Any of these can be typed on the page. A typed value is stored for that report
  (`decode_<doc_id>.json` beside the document) and marked Yours wherever it is used.

## What it does not do

- **Financial companies.** Banks, insurers and brokers are not valued on enterprise cash flow (Stage 5's
  rule decides). For them the page shows the analyst's arithmetic only and says why. The equity cash flow
  method is not built.
- **Part years.** Forecast years are whole fiscal years from the last filed year; there is no stub period.
- **Acquisitions.** Investment rates exclude acquisitions.
- **Cash.** All cash and investments count as non-operating.
- **Amortisation of acquired intangibles** is added back to operating profit (a non-cash charge), so
  margins are a little above the GAAP margin.
- **Sector notes** are decoded only where a sentence ties a target and a method to the company.

## The Excel file

`erw.export.target_xlsx`: a Summary sheet, the analyst's arithmetic with inputs in blue and the rebuilt
value as formulas, the 30-year expectations schedule as formulas (with the implied periods for the price and
the target), a block for one constant growth rate (use Goal Seek on it), and the side-by-side table.

## Code and tests

| Part | File |
|---|---|
| Arithmetic of the book | `src/erw/engine/expectations.py` |
| Reading the method from a report | `src/erw/ingest/target_method.py` |
| Company side, rebuild, expectations, flags | `src/erw/services/target_decoder/` |
| Workbook | `src/erw/export/target_xlsx.py` |
| Page | `app/pages/broker_targets.py` |
| Tests | `tests/unit/target_decoder/`, `tests/unit/engine/test_expectations.py` |

The tests use an invented company and invented report sentences. No broker report or book text is in the
repository.
