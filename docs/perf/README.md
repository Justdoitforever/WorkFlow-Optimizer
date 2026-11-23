# Why the app lagged, and what was changed (November 2026)

Memory (the server growing to 700+ MB, uploads that never finished) is in [memory.md](memory.md).

Measured on the development laptop (Windows 11, Intel i5-12450H, 7.7 GB RAM) with a copy of the real
database (two runs: ADBE and NVDA), the app on port 8061 with `ERW_DEBUG=0`, and a headless Chrome driven
by `scripts/perf/browser_timing.py`. "Seconds" is the time until the page is idle again after an action.

## Short answer

- **The code, mostly.** The server answers every callback in 1 to 250 ms. The time went in the browser:
  Dash's page engine was handed far more work per action than it could do quickly, so the page froze for
  10 to 40 seconds (over 3 minutes on Stage 2) with the server idle.
- **The computer makes it worse, and explains slow starts.** 7.7 GB of RAM with under 1 GB free, 20 GB
  committed, the disk paging constantly (12,000 to 29,000 pages a second, disk queue at 400 to 800%) and
  the CPU at 50 to 60% from other Claude sessions running their test suites (16 Claude processes, 14
  worktrees, 8 virtual environments; no stray app servers). The same action varied up to two-fold from
  one run to the next, and starting the app took 15 s (98 s during one live redeploy), nearly all of it
  reading Python libraries from the busy disk. Closing sessions that are not in use is the cheapest
  speed-up left.
- Not causes: the database (whole callbacks, queries included, take milliseconds), SEC calls (none in
  the page actions timed here; starting a run looks the company up on EDGAR, as designed), fonts, icons
  and style sheets (the page shell is ready in about 2 s), sliders firing while dragged (they already
  fire on release), typing in forms (no callbacks until save), the development web server (it is
  threaded and was never the one waiting), and the live server's redeploys (the old copy keeps serving
  until the new one is ready, though each redeploy loads the machine for a minute or two).

## Ranked causes, with timings

