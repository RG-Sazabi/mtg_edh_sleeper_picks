"""Milestone 1 WP-1: payload caches, the commander-view pipeline and its parity
with the pre-WP-1 route."""

import copy

from services import archidekt, edhrec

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
