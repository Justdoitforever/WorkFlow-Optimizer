# Stage 4: linked three-statement model

Status: built, 2026-11-20. Code: `erw.engine.model3` (engine), `erw.engine.forecast` (defaults, checks,
recalc), `erw.engine.history` (base year from Stage 3), `erw.export.model_sheets` (Excel), Stage 4 page.

## What it does

The income statement, balance sheet and cash flow statement are projected for N years (default 5,
1-15 from the page) from the approved Stage 3 history. Each forecast line has a driver, per case
(base / upside / downside), with a default from history and the method shown (3-year average, last
year, fade, default).

| Part | Drivers | Notes |
|---|---|---|
| Revenue | `seg:<line_id>` growth per segment, else `revenue_growth` | Segments: the first axis (products, then segments, then geography) whose top-level lines add up to revenue within 2%; the remainder grows with them |
| Costs | `gross_margin`; `rd_pct`, `sga_pct`, `other_opex_pct` (or `opex_pct`, or `ebit_margin`) | SBC (`sbc_pct`) and D&A sit inside these costs, as reported; memo lines |
| PP&E, intangibles | `capex_pct`, `dep_rate` (% opening PP&E), `amort_rate` | Bases without PP&E use `da_pct` |
| Working capital | `dso` on revenue, `dio` / `dpo` on cost of revenue, `other_ca_pct`, `other_cl_pct` | Only for balances the company reports; a balance without a driver is held at its base-year % of revenue. Older bases: `nwc_pct` |
| Debt, interest | `debt_issuance`, `debt_repayment` ($M), `debt_rate`, `cash_yield` | Interest on opening balances (no circularity); "average" iterates in Python |
| Payout, shares | `dividend_pct`, `buyback_pct` (% net income), `buyback_price`, `dilution_pct` | Older payloads: `payout_pct` |
| Settings | `schedules.settings`: `years`, `min_cash` (revolver plug), `revolver_rate`, `interest_basis` | |

Linkages: net income to retained earnings (less dividends and buybacks); SBC to paid-in capital; OCI
held flat; cash flow from the income statement and balance-sheet changes; ending cash to the balance
sheet; the revolver draws or repays to hold minimum cash.

Checks per year and case: balance sheet balances, cash ties, retained earnings roll forward, unlevered
FCF reconciles, cash never negative, plus every driver set. The page shows them as a strip; any failure
blocks approval and the issue names the failing years.

## Any company: detection, not company rules

Checked on NVDA (product segments), ADBE (subscription / services / product, no inventory), COST
(net sales / membership fees; tags cost of sales but not gross profit) and JPM (bank).

- Segments: the filing's `co.segments.*` axis that adds up to revenue, else analyst-imported
  `user.segments.revenue.*` lines (Bloomberg) at the top of their heading.
- Gross profit is derived as revenue - cost of revenue when only the cost is tagged.
- Working-capital days only for balances the company reports; lines with no history are left at zero
  instead of invented (other working capital, SBC, capex; capex falls back to D&A when D&A is reported).
- Financial companies (no operating income or gross profit, interest expense > 10% of revenue) are
  detected: the pre-tax margin drives profit and interest on debt / cash is set to zero, since it is
  already in revenue and costs. A proper bank model (net interest income, provisions, loans, deposits,
  capital ratios; P/TBV or excess-return valuation) is still a separate step.

## Stage 5

Stage 5 reads unlevered FCF (EBIT x (1 - t) + D&A - capex - increase in NWC; SBC is treated as a cash
cost, not added back), and the base-year bridge: cash, marketable securities (as investments), debt and
diluted shares. Its growth / margin sensitivities re-project through the same engine.

## Excel

The master model export adds Inputs, IS, BS, CF and Schedules sheets for the base case, every forecast
cell a live formula reading the blue Inputs cells, in the engine's order, with no circular references.
`tests/unit/export/test_model_sheets.py` evaluates every formula (a small evaluator in the test package)
and compares about 200 cells per case with the app's numbers, including segments, the revolver and
average-balance interest (whose converged values the workbook holds as inputs).

## Compatibility

Older Stage 4 payloads load and approve unchanged: a base without `model: "linked-v1"` maps onto the
same lines (net working capital as "other current assets", other net assets as "PP&E and other") and the
older summary drivers are used whenever the detailed ones are absent. Street chips stay on the existing
slider keys; `opex_pct` and `payout_pct` sliders read the sum of their detailed lines and scale them.

## Not done yet

- Quarterly projection (next 4-8 quarters from seasonality).
- Live formulas for the upside and downside cases (they are in the Forecast sheet as values).
- Banks and insurers need a different model (no gross margin / capex FCF).

## Adjustable-input sliders: catalogue and relevance

Every driver the model reads has a slider (`erw.engine.discount.SPECS`, plus one growth slider per
reported segment, key `seg:<line_id>`). `erw.engine.inputs_catalog.status()` gives each key a state by
detection, never by company or sector name: **relevant** (the company reports the line or the base year
needs it: `required_drivers`, `base_rates` history, a non-zero base balance) is shown by default;
**optional** (the model would use it, nothing reported calls for it: no dividends, no debt) sits behind
the "Add slider" picker; **na** (the model cannot use it: inventory days without inventory, gross margin
without gross profit, interest on debt when `interest_in_operations`) is listed in the picker, disabled,
with the reason.

The analyst's choice is stored additively as `schedules.inputs_shown = {added: [...], removed: [...]}`;
payloads without it show the relevant set. The x on a slider only hides it (values stay). Adding a slider
whose driver has no rows creates them in every case from history (zero for a line the company does not
report), with the method shown; R&D / SG&A added to a one-line operating-expense case split it and keep
the total (other operating expenses = the rest), dividends / buybacks split payout the same way.
Sliders never write rows a driver tree owns (method "Driver tree ..."); those sliders are read-only with a
pointer to the revenue build. $M and $/share sliders get a per-company range (`discount.bounds`).
