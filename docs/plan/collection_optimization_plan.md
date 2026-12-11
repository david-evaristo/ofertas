# Collection Optimization Plan

## Goal

Reduce end-to-end collection runtime (wall-clock time and local DB work) without changing the project contract:

- Architecture remains `collector -> RawOffer -> normalization -> OfferIn -> SQLite -> read-only FastAPI`.
- Collection continues to run only through the CLI.
- `robots.txt` validation, scrape-run auditing, and offer/history semantics remain unchanged.

## Current Baseline (from code analysis)

### Orchestration
- `app/cli.py` runs one slug at a time (`collect <slug>`).
- `app/services/ingestion.py` runs collector, groups raw offers by region, ingests per store, then commits.
- A failed collector rolls back catalog writes, marks scrape runs as `failed`, commits the audit record, and re-raises.

### Main cost centers

1. **Per-offer persistence (high impact)**
   - `ingest_raw_offers()` calls `ProductRepository.upsert_offer()` once per raw offer.
   - `upsert_offer()` re-resolves supermarket/store IDs per offer, upserts category per offer, selects/inserts/updates product per offer, then selects/updates/inserts offer + inserts price history.
   - Result: ~6-10 SQL statements per offer (N+1 pattern), with repeated category/store/supermarket lookups.

2. **Missing-offer deactivation (medium impact / scaling risk)**
   - `deactivate_missing_offers()` uses `NOT IN (...)` with one parameter per seen product id.
   - Works for moderate volumes but increases SQL size and risks SQLite parameter limits on large runs.

3. **Savegnago collector wall-clock time (high impact)**
   - Sequential showcase + sequential listing pagination.
   - Per page: navigation + fixed scroll (`8 * 0.35s`) + drain tasks + random delay (`2.5s-4.5s`).
   - `savegnago_max_pages` caps each listing, but discovered cluster URLs can multiply total pages.

4. **Jau Serve collector wall-clock time (medium/high impact)**
   - Sequential postcodes and sequential pages with full browser navigation + DOM evaluation.
   - `MAX_PAGES` is hardcoded (`200`) and not configurable like Savegnago.

5. **Low observability (enabler)**
   - Logs include counts/status, but not stage timings (collect/normalize/persist/deactivate) or per-page/per-listing timings.

## Non-goals

- No API-triggered collection.
- No change to public API/schema contracts unless strictly required by an internal optimization (not expected).
- No aggressive scraping that bypasses or weakens `robots.txt` / politeness controls.
- No storage migration (Postgres) in this plan.

## Success Metrics

Capture before/after for the same market/slug:

- Total runtime (`collect` command wall time).
- Stage runtime: collect, normalize, persist, deactivate.
- DB work indicators: offers processed/sec, total SQL-heavy operations avoided (log counters), run duration.
- Correctness: same final catalog state for the same input (idempotent second run), same scrape-run semantics.
- Second run on unchanged data should be faster or at least not slower, with minimal writes (`items_new=0`, low/zero price-history inserts).

## Work Packages

### WP0 — Baseline and instrumentation (P0)

**Purpose:** measure before changing behavior.

**Changes:**
- Add timing logs around collection, normalization, persistence, and deactivation in `app/services/ingestion.py`.
- Add collector-level timing/count logs (per listing/page, GraphQL responses handled, tiles parsed) in Savegnago/Jau Serve collectors.
- Keep logs structured and readable (no shell-style separators).

**Acceptance criteria:**
- A collect run prints/logs stage timings and enough counters to identify the dominant bottleneck.
- No behavior change in persisted data.

### WP1 — Persistence hot-path cleanup (P0)

**Purpose:** remove obvious N+1 work with minimal risk.

**Changes:**
- Pass known `supermarket_id` and `store_id` into offer upsert path (avoid per-offer supermarket/store resolution).
- Cache `category_slug -> category_id` for the duration of one ingestion run.
- Cache product identity lookups by `(supermarket_id, external_id)` and `(supermarket_id, dedup_key)` for the run.
- Skip `UPDATE products` when no relevant field changed.
- Instantiate repositories once per run (avoid per-offer object creation where trivial).

**Files (expected):**
- `app/services/ingestion.py`
- `app/persistence/repositories.py`
- tests under `tests/unit/` (and/or integration tests) covering unchanged semantics.

**Acceptance criteria:**
- Same upsert/deactivation results as before.
- Fewer SQL operations per offer (verified by instrumentation/counters).
- Existing tests pass.

### WP2 — Batch persistence and scalable deactivation (P1)

