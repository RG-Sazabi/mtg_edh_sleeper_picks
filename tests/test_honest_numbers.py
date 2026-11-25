"""Milestone 1 WP-4: honest numbers. Fit as the primary number (three wordings
behind ``pipeline.FIT_DISPLAY``), honest inclusion, the EDHRec sample size, the
canonical commander key and the EDHRec tab's filtered first paint. Offline: fake
HTTP + fixture bulk store. Scores change with WP-2b, so no score value is
hard-coded here; every expectation is derived from the pipeline's own numbers."""

import html
import re
from pathlib import Path
from urllib.parse import parse_qsl

import pytest
from werkzeug.datastructures import MultiDict

import app as app_module
from services import analysis, bulk, edhrec, pipeline
from tests.helpers import edhrec_data, edhrec_page

ROOT = Path(__file__).resolve().parent.parent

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


# --------------------------------------------------------------------------
# Rendered markup: Fit wording, honest inclusion, sample line, page hooks
# --------------------------------------------------------------------------

TILE_RE = re.compile(
    r'<div class="card-item" data-name="([^"]*)".*?<div class="card-info">(.*?)</div>',
    re.S,
)
FIT_RE = re.compile(
    r'<span class="stat stat-fit [^"]*" data-tip="([^"]*)"[^>]*>(.*?)</span>[ \t]*\r?\n',  # noqa: E501
    re.S,
)
INCL_RE = re.compile(
    r'<span class="stat stat-inclusion (has-data|no-data)"[^>]*>(.*?)</span>[ \t]*\r?\n',  # noqa: E501
    re.S,
)
PERCENT_RE = re.compile(r"\d+(?:\.\d+)?%")


@pytest.fixture
def client(loaded_bulk, fake_http):
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as c:
        yield c


def _get(client, url) -> str:
    resp = client.get(url)
    assert resp.status_code == 200, url
    return resp.get_data(as_text=True)


def _text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def tiles(text: str) -> list[dict]:
    """Every tile: name, the Fit line's visible and hover text, and the
    inclusion line's state and visible text."""
    out = []
    for name, info in TILE_RE.findall(text):
        fit = FIT_RE.search(info)
        incl = INCL_RE.search(info)
        assert fit and incl, name
        out.append(
            {
                "name": html.unescape(name),
                "fit": _text(fit.group(2)),
                "tip": html.unescape(fit.group(1)),
                "has_data": incl.group(1) == "has-data",
                "incl": _text(incl.group(2)),
                "info": info,
            }
        )
    return out


URLS = [
    f"/commander/{ATRAXA}",
    f"/commander/{ATRAXA}/panel/slept-on?incl_cap=100",
    f"/commander/{ATRAXA}/panel/edhrec",
    f"/commander/{THRASIOS}?{DECK}",
    f"/commander/{THRASIOS}/panel/deck?{DECK}",
]
VS_REC_RE = r"Fits better than \d{1,3}% of EDHRec's list"


@pytest.mark.parametrize("url", URLS)
def test_every_tile_shows_fit_and_never_a_raw_score(client, url):
    found = tiles(_get(client, url))
    assert found
    for t in found:
        assert re.fullmatch(VS_REC_RE, t["fit"]), t
        assert "Score" not in _text(t["info"])
        assert re.search(r"Raw score -?\d+\.\d{3}", t["tip"]), t
        assert "staples score low by design" in t["tip"]


@pytest.mark.parametrize("url", URLS)
def test_inclusion_is_honest(client, url):
    found = tiles(_get(client, url))
    slug = THRASIOS if THRASIOS in url else ATRAXA
    on_page = set(edhrec.inclusion_index_from_data(edhrec_data(slug)))
    assert any(not t["has_data"] for t in found) or "edhrec" in url
    for t in found:
        assert t["has_data"] is (analysis.normalize_name(t["name"]) in on_page), t
        if t["has_data"]:
            assert re.match(r"In \d+\.\d% of decks \([\d,]+ of [\d,]+\)", t["incl"])
        else:
            assert t["incl"].startswith("Not on EDHRec page (under ~5%)"), t
            # The only percentage on an off-page tile is the page floor.
            assert PERCENT_RE.findall(t["incl"]) == ["5%"], t
            assert "0.0%" not in t["incl"]


def test_global_edhrec_rank_is_shown_where_scryfall_has_one(client):
    found = tiles(_get(client, f"/commander/{ATRAXA}/panel/edhrec"))
    sol = next(t for t in found if t["name"] == "Sol Ring")
    rank = bulk.card_record("Sol Ring")["edhrec_rank"]
    assert f"EDHRec rank #{rank:,}" in sol["incl"]


def test_fit_options_render(client, monkeypatch):
    patterns = {
        "percentile": r"Fit \d{1,3}(\.\d)?",
        "rank": r"Fit #[\d,]+ of [\d,]+",
        "vs_recommended": VS_REC_RE,
    }
    url = f"/commander/{ATRAXA}/panel/slept-on?n=5"
    for mode, pattern in patterns.items():
        monkeypatch.setattr(pipeline, "FIT_DISPLAY", mode)
        found = tiles(_get(client, url))
        assert found
        for t in found:
            assert re.fullmatch(pattern, t["fit"]), (mode, t["fit"])
            assert "Raw score" in t["tip"] and "ranks #" in t["tip"]
        if mode == "percentile":
            # The best pick is in the top 1%, where one decimal tells picks apart
            # (on the ~3.4k-card fixture sample, lower picks can fall below 99).
            assert re.fullmatch(r"Fit 99\.\d", found[0]["fit"])


