# Plan: M1 WP-2a — Evaluation harness and re-baseline

Source: `.agents/PRDs/prd-m1-trustworthy-picks.md`, "WP-2a" and section 7, plus the PM
decisions in the work-package brief (gate tolerance 3 cards, panel, fixtures + real
`cache/`). Branch `m1/wp2a-eval-harness` (from `m1/trustworthy-picks`, WP-0 merged).
Files owned: `tools/__init__.py`, `tools/loo.py`, `tools/eval_scoring.py`,
`tools/eval_results/`, `tests/test_loo.py`, `tests/eval/`, a short note in `CLAUDE.md`.
Nothing under `services/`, `app.py`, templates, static or `tests/fixtures/` changes.

## Facts checked before planning

- Real `cache/` (default_cards `as_of` 2026-11-25T10:06Z) gives exactly the paper's
  page and pool sizes: Vazi 258 / 18,416, Atraxa 288 / 24,844, The Ur-Dragon 243 /
  32,337, Krenko 220 / 7,392 (page cards / non-recommended candidates). No page card is
  missing from the bulk store, so no live Scryfall fallback is needed.
- Distinct raw-feature tuples are ~90% of candidates, so de-duplication alone does not
  make leave-one-out cheap (~19M score evaluations per config on the generic path).
- The `cycle` tag exists (root) with a 1,648-tag subtree.

## Task 1 — `tools/loo.py` + offline tests

- `PANEL`, `GATE_TOLERANCE_CARDS = 3`, `HOLDOUTS = ("card", "cycle")`.
- `EvalSpec(config, ref_length_norm)`: any `ScoringConfig`, optionally with the
  harness's *reference* square-root normalisation applied on top of the model
  (`reference_sqrt_score(model, feats, inactive)`: sum of
  `model.breakdown_features` weights / sqrt(count)). Used only to cross-check against
  the paper and as the 1e-9 oracle for WP-2b's real `length_norm="sqrt"`.
- `parse_spec("length_norm=sqrt,shrinkage_kappa=2", base=...)`: typed overrides of
  `ScoringConfig` fields applied on top of a base config, plus `ref_length_norm`.
- Protocol (as `paper/experiments/leave_one_out.py`): page cards from
  `edhrec.cards_from_data` enriched from the bulk store; candidates = colour pool minus
  page cards, commander(s) and basics. For held-out card j: `build_model` on the page
  minus j (minus its cycle-mates when `holdout="cycle"`), score j and every candidate
  through `raw_features` -> `model.canonical` -> `model.score_features`, percentile =
  (below + ties/2) / candidates.
- Speed: candidate raw features computed once per commander and de-duplicated; the
  *incremental* path re-scores only candidates carrying a raw feature whose canonical
  form or weight differs between the held-out model and the full model, and updates
  the full model's sorted score list by those deltas. Generic over configs (assumes
  only that `canonical` maps features one by one and the score is a function of the
  canonical ids, their weights and the inactive set); every held-out model also
  re-scores a fixed sample of untouched candidates with the full path and raises if any
  differs. `incremental=False` is the plain full recomputation.
- Metrics per commander and pooled (PRD 7.3): top-quartile recall at 1% / 5% (counts
  and shares), AUC top quartile / overall / bottom quartile, overall recall, Spearman
  (LOO score vs synergy), Spearman (full-model score vs number of weighted features
  over candidates), share of positive weight from support <= 5. Per-card percentiles
  are kept in the result so changes can be traced card by card.
- `gate(baseline, candidate, tolerance=GATE_TOLERANCE_CARDS) -> (bool, lines)`;
  refuses unpaired inputs (different commanders or targets).
- Tests (`tests/test_loo.py`, sample store): smoke, determinism, incremental == full
  (both hold-outs, default and reference sqrt), cycle-mate detection, spec parsing,
  reference sqrt maths, gate on synthetic inputs (pass, pooled drop, per-commander
  drop within / beyond tolerance, strict verdict, unpaired input).

## Task 2 — `tools/eval_scoring.py` CLI

- `python -m tools.eval_scoring --candidate length_norm=sqrt` : baseline (default:
  current `analysis.DEFAULT_CONFIG`) vs candidate (= baseline + overrides) under both
  hold-outs on the panel; prints per-commander + pooled tables, deltas, tolerance and
  strict verdicts; writes `tools/eval_results/<date>-<candidate>.json`; exits 0/1 on
  the gate of `--gate-holdout` (default `card`). Real `cache/` only, never downloads.
- `--baseline-report [--paper PATH]`: the PRD 7.4 baseline file
  (`baseline-<date>.json`): `DEFAULT_CONFIG` and the reference sqrt variant under both
  hold-outs, bulk `as_of`, fixture hashes, runtime, and the cross-check against the
  paper's JSON when given.
- Tests: spec parsing / report naming / table rendering on a synthetic result.

## Task 3 — eval gate test, baseline, docs

- `tests/eval/test_scoring_gate.py` (`@pytest.mark.eval`, real cache): current
  `DEFAULT_CONFIG` passes the gate against the baseline file's config on today's data;
  numbers equal the committed baseline when the bulk `as_of` is unchanged; every flag
  that differs from `ScoringConfig()` in `DEFAULT_CONFIG` has a passing report in
  `tools/eval_results/`.
- Produce and commit `tools/eval_results/baseline-2026-11-25.json`; cross-check
  against `docs/theory-paper:paper/experiments/leave-one-out-2026-11-25.json`
  (`sum_weighted` vs baseline, `sqrt_weighted` vs reference sqrt; bar: one held-out
  card per cell). Investigate, do not tune, on disagreement.
- `CLAUDE.md`: short "how to run the scoring gate" note.

## Verification (every commit)

From the worktree with the main checkout's venv: `python -m flake8 .`,
`python -m py_compile` on changed files, `python -m pytest`; for task 3 also
`python -m pytest -m eval`. Runtime per config across the panel recorded (target
<= 3 minutes).
