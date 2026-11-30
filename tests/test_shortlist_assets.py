"""Milestone 1 WP-6: the shortlist is client-only (static/js/shortlist.js +
static/css/shortlist.css) and is verified in the browser. These tests only pin
what the script depends on, so a markup change that would silently break the
shortlist fails here: the page links both assets, every tile carries the toggle
and the data the script reads, the body carries the list key's parts, and
filters.js still provides the panel event and the shared toast / clipboard
helpers. Offline: fake HTTP + fixture bulk store."""

from html.parser import HTMLParser
from pathlib import Path

import pytest

import app as app_module

ROOT = Path(__file__).resolve().parent.parent
ATRAXA = "atraxa-praetors-voice"
THRASIOS = "thrasios-triton-hero-tymna-the-weaver"

# Tile data the shortlist reads (identity, item fields, price refresh).
READ_ATTRS = (
    "data-oracle-id",
    "data-name",
    "data-price",
    "data-fit",
    "data-scryfall-uri",
)


@pytest.fixture
def client(loaded_bulk, fake_http):
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as c:
        yield c


class _Page(HTMLParser):
    """Body attributes, linked assets, and each .card-item with its buttons."""

    def __init__(self):
        super().__init__()
        self.body: dict = {}
        self.scripts: list[str] = []
        self.styles: list[str] = []
        self.tiles: list[dict] = []
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "body":
            self.body = a
        elif tag == "script" and a.get("src"):
            self.scripts.append(a["src"])
        elif tag == "link" and a.get("rel") == "stylesheet":
            self.styles.append(a.get("href", ""))
        if tag == "div":
            if self._depth:
                self._depth += 1
            elif "card-item" in (a.get("class") or "").split():
                self.tiles.append({"attrs": a, "buttons": []})
                self._depth = 1
        if tag == "button" and self._depth:
            self.tiles[-1]["buttons"].append(a)

    def handle_endtag(self, tag):
        if tag == "div" and self._depth:
            self._depth -= 1


def _parse(client, url) -> _Page:
    resp = client.get(url)
    assert resp.status_code == 200, url
    page = _Page()
    page.feed(resp.get_data(as_text=True))
    return page


def _toggles(tile):
    return [
        b
        for b in tile["buttons"]
        if "js-shortlist-toggle" in (b.get("class") or "").split()
    ]


@pytest.mark.parametrize(
    "url", [f"/commander/{ATRAXA}", f"/commander/{THRASIOS}?deck=1727139"]
)
def test_page_links_the_shortlist_assets_after_filters(client, url):
    page = _parse(client, url)
    assert any(s.endswith("/css/shortlist.css") for s in page.styles), page.styles
    scripts = [s.rsplit("/", 1)[-1] for s in page.scripts]
    assert "shortlist.js" in scripts, scripts
    # SleeperUI (toast, copyText) comes from filters.js, which must load first.
    assert scripts.index("filters.js") < scripts.index("shortlist.js")


def test_body_carries_the_list_key_parts(client):
    plain = _parse(client, f"/commander/{ATRAXA}").body
    assert plain.get("data-commander-slug") == ATRAXA
    assert plain.get("data-deck-id") == ""
    deck = _parse(client, f"/commander/{THRASIOS}?deck=1727139").body
    assert deck.get("data-commander-slug") == THRASIOS
    assert deck.get("data-deck-id") == "1727139"


@pytest.mark.parametrize(
    "url",
    [
        f"/commander/{ATRAXA}",
        f"/commander/{THRASIOS}?deck=1727139",
        f"/commander/{ATRAXA}/panel/slept-on?n=20",
        f"/commander/{ATRAXA}/panel/edhrec",
        f"/commander/{THRASIOS}/panel/deck?deck=1727139",
    ],
)
def test_every_tile_has_the_shortlist_toggle_and_data(client, url):
    tiles = _parse(client, url).tiles
    assert tiles, url
    for tile in tiles:
        a = tile["attrs"]
        assert all(k in a for k in READ_ATTRS), (a.get("data-name"), a)
        assert a["data-name"]
        toggles = _toggles(tile)
        assert len(toggles) == 1, a["data-name"]
        btn = toggles[0]
        assert btn.get("type") == "button"
        assert btn.get("aria-pressed") == "false"


def test_filters_js_still_provides_what_the_shortlist_uses():
    src = (ROOT / "static/js/filters.js").read_text(encoding="utf-8")
    assert "'sleeper:panel-updated'" in src
    assert "window.SleeperUI" in src and "toast" in src and "copyText" in src
    assert 'class="panel-body" data-panel=' in (
        ROOT / "templates/commander.html"
    ).read_text(encoding="utf-8")


def test_shortlist_script_keeps_its_public_contract():
    src = (ROOT / "static/js/shortlist.js").read_text(encoding="utf-8")
    assert "window.SleeperShortlist" in src
    assert "sleeper:shortlist-changed" in src
    assert "sleeper:shortlist:v${VERSION}" in src
    assert ".js-shortlist-toggle" in src
