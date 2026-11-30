"""
Server-side selection for the commander page (Milestone 1, WP-1).

The single implementation of "which cards does the user see": the Slept On rule
(PRD section 5.4) and the EDHRec-tab display filter. Selection runs on the
server over the commander's *whole* ranked candidate pool, before any
truncation, so a grid always shows ``min(N, qualifying)`` cards (with Pauper on,
Atraxa's Top 10 is filled from thousands of commons instead of thinning out a
pre-truncated 100).

Pure: no I/O, no scoring. ``pipeline.py`` builds the inputs (candidates, ranking,
join) and materialises card dicts for the indices returned here. Selection
parameters are read by attribute (``pipeline.SelectionParams``): ``n``,
``price_max``, ``pauper``, ``incl_cap``, ``hide_in_deck``.

Slept On rule, applied in this order:

1. score > 0 after the inactive (muted) feature set is applied;
2. not a commander on the page (excluded when the pool is built, not here);
3. ``hide_in_deck`` and the card is in the linked deck -> out;
4. ``pauper`` -> the card must have been printed at common (``ever_common``);
5. ``price_max`` set -> an unknown price passes (the tile is flagged
   ``price_unknown``), otherwise ``price_usd <= price_max``;
6. inclusion cap -> applies only to cards with EDHRec data on the displayed
   page, comparing floats: ``inclusion <= incl_cap``. ``incl_cap == 0`` keeps
   off-page cards (and on-page cards at exactly 0%).
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from services.analysis import SLEPT_ON_TYPE_SECTIONS


@dataclass(frozen=True, slots=True)
class Candidate:
    """
    The selection-relevant facts about one pool card. ``key`` is the
    normalised name (``analysis.normalize_name``) used to join EDHRec inclusion
    and deck membership; ``sections`` are the type-section labels
    (``analysis.sections_for``); ``ref`` is opaque to selection (the pipeline
    keeps its bulk record there).
    """

    key: str
    price_usd: float | None
    ever_common: bool
    sections: tuple[str, ...]
    ref: object = None


@dataclass(frozen=True)
class Join:
    """
    Per-request facts joined onto the cached pool by normalised name.
    ``inclusion`` holds only cards that have EDHRec data on the *displayed* page
    (budget / bracket scope); ``deck`` the linked deck's cards.
    """

    inclusion: Mapping[str, float]
    deck: frozenset[str] = frozenset()


def passes(cand: Candidate, score: float, sel, join: Join) -> bool:
    """True when ``cand`` with ``score`` survives every Slept On rule (module
    docstring; rule 2 is enforced at pool build)."""
    if not score > 0:  # also rejects NaN
        return False
    if sel.hide_in_deck and cand.key in join.deck:
        return False
    if sel.pauper and not cand.ever_common:
        return False
    if (
        sel.price_max is not None
        and cand.price_usd is not None
        and cand.price_usd > sel.price_max
    ):
        return False
    inclusion = join.inclusion.get(cand.key)
    if inclusion is not None and inclusion > sel.incl_cap:
        return False
    return True


def select_slept_on(
    pool: Sequence[Candidate],
    ranking,
    sel,
    join: Join,
    top_n: int = 10,
) -> dict:
    """
    Scan ``pool`` in rank order (``ranking.order``: pool indices, best first;
    ``ranking.scores[i]``: the score of ``pool[i]``) and pick the first
    ``top_n`` passing cards for the overall Top N and the first ``sel.n`` for
    each type section (creatures only under Creatures, per ``sections``).

    The scan runs on to count every qualifying card (``qualifying``, overall and
    per section); it stops at the first non-positive score, which is exact
    because the order is score-descending and rule 1 rejects everything after.

    Returns pool indices, not card dicts::

        {"top": [i, ...], "top_n": top_n, "pool_size": len(pool),
         "qualifying": int,
         "sections": [{"label", "type", "indices": [i, ...], "qualifying": int}]}

    ``sections`` lists only sections with at least one selected card, in
    ``SLEPT_ON_TYPE_SECTIONS`` order, so an emptied section has no heading.
    """
    n = sel.n
    top: list[int] = []
    picked: dict[str, list[int]] = {label: [] for label, _ in SLEPT_ON_TYPE_SECTIONS}
    counts: dict[str, int] = {label: 0 for label, _ in SLEPT_ON_TYPE_SECTIONS}
    qualifying = 0
    scores = ranking.scores
    for i in ranking.order:
        score = scores[i]
        if not score > 0:
            break
        cand = pool[i]
        if not passes(cand, score, sel, join):
            continue
        qualifying += 1
        if len(top) < top_n:
            top.append(i)
        for label in cand.sections:
            counts[label] += 1
            if len(picked[label]) < n:
                picked[label].append(i)
    return {
        "top": top,
        "top_n": top_n,
        "pool_size": len(pool),
        "qualifying": qualifying,
        "sections": [
            {
                "label": label,
                "type": type_name,
                "indices": picked[label],
                "qualifying": counts[label],
            }
            for label, type_name in SLEPT_ON_TYPE_SECTIONS
            if picked[label]
        ],
    }


def display_card_passes(card: Mapping, sel) -> bool:
    """The EDHRec-tab filter for one card dict: Pauper (``ever_common``) and the
    price cap (unknown price passes). No score, inclusion or deck rule."""
    if sel.pauper and not card.get("ever_common"):
        return False
    price = card.get("price_usd")
    if sel.price_max is not None and price is not None and price > sel.price_max:
        return False
    return True


def filter_display_cards(cards: Iterable[Mapping], sel) -> list:
    """The cards of an EDHRec-tab list that pass ``display_card_passes``, in
    order (a new list; the dicts are not copied or modified)."""
    return [c for c in cards if display_card_passes(c, sel)]
