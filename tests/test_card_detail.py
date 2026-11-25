"""Milestone 1 WP-5: the card detail fragment and "plays like" comparables.

Pure tests run on hand-built models (type/subtype features only, so no bulk
store is needed); fixture tests use the offline sample store and fake HTTP.
Scoring defaults are being changed in parallel (WP-2b), so nothing here pins a
score value: tests assert structure and invariants (totals equal the tile's
score, ordering rules, mute handling).
"""

import html
import json
import re
from urllib.parse import parse_qsl

import pytest
from werkzeug.datastructures import MultiDict

import app as app_module
from services import analysis, bulk, card_detail, pipeline

ATRAXA = "atraxa-praetors-voice"
THRASIOS = "thrasios-triton-hero-tymna-the-weaver"
DECK = "deck=1727139"


# --------------------------------------------------------------------------
# Hand-built model helpers
# --------------------------------------------------------------------------


def make_model(weights: dict, default_inactive=frozenset(),
               config=analysis.ScoringConfig()):
    """A hand-built model; plain sum scoring unless ``config`` says otherwise."""
    stats = [
        {"feature": f, "weight": w}
        for f, w in sorted(weights.items(), key=lambda fw: -fw[1])
    ]
    return analysis.FeatureModel(
        config,
        analysis.DEFAULT_LEVEL,
        True,
        stats,
        default_inactive=frozenset(default_inactive),
    )


def ref(name, subtypes, inclusion=0.1, **extra):
    """A reference card whose only features are its subtypes (include_types)."""
    card = {
        "name": name,
        "type_line": "Creature — " + " ".join(subtypes),
        "otags": [],
        "edhrec_inclusion": inclusion,
        "oracle_id": f"id-{name}",
        "image_uri": f"https://img/{name}.jpg",
    }
    card.update(extra)
    return card


WEIGHTS = {
    "sub:A": 0.5,
    "sub:B": 0.3,
    "sub:C": 0.2,
    "sub:D": -0.4,
    "sub:E": 0.9,
}
CARD_FEATS = ("sub:A", "sub:B", "sub:C", "sub:D", "sub:E")


# --------------------------------------------------------------------------
# comparables (pure)
# --------------------------------------------------------------------------


def test_comparables_order_ties_and_exclusions():
    model = make_model(WEIGHTS)
    refs = [
        ref("Low C", ["C"], inclusion=0.5),
        ref("AB", ["A", "B"]),
        ref("AC", ["A", "C"]),
        ref("High C", ["C"], inclusion=0.9),
        ref("Only D", ["D"]),  # shares only a negative feature
        ref("Nothing", ["Z"]),  # shares nothing
        ref("Self Card", ["A", "B", "C", "E"]),  # the card itself
    ]
    out = card_detail.comparables(
        CARD_FEATS, refs, model, frozenset({"sub:E"}), n=3, exclude=["Self Card"]
    )
    assert [c["name"] for c in out] == ["AB", "AC", "High C"]
    for c in out:
        assert c["similarity"] == pytest.approx(sum(w for _, w in c["shared"]))
        assert all(w > 0 for _, w in c["shared"])
        assert [w for _, w in c["shared"]] == sorted(
            (w for _, w in c["shared"]), reverse=True
        )
        assert set(c) >= {
            "name", "oracle_id", "image_uri", "edhrec_inclusion", "in_deck",
            "similarity", "shared",
        }
    # The full list keeps the inclusion tie-break and drops non-sharers.
    full = card_detail.comparables(
        CARD_FEATS, refs, model, frozenset({"sub:E"}), n=10, exclude=["self card"]
    )
    assert [c["name"] for c in full] == ["AB", "AC", "High C", "Low C"]


