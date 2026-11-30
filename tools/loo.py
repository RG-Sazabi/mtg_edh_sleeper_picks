"""
Leave-one-out evaluation harness for the Slept On scoring model (M1 WP-2a).

Protocol (as ``paper/experiments/leave_one_out.py`` on ``docs/theory-paper``): for
each card on a commander's EDHRec page, re-estimate every feature weight from the
OTHER page cards, then score the held-out card and every non-recommended candidate
in the commander's colour identity (basic lands excluded) and record the share of
candidates it outranks (its percentile; a tie counts half). The mean percentile is
an AUC: the probability that a held-out recommended card outranks a random
candidate. The headline targets are the top quartile of page cards by EDHRec
synergy: their recall in the top 1% / top 5% of candidates, and their AUC.

``holdout="cycle"`` also removes the held-out card's cycle-mates (page cards sharing
any oracle tag in the ``cycle`` subtree with it) from estimation, so a cycle cannot
vouch for its own members (paper section 8.3, PRD risk R1).

Any ``analysis.ScoringConfig`` is evaluated through the public seam only
(``analysis.raw_features`` -> ``build_model`` -> ``FeatureModel.canonical`` /
``score_features``), so new WP-2b flags need no harness change. An ``EvalSpec`` may
additionally apply the harness's *reference* square-root normalisation on top of a
model (``reference_sqrt_score``): it exists to cross-check this harness against the
paper script and to be the 1e-9 oracle for WP-2b's real ``length_norm="sqrt"``.

Speed: candidate features are computed once per commander and de-duplicated, and the
default *incremental* path re-scores only the candidates whose score can differ from
the full model's (see ``_LooRunner``); ``incremental=False`` recomputes everything and
is the reference the incremental path is tested against.

Pure computation over the already-loaded bulk store; callers load it (the CLI in
``tools/eval_scoring.py`` loads the real ``cache/``, tests use the fixture sample).
"""

from __future__ import annotations

import hashlib
import statistics
import time
from bisect import bisect_left, bisect_right
from dataclasses import asdict, dataclass, field, fields, replace
from math import sqrt
from pathlib import Path

from services import analysis, bulk, edhrec, scryfall

PANEL = (
    "vazi-keen-negotiator",
    "atraxa-praetors-voice",
    "the-ur-dragon",
    "krenko-mob-boss",
)
FIXTURES_DIR = Path(__file__).resolve().parent.parent / "tests" / "fixtures"

HOLDOUTS = ("card", "cycle")
CYCLE_ROOT = "cycle"  # root of the oracle-tag subtree that defines cycle-mates

# Gate (PRD 7.3 as amended by the PM): pooled top-1% and top-5% recall of the
# top-synergy-quartile cards must not drop, and no commander may lose more than
# this many held-out cards on either cutoff. 0 = the strict per-commander reading.
GATE_TOLERANCE_CARDS = 3
# Percentile thresholds for "in the top 1% / top 5% of candidates".
TOP1, TOP5 = 0.99, 0.95
# Support threshold for the "share of positive weight from thin features" metric.
LOW_SUPPORT = 5
# Untouched candidates re-scored with the full path per held-out model, as a
# runtime check of the incremental path's assumption (see _LooRunner).
_SPOT_CHECKS = 32

_REF_NORMS = ("none", "sqrt")


# --------------------------------------------------------------------------
# What is evaluated
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class EvalSpec:
    """
    One evaluated scoring variant: a ``ScoringConfig`` (estimated and applied
    through ``analysis``'s public seam), optionally with the harness's reference
    square-root length normalisation applied on top (``ref_length_norm="sqrt"``).
    The reference variant is a test oracle, never a product setting.
    """

    # The original model; label() names the overrides of it ("default" = none).
    config: analysis.ScoringConfig = analysis.ScoringConfig()
    ref_length_norm: str = "none"

    def __post_init__(self):
        if self.ref_length_norm not in _REF_NORMS:
            raise ValueError(f"unknown ref_length_norm {self.ref_length_norm!r}")
        if self.ref_length_norm != "none" and self.config.length_norm != "none":
            raise ValueError(
                "ref_length_norm would normalise a model that already applies "
                f"length_norm={self.config.length_norm!r}"
            )

    def label(self) -> str:
        """Canonical text form: the overrides of ``ScoringConfig()`` in field
        order (``"default"`` when there are none); parsed back by
        ``parse_spec``."""
        base = analysis.ScoringConfig()
        parts = [
            f"{f.name}={_format_value(getattr(self.config, f.name))}"
            for f in fields(analysis.ScoringConfig)
            if getattr(self.config, f.name) != getattr(base, f.name)
        ]
        if self.ref_length_norm != "none":
            parts.append(f"ref_length_norm={self.ref_length_norm}")
        return ",".join(parts) or "default"

    def describe(self) -> dict:
        return {
            "label": self.label(),
            "config": asdict(self.config),
            "ref_length_norm": self.ref_length_norm,
        }


