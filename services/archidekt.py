"""
Archidekt deck-import boundary service.

All Archidekt HTTP calls and deck-URL parsing live here (layer rule, per
CLAUDE.md). Callers receive plain dicts / ``None`` — never exceptions, never
raw HTTP objects. The single numeric deck id extracted by ``parse_deck_id`` is
the only untrusted value that reaches the API path; the raw URL never does.

Deck JSON shape (verified against ``https://archidekt.com/api/decks/1/``):
- card name:            ``cards[].card.oracleCard.name``
- per-card categories:  ``cards[].categories`` (list of category-name strings;
  the FIRST one is where Archidekt places the card)
- deck categories:      ``categories[]`` of ``{name, isPremier, includedInDeck}``
  — the command zone is the ``isPremier`` category; ``includedInDeck: false``
  marks maybeboard-style buckets.
"""

import logging
import re

import requests

from .ttl_cache import TTLCache

HEADERS = {"User-Agent": "mtg-edh-sleeper-picks/1.0 (personal project)"}
API_BASE = "https://archidekt.com/api/decks"

logger = logging.getLogger(__name__)

# A deck URL we accept: an archidekt.com (optionally www.) host, an optional
# /api/ segment, /decks/, then the numeric id. Trailing slug/query/hash ignored.
_DECK_URL_RE = re.compile(
    r"^https?://(?:www\.)?archidekt\.com/(?:api/)?decks/(\d+)", re.IGNORECASE
)


def parse_deck_id(url: str) -> str | None:
    """
    Return the deck id if ``url`` is an archidekt.com deck URL, else ``None``.
    Host is validated and only ``\\d+`` after ``/decks/`` is extracted, so the
    raw URL is never interpolated into the API path.
    """
    if not url:
        return None
    match = _DECK_URL_RE.search(url.strip())
    return match.group(1) if match else None


def _fetch(deck_id: str) -> dict | None:
    """
    Single HTTP GET to the Archidekt deck API. Returns the parsed JSON dict, or
    ``None`` on any error. Mirrors ``edhrec._fetch_json_dict``.
    """
    url = f"{API_BASE}/{deck_id}/"
    logger.info("Archidekt GET %s", url)
    try:
        resp = requests.get(url, headers=HEADERS, timeout=10)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        logger.error("archidekt._fetch failed for %r: %s", url, e)
        return None


def _oracle_name(card: dict) -> str:
    """Pure: a card entry's oracle name, or ``""`` if any nested key is absent."""
    try:
        return card["card"]["oracleCard"]["name"]
    except (KeyError, TypeError):
        return ""


def _commander_names(deck: dict) -> list[str]:
    """
    Pure: the command-zone card names, de-duped, order-preserving. A card is a
    commander when its ``categories`` intersect the premier category set; the
    premier set is the deck categories flagged ``isPremier`` (fallback
    ``{"Commander"}`` when none are flagged).
    """
    premier = {
        c.get("name")
        for c in deck.get("categories", [])
        if c.get("isPremier")
    }
    if not premier:
        premier = {"Commander"}
    names: list[str] = []
    seen: set[str] = set()
    for card in deck.get("cards", []):
        if not set(card.get("categories") or []) & premier:
            continue
        name = _oracle_name(card)
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def _card_names(deck: dict) -> list[str]:
    """
    Pure: mainboard card names, de-duped, order-preserving. Archidekt places a
    card under its FIRST category and only that one decides whether it counts:
    ``[Removed From Deck, Ramp]`` is out of the deck even though ``Ramp`` is an
    included category. So a card is included when its first category is a deck
    category included in the deck (drops maybeboard/considering/cuts). Cards
    with no categories default to included.
    """
    included = {
        c.get("name")
        for c in deck.get("categories", [])
        if c.get("includedInDeck", True)
    }
    names: list[str] = []
    seen: set[str] = set()
    for card in deck.get("cards", []):
        categories = card.get("categories") or []
        if categories and categories[0] not in included:
            continue
        name = _oracle_name(card)
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


# Parsed decks, cached per deck id for a short while (Milestone 1, WP-1): the
# index route's deck lookup and the commander page that follows it, plus every
# panel request, share one fetch. Short TTL because the user may be editing the
# deck on Archidekt; ``refresh`` forces a refetch. Failures are never cached.
DECK_TTL_SECONDS = 5 * 60
DECK_CACHE_SIZE = 16
_deck_cache = TTLCache(maxsize=DECK_CACHE_SIZE, ttl=DECK_TTL_SECONDS)


def clear_cache() -> None:
    """Forget every cached deck (tests; never needed in normal use)."""
    _deck_cache.invalidate()


def _copy(deck: dict) -> dict:
    return {
        "deck_id": deck["deck_id"],
        "commander_names": list(deck["commander_names"]),
        "card_names": list(deck["card_names"]),
    }


def get_deck(deck_id: str, refresh: bool = False) -> dict | None:
    """
    Fetch + parse an Archidekt deck by id. Returns
    ``{"deck_id", "commander_names", "card_names"}`` or ``None`` on fetch
    failure. Never raises. Served from a 5-minute cache (``refresh`` refetches);
    each call returns its own copy, so callers may mutate it freely.
    """
    if refresh:
        _deck_cache.invalidate(deck_id)

    def build():
        deck = _fetch(deck_id)
        if deck is None:
            return None
        return {
            "deck_id": deck_id,
            "commander_names": _commander_names(deck),
            "card_names": _card_names(deck),
        }

    parsed = _deck_cache.get_or_build(
        deck_id, build, ttl=lambda d: DECK_TTL_SECONDS if d is not None else 0
    )
    return _copy(parsed) if parsed is not None else None
