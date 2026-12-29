"""The gate: what an eval run's numbers mean for CI.

Five verdicts, worst first, each with its exit code::

    error         3   infrastructure: too many trials errored, or the run
                      did not judge every case (the source broke, it stopped)
    regressed     1   worse than the baseline — confidently, and by more than
                      the tolerance — or a must-pass case that passed there
                      now fails
    failed        1   an absolute threshold missed (the 1.9.0 gate), or a
                      must-pass case fails with no baseline to compare to
    inconclusive  0   the data cannot rule out a drop larger than the
                      tolerance; 2 under ``strict``
    pass          0

Against a baseline, each **gated** metric (``pass`` unless said otherwise)
is compared on the cases both runs share — paired, so each case is its own
control (:func:`~operonx.app.evals.stats.compare_paired`). The gated
metrics' p-values are Holm-adjusted; every other check is compared too and
reported with Benjamini–Hochberg q-values, as exploratory — it never gates.
For a gated metric with difference ``d = B − A``::

    d < −tolerance and p_holm < alpha      → regressed
    ci_lo(d) ≥ −tolerance                  → pass
    otherwise                              → inconclusive

A **measure** (:mod:`.measures`: an error rate, an F1, a mean score) is
compared the same way, its number recomputed on each resample of the cases;
for one to be kept low (``higher_is_better=False``) the signs turn over.
Resamples of a few cases can all agree, so two limits hold whatever they say:
with one case (or cluster) a measure is ``inconclusive``, and its p is never
below ``2^(1-k)`` for *k* changed cases — at ``alpha=0.05`` it takes 6 to
regress, as with McNemar's test on pass and fail.

A trial that did not run counts as failed. With ``errors="apart"`` it is a
failure of the machine instead: in no metric, counted by itself, and still
held to ``max_error_rate``.

Either way a measure is only of the tries it could measure. The gate's
reasons say how many of a gating measure's tries were left out of the new
run, and when that is more than the baseline's, the measure cannot ``pass``:
it is ``inconclusive``, unless ``Gate(allow_left_out=True)``.
"""

from __future__ import annotations

import json
import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from .measures import Measure
from .stats import (
    Estimate,
    benjamini_hochberg,
    compare_paired,
    holm,
    percentile_interval,
    resampled_columns,
    sample_size_for_mean,
    seed_of,
)

__all__ = [
    "CaseOutcome",
    "check_ranges",
    "comparability",
    "compare_runs",
    "EXIT_CODES",
    "Gate",
    "PASS_METRIC",
    "VERDICTS",
    "decide",
    "exit_code",
    "flip_class",
    "left_out_said",
    "measure_values",
    "outcomes",
    "read_checks",
    "said",
]

#: The metric every eval has: a trial passes when every check passes.
PASS_METRIC = "pass"

PASS, INCONCLUSIVE, FAILED, REGRESSED, ERROR = (
    "pass",
    "inconclusive",
    "failed",
    "regressed",
    "error",
)
#: Best to worst; a run's verdict is the worst of its findings.
VERDICTS = (PASS, INCONCLUSIVE, FAILED, REGRESSED, ERROR)
EXIT_CODES = {PASS: 0, INCONCLUSIVE: 0, FAILED: 1, REGRESSED: 1, ERROR: 3}
STRICT_INCONCLUSIVE_EXIT = 2

STABLE_PASS, STABLE_FAIL, FLAKY = "stable_pass", "stable_fail", "flaky"

#: How many case ids a flip class lists in run.json (the counts are whole).
FLIP_LIST_MAX = 50

#: Below this many resampled units (cases, or clusters) a percentile
#: bootstrap interval runs narrow, and the report says so.
BOOTSTRAP_MIN_UNITS = 30

#: Replicates for a measure's interval: it is recomputed whole on each, so
#: half the default of a mean's.
MEASURE_REPLICATES = 1000

#: What a trial that did not run is: a failed one, or kept apart.
ERRORS = ("fail", "apart")


# ── per-case outcomes ────────────────────────────────────────────────────