def test_percentile_formatting():
    from tests.test_panels_markup import BASE_CARD

    cases = ((99.99, "99.9"), (99.0, "99.0"), (98.97, "98"), (41.31, "41"))
    with app_module.app.test_request_context():
        mod = app_module.app.jinja_env.get_template("_stats.html").module
        for pct, shown in cases:
            card = {**BASE_CARD, "fit_pct": pct, "fit_display": "percentile"}
            assert _text(str(mod.fit_line(card))) == f"Fit {shown}"


def _by_name(client, url) -> dict:
    return {t["name"]: t for t in tiles(_get(client, url))}


def test_same_card_reads_the_same_fit_on_every_tab(client):
    slept = _by_name(client, f"/commander/{ATRAXA}/panel/slept-on?incl_cap=100&n=100")
    edh = _by_name(client, f"/commander/{ATRAXA}/panel/edhrec")
    shared = set(slept) & set(edh)
    assert shared
    for name in shared:
        assert (edh[name]["fit"], edh[name]["tip"]) == (
            slept[name]["fit"],
            slept[name]["tip"],
        )
    deck = _by_name(client, f"/commander/{THRASIOS}/panel/deck?{DECK}")
    edh = _by_name(client, f"/commander/{THRASIOS}/panel/edhrec?{DECK}")
    shared = set(deck) & set(edh)
    assert shared
    for name in shared:
        assert (edh[name]["fit"], edh[name]["tip"]) == (
            deck[name]["fit"],
            deck[name]["tip"],
        )


def test_sample_line_and_small_sample_chip(client, monkeypatch):
    text = _get(client, f"/commander/{ATRAXA}")
    assert "EDHRec sample: <strong>46,498</strong> decks" in text
    assert "sample-chip" not in text
    monkeypatch.setattr(pipeline, "SMALL_SAMPLE_DECKS", 50000)
    assert "small sample</span>" in _get(client, f"/commander/{ATRAXA}")


def test_underplayed_threshold_label(client):
    text = _get(client, f"/commander/{ATRAXA}?incl_cap=12")
    assert "on-page cards in up to 12% of decks, plus every unplayed card" in text
    text = _get(client, f"/commander/{ATRAXA}?incl_cap=0")
    assert "off: unplayed cards only" in text
    js = (ROOT / "static/js/filters.js").read_text(encoding="utf-8")
    assert "plus every unplayed card" in js and "off: unplayed cards only" in js


def test_commander_key_is_edhrec_slug_for_both_orderings(client, fake_http):
    reverse = "tymna-the-weaver-thrasios-triton-hero"
    fake_http.edhrec_payloads[reverse] = edhrec_page(THRASIOS)
    keys = set()
    for slug in (THRASIOS, reverse):
        page = _get(client, f"/commander/{slug}")
        body = re.search(r"<body([^>]*)>", page).group(1)
        assert f'data-commander-slug="{slug}"' in body
        keys.add(re.search(r'data-commander-key="([^"]*)"', body).group(1))
    assert keys == {THRASIOS}


# --------------------------------------------------------------------------
# EDHRec tab first paint (WP-3 follow-up)
# --------------------------------------------------------------------------


def _edhrec_section(text: str) -> str:
    start = text.index('id="edhrec-section"')
    return text[start : text.index("</section>", start)]


def _panel_names(text: str) -> list[str]:
    return [html.unescape(n) for n in re.findall(r'data-name="([^"]*)"', text)]


@pytest.mark.parametrize("query", ["pauper=1&price_max=1", "price_max=0.5", ""])
def test_edhrec_first_paint_equals_its_panel_fragment(client, query):
    page = _edhrec_section(_get(client, f"/commander/{ATRAXA}?{query}"))
    frag = _get(client, f"/commander/{ATRAXA}/panel/edhrec?{query}")
    assert _panel_names(page) == _panel_names(frag)
    count = re.search(r'<p class="panel-count">[^<]*</p>', frag).group(0)
    assert count in page
    q = re.search(r'data-qualifying="(\d+)"', frag).group(1)
    assert 'data-panel="edhrec" data-pool-size="' in page
    assert f'data-qualifying="{q}"' in page


def test_edhrec_first_paint_follows_the_prefs_cookie(client):
    client.set_cookie(pipeline.PREFS_COOKIE, "pauper%3D1%26price_max%3D1")
    page = _edhrec_section(_get(client, f"/commander/{ATRAXA}"))
    frag = _get(client, f"/commander/{ATRAXA}/panel/edhrec?pauper=1&price_max=1")
    assert _panel_names(page) == _panel_names(frag)
    unfiltered = _get(client, f"/commander/{ATRAXA}/panel/edhrec?pauper=0&price_max=")
    assert len(_panel_names(page)) < len(_panel_names(unfiltered))


def test_edhrec_first_paint_workaround_is_gone():
    js = (ROOT / "static/js/filters.js").read_text(encoding="utf-8")
    assert "edhrec: depsKey('edhrec', initial)" in js
    assert "price_max: '', pauper: '0'" not in js


def test_tooltip_reads_server_markup_only():
    js = (ROOT / "static/js/filters.js").read_text(encoding="utf-8")
    assert ".stat-fit" in js and "dataset.tip" in js and "featureCount" in js
    assert "of ${total} features" in js
