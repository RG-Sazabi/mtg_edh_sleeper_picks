# CLAUDE.md

## Project Overview

**MTG EDH Sleeper Picks**: a local Flask + Jinja2 + vanilla-JS app for Commander
deckbuilding. For a commander (or partner pairing, or an Archidekt deck) it shows
the EDHRec recommendations and a **Slept On** tab: cards in the colour identity
that match what the commander's decks over-use (oracle tags, optionally types)
but that its players rarely run. Picks can be opened in a detail view, collected
in a shortlist and copied as a decklist. Personal use: dev server, no auth, no
database, no build step.

## Tech Stack

Python 3.12, Flask 3.x / Jinja2, `requests`. Data: EDHRec JSON pages (direct, no
key), Scryfall bulk files (local store), Archidekt deck API. Prices are Scryfall's
`prices.usd` (TCGPlayer). Front end: plain JS, no framework.

## Commands

```bash
.venv\Scripts\python app.py                 # dev server on :5000 (FLASK_DEBUG=0 disables the reloader)
.venv\Scripts\python -m flake8 .
.venv\Scripts\python -m pytest              # offline suite (~2 min)
.venv\Scripts\python -m pytest -m eval      # scoring gate on the real cache/ (~4 min)
.venv\Scripts\python -m pytest -m live      # canary against the real services
.venv\Scripts\python -m tools.eval_scoring --baseline <cumulative overrides> --candidate <flag=value>
```

## Self-Correction Workflow

After any code change: `flake8 .`, `python -m py_compile <changed>.py`,
`python -m pytest`. Fix every error; never report done with a failure. A change
that alters scoring on purpose regenerates the golden Top 10 in the same commit
(see Testing).

## Architecture

```
app.py                  # routes only (page, panel, card detail, autocomplete, partners)
services/
  pipeline.py           # resolve(view, selection): EDHRec page + bulk pool + model -> cached scored pool, ranking, card dicts
  selection.py          # the single selection rule (PRD 5.4): score > 0, hide-in-deck, Pauper, price, inclusion cap
  analysis.py           # pure scoring: ScoringConfig, build_model -> FeatureModel (weights, default_inactive, score, breakdown)
  tag_policy.py         # tag denylist (DENY_RULES, FUNCTIONAL_EXCEPTIONS, MUST_STAY_FUNCTIONAL), functional parents
  card_detail.py        # detail view: breakdown and "plays like" comparables (pure over a resolved view)
  edhrec.py             # EDHRec page fetch + parsing; page cache; redirect stubs (reversed pairings)
  archidekt.py          # Archidekt deck fetch / parse (deck cache)
  bulk.py               # local Scryfall bulk store (cards, oracle tags, hierarchy), stale-while-revalidate
  scryfall.py           # bulk warm-up, card details, thin live /cards/named fallback
  ttl_cache.py          # in-process TTL/LRU cache with per-key build lock
tools/
  loo.py                # leave-one-out evaluation harness (card / cycle hold-outs)
  eval_scoring.py       # scoring gate CLI, GATE_EXEMPTIONS, flag-evidence check
  eval_results/         # committed gate reports (one per flag flip) + baseline
templates/              # base, index, commander, error; partials _card (tile), _stats (Fit / inclusion / price),
                        # _panel_* (fragments), _card_detail (detail fragment)
static/js/              # filters.js (panels, URL/cookie state, tooltip, Diagnostics), card-detail.js, shortlist.js, autocomplete.js
static/css/             # style.css, card-detail.css, shortlist.css
tests/                  # offline pytest suite; fixtures/ (EDHRec pages, bulk sample, golden Top 10); eval/ (pytest -m eval)
cache/                  # downloaded Scryfall bulk files (gitignored reference data)
memory/                 # persistent agent memory (do not delete)
```

**Layer rules:** `app.py` routes only. HTTP lives in `edhrec.py`, `archidekt.py`,
`bulk.py`, `scryfall.py` (errors become `None` / empty, never raised to a route).
`analysis.py`, `selection.py`, `tag_policy.py`, `card_detail.py` are pure.
Templates display only. The client holds **no** scoring, ranking or filter logic:
it builds queries, swaps server-rendered fragments and keeps UI state (PRD G6).

