# Earnings call, found and scored automatically

Code: `erw/ingest/earnings_release.py` (EDGAR), `erw/nlp/call_analysis.py` (sections, speakers, topics),
`erw/services/call_auto.py` (sourcing order, cache, background job, proposal),
`app/components/call_auto_view.py` (status line and the cards under Stages 2, 3, 4 and 6).

## Where the text comes from

| Order | Source | What it is | Coverage |
|---|---|---|---|
| 1 | A transcript uploaded to the run (newest by call date) | The full call: prepared remarks and Q&A, by speaker | Only what the analyst has |
| 2 | SEC EDGAR, the latest 8-K Item 2.02 and its EX-99 exhibits | The earnings press release; for some companies also the CFO's commentary or prepared remarks | Every US company that reports results. **Not the call: no Q&A, no analyst questions** |

When only (2) is available the result is labelled "Press release, not the full call" everywhere it is
shown, and the card asks for the transcript. A transcript dated within 10 days of the latest release is
taken as that quarter's call; an older one does not hide a newer release.

Not used:

- **Free transcript sites.** The ones that publish full transcripts free of charge forbid automated
  collection in their terms of use, and several sit behind bot protection. They are not scraped.
- **Company investor-relations pages.** Some companies post a transcript or prepared remarks, but every
  site is laid out differently and many are served by vendors that block automated requests. There is no
  general, reliable way to read them, so the analyst downloads the file and uploads it (source 1).
- **Paid transcript APIs** (Financial Modeling Prep, API Ninjas, Finnhub, Benzinga, Quartr, FactSet and
  similar; Alpha Vantage lists an earnings-call transcript endpoint that needs a key). Each needs a signup
  and an API key, and prices were not confirmed. None is wired in: adding one is the owner's decision.

Edge cases: a company with no recent 8-K Item 2.02 (a new listing, a foreign filer on Form 6-K) gets a
message saying so; a 2.02 filing that is not a results release (it names no quarter or year in its
opening) is skipped; exhibits over 1.5 MB (financial supplements) and slide text are not read.

## What runs, and when

- Opening a run starts a background job (`call_auto.ensure`); the page is not blocked. A line under the
  run box says what it is doing. It runs again when a document is added to the run, and at most every
  30 minutes while a run stays open (EDGAR's filing list is cached for six hours).
- Each call is scored once and cached per company and call in `data/cache/call_sentiment/<TICKER>/`.
  The latest release and the three before it are scored, for the change in tone.
- FinBERT loads on first use, on CPU, with at most four threads, and is dropped from memory 15 minutes
  after the last job. `ERW_CALL_AUTO=0` turns the job off; `ERW_CALL_EXPLAIN=4` adds word-level reasons
  for the strongest sentences (slow: about as long again as scoring).

## What it produces

- Tone overall, by section (prepared remarks, Q&A, press release, CFO commentary), by speaker and by
  group (management, analysts, written company text), and for guidance-type sentences.
- Tone **by topic**. Topics are the run's Stage 2 drivers, KPIs, factors and segments, then the drivers
  and KPIs of its industry templates (`industry_library.json`); nothing is hard-coded. A topic no
  sentence mentions is listed as not discussed.
- The most positive and negative sentences with their location, and the change from the previous call
  of the same kind.

## How it reaches the stages

- The release is added to the run's document store (marked as fetched automatically), so every stage's
  agent can read and cite it.
- A Stage 2 proposal (`earnings_call_sentiment`, claim type `ai_generated`, with evidence) is added when
  Stage 2 has an open draft. An approved Stage 2 is not reopened: the card has a "Send to Stage 2 as
  proposal" button instead. Nothing is written into a stage's output without the analyst accepting it.
- Cards under Stage 2 (tone by driver and KPI), Stage 3 (results commentary, trend), Stage 4 (guidance
  tone by driver) and Stage 6 (evidence summary) read the cache and are drawn only for the stage on
  screen. Once accepted in Stage 2, the exhibit "Earnings-call tone by topic" is offered in Stage 6, and
  the Coverage page shows the latest reading.

## Limits

FinBERT scores the tone of each sentence's wording. It does not check facts, does not know whether a
result beat expectations, and can read cautious phrasing as negative. A press release is written to
sound positive, so its tone is best read against the same company's earlier releases, not as a level.
