# PRD: Milestone 1 — Trustworthy picks, plus a shortlist

> **Status:** Draft for PM review
> **Date:** 2026-11-25
> **Baseline:** branch `m0/stabilize` @ `5e7d3a0`. App and service code was read at `55a286f` (M0-A + M0-B); the pytest suite was committed while this PRD was being written and adds only comment changes to `app.py`.
> **Evidence base:** `paper/feature-lift-theory.tex` sections 7-10, `paper/experiments/*.json`, Scryfall `oracle_tags` snapshot `updated_at 2026-11-25T10:00Z` (4,608 tags, analysed from a scratch copy; no app module was loaded)
> **Out of scope, but must not be blocked:** Milestone 2 deck-upgrade mode

Conventions: **(assumption)** marks anything not verified in code or data. "Panel" = Vazi, Keen Negotiator; Atraxa, Praetors' Voice; The Ur-Dragon; Krenko, Mob Boss. "UI panel" = the panel plus Thrasios + Tymna (partner path) and one Archidekt-linked deck (deck path).

---

## 1. Problem

| # | Problem | Verified in |
|---|---|---|
| P1 | The server truncates every Slept On section to 100 cards, then the client filters. Under Pauper, "Top 10" shows 7 cards (Atraxa) or 2 (The Ur-Dragon) although thousands qualify. | `app.py` `SLEPT_ON_SECTION_CAP`, `filters.js` `applyFilters` |
| P2 | Selection logic exists twice and disagrees: the client keeps cards at or below zero after a Diagnostics mute, re-ranks only the rendered 100, and leaves empty section headings after filtering. | `filters.js` `recomputeScores`, `reorderSleptOnGrids`, one-time `hidden-section` pass |
| P3 | Non-functional tags carry top weights (Atraxa: `eponymous`, `cycle-one-draft-signpost`, `unique-type-line`, `type-addition-phyrexian`, `mix-and-match` are 5 of the top 12 features). Identical-carrier features are counted repeatedly (The Ur-Dragon: three features add 2.34). Score tracks tag count (Spearman 0.74-0.81). | `paper/experiments/profile-2026-11-25.json` |
| P4 | Scores are not comparable across commanders (top score 0.88 vs 5-8). | paper section 5 |
| P5 | "Inclusion: 0.0%" means "not on EDHRec's page" for 76-83% of each Top 100. The inclusion cap compares a truncated integer (`\| int`) and only acts on the minority with data. | `_card.html`, `app.py` step 4b |
| P6 | Pauper tests the displayed printing's rarity, not `ever_common`. Cards with no price get `data-price=9999` and vanish under any price cap. | `_card.html`, `filters.js` |
| P7 | A card cannot be evaluated in-app (180px image, no rules text, no link). The only output is one name on the clipboard. | `style.css` `.card-item`, `filters.js` click handler |
| P8 | Every page load and every scope change refetches EDHRec, rebuilds the whole colour pool and re-scores it. | `app.py` `commander()` |

## 2. Goals and success criteria

| ID | Goal | Measure (all must hold at M1 close) |
|---|---|---|
| G1 | Lists stay full | For the UI panel under {default, Pauper, price <= $1, Pauper + price <= $0.50}: every grid shows `min(N, qualifying)` cards; Top 10 shows 10 whenever >= 10 candidates qualify; no heading is rendered for an empty section. Atraxa and The Ur-Dragon with Pauper on show 10 in Top 10 (today 7 and 2). |
| G2 | No junk | Across the panel's default Top 10 (40 picks): 0 meld results, basic lands or sticker sheets; 0 picks with a denied feature among their contributors; 0 breakdowns in which two features with identical carrier sets both contribute. |
| G3 | Scoring changes are evidence-gated | Every flag flipped in `DEFAULT_CONFIG` has a harness report in `tools/eval_results/` that passes the gate in section 7.3. No flag is flipped on the paper's numbers (they predate the M0 fix to the scoring set). |
| G4 | Less tag-count bias | Spearman(score, number of weighted features) decreases on all four panel commanders versus the re-run baseline (reported, directional; no fixed threshold until the baseline is re-measured). |
| G5 | Numbers mean what they say | No tile shows an inclusion percentage for a card without EDHRec data. Every tile shows Fit; a card's Fit is identical on every tab. Raw score appears only in the tooltip, detail view and Diagnostics. |
| G6 | One selection implementation | `filters.js` contains no scoring, ranking or filter predicate. `WEIGHTS` JSON, `data-features`, `data-inclusion` and the `9999` sentinel are gone from the page. |
| G7 | Responsive | The Ur-Dragon (about 31.6k candidates), N = 50, warm cache: panel request <= 250 ms server time (default mutes), <= 500 ms on the first request with a custom mute set; cold build <= 2.0 s excluding network **(assumption: dev laptop; verify in WP-1)**. A repeat load of a cached commander makes 0 EDHRec requests. |
| G8 | Picks can be evaluated | From any tile, one action opens a large image, rules text, the full score breakdown, "plays like" comparables and Scryfall + EDHRec links. |
| G9 | Picks can be collected | Add/remove on every tile; running count and total price; survives reload and browser restart; "Copy as decklist" yields exactly `1 Card Name` lines. |

## 3. Non-goals