@dataclass
class CaseOutcome:
    """Every trial of one case: whether it passed, per check, and errors."""

    case: str
    case_hash: Optional[str] = None
    cluster: Optional[str] = None
    tags: Tuple[str, ...] = ()
    passed: List[bool] = field(default_factory=list)
    checks: Dict[str, List[bool]] = field(default_factory=dict)
    errored: int = 0
    #: Per try, what measures read: a check's score, a measure's counts.
    scores: Dict[str, List[float]] = field(default_factory=dict)
    counts: Dict[str, List[Any]] = field(default_factory=dict)

    def share(self, metric: str) -> Optional[float]:
        """The share of this case's trials that passed *metric* (``pass``
        or a check's name); ``None`` when no trial measured it."""
        got = self.passed if metric == PASS_METRIC else self.checks.get(metric)
        return sum(got) / len(got) if got else None

    @property
    def stability(self) -> Optional[str]:
        if not self.passed:  # no try ran (errors="apart")
            return None
        if all(self.passed):
            return STABLE_PASS
        return STABLE_FAIL if not any(self.passed) else FLAKY


def outcomes(trials: Iterable[Mapping[str, Any]], errors: str = "fail") -> Dict[str, CaseOutcome]:
    """Trials grouped by case. A trial is ``{case, passed, checks, error,
    case_hash?, cluster?, tags?, scores?, counts?}``; ``checks`` maps a name
    to a bool. With ``errors="apart"`` a trial that errored is only counted."""
    out: Dict[str, CaseOutcome] = {}
    for t in trials:
        key = str(t["case"])
        o = out.get(key)
        if o is None:
            o = out[key] = CaseOutcome(
                key,
                case_hash=t.get("case_hash"),
                cluster=t.get("cluster"),
                tags=tuple(t.get("tags") or ()),
            )
        o.errored += int(bool(t.get("error")))
        if errors == "apart" and t.get("error"):
            continue
        o.passed.append(bool(t["passed"]))
        for name, ok in (t.get("checks") or {}).items():
            o.checks.setdefault(name, []).append(bool(ok))
        for name, x in (t.get("scores") or {}).items():
            o.scores.setdefault(name, []).append(x)
        for name, x in (t.get("counts") or {}).items():
            o.counts.setdefault(name, []).append(x)
    return out


def read_checks(
    checks: Mapping[str, Mapping[str, Any]], measured: Mapping[str, Mapping[str, Any]]
) -> Dict[str, Any]:
    """A recorded trial's checks and measured parts as :func:`outcomes`
    reads them. A check that could not decide has no score."""
    return {
        "checks": {k: bool(c.get("passed")) for k, c in checks.items()},
        "scores": {
            k: float(c["score"] if c.get("score") is not None else bool(c.get("passed")))
            for k, c in checks.items()
            if not c.get("error")
        },
        "counts": {k: m["counts"] for k, m in measured.items() if m.get("counts") is not None},
    }


def trials_of_items(items: Iterable[Any]) -> List[Dict[str, Any]]:
    """A recorded run's items as trials — for a baseline. A 1.9.0 record
    has no ``case`` on its verdicts: the item key is the case."""
    out = []
    for item in items:
        v = getattr(item, "verdict", None)
        if not v:
            continue
        out.append(
            {
                "case": v.get("case", item.key),
                "passed": v.get("passed", False),
                **read_checks(v.get("checks") or {}, v.get("measured") or {}),
                "error": bool(v.get("error")),
                "case_hash": v.get("case_hash"),
                "cluster": v.get("cluster"),
                "tags": v.get("tags") or (),
            }
        )
    return out


# ── the gate ─────────────────────────────────────────────────────────────

PerMetric = Union[float, Mapping[str, float], None]


def _per_metric(value: PerMetric, what: str) -> Dict[str, float]:
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return {str(k): float(v) for k, v in value.items()}
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return {PASS_METRIC: float(value)}
    raise TypeError(f"Gate({what}=…) takes a number or {{metric: number}}, not {value!r}")


