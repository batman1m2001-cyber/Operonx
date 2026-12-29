"""Measures over a whole set (F1, word and character error rate), "how many
cases more" for numbers, and a gate that keeps machine failures apart.

The references are worked out by hand, or recomputed here by the textbook
method (a full edit-distance table, a confusion count), never by the code
under test.
"""

from __future__ import annotations

import json
import math
import random
import textwrap
import time
import unicodedata

import pytest

from operonx.app.evals import (
    Eval,
    Gate,
    char_errors,
    compare,
    exact,
    f1,
    label_pair,
    load_experiment,
    mean,
    wer,
    word_errors,
)
from operonx.app.evals.experiments import ExperimentData
from operonx.app.evals.gate import CaseOutcome, compare_runs, decide, measure_values, outcomes
from operonx.app.evals.report import compare_markdown, markdown
from operonx.app.evals.stats import detectable_difference, sample_size_for_mean
from operonx.core import END, START, graph, op
from operonx.telemetry.scores import open_score_store


def _table_distance(a, b):
    d = [[i + j if i * j == 0 else 0 for j in range(len(b) + 1)] for i in range(len(a) + 1)]
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            d[i][j] = min(
                d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] != b[j - 1])
            )
    return d[-1][-1]


# ── one case ─────────────────────────────────────────────────────────────


def test_the_errors_and_words_of_one_sentence():
    words = word_errors()(output="the cat sit on mat", expected="the cat sat on the mat")
    assert words["counts"] == [2, 6] and words["passed"] is False  # 1 changed, 1 lost
    assert words["score"] == pytest.approx(2 / 6)
    assert char_errors()(output="sitting", expected="kitten")["counts"] == [3, 6]
    assert word_errors()(output=None, expected="a b c")["counts"] == [3, 3]
    assert word_errors()(output="a b", expected="")["counts"] == [2, 0]
    assert word_errors("text")(output={"text": "a b"}, expected={"text": "a b"})["passed"]


def test_long_sentences_agree_with_the_full_table():
    rng = random.Random(1)
    for _ in range(300):
        a = [rng.choice("abcde") for _ in range(rng.randrange(0, 90))]
        b = [rng.choice("abcde") for _ in range(rng.randrange(0, 90))]
        got = word_errors()(output=" ".join(a), expected=" ".join(b))["counts"]
        assert got == [_table_distance(a, b), len(b)]
        chars = char_errors()(output="".join(a), expected="".join(b))["counts"]
        assert chars == [_table_distance(a, b), len(b)]


def test_the_text_is_compared_plainly_unless_the_caller_says_how():
    composed = unicodedata.normalize("NFC", "Xin chào bạn")
    split = unicodedata.normalize("NFD", composed)
    assert word_errors()(output=split, expected=composed)["counts"] == [0, 3]
    assert word_errors()(output="hello", expected="Hello.")["counts"] == [1, 1]
    plain = word_errors(normalize=lambda s: s.lower().strip("."))
    assert plain(output="hello", expected="Hello.")["counts"] == [0, 1]
    assert char_errors()(output="日本語", expected="日本話")["counts"] == [1, 3]


def test_the_two_labels_of_one_case():
    got = label_pair("kind")(output={"kind": "b"}, expected={"kind": "a"})
    assert got["counts"] == ["a", "b"] and got["passed"] is False
    assert label_pair()(output=None, expected="a")["counts"] == ["a", None]


# ── over a whole set ─────────────────────────────────────────────────────

GOLD, PRED = "aaabbc", "aabbcc"
# a: 2 right, 2 predicted, 3 gold -> 4/5; b: 1, 2, 2 -> 1/2; c: 1, 2, 1 -> 2/3
MACRO = (4 / 5 + 1 / 2 + 2 / 3) / 3


def _label_cases(gold, pred, name="f1"):
    return {
        f"c{i}": CaseOutcome(f"c{i}", passed=[g == p], counts={name: [[g, p]]})
        for i, (g, p) in enumerate(zip(gold, pred))
    }


