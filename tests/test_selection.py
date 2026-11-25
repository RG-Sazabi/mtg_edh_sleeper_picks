"""services/selection.py: the Slept On rule and the EDHRec-tab filter, on
synthetic pools (the fixture bulk sample is too small to show fill behaviour)."""

import itertools
import random
from dataclasses import dataclass, field

import pytest

from services.analysis import SLEPT_ON_TYPE_SECTIONS
from services.selection import (
    Candidate,
    Join,
    display_card_passes,
    filter_display_cards,
    passes,
    select_slept_on,
)

LABELS = [label for label, _ in SLEPT_ON_TYPE_SECTIONS]


@dataclass(frozen=True)
class Sel:
    """Stand-in for pipeline.SelectionParams (selection reads attributes)."""

    n: int = 50
    price_max: float | None = None
    pauper: bool = False
    incl_cap: float = 0.10
    hide_in_deck: bool = True
    mute: frozenset = field(default_factory=frozenset)


@dataclass
class Ranking:
    order: list
    scores: list


def ranking_for(scores):
    order = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
    return Ranking(order, scores)


def synthetic_pool(size=5000, seed=7):
    rng = random.Random(seed)
    pool, scores, inclusion, deck = [], [], {}, set()
    for i in range(size):
        key = f"card {i}"
        if rng.random() < 0.97:
            sections = (rng.choice(LABELS),)
        elif rng.random() < 0.5:
            sections = ("Artifacts", "Lands")
        else:
            sections = ()
        price = None if rng.random() < 0.05 else round(rng.uniform(0.05, 40), 2)
        pool.append(
            Candidate(
                key=key,
                price_usd=price,
                ever_common=rng.random() < 0.01,
                sections=sections,
            )
        )
        scores.append(rng.uniform(-0.3, 1.0))
        if rng.random() < 0.08:
            inclusion[key] = rng.choice([0.0, 0.05, 0.1, 0.10000001, 0.3, 0.9])
        if rng.random() < 0.01:
            deck.add(key)
    return pool, scores, Join(inclusion=inclusion, deck=frozenset(deck))


def reference_ok(cand, score, sel, join):
    """Independent restatement of PRD 5.4 for the property tests."""
    if score <= 0:
        return False
    if sel.hide_in_deck and cand.key in join.deck:
        return False
    if sel.pauper and not cand.ever_common:
        return False
    if sel.price_max is not None and cand.price_usd is not None:
        if cand.price_usd > sel.price_max:
            return False
    if cand.key in join.inclusion and join.inclusion[cand.key] > sel.incl_cap:
        return False
    return True


POOL, BASE_SCORES, JOIN = synthetic_pool()
# A "mute" lowers every score carried by a muted feature; model it by knocking a
# random third of the pool down, some of them below zero.
_rng = random.Random(11)
MUTED_SCORES = [s - 0.5 if _rng.random() < 0.33 else s for s in BASE_SCORES]


@pytest.mark.parametrize(
    "pauper,price_max,incl_cap,hide_in_deck,muted,n",
    list(
        itertools.product(
            [False, True],
            [None, 0.5, 5.0],
            [0.0, 0.10, 1.0],
            [True, False],
            [False, True],
            [1, 10, 50, 100],
        )
    ),
)
def test_lists_fill_under_every_filter_combination(
    pauper, price_max, incl_cap, hide_in_deck, muted, n
):
    scores = MUTED_SCORES if muted else BASE_SCORES
    ranking = ranking_for(scores)
    sel = Sel(
        n=n,
        price_max=price_max,
        pauper=pauper,
        incl_cap=incl_cap,
        hide_in_deck=hide_in_deck,
    )
    result = select_slept_on(POOL, ranking, sel, JOIN, top_n=10)

    expected = [i for i in ranking.order if reference_ok(POOL[i], scores[i], sel, JOIN)]
    assert result["qualifying"] == len(expected)
    assert result["pool_size"] == len(POOL)
    assert result["top"] == expected[:10]
    assert len(result["top"]) == min(10, len(expected))

    by_label = {s["label"]: s for s in result["sections"]}
    for label in LABELS:
        want = [i for i in expected if label in POOL[i].sections]
        if not want:
            assert label not in by_label  # no heading for an empty section
            continue
        sec = by_label[label]
        assert sec["indices"] == want[:n]
        assert len(sec["indices"]) == min(n, len(want))
        assert sec["qualifying"] == len(want)
    assert [s["label"] for s in result["sections"]] == [
        lbl for lbl in LABELS if lbl in by_label
    ]
    for i in result["top"] + [i for s in result["sections"] for i in s["indices"]]:
        assert scores[i] > 0