@dataclass
class Gate:
    """When an eval run passes, as data. See the module docstring.

    Args:
        threshold: Absolute floor(s): a number for the ``pass`` rate, or
            ``{metric: floor}``. A metric under its floor fails the run —
            exactly ``Eval(threshold=…)``'s 1.9.0 rule.
        baseline: What to compare against: ``"latest"`` (this eval's last
            finished run, fixed when the run starts), a run id under its
            ``record_dir``, or a commit's experiment from the score store:
            ``"git:<ref>"`` is the one at ``git merge-base HEAD <ref>``,
            ``"main"`` is ``"git:origin/main"``.
        tolerance: How large a drop matters, per gated metric (a number,
            or ``{metric: number}``). Required with a ``baseline``.
        metrics: The metrics compared against the baseline that can gate
            (default ``["pass"]``); the other checks are compared too, as
            exploratory.
        must_pass_tag: Cases with this tag are a deterministic tier (see
            the module docstring). ``None`` turns it off.
        max_error_rate: The share of trials that may error (failed or
            timed out) before the run is an infrastructure ``error``.
        alpha: The significance level, after Holm adjustment.
        strict: An ``inconclusive`` run exits 2 instead of 0.
        bootstrap: Bootstrap replicates for each comparison's CI (a measure's
            takes at most 1000).
        errors: What a trial that did not run is: ``"fail"`` (a failed one,
            the default) or ``"apart"`` (in no metric; counted by itself).
        allow_left_out: Let a gating measure pass although more tries are
            left out of it than in the baseline (they did not run, or could
            not be measured). The reasons still say how many.

    A measure's name (``"wer"``) goes where a check's does: ``metrics``,
    ``tolerance`` (in the measure's own unit, so 0.01 is one point of an
    error rate) and ``threshold`` — the worst value allowed, a ceiling for a
    measure to be kept low.
    """

    threshold: PerMetric = None
    baseline: Optional[str] = None
    tolerance: PerMetric = None
    metrics: Optional[Sequence[str]] = None
    must_pass_tag: Optional[str] = "critical"
    max_error_rate: float = 0.05
    alpha: float = 0.05
    strict: bool = False
    bootstrap: int = 2000
    errors: str = "fail"
    allow_left_out: bool = False

    def __post_init__(self) -> None:
        self._thresholds = _per_metric(self.threshold, "threshold")
        self._tolerances = _per_metric(self.tolerance, "tolerance")
        # any other name may be a measure, whose unit the gate does not know:
        # whoever holds the measures checks the rest (check_ranges)
        for name, t in self._thresholds.items():
            if name == PASS_METRIC and not 0 <= t <= 1:
                raise ValueError(f"Gate: threshold for {name!r} is a pass rate in [0, 1], not {t}")
            if not math.isfinite(t):
                raise ValueError(f"Gate: threshold for {name!r} is a number, not {t}")
        for name, t in self._tolerances.items():
            if name == PASS_METRIC and not 0 <= t <= 1:
                raise ValueError(f"Gate: tolerance for {name!r} is a drop in [0, 1], not {t}")
            if not 0 <= t < math.inf:
                raise ValueError(f"Gate: tolerance for {name!r} is a margin of 0 or more, not {t}")
        if self.errors not in ERRORS:
            raise ValueError(f"Gate(errors={self.errors!r}): 'fail' or 'apart'")
        if self.baseline is not None:
            text = str(self.baseline)
            if text == "git:" or not text.strip():
                raise ValueError(
                    f"Gate(baseline={text!r}) names no baseline: 'latest', a run id, "
                    "'main' or 'git:<ref>'"
                )
            missing = [m for m in self.gated() if m not in self._tolerances]
            if missing:
                raise ValueError(
                    f"Gate(baseline={text!r}) needs a tolerance for {missing}: how large a "
                    "drop matters, e.g. tolerance=0.03 (3 points). A default of 0 would "
                    "call nearly every comparison inconclusive, and any other default is a guess"
                )
        if not 0 <= self.max_error_rate <= 1:
            raise ValueError("Gate: max_error_rate is a share of trials in [0, 1]")
        if not 0 < self.alpha < 1:
            raise ValueError("Gate: alpha is a significance level in (0, 1)")
        if int(self.bootstrap) < 100:
            raise ValueError("Gate: bootstrap wants at least 100 replicates")

    def gated(self) -> List[str]:
        """The metrics a baseline comparison may fail the run on."""
        return list(self.metrics) if self.metrics else [PASS_METRIC]

    def thresholds(self) -> Dict[str, float]:
        return dict(self._thresholds)

    def tolerance_for(self, metric: str) -> Optional[float]:
        """How large a drop of *metric* matters; ``None`` when the gate does
        not say (a comparison then reports it without a verdict)."""
        return self._tolerances.get(metric)

    def named_metrics(self) -> List[str]:
        """Every metric name the gate mentions, to check against the eval's."""
        names = set(self._thresholds) | set(self._tolerances)
        if self.metrics:
            names |= set(self.metrics)
        return sorted(names)

    def describe(self) -> Dict[str, Any]:
        out = {
            "threshold": self.threshold,
            "baseline": self.baseline,
            "tolerance": self.tolerance,
            "metrics": self.gated(),
            "must_pass_tag": self.must_pass_tag,
            "max_error_rate": self.max_error_rate,
            "alpha": self.alpha,
            "strict": self.strict,
            "errors": self.errors if self.errors != "fail" else None,
            "allow_left_out": self.allow_left_out or None,
        }
        return {k: v for k, v in out.items() if v is not None}