def as_spec(value) -> EvalSpec:
    """Accept a ``ScoringConfig`` or an ``EvalSpec``."""
    if isinstance(value, EvalSpec):
        return value
    if isinstance(value, analysis.ScoringConfig):
        return EvalSpec(value)
    raise TypeError(f"expected ScoringConfig or EvalSpec, got {type(value).__name__}")


def _format_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def _parse_value(name: str, kind, text: str):
    if kind is bool:
        low = text.strip().lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        raise ValueError(f"{name}: expected true/false, got {text!r}")
    if kind is int:
        return int(text)
    if kind is float:
        return float(text)
    return text.strip()


def parse_spec(text: str, base: analysis.ScoringConfig | None = None) -> EvalSpec:
    """
    Parse ``"key=value,key=value"`` into an ``EvalSpec``. Keys are
    ``ScoringConfig`` field names (applied as overrides on top of ``base``,
    default ``ScoringConfig()``) or ``ref_length_norm``. ``""`` / ``"default"``
    means no overrides. Values are typed from the dataclass fields; booleans
    accept true/false/1/0/yes/no/on/off.
    """
    base = base if base is not None else analysis.ScoringConfig()
    kinds = {f.name: f.type for f in fields(analysis.ScoringConfig)}
    overrides: dict = {}
    ref = "none"
    text = (text or "").strip()
    if text and text != "default":
        for item in text.split(","):
            key, sep, value = item.partition("=")
            key = key.strip()
            if not sep or not key:
                raise ValueError(f"expected key=value, got {item!r}")
            if key == "ref_length_norm":
                ref = value.strip()
            elif key in kinds:
                kind = kinds[key]
                if isinstance(kind, str):  # postponed annotations, defensive
                    kind = {"bool": bool, "int": int, "float": float}.get(kind, str)
                overrides[key] = _parse_value(key, kind, value)
            else:
                valid = ", ".join(sorted(kinds) + ["ref_length_norm"])
                raise ValueError(f"unknown option {key!r}; valid options: {valid}")
    return EvalSpec(replace(base, **overrides), ref)


def reference_sqrt_score(
    model: analysis.FeatureModel, feats, inactive: frozenset[str] | None = None
) -> float:
    """
    Reference square-root length normalisation (PRD WP-2b step 3):
    ``sum(active weights) / sqrt(k)`` with ``k`` = the number of active weighted
    canonical features (groups, once collapsed) the card carries; 0 when ``k`` is
    0. Built only on ``model.breakdown_features``, so it follows the model's
    canonical form and mutes. WP-2b's ``length_norm="sqrt"`` must match this to
    1e-9 (scored with the same model built at ``length_norm="none"``).
    """
    contribs = model.breakdown_features(feats, inactive)
    if not contribs:
        return 0.0
    return sum(w for _, w in contribs) / sqrt(len(contribs))


def _scorer(spec: EvalSpec, model: analysis.FeatureModel):
    """``canonical feats -> score`` for one model under ``spec``."""
    if spec.ref_length_norm == "sqrt":
        return lambda feats: reference_sqrt_score(model, feats)
    return model.score_features


# --------------------------------------------------------------------------
# Commander data
# --------------------------------------------------------------------------


@dataclass
class Commander:
    """One panel commander, ready to evaluate."""

    slug: str
    name: str
    page_cards: list[dict]  # EDHRec page cards enriched from the bulk store
    candidates: list[dict]  # non-recommended colour-pool cards, basics excluded
    missing: list[str] = field(default_factory=list)  # page names not in bulk


def page_data(page: dict) -> dict:
    """The ``container.json_dict`` of a raw EDHRec payload (or ``page`` itself
    when it is already the parsed data, as ``edhrec._fetch_json_dict`` returns)."""
    if "container" in page:
        data = dict(page["container"]["json_dict"])
        data["panels"] = page.get("panels", {})
        return data
    return page