## Routes

| Route | Returns |
|---|---|
| `GET/POST /` | landing: commander (+ partner) search or Archidekt deck URL |
| `GET /commanders.json` | autocomplete names: commander-legal + preview (unreleased) commanders |
| `GET /partners?name=` | partner eligibility + legal partners |
| `GET /commander/<slug>` | page; view params `tag budget bracket level include_types deck`, selection params `n price_max pauper incl_cap hide_in_deck mute allow`, `refresh=1` |
| `GET /commander/<slug>/panel/<slept-on\|edhrec\|deck>` | server-filtered HTML fragment (`Cache-Control: no-store`, `data-ms`) |
| `GET /commander/<slug>/card/<oracle_id>` | detail fragment (same params; breakdown follows mute/allow) |

A reversed partner slug (EDHRec answers with `{"redirect": ...}`) is redirected one
hop to the canonical slug with the query string kept. Filters live in the URL and
the `sleeper_prefs` cookie; mutes / allows in the URL only (kept on Theme change,
dropped on Level / include-types change).

## Key Data Structures

```python
# Rendered card dict (pipeline): bulk record details plus
{"name", "oracle_id", "type_line", "otags", "price_usd": float | None, "rarity", "ever_common",
 "image_uri", "scryfall_uri", "edhrec_rank",
 "edhrec_inclusion", "edhrec_synergy", "edhrec_has_data": bool,   # no data = "Not on EDHRec page"
 "edhrec_num_decks", "edhrec_potential_decks", "edhrec_inclusion_floor",
 "buzzword_score": float,          # raw score (tooltip / detail / Diagnostics only)
 "fit_pct", "fit_rank", "fit_pool", "fit_vs_rec", "fit_display",   # Fit (primary number)
 "feature_count", "contrib": [[feature, weight], ...],             # top 5 active contributors
 "score_norm": "sqrt" | "none", "in_edhrec", "in_deck", "price_unknown", "sections"}
# Diagnostics row (model.stats): feature, kind, name, support, p_x, p_b, lift, weight,
#   denied, deny_category, deny_reason, members (identical-carrier group), denied_members
```

Tile hooks (`_card.html`): `data-oracle-id data-name data-price data-fit data-fit-rank
data-score data-in-deck data-norm data-contrib data-scryfall-uri`, buttons `.js-detail`,
`.js-shortlist-toggle`, `.js-copy-name`. `filters.js` fires `sleeper:panel-updated`
after every swap; other scripts bind by delegation and to that event.

## Slept On Algorithm

Feature-lift model (Ferrone 2026). Features: `otag:*` (capped to the Level: Broad 2,
Balanced 3, Fine 4 hierarchy depth) and, with include-types, `type:*` / `sub:*`.

```
estimation set = commander's EDHRec cards (deck cards forced to inclusion 1 with ?deck=), basics excluded
baseline per card: b = max(inclusion - synergy, eps)
per feature f (support n >= 3), shrunk with kappa = 2 pseudo-cards at the page means:
  P_X = (sum incl + k*i_bar) / (n + k);  P_B = (sum b + k*b_bar) / (n + k)
  weight[f] = P_X * log(P_X / P_B)
identical-carrier features collapse into one group (one weight, counted once)
denied tags (tag_policy) stay weighted but are off by default (model.default_inactive)
score(card) = sum(active group weights carried) / sqrt(k), k = active groups carried
Fit = percentile / rank of the score in the colour-identity pool; Slept On = selection rule over the ranking
```

Final config: `ScoringConfig(apply_denylist=True, exclude_basics_from_estimation=True,
inherit_functional_parents=True, collapse_identical=True, shrinkage_kappa=2.0,
length_norm="sqrt")` (`analysis.DEFAULT_CONFIG`). `analysis.LEGACY_CONFIG` (=
`ScoringConfig()`) is the original plain-sum model; the legacy wrappers
(`compute_feature_*`, `score_card(s)`, `score_breakdown`) always use it. Effective
inactive set = `(default_inactive - allow) | mute`; mutes act per member of a
group (the Diagnostics checkbox sends every member). Raw scores are not
comparable across commanders (Atraxa ~0.2, typal commanders ~1.5-2); Fit is.

