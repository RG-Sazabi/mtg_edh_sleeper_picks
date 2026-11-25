"""Milestone 1 WP-4: honest numbers. Fit as the primary number (three wordings
behind ``pipeline.FIT_DISPLAY``), honest inclusion, the EDHRec sample size, the
canonical commander key and the EDHRec tab's filtered first paint. Offline: fake
HTTP + fixture bulk store. Scores change with WP-2b, so no score value is
hard-coded here; every expectation is derived from the pipeline's own numbers."""

from urllib.parse import parse_qsl

from werkzeug.datastructures import MultiDict

from services import analysis, edhrec, pipeline
from tests.helpers import edhrec_data

ATRAXA = "atraxa-praetors-voice"
THRASIOS = "thrasios-triton-hero-tymna-the-weaver"
DECK = "deck=1727139"
PANEL_SLUGS = (
    ATRAXA,
    THRASIOS,
    "the-ur-dragon",
    "vazi-keen-negotiator",
    "krenko-mob-boss",
)


def _resolve(query="", slug=ATRAXA):
    args = MultiDict(parse_qsl(query))
    view, warnings = pipeline.parse_view_params(slug, args)
    sel = pipeline.parse_selection_params(args)
    return pipeline.resolve(view, sel, warnings=warnings)


def _shown(r):
    so = r.slept_on()
    return so["top"] + [c for sec in so["sections"] for c in sec["cards"]]


# --------------------------------------------------------------------------
# edhrec.py: deck counts, page floor, commander slug + sample
# --------------------------------------------------------------------------


def test_cards_and_index_carry_deck_counts():
    data = edhrec_data(ATRAXA)
    cards = edhrec.cards_from_data(data)
    index = edhrec.inclusion_index_from_data(data)
    for card in cards:
        num, pot = card["edhrec_num_decks"], card["edhrec_potential_decks"]
        assert isinstance(num, int) and isinstance(pot, int) and 0 <= num <= pot
        assert abs(card["edhrec_inclusion"] - num / pot) < 1e-12
        hit = index[analysis.normalize_name(card["name"])]
        assert (hit["num_decks"], hit["potential_decks"]) == (num, pot)


def test_inclusion_floor_reads_the_type_lists():
    for slug in PANEL_SLUGS:
        assert edhrec.inclusion_floor_from_data(edhrec_data(slug)) == 0.05, slug
    assert edhrec.inclusion_floor_from_data(None) == edhrec.DEFAULT_INCLUSION_FLOOR
    page = {
        "cardlists": [
            {
                "tag": "newcards",
                "cardviews": [{"name": "A", "num_decks": 1, "potential_decks": 100}],
            },
            {
                "tag": "creatures",
                "cardviews": [
                    {"name": "B", "num_decks": 37, "potential_decks": 1000},
                    {"name": "C", "num_decks": 0, "potential_decks": 1000},
                ],
            },
        ]
    }
    assert edhrec.inclusion_floor_from_data(page) == 0.03


def test_commander_info_has_edhrec_slug_and_deck_count():
    for slug in PANEL_SLUGS:
        data = edhrec_data(slug)
        info = edhrec.commander_info_from_data(data)
        assert info["slug"] == slug
        assert info["num_decks"] == data["card"]["num_decks"] > 0
    # The page total is the largest per-card potential_decks on the page.
    data = edhrec_data(ATRAXA)
    pots = [cv["potential_decks"] for cl in data["cardlists"] for cv in cl["cardviews"]]
    assert edhrec.commander_info_from_data(data)["num_decks"] == max(pots)


def test_commander_info_slug_fallbacks():
    base = {"name": "Foo, Bar", "color_identity": ["W"]}
    info = edhrec.commander_info_from_data({"card": {**base, "url": "/commanders/x-y"}})
    assert info["slug"] == "x-y" and info["num_decks"] is None
    info = edhrec.commander_info_from_data({"card": dict(base, num_decks="bad")})
    assert info["slug"] == "foo-bar" and info["num_decks"] is None


# --------------------------------------------------------------------------
# pipeline.py: Fit against the recommended list, feature count, display fields
# --------------------------------------------------------------------------


def test_vs_rec_maths():
    ranking = pipeline.Ranking(
        [0.1, 0.5, 0.9], frozenset(), rec_scores=[0.2, 0.4, 0.4, 0.8]
    )
    assert ranking.vs_rec(0.9) == 100.0
    assert ranking.vs_rec(0.4) == 25.0  # strictly lower only
    assert ranking.vs_rec(0.0) == 0.0
    assert ranking.vs_rec(0.8, is_rec=True) == 100.0  # beats the 3 others
    assert ranking.vs_rec(0.2, is_rec=True) == 0.0
    assert pipeline.Ranking([1.0], frozenset()).vs_rec(1.0) is None
    assert pipeline.Ranking([1.0], frozenset(), [1.0]).vs_rec(1.0, is_rec=True) is None