def fixture_path(slug: str) -> Path:
    return FIXTURES_DIR / f"edhrec_{slug}.json"


def load_page(slug: str) -> dict:
    """The frozen EDHRec page recorded for ``slug`` (parsed ``json_dict``)."""
    import json

    with open(fixture_path(slug), encoding="utf-8") as fh:
        return page_data(json.load(fh))


def fixture_sha256(slug: str) -> str:
    return hashlib.sha256(fixture_path(slug).read_bytes()).hexdigest()


def _is_basic(type_line: str) -> bool:
    return "Basic" in (type_line or "").split("—", 1)[0].split()


def prepare_commander(page: dict, slug: str = "") -> Commander:
    """
    Page cards (``edhrec.cards_from_data``, enriched with ``otags`` /
    ``type_line`` from the bulk store, as the route does; never a live lookup)
    and the candidate set (``scryfall.get_color_identity_pool`` minus page cards,
    the commander(s) and basic lands).
    """
    data = page_data(page)
    info = edhrec.commander_info_from_data(data)
    if info is None:
        raise ValueError(f"EDHRec page {slug!r} has no commander card")
    cards = edhrec.cards_from_data(data)
    missing = []
    for card in cards:
        rec = bulk.card_record(card["name"])
        if rec is None:
            missing.append(card["name"])
            continue
        card["oracle_id"] = rec["oracle_id"]
        card["otags"] = bulk.otags_for(rec["oracle_id"])
        card["type_line"] = rec["type_line"]
    excluded = {analysis.normalize_name(c["name"]) for c in cards}
    excluded.add(analysis.normalize_name(info["name"]))
    excluded |= {
        analysis.normalize_name(c["name"]) for c in edhrec.commanders_from_data(data)
    }
    candidates = [
        c
        for c in scryfall.get_color_identity_pool(info["color_identity"])
        if analysis.normalize_name(c["name"]) not in excluded
        and not _is_basic(c.get("type_line", ""))
    ]
    return Commander(slug or edhrec.slugify(info["name"]), info["name"], cards,
                     candidates, missing)


def _in_cycle_subtree(slug: str, memo: dict[str, bool]) -> bool:
    """True when ``slug`` is ``CYCLE_ROOT`` or one of its descendants."""
    if slug in memo:
        return memo[slug]
    memo[slug] = False  # cycle guard for bad hierarchy data
    result = slug == CYCLE_ROOT or any(
        _in_cycle_subtree(p, memo) for p in bulk.tag_parents_of(slug)
    )
    memo[slug] = result
    return result


def cycle_tags(card: dict, memo: dict[str, bool] | None = None) -> frozenset[str]:
    """The card's raw oracle tags that lie in the ``cycle`` subtree."""
    memo = {} if memo is None else memo
    return frozenset(t for t in card.get("otags") or [] if _in_cycle_subtree(t, memo))


def holdout_groups(page_cards: list[dict], holdout: str) -> list[frozenset[int]]:
    """
    For each page card j, the page indices removed from estimation when j is
    held out: ``{j}`` for ``"card"``; ``{j}`` plus every page card sharing a
    ``cycle``-subtree tag with j for ``"cycle"``.
    """
    if holdout == "card":
        return [frozenset((j,)) for j in range(len(page_cards))]
    if holdout != "cycle":
        raise ValueError(f"unknown holdout {holdout!r}; expected one of {HOLDOUTS}")
    memo: dict[str, bool] = {}
    tags = [cycle_tags(c, memo) for c in page_cards]
    by_tag: dict[str, set[int]] = {}
    for i, ts in enumerate(tags):
        for t in ts:
            by_tag.setdefault(t, set()).add(i)
    groups = []
    for j, ts in enumerate(tags):
        group = {j}
        for t in ts:
            group |= by_tag[t]
        groups.append(frozenset(group))
    return groups


# --------------------------------------------------------------------------
# Leave-one-out core
# --------------------------------------------------------------------------


class IncrementalCheckError(RuntimeError):
    """The incremental path disagreed with full recomputation on a spot check."""


