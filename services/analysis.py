"""
Slept On scoring — feature-lift model.

Implements the card-scoring framework from Ferrone (2026), "Feature-Based Card
Scoring for Commander Recommendations". Instead of a raw oracle-tag overlap, we
score each *feature* (card type, subtype, or oracle tag) by how much the
commander's decks over- or under-use it relative to its color-identity baseline,
then sum those log-lifts across the features a candidate card carries.

For a commander X with color-identity baseline B(X):

    P_X(f) = avg inclusion  i_{c,X}      over recommended cards carrying feature f
    P_B(f) = avg baseline   i_{c,B(X)}   over recommended cards carrying feature f
    lift(f) = log( P_X(f) / P_B(f) )                                   (eq. 3)
    Score(c, X) = sum( lift(f) for f in features(c) )                  (eq. 4)

Key data trick (no extra network calls): EDHRec's *synergy* is defined as
inclusion minus the color-identity baseline inclusion, so

    i_{c,B(X)} = edhrec_inclusion - edhrec_synergy

and both fields already come from the commander page.

Deck-scoped scoring (issue #34)
-------------------------------
When the commander page is reached with a linked Archidekt deck, we tilt the
weights toward what *that build* over-uses without disturbing the color baseline.
A scoring-only ``forced_inclusion`` field (set by the route on deck cards) drives
the P_X term:

    incl_c = forced_inclusion if present else edhrec_inclusion  # deck cards -> 1.0
    base_c = edhrec_inclusion - edhrec_synergy                  # UNCHANGED baseline

Deck membership thus forces P_X(f) toward 1.0 for the features the deck carries,
raising their lift/weight, while P_B(f) stays the true color-identity baseline so
the lift stays meaningful. We deliberately do NOT overwrite the displayed
``edhrec_inclusion``: that would (a) corrupt ``base_c = inclusion - synergy`` and
(b) push deck cards past the inclusion-cap filter, hiding the very cards we mean to
keep visible. Cards without ``forced_inclusion`` behave exactly as before, so the
non-deck flow is unchanged.

Scoring seam (Milestone 1, WP-0)
--------------------------------
Callers build one immutable ``FeatureModel`` per scoring set with
``build_model(scoring_cards, level, include_types, config)``; it owns the feature
weights, the canonical feature form, scoring and the per-card breakdown. How the
model is estimated is controlled by a ``ScoringConfig``, so scoring internals can
change (WP-2b: denylist, collapse, length normalisation, shrinkage) without
touching any call site. ``DEFAULT_CONFIG`` is the shipped (M1) config;
``LEGACY_CONFIG`` (= ``ScoringConfig()``) reproduces the original model exactly and
the older functions (``compute_feature_stats``, ``compute_feature_weights``,
``score_breakdown``, ``score_card``, ``score_cards``) remain as thin wrappers.

All functions here are pure: no network/HTTP/file I/O, no API calls. The otag
rollup consults the pure ``bulk`` hierarchy lookups (``tag_depth`` /
``ancestors_at_depth``), which are deterministic over the already-loaded index —
``analysis`` itself still performs no network/HTTP/file I/O.
"""

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from math import log, sqrt
from types import MappingProxyType

from services import bulk, tag_policy

logger = logging.getLogger(__name__)

# Supertypes are not discriminating features (almost every legendary scores the
# same), so we drop them and keep only the core card types as features.
_SUPERTYPES = {"Legendary", "Basic", "Snow", "World", "Ongoing", "Host", "Elite"}

# Oracle-tag granularity (PRD: tag-granularity controls). The UI exposes names
# only; each maps to a hierarchy depth (root = 1) used to CAP otag features.
# Levels are restricted to 2-4 by design (depth 1 too coarse, 5-7 too sparse).
LEVEL_DEPTHS: dict[str, int] = {"Broad": 2, "Balanced": 3, "Fine": 4}
DEFAULT_LEVEL = "Balanced"