def check_ranges(gate: Gate, measures: Iterable[str]) -> None:
    """A check's threshold and tolerance are shares; only a measure's may be
    any number."""
    measures = set(measures)
    for what, values in (("threshold", gate._thresholds), ("tolerance", gate._tolerances)):
        for name, t in values.items():
            if name not in measures and not 0 <= t <= 1:
                raise ValueError(f"Gate: {what} for {name!r} is a share in [0, 1], not {t}")


def exit_code(verdict: str, strict: bool = False) -> int:
    if verdict == INCONCLUSIVE and strict:
        return STRICT_INCONCLUSIVE_EXIT
    return EXIT_CODES[verdict]


def _worst(verdicts: Iterable[str]) -> str:
    return max(verdicts, key=VERDICTS.index, default=PASS)


# ── measures ─────────────────────────────────────────────────────────────


def _units(
    sides: Sequence[Sequence[Mapping[Any, float]]], clusters: Sequence[str]
) -> List[Dict[Any, float]]:
    """Each cluster's parts summed, keyed ``(side, part)``; *sides* holds,
    per case, its parts in each run."""
    out: Dict[str, Dict[Any, float]] = {}
    for runs, cluster in zip(sides, clusters):
        unit = out.setdefault(cluster, {})
        for side, parts in enumerate(runs):
            for key, x in parts.items():
                unit[side, key] = unit.get((side, key), 0) + x
    return list(out.values())


def _total(units: Sequence[Mapping[Any, float]]) -> Dict[Any, float]:
    out: Dict[Any, float] = {}
    for unit in units:
        for key, x in unit.items():
            out[key] = out.get(key, 0) + x
    return out


def _side(totals: Mapping[Any, float], side: int) -> Dict[Any, float]:
    return {key: x for (s, key), x in totals.items() if s == side}


def measure_values(
    measures: Mapping[str, Measure],
    cases: Mapping[str, CaseOutcome],
    *,
    replicates: int = MEASURE_REPLICATES,
    confidence: float = 0.95,
) -> Dict[str, Dict[str, Any]]:
    """Each measure over one run's cases, with its interval. ``n`` counts
    the cases it holds, ``left_out`` those no try of measured it (it did not
    run, had no expected value, or the check could not decide)."""
    out: Dict[str, Dict[str, Any]] = {}
    for name, m in measures.items():
        held = [(c, p) for c, o in sorted(cases.items()) if (p := m.parts(o)) is not None]
        entry: Dict[str, Any] = {**m.spec(), "n": len(held), "left_out": len(cases) - len(held)}
        out[name] = entry
        if not held:
            continue
        units = _units([[p] for _, p in held], [cases[c].cluster or c for c, _ in held])
        full = _side(_total(units), 0)
        if not m.holds(full):
            entry.update(n=0, left_out=len(cases))
            continue
        classes = m.classes(full)
        seed = seed_of("measure", name, repr(units))
        columns = resampled_columns(units, replicates=replicates, seed=seed)
        reps, _ = m.values(_side(columns, 0), replicates, classes)
        lo, hi, _ = percentile_interval(reps, confidence)
        entry.update(value=round(m.value(full, classes), 6), ci_lo=round(lo, 6), ci_hi=round(hi, 6))
        if m.kind == "f1" and m.label is None:
            entry["classes"] = {c: round(m.value(full, [c]), 6) for c in classes}
    return out


def _left_out(gate: Gate, m: Measure, cases: Mapping[str, CaseOutcome], ids: Iterable[str]) -> int:
    """The tries of the cases *ids* that *m* does not hold."""
    total = 0
    for c in ids:
        o = cases[c]
        tries = len(o.passed) + (o.errored if gate.errors == "apart" else 0)
        total += max(0, tries - len(m.measured(o)))
    return total


