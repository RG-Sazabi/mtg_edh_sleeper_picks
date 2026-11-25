"""
WP-0 seam parity: the new ``FeatureModel`` reproduces the legacy scoring
functions exactly (not approximately), ``sections_for`` agrees with
``partition_by_type``, and the additive bulk accessors return correct values on
the fixture sample. Offline.
"""

import pytest

from services import analysis, edhrec, scryfall
from tests.helpers import edhrec_data

SEAM_PAGES = [
    "atraxa-praetors-voice",
    "the-ur-dragon",
    "thrasios-triton-hero-tymna-the-weaver",
]


def _scoring_set(slug):
    """(scoring cards, colour-identity pool) as the route builds them."""
    data = edhrec_data(slug)
    info = edhrec.commander_info_from_data(data)
    cards = edhrec.cards_from_data(data)
    details = scryfall.get_cards_collection([c["name"] for c in cards])
    for c in cards:
        c.update(details.get(c["name"], scryfall._empty_card_details()))
    pool = scryfall.get_color_identity_pool(info["color_identity"])
    return cards, pool


# --------------------------------------------------------------------------
# FeatureModel vs the legacy functions
# --------------------------------------------------------------------------


@pytest.mark.parametrize("slug", SEAM_PAGES)
def test_model_matches_legacy_scoring_exactly(slug, loaded_bulk):
    cards, pool = _scoring_set(slug)
    model = analysis.build_model(cards)
    weights = analysis.compute_feature_weights(cards)
    assert model.weights == weights
    assert dict(model.weights) == weights
    assert list(model.stats) == analysis.compute_feature_stats(cards)
    assert model.default_inactive == frozenset()

    for card in cards + pool:
        assert model.score(card) == analysis.score_card(card, weights), card["name"]
        feats = model.canonical(analysis.raw_features(card))
        assert model.breakdown_features(feats) == analysis.score_breakdown(
            card, weights
        ), card["name"]
        assert model.breakdown_features(feats, top_n=5) == analysis.score_breakdown(
            card, weights, top_n=5
        )
        assert model.score_features(feats) == model.score(card)


@pytest.mark.parametrize(
    "level, include_types",
    [("Broad", False), ("Fine", False), ("Balanced", True), ("Fine", True)],
)
def test_model_matches_legacy_at_other_levels(level, include_types, loaded_bulk):
    cards, pool = _scoring_set("the-ur-dragon")
    kw = {"level": level, "include_types": include_types}
    model = analysis.build_model(cards, **kw)
    weights = analysis.compute_feature_weights(cards, **kw)
    assert model.weights == weights
    for card in cards + pool:
        assert model.score(card) == analysis.score_card(card, weights, **kw)
        assert analysis.card_features(card, **kw) == list(
            analysis.raw_features(card, **kw)
        )


def test_model_matches_legacy_with_forced_inclusion(loaded_bulk):
    cards, pool = _scoring_set("atraxa-praetors-voice")
    for c in cards[::4]:
        c["forced_inclusion"] = 1.0
    model = analysis.build_model(cards)
    weights = analysis.compute_feature_weights(cards)
    assert model.weights == weights
    for card in pool:
        assert model.score(card) == analysis.score_card(card, weights)


def test_custom_min_support_and_eps_match_legacy(loaded_bulk):
    cards, _ = _scoring_set("atraxa-praetors-voice")
    config = analysis.ScoringConfig(min_support=5, eps=1e-3)
    model = analysis.build_model(cards, config=config)
    assert model.weights == analysis.compute_feature_weights(
        cards, min_support=5, eps=1e-3
    )
    assert model.config is config


def test_score_cards_unchanged_by_seam(loaded_bulk):
    """score_cards (the route's ranking) equals ranking by model.score."""
    cards, pool = _scoring_set("atraxa-praetors-voice")
    model = analysis.build_model(cards)
    ranked = analysis.score_cards(pool, dict(model.weights), set())
    by_model = sorted(
        (c for c in pool if model.score(c) > 0),
        key=model.score,
        reverse=True,
    )
    assert [c["name"] for c in ranked] == [c["name"] for c in by_model]


