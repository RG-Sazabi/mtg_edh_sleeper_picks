# Plan: M1 WP-2b — Scoring quality

PRD: `.agents/PRDs/prd-m1-trustworthy-picks.md` (WP-2b, sections 6, 7, 10.0).
Branch / worktree: `m1/wp2b-scoring-quality` in `.claude/worktrees/wp2b`.

## Constraints (from the brief; override the PRD where they differ)

- No `DEFAULT_CONFIG` flip, no golden / snapshot regeneration in this package
  (WP-3 is switching the front end to server-side scoring in parallel).
- Every existing test passes unchanged with the default config. Exception that
  cannot be avoided: `tests/test_model_seam.py::test_unimplemented_flags_raise`
  (and the inherit half of `test_raw_features_ignore_non_feature_flags`) assert
  that the WP-2b flags raise `NotImplementedError`; implementing them must
  replace those assertions. Reported as a deviation.
- Files: `services/analysis.py`, new `services/tag_policy.py`, `tools/loo.py`,
  `tools/eval_scoring.py`, `tools/eval_results/`, new `tests/test_tag_policy.py`,
  new `tests/test_scoring_model.py`, `tests/test_loo.py` (extend).
- Denylist ships default-off-in-config but its semantics are "default inactive":
  denied features stay in `stats` / `weights` with `denied`, `deny_category`,
  `deny_reason`, and are listed in `model.default_inactive` (pipeline already
  honours `mute` / `allow`). Gate verdicts for 1a are informational.

## Design

### `services/tag_policy.py`
- `DenyRule(kind, value, category, reason)`, kinds `subtree` / `prefix` / `tag`.
- `DENY_RULES`: the PRD 6.3 list, reviewed tag by tag on the 2026-11-25 cache,
  plus a few clearly non-functional roots found in the review (reported).
- `FUNCTIONAL_EXCEPTIONS`: tags that sit inside a denied subtree but describe
  what a card does; never denied (each with a reason).
- `MUST_STAY_FUNCTIONAL`: ~30 canonical functional tags; tests assert no rule
  reaches them (guard, not an override).
- `deny_rule(slug)`, `deny_category(slug)`: memoised per
  `bulk.store_generation()`; subtree membership walks parents (cycle-guarded).
- `functional_parents(slug)`: nearest non-denied ancestors, walking up through
  denied ones (empty for a non-denied tag).
- `unmatched_rules()`: rules that match no tag in the loaded hierarchy (needs the
  full tag list: read from the store's parent map, see "needs" below).

### `services/analysis.py`
- `raw_features(..., inherit_functional_parents)`: before capping, every denied
  raw tag also contributes `functional_parents(tag)`; capping then applies to
  all of them. Denied tags are still emitted (as default-inactive features).
- `build_model`:
  - `exclude_basics_from_estimation`: drop `Basic` supertype cards from the
    estimation set.
  - `shrinkage_kappa`: `P~X = (sum i + k * i_bar) / (n + k)`, same for P_B with
    `b_bar`; page means over the estimation set (after basics exclusion).
    `min_support` still applies to the raw support.
  - `apply_denylist`: rows gain `denied`, `deny_category`, `deny_reason`;
    `default_inactive` = weighted denied features. Rows always carry the keys
    (False / "" when the flag is off) only when a WP-2b flag is on, so the
    default stats stay byte-identical to the legacy `compute_feature_stats`.
  - `collapse_identical`: features with identical carrier sets in the estimation
    set form a group; one stats row (`feature` = representative: first
    non-denied member in sorted order, else first member; `members` = all),
    one weight. `weights` maps every member to the group weight (so `mute` /
    `allow` ids of members stay valid in the pipeline). Scoring counts a group
    once when the card carries at least one active member (member-level mutes,
    PRD 6.1); the breakdown names the group by its representative.
  - `length_norm="sqrt"`: `sum(active group weights) / sqrt(k)`, `k` = active
    weighted groups carried; 0 when `k == 0`.
- `canonical` stays "weighted raw features in order" so the pipeline's
  mute-delta re-ranking (`changed.isdisjoint(feats)`) remains exact.

### `tools/loo.py`
- The incremental path compares per-feature signatures. Extend the signature
  with everything the score now depends on: group membership (frozenset of
  members) and default-inactive status. Then a differing `default_inactive`
  no longer forces a full recomputation (it would for every held-out model
  whose support crosses `min_support` on a denied feature).
- `model_profile` counts groups, not members, for "number of weighted features".
- Shrinkage changes every weight per held-out model, so it re-scores everything
  (correct; slower). Measure runtime.

## Steps (one commit each, tests + committed harness report)

1a. tag_policy + `apply_denylist` + `exclude_basics_from_estimation`.
    Reports: denylist alone vs default (informational, both hold-outs; gate on
    cycle), basics on top of denylist (gated, cycle). Borderline families
    (structure tags, vanilla descriptors) evaluated as extra candidates via a
    temporary in-process override, reported, left on.
1b. `inherit_functional_parents` (gated, cycle, vs 1a).
2.  `collapse_identical` (gated, cycle, vs 1b).
3.  `length_norm="sqrt"` (gated, card, vs 2; asserted against
    `loo.reference_sqrt_score` to 1e-9).
4.  `shrinkage_kappa` in {1, 2, 3, 5} (gated vs 3).

Then: Top 10 before/after per panel commander, G4 metrics, final recommendation.

## Needs from files outside this package (worked around, not changed)
- `bulk.all_tags()` (public list of tag slugs) for `unmatched_rules()`;
  worked around by reading `bulk._store.tag_parents` after `ensure_loaded()`.

## Results (2026-11-25 cache, `tools/eval_results/2026-11-25-*.json`)

Pooled held-out top-synergy-quartile cards in the top 1% / top 5% (252 cards):

| Step | Cumulative config | card | cycle | Gate (protocol) | Strict |
|---|---|---|---|---|---|
| baseline | default | 61/119 | 56/115 | | |
| 1a deny | + apply_denylist | 54/113 | 54/110 | FAIL (cycle), ships by decision | FAIL |
| 1a basics | + exclude_basics | 54/113 | 54/110 | PASS (cycle) | PASS |
| 1b | + inherit_functional_parents | 54/113 | 54/110 | PASS (cycle) | PASS |
| 2 | + collapse_identical | 55/113 | 55/110 | PASS (cycle) | PASS |
| 3 | + length_norm=sqrt | 69/127 | 67/125 | FAIL (card: Ur-Dragon -4 at 5%) | FAIL |
| 4 | step 2 + shrinkage_kappa=2 | 59/117 | 59/114 | PASS (card) | PASS |
| 3' | step 4 + length_norm=sqrt | 83/135 | 82/132 | PASS (card and cycle) | PASS |

Borderline families on top of 1a (cycle): structure 51/108, vanilla 53/109;
both lower recall, so both stay on.

## Recommended flip order (follow-up, after WP-3; one commit per flag)

apply_denylist, exclude_basics_from_estimation, inherit_functional_parents,
collapse_identical, shrinkage_kappa=2.0, length_norm="sqrt" (sqrt last: it only
passes once shrinkage is in). Per flip: edit DEFAULT_CONFIG, run
`python -m tools.eval_scoring --baseline <previous cumulative> --candidate <flag>`
(gate holdout as in the table), `UPDATE_GOLDEN=1 python -m pytest
tests/test_scoring.py -k golden`, regenerate the route-context snapshots, and
commit with the report.
