"""
WP-2b scoring flags (``services/analysis.py``): denylist, basics exclusion,
functional-parent inheritance, identical-carrier collapse, square-root length
normalisation and shrinkage, each on hand-built scoring sets plus a few checks on
the fixture commanders and through the pipeline. Offline and fast.

Synthetic oracle tags (``zz-*``) are unknown to the hierarchy, so they sit at
depth 1 and are kept as themselves at every level; ``cycle-zz-*`` tags are
denied by the ``cycle-`` prefix rule.
"""

from math import log, sqrt

import pytest
from werkzeug.datastructures import MultiDict

from services import analysis, pipeline, tag_policy
from tests.helpers import edhrec_data
from tools import loo

Cfg = analysis.ScoringConfig


def _card(name, incl, syn, *tags, type_line="Creature — Elf"):
    return {
        "name": name,
        "edhrec_inclusion": incl,
        "edhrec_synergy": syn,
        "otags": list(tags),
        "type_line": type_line,
    }


def _feats(model, card):
    return model.canonical(analysis.raw_features(card, config=model.config))


@pytest.fixture
def policy(loaded_bulk):
    tag_policy.clear_cache()
    yield
    tag_policy.clear_cache()


@pytest.fixture
def atraxa(loaded_bulk):
    """Atraxa's page cards and candidates on the sample store."""
    return loo.prepare_commander(edhrec_data("atraxa-praetors-voice"))


# --------------------------------------------------------------------------
# The original config (every WP-2b flag off) adds no keys
# --------------------------------------------------------------------------


def test_default_rows_carry_no_wp2b_keys(policy):
    cards = [_card(f"c{i}", 0.5, 0.3, "zz-a") for i in range(3)]
    (row,) = analysis.build_model(cards, config=Cfg()).stats
    assert set(row) == {"feature", "kind", "name", "support", "p_x", "p_b", "lift",
                        "weight"}
    assert analysis.build_model(cards, config=Cfg()).default_inactive == frozenset()


# --------------------------------------------------------------------------
# 1a: denylist and basics
# --------------------------------------------------------------------------

DENY = Cfg(apply_denylist=True)


def _deny_set():
    return [_card(f"c{i}", 0.6, 0.4, "ramp", "eponymous") for i in range(4)] + [
        _card(f"d{i}", 0.3, 0.1, "ramp") for i in range(3)
    ]


def test_denied_features_are_default_inactive_not_deleted(policy):
    plain = analysis.build_model(_deny_set(), config=Cfg())
    model = analysis.build_model(_deny_set(), config=DENY)
    assert dict(model.weights) == dict(plain.weights)  # weights unchanged
    rows = {r["feature"]: r for r in model.stats}
    assert rows["otag:eponymous"]["denied"] is True
    assert rows["otag:eponymous"]["deny_category"] == "name"
    assert rows["otag:eponymous"]["deny_reason"]
    assert rows["otag:ramp"]["denied"] is False
    assert rows["otag:ramp"]["deny_category"] == rows["otag:ramp"]["deny_reason"] == ""
    assert model.default_inactive == {"otag:eponymous"}

    both = _feats(model, _card("x", 0, 0, "ramp", "eponymous"))
    w = model.weights
    assert model.score_features(both) == w["otag:ramp"]
    assert model.breakdown_features(both) == [("otag:ramp", w["otag:ramp"])]
    # Re-enabled with the same mechanism as any toggle (pipeline: allow=).
    assert model.score_features(both, frozenset()) == pytest.approx(
        w["otag:ramp"] + w["otag:eponymous"]
    )


def test_allow_changes_scores_for_carriers_only(policy, atraxa):
    model = analysis.build_model(atraxa.page_cards, config=DENY)
    denied = [r["feature"] for r in model.stats if r["denied"]]
    assert denied and set(denied) == model.default_inactive
    top = max(denied, key=lambda f: model.weights[f])
    allowed = model.default_inactive - {top}
    changed = carriers = 0
    for card in atraxa.candidates:
        feats = _feats(model, card)
        moved = model.score_features(feats) != model.score_features(feats, allowed)
        assert moved == (top in feats), card["name"]
        changed += moved
        carriers += top in feats
    assert changed == carriers > 0


def test_no_denied_feature_in_any_default_breakdown(policy, atraxa):
    model = analysis.build_model(atraxa.page_cards, config=DENY)
    for card in atraxa.candidates + atraxa.page_cards:
        for f, _ in model.breakdown_features(_feats(model, card)):
            assert tag_policy.feature_rule(f) is None, (card["name"], f)


