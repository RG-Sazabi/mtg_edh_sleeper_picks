"""
The commander-view pipeline (Milestone 1, WP-1).

One place builds everything the commander page and its panels show, so the page
route, the panel endpoint and (later) the card-detail fragment share a single
code path::

    parse_view_params / parse_selection_params      request args -> frozen params
    resolve(view, sel)                              -> Resolved | ViewError
        EDHRec display view + scoring view          (cached pages, edhrec.py)
        linked Archidekt deck                       (cached, archidekt.py)
        scored candidate pool                       (cached, get_scored_pool)
        ranking for the effective inactive set      (cached per pool)
        join: display-scope inclusion + deck        (per request, by name)
    build_commander_view(view, sel)                 -> CommanderView (page context)
    build_panel(view, sel, panel)                   -> dict (one panel's context)

Two kinds of parameters. *View* parameters (``ViewParams``: slug, theme, budget,
bracket, level, include-types, deck) choose what is fetched and how it is scored.
*Selection* parameters (``SelectionParams``: N, price cap, Pauper, inclusion cap,
hide-in-deck, feature mutes) are applied per request to a cached, already-ranked
pool, which is what makes changing a filter cheap.

Scoring itself lives in ``analysis.py`` (``build_model`` / ``FeatureModel``) and
selection in ``selection.py``; this module only orchestrates and caches.

Caches (PRD section 5.5), all in-process:

- raw features per (bulk generation, level, include_types, inherit flag):
  ``{oracle_id: tuple}``, commander-independent, filled lazily;
- scored pools per ``PoolKey`` (bulk generation, canonical slug, scoring theme,
  level, include_types, deck fingerprint, scoring page ``fetched_at``,
  ``ScoringConfig``), LRU 8. Budget and bracket are deliberately absent: they do
  not move scores; their inclusion data is joined at selection time;
- rankings for non-default inactive sets, LRU 4 per pool.
"""

import hashlib
import logging
import math
import sys
import time
from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, unquote, urlencode

from services import analysis, archidekt, bulk, edhrec, scryfall, selection
from services.selection import Candidate, Join
from services.ttl_cache import TTLCache

logger = logging.getLogger(__name__)

TOP_OVERALL_N = 10
PANELS = ("slept-on", "edhrec", "deck")

N_MIN, N_MAX, N_DEFAULT = 1, 100, 50
INCL_CAP_DEFAULT_PCT = 10
MAX_FEATURE_IDS = 200  # per mute / allow list
MAX_FEATURE_ID_LEN = 200
CONTRIB_TOP_N = 5  # contributors carried on each rendered card (tooltip)

# How a tile words its Fit (WP-4; the customer has not chosen yet, PRD Q1). One
# switch, stamped on every rendered card dict as ``fit_display`` and read by
# templates/_stats.html ``fit_line`` (and by the page as ``fit_display``):
#   "percentile"      "Fit 99.7" (one decimal from 99 up), pool rank on hover
#   "rank"            "#74 of 24,419", percentile on hover
#   "vs_recommended"  "Fits better than 94% of EDHRec's list" (share of the
#                     commander's recommended cards scoring strictly lower)
FIT_DISPLAY_OPTIONS = ("percentile", "rank", "vs_recommended")
FIT_DISPLAY = "vs_recommended"

# Below this many decks the header flags the EDHRec page as a small sample
# (PRD WP-4; placeholder threshold, PRD section 11).
SMALL_SAMPLE_DECKS = 500

_TRUE = {"1", "true", "on", "yes"}
_FALSE = {"0", "false", "off", "no"}

_RAW_FEATURES = TTLCache(maxsize=6)
_POOLS = TTLCache(maxsize=8)
RANKINGS_PER_POOL = 4


def clear_caches() -> None:
    """Drop every in-process cache this pipeline relies on (tests use it; the
    bulk generation of both test stores is 0, so nothing may outlive a test)."""
    _RAW_FEATURES.invalidate()
    _POOLS.invalidate()
    edhrec.clear_cache()
    archidekt.clear_cache()


# --------------------------------------------------------------------------
# Parameters
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ViewParams:
    """Scope: a change needs a new fetch and/or a re-score."""

    slug: str
    tag: str = ""
    budget: str = ""
    bracket: str = ""
    level: str = analysis.DEFAULT_LEVEL
    include_types: bool = False
    deck_id: str = ""

    def query(self) -> str:
        """Canonical query string for this view (stable order, defaults
        omitted except ``level``)."""
        pairs = []
        if self.tag:
            pairs.append(("tag", self.tag))
        if self.budget:
            pairs.append(("budget", self.budget))
        if self.bracket:
            pairs.append(("bracket", self.bracket))
        pairs.append(("level", self.level))
        if self.include_types:
            pairs.append(("include_types", "true"))
        if self.deck_id:
            pairs.append(("deck", self.deck_id))
        return urlencode(pairs)


