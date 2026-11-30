"""Milestone 1 WP-1 routes: the commander page through the pipeline and the
panel endpoint ``GET /commander/<slug>/panel/<panel>`` (offline: fake HTTP +
fixture bulk store)."""

import html
import re

import pytest

import app as app_module
from services import pipeline

ATRAXA = "atraxa-praetors-voice"
THRASIOS = "thrasios-triton-hero-tymna-the-weaver"
LABELS = {
    "Creatures",
    "Instants",
    "Sorceries",
    "Enchantments",
    "Artifacts",
    "Lands",
    "Planeswalkers",
}


@pytest.fixture
def client(loaded_bulk, fake_http):
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as c:
        yield c


_BODY_RE = re.compile(r'<div class="panel-body"([^>]*)>', re.S)
_ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')
_GRID_RE = re.compile(r'<h3>([^<]*)</h3>\s*<div class="card-grid[^"]*"([^>]*)>')
_NAME_RE = re.compile(r'<div class="card-item"\s+data-name="([^"]*)"')


def fragment(resp) -> tuple[dict, list[dict]]:
    """``(panel-body attributes, [{"heading", "attrs", "names"}])``."""
    text = resp.get_data(as_text=True)
    m = _BODY_RE.search(text)
    assert m, text[:200]
    attrs = dict(_ATTR_RE.findall(m.group(1)))
    grids = []
    matches = list(_GRID_RE.finditer(text))
    for i, g in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        grids.append(
            {
                "heading": html.unescape(g.group(1)),
                "attrs": dict(_ATTR_RE.findall(g.group(2))),
                "names": [
                    html.unescape(n) for n in _NAME_RE.findall(text[g.end() : end])
                ],
            }
        )
    return attrs, grids


def panel(client, slug, name, query=""):
    return client.get(
        f"/commander/{slug}/panel/{name}" + (f"?{query}" if query else "")
    )


# --------------------------------------------------------------------------
# Panel endpoint
# --------------------------------------------------------------------------


def test_slept_on_panel_is_a_server_filled_fragment(client):
    resp = panel(client, ATRAXA, "slept-on", "n=12")
    assert resp.status_code == 200
    assert resp.mimetype == "text/html"
    assert resp.headers["Cache-Control"] == "no-store"
    attrs, grids = fragment(resp)
    assert attrs["data-panel"] == "slept-on"
    assert int(attrs["data-pool-size"]) > int(attrs["data-qualifying"]) > 0
    assert int(attrs["data-ms"]) >= 0
    assert "<html" not in resp.get_data(as_text=True)
    top, sections = grids[0], grids[1:]
    assert top["heading"] == "Top 10" and len(top["names"]) == 10
    assert {g["heading"] for g in sections} <= LABELS
    for g in sections:
        assert len(g["names"]) == min(12, int(g["attrs"]["data-qualifying"]))
        assert g["names"], "an empty section must not be rendered"


def test_pauper_fills_every_grid(client):
    attrs, grids = fragment(panel(client, ATRAXA, "slept-on", "pauper=1&n=10"))
    qualifying = int(attrs["data-qualifying"])
    assert qualifying >= 10  # the sample has enough commons for a full Top 10
    assert len(grids[0]["names"]) == 10
    for g in grids[1:]:
        assert len(g["names"]) == min(10, int(g["attrs"]["data-qualifying"]))


def test_pauper_panel_shows_only_ever_common_cards(client, loaded_bulk):
    _, grids = fragment(panel(client, ATRAXA, "slept-on", "pauper=1&n=100"))
    from services import bulk

    for g in grids:
        for name in g["names"]:
            assert bulk.card_record(name.split(" // ")[0]) is None or (
                bulk.card_record(name.split(" // ")[0])["ever_common"]
            ), name


def test_inclusion_cap_zero_shows_off_page_cards_only(client):
    resp = panel(client, ATRAXA, "slept-on", "incl_cap=0&n=100")
    assert resp.status_code == 200
    view, _ = pipeline.parse_view_params(ATRAXA, {})
    ctx = pipeline.build_panel(
        view, pipeline.SelectionParams(incl_cap=0.0, n=100), "slept-on"
    )
    so = ctx["slept_on"]
    shown = so["top"] + [c for s in so["sections"] for c in s["cards"]]
    assert shown
    for card in shown:
        assert not card["edhrec_has_data"] or card["edhrec_inclusion"] == 0.0
    names = {n for g in fragment(resp)[1] for n in g["names"]}
    assert names == {c["name"] for c in shown}