def test_inactive_features_are_removed(loaded_bulk):
    cards, pool = _scoring_set("atraxa-praetors-voice")
    model = analysis.build_model(cards)
    card = max(pool, key=model.score)
    feats = model.canonical(analysis.raw_features(card))
    top_feature, top_weight = model.breakdown_features(feats)[0]
    muted = frozenset({top_feature})
    assert model.score(card, inactive=muted) == pytest.approx(
        model.score(card) - top_weight
    )
    assert top_feature not in dict(model.breakdown_features(feats, inactive=muted))
    # None means "the model's default inactive set" (empty in WP-0).
    assert model.score(card, inactive=None) == model.score(card)


def test_canonical_keeps_only_weighted_features_in_order(loaded_bulk):
    cards, pool = _scoring_set("atraxa-praetors-voice")
    model = analysis.build_model(cards)
    for card in pool[:200]:
        raw = analysis.raw_features(card)
        canon = model.canonical(raw)
        assert canon == tuple(f for f in raw if f in model.weights)


def test_raw_features_are_sorted_tuples(loaded_bulk):
    _, pool = _scoring_set("the-ur-dragon")
    for card in pool[:200]:
        feats = analysis.raw_features(card, include_types=True)
        assert isinstance(feats, tuple)
        assert list(feats) == sorted(set(feats))


def test_model_is_immutable(loaded_bulk):
    cards, _ = _scoring_set("atraxa-praetors-voice")
    model = analysis.build_model(cards)
    with pytest.raises(AttributeError):
        model.level = "Fine"
    with pytest.raises(TypeError):
        model.weights["otag:ramp"] = 1.0
    with pytest.raises(Exception):
        analysis.DEFAULT_CONFIG.min_support = 1


@pytest.mark.parametrize(
    "override",
    [
        {"apply_denylist": True},
        {"inherit_functional_parents": True},
        {"exclude_basics_from_estimation": True},
        {"collapse_identical": True},
        {"length_norm": "sqrt"},
        {"shrinkage_kappa": 2.0},
    ],
)
def test_unimplemented_flags_raise(override, loaded_bulk):
    cards, _ = _scoring_set("atraxa-praetors-voice")
    config = analysis.ScoringConfig(**override)
    with pytest.raises(NotImplementedError):
        analysis.build_model(cards, config=config)


def test_raw_features_ignore_non_feature_flags(loaded_bulk):
    cards, _ = _scoring_set("atraxa-praetors-voice")
    config = analysis.ScoringConfig(collapse_identical=True, length_norm="sqrt")
    assert analysis.raw_features(cards[0], config=config) == analysis.raw_features(
        cards[0]
    )
    with pytest.raises(NotImplementedError):
        analysis.raw_features(
            cards[0], config=analysis.ScoringConfig(inherit_functional_parents=True)
        )


def test_unknown_length_norm_is_rejected(loaded_bulk):
    with pytest.raises(ValueError):
        analysis.build_model([], config=analysis.ScoringConfig(length_norm="log"))


# --------------------------------------------------------------------------
# sections_for vs partition_by_type
# --------------------------------------------------------------------------


@pytest.mark.parametrize("slug", SEAM_PAGES)
def test_sections_for_agrees_with_partition_by_type(slug, loaded_bulk):
    cards, pool = _scoring_set(slug)
    everything = pool + cards
    sections = analysis.partition_by_type(everything)
    member_of: dict[int, list[str]] = {id(c): [] for c in everything}
    for sec in sections:
        for c in sec["cards"]:
            member_of[id(c)].append(sec["label"])
    for c in everything:
        assert tuple(member_of[id(c)]) == analysis.sections_for(c), c["name"]


@pytest.mark.parametrize(
    "type_line, expected",
    [
        ("Artifact Creature — Golem", ("Creatures",)),
        ("Enchantment Creature — God", ("Creatures",)),
        ("Artifact Land", ("Artifacts", "Lands")),
        ("Legendary Planeswalker — Ajani", ("Planeswalkers",)),
        ("Instant // Sorcery", ("Instants", "Sorceries")),
        ("Sorcery — Adventure", ("Sorceries",)),
        ("Creature — Human // Land", ("Creatures",)),
        ("Battle — Siege", ()),
        ("", ()),
    ],
)
def test_sections_for_rule(type_line, expected):
    assert analysis.sections_for({"type_line": type_line}) == expected
