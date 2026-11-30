# Plan: M1 WP-1 — Spine backend

Source: `.agents/PRDs/prd-m1-trustworthy-picks.md`, "WP-1 — Spine backend" and section 5.
Branch: `m1/wp1-spine-backend` (from `m1/trustworthy-picks`, which contains WP-0).
Hard rules: scoring unchanged (golden Top 10 and default scores identical); the page
renders the same 100-card pools and context keys as today while
`pipeline.LEGACY_CLIENT_FILTERS` is True, so the current `filters.js` keeps working.
Not touched: `services/analysis.py`, `services/bulk.py`, `services/scryfall.py`,
`tests/build_fixtures.py`, `tests/fixtures/`, `setup.cfg`, `tools/`.

## Baseline (before any code change)

- `pytest`: 199 passed, 4 deselected, ~6.7 s; flake8 clean.
- Route template context recorded on the fixture store (render_template spy) for
  Atraxa, Thrasios + Tymna, and Thrasios + Tymna with `?deck=1727139`, to
  `tests/snapshots/route_context_*.json.gz` (the parity reference).
- Real app (`FLASK_DEBUG=0`, port 5001, real `cache/`): Atraxa and The Ur-Dragon pages
  and their ordered (name, data-score) Slept On grids saved to the session
  scratchpad `wp1/before/`. Warm-bulk page ~0.9-1.0 s each, network included.
  The final comparison re-runs the pre-change commit side by side (port 5002, copy of
  the worktree cache) so EDHRec drift cannot blur the diff.

## Task 1 — TTL cache and payload caches

- `services/ttl_cache.py`: `TTLCache(maxsize, ttl, clock)` — LRU + per-entry expiry;
  `get`, `set` (per-call `ttl`, may be a callable of the value; `<= 0` = do not
  store), `get_or_build` (per-key lock, one build under concurrency; a raising build
  caches nothing), `invalidate(key=None)`, `__len__`.
- `edhrec.py`: page payloads cached by URL (12 h; not-found 10 min; network errors
  never). `fetch_commander_scope(..., refresh=False)` returns a shallow copy carrying
  `served_scope` and `fetched_at`; the cached payload is never mutated.
  `get_commander_data` gains `refresh` too.
- `archidekt.get_deck(deck_id, refresh=False)`: parsed decks cached 5 min (failures
  never); returns a copy.
- `tests/conftest.py`: autouse fixture clearing every in-process cache per test
  (`pipeline.clear_caches()`; bulk generation is 0 for both test stores).
- Tests: `tests/test_ttl_cache.py` (expiry, LRU, callable ttl, single build under
  threads, failing build); payload immutability and cache behaviour in
  `tests/test_pipeline.py`.

## Task 2 — pure selection

- `services/selection.py`: `Candidate` (slots), `Join`, `passes`, `select_slept_on`,
  `filter_display_cards`; the rule order of PRD 5.4 implemented once; scan stops at
  the first score <= 0 (rank order makes that exact).
- `tests/test_selection.py`: property tests on a synthetic 5,000-card pool (1%
  commons) over every filter combination; rule-by-rule unit tests.

## Task 3 — pipeline, route, partials

- `services/pipeline.py`: `ViewParams`, `SelectionParams`, `parse_view_params`,
  `parse_selection_params`, `resolve`, `build_commander_view`, `build_panel`,
  `get_scored_pool`, `ScoredPool`, `Ranking` (`fit_of`), `CommanderView`
  (`template_context`), `ViewError`, `LEGACY_CLIENT_FILTERS`, `clear_caches`.
  Caches: raw features per (generation, level, include_types, inherit flag); scored
  pool per (generation, canonical slug, scoring tag, level, include_types, deck
  fingerprint, scoring `fetched_at`, ScoringConfig); rankings per inactive set (LRU 4
  per pool).
- Card dicts gain `edhrec_has_data`, `price_unknown`, `fit_pct`, `fit_rank`,
  `contrib`, `sections`; context gains `slept_on`, `selection`, `view_query`.
- `app.py`: `commander()` = parse, one pipeline call, render; `?refresh=1`.
- Templates: `_panel_slept_on.html`, `_panel_edhrec.html`, `_panel_deck.html` with the
  markup moved verbatim out of `commander.html` (which now includes them).
- Tests: parity against the recorded snapshots; Fit maths; pool/ranking caching.

## Task 4 — panel endpoint

- `GET /commander/<slug>/panel/<slept-on|edhrec|deck>`: HTML fragment
  `<div class="panel-body" data-panel data-pool-size data-qualifying data-ms>`,
  `Cache-Control: no-store`; errors as a fragment with `data-error` and 404/502.
- `tests/test_routes.py`: 200/404/502, every invalid parameter clamped (never 500),
  second request makes no EDHRec call, `refresh=1` refetches, Pauper fill.

## Verification (every commit)

`flake8 .`, `py_compile` on changed files, `pytest` — all via the main checkout's venv
interpreter with the worktree as cwd. Final: real app on port 5001 vs the pre-change
commit on 5002; panel counts under Pauper; server log shows no EDHRec fetch on a
repeat; `?deck=1727139`; timings for Atraxa and The Ur-Dragon; ports freed.