# Ordered (label, card-type) pairs for the per-type Slept On sections. Creatures
# slot only under Creatures (an artifact/enchantment creature is a creature to a
# deckbuilder); other multi-type cards still appear under every matching label
# (e.g. an artifact land under both Artifacts and Lands). Types outside this list
# are absent from the sections but remain eligible for the overall Top 10.
SLEPT_ON_TYPE_SECTIONS = [
    ("Creatures", "Creature"),
    ("Instants", "Instant"),
    ("Sorceries", "Sorcery"),
    ("Enchantments", "Enchantment"),
    ("Artifacts", "Artifact"),
    ("Lands", "Land"),
    ("Planeswalkers", "Planeswalker"),
]


@dataclass(frozen=True)
class ScoringConfig:
    """
    How a ``FeatureModel`` is estimated and applied. Every field default
    reproduces the original feature-lift model exactly (``LEGACY_CONFIG``); the
    shipped config is ``DEFAULT_CONFIG``.

    Milestone 1 WP-2b flags (PRD WP-2b / section 6; each one is evidence-gated
    by ``tools/eval_scoring.py`` before it may be flipped in ``DEFAULT_CONFIG``):

    - ``apply_denylist``: oracle tags that ``services.tag_policy`` classifies as
      non-functional (cycle, name, errata, product, design, trivia, flavour)
      keep their weight and Diagnostics row but are muted by default: their rows
      carry ``denied`` / ``deny_category`` / ``deny_reason`` and the features are
      in ``model.default_inactive`` (re-enabled per request with ``allow``).
    - ``inherit_functional_parents``: a denied raw tag also contributes its
      nearest non-denied ancestors (``tag_policy.functional_parents``) before
      level capping, so ``cycle-ons-fetchland`` still says ``fetchland``.
      Changes raw features (the only flag that does).
    - ``exclude_basics_from_estimation``: basic lands are dropped from the
      estimation set (they are never candidates either).
    - ``collapse_identical``: features with identical carrier sets in the
      estimation set form one group (one stats row listing ``members``, one
      weight), counted once for a card carrying any *active* member.
    - ``length_norm="sqrt"``: score = sum of active group weights / sqrt(k), k
      = number of active weighted groups the card carries.
    - ``shrinkage_kappa``: kappa pseudo-cards at the estimation set's mean
      inclusion and mean baseline are added to every feature's averages
      (Ferrone 2026, section 7 "Small support").
    """

    apply_denylist: bool = False
    inherit_functional_parents: bool = False
    exclude_basics_from_estimation: bool = False
    collapse_identical: bool = False
    length_norm: str = "none"  # "none" | "sqrt"
    shrinkage_kappa: float = 0.0
    min_support: int = 3
    eps: float = 1e-4


# The original feature-lift model (every WP-2b flag off): what the legacy
# wrappers (compute_feature_stats / _weights, score_breakdown, score_card,
# score_cards, card_features) always compute.
LEGACY_CONFIG = ScoringConfig()

# The shipped scoring config. Each flag here was flipped on its own committed
# gate report in tools/eval_results/ (tools/eval_scoring.flags_without_passing_
# report; the denylist by the named exemption in GATE_EXEMPTIONS).
DEFAULT_CONFIG = ScoringConfig(
    apply_denylist=True,
    exclude_basics_from_estimation=True,
    inherit_functional_parents=True,
    collapse_identical=True,
    shrinkage_kappa=2.0,
    length_norm="sqrt",  # last: fails the gate without shrinkage, passes after
)

_LENGTH_NORMS = ("none", "sqrt")


def _validate(config: ScoringConfig) -> None:
    """Reject ScoringConfig values that have no meaning."""
    if config.length_norm not in _LENGTH_NORMS:
        raise ValueError(f"unknown length_norm {config.length_norm!r}")
    if config.shrinkage_kappa < 0:
        raise ValueError(f"shrinkage_kappa must be >= 0, got {config.shrinkage_kappa}")


def _is_basic_land(card: dict) -> bool:
    """True for a card whose (front-face) supertypes include Basic."""
    left = (card.get("type_line", "") or "").split("//", 1)[0].split("—", 1)[0]
    return "Basic" in left.split()


def normalize_name(name: str) -> str:
    """
    Canonical key for matching a card across EDHRec and Scryfall data:
    case-folded, front face only (split on " // "), surrounding whitespace
    stripped. Pure; used by both the EDHRec inclusion join and Slept On
    exclusion so a card present in the EDHRec data cannot also appear as a
    0%-inclusion Slept On pick.
    """
    return (name or "").split(" // ", 1)[0].strip().casefold()


