# Why the server's memory grew, and what was changed (2026-11-23)

The Adobe dress rehearsal (`docs/reviews/adbe-dress-rehearsal.md`) found the server at about 500 MB after
eight uploads, 700+ MB within 15 minutes and 766 MB during a Stage 4 redraw, on a laptop with 7.7 GB of
RAM and under 1 GB free. Eight PDFs dropped at once (52 MB) never finished.

Measured on that laptop: the app on port 8061 with `ERW_DEBUG=0`, a copy of the real database, the eight
Adobe PDFs (0.3 to 14.6 MB, OCR on six), driven over HTTP by a script that fires the same Dash callbacks
the page does and reads the server process's memory after each step.

Two figures per step, in MB:

- **Committed** (Windows "private bytes"): memory that belongs to the process alone. It does not fall
  when Windows swaps the process out, so it is the figure that shows growth.
- **Resident** (the working set): what is in RAM at that moment. On this machine Windows trims it hard:
  the same server showed 328 MB at one moment and 14 MB a few minutes later with nothing freed. Read it
  as "at most".

## Before and after

"Before" is `origin/main` at `0392a83`.

| Point | Before: committed (resident) | After: committed (resident) |
|---|---:|---:|
| Server started, nothing opened | 659 (328) | 131 (148) |
| After opening each of the six stages | 668 (330) | 142 (149) |
| After each of 8 uploads, one at a time | 671 to 692 | 148 to 163 |
| Highest point during those uploads | 852 | 285 |
| The same 8 files dropped at once | peak 962, one request of 66 s | sent one by one: as the row above |
| After running the agent on all six stages | 730 (307) | 198 (164) |
| After the earnings call was scored (FinBERT) | 1,313 (407) | 188 |
| Highest point during scoring | 1,620 | 285, plus a separate process of about 870 that then exits |

So the server now holds about 150 to 200 MB in normal use, where it held 660 MB before anything was
uploaded and 1.3 GB once a run with a transcript had been opened.

## What was holding it

Ranked by size.

| # | Cause | Size | Fix |
|---|---|---:|---|
| 1 | **FinBERT ran inside the server.** Opening a run starts the earnings-call job (`erw.services.call_auto`), which loaded torch, transformers and the model into the server. The model was dropped 15 minutes later, but a process that has imported torch never gives it all back. | +580 committed, peak +890 | The model runs in a child process (`erw.nlp.finbert_worker.WorkerBackend`) that is stopped when the job's timer fires or after two idle minutes. Same scores: the child runs the same `FinBertBackend`. |
| 2 | **numpy's OpenBLAS reserved a work buffer per CPU thread at import** (plotly and PIL import numpy; the app does no linear algebra). | 364 committed at start | `OPENBLAS_NUM_THREADS=1` is set in `erw/__init__.py` before anything imports numpy (a value already in the environment wins). It applies to every Python that imports `erw`, the test runs included. |
| 3 | **Drawing the page imported torch and transformers.** The sentiment card asks `finbert.available()`, which imported both to see whether they were installed. | 175 resident at first page load | It asks `importlib.util.find_spec` instead: no import. |
| 4 | **Uploads went through `dcc.Upload`**: every dropped file read into one base64 string in the browser, sent in one JSON callback, decoded in the server. Eight PDFs were 70 MB of text held by the browser and about three times that by the server, in one request. | peak +190 for one 15 MB file, +300 for eight at once | The drop box is plain HTML; `assets/doc_upload.js` sends one file per request to `/erw/documents/upload` as a streamed form upload (the web server spools it to disk) and shows "File 3 of 8: reading …". The server reads one upload at a time (`doc_store._ONE_AT_A_TIME`). |
| 5 | **PDF pages, text pages and rendered bitmaps were left to the garbage collector.** A scanned letter page rendered for OCR is 17 MB as a bitmap plus two image copies. | part of the upload peak | `pdf_pages.read_pdf` closes each page, text page and bitmap as soon as it has been read. |
| 6 | **Caches with no size limit**: SEC companyfacts per company (tens of MB each, kept forever although only used for 10 minutes), peer records, Street data, exhibit context, ticker books. | grows with every company opened | `erw.services.bounded.Bounded`: a dict that drops its oldest entry past a limit (companyfacts: 3 companies). |
| 7 | **Lists remembered for sending differences** (`app/components/delta.py`): up to 48 lists of up to 600 KB each, kept as Python objects (about 4 MB each). | up to about 190 (estimate) | Kept as compressed JSON (30 to 50 KB each), unpacked when a difference is computed. |
| 8 | **Exhibit caches** kept 256 built Plotly figures and 128 PNGs. | up to about 150 (estimate) | 64 figures, 48 PNGs (a miss rebuilds the chart). |