def test_basics_are_excluded_from_estimation(policy):
    basics = [
        _card(n, 0.9, 0.1, "eponymous", "zz-mana", type_line=f"Basic Land — {n}")
        for n in ("Forest", "Island", "Swamp")
    ]
    others = [_card(f"c{i}", 0.4, 0.2, "zz-mana") for i in range(3)]
    kept = analysis.build_model(basics + others, config=Cfg())
    dropped = analysis.build_model(
        basics + others, config=Cfg(exclude_basics_from_estimation=True)
    )
    assert "otag:eponymous" in kept.weights
    assert "otag:eponymous" not in dropped.weights
    plain = analysis.build_model(others, config=Cfg())
    assert dropped.weights["otag:zz-mana"] == plain.weights["otag:zz-mana"]
    # Snow basics are basics; a nonbasic land with a basic land type is not.
    assert analysis._is_basic_land({"type_line": "Basic Snow Land — Forest"})
    assert not analysis._is_basic_land({"type_line": "Land — Forest Island"})


def test_atraxa_eponymous_is_carried_only_by_basics(policy, atraxa):
    """PRD 1a acceptance: Atraxa's eponymous weight came from four basic lands."""
    plain = analysis.build_model(atraxa.page_cards, config=Cfg())
    assert "otag:eponymous" in plain.weights
    model = analysis.build_model(
        atraxa.page_cards, config=Cfg(exclude_basics_from_estimation=True)
    )
    assert "otag:eponymous" not in model.weights


# --------------------------------------------------------------------------
# 1b: inherit functional parents
# --------------------------------------------------------------------------

INHERIT = Cfg(inherit_functional_parents=True)


@pytest.mark.parametrize("level", ["Broad", "Balanced", "Fine"])
def test_cycle_fetchland_inherits_fetchland_at_every_level(policy, level):
    card = {"otags": ["cycle-ons-fetchland"]}
    plain = analysis.raw_features(card, level=level, config=Cfg())
    inherited = analysis.raw_features(card, level=level, config=INHERIT)
    # At Broad (depth 2) plain capping already reaches fetchland through the
    # rollup; at Balanced / Fine the denied cycle-fetchland was the only route.
    assert ("otag:fetchland" in plain) == (level == "Broad")
    assert "otag:fetchland" in inherited
    assert set(plain) <= set(inherited)  # the denied feature itself is kept


@pytest.mark.parametrize("level", ["Broad", "Balanced", "Fine"])
def test_set_mechanic_counterspell_inherits_counterspell(policy, level):
    card = {"otags": ["counterspell-with-set-mechanic"]}
    assert "otag:counterspell" not in analysis.raw_features(card, level=level,
                                                            config=Cfg())
    assert "otag:counterspell" in analysis.raw_features(card, level=level,
                                                        config=INHERIT)


def test_inheritance_leaves_functional_tags_alone(policy):
    card = {"otags": ["ramp", "tapland"], "type_line": "Land"}
    assert analysis.raw_features(card, config=INHERIT) == analysis.raw_features(
        card, config=Cfg()
    )


# --------------------------------------------------------------------------
# 2: collapse identical carrier sets
# --------------------------------------------------------------------------

COLLAPSE = Cfg(collapse_identical=True)


def _collapse_set():
    # zz-alpha / zz-beta / cycle-zz-twin share carriers c0-c3; zz-gamma differs.
    return [
        _card(f"c{i}", 0.5 + 0.05 * i, 0.3, "zz-alpha", "zz-beta", "cycle-zz-twin",
              "zz-gamma" if i < 3 else "zz-solo")
        for i in range(4)
    ] + [_card("e", 0.2, 0.0, "zz-gamma")]


def test_identical_carriers_form_one_group(policy):
    plain = analysis.build_model(_collapse_set(), config=Cfg())
    model = analysis.build_model(_collapse_set(), config=COLLAPSE)
    members = ["otag:cycle-zz-twin", "otag:zz-alpha", "otag:zz-beta"]
    (row,) = [r for r in model.stats if len(r["members"]) > 1]
    assert row["members"] == members
    assert row["feature"] == "otag:cycle-zz-twin"  # first member (no denylist)
    w = plain.weights["otag:zz-alpha"]
    assert plain.weights["otag:zz-beta"] == plain.weights["otag:cycle-zz-twin"] == w
    assert all(model.weights[m] == w for m in members)
    assert len(model.stats) == len(plain.stats) - 2
    assert model.group_members("otag:zz-beta") == tuple(members)
    assert model.group_members("otag:zz-gamma") == ("otag:zz-gamma",)

    every = _feats(model, _card("x", 0, 0, "zz-alpha", "zz-beta", "cycle-zz-twin"))
    assert plain.score_features(every) == pytest.approx(3 * w)
    assert model.score_features(every) == w  # one fact, counted once
    assert model.breakdown_features(every) == [("otag:cycle-zz-twin", w)]
    beta = _feats(model, _card("y", 0, 0, "zz-beta"))
    # Named by a member the card carries, never by one it lacks.
    assert model.breakdown_features(beta) == [("otag:zz-beta", w)]


