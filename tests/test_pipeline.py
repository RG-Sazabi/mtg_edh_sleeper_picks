"""Milestone 1 WP-1: payload caches, the commander-view pipeline and its parity
with the pre-WP-1 route."""

import copy
import gzip
import json
from pathlib import Path
from urllib.parse import parse_qsl

import pytest
from werkzeug.datastructures import MultiDict

import app as app_module
from services import analysis, archidekt, edhrec, pipeline
from tests.helpers import edhrec_data, score_page, slept_on_grids

ATRAXA_URL = "https://json.edhrec.com/pages/commanders/atraxa-praetors-voice.json"
DECK_URL = "https://archidekt.com/api/decks/1727139/"


# --------------------------------------------------------------------------
# EDHRec / Archidekt payload caches
# --------------------------------------------------------------------------


def test_edhrec_page_is_fetched_once_and_served_as_a_copy(fake_http):
    first, err = edhrec.fetch_commander_scope("atraxa-praetors-voice")
    assert err is None
    second, _ = edhrec.fetch_commander_scope("atraxa-praetors-voice")
    assert fake_http.edhrec_calls() == [ATRAXA_URL]
    # Distinct shallow copies of one cached payload, same fetch stamp.
    assert first is not second
    assert first["cardlists"] is second["cardlists"]
    assert first["fetched_at"] == second["fetched_at"]
    assert edhrec.served_scope(first) == ("", "")
    # Mutating a served copy's top level never reaches the cache.
    first["served_scope"] = {"theme": "x", "budget": ""}
    first["card"] = None
    third, _ = edhrec.fetch_commander_scope("atraxa-praetors-voice")
    assert third["card"] is not None and edhrec.served_scope(third) == ("", "")


def test_cached_payload_has_no_request_fields(fake_http):
    edhrec.fetch_commander_scope("atraxa-praetors-voice")
    cached, _, _ = edhrec._page_cache.get(ATRAXA_URL)
    assert "served_scope" not in cached and "fetched_at" not in cached


def test_refresh_refetches_and_restamps(fake_http, monkeypatch):
    clock = iter([100.0, 200.0])
    monkeypatch.setattr(edhrec.time, "time", lambda: next(clock))
    first, _ = edhrec.fetch_commander_scope("atraxa-praetors-voice")
    again, _ = edhrec.fetch_commander_scope("atraxa-praetors-voice", refresh=True)
    assert fake_http.edhrec_calls() == [ATRAXA_URL, ATRAXA_URL]
    assert (first["fetched_at"], again["fetched_at"]) == (100.0, 200.0)


def test_not_found_is_cached_briefly_network_errors_never(fake_http, monkeypatch):
    assert edhrec.fetch_commander_scope("nope-xyz") == (None, edhrec.FETCH_NOT_FOUND)
    assert edhrec.fetch_commander_scope("nope-xyz") == (None, edhrec.FETCH_NOT_FOUND)
    assert len(fake_http.edhrec_calls()) == 1
    url = "https://json.edhrec.com/pages/commanders/nope-xyz.json"
    assert edhrec._entry_ttl(edhrec._page_cache.get(url)) == 600

    fake_http.fail_hosts.add("edhrec.com")
    for _ in range(2):
        assert edhrec.fetch_commander_scope("the-ur-dragon") == (
            None,
            edhrec.FETCH_NETWORK,
        )
    assert len(fake_http.edhrec_calls()) == 3
    # The failure was not cached: once the network is back the page loads.
    fake_http.fail_hosts.clear()
    data, err = edhrec.fetch_commander_scope("the-ur-dragon")
    assert err is None and data["card"]["name"] == "The Ur-Dragon"


def test_page_ttl_is_twelve_hours():
    assert edhrec._entry_ttl(({}, None, 0.0)) == 12 * 60 * 60
    assert edhrec._entry_ttl((None, edhrec.FETCH_NETWORK, 0.0)) <= 0


def test_scope_fallback_attempts_are_cached_too(fake_http):
    edhrec.fetch_commander_scope("the-ur-dragon", tag="dragons", budget="budget")
    n = len(fake_http.edhrec_calls())
    data, _ = edhrec.fetch_commander_scope(
        "the-ur-dragon", tag="dragons", budget="budget"
    )
    assert len(fake_http.edhrec_calls()) == n
    assert edhrec.served_scope(data) == ("", "")