**Purpose:** reduce SQLite round-trips for large catalogs.

**Changes:**
- Preload existing products/offers for the target `(supermarket_id, store_id)` into in-memory maps.
- Decide insert/update/refresh actions in memory, then apply with batched statements (`executemany`/chunked loops) inside the existing transaction.
- Replace large `NOT IN (...)` parameter lists with a temp table (`seen_products`) filled in chunks, then deactivate using a join/subquery against that table.
- Keep chunk sizes conservative to avoid SQLite parameter/lock issues.

**Files (expected):**
- `app/persistence/repositories.py`
- `app/services/ingestion.py`
- `app/persistence/database.py` (only if pragma tuning is justified; default: no change)
- persistence/ingestion tests.

**Acceptance criteria:**
- No SQLite parameter-limit failure for large `seen_product_ids`.
- `price_history` is still inserted only when offer content changes.
- `is_active` transitions and scrape-run counters remain correct.

### WP3 — Savegnago collector efficiency (P0/P1)

**Purpose:** cut wall-clock time while keeping polite collection.

**Changes:**
- Make scrolling adaptive: stop early when page height/new GraphQL payloads stop increasing (instead of always 8 steps).
- Avoid unnecessary waits when no new data is arriving.
- Add optional bounded retry/backoff for transient navigation failures (page/listing level), without retrying disallowed URLs.
- Evaluate limited concurrency for listing pagination (small semaphore, e.g. 2 workers) only after WP0 baseline confirms network/wait dominates; keep global politeness delays.
- Keep all URL validation through existing `robots.txt` policy checks.

**Files (expected):**
- `app/collectors/savegnago/collector.py`
- `app/config.py` / `.env.example` (only if new tuning knobs are needed)
- collector tests.

**Acceptance criteria:**
- Same or higher collected-offer completeness versus baseline on a real run.
- Lower total runtime for Savegnago collection.
- No `robots.txt` regressions.

### WP4 — Jau Serve collector efficiency (P1)

**Purpose:** reduce per-page overhead for the server-rendered Jau Serve flow.

**Changes:**
- Make page limit configurable (replace hardcoded `MAX_PAGES=200` with a setting, with safe default).
- Add stage/page timing logs.
- Evaluate replacing full `page.goto` + DOM evaluation with HTTP fetch of the category/grid endpoint plus HTML parsing when feasible, while preserving:
  - store selection by postcode,
  - same-site/robots checks,
  - extracted fields and dedupe behavior.
- If HTML endpoint path is used, keep Playwright as fallback only if needed (decision based on measured gain/complexity).

**Files (expected):**
- `app/collectors/jauserve/collector.py`
- `app/collectors/jauserve/parser.py` (if HTML parsing path is added)
- `app/config.py` / `.env.example`
- collector tests.

**Acceptance criteria:**
- Configurable page cap works.
- Runtime improves for multi-postcode collection.
- No regression in selected store region handling (`store_region_key` / postcode).

### WP5 — Validation and rollout (P0)

**Purpose:** confirm optimization did not change business behavior.

**Validation:**
- `uv run ruff check .`
- `uv run pytest`
- Manual benchmark runs (local):
  - `uv run python -m app.cli collect savegnago`
  - `uv run python -m app.cli collect jauserve`
  - run each twice to observe unchanged-data behavior.

**Rollout strategy:**
- Implement in small commits by work package (instrumentation -> persistence -> collector tweaks).
- Keep defaults conservative; gate any concurrency behind a config flag.

## Risks and Mitigations

- **Behavior drift in upsert logic:** mitigate with focused repository/ingestion tests for unchanged price, changed price, missing-offer deactivation, and repeated external_id/dedup_key cases.
- **SQLite lock/long transaction:** keep one writer flow, batch writes in chunks, avoid parallel writers.
- **Scraping fragility/rate limiting:** preserve delays, robots checks, bounded retries, and small concurrency limits.
- **Large memory use from preload:** preload only target supermarket/store scope; measure before optimizing further.

## Suggested Implementation Order

1. WP0 (instrumentation + baseline)
2. WP1 (low-risk persistence cleanup)
3. WP2 (batching + temp-table deactivation)
4. WP3 (Savegnago collector tuning)
5. WP4 (Jau Serve collector tuning)
6. WP5 (benchmark/report and finalize)

## Out-of-Scope Follow-ups (only if needed later)

- Incremental/partial crawl strategy with explicit "full sweep" mode for safe deactivation.
- Persistent raw/normalized snapshot artifacts for replay benchmarks.
- Storage migration if SQLite becomes a real limit.