Causes 7 and 8 are sized from what one entry weighs times the old limits; this test run, with two
companies and a few minutes of use, did not fill them. Not causes: opening the six stages (about 10 MB
in all) and running the six agents (about 40 MB, most of it SEC data that cause 6 now bounds).

## What did not change

Nothing a stage reads, computes, stores or shows.

- A file read through the new route gives the same stored record and the same result line as before
  (`test_same_result_as_the_callback_path`); the message after a drop is the same text, built from the
  same per-file lines and the same closing sentence about which stages to re-run.
- Documents still live in the run's one store and every stage lists and reads them: checked in the
  browser, a file dropped at Stage 1 is in Stage 2's list when its tab is opened.
- The single-file boxes inside Stage 2 (a broker report, a transcript), Stage 3, Stage 5 and the Street
  chips still use `dcc.Upload`: one small file each, not the path that failed. `doc_store.add_files`
  serves them unchanged.
- FinBERT's numbers are the same: probabilities cross the pipe as JSON floats, which is exact
  (`test_worker_gives_the_same_analysis_as_the_backend_it_wraps`). `ERW_FINBERT_INPROCESS=1` loads the
  model in the server again, as before.
- A cache that drops an entry works it out again from the disk cache or the database.

One visible difference: while files are being read the box shows which file is in progress and the lines
of the files already done, instead of three dots.

## The safety net in the live server

`/healthz` now reports memory:

```json
{"ok": true, "commit": "abc1234", "started": "...", "memory": {"rss_mb": 148.2, "private_mb": 131.0, "peak_mb": 284.8}}
```

On every check (45 s) the supervisor (`scripts/live_server.py`) reads it. When the larger of resident and
committed memory is over the limit it starts a fresh copy of the same commit in the idle slot and switches
over, exactly like a deploy, so the page never goes away. The old copy is stopped once the requests it is
still answering have finished (at least 2 s, at most 180 s; this now applies to ordinary deploys too,
which used to stop the old copy after a fixed 2 s).

- Limit: 600 MB by default. `--memory-limit-mb N`, or `ERW_LIVE_MEMORY_LIMIT_MB` in the environment the
  supervisor is started from; 0 turns it off.
- At most one such restart every 10 minutes. Each is logged in `logs\live.log` with the figure that set it
  off, and `status.json` has `memory_mb`, `memory_limit_mb`, `memory_restarts` and `last_memory_restart`.
- The supervisor is a long-running process: it picks up this change the next time it is started
  (`scripts\stop-live.cmd`, then `scripts\start-live.cmd`). Until then the apps it starts are the new
  code, but nothing watches their memory.

## Keeping it bounded

`tests/unit/perf/test_memory.py` fails when:

- eight synthetic PDFs (scanned pages included) leave the process more than 80 MB above where three
  warm-up files left it (it is 0 MB now; keeping the rendered pages makes it 133 MB). Marked `slow`,
  skipped where the platform cannot report memory;
- the PDF reader leaves a page, text page or bitmap unclosed;
- two uploads are read at the same time, or a Dash callback takes a file's contents from the drop box;
- asking whether FinBERT is installed, or drawing the page, imports torch;
- the default FinBERT backend is not the child process, or the child does not stop when unloaded or idle;
- one of the module-level memos is a plain dict again, or a remembered list is kept uncompressed;
- the supervisor does not restart over the limit, restarts in a loop, or stops an app that is still
  answering a request.

Rules of thumb:

- **A new memo is a `Bounded`**, sized for what one analyst has open, not for everything ever opened.
- **Never import a heavy library to ask whether it is installed** (`importlib.util.find_spec`), and never
  at module level in anything the page layout imports.
- **A model that needs hundreds of MB runs in a child process** that exits when it is done.
- **A file goes from the browser to disk, not through a callback.** Read it once, close what you opened.
- Measure committed memory, not only resident: on a machine short of RAM the resident figure of a
  bloated server looks small.

## Left

- **The FinBERT child holds about 870 MB while it scores** (about two minutes for six documents here),
  then exits. On this laptop that is still a lot for those minutes. A smaller model, or scoring only the
  newest call unless asked, would cut it; both change what is scored, so they are the owner's call.
- **The proxy in the supervisor reads each request body into memory** before passing it on: one 15 MB
  upload is 15 MB there for a moment. Streaming it through would remove that.
- **Reading a large scanned PDF still peaks about 120 MB above the baseline** (the file, the PDF
  library's copy and one rendered page at a time). Running the reader in a child process would take that
  out of the server too; it was not needed to get back to baseline.
- **The five single-file upload boxes** (Stage 2 report and transcript, Stage 3, Stage 5, Street chips)
  still send their one file as base64 through a callback. Small files, so not a problem today; a large
  PDF dropped on the Stage 2 transcript box would cost about four times its size for a moment.
