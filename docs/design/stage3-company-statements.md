# Stage 3: company-specific, industry-grade statements (design)

Status: proposal, 2026-11-19. Part 1 (empty balance-sheet history) is fixed separately; this note covers
the rebuild of the Stage 3 statements from a ~12-line generic template into each company's own reported
statements, laid out by industry and editable by the analyst.

## 1. What limits us today

- `erw.ingest.xbrl.LINE_ITEMS` is a fixed list of ~40 us-gaap concepts mapped to our own keys
  (`revenue`, `cash`, ...). Anything the company reports outside that list is dropped.
- `erw.engine.statements` lays every company out on the same `INCOME` / `BALANCE` / `CASH_FLOW` rows.
  A bank gets "Inventory" and "Gross profit" rows and loses net interest income, provisions, loans and
  deposits; a retailer gets no membership fees; NVDA's segment revenue never appears.
- `data.sec.gov` companyfacts has **no dimensional facts** (so no segment revenue) and **no company
  extension concepts** (`nvda:...`, `cost:...`). Both live only in the filing's own XBRL.
- Facts can be accepted, edited or rejected, but the analyst can't rename, regroup or reclassify a line,
  or record an adjustment next to the reported value.

## 2. Sources (all free)

| Source | Gives us | Notes |
|---|---|---|
| `data.sec.gov` companyfacts | every us-gaap/dei fact over time, with filing + period | already used; 12 h cache |
| `data.sec.gov` submissions | filing list (10-K/10-Q accessions, primary doc) | already used |
| `www.sec.gov/Archives/edgar/data/{cik}/{accn}/index.json` | the filing's files | needs `ERW_SEC_USER_AGENT` (read via `erw.config`, never printed) |
| `..._pre.xml` (presentation linkbase) | each statement's line order, parent/child hierarchy, the company's own labels (`_lab.xml`) | defines "the company's statements" |
| `..._cal.xml` (calculation linkbase) | which lines sum to which subtotal, with weights ±1 | drives subtotal checks |
| instance (`*_htm.xml`, or inline XBRL in the .htm) | extension concepts and dimensional facts (segments, products, geography) | segment revenue for NVDA etc. |
| `FilingSummary.xml` + R-files | which presentation role is the balance sheet / income statement / cash flow | role picking, fallback |

One 10-K per year (latest plus the earlier ones whose comparatives we need) and the latest 10-Qs. The
structure comes from the **latest** filing; older years are filled by concept from companyfacts and, for
extension and segment concepts, from the older filings' instances.

An LLM is **not needed** for this. An optional, later step could read non-XBRL text (MD&A KPIs such as
store counts or comps, which retailers often report only in text). It would be off by default and labelled
`ai_generated`, and **I will ask you before adding any paid API or key.**

## 3. Data model (Stage 3 payload, additive)

New `lines` list next to the existing `facts`. A line is the row; facts stay the cells.

```text
Line
  line_id        stable id, e.g. "bs.cash" or "ext.nvda.DataCenterRevenue"
  statement      income | balance | cash_flow | segments | kpi
  label          shown label (the company's own label by default; analyst can rename)
  concept        "us-gaap:CashAndCashEquivalentsAtCarryingValue" | "nvda:..." | "" for analyst lines
  dims           {"srt:ProductOrServiceAxis": "nvda:DataCenterMember"}  (segment lines only)
  parent         line_id of the subtotal it rolls into ("" at top level)
  weight         +1 / -1 inside the parent (from the calculation linkbase)
  order          position within the statement
  kind           flow | stock | ratio | per_share | shares
  role           item | subtotal | total | memo
  std_key        optional link to a model key: revenue, cogs, cash, debt, total_assets, ... (see 5)
  source         template | filing | analyst
  status         proposed | approved | rejected
  history        [{at, by, change, reason}]  (renames, moves, remaps)

Fact (existing FactRef, extended)
  line_item      the line_id (old keys and hand-entered labels keep working through the alias table)
  period, value, unit, scale, source, status   (unchanged)
  reported_value  the filed value, kept when the analyst adjusts value
  adjustment     {reason, by, at}  (required when value != reported_value)

Adjustment (existing `adjustments` list, given a shape)
  adj_id, label, line_id, periods{period: value}, kind: non_gaap | reclass | one_off, reason, claim_type
```