def _type_and_sub_features(type_line: str) -> set[str]:
    """type:/sub: features from a (possibly split/DFC) type line. Pure.
    Single source of truth for type-line parsing, shared by card_features
    (gated by include_types) and partition_by_type (always — sectioning is
    independent of the scoring type toggle)."""
    feats: set[str] = set()
    for face in (type_line or "").split("//"):
        if "—" in face:
            left, right = face.split("—", 1)
        else:
            left, right = face, ""
        for word in left.split():
            if word not in _SUPERTYPES:
                feats.add(f"type:{word}")
        for word in right.split():
            feats.add(f"sub:{word}")
    return feats


def raw_features(
    card: dict,
    level: str = DEFAULT_LEVEL,
    include_types: bool = False,
    config: ScoringConfig = DEFAULT_CONFIG,
) -> tuple[str, ...]:
    """
    Namespaced features of a card, independent of any model: oracle tags (capped
    to a granularity ``level``) plus, when ``include_types`` is True, its flat
    card types and subtypes. Returned sorted, so the result is deterministic
    across processes and usable as a cache value.

    Oracle tags are collapsed to the chosen level's hierarchy depth N
    (LEVEL_DEPTHS; unknown level -> DEFAULT_LEVEL): a tag at depth <= N is kept
    as-is; a deeper tag is replaced by ALL of its level-N ancestors (the parent
    graph is a DAG, so there may be several) via bulk.ancestors_at_depth. No
    tagging is ever dropped. The level does NOT apply to type/subtype features,
    which are flat and emitted unchanged only when include_types is True
    (default off, so oracle-tag themes drive scoring).

    ``config`` matters only for ``inherit_functional_parents`` (PRD 6.4): each
    raw tag that ``tag_policy`` denies also contributes its nearest non-denied
    ancestors *before* capping (the denied tag itself is still emitted; whether
    it scores is the model's default-inactive business). Without this, a tag at
    or above the level that is denied carries the card's only link to facts such
    as ``tapland`` or ``counterspell``. No other ScoringConfig option changes raw
    features, so feature generation stays independent of every mute state.
    """
    feats: set[str] = set()
    if include_types:
        feats |= _type_and_sub_features(card.get("type_line", "") or "")
    depth = LEVEL_DEPTHS.get(level, LEVEL_DEPTHS[DEFAULT_LEVEL])
    tags = card.get("otags", []) or []
    if config.inherit_functional_parents and tags:
        inherited: set[str] = set()
        for tag in tags:
            inherited |= tag_policy.functional_parents(tag)
        if inherited:
            tags = list(tags) + sorted(inherited.difference(tags))
    for tag in tags:
        if bulk.tag_depth(tag) <= depth:
            feats.add(f"otag:{tag}")
        else:
            for anc in bulk.ancestors_at_depth(tag, depth):
                feats.add(f"otag:{anc}")
    return tuple(sorted(feats))


def card_features(
    card: dict,
    level: str = DEFAULT_LEVEL,
    include_types: bool = False,
) -> list[str]:
    """Legacy list form of ``raw_features`` under the original model
    (``LEGACY_CONFIG``, like every legacy wrapper here)."""
    return list(
        raw_features(
            card, level=level, include_types=include_types, config=LEGACY_CONFIG
        )
    )


def _contributions(
    feats: Iterable[str],
    weights: Mapping[str, float],
    inactive: frozenset[str] = frozenset(),
    top_n: int | None = None,
) -> list[tuple[str, float]]:
    """
    ``(feature, weight)`` for each of ``feats`` that has a weight and is not in
    ``inactive``, sorted by absolute weight descending (stable, so ties keep the
    order of ``feats``). ``top_n`` truncates (None or 0 = all). Shared by the
    model and the legacy wrappers so both sum contributions in the same order and
    agree exactly, not just approximately.
    """
    contribs = [
        (f, weights[f]) for f in feats if f in weights and f not in inactive
    ]
    contribs.sort(key=lambda c: abs(c[1]), reverse=True)
    return contribs[:top_n] if top_n else contribs


