# Architecture

housing-watch is five layers. Each depends only on the layers above it, so they can change independently.

```
adapters/  parse.py  fetch.py      SOURCES   what does each source list right now?  -> models.Result
eligibility/                       RULES     is a unit eligible for the profile?    (pure, read time)
orm.py  db.py  alembic/            STORE     raw facts + change events in Postgres  (no verdicts)
fleet/  worker                     FLEET     who fetches what, when, from which IP  (Procrastinate)
queries/  notify/  web/ frontend/  READ      what changed, what fits                (UI, email)
```

`lint-imports` (in `make check` and CI) enforces this: the contracts in `pyproject.toml` forbid adapters
from importing the store, criteria, the fleet or readers; `eligibility/` from the store, network or fleet; the
store from criteria, the fleet or readers; and web and MCP from the fleet. A module that moves package
moves in its contract in the same PR.

## Sources (adapters)

- One module per source in `adapters/`, or a package when part of a source stands on its own (a
  page parser, a table-image reader). An adapter is pure input → output: it fetches through
  `fetch.py` and returns `models.Result` (`Listing`s with units and bands, or `Snapshot`s of
  unstructured pages). It never touches the database, the queue or criteria.
- `fetch.py` is the only network access. It enforces politeness per site and per process: at most
  one request in flight to a given host from one worker (a lock per host), a minimum gap between
  request starts (`HW_HOST_GAP`, 0.5 s), and one byparr render at a time. Threads inside a worker
  therefore never multiply the rate one site sees from one IP.
- Big sources can opt into chunking (`chunks()`, `fetch_chunk()`, `merge_cache()` on `Adapter`, plus
  `parallel`). The default is a single chunk, so an adapter that doesn't opt in is untouched.
- An adapter that calls `fetch.rendered()` needs byparr, which only hetzner has. Its tasks go to the
  `byparr` queue (see Fleet).
- Chunk caches: each chunk gets a copy of the planned cache and hands back the top-level keys it
  changed; the default `merge_cache()` applies those in chunk order. An adapter whose chunks write
  into one shared nested key must override `merge_cache()`.
- Paged sources (Reside, SANEL; `parallel = 4`, one in-flight request per worker IP) read their index
  in `chunks()`, deal only the pages due for a fetch over up to `parallel` chunks of at least
  `CHUNK_LEAST` (25) with `adapters.spread()`, and deal the cached rest over the same chunks, so the
  merged Result is still the whole source. The plan travels in `cache[PLAN]` (never saved). Every page,
  and every SANEL official document (`doc:<key>`), is its own top-level cache key, so chunk deltas
  never overlap. A cold Reside run is 4 chunks of ~530 pages; a run with few changed pages is one chunk,
  recorded inline. SANEL's sitemap drops and re-adds pages between reads (it keeps two records for some
  buildings), so a page missing from it is served from the cache until it has been missing for `MAX_AGE_H`
  (the cache entry's `absent`), and only then goes. Reside's Yoast sitemaps are built on request and its
  origin can stall one of them past the read timeout for hours, so each sitemap's last good read is kept
  (`_sitemaps`) and stands in for up to a quarter of them; the index and a sitemap never read must be live.
- Reside's unit pages are often stale (no status label at all, or "Open Market" on a unit nobody can
  apply for), so its application form decides: `chunks()` reads the form's "Add unit" picker with a
  headless browser (`fetch.browser()`, Playwright; `NeedsByparr` sends planning to hetzner) into
  `cache["_form"]`, and every chunk marks a unit open if the form offers it, else `unknown` (verdict
  possible). A failed read keeps the last list for 12 h, then statuses fall back to the page labels.
  A label matches by address and unit number, or by rent on a page naming no unit (some labels name a
  size: "Apt 1 BR"); on a multi-unit page the units whose rents the form no longer lists are taken. Addresses
  match when only one side names the street suffix ("1975 Madison – OM" and the form's "1975 Madison Ave"),
  never across two different suffixes.
- Reside often posts a building twice: a "units still available" page with only a rent, a household range and an
  income range, and a page per unit that names its size. A unit of unknown size takes the size another page of
  the same building (house number and first street word of the title) gives a unit at the same rent, read from the
  cached pages in each chunk, so it is applied like the form: to the chunk's output, never to the cache.

## Rules (eligibility)

`eligibility.listing_verdict(listing, profile)` → eligible / possible / excluded with a reason. Pure
function of a `models.Listing` and the profile in force (`profiles.current`: the `profile` row the owner set,
else the `HW_*` env vars); verdicts are never stored, so changing the profile re-judges everything.
A listing an adapter marks `outside_nyc` (its address is beyond the five boroughs; its borough stays empty) is
excluded as "outside NYC". A unit of unknown size with income bands is judged by the sizes HPD occupancy allows
for its bands' household range (`parse.occupancy_sizes`): as a wanted size when the profile takes all of them,
excluded when it takes none, possible otherwise. The stored size stays unknown.

## Store (Postgres, SQLAlchemy 2.0, Alembic)

- `orm.py` is the schema: `listings → units → bands`, `snapshots`, `events`, `runs`, `source_state`,
  `adapter_cache`, `chunk_results`, `fleet_workers`, `saved_views`, `commutes`, `geocodes`, `tracker_rows`, `tracker_events`,
  `tracker_links`, `listing_overrides`, `profile`. A listing with an override is stored as the source's values with
  the owner's patch over them (`overrides.py`); `listing_overrides.raw` keeps the source's own values, refreshed
  by every run, so filters, verdicts, events and the digest all see the corrected listing. Alembic owns all DDL, Procrastinate's included (revision 0002 runs
  its `SchemaManager.get_schema()`). Workers run `alembic upgrade head` at start under a Postgres
  advisory lock, so any worker can migrate. A Procrastinate upgrade that ships SQL migrations needs a
  new revision that applies them; `tests/test_fleet.py::test_procrastinate_schema_is_current` fails
  until it exists.
