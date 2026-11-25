"""Milestone 1 WP-3: the tile and page hook contract (PRD 5.7) that WP-4, WP-5
and WP-6 build on, and proof that the legacy client-side selection is gone
(goal G6). Offline: fake HTTP + fixture bulk store."""

import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

import app as app_module
from services import pipeline

ROOT = Path(__file__).resolve().parent.parent
ATRAXA = "atraxa-praetors-voice"
THRASIOS = "thrasios-triton-hero-tymna-the-weaver"
DECK = "deck=1727139"

TILE_ATTRS = (
    "data-oracle-id",
    "data-name",
    "data-price",
    "data-fit",
    "data-fit-rank",
    "data-score",
    "data-in-deck",
    "data-contrib",
    "data-scryfall-uri",
)
STUBS = (
    "static/js/card-detail.js",
    "static/js/shortlist.js",
    "static/css/card-detail.css",
    "static/css/shortlist.css",
)
# Markers of the pre-WP-3 client-side selection (G6).
LEGACY_MARKUP = ("data-features", "data-inclusion", "feature-weights")
# The old unknown-price sentinel as a standalone number (not inside 0.19999...).
SENTINEL_RE = re.compile(r"(?<![\w.-])9999(?![\w.])")


@pytest.fixture
def client(loaded_bulk, fake_http):
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as c:
        yield c


class _Tiles(HTMLParser):
    """Collects every .card-item's attributes and the buttons inside it, plus
    the <body> attributes."""

    def __init__(self):
        super().__init__()
        self.tiles: list[dict] = []
        self.body: dict | None = None
        self._depth = 0  # div depth inside the current tile (0 = outside)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "body":
            self.body = a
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


def tiles_of(text: str) -> _Tiles:
    parser = _Tiles()
    parser.feed(text)
    return parser


def _get(client, url) -> str:
    resp = client.get(url)
    assert resp.status_code == 200, url
    return resp.get_data(as_text=True)


PAGES = [
    f"/commander/{ATRAXA}",
    f"/commander/{THRASIOS}?{DECK}",
    f"/commander/{ATRAXA}/panel/slept-on?pauper=1&n=20",
    f"/commander/{ATRAXA}/panel/edhrec",
    f"/commander/{THRASIOS}/panel/deck?{DECK}",
]


def _buttons(tile, cls):
    return [b for b in tile["buttons"] if cls in (b.get("class") or "").split()]


@pytest.mark.parametrize("url", PAGES)
def test_every_tile_carries_the_hook_contract(client, url):
    tiles = tiles_of(_get(client, url)).tiles
    assert tiles, url
    for tile in tiles:
        a = tile["attrs"]
        missing = [k for k in TILE_ATTRS if k not in a]
        assert not missing, (a.get("data-name"), missing)
        assert a["data-name"]
        assert a["data-in-deck"] in {"0", "1"}
        assert a["data-price"] == "" or float(a["data-price"]) >= 0
        assert 0.0 <= float(a["data-fit"]) <= 100.0
        assert int(a["data-fit-rank"]) >= 1
        contrib = json.loads(a["data-contrib"])
        assert len(contrib) <= pipeline.CONTRIB_TOP_N
        for feature, weight in contrib:
            assert isinstance(feature, str) and ":" in feature
            assert isinstance(weight, (int, float))
        for b in tile["buttons"]:
            assert b.get("type") == "button"
        assert len(_buttons(tile, "js-copy-name")) == 1
        toggle = _buttons(tile, "js-shortlist-toggle")
        assert len(toggle) == 1 and toggle[0].get("aria-pressed") == "false"
        detail = _buttons(tile, "js-detail")
        assert len(detail) == (1 if a["data-oracle-id"] else 0)
        for b in tile["buttons"]:
            assert b.get("aria-label"), b


def test_body_hooks_and_assets(client):
    text = _get(client, f"/commander/{THRASIOS}?{DECK}&tag=bogus%20tag")
    body = tiles_of(text).body
    assert body["data-commander-slug"] == THRASIOS
    assert body["data-deck-id"] == "1727139"
    assert body["data-view-query"] == "level=Balanced&deck=1727139"
    plain = tiles_of(_get(client, f"/commander/{ATRAXA}")).body
    assert plain["data-deck-id"] == ""
    for path in STUBS + ("static/js/filters.js",):
        assert (ROOT / path).is_file(), path
        assert path.removeprefix("static/") in text, path