def _estimate_stats(
    scoring_cards: list[dict],
    level: str,
    include_types: bool,
    config: ScoringConfig,
) -> list[dict]:
    """
    Per-feature estimation behind the weights (the body of the original
    ``compute_feature_stats``; see its docstring for the maths). Returns rows
    sorted by ``weight`` descending.

    WP-2b options handled here (all off in ``DEFAULT_CONFIG``, which leaves the
    rows identical to the original, key for key):

    - ``exclude_basics_from_estimation``: basic lands are skipped entirely, so
      a feature carried only by basics (Atraxa's ``eponymous``) loses support.
    - ``shrinkage_kappa`` (kappa > 0): with ``i_bar`` / ``b_bar`` the mean
      inclusion / baseline over the estimation set,
      ``P_X = (sum i + kappa * i_bar) / (n + kappa)`` and likewise ``P_B``; a
      thinly supported lift is pulled toward the page-wide lift ``log(i_bar /
      b_bar)``. ``min_support`` still applies to the raw support ``n``.
    - ``apply_denylist``: rows gain ``denied`` / ``deny_category`` /
      ``deny_reason`` (``tag_policy``); weights are unchanged (estimates are
      per feature, so muting a feature never changes another's weight).
    - ``collapse_identical``: see ``_collapse_identical``.
    """
    eps = config.eps
    kappa = config.shrinkage_kappa
    incl_sum: dict[str, float] = {}
    base_sum: dict[str, float] = {}
    support: dict[str, int] = {}
    # Carrier lists (estimation-set indices, ascending) for collapse_identical.
    carriers: dict[str, list[int]] | None = {} if config.collapse_identical else None
    incl_total = base_total = 0.0
    n_cards = 0

    for card in scoring_cards:
        if config.exclude_basics_from_estimation and _is_basic_land(card):
            continue
        incl = card.get("edhrec_inclusion", 0.0) or 0.0
        syn = card.get("edhrec_synergy", 0.0) or 0.0
        forced = card.get("forced_inclusion")
        incl_c = max(forced if forced is not None else incl, eps)
        base_c = max(incl - syn, eps)  # baseline inclusion for this card's color pool
        incl_total += incl_c
        base_total += base_c
        index = n_cards
        n_cards += 1
        for feat in raw_features(
            card, level=level, include_types=include_types, config=config
        ):
            incl_sum[feat] = incl_sum.get(feat, 0.0) + incl_c
            base_sum[feat] = base_sum.get(feat, 0.0) + base_c
            support[feat] = support.get(feat, 0) + 1
            if carriers is not None:
                carriers.setdefault(feat, []).append(index)

    i_bar = incl_total / n_cards if n_cards else 0.0
    b_bar = base_total / n_cards if n_cards else 0.0
    stats: list[dict] = []
    for feat, n in support.items():
        if n < config.min_support:
            continue
        if kappa:
            p_x = (incl_sum[feat] + kappa * i_bar) / (n + kappa)
            p_b = (base_sum[feat] + kappa * b_bar) / (n + kappa)
        else:
            p_x = incl_sum[feat] / n  # P_X(f): average inclusion among X's decks
            p_b = base_sum[feat] / n  # P_B(f): average inclusion in the color baseline
        lift = log(p_x / p_b)
        kind, _, name = feat.partition(":")
        stats.append({
            "feature": feat,
            "kind": kind,
            "name": name,
            "support": n,
            "p_x": p_x,
            "p_b": p_b,
            "lift": lift,
            "weight": p_x * lift,
        })
    if config.apply_denylist:
        for row in stats:
            rule = tag_policy.feature_rule(row["feature"])
            row["denied"] = rule is not None
            row["deny_category"] = rule.category if rule else ""
            row["deny_reason"] = rule.reason if rule else ""
    if carriers is not None:
        stats = _collapse_identical(stats, carriers, config.apply_denylist)
    stats.sort(key=lambda s: s["weight"], reverse=True)
    return stats