def test_deck_is_cached_and_copied(fake_http):
    deck = archidekt.get_deck("1727139")
    deck["card_names"].clear()
    again = archidekt.get_deck("1727139")
    assert len(again["card_names"]) == 100
    assert fake_http.calls.count(DECK_URL) == 1
    archidekt.get_deck("1727139", refresh=True)
    assert fake_http.calls.count(DECK_URL) == 2


def test_failed_deck_is_not_cached(fake_http):
    fake_http.fail_hosts.add("archidekt.com")
    assert archidekt.get_deck("1727139") is None
    fake_http.fail_hosts.clear()
    assert archidekt.get_deck("1727139") is not None
    assert fake_http.calls.count(DECK_URL) == 2


def test_parsers_do_not_mutate_the_cached_payload(fake_http, loaded_bulk):
    data, _ = edhrec.fetch_commander_scope("atraxa-praetors-voice")
    cached, _, _ = edhrec._page_cache.get(ATRAXA_URL)
    before = copy.deepcopy(cached)
    cards = edhrec.cards_from_data(data)
    for c in cards:
        c["forced_inclusion"] = 1.0
        c["type_line"] = "Creature"
    edhrec.assign_type_categories(cards, data)
    for sec in edhrec.featured_sections_from_data(data):
        for c in sec["cards"]:
            c["buzzword_score"] = 9.0
    edhrec.inclusion_index_from_data(data)
    assert cached == before


# --------------------------------------------------------------------------
# Parity with the pre-WP-1 route (snapshots recorded before any WP-1 change)
# --------------------------------------------------------------------------

SNAPSHOTS = Path(__file__).parent / "snapshots"
PARITY_CASES = {
    "atraxa": "/commander/atraxa-praetors-voice",
    "thrasios_tymna": "/commander/thrasios-triton-hero-tymna-the-weaver",
    "thrasios_tymna_deck": (
        "/commander/thrasios-triton-hero-tymna-the-weaver?deck=1727139"
    ),
}
# Fields WP-1 adds to every rendered card dict (absent from the snapshots).
NEW_CARD_FIELDS = {
    "edhrec_has_data",
    "price_unknown",
    "fit_pct",
    "fit_rank",
    "contrib",
    "sections",
}


def _jsonable(value):
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _assert_superset(new, old, path="ctx"):
    """``new`` equals ``old`` on every key ``old`` has (recursively); extra
    keys in ``new`` are allowed (WP-1's additive fields and context keys)."""
    if isinstance(old, dict):
        assert isinstance(new, dict), path
        missing = set(old) - set(new)
        assert not missing, f"{path}: missing keys {sorted(missing)}"
        for k in old:
            _assert_superset(new[k], old[k], f"{path}.{k}")
    elif isinstance(old, list):
        assert isinstance(new, list), path
        assert len(new) == len(old), f"{path}: {len(new)} items, expected {len(old)}"
        for i, (n, o) in enumerate(zip(new, old)):
            _assert_superset(n, o, f"{path}[{i}]")
    else:
        assert new == old, f"{path}: {new!r} != {old!r}"


def capture_context(url, monkeypatch):
    captured = {}
    real = app_module.render_template

    def spy(template, **ctx):
        if template == "commander.html":
            captured.update(ctx)
        return real(template, **ctx)

    monkeypatch.setattr(app_module, "render_template", spy)
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as c:
        resp = c.get(url)
    assert resp.status_code == 200
    return captured


# Context keys and the card field WP-3 deleted with the legacy client filters.
LEGACY_KEYS = ("overall_pool", "top_overall_n", "type_sections", "feature_weights")


def _strip_features(value):
    if isinstance(value, dict):
        return {k: _strip_features(v) for k, v in value.items() if k != "features"}
    if isinstance(value, list):
        return [_strip_features(v) for v in value]
    return value


@pytest.mark.parametrize("name", sorted(PARITY_CASES))
def test_page_context_matches_pre_wp1_route(name, loaded_bulk, fake_http, monkeypatch):
    with gzip.open(SNAPSHOTS / f"route_context_{name}.json.gz", "rt") as fh:
        old = json.load(fh)
    new = _jsonable(capture_context(PARITY_CASES[name], monkeypatch))
    legacy = {k: old.pop(k) for k in LEGACY_KEYS}
    _assert_superset(new, _strip_features(old))
    for key in LEGACY_KEYS:
        assert key not in new
    # The server-selected Top 10 is the pre-WP-1 score order filtered by the
    # default selection (inclusion cap 10%, cards in the linked deck hidden).
    expected = [
        c["name"]
        for c in legacy["overall_pool"]
        if c["edhrec_inclusion"] <= 0.10 and not c.get("in_deck")
    ][:10]
    assert [c["name"] for c in new["slept_on"]["top"]] == expected
    # The additive fields are on every rendered card; `features` is gone.
    cards = new["slept_on"]["top"] + new["edhrec_cards"] + new["deck_cards"]
    cards += [c for sec in new["slept_on"]["sections"] for c in sec["cards"]]
    cards += [c for sec in new["featured"] for c in sec["cards"]]
    assert all("features" not in c for c in cards)
    for card in cards:
        assert NEW_CARD_FIELDS <= set(card), card["name"]