def test_edhrec_panel_filters_by_pauper_and_price(client):
    full_attrs, full = fragment(panel(client, "the-ur-dragon", "edhrec"))
    assert full_attrs["data-pool-size"] == full_attrs["data-qualifying"]
    attrs, cheap = fragment(panel(client, "the-ur-dragon", "edhrec", "pauper=1"))
    assert int(attrs["data-qualifying"]) < int(full_attrs["data-qualifying"])
    assert all(g["names"] for g in cheap)  # emptied categories are omitted
    assert sum(len(g["names"]) for g in cheap) < sum(len(g["names"]) for g in full)


def test_deck_panel(client):
    attrs, _ = fragment(panel(client, THRASIOS, "deck", "deck=1727139&pauper=1"))
    assert attrs["data-qualifying"] == "100"  # the Deck panel applies no filter
    text = panel(client, THRASIOS, "deck", "deck=1727139").get_data(as_text=True)
    assert len(re.findall(r'<div class="card-item"', text)) == 100


def test_deck_panel_without_a_deck_is_404_fragment(client):
    resp = panel(client, THRASIOS, "deck")
    assert resp.status_code == 404
    attrs, _ = fragment(resp)
    assert "deck" in attrs["data-error"].lower()


def test_unknown_panel_is_404_without_fetching(client, fake_http):
    resp = panel(client, ATRAXA, "diagnostics")
    assert resp.status_code == 404
    assert "data-error" in resp.get_data(as_text=True)
    assert fake_http.edhrec_calls() == []


def test_unknown_commander_panel_is_404(client):
    resp = panel(client, "not-a-real-commander-xyz", "slept-on")
    assert resp.status_code == 404
    attrs, _ = fragment(resp)
    assert "not found on EDHRec" in html.unescape(attrs["data-error"])


def test_network_failure_panel_is_502(client, fake_http):
    fake_http.fail_hosts.add("edhrec.com")
    resp = panel(client, ATRAXA, "edhrec")
    assert resp.status_code == 502
    assert "data-error" in resp.get_data(as_text=True)


@pytest.mark.parametrize(
    "query",
    [
        "n=abc",
        "n=-5",
        "n=100000000000000000000000",
        "n=nan",
        "price_max=-1",
        "price_max=abc",
        "price_max=inf",
        "pauper=2",
        "incl_cap=xyz",
        "incl_cap=1000",
        "hide_in_deck=perhaps",
        "mute=" + ",".join(["otag:x"] * 300),
        "mute=%00%ff",
        "allow=,,,",
        "level=Bogus",
        "include_types=maybe",
        "deck=abc",
        "deck=99999999999999999",
        "tag=../../etc",
        "budget=free",
        "bracket=<script>",
        "refresh=yes",
    ],
)
@pytest.mark.parametrize("name", ["slept-on", "edhrec"])
def test_invalid_params_are_clamped_never_500(client, query, name):
    assert panel(client, ATRAXA, name, query).status_code == 200


@pytest.mark.parametrize(
    "query",
    ["n=abc", "price_max=-1", "incl_cap=xyz", "pauper=2", "mute=%00", "n=0"],
)
def test_page_accepts_selection_params(client, query):
    assert client.get(f"/commander/{ATRAXA}?{query}").status_code == 200


# --------------------------------------------------------------------------
# Caching seen through the routes
# --------------------------------------------------------------------------


def test_repeat_loads_make_no_edhrec_calls(client, fake_http):
    client.get(f"/commander/{ATRAXA}")
    assert len(fake_http.edhrec_calls()) == 1
    client.get(f"/commander/{ATRAXA}")
    for name in ("slept-on", "edhrec"):
        panel(client, ATRAXA, name, "pauper=1&mute=otag:ramp")
    assert len(fake_http.edhrec_calls()) == 1


