# Why the app lagged, and what was changed (November 2026)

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
