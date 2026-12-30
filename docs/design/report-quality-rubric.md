# Report quality rubric (Stage 6)

The Stage 6 editor has a **Quality** tab that scores the draft against a rubric and lists what is missing
or thin, each gap with the evidence and a link to the place where it is fixed. The score is advisory: it
is not part of the review gate and never blocks approval.

## What it can and cannot judge

| Kind of criterion | Who scores it | How it shows |
|---|---|---|
| **Structure, completeness, consistency**: a section exists and is developed; the valuation uses two methods; every exhibit has a source; catalysts have dates; numbers agree with the model | Rules, from the run's data | pass, partial or fail, with what was found and one specific fix |
| **Quality of argument**: the thesis is differentiated; the assumptions are defended; the risks are specific | Nobody but the analyst | "Needs your judgment": guidance and a tick-box. Never a computed score |
| **Does not apply to this company**: segment analysis for a company with no revenue split; a discount-rate build when no DCF is used | Left out | Listed under "Left out of the score" with the reason |

So the headline number is "**N% of what can be checked automatically**", not a grade for the report.
Under it the tab says how many points need the analyst's judgment, how many they have ticked, and what
the total would be with their own ticks (labelled self-assessed, not verified).

The key-word checks ("the financial analysis mentions growth, profitability, cash generation, the
balance sheet and returns") confirm a point is *addressed*, not that it is addressed well. That is why
each category keeps a large judgment criterion beside them.

## Where the rubrics come from

Three rubrics ship, as data in `src/erw/services/report_quality/rubrics/`:

| Rubric | Default for | Source of the criteria and weights |
|---|---|---|
| **CFA Research Challenge** (`cfa_research_challenge.json`) | chosen by the analyst | Official: see below |
| **Sell-side note** (`sell_side_note.json`) | sell-side framing (Stage 1) | Conventions of broker notes; weights are this workbench's defaults |
| **Buy-side memo** (`buy_side_memo.json`) | buy-side framing (Stage 1) | This workbench's buy-side template; weights are its defaults |

The Stage 1 framing picks the default; the "Score against" box switches. The choice, the ticks and any
criteria the analyst sets aside are saved in the Stage 6 payload (`quality: {rubric, self, excluded}`).

### CFA Research Challenge

Read from CFA Institute's own documents in November 2026 (files dated July 2024, the grader guide
revised August 2025):

- *Written report guidelines* (`cfainstitute.org/-/media/documents/support/research-challenge/challenge/rc-written-report-guidelines.pdf`):
  the required sections and the **Research Report Evaluation Form**.
- *Grader guidelines* (`cfainstitute.org/sites/default/files/docs/insights/events/rc-grader-guidelines.pdf`):
  what each section should contain.

The form's maximum points, used unchanged as the category weights:

| Section | Points | Checked by rules | Your judgment |
|---|---:|---:|---:|
| Business description | 5 | 3 | 2 |
| Industry overview and competitive positioning | 10 | 5 | 5 |
| Investment summary | 15 | 8 | 7 |
| Valuation | 20 | 14 | 6 |
| Financial analysis | 20 | 14 | 6 |
| Investment risks | 15 | 9 | 6 |
| Environmental, social and governance | 15 | 9 | 6 |
| **Total** | **100** | **62** | **38** |

Two things to know:

- **The official form has no "presentation" line.** The report rules (ten pages, sources cited for every
  table and chart, a disclaimer) carry no points of their own. They are in the rubric as "Report
  requirements" worth 0 points: listed as gaps, without changing the score.
- **Only the seven section totals are official.** The form leaves the criteria inside each section to the
  grader. The split into criteria, and between rules and judgment, is this workbench's choice, taken from
  what the grader guide asks of each section and from what the seven winning reports (2020 to 2026) have
  in common. Local hosts may use their own scorecard: edit the points in the JSON file.

What the winners have in common (structure only; none of their text is in this repository):

- All seven use the official section headings, open with recommendation, target price, current price
  with its date and the upside, and run 20 to 30 pages with appendices.
- All value the company with at least two methods (a DCF or, for the bank, dividend-discount and
  residual-income models, cross-checked with multiples), and show sensitivity or scenario analysis.
- All carry over 100 numbered figures and tables, nearly every one with a source line.
- Risks are rated for probability and impact, usually in a risk matrix, and most state a mitigant and the
  effect on the valuation.
- All have a governance or ESG section with board and management detail, often a scorecard against peers.

### Sell-side note

From the broker notes used as references (structure only): a front page with rating, price target and
upside; the thesis in bullets; estimates beside consensus; estimate changes with reasons; a price target
from a stated method with the multiple justified against peers or history; dated catalysts; risks to the
target; numbered, sourced exhibits; a financial summary table; disclosures. Several reference notes set
the target on a multiple with no DCF, which is why the rubric asks for "a method and a cross-check" and
leaves out the discount-rate criterion when no DCF is used.