def test_comparables_respect_mutes_and_default_inactive():
    model = make_model(WEIGHTS, default_inactive={"sub:E"})
    refs = [ref("E only", ["E"]), ref("A only", ["A"]), ref("B only", ["B"])]
    # inactive=None -> the model's default set: E is off, so "E only" is out.
    default = card_detail.comparables(CARD_FEATS, refs, model, None)
    assert [c["name"] for c in default] == ["A only", "B only"]
    # Allowing E (an explicit empty inactive set) brings it back, first.
    allowed = card_detail.comparables(CARD_FEATS, refs, model, frozenset())
    assert [c["name"] for c in allowed][0] == "E only"
    # Muting A removes it from the shared features (and here, the list).
    muted = card_detail.comparables(
        CARD_FEATS, refs, model, frozenset({"sub:A", "sub:E"})
    )
    assert [c["name"] for c in muted] == ["B only"]
    for c in muted:
        assert all(f != "sub:A" for f, _ in c["shared"])


def test_comparables_empty_cases():
    model = make_model(WEIGHTS)
    refs = [ref("AB", ["A", "B"])]
    assert card_detail.comparables(("sub:D",), refs, model, frozenset()) == []
    assert card_detail.comparables(("sub:Z",), refs, model, frozenset()) == []
    assert card_detail.comparables((), refs, model, frozenset()) == []
    assert card_detail.comparables(CARD_FEATS, [], model, frozenset()) == []
    assert card_detail.comparables(CARD_FEATS, refs, model, frozenset(), n=0) == []


def test_comparables_never_mutate_reference_cards():
    model = make_model(WEIGHTS)
    refs = [ref("AB", ["A", "B"], in_deck=True)]
    before = json.dumps(refs, sort_keys=True)
    out = card_detail.comparables(CARD_FEATS, refs, model, frozenset())
    assert json.dumps(refs, sort_keys=True) == before
    assert out[0]["in_deck"] is True


# --------------------------------------------------------------------------
# breakdown (pure)
# --------------------------------------------------------------------------


def test_breakdown_lists_every_weighted_feature_with_state():
    model = make_model(WEIGHTS, default_inactive={"sub:E"})
    inactive = frozenset({"sub:E", "sub:B"})
    bd = card_detail.breakdown(
        CARD_FEATS + ("sub:unweighted",), model, inactive, mute=frozenset({"sub:B"})
    )
    rows = bd["rows"]
    assert {r["feature"] for r in rows} == set(WEIGHTS)
    # Active rows first, sorted like the tile tooltip, then the switched-off ones.
    actives = [r for r in rows if r["active"]]
    assert rows[: len(actives)] == actives
    assert [r["feature"] for r in actives] == [
        f for f, _ in model.breakdown_features(CARD_FEATS, inactive)
    ]
    states = {r["feature"]: r["state"] for r in rows}
    assert states["sub:B"] == card_detail.STATE_MUTED
    assert states["sub:E"] == card_detail.STATE_DEFAULT_OFF
    assert states["sub:A"] == card_detail.STATE_ACTIVE
    assert {r["feature"]: r["sign"] for r in rows}["sub:D"] == "-"
    assert bd["total"] == pytest.approx(model.score_features(CARD_FEATS, inactive))
    assert bd["total"] == pytest.approx(sum(r["weight"] for r in actives))
    assert not bd["normalised"]
    assert (bd["active_count"], bd["inactive_count"]) == (3, 2)