def left_out_said(gate: Gate, name: str, new: int, base: Optional[int]) -> str:
    """The warning for tries a gating measure of the new run does not hold."""
    text = (
        f"warning: {name}: {new} tries of the new run were left out (they did not run or "
        "could not be measured); the measure is of the others"
    )
    if base is not None:
        text += f" (left out of the baseline: {base})"
        if new > base and not gate.allow_left_out:
            text += ". More than the baseline's, so it cannot pass"
    return text


def _shared(
    base: Mapping[str, CaseOutcome], cur: Mapping[str, CaseOutcome]
) -> Tuple[List[str], List[str]]:
    """The cases both runs hold, by ``case_hash``: ``(unchanged, changed)``."""
    shared = sorted(set(base) & set(cur))
    changed = [
        c
        for c in shared
        if base[c].case_hash and cur[c].case_hash and base[c].case_hash != cur[c].case_hash
    ]
    return [c for c in shared if c not in set(changed)], changed


def _compare_measure(
    gate: Gate,
    m: Measure,
    base: Mapping[str, CaseOutcome],
    cur: Mapping[str, CaseOutcome],
    ids: Sequence[str],
    baseline_id: str,
) -> Optional[Dict[str, Any]]:
    """One measure of *cur* against *base* on the cases both measured:
    resample the cases (or clusters), compute both numbers, take the
    difference."""
    held, sides = [], []
    for c in ids:
        a, b = m.parts(base[c]), m.parts(cur[c])
        if a is not None and b is not None:
            held.append(c)
            sides.append([a, b])
    if not held:
        return None
    units = _units(sides, [cur[c].cluster or c for c in held])
    full = _total(units)
    a_all, b_all = _side(full, 0), _side(full, 1)
    if not (m.holds(a_all) or m.holds(b_all)):
        return None
    classes = m.classes(a_all)
    each = classes if m.kind == "f1" and m.label is None else []
    seed = seed_of("gate", baseline_id, m.name, repr(units))
    replicates = min(int(gate.bootstrap), MEASURE_REPLICATES)
    columns = resampled_columns(units, replicates=replicates, seed=seed)
    a_reps, a_each = m.values(_side(columns, 0), replicates, classes)
    b_reps, b_each = m.values(_side(columns, 1), replicates, classes)
    diffs = [b - a for a, b in zip(a_reps, b_reps)]
    by_class = {c: [b - a for a, b in zip(a_each[c], b_each[c])] for c in each}
    # no paired test of k changed units has p below 2^(1-k) (McNemar's, for
    # pass and fail), however alike its resamples: 1 changed unit says nothing
    changed = sum(1 for u in units if _side(u, 0) != _side(u, 1))
    least_p = min(1.0, 2.0 ** (1 - changed))

    def told(of: Sequence[str], reps: Sequence[float]) -> Dict[str, float]:
        a, b = m.value(a_all, of), m.value(b_all, of)
        lo, hi, p = percentile_interval(reps, 1 - gate.alpha)
        got = {"a": a, "b": b, "diff": b - a, "ci_lo": lo, "ci_hi": hi, "p": max(p, least_p)}
        return {k: round(v, 6) for k, v in got.items()}

    out: Dict[str, Any] = {
        "n": len(held),
        **told(classes, diffs),
        "method": "bootstrap-clustered" if len(units) < len(held) else "bootstrap",
        "units": len(units),
        "unit": m.unit,
        "higher_is_better": m.higher_is_better,
        "left_out": len(ids) - len(held),
        "left_out_tries": {
            "baseline": _left_out(gate, m, base, ids),
            "new": _left_out(gate, m, cur, ids),
        },
    }
    if len(units) > 1:  # the spread of one unit's paired difference, for how many cases
        out["sd"] = round(statistics.stdev(diffs) * math.sqrt(len(units)), 6)
    if each:
        out["classes"] = {c: told([c], by_class[c]) for c in each}
    return out