def test_page_context_gains_selection_keys(loaded_bulk, fake_http, monkeypatch):
    ctx = capture_context(
        "/commander/atraxa-praetors-voice?pauper=1&n=5&price_max=2", monkeypatch
    )
    assert ctx["view_query"] == "level=Balanced"
    assert ctx["selection"]["pauper"] is True and ctx["selection"]["n"] == 5
    so = ctx["slept_on"]
    assert set(so) == {"top", "top_n", "sections", "pool_size", "qualifying"}
    assert so["top_n"] == 10 and len(so["top"]) == min(10, so["qualifying"])
    for sec in so["sections"]:
        assert 0 < len(sec["cards"]) <= 5
        assert set(sec) == {"label", "type", "cards", "qualifying"}
        for card in sec["cards"]:
            assert card["ever_common"]
            assert card["price_usd"] is None or card["price_usd"] <= 2
    for key in LEGACY_KEYS:
        assert key not in ctx


# --------------------------------------------------------------------------
# Pipeline behaviour on the fixture store
# --------------------------------------------------------------------------


def _resolve(query="", slug="atraxa-praetors-voice"):
    args = MultiDict(parse_qsl(query))
    view, warnings = pipeline.parse_view_params(slug, args)
    sel = pipeline.parse_selection_params(args)
    return pipeline.resolve(view, sel, warnings=warnings)


def test_pool_is_cached_and_shared_by_display_scopes(loaded_bulk, fake_http):
    first = _resolve()
    again = _resolve()
    assert again.pool is first.pool
    assert len(fake_http.edhrec_calls()) == 1
    # Budget re-scopes the display only: same scores, same pool object.
    budget = _resolve("budget=budget", slug="the-ur-dragon")
    base = _resolve(slug="the-ur-dragon")
    assert budget.pool is base.pool
    # Level re-scores: a different pool.
    assert _resolve("level=Fine").pool is not first.pool


def test_deck_fingerprint_keys_the_pool(loaded_bulk, fake_http):
    slug = "thrasios-triton-hero-tymna-the-weaver"
    plain = _resolve(slug=slug)
    deck = _resolve("deck=1727139", slug=slug)
    assert deck.pool is not plain.pool
    assert deck.pool.key.deck_fingerprint and not plain.pool.key.deck_fingerprint
    assert pipeline.deck_fingerprint(["B", "a // x", "A"]) == (
        pipeline.deck_fingerprint(["a", "b"])
    )
    assert pipeline.deck_fingerprint([]) == ""


def test_refresh_rebuilds_the_pool(loaded_bulk, fake_http, monkeypatch):
    clock = iter([100.0, 200.0])
    monkeypatch.setattr(edhrec.time, "time", lambda: next(clock))
    view, _ = pipeline.parse_view_params("atraxa-praetors-voice", {})
    sel = pipeline.SelectionParams()
    first = pipeline.resolve(view, sel)
    second = pipeline.resolve(view, sel, refresh=True)
    assert len(fake_http.edhrec_calls()) == 2
    assert second.pool is not first.pool
    assert second.pool.key.scoring_fetched_at == 200.0


def test_cached_payload_unchanged_by_a_deck_request(loaded_bulk, fake_http):
    slug = "thrasios-triton-hero-tymna-the-weaver"
    plain = _resolve(slug=slug)
    url = f"https://json.edhrec.com/pages/commanders/{slug}.json"
    cached, _, _ = edhrec._page_cache.get(url)
    before = copy.deepcopy(cached)
    deck_view = _resolve("deck=1727139", slug=slug)
    assert any("forced_inclusion" in c for c in deck_view.edhrec_cards)
    assert edhrec._page_cache.get(url)[0] is cached
    assert cached == before
    # The next plain request sees no forced inclusion and scores as before.
    again = _resolve(slug=slug)
    assert not any("forced_inclusion" in c for c in again.edhrec_cards)
    assert [c["buzzword_score"] for c in again.edhrec_cards] == [
        c["buzzword_score"] for c in plain.edhrec_cards
    ]
    assert len(fake_http.edhrec_calls()) == 1