def test_breakdown_under_collapse_sqrt_and_denylist(loaded_bulk):
    """Final scoring config: a collapsed group is one row (its other members
    named, never listed as off), a denied tag shows its own category, and the
    derivation of the total is stated (the rows do not sum to it)."""
    from services import tag_policy

    slug, rule = sorted(tag_policy.denied_tags().items())[0]
    denied = f"otag:{slug}"
    config = analysis.ScoringConfig(
        apply_denylist=True, collapse_identical=True, length_norm="sqrt"
    )
    stats = [
        {"feature": "sub:A", "weight": 0.5, "members": ["sub:A", "sub:A2"]},
        {"feature": denied, "weight": 0.4, "members": [denied]},
        {"feature": "sub:B", "weight": 0.3, "members": ["sub:B"]},
    ]
    model = analysis.FeatureModel(
        config, analysis.DEFAULT_LEVEL, True, stats,
        default_inactive=frozenset({denied}),
    )
    feats = ("sub:A", "sub:A2", "sub:B", denied)
    bd = card_detail.breakdown(feats, model, model.default_inactive)
    rows = {r["feature"]: r for r in bd["rows"]}
    assert list(rows) == ["sub:A", "sub:B", denied]  # no row for sub:A2
    assert rows["sub:A"]["also"] == ["A2"] and rows["sub:B"]["also"] == []
    assert rows[denied]["state"] == card_detail.STATE_DEFAULT_OFF
    assert rows[denied]["deny_category"] == rule.category
    assert rows[denied]["deny_reason"] == rule.reason
    assert bd["total"] == pytest.approx(0.8 / 2 ** 0.5)
    assert bd["active_sum"] == pytest.approx(0.8)
    assert bd["normalised"] and bd["norm"] == "sqrt"
    assert (bd["active_count"], bd["inactive_count"]) == (2, 1)
    # Muting one member leaves the group counted through the other: that
    # member is not reported as switched off (re-enabling it adds nothing).
    muted = card_detail.breakdown(
        feats, model, model.default_inactive | {"sub:A"}, mute=frozenset({"sub:A"})
    )
    names = [r["feature"] for r in muted["rows"]]
    assert "sub:A" not in names and "sub:A2" in names
    assert muted["total"] == pytest.approx(bd["total"])


def test_detail_fragment_states_how_a_normalised_total_is_derived():
    bd = {"total": 0.566, "active_sum": 0.8, "normalised": True, "norm": "sqrt",
          "active_count": 2, "inactive_count": 0, "rows": []}
    with app_module.app.test_request_context():
        tpl = app_module.app.jinja_env.get_template("_card_detail.html")
        text = tpl.render(
            error="", ms=1, breakdown=bd, card={
                "name": "X", "oracle_id": "x", "buzzword_score": 0.566,
                "fit_pct": 99.5, "fit_rank": 3, "price_usd": None,
                "rarity": "common", "edhrec_inclusion": 0.0,
            },
            images={"front": ""}, faces=[],
            links={"scryfall": "", "edhrec_commander": "x"},
            pool_size=100, plays_like=[], unweighted=[], sample=None,
        )
    assert "÷ √2" in text and "do not add up" in text
    assert "Not on EDHRec page" in text and "0.0%" not in text
    assert "Score:" not in text


def test_breakdown_of_a_card_without_weighted_features():
    bd = card_detail.breakdown(("sub:Z",), make_model(WEIGHTS), frozenset())
    assert bd["rows"] == [] and bd["total"] == 0


# --------------------------------------------------------------------------
# faces, images, links (pure)
# --------------------------------------------------------------------------


def test_faces_split_dfc_and_single():
    split = card_detail.faces({
        "name": "Fire // Ice",
        "mana_cost": "{1}{R} // {1}{U}",
        "type_line": "Instant // Instant",
        "oracle_text": "Fire deals 2 damage.\n//\nTap up to two.",
    })
    assert [f["name"] for f in split] == ["Fire", "Ice"]
    assert [f["mana_symbols"] for f in split] == [["1", "R"], ["1", "U"]]
    assert split[1]["oracle_text"] == "Tap up to two."
    dfc = card_detail.faces({
        "name": "Delver of Secrets // Insectile Aberration",
        "mana_cost": "{U} // ",
        "type_line": "Creature — Human Wizard // Creature — Human Insect",
        "oracle_text": "Look at the top card.\nReveal it.\n//\nFlying",
    })
    assert len(dfc) == 2 and dfc[1]["mana_symbols"] == []
    assert dfc[0]["oracle_text"] == "Look at the top card.\nReveal it."
    single = card_detail.faces({
        "name": "Sol Ring", "mana_cost": "{1}", "type_line": "Artifact",
        "oracle_text": "{T}: Add {C}{C}.",
    })
    assert len(single) == 1 and single[0]["name"] == "Sol Ring"
    land = card_detail.faces({"name": "Wasteland", "mana_cost": "",
                              "type_line": "Land", "oracle_text": "x"})
    assert land[0]["mana_symbols"] == []