class _LooRunner:
    """
    Leave-one-out for one commander under one ``EvalSpec``.

    Full path: per held-out card, build the model on the remaining page cards and
    score every distinct candidate feature tuple.

    Incremental path: score every tuple once with the FULL model (all page cards)
    and keep those scores sorted. A held-out model can only change the score of a
    tuple containing a raw feature whose *signature* -- its canonical form, the
    weights of the canonical ids, their identical-carrier groups and their
    default-inactive status -- differs from the full model's. Only tuples
    containing such a feature are re-scored; the percentile is the full model's
    count corrected by those tuples' old and new scores. This holds for any config
    whose ``canonical`` maps raw features one by one and whose score depends only
    on the canonical ids, their weights, their groups and the inactive set (true
    for the default model, the denylist, basics exclusion, parent inheritance,
    collapse, square-root normalisation and shrinkage -- shrinkage moves the page
    means and so changes every weight, which degenerates to full re-scoring).
    Basics exclusion and collapsing change which page cards the estimate uses;
    that needs nothing here, because every held-out model is rebuilt from the
    remaining page cards by ``analysis.build_model`` itself (no running sums are
    subtracted), and only candidate *scoring* is incremental. Every held-out
    model also re-scores a fixed sample of untouched tuples with the full path
    and raises ``IncrementalCheckError`` if any differs, so a config breaking
    the assumption fails loudly instead of being mis-measured.
    """

    def __init__(self, cmd: Commander, spec: EvalSpec, level: str,
                 include_types: bool):
        self.cmd = cmd
        self.spec = spec
        self.level = level
        self.include_types = include_types
        cfg = spec.config
        self.page_raw = [self._raw(c) for c in cmd.page_cards]
        counts: dict[tuple[str, ...], int] = {}
        for card in cmd.candidates:
            raw = self._raw(card)
            counts[raw] = counts.get(raw, 0) + 1
        self.tuples = list(counts)
        self.mult = list(counts.values())
        self.n_candidates = sum(self.mult)
        self.full_model = analysis.build_model(
            cmd.page_cards, level=level, include_types=include_types, config=cfg
        )
        self._incremental_ready = False

    def _raw(self, card: dict) -> tuple[str, ...]:
        return analysis.raw_features(
            card, level=self.level, include_types=self.include_types,
            config=self.spec.config,
        )

    def _model(self, drop: frozenset[int]) -> analysis.FeatureModel:
        others = [c for i, c in enumerate(self.cmd.page_cards) if i not in drop]
        return analysis.build_model(
            others, level=self.level, include_types=self.include_types,
            config=self.spec.config,
        )

    def _score_all(self, model) -> list[float]:
        score = _scorer(self.spec, model)
        canonical = model.canonical
        return [score(canonical(t)) for t in self.tuples]

    @staticmethod
    def _signature(model, feat: str):
        """Everything a raw feature contributes to a score: its canonical form,
        the weights of the canonical ids, their identical-carrier groups
        (``collapse_identical`` counts a group once, and ``length_norm``
        counts groups) and whether they are default-inactive (the denylist).
        Two models with equal signatures on every feature of a tuple score it
        identically."""
        canon = model.canonical((feat,))
        weights = model.weights
        inactive = model.default_inactive
        return (
            canon,
            tuple(weights.get(c) for c in canon),
            tuple(model.group_members(c) for c in canon),
            tuple(c in inactive for c in canon),
        )

    def _prepare_incremental(self) -> None:
        model = self.full_model
        self.full_scores = self._score_all(model)
        order = sorted(range(len(self.tuples)), key=self.full_scores.__getitem__)
        self.sorted_scores = [self.full_scores[i] for i in order]
        self.prefix = [0]
        for i in order:
            self.prefix.append(self.prefix[-1] + self.mult[i])
        index: dict[str, list[int]] = {}
        for i, t in enumerate(self.tuples):
            for f in t:
                index.setdefault(f, []).append(i)
        self.index = index
        self.universe = sorted(index)
        self.full_sig = {f: self._signature(model, f) for f in self.universe}
        n = len(self.tuples)
        step = max(1, n // _SPOT_CHECKS)
        self.spot = list(range(0, n, step))[:_SPOT_CHECKS]
        self._incremental_ready = True

    def _counts_full(self, model, mine: float) -> tuple[int, int]:
        below = ties = 0
        for s, m in zip(self._score_all(model), self.mult):
            if s < mine:
                below += m
            elif s == mine:
                ties += m
        return below, ties

    def _counts_incremental(self, model, mine: float) -> tuple[int, int]:
        if not self._incremental_ready:
            self._prepare_incremental()
        # A differing default-inactive set is handled feature by feature (it is
        # part of the signature), so the denylist keeps the fast path.
        if model.config != self.full_model.config:
            return self._counts_full(model, mine)
        sig = self._signature
        full_sig = self.full_sig
        affected: set[int] = set()
        for f in self.universe:
            if sig(model, f) != full_sig[f]:
                affected.update(self.index[f])
        lo = bisect_left(self.sorted_scores, mine)
        hi = bisect_right(self.sorted_scores, mine)
        below = self.prefix[lo]
        ties = self.prefix[hi] - self.prefix[lo]
        score = _scorer(self.spec, model)
        canonical = model.canonical
        for i in affected:
            m = self.mult[i]
            old = self.full_scores[i]
            if old < mine:
                below -= m
            elif old == mine:
                ties -= m
            new = score(canonical(self.tuples[i]))
            if new < mine:
                below += m
            elif new == mine:
                ties += m
        for i in self.spot:
            if i in affected:
                continue
            new = score(canonical(self.tuples[i]))
            if new != self.full_scores[i]:
                raise IncrementalCheckError(
                    f"{self.cmd.slug} / {self.spec.label()}: candidate features "
                    f"{self.tuples[i]} score {new!r} under a held-out model but "
                    f"{self.full_scores[i]!r} under the full model, although no "
                    "feature signature changed; run with incremental=False"
                )
        return below, ties

    def run(self, groups: list[frozenset[int]], incremental: bool) -> list[dict]:
        rows = []
        counts = self._counts_incremental if incremental else self._counts_full
        for j, card in enumerate(self.cmd.page_cards):
            model = self._model(groups[j])
            mine = _scorer(self.spec, model)(model.canonical(self.page_raw[j]))
            below, ties = counts(model, mine)
            rows.append({
                "name": card["name"],
                "synergy": card.get("edhrec_synergy", 0.0) or 0.0,
                "inclusion": card.get("edhrec_inclusion", 0.0) or 0.0,
                "score": mine,
                "pct": (below + 0.5 * ties) / self.n_candidates,
                "dropped": len(groups[j]),
            })
        return rows

    def model_profile(self) -> dict:
        """Full-model diagnostics: Spearman(score, number of active weighted
        features) over the candidates, and the share of positive active weight
        carried by features with support <= LOW_SUPPORT."""
        model = self.full_model
        score = _scorer(self.spec, model)
        scores, nfeats = [], []
        for t, m in zip(self.tuples, self.mult):
            canon = model.canonical(t)
            s = score(canon)
            k = len(model.breakdown_features(canon))
            scores.extend([s] * m)
            nfeats.extend([k] * m)
        active = [
            s for s in model.stats
            if s["weight"] > 0 and s["feature"] not in model.default_inactive
        ]
        pos = sum(s["weight"] for s in active)
        thin = sum(s["weight"] for s in active if s["support"] <= LOW_SUPPORT)
        return {
            "spearman_score_vs_nfeatures": _spearman(scores, nfeats),
            "pos_weight_share_support_le5": (thin / pos) if pos else None,
            # Stats rows: one per weighted feature, or per group once collapsed
            # (``weights`` then maps every member).
            "n_weighted_features": len(model.stats),
        }


def _spearman(xs, ys) -> float | None:
    try:
        return statistics.correlation(xs, ys, method="ranked")
    except (statistics.StatisticsError, ValueError):
        return None


def _quartiles(values: list[float]) -> tuple[float, float]:
    """(Q1, Q3) exactly as the paper script (``statistics.quantiles``, n=4)."""
    if len(values) < 2:
        v = values[0] if values else 0.0
        return v, v
    q = statistics.quantiles(values, n=4)
    return q[0], q[2]


def _summary(rows: list[dict]) -> dict:
    """Recall / AUC block over a list of per-card rows."""
    n = len(rows)
    pcts = [r["pct"] for r in rows]
    top1 = sum(1 for p in pcts if p >= TOP1)
    top5 = sum(1 for p in pcts if p >= TOP5)
    return {
        "n": n,
        "top1": top1,
        "top5": top5,
        "top1_share": (top1 / n) if n else None,
        "top5_share": (top5 / n) if n else None,
        "auc": statistics.mean(pcts) if n else None,
    }


def metrics_from_rows(rows: list[dict]) -> dict:
    """
    Per-commander metrics from per-card rows (each with ``synergy``, ``pct``,
    ``score``). Flags each row ``hi`` (synergy >= Q3) / ``lo`` (synergy <= Q1)
    in place and returns the PRD 7.3 block (the profile metrics are added by the
    caller).
    """
    syn = [r["synergy"] for r in rows]
    q1, q3 = _quartiles(syn)
    for r in rows:
        r["hi"] = r["synergy"] >= q3
        r["lo"] = r["synergy"] <= q1
    hi = _summary([r for r in rows if r["hi"]])
    lo = _summary([r for r in rows if r["lo"]])
    overall = _summary(rows)
    return {
        "n_page": len(rows),
        "synergy_q1": q1,
        "synergy_q3": q3,
        "n_hi": hi["n"],
        "hi_top1": hi["top1"],
        "hi_top5": hi["top5"],
        "hi_top1_share": hi["top1_share"],
        "hi_top5_share": hi["top5_share"],
        "auc_hi": hi["auc"],
        "auc": overall["auc"],
        "auc_lo": lo["auc"],
        "n_lo": lo["n"],
        "top1": overall["top1"],
        "top5": overall["top5"],
        "top1_share": overall["top1_share"],
        "top5_share": overall["top5_share"],
        "median_pct": statistics.median(r["pct"] for r in rows) if rows else None,
        "spearman_vs_synergy": _spearman([r["score"] for r in rows], syn),
    }


def _run_prepared(cmd: Commander, spec, level: str, include_types: bool,
                  holdout: str, incremental: bool) -> dict:
    spec = as_spec(spec)
    t0 = time.perf_counter()
    groups = holdout_groups(cmd.page_cards, holdout)
    runner = _LooRunner(cmd, spec, level, include_types)
    rows = runner.run(groups, incremental)
    result = metrics_from_rows(rows)
    result.update(runner.model_profile())
    result.update({
        "name": cmd.name,
        "n_candidates": runner.n_candidates,
        "n_distinct_candidate_features": len(runner.tuples),
        "missing_from_bulk": list(cmd.missing),
        "mean_dropped": statistics.mean(r["dropped"] for r in rows) if rows else 0,
        "n_with_cycle_mates": sum(1 for r in rows if r["dropped"] > 1),
        "seconds": round(time.perf_counter() - t0, 2),
        "cards": rows,
    })
    return result


def run_commander(page: dict, config, level: str = analysis.DEFAULT_LEVEL,
                  include_types: bool = False, holdout: str = "card",
                  incremental: bool = True) -> dict:
    """
    Leave-one-out for one EDHRec page (raw payload or parsed ``json_dict``)
    under one ``ScoringConfig`` / ``EvalSpec``. Returns the per-commander metric
    block plus per-card rows (``cards``: name, synergy, inclusion, LOO score,
    percentile, hi / lo quartile flags, cards dropped from estimation).
    """
    if holdout not in HOLDOUTS:
        raise ValueError(f"unknown holdout {holdout!r}; expected one of {HOLDOUTS}")
    cmd = prepare_commander(page)
    return _run_prepared(cmd, config, level, include_types, holdout, incremental)


def pooled(commanders: dict[str, dict]) -> dict:
    """Pool the per-card rows of several commanders (each top/bottom quartile
    stays defined per commander)."""
    rows = [r for res in commanders.values() for r in res["cards"]]
    hi = _summary([r for r in rows if r["hi"]])
    lo = _summary([r for r in rows if r["lo"]])
    overall = _summary(rows)
    return {
        "n_page": len(rows),
        "n_hi": hi["n"],
        "hi_top1": hi["top1"],
        "hi_top5": hi["top5"],
        "hi_top1_share": hi["top1_share"],
        "hi_top5_share": hi["top5_share"],
        "auc_hi": hi["auc"],
        "auc": overall["auc"],
        "auc_lo": lo["auc"],
        "n_lo": lo["n"],
        "top1": overall["top1"],
        "top5": overall["top5"],
        "top1_share": overall["top1_share"],
        "top5_share": overall["top5_share"],
    }


def run_panel(configs: dict, slugs=PANEL, holdout: str = "card", *,
              pages: dict[str, dict] | None = None,
              level: str = analysis.DEFAULT_LEVEL, include_types: bool = False,
              incremental: bool = True) -> dict:
    """
    Evaluate several named configs (``ScoringConfig`` or ``EvalSpec``) on the
    same commanders and data in one pass. EDHRec pages come from ``pages`` or
    else from the frozen fixtures (whose SHA-256 is recorded); the candidate pool
    is the currently loaded bulk store (its ``as_of`` is recorded).

    Returns ``{"holdout", "level", "include_types", "slugs", "as_of",
    "fixtures", "configs": {name: {"spec", "commanders": {slug: metrics},
    "pooled", "seconds"}}}``.
    """
    if holdout not in HOLDOUTS:
        raise ValueError(f"unknown holdout {holdout!r}; expected one of {HOLDOUTS}")
    specs = {name: as_spec(cfg) for name, cfg in configs.items()}
    out = {
        "holdout": holdout,
        "level": level,
        "include_types": include_types,
        "incremental": incremental,
        "slugs": list(slugs),
        "as_of": bulk.snapshot_info().get("as_of"),
        "fixtures": {},
        "configs": {
            name: {"spec": spec.describe(), "commanders": {}, "seconds": 0.0}
            for name, spec in specs.items()
        },
    }
    for slug in slugs:
        if pages is not None and slug in pages:
            page = pages[slug]
        else:
            page = load_page(slug)
            out["fixtures"][slug] = fixture_sha256(slug)
        cmd = prepare_commander(page, slug)
        for name, spec in specs.items():
            res = _run_prepared(cmd, spec, level, include_types, holdout, incremental)
            entry = out["configs"][name]
            entry["commanders"][slug] = res
            entry["seconds"] = round(entry["seconds"] + res["seconds"], 2)
    for entry in out["configs"].values():
        entry["pooled"] = pooled(entry["commanders"])
    return out


# --------------------------------------------------------------------------
# Gate
# --------------------------------------------------------------------------

_GATE_METRICS = (("hi_top1", "top-1%"), ("hi_top5", "top-5%"))


def gate_deltas(baseline: dict, candidate: dict) -> dict:
    """Per-commander and pooled candidate-minus-baseline held-out-card counts for
    the gated metrics. Raises ``ValueError`` unless the two results are paired
    (same commanders, same target cards)."""
    b_cmd, c_cmd = baseline["commanders"], candidate["commanders"]
    if list(b_cmd) != list(c_cmd):
        raise ValueError(
            f"unpaired results: commanders {list(b_cmd)} vs {list(c_cmd)}"
        )
    for slug in b_cmd:
        if b_cmd[slug]["n_hi"] != c_cmd[slug]["n_hi"]:
            raise ValueError(
                f"unpaired results for {slug}: {b_cmd[slug]['n_hi']} vs "
                f"{c_cmd[slug]['n_hi']} target cards"
            )
    deltas = {
        slug: {m: c_cmd[slug][m] - b_cmd[slug][m] for m, _ in _GATE_METRICS}
        for slug in b_cmd
    }
    deltas["pooled"] = {
        m: candidate["pooled"][m] - baseline["pooled"][m] for m, _ in _GATE_METRICS
    }
    return deltas


def gate(baseline: dict, candidate: dict,
         tolerance: int = GATE_TOLERANCE_CARDS) -> tuple[bool, list[str]]:
    """
    PRD 7.3 gate on two paired ``run_panel`` config results (``configs[name]``):
    pass when pooled top-1% and top-5% recall of the top-synergy-quartile cards
    are both not lower than the baseline's, and no commander loses more than
    ``tolerance`` held-out cards on either. ``tolerance=0`` is the strict
    reading. Returns ``(passed, lines)``; the lines explain every check.
    """
    deltas = gate_deltas(baseline, candidate)
    lines: list[str] = []
    passed = True
    for metric, label in _GATE_METRICS:
        b, c = baseline["pooled"][metric], candidate["pooled"][metric]
        ok = c >= b
        passed &= ok
        lines.append(
            f"{'ok  ' if ok else 'FAIL'} pooled {label} recall {b} -> {c} "
            f"({c - b:+d} of {baseline['pooled']['n_hi']})"
        )
    for slug, d in deltas.items():
        if slug == "pooled":
            continue
        for metric, label in _GATE_METRICS:
            delta = d[metric]
            ok = delta >= -tolerance
            passed &= ok
            if delta < 0 or not ok:
                lines.append(
                    f"{'ok  ' if ok else 'FAIL'} {slug} {label} {delta:+d} "
                    f"(tolerance {tolerance})"
                )
    lines.append(f"verdict (tolerance {tolerance}): {'PASS' if passed else 'FAIL'}")
    return passed, lines