def _collapse_identical(
    stats: list[dict], carriers: dict[str, list[int]], denylist: bool
) -> list[dict]:
    """
    Merge weighted features whose carrier sets in the estimation set are
    identical (paper section 7, "Collinear features"). Their sums run over the
    same cards in the same order, so their estimates are bit-identical; the
    group gets one row (``members``: every member, sorted) and one weight.

    The row's ``feature`` (the group's id and Diagnostics name) is the first
    non-denied member in sorted order, else the first member. With the denylist
    the group row is ``denied`` only when every member is; ``denied_members``
    lists the denied ones (a group contributes for a card carrying at least
    one active member, PRD 6.1).
    """
    groups: dict[tuple[int, ...], list[dict]] = {}
    for row in stats:
        groups.setdefault(tuple(carriers[row["feature"]]), []).append(row)
    out = []
    for rows in groups.values():
        by_feature = {r["feature"]: r for r in rows}
        members = sorted(by_feature)
        denied = [m for m in members if denylist and by_feature[m]["denied"]]
        active = [m for m in members if m not in denied]
        rep = active[0] if active else members[0]
        row = dict(by_feature[rep])
        row["members"] = members
        if denylist:
            row["denied_members"] = denied
        out.append(row)
    return out


class FeatureModel:
    """
    Immutable result of estimating feature weights for one scoring set.

    Owns everything a caller needs to score: the Diagnostics rows (``stats``,
    weight-descending), the read-only ``weights`` mapping, the default-muted
    feature set (``default_inactive``: the denied features under
    ``apply_denylist``, else empty), and the canonical-feature / scoring /
    breakdown operations. ``inactive`` arguments default (``None``) to
    ``default_inactive``; pass a frozenset to override.

    Feature ids in ``weights``, ``default_inactive`` and every ``inactive`` set
    are always *raw* feature ids. With ``collapse_identical`` each member of a
    group maps to the group's weight in ``weights`` (so any member id is a valid
    mute / allow id), mutes act per member, and a group counts once for a card
    carrying at least one active member. ``group_members`` exposes the grouping.

    Build with ``build_model``; do not construct directly.
    """

    __slots__ = (
        "config",
        "level",
        "include_types",
        "stats",
        "weights",
        "default_inactive",
        "_group",
        "_members",
        "_sqrt",
    )

    def __init__(
        self,
        config: ScoringConfig,
        level: str,
        include_types: bool,
        stats: list[dict],
        default_inactive: frozenset[str] = frozenset(),
    ):
        set_ = object.__setattr__
        set_(self, "config", config)
        set_(self, "level", level)
        set_(self, "include_types", include_types)
        set_(self, "stats", tuple(dict(s) for s in stats))
        weights = {s["feature"]: s["weight"] for s in stats}
        group: dict[str, str] | None = None
        members: dict[str, tuple[str, ...]] = {}
        if config.collapse_identical:
            group = {}
            for s in stats:
                ids = tuple(s.get("members") or (s["feature"],))
                for m in ids:
                    weights[m] = s["weight"]
                    group[m] = s["feature"]
                    members[m] = ids
        set_(self, "weights", MappingProxyType(weights))
        set_(self, "default_inactive", frozenset(default_inactive))
        set_(self, "_group", group)
        set_(self, "_members", members)
        set_(self, "_sqrt", config.length_norm == "sqrt")

    def __setattr__(self, name, value):
        raise AttributeError("FeatureModel is immutable")

    def __delattr__(self, name):
        raise AttributeError("FeatureModel is immutable")

    def __repr__(self) -> str:
        return (
            f"FeatureModel(level={self.level!r}, include_types={self.include_types}, "
            f"features={len(self.stats)}, config={self.config!r})"
        )

    def _inactive(self, inactive: frozenset[str] | None) -> frozenset[str]:
        return self.default_inactive if inactive is None else inactive

    def group_members(self, feature: str) -> tuple[str, ...]:
        """Every member of ``feature``'s identical-carrier group (sorted), or
        ``(feature,)`` when features are not collapsed or it stands alone."""
        return self._members.get(feature, (feature,))

    def canonical(self, raw: Iterable[str]) -> tuple[str, ...]:
        """
        The model's canonical form of a card's raw features: the ones this model
        has a weight for, in input order. Independent of any inactive set, so it
        can be cached per candidate and re-scored under any mutes. Collapsed
        groups keep their member ids here (mutes act per member); the group is
        counted once at scoring time.
        """
        weights = self.weights
        return tuple(f for f in raw if f in weights)

    def breakdown_features(
        self,
        feats: Iterable[str],
        inactive: frozenset[str] | None = None,
        top_n: int | None = None,
    ) -> list[tuple[str, float]]:
        """
        ``(feature, weight)`` contributions of the active weighted features in
        ``feats``, sorted by absolute weight descending; ``top_n`` truncates.

        With ``collapse_identical`` there is one entry per group the card
        carries an active member of, named by the group id when the card
        carries it active, else by the first active member it carries (never by
        a feature the card lacks). Weights are the raw group weights: under
        ``length_norm="sqrt"`` they sum to ``score * sqrt(len(breakdown))``.
        """
        inactive = self._inactive(inactive)
        group = self._group
        if group is None:
            return _contributions(feats, self.weights, inactive, top_n)
        weights = self.weights
        slot: dict[str, int] = {}
        contribs: list[tuple[str, float]] = []
        for f in feats:
            if f not in weights or f in inactive:
                continue
            rep = group.get(f, f)
            i = slot.get(rep)
            if i is None:
                slot[rep] = len(contribs)
                contribs.append((f, weights[f]))
            elif f == rep:
                contribs[i] = (f, weights[f])
        contribs.sort(key=lambda c: abs(c[1]), reverse=True)
        return contribs[:top_n] if top_n else contribs

    def score_features(
        self, feats: Iterable[str], inactive: frozenset[str] | None = None
    ) -> float:
        """
        Sum of the active (group) weights among ``feats``, summed in breakdown
        order (identical to the legacy ``score_card`` under the default
        config); divided by ``sqrt(k)``, ``k`` = number of contributions, under
        ``length_norm="sqrt"`` (0 when nothing contributes).
        """
        contribs = self.breakdown_features(feats, inactive)
        total = sum(w for _, w in contribs)
        if self._sqrt and contribs:
            total /= sqrt(len(contribs))
        return total

    def score(self, card: dict, inactive: frozenset[str] | None = None) -> float:
        """Score one card dict (raw features at the model's level / types)."""
        raw = raw_features(
            card,
            level=self.level,
            include_types=self.include_types,
            config=self.config,
        )
        return self.score_features(self.canonical(raw), inactive)