| # | Cause | Fix | Share of the lag |
|---|-------|-----|------------------|
| 1 | Every stage-tab change, run change and page load redrew **all six** stage panels. Each redraw sets off about 12 more callbacks, so one click ran 75 to 110 callbacks. | Only the stage on screen is redrawn; another stage is redrawn the moment its tab is selected (`research.refresh_needed`). | Largest: 30 s to about 5 s on its own |
| 2 | Stage 4's sync callback declared about **500 output properties** (11 settings for each of 44 slider rows). Before running anything, Dash walks every property a pending callback could change and everything that could trigger in turn; one callback this wide made every action near Stage 4 take seconds, and Stage 4 was pending on every tab change because of cause 1. | Row settings nothing listens to are sent with `set_props`, and only for rows that changed; slider and box values are sent only when they differ from what the browser shows (`stage4_forecast.unsent`). 500 properties down to 105. | Stage 4 slider 9.5 s to 0.7 s |
| 3 | **Dash 4.5.0 bug**: redrawing a long list (the agent panel's proposals: about 800 components for a 99-proposal stage) fired one no-op "reset" event per component, and each event re-checked every component on screen. Stage 2 took 35 to 200+ s to open. | Dash 4.5.1 (released 2026-11-19) fixes it. `pyproject.toml` now requires it. | Stage 2 only, but the worst single case |

### Before and after

Seconds until idle. "Before" is `origin/main` at 6c4a747 on Dash 4.5.0. The machine was busy during all
runs, so read these as ranges.

| Action | Before | Dash 4.5.1 only | After (all three) |
|--------|-------:|----------------:|------------------:|
| First page load | 30 to 37 | 44 to 53 | 5 to 9 |
| Stage tab change (1, 3, 5, 6) | 25 to 38 | 29 to 41 | 1.2 to 3.5 |
| Open Stage 4 | 30 | 35 to 48 | 2 to 8 |
| Open Stage 2 (99 proposals) | 35 to 200+ | 40 | 2 to 5 |
| Stage 4 slider, one step | 9.5 | 20 | 0.5 to 1.5 |
| Stage 5 slider, one step | 1.0 to 1.4 | 0.3 | 0.4 to 0.6 |
| Open another run | not measured (see note) | 58 | 9 to 11 |
| Open or close the agent panel | 0.1 to 0.5 | 0.1 to 0.3 | 0.05 to 0.15 |
| Header tab (Coverage, Site Lab, Research) | 0.2 to 1.6 | same | 0.3 to 1.0 |
| Typing in a note box | instant | instant | instant |
| Run agent (server time) | 0.2 to 4 | same | same |
| Run agent, Stage 5, first time in a week | 12 | same | same |
| Callbacks per stage-tab change | 75 | 75 | 17 to 25 |
| Callbacks on page load | 110 | 110 | 65 |

Note: on the unchanged code the test run did not get as far as opening another run within its time
limit, because the Stage 2 tab before it took over 3 minutes.

Server side, unchanged: page layout 0.2 to 0.8 s (421 KB), any callback 1 to 250 ms, one Stage 4 slider
step (recalculate three statements and redraw the tables) about 20 ms. "Run agent" is real server work:
Stage 3 reads the company's filings (4 s for NVDA) and Stage 5 downloads Damodaran's equity-risk-premium
sheet once a week (4 s of the 12 s). Both now show the busy bar below while they run.

## What did not change

Nothing a stage computes, stores or shows. Checked in the browser after the change: all 44 Stage 4 slider
rows (value, range, marks, lock, hint, label, shown or hidden) equal what the server computes, for both
runs, after tab changes and after run changes; every stage of both runs, Coverage and Site Lab open with
no browser errors.

Two additions:

- **A busy bar.** A thin bar runs across the top of the page while it waits for the server for more than
  0.4 s (`app/assets/busy.css`), so a slow action no longer looks like a frozen page.
- **A safeguard.** Each stage panel remembers which run it was drawn for. A button pressed in the instant
  before a panel refreshes for a newly opened run is not applied to that run; the panel refreshes and
  says so. (Before, a panel could still show the previous run, with its Save and Approve buttons live,
  while the page spent its 30 s refreshing after another run was opened.)

## Keeping it fast

`tests/unit/perf/test_page_speed.py` fails when:

- a callback touches more than 150 component properties (the widest is now 105);
- a tab or run change would redraw a stage that is not on screen;
- Dash is older than 4.5.1;
- one Stage 4 slider step takes the server more than 2 s (it takes about 20 ms).

Rules of thumb for new callbacks:

- Outputs that match many components (`ALL` patterns) multiply: 11 properties on 44 rows is 484. Send
  properties that nothing listens to with `set_props`, only when they change.
- Do not add `research-run` or `research-stage-tabs` as an input to a per-stage (`MATCH`) callback unless
  it returns early for stages that are not on screen: it runs six times.
- Measure in the browser (`scripts/perf/browser_timing.py`). Server timings looked fine throughout.

## Second pass: document lists and Stage 4 chips

- **Document lists.** Each stage's list of research documents was redrawn for all six stages on every
  run change, and for no stage when a tab was opened, so a document added at Stage 1 did not show in
  Stage 3's list until the run was reopened. The list is now re-read from the run's one document store
  whenever its stage is drawn (`doc_store.list_needed`): only the stage on screen, and every time a
  stage is opened. Checked in the browser: a file uploaded at Stage 1 is listed at Stages 2 to 6 as each
  is opened, with no reload, and the lists follow the open run.
- **Stage 4 Street chips** are no longer drawn at page load; they are drawn when Stage 4 is. Checked
  against the server's values for both runs (12 chips each, identical).

| | Before this pass | After |
|---|---:|---:|
| Callbacks on page load | 65 | 59 |
| Callbacks when another run is opened | 37 | 27 |
| Callbacks per stage-tab change | 17 to 24 | 19 to 26 (the opened stage's list is now re-read) |
| First page load | 7.5 s | 7.5 s |
| Open another run (on Stage 2) | 11 to 14.5 s | 10 s |

So: a small gain when opening a run, none on first load, and two more callbacks per tab change. The
time left is the visible stage's own content, not background refreshes. What it did fix is documents
carrying over between stages without a reload.

## Accept, Reject and Remove (third pass, 2026-11-21)

Measured the same way (port 8067, a copy of the database, headless Chrome), on the ADBE run's Stage 2
(34 proposals, 30 pending) and the NVDA run's Stage 3 (56 proposals holding 1,282 figures).

### What one click used to do

- **It resent and redrew two whole lists.** One Accept on a Stage 2 row sent back the agent panel's whole
  proposal list (220 KB, about 1,500 components, drawn even though the panel was closed) and then, in a
  second round trip, all four sections (130 KB). Seven callbacks in all.
- **A decision in the agent panel redrew the whole stage panel**: 13 callbacks, including the inherited
  view, the key questions and the version comparison, none of which a decision can change.
- **Every read of a stage loaded all its versions and one database row per citation.** A decision on
  Stage 3 took 100 ms on the server, and "Accept all" did a full save and re-read of the stage per
  proposal: 6.7 s for 53.
- **The browser's own cost per update grows with what is on screen.** A CPU profile of one click showed
  Dash re-checking every mounted component after every update, so the hidden cards made each of the
  seven callbacks slower.

### What changed

| Change | Where |
|---|---|
| Only the newest version of a stage is read; evidence is read in one query, not one per citation. | `erw/services/repository.py` |
| Bulk accept, bulk reject and "Accept verified" are one transaction (`StageWorkflow.decide_proposals`); each proposal keeps its own feedback row and review event. | `erw/services/approvals.py`, `agent_runs.py`, `verify.py` |
| The browser is sent only what changed in a list (one card out, one row moved, a count), as a `dash.Patch` computed against the list it was last sent. | `app/components/delta.py` |
| The agent panel's cards are drawn only while the panel is open. | `agent_panel.list_for`, `_draw_list` |
| The changed row or card comes back in the first answer, not the second. | Stage 2 `_act`, agent panel `_row` |
| A decision no longer rebuilds the inherited view, inputs list, version list, agent's last run or field filter; a rejection outside Stage 2 leaves the payload box (and so the stage's form) alone. | `research.lean`, `research.decided_only` |
| The clicked row shows "Accepted · saving…" at once, in plain JavaScript. | `app/assets/decide.js` |

### Before and after

Seconds from the click until the row or card has changed on screen.

| Action | Before | After |
|---|---:|---:|
| Stage 2 row: Accept | 1.6 to 2.1 (4.9 the first time) | 0.5 to 0.7 |
| Stage 2 row: Reject | 1.8 | 0.5 |
| Stage 2 row: Remove | 1.6 | 0.7 |
| Agent panel card: Accept or Reject | 0.95 to 1.05 | 0.75 to 1.0 |
| "Accept all shown", 18 proposals (Stage 2) | not measured | 0.6 |
| "Accept all shown", 53 proposals (Stage 3) | over 6.7 (server alone) | 1.7 |
| Callbacks per Stage 2 row click | 7 | 6 |
| Callbacks per agent panel decision | 13 | 8 |
| Sent back per Stage 2 row click | 360 KB | 6 KB |
| Server, one decision, Stage 3 | 103 ms | 38 ms |
| Server, read a stage, Stage 3 | 104 ms | 25 ms |
| Server, "Accept all" 53, Stage 3 | 6,726 ms | 195 ms |
| Opening the agent panel (Stage 2) | 0.13 | 1.1 to 1.4 |

The last row is the cost: the cards are now drawn when the panel is opened instead of with the stage, so
opening it takes about a second. In exchange every action with the panel closed has half as much on
screen to re-check.

### What did not change

A decision is saved the moment the click reaches the server, through `StageWorkflow.decide_proposal` as
before (feedback log, review events, evidence). Nothing was made lazy on the write side: there is no
deferred save, recompute or stale marking, so the next stage reads accepted inputs exactly as before.
Checked in the browser on both runs: after a series of Accept, Reject, Remove and agent-panel decisions
the page is identical to a fresh reload; after approving Stage 2, the Stage 3 draft inherits exactly the
approved output. `tests/unit/perf/test_accept_speed.py` covers persistence, carry-over to the next stage,
stale marking, one feedback row per proposal in bulk, the number of queries per read, and that a patch
always produces exactly the new list.

### Rules of thumb from this pass

- **Do not add a pattern-matching callback per row.** A clientside `MATCH` callback on each of 60 rows
  (tried here for the click feedback) made opening Stage 2 take 8 s instead of 2. Per-row behaviour that
  needs no data belongs in a plain script (`decide.js`).
- **Keep what is not on screen off the page.** Hidden components still cost on every update.
- **A callback that writes a list sent as differences must write its signature too**
  (`pid("sent")` for the proposal list, `s2-sent` for the Stage 2 sections; `None` when it writes
  the list whole, as with `stage_panel.proposals_view`). The counts follow that signature.
- **Never use a long list as a callback's Input or State.** The browser uploads it whole each time.

### With the agent panel open (fourth pass, 2026-11-22)

Three more costs of a decision made in an open panel, found with per-callback server timing:

- **The two count callbacks uploaded the whole card list.** "N pending" on the Agent button and "Accept
  verified (N)" listened to the list itself, so the browser sent all of it back (200 KB on Stage 2,
  600 KB on Stage 3) twice per decision, and on every stage draw. They now listen to the list's
  signature (`pid("sent")`), a 20-character value written whenever the list is.
