"""`compare` — any two experiments, paired, the way the gate compares them.

The gate compares a run with its baseline as the run finishes; this is the
same comparison (:func:`~operonx.app.evals.gate.compare_runs`) for any two
experiments after the fact — from records or the score store::

    a = load_experiment("20261004T101500-000001", store=store)
    b = load_experiment("20261004T113000-000002", store=store)
    got = compare(a, b, tolerance=0.03)
    got["verdict"], got["comparison"]["tests"][0]["diff"]

Without a ``tolerance`` every metric is reported — difference, interval,
p-value — and nothing is judged: a verdict needs someone to have said
how large a drop matters (D15).
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Sequence

from .experiments import ExperimentData
from .gate import (
    INCONCLUSIVE,
    PASS,
    Gate,
    PerMetric,
    _left_out,
    _shared,
    _worst,
    check_ranges,
    comparability,
    compare_runs,
    exit_code,
    left_out_said,
    said,
)
from .measures import Measure

__all__ = ["compare"]


def compare(
    a: ExperimentData,
    b: ExperimentData,
    *,
    tolerance: PerMetric = None,
    metrics: Optional[Sequence[str]] = None,
    alpha: float = 0.05,
    strict: bool = False,
    bootstrap: int = 2000,
    errors: str = "fail",
    measures: Optional[Sequence[Measure]] = None,
    allow_left_out: bool = False,
) -> Dict[str, Any]:
    """*b* against *a* (the baseline), on the cases both hold unchanged.

    Returns ``{"baseline", "candidate", "verdict", "exit_code",
    "reasons", "warnings", "comparison"}``; ``verdict`` and ``exit_code``
    are ``None`` without a *tolerance*. *metrics* are the gated ones
    (default ``["pass"]``; Holm-adjusted), the rest exploratory (BH).

    *measures* are compared too: unless given, those *b* was run with (from
    what each trial recorded, so both runs need it; a :func:`~.measures.mean`
    can be given afterwards, over any check both ran). *errors* is
    ``Gate(errors=…)``, *allow_left_out* ``Gate(allow_left_out=…)``.
    """
    gate = Gate(
        tolerance=tolerance,
        metrics=list(metrics) if metrics else None,
        alpha=alpha,
        strict=strict,
        bootstrap=bootstrap,
        must_pass_tag=None,
        errors=errors,
        allow_left_out=allow_left_out,
    )
    if measures is None:
        kept = b.summary.get("measures") or {}
        chosen = {name: Measure.from_spec(name, spec) for name, spec in kept.items()}
    else:
        chosen = {m.name: m for m in measures}
    check_ranges(gate, chosen)
    if tolerance is not None:
        missing = [m for m in gate.gated() if m in chosen and gate.tolerance_for(m) is None]
        if missing:
            raise ValueError(
                f"compare: tolerance={tolerance!r} gives no margin for the measure(s) {missing}: "
                "a plain number is the drop of `pass`; name each, e.g. tolerance={'wer': 0.01}"
            )
    base, cur = a.outcomes(errors), b.outcomes(errors)
    comparison = compare_runs(
        gate,
        base,
        cur,
        baseline_id=a.experiment_id,
        measures=chosen,
    )
    comparison["baseline"] = a.experiment_id
    warnings = comparability(a.experiment_id, a.fingerprint, b.fingerprint, comparison["cases"])
    if a.eval != b.eval:
        warnings.insert(0, f"two different evals: {a.eval!r} and {b.eval!r}")
    judged = [t for t in comparison["tests"] if t.get("verdict")]
    reasons = [said(t) for t in judged if t["verdict"] != PASS]
    found = [t["verdict"] for t in judged]
    for m in gate.gated():
        if m in comparison["not_compared"]:
            found.append(INCONCLUSIVE)
            reasons.append(f"{m}: no shared case measured it in both experiments")
    # also for a measure that no case has on both sides: it has no test
    ids = _shared(base, cur)[0]
    for name in gate.gated():
        if name not in chosen:
            continue
        new = _left_out(gate, chosen[name], cur, ids)
        if new:
            old = _left_out(gate, chosen[name], base, ids)
            reasons.append(left_out_said(gate, name, new, old))
    verdict = _worst(found) if tolerance is not None else None
    return {
        "baseline": a.experiment_id,
        "candidate": b.experiment_id,
        "eval": b.eval,
        "verdict": verdict,
        "exit_code": exit_code(verdict, strict) if verdict is not None else None,
        "reasons": reasons,
        "warnings": warnings,
        "alpha": alpha,
        "comparison": comparison,
    }