def build_model(
    scoring_cards: list[dict],
    level: str = DEFAULT_LEVEL,
    include_types: bool = False,
    config: ScoringConfig = DEFAULT_CONFIG,
) -> FeatureModel:
    """
    Estimate a ``FeatureModel`` from the commander's scoring cards (EDHRec
    recommendations, optionally deck-tilted via ``forced_inclusion``). With
    ``DEFAULT_CONFIG`` the weights and scores equal the legacy
    ``compute_feature_weights`` / ``score_card`` exactly. Pure.

    Under ``apply_denylist`` the default-inactive set is every weighted
    feature ``tag_policy`` denies (each member of a collapsed group on its
    own), so the pipeline's ``(default_inactive - allow) | mute`` re-enables
    them one by one.
    """
    _validate(config)
    stats = _estimate_stats(scoring_cards, level, include_types, config)
    inactive: frozenset[str] = frozenset()
    if config.apply_denylist:
        inactive = frozenset(
            m
            for s in stats
            for m in (s.get("members") or (s["feature"],))
            if tag_policy.feature_rule(m) is not None
        )
    return FeatureModel(config, level, include_types, stats, inactive)


def compute_feature_weights(
    edhrec_cards: list[dict],
    min_support: int = 3,
    eps: float = 1e-4,
    level: str = DEFAULT_LEVEL,
    include_types: bool = False,
) -> dict[str, float]:
    """
    Build {feature -> weighted log-lift} from the commander's recommended cards.
    Legacy wrapper over ``build_model(...).weights``.

    Otag features are capped to the granularity ``level`` and type/subtype
    features are included only when ``include_types`` is True (see raw_features).

    For each recommended card we have:
        incl_c = i_{c,X}      = edhrec_inclusion
        base_c = i_{c,B(X)}   = edhrec_inclusion - edhrec_synergy   (clamped > 0)

    For each feature f, average over the recommended cards carrying it:
        P_X(f) = avg incl_c   (how often X's decks actually run cards with f)
        P_B(f) = avg base_c   (color-identity baseline for those cards)
        lift(f) = log(P_X / P_B)        # eq. 3 — over/under-representation

    The raw log-lift is *scale-invariant*: a niche feature carried by a few
    6%-inclusion cards gets the same lift as a core theme carried by 60%-inclusion
    cards. That let cards stacking many fringe features (e.g. planeswalkers with
    dozens of loyalty-ability tags) run away with the score. So we weight each
    feature's lift by its inclusion-weighted prevalence P_X(f):

        weight(f) = P_X(f) * lift(f) = P_X(f) * log( P_X(f) / P_B(f) )

    i.e. each feature's contribution is the pointwise KL-divergence term between
    the commander's deck and its color baseline. Features the commander both
    over-uses (high lift) *and* actually plays a lot (high P_X) dominate; fringe
    features barely move the needle. Features carried by fewer than ``min_support``
    cards are dropped outright to suppress small-sample noise.
    """
    config = ScoringConfig(min_support=min_support, eps=eps)
    return dict(
        build_model(
            edhrec_cards, level=level, include_types=include_types, config=config
        ).weights
    )