def test_in_deck_flag_matches_badge(client):
    text = _get(client, f"/commander/{THRASIOS}/panel/deck?{DECK}")
    assert {t["attrs"]["data-in-deck"] for t in tiles_of(text).tiles} == {"1"}


def test_panels_wrapped_and_controls_outside(client):
    text = _get(client, f"/commander/{THRASIOS}?{DECK}")
    for panel in ("slept-on", "edhrec", "deck"):
        assert f'class="panel-body" data-panel="{panel}"' in text
        assert f'data-panel-section="{panel}"' in text
    for control in ("n-slider", "inclusion-cap", "hide-in-deck-toggle"):
        idx = text.index(f'id="{control}"')
        body_idx = text.index('class="panel-body" data-panel="slept-on"')
        assert idx < body_idx, control
    assert 'id="hide-in-deck-toggle"' not in _get(client, f"/commander/{ATRAXA}")


def test_controls_start_from_the_selection(client):
    text = _get(
        client,
        f"/commander/{ATRAXA}?pauper=1&n=7&price_max=2.5&incl_cap=25",
    )
    assert re.search(r'id="n-slider"[^>]*value="7"', text)
    assert re.search(r'id="inclusion-cap"[^>]*value="25"', text)
    assert re.search(r'id="price-cap"[^>]*value="2.5"', text, re.S)
    assert re.search(r'id="pauper-toggle"[^>]*checked', text)
    default = _get(client, f"/commander/{ATRAXA}")
    assert not re.search(r'id="pauper-toggle"[^>]*checked', default)
    assert re.search(r'id="n-slider"[^>]*value="50"', default)


def test_section_counts_report_qualifying(client):
    text = _get(client, f"/commander/{ATRAXA}/panel/slept-on?n=5")
    grids = re.findall(
        r'<div class="card-grid slept-on-grid"([^>]*)>\s*'
        r'<p class="section-count">Showing (\d+) of ([\d,]+) qualifying</p>',
        text,
    )
    assert len(grids) == text.count('class="card-grid slept-on-grid"') > 1
    for attrs, shown, total in grids:
        qualifying = int(re.search(r'data-qualifying="(\d+)"', attrs).group(1))
        assert int(total.replace(",", "")) == qualifying
        limit = 10 if "data-fixed-n" in attrs else 5
        assert int(shown) == min(limit, qualifying)


@pytest.mark.parametrize("url", PAGES)
def test_legacy_client_selection_is_gone(client, url):
    text = _get(client, url)
    for marker in LEGACY_MARKUP:
        assert marker not in text, (url, marker)
    assert not SENTINEL_RE.search(text), url
    assert "data-rarity" not in text


def test_filters_js_has_no_selection_logic():
    js = (ROOT / "static/js/filters.js").read_text(encoding="utf-8")
    for marker in (
        "WEIGHTS",
        "feature-weights",
        "dataset.features",
        "dataset.inclusion",
        "dataset.rarity",
        "dataset.score",
        "recomputeScores",
        "reorderSleptOnGrids",
        "applyFilters",
        "classList.add('hidden')",
        "dataset.price",
        "parseFloat(",
    ):
        assert marker not in js, marker
    assert "sleeper:panel-updated" in js
    assert "/panel/" in js


def test_pipeline_has_no_legacy_path():
    assert not hasattr(pipeline, "LEGACY_CLIENT_FILTERS")
    assert not hasattr(pipeline, "LEGACY_SECTION_CAP")
    assert not hasattr(pipeline.Resolved, "legacy_pools")


def _render_tile(card, variant="edhrec"):
    with app_module.app.test_request_context():
        module = app_module.app.jinja_env.get_template("_card.html").module
        return str(module.card_tile(card, variant))


BASE_CARD = {
    "name": "Test Card",
    "oracle_id": "abc",
    "price_usd": None,
    "rarity": "common",
    "image_uri": "https://example.invalid/x.jpg",
    "scryfall_uri": "https://scryfall.com/card/x",
    "edhrec_inclusion": 0.0,
    "edhrec_synergy": 0.0,
    "buzzword_score": 0.5,
    "fit_pct": 99.5,
    "fit_rank": 3,
    "contrib": [["otag:ramp", 0.25]],
    "otags": ["ramp"],
    "in_deck": False,
    "in_edhrec": True,
}


