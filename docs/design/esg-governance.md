# ESG and governance (dress rehearsal 2, gap 7)

The CFA Research Challenge rubric gives the ESG section 8 points (plus 6 for judgment), and Stage 2
recorded nothing for it. Now Stage 2 records ESG and governance facts from the company's own SEC filings,
and Stage 6 drafts the section from them.

## Sources (SEC EDGAR, free)

| Document | What is read | Code |
|---|---|---|
| Proxy statement (DEF 14A), latest | Board size and independence, chair/CEO split or lead director, average tenure and diversity where stated, standing committees, CEO pay mix, the measures pay is tied to, CEO pay ratio, 5% holders, insiders' ownership, voting structure (one vote per share or more than one class), related person transactions | `esg_governance.proxy` |
| 8-K with Item 5.07 | Say-on-pay result (for / (for + against + abstain)); the 8-K after the proxy, else the latest before | `esg_governance.vote_8k` |
| 10-K, latest | Headcount and turnover, the auditor and its first year (auditor's report), cybersecurity oversight (Item 1C), legal proceedings (Item 3, or the note it points to), and one passage per ESG topic of the industry library | `esg_governance.tenk` |
| SEC companyfacts (XBRL, ECD taxonomy) | Pay versus performance: CEO total pay, compensation actually paid, TSR and peer TSR | `esg_governance.pay_vs_performance` |

Tables that the text conversion runs together ("148,837,167144,993,886...") are split only when the split
is unambiguous; otherwise the vote is reported as not found. A document that cannot be read gives no facts
and the agent's notes name it and the error. What a document does not state is listed as "not found in
the proxy text", never as something the company lacks.

## Materiality (industry library)

`industry_library.json` has `esg_topics` (pillar E, S or G, label, the words that find the topic in a
10-K) and, per module, `esg_material` (the topics material to that industry, each with why). The modules
are Stage 2's fit (one per segment) and pack, else the SIC code's module, else `generic`. Governance facts
(board, pay, ownership, auditor, legal, cybersecurity oversight) are material for every company. An
industry topic the 10-K discusses but the library does not hold material is left out, and the notes list
it; the analyst can add it. Add or change an industry's material topics in the library, not in code.

## Stage 2

`erw.agents.stage2_esg.EsgAgent` runs with Stage 2's agents (and with "Suggest from sources") and proposes
`esg_items[]`: name, pillar, topic, the fact, material or not and why, the number and detail the
assessment uses, and the source (document, URL, locator, quote). The Stage 2 page shows them under "ESG &
governance". `esg_summary` derives the material factors and governance notes from the accepted items
when the analyst typed none (the rubric's `esg.stage2` check reads it).

## Stage 6

`report_draft/esg.py` uses the accepted items (or, when Stage 2 has none, runs the same readers on the
proxy and 10-K it already reads). `sections.esg` drafts, in the CFA layout: the factors material to the
industry; the board; management incentives and pay; ownership; the governance strengths and concerns
(`esg_governance.assess`, judgment, each stating its threshold: say-on-pay below 70%, a combined chair
and CEO, more than one share class, an auditor of 20 years or more, related person transactions, pay that
moved against shareholder returns); environmental and social facts; how the material topics tie to the
listed risks and whether the cost of equity carries a company-specific premium; and an ESG scorecard
table. Facts are labelled reported fact and cite the filing; the view is labelled judgment.

The sell-side note has an **optional** "ESG and governance" section (`ReportTemplate.optional`): off by
default; the analyst switches it on under "Optional sections" in the editor's View & fields tab (saved as
`ViewOutput.optional_sections = ["esg"]`) before running the agent. It goes before Catalysts and is one
paragraph (`sections.esg_short`): the material factors, say on pay, board independence and leadership, pay
versus performance and voting control, the governance view, and the material E or S topics among the risks
to the price target. No scorecard. The buy-side memo offers no ESG section.

Tests: `tests/unit/stage2/test_esg_governance.py` (readers, agent on offline EDGAR fixtures in
`tests/fixtures/sec/esg/`, failures) and `tests/unit/stage6/test_report_esg.py`.