def test_fit_vs_rec_is_the_share_of_recommended_cards_scoring_lower(
    loaded_bulk, fake_http
):
    r = _resolve("incl_cap=100")
    rec = {
        analysis.normalize_name(c["name"]): c["buzzword_score"] for c in r.edhrec_cards
    }
    assert set(rec) == set(r.pool.rec_keys)
    for card in _shown(r) + r.edhrec_cards:
        key = analysis.normalize_name(card["name"])
        others = [s for k, s in rec.items() if k != key]
        lower = sum(1 for s in others if s < card["buzzword_score"])
        assert card["fit_vs_rec"] == 100.0 * lower / len(others), card["name"]


def test_display_fields_on_every_rendered_card(loaded_bulk, fake_http):
    r = _resolve(DECK, slug=THRASIOS)
    cards = _shown(r) + r.edhrec_cards + r.deck_cards
    cards += [c for sec in r.featured for c in sec["cards"]]
    assert r.deck_cards
    for card in cards:
        assert card["fit_display"] == pipeline.FIT_DISPLAY
        assert card["fit_pool"] == len(r.pool) and 1 <= card["fit_rank"] <= len(r.pool)
        assert 0.0 <= card["fit_vs_rec"] <= 100.0
        assert card["edhrec_inclusion_floor"] == 0.05
        assert card["feature_count"] >= len(card["contrib"])
        assert len(card["contrib"]) == min(
            pipeline.CONTRIB_TOP_N, card["feature_count"]
        )
        if card["edhrec_has_data"]:
            num, pot = card["edhrec_num_decks"], card["edhrec_potential_decks"]
            assert abs(card["edhrec_inclusion"] - num / pot) < 1e-12
        else:
            assert card["edhrec_num_decks"] is None
            assert card["edhrec_potential_decks"] is None


def test_feature_count_follows_mutes(loaded_bulk, fake_http):
    base = _resolve()
    top = base.model.stats[0]["feature"]
    muted = _resolve(f"mute={top}")
    i = next(i for i, f in enumerate(base.pool.feats) if top in f)
    assert muted.card(i)["feature_count"] == base.card(i)["feature_count"] - 1
    assert top not in [f for f, _ in muted.card(i)["contrib"]]


def test_fit_vs_rec_follows_mutes_and_is_cached_with_the_ranking(
    loaded_bulk, fake_http
):
    base = _resolve()
    assert _resolve("pauper=1&price_max=0.5").ranking is base.ranking
    top = base.model.stats[0]["feature"]
    muted = _resolve(f"mute={top}")
    assert muted.ranking is _resolve(f"mute={top}&pauper=1").ranking
    changed = [
        c["name"]
        for c, m in zip(base.edhrec_cards, muted.edhrec_cards)
        if c["fit_vs_rec"] != m["fit_vs_rec"]
    ]
    assert changed


def test_same_card_same_fit_display_on_every_tab(loaded_bulk, fake_http):
    r = _resolve("incl_cap=100&n=100")
    by_name = {c["name"]: c for c in _shown(r)}
    shared = [c for c in r.edhrec_cards if c["name"] in by_name]
    assert shared
    keys = ("fit_pct", "fit_rank", "fit_pool", "fit_vs_rec", "feature_count")
    for card in shared:
        assert {k: card[k] for k in keys} == {k: by_name[card["name"]][k] for k in keys}


def test_sample_context_and_commander_key(loaded_bulk, fake_http, monkeypatch):
    r = _resolve()
    ctx = pipeline.CommanderView(r).template_context()
    assert ctx["sample"] == {
        "num_decks": 46498,
        "inclusion_floor": 0.05,
        "small": False,
    }
    assert ctx["commander_key"] == ATRAXA
    assert ctx["fit_display"] == pipeline.FIT_DISPLAY
    monkeypatch.setattr(pipeline, "SMALL_SAMPLE_DECKS", 50000)
    assert pipeline.sample_context(r)["small"] is True


def test_fit_display_default_is_vs_recommended():
    assert pipeline.FIT_DISPLAY == "vs_recommended"
    assert pipeline.FIT_DISPLAY in pipeline.FIT_DISPLAY_OPTIONS