@dataclass(frozen=True)
class SelectionParams:
    """Cheap: applied per request to a cached, ranked pool."""

    n: int = N_DEFAULT
    price_max: float | None = None
    pauper: bool = False
    incl_cap: float = INCL_CAP_DEFAULT_PCT / 100
    hide_in_deck: bool = True
    mute: frozenset[str] = field(default_factory=frozenset)
    allow: frozenset[str] = field(default_factory=frozenset)

    def as_dict(self) -> dict:
        """JSON-friendly form for the template (``selection`` context key)."""
        return {
            "n": self.n,
            "price_max": self.price_max,
            "pauper": self.pauper,
            "incl_cap": self.incl_cap,
            "incl_cap_pct": round(self.incl_cap * 100),
            "hide_in_deck": self.hide_in_deck,
            "mute": sorted(self.mute),
            "allow": sorted(self.allow),
        }


def parse_view_params(slug: str, args: Mapping) -> tuple[ViewParams, list[str]]:
    """
    Validate the scope query params (moved from the route). Invalid values are
    dropped (rendered as "Any" / no deck) and reported as user-facing warnings,
    in the order the page has always shown them. Never raises.
    """
    warnings: list[str] = []
    tag = args.get("tag", "") or ""
    budget = args.get("budget", "") or ""
    bracket = args.get("bracket", "") or ""
    level = args.get("level", "") or ""
    if level not in analysis.LEVEL_DEPTHS:
        level = analysis.DEFAULT_LEVEL
    include_types = (args.get("include_types", "") or "").lower() == "true"
    deck_id = args.get("deck", "") or ""
    # ASCII digits only (str.isdigit alone also accepts e.g. superscripts).
    if deck_id and not (deck_id.isascii() and deck_id.isdigit() and len(deck_id) <= 12):
        logger.warning("ignoring invalid deck id %r", deck_id)
        warnings.append("Ignored an invalid Archidekt deck id.")
        deck_id = ""
    if tag and not edhrec.is_safe_scope_slug(tag):
        logger.warning("ignoring invalid theme tag %r", tag)
        warnings.append("Ignored an invalid theme.")
        tag = ""
    if bracket and not edhrec.is_safe_scope_slug(bracket):
        logger.warning("ignoring invalid bracket %r", bracket)
        warnings.append("Ignored an invalid bracket.")
        bracket = ""
    if budget not in edhrec.BUDGET_OPTIONS:
        logger.warning("ignoring invalid budget %r", budget)
        warnings.append("Ignored an invalid budget.")
        budget = ""
    view = ViewParams(
        slug=slug,
        tag=tag,
        budget=budget,
        bracket=bracket,
        level=level,
        include_types=include_types,
        deck_id=deck_id,
    )
    return view, warnings


def _parse_int(raw, default: int, lo: int, hi: int) -> int:
    try:
        value = int(float(str(raw).strip()))
    except (TypeError, ValueError, OverflowError):
        return default
    return min(hi, max(lo, value))


def _parse_price(raw) -> float | None:
    if raw is None or str(raw).strip() == "":
        return None
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return max(0.0, value)


def _parse_flag(raw, default: bool) -> bool:
    text = str(raw).strip().lower() if raw is not None else ""
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return default


def _parse_ids(raw) -> frozenset[str]:
    if not raw:
        return frozenset()
    ids: list[str] = []
    for part in str(raw).split(","):
        part = part.strip()
        if part and len(part) <= MAX_FEATURE_ID_LEN and part not in ids:
            ids.append(part)
            if len(ids) >= MAX_FEATURE_IDS:
                break
    return frozenset(ids)


# The remembered filters (PRD 5.8), written by static/js/filters.js on every
# change: the URL-encoded query string of the filter params, e.g.
# ``n=20&price_max=1.5&pauper=1&incl_cap=5&hide_in_deck=1`` (``price_max=``
# empty = no cap). Defaults for any filter the request URL omits; mutes are
# per-view and never stored.
PREFS_COOKIE = "sleeper_prefs"
PREF_KEYS = ("n", "price_max", "pauper", "incl_cap", "hide_in_deck")
MAX_PREFS_COOKIE_LEN = 512


def parse_prefs_cookie(raw: str | None) -> dict:
    """The ``sleeper_prefs`` cookie as a prefs mapping for
    ``parse_selection_params``: whitelisted keys only, first value wins,
    anything unreadable ignored (values are clamped later). Never raises."""
    if not raw or len(raw) > MAX_PREFS_COOKIE_LEN:
        return {}
    prefs: dict[str, str] = {}
    try:
        pairs = parse_qsl(unquote(raw), keep_blank_values=True)
    except ValueError:
        return {}
    for key, value in pairs:
        if key in PREF_KEYS and key not in prefs:
            prefs[key] = value
    return prefs