def compute_feature_stats(
    edhrec_cards: list[dict],
    min_support: int = 3,
    eps: float = 1e-4,
    level: str = DEFAULT_LEVEL,
    include_types: bool = False,
) -> list[dict]:
    """
    Full per-feature breakdown behind the scoring, for the diagnostics view.
    Legacy wrapper over ``build_model(...).stats`` (returns fresh dicts).

    Otag features are capped to the granularity ``level`` and type/subtype
    features are included only when ``include_types`` is True (see raw_features).

    Returns a list of dicts (sorted by ``weight`` descending), one per qualifying
    feature::

        {"feature", "kind", "name", "support", "p_x", "p_b", "lift", "weight"}

    where ``kind`` is "type" | "sub" | "otag", ``support`` is the number of the
    commander's recommended cards carrying the feature, ``p_x``/``p_b`` are the
    average inclusion among the commander's decks vs. the color baseline, ``lift``
    is ``log(p_x / p_b)`` and ``weight`` is the inclusion-weighted contribution
    ``p_x * lift`` actually summed into each card's score.

    Deck-scoped scoring (issue #34): a card may carry a scoring-only
    ``forced_inclusion``; when present it (not ``edhrec_inclusion``) drives the
    P_X term, so deck cards push P_X toward 1.0 for their features. P_B is always
    the real ``edhrec_inclusion - edhrec_synergy`` baseline. Absent the override,
    behavior is identical to before. Still pure (no I/O).
    """
    config = ScoringConfig(min_support=min_support, eps=eps)
    model = build_model(
        edhrec_cards, level=level, include_types=include_types, config=config
    )
    return [dict(s) for s in model.stats]


def score_breakdown(
    card: dict,
    weights: dict[str, float],
    top_n: int | None = None,
    level: str = DEFAULT_LEVEL,
    include_types: bool = False,
) -> list[tuple[str, float]]:
    """
    The per-feature contributions behind a card's Buzzword Score: a list of
    ``(feature, contribution)`` for each feature the card carries that has a
    weight, sorted by absolute contribution descending. ``top_n`` truncates to
    the strongest contributors (None = all). Single source of truth shared with
    ``score_card`` and ``FeatureModel.breakdown_features``, and mirrored by
    ``static/js/filters.js`` for the hover tooltip. Pure; no mutation.
    """
    return _contributions(
        raw_features(
            card, level=level, include_types=include_types, config=LEGACY_CONFIG
        ),
        weights,
        top_n=top_n,
    )


def score_card(
    card: dict,
    weights: dict[str, float],
    level: str = DEFAULT_LEVEL,
    include_types: bool = False,
) -> float:
    """
    Feature-lift score for a single card: the sum of the inclusion-weighted
    log-lifts (``weights``) of the features it carries. Features absent from
    ``weights`` (below ``min_support``) contribute nothing. Equals
    ``FeatureModel.score`` for the model the weights came from. Pure.
    """
    return sum(c for _, c in score_breakdown(
        card, weights, level=level, include_types=include_types
    ))