def test_unpriced_tile_says_price_unknown_and_has_empty_price():
    text = _render_tile(BASE_CARD)
    assert 'data-price=""' in text and "Price unknown" in text
    priced = _render_tile({**BASE_CARD, "price_usd": 0.0})
    assert 'data-price="0.0"' in priced and "Price: $0.00" in priced


def test_tile_variants_keep_todays_lines():
    slept = _render_tile(BASE_CARD, "slept")
    assert "In EDHRec list" in slept and "Tags: ramp" in slept
    assert "Synergy" not in slept
    edh = _render_tile(BASE_CARD)
    # No EDHRec data (a Deck-tab card off the page): no synergy line at all.
    assert "Synergy" not in edh and "In EDHRec list" not in edh
    with_data = _render_tile(
        {**BASE_CARD, "edhrec_has_data": True, "edhrec_inclusion": 0.3,
         "edhrec_synergy": 0.125}
    )
    assert "Synergy: 12.5%" in with_data
    assert "Synergy" not in _render_tile({**BASE_CARD, "edhrec_has_data": False})
    for text in (slept, edh):
        # WP-4 wording: Fit on the tile, raw score only in the hover text.
        assert "Fit" in text and "Not on EDHRec page" in text
        assert "Score:" not in text and "Inclusion: 0.0%" not in text
    no_id = _render_tile({**BASE_CARD, "oracle_id": ""})
    assert "js-detail" not in no_id


def test_stats_macros_are_importable():
    with app_module.app.test_request_context():
        module = app_module.app.jinja_env.get_template("_stats.html").module
        assert "Fit" in str(module.fit_line(BASE_CARD))
        assert "Not on EDHRec page" in str(
            module.inclusion_line(BASE_CARD, sample=None)
        )
        assert "Price unknown" in str(module.price_line(BASE_CARD))


def _page_with_stats(client, monkeypatch, url, edit):
    real = app_module.render_template

    def spy(template, **ctx):
        if template == "commander.html":
            edit(ctx["feature_stats"])
        return real(template, **ctx)

    monkeypatch.setattr(app_module, "render_template", spy)
    return _get(client, url)


def _row(text, feature):
    m = re.search(
        r'<tr class="([^"]*)" data-feature="' + re.escape(feature) + r'">(.*?)</tr>',
        text,
        re.S,
    )
    assert m, feature
    return m.group(1), m.group(2)


def test_diagnostics_rows_follow_mute_allow_denied_and_members(client, monkeypatch):
    holder = {}

    def edit(stats):
        holder["muted"] = stats[0]["feature"]
        holder["denied"] = stats[1]["feature"]
        holder["allowed"] = stats[2]["feature"]
        stats[1].update(denied=True, deny_category="cycle", deny_reason="Set cycle")
        stats[2].update(denied=True, deny_category="name", deny_reason="Name trivia")
        stats[3]["members"] = [stats[3]["feature"], "otag:twin-a", "otag:twin-b"]
        holder["collapsed"] = stats[3]["feature"]

    # First pass learns the feature ids; second pass renders with mute / allow.
    _page_with_stats(client, monkeypatch, f"/commander/{ATRAXA}", edit)
    url = f"/commander/{ATRAXA}?mute={holder['muted']}&allow={holder['allowed']}"
    text = _page_with_stats(client, monkeypatch, url, edit)

    def toggle(row):
        return re.search(r'<input[^>]*class="feature-toggle"[^>]*>', row).group(0)

    cls, row = _row(text, holder["muted"])
    assert "muted" in cls and " checked" not in toggle(row)
    cls, row = _row(text, holder["denied"])
    assert "denied" in cls and "muted" in cls
    assert 'data-denied="1"' in toggle(row) and " checked" not in toggle(row)
    assert "deny-badge" in row and "cycle" in row and "Set cycle" in row
    cls, row = _row(text, holder["allowed"])
    assert "denied" in cls and "muted" not in cls and " checked" in toggle(row)
    _, row = _row(text, holder["collapsed"])
    assert "Same cards as: twin-a, twin-b" in row
    # The checkbox carries every member: mutes act per member on the server.
    assert (
        f'data-members="{holder["collapsed"]},otag:twin-a,otag:twin-b"' in toggle(row)
    )
    assert " checked" in toggle(row)
    # Denied rows carry their own ids as the denied members.
    assert f'data-denied-members="{holder["denied"]}"' in toggle(
        _row(text, holder["denied"])[1]
    )


