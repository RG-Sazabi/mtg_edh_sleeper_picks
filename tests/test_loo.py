"""
Offline tests for the leave-one-out evaluation harness (``tools/loo.py``) on the
fixture bulk sample: smoke, determinism, incremental == full recomputation, the
cycle hold-out, the reference square-root normalisation, spec parsing and the gate
on synthetic results. The real-cache gate lives in ``tests/eval/``.
"""

import json
from math import sqrt

import pytest

from services import analysis
from tests.helpers import edhrec_data
from tools import eval_scoring, loo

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
    # The two cheapest commanders keep the offline suite fast; the eval test
    # runs the whole panel on the real cache.
    slugs = ("krenko-mob-boss", "vazi-keen-negotiator")
    configs = {"baseline": analysis.DEFAULT_CONFIG}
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
    out = loo.run_panel({"b": analysis.ScoringConfig()}, slugs=list(pages),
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


def _spec(**kw):
    return loo.EvalSpec(analysis.ScoringConfig(**kw))


DENY = {"apply_denylist": True}
STACK = {**DENY, "inherit_functional_parents": True,
         "exclude_basics_from_estimation": True, "collapse_identical": True}


@pytest.mark.parametrize(
    "slug, spec, holdout",
    [(slug, loo.EvalSpec(), "card") for slug in loo.PANEL]
    + [
        ("the-ur-dragon", SQRT, "cycle"),
        ("atraxa-praetors-voice", loo.EvalSpec(), "cycle"),
        # WP-2b flags (Krenko is the cheapest commander and has everything they
        # act on: denied features at support 3 whose weight comes and goes per
        # held-out card, a basic land, three identical-carrier groups). Vazi
        # adds a group with a denied member (surveil / cycle-dual-surveil-land).
        ("krenko-mob-boss", _spec(**DENY), "card"),
        ("krenko-mob-boss", _spec(exclude_basics_from_estimation=True), "card"),
        ("krenko-mob-boss", _spec(**DENY, inherit_functional_parents=True), "cycle"),
        ("vazi-keen-negotiator", _spec(**DENY, collapse_identical=True), "cycle"),
        ("krenko-mob-boss", _spec(length_norm="sqrt"), "card"),
        ("krenko-mob-boss", _spec(**STACK, length_norm="sqrt", shrinkage_kappa=2.0),
         "cycle"),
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
    model = analysis.build_model(cmd.page_cards, config=analysis.ScoringConfig())
    checked = 0
    for card in cmd.candidates[:300]:
        feats = model.canonical(analysis.raw_features(card, config=model.config))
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
    assert loo.as_spec(analysis.ScoringConfig()) == loo.EvalSpec()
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


def test_gate_requires_both_pooled_metrics():
    base = _result(PAPER_BASE)
    cand = _result({**PAPER_BASE, "vazi": (64, 19, 45)})  # top-1% pooled -1
    passed, lines = loo.gate(base, cand)
    assert not passed
    assert lines[0].startswith("FAIL pooled top-1%")
    assert lines[1].startswith("ok   pooled top-5%")


def test_gate_refuses_unpaired_results():
    base = _result(PAPER_BASE)
    with pytest.raises(ValueError):
        loo.gate(base, _result({**PAPER_BASE, "ur": (60, 18, 31)}))
    with pytest.raises(ValueError):
        loo.gate(base, _result({k: v for k, v in PAPER_BASE.items() if k != "ur"}))


# --------------------------------------------------------------------------
# CLI (tools/eval_scoring.py) on the sample store
# --------------------------------------------------------------------------


def test_cli_spec_helpers():
    assert eval_scoring._baseline_spec("current").config == analysis.DEFAULT_CONFIG
    assert eval_scoring._baseline_spec("original") == loo.EvalSpec()
    assert eval_scoring.report_name(
        loo.parse_spec("length_norm=sqrt,min_support=4"), "2026-11-25"
    ) == "2026-11-25-length_norm-sqrt_min_support-4.json"
    assert eval_scoring.report_name(SQRT, "2026-11-25") == (
        "2026-11-25-ref_length_norm-sqrt.json"
    )


@pytest.fixture
def cli_store(loaded_bulk, monkeypatch):
    """The CLI on the fixture sample instead of the real cache/."""
    monkeypatch.setattr(eval_scoring, "load_real_store", loo.bulk.snapshot_info)
    return loaded_bulk


def test_cli_candidate_run_writes_report_and_exits_on_gate(cli_store, tmp_path,
                                                           capsys):
    out = tmp_path / "r.json"
    code = eval_scoring.main([
        "--baseline", "original", "--candidate", "ref_length_norm=sqrt",
        "--slugs", "krenko-mob-boss",
        "--out", str(out),
    ])
    report = json.loads(out.read_text(encoding="utf-8"))
    assert code == (0 if report["gate"]["card"]["passed"] else 1)
    assert report["kind"] == "candidate"
    assert set(report["runs"]) == {"card", "cycle"}
    assert report["specs"]["candidate"]["label"] == "ref_length_norm=sqrt"
    assert report["specs"]["baseline"]["label"] == "default"
    assert set(report["fixtures_sha256"]) == {"krenko-mob-boss"}
    run = report["runs"]["card"]
    res = run["configs"]["baseline"]["commanders"]["krenko-mob-boss"]
    assert run["card_columns"][4] == "pct"
    assert len(res["cards"]) == res["n_page"]
    text = capsys.readouterr().out
    assert "[card hold-out] baseline: default" in text
    assert "[cycle hold-out] candidate - baseline" in text
    assert "strict (tolerance 0)" in text


def test_cli_usage_errors_exit_2(cli_store, monkeypatch):
    assert eval_scoring.main(["--candidate", "min_support=4", "--holdout", "card",
                              "--gate-holdout", "cycle", "--no-write"]) == 2
    assert eval_scoring.main(["--candidate", "bogus=1", "--no-write"]) == 2

    def not_yet(*args, **kwargs):
        raise NotImplementedError("ScoringConfig option(s) not implemented yet")

    monkeypatch.setattr(analysis, "build_model", not_yet)
    assert eval_scoring.main(["--candidate", "collapse_identical=true",
                              "--no-write"]) == 2


def test_cli_candidate_failing_gate_exits_1(cli_store, monkeypatch):
    def failing(baseline, candidate, tolerance=loo.GATE_TOLERANCE_CARDS):
        return False, ["verdict: FAIL"]

    monkeypatch.setattr(loo, "gate", failing)
    code = eval_scoring.main(["--candidate", "min_support=4", "--holdout", "card",
                              "--slugs", "krenko-mob-boss", "--no-write"])
    assert code == 1


def test_cli_extra_deny_runs_a_paired_borderline_candidate(cli_store, tmp_path,
                                                           capsys):
    out = tmp_path / "r.json"
    code = eval_scoring.main([
        "--baseline", "apply_denylist=true", "--candidate", "default",
        "--extra-deny", "structure", "--holdout", "card",
        "--slugs", "krenko-mob-boss", "--out", str(out),
    ])
    report = json.loads(out.read_text(encoding="utf-8"))
    assert code == (0 if report["gate"]["card"]["passed"] else 1)
    assert report["specs"]["candidate"]["extra_deny"] == ["structure"]
    assert report["specs"]["candidate"]["config"] == (
        report["specs"]["baseline"]["config"]
    )
    run = report["runs"]["card"]["configs"]
    assert run["candidate"]["spec"]["label"].endswith("extra_deny=structure")
    base = run["baseline"]["commanders"]["krenko-mob-boss"]
    cand = run["candidate"]["commanders"]["krenko-mob-boss"]
    assert base["n_hi"] == cand["n_hi"] and base["cards"] != cand["cards"]
    from services import tag_policy

    assert not tag_policy.is_denied("triggered-ability")  # rules restored
    assert "extra_deny=structure" in capsys.readouterr().out
    assert eval_scoring.report_name(
        loo.parse_spec("apply_denylist=true"), "2026-11-25", ["structure"]
    ) == "2026-11-25-apply_denylist-true_extra-deny-structure.json"


def test_report_name_shortens_paths_past_max_path(tmp_path):
    spec = loo.parse_spec(
        "apply_denylist=true,inherit_functional_parents=true,"
        "exclude_basics_from_estimation=true,collapse_identical=true,"
        "length_norm=sqrt,shrinkage_kappa=2"
    )
    deep = tmp_path / ("x" * 60)
    name = eval_scoring.report_name(spec, "2026-11-25", directory=deep)
    assert name == (
        "2026-11-25-deny_inherit_nobasics_collapse_norm-sqrt_kappa-2.0.json"
    )
    long = eval_scoring.report_name(spec, "2026-11-25", directory=deep).replace(
        "deny_inherit_nobasics_collapse_norm-sqrt_kappa-2.0",
        spec.label().replace("=", "-").replace(",", "_"),
    )
    assert len(str(deep / long)) > eval_scoring.MAX_REPORT_PATH
    short = loo.parse_spec("length_norm=sqrt")
    assert eval_scoring.report_name(short, "2026-11-25", directory=deep) == (
        "2026-11-25-length_norm-sqrt.json"
    )


def test_cli_extra_deny_usage_errors(cli_store):
    assert eval_scoring.main(["--candidate", "apply_denylist=true", "--extra-deny",
                              "bogus", "--no-write"]) == 2
    assert eval_scoring.main(["--baseline", "original", "--candidate", "default",
                              "--extra-deny", "vanilla",
                              "--no-write"]) == 2  # needs apply_denylist
    assert eval_scoring.main(["--baseline-report", "--extra-deny", "vanilla",
                              "--no-write"]) == 2


def test_extra_deny_reports_are_not_flag_evidence(tmp_path, monkeypatch):
    flipped = analysis.ScoringConfig(apply_denylist=True)
    monkeypatch.setattr(analysis, "DEFAULT_CONFIG", flipped)
    spec = loo.EvalSpec(flipped).describe()
    spec["extra_deny"] = ["structure"]
    report = {"kind": "candidate", "gate_holdout": "cycle",
              "specs": {"candidate": spec}, "gate": {"cycle": {"passed": True}}}
    eval_scoring.write_report(report, tmp_path / "a.json")
    assert eval_scoring.flags_without_passing_report(tmp_path) == ["apply_denylist"]


def test_flipped_default_flags_have_passing_reports():
    """PRD G3, on the committed reports: no DEFAULT_CONFIG flag without one."""
    assert eval_scoring.flags_without_passing_report() == []
    assert eval_scoring.latest_baseline() is not None


def test_gate_exemptions_are_explicit_and_narrow():
    """The only flag shipped without a passing gate: the tag denylist, by the
    customer decision of 2026-11-25 (PRD 10.0, Q4)."""
    assert [(e.flag, e.value, e.decided) for e in eval_scoring.GATE_EXEMPTIONS] == [
        ("apply_denylist", True, "2026-11-25")
    ]
    for e in eval_scoring.GATE_EXEMPTIONS:
        assert e.reason and e.by


def _flag_report(cfg, base_cfg, passed, holdout="cycle"):
    return {
        "kind": "candidate", "gate_holdout": holdout,
        "specs": {"candidate": loo.EvalSpec(cfg).describe(),
                  "baseline": loo.EvalSpec(base_cfg).describe()},
        "gate": {holdout: {"passed": passed}},
    }


def test_exempt_flag_still_needs_a_report_testing_it(tmp_path, monkeypatch):
    deny = analysis.ScoringConfig(apply_denylist=True)
    monkeypatch.setattr(analysis, "DEFAULT_CONFIG", deny)
    # No report at all: the exemption alone is not enough.
    assert eval_scoring.flags_without_passing_report(tmp_path) == ["apply_denylist"]
    # A failing report that tests the flag + the exemption: compliant.
    eval_scoring.write_report(
        _flag_report(deny, analysis.ScoringConfig(), False), tmp_path / "a.json"
    )
    assert eval_scoring.flags_without_passing_report(tmp_path) == []


def test_failing_flag_without_exemption_is_reported(tmp_path, monkeypatch):
    both = analysis.ScoringConfig(apply_denylist=True, collapse_identical=True)
    monkeypatch.setattr(analysis, "DEFAULT_CONFIG", both)
    deny = analysis.ScoringConfig(apply_denylist=True)
    eval_scoring.write_report(
        _flag_report(deny, analysis.ScoringConfig(), False), tmp_path / "a.json"
    )
    eval_scoring.write_report(_flag_report(both, deny, False), tmp_path / "b.json")
    assert eval_scoring.flags_without_passing_report(tmp_path) == [
        "collapse_identical"
    ]


def test_report_carrying_a_flag_from_its_baseline_is_not_evidence(
    tmp_path, monkeypatch
):
    both = analysis.ScoringConfig(apply_denylist=True, collapse_identical=True)
    collapse = analysis.ScoringConfig(collapse_identical=True)
    monkeypatch.setattr(analysis, "DEFAULT_CONFIG", collapse)
    # Passing, but it tests apply_denylist; collapse_identical was in its baseline.
    eval_scoring.write_report(_flag_report(both, collapse, True), tmp_path / "a.json")
    assert eval_scoring.flags_without_passing_report(tmp_path) == [
        "collapse_identical"
    ]
    eval_scoring.write_report(
        _flag_report(collapse, analysis.ScoringConfig(), True), tmp_path / "b.json"
    )
    assert eval_scoring.flags_without_passing_report(tmp_path) == []


def test_flag_report_check(tmp_path, monkeypatch):
    flipped = analysis.ScoringConfig(collapse_identical=True)
    monkeypatch.setattr(analysis, "DEFAULT_CONFIG", flipped)
    assert eval_scoring.flags_without_passing_report(tmp_path) == [
        "collapse_identical"
    ]
    report = {
        "kind": "candidate", "gate_holdout": "card",
        "specs": {"candidate": loo.EvalSpec(flipped).describe()},
        "gate": {"card": {"passed": False}},
    }
    eval_scoring.write_report(report, tmp_path / "a.json")
    assert eval_scoring.flags_without_passing_report(tmp_path) == [
        "collapse_identical"
    ]
    report["gate"]["card"]["passed"] = True
    eval_scoring.write_report(report, tmp_path / "b.json")
    assert eval_scoring.flags_without_passing_report(tmp_path) == []


def test_cross_check_against_paper_shaped_results(loaded_bulk):
    run = loo.run_panel({"baseline": loo.EvalSpec(), "ref_sqrt": SQRT},
                        slugs=("krenko-mob-boss",))
    paper = {"krenko-mob-boss": {}}
    for name, variant in eval_scoring.PAPER_VARIANTS.items():
        m = run["configs"][name]["commanders"]["krenko-mob-boss"]
        paper["krenko-mob-boss"].update({
            "n_rec": m["n_page"], "n_non_rec": m["n_candidates"],
            "n_hi_syn": m["n_hi"],
        })
        paper["krenko-mob-boss"][variant] = {
            "hi_syn_top1": m["hi_top1_share"], "hi_syn_top5": m["hi_top5_share"],
            "share_in_top_1pct": m["top1_share"],
            "share_in_top_5pct": m["top5_share"],
            "auc_hi_syn": round(m["auc_hi"], 4), "auc": round(m["auc"], 4),
            "auc_lo_syn": round(m["auc_lo"], 4),
            "spearman_vs_synergy": round(m["spearman_vs_synergy"], 4),
        }
    check = eval_scoring.cross_check(run, paper)
    assert check["agrees"] and check["max_abs_diff_cards"] == 0
    assert "AGREES" in eval_scoring.format_cross_check(check)
    # Two cards off in one cell exceeds the one-card bar.
    n_hi = paper["krenko-mob-boss"]["n_hi_syn"]
    paper["krenko-mob-boss"]["sqrt_weighted"]["hi_syn_top5"] += 2 / n_hi
    check = eval_scoring.cross_check(run, paper)
    assert not check["agrees"] and check["max_abs_diff_cards"] == 2
