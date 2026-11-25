"""
Oracle-tag policy: which Scryfall oracle tags describe the *card* (its name, set
or cycle membership, errata history, product role, design taxonomy, flavour)
rather than what the card *does* in a game (Milestone 1 WP-2b, PRD section 6).

A denied tag is not deleted. ``analysis.build_model`` (with
``ScoringConfig.apply_denylist``) keeps its weight and its Diagnostics row, marks
the row ``denied`` with this module's category and reason, and puts the feature
in ``model.default_inactive``: it is muted by default and the user can switch it
back on (``allow=``), exactly like any other Diagnostics toggle.

How a tag gets on the list (PRD 6.2) -- all three must hold:

1. About the card, not the game: its definition concerns the card's name, set /
   cycle / product membership, errata or templating history, design taxonomy,
   rules trivia or a flavour reference.
2. Nothing cares about it: no black-border card mechanically refers to the
   property (``typal-*``, ``name-matters`` and legendary-matters tags stay).
3. Not denied for frequency: very common or very rare is never a reason.

A denied tag may still be a card's only route to a functional fact (a land in a
``cycle-*`` tag is often only reachable as ``tapland`` / ``dual-land`` through
it). ``functional_parents`` returns the nearest non-denied ancestors of a denied
tag; ``analysis.raw_features`` adds them when
``ScoringConfig.inherit_functional_parents`` is on (PRD 6.4, step 1b).

Pure data plus pure functions over ``services.bulk``'s hierarchy accessors,
memoised per loaded bulk store (a refresh or a test store swap starts afresh).
No file or network I/O of its own.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass

from services import bulk

RULE_KINDS = ("subtree", "prefix", "tag")


@dataclass(frozen=True)
class DenyRule:
    """
    One deny rule. ``kind``: ``"subtree"`` (``value`` and every descendant),
    ``"prefix"`` (every slug starting with ``value``) or ``"tag"`` (exactly
    ``value``). ``category`` is the Diagnostics badge, ``reason`` the one-line
    justification shown next to it.
    """

    kind: str
    value: str
    category: str
    reason: str

    def __post_init__(self):
        if self.kind not in RULE_KINDS:
            raise ValueError(f"unknown DenyRule kind {self.kind!r}")


def _tags(category: str, reason: str, *slugs: str) -> tuple[DenyRule, ...]:
    return tuple(DenyRule("tag", s, category, reason) for s in slugs)


def _subtrees(category: str, reason: str, *slugs: str) -> tuple[DenyRule, ...]:
    return tuple(DenyRule("subtree", s, category, reason) for s in slugs)


# Order matters only for reporting: the first matching rule names a tag's
# category and reason. Match counts on the 2026-11-25 snapshot are in the WP-2b
# report; every rule was reviewed against the tags it actually reaches.
DENY_RULES: tuple[DenyRule, ...] = (
    # --- cycle -------------------------------------------------------------
    DenyRule("subtree", "cycle", "cycle",
             "Cycle membership is set design, not what the card does"),
    DenyRule("prefix", "cycle-", "cycle",
             "Cycle tag not attached to the cycle root"),
    # --- name --------------------------------------------------------------
    DenyRule("subtree", "card-names", "name",
             "About the card's name (alliteration, puns, eponymous, ...)"),
    *_tags("name", "Named after a real person or thing", "vanity-card"),
    # --- errata / templating history ----------------------------------------
    *_subtrees("errata", "Printed type line or keyword wording was later updated",
               "type-errata", "keyword-errata", "deprecated-card-types"),
    *_tags("errata", "Errata, templating or token-printing history",
           "token-errata", "day-zero-errata", "notorious-templating",
           "old-banish-templating", "phyrexian-token", "token-without-a-card",
           "unprinted-token", "counts-as-a-type"),
    # --- product role ------------------------------------------------------
    *_subtrees("product", "Product or packaging role, not a game function",
               "draft-signpost", "face-commander", "alt-commander", "helper-card",
               "unstable-variant"),
    *_tags("product", "Product, designer or print-run trivia",
           "guest-designer", "invitational-card", "great-designer-search-3",
           "legends-retold", "playtest-forecast", "potentially-black-border",
           "paper-compatible", "digital-to-paper", "commander-set-booster-cards",
           "planeswalker-deck-face-card"),
    # --- design taxonomy ---------------------------------------------------
    *_subtrees("design", "Design template; the effect itself is tagged separately",
               "staple-with-set-s-mechanic"),
    *_tags("design", "Design commentary, not a game function",
           "mix-and-match", "references-keyword", "mechanical-foreshadow",
           "mirrored-knight", "breaks-ktk-morph-rule", "keyword-soup",
           "un-forecast", "color-break", "un-design"),
    # --- trivia --------------------------------------------------------------
    *_subtrees("trivia", "Uniqueness trivia about the printed card",
               "unique-type-line", "unique-mana-cost"),
    # Exact tags, not a "unique-" prefix: unique-counters-matter is functional.
    *_tags("trivia", "Uniqueness trivia about the printed card",
           "unique-token", "unique-counter", "unique-cr-reference",
           "unique-keyword", "unique-p-t", "unique-token-type",
           "unique-type-exclusion", "unique-enchant-target",
           "unique-noncreature-token", "unique-protection", "unique-evasion"),
    *_tags("trivia", "Rules trivia about how the card reads or is ruled",
           "fun-ruling", "rules-nightmare", "sneaky-self-trigger",
           "that-s-how-the-game-works", "cr-107-3f-x-card"),
    # --- flavour -----------------------------------------------------------
    *_subtrees("flavour", "Flavour reference (Dungeons & Dragons)", "dnd"),
    *_tags("flavour", "Flavour or storyline reference",
           "40k-model", "multi-character-card", "usg-storyline-in-cards",
           "tmp-storyline-in-cards", "sth-storyline-in-cards",
           "wth-storyline-in-cards", "exo-storyline-in-cards", "meme",
           "star-trek-episode-saga"),
    # --- bookkeeping ---------------------------------------------------------
    *_tags("bookkeeping", "Rules bookkeeping, not a strategy",
           "unnoted-tracked-information"),
)

# Borderline families (PRD 6.3 notes, customer Q4): NOT applied. Decision
# 2026-11-25: they stay on unless the evaluation shows denying them helps, and
# that call is the PM's. ``tools/eval_scoring.py --extra-deny <family>``
# evaluates a family as an extra candidate through ``extra_rules``.
BORDERLINE_FAMILIES: dict[str, tuple[DenyRule, ...]] = {
    # Exact tags: children such as persist / renown (under
    # intervening-if-clause) are functional.
    "structure": _tags(
        "structure", "Generic rules structure, not a strategy",
        "triggered-ability", "activated-ability", "intervening-if-clause",
        "single-target-instant-sorcery",
    ),
    "vanilla": (
        DenyRule("subtree", "flavors-of-vanilla", "vanilla",
                 "Complexity descriptor (no or only keyword abilities)"),
        *_tags("vanilla", "Complexity descriptor (no or only keyword abilities)",
               "vanilla-aura", "french-vanilla-aura", "vanilla-equipment",
               "french-vanilla-equipment"),
    ),
}

# Tags inside a denied subtree that nevertheless describe what a card does.
# They are never denied (an override, each with a reason), so a functional tag
# that Scryfall happens to file under a cycle keeps scoring.
FUNCTIONAL_EXCEPTIONS: dict[str, str] = {
    "tricycle-land": "Lands that tap for three colours and cycle (also a tapland)",
}

# Canonical functional tags no rule may reach (a guard checked by
# tests/test_tag_policy.py, not an override): if a rule ever matches one of
# these, the rule is too broad.
MUST_STAY_FUNCTIONAL: frozenset[str] = frozenset({
    "ramp", "mana-rock", "mana-dork", "spot-removal", "sweeper", "counterspell",
    "draw-engine", "card-advantage", "tutor", "tapland", "dual-land",
    "conditional-tapland", "fetchland", "rainbow-land", "utility-land",
    "evasion", "anthem", "lifegain", "giant-growth", "combat-trick", "modal",
    "counters-matter", "unique-counters-matter", "synergy-token", "typal-goblin",
    "typal-dragon", "name-matters", "synergy-legendary", "synergy-artifact",
    "banish", "threaten", "disenchant-naturalize", "hand-disruption",
    "triggered-ability", "activated-ability",
})


# --------------------------------------------------------------------------
# Memo (per loaded store)
# --------------------------------------------------------------------------


class _Memo:
    def __init__(self, store):
        self.store = store
        self.rule: dict[str, DenyRule | None] = {}
        self.roots: dict[str, frozenset[str]] = {}
        self.parents: dict[str, frozenset[str]] = {}


_memo = _Memo(None)
_memo_lock = threading.Lock()
_SUBTREE_ROOTS = frozenset(r.value for r in DENY_RULES if r.kind == "subtree")


def _state() -> _Memo:
    """The memo for the currently loaded store (bulk.ensure_loaded first, so a
    first call never memoises an empty hierarchy)."""
    global _memo
    bulk.ensure_loaded()
    store = bulk._store
    memo = _memo
    if memo.store is not store:
        with _memo_lock:
            if _memo.store is not store:
                _memo = _Memo(store)
            memo = _memo
    return memo


def clear_cache() -> None:
    """Forget every memoised answer (tests that patch the hierarchy)."""
    global _memo
    with _memo_lock:
        _memo = _Memo(None)


@contextmanager
def extra_rules(rules: Iterable[DenyRule]):
    """
    Evaluation only (``tools/eval_scoring.py --extra-deny``): deny ``rules`` in
    addition to ``DENY_RULES`` inside the ``with`` block, then restore. Not
    thread-safe; never used by the app.
    """
    global DENY_RULES, _SUBTREE_ROOTS
    saved = DENY_RULES, _SUBTREE_ROOTS
    DENY_RULES = saved[0] + tuple(rules)
    _SUBTREE_ROOTS = frozenset(r.value for r in DENY_RULES if r.kind == "subtree")
    clear_cache()
    try:
        yield DENY_RULES
    finally:
        DENY_RULES, _SUBTREE_ROOTS = saved
        clear_cache()


def _subtree_roots(slug: str, memo: _Memo, stack: frozenset[str]) -> frozenset[str]:
    """The denied subtree roots that are ``slug`` or one of its ancestors."""
    cached = memo.roots.get(slug)
    if cached is not None:
        return cached
    if slug in stack:  # bad hierarchy data: a parent cycle
        return frozenset()
    found = {slug} & _SUBTREE_ROOTS
    for parent in bulk.tag_parents_of(slug):
        found |= _subtree_roots(parent, memo, stack | {slug})
    result = frozenset(found)
    memo.roots[slug] = result
    return result


def _match(slug: str, memo: _Memo) -> DenyRule | None:
    if slug in FUNCTIONAL_EXCEPTIONS:
        return None
    roots = None
    for rule in DENY_RULES:
        if rule.kind == "tag":
            if slug == rule.value:
                return rule
        elif rule.kind == "prefix":
            if slug.startswith(rule.value):
                return rule
        else:
            if roots is None:
                roots = _subtree_roots(slug, memo, frozenset())
            if rule.value in roots:
                return rule
    return None


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------


def deny_rule(slug: str) -> DenyRule | None:
    """The first rule in ``DENY_RULES`` that denies oracle tag ``slug``, or
    ``None`` (functional, unknown, or a ``FUNCTIONAL_EXCEPTIONS`` tag)."""
    memo = _state()
    if slug in memo.rule:
        return memo.rule[slug]
    rule = _match(slug, memo)
    memo.rule[slug] = rule
    return rule


def deny_category(slug: str) -> str | None:
    """The deny category of oracle tag ``slug`` (e.g. ``"cycle"``), or None."""
    rule = deny_rule(slug)
    return rule.category if rule else None


def is_denied(slug: str) -> bool:
    return deny_rule(slug) is not None


def feature_rule(feature: str) -> DenyRule | None:
    """``deny_rule`` for a namespaced feature id: only ``otag:`` features can be
    denied (PRD 6.4: levels and the denylist do not apply to type features)."""
    kind, _, name = feature.partition(":")
    return deny_rule(name) if kind == "otag" else None


def functional_parents(slug: str) -> frozenset[str]:
    """
    For a denied tag: its nearest non-denied ancestors, walking up through
    denied ones (``cycle-ons-fetchland`` -> ``cycle-fetchland`` (denied) ->
    ``fetchland``). Empty for a tag that is not denied and for a denied tag
    whose every lineage is denied. Cycle-guarded.
    """
    memo = _state()
    cached = memo.parents.get(slug)
    if cached is not None:
        return cached
    if deny_rule(slug) is None:
        result: frozenset[str] = frozenset()
    else:
        found: set[str] = set()
        seen: set[str] = {slug}
        stack = list(bulk.tag_parents_of(slug))
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            if deny_rule(cur) is None:
                found.add(cur)
            else:
                stack.extend(bulk.tag_parents_of(cur))
        result = frozenset(found)
    memo.parents[slug] = result
    return result


def all_tags() -> tuple[str, ...]:
    """Every oracle-tag slug in the loaded hierarchy, sorted.

    Reads the store's parent map directly: ``services.bulk`` has no public
    "list every tag" accessor (requested in the WP-2b report)."""
    bulk.ensure_loaded()
    return tuple(sorted(bulk._store.tag_parents))


def rule_matches(rule: DenyRule, tags=None) -> list[str]:
    """The tags ``rule`` matches in the loaded hierarchy (before exceptions and
    before rule precedence), sorted."""
    tags = all_tags() if tags is None else tags
    if rule.kind == "tag":
        return [t for t in tags if t == rule.value]
    if rule.kind == "prefix":
        return [t for t in tags if t.startswith(rule.value)]
    memo = _state()
    return [t for t in tags if rule.value in _subtree_roots(t, memo, frozenset())]


def unmatched_rules() -> list[DenyRule]:
    """
    Taxonomy-drift check: the rules that match no tag in the loaded hierarchy
    (a Scryfall rename or re-parenting silently disables a rule otherwise).
    ``[]`` while the store is not loaded (nothing to check against).
    """
    tags = all_tags()
    if not tags:
        return []
    names = set(tags)
    out = []
    for rule in DENY_RULES:
        if rule.kind in ("tag", "subtree"):
            hit = rule.value in names
        else:
            hit = any(t.startswith(rule.value) for t in tags)
        if not hit:
            out.append(rule)
    return out


def denied_tags() -> dict[str, DenyRule]:
    """``{slug: rule}`` for every denied tag in the loaded hierarchy."""
    out = {}
    for slug in all_tags():
        rule = deny_rule(slug)
        if rule is not None:
            out[slug] = rule
    return out