def _test_of(measure, base, cur, gate=None):
    got = compare_runs(gate or Gate(), base, cur, baseline_id="A", measures={measure.name: measure})
    return next(t for t in got["tests"] if t["metric"] == measure.name)


def test_f1_macro_and_per_class_by_hand():
    cases = _label_cases(GOLD, PRED)
    t = _test_of(f1(), cases, cases)
    assert t["a"] == t["b"] == pytest.approx(MACRO, abs=1e-6)
    assert (t["diff"], t["ci_lo"], t["ci_hi"]) == (0, 0, 0)
    assert {c: v["b"] for c, v in t["classes"].items()} == pytest.approx(
        {"a": 0.8, "b": 0.5, "c": 2 / 3}, abs=1e-6
    )
    one = _label_cases(GOLD, PRED, "f1(b)")
    assert _test_of(f1(label="b"), one, one)["b"] == pytest.approx(0.5)


def test_an_error_rate_is_errors_over_words_not_a_mean_of_rates():
    counts = [[1, 1], [1, 9]]
    cases = {
        f"c{i}": CaseOutcome(f"c{i}", passed=[False], counts={"wer": [c]})
        for i, c in enumerate(counts)
    }
    t = _test_of(wer(), cases, cases)
    assert t["a"] == pytest.approx(2 / 10) and t["higher_is_better"] is False


def test_the_tries_of_a_case_stay_together():
    rng = random.Random(5)
    base, cur, thrice_base, thrice_cur = {}, {}, {}, {}
    for i in range(60):
        a, b = [rng.randrange(3), 10], [rng.randrange(5), 10]
        for into, c, k in ((base, a, 1), (cur, b, 1), (thrice_base, a, 3), (thrice_cur, b, 3)):
            into[f"c{i}"] = CaseOutcome(f"c{i}", passed=[True] * k, counts={"wer": [c] * k})
    once, thrice = _test_of(wer(), base, cur), _test_of(wer(), thrice_base, thrice_cur)
    assert once["units"] == thrice["units"] == 60
    for key in ("a", "b", "ci_lo", "ci_hi"):
        assert once[key] == pytest.approx(thrice[key], abs=1e-6)


_OVER_KINDS = pytest.mark.parametrize("kind", ["wer", "f1"])


@_OVER_KINDS
def test_the_paired_interval_covers_the_truth_about_95_percent_of_the_time(kind):
    rng = random.Random(11)

    def pair():
        if kind == "wer":
            words = rng.randrange(3, 20)
            hard = rng.random()
            a = sum(rng.random() < 0.3 * hard for _ in range(words))
            b = sum(rng.random() < 0.4 * hard for _ in range(words))
            return [a, words], [b, words]
        g = rng.choice("xy")
        easy = rng.random() < 0.5
        a = g if rng.random() < (0.95 if easy else 0.65) else "xy".replace(g, "")
        b = g if rng.random() < (0.90 if easy else 0.50) else "xy".replace(g, "")
        return [g, a], [g, b]

    # the truth: the measure over a very large set
    big = [pair() for _ in range(200_000)]

    def value(side):
        if kind == "wer":
            return sum(p[side][0] for p in big) / sum(p[side][1] for p in big)
        scores = []
        for c in "xy":
            tp = sum(1 for p in big if p[side] == [c, c])
            gold = sum(1 for p in big if p[side][0] == c)
            said = sum(1 for p in big if p[side][1] == c)
            scores.append(2 * tp / (gold + said))
        return sum(scores) / 2

    truth = value(1) - value(0)
    measure = wer() if kind == "wer" else f1()
    gate = Gate(bootstrap=400)
    runs, covered = 400, 0
    for _ in range(runs):
        pairs = [pair() for _ in range(150)]
        base, cur = (
            {
                f"c{i}": CaseOutcome(f"c{i}", passed=[True], counts={measure.name: [p[side]]})
                for i, p in enumerate(pairs)
            }
            for side in (0, 1)
        )
        t = _test_of(measure, base, cur, gate)
        covered += t["ci_lo"] <= truth <= t["ci_hi"]
    assert 0.92 <= covered / runs <= 0.98, f"{kind}: covered {covered / runs:.1%}"