- **The list was built and walked twice.** The row callback already answers with the list; the stage
  callback then built the cards again and sent an empty patch, which still made the browser walk the
  whole list. It now leaves the list alone (`listed` on the tick), and an unchanged list sends nothing.
- **The "saving" dimming used `:has()`**, which the browser re-evaluates over the list; it is a class
  on the row now.

| | Before this pass | After |
|---|---:|---:|
| Server, stage callback after a panel decision (Stage 2) | 116 ms | 16 ms |
| Uploaded per panel decision (Stage 2) | 440 KB | 35 KB |
| Browser busy per panel decision, 29 cards open | 1.6 to 1.9 s | 1.4 to 1.7 s |
| Click until the card has gone | 0.75 to 1.0 s | 0.65 to 1.0 s |

So the server and network share is now small, and the visible time moved little: with the panel open
the time is the browser re-checking every card on screen after each of the 7 or 8 callbacks a decision
sets off. Two things were tried and dropped: `content-visibility: auto` on the cards (a small gain, but
it clips the Reject menu) and one callback for all Edit buttons instead of one per card (no measurable
gain).

### Left

- **An open panel costs in proportion to the cards on screen** (about 45 components a card). The one
  change that would cut it is drawing only the first few cards of each group, with "Show all", so a
  decision costs the same on 10 proposals as on 60. That changes what the panel shows, so it is left for
  the owner to decide.
