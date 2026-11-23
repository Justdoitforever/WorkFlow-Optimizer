# Stage contract

How the six stages connect, and how to work on one stage without touching the others.
Source: blueprint sections 2.4 (hand-off contracts), 6.3 (versions) and 6.6 (data model).

## 1. The envelope

Every stage output is a `StageOutput` (`src/erw/domain/models.py`), stored as one row in
`stage_output` per version:

| Field | Meaning |
|---|---|
| `output_id`, `run_id`, `stage`, `version` | identity; `version` counts up per run and stage |
| `status` | `draft`, `in_review`, `sent_back`, `approved`, `stale`, `superseded` |
| `payload` | the stage's own output, validated by its payload model |
| `input` | `StageInput`: `inherited`, `overrides`, `user_inputs` |
| `parent_output_ids` | the exact approved upstream versions this version was built on |
| `evidence_ids` | evidence behind accepted proposals |
| `proposals` | agent proposals with evidence, each accepted / edited / rejected |
| `approved_by`, `approved_at`, `note` | gate record; `note` holds send-back, edit or STALE reason |

A version's payload, input and parents are frozen once it leaves `draft` (database trigger), and
`stage_output` rows are never deleted.

## 2. Hand-off

Stage N's `input.inherited` is a copy of the **approved** payloads of every earlier stage, keyed by
stage key:

| Stage | Key | Payload model | File |
|---|---|---|---|
| 1 | `brief` | `ResearchBrief` | `domain/stages/stage1_brief.py` |
| 2 | `business` | `BusinessView` | `domain/stages/stage2_business.py` |
| 3 | `history` | `HistoryView` | `domain/stages/stage3_history.py` |
| 4 | `forecast` | `ForecastView` | `domain/stages/stage4_forecast.py` |
| 5 | `valuation` | `ValuationView` | `domain/stages/stage5_valuation.py` |
| 6 | `view` | `ViewOutput` | `domain/stages/stage6_view.py` |

So Stage 4 reads `input.inherited["history"]["facts"]`, and so on. `input.overrides` (same keys)
are stage-local edits to inherited values; they never change the upstream record. A stage cannot
start until every earlier stage has an approved output.

## 3. Review gate

All transitions go through `erw.services.StageWorkflow`:

| Action | Method | Rule |
|---|---|---|
| start / refresh | `create_draft` | upstream approved; pulls fresh inherited input; carries payload, overrides, user inputs |
| edit draft | `update_draft`, `add_user_input` | draft only |
| agent output | `add_proposals` | proposals never touch the payload directly |
| per proposal | `decide_proposal` (accepted / edited / rejected) | writes the value at `target_path` (a path ending `[]`, e.g. `facts[]`, appends to that list); logs to `feedback_log` |
| submit | `submit` | parents must still be the current approved upstream |
| approve | `approve` | parents fresh, no undecided proposals, stage approval rule passes |
| send back | `send_back` | note required; logs to `feedback_log` |
| edit after approval | `edit_approved` | note required; new approved version; downstream goes STALE |

Approval rules (blueprint 2.4) live in each stage file's `rule_issues`:
1 all fields filled and 2+ decision criteria; 2 every driver and KPI has a definition and source
(any number of peers, including none: a thin peer set is an information line, not a blocker); 3 no open High flags, all facts decided, statements tie; 4 checks pass,
outliers justified, case weights sum to 100%; 5 checks pass or overridden with a reason, method
weights sum to 100% per case; 6 no AI-generated or unevidenced claims, disclaimer present.

## 4. STALE

When a stage gets a new approved version, every live output whose `parent_output_ids` contains an
earlier version of that stage becomes `stale`, with a note naming what changed. Nothing is
recalculated. The analyst picks one of two exits:

* `rerun_on_new_inputs`: a new draft on the new upstream; the agent re-proposes.
* `reapprove_unchanged(note=...)`: same payload, re-approved against the new upstream.

A stale stage cannot be approved and cannot feed later stages until it takes one of these exits.

## 5. Events and feedback log

Every decision on AI output writes a `feedback_log` row (`decision` in accepted / edited / rejected /
sent_back, `reason_code` in wrong_number / missing_source / bad_judgment / off_scope / other,
`decided_at`). `erw.services.events.subscribe(fn)` delivers a `ReviewEvent` after each commit.

## 6. Working on one stage in parallel

Own these files for stage N and nothing else:

* `src/erw/domain/stages/stageN_*.py`: payload model and approval rule (keep field names stable once
  later stages read them; add fields freely)
* `src/erw/agents/stageN_*.py`: a `StageAgent` registered with `erw.agents.base.register`
* `app/pages/stageN_*.py` (optional): a richer panel; until then the generic panel in
  `app/components/stage_panel.py` is used
* `tests/unit/stageN/`
* new tables: their own module in `src/erw/db/` and their own Alembic revision

Change `domain/models.py`, `services/` or this document only with a note in the commit message,
since every stage depends on them.