Existing payloads stay valid: no `lines` means "use the template" exactly as today.

## 4. Industry templates + company lines

1. **Industry template** picked from the Stage 2 pack (`semis_accelerated_compute`, `banks`, `retail`,
   `reits`, `insurance`, `software_saas`, ...; generic otherwise). A template lists standard lines with
   `std_key`, order and subtotal rules, plus industry KPIs:
   - semis: revenue by segment/market (Data Center, Gaming, ...), R&D % revenue, gross margin, inventory days
   - banks: net interest income, non-interest income, provision for credit losses, non-interest expense,
     loans, deposits, AOCI, CET1 / NIM / efficiency ratio (CET1 from the filing text, flagged if absent)
   - insurers: premiums earned, losses and LAE, combined ratio, float, investments
   - retailers: net sales + membership fees, comps, store count, sales per sq ft, inventory turns
   - REITs: rental revenue, NOI, FFO / AFFO (FFO = net income + real-estate D&A - gains on sale)
2. **Company lines** from the filing's presentation linkbase: every line on the company's face statements,
   in the company's order, with its labels and parents.
3. **Merge.** Each company line is matched to a template line by concept (then by calculation parent and
   label). Matched lines take the company's label and position and keep the template's `std_key`.
   Unmatched company lines are added where the filing puts them. Template lines the company doesn't report
   are hidden (or kept as "not reported" if they feed the model).
4. Segment and KPI lines come from dimensional facts and are shown on their own tab.

## 5. Effect on Stages 4 and 5

- Stage 4 (`erw.engine.history.history_table`) and Stage 5 read model keys (`revenue`, `cash`, `debt`,
  ...). They keep doing so: each line's `std_key` says which model key it feeds, and a key with several
  lines (e.g. `debt` = current + long-term debt + leases if the analyst chooses) is their sum.
- Adjusted values feed the model; reported values stay visible in Stage 3 with the adjustment and reason.
- Changing lines or adjustments is a Stage 3 edit, so Stage 4/5 go stale as today.
- Banks and insurers need a different forecast (no gross margin / capex driven FCF). This design only
  makes the right history available; their forecast/valuation (P/TBV, excess return) is a separate step.

## 6. Agent

`HistoryAgent` gains a statement-structure step:

1. Pick the latest 10-K (and latest 10-Q), fetch the index, pre/cal/lab linkbases and instance.
2. Propose `lines[]` per statement (one proposal per statement, plus one per segment table), each line with
   evidence: filing URL, R-file / role, concept, calc parent. Claim type `reported_fact`. Template-only
   lines that the agent guessed (e.g. a bank's "pre-provision profit") are `analyst_assumption`, and
   derived ratios stay derived.
3. Propose `facts[]` for every line and period as now (companyfacts first, instance for extension and
   dimensional concepts), deduplicated against what the run already has.
4. Accept/reject in the existing agent panel; nothing enters the model until approved.

## 7. Checks (per year, shown as flags and on the grid)

- Balance sheet: assets = liabilities + equity (already), and current subtotals.
- Every calculation-linkbase subtotal = sum of its children × weights (flags show the gap and line).
- Cash ties: cash-flow ending cash = balance-sheet cash (+ restricted cash where reported); net change in
  cash = CFO + CFI + CFF + FX.
- Net income on the income statement = net income on the cash flow.
- Each failed check is a flag (high if the gap is > 0.5% of the subtotal and not explained by an approved
  adjustment), so the existing approval rule ("no open High flags") enforces it.

## 8. Editing in the page

Line editor on each statement tab: rename, move (drag or "move under ..."), add analyst line, hide/remove,
remap concept / `std_key`, reclassify to another statement section. Cell edit: new value + required
reason, original shown on hover and in an "Adjusted" marker. Non-GAAP adjustments table (adds back SBC,
one-offs) feeding adjusted EBIT / EPS rows.

## 8b. Analyst-imported data (Bloomberg and other exports) - built

`erw.ingest.user_import` reads an .xlsx / .csv export (Bloomberg FA or BDH, FactSet, CapIQ, or a hand-made
sheet): periods across one header row (FY 2024, Q1 2025, 1Q25, dates, an optional "12 Months Ending"
row), line items down the first column, an optional field-code column (Bloomberg mnemonics), "In
Millions / Thousands / Billions" for scale. Estimate columns are skipped. Indentation gives the parent.

- Rows matching a standard line (by mnemonic or unambiguous label) update that line; outflows shown
  negative are stored positive.
- Every other row is a company line `user.<statement>.<name>`: the fact carries `line_label`,
  `statement`, `parent`, `kind`, `style`, so it shows under its parent once accepted. Sheets named like
  "Segments" / "KPIs" go to the new Segments & KPIs tab; counts and % values are kept as such.
- One proposal per line (`user-import`, claim type `reported_fact`, evidence = file + cell). Values
  already in the run are not proposed again; a different value is proposed with the old one kept as
  `reported_value` and the reason in `adjustment`.
- Stage 3 page: "Import financials" drop zone under the statements.
- Payload: `lines` = analyst renames / moves / hides on top (engine `Layout`); approval is blocked
  while an approved fact has a `reported_value` without an adjustment reason.

## 9. Build order (each step committed and pushed)

1. Filing structure reader: index, pre/cal/lab linkbases, role picking (`erw.ingest.filing`). Done.
   Note: some face-statement lines are dimension members (COST net sales vs membership fees); step 5.
2. `lines` in the payload + engine builds statements from lines (template fallback unchanged); checks
   from the calculation linkbase.
3. Agent proposes lines + facts (incl. extension concepts) for the full history.
4. Industry templates (semis, banks, retail, REITs, insurers, generic) and the merge.
5. Segments/KPI tab from dimensional facts.
6. Line editor + adjusted values + non-GAAP adjustments in the page.
7. Stage 4/5 read through `std_key`; bank/insurer history verified against JPM.

## 10. Gap 4 of the ADBE dress rehearsal (built, 2026-11-24)

The rehearsal's thin statements came from the test server reaching no SEC filings (no contact), so only the
standard lines showed. With the filings read, the company's own lines were already there; what was added:

- **Face-statement splits** (`company_lines._with_members`): members of the statement table's axes shown
  under the line they split (ADBE subscription / product / services under revenue and cost of revenue; COST
  net sales and membership fees). Shown only when the members add up to the line in the latest year. Line
  ids `co.<statement>.m.<concept>.<member>`, with `dims`; never a `model_key` (no double counting).
- **Lines earlier 10-Ks showed** (`_merged_lines`): placed after the line they followed, so older years add
  up (COST's noncontrolling interest). A line re-tagged over the years is one line with its full history
  (`_drop_retagged`; a standard line always wins; tags compared without letter case).
- **Per-year subtotal checks** (`statements.subtotal_checks`): every calculation-linkbase subtotal whose
  children are all on the face; an earlier report's way of adding up (`calc_alt`) counts for its years. A
  failure is a medium gap-audit flag naming the subtotal, the year and the gap; the "Statements tie" tile
  counts them. On the dress-rehearsal companies: ADBE 90/90, COST 74/74, JPM 60/60, NVDA 80/80.
- **Model keys** (`erw.ingest.model_tags`): `model_key` on company lines and their facts (`rd`, `sga`,
  `deferred_revenue`, `amortization_intangibles`, `net_interest_income`, `provision_credit_losses`, `loans`,
  `deposits`, `rpo` ...); `non_gaap` on the usual non-GAAP add-backs. `history.history_table` sums lines
  sharing a key where the company has no line under the key itself.
- **History depth**: 10-Ks and 10-Qs found through companyfacts when the submissions list is too short (a
  bank's prospectuses); 4 annual reports for 5 balance sheets; 8 10-Qs; the oldest quarterly year starts
  at Q1 so its Q4 is derived.
- RPO and other filed KPIs: the gap audit proposes them (`model_key` `rpo`); the verifier checks them against
  companyfacts, and skips dimensional lines.
- Line editor: repeated labels name the line they sit under ("Digital Media (Cost of revenue by segment)").