def parse_selection_params(
    args: Mapping, prefs: Mapping | None = None
) -> SelectionParams:
    """
    Selection params from the query (PRD 5.1), falling back to ``prefs`` (e.g. a
    parsed ``sleeper_prefs`` cookie, WP-3) for any filter the query omits.
    ``mute`` / ``allow`` come from the query only. Out-of-range values are
    clamped and unparseable ones fall back to the default; never raises.

    ``n``: int 1-100 (50). ``price_max``: float >= 0, empty = no cap.
    ``pauper`` / ``hide_in_deck``: 0/1 (also true/false/on/off).
    ``incl_cap``: int percent 0-100 (10), stored as a fraction.
    ``mute`` / ``allow``: comma-separated feature ids, at most 200 each.
    """
    prefs = prefs or {}

    def pick(name):
        if name in args:
            return args.get(name)
        return prefs.get(name)

    return SelectionParams(
        n=_parse_int(pick("n"), N_DEFAULT, N_MIN, N_MAX),
        price_max=_parse_price(pick("price_max")),
        pauper=_parse_flag(pick("pauper"), False),
        incl_cap=_parse_int(pick("incl_cap"), INCL_CAP_DEFAULT_PCT, 0, 100) / 100,
        hide_in_deck=_parse_flag(pick("hide_in_deck"), True),
        mute=_parse_ids(args.get("mute")),
        allow=_parse_ids(args.get("allow")),
    )


# --------------------------------------------------------------------------
# Ranking and the scored pool
# --------------------------------------------------------------------------


class Ranking:
    """
    Every candidate of a pool ranked under one inactive feature set.

    ``scores[i]`` is candidate ``i``'s score; ``order`` lists candidate indices
    best first (score descending, ties in pool order, i.e. EDHRec rank — the
    same order the legacy ``score_cards`` produced). ``rec_scores`` are the
    scores of the commander's EDHRec-recommended (scoring) cards under the same
    model and inactive set, for ``vs_rec`` (WP-4).
    """

    __slots__ = ("inactive", "scores", "order", "_ascending", "_rec_ascending")

    def __init__(self, scores, inactive: frozenset[str], rec_scores=()):
        self.inactive = inactive
        # Compact arrays (about 0.4 MB for 32k candidates instead of ~2.5 MB of
        # boxed floats and ints); values are identical doubles.
        self.scores = array("d", scores)
        # reverse=True keeps the sort stable: equal scores stay in pool order.
        self.order = array(
            "l", sorted(range(len(scores)), key=self.scores.__getitem__, reverse=True)
        )
        self._ascending = array("d", sorted(self.scores))
        self._rec_ascending = array("d", sorted(rec_scores))

    def __len__(self) -> int:
        return len(self.scores)

    def fit_of(self, score: float) -> tuple[float, int]:
        """
        ``(fit_pct, rank)`` of a score within this pool (PRD 5.9):

        - ``fit_pct = 100 * (candidates scoring strictly lower + half of those
          scoring exactly equal) / pool size``, over every candidate (scores <= 0
          and EDHRec recommendations included, commanders excluded). For a card
          in the pool the equal group includes the card itself.
        - ``rank = 1 + candidates scoring strictly higher`` (ties share a rank).

        A pure function of the score, so a card has the same Fit on every tab.
        An empty pool gives ``(0.0, 1)``.
        """
        n = len(self._ascending)
        if n == 0:
            return 0.0, 1
        lower = bisect_left(self._ascending, score)
        upper = bisect_right(self._ascending, score)
        return 100.0 * (lower + 0.5 * (upper - lower)) / n, n - upper + 1

    def vs_rec(self, score: float, is_rec: bool = False) -> float | None:
        """
        Share (0-100) of the commander's EDHRec-recommended cards scoring
        strictly lower than ``score`` (Fit option C, WP-4). A recommended card
        (``is_rec``) is compared with the *other* recommended cards, so the
        denominator drops by one. ``None`` when there is nothing to compare
        with. Like ``fit_of``, a pure function of the score (plus membership),
        so one card reads the same on every tab.
        """
        n = len(self._rec_ascending) - (1 if is_rec else 0)
        if n <= 0:
            return None
        lower = bisect_left(self._rec_ascending, score)
        return 100.0 * min(lower, n) / n


@dataclass(frozen=True)
class PoolKey:
    """Everything a scored pool depends on (PRD 5.5)."""

    generation: int
    slug: str
    scoring_tag: str
    level: str
    include_types: bool
    deck_fingerprint: str
    scoring_fetched_at: float
    config: analysis.ScoringConfig


