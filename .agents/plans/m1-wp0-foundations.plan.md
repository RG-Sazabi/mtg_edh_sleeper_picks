# Plan: M1 WP-0 — Foundations

Source: `.agents/PRDs/prd-m1-trustworthy-picks.md`, section "WP-0 — Foundations".
Branch: `m1/trustworthy-picks`. Hard rule: **zero behaviour change** — every existing
test (incl. the Atraxa golden Top 10) passes unchanged and the commander page renders
the same Slept On grids.

## Baseline (before any code change)

- Saved Atraxa + The Ur-Dragon pages and their ordered (name, score) Slept On grids
  from the real app (FLASK_DEBUG=0, real `cache/`) to the session scratchpad `wp0/before/`.
- Server memory after bulk load: WS 101.2 MB / private 89.0 MB; after both pages
  WS 113.6 MB / private 98.6 MB (peak WS 135.9 MB).
- `pytest`: 151 passed, 4 deselected, ~3.0 s.

## Task 1 — scoring seam in `services/analysis.py`

- `ScoringConfig` (frozen dataclass, PRD fields and defaults), `DEFAULT_CONFIG`.
- `raw_features(card, level, include_types, config) -> tuple[str, ...]` (sorted, so it
  is deterministic across processes); `card_features` becomes `list(raw_features(...))`.
- `build_model(scoring_cards, level, include_types, config) -> FeatureModel`; the
  estimation loop moves out of `compute_feature_stats` into the model builder.
- `FeatureModel` (immutable): `config`, `level`, `include_types`, `stats`, `weights`
  (read-only mapping), `default_inactive` (empty), `canonical`, `score_features`,
  `breakdown_features`, `score`.
- `sections_for(card) -> tuple[str, ...]` (section labels); `partition_by_type` uses it.
- Legacy functions stay: `compute_feature_stats` / `compute_feature_weights` wrap
  `build_model`; `score_breakdown` / `score_card` share the model's contribution
  helper so sums run in the same order (exact equality, not approx).
- Non-default flags (`apply_denylist`, `inherit_functional_parents`,
  `exclude_basics_from_estimation`, `collapse_identical`, `length_norm="sqrt"`,
  `shrinkage_kappa != 0`) raise `NotImplementedError` (WP-2b replaces the raise).
- Tests: `tests/test_model_seam.py` — model vs legacy on every card of the fixture
  commanders (EDHRec cards and colour pool), weights equality, breakdown equality,
  `sections_for` vs `partition_by_type` on the whole pool, non-default flags raise.

## Task 2 — additive bulk / scryfall fields and accessors

- `bulk._trim`: + `oracle_text` (faces joined with `"\n//\n"`), `mana_cost` (top-level,
  else faces joined with `" // "`), `scryfall_uri`. `edhrec_rank` is already kept.
- `_Store` gains `tag_descriptions` and `generation`; `_build_otag_index` also returns
  descriptions (`description` field of the oracle_tags bulk).
- `store_generation()`, `tag_parents_of(slug)`, `tag_description(slug)`,
  `card_by_oracle_id(oracle_id)`.
- Generation: stamped by `_publish` from a module counter, so it moves exactly once per
  published build (initial empty store = 0).
- `scryfall`: `edhrec_rank` and `scryfall_uri` on `_details_from_record`,
  `_empty_card_details`, the pool dicts and the live fallback. No `oracle_text`.
- Tests for each accessor and for `store_generation` (publish increments once; failed
  build does not).

## Task 3 — panel fixtures, eval marker

- `tests/build_fixtures.py`: keep `scryfall_uri` on cards and `description` on tags;
  `fetch` accepts fixture names so only the new pages are requested; add
  `vazi-keen-negotiator` and `krenko-mob-boss` to `REMOTE`; new `extend` mode that adds
  the new pages' cards to the existing sample and back-fills the new raw fields,
  leaving existing cards and tag hierarchy untouched (a full `bulk` re-record from
  today's cache moves the Atraxa candidate pool — diagnose and record why).
- `tests/helpers.py`: the two pages in `EDHREC_PAGES`.
- `setup.cfg`: `eval` marker; `addopts = -m "not live and not eval"`.
- Seam tests extended to the two new commanders; tag-description test.

## Verification (every commit)

`.venv\Scripts\python -m flake8 .`, `py_compile` on changed files, `.venv\Scripts\python -m pytest`.
Final: real app on this branch vs pre-change pages (and vs `m0/stabilize` code run
side by side on another port in a short window); compare ordered (name, score) per
Slept On grid; memory after load before/after; port 5000 free afterwards.