def _judge_measure(
    t: Dict[str, Any], tol: float, alpha: float, allow_left_out: bool = False
) -> None:
    sign = 1 if t["higher_is_better"] else -1
    gain = sign * t["diff"]
    worst = t["ci_lo"] if sign > 0 else -t["ci_hi"]
    if t["units"] < 2:  # every resample is that one unit: there is no interval
        t["verdict"] = INCONCLUSIVE
    elif gain < -tol and t["p_holm"] < alpha:
        t["verdict"] = REGRESSED
    elif worst >= -tol:
        tries = t["left_out_tries"]
        # a "pass" on fewer of the tries than before may be of the easy ones
        held_back = tries["new"] > tries["baseline"] and not allow_left_out
        t["verdict"] = INCONCLUSIVE if held_back else PASS
    else:
        t["verdict"] = INCONCLUSIVE
        if tol > 0 and t.get("sd") is not None:
            units = sample_size_for_mean(t["sd"], tol, alpha=alpha)
            t["cases_more"] = max(0, math.ceil(units * t["n"] / t["units"]) - t["n"])


def said(t: Mapping[str, Any]) -> str:
    """A judged test in one line, without what it was compared with."""
    share = t.get("unit", "share") == "share"
    scale, unit = (100, " pts") if share else (1, "")
    diff, lo, hi = (
        format(t[k] * scale, "+.1f" if share else "+.4g") for k in ("diff", "ci_lo", "ci_hi")
    )
    tol = format(t["tolerance"] * scale, ".1f" if share else ".4g")
    more = f"; about {t['cases_more']} more cases would settle it" if t.get("cases_more") else ""
    if "higher_is_better" in t and t["units"] < 2:
        more = "; one case (or cluster) gives no interval"
    return (
        f"{t['metric']}: {diff}{unit} [{lo}, {hi}], p={t['p_holm']:.3g} ({t['method']}, Holm), "
        f"tolerance {tol}{unit} → {t['verdict']}{more}"
    )


# ── comparing two runs ───────────────────────────────────────────────────


#: How a case moved between two runs, by its stability across repeats.
FLIP_CLASSES = ("regressed", "fixed", "destabilised", "stabilised")


def flip_class(base: CaseOutcome, cur: CaseOutcome) -> Optional[str]:
    """How one case moved from *base* to *cur*: ``regressed`` (always
    passed, now always fails), ``fixed`` (the reverse), ``destabilised``
    (always passed, now not always), ``stabilised`` (not always, now
    always); ``None`` when it did not move — the same stability, or flaky
    on both sides (noise)."""
    a, b = base.stability, cur.stability
    if a == STABLE_PASS and b == STABLE_FAIL:
        return "regressed"
    if a == STABLE_FAIL and b == STABLE_PASS:
        return "fixed"
    if a == STABLE_PASS and b != STABLE_PASS:
        return "destabilised"
    if a != STABLE_PASS and b == STABLE_PASS:
        return "stabilised"
    return None


def _flips(
    base: Mapping[str, CaseOutcome], cur: Mapping[str, CaseOutcome], ids: Sequence[str]
) -> Dict[str, Any]:
    """Cases that changed, classed by stability across repeats."""
    ids = [c for c in ids if base[c].passed and cur[c].passed]  # both ran
    classes: Dict[str, List[str]] = {k: [] for k in FLIP_CLASSES}
    for c in ids:
        moved = flip_class(base[c], cur[c])
        if moved is not None:
            classes[moved].append(c)
    out: Dict[str, Any] = {k: len(v) for k, v in classes.items()}
    out["cases"] = {k: v[:FLIP_LIST_MAX] for k, v in classes.items() if v}
    # one trial each side cannot tell a flip from a flake
    out["verified"] = all(len(base[c].passed) > 1 and len(cur[c].passed) > 1 for c in ids)
    return out