class ScoredPool:
    """
    One commander's colour-identity candidates, scored by one model.

    ``candidates[i]`` is a lightweight ``selection.Candidate`` whose ``ref`` is the
    shared bulk record; ``raw[i]`` / ``feats[i]`` are its raw and canonical
    feature tuples (the canonical form is mute-independent, so any inactive set
    is re-scored from it without recomputing features). Full card dicts are only
    materialised for rendered tiles.
    """

    __slots__ = (
        "key",
        "model",
        "candidates",
        "raw",
        "feats",
        "rec_keys",
        "rec_feats",
        "default_ranking",
        "build_ms",
        "_rankings",
    )

    def __init__(self, key, model, candidates, raw, feats, build_ms=0.0, rec=None):
        self.key = key
        self.model = model
        self.candidates = candidates
        self.raw = raw
        self.feats = feats
        # The commander's recommended (scoring) cards, ``{normalised name:
        # canonical features}``, so every ranking can place a score against
        # them (Fit option C).
        rec = rec or {}
        self.rec_keys = frozenset(rec)
        self.rec_feats = tuple(rec.values())
        default = model.default_inactive
        scores = [model.score_features(f, default) for f in feats]
        self.default_ranking = Ranking(scores, default, self._rec_scores(default))
        self.build_ms = build_ms
        self._rankings = TTLCache(maxsize=RANKINGS_PER_POOL)

    def __len__(self) -> int:
        return len(self.candidates)

    def effective_inactive(self, sel: SelectionParams) -> frozenset[str]:
        """``(default_inactive - allow) | mute``, restricted to features this
        model weights (unknown ids are ignored, so they never split the
        ranking cache)."""
        model = self.model
        inactive = (model.default_inactive - sel.allow) | sel.mute
        return frozenset(f for f in inactive if f in model.weights)

    def ranking(self, inactive: frozenset[str]) -> Ranking:
        """The ranking under ``inactive`` (cached; the default one is built with
        the pool)."""
        if inactive == self.model.default_inactive:
            return self.default_ranking
        return self._rankings.get_or_build(inactive, lambda: self._rank(inactive))

    def _rec_scores(self, inactive: frozenset[str]) -> list[float]:
        score = self.model.score_features
        return [score(f, inactive) for f in self.rec_feats]

    def _rank(self, inactive: frozenset[str]) -> Ranking:
        # Only candidates carrying a feature whose state differs from the
        # default set need re-scoring; the rest keep their default score, which
        # is exactly what score_features would return for them.
        changed = inactive ^ self.model.default_inactive
        base = self.default_ranking.scores
        score = self.model.score_features
        scores = [
            base[i] if changed.isdisjoint(f) else score(f, inactive)
            for i, f in enumerate(self.feats)
        ]
        return Ranking(scores, inactive, self._rec_scores(inactive))


def _raw_feature_table(level: str, include_types: bool, config) -> dict:
    """The shared ``{oracle_id: raw feature tuple}`` table for this bulk
    generation and feature settings. Filled lazily by pool builds; concurrent
    fills only ever write the same value for a key."""
    key = (
        bulk.store_generation(),
        level,
        include_types,
        config.inherit_functional_parents,
    )
    return _RAW_FEATURES.get_or_build(key, dict)


def _build_pool(
    key: PoolKey,
    scoring_cards: list[dict],
    color_identity: list[str],
    exclude_names: set[str],
) -> ScoredPool:
    started = time.perf_counter()
    model = analysis.build_model(
        scoring_cards,
        level=key.level,
        include_types=key.include_types,
        config=key.config,
    )
    table = _raw_feature_table(key.level, key.include_types, key.config)
    sections_seen: dict[tuple, tuple] = {}
    candidates, raws, feats = [], [], []
    for rec in bulk.color_identity_pool(color_identity):
        norm = analysis.normalize_name(rec["name"])
        if norm in exclude_names:
            continue  # rule 2: never a commander on the page
        oracle_id = rec["oracle_id"]
        raw = table.get(oracle_id) if oracle_id else None
        if raw is None:
            raw = analysis.raw_features(
                {"otags": bulk.otags_for(oracle_id), "type_line": rec["type_line"]},
                level=key.level,
                include_types=key.include_types,
                config=key.config,
            )
            # Intern the feature ids: ~30k cards share a few thousand distinct
            # strings, so the table holds references instead of copies.
            raw = tuple(sys.intern(f) for f in raw)
            if oracle_id:
                table[oracle_id] = raw
        sections = analysis.sections_for(rec)
        sections = sections_seen.setdefault(sections, sections)
        candidates.append(
            Candidate(
                key=norm,
                price_usd=rec["price_usd"],
                ever_common=rec["ever_common"],
                sections=sections,
                ref=rec,
            )
        )
        raws.append(raw)
        canonical = model.canonical(raw)
        # Share the raw tuple when nothing was dropped (same order, same values).
        feats.append(raw if len(canonical) == len(raw) else canonical)
    rec: dict[str, tuple] = {}
    for card in scoring_cards:
        norm = analysis.normalize_name(card["name"])
        if norm in rec or norm in exclude_names:
            continue
        raw = analysis.raw_features(
            card, level=key.level, include_types=key.include_types, config=key.config
        )
        rec[norm] = model.canonical(raw)
    pool = ScoredPool(
        key, model, tuple(candidates), tuple(raws), tuple(feats), rec=rec
    )
    pool.build_ms = (time.perf_counter() - started) * 1000
    logger.info(
        "scored pool built for %s: %d candidates in %.0f ms",
        key.slug,
        len(pool),
        pool.build_ms,
    )
    return pool