def test_collapsed_row_is_off_only_when_every_member_is_off(client, monkeypatch):
    holder = {}

    def edit(stats):
        row = stats[0]
        holder["rep"] = row["feature"]
        row["members"] = [row["feature"], "otag:twin-denied"]
        row["denied_members"] = ["otag:twin-denied"]

    _page_with_stats(client, monkeypatch, f"/commander/{ATRAXA}", edit)

    def toggle(text):
        row = _row(text, holder["rep"])[1]
        return re.search(r'<input[^>]*class="feature-toggle"[^>]*>', row).group(0)

    # Muting only the active member leaves nothing active: the row is off.
    text = _page_with_stats(
        client, monkeypatch, f"/commander/{ATRAXA}?mute={holder['rep']}", edit
    )
    assert " checked" not in toggle(text)
    # ...unless the denied twin is allowed: then the group still counts.
    text = _page_with_stats(
        client,
        monkeypatch,
        f"/commander/{ATRAXA}?mute={holder['rep']}&allow=otag:twin-denied",
        edit,
    )
    assert " checked" in toggle(text)
    assert 'data-denied-members="otag:twin-denied"' in toggle(text)
    assert 'class="member-off"' in _row(text, holder["rep"])[1]


# --------------------------------------------------------------------------
# Remembered filters: the sleeper_prefs cookie (PRD 5.8)
# --------------------------------------------------------------------------

# What filters.js writes: encodeURIComponent of the filter query string.
PREFS = "n%3D7%26price_max%3D2.5%26pauper%3D1%26incl_cap%3D25%26hide_in_deck%3D0"


@pytest.mark.parametrize(
    "raw,expected",
    [
        (
            PREFS,
            {
                "n": "7",
                "price_max": "2.5",
                "pauper": "1",
                "incl_cap": "25",
                "hide_in_deck": "0",
            },
        ),
        ("n=7&pauper=1", {"n": "7", "pauper": "1"}),  # unencoded also reads
        ("price_max%3D", {"price_max": ""}),
        ("mute%3Dotag%3Aramp%26n%3D3", {"n": "3"}),  # mutes are never remembered
        ("n%3D3%26n%3D9", {"n": "3"}),
        ("%%%garbage", {}),
        ("", {}),
        (None, {}),
        ("n%3D3" + "x" * 600, {}),
    ],
)
def test_parse_prefs_cookie(raw, expected):
    assert pipeline.parse_prefs_cookie(raw) == expected


def test_cookie_prefills_a_new_commander_and_the_url_wins(client):
    client.set_cookie(pipeline.PREFS_COOKIE, PREFS)
    text = _get(client, f"/commander/{ATRAXA}")
    assert re.search(r'id="n-slider"[^>]*value="7"', text)
    assert re.search(r'id="pauper-toggle"[^>]*checked', text)
    assert re.search(r'id="price-cap"[^>]*value="2.5"', text, re.S)
    assert re.search(r'id="inclusion-cap"[^>]*value="25"', text)
    # Explicit URL values override the cookie, including "off" and "no cap".
    text = _get(client, f"/commander/{ATRAXA}?pauper=0&price_max=&n=12")
    assert not re.search(r'id="pauper-toggle"[^>]*checked', text)
    assert re.search(r'id="price-cap"[^>]*value=""', text, re.S)
    assert re.search(r'id="n-slider"[^>]*value="12"', text)
    # The panel endpoint reads the same defaults.
    frag = _get(client, f"/commander/{ATRAXA}/panel/slept-on")
    sections = re.findall(
        r'data-type="[^"]*" data-qualifying="(\d+)">\s*'
        r'<p class="section-count">Showing (\d+) of',
        frag,
    )
    assert sections and all(int(shown) == min(7, int(q)) for q, shown in sections)


def test_bad_cookie_is_ignored(client):
    client.set_cookie(pipeline.PREFS_COOKIE, "n%3Dabc%26pauper%3Dmaybe%26incl_cap%3D-4")
    text = _get(client, f"/commander/{ATRAXA}")
    assert re.search(r'id="n-slider"[^>]*value="50"', text)
    assert re.search(r'id="inclusion-cap"[^>]*value="0"', text)