def compare_runs(
    gate: Gate,
    base: Mapping[str, CaseOutcome],
    cur: Mapping[str, CaseOutcome],
    *,
    baseline_id: str,
    measures: Optional[Mapping[str, Measure]] = None,
) -> Dict[str, Any]:
    """Every metric of *cur* against *base*, on the cases both hold with
    the same ``case_hash``; gated metrics judged, the rest exploratory."""
    ids, changed = _shared(base, cur)
    names = [PASS_METRIC] + sorted({m for o in cur.values() for m in o.checks})
    gated = set(gate.gated())
    tests: List[Dict[str, Any]] = []
    skipped: List[str] = []
    for metric in names:
        rows = [(c, base[c].share(metric), cur[c].share(metric)) for c in ids]
        rows = [r for r in rows if r[1] is not None and r[2] is not None]
        if not rows:
            skipped.append(metric)
            continue
        a = [r[1] for r in rows]
        b = [r[2] for r in rows]
        clusters = [cur[r[0]].cluster or r[0] for r in rows]
        seed = seed_of("gate", baseline_id, metric, json.dumps(rows))
        comp = compare_paired(
            a, b, clusters, replicates=int(gate.bootstrap), seed=seed, confidence=1 - gate.alpha
        )
        tests.append({"metric": metric, "gated": metric in gated, **comp.as_dict()})
    for name, m in (measures or {}).items():
        got = _compare_measure(gate, m, base, cur, ids, baseline_id)
        if got is None:
            skipped.append(name)
        else:
            tests.append({"metric": name, "gated": name in gated, **got})

    for group, adjust, key in (
        ([t for t in tests if t["gated"]], holm, "p_holm"),
        ([t for t in tests if not t["gated"]], benjamini_hochberg, "q_bh"),
    ):
        for t, adj in zip(group, adjust([t["p"] for t in group])):
            t[key] = round(adj, 6)

    for t in tests:
        if t["gated"]:
            tol = gate.tolerance_for(t["metric"])
            if tol is None:
                continue  # compared, not judged: nobody said what drop matters
            t["tolerance"] = tol
            if "higher_is_better" in t:
                _judge_measure(t, tol, gate.alpha, gate.allow_left_out)
            elif t["diff"] < -tol and t["p_holm"] < gate.alpha:
                t["verdict"] = REGRESSED
            elif t["ci_lo"] >= -tol:
                t["verdict"] = PASS
            else:
                t["verdict"] = INCONCLUSIVE
        else:
            t["significant"] = t["q_bh"] < gate.alpha
    return {
        "cases": len(ids),
        "changed_cases": len(changed),
        "only_in_baseline": len(set(base) - set(cur)),
        "only_in_this_run": len(set(cur) - set(base)),
        "tests": tests,
        "not_compared": skipped,
        "flips": _flips(base, cur, ids),
    }


def comparability(
    base_id: str,
    base_fp: Optional[Mapping],
    fingerprint: Optional[Mapping],
    cases: int,
) -> List[str]:
    """What makes two experiments less than directly comparable: a
    baseline with no fingerprint, or another dataset or evaluator set."""
    if not base_fp:
        return [f"baseline {base_id} has no fingerprint: comparable only by case id"]
    out = []
    for k in ("dataset_version", "evaluators_hash"):
        if fingerprint and base_fp.get(k) != fingerprint.get(k):
            out.append(
                f"{k} differs from baseline {base_id}: compared on the "
                f"{cases} shared, unchanged cases"
            )
    return out