def test_refresh_refetches(client, fake_http):
    client.get(f"/commander/{ATRAXA}")
    client.get(f"/commander/{ATRAXA}?refresh=1")
    assert len(fake_http.edhrec_calls()) == 2


def test_deck_is_fetched_once_across_page_and_panels(client, fake_http):
    url = "https://archidekt.com/api/decks/1727139/"
    client.get(f"/commander/{THRASIOS}?deck=1727139")
    panel(client, THRASIOS, "deck", "deck=1727139")
    panel(client, THRASIOS, "slept-on", "deck=1727139")
    assert fake_http.calls.count(url) == 1


def test_hide_in_deck_hides_deck_cards_from_slept_on(client):
    q = "deck=1727139&n=100&incl_cap=100"
    shown = fragment(panel(client, THRASIOS, "slept-on", q))[1]
    kept = fragment(panel(client, THRASIOS, "slept-on", q + "&hide_in_deck=0"))[1]
    shown_names = {n for g in shown for n in g["names"]}
    kept_names = {n for g in kept for n in g["names"]}
    deck_text = panel(client, THRASIOS, "deck", "deck=1727139").get_data(as_text=True)
    deck_names = {html.unescape(n) for n in _NAME_RE.findall(deck_text)}
    assert not shown_names & deck_names
    assert kept_names & deck_names


def test_same_card_same_fit_in_every_panel(client):
    """A card's Fit is a function of its score on the pool, so a card shown in
    two panels carries the same value (checked on the pipeline's card dicts)."""
    view, _ = pipeline.parse_view_params(THRASIOS, {"deck": "1727139"})
    sel = pipeline.SelectionParams(incl_cap=1.0, hide_in_deck=False, n=100)
    slept = pipeline.build_panel(view, sel, "slept-on")["slept_on"]
    deck = pipeline.build_panel(view, sel, "deck")["deck_cards"]
    edh = pipeline.build_panel(view, sel, "edhrec")["edhrec_cards"]
    fits = {}
    for card in slept["top"] + [c for s in slept["sections"] for c in s["cards"]]:
        fits[card["name"]] = card["fit_pct"]
    overlap = 0
    for card in deck + edh:
        if card["name"] in fits:
            overlap += 1
            assert card["fit_pct"] == fits[card["name"]], card["name"]
    assert overlap


# --------------------------------------------------------------------------
# Reversed partner pairing: EDHRec answers with a redirect stub
# --------------------------------------------------------------------------

REVERSED = "tymna-the-weaver-thrasios-triton-hero"


def test_reversed_pairing_redirects_to_the_canonical_slug(client, fake_http):
    from services import edhrec

    assert edhrec.fetch_commander_scope(REVERSED) == (None, edhrec.FETCH_REDIRECT)
    assert edhrec.redirect_target(REVERSED) == THRASIOS
    resp = client.get(f"/commander/{REVERSED}?pauper=1&deck=1727139&mute=otag:x")
    assert resp.status_code == 302
    loc = resp.headers["Location"]
    assert loc.startswith(f"/commander/{THRASIOS}?")
    for part in ("pauper=1", "deck=1727139", "mute=otag"):
        assert part in loc, loc
    assert client.get(loc).status_code == 200
    # The panel and detail endpoints follow the same single hop.
    resp = client.get(f"/commander/{REVERSED}/panel/slept-on?n=5")
    assert resp.status_code == 302
    assert resp.headers["Location"] == f"/commander/{THRASIOS}/panel/slept-on?n=5"
    resp = client.get(f"/commander/{REVERSED}/card/abc")
    assert resp.headers["Location"] == f"/commander/{THRASIOS}/card/abc"


def test_redirect_stub_is_followed_only_to_another_commander(client, fake_http):
    from services import edhrec

    # A stub pointing at itself, outside /commanders/ or at junk is "not found".
    targets = (f"/commanders/{REVERSED}", "/cards/sol-ring", "/commanders/../x", "")
    for target in targets:
        edhrec.clear_cache()
        fake_http.edhrec_payloads[REVERSED] = {"redirect": target}
        assert edhrec.redirect_target(REVERSED) is None, target
        assert client.get(f"/commander/{REVERSED}").status_code == 404, target
    assert client.get("/commander/no-such-commander").status_code == 404
