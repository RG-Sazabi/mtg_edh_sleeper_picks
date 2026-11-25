"""
Offline tests for the leave-one-out evaluation harness (``tools/loo.py``) on the
fixture bulk sample: smoke, determinism, incremental == full recomputation, the
cycle hold-out, the reference square-root normalisation, spec parsing and the gate
on synthetic results. The real-cache gate lives in ``tests/eval/``.
"""

from math import sqrt

import pytest

from services import analysis
from tests.helpers import edhrec_data
from tools import loo

SQRT = loo.EvalSpec(ref_length_norm="sqrt")


def _rows(result):
    return [(r["name"], r["score"], r["pct"], r["dropped"]) for r in result["cards"]]


# --------------------------------------------------------------------------
# Smoke and determinism
# --------------------------------------------------------------------------


def test_run_commander_smoke(loaded_bulk):
    res = loo.run_commander(edhrec_data("atraxa-praetors-voice"),
                            analysis.DEFAULT_CONFIG)
    cards = res["cards"]
    assert res["name"] == "Atraxa, Praetors' Voice"
    assert res["n_page"] == len(cards) > 100
    assert res["n_candidates"] > 100
    assert res["missing_from_bulk"] == []
    assert all(0.0 <= r["pct"] <= 1.0 for r in cards)
    assert res["n_hi"] == sum(r["hi"] for r in cards) > 0
    assert res["n_lo"] == sum(r["lo"] for r in cards) > 0
    assert all(r["synergy"] >= res["synergy_q3"] for r in cards if r["hi"])
    assert 0 <= res["hi_top1"] <= res["hi_top5"] <= res["n_hi"]
    assert res["hi_top5_share"] == res["hi_top5"] / res["n_hi"]
    assert res["auc"] == pytest.approx(sum(r["pct"] for r in cards) / len(cards))
    assert 0.0 <= res["pos_weight_share_support_le5"] <= 1.0
    assert -1.0 <= res["spearman_score_vs_nfeatures"] <= 1.0
    assert -1.0 <= res["spearman_vs_synergy"] <= 1.0
    # A held-out card is scored by a model that never saw it.
    assert all(r["dropped"] == 1 for r in cards)


def test_raw_payload_and_parsed_page_agree(loaded_bulk):
    from tests.helpers import edhrec_page

    a = loo.run_commander(edhrec_page("krenko-mob-boss"), analysis.DEFAULT_CONFIG)
    b = loo.run_commander(edhrec_data("krenko-mob-boss"), analysis.DEFAULT_CONFIG)
    assert _rows(a) == _rows(b)


def test_candidates_exclude_page_cards_commander_and_basics(loaded_bulk):
    cmd = loo.prepare_commander(edhrec_data("the-ur-dragon"))
    page = {analysis.normalize_name(c["name"]) for c in cmd.page_cards}
    names = {analysis.normalize_name(c["name"]) for c in cmd.candidates}
    assert not names & page
    assert "the ur-dragon" not in names
    assert not any("Basic" in c["type_line"] for c in cmd.candidates)
    assert all(c["otags"] or c["type_line"] for c in cmd.page_cards)


def _strip_timing(panel):
    for entry in panel["configs"].values():
        entry.pop("seconds")
        for res in entry["commanders"].values():
            res.pop("seconds")
    return panel


def test_run_panel_is_deterministic(loaded_bulk):
    # Two commanders keep the offline suite fast (Krenko is the cheapest; Vazi
    # has cycle-mates); the eval test runs the whole panel on the real cache.
    slugs = ("krenko-mob-boss", "vazi-keen-negotiator")
    configs = {"baseline": analysis.DEFAULT_CONFIG, "sqrt": SQRT}
    first = _strip_timing(loo.run_panel(configs, slugs=slugs, holdout="cycle"))
    second = _strip_timing(loo.run_panel(configs, slugs=slugs, holdout="cycle"))
    assert first == second
    assert list(first["configs"]["baseline"]["commanders"]) == list(slugs)
    assert set(first["fixtures"]) == set(slugs)
    assert all(len(h) == 64 for h in first["fixtures"].values())
    assert first["as_of"]
    pooled = first["configs"]["baseline"]["pooled"]
    per = first["configs"]["baseline"]["commanders"].values()
    assert pooled["n_hi"] == sum(r["n_hi"] for r in per)
    assert pooled["hi_top5"] == sum(r["hi_top5"] for r in per)
    assert pooled["auc_hi"] == pytest.approx(
        sum(r["auc_hi"] * r["n_hi"] for r in per) / pooled["n_hi"]
    )


def test_run_panel_accepts_pages_and_rejects_unknown_holdout(loaded_bulk):
    pages = {"krenko-mob-boss": edhrec_data("krenko-mob-boss")}
    out = loo.run_panel({"b": analysis.DEFAULT_CONFIG}, slugs=list(pages),
                        pages=pages)
    assert out["fixtures"] == {}  # pages supplied by the caller are not hashed
    assert out["configs"]["b"]["spec"]["label"] == "default"
    with pytest.raises(ValueError):
        loo.run_panel({"b": analysis.DEFAULT_CONFIG}, holdout="group")