# ── the decision ─────────────────────────────────────────────────────────


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def decide(
    gate: Gate,
    *,
    current: Mapping[str, CaseOutcome],
    metrics: Mapping[str, Estimate],
    complete: bool,
    baseline: Optional[Tuple[str, Mapping[str, CaseOutcome], Optional[Mapping]]] = None,
    fingerprint: Optional[Mapping] = None,
    measures: Optional[Mapping[str, Measure]] = None,
    values: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """The gate's verdict on one run, with every reason it found.

    *baseline* is ``(run_id, outcomes, fingerprint)``, or ``None`` when
    there is none (the comparison is then skipped and said so).
    """
    found: List[str] = []
    reasons: List[str] = []
    warnings: List[str] = []
    errored = sum(o.errored for o in current.values())
    trials = sum(len(o.passed) for o in current.values())
    if gate.errors == "apart":
        trials += errored
    error_rate = errored / trials if trials else 0.0

    if not complete:
        found.append(ERROR)
        reasons.append(
            "the run did not reach every case (its source broke or it was stopped): "
            "the numbers describe part of the dataset"
        )
    if error_rate > gate.max_error_rate:
        found.append(ERROR)
        reasons.append(
            f"{errored} of {trials} trials errored ({_pct(error_rate)} > max_error_rate "
            f"{_pct(gate.max_error_rate)}): an infrastructure failure, not a quality verdict"
        )

    measures = measures or {}
    if values is None:
        values = measure_values(measures, current)
    for metric, floor in gate.thresholds().items():
        if metric in measures:
            got, higher = values[metric].get("value"), measures[metric].higher_is_better
            if got is None:
                found.append(FAILED)
                reasons.append(f"{metric}: no case measured it, so its threshold is unmet")
            elif (got < floor) if higher else (got > floor):
                found.append(FAILED)
                reasons.append(f"{metric}: {got:.4g} {'<' if higher else '>'} threshold {floor:g}")
            continue
        est = metrics.get(metric)
        if est is None:
            found.append(FAILED)
            reasons.append(
                f"{metric}: no case measured it, so its threshold {_pct(floor)} is unmet"
            )
        elif est.mean < floor:
            found.append(FAILED)
            reasons.append(f"{metric}: {_pct(est.mean)} < threshold {_pct(floor)}")

    base_outcomes = baseline[1] if baseline else None
    must: Dict[str, Any] = {}
    if gate.must_pass_tag:
        tagged = [o for o in current.values() if gate.must_pass_tag in o.tags]
        broken = []
        for o in tagged:
            if not o.passed:
                found.append(INCONCLUSIVE)
                reasons.append(
                    f"must-pass case {o.case!r} did not run ({o.errored} errored trial(s))"
                )
                continue
            if o.stability == FLAKY:
                warnings.append(
                    f"must-pass case {o.case!r} is flaky: {sum(o.passed)}/{len(o.passed)} passed"
                )
            if o.stability != STABLE_FAIL:
                continue
            if base_outcomes is None:
                broken.append(o.case)
            elif o.case in base_outcomes and base_outcomes[o.case].stability == STABLE_PASS:
                broken.append(o.case)
        if broken:
            found.append(REGRESSED if base_outcomes is not None else FAILED)
            what = "passed in the baseline and fails" if base_outcomes is not None else "fails"
            reasons.append(f"must-pass ({gate.must_pass_tag!r}) {what}: {broken}")
        must = {"tag": gate.must_pass_tag, "cases": len(tagged), "broken": broken}

    comparison: Optional[Dict[str, Any]] = None
    if gate.baseline is not None:
        if baseline is None:
            warnings.append(
                f"baseline {gate.baseline!r}: no earlier finished run yet; "
                "judged on thresholds only"
            )
        else:
            base_id, base_cases, base_fp = baseline
            comparison = compare_runs(
                gate, base_cases, current, baseline_id=base_id, measures=measures
            )
            comparison["baseline"] = base_id
            warnings.extend(comparability(base_id, base_fp, fingerprint, comparison["cases"]))
            for t in comparison["tests"]:
                if not t["gated"]:
                    continue
                found.append(t["verdict"])
                if t["verdict"] != PASS:
                    reasons.append(f"{said(t)} (vs {base_id})")
            for t in comparison["tests"]:
                if t.get("units") is not None and t["units"] < BOOTSTRAP_MIN_UNITS:
                    warnings.append(
                        f"{t['metric']}: bootstrap over {t['units']} units; under "
                        f"{BOOTSTRAP_MIN_UNITS} its interval runs narrow — read it as indicative"
                    )
            for m in gate.gated():
                if m in comparison["not_compared"]:
                    found.append(INCONCLUSIVE)
                    reasons.append(f"{m}: no shared case measured it in both runs")

    # a measure gates by the comparison with the baseline, or by its threshold
    gating = set(gate.thresholds()) | (set(gate.gated()) if gate.baseline is not None else set())
    for name, m in measures.items():
        if name not in gating:
            continue
        if comparison is None:
            new, old = _left_out(gate, m, current, current), None
        else:
            ids = _shared(baseline[1], current)[0]
            new = _left_out(gate, m, current, ids)
            old = _left_out(gate, m, baseline[1], ids)
        if new:
            reasons.append(left_out_said(gate, name, new, old))
            if old is not None and new > old and not gate.allow_left_out:
                found.append(INCONCLUSIVE)
        # a threshold is of every case of this run, also those the baseline
        # does not share: said as for a threshold with no baseline
        if comparison is not None and name in gate.thresholds():
            apart = _left_out(gate, m, current, current) - new
            if apart:
                reasons.append(
                    f"warning: {name}: {apart} tries of cases that are new or changed since the "
                    "baseline were left out (they did not run or could not be measured); "
                    "the threshold is checked on the others"
                )

    verdict = _worst(found)
    out: Dict[str, Any] = {
        "verdict": verdict,
        "exit_code": exit_code(verdict, gate.strict),
        "reasons": reasons,
        "warnings": warnings,
        "strict": gate.strict,
        "error_rate": round(error_rate, 6),
        "gate": gate.describe(),
    }
    if must:
        out["must_pass"] = must
    if comparison is not None:
        out["comparison"] = comparison
    return out