- Five small follow-up callbacks still run after each decision (counts on the Agent button and stage
  tabs, "Accept verified", the table editor's field list, the sections' no-change check).

## Left for later

- **First load is still 5 to 9 s and opening another run about 10 s.** Most of what is left is the stage
  on screen drawing its own content (see "Second pass" below for what was tried).
- **Stage 4 opens in 2 to 8 s** (it has the most components: 44 slider rows, a grid, five statement tabs).
- **Stage 5's form** sets 30 properties from one callback and each change recomputes the valuation: 0.5 s
  per slider step now, the next thing to look at if it grows.
- **Stage 1's form callback** touches 47 properties: fine today, watch it.
- **Start-up** (15 s here) is mostly the machine: imports are read from a disk that is busy paging.
- **"Run agent" on Stages 3 and 5** takes 4 to 12 s of real work. It could run in the background with a
  progress note; today it shows the busy bar.
- **A production web server (waitress)** was considered and not added: the server was never the
  bottleneck, so it would add a dependency for no measured gain.
- **`dash_table.DataTable`** (the Stage 4 assumptions grid) is deprecated by Dash in favour of AG Grid,
  which the app already uses elsewhere. Not a speed problem today.

Nothing was removed: no dead code or duplicate callbacks turned up that could be proven unused.