## Scoring Gate (rule)

No `DEFAULT_CONFIG` change without evidence: run `tools.eval_scoring` with
`--baseline` set to the previous cumulative config written out explicitly
(otherwise baseline = candidate) and the flag as `--candidate`; commit the report
from `tools/eval_results/` with the flip, one commit per flag. A candidate passes
when pooled top-1% and top-5% recall do not drop and no commander loses more
than 3 held-out cards (`GATE_TOLERANCE_CARDS`). `tests/test_loo.py::
test_flipped_default_flags_have_passing_reports` enforces it: each flipped flag
needs a passing report that tests that flag, or an entry in
`eval_scoring.GATE_EXEMPTIONS` plus a committed report. The only exemption is the
tag denylist (customer decision 2026-11-25). Evaluation results 2026-11-25:
original 61/119 (card) / 56/115 (cycle) -> shipped 83/135 / 82/132 of 252 held-out cards.

## Shortlist

Client only (`shortlist.js`), `localStorage` key
`sleeper:shortlist:v1:<data-commander-key>:<deck id or none>`, value
`{"v": 1, "items": [{oracle_id, name, price_usd, scryfall_uri, fit_pct, added_at, cut: null}]}`
(`cut` reserved for M2). Tray: count, total (`+ N unpriced`), remove, clear with
undo, "Copy as decklist" (`1 Name` lines). API `window.SleeperShortlist`
(`has add remove toggle items clear undoClear toDecklist idOf`), event
`sleeper:shortlist-changed`. The detail dialog's button uses the tile's button or
the API and mirrors every change.

## Scryfall Bulk Store

`services/bulk.py` downloads `default_cards` and `oracle_tags` gzip JSON Lines
(`jsonl_download_uri`) into `cache/`, keeps the cleanest printing per oracle id
(`_printing_penalty`; do not switch to `oracle_cards`), and refreshes files older
than 24 h stale-while-revalidate (one `_Store` published by reference swap; a bad
build is never published). `commander_legal` = Scryfall legality minus meld results
and sticker sheets; `preview` = not legal only because unreleased (autocomplete
only, never in a pool). `price_usd` = cheapest paper non-foil; `ever_common` = any
common printing. The footer shows the snapshot date. After warm-up a commander
page makes only EDHRec requests.

## Testing

- `python -m pytest`: offline; fake HTTP serving `tests/fixtures/`, bulk sample of
  ~3.4k cards. Golden Atraxa Top 10 (`tests/fixtures/golden_top10_atraxa.json`,
  scored through `DEFAULT_CONFIG`): regenerate deliberately with
  `set UPDATE_GOLDEN=1 && python -m pytest tests/test_scoring.py -k golden` and
  review the diff.
- `pytest -m eval`: `DEFAULT_CONFIG` passes the gate against the committed
  baseline on the real `cache/`; `pytest -m live`: upstream contract canary.
- Browser checks: Playwright with system Edge (no JS test runner). Panel
  commanders: Atraxa, The Ur-Dragon, Krenko, Vazi; plus Thrasios + Tymna
  (`?deck=1727139`) and Esika (double-faced).

## Code Patterns

snake_case Python, kebab-case static files, SCREAMING_SNAKE constants, kebab-case
slugs. Log with `app.logger` / module loggers, never `print()`. Routes render a
friendly error page or error fragment (`data-error`), never a 500.

## Memory System

Check `memory/MEMORY.md` at session start (`user_profile.md`, `feedback.md`,
`project_context.md`, `references.md`).

## Notes

- EDHRec renames JSON fields without notice (July 2026: cardview `inclusion` ->
  `num_decks`). If Slept On goes empty with no errors, diff a raw cardview's keys
  against `services/edhrec.py` first.
- `tag_policy.unmatched_rules()` is logged at startup: a warning means a Scryfall
  tag rename silently disabled a deny rule.
- PRDs and plans: `.agents/PRDs/`, `.agents/plans/` (M1: `prd-m1-trustworthy-picks.md`).
