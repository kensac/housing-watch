# Adapters

An adapter answers one question: what does this source list right now? The
design, including chunking and the Reside and SANEL specifics, is in
[ARCHITECTURE.md](../ARCHITECTURE.md#sources-adapters).

## Rules

- **Pure input to output.** An adapter returns a `models.Result` of
  `Listing`s or `Snapshot`s. It never touches the database, the queue or
  `criteria`. Store every listing the source publishes; the verdict is applied
  at read time, never by dropping rows.
- **Network only through `fetch.py`** (`get`, `html`, `json`, `post_json`,
  `conditional`, `rendered`, `browser`, `pdf_text`). It enforces one request in
  flight per host per worker, a `HW_HOST_GAP` gap between request starts, and
  one render at a time. A direct `httpx` call skips all of that.
- **Deterministic.** No AI, no model calls, no randomness. Parse the source's
  own JSON, HTML, PDF text (`pdftotext`) or OCR (`tesseract`).
- **Fail loudly.** Raise on anything unexpected: a missing header, a count
  that does not match, a page shape you do not recognise. An empty `Result`
  is recorded as "the source lists nothing" and marks every stored listing of
  the source `gone`. Set `min_listings` when a source should never be near
  empty; `fleet.runner.record` refuses a smaller result.
- **Status says what you can do today.** `open`: a vacancy is taking
  applications. `waitlist`: no vacancy, but the list takes names. `closed`: no
  application is taken now, including a unit on hold while earlier
  applications are reviewed. `upcoming` and `unknown` as named. A list that
  takes names is `waitlist` even when its `kind` already says so; only an open
  listing triggers the urgent digest.
- **Borough from the page, `outside_nyc` beyond it.** Set `borough` when the page
  names one (zip, borough, a neighborhood it is sure of); leave it empty otherwise and
  `geocode.py` looks the address up. A listing outside the five boroughs gets
  `outside_nyc=True` and no borough, and is excluded as "outside NYC".
- **Cadence.** `every_hours` defaults to 1 and may not exceed it
  (`test_every_source_runs_at_least_hourly`).
- **Work with an empty cache.** `self.cache` is scratch that saves refetches
  (`fetch.conditional`, `adapters.by_content`, `pdf_cached`). Use
  `adapters.prune` to drop entries for things the source no longer lists.
- **Aggregators point at the real posting.** An adapter that republishes other
  sources' postings sets `aggregator = True` and, on each listing, `official_url`
  to the posting on its own source. The read model then shows the real listing
  in its place (ARCHITECTURE.md, "Aggregators"). Prefer adding the real source
  as its own adapter over enriching the aggregator's copy.
- **Rendering needs byparr.** `fetch.rendered()` and `fetch.browser()` raise
  `NeedsByparr` on a worker without `BYPARR_URL`; the fleet moves the job to
  hetzner. Prefer a plain request when the data is reachable without one.
- **A site that blocks datacenter addresses** (the same 403 for every
  User-Agent from hetzner, oci and transmission, 200 from a home connection)
  sets `queue = "residential"`; see [fleet.md](fleet.md).

## Adding or fixing one

1. Put the parsing in plain functions (`parse_index(html)`,
   `parse_detail(url, html)`) and keep `fetch()` thin around them. Most
   adapters already do; it is what makes them testable offline.
2. Save real responses under `tests/fixtures/<source>/` and test the parse
   functions against them in `tests/test_<source>.py`. Assert concrete units,
   rents and bands, and that a malformed page raises.
3. `HW_INCOME=150000 make show S=<source>` prints what the adapter returns from
   the live site, with verdicts, and stores nothing. It does send real requests
   to the source.
4. Never run `python -m housing_watch run --source ...` against the production
   database to try an adapter. That records a run.
