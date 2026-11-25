# Plan: M1 WP-3 — Spine front end

Source: `.agents/PRDs/prd-m1-trustworthy-picks.md`, "WP-3 — Spine front end", sections 5.3,
5.7, 5.8 and 10.0. Branch `m1/wp3-spine-frontend` (from `m1/trustworthy-picks`: WP-0 + WP-1).
Not touched: `services/analysis.py`, `bulk.py`, `scryfall.py`, `edhrec.py`, `selection.py`,
`tests/build_fixtures.py`, `tests/fixtures/`, `setup.cfg`, `tools/`. `services/pipeline.py`:
legacy flag + dead branches removed, prefs-cookie parsing added, nothing else.

Baseline: `pytest` 624 passed / 4 deselected (~17 s), flake8 clean.

## Task 1 — switch the page to the panel endpoint (one commit)

The tile markup and the old `filters.js` cannot be switched separately (the old script
reads `data-features` / `data-inclusion`), so tasks 1a and 1b land together.

### 1a — tile macro, stats macros, hooks, stubs

- `templates/_stats.html`: `fit_line(card)`, `inclusion_line(card, sample=none)`,
  `price_line(card)` with today's wording (price: "Price unknown" for no price, decision 3).
- `templates/_card.html`: one `card_tile(card, variant)` macro (`edhrec` / `slept` / `deck`)
  replacing `card_item` / `slept_on_card`; hook attributes `data-oracle-id`, `data-name`,
  `data-price` (empty when unknown), `data-fit`, `data-in-deck`, `data-contrib`; three
  buttons `.js-detail`, `.js-shortlist-toggle` (`aria-pressed`), `.js-copy-name`.
- `base.html`: `body_attrs` block; `commander.html` sets `data-commander-slug`,
  `data-deck-id`, `data-view-query`; links the four stub files.
- Stubs: `static/js/card-detail.js`, `static/js/shortlist.js`, `static/css/card-detail.css`,
  `static/css/shortlist.css` (non-destructive placeholder behaviour, delegated binding).
- Tests: `tests/test_panels_markup.py` (hook contract on page + all three fragments).

### 1b — panel-driven `filters.js`; delete the legacy path

- `filters.js` rewrite: read controls -> query; debounced (150 ms) fetch per panel with
  AbortController + sequence guard; swap `.panel-body`; loading + error states
  (`data-error`); `history.replaceState`; Slept On refreshed at once, EDHRec / Deck when
  next shown; Diagnostics toggles -> `mute` / `allow`; tooltip from `data-contrib`; tile
  controls (whole-tile click -> `.js-detail`, copy-name keeps clipboard + toast);
  `sleeper:panel-updated` after every swap and once per panel on load; `window.SleeperUI`.
- `commander.html`: controls outside the swapped bodies; N + underplayed threshold +
  hide-in-deck controls initialised from `selection`; `.panel-body` wrappers; Diagnostics
  renders checkbox state from `selection`, `denied` badge/reason and `members` (optional).
- Partials: per-section "Showing X of Y" count; `features` / weights JSON / `9999` gone.
- `pipeline.py`: delete `LEGACY_CLIENT_FILTERS`, `LEGACY_SECTION_CAP`, `legacy_pools`, the
  legacy context keys and the `features` card field (its last reader was the legacy tile).
- Tests: `test_app.py` markup assertions; legacy-path tests in `test_pipeline.py` adapted
  (parity snapshot compared without the deleted keys); `test_panels_markup.py` asserts G6.

## Task 2 — remembered filters (`sleeper_prefs` cookie)

- `pipeline.parse_prefs_cookie(raw)` (query-string format, whitelisted keys) and the two
  routes pass it to `parse_selection_params`; `filters.js` writes the cookie on every change.
- Scope reloads carry every filter; `mute` / `allow` kept for theme / budget / bracket
  (customer decision 4), dropped for level / include-types (feature ids change meaning).

## Verification (every commit)

`flake8 .`, `py_compile` on changed Python, `pytest` (venv interpreter, worktree cwd).
Browser (Playwright + system Edge, port 5003, real `cache/`) before each behavioural commit;
final matrix on Atraxa, The Ur-Dragon, Thrasios + Tymna and `?deck=1727139`.