def test_ten_thousand_pairs_are_quick():
    rng = random.Random(3)

    def side():
        return {
            f"c{i}": CaseOutcome(f"c{i}", passed=[True], counts={"wer": [[rng.randrange(4), 12]]})
            for i in range(10_000)
        }

    base, cur = side(), side()
    start = time.perf_counter()
    _test_of(wer(), base, cur)
    # about 1.5 s on a desktop; the bound leaves room for a slow, busy runner
    assert time.perf_counter() - start < 8


# ── how many cases ───────────────────────────────────────────────────────


def test_how_many_cases_a_difference_in_a_number_needs():
    z = 1.959964 + 0.841621  # two-sided 5%, 80% power
    assert sample_size_for_mean(1.0, 0.5) == pytest.approx((z / 0.5) ** 2, rel=1e-5)
    assert detectable_difference(100, 2.0) == pytest.approx(z * 2.0 / 10, rel=1e-5)
    with pytest.raises(ValueError):
        sample_size_for_mean(1.0, 0)


def test_an_inconclusive_number_says_about_how_many_cases_more():
    rng = random.Random(9)
    noise = [rng.gauss(0, 0.2) for _ in range(50)]
    diffs, base, cur = [], {}, {}
    for i in range(50):
        a = rng.random()
        b = a + noise[i] - sum(noise) / 50  # no true difference: the margin decides
        diffs.append(b - a)
        base[f"c{i}"] = CaseOutcome(f"c{i}", passed=[True], scores={"score": [a]})
        cur[f"c{i}"] = CaseOutcome(f"c{i}", passed=[True], scores={"score": [b]})
    m = mean("score")
    gate = Gate(baseline="latest", metrics=[m.name], tolerance={m.name: 0.02})
    t = _test_of(m, base, cur, gate)
    centre = sum(diffs) / 50
    sd = math.sqrt(sum((d - centre) ** 2 for d in diffs) / 49)
    assert t["verdict"] == "inconclusive"
    assert t["sd"] == pytest.approx(sd, rel=0.1)
    assert t["cases_more"] == pytest.approx(sample_size_for_mean(sd, 0.02) - 50, rel=0.2)


# ── the gate ─────────────────────────────────────────────────────────────


def test_a_lower_is_better_measure_regresses_when_it_rises():
    def side(errors):
        return {
            f"c{i}": CaseOutcome(f"c{i}", passed=[True], counts={"wer": [[errors + i % 2, 10]]})
            for i in range(40)
        }

    gate = Gate(baseline="latest", metrics=["wer"], tolerance={"wer": 0.02})
    assert _test_of(wer(), side(1), side(2), gate)["verdict"] == "regressed"
    assert _test_of(wer(), side(2), side(1), gate)["verdict"] == "pass"
    mine = mean("score", higher_is_better=True)
    assert Gate(baseline="latest", metrics=[mine.name], tolerance={mine.name: 25.0})


def _trials(crashed):
    ok = [{"case": f"c{i}", "passed": True, "checks": {"x": True}} for i in range(8)]
    bad = [{"case": f"c{i}", "passed": False, "checks": {}, "error": True} for i in crashed]
    return ok + bad


def test_a_run_that_did_not_run_is_a_wrong_answer_only_by_default():
    trials = _trials([8, 9])
    assert outcomes(trials)["c8"].share("pass") == 0  # unchanged
    apart = outcomes(trials, errors="apart")["c8"]
    assert apart.share("pass") is None and apart.errored == 1

    for errors, verdict in (("fail", "failed"), ("apart", "pass")):
        gate = Gate(threshold=0.9, max_error_rate=0.5, errors=errors)
        current = outcomes(trials, errors=errors)
        from operonx.app.evals.stats import estimate

        values = [s for s in (o.share("pass") for o in current.values()) if s is not None]
        got = decide(gate, current=current, metrics={"pass": estimate(values)}, complete=True)
        assert got["verdict"] == verdict and got["error_rate"] == 0.2
    assert "errors" not in Gate().describe()
    with pytest.raises(ValueError, match="errors"):
        Gate(errors="ignore")