def test_mutes_rerank_from_cache_and_never_return_non_positive(loaded_bulk, fake_http):
    base = _resolve()
    top_feature = base.model.stats[0]["feature"]
    muted = _resolve(f"mute={top_feature},not-a-feature")
    assert muted.inactive == frozenset({top_feature})
    assert muted.pool is base.pool
    assert muted.ranking is not base.ranking
    assert _resolve(f"mute={top_feature}").ranking is muted.ranking  # cached
    assert _resolve("mute=not-a-feature").ranking is base.ranking  # ignored
    so = muted.slept_on()
    shown = so["top"] + [c for s in so["sections"] for c in s["cards"]]
    assert shown
    for card in shown:
        assert card["buzzword_score"] > 0
        assert top_feature not in [f for f, _ in card["contrib"]]
    assert muted.ranking.order != base.ranking.order
    # Muting the best card's own contributors pushes it down the Top 10.
    best = base.card(base.ranking.order[0])
    feats = ",".join(f for f, _ in best["contrib"][:3])
    demoted = _resolve(f"mute={feats}").slept_on()["top"]
    assert demoted[0]["name"] != best["name"]


def test_rescored_ranking_equals_full_recompute(loaded_bulk, fake_http):
    base = _resolve()
    feats = [s["feature"] for s in base.model.stats[:3]]
    muted = _resolve("mute=" + ",".join(feats))
    inactive = frozenset(feats)
    expected = [base.model.score_features(f, inactive) for f in base.pool.feats]
    assert list(muted.ranking.scores) == expected


def test_default_scores_equal_legacy_scoring(loaded_bulk, fake_http):
    _, _, legacy = score_page(edhrec_data("atraxa-praetors-voice"))
    r = _resolve()
    order = [i for i in r.ranking.order if r.ranking.scores[i] > 0]
    got = [(r.pool.candidates[i].ref["name"], r.ranking.scores[i]) for i in order]
    assert got == [(c["name"], c["buzzword_score"]) for c in legacy]


def test_fit_maths():
    ranking = pipeline.Ranking([0.5, 0.1, 0.5, -0.2, 0.9], frozenset())
    assert list(ranking.order) == [4, 0, 2, 1, 3]  # ties keep pool order
    assert ranking.fit_of(0.9) == (90.0, 1)
    assert ranking.fit_of(0.5) == (60.0, 2)  # 2 lower + half of 2 ties; shared rank
    assert ranking.fit_of(-0.2) == (10.0, 5)
    assert ranking.fit_of(2.0) == (100.0, 1)  # above everything, not in the pool
    assert ranking.fit_of(-9.0) == (0.0, 6)
    assert ranking.fit_of(0.3) == (40.0, 4)
    assert pipeline.Ranking([], frozenset()).fit_of(1.0) == (0.0, 1)
    assert pipeline.Ranking([0.0] * 4, frozenset()).fit_of(0.0) == (50.0, 1)


def test_same_card_same_fit_on_every_tab(loaded_bulk, fake_http):
    r = _resolve("incl_cap=100&n=100")
    so = r.slept_on()
    pool_cards = so["top"] + [c for sec in so["sections"] for c in sec["cards"]]
    by_name = {c["name"]: c for c in pool_cards}
    shared = [c for c in r.edhrec_cards if c["name"] in by_name]
    assert shared, "fixture should surface low-inclusion EDHRec cards in Slept On"
    for card in shared:
        other = by_name[card["name"]]
        assert card["buzzword_score"] == other["buzzword_score"]
        assert (card["fit_pct"], card["fit_rank"]) == (
            other["fit_pct"],
            other["fit_rank"],
        )
    best = r.card(r.ranking.order[0])
    assert best["fit_rank"] == 1 and best["fit_pct"] > 99


def test_fit_follows_mutes_but_not_filters(loaded_bulk, fake_http):
    base = _resolve()
    filtered = _resolve("pauper=1&price_max=0.5&incl_cap=0")
    assert filtered.ranking is base.ranking
    top = base.model.stats[0]["feature"]
    muted = _resolve(f"mute={top}")
    i = next(i for i, f in enumerate(base.pool.feats) if top in f)
    assert base.card(i)["fit_pct"] != muted.card(i)["fit_pct"]