def test_live_config_options_flow_through_the_seam(loaded_bulk):
    page = edhrec_data("krenko-mob-boss")
    base = loo.run_commander(page, analysis.DEFAULT_CONFIG)
    strict = loo.run_commander(page, analysis.ScoringConfig(min_support=8))
    assert strict["n_weighted_features"] < base["n_weighted_features"]
    assert _rows(strict) != _rows(base)


# --------------------------------------------------------------------------
# Incremental leave-one-out == full recomputation
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "slug, spec, holdout",
    [(slug, loo.EvalSpec(), "card") for slug in loo.PANEL]
    + [
        ("the-ur-dragon", SQRT, "cycle"),
        ("atraxa-praetors-voice", loo.EvalSpec(), "cycle"),
    ],
)
def test_incremental_equals_full_recomputation(slug, spec, holdout, loaded_bulk):
    """Exact equality (scores and percentiles, not approx) on every held-out
    card. WP-2b: add each new ScoringConfig flag here."""
    page = edhrec_data(slug)
    inc = loo.run_commander(page, spec, holdout=holdout, incremental=True)
    full = loo.run_commander(page, spec, holdout=holdout, incremental=False)
    assert _rows(inc) == _rows(full)
    assert {k: v for k, v in inc.items() if k not in ("cards", "seconds")} == {
        k: v for k, v in full.items() if k not in ("cards", "seconds")
    }


def test_incremental_spot_check_catches_a_broken_assumption(loaded_bulk, monkeypatch):
    # Pretend no feature signature ever changes: untouched candidates are then
    # mis-scored, and the spot check must refuse the result.
    monkeypatch.setattr(loo._LooRunner, "_signature", staticmethod(lambda m, f: 0))
    with pytest.raises(loo.IncrementalCheckError):
        loo.run_commander(edhrec_data("the-ur-dragon"), analysis.DEFAULT_CONFIG)


# --------------------------------------------------------------------------
# Cycle hold-out
# --------------------------------------------------------------------------


def test_holdout_groups_cycle_mates(monkeypatch):
    parents = {
        "cycle": (),
        "cycle-shock": ("cycle",),
        "cycle-deep": ("cycle-mid",),
        "cycle-mid": ("cycle",),
        "ramp": (),
        "loop-a": ("loop-b",),  # bad data: a parent cycle outside the subtree
        "loop-b": ("loop-a",),
    }
    monkeypatch.setattr(loo.bulk, "tag_parents_of", lambda s: parents.get(s, ()))
    cards = [
        {"otags": ["cycle-shock", "ramp"]},
        {"otags": ["cycle-shock"]},
        {"otags": ["ramp", "loop-a"]},
        {"otags": ["cycle-deep"]},
        {"otags": ["cycle-deep", "cycle-shock"]},
    ]
    assert loo.cycle_tags(cards[2]) == frozenset()
    assert loo.cycle_tags(cards[4]) == {"cycle-deep", "cycle-shock"}
    groups = loo.holdout_groups(cards, "cycle")
    assert groups == [
        {0, 1, 4}, {0, 1, 4}, {2}, {3, 4}, {0, 1, 3, 4},
    ]
    assert loo.holdout_groups(cards, "card") == [{0}, {1}, {2}, {3}, {4}]
    with pytest.raises(ValueError):
        loo.holdout_groups(cards, "group")


def test_cycle_holdout_removes_mates_from_estimation(loaded_bulk):
    res = loo.run_commander(edhrec_data("the-ur-dragon"), analysis.DEFAULT_CONFIG,
                            holdout="cycle")
    by_name = {r["name"]: r for r in res["cards"]}
    # The ten shocklands form one cycle (cycle-rav-shockland).
    assert by_name["Steam Vents"]["dropped"] >= 10
    assert res["n_with_cycle_mates"] > 0


# --------------------------------------------------------------------------
# Reference square-root normalisation
# --------------------------------------------------------------------------


def test_reference_sqrt_score_matches_definition(loaded_bulk):
    cmd = loo.prepare_commander(edhrec_data("atraxa-praetors-voice"))
    model = analysis.build_model(cmd.page_cards)
    checked = 0
    for card in cmd.candidates[:300]:
        feats = model.canonical(analysis.raw_features(card))
        hit = [model.weights[f] for f in feats]
        expected = sum(hit) / sqrt(len(hit)) if hit else 0.0
        assert loo.reference_sqrt_score(model, feats) == pytest.approx(
            expected, abs=1e-12
        )
        if len(hit) >= 2:
            muted = frozenset([feats[0]])
            rest = [model.weights[f] for f in feats[1:]]
            assert loo.reference_sqrt_score(model, feats, muted) == pytest.approx(
                sum(rest) / sqrt(len(rest)), abs=1e-12
            )
            checked += 1
    assert checked > 50
    assert loo.reference_sqrt_score(model, ()) == 0.0