- `mapping.py` is the only `models` ↔ `orm` translation. `db.py` is the write path: `record_listings`,
  `record_snapshots`, `load_listing`, run and source-state bookkeeping, cache load/save, chunk results.
  Change detection (fingerprints → `new` / `changed` (detail `before`/`after`) / `closed` / `gone` /
  `reopened`, `watching` / `page_changed`, `source_failed` / `source_recovered`) lives here and only here.
  `record_listings` also stamps each unit with the HUD chart its printed caps match (`eligibility.ami.stamp`) when the
  adapter set none; a unit whose chart year alone moved is rewritten without an event.
- Events from a source's first successful run carry `detail.baseline = true`: they describe what was
  already listed, not a change, and the digest collapses them.
- `fleet/runner.py` records one run in one transaction: listings, snapshots, cache, `runs` and `source_state`
  land together or not at all.
- One database: `housing-watch-db` on hetzner, reachable over the tailnet. `HW_DATABASE_URL`
  (`postgresql+psycopg://...`) everywhere.

## Fleet (Procrastinate)

The job queue is [Procrastinate](https://procrastinate.readthedocs.io/) on the same Postgres: it
provides `SKIP LOCKED` claiming, LISTEN/NOTIFY, periodic tasks, `queueing_lock` dedupe, `lock`
serialization, retries and worker heartbeats. Its tables (`procrastinate_*`) are not in `orm.py`.

- **Code:** the `fleet/` package. `fleet/__init__.py` is its public surface (`work`, `run_inline`,
  `fetch_all`); `tasks.py` is the Procrastinate app and its tasks, `runner.py` runs and records one source,
  `metrics.py` is the exporter. `__main__.py` is only the CLI: one short function per subcommand.
- **Workers** are the same image on every host: `python -m housing_watch worker`. `HW_WORKER_NAME`
  names the worker (the host); each worker upserts itself into `fleet_workers` every 30s, because
  Procrastinate's own workers table has no name. Each worker runs `HW_WORKER_CONCURRENCY` threads; politeness is in
  `fetch.py`, so that is safe.
- **Queues:** `sources` (every worker), `byparr` (workers whose `HW_WORKER_CAPS` include `byparr`, i.e.
  hetzner) and `digest` (cap `digest`: the worker with the profile and SMTP credentials, also hetzner).
  A task that hits `fetch.rendered()` on a worker without `BYPARR_URL` raises `fetch.NeedsByparr`; the
  retry strategy moves the same job to `byparr`, and `source_state.queue` remembers it so later runs
  start there.
  `residential` (cap `residential`: a worker on a home connection, optiplex) is for a source whose site
  refuses datacenter addresses; the adapter names it (`Adapter.queue`), and `tick` sends its runs there
  ahead of any learned queue.
- **Tasks:**
  - `tick` (periodic, every minute; Procrastinate defers it once per minute fleet-wide): claims sources
    whose `source_state.next_due` has passed (pushing it a full cycle ahead) and defers `source_run` for
    each; fails runs left unfinished for `HW_RUN_TIMEOUT_HOURS` (6) (when a newer run of the source has
    finished, as after a retried job, only the old run's row changes, not `source_state`); re-queues merges
    that were never deferred; defers `digest(scheduled=True)` at minute 0 of each `HW_DIGEST_HOURS` hour.
  - `source_run(source)` (`queueing_lock` `run:<source>`, `lock` `source:<source>`): plans chunks with
    `Adapter.chunks()`. With one chunk it fetches and records inline. Otherwise it writes the plan
    (keys plus the cache every chunk starts from) to `runs.plan` and defers one `source_chunk` per key;
    chunk *i* takes `lock` `<source>#<i % parallel>`, so at most `parallel` are in flight.
  - `source_chunk(source, key, run_id)`: fetches one chunk and writes its serialized `Result` and cache
    delta (top-level keys it changed) to `chunk_results`. Procrastinate keeps no return values, hence
    the table. The chunk that completes the set defers `source_merge`. A chunk that fails its last retry
    writes a failed row, which fails the run: a partial source is never recorded, so `gone` stays right.
  - `source_merge(source, run_id)`: concatenates the chunks' Results in plan order, folds their deltas
    with `Adapter.merge_cache()`, records, saves the cache and deletes the chunk rows. No job ever waits
    on another, so chunked runs cannot starve the worker slots their own chunks need.
  - `digest(scheduled)` (`lock` `digest`): the scheduled email, or, queued after any run that recorded
    events, an urgency check (`digest.urgent`) that mails at once when an eligible unit opened.
  - `retry_stalled` (every 5 min): jobs of workers that stopped heartbeating go back to `todo`.
    `cleanup` (daily): drops finished jobs (successes after 2 days, failures after a week).
- **Failures:** an adapter error is a failed run (recorded, not retried); Procrastinate retries only
  infrastructure trouble and chunk errors. A failed run increments `source_state.consecutive_failures`
  and emits `source_failed` on the 2nd and 10th consecutive failure; the success after a reported
  failure emits `source_recovered`.
- **Refusals back off:** a 403, or a 429 after retries, raises `fetch.Blocked`; a run that fails with it
  pushes `next_due` out by `every_hours` doubled per consecutive failure, capped at 24 h, since hourly
  retries only keep a rate limit tripped. Adapters that fetch many detail pages should cap re-reads per
  run and serve cached copies on a refusal (`affordablehousing_com`).
- **Metrics** (`fleet/metrics.py`, `:9091`, `HW_METRICS_PORT`): `hw_source_run_seconds` and
  `hw_source_failures_total` are per worker; `hw_jobs{task,status}`,
  `hw_source_last_success_timestamp_seconds` and `hw_source_consecutive_failures` are read from the
  database at scrape time, so every worker reports the same values (aggregate with `max`).

## Read (queries, notify, web)

- `queries/` is the read API, returning plain dicts/dataclasses: listing search with filters,
  unit search (one row per unit), listing detail with units/bands/events, the per-source health table,
  event feed, overview counts. One module per page or concern (`_judging` the judged read model and its
  cache, `_search`, `_value_counts`, `_detail`, `_events`, `_overview`, `_tracker`, `_sources`, `_fleet`,
  `_common` the shared value sets); callers import from `queries` itself, which re-exports the public names.
  It attaches verdicts by calling `eligibility` at read time.
  Every listing is judged once per store version and cached in memory, so pages filter in Python. The version is
  the sum of `listings.updated` (set by `record_listings` whenever a stored field moves, with or without an
  event; never by a scrape that only moves `last_seen`) plus the commute, geocode and tracker tables' counts and newest rows.
- **Aggregators.** An adapter with `aggregator = True` (SANEL) republishes other sources' postings and sets each
  listing's `official_url` to the real posting where it knows it. At read time (`_judging._with_copies`) an
  aggregator listing is a copy of a live listing from a direct source (`copy_of`; the real one lists its
  `copies`) when its `official_url` is that listing's URL (and only that listing has it), or else when exactly one
  listing on the same site (its URL's or its source's own) shares its street address or building name, narrowed by
  the unit the copy names (a listing that numbers no units stands for its building's apartments) and then by rent. SANEL records the exact posting when it resolves one
  (HDC's flyer, Pronto's property page, HCR's public waitlist page, Reside's unit page), not the index page it links. Copies stay out of the lists, overview counts and the digest
  unless a filter names `copy_of`, so a posting is shown and mailed once, from its own source. An aggregator
  listing with no tracked real posting, or whose real one is gone, stands on its own, enriched from the official
  source where it is public.
- `notify/changes.py` turns a `changed` event's `before`/`after` into lines (status, deadline, units relabeled,
  added or removed, rent, availability, income limits) and flags noise: a status moving to "unknown", or
  back from it to what it was, with nothing else changed. `db.py` stores both in the event's detail.
- `mcp_server.py` exposes `queries/` over MCP (streamable HTTP, a thread of `serve` on `HW_MCP_PORT`),
  with FastMCP's OIDC proxy for sign-in (clients register themselves; the upstream decides who).
  Every tool's parameters and result are typed (`mcp_models.py`), so its JSON Schema lists the filter fields,
  operators and enum values; enums there are the data's own strings ("1br"), not GraphQL names. A saved view
  comes back with its state typed by page, in the shape `create_view` takes. Schemas go out with their
  `$defs` (`dereference_schemas=False`): expanded, the filter schema would repeat in every place it is used.
  A test holds tools/list under 165 KB. An optional field is not required rather
  than nullable, and unset fields are left out of results.
  Its write tools are the web app's mutations, annotated as writes: saved views; tracker rows (Status/Notes, new
  rows) and links; source controls (run now, pause); listing overrides; the profile. Both are thin
  adapters over the same domain functions (`views`, `tracker.link/unlink/write/add_row`, `control`, `profiles`),
  which raise `models.NotFound`, `models.Refused`, `views.ViewError` or `filters.FilterError`;
  GraphQL maps those to codes in `Schema.process_errors`, MCP to tool errors in its `tool` wrapper. Any other
  exception is a bug: its text goes to the log only (GraphQL's INTERNAL, MCP's `mask_error_details`, the web app's
  catch-all handler). Each MCP
  write is logged at INFO (`mcp write <tool> by <sub> <email>: <args>`, args as keys or lengths, never values
  of objects); reads are not. `graphql` runs read-only queries in-process against the web schema (same
  DataLoaders and limits); `graphql_mutation` runs mutations in a `trusted` context: OAuth already decided
  who may call it, so they skip the browser's same-origin check. `context(trusted=)` is keyword-only and the
  web app's /graphql never passes it (a test holds that).
- `notify/digest.py` builds the email from `queries/`: `send(engine, dry_run)` and `urgent(engine)` (an open,
  eligible listing has a pending new/reopened/changed event). Events with `detail.baseline = true` come from
  a source's first run; they collapse into one summary line and only their eligible listings are listed.
- `filters/` is the generic filter layer (`fields.py` the field registry, `tree.py` conditions and their JSON
  tree, `evaluate.py` SQL and Python matching): fields are read off the listings/units/bands (and events)
  columns in `orm.py`, so a new column is filterable with no other change (a column with
  `info={"values": <Literal alias>}` is an enum field). A filter is a JSON tree with a key per field holding
  its operators, all of which must hold: `{"borough": {"in": ["Queens"]}, "units": {"rent": {"le": 3000},
  "bands": {"household": {"eq": 1}}}}`; events nest the listing's fields under `listing`. The tree becomes
  typed conditions (`Cond`), then SQL. The same tree is the GraphQL input (`web/filter_types.py` derives
  `ListingFilterInput`/`EventFilterInput` and their output twins from the registry), the MCP tools' parameter
  (`mcp_models.py` derives pydantic models from it) and what a saved view stores. Unit conditions must hold
  on one unit, band conditions on one band of it; verdict fields are applied in Python after the SQL
  prefilter. Sorts are registries too (`queries.LISTING_SORTS`, `UNIT_SORTS`: label, key, natural direction),
  applied in order so later fields break ties.
- `web/app.py` serves GraphQL at `/graphql` (Strawberry; the schema is `web/schema.py`, snake_case fields,
  GraphiQL on GET) over `queries/`, `views.py` and `tracker.py`, plus one REST route,
  `/api/listing/application`, for the filled application PDF (a binary download). GraphQL is HTTP only: the
  schema has no subscriptions, and a WebSocket to `/graphql` is closed with 1008, since WebSockets skip CORS and
  any site could read through one.
  - Types: one source of truth, the read model's dataclasses. `web/derive.py` turns each into a Strawberry
    type (nested dataclasses, optionals, lists; a field's trailing comment is its description), so a field
    added to a dataclass is in the API with no other change. Fields made with `queries.internal()`
    (`haystack`, `unit_sizes`, `unit_rents`, an event's raw `detail`) stay out. The DTOs, not the tables, are the source because
    verdicts, commutes and tracker stages are computed at read time. Closed value sets are `type X =
    Literal[...]` aliases in the domain (Borough, Size, Kind, PublishedStatus, Status, Verdict, EventType,
    StageGroup, Match, Health, JobStatus, Page), and derive() makes each one GraphQL enum; a value that is not
    a GraphQL name gets one ("your move" is `your_move`, "1br" is `_1br`, "Staten Island" is
    `Staten_Island`). The `Key`/`Serial` aliases are `ID`; a deadline is a `Date`. Open text stays String:
    titles, addresses, notes, set-asides, sources (history keeps retired ones), application stages (unknown
    imported statuses are kept as written), queue and task names. An event's detail is the `EventDetail` union
    (ListingChange, PageChange, SourceFailure); a failed job's `args` is `JobArgs`, every parameter a task
    takes. Only envelopes (connections, inputs, payloads, meta) are declared, in `web/api_types.py` with the
    derived types; filter, sort and column types in `web/filter_types.py`. `web/schema.py` is the resolvers.
  - `schema.graphql` is the committed SDL (`python -m housing_watch schema`); a test and CI fail when it
    is stale.
  - Lists are Relay connections (`edges { cursor node }`, `page_info`, `first` ≤ 500, opaque `after`
    cursors: a position for listings and units, an event id for events), carrying `total`, `filters` (each
    condition in words, by field and operator), and for listings and units `verdict_counts` and
    `hidden_gone`. Removed listings are left out unless a filter asks about `gone_since` or `show_gone` (an
    argument of `listings`, `units` and `values`, and part of a saved view's state) asks for them. A filter that is well-typed but meaningless (an empty `in`, blank `contains`) is refused
    with BAD_USER_INPUT. `values` and the views mutations take a page's input as a `@oneOf` object; a saved
    view's state comes back as the `ViewState` union of the three pages' states.
  - Errors carry `extensions.code`: NOT_FOUND, BAD_USER_INPUT (also every document or variable error),
    FORBIDDEN (a cross-origin mutation), INTERNAL (a bug, the only kind logged; the client gets "Internal error",
    the log the message and trace). Resolvers raise the domain's
    own errors; `Schema.process_errors` gives them their code.
  - Depth (10), token (2000) and alias (15) limits; introspection stays on. Resolvers are async and run
    the blocking store reads in a worker thread; `Event.listing` goes through a per-request DataLoader.
    Mutations take an `input` and return a payload.
  `frontend/` is the UI, React + Mantine (default theme) + TanStack Query, built by the image into
  `web/dist/`, which the same app serves for every other path. Its documents are written with GraphQL Code
  Generator's `graphql()` (client preset, from `schema.graphql`, into the committed `src/gql/`), so each is a
  TypedDocumentNode sent by `api.ts`'s `request()`; shared shapes are fragments (`ListingFields`, ...).
  List state (filter, search, sort, columns, removed
  listings shown, saved view, open listing) lives in the app's URL (`filter` as the JSON object,
  `sort=rent.desc,title.asc`, `cols`, `gone=1`); `filters.ts` checks what it reads against the page's fields from `meta` before typing it as the
  generated input, and a link whose filter does not check out opens unfiltered with a notice. A typecheck
  fails if the saved-view fragments miss a field of a filter type. Lists scroll in batches of 200. Three list
  pages: Listings (a row per listing; its rent and AMI ranges cover the units that fit and match the unit
  filters), Units (a row per unit, so rent sorts exactly; unit and band filters hold on that unit) and
  Events. It is served by the hetzner worker container (`python -m housing_watch serve` = migrate +
  worker + web, the web started only when `HW_WEB_PORT` is set), reached only through Traefik. The tables it
  writes are `saved_views` (`views.py`: version 2 JSON, the filter tree + sort pairs + columns + `show_gone` per page,
  re-validated against the registries on load), manual tracker links, `listing_overrides`, `profile` and
  `source_state.paused` / `next_due` (`control.py`) and `tracker_rows` / `tracker_events`, through mutations that refuse
  anything not same-origin.
  Nothing is seeded.
- `commute.py` routes eligible, listed listings to `HW_COMMUTE_TO` by transit (Google Routes API, weekday
  8:30 AM), each origin address once per destination (again after 60 days; a failed one after 10 minutes,
  doubling with each failure in a row up to ~21 h), into `commutes`; a periodic
  `commute` task on the digest worker does it. `queries/` attaches the minutes and lines at read time
  (`commute` filter field, sort and column).
- `geocode.py` places listings for the UI's map, removed ones too (those still listed go first, so a backlog of
  removed ones waits behind new listings): each origin address (as `commute.origin` writes it)
  goes once to NYC Planning's GeoSearch (free, no key) and only a building-level result (`address`, `venue`)
  counts; a miss is kept, a failed request retried after an hour, doubling up to ~2.7 days. A periodic
  `geocode` task on the digest worker does it, into `geocodes`; `queries/` attaches `lat`/`lon` at read time.
  A listing whose source names no borough has its bare address looked up too (`geocode.bare`), and the borough
  is kept only when every building GeoSearch finds at that house number and street lies in one borough
  (`geocode.settle`). `queries/` fills that borough in before judging, so the verdict, the `borough` filter
  (a computed field) and the map all use it. A listing marked `outside_nyc` is never looked up: GeoSearch knows
  only the city, and would place a Yonkers address on a Brooklyn street of the same name.
- `tracker.py` keeps the owner's application tracker in `tracker_rows`; the app is its source of truth (the
  rows began as an import of an old Google Sheet, which nothing reads now). Rows are added (`add_row`, from a
  listing, linked to it) and edited (`write`: Status and Notes) from the UI or MCP, and matched to
  listings at read time: the row's own source link (only when that link is one row's and one listing's),
  else a normalized street address, else the building name; a manual link in `tracker_links` wins.
  A Status is read as one of the nine stages (`tracker.STAGES`, each your move / their move /
  done; legacy statuses mapped, unknown ones kept as written; a write takes a stage only). A row holds only its
  current Status, so each change appends a `tracker_events` row; an imported row's first event is a baseline
  when it predated tracking, so the UI says "since <date>" rather than inventing a start.
  The UI shows stage, whose move and days in stage on listings and units (`application` and
  `application_group` filter fields, `application` column sorted by stage order) and the stage history in
  the drawer, where stage and notes are edited and a listing is added; the Tracker page lists rows by stage,
  longest waiting first, sets stages, and links unmatched ones.
- `applications.py` recognises known paper application forms by their fillable field names (today HPD's
  HC2.0 application) and fills them from the applicant file (`HW_APPLICANT_FILE`, private, host-only;
  signs and dates the applicant's line; never the SSN). The drawer checks a listing's linked PDFs lazily; a download is built
  per request and never stored.
- `scripts/load_sqlite_dev.py` (dev only) copies an old SQLite store into Postgres to run the UI on real data.
