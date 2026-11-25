"""
Scoring gate on the real ``cache/`` (``pytest -m eval``; takes about two minutes).

- The current ``analysis.DEFAULT_CONFIG`` passes the gate (card hold-out; the
  cycle verdict is printed) against the config of the committed baseline report,
  re-run now on the same data.
- On an unchanged bulk snapshot the committed baseline reproduces exactly.
- Leave-one-out stays within the runtime budget (3 minutes per config).

Reads the real bulk files but never downloads or refreshes them; skips when they
are absent.
"""

import os

import pytest

from services import analysis, bulk
from tools import eval_scoring, loo

pytestmark = pytest.mark.eval

RUNTIME_BUDGET_SECONDS = 180


@pytest.fixture(scope="module")
def real_store():
    if any(not os.path.exists(bulk._bulk_path(k)) for k in bulk._BULK_FILES):
        pytest.skip("real bulk files absent from cache/")
    saved = bulk.MAX_AGE_SECONDS
    try:
        yield eval_scoring.load_real_store()
    finally:
        bulk.MAX_AGE_SECONDS = saved


@pytest.fixture(scope="module")
def baseline_report():
    report = eval_scoring.latest_baseline()
    if report is None:
        pytest.fail("no baseline report in tools/eval_results/")
    return report


@pytest.fixture(scope="module")
def runs(real_store, baseline_report):
    """Baseline-file config and current DEFAULT_CONFIG, both hold-outs, one
    pass (a single run when the two configs are equal)."""
    base_cfg = analysis.ScoringConfig(**baseline_report["specs"]["baseline"]["config"])
    specs = {"baseline": base_cfg}
    if analysis.DEFAULT_CONFIG != base_cfg:
        specs["current"] = analysis.DEFAULT_CONFIG
    return {h: loo.run_panel(specs, holdout=h) for h in loo.HOLDOUTS}


def test_current_default_config_passes_gate(runs):
    verdicts = {}
    for holdout, run in runs.items():
        # Equal configs ran once: the gate then compares the run with itself.
        current = "current" if "current" in run["configs"] else "baseline"
        summary = eval_scoring.gate_summary(run, "baseline", current)
        verdicts[holdout] = summary
        print(eval_scoring.format_gate(summary, holdout))
    assert verdicts["card"]["passed"], verdicts["card"]["lines"]


def test_baseline_reproduces_on_unchanged_snapshot(runs, real_store,
                                                   baseline_report):
    if baseline_report["bulk_as_of"] != real_store["as_of"]:
        pytest.skip(
            f"bulk snapshot changed ({baseline_report['bulk_as_of']} -> "
            f"{real_store['as_of']}); the paired gate test still applies"
        )
    for holdout, run in runs.items():
        assert run["fixtures"] == baseline_report["fixtures_sha256"]
        mine = eval_scoring.compact_run(run)["configs"]["baseline"]
        saved = baseline_report["runs"][holdout]["configs"]["baseline"]
        assert mine["pooled"] == saved["pooled"]
        for slug, res in mine["commanders"].items():
            ref = saved["commanders"][slug]
            assert res["cards"] == ref["cards"], (holdout, slug)
            for key in ("n_hi", "hi_top1", "hi_top5", "auc_hi", "auc", "auc_lo"):
                assert res[key] == ref[key], (holdout, slug, key)


def test_runtime_within_budget(runs):
    for holdout, run in runs.items():
        for name, entry in run["configs"].items():
            assert entry["seconds"] <= RUNTIME_BUDGET_SECONDS, (holdout, name)