def test_collapsed_mutes_act_per_member(policy):
    model = analysis.build_model(_collapse_set(), config=COLLAPSE)
    w = model.weights["otag:zz-alpha"]
    both = _feats(model, _card("x", 0, 0, "zz-alpha", "zz-beta"))
    assert model.score_features(both, frozenset({"otag:zz-alpha"})) == w
    assert model.breakdown_features(both, frozenset({"otag:zz-alpha"})) == [
        ("otag:zz-beta", w)
    ]
    assert model.score_features(both, frozenset({"otag:zz-alpha", "otag:zz-beta"})) == 0


def test_collapsed_group_with_denied_member(policy):
    model = analysis.build_model(
        _collapse_set(), config=Cfg(collapse_identical=True, apply_denylist=True)
    )
    (row,) = [r for r in model.stats if len(r["members"]) > 1]
    assert row["feature"] == "otag:zz-alpha"  # first non-denied member
    assert row["denied"] is False and row["deny_category"] == ""
    assert row["denied_members"] == ["otag:cycle-zz-twin"]
    assert model.default_inactive == {"otag:cycle-zz-twin"}
    w = model.weights["otag:zz-alpha"]
    twin = _feats(model, _card("x", 0, 0, "cycle-zz-twin"))
    assert model.score_features(twin) == 0  # only a denied member
    assert model.score_features(twin, frozenset()) == w  # allow= re-enables it
    pair = _feats(model, _card("y", 0, 0, "cycle-zz-twin", "zz-beta"))
    # Re-enabling a denied tag that duplicates an active one adds nothing.
    assert model.score_features(pair) == model.score_features(pair, frozenset()) == w


def test_fully_denied_group_is_denied(policy):
    cards = [_card(f"c{i}", 0.5, 0.2, "cycle-zz-a", "cycle-zz-b", "zz-keep")
             for i in range(3)] + [_card("d", 0.4, 0.1, "zz-keep")]
    model = analysis.build_model(
        cards, config=Cfg(collapse_identical=True, apply_denylist=True)
    )
    rows = {r["feature"]: r for r in model.stats}
    group = rows["otag:cycle-zz-a"]
    assert group["members"] == ["otag:cycle-zz-a", "otag:cycle-zz-b"]
    assert group["denied"] is True and group["deny_category"] == "cycle"
    assert model.default_inactive == {"otag:cycle-zz-a", "otag:cycle-zz-b"}


def test_ur_dragon_roll_d20_and_ancient_dragon_cycle_collapse(loaded_bulk):
    """PRD step 2: The Ur-Dragon's roll-d20 and cycle-clb-ancient-dragon share
    their five carriers. (dnd-monster, named in the PRD too, has six carriers
    on the 2026-11-25 data, so it stays its own row.)"""
    cmd = loo.prepare_commander(edhrec_data("the-ur-dragon"))
    model = analysis.build_model(cmd.page_cards, config=COLLAPSE)
    group = model.group_members("otag:roll-d20")
    assert group == ("otag:cycle-clb-ancient-dragon", "otag:roll-d20")
    rows = [r for r in model.stats if "otag:roll-d20" in r["members"]]
    assert len(rows) == 1
    card = {"otags": ["roll-d20", "cycle-clb-ancient-dragon"]}
    assert model.score(card) == model.weights["otag:roll-d20"]


# --------------------------------------------------------------------------
# 3: square-root length normalisation
# --------------------------------------------------------------------------


@pytest.mark.parametrize("collapse", [False, True])
def test_sqrt_matches_the_harness_reference(policy, atraxa, collapse):
    base = Cfg(apply_denylist=True, collapse_identical=collapse)
    plain = analysis.build_model(atraxa.page_cards, config=base)
    model = analysis.build_model(
        atraxa.page_cards, config=Cfg(apply_denylist=True, collapse_identical=collapse,
                                      length_norm="sqrt")
    )
    assert dict(model.weights) == dict(plain.weights)
    checked = 0
    for card in atraxa.candidates:
        feats = _feats(model, card)
        assert model.score_features(feats) == pytest.approx(
            loo.reference_sqrt_score(plain, feats), abs=1e-9
        )
        if len(model.breakdown_features(feats)) >= 2:
            # A muted feature leaves k as well as the sum.
            muted = model.default_inactive | {model.breakdown_features(feats)[0][0]}
            rest = model.breakdown_features(feats, muted)
            assert model.score_features(feats, muted) == pytest.approx(
                sum(w for _, w in rest) / sqrt(len(rest)), abs=1e-9
            )
            assert model.score_features(feats, muted) == pytest.approx(
                loo.reference_sqrt_score(plain, feats, muted), abs=1e-9
            )
            checked += 1
    assert checked > 50
    assert model.score_features(()) == 0.0


