"""
Tag denylist policy (``services/tag_policy.py``, M1 WP-2b) on the fixture
hierarchy (the sample store carries all 4,608 Scryfall tags, so every rule can
be checked) and on small synthetic hierarchies. Offline and fast.
"""

import pytest

from services import tag_policy as tp


@pytest.fixture
def policy(loaded_bulk):
    tp.clear_cache()
    yield tp
    tp.clear_cache()


# --------------------------------------------------------------------------
# The rule list against the hierarchy
# --------------------------------------------------------------------------


def test_every_rule_matches_a_tag(policy):
    """Taxonomy drift: a renamed / re-parented tag must not silently disable a
    rule (PRD risk R10)."""
    assert policy.unmatched_rules() == []
    for rule in policy.DENY_RULES:
        assert policy.rule_matches(rule), rule


def test_unmatched_rules_reports_drift(policy, monkeypatch):
    gone = (
        tp.DenyRule("tag", "no-such-tag", "trivia", "x"),
        tp.DenyRule("subtree", "no-such-root", "trivia", "x"),
        tp.DenyRule("prefix", "zzz-no-such-prefix-", "trivia", "x"),
    )
    monkeypatch.setattr(tp, "DENY_RULES", tp.DENY_RULES + gone)
    assert policy.unmatched_rules() == list(gone)


def test_unmatched_rules_is_empty_without_a_hierarchy(monkeypatch):
    tp.clear_cache()
    monkeypatch.setattr(tp, "all_tags", lambda: ())
    assert tp.unmatched_rules() == []


def test_no_rule_reaches_a_must_stay_functional_tag(policy):
    tags = set(policy.all_tags())
    assert policy.MUST_STAY_FUNCTIONAL <= tags  # the guard list is current
    for rule in policy.DENY_RULES:
        hit = set(policy.rule_matches(rule)) & policy.MUST_STAY_FUNCTIONAL
        assert not hit, (rule, hit)
    assert not [t for t in policy.MUST_STAY_FUNCTIONAL if policy.is_denied(t)]


def test_functional_exceptions_override_a_denied_subtree(policy):
    for slug in policy.FUNCTIONAL_EXCEPTIONS:
        assert any(slug in policy.rule_matches(r) for r in policy.DENY_RULES), slug
        assert policy.deny_rule(slug) is None


@pytest.mark.parametrize(
    "slug, category",
    [
        ("cycle-ons-fetchland", "cycle"),  # depth 4, under the cycle root
        ("cycle-lci-landcycler", "cycle"),  # prefix: not attached to the root
        ("eponymous", "name"),
        ("alliteration", "name"),
        ("type-addition-phyrexian", "errata"),
        ("deprecated-legend-type", "errata"),
        ("cycle-one-draft-signpost", "cycle"),  # first matching rule wins
        ("counterspell-with-set-mechanic", "design"),
        ("mix-and-match", "design"),
        ("unique-type-line", "trivia"),
        ("unique-creature-type", "trivia"),
        ("dnd-character", "flavour"),
        ("unnoted-tracked-information", "bookkeeping"),
        # Functional, never denied:
        ("unique-counters-matter", None),  # why there is no "unique-" prefix rule
        ("counterspell", None),
        ("tapland", None),
        ("dual-land", None),
        ("fetchland", None),
        ("typal-goblin", None),
        ("name-matters", None),
        ("deprecated-mechanics", None),  # holds functional tags (delayed-cantrip)
        ("triggered-ability", None),  # borderline: stays on (decision Q4)
        ("virtual-vanilla", None),
        ("not-a-real-tag", None),
    ],
)
def test_deny_category(policy, slug, category):
    assert policy.deny_category(slug) == category


def test_feature_rule_only_applies_to_oracle_tags(policy):
    assert policy.feature_rule("otag:eponymous").category == "name"
    assert policy.feature_rule("otag:ramp") is None
    assert policy.feature_rule("sub:Cycle") is None
    assert policy.feature_rule("type:Land") is None


def test_rule_kinds_are_validated():
    with pytest.raises(ValueError):
        tp.DenyRule("regex", "x", "trivia", "x")


# --------------------------------------------------------------------------
# Functional parents (PRD 6.4)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "slug, parents",
    [
        # cycle-ons-fetchland -> cycle-fetchland (denied) -> fetchland
        ("cycle-ons-fetchland", {"fetchland"}),
        ("counterspell-with-set-mechanic", {"counterspell"}),
        ("cycle-rav-shockland", {"dual-land", "shockland"}),
        ("unique-evasion", {"evasion"}),
        ("eponymous", set()),  # every lineage denied
        ("ramp", set()),  # not denied
        ("not-a-real-tag", set()),
    ],
)
def test_functional_parents(policy, slug, parents):
    assert policy.functional_parents(slug) == parents


def test_functional_parents_walk_through_denied_ancestors(monkeypatch):
    parents = {
        "cycle": (),
        "cycle-land": ("cycle",),
        "cycle-deep-land": ("cycle-land", "tapland"),
        "cycle-deeper": ("cycle-deep-land",),
        "cycle-loop-a": ("cycle-loop-b", "ramp"),  # bad data: a parent cycle
        "cycle-loop-b": ("cycle-loop-a",),
        "tapland": (),
        "ramp": (),
    }
    monkeypatch.setattr(tp.bulk, "tag_parents_of", lambda s: parents.get(s, ()))
    tp.clear_cache()
    try:
        assert tp.functional_parents("cycle-deeper") == {"tapland"}
        assert tp.functional_parents("cycle-land") == set()
        assert tp.functional_parents("cycle-loop-b") == {"ramp"}
        assert tp.deny_category("cycle-loop-a") == "cycle"
        assert tp.functional_parents("tapland") == set()
    finally:
        tp.clear_cache()


# --------------------------------------------------------------------------
# Borderline families (evaluation only)
# --------------------------------------------------------------------------


def test_extra_rules_apply_only_inside_the_block(policy):
    assert not policy.is_denied("triggered-ability")
    rules = policy.BORDERLINE_FAMILIES["structure"] + policy.BORDERLINE_FAMILIES[
        "vanilla"
    ]
    with policy.extra_rules(rules):
        assert policy.deny_category("triggered-ability") == "structure"
        assert policy.deny_category("virtual-vanilla") == "vanilla"
        assert policy.deny_category("persist") is None  # exact tags only
        assert policy.deny_category("eponymous") == "name"
    assert not policy.is_denied("triggered-ability")
    assert not policy.is_denied("virtual-vanilla")


def test_startup_warns_about_unmatched_rules(monkeypatch, caplog):
    """PRD 6.2 / R10: a rule matching no tag is logged when the app warms up."""
    import app as app_module

    gone = tp.DenyRule("tag", "no-such-tag", "trivia", "x")
    monkeypatch.setattr(app_module.scryfall, "warm_up", lambda: None)
    monkeypatch.setattr(tp, "unmatched_rules", lambda: [gone])
    with caplog.at_level("WARNING"):
        app_module._warm_up_and_check_tags()
    assert "no-such-tag" in caplog.text
