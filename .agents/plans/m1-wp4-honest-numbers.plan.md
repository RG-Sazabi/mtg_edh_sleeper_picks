# Plan: M1 WP-4 — Honest numbers

Source: `.agents/PRDs/prd-m1-trustworthy-picks.md`, "WP-4 — Honest numbers", 5.7, 5.9, 10.0.
Branch `m1/wp4-honest-numbers` (from `m1/trustworthy-picks`: WP-0, WP-1, WP-2a, WP-3).
Files: `services/edhrec.py`, `services/pipeline.py` (sample context, per-card display
fields, first-paint filter), `templates/_stats.html`, `templates/commander.html`,
`static/js/filters.js`, `static/css/style.css`, new `tests/test_honest_numbers.py`
(+ minimal wording updates in `tests/test_panels_markup.py`). Not touched: `_card.html`,
`app.py`, `analysis.py`, `selection.py`, WP-5 / WP-6 files.

Baseline: pytest 686 passed / 7 deselected (~56 s), flake8 clean.

## Findings from the real payloads (fixtures = real EDHRec pages, 2026-11-25)

- `card.num_decks` is the page total (Atraxa 46,498 = the largest `potential_decks` on the
  page; EDHRec's site shows the same number as the commander's deck count). Per-card
  `potential_decks` is smaller for newer cards (decks built since the card's release).
  PRD's "Vazi 609" is the first card view's `potential_decks`; Vazi's page total is 4,585.
- Every type list stops at 5% inclusion; only `newcards` goes lower (down to 0.9%). The
  "not on page" floor is therefore the minimum inclusion over the non-`newcards` lists,
  floored to a whole percent (5% on all five panel pages), default 5%.
- `card.sanitized` / `card.slug` / `card.url` give EDHRec's own slug for the served page:
  the canonical commander key.

## Task 1 — data (edhrec.py + pipeline.py)

- `edhrec`: cards and inclusion index carry `num_decks` / `potential_decks`
  (`edhrec_num_decks`, `edhrec_potential_decks`); `commander_info_from_data` adds `slug`
  (EDHRec's) and `num_decks`; new pure `inclusion_floor_from_data`.
- `pipeline`: `FIT_DISPLAY = "vs_recommended"` (`"percentile"` | `"rank"` |
  `"vs_recommended"`); `Ranking` gains the sorted scores of the commander's recommended
  (scoring) cards, computed on the same model + inactive set and cached with it;
  `Ranking.vs_rec(score, is_rec)`; every rendered card gets `fit_vs_rec`, `fit_pool`,
  `feature_count`, `fit_display`, `edhrec_inclusion_floor`, `edhrec_num_decks`,
  `edhrec_potential_decks`; context gains `sample`, `commander_key`, `fit_display`.

## Task 2 — display

- `_stats.html`: `fit_line` per `FIT_DISPLAY` (A "Fit 99.7", B "#74 of 24,419", C "Fits
  better than 94% of EDHRec's list"), details in `data-tip`; `inclusion_line` honest
  ("In 7.4% of decks (521 of 7,019)" / "Not on EDHRec page") + global EDHRec rank.
- `commander.html`: sample line + small-sample chip (< 500 decks, PRD assumption),
  `data-commander-key`, underplayed-threshold label, Slept On / EDHRec intros (one line:
  staples score low by design).
- `filters.js`: tooltip header from the macros' `data-tip` (Fit details, raw score, top 5
  of N features, inclusion explanation); threshold label text.
- `style.css`: stat lines, chip, tooltip header, 700 px.

## Task 3 — EDHRec tab first paint

- `CommanderView.template_context` filters `edhrec_cards` / `featured` with
  `selection.filter_display_cards` (same as `build_panel`) and passes the counts;
  `filters.js` treats the first paint as current (workaround removed).

## Verification

Every commit: flake8, py_compile, pytest. Browser (Playwright + Edge, port 5004, real
cache): Atraxa, The Ur-Dragon, Thrasios + Tymna `?deck=1727139`, both partner orderings,
`?pauper=1&price_max=1` first paint (no edhrec panel request), each `FIT_DISPLAY`, 700 px.
