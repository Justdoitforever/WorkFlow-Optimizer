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

## Competitors named on calls, five years back

Code: `erw/ingest/call_history.py` (EDGAR, five years), `erw/services/competitor_scan.py` (gather, extract,
score, cache, background job), `app/components/competitor_scan_view.py` (card under Stage 2).

- **Sources**: every transcript the analyst uploaded (earnings calls, conference and investor-day
  transcripts, company presentations), then SEC EDGAR back five years: results 8-Ks (Item 2.02), and
  Item 7.01 8-Ks and Form 425s that carry a transcript or prepared remarks. EDGAR's `submissions` file
  lists about 1,000 filings, so its older pages are read too (JPM's runs out in under a year). No
  transcript website and no paid API is used; years with no call text are stated as gaps.
- **What counts**: a company named after a competition cue ("compete with", "versus", "share from",
  "displacing", "win rates against", "takeouts of", "replacing") or in a sentence about competition,
  resolved with the peer reader's guards (`stage2_peers.Resolver`). Table rows and boilerplate are left
  out (`doc_screen.kind`). People who speak or are quoted are never companies; a name the call uses three
  times or more outside talk of competition (the company's own product) counts only after an explicit cue;
  a cue word inside a title ("Marvel Rivals") is not a cue. "Q -" / "A -" speaker labels are read as
  analyst and management.
- **Score**: per call, the strongest mention (management 1.0, the company's written text 0.8, an analyst's
  question 0.35; implicit context 0.6), halving every two years of age, summed over calls. Management-named
  first. Trend: "new" (first named in the last two years of a longer window), "dropped" (not in the last two).
- **Where it goes**: Stage 2's Suggest from sources reads the cached scan: management-named competitors join
  the management tier with quote, call date and speaker; private ones have no ticker (no multiples). Stage
  5 comps take Stage 2's peers as before; Stage 6's competition paragraph says which competitors management
  names on its calls, with the latest quote and date.
- **Switches**: `ERW_CALL_SCAN=0` turns off the background scan and the agent's reading of the cache
  (`tests/conftest.py` sets it). Rebuilt when older than 7 days or when a transcript is added.
- **Measured (2026-12-27, real EDGAR)**: ADBE, CRWD, JPM and COST furnish press releases, not calls, for
  most years (NVDA furnishes CFO commentary). With the two uploaded ADBE transcripts and two EDGAR Form 425
  transcripts (Adobe 2022, CrowdStrike 2026), management names no competitor company: Adobe calls Microsoft
  and Google partners, CrowdStrike says "a competitor" and is acquiring Zscaler. Coverage of five years of
  calls needs the transcripts uploaded, or a paid transcript source the owner approves.

## The company's own investor-relations site

Code: `erw/ingest/ir_site.py`; used by `competitor_scan.gather` as the third source (after uploads and EDGAR).

- **Finding the site**: EDGAR's `investorWebsite` / `website` fields, then the IR links in the company's
  own filed releases (`ir.`, `investors.` hosts, `/investor-relations` paths), then the corporate home
  page's "Investors" link. Standards bodies, regulators, webcast hosts and press wires are never taken
  for the company's site.
- **Only where automated access is allowed**: every host's `robots.txt` is read first. A path it
  disallows is never fetched; a robots.txt that answers 401/403 or cannot be read stops the reader for
  that host (unknown is not "allowed"); a comment forbidding robots or automated means counts as a
  prohibition, and its crawl delay is kept (2 s minimum). Then the site's terms of use, linked from the IR
  or home page: a sentence forbidding robots, spiders, scraping, crawling, data mining or automated means
  (including an item in a "you agree not to:" list) stops it, and the note quotes that sentence. Terms
  that cannot be found or read stop it too. Nothing works around a block.
- **What is read**: links whose text or address says transcript, prepared remarks or call script, from
  the IR home page and pages of results, earnings, events or archives on the company's own domain (two
  links deep, at most 30 pages; archives for years before the window are skipped). Each document must
  read as a call (operator, Q&A, prepared remarks) and carry a date; undated ones are left out and counted
  in the notes. Documents of one day are one call. An IR copy of a call already read from an upload or SEC
  is not counted twice.
- **Cache**: `data/cache/ir/<host>/`, pages for a day, documents for 30 days. `ERW_IR_SITE=0` turns it off.
- **Gaps** are stated by the scan's coverage line ("Call transcripts found for 2025, 2026 … No call
  transcript for 2022 to 2024"); nothing is proposed for those years.

## Alpha Vantage transcripts (the owner's free key)

Code: `erw/ingest/alpha_vantage.py`; used by `competitor_scan.gather` (every quarter in the window) and
`call_auto.find` (the latest release's call). Key: `ERW_ALPHA_VANTAGE_KEY` in `.env`; without it the source
is off.

- **Which quarters**: Alpha Vantage indexes calls by fiscal quarter ("2024Q2" = Adobe's "Q2 FY 2024" call)
  and gives no date, so only quarters the company's own SEC results filings name are asked for, each dated
  by that filing (the first, when an amendment names the quarter again). Nothing else is guessed.
- **Only when the analyst asks**: the background jobs (competitor scan, latest-call reader) read Alpha
  Vantage's cache only and never send a request. Quarters not fetched yet are listed on the Stage 2
  competitor card with a "Fetch from Alpha Vantage (N quarters)" button; pressing it opens a confirmation
  that says how many of today's free requests it uses. Only after OK does a fetch run (newest quarters
  first), then the scan and the latest-call reader read the new transcripts.
- **Budget**: free tier 25 requests a day, about one a second. Requests are counted per day in
  `data/cache/alphavantage/_usage.json`; transcripts are cached for good, "no transcript" for 30 days. A
  "slow down" or limit reply stops the run, and the quarters left stay on the button (never noted as having
  no transcript) for another day. Five years of one company is about 20
  requests, so a new company takes a day or two the first time and nothing after.
- **Precedence**: an uploaded transcript of the same call wins; an Alpha Vantage transcript replaces the SEC
  press release or prepared remarks of that day; an IR-site copy of the same call is dropped.
- **Terms** (read 2026-12-27): the free key is for personal, non-commercial use; nothing against keeping
  responses locally. The key is never written to the cache, notes or links.

## Named as a competitor by others (other filers' 10-Ks)

The background competitor scan also runs `erw.ingest.competitor_mentions.named_as_competitor` (free-data's
EDGAR full-text search) and keeps the result as `named_by_rivals` in the scan cache. Stage 2's Suggest
from sources proposes each filer whose own 10-K names the company in a competition sentence: document
tier (after management and analysts), the sentence read in that filing as the source, locator
"Rival's own 10-K: …". Stage 6 says "X names the company as a competitor in its own 10-K" and never counts
it as the company's own 10-K. A failed search proposes nobody and says so; filings over the search's read
limit are counted ("the list may be incomplete").
Measured 2026-12-27: ADBE 9 (DocuSign, Braze, Dropbox, Klaviyo, OneSpan, ON24, Getty, Oculus, VisitIQ),
CRWD 3 (Fortinet, Qualys, SideChannel), COST 1 (BJ's), JPM 0.