def test_card_flags(loaded_bulk, fake_http):
    r = _resolve()
    page = edhrec_data("atraxa-praetors-voice")
    on_page = set(edhrec.inclusion_index_from_data(page))
    so = r.slept_on()
    shown = so["top"] + [c for s in so["sections"] for c in s["cards"]]
    for card in shown:
        has_data = analysis.normalize_name(card["name"]) in on_page
        assert card["edhrec_has_data"] is has_data
        assert card["price_unknown"] is (card["price_usd"] is None)
        assert len(card["contrib"]) <= pipeline.CONTRIB_TOP_N
        assert tuple(card["sections"]) == analysis.sections_for(card)
        if has_data:  # the default inclusion cap holds on cards with data
            assert card["edhrec_inclusion"] <= 0.10
    for card in r.edhrec_cards:
        assert card["edhrec_has_data"] is True


def test_page_has_no_legacy_keys_and_renders_the_server_selection(
    loaded_bulk, fake_http, monkeypatch
):
    assert not hasattr(pipeline, "LEGACY_CLIENT_FILTERS")
    assert not hasattr(pipeline.Resolved, "legacy_pools")
    ctx = capture_context("/commander/atraxa-praetors-voice?n=7", monkeypatch)
    for key in LEGACY_KEYS:
        assert key not in ctx
    with app_module.app.test_client() as c:
        page = c.get("/commander/atraxa-praetors-voice?n=7").get_data(as_text=True)
    grids = slept_on_grids(page)
    assert len(grids[0][1]) == 10
    assert all(0 < len(names) <= 7 for _, names in grids[1:])
    assert 'id="feature-weights"' not in page


@pytest.mark.parametrize(
    "query,expected",
    [
        ("", pipeline.SelectionParams()),
        ("n=0", pipeline.SelectionParams(n=1)),
        ("n=101", pipeline.SelectionParams(n=100)),
        ("n=abc", pipeline.SelectionParams()),
        ("n=7.9", pipeline.SelectionParams(n=7)),
        ("n=1e400", pipeline.SelectionParams()),
        ("n=nan", pipeline.SelectionParams()),
        ("price_max=", pipeline.SelectionParams()),
        ("price_max=-3", pipeline.SelectionParams(price_max=0.0)),
        ("price_max=1.25", pipeline.SelectionParams(price_max=1.25)),
        ("price_max=inf", pipeline.SelectionParams()),
        ("price_max=x", pipeline.SelectionParams()),
        ("pauper=1", pipeline.SelectionParams(pauper=True)),
        ("pauper=maybe", pipeline.SelectionParams()),
        ("incl_cap=0", pipeline.SelectionParams(incl_cap=0.0)),
        ("incl_cap=250", pipeline.SelectionParams(incl_cap=1.0)),
        ("incl_cap=-5", pipeline.SelectionParams(incl_cap=0.0)),
        ("hide_in_deck=0", pipeline.SelectionParams(hide_in_deck=False)),
        ("mute=a,,b, a ", pipeline.SelectionParams(mute=frozenset({"a", "b"}))),
        ("allow=x", pipeline.SelectionParams(allow=frozenset({"x"}))),
    ],
)
def test_parse_selection_params_clamps(query, expected):
    assert pipeline.parse_selection_params(MultiDict(parse_qsl(query))) == expected


def test_parse_selection_params_caps_id_lists_and_reads_prefs():
    many = ",".join(f"otag:t{i}" for i in range(500)) + "," + "x" * 500
    sel = pipeline.parse_selection_params({"mute": many})
    assert len(sel.mute) == pipeline.MAX_FEATURE_IDS
    prefs = {"n": "20", "pauper": "1", "mute": "otag:ramp"}
    sel = pipeline.parse_selection_params({"n": "30"}, prefs)
    assert (sel.n, sel.pauper, sel.mute) == (30, True, frozenset())


def test_view_query_is_canonical():
    view, _ = pipeline.parse_view_params(
        "x",
        {"deck": "12", "include_types": "true", "level": "Fine", "tag": "dragons"},
    )
    assert view.query() == "tag=dragons&level=Fine&include_types=true&deck=12"


def test_build_panel_rejects_unknown_panel(loaded_bulk, fake_http):
    view, _ = pipeline.parse_view_params("atraxa-praetors-voice", {})
    err = pipeline.build_panel(view, pipeline.SelectionParams(), "nope")
    assert isinstance(err, pipeline.ViewError) and err.status == 404
    assert fake_http.calls == []