def test_pauper_fills_top10_from_a_sparse_pool():
    # 1% commons: 50 qualify in 5,000 — Top 10 must still show 10.
    ranking = ranking_for(BASE_SCORES)
    result = select_slept_on(POOL, ranking, Sel(pauper=True), JOIN)
    assert len(result["top"]) == 10
    assert all(POOL[i].ever_common for i in result["top"])


def cand(**kw):
    base = dict(key="k", price_usd=1.0, ever_common=False, sections=("Instants",))
    base.update(kw)
    return Candidate(**base)


EMPTY = Join(inclusion={})


@pytest.mark.parametrize("score", [0.0, -0.1, float("nan")])
def test_non_positive_score_never_passes(score):
    assert not passes(cand(), score, Sel(), EMPTY)


def test_hide_in_deck():
    join = Join(inclusion={}, deck=frozenset({"k"}))
    assert not passes(cand(), 1.0, Sel(hide_in_deck=True), join)
    assert passes(cand(), 1.0, Sel(hide_in_deck=False), join)


def test_pauper_uses_ever_common():
    assert not passes(cand(ever_common=False), 1.0, Sel(pauper=True), EMPTY)
    assert passes(cand(ever_common=True), 1.0, Sel(pauper=True), EMPTY)


def test_unknown_price_passes_any_cap():
    assert passes(cand(price_usd=None), 1.0, Sel(price_max=0.0), EMPTY)
    assert passes(cand(price_usd=0.5), 1.0, Sel(price_max=0.5), EMPTY)
    assert not passes(cand(price_usd=0.51), 1.0, Sel(price_max=0.5), EMPTY)
    assert passes(cand(price_usd=999.0), 1.0, Sel(price_max=None), EMPTY)


def test_inclusion_cap_is_a_float_compare_on_cards_with_data_only():
    sel = Sel(incl_cap=0.10)
    assert passes(cand(), 1.0, sel, Join(inclusion={"k": 0.10}))
    # 10.9% used to pass a truncated-integer compare against 10.
    assert not passes(cand(), 1.0, sel, Join(inclusion={"k": 0.109}))
    assert passes(cand(key="off-page"), 1.0, sel, Join(inclusion={"k": 0.9}))


def test_inclusion_cap_zero_keeps_off_page_cards_only():
    sel = Sel(incl_cap=0.0)
    join = Join(inclusion={"on": 0.02, "zero": 0.0})
    assert not passes(cand(key="on"), 1.0, sel, join)
    assert passes(cand(key="off"), 1.0, sel, join)
    assert passes(cand(key="zero"), 1.0, sel, join)


def test_creature_only_under_creatures_and_multitype_in_each():
    pool = [
        cand(key="a", sections=("Creatures",)),
        cand(key="b", sections=("Artifacts", "Lands")),
        cand(key="c", sections=()),
    ]
    result = select_slept_on(pool, ranking_for([0.9, 0.8, 0.7]), Sel(), EMPTY)
    assert result["top"] == [0, 1, 2]
    got = {s["label"]: s["indices"] for s in result["sections"]}
    assert got == {"Creatures": [0], "Artifacts": [1], "Lands": [1]}


def test_display_filter_applies_pauper_and_price_only():
    cards = [
        {"name": "a", "ever_common": True, "price_usd": 0.2, "edhrec_inclusion": 0.9},
        {"name": "b", "ever_common": False, "price_usd": 0.2},
        {"name": "c", "ever_common": True, "price_usd": None},
        {"name": "d", "ever_common": True, "price_usd": 3.0},
    ]
    assert [c["name"] for c in filter_display_cards(cards, Sel())] == list("abcd")
    picked = filter_display_cards(cards, Sel(pauper=True, price_max=1.0))
    assert [c["name"] for c in picked] == ["a", "c"]
    assert picked[0] is cards[0]
    assert display_card_passes(cards[3], Sel(price_max=3.0))