- Deck-upgrade mode: cut suggestions, swaps, role gaps, pasted decklists (M2).
- Front-end framework, build step, database, accounts, hosting.
- Centering lifts (PM decision). Baseline imputation for off-page deck cards (paper item 7; M2).
- New price sources, switching away from `default_cards`, changing the Creatures-only-under-Creatures rule.
- Changing the meaning of Broad / Balanced / Fine. Art tags.
- Virtualised scrolling, DOM morphing, export formats other than plain decklist lines.
- A JavaScript unit-test runner **(assumption: not wanted; JS is verified in the browser via the repo's Playwright `verify` skill)**.

## 4. Work packages

### 4.1 Re-cut and why

The five packages suggested in the brief become eight, for three reasons found in the code:

1. **Three packages would need `services/analysis.py`, `services/bulk.py` and `templates/_card.html` at the same time.** WP-0 lands every shared seam and additive field first; WP-3 lands every markup hook and the stats macros. After that the parallel packages touch disjoint files.
2. **The spine is about 1.5-2 days.** It is split into backend (WP-1) and front-end switch (WP-3), with a compatibility flag so the app works between them.
3. **Filter semantics (Pauper via `ever_common`, no price sentinel, float inclusion cap) and the Fit calculation move into the spine.** Selection and ranking are written once in WP-1; implementing today's bugs there only to fix them in a later package would be waste. WP-4 keeps what the user reads: the wording and placement of the numbers.

| WP | Title | Size | Depends on | Can run alongside |
|---|---|---|---|---|
| WP-0 | Foundations: scoring seam, data fields, panel fixtures | 0.5 d | M0 merged | nothing (lands alone) |
| WP-1 | Spine backend: pipeline, caches, server-side selection, ranking, panel endpoint | 1 d | WP-0 | WP-2a, WP-2b |
| WP-2a | Evaluation harness and re-baseline | 0.5 d | WP-0 | WP-1 |
| WP-2b | Scoring quality: denylist, collapse, sqrt, optional shrinkage | 1 d | WP-2a | WP-1, WP-3, WP-4, WP-5, WP-6 |
| WP-3 | Spine front end: panel-driven controls, state, Diagnostics, tile hooks | 1 d | WP-1 | WP-2b |
| WP-4 | Honest numbers: Fit display, inclusion, rank, sample size | 0.5 d | WP-3 | WP-2b, WP-5, WP-6 |
| WP-5 | Card detail and "plays like" | 0.75 d | WP-3 | WP-2b, WP-4, WP-6 |
| WP-6 | Shortlist tray and export | 0.75 d | WP-3 | WP-2b, WP-4, WP-5 |

```
WP-0 --+--> WP-1 ----> WP-3 --+--> WP-4
       |                      +--> WP-5
       |                      +--> WP-6
       +--> WP-2a --> WP-2b (code merges any time; DEFAULT_CONFIG flips only after WP-3)
```

Critical path 0 -> 1 -> 3 -> {5, 6}: about 3.25 days. Total about 6 agent-days.

**Ordering rule for WP-2b:** its code may merge at any time, but each `DEFAULT_CONFIG` flag flips in its own one-line commit, with the harness report attached, and only after WP-3 has merged. Before WP-3 the old client re-scores with plain sums and would contradict a normalised server score.

### 4.2 File-ownership map

A file appears in one column per wave. "new" = created by that package.

| File | Wave 0 | Wave 1 | Wave 2 | Wave 3 |
|---|---|---|---|---|
| `services/analysis.py` | WP-0 | WP-2b | WP-2b | WP-2b |
| `services/tag_policy.py` (new) | | WP-2b | WP-2b | WP-2b |
| `tools/__init__.py`, `tools/loo.py`, `tools/eval_scoring.py`, `tools/eval_results/` (new) | | WP-2a, then WP-2b | WP-2b | WP-2b |
| `services/bulk.py`, `services/scryfall.py` | WP-0 | | | |
| `services/pipeline.py`, `services/selection.py`, `services/ttl_cache.py` (new) | | WP-1 | WP-3 (delete legacy flag only) | WP-4 (`pipeline.py`: sample context only) |
| `services/edhrec.py` | | WP-1 | | WP-4 |
| `services/archidekt.py` | | WP-1 | | |
| `app.py` | | WP-1 | | WP-5 (one route) |
| `services/card_detail.py`, `templates/_card_detail.html` (new) | | | | WP-5 |
| `templates/commander.html` | | WP-1 (includes only) | WP-3 | WP-4 (header line, inclusion-cap label) |
| `templates/_panel_slept_on.html`, `_panel_edhrec.html`, `_panel_deck.html` (new) | | WP-1 | WP-3 | |
| `templates/_card.html` | | | WP-3 | |
| `templates/_stats.html` (new: `fit_line`, `inclusion_line`, `price_line` macros) | | | WP-3 (today's wording) | WP-4 |
| `static/js/filters.js`, `static/css/style.css` | | | WP-3 | WP-4 |
| `static/js/card-detail.js`, `static/css/card-detail.css` (stubs by WP-3) | | | WP-3 | WP-5 |
| `static/js/shortlist.js`, `static/css/shortlist.css` (stubs by WP-3) | | | WP-3 | WP-6 |
| `tests/build_fixtures.py`, `tests/helpers.py`, `tests/fixtures/` (bulk sample, EDHRec pages), `setup.cfg` | WP-0 | | | |
| `tests/fixtures/golden_top10_atraxa.json` | | | | WP-2b (regenerate per flip, in the same commit, per `CLAUDE.md`) |
| `tests/test_app.py`, `tests/test_scoring.py` (existing M0 tests) | pass unchanged | pass unchanged | WP-3 (markup-dependent assertions in `test_app.py` only) | |
| New test files | `test_model_seam.py` | `test_pipeline.py`, `test_selection.py`, `test_ttl_cache.py`, `test_routes.py`; `test_loo.py`, `tests/eval/`; `test_tag_policy.py`, `test_scoring_model.py` | `test_panels_markup.py` | `test_honest_numbers.py`, `test_card_detail.py` |
| `CLAUDE.md`, `CODEBASE-GUIDE.md`, `memory/` | | | | integrator, at M1 close |

Rules that keep the map true: the page route passes `view.template_context()` to the template unchanged, so adding a context key never needs `app.py`; the tile calls the `_stats.html` macros, so WP-4 never edits `_card.html`; WP-5 and WP-6 never edit `_card.html` either (they bind to hooks from WP-3, and WP-5 imports the same macros); each package adds its own test file rather than editing another's.

---

### WP-0 — Foundations

**Goal:** land every cross-cutting seam and additive field with zero behaviour change.

| Story | Acceptance criteria |
|---|---|
| As an engineer I can change scoring internals without touching callers. | `analysis.build_model(...)` reproduces today's weights and scores exactly; `tests/test_scoring.py` (including the Atraxa golden Top 10) passes unchanged; a new test asserts `model.score(card)` equals `analysis.score_card(card, weights)` for every card of both fixture commanders. |
| As an engineer I can read a tag's parents and a card's rules text. | New accessors below return correct values on the fixture sample; old callers unaffected. |
| As the PM I have a fixed panel. | EDHRec fixtures exist for all four panel commanders; `pytest -m eval` is a recognised, default-deselected marker. |

**Files changed:** `services/analysis.py`, `services/bulk.py`, `services/scryfall.py`, `tests/build_fixtures.py`, `tests/helpers.py`, `tests/fixtures/*`, `setup.cfg`. **Created:** `tests/test_model_seam.py`.

**Signatures introduced**

```python
# services/analysis.py — behaviour-preserving seam; existing functions stay as thin wrappers
@dataclass(frozen=True)
class ScoringConfig:
    apply_denylist: bool = False
    inherit_functional_parents: bool = False
    exclude_basics_from_estimation: bool = False
    collapse_identical: bool = False
    length_norm: str = "none"            # "none" | "sqrt"
    shrinkage_kappa: float = 0.0
    min_support: int = 3
    eps: float = 1e-4
DEFAULT_CONFIG = ScoringConfig()

def raw_features(card, level=DEFAULT_LEVEL, include_types=False,
                 config=DEFAULT_CONFIG) -> tuple[str, ...]      # model-independent
def build_model(scoring_cards, level=DEFAULT_LEVEL, include_types=False,
                config=DEFAULT_CONFIG) -> "FeatureModel"
def sections_for(card) -> tuple[str, ...]   # rule lifted out of partition_by_type

class FeatureModel:                          # immutable
    config: ScoringConfig; level: str; include_types: bool
    stats: tuple[dict, ...]                  # Diagnostics rows, weight-descending
    weights: Mapping[str, float]
    default_inactive: frozenset[str]         # empty until WP-2b
    def canonical(self, raw: Iterable[str]) -> tuple[str, ...]
    def score_features(self, feats, inactive: frozenset[str] | None = None) -> float
    def breakdown_features(self, feats, inactive=None, top_n=None) -> list[tuple[str, float]]
    def score(self, card, inactive=None) -> float     # inactive=None -> default_inactive

# services/bulk.py — additive
def store_generation() -> int                 # increments on every _publish
def tag_parents_of(slug: str) -> tuple[str, ...]
def tag_description(slug: str) -> str
def card_by_oracle_id(oracle_id: str) -> dict | None
```

**Data-shape changes**

| Where | Change |
|---|---|
| `bulk._trim` record | + `oracle_text` (faces joined with `\n//\n`), `mana_cost`, `scryfall_uri` |
| Card dicts from `scryfall._details_from_record`, `_empty_card_details`, `get_color_identity_pool` | + `edhrec_rank: int \| None`, `scryfall_uri: str`. `oracle_text` is **not** copied onto card dicts (read on demand by WP-5). |
| `tests/build_fixtures.py` | keeps the three new raw fields when stripping; adds `vazi-keen-negotiator` and `krenko-mob-boss` pages; bulk sample re-recorded |
| `setup.cfg` | adds an `eval` marker next to M0's `live`; `addopts = -m "not live and not eval"` |

**Verification:** `pytest` green; `flake8 .`; golden test untouched. Browser: Atraxa renders identically to before (no visible change). Record peak memory before/after (oracle text adds an estimated 8-10 MB **(assumption)**).

---

### WP-1 — Spine backend

**Goal:** one function builds the commander view; selection happens on the server before truncation; a panel endpoint returns HTML; EDHRec/Archidekt payloads and scored pools are cached. Design detail in section 5.

| Story | Acceptance criteria |
|---|---|
| Lists fill under filters. | `select_slept_on` on a synthetic pool of 5,000 candidates with 1% commons returns exactly N per section whenever >= N qualify, under every combination of pauper / price / inclusion cap / hide-in-deck / mutes. |
| One selection rule. | Predicate order in 5.4 is implemented once in `services/selection.py`; a card with score <= 0 after mutes is never returned. |
| Pauper means "ever printed at common". | Uses `ever_common`; a card whose displayed printing is uncommon but which has a common printing passes. |
| No price sentinel. | `price_usd is None` passes any price cap and carries `price_unknown: True` (pending customer Q5). |
| Inclusion cap is honest. | Compares floats; applies only where `edhrec_has_data`; `incl_cap = 0` returns off-page cards only. |
| Repeat loads are local. | Second request for the same commander makes 0 EDHRec calls (`fake_http.edhrec_calls()` unchanged); `?refresh=1` on the page route forces a refetch. |
| Route is routes only. | `commander()` body is param parsing, one pipeline call and a render; no service calls besides `pipeline`. |
| Nothing breaks before WP-3. | With `LEGACY_CLIENT_FILTERS = True` the page renders the same 100-card pools and context keys as today, so the old `filters.js` keeps working. |

**Created:** `services/pipeline.py`, `services/selection.py`, `services/ttl_cache.py`, `templates/_panel_slept_on.html`, `templates/_panel_edhrec.html`, `templates/_panel_deck.html`, four test files. **Changed:** `app.py`, `services/edhrec.py`, `services/archidekt.py`, `templates/commander.html` (panel bodies replaced by `{% include %}`; markup moved verbatim).

**Signatures introduced**

```python
# services/pipeline.py
@dataclass(frozen=True)
class ViewParams:            # scope: changes need a new fetch and/or a re-score
    slug: str; tag: str = ""; budget: str = ""; bracket: str = ""
    level: str = analysis.DEFAULT_LEVEL; include_types: bool = False; deck_id: str = ""

@dataclass(frozen=True)
class SelectionParams:       # cheap: applied per request to a cached pool
    n: int = 50; price_max: float | None = None; pauper: bool = False
    incl_cap: float = 0.10; hide_in_deck: bool = True
    mute: frozenset[str] = frozenset(); allow: frozenset[str] = frozenset()

def parse_view_params(slug, args) -> tuple[ViewParams, list[str]]       # validation + warnings, moved from the route
def parse_selection_params(args, prefs: Mapping | None = None) -> SelectionParams   # clamps, never raises
def resolve(view, sel, refresh=False) -> Resolved | ViewError           # pool, ranking, join, display cards;
                                                                         # shared by page, panels and WP-5
def build_commander_view(view, sel, refresh=False) -> CommanderView | ViewError
def build_panel(view, sel, panel: str) -> dict | ViewError              # template context for one panel
def get_scored_pool(...) -> ScoredPool                                   # cached; see 5.5
class Ranking:        def fit_of(self, score: float) -> tuple[float, int]   # (percentile 0-100, rank from 1); see 5.9
class CommanderView:  def template_context(self) -> dict
class ViewError:      status: int; message: str

# services/selection.py — pure
def passes(cand, score, sel, join) -> bool
def select_slept_on(pool, ranking, sel, join, top_n=10) -> dict
def filter_display_cards(cards, sel) -> list[dict]      # EDHRec tab: price + pauper only

# services/ttl_cache.py
class TTLCache:
    def __init__(self, maxsize: int, ttl: float, clock=time.monotonic)
    def get(self, key, default=None); def set(self, key, value, ttl=None)
    def get_or_build(self, key, build, ttl=None)        # per-key lock: one build under concurrency
    def invalidate(self, key=None)

# app.py
GET /commander/<slug>                    # unchanged URL; accepts selection params too
GET /commander/<slug>/panel/<panel>      # panel in {"slept-on", "edhrec", "deck"}
```

`edhrec.fetch_commander_scope` returns a shallow copy of the cached payload carrying `served_scope` and a new `fetched_at: float`; cached payloads are never mutated.

**Data-shape changes**

| Where | Change |
|---|---|
| Card dict (rendered cards, all three panels) | + `edhrec_has_data: bool`, `price_unknown: bool`, `fit_pct: float`, `fit_rank: int`, `contrib: list[[feature, weight]]` (top 5, after mutes), `sections: tuple[str, ...]`. `features` kept until WP-3 removes its last reader. |
| Template context | + `slept_on = {"top": [...], "top_n": 10, "sections": [{"label", "type", "cards", "qualifying"}], "pool_size", "qualifying"}`, `selection` (dict), `view_query` (canonical query string). `overall_pool`, `top_overall_n`, `type_sections`, `feature_weights` remain only while `LEGACY_CLIENT_FILTERS` is true. |

**Verification:** pytest — parity test (pipeline output equals a recorded snapshot of today's route context for Atraxa and Thrasios + Tymna on the fixture store); selection property tests on synthetic pools; percentile maths (ties, extremes, mutes; same card same Fit in every panel); TTL expiry, LRU eviction and single-build-under-threads tests; a cached payload is unchanged after a request that sets `forced_inclusion`; route tests for 200 / 404 / 502 and for every invalid parameter being clamped, never a 500. Browser: page unchanged; `curl "/commander/atraxa-praetors-voice/panel/slept-on?pauper=1&n=10"` returns 10 tiles in Top 10 and 10 per populated section; server log shows no EDHRec fetch on the second request.

---

### WP-2a — Evaluation harness and re-baseline

**Goal:** the paper's leave-one-out protocol as repo tooling, generic over `ScoringConfig`, with a pass/fail gate. Design in section 7.

| Story | Acceptance criteria |
|---|---|
| I can compare a candidate config with the baseline on the same data in one run. | `python -m tools.eval_scoring --candidate length_norm=sqrt` prints per-commander and pooled tables for baseline and candidate and exits 0/1 on the gate. |
| The harness is correct. | Cross-checked once against `paper/experiments/leave_one_out.py` on same-day data: `DEFAULT_CONFIG` against its `sum_weighted`, `length_norm=sqrt` (reference implementation inside the harness) against its `sqrt_weighted`, agreeing within one held-out card per cell; the comparison is recorded in the baseline report. Incremental leave-one-out equals full recomputation on the fixture commanders (unit test). |
| The baseline is current. | `tools/eval_results/baseline-<date>.json` is committed, measured on the post-M0 scoring set, with bulk `as_of` and fixture hashes recorded. |

**Created:** `tools/__init__.py`, `tools/loo.py`, `tools/eval_scoring.py`, `tools/eval_results/`, `tests/test_loo.py` (offline, sample store, smoke + determinism), `tests/eval/test_scoring_gate.py` (`@pytest.mark.eval`, real `cache/`). **Changed:** none outside those.

```python
# tools/loo.py
PANEL = ("vazi-keen-negotiator", "atraxa-praetors-voice", "the-ur-dragon", "krenko-mob-boss")
def run_commander(page: dict, config, level="Balanced", include_types=False, holdout="card") -> dict
def run_panel(configs: dict[str, ScoringConfig], slugs=PANEL, holdout="card") -> dict
def gate(baseline: dict, candidate: dict) -> tuple[bool, list[str]]
```

**Verification:** `pytest` (offline part); `pytest -m eval` locally with the real cache; runtime <= 3 minutes per config across the panel (paper: 113 s for seven variants in one pass). No browser check.

---

### WP-2b — Scoring quality

**Goal:** implement the PM's candidates in order, each behind a `ScoringConfig` flag, each flipped only on a passing gate.

| Step | Flag | Behaviour | Acceptance criteria |
|---|---|---|---|
| 1a | `apply_denylist`, `exclude_basics_from_estimation` | Features matching `tag_policy` are in `model.default_inactive`; their stats rows carry `denied` and `deny_category`. Basic lands are dropped from the estimation set. | With basics excluded, a feature carried only by basic lands (Atraxa's `eponymous` in the paper's data) no longer reaches minimum support; no denied feature appears in any default breakdown. Re-enabling one via `allow=` changes scores for its carriers only. |
| 1b | `inherit_functional_parents` | A denied raw tag also contributes its nearest non-denied ancestors before capping (section 6.4). | A card whose only tag is `cycle-ons-fetchland` (depth 4, sole parent `cycle-fetchland`) yields `otag:fetchland` at all three levels; a card tagged `counterspell-with-set-mechanic` yields `otag:counterspell`. Gated separately from 1a. |
| 2 | `collapse_identical` | Features with identical carrier sets in the scoring set form one group: one stats row (`members` lists all), one weight, counted once for a card carrying any active member. | The Ur-Dragon: `roll-d20`, `dnd-monster`, `cycle-clb-ancient-dragon` produce one row; a card with all three gains the weight once. |
| 3 | `length_norm="sqrt"` | `score = sum(active weights) / sqrt(k)`, `k` = active weighted groups the card carries. | Matches `tools/loo.py`'s reference implementation to 1e-9; muted features are removed from `k`. |
| 4 (optional) | `shrinkage_kappa` | Paper eq. for shrinkage with `kappa` pseudo-cards at the page means; try kappa in {1, 2, 3, 5}. | Ship only if a kappa passes the gate; otherwise leave at 0 and record the result. |

Centering is not implemented. `buzzword_score` keeps its name and holds the (normalised) raw score.

**Created:** `services/tag_policy.py`, `tests/test_tag_policy.py`, `tests/test_scoring_model.py`. **Changed:** `services/analysis.py`, `tools/loo.py` (group hold-out mode), golden fixture (regenerated with `UPDATE_GOLDEN=1` at each flip, diff reviewed).

```python
# services/tag_policy.py — pure data + pure functions over bulk's hierarchy accessors
@dataclass(frozen=True)
class DenyRule: kind: str; value: str; category: str; reason: str   # kind: "subtree" | "prefix" | "tag"
DENY_RULES: tuple[DenyRule, ...]
MUST_STAY_FUNCTIONAL: frozenset[str]
def deny_category(slug: str) -> str | None          # memoised per bulk.store_generation()
def functional_parents(slug: str) -> frozenset[str]
def unmatched_rules() -> list[DenyRule]             # taxonomy-drift check
```

**Data-shape changes:** `feature_stats` rows + `denied: bool`, `deny_category: str`, `deny_reason: str`, `members: list[str]` (length 1 when not collapsed). Card dict unchanged.

**Verification:** pytest unit tests per step on hand-built scoring sets; `pytest -m eval` report per step committed to `tools/eval_results/`. Browser (after WP-3): Atraxa and The Ur-Dragon Top 10 contain no pick explained by a denied feature; Diagnostics shows denied rows unchecked with a category badge; ticking one re-ranks.

---

### WP-3 — Spine front end

**Goal:** the page drives the panel endpoint; the client holds no selection logic; state survives; tiles carry every hook later packages need.

| Story | Acceptance criteria |
|---|---|
| Changing price / Pauper / inclusion cap / N / hide-in-deck updates the grids without a reload. | One debounced (150 ms) request per change burst; in-flight requests aborted; a late response never overwrites a newer one; scroll position unchanged. |
| Diagnostics toggles are applied by the server. | Unticking a row sends it in `mute`; ticking a denied row sends it in `allow`; Slept On refreshes at once, EDHRec and Deck panels refresh when next shown. |
| My settings come back. | Filter values are in the URL (reload and bookmark reproduce the view) and in the `sleeper_prefs` cookie (a new commander starts with my last values). |
| Scope changes keep my filters. | Theme / Budget / Bracket / Level / Include-types still reload the page, carrying selection params; `mute` and `allow` are dropped when tag, level or include-types change. |
| Tiles are ready for detail and shortlist. | Hooks in 5.7 are present on every tile in all three panels; stub JS/CSS files exist and are linked. |
| Diagnostics shows what the model did. | The table renders `denied` rows unchecked with a category badge and reason, and collapsed groups as one row listing `members`; both fields are optional, so the table is correct before and after WP-2b. |
| Old client logic is gone. | G6 holds; `LEGACY_CLIENT_FILTERS` and the legacy context keys are deleted. |

**Changed:** `static/js/filters.js` (rewrite), `templates/commander.html`, `templates/_card.html` (one `card_tile` macro replacing `card_item` / `slept_on_card`), the three panel partials (per-section "Showing X of Y qualifying"), `static/css/style.css`, `services/pipeline.py` (flag removal only). **Created:** `templates/_stats.html` (macros `fit_line(card)`, `inclusion_line(card, sample=none)`, `price_line(card)`, initially with today's wording), `tests/test_panels_markup.py`, and empty stubs `static/js/card-detail.js`, `static/js/shortlist.js`, `static/css/card-detail.css`, `static/css/shortlist.css`.

All controls (including the N and inclusion-cap sliders, which sit inside the Slept On section today) stay in `commander.html`, outside the swapped `.panel-body`, so a refresh never replaces a control mid-drag.

**Data-shape changes:** card dict loses `features` (replaced by `contrib`). Template context loses the legacy keys. New control: "Hide cards already in my deck" (only when a deck is linked; default on).

**Verification:** pytest — rendered HTML contains no `data-features`, `data-inclusion`, `9999` or `feature-weights`; every tile has the hook attributes. Browser (Playwright): Atraxa, Pauper on -> Top 10 shows 10; The Ur-Dragon likewise; price cap 0.25 -> every grid full or labelled with its true qualifying count; untick a Diagnostics row -> order changes and no tile shows a non-positive score; reload -> same view; open a second commander -> filters pre-filled from the cookie; theme change -> tab and scroll restored.

---

### WP-4 — Honest numbers

| Story | Acceptance criteria |
|---|---|
| Fit is the primary number. | Every tile shows `Fit` formatted per 5.9 (value computed in WP-1); sort order equals raw-score order; Fit ignores price / Pauper / inclusion filters and follows mutes. |
| Raw score is secondary. | Appears in the tooltip ("raw 0.612, 9 features, #74 of 24,419") and Diagnostics only. |
| Inclusion is honest. | With data: "In 7.4% of decks (521 of 7,019)". Without: "Not on EDHRec page (under ~5%)", the 5 taken from the page's own minimum inclusion. The string "0.0%" never appears for a card without data. |
| The inclusion-cap control says what it does. | Label reads "On-page cards up to X%; off-page cards always shown"; at 0 it reads "Off-page cards only". |
| I can see how much to trust the page. | Header shows "EDHRec sample: N decks"; below 500 decks a "small sample" chip appears **(assumption: threshold)**. Tiles show "EDHRec rank #N" when Scryfall has one. |

**Changed:** `templates/_stats.html` (macro bodies), `services/pipeline.py` (sample context only), `services/edhrec.py` (`num_decks` / `potential_decks` on card dicts and in `inclusion_index_from_data`), `templates/commander.html` (header line, inclusion-cap label), `static/js/filters.js` (tooltip text), `static/css/style.css`. **Created:** `tests/test_honest_numbers.py`. No new signatures: the macro names and arguments are fixed by WP-3, `Ranking.fit_of` by WP-1.

**Data-shape changes:** card dict + `edhrec_num_decks: int | None`, `edhrec_potential_decks: int | None`. Context + `sample = {"potential_decks": int | None, "inclusion_floor": float, "small": bool}`.

**Verification:** pytest — honest-inclusion and Fit strings over rendered HTML for cards with and without data; no "0.0%" for a card without data; sample context from the fixture pages. Browser: an off-page Atraxa pick reads "Not on EDHRec page"; Vazi's header shows its deck count (609 on 2026-11-25) without a chip; a commander under 500 decks shows the chip.

---

### WP-5 — Card detail and "plays like"

| Story | Acceptance criteria |
|---|---|
| I can read a card without leaving the app. | The detail action opens an overlay with the 488px image, name, mana cost, type line, rules text (both faces), price, rarity and "printed at common" where true; Esc and click-outside close it; focus returns to the tile. |
| I can see why it scored. | Full contribution list (every active weighted feature, with weight), Fit, raw score, rank, honest inclusion, EDHRec rank. |
| I can see what it plays like. | Up to 3 EDHRec-recommended cards sharing the most weighted features, each with its inclusion, an "In deck" badge where true, and the top 3 shared features. A pick with no positive shared feature shows "No close comparable". |
| I can go deeper. | Links to the card on Scryfall (`scryfall_uri`) and on EDHRec, and to the commander's EDHRec page; all open in a new tab. |

**Created:** `services/card_detail.py`, `templates/_card_detail.html`, `tests/test_card_detail.py`; fills `static/js/card-detail.js`, `static/css/card-detail.css`. **Changed:** `app.py` (one route).

```python
# app.py
GET /commander/<slug>/card/<oracle_id>      # view params + mute/allow; returns an HTML fragment

# services/card_detail.py — pure
def comparables(card_feats, reference_cards, model, inactive, n=3) -> list[dict]
#   similarity = sum of w_f over active features shared by both with w_f > 0; ties -> higher inclusion
def build_detail(resolved, oracle_id) -> dict | None      # resolved = pipeline.resolve(view, sel)
```

The fragment imports `fit_line` / `inclusion_line` / `price_line` from `_stats.html`, so its wording follows WP-4 without either package editing the other's files.

`reference_cards` is a parameter on purpose: M1 passes the EDHRec recommendations; M2 passes the user's deck to get "replaces" candidates.

**Data shapes:** fragment context `{card, oracle_text, mana_cost, breakdown, plays_like: [{name, oracle_id, image_uri, edhrec_inclusion, in_deck, similarity, shared: [[feature, weight]]}], links}`. EDHRec card link: the cardview `url` when the card is on the page, else `https://edhrec.com/cards/<slugify(front face)>` **(assumption: card pages use the commander slug rule)**. Tiles without an `oracle_id` (live-fallback cards) render no detail action.

**Verification:** pytest — comparables on a hand-built model (ordering, ties, mutes, empty case); route 200 / 404; fragment contains rules text for a DFC. Browser: open detail from each tab; keyboard close; links resolve for an on-page and an off-page card.

---

### WP-6 — Shortlist tray and export

| Story | Acceptance criteria |
|---|---|
| I can collect picks. | The tile's shortlist button toggles membership; state is reflected on every tile for that card in every panel and re-applied after each panel refresh. |
| I can see what I have. | A tray shows count, total of known prices, "+ N unpriced" when any, and the list with remove buttons; collapsible; hidden when empty. |
| It survives. | Reload, scope change and browser restart keep the list. Lists are separate per commander slug + deck id. |
| I can take it elsewhere. | "Copy as decklist" puts `1 Card Name` lines (front-face name for DFCs, list order) on the clipboard and confirms with the existing toast; "Clear" asks once. |
| M2 can attach a cut. | Each item has a `cut` field (always `null` in M1) and the store is versioned. |

**Files:** fills `static/js/shortlist.js`, `static/css/shortlist.css`. No server change.

```js
// localStorage key: "sleeper:shortlist:v1:<canonical-slug>:<deck-id or 'none'>"
{ "v": 1, "items": [ { "oracle_id": "...", "name": "...", "price_usd": 1.25, "fit_pct": 99.7,
                       "added_at": 1795618719, "cut": null } ] }
// window.Shortlist = { add, remove, has, items, clear, toDecklist }   // toDecklist is pure
```

**Verification:** no pytest. Browser (Playwright): add three cards across two tabs -> count 3 and correct total; refresh a panel -> buttons still show membership; reload -> persists; second commander -> empty; copy -> clipboard text equals three `1 Name` lines; corrupt the stored JSON -> tray starts empty without an error.

---

## 5. Server-side selection design

### 5.1 Endpoint

`GET /commander/<slug>/panel/<panel>` with `<panel>` in `slept-on`, `edhrec`, `deck`.

| Param | Type / range | Default | Kind | Notes |
|---|---|---|---|---|
| `tag`, `budget`, `bracket`, `level`, `include_types`, `deck` | as today | as today | view | Same validation as the page route |
| `n` | int 1-100 | 50 | selection | Per type section; Top 10 stays 10 |
| `price_max` | float >= 0, empty = none | none | selection | USD |
| `pauper` | 0 / 1 | 0 | selection | `ever_common` |
| `incl_cap` | int 0-100 (percent; stored as a fraction) | 10 | selection | 0 = off-page only |
| `hide_in_deck` | 0 / 1 | 1 | selection | No effect without a deck |
| `mute` | comma-separated feature ids, max 200 | empty | selection | Features the user switched off |
| `allow` | comma-separated feature ids, max 200 | empty | selection | Denied features the user switched on |

Effective inactive set = `(model.default_inactive - allow) | mute`. Unknown ids are ignored. Out-of-range values are clamped. The page route accepts the same selection params and additionally `refresh=1`.

### 5.2 Response: HTML fragment (recommended) rather than JSON

| | HTML fragment | JSON |
|---|---|---|
| Rendering paths | One (Jinja `card_tile`) | Two (Jinja for first paint, JS for updates) |
| Risk of client/server drift | None | The problem this milestone removes |
| Payload at N = 50 | about 400 KB **(assumption)**, localhost | Smaller, irrelevant locally |
| Fits "no framework, no build step" | Yes | Needs a client template |

Response: `200 text/html`, `Cache-Control: no-store`, body `<div class="panel-body" data-panel="slept-on" data-pool-size="24419" data-qualifying="4212" data-ms="38">...</div>`. Sections with no selected cards are omitted, heading included. Errors return a small fragment with `data-error` and the page route's status codes (404, 502).

### 5.3 What stays on the client

Tab switching; reading controls and building the query; fetch + swap (debounce, abort, stale-response guard); `history.replaceState`; writing the prefs cookie; positioning the tooltip (content comes from server-rendered `data-contrib`); Diagnostics checkbox state; clipboard and toast; detail overlay shell; shortlist. Nothing else.

### 5.4 Selection rule (single implementation, in this order)

1. Score > 0 after the inactive set is applied.
2. Not a commander on the page (excluded at pool build).
3. `hide_in_deck` and the card is in the linked deck -> out.
4. `pauper` -> `ever_common` must be true.
5. `price_max` set -> `price_usd is None` passes (flagged `price_unknown`); otherwise `price_usd <= price_max`.
6. `not edhrec_has_data or edhrec_inclusion <= incl_cap` (floats).

Candidates are scanned in rank order; Top 10 takes the first 10 that pass; each type section (`analysis.sections_for`, creatures only under Creatures) takes its first `n`. The scan runs to the end to report `qualifying` counts (about 31k cheap predicate calls). The EDHRec panel applies rules 4-5 only and omits emptied categories; the Deck panel applies no filter.

### 5.5 Caching and invalidation

| Cache | Key | TTL | Max | Invalidated by |
|---|---|---|---|---|
| EDHRec page payload (`edhrec.py`) | URL | 12 h; not-found 10 min; network errors never cached | 32 | TTL; `refresh=1` |
| Archidekt deck (`archidekt.py`) | deck id | 5 min | 16 | TTL; `refresh=1` |
| Raw features (`pipeline.py`) | (bulk generation, level, include_types, inherit flag) -> `{oracle_id: tuple}` | none | 6 | new bulk generation |
| Scored pool (`pipeline.py`) | (bulk generation, canonical slug, scoring tag, level, include_types, deck fingerprint, scoring payload `fetched_at`, `ScoringConfig`) | none | LRU 8 | any key part changing |
| Rankings for non-default inactive sets | (pool key, inactive set) | none | LRU 4 per pool | with the pool |

- **Yes, cache the scored pool per (commander, scoring scope, level, include_types).** Budget and bracket are deliberately not in the key: they do not move scores. Their inclusion data and "in EDHRec list" flags are joined at selection time from the display view by normalised name.
- Deck fingerprint = SHA-1 of the sorted normalised card names, so an edited Archidekt deck rebuilds and an M2 pasted list needs no new key.
- Raw features are commander-independent; caching them makes later pool builds for other commanders cheaper.
- A pool holds lightweight candidate records referencing the shared bulk records; full card dicts are materialised only for the at most about 800 rendered tiles. Estimated 6-10 MB per five-colour pool **(assumption; measure)**.
- All caches are in-process and die with the dev server (and with each Werkzeug reload). `get_or_build` holds a per-key lock so three concurrent panel requests build once.

### 5.6 Performance budget

| Path | Budget (The Ur-Dragon) | How it is met |
|---|---|---|
| Cold page | network + <= 2.0 s | today's about 0.5 s scoring + pool build; raw-feature cache |
| Warm page | <= 400 ms | cached pool; render about 700 tiles |
| Panel, default inactive set | <= 250 ms | cached ranking; scan + render |
| Panel, new mute set | <= 500 ms, then <= 250 ms | re-score from cached per-candidate feature tuples (about 100k additions), sort, cache ranking |
| Detail fragment | <= 100 ms | cached pool + one record lookup |

Each response carries `data-ms`; the route logs it. Budgets are checked by hand in WP-1 and WP-3; tests assert behaviour, not timing.

### 5.7 Tile and page hooks (landed by WP-3; a contract for WP-4/5/6)

```html
<body data-commander-slug="atraxa-praetors-voice" data-deck-id="" data-view-query="level=Balanced">
<div class="card-item" data-oracle-id="..." data-name="..." data-price="1.25" data-fit="99.7"
     data-in-deck="0" data-contrib='[["otag:proliferate",0.094]]'>
  <button type="button" class="card-action js-detail" aria-label="Details"></button>
  <button type="button" class="card-action js-shortlist-toggle" aria-pressed="false"></button>
  <button type="button" class="card-action js-copy-name" aria-label="Copy name"></button>
  ...
</div>
```

`data-price` is empty when unknown. After every swap and once on load, `filters.js` dispatches `sleeper:panel-updated` on `document` with `detail = {panel, root}`. WP-5 and WP-6 bind by event delegation and to that event only.

### 5.8 How state survives

| State | Lives in | Partial update | Scope reload | New session |
|---|---|---|---|---|
| Filters (n, price, pauper, inclusion cap, hide-in-deck) | URL query (source of truth) + `sleeper_prefs` cookie (defaults when the URL is silent) | kept | kept | kept |
| Mutes / allows | URL query | kept | kept for budget / bracket; reset for tag / level / include-types | not kept |
| Active tab | `sessionStorage.activeTab` (existing) | n/a | kept | not kept |
| Scroll | untouched on partial update; `sessionStorage.sleptOnScrollY` on reload (existing) | kept | kept | n/a |
| Shortlist | `localStorage` | kept | kept | kept |

The server reads the cookie, so the first paint already uses the saved filters (no flash, no second request).

### 5.9 Fit

`fit_pct` = 100 x (candidates scoring strictly lower + half the ties) / pool size, over every candidate in the commander's colour-identity pool except the commanders themselves, including candidates scoring <= 0 and EDHRec-recommended cards. It is recomputed under mutes and is unaffected by price / Pauper / inclusion filters. Displayed as an integer below 99 and with one decimal from 99 up ("Fit 99.7"), with the rank in the tooltip. See flag F3: without the decimal every Slept On tile reads 99 or 100.

---

## 6. Tag denylist

### 6.1 Where it lives and how it is applied

- `services/tag_policy.py`: `DENY_RULES`, a tuple of `DenyRule(kind, value, category, reason)`. Plain Python, linted, reviewed in diffs; no file I/O in the scoring path.
- Rule kinds: `subtree` (a tag and all its descendants), `prefix` (slug prefix), `tag` (exact slug).
- **A denied tag is a default-muted feature, not a hidden one.** Feature weights are estimated independently, so "excluded from weight estimation" and "muted by default" give the same scores for every other feature. Denied features therefore keep a Diagnostics row (unchecked, with category badge and reason), are in `model.default_inactive`, and are re-enabled with the same `allow` mechanism as any toggle. One mechanism, no extra cache key.
- With `collapse_identical`, a group contributes when a card carries at least one **active** member; re-enabling a denied tag that duplicates an active one adds nothing.
- Basic lands are removed from the estimation set by a separate fixed rule (`exclude_basics_from_estimation`); they are already absent from the candidate pool since M0-A.

### 6.2 How a tag gets on the list

Deny a tag only when all of these hold:

1. **About the card, not the game.** Its definition concerns the card's name, set / cycle / product membership, errata or templating history, design taxonomy, or flavour reference, rather than what the card does.
2. **Nothing cares about it.** No black-border card mechanically refers to the property. (`typal-*`, `name-matters`, legendary-matters tags stay.)
3. **Not denied for frequency.** Being very common or very rare is never a reason; support floors and shrinkage handle that.

Process: add a `DenyRule` with a one-line reason; `tests/test_tag_policy.py` must pass (the rule matches at least one tag in the fixture hierarchy, and no rule matches any tag in `MUST_STAY_FUNCTIONAL`, a list of about 30 canonical functional tags such as `ramp`, `removal`, `typal-goblin`, `counters-matter`); run `pytest -m eval` and commit the report. `unmatched_rules()` is logged at startup so a Scryfall rename shows up as a warning rather than a silent gap.

### 6.3 Initial list (provisional)

Measured on the 2026-11-25 snapshot. The rules marked * (eleven subtrees, the `cycle-` prefix, four exact tags) together deny **1,816 of 4,608 tags (39%) and 26,243 of 241,489 taggings (10.9%)**; 19,290 of 36,575 tagged cards carry at least one; 218 cards carry nothing else. Subtrees overlap (most draft-signpost and face/alt-commander tags are also cycle tags), so the "Tags" column does not sum to 1,816. Rows not marked * were found by a keyword scan and are not in that measurement. The list is provisional until WP-2b's gate run.

| Category | Kind | Value | Tags | Example, cards |
|---|---|---|---|---|
| cycle | subtree * | `cycle` ("All the cycles from Magic history") | 1,648 | `cycle-clb-ancient-dragon`, 5 |
| cycle | prefix * | `cycle-` (34 tags not attached to the root) | 34 | `cycle-lci-landcycler` |
| name | subtree * | `card-names` | 36 | `alliteration` 4,557; `namesake-spell` 1,648; `eponymous` 92; `anagram` 45; `shares-name-with-a-set` 32 |
| name | tag * | `vanity-card` | 1 | 167 |
| errata | subtree * | `type-errata`, `keyword-errata` | 54 + 5 | `type-addition-phyrexian` 231; `type-addition-human` 573 |
| errata | tag | `token-errata`, `day-zero-errata`, `notorious-templating`, `old-banish-templating`, `phyrexian-token`, `token-without-a-card`, `unprinted-token` | 7 | 61; 44; 77 |
| product | subtree * | `draft-signpost`, `face-commander`, `alt-commander`, `helper-card`, `unstable-variant` | 116 + 36 + 29 + 6 + 5 | `cycle-one-draft-signpost` 10 |
| product | tag | `guest-designer`, `invitational-card`, `great-designer-search-3`, `legends-retold`, `playtest-forecast`, `potentially-black-border`, `paper-compatible`, `digital-to-paper` | 8 | 524; 185 |
| design | subtree * | `staple-with-set-s-mechanic` | 17 | `bear-with-set-s-mechanic` 303 |
| design | tag * | `mix-and-match` | 1 | 159 |
| design | tag | `references-keyword`, `mechanical-foreshadow`, `mirrored-knight` | 3 | 51; 13; 32 |
| trivia | subtree (root measured as tag *) | `unique-type-line` | 4 | root 2,314; children `unique-creature-type` 74, `unique-plane-type` 72, `unique-planeswalker-type` 43 |
| trivia | subtree | `unique-mana-cost` | 2 | 318 |
| trivia | tag | `unique-token`, `unique-counter`, `unique-cr-reference`, `unique-keyword`, `unique-p-t`, `unique-token-type`, `unique-type-exclusion`, `unique-enchant-target`, `unique-noncreature-token`, `unique-protection`, `unique-evasion` | 11 | 393; 150; 73 |
| flavour | subtree * | `dnd` | 8 | `dnd-character` 206; `dnd-monster` 89 |
| flavour | tag | `40k-model`, `multi-character-card`, `usg-storyline-in-cards`, `tmp-storyline-in-cards`, `sth-storyline-in-cards`, `wth-storyline-in-cards`, `exo-storyline-in-cards` | 7 | 128; 99; 63 |
| bookkeeping | tag * | `unnoted-tracked-information` | 1 | 260 |

Notes:
- A `unique-` prefix rule would be wrong: `unique-counters-matter` (child of `counters-matter`) is functional. Hence exact tags.
- **Deliberately not on the initial list (borderline; customer Q4):** structural tags `activated-ability` (9,262 cards), `triggered-ability` (8,138), `intervening-if-clause` (2,221), `single-target-instant-sorcery` (4,724); complexity descriptors `flavors-of-vanilla` subtree (`virtual-vanilla` 1,634, `french-vanilla` 1,559, ...) plus `vanilla-aura`, `french-vanilla-aura`, `vanilla-equipment`, `french-vanilla-equipment`. The paper notes `triggered-ability` adds +0.50 for Vazi with no bearing on the strategy; `virtual-vanilla` is Krenko's sixth-largest weight and may be standing in for "enters with bodies". WP-2b evaluates each family as an extra candidate and reports it either way.
- Not listed because their carriers are not in the paper Commander pool: `un-design`, `digital-only-mechanics`.
- Not denied: `deprecated-mechanics` (contains functional tags such as `delayed-cantrip`), `token-versions-of-cards`.

### 6.4 Interaction with the hierarchy levels

- Deny rules are tested against the **feature a card ends up with after capping** at the chosen level (Broad 2 / Balanced 3 / Fine 4). Tag depths in this snapshot: 920 at depth 1, 2,417 at 2, 1,074 at 3, 178 at 4, 19 at 5. Denied tags sit mostly at depth 2 (1,519), then 3 (192), 4 (52), 5 (10), 1 (43).
- A tag deeper than the level rolls up to all its level-N ancestors (existing rule). Ancestors inside a denied subtree are denied; ancestors outside it are kept. So a tag with one non-functional and one functional lineage loses only the non-functional one, at every level.
- A tag at or above the level is kept as itself (existing rule), so if it is denied the card gets nothing from it, even when it has a functional parent. This matters: 411 of the 1,648 cycle tags have a second root (171 of those in other denied subtrees; the rest mostly land cycles). Of 5,011 card-to-functional-ancestor links that pass through a denied tag, **4,001 (80%) are not reachable from the card's other tags** (`tapland` 503, `dual-land` 463, `conditional-tapland` 166, `giant-growth` 142, `combat-trick` 142, `modal` 106). The capping rule does not emit most of them today either, so the cycle tag has been the only, noisy, carrier of facts like "is a dual land".
- Hence step 1b, `inherit_functional_parents`: before capping, a denied raw tag adds its nearest non-denied ancestors (walking up through denied ones) to the card's raw tag set. Example: `counterspell-with-set-mechanic` is on 169 cards and `counterspell` on 98; both are depth 2, so today the 169 never emit `counterspell`. Feature generation stays independent of the mute state, so the caches in 5.5 are unaffected. It is gated on its own so its effect is known.
- Levels do not apply to `type:` / `sub:` features and neither does the denylist.

---

## 7. Evaluation harness

### 7.1 Protocol

As `paper/experiments/leave_one_out.py`: for each recommended card, re-estimate from the others, score it and every unrecommended candidate (basics excluded), record its percentile. Targets for the gate are the top synergy quartile of each commander's recommended cards (51-68 cards each, 237 pooled on the paper's data). The harness evaluates any `ScoringConfig` through `analysis.build_model` / `raw_features` / `score_features`, precomputing candidate features once per commander.

### 7.2 Inputs and reproducibility

| Input | Source | Fixed? |
|---|---|---|
| EDHRec pages for the panel | `tests/fixtures/edhrec_<slug>.json` (WP-0) | Frozen; re-recorded deliberately |
| Candidate pool and tags | local `cache/` bulk store | Not frozen; `as_of` recorded in every report |
| Comparison | baseline config and candidate config in the same run, on the same data | Always paired |

Because every decision is a paired comparison in one run, a bulk refresh cannot fake or hide a regression. Reports go to `tools/eval_results/<date>-<candidate>.json` and are committed.

### 7.3 Gate

Reported per commander and pooled: recall at top 1% and top 5% (as counts and shares), AUC for the top quartile, AUC overall and for the bottom quartile, Spearman against synergy, Spearman of score against feature count, share of positive weight from support <= 5.

**Gate used in this PRD (see flags F1 and F2):** a candidate passes when pooled recall at 1% and at 5% are both not lower than the baseline, and no single commander loses more than one held-out card on either metric. The strict per-commander reading (no cell may drop at all) is a one-constant change (`GATE_TOLERANCE_CARDS = 0`); the report prints both verdicts.

The harness also supports `holdout="cycle"`: the held-out card's cycle-mates (cards sharing any `cycle` subtree tag with it) are removed from estimation too. Both protocols are reported for every step.

### 7.4 First task

Re-run the baseline on the post-M0 scoring set (the paper's tables omit the Top / New / High Lift cards, 15-25 per commander) and commit it. Every later comparison is against that file's config, re-run on current data.

---

## 8. Keeping Milestone 2 open

| M2 need | M1 provision |
|---|---|
| Attach a cut to each pick | Shortlist items carry `cut: null`; store is versioned (`v: 1`) |
| Suggest what a pick replaces | `card_detail.comparables` takes `reference_cards`; pass the deck instead of the EDHRec list |
| Rank a deck's weakest cards | Deck cards get `fit_pct` on the same scale as picks (WP-1) |
| Pasted decklists | Pipeline keys decks by content fingerprint, not Archidekt id; `ViewParams.deck_id` is the only Archidekt-specific field and is resolved in one place |
| Role gaps | `FeatureModel.stats` and per-card canonical features are available from the cached pool without re-scoring |
| Server needs the shortlist | Client-only today; an M2 endpoint can accept it as a POST body. Nothing in M1 assumes the server never sees it. |
| New filters | Selection rule is one ordered list in `selection.py`; `SelectionParams` is a frozen dataclass |

---

## 9. Risks

| # | Risk | Likelihood | Mitigation |
|---|---|---|---|
| R1 | Leave-one-out rewards cycle tags (a held-out card's cycle-mates vouch for it; paper 8.3), so the gate may reject the denylist although it removes junk. If it does, G2 and G3 cannot both be met. | High | Report `holdout="cycle"` alongside; the PM arbitrates with both in hand (F2) before any flag flips. |
| R2 | Gate noise: one held-out card moves a cell by 1.5-2 points. | High | Pooled metric plus one-card tolerance (F1); counts printed next to shares. |
| R3 | The paper's numbers predate the M0 scoring-set fix. | Certain | WP-2a re-baselines first; G3 forbids flips on paper numbers. |
| R4 | Fit saturates at 99-100 on every Slept On tile. | Certain | One decimal from 99 up, rank in tooltip; customer Q1. |
| R5 | Cached payloads mutated by a request (the route sets `forced_inclusion`, `served_scope`). | Medium | Cached payloads are immutable; `cards_from_data` already builds fresh dicts; `fetch_commander_scope` returns a shallow copy; test asserts a second read is unchanged. |
| R6 | Stale data after an EDHRec update or deck edit. | Medium | 12 h / 5 min TTLs; `refresh=1`; `fetched_at` in the pool key. |
| R7 | Memory growth from pools, payloads and rules text. | Medium | Bounded LRUs; lightweight candidate records; measure peak RSS in WP-0 and WP-1. |
| R8 | Concurrent panel requests on the threaded dev server build the same pool three times. | Medium | Per-key build lock in `TTLCache.get_or_build`; thread test. |
| R9 | Parallel packages collide. | Medium | Ownership map 4.2; hooks and stubs land in WP-3; context passthrough keeps `app.py` out of WP-4 and WP-6. |
| R10 | Scryfall renames or re-parents tags; a rule silently stops matching. | Medium | Subtree and prefix rules; `unmatched_rules()` warning; `MUST_STAY_FUNCTIONAL` guard. |
| R11 | The fixture bulk sample (about 3.4k cards) cannot show fill behaviour. | Certain | Selection is tested on synthetic pools; fill is confirmed in the browser on real data. |
| R12 | The M0 suite pins today's behaviour in two places (`test_scoring.py` golden, `test_app.py::test_top10_matches_golden`) and asserts on page markup; M1 changes both on purpose. | Certain | WP-0 and WP-1 must leave both files green untouched (that is their parity proof); only WP-3 edits markup assertions and only WP-2b regenerates the golden list. |
| R13 | Panel swaps of about 400 tiles flicker or re-request images. | Low | Images are browser-cached; swap per panel body; revisit only if visible. |
| R14 | EDHRec card-page slugs differ from the commander slug rule. | Low | Use the cardview `url` when present; spot-check five off-page names in WP-5. |

---

## 10. Open questions

### 10.0 Decisions recorded 2026-11-25 (these override the options below)

| Topic | Decision | Source |
|---|---|---|
| Non-functional tags (Q4) | Off by default, re-enableable in Diagnostics. Borderline families stay on unless the evaluation shows removing them helps. | Customer |
| Card click (Q3) | Click opens the detail view; separate controls add to the shortlist and copy the name. | Customer |
| What counts as "slept on" (Q2) | Unplayed (off-page) and underplayed (on-page, low inclusion) cards are both in scope, and the user can vary the underplayed threshold. The inclusion-cap control stays, labelled as the "underplayed" threshold. | Customer |
| Fit display (Q1) | Open: customer asked for more explanation before choosing. Store the percentile and rank; the wording is decided before WP-4. | Pending |
| Unpriced cards under a price cap (Q5) | Keep them, labelled "Price unknown". | PM default |
| Scoring gate (F1) | Pooled top-1% and top-5% recall must not decrease, and no commander may lose more than three held-out cards on either (`GATE_TOLERANCE_CARDS = 3`). The strict verdict is still printed. | PM |
| GitHub issues | Not used for M1; work packages are tracked in this PRD, the plan docs and the PR. | PM (delegated by customer) |

### 10.1 For the customer

**Q1. On Slept On cards, how should Fit read? (With thousands of candidates, every card shown is in the top 1%.)**
- A. (Recommended) A percentile with one decimal near the top, rank on hover: "Fit 99.7" (hover: "#74 of 24,419").
- B. Rank only: "#74 of 24,419".
- C. Compared with the commander's own EDHRec recommendations: "Fits better than 82% of the recommended cards".
- D. A plain 0-100 whole number (most Slept On cards would read 99 or 100).

**Q2. What should count as "slept on" by default?**
- A. (Recommended) Cards that are not on the commander's EDHRec page, plus on-page cards in under 10% of decks, labelled "On EDHRec page" (today's behaviour, honestly labelled).
- B. Only cards that are not on the EDHRec page at all.
- C. Off-page cards in the main lists, with on-page cards under 10% in a separate "Underplayed on EDHRec" row.

**Q3. What should clicking a card do? (Today it copies the name.)**
- A. (Recommended) Click opens the detail view (large image, rules text, why it scored, links); a "+" button adds it to the shortlist; a small button copies the name.
- B. Click adds or removes it from the shortlist; a magnifier button opens the detail view.
- C. Keep click-to-copy; add separate buttons for details and shortlist.

**Q4. Clearly non-functional tag families (cycles, name trivia, errata, draft signposts, "unique-X", product roles, D&D / 40k flavour) will be off by default and can be switched back on in Diagnostics. What about the borderline families?**
- A. (Recommended) Leave them on unless the evaluation shows that removing them helps.
- B. Also switch off the generic structure tags (`triggered-ability`, `activated-ability`, `intervening-if-clause`, `single-target-instant-sorcery`).
- C. Also switch off the "vanilla" descriptors (`virtual-vanilla`, `french-vanilla` and relatives).
- D. Switch off both B and C.

**Q5. With a maximum price set, what should happen to cards that have no known price?**
- A. (Recommended) Keep them, labelled "Price unknown"; the shortlist total says "+ N unpriced".
- B. Hide them whenever a price cap is set.
- C. Add a checkbox "Include unpriced cards", on by default.

### 10.2 Flags on PM decisions

| # | Decision | Issue | Evidence | Recommendation |
|---|---|---|---|---|
| F1 | 1 (gate) | Read per commander and strictly, "must not reduce top-1% and top-5% recall" rejects sqrt normalisation, the only tested change. | `leave-one-out-2026-11-25.json`: The Ur-Dragon top-5% recall falls from .526 to .509 (30 to 29 of 57 cards) while pooled recall rises from 108 to 116 of 237 at 5% and from 49 to 57 of 237 at 1%. One card is 1.5-2 points per cell. | Gate on pooled panel recall, with a one-card tolerance per commander. This PRD is written that way; the strict verdict is printed too. |
| F2 | 1 (gate, applied to the denylist) | Standard leave-one-out is biased in favour of cycle tags, so it can fail candidate 1 for the wrong reason. | Paper 8.3: "a cycle of five similar cards vouch for one another". The Ur-Dragon's five Ancient Dragons each gain 0.78 from their cycle tag when held out. | Judge the denylist step on the cycle hold-out protocol, with the standard protocol as a tolerance check. Needs PM sign-off. |
| F3 | 2 (Fit) | A whole-number percentile within the candidate pool is 99 or 100 on every Slept On tile (top 100 of 24,419 is the top 0.4%), so the primary number cannot tell two shown cards apart. It works well on the EDHRec and Deck tabs. | Pool sizes 7,446-31,622. | Keep the percentile as the stored value; show one decimal from 99 up and the rank on hover (Q1 option A). |
| F4 | 1 (order) | No disagreement, one addition: denied tags are often a card's only route to a functional parent (4,001 of 5,011 links), so "exclude" alone discards real signal for land cycles and set-mechanic staples. | Section 6.4. | Evaluate step 1b (inherit functional parents) immediately after 1a. |

Decisions 3, 4 and 5: no disagreement. Decision 4 note: the shortlist key uses the canonical EDHRec slug (after pairing resolution), so both partner orderings share one list.

---

## 11. Assumptions

- The M0 test suite stays as committed at `5e7d3a0` (fixtures `loaded_bulk`, `fake_http`; `tests/build_fixtures.py`; markers in `setup.cfg`); it was skimmed, not read in full.
- Timing and memory figures in G7, 5.5 and 5.6 are estimates from the brief's "about half a second for 31,000 cards"; none was measured here.
- Fragment payload size (about 400 KB at N = 50) is estimated from tile markup, not measured.
- "Small sample" threshold of 500 decks is a placeholder.
- EDHRec card-page URLs follow the commander slug rule when the cardview `url` is absent.
- EDHRec data changes slowly enough for a 12 h TTL on a personal tool.
- No JS test runner is wanted; JS is verified in the browser.
- The denylist rows not marked * in 6.3 were selected by keyword scan of slugs and descriptions and have not been reviewed tag by tag.