def test_images_back_face_only_for_two_sided_layouts():
    front = "https://cards.scryfall.io/normal/front/a/b/ab.jpg?1"
    dfc = card_detail.images({"image_uri": front, "layout": "transform"})
    assert dfc["back"] == "https://cards.scryfall.io/normal/back/a/b/ab.jpg?1"
    assert card_detail.images({"image_uri": front, "layout": "modal_dfc"})["back"]
    for layout in ("normal", "split", "adventure", "flip"):
        assert card_detail.images({"image_uri": front, "layout": layout})["back"] == ""
    assert card_detail.images({"image_uri": front, "layout": "meld"})["back_note"]


def test_links_and_mana_symbols():
    assert card_detail.edhrec_card_url("K'rrik, Son of Yawgmoth") == (
        "https://edhrec.com/cards/krrik-son-of-yawgmoth"
    )
    assert card_detail.edhrec_card_url(
        "Delver of Secrets // Insectile Aberration", "transform"
    ).endswith("/cards/delver-of-secrets")
    assert card_detail.edhrec_card_url("Fire // Ice", "split").endswith("/fire-ice")
    assert card_detail.edhrec_commander_url(ATRAXA, "infect").endswith(
        "/commanders/atraxa-praetors-voice/infect"
    )
    assert card_detail.edhrec_commander_url(ATRAXA, "../x").endswith(
        "/commanders/atraxa-praetors-voice"
    )
    assert card_detail.mana_symbols("{2}{G/U}{W/P}") == ["2", "G/U", "W/P"]
    assert card_detail.plain_description(
        "See [sweeper](sweeper) and [multi removal](/tags/card/multi-removal)."
    ) == "See sweeper and multi removal."
    assert not card_detail.is_plausible_oracle_id("../../etc")
    assert card_detail.is_plausible_oracle_id("cbe3a4e7-5dbe-4f58-8ee6-a1762b65acfd")


# --------------------------------------------------------------------------
# build_detail on the fixture store
# --------------------------------------------------------------------------


def _resolve(query="", slug=ATRAXA):
    args = MultiDict(parse_qsl(query))
    view, _ = pipeline.parse_view_params(slug, args)
    sel = pipeline.parse_selection_params(args)
    return pipeline.resolve(view, sel)


def _top_pick(resolved) -> dict:
    return resolved.slept_on()["top"][0]


def test_build_detail_matches_the_tile(loaded_bulk, fake_http):
    resolved = _resolve()
    tile = _top_pick(resolved)
    detail = card_detail.build_detail(resolved, tile["oracle_id"])
    card = detail["card"]
    assert card["buzzword_score"] == pytest.approx(tile["buzzword_score"])
    assert detail["breakdown"]["total"] == pytest.approx(tile["buzzword_score"])
    assert (card["fit_pct"], card["fit_rank"]) == (tile["fit_pct"], tile["fit_rank"])
    assert card["contrib"] == tile["contrib"]
    active = [r for r in detail["breakdown"]["rows"] if r["active"]]
    assert [[r["feature"], r["weight"]] for r in active[: len(tile["contrib"])]] == (
        tile["contrib"]
    )
    assert detail["pool_size"] == len(resolved.ranking)
    assert detail["links"]["scryfall"].startswith("https://scryfall.com/")
    assert detail["links"]["edhrec_card"].startswith("https://edhrec.com/cards/")
    assert detail["faces"] and detail["faces"][0]["oracle_text"]
    # Comparables: EDHRec recommendations only, never the card itself.
    rec_names = {c["name"] for c in resolved.edhrec_cards}
    assert 0 < len(detail["plays_like"]) <= card_detail.COMPARABLES_N
    for c in detail["plays_like"]:
        assert c["name"] in rec_names and c["name"] != card["name"]
        assert c["shared"] and c["similarity"] > 0
    sims = [c["similarity"] for c in detail["plays_like"]]
    assert sims == sorted(sims, reverse=True)


