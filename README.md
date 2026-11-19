# WorkFlow-Optimizer: Equity Research Workbench

AI-assisted equity research workflow for personal research and learning. A research run moves one
company through six stages. Each stage has inherited inputs, extra user inputs, AI proposals with
cited evidence and an analyst review gate. The approved output of each stage feeds the next.
Editing an approved upstream output marks downstream stages **STALE**; nothing is recomputed silently.

Design source: the *Equity Research Workbench: Product & Technical Blueprint* (stack 7.1, repo
layout 7.4, hand-off contracts 2.4, data model 6.6).

## Setup on Windows

1. Install Python 3.12+ and [uv](https://docs.astral.sh/uv/): `powershell -c "irm https://astral.sh/uv/install.ps1 | iex"`
2. Clone and install:
   ```powershell
   git clone https://github.com/Justdoitforever/WorkFlow-Optimizer.git
   cd WorkFlow-Optimizer
   uv sync
   copy .env.example .env   # optional; defaults work
   ```
3. Run the app, then open http://127.0.0.1:8050
   ```powershell
   uv run python -m app
   ```
   The SQLite database is created at `data/erw.db` on first start (Alembic migrations run automatically).
4. Tests and checks:
   ```powershell
   uv run pytest
   uv run ruff check .
   uv run mypy
   ```

## Using it today

1. Research tab: type a question and ticker, press **Start run**.
2. Stage 1 tab: press **New draft / re-run**, fill in the brief form (research type, framing, question,
   company, dates, horizon, deliverables, decision criteria; the checklist shows what the approval rule
   still needs), then **Save draft** and **Approve** on the review-gate bar. The raw JSON is under
   "Advanced". The approval rule for each stage is shown at the top of its tab and enforced on approve.
3. Stage 2 tab: the inherited-inputs column now shows the approved brief. Press **New draft / re-run**
   and edit the stage output (JSON until that stage gets its own form).
4. Go back and change an approved stage with **Save as edit of approved** (a note is required):
   every later stage built on it turns STALE with a banner. Clear it with **New draft / re-run** or
   **Re-approve unchanged** plus a note.

Agents are not wired up yet, so outputs are entered by hand. Each stage's agent is its own piece of work.

## Layout

```
src/erw/              core package, no UI code
  domain/models.py    shared hand-off contract (envelope, statuses, proposals, evidence, claim types)
  domain/stages/      one file per stage: payload schema + approval rule
  db/                 SQLAlchemy tables + Alembic migrations (SQLite)
  services/           runs, approvals (review gate), stale (hand-off + STALE), events, coverage
  agents/             agent interface; one module per stage agent (to come)
  engine/ ingest/ export/ jobs/   reserved for later issues
app/                  Dash UI only: main.py, registry.py, pages/, components/
tests/                unit tests (pytest)
docs/stage-contract.md   read this before working on a stage
```

Personal research for educational purposes only. Not investment advice.