# --------------------------------------------------------------------------
# Specs
# --------------------------------------------------------------------------


def test_parse_spec():
    assert loo.parse_spec("") == loo.EvalSpec()
    assert loo.parse_spec("default").label() == "default"
    spec = loo.parse_spec("length_norm=sqrt, collapse_identical=yes,shrinkage_kappa=2")
    assert spec.config == analysis.ScoringConfig(
        length_norm="sqrt", collapse_identical=True, shrinkage_kappa=2.0
    )
    assert spec.label() == (
        "collapse_identical=true,length_norm=sqrt,shrinkage_kappa=2.0"
    )
    assert loo.parse_spec(spec.label()) == spec
    assert loo.parse_spec("min_support=4").config.min_support == 4
    ref = loo.parse_spec("ref_length_norm=sqrt")
    assert ref == SQRT and ref.label() == "ref_length_norm=sqrt"
    # Overrides apply on top of a base config.
    base = analysis.ScoringConfig(apply_denylist=True)
    assert loo.parse_spec("length_norm=sqrt", base=base).config == (
        analysis.ScoringConfig(apply_denylist=True, length_norm="sqrt")
    )
    for bad in ("nonsense=1", "length_norm", "apply_denylist=maybe",
                "ref_length_norm=cube", "length_norm=sqrt,ref_length_norm=sqrt"):
        with pytest.raises(ValueError):
            loo.parse_spec(bad)
    assert loo.as_spec(analysis.DEFAULT_CONFIG) == loo.EvalSpec()
    with pytest.raises(TypeError):
        loo.as_spec("length_norm=sqrt")


# --------------------------------------------------------------------------
# Gate (synthetic results)
# --------------------------------------------------------------------------


def _result(cells: dict[str, tuple[int, int, int]]):
    """{slug: (n_hi, hi_top1, hi_top5)} -> a run_panel config result."""
    commanders = {
        s: {"n_hi": n, "hi_top1": t1, "hi_top5": t5} for s, (n, t1, t5) in cells.items()
    }
    return {
        "commanders": commanders,
        "pooled": {
            "n_hi": sum(c["n_hi"] for c in commanders.values()),
            "hi_top1": sum(c["hi_top1"] for c in commanders.values()),
            "hi_top5": sum(c["hi_top5"] for c in commanders.values()),
        },
    }


# The paper's post-fix numbers (2026-11-25): sum_weighted vs sqrt_weighted.
PAPER_BASE = {"vazi": (64, 20, 38), "atraxa": (72, 11, 25), "ur": (61, 18, 31),
              "krenko": (55, 12, 25)}
PAPER_SQRT = {"vazi": (64, 24, 41), "atraxa": (72, 23, 35), "ur": (61, 16, 29),
              "krenko": (55, 15, 30)}


def test_gate_identical_passes():
    base = _result(PAPER_BASE)
    assert loo.gate(base, base)[0]
    assert loo.gate(base, base, tolerance=0)[0]


def test_gate_tolerance_absorbs_small_per_commander_loss():
    base, cand = _result(PAPER_BASE), _result(PAPER_SQRT)
    passed, lines = loo.gate(base, cand)
    assert passed and loo.GATE_TOLERANCE_CARDS == 3
    assert any("ur top-1% -2" in line for line in lines)
    strict, strict_lines = loo.gate(base, cand, tolerance=0)
    assert not strict
    assert strict_lines[-1] == "verdict (tolerance 0): FAIL"
    assert loo.gate_deltas(base, cand)["pooled"] == {"hi_top1": 17, "hi_top5": 16}
    assert loo.gate_deltas(base, cand)["ur"] == {"hi_top1": -2, "hi_top5": -2}


def test_gate_fails_beyond_tolerance_even_with_pooled_gain():
    base = _result(PAPER_BASE)
    cand = _result({**PAPER_SQRT, "ur": (61, 14, 29)})  # -4 at top-1%
    passed, lines = loo.gate(base, cand)
    assert not passed
    assert any(line.startswith("FAIL ur top-1% -4") for line in lines)
    # exactly at the tolerance passes
    assert loo.gate(base, _result({**PAPER_SQRT, "ur": (61, 15, 28)}))[0]


def test_gate_fails_on_pooled_drop_within_tolerance():
    base = _result(PAPER_BASE)
    cand = _result({**PAPER_BASE, "vazi": (64, 20, 37)})  # -1 at 5%, pooled -1
    passed, lines = loo.gate(base, cand)
    assert not passed
    assert lines[1].startswith("FAIL pooled top-5% recall 119 -> 118")


def test_gate_refuses_unpaired_results():
    base = _result(PAPER_BASE)
    with pytest.raises(ValueError):
        loo.gate(base, _result({**PAPER_BASE, "ur": (60, 18, 31)}))
    with pytest.raises(ValueError):
        loo.gate(base, _result({k: v for k, v in PAPER_BASE.items() if k != "ur"}))
