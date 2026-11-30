"""
Scoring gate CLI (M1 WP-2a): paired leave-one-out comparison of a candidate
``ScoringConfig`` against the baseline on the M1 panel, on the real ``cache/``.

    python -m tools.eval_scoring --candidate length_norm=sqrt
    python -m tools.eval_scoring --candidate apply_denylist=true,collapse_identical=1
    python -m tools.eval_scoring --candidate ref_length_norm=sqrt   # harness reference
    python -m tools.eval_scoring --baseline-report --paper paper-loo.json
    python -m tools.eval_scoring --baseline apply_denylist=true --candidate default \
        --extra-deny structure      # borderline tag family, evaluation only

A candidate is the baseline config (default: the current
``analysis.DEFAULT_CONFIG``) plus the given ``ScoringConfig`` overrides. Both are
run under both hold-out protocols (``card`` and ``cycle``) in one process on the
same data; the tables, the candidate-minus-baseline deltas and the gate verdicts
(tolerance ``loo.GATE_TOLERANCE_CARDS`` and strict) are printed, a JSON report is
written to ``tools/eval_results/<date>-<candidate>.json``, and the exit status is
0 when the gate on ``--gate-holdout`` (default ``card``) passes, 1 when it fails
and 2 on a usage or data error.

``--baseline-report`` writes the PRD 7.4 baseline instead
(``tools/eval_results/baseline-<date>.json``): ``DEFAULT_CONFIG`` and the
harness's reference square-root variant under both hold-outs, optionally
cross-checked against the paper script's JSON (``--paper``).

The bulk store is read from the local ``cache/`` as is: this tool never
downloads or refreshes it (the snapshot's ``as_of`` is recorded in the report).
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
import time
from dataclasses import dataclass, fields
from datetime import date, datetime, timezone
from pathlib import Path

from services import analysis, bulk, tag_policy
from tools import loo

RESULTS_DIR = Path(__file__).resolve().parent / "eval_results"
BASELINE_NAME, CANDIDATE_NAME, REF_SQRT_NAME = "baseline", "candidate", "ref_sqrt"
# Harness config name -> the paper script's variant name (cross-check).
PAPER_VARIANTS = {BASELINE_NAME: "sum_weighted", REF_SQRT_NAME: "sqrt_weighted"}
CROSS_CHECK_TOLERANCE_CARDS = 1
CARD_COLUMNS = ("name", "synergy", "inclusion", "score", "pct", "dropped", "hi", "lo")


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------


def load_real_store() -> dict:
    """Load the bulk store from the local ``cache/`` without ever downloading:
    missing files are an error, stale files are used as they are (no background
    refresh, so the snapshot cannot change mid-run)."""
    missing = [k for k in bulk._BULK_FILES if not os.path.exists(bulk._bulk_path(k))]
    if missing:
        raise RuntimeError(
            f"bulk file(s) {', '.join(missing)} missing from {bulk.CACHE_DIR}; "
            "start the app once (python app.py) to download them"
        )
    bulk.MAX_AGE_SECONDS = float("inf")
    bulk.ensure_loaded()
    info = bulk.snapshot_info()
    if info["state"] != "ready":
        raise RuntimeError(f"bulk store failed to load: {info['error']}")
    return info


def evaluate(specs: dict[str, loo.EvalSpec], holdouts, slugs=loo.PANEL,
             incremental: bool = True) -> dict[str, dict]:
    """``{holdout: loo.run_panel(...)}`` for every requested hold-out."""
    return {
        h: loo.run_panel(specs, slugs=slugs, holdout=h, incremental=incremental)
        for h in holdouts
    }


def gate_summary(run: dict, base: str = BASELINE_NAME,
                 cand: str = CANDIDATE_NAME) -> dict:
    b, c = run["configs"][base], run["configs"][cand]
    passed, lines = loo.gate(b, c)
    strict, strict_lines = loo.gate(b, c, tolerance=0)
    return {
        "tolerance_cards": loo.GATE_TOLERANCE_CARDS,
        "passed": passed,
        "strict_passed": strict,
        "lines": lines,
        "strict_lines": strict_lines,
        "deltas": loo.gate_deltas(b, c),
    }


# --------------------------------------------------------------------------
# Cross-check against the paper script
# --------------------------------------------------------------------------


def _paper_cells(p: dict, variant: str) -> dict:
    v = p[variant]
    n, n_hi = p["n_rec"], p["n_hi_syn"]
    return {
        "n_page": n,
        "n_candidates": p["n_non_rec"],
        "n_hi": n_hi,
        "hi_top1": round(v["hi_syn_top1"] * n_hi),
        "hi_top5": round(v["hi_syn_top5"] * n_hi),
        "top1": round(v["share_in_top_1pct"] * n),
        "top5": round(v["share_in_top_5pct"] * n),
        "auc_hi": v["auc_hi_syn"],
        "auc": v["auc"],
        "auc_lo": v["auc_lo_syn"],
        "spearman_vs_synergy": v["spearman_vs_synergy"],
    }


_COUNT_CELLS = ("n_page", "n_candidates", "n_hi", "hi_top1", "hi_top5", "top1",
                "top5")
_RATE_CELLS = ("auc_hi", "auc", "auc_lo", "spearman_vs_synergy")


def cross_check(card_run: dict, paper: dict) -> dict:
    """
    Compare the ``card`` hold-out run with the paper script's results, cell by
    cell: held-out-card counts must agree within
    ``CROSS_CHECK_TOLERANCE_CARDS`` (the paper fetched EDHRec live, this harness
    uses fixtures recorded the same day); page / pool sizes are reported as
    count cells too; rates are reported as differences (the paper rounds to 4
    decimals).
    """
    out: dict = {"tolerance_cards": CROSS_CHECK_TOLERANCE_CARDS, "configs": {}}
    worst = 0
    for name, variant in PAPER_VARIANTS.items():
        if name not in card_run["configs"]:
            continue
        per = {}
        for slug, res in card_run["configs"][name]["commanders"].items():
            if slug not in paper or variant not in paper[slug]:
                per[slug] = {"error": "not in the paper results"}
                continue
            ref = _paper_cells(paper[slug], variant)
            counts = {
                k: {"harness": res[k], "paper": ref[k], "diff": res[k] - ref[k]}
                for k in _COUNT_CELLS
            }
            rates = {
                k: {"harness": round(res[k], 4), "paper": ref[k],
                    "diff": round(res[k] - ref[k], 4) + 0.0}  # no "-0.0"
                for k in _RATE_CELLS
            }
            recall_cells = ("hi_top1", "hi_top5", "top1", "top5")
            gated = max(abs(counts[k]["diff"]) for k in recall_cells)
            worst = max(worst, gated)
            per[slug] = {"counts": counts, "rates": rates}
        out["configs"][name] = {"paper_variant": variant, "commanders": per}
    out["max_abs_diff_cards"] = worst
    out["agrees"] = worst <= CROSS_CHECK_TOLERANCE_CARDS
    return out


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------


def _pct(x) -> str:
    return "  n/a" if x is None else f"{100 * x:5.1f}%"


def _num(x, fmt="{:.4f}") -> str:
    return "   n/a" if x is None else fmt.format(x)


def format_table(run: dict, name: str) -> str:
    entry = run["configs"][name]
    lines = [
        f"[{run['holdout']} hold-out] {name}: {entry['spec']['label']} "
        f"({entry['seconds']:.1f} s)",
        f"{'commander':24} {'n_hi':>4} {'top-1%':>13} {'top-5%':>13} "
        f"{'AUC_hi':>7} {'AUC':>7} {'AUC_lo':>7} {'rho_syn':>7} "
        f"{'rho_nf':>7} {'w<=5':>6}",
    ]

    def row(label, m, profile=True):
        rho_nf = _num(m.get("spearman_score_vs_nfeatures"), "{:.3f}") if profile else ""
        w5 = _num(m.get("pos_weight_share_support_le5"), "{:.3f}") if profile else ""
        rho = _num(m.get("spearman_vs_synergy"), "{:.3f}") if profile else ""
        return (
            f"{label:24} {m['n_hi']:>4} {m['hi_top1']:>5} {_pct(m['hi_top1_share'])} "
            f"{m['hi_top5']:>5} {_pct(m['hi_top5_share'])} {_num(m['auc_hi']):>7} "
            f"{_num(m['auc']):>7} {_num(m['auc_lo']):>7} {rho:>7} {rho_nf:>7} "
            f"{w5:>6}"
        )

    for slug, m in entry["commanders"].items():
        lines.append(row(slug, m))
    lines.append(row("pooled", entry["pooled"], profile=False))
    return "\n".join(lines)


def format_gate(summary: dict, holdout: str) -> str:
    lines = [f"[{holdout} hold-out] candidate - baseline, held-out top-quartile "
             "cards:", f"{'commander':24} {'top-1%':>7} {'top-5%':>7}"]
    for slug, d in summary["deltas"].items():
        lines.append(f"{slug:24} {d['hi_top1']:>+7d} {d['hi_top5']:>+7d}")
    lines.append(
        f"gate (tolerance {summary['tolerance_cards']} cards): "
        f"{'PASS' if summary['passed'] else 'FAIL'}   strict (tolerance 0): "
        f"{'PASS' if summary['strict_passed'] else 'FAIL'}"
    )
    lines.extend("  " + line for line in summary["lines"][:-1])
    return "\n".join(lines)


def format_cross_check(check: dict) -> str:
    lines = [
        "cross-check vs paper/experiments/leave_one_out.py (card hold-out; "
        f"bar: {check['tolerance_cards']} held-out card per cell)"
    ]
    for name, block in check["configs"].items():
        lines.append(f"  {name} vs {block['paper_variant']}:")
        for slug, cell in block["commanders"].items():
            if "error" in cell:
                lines.append(f"    {slug:24} {cell['error']}")
                continue
            c, r = cell["counts"], cell["rates"]
            parts = [
                f"{k}={c[k]['harness']}/{c[k]['paper']}" for k in _COUNT_CELLS
            ]
            parts.append(f"dAUC_hi={r['auc_hi']['diff']:+.4f}")
            lines.append(f"    {slug:24} " + " ".join(parts))
    lines.append(
        f"  max |diff| = {check['max_abs_diff_cards']} card(s): "
        f"{'AGREES' if check['agrees'] else 'DISAGREES'}"
    )
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------


def _round(x, nd=6):
    return round(x, nd) if isinstance(x, float) else x


def compact_run(run: dict) -> dict:
    """A JSON-friendly copy of a ``run_panel`` result: per-card rows become
    arrays (columns in ``CARD_COLUMNS``), floats in them rounded to 1e-6."""
    run = copy.deepcopy(run)
    run["card_columns"] = list(CARD_COLUMNS)
    for entry in run["configs"].values():
        for res in entry["commanders"].values():
            res["cards"] = [
                [_round(r[c]) for c in CARD_COLUMNS] for r in res["cards"]
            ]
    return run


# Short aliases for report file names that would exceed Windows' 260-character
# path limit (MAX_PATH) with the full field names.
_SHORT_NAMES = {
    "apply_denylist": "deny",
    "inherit_functional_parents": "inherit",
    "exclude_basics_from_estimation": "nobasics",
    "collapse_identical": "collapse",
    "length_norm": "norm",
    "shrinkage_kappa": "kappa",
    "min_support": "minsup",
    "ref_length_norm": "refnorm",
}
MAX_REPORT_PATH = 240


def _short_label(label: str) -> str:
    parts = []
    for item in label.split(","):
        key, _, value = item.partition("=")
        alias = _SHORT_NAMES.get(key, key)
        parts.append(alias if value == "true" else f"{alias}-{value}")
    return "_".join(parts)


def report_name(spec: loo.EvalSpec, day: str, extra_deny=(),
                directory: Path = RESULTS_DIR) -> str:
    """``<day>-<candidate label>.json``; when that path would be longer than
    ``MAX_REPORT_PATH`` characters, the label uses ``_SHORT_NAMES`` aliases
    (``deny_inherit_nobasics_collapse_norm-sqrt_kappa-2.0``). The report itself
    always carries the full spec."""
    label = spec.label()
    suffix = "_extra-deny-" + "+".join(extra_deny) if extra_deny else ""
    name = f"{day}-{label.replace('=', '-').replace(',', '_')}{suffix}.json"
    if len(str(Path(directory) / name)) > MAX_REPORT_PATH:
        name = f"{day}-{_short_label(label)}{suffix}.json"
    return name


_FLAT_ARRAY = re.compile(r"\[([^\[\]{}]*)\]")


def write_report(report: dict, path: Path) -> Path:
    """Indented JSON with every innermost array (per-card rows, lists of
    lines) on one line, so a report stays readable and diffable. JSON strings
    never contain raw newlines, so collapsing them is lossless."""
    text = json.dumps(report, indent=1, ensure_ascii=False)
    text = _FLAT_ARRAY.sub(
        lambda m: "[" + re.sub(r"\n\s*", " ", m.group(1)).strip() + "]", text
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text + "\n")
    return path


def load_reports(directory: Path = RESULTS_DIR) -> list[tuple[str, dict]]:
    """``(file name, report)`` for every committed JSON report, by file name."""
    out = []
    for path in sorted(directory.glob("*.json")):
        with open(path, encoding="utf-8") as fh:
            out.append((path.name, json.load(fh)))
    return out


def latest_baseline(directory: Path = RESULTS_DIR) -> dict | None:
    """The most recent ``baseline-<date>.json`` report, or ``None``."""
    paths = sorted(directory.glob("baseline-*.json"))
    if not paths:
        return None
    with open(paths[-1], encoding="utf-8") as fh:
        return json.load(fh)


@dataclass(frozen=True)
class GateExemption:
    """A ``DEFAULT_CONFIG`` value shipped without a passing gate, by decision."""

    flag: str
    value: object
    decided: str  # ISO date
    by: str
    reason: str


# The only flags that may ship in DEFAULT_CONFIG without a passing gate report.
# An exemption still needs a committed (failing) report that tests the flag, so
# the evidence was seen when the decision was made. Add entries only for a
# recorded customer / PM decision; tests/test_loo.py pins this list.
GATE_EXEMPTIONS: tuple[GateExemption, ...] = (
    GateExemption(
        flag="apply_denylist",
        value=True,
        decided="2026-11-25",
        by="customer (PRD 10.0, Q4: non-functional tags off by default, "
        "re-enableable in Diagnostics)",
        reason="Fails the recall gate on its own (card 61/119 -> 54/113, cycle "
        "56/115 -> 54/110) because the removed set / cycle tags were vouching "
        "for held-out cycle-mates (PRD risk R1); the full stack with it passes "
        "(83/135).",
    ),
)


def _exemption(name: str, value) -> GateExemption | None:
    return next(
        (e for e in GATE_EXEMPTIONS if e.flag == name and e.value == value), None
    )


def _tests_flag(report: dict, name: str, value) -> bool:
    """The report's candidate sets ``name`` to ``value`` and its baseline does
    not (a report that merely carries the value from its baseline is not
    evidence for the flag)."""
    specs = report["specs"]
    if specs["candidate"]["config"].get(name) != value:
        return False
    base = (specs.get("baseline") or {}).get("config") or {}
    return base.get(name) != value


def flags_without_passing_report(directory: Path = RESULTS_DIR) -> list[str]:
    """
    PRD goal G3: every ``ScoringConfig`` field on which ``DEFAULT_CONFIG``
    differs from ``ScoringConfig()`` needs a committed candidate report that
    tests that value (``_tests_flag``) and whose gate (on its
    ``gate_holdout``) passed, or a ``GATE_EXEMPTIONS`` entry plus a committed
    report testing it (passed or not). Returns the fields lacking that
    (``[]`` = compliant).
    """
    base, current = analysis.ScoringConfig(), analysis.DEFAULT_CONFIG
    flipped = {
        f.name: getattr(current, f.name)
        for f in fields(analysis.ScoringConfig)
        if getattr(current, f.name) != getattr(base, f.name)
    }
    if not flipped:
        return []
    # A borderline-family experiment (--extra-deny) is not evidence for a flag.
    reports = [
        r for _, r in load_reports(directory)
        if r.get("kind") == "candidate"
        and not r["specs"]["candidate"].get("extra_deny")
    ]
    missing = []
    for name, value in flipped.items():
        tested = [r for r in reports if _tests_flag(r, name, value)]
        if any(r["gate"][r["gate_holdout"]]["passed"] for r in tested):
            continue
        if tested and _exemption(name, value):
            continue
        missing.append(name)
    return missing


def _report_header(kind: str, store: dict, runs: dict, started: float) -> dict:
    first = next(iter(runs.values()))
    return {
        "kind": kind,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "bulk_as_of": store.get("as_of"),
        "bulk_card_count": store.get("card_count"),
        "fixtures_sha256": first["fixtures"],
        "panel": first["slugs"],
        "level": first["level"],
        "include_types": first["include_types"],
        "gate_tolerance_cards": loo.GATE_TOLERANCE_CARDS,
        "runtime_seconds": {
            "total": round(time.perf_counter() - started, 1),
            "per_config": {
                h: {n: e["seconds"] for n, e in run["configs"].items()}
                for h, run in runs.items()
            },
        },
    }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _baseline_spec(text: str) -> loo.EvalSpec:
    if text in ("", "current"):
        return loo.EvalSpec(analysis.DEFAULT_CONFIG)
    if text == "original":
        return loo.EvalSpec(analysis.ScoringConfig())
    return loo.parse_spec(text)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m tools.eval_scoring",
        description="Paired leave-one-out scoring gate on the M1 panel.",
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--candidate", metavar="SPEC",
        help="comma-separated ScoringConfig overrides applied on top of the "
             "baseline, e.g. length_norm=sqrt or apply_denylist=true; "
             "ref_length_norm=sqrt applies the harness reference normalisation",
    )
    mode.add_argument(
        "--baseline-report", action="store_true",
        help="write the baseline report (DEFAULT_CONFIG + reference sqrt)",
    )
    p.add_argument(
        "--baseline", default="current", metavar="SPEC",
        help="'current' (analysis.DEFAULT_CONFIG, default), 'original' "
             "(ScoringConfig()) or overrides of ScoringConfig()",
    )
    p.add_argument("--holdout", choices=("card", "cycle", "both"), default="both")
    p.add_argument("--gate-holdout", choices=loo.HOLDOUTS, default="card",
                   help="hold-out protocol whose gate sets the exit status")
    p.add_argument("--slugs", nargs="+", default=list(loo.PANEL), metavar="SLUG")
    p.add_argument("--paper", metavar="JSON",
                   help="paper leave-one-out results to cross-check against")
    p.add_argument("--out", metavar="PATH", help="report path (default: "
                   "tools/eval_results/<date>-<candidate>.json)")
    p.add_argument("--no-write", action="store_true", help="do not write a report")
    p.add_argument("--date", default=date.today().isoformat(),
                   help="date used in the report file name")
    p.add_argument("--full", action="store_true",
                   help="full recomputation instead of the incremental path")
    p.add_argument(
        "--extra-deny", metavar="FAMILIES", default="",
        help="evaluation only: also deny these comma-separated "
             "tag_policy.BORDERLINE_FAMILIES for the candidate (which needs "
             f"apply_denylist); one of {', '.join(tag_policy.BORDERLINE_FAMILIES)}",
    )
    return p


def _extra_deny(text: str) -> list[str]:
    families = [f.strip() for f in (text or "").split(",") if f.strip()]
    unknown = [f for f in families if f not in tag_policy.BORDERLINE_FAMILIES]
    if unknown:
        raise ValueError(
            f"unknown --extra-deny family {', '.join(unknown)}; valid: "
            f"{', '.join(tag_policy.BORDERLINE_FAMILIES)}"
        )
    return families


def evaluate_with_extra_deny(specs: dict[str, loo.EvalSpec], families: list[str],
                             holdouts, slugs=loo.PANEL,
                             incremental: bool = True) -> dict[str, dict]:
    """
    Like ``evaluate``, but the candidate runs with the borderline ``families``
    denied in addition to ``tag_policy.DENY_RULES`` (``tag_policy.extra_rules``)
    while the baseline runs without them. The two runs use the same data in one
    process, so the comparison stays paired.
    """
    base = evaluate({BASELINE_NAME: specs[BASELINE_NAME]}, holdouts, slugs,
                    incremental)
    rules = [r for f in families for r in tag_policy.BORDERLINE_FAMILIES[f]]
    with tag_policy.extra_rules(rules):
        cand = evaluate({CANDIDATE_NAME: specs[CANDIDATE_NAME]}, holdouts, slugs,
                        incremental)
    for h, run in base.items():
        entry = cand[h]["configs"][CANDIDATE_NAME]
        entry["spec"]["extra_deny"] = list(families)
        entry["spec"]["label"] += " + extra_deny=" + "+".join(families)
        run["configs"][CANDIDATE_NAME] = entry
    return base


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    holdouts = loo.HOLDOUTS if args.holdout == "both" else (args.holdout,)
    if args.gate_holdout not in holdouts:
        print(f"--gate-holdout {args.gate_holdout} is not among the run hold-outs",
              file=sys.stderr)
        return 2
    try:
        baseline = _baseline_spec(args.baseline)
        families = _extra_deny(args.extra_deny)
        if families and args.baseline_report:
            raise ValueError("--extra-deny needs --candidate")
        if args.baseline_report:
            specs = {BASELINE_NAME: baseline,
                     REF_SQRT_NAME: loo.EvalSpec(baseline.config, "sqrt")}
        else:
            specs = {BASELINE_NAME: baseline,
                     CANDIDATE_NAME: loo.parse_spec(args.candidate,
                                                    base=baseline.config)}
        for spec in specs.values():
            # Fail fast (before the minute-long run) on a flag analysis.py does
            # not implement yet; both calls raise NotImplementedError for it.
            analysis.raw_features({}, config=spec.config)
            analysis.build_model([], config=spec.config)
        if families and not specs[CANDIDATE_NAME].config.apply_denylist:
            raise ValueError("--extra-deny needs a candidate with apply_denylist=true")
        paper = None
        if args.paper:
            with open(args.paper, encoding="utf-8-sig") as fh:  # BOM-tolerant
                paper = json.load(fh)
        store = load_real_store()
    except NotImplementedError as e:
        print(f"error: {e} (use ref_length_norm=sqrt for the harness's reference "
              "square-root normalisation)", file=sys.stderr)
        return 2
    except (ValueError, OSError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    started = time.perf_counter()
    print(f"bulk as_of {store['as_of']}; panel {', '.join(args.slugs)}")
    for name, spec in specs.items():
        print(f"  {name}: {spec.label()}")
    if families:
        runs = evaluate_with_extra_deny(specs, families, holdouts, slugs=args.slugs,
                                        incremental=not args.full)
    else:
        runs = evaluate(specs, holdouts, slugs=args.slugs, incremental=not args.full)

    second = CANDIDATE_NAME if CANDIDATE_NAME in specs else REF_SQRT_NAME
    gates = {}
    for h, run in runs.items():
        print()
        print(format_table(run, BASELINE_NAME))
        print()
        print(format_table(run, second))
        gates[h] = gate_summary(run, BASELINE_NAME, second)
        print()
        print(format_gate(gates[h], h))

    report = _report_header(
        "baseline" if args.baseline_report else "candidate", store, runs, started
    )
    report["specs"] = {n: s.describe() for n, s in specs.items()}
    if families:
        report["specs"][CANDIDATE_NAME]["extra_deny"] = families
    report["gate_holdout"] = args.gate_holdout
    report["gate"] = gates
    if paper is not None:
        if "card" in runs:
            report["cross_check"] = cross_check(runs["card"], paper)
            print()
            print(format_cross_check(report["cross_check"]))
        else:
            print("cross-check skipped: needs the card hold-out", file=sys.stderr)
    report["runs"] = {h: compact_run(run) for h, run in runs.items()}

    if not args.no_write:
        if args.out:
            path = Path(args.out)
        elif args.baseline_report:
            path = RESULTS_DIR / f"baseline-{args.date}.json"
        else:
            path = RESULTS_DIR / report_name(specs[CANDIDATE_NAME], args.date,
                                             families)
        print(f"\nreport written to {write_report(report, path)}")
    print(f"runtime {report['runtime_seconds']['total']} s")

    if args.baseline_report:
        return 0
    return 0 if gates[args.gate_holdout]["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
