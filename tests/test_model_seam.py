"""
WP-0 seam parity: the new ``FeatureModel`` reproduces the legacy scoring
functions exactly (not approximately), ``sections_for`` agrees with
``partition_by_type``, and the additive bulk accessors return correct values on
the fixture sample. Offline.
"""

import pytest

from services import analysis, bulk, edhrec, scryfall
from tests.conftest import FakeResponse, copy_bulk_fixtures
from tests.helpers import assert_edhrec_page_contract, edhrec_data

# Every recorded EDHRec page: the M1 panel plus the partner pairing.
SEAM_PAGES = [
    "vazi-keen-negotiator",
    "atraxa-praetors-voice",
    "the-ur-dragon",
    "krenko-mob-boss",
    "thrasios-triton-hero-tymna-the-weaver",
]
# The legacy functions are the original model: ScoringConfig() with every
# WP-2b flag off (DEFAULT_CONFIG is the shipped, flipped config).
LEGACY = analysis.ScoringConfig()
PANEL_COMMANDERS = {
    "vazi-keen-negotiator": ["Vazi, Keen Negotiator"],
    "krenko-mob-boss": ["Krenko, Mob Boss"],
}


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
    model = analysis.build_model(cards, config=LEGACY)
    weights = analysis.compute_feature_weights(cards)
    assert model.weights == weights
    assert dict(model.weights) == weights
    assert list(model.stats) == analysis.compute_feature_stats(cards)
    assert model.default_inactive == frozenset()

    for card in cards + pool:
        assert model.score(card) == analysis.score_card(card, weights), card["name"]
        feats = model.canonical(analysis.raw_features(card, config=LEGACY))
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
    model = analysis.build_model(cards, config=LEGACY, **kw)
    weights = analysis.compute_feature_weights(cards, **kw)
    assert model.weights == weights
    for card in cards + pool:
        assert model.score(card) == analysis.score_card(card, weights, **kw)
        assert analysis.card_features(card, **kw) == list(
            analysis.raw_features(card, config=LEGACY, **kw)
        )


def test_model_matches_legacy_with_forced_inclusion(loaded_bulk):
    cards, pool = _scoring_set("atraxa-praetors-voice")
    for c in cards[::4]:
        c["forced_inclusion"] = 1.0
    model = analysis.build_model(cards, config=LEGACY)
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
    model = analysis.build_model(cards, config=LEGACY)
    ranked = analysis.score_cards(pool, dict(model.weights), set())
    by_model = sorted(
        (c for c in pool if model.score(c) > 0),
        key=model.score,
        reverse=True,
    )
    assert [c["name"] for c in ranked] == [c["name"] for c in by_model]


def test_inactive_features_are_removed(loaded_bulk):
    cards, pool = _scoring_set("atraxa-praetors-voice")
    model = analysis.build_model(cards, config=LEGACY)
    card = max(pool, key=model.score)
    feats = model.canonical(analysis.raw_features(card, config=LEGACY))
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
    model = analysis.build_model(cards, config=LEGACY)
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
    model = analysis.build_model(cards, config=LEGACY)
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
def test_wp2b_flags_are_implemented(override, loaded_bulk):
    # WP-0 pinned these flags as "not implemented yet" (NotImplementedError);
    # WP-2b implements them (behaviour: tests/test_scoring_model.py).
    cards, pool = _scoring_set("atraxa-praetors-voice")
    config = analysis.ScoringConfig(**override)
    model = analysis.build_model(cards, config=config)
    assert model.config == config and model.stats
    assert isinstance(model.score(pool[0]), float)