def get_scored_pool(
    key: PoolKey,
    scoring_cards: list[dict],
    color_identity: list[str],
    exclude_names: set[str],
) -> ScoredPool:
    """The cached pool for ``key``, building it (model + every candidate's
    features and default score) on a miss. Concurrent requests share one
    build. ``scoring_cards`` are read only on a miss."""
    return _POOLS.get_or_build(
        key, lambda: _build_pool(key, scoring_cards, color_identity, exclude_names)
    )


def deck_fingerprint(card_names) -> str:
    """SHA-1 of the deck's sorted normalised card names ("" for no deck), so an
    edited deck rebuilds its pool and a pasted list (M2) needs no new key."""
    names = sorted({analysis.normalize_name(n) for n in card_names or ()})
    if not names:
        return ""
    return hashlib.sha1("\n".join(names).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# Resolve: one commander view under one selection
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ViewError:
    """A view that cannot be built: the HTTP status and a user-facing message.
    ``redirect_slug`` is set when EDHRec answered with a redirect stub (the
    reversed ordering of a partner pairing): the routes send the browser to
    that canonical slug instead of showing the error."""

    status: int
    message: str
    redirect_slug: str = ""


class Resolved:
    """
    Everything resolved for one (view, selection): the display data, the cached
    pool and ranking, and the per-request join. Shared by the page, the panels
    and (WP-5) the card detail. Slept On card dicts are materialised on demand
    and memoised per candidate, so a card in Top 10 and in its type section is
    one dict.
    """

    def __init__(self, **attrs):
        self.__dict__.update(attrs)
        self._materialised: dict[int, dict] = {}

    # ---- per-card decoration ------------------------------------------------

    def _decorate(self, card: dict, feats: tuple, score: float) -> dict:
        """Add the fields shared by every rendered card dict: WP-1's Fit and
        flags, and WP-4's display context (Fit against the recommended list,
        pool size, feature count, the Fit wording switch, EDHRec deck counts
        and the page's inclusion floor)."""
        norm = analysis.normalize_name(card["name"])
        fit_pct, fit_rank = self.ranking.fit_of(score)
        hit = self.incl_index.get(norm)
        card["edhrec_has_data"] = hit is not None
        card["edhrec_num_decks"] = hit.get("num_decks") if hit else None
        card["edhrec_potential_decks"] = hit.get("potential_decks") if hit else None
        card["edhrec_inclusion_floor"] = self.inclusion_floor
        card["price_unknown"] = card.get("price_usd") is None
        card["fit_pct"] = fit_pct
        card["fit_rank"] = fit_rank
        card["fit_pool"] = len(self.ranking)
        card["fit_vs_rec"] = self.ranking.vs_rec(score, norm in self.pool.rec_keys)
        card["fit_display"] = FIT_DISPLAY
        # Every active weighted feature, so the tooltip can say "top 5 of N".
        breakdown = self.model.breakdown_features(feats, self.inactive)
        card["feature_count"] = len(breakdown)
        # How the raw score derives from the contributors ("sqrt": their sum
        # divided by sqrt(feature_count)), so the tooltip never implies the
        # listed weights add up to it.
        card["score_norm"] = self.model.config.length_norm
        card["contrib"] = [[f, w] for f, w in breakdown[:CONTRIB_TOP_N]]
        card["sections"] = analysis.sections_for(card)
        return card

    def score_display_card(self, card: dict) -> None:
        """Score an EDHRec / deck card dict in place on the pool's model."""
        model = self.model
        raw = analysis.raw_features(
            card, level=model.level, include_types=model.include_types,
            config=model.config,
        )
        feats = model.canonical(raw)
        card["buzzword_score"] = model.score_features(feats, self.inactive)
        card["in_deck"] = analysis.normalize_name(card["name"]) in self.deck_names
        self._decorate(card, feats, card["buzzword_score"])

    def card(self, index: int) -> dict:
        """The Slept On card dict for pool candidate ``index`` (memoised)."""
        card = self._materialised.get(index)
        if card is not None:
            return card
        cand = self.pool.candidates[index]
        rec = cand.ref
        score = self.ranking.scores[index]
        card = {
            "name": rec["name"],
            "edhrec_category": "",
            "edhrec_synergy": 0.0,
            "edhrec_inclusion": 0.0,
            "buzzword_score": score,
        }
        card.update(scryfall._details_from_record(rec))
        hit = self.incl_index.get(cand.key)
        if hit:
            card["edhrec_inclusion"] = hit["inclusion"]
            card["edhrec_synergy"] = hit["synergy"]
        card["in_edhrec"] = cand.key in self.edhrec_names
        card["in_deck"] = cand.key in self.deck_names
        self._decorate(card, self.pool.feats[index], score)
        self._materialised[index] = card
        return card

    # ---- Slept On ------------------------------------------------------------

    def slept_on(self) -> dict:
        """Server-side selection (PRD 5.4) over the whole ranked pool."""
        picked = selection.select_slept_on(
            self.pool.candidates, self.ranking, self.sel, self.join, TOP_OVERALL_N
        )
        return {
            "top": [self.card(i) for i in picked["top"]],
            "top_n": picked["top_n"],
            "sections": [
                {
                    "label": sec["label"],
                    "type": sec["type"],
                    "cards": [self.card(i) for i in sec["indices"]],
                    "qualifying": sec["qualifying"],
                }
                for sec in picked["sections"]
            ],
            "pool_size": picked["pool_size"],
            "qualifying": picked["qualifying"],
        }


def resolve(
    view: ViewParams,
    sel: SelectionParams,
    refresh: bool = False,
    warnings: list[str] | tuple = (),
) -> "Resolved | ViewError":
    """
    Resolve one commander view (the body of the pre-WP-1 route). ``warnings``
    (from ``parse_view_params``) lead the page's warning banner. ``refresh``
    refetches the EDHRec pages and the deck. Returns ``ViewError`` (404 / 502)
    instead of raising for a missing or unreachable commander.
    """
    data_warnings = list(warnings)
    slug, tag, budget, bracket = view.slug, view.tag, view.budget, view.bracket
    level, include_types = view.level, view.include_types

    # 1. Display view: the fully composed scope drives the EDHRec tab, featured
    #    rows, the inclusion join and the "in EDHRec list" flags.
    display_data, fetch_error = edhrec.fetch_commander_scope(
        slug, tag=tag, budget=budget, bracket=bracket, refresh=refresh
    )
    info = edhrec.commander_info_from_data(display_data) if display_data else None
    commanders = edhrec.commanders_from_data(display_data) if display_data else []
    if fetch_error == edhrec.FETCH_REDIRECT:
        target = edhrec.redirect_target(slug)
        if target:
            return ViewError(
                302,
                f"'{slug}' is listed on EDHRec as '{target}'.",
                redirect_slug=target,
            )
    if fetch_error == edhrec.FETCH_NETWORK:
        return ViewError(
            502,
            "Couldn't reach EDHRec (network problem or EDHRec is down). Check "
            "your connection and try again in a moment.",
        )
    if display_data and not info:
        logger.error("EDHRec page for %r has no usable commander card", slug)
        return ViewError(
            502,
            f"EDHRec returned data for '{slug}' in an unexpected format. The app "
            "may need updating for an EDHRec change.",
        )
    if not info:
        return ViewError(404, f"Commander '{slug}' not found on EDHRec.")

    # 2. Recommendation list, contract checks, inclusion index, theme options.
    edhrec_cards = edhrec.cards_from_data(display_data)
    scope_note = edhrec.scope_fallback_warning(display_data, tag, budget, bracket)
    if scope_note:
        logger.warning("scope fallback for %r: %s", slug, scope_note)
        data_warnings.append(scope_note)
    problems = edhrec.contract_problems(display_data, edhrec_cards)
    for problem in problems:
        logger.error("EDHRec data check for %r: %s", slug, problem)
    if problems:
        data_warnings.append(
            "EDHRec data looks off (" + "; ".join(problems) + "). Scores and "
            "Slept On picks may be unreliable."
        )
    if not edhrec_cards:
        return ViewError(404, f"No card data found for '{slug}'.")
    incl_index = edhrec.inclusion_index_from_data(display_data)
    inclusion_floor = edhrec.inclusion_floor_from_data(display_data)
    available_tags = edhrec.available_tags_from_data(display_data)
    featured = edhrec.featured_sections_from_data(display_data)
    featured_cards = [c for sec in featured for c in sec["cards"]]

    # 2c. Scoring view: only a theme re-scores; budget / bracket never move
    #     scores. Reuse the display view when it already served that scope.
    if edhrec.served_scope(display_data) == (tag, ""):
        scoring_data = display_data
    else:
        scoring_data = edhrec.get_commander_data(slug, tag=tag, refresh=refresh)
    if scoring_data is display_data:
        scoring_cards = edhrec_cards
    else:
        scoring_cards = edhrec.cards_from_data(scoring_data)

    # 2d. Deck-scoped scoring: the linked deck's cards get the scoring-only
    #     forced_inclusion = 1.0 (fresh dicts; cached payloads are untouched).
    deck = None
    deck_names: set[str] = set()
    if view.deck_id:
        deck = archidekt.get_deck(view.deck_id, refresh=refresh)
        if deck:
            deck_names = {analysis.normalize_name(n) for n in deck["card_names"]}
            for c in scoring_cards:
                if analysis.normalize_name(c["name"]) in deck_names:
                    c["forced_inclusion"] = 1.0
        else:
            logger.warning(
                "deck %s could not be fetched; rendering commander average",
                view.deck_id,
            )

    # 3. Enrich display + scoring cards from the local bulk store.
    scryfall.warm_up()
    names = [c["name"] for c in edhrec_cards] + [c["name"] for c in featured_cards]
    if scoring_cards is not edhrec_cards:
        names += [c["name"] for c in scoring_cards]
    card_details = scryfall.get_cards_collection(names)
    enrich_targets = edhrec_cards + featured_cards
    if scoring_cards is not edhrec_cards:
        enrich_targets = enrich_targets + scoring_cards
    for card in enrich_targets:
        card.update(card_details.get(card["name"], scryfall._empty_card_details()))
    edhrec.assign_type_categories(edhrec_cards, display_data)

    # 4-5. Scored candidate pool (cached) and the ranking for this selection.
    exclude_names = {analysis.normalize_name(info["name"])}
    for cm in commanders:
        exclude_names.add(analysis.normalize_name(cm["name"]))
    key = PoolKey(
        generation=bulk.store_generation(),
        slug=edhrec.slugify(slug),
        scoring_tag=edhrec.served_scope(scoring_data)[0] if scoring_data else "",
        level=level,
        include_types=include_types,
        deck_fingerprint=deck_fingerprint(deck["card_names"] if deck else ()),
        scoring_fetched_at=(scoring_data or {}).get("fetched_at", 0.0),
        config=analysis.DEFAULT_CONFIG,
    )
    pool = get_scored_pool(key, scoring_cards, info["color_identity"], exclude_names)
    inactive = pool.effective_inactive(sel)
    ranking = pool.ranking(inactive)

    edhrec_names = {analysis.normalize_name(c["name"]) for c in edhrec_cards}
    join = Join(
        inclusion={k: v["inclusion"] for k, v in incl_index.items()},
        deck=frozenset(deck_names),
    )
    resolved = Resolved(
        view=view,
        sel=sel,
        info=info,
        commanders=commanders,
        data_warnings=data_warnings,
        edhrec_cards=edhrec_cards,
        featured=featured,
        available_tags=available_tags,
        incl_index=incl_index,
        inclusion_floor=inclusion_floor,
        edhrec_names=edhrec_names,
        deck_names=deck_names,
        deck=deck,
        pool=pool,
        model=pool.model,
        inactive=inactive,
        ranking=ranking,
        join=join,
        deck_cards=[],
    )

    # EDHRec recommendations and featured rows, on the same scale as Slept On.
    for c in edhrec_cards:
        resolved.score_display_card(c)
    for c in featured_cards:
        resolved.score_display_card(c)

    # 6. Deck tab: the linked deck's own cards, scored on the same model.
    if deck:
        card_names = deck["card_names"]
        deck_details = scryfall.get_cards_collection(card_names)
        for name in card_names:
            card = {
                "name": name,
                "edhrec_category": "",
                "edhrec_synergy": 0.0,
                "edhrec_inclusion": 0.0,
                "buzzword_score": 0.0,
            }
            card.update(deck_details.get(name, scryfall._empty_card_details()))
            hit = incl_index.get(analysis.normalize_name(name))
            if hit:
                card["edhrec_inclusion"] = hit["inclusion"]
                card["edhrec_synergy"] = hit["synergy"]
            resolved.score_display_card(card)
            card["in_edhrec"] = analysis.normalize_name(name) in edhrec_names
            card["in_deck"] = True
            resolved.deck_cards.append(card)
    return resolved


# --------------------------------------------------------------------------
# Page and panel views
# --------------------------------------------------------------------------


class CommanderView:
    """The commander page: ``template_context()`` is passed to
    ``commander.html`` unchanged, so adding a key never needs ``app.py``."""

    def __init__(self, resolved: Resolved):
        self.resolved = resolved

    def template_context(self) -> dict:
        r = self.resolved
        view = r.view
        # The EDHRec tab's first paint is filtered exactly like its panel
        # fragment (build_panel), so a page opened with Pauper or a price cap
        # (URL or remembered cookie) never shows that tab unfiltered.
        featured, edhrec_cards = _filtered_edhrec(r)
        ctx = {
            "commander": r.info,
            "commanders": r.commanders,
            "edhrec_cards": edhrec_cards,
            "edhrec_pool_size": len(r.edhrec_cards),
            "edhrec_qualifying": len(edhrec_cards),
            "deck_cards": r.deck_cards,
            "featured": featured,
            "feature_stats": [dict(s) for s in r.model.stats],
            "selected_tag": view.tag,
            "selected_budget": view.budget,
            "selected_bracket": view.bracket,
            "selected_level": view.level,
            "include_types": view.include_types,
            "available_tags": r.available_tags,
            "budget_options": edhrec.BUDGET_OPTIONS,
            "bracket_options": edhrec.BRACKET_OPTIONS,
            "data_warning": " ".join(r.data_warnings),
            "slept_on": r.slept_on(),
            "selection": r.sel.as_dict(),
            "view_query": view.query(),
            "sample": sample_context(r),
            "commander_key": r.info.get("slug") or edhrec.slugify(view.slug),
            "fit_display": FIT_DISPLAY,
            "score_norm": r.model.config.length_norm,
        }
        return ctx


def sample_context(r: Resolved) -> dict:
    """
    How much data stands behind the displayed EDHRec page (WP-4).

    ``num_decks`` is the commander card's ``num_decks``: the page total, the
    number EDHRec's own commander header shows (per-card ``potential_decks``
    is smaller for cards newer than some of the decks). ``inclusion_floor`` is
    the lowest inclusion EDHRec lists on the page (``edhrec.
    inclusion_floor_from_data``); ``small`` is true below
    ``SMALL_SAMPLE_DECKS``.
    """
    num_decks = r.info.get("num_decks")
    return {
        "num_decks": num_decks,
        "inclusion_floor": r.inclusion_floor,
        "small": num_decks is not None and num_decks < SMALL_SAMPLE_DECKS,
    }


def _filtered_edhrec(r: Resolved) -> tuple[list, list]:
    """``(featured, edhrec_cards)`` under the selection's Pauper + price
    filter (PRD 5.4); featured rows the filter empties are dropped, and the
    template's ``groupby`` drops emptied categories by itself."""
    featured = []
    for sec in r.featured:
        cards = selection.filter_display_cards(sec["cards"], r.sel)
        if cards:
            featured.append({**sec, "cards": cards})
    return featured, selection.filter_display_cards(r.edhrec_cards, r.sel)


def build_commander_view(
    view: ViewParams,
    sel: SelectionParams,
    refresh: bool = False,
    warnings: list[str] | tuple = (),
) -> "CommanderView | ViewError":
    """The whole commander page for one view and selection."""
    resolved = resolve(view, sel, refresh=refresh, warnings=warnings)
    if isinstance(resolved, ViewError):
        return resolved
    return CommanderView(resolved)


PANEL_TEMPLATES = {
    "slept-on": "_panel_slept_on.html",
    "edhrec": "_panel_edhrec.html",
    "deck": "_panel_deck.html",
}


def build_panel(
    view: ViewParams, sel: SelectionParams, panel: str
) -> "dict | ViewError":
    """
    Template context for one panel fragment, already filtered on the server:

    - ``slept-on``: the selection rule over the whole pool (``slept_on``);
    - ``edhrec``: Pauper + price only; emptied featured rows and categories are
      omitted (the template's ``groupby`` drops empty categories by itself);
    - ``deck``: no filter; ``ViewError(404)`` when no readable deck is linked.

    Every context carries ``panel``, ``panel_template``, ``pool_size`` and
    ``qualifying`` for the fragment wrapper.
    """
    if panel not in PANEL_TEMPLATES:
        return ViewError(404, f"Unknown panel '{panel}'.")
    resolved = resolve(view, sel)
    if isinstance(resolved, ViewError):
        return resolved
    ctx = {
        "panel": panel,
        "panel_template": PANEL_TEMPLATES[panel],
        "commander": resolved.info,
    }
    if panel == "slept-on":
        slept_on = resolved.slept_on()
        ctx.update(
            slept_on=slept_on,
            pool_size=slept_on["pool_size"],
            qualifying=slept_on["qualifying"],
        )
    elif panel == "edhrec":
        featured, cards = _filtered_edhrec(resolved)
        ctx.update(
            featured=featured,
            edhrec_cards=cards,
            pool_size=len(resolved.edhrec_cards),
            qualifying=len(cards),
        )
    else:
        if not resolved.deck_cards:
            return ViewError(404, "No readable Archidekt deck is linked.")
        ctx.update(
            deck_cards=resolved.deck_cards,
            pool_size=len(resolved.deck_cards),
            qualifying=len(resolved.deck_cards),
        )
    return ctx