# --------------------------------------------------------------------------
# 4: shrinkage
# --------------------------------------------------------------------------


def test_shrinkage_formula(policy):
    cards = [
        _card("a", 0.60, 0.40, "zz-x", "zz-y"),
        _card("b", 0.50, 0.20, "zz-x", "zz-y"),
        _card("c", 0.40, 0.30, "zz-x", "zz-y"),
        _card("d", 0.10, 0.00, "zz-y"),
    ]
    kappa = 2.0
    model = analysis.build_model(cards, config=Cfg(shrinkage_kappa=kappa))
    incl = [0.60, 0.50, 0.40, 0.10]
    base = [0.20, 0.30, 0.10, 0.10]
    i_bar, b_bar = sum(incl) / 4, sum(base) / 4
    rows = {r["feature"]: r for r in model.stats}
    p_x = (sum(incl[:3]) + kappa * i_bar) / (3 + kappa)
    p_b = (sum(base[:3]) + kappa * b_bar) / (3 + kappa)
    assert rows["otag:zz-x"]["p_x"] == pytest.approx(p_x)
    assert rows["otag:zz-x"]["p_b"] == pytest.approx(p_b)
    assert rows["otag:zz-x"]["weight"] == pytest.approx(p_x * log(p_x / p_b))
    assert rows["otag:zz-x"]["support"] == 3
    # kappa = 0 is the plain model, exactly.
    assert analysis.build_model(cards, config=Cfg(shrinkage_kappa=0.0)).stats == (
        analysis.build_model(cards, config=Cfg()).stats
    )
    # A huge kappa pulls every lift to the page-wide lift log(i_bar / b_bar).
    flat = analysis.build_model(cards, config=Cfg(shrinkage_kappa=1e9))
    for row in flat.stats:
        assert row["lift"] == pytest.approx(log(i_bar / b_bar), rel=1e-6)
    with pytest.raises(ValueError):
        analysis.build_model(cards, config=Cfg(shrinkage_kappa=-1.0))


def test_shrinkage_uses_the_estimation_set_after_basics(policy):
    basic = _card("Forest", 0.9, 0.0, "zz-x", type_line="Basic Land — Forest")
    cards = [_card(f"c{i}", 0.4, 0.2, "zz-x") for i in range(3)]
    cfg = Cfg(shrinkage_kappa=3.0, exclude_basics_from_estimation=True)
    assert analysis.build_model(cards + [basic], config=cfg).stats == (
        analysis.build_model(cards, config=cfg).stats
    )


# --------------------------------------------------------------------------
# Through the pipeline (DEFAULT_CONFIG patched; the shipped default is untouched)
# --------------------------------------------------------------------------

FULL = Cfg(apply_denylist=True, inherit_functional_parents=True,
           exclude_basics_from_estimation=True, collapse_identical=True,
           length_norm="sqrt")


def _resolve(query=""):
    from urllib.parse import parse_qsl

    args = MultiDict(parse_qsl(query))
    view, warnings = pipeline.parse_view_params("atraxa-praetors-voice", args)
    sel = pipeline.parse_selection_params(args)
    return pipeline.resolve(view, sel, warnings=warnings)


def test_pipeline_honours_denylist_and_collapse(policy, fake_http, monkeypatch):
    monkeypatch.setattr(analysis, "DEFAULT_CONFIG", FULL)
    base = _resolve()
    model = base.model
    assert model.config == FULL
    assert base.inactive == model.default_inactive and model.default_inactive
    shown = base.slept_on()["top"]
    assert shown
    for card in shown:
        assert card["buzzword_score"] > 0
        assert not [f for f, _ in card["contrib"] if tag_policy.feature_rule(f)]

    # allow= re-enables a denied feature; the cached re-rank equals a full
    # re-score of every candidate under the new inactive set.
    top_denied = max(model.default_inactive, key=lambda f: abs(model.weights[f]))
    allowed = _resolve(f"allow={top_denied}")
    assert allowed.inactive == model.default_inactive - {top_denied}
    assert allowed.ranking is not base.ranking
    expected = [model.score_features(f, allowed.inactive) for f in base.pool.feats]
    assert list(allowed.ranking.scores) == expected

    # Muting one member of a collapsed group, also exact.
    grouped = [r for r in model.stats if len(r.get("members", ())) > 1]
    if grouped:
        member = grouped[0]["members"][-1]
        muted = _resolve(f"mute={member}")
        expected = [model.score_features(f, muted.inactive) for f in base.pool.feats]
        assert list(muted.ranking.scores) == expected