def test_raw_features_ignore_non_feature_flags(loaded_bulk):
    cards, _ = _scoring_set("atraxa-praetors-voice")
    config = analysis.ScoringConfig(collapse_identical=True, length_norm="sqrt")
    assert analysis.raw_features(cards[0], config=config) == analysis.raw_features(
        cards[0]
    )
    # inherit_functional_parents is the one flag that changes raw features
    # (WP-0 pinned it as NotImplementedError; WP-2b implements it).
    inherit = analysis.ScoringConfig(inherit_functional_parents=True)
    assert set(analysis.raw_features(cards[0])) <= set(
        analysis.raw_features(cards[0], config=inherit)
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


# --------------------------------------------------------------------------
# Additive bulk accessors and fields
# --------------------------------------------------------------------------


def test_store_generation_moves_once_per_published_build(empty_bulk, monkeypatch):
    assert bulk.store_generation() == 0  # never-loaded store
    copy_bulk_fixtures(empty_bulk)
    bulk.ensure_loaded()
    first = bulk.store_generation()
    assert first > 0 and first == bulk._store.generation
    bulk.ensure_loaded()  # idempotent: nothing published
    assert bulk.store_generation() == first

    # A successful background refresh publishes exactly one new build.
    monkeypatch.setattr(bulk, "_download", lambda kind: True)
    bulk._refresh_stale(["default_cards"])
    assert bulk.store_generation() == first + 1

    # A failed rebuild publishes nothing.
    monkeypatch.setattr(
        bulk, "_build_store", lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    bulk._refresh_stale(["default_cards"])
    assert bulk.store_generation() == first + 1


def test_store_generation_never_loads(empty_bulk, monkeypatch):
    monkeypatch.setattr(
        bulk, "ensure_loaded", lambda: pytest.fail("store_generation must not load")
    )
    assert bulk.store_generation() == 0


def test_tag_parents_of(loaded_bulk):
    parents = bulk.tag_parents_of("mana-rock")
    assert isinstance(parents, tuple) and parents
    assert parents == tuple(loaded_bulk.tag_parents["mana-rock"])
    # Depth is the shortest distance to a root, so the shallowest parent is
    # exactly one level up.
    assert min(bulk.tag_depth(p) for p in parents) == bulk.tag_depth("mana-rock") - 1
    roots = [s for s, d in loaded_bulk.tag_depth.items() if d == 1]
    assert bulk.tag_parents_of(roots[0]) == ()
    assert bulk.tag_parents_of("no-such-tag-anywhere") == ()


def test_tag_description(loaded_bulk):
    desc = bulk.tag_description("mana-rock")
    assert desc == loaded_bulk.tag_descriptions["mana-rock"]
    assert "mana" in desc.lower()
    assert bulk.tag_description("no-such-tag-anywhere") == ""


def test_card_by_oracle_id(loaded_bulk):
    sol = bulk.card_record("Sol Ring")
    assert bulk.card_by_oracle_id(sol["oracle_id"]) is sol
    assert bulk.card_by_oracle_id("00000000-0000-0000-0000-000000000000") is None
    assert bulk.card_by_oracle_id("") is None


def test_trimmed_record_keeps_rules_text_and_cost(loaded_bulk):
    sol = bulk.card_record("Sol Ring")
    assert sol["mana_cost"] == "{1}"
    assert "Add {C}{C}" in sol["oracle_text"]
    assert isinstance(sol["edhrec_rank"], int)
    assert sol["scryfall_uri"].startswith("https://scryfall.com/card/")
    # Double-faced: both faces' text joined by a "//" line, costs by " // ".
    esika = bulk.card_record("Esika, God of the Tree")
    front, back = esika["oracle_text"].split("\n//\n")
    assert front.startswith("Vigilance") and "reveal cards" in back
    assert esika["mana_cost"] == "{1}{G}{G} // {W}{U}{B}{R}{G}"


def test_card_dicts_gain_rank_and_uri_but_not_rules_text(loaded_bulk):
    details = scryfall.get_cards_collection(["Sol Ring"])["Sol Ring"]
    rec = bulk.card_record("Sol Ring")
    assert details["edhrec_rank"] == rec["edhrec_rank"]
    assert details["scryfall_uri"] == rec["scryfall_uri"]
    assert "oracle_text" not in details and "mana_cost" not in details
    empty = scryfall._empty_card_details()
    assert empty["edhrec_rank"] is None and empty["scryfall_uri"] == ""
    pool = scryfall.get_color_identity_pool(["W", "U", "B", "R", "G"])
    assert all("edhrec_rank" in c and "scryfall_uri" in c for c in pool)
    assert not any("oracle_text" in c for c in pool)


def test_live_fallback_card_gains_rank_and_uri(loaded_bulk, fake_http):
    url = "https://api.scryfall.com/cards/named"
    fake_http.routes[url] = FakeResponse(
        payload={
            "object": "card",
            "oracle_id": "abc",
            "type_line": "Artifact",
            "rarity": "rare",
            "prices": {"usd": "1.50"},
            "image_uris": {"normal": "https://img"},
            "edhrec_rank": 1234,
            "scryfall_uri": "https://scryfall.com/card/x/1/y",
            "oracle_text": "should not be copied",
        }
    )
    card = scryfall.get_card_details("Not In The Sample At All")
    assert card["edhrec_rank"] == 1234
    assert card["scryfall_uri"] == "https://scryfall.com/card/x/1/y"
    assert "oracle_text" not in card


# --------------------------------------------------------------------------
# Panel fixtures
# --------------------------------------------------------------------------


@pytest.mark.parametrize("slug", sorted(PANEL_COMMANDERS))
def test_panel_fixture_pages_parse_and_resolve(slug, loaded_bulk):
    cards = assert_edhrec_page_contract(edhrec_data(slug), PANEL_COMMANDERS[slug])
    # The bulk sample covers every card on the page.
    unresolved = [c["name"] for c in cards if bulk.card_record(c["name"]) is None]
    assert unresolved == []
