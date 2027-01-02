# WorkFlow-Optimizer: Equity Research Workbench

AI-assisted equity research workflow for personal research and learning. A research run moves one
company through six stages. Each stage has inherited inputs, extra user inputs, AI proposals with
cited evidence and an analyst review gate. The approved output of each stage feeds the next.
Editing an approved upstream output marks downstream stages **STALE**; nothing is recomputed silently.

Design source: the *Equity Research Workbench: Product & Technical Blueprint* (stack 7.1, repo
layout 7.4, hand-off contracts 2.4, data model 6.6).

## Setup (Windows, Linux)

Works on any Windows or Linux computer with internet access (macOS is not supported or tested); nothing in the repo is tied to one machine. You need
[git](https://git-scm.com/downloads). The setup script installs everything else: it offers to install
[uv](https://docs.astral.sh/uv/), which brings Python 3.12 and the dependencies.

```bash
git clone https://github.com/Justdoitforever/WorkFlow-Optimizer.git
cd WorkFlow-Optimizer
```

| | Windows | Linux |
|---|---|---|
| 1. Set up (once) | double-click **`setup.cmd`** | `./scripts/setup.sh` |
| 2. Start the app | double-click **`run.cmd`** | `./scripts/run.sh` |
| 3. Open | http://127.0.0.1:8050 | http://127.0.0.1:8050 |

Setup asks two questions and saves the answers in `.env` (gitignored, never committed):

* **SEC contact**: your name and email, e.g. `Jane Doe jane@example.com`. SEC EDGAR asks every client for
  this and it is sent to SEC with each request. Without it, 10-K text cannot be downloaded (Stage 2 then
  falls back to the industry pack and your own documents).
* **Analyst name**: recorded on your approvals.

Options: `setup.cmd -Light` / `./scripts/setup.sh --light` skips the optional earnings-call sentiment
model (torch + transformers, a multi-GB download). Every other setting is listed in `.env.example`.

Each computer keeps its own database (`data/erw.db`) and download cache (`data/cache`) inside its clone,
whatever folder the app is started from. They are not synced through GitHub; copy `data/erw.db` to move
your research between computers.

Manual alternative: `uv sync`, copy `.env.example` to `.env` and fill it in, then
`uv run python -m app`.

Tests and checks (see [CONTRIBUTING.md](CONTRIBUTING.md)):

```bash
uv run python scripts/test_changed.py   # while working: the tests for what you changed
uv run python scripts/prepush.py        # before a push: lint, types, the fast test tier
uv run pytest -q --slow                 # everything; CI runs this on every push to main
```

## Using it today

1. Research tab: type a **company name or ticker** (e.g. `costco` or `COST`), optionally a question, and
   press **Start run**. The company is looked up on SEC EDGAR and the Stage 1 brief is pre-filled as a
   draft (name, ticker, CIK, as-of date, horizon, deadline, default deliverables).
2. Stage 1 tab: add your research question and decision criteria (the checklist shows what the approval
   rule still needs), then **Save draft** and **Approve** on the review-gate bar. The raw JSON is under
   "Advanced". The approval rule for each stage is shown at the top of its tab and enforced on approve.
3. Stage 2 tab: **New draft / re-run**, then **Run agent** proposes the EDGAR company profile (industry
   code, listing, fiscal year end, recent filings with links). **Accept all pending** or decide one by
   one, then add peers, drivers and KPIs. Your own articles, documents and URLs go under **Add inputs**.
4. Stage 3 tab: **Run agent** proposes reported history from SEC XBRL (revenue, gross profit, operating
   income, pre-tax income, tax, net income, EPS, D&A, cash from operations, capex, buybacks, dividends,
   balance sheet; 4 years and the latest quarters), one proposal per line item, each fact linked to its
   10-K / 10-Q. Accepting approves those facts; restated periods come as flags; the balance-sheet
   identity check fills `statements_tie`.
5. Stage 4 tab: **Run agent** proposes the base year and opening balance sheet, historical base rates
   and default base / upside / downside assumptions (growth fades from the last reported year to 3%;
   margins and ratios use the 3-year average; weights 50/25/25). Accept, then edit the assumptions grid
   (values in %): the engine in `src/erw/engine` recalculates the income statement, cash flow, balance
   sheet and unlevered free cash flow on every change and runs the model checks. A value far outside
   history is marked ⚠ and needs a reason. **Save draft**, then **Approve**: approval recomputes the
   model and refuses stale statements.
6. Go back and change an approved stage with **Save as edit of approved** (a note is required):
   every later stage built on it turns STALE with a banner. Clear it with **New draft / re-run** or
   **Re-approve unchanged** plus a note.

Nothing an agent finds is approved automatically: it arrives as a draft or a proposal for you to review.
The default assumptions are starting points anchored on history, not a view: replace them with guidance
and your own driver build. Stages 5-6 are still entered by hand.

### Public data (SEC EDGAR)

Free, no API key: `efts.sec.gov` (company search), `data.sec.gov` submissions and XBRL company facts.
SEC's fair-access policy allows up to 10 requests per second and asks for a User-Agent naming you and a
contact email: set `ERW_SEC_USER_AGENT="Your Name you@example.com"` in `.env`. Without it a generic
name is sent; `data.sec.gov` accepts that today, `www.sec.gov` pages do not. Responses are cached under
`data/cache/sec` (gitignored). Prices, consensus estimates and transcripts need a licensed source.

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
docs/target-decoder.md   the Broker targets tab: a price target reverse-engineered
```

Personal research for educational purposes only. Not investment advice.