def test_a_must_pass_case_that_never_ran_is_not_a_pass():
    trials = _trials([8])
    trials[-1]["tags"] = ["critical"]
    gate = Gate(max_error_rate=0.5, errors="apart")
    got = decide(gate, current=outcomes(trials, errors="apart"), metrics={}, complete=True)
    assert got["verdict"] == "inconclusive" and "did not run" in got["reasons"][0]


def _hard_cases(crashes, repeats=1):
    """100 cases; the baseline's word errors are all in the first 5, which the
    new version does not get through (*crashes*: its tries there that fail)."""

    def trials(new):
        out = []
        for i in range(100):
            for r in range(repeats):
                t = {"case": f"c{i}", "passed": True, "checks": {}}
                if new and i < 5 and r < crashes:
                    t.update(passed=False, error=True)
                else:
                    t["counts"] = {"wer": [5 if i < 5 and not new else 0, 10]}
                out.append(t)
        return out

    return trials(False), trials(True)


def _decided(base, cur, errors="apart", **gate):
    gate = Gate(max_error_rate=0.5, must_pass_tag=None, errors=errors, **gate)
    return decide(
        gate,
        current=outcomes(cur, errors=errors),
        metrics={},
        complete=True,
        baseline=("A", outcomes(base, errors=errors), None),
        measures={"wer": wer()},
    )


_ON_WER = {"baseline": "latest", "metrics": ["wer"], "tolerance": {"wer": 0.01}}
_OVER_MODES = pytest.mark.parametrize("errors", ["fail", "apart"])


@_OVER_MODES
def test_a_version_that_crashes_on_the_hard_cases_cannot_pass_on_a_measure(errors):
    base, cur = _hard_cases(crashes=1)
    got = _decided(base, cur, errors, **_ON_WER)
    assert (got["verdict"], got["comparison"]["tests"][-1]["verdict"]) == ("inconclusive",) * 2
    warned = [r for r in got["reasons"] if r.startswith("warning: wer")]
    assert len(warned) == 1 and "5 tries" in warned[0] and "of the others" in warned[0]

    allowed = _decided(base, cur, errors, allow_left_out=True, **_ON_WER)
    assert allowed["verdict"] == "pass"
    assert any("5 tries" in r for r in allowed["reasons"])


_OVER_REPEATS = pytest.mark.parametrize("repeats, crashes", [(1, 1), (3, 1)])


@_OVER_REPEATS
def test_left_out_tries_are_counted_and_only_more_than_before_hold_back_a_pass(repeats, crashes):
    base, cur = _hard_cases(crashes, repeats)
    assert f"{5 * crashes} tries" in " ".join(_decided(base, cur, **_ON_WER)["reasons"])
    # as many left out on both sides: said, and the pass stands
    same = _decided(cur, cur, **_ON_WER)
    assert same["verdict"] == "pass" and any("warning: wer" in r for r in same["reasons"])
    # a threshold on the measure is a gate on it too
    floor = _decided(base, cur, baseline="latest", tolerance=0.5, threshold={"wer": 0.3})
    assert floor["verdict"] == "inconclusive"
    assert any("warning: wer" in r for r in floor["reasons"])
    alone = _decided(base, cur, threshold={"wer": 0.3})
    assert alone["verdict"] == "pass" and any("warning: wer" in r for r in alone["reasons"])
    # a measure that does not gate says nothing
    assert _decided(base, cur, baseline="latest", tolerance=0.5)["reasons"] == []