| Category | Points | Rules | Judgment |
|---|---:|---:|---:|
| Front page and call | 14 | 8 | 6 |
| Thesis and key debates | 15 | 8 | 7 |
| Estimates | 21 | 17 | 4 |
| Valuation and price target | 20 | 14 | 6 |
| Catalysts | 8 | 6 | 2 |
| Risks to the price target | 10 | 5 | 5 |
| Exhibits and sourcing | 7 | 7 | 0 |
| Disclosures and evidence | 5 | 5 | 0 |

### Buy-side memo

Recommendation and sizing 15, variant view 20, thesis and key questions 15, valuation and expected return
20, downside, risks and exit 20, evidence and sourcing 10. It follows the buy-side template in
`erw.domain.stages.stage6_templates`.

## Rubric files

```json
{
  "id": "valuation.methods",
  "points": 4,
  "text": "The valuation uses at least two methods",
  "checks": [{"check": "stage5", "what": "methods", "min": 2}]
}
```

- A criterion has `points`, a plain-language `text`, and either `checks` or `"judgment": true` with
  `guidance`. A criterion worth 0 points is a requirement: listed, not scored.
- A criterion with several checks earns the average of those that apply.
- `applies_if` (on a criterion or a check) names a condition read from the approved stages:
  `multi_segment`, `non_financial`, `has_dcf`, `has_multiple`, `has_prior_report`, `has_key_questions`,
  `sell_side`, `buy_side`. When it does not hold the criterion is left out and the reason is shown.
- `outline` lists the section titles the "Add this rubric's missing sections" button adds.
- `topics.json` maps section titles to topics by key words, so a section called "Risks to rating and
  price target" and one called "Investment risks" are the same topic.

Nothing in the rubric files or the checks names a company, a ticker or an industry (a test enforces it).

### Checks (`erw.services.report_quality.checks`)

| Check | Reads | Passes when |
|---|---|---|
| `section` | section titles and bodies | a section on the topic has at least `min_words` of prose |
| `covers` | the topic's text | each named point is mentioned (key words) |
| `bullets` | the topic's text | at least `min` bullet lines |
| `front_page` | rating, target, Stage 5 share price, brief date | every listed item is stated |
| `fields` | Stage 6 fields | the named fields are filled |
| `risks`, `risks_rated`, `risks_mitigated` | risk list, risk-matrix ratings, risk section | at least `min` risks; each rated for probability and impact; a mitigant per risk |
| `catalysts` | catalyst list | at least `min`; with `dated`, every one has a date |
| `key_questions` | brief and answers | every key question answered |
| `claims` | tagged claims | every claim typed and evidenced; most sections have one |
| `exhibits` | exhibits as built | enough of them; each draws and has a source; the text refers to them |
| `exhibit` | exhibits and the chart library | one of the named charts is in the report |
| `stage5` | approved valuation | two methods; sensitivity; three valued cases; sourced discount-rate inputs; multiple supported by peers or history |
| `history`, `forecast` | approved Stages 3 and 4 | enough fiscal years |
| `peers`, `stage2` | approved Stage 2 | peers named and used; ESG and governance notes recorded |
| `kpis` | Stage 2 KPIs, exhibits, tables in the text | the company's own KPIs are shown with numbers (naming them in prose earns a partial) |
| `estimate_changes` | estimates section, earlier reports | changes described (only when an earlier report exists) |
| `consistency` | report versus model | see below |
| `contradictions` | the report's text, tables and exhibits against each other | none of the rules in `erw.services.report_consistency` finds a disagreement (warnings alone earn a partial, an error none) |
| `length`, `disclaimer` | text, exhibits | estimated pages in range; disclaimer present |

A check that cannot apply (the chart library offers no segment chart for this company) returns "na" with
the chart's own reason. A check whose data the analyst could add (no Street estimates in the run) fails
with a fix that says where to add it.

### Shared result shape, and the report-versus-model checks

`erw.services.check_result.CheckResult` is the rubric's result: `id`, `status` (pass, partial, fail, na,
judgment), `title`, `evidence`, `fix`, `stage`, `target`, `reason`, `group`.

Number agreement between the report and the model belongs to the report-checks work
(`erw.services.report_checks`), not to this rubric. The criterion "The numbers in the report agree with
the approved model" calls `report_checks.run(view, inherited)` when that module is installed and folds
its items into one rubric line per group (any error is a fail, warnings alone a partial; group "claims"
is skipped because the rubric has its own evidence criterion). Until it is installed the criterion falls
back to the editor's existing check of per-share dollar amounts against the approved valuation.

## The Quality tab

- Overall score, the notes on judgment and exclusions, the ranked "Biggest gaps" list, and the score by
  category (each category opens to show every criterion and what each check found).
- A gap's fix is a link: it opens the stage, the editor tab or the section where the fix is made
  (`assets/report_quality.js`, a plain script).