def score_cards(
    color_pool: list[dict],
    weights: dict[str, float],
    exclude_names: set[str],
    level: str = DEFAULT_LEVEL,
    include_types: bool = False,
) -> list[dict]:
    """
    Score each color-pool card as the sum of the inclusion-weighted log-lifts of
    the features it carries. Returns a new list sorted descending by score,
    keeping only positive-scoring cards (those that stack features the commander
    over-uses). Does not mutate input dicts.

    ``exclude_names`` is a set of names already passed through ``normalize_name``
    (e.g. the commander itself, which sits in its own color pool but is never a
    pick); each color-pool card is normalized the same way before the check.
    EDHRec-recommended cards are intentionally NOT excluded here — they stay in
    the candidate set so low-inclusion recommendations can surface as Slept On
    picks (flagged "in EDHRec list" by the route); the inclusion-cap filter is
    what drops the high-inclusion ones.
    """
    scored = []
    for card in color_pool:
        if normalize_name(card["name"]) in exclude_names:
            continue
        score = score_card(card, weights, level=level, include_types=include_types)
        if score > 0:
            card = dict(card)
            card["buzzword_score"] = score
            scored.append(card)
    scored.sort(key=lambda c: c["buzzword_score"], reverse=True)
    return scored


def sections_for(card: dict) -> tuple[str, ...]:
    """
    The Slept On type-section labels a card belongs to, in
    ``SLEPT_ON_TYPE_SECTIONS`` order (e.g. ``("Artifacts", "Lands")``). The single
    home of the section rule:

    - Creatures slot **only** under Creatures: a creature card (including an
      artifact or enchantment creature) is a creature to a deckbuilder.
    - A non-creature card appears under every matching section (an artifact land
      is in both Artifacts and Lands).
    - A card with none of the seven types gets ``()`` (still eligible for the
      overall Top 10).

    Judged on all faces of the type line, independent of the scoring
    ``include_types`` toggle. Pure.
    """
    types = {
        f for f in _type_and_sub_features(card.get("type_line", "") or "")
        if f.startswith("type:")
    }
    if "type:Creature" in types:
        return ("Creatures",)
    return tuple(
        label
        for label, type_name in SLEPT_ON_TYPE_SECTIONS
        if f"type:{type_name}" in types
    )


def partition_by_type(cards: list[dict], cap: int | None = None) -> list[dict]:
    """
    Bucket already-scored Slept On cards into the per-type sections.

    Returns one dict per entry in ``SLEPT_ON_TYPE_SECTIONS`` (stable order)::

        {"label": "Creatures", "type": "Creature", "cards": [...]}

    Creatures slot **only** under Creatures: a creature card (including an artifact
    creature or enchantment creature) is a creature to a deckbuilder, so it is kept
    out of the Artifacts/Enchantments/etc. sections, which hold only their
    non-creature members. A non-creature card still appears under every matching
    section (e.g. an artifact land lands in both Artifacts and Lands). Cards with
    none of the seven types appear in no section.

    ``cap`` bounds each section to at most that many cards (``None`` = unbounded).
    Because ``cards`` is iterated in order and buckets fill independently, passing a
    score-desc list yields score-desc sections, and capping keeps each section's
    top-``cap`` highest-scoring cards. Pure: the same card dicts are referenced (not
    copied) and never mutated.
    """
    buckets: dict[str, list[dict]] = {
        label: [] for label, _ in SLEPT_ON_TYPE_SECTIONS
    }
    for card in cards:
        for label in sections_for(card):
            if cap is not None and len(buckets[label]) >= cap:
                continue
            buckets[label].append(card)
    return [
        {"label": label, "type": type_name, "cards": buckets[label]}
        for label, type_name in SLEPT_ON_TYPE_SECTIONS
    ]


def apply_inclusion_cap(slept_on: list[dict], cap: float) -> list[dict]:
    """
    Filter out cards whose edhrec_inclusion exceeds cap.
    Note: color-pool cards have edhrec_inclusion=0.0 by default (they are not in
    the EDHRec list), so this filter primarily catches borderline cross-reference cases.
    """
    return [c for c in slept_on if c.get("edhrec_inclusion", 0.0) <= cap]