def test_build_detail_for_every_tab(loaded_bulk, fake_http):
    resolved = _resolve(DECK, slug=THRASIOS)
    for card in (
        _top_pick(resolved),
        resolved.edhrec_cards[0],
        next(c for c in resolved.deck_cards if c.get("oracle_id")),
    ):
        detail = card_detail.build_detail(resolved, card["oracle_id"])
        assert detail is not None, card["name"]
        assert detail["breakdown"]["total"] == pytest.approx(card["buzzword_score"])
        assert detail["card"]["fit_rank"] == card["fit_rank"]
        assert detail["card"]["in_deck"] == bool(card.get("in_deck"))
    # An EDHRec recommendation is flagged and never its own comparable.
    first = resolved.edhrec_cards[0]
    detail = card_detail.build_detail(resolved, first["oracle_id"])
    assert detail["card"]["in_edhrec"]
    assert first["name"] not in {c["name"] for c in detail["plays_like"]}


def test_build_detail_follows_mutes(loaded_bulk, fake_http):
    base = _resolve()
    tile = _top_pick(base)
    top_feature = tile["contrib"][0][0]
    muted = _resolve("mute=" + top_feature)
    detail = card_detail.build_detail(muted, tile["oracle_id"])
    rows = {r["feature"]: r for r in detail["breakdown"]["rows"]}
    assert rows[top_feature]["state"] == card_detail.STATE_MUTED
    assert not rows[top_feature]["active"]
    expected = muted.model.score_features(
        tuple(rows), muted.inactive
    )
    assert detail["breakdown"]["total"] == pytest.approx(expected)
    assert detail["breakdown"]["total"] < tile["buzzword_score"]
    for c in detail["plays_like"]:
        assert top_feature not in {f for f, _ in c["shared"]}


def test_build_detail_unknown_card(loaded_bulk, fake_http):
    resolved = _resolve()
    missing = "00000000-0000-0000-0000-000000000000"
    assert card_detail.build_detail(resolved, missing) is None
    assert card_detail.build_detail(resolved, "not an id") is None
    assert card_detail.build_detail(resolved, "") is None


def test_build_detail_dfc_has_both_faces(loaded_bulk, fake_http):
    resolved = _resolve()
    rec = next(
        r for r in bulk._store.cards
        if r["layout"] in card_detail.BACK_FACE_LAYOUTS and r["oracle_id"]
        and "\n//\n" in r["oracle_text"]
    )
    detail = card_detail.build_detail(resolved, rec["oracle_id"])
    assert len(detail["faces"]) == 2
    assert detail["images"]["back"] and "/back/" in detail["images"]["back"]


# --------------------------------------------------------------------------
# Route
# --------------------------------------------------------------------------


@pytest.fixture
def client(loaded_bulk, fake_http):
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as c:
        yield c


_TILE_RE = re.compile(
    r'<div class="card-item"[^>]*?data-oracle-id="([^"]+)"[^>]*?data-score="([^"]*)"'
    r"[^>]*?data-contrib='([^']*)'",
    re.S,
)
_ROW_RE = re.compile(
    r'<tr class="cd-row[^"]*" data-feature="([^"]+)" data-weight="([^"]+)" '
    r'data-state="([^"]+)"'
)


def _tiles(client, url) -> list[tuple[str, float, list]]:
    text = client.get(url).get_data(as_text=True)
    return [
        (oid, float(score), json.loads(html.unescape(contrib)))
        for oid, score, contrib in _TILE_RE.findall(text)
    ]


def _detail(client, url):
    resp = client.get(url)
    return resp, resp.get_data(as_text=True)


def _total(text) -> float:
    return float(re.search(r'data-total="([^"]+)"', text).group(1))


def test_route_renders_every_section(client):
    oid, score, contrib = _tiles(client, f"/commander/{ATRAXA}/panel/slept-on")[0]
    resp, text = _detail(client, f"/commander/{ATRAXA}/card/{oid}")
    assert resp.status_code == 200
    assert resp.headers["Cache-Control"] == "no-store"
    for marker in (
        'id="cd-title"', "cd-faces", "cd-text", "stat-fit", "stat-inclusion",
        "stat-price", "cd-breakdown", "cd-plays-like", "js-cd-copy",
        "js-cd-shortlist",
        'href="https://scryfall.com/',
        'href="https://edhrec.com/cards/',
        'href="https://edhrec.com/commanders/atraxa-praetors-voice"',
    ):
        assert marker in text, marker
    assert text.count('target="_blank" rel="noopener"') == 3
    assert _total(text) == pytest.approx(score)
    rows = _ROW_RE.findall(text)
    assert [[f, pytest.approx(float(w))] for f, w, _ in rows[: len(contrib)]] == contrib
    assert re.search(r'data-ms="\d+"', text)