- "Needs your judgment" lists every judgment criterion with its guidance and a tick-box.
- "Left out of the score" lists what does not apply and why; the analyst can set further criteria aside.
- Coverage shows the same score as one line under each archived report.
- For the approval checklist: `report_quality.summary_line(view, inherited, run_id)` returns one
  information line ("Quality score 72% of what can be checked automatically (…): 5 gaps; …"). It is
  meant as information beside the checklist, never as an approval issue.

### Speed

Following `docs/perf/README.md`: the score is computed only while the Quality tab is open. A clientside
callback passes the draft to the server when the tab is on screen and the draft changed. Measured in the
browser on the NVDA demo run (port 8063, a copy of the database): an edit with the tab closed made 4
callbacks, none of them the quality score; opening the tab made one scoring request. Scoring itself takes
a few milliseconds once the exhibits are built (they are memoised by the exhibit layer); a test fails if
it exceeds 0.5 s.

## Would a Challenge winner score well?

If a winner scored badly the rubric would be wrong, so this was checked two ways.

**From structure.** Mapping each winner onto the 62 rule-checked points:

- Sections, front page, history, forecast, peers, financial summary and charts, valuation exhibit,
  risk count and risk matrix: present in all seven.
- Two valuation methods: all seven. Sensitivity analysis: all seven mention one. Scenarios: all seven.
- Mitigants for each risk: explicit in the 2021, 2022 and 2025 reports; thinner in the 2024 and 2026
  reports, which would earn a partial on that 2-point criterion.
- ESG: the 2020 report's section is "Corporate governance" (the ESG line joined the form later). It
  counts as the ESG section and would pass the three-pillar check on its text.

Each winner lands at roughly 58 to 62 of the 62 rule-checked points (about 94% to 100%). The requirement
on length would show a partial for some: the estimate counts words at a normal page density, and the
winners fit about 8,000 words into ten two-column pages. It carries no points.

**From text.** The rubric's key-word groups (22 groups across six criteria) were run over the body text
of all seven winners, outside the repository: none was missed by any report. This run was over each
report's whole body rather than section by section, so it is an upper bound.

What this does not show: the 38 judgment points, which are where winners differ from merely complete
reports. A complete but shallow report can reach a high automatic score. The tab says so.

## Tested on

- Synthetic reports in `tests/unit/stage6/test_report_quality.py`: a complete report scores at least 90%
  on the CFA rubric and 85% on the sell-side rubric; a thin one at most 40%; single-segment companies and
  a bank valued on P/B have the right criteria left out; ticks never move the automatic score; the
  quality settings never change the approval issues.
- The NVDA demo run (approved Stage 6, buy-side): 69% on the buy-side memo rubric with 10 gaps, 33% on
  the CFA rubric with 18 gaps (it has no business, industry, financial analysis or ESG sections).

## Compared with a hand-graded report

A full ADBE report was written through all six stages and graded by hand against four broker notes
(`docs/reviews/adbe-dress-rehearsal.md`). On the sell-side rubric it scores 78% of the rule-checked
points; on the CFA rubric 58%, with nothing for business description, industry or ESG because the report
has no such sections.

| Hand grade (1 to 5) | What the rubric said |
|---|---|
| Thesis 2 | No thesis section, no bullet points: both listed as gaps. The rest is a judgment criterion |
| Business and segments 1 | CFA rubric: 0 of 2.5 and 0 of 5. The sell-side rubric has no business criterion (a broker note assumes the reader knows the company) |
| KPIs 2 | The first version of the rubric did not look at KPIs at all. Added: "the KPIs the company is judged on are reported" (partial here: named in the text, one in a table, no KPI exhibit) |
| Forecast 3, valuation 4 | Estimates 11.8 of 15, valuation 14 of 14 |
| Risks and catalysts 2 | One of four catalysts dated (partial). Risks pass on the sell-side rubric, which only counts them; on the CFA rubric they lose 5.5 of 9 for no probability, impact or mitigant |
| Exhibits 3.5 | 3.5 of 7: three exhibits cannot be drawn, and the text refers to none by number |

Two things this showed. A high automatic score went with low hand grades for thesis and KPIs, which is the
point of the wording "of what can be checked automatically": the 30 judgment points are where that report
is weak. And a risk matrix that was placed but never filled in was reported as "no risk matrix", which
was wrong; the gap now says the exhibit is there and cannot be drawn, with the reason.

## Limits

- The key-word checks can be satisfied by a passing mention. They are deliberately worth less than the
  judgment criterion beside them.
- Risk mitigation is counted as mitigation words in the risk section against the number of risks; it
  cannot tell which risk a mitigant belongs to.
- Page length is estimated from words and exhibit count, not measured from the PDF.
- A risk has no structured probability, impact and mitigation fields in the Stage 6 payload: ratings live
  in the risk-matrix exhibit's settings and mitigants in the text. Structured risks would make these
  checks exact.
- The CFA weights are the global form's. A local host's scorecard may differ.
