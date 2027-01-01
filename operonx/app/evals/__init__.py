"""Evals: a dataset of cases, the system under test, and evaluators.

An eval is a :class:`~operonx.app.jobs.Job` — no new runtime. Its source is
a dataset, its graph is the system under test (any graph a job can run,
doors or not), and after each case's run the evaluators judge what came
out. The item record carries the verdict, the runs carry ``origin=eval``
(filed under ``.operonx/runs/evals/``), and ``run.json`` carries the pass
rate. ``operonx run <eval>`` exits non-zero when a case fails — or, with a
``threshold``, when the pass rate is under it — so CI can gate on it::

    ev = Eval("replies", graph="bot:reply_flow", dataset="datasets/replies.jsonl",
              evaluators=[contains(), llm_judge("llm:judge", "Is the reply polite and correct?")],
              threshold=0.9)
    run = await ev.run()          # JobRun; run.meta["eval"] has the numbers

**A dataset** is a JSONL file, one case per line::

    {"id": "c1", "input": {...}, "expected": ..., "tags": ["refund"], "from": {"run": "…"}}

``input`` is the item the graph receives; ``expected`` is optional (an
evaluator that needs it says so). A line without ``input`` is itself the
input, so a job's data file is already a dataset of cases with no
expectations. ``"dataset:name"`` names ``<project>/datasets/name.jsonl``.

**An evaluator** is a function — plain, async, or an ``@op`` (called for
its body) — that takes any of ``input``, ``output``, ``expected``, ``row``,
``outputs`` and ``trace`` by name and returns a verdict: ``True``/``False``,
a score in [0, 1] (passes at 0.5), or ``{"passed", "score", "reason"}``.
Helpers: :func:`exact`, :func:`contains`, :func:`fuzzy`, :func:`json_match`.
**A measure** is a number that exists only over the whole set — :func:`wer`,
:func:`cer`, :func:`f1`, :func:`mean` — given as ``Eval(measures=[…])``,
reported with its interval, compared paired over the cases, and named by a
gate like any metric (:mod:`.measures`).
**A judge** is an evaluator that is an operonx graph — :func:`judge` (a
model grades one criterion, PASS/FAIL with its reason), any ``@graph``,
:func:`llm_judge` (1.9.0's) — run as its own traced run (``role=judge``),
versioned and, with a score store, cached (:mod:`.judges`);
:func:`pairwise` with :func:`compare_pairwise` prefers one experiment's
answer over another's in both orders, and :mod:`.align` measures a judge
against human labels (κ, TPR, TNR). ``output`` is what the case produced: the one item the
graph sent (or its result, for a graph with no doors), a list when it sent
several, ``None`` when it sent nothing. ``trace`` is a :class:`TraceView`
of the case's run — built only for an evaluator that takes it — which
:mod:`.trajectory` (``trajectory.ops``, ``trajectory.tool_calls``,
``trajectory.op_output``) and :func:`budget` read. A case's async
evaluators run at the same time. :func:`rescore` judges a recorded run
again without running the graph.

**A run is an experiment.** ``run.meta["eval"]`` also holds its
``fingerprint`` (git commit, graph, resolved config, dataset and evaluator
hashes — :mod:`.fingerprint`), per-metric means with confidence intervals
(``metrics``, :mod:`.stats`), and the gate's verdict and exit code.
``repeats=N`` runs every case N times and reports which cases are flaky
and pass^k. A :class:`Gate` compares against a baseline run, holds a
must-pass tier and an error budget, and decides pass / regressed /
inconclusive / failed / error::

    ev = Eval("replies", graph="bot:reply_flow", dataset="dataset:replies",
              evaluators=[exact("intent")], repeats=3,
              gate=Gate(threshold=0.9, baseline="latest", tolerance=0.03))

``baseline="main"`` compares with the experiment main's code produced
(the merge-base's, from the score store). :func:`load_experiment` reads
any experiment back — from its record or the store — for :func:`compare`,
:func:`calibrate` (the A/A noise floor, the tolerance it supports) and the
reports (:mod:`.report`: Markdown, JSON, JUnit XML). ``operonx eval`` is
the command line over all of it, and :mod:`.pytest_plugin` (opt-in) makes
a pytest session one experiment.

**Production traffic** is judged after the fact: :class:`OnlineEval` reads a
service's stored runs, keeps a stable :func:`sampled` share, runs
reference-free evaluators under a daily budget and writes scores with its
``rule`` name — never on the service's path (:mod:`.online`). Runs worth a
person's look go to a review list (:mod:`.reviews`); a :func:`review` is a
human score, so :func:`~.align.align` measures judges against reviews.
"""

from . import trajectory
from .calibrate import calibrate
from .compare import compare
from .dataset import CASE_KEYS, Dataset, case_id, dataset_path
from .evaluators import contains, exact, fuzzy, json_match, verdict_of
from .experiments import ExperimentData, load_experiment
from .gate import Gate
from .job import Eval
from .judges import GraphEvaluator, Judge, PairwiseJudge, judge, llm_judge, pairwise
from .measures import Measure, cer, char_errors, f1, label_pair, mean, wer, word_errors
from .online import OnlineEval, sampled
from .pairs import compare_pairwise
from .publish import publish
from .rescoring import Rescored, rescore
from .reviews import ReviewSpec, enqueue, pending, review, review_agreement
from .traceview import OpRow, ToolCall, TraceView
from .trajectory import budget

__all__ = [
    "Dataset",
    "Eval",
    "ExperimentData",
    "Gate",
    "GraphEvaluator",
    "Judge",
    "Measure",
    "OnlineEval",
    "OpRow",
    "PairwiseJudge",
    "ReviewSpec",
    "Rescored",
    "ToolCall",
    "TraceView",
    "budget",
    "calibrate",
    "cer",
    "char_errors",
    "compare",
    "compare_pairwise",
    "contains",
    "dataset_path",
    "enqueue",
    "exact",
    "f1",
    "fuzzy",
    "json_match",
    "judge",
    "label_pair",
    "llm_judge",
    "load_experiment",
    "mean",
    "pairwise",
    "pending",
    "publish",
    "review_agreement",
    "rescore",
    "review",
    "sampled",
    "trajectory",
    "verdict_of",
    "wer",
    "word_errors",
]