def test_route_from_edhrec_and_deck_tabs(client):
    for panel in ("edhrec", "deck"):
        url = f"/commander/{THRASIOS}/panel/{panel}?{DECK}"
        for oid, score, _ in _tiles(client, url)[:3]:
            resp, text = _detail(client, f"/commander/{THRASIOS}/card/{oid}?{DECK}")
            assert resp.status_code == 200, (panel, oid)
            assert _total(text) == pytest.approx(score)
            if panel == "deck":
                assert 'data-in-deck="1"' in text and "In your deck" in text


def test_route_honours_mutes(client):
    oid, score, contrib = _tiles(client, f"/commander/{ATRAXA}/panel/slept-on")[0]
    feature = contrib[0][0]
    muted_tiles = _tiles(client, f"/commander/{ATRAXA}/panel/edhrec?mute={feature}")
    resp, text = _detail(client, f"/commander/{ATRAXA}/card/{oid}?mute={feature}")
    assert resp.status_code == 200
    states = {f: s for f, _, s in _ROW_RE.findall(text)}
    assert states[feature] == card_detail.STATE_MUTED
    assert _total(text) < score
    # A muted detail's total equals the muted tile wherever the card is shown.
    by_id = {t[0]: t[1] for t in muted_tiles}
    if oid in by_id:
        assert _total(text) == pytest.approx(by_id[oid])
    # Unknown mute ids are ignored.
    _, plain = _detail(client, f"/commander/{ATRAXA}/card/{oid}?mute=otag:no-such-tag")
    assert _total(plain) == pytest.approx(score)


@pytest.mark.parametrize(
    "url",
    [
        f"/commander/{ATRAXA}/card/00000000-0000-0000-0000-000000000000",
        f"/commander/{ATRAXA}/card/not-a-card",
        "/commander/no-such-commander/card/cbe3a4e7-5dbe-4f58-8ee6-a1762b65acfd",
    ],
)
def test_route_404_is_a_small_error_fragment(client, url):
    resp, text = _detail(client, url)
    assert resp.status_code == 404
    assert 'data-error="' in text and "cd-fragment-error" in text
    assert "<html" not in text.lower()


def test_route_clamps_invalid_parameters(client):
    oid, score, _ = _tiles(client, f"/commander/{ATRAXA}/panel/slept-on")[0]
    bad = (
        "level=Bogus&include_types=maybe&deck=abc&budget=nope&tag=..%2F&bracket=%3C"
        "&n=-5&price_max=nan&pauper=2&incl_cap=999&mute=" + ",".join(["x"] * 500)
    )
    resp, text = _detail(client, f"/commander/{ATRAXA}/card/{oid}?{bad}")
    assert resp.status_code == 200
    assert _total(text) == pytest.approx(score)


def test_route_shows_rules_text_for_a_dfc(client, loaded_bulk):
    resp = client.get(f"/commander/{ATRAXA}/panel/slept-on")
    assert resp.status_code == 200
    rec = next(
        r for r in loaded_bulk.cards
        if r["layout"] in card_detail.BACK_FACE_LAYOUTS and r["oracle_id"]
        and "\n//\n" in r["oracle_text"]
    )
    resp, text = _detail(client, f"/commander/{ATRAXA}/card/{rec['oracle_id']}")
    assert resp.status_code == 200
    front_text, back_text = rec["oracle_text"].split("\n//\n", 1)
    unescaped = html.unescape(text)
    assert front_text.splitlines()[0] in unescaped
    assert back_text.splitlines()[0] in unescaped
    assert text.count('class="cd-face"') == 2
    assert 'data-face="back"' in text and "js-cd-flip" in text