def test_eval_compare_says_what_a_measure_left_out():
    base, cur = _hard_cases(crashes=1)

    def experiment(name, trials):
        items = [
            {**t, "status": "error" if t.get("error") else "ok", "measured": {}} for t in trials
        ]
        for item in items:
            counts = item.pop("counts", {})
            item["measured"] = {k: {"counts": v} for k, v in counts.items()}
        return ExperimentData(name, "said", "ok", None, None, summary={}, items=items)

    a, b = experiment("A", base), experiment("B", cur)
    got = compare(a, b, tolerance={"wer": 0.01}, metrics=["wer"], measures=[wer()])
    assert got["verdict"] == "inconclusive"
    assert "5 tries" in compare_markdown(got)

    # none of the cases measured on both sides: the count is still given
    none = [{**t, "passed": False, "error": True} for t in cur]
    for t in none:
        t.pop("counts", None)
    got = compare(
        a, experiment("C", none), tolerance={"wer": 0.01}, metrics=["wer"], measures=[wer()]
    )
    assert got["verdict"] == "inconclusive"
    assert "100 tries" in compare_markdown(got)
    # a plain number is the drop of `pass`: it must not leave the measure unjudged
    with pytest.raises(ValueError, match="wer"):
        compare(a, b, tolerance=0.01, metrics=["wer"], measures=[wer()])


# ── end to end ───────────────────────────────────────────────────────────


@op(bound="sync")
def hear(text: str = "", worse: bool = False) -> dict:
    if text.startswith("boom"):
        raise ValueError("no sound")
    words = text.split()
    return {"text": " ".join(words[:-1] if worse else words)}


@graph
def hearing(text: str = "", worse: bool = False):
    h = hear(text=text, worse=worse)
    START >> h >> END


def _eval(tmp_path, gate=None, worse=False, boom=0, **kw):
    rows = [
        {"id": f"c{i}", "input": t, "expected": {"text": t}}
        for i, t in enumerate(f"{'boom' if i < boom else 'say'} one two {i}" for i in range(20))
    ]
    path = tmp_path / f"said{boom}.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return Eval(
        "said",
        graph=hearing,
        input="text",
        inputs={"worse": worse},
        dataset=path,
        evaluators=kw.pop("evaluators", []),
        measures=kw.pop("measures", [wer("text")]),
        record_dir=tmp_path / "evals",
        trace=[],
        gate=gate,
        **kw,
    )


def test_an_eval_is_gated_on_its_word_error_rate_and_read_back(tmp_path):
    store = open_score_store({"backend": "files", "path": str(tmp_path / "scores")})
    gate = Gate(baseline="latest", metrics=["wer"], tolerance={"wer": 0.05})
    first = _eval(tmp_path, gate, scores=store).run_sync()
    summary = first.meta["eval"]
    assert summary["measures"]["wer"]["value"] == 0
    assert summary["pass_rate"] == 1.0 and summary["checks"] == {}  # a measure judges no case

    second = _eval(tmp_path, gate, worse=True, scores=store).run_sync()
    got = second.meta["eval"]
    assert got["measures"]["wer"]["value"] == pytest.approx(0.25)  # 1 word of 4
    assert got["pass_rate"] == 1.0
    g = got["gate"]
    assert (g["verdict"], g["exit_code"]) == ("regressed", 1)
    assert "wer" in g["reasons"][0]
    assert "wer" in markdown(load_experiment(second))

    a, b = load_experiment(first), load_experiment(second)
    from_records = compare(a, b, tolerance={"wer": 0.05}, metrics=["wer"])
    from_store = compare(
        ExperimentData.from_store(store, first.run_id),
        ExperimentData.from_store(store, second.run_id),
        tolerance={"wer": 0.05},
        metrics=["wer"],
    )
    for result in (from_records, from_store):
        assert result["verdict"] == "regressed"
        t = next(t for t in result["comparison"]["tests"] if t["metric"] == "wer")
        assert (t["a"], t["b"]) == (0, pytest.approx(0.25))
    assert "wer" in compare_markdown(from_records)


def test_a_threshold_on_an_error_rate_is_a_ceiling(tmp_path):
    ok = _eval(tmp_path, Gate(threshold={"wer": 0.3}), worse=True).run_sync()
    assert ok.meta["eval"]["gate"]["verdict"] == "pass"
    over = _eval(tmp_path, Gate(threshold={"wer": 0.1}), worse=True).run_sync()
    assert over.meta["eval"]["gate"]["verdict"] == "failed"


def test_an_eval_keeps_runs_that_failed_apart(tmp_path):
    loose = Gate(threshold=1.0, max_error_rate=0.5)
    counted = _eval(tmp_path, loose, boom=2, evaluators=[exact("text")]).run_sync()
    assert counted.meta["eval"]["pass_rate"] == 0.9
    apart = Gate(threshold=1.0, max_error_rate=0.5, errors="apart")
    run = _eval(tmp_path, apart, boom=2, evaluators=[exact("text")]).run_sync()
    s = run.meta["eval"]
    assert (s["pass_rate"], s["failed"], s["errored"]) == (1.0, 0, 2)
    assert s["gate"]["verdict"] == "pass"
    assert s["measures"]["wer"]["value"] == 0 and s["measures"]["wer"]["left_out"] == 2


def test_an_eval_says_what_is_wrong_with_its_measures(tmp_path):
    with pytest.raises(ValueError, match="two metrics named"):
        _eval(tmp_path, measures=[wer("text"), wer()])
    with pytest.raises(ValueError, match="not metrics of this eval"):
        _eval(tmp_path, Gate(threshold={"cer": 0.1}))
    with pytest.raises(ValueError, match="in \\[0, 1\\]"):
        _eval(
            tmp_path,
            Gate(baseline="latest", metrics=["exact(text)"], tolerance={"exact(text)": 3}),
            evaluators=[exact("text")],
        )
    with pytest.raises(ValueError, match="reads the check"):
        _eval(tmp_path, measures=[mean("nothing")])


def test_the_f1_of_a_label_no_case_holds_is_no_number():
    cases = _label_cases("aab", "abb", "f1(typo)")
    got = compare_runs(
        Gate(), cases, cases, baseline_id="A", measures={"f1(typo)": f1(label="typo")}
    )
    assert "f1(typo)" in got["not_compared"]
    verdict = decide(
        Gate(threshold={"f1(typo)": 0.0}),
        current=cases,
        metrics={},
        complete=True,
        measures={"f1(typo)": f1(label="typo")},
    )
    assert verdict["verdict"] == "failed" and "no case measured it" in verdict["reasons"][0]


def test_the_command_line_says_how_many_cases_a_measure_needs(tmp_path, monkeypatch, capsys):
    from operonx.cli.eval import main

    _eval(tmp_path).run_sync()
    _eval(tmp_path, worse=True).run_sync()
    (tmp_path / "bot.py").write_text(
        textwrap.dedent("""
            from operonx.app.evals import Eval, wer
            from operonx.core import END, START, graph, op


            @op
            def hear(text: str = ""):
                return {"text": text}


            @graph
            def hearing(text: str = ""):
                h = hear(text=text)
                START >> h >> END


            said = Eval("said", graph=hearing, input="text", dataset="said0.jsonl",
                        measures=[wer("text")], record_dir="evals")
        """),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    args = ["power", "bot:said", "--metric", "wer", "--delta", "0.01", "--no-store"]
    assert main(args) == 0
    assert "in wer" in capsys.readouterr().out


# ── many classes, one case, no case ──────────────────────────────────────


_OVER_CLASSES = pytest.mark.parametrize("classes", [3, 150])


@_OVER_CLASSES
def test_ten_thousand_pairs_of_f1_are_quick_whatever_the_classes(classes):
    rng = random.Random(4)

    def side():
        out = {}
        for i in range(10_000):
            pair = [str(i % classes), str(rng.randrange(classes))]
            out[f"c{i}"] = CaseOutcome(f"c{i}", passed=[True], counts={"f1": [pair]})
        return out

    base, cur = side(), side()
    start = time.perf_counter()
    t = _test_of(f1(), base, cur)
    measure_values({"f1": f1()}, cur)
    # about 1.5 s together on a desktop; the bound leaves room for a busy runner
    assert time.perf_counter() - start < 9
    assert len(t["classes"]) == classes


def test_the_interval_over_many_cases_is_as_wide_as_the_formula_says():
    """A mean's paired difference: 1.96 standard errors each way, by hand."""
    rng = random.Random(8)
    diffs = [rng.gauss(0.1, 1.0) for _ in range(5000)]
    base = {f"c{i}": CaseOutcome(f"c{i}", passed=[True], scores={"s": [0.0]}) for i in range(5000)}
    cur = {
        f"c{i}": CaseOutcome(f"c{i}", passed=[True], scores={"s": [d]}) for i, d in enumerate(diffs)
    }
    t = _test_of(mean("s"), base, cur)
    centre = sum(diffs) / 5000
    half = 1.959964 * math.sqrt(sum((d - centre) ** 2 for d in diffs) / 4999 / 5000)
    assert t["ci_hi"] - t["ci_lo"] == pytest.approx(2 * half, rel=0.12)
    assert (t["ci_hi"] + t["ci_lo"]) / 2 == pytest.approx(centre, abs=0.3 * half)


def _worse_on(changed, cases, cluster=None):
    """*cases* cases of ten words; the new run has one error in the first *changed*."""
    return [
        {
            f"c{i}": CaseOutcome(
                f"c{i}",
                passed=[True],
                cluster=cluster,
                counts={"wer": [[int(new and i < changed), 10]]},
            )
            for i in range(cases)
        }
        for new in (False, True)
    ]


_OVER_FEW = pytest.mark.parametrize(
    "changed, cases, cluster", [(1, 1, None), (40, 40, "one"), (1, 2, None), (5, 5, None)]
)


@_OVER_FEW
def test_too_few_cases_cannot_fail_a_run_on_a_measure(changed, cases, cluster):
    """No paired test of n changed cases has p below 2^(1-n): 6 are the fewest
    that can say anything at 0.05, as with McNemar on pass and fail."""
    base, cur = _worse_on(changed, cases, cluster)
    gate = Gate(baseline="latest", metrics=["wer"], tolerance={"wer": 0.001})
    t = _test_of(wer(), base, cur, gate)
    assert t["verdict"] == "inconclusive"
    assert t["p"] >= 2 ** (1 - (1 if cluster else changed)) - 1e-9


def test_one_case_cannot_pass_a_measure_either():
    base, cur = _worse_on(0, 1)
    gate = Gate(baseline="latest", metrics=["wer"], tolerance={"wer": 0.05})
    assert _test_of(wer(), base, cur, gate)["verdict"] == "inconclusive"


def test_six_cases_that_all_got_worse_are_enough():
    base, cur = _worse_on(6, 6)
    gate = Gate(baseline="latest", metrics=["wer"], tolerance={"wer": 0.001})
    assert _test_of(wer(), base, cur, gate)["verdict"] == "regressed"


_OVER_TRIES = pytest.mark.parametrize("repeats", [1, 3])


@_OVER_TRIES
def test_a_run_where_no_trial_ran_can_still_be_read(tmp_path, repeats):
    apart = Gate(errors="apart")
    run = _eval(tmp_path, apart, boom=20, evaluators=[exact("text")], repeats=repeats).run_sync()
    s = run.meta["eval"]
    assert s["pass_rate"] is None and s["gate"]["verdict"] == "error"
    assert "passed=0/" in run.summary() and "gate=error" in run.summary()
    assert "%)" not in run.summary()
    exp = load_experiment(run)
    assert markdown(exp)
    assert compare_markdown(compare(exp, exp, tolerance=0.05))


@_OVER_MODES
def test_a_threshold_under_a_baseline_says_what_new_and_changed_cases_left_out(errors):
    base, cur = _hard_cases(crashes=0)
    # five rows the baseline never had, and two it had in another form
    cur += [{"case": f"n{i}", "passed": False, "checks": {}, "error": True} for i in range(5)]
    for i, t in enumerate(cur[10:12]):
        t.update(passed=False, error=True, case_hash="new")
        del t["counts"]
        base[10 + i]["case_hash"] = "old"
    got = _decided(base, cur, errors, baseline="latest", tolerance=0.5, threshold={"wer": 0.3})
    warned = [r for r in got["reasons"] if r.startswith("warning: wer")]
    assert len(warned) == 1 and "7 tries" in warned[0] and "threshold" in warned[0]
    # said, as for a threshold with no baseline: the verdict is the same
    assert got["verdict"] == "pass"
    # without a threshold these cases are in no number that gates
    assert not any("7 tries" in r for r in _decided(base, cur, errors, **_ON_WER)["reasons"])
