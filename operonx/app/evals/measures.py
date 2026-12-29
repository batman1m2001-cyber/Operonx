"""Measures: numbers that exist only over a whole set of cases.

A check judges one case; a word error rate or an F1 does not. A measure
keeps, per case, what the set's number is made of (errors and words, the
gold and the predicted label) and computes it over all the cases at once —
so an interval between two runs resamples cases, a case's tries staying
together, and recomputes the number each time.

::

    Eval("asr", ..., measures=[wer(), cer()])
    Eval("intent", ..., measures=[f1("intent"), f1("intent", label="refund")])
    Eval("replies", ..., evaluators=[fuzzy(0.8)], measures=[mean("fuzzy(0.8)")])

A measure judges no case: ``pass`` is made by the evaluators alone. The
per-case functions (:func:`word_errors`, :func:`char_errors`,
:func:`label_pair`) are evaluators too, for an eval that wants them as
checks.

Text is compared as it is written, in NFC, words split at white space —
case and punctuation count. ``normalize=`` (a function of one string) says
otherwise, for whatever language it is.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Hashable, List, Mapping, Optional, Sequence, Tuple

from .evaluators import _pick, _text

__all__ = [
    "Measure",
    "char_errors",
    "edit_distance",
    "f1",
    "label_pair",
    "mean",
    "wer",
    "word_errors",
]


def edit_distance(a: Sequence[Hashable], b: Sequence[Hashable]) -> int:
    """The fewest insertions, deletions and substitutions from *a* to *b*
    (Levenshtein), by Myers' bit-parallel method: one integer per token of
    the longer side, so long transcripts stay quick."""
    if len(a) < len(b):
        a, b = b, a
    m = len(b)
    if m == 0:
        return len(a)
    where: Dict[Hashable, int] = {}
    for i, token in enumerate(b):
        where[token] = where.get(token, 0) | (1 << i)
    full, last = (1 << m) - 1, 1 << (m - 1)
    plus, minus, score = full, 0, m
    for token in a:
        eq = where.get(token, 0)
        xv = eq | minus
        xh = (((eq & plus) + plus) ^ plus) | eq
        up = minus | (full & ~(xh | plus))
        down = plus & xh
        if up & last:
            score += 1
        elif down & last:
            score -= 1
        up = ((up << 1) | 1) & full
        down = (down << 1) & full
        plus = down | (full & ~(xv | up))
        minus = up & xv
    return score


# ── one case ─────────────────────────────────────────────────────────────


def _errors(
    split: Callable[[str], Sequence[str]],
    name: str,
    field_: Optional[str],
    normalize: Optional[Callable[[str], str]],
) -> Callable:
    def tokens(value: Any) -> Sequence[str]:
        text = "" if value is None else unicodedata.normalize("NFC", _text(value))
        return split(normalize(text) if normalize else text)

    def count(output: Any = None, expected: Any = None) -> Dict[str, Any]:
        # an expected string is the text itself, with or without a field
        want = tokens(expected if isinstance(expected, str) else _pick(expected, field_))
        errors = edit_distance(tokens(_pick(output, field_)), want)
        return {
            "passed": errors == 0,
            "score": errors / max(len(want), 1),
            "counts": [errors, len(want)],
        }

    count.eval_name = name
    count.needs_expected = True
    return count


def word_errors(
    field: Optional[str] = None, *, normalize: Optional[Callable[[str], str]] = None
) -> Callable:
    """The word errors of one case against ``expected``: ``counts`` is
    ``[errors, words expected]``, ``score`` their ratio, passing at no
    error. *field* (dotted) picks the text out of the output and the
    expected object; an expected string is the text itself."""
    return _errors(str.split, "word_errors", field, normalize)


def char_errors(
    field: Optional[str] = None, *, normalize: Optional[Callable[[str], str]] = None
) -> Callable:
    """As :func:`word_errors`, over characters (spaces between words count)."""
    return _errors(lambda s: " ".join(s.split()), "char_errors", field, normalize)


def label_pair(field: Optional[str] = None) -> Callable:
    """The gold and the predicted label of one case: ``counts`` is
    ``[expected, output]`` (``None``: no label came out), passing when
    they are equal."""

    def pair(output: Any = None, expected: Any = None) -> Dict[str, Any]:
        got = _pick(output, field)
        want = _pick(expected, field) if isinstance(expected, Mapping) and field else expected
        gold, said = (None if v is None else str(v) for v in (want, got))
        return {"passed": gold == said, "counts": [gold, said]}

    pair.eval_name = "label_pair"
    pair.needs_expected = True
    return pair


# ── over a set ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Measure:
    """One number over a set of cases: what each try of a case adds to it,
    and how the sum becomes the number. Made by :func:`wer`, :func:`cer`,
    :func:`f1` and :func:`mean`."""

    name: str
    kind: str  # "wer" | "cer" | "f1" | "mean"
    check: str  # what it reads: its own evaluator's name, or (mean) a check's
    higher_is_better: bool = True
    label: Optional[str] = None
    evaluator: Optional[Callable] = field(default=None, compare=False, repr=False)

    @property
    def unit(self) -> str:
        """``share`` (an error rate, an F1: reports show points) or ``number``."""
        return "number" if self.kind == "mean" else "share"

    def spec(self) -> Dict[str, Any]:
        """What a record keeps, enough to compute it again."""
        out = {"kind": self.kind, "check": self.check, "higher_is_better": self.higher_is_better}
        if self.label is not None:
            out["label"] = self.label
        return out

    @classmethod
    def from_spec(cls, name: str, spec: Mapping[str, Any]) -> "Measure":
        return cls(
            name,
            str(spec["kind"]),
            str(spec["check"]),
            bool(spec["higher_is_better"]),
            spec.get("label"),
        )

    def measured(self, outcome: Any) -> Sequence[Any]:
        """What this measure reads of one case: one value per try it measured."""
        held = outcome.scores if self.kind == "mean" else outcome.counts
        return held.get(self.check) or ()

    def parts(self, outcome: Any) -> Optional[Dict[Any, float]]:
        """What one case adds: its tries' parts, averaged, so a case weighs
        the same however often it ran. ``None`` when no try measured it."""
        tries = self.measured(outcome)
        if not tries:
            return None
        total: Dict[Any, float] = {}
        for value in tries:
            if self.kind == "mean":
                part = {"n": value, "d": 1}
            elif self.kind == "f1":
                gold, said = value
                part = {("gold", gold): 1, ("said", said): 1}
                if gold == said:
                    part[("hit", gold)] = 1
            else:
                part = {"n": value[0], "d": value[1]}
            for key, x in part.items():
                total[key] = total.get(key, 0) + x
        return {key: x / len(tries) for key, x in total.items()}

    def classes(self, totals: Mapping[Any, float]) -> List[str]:
        """The classes of an F1: those the expected values hold (scikit-learn's
        ``labels=set(y_true)``), so a stray prediction is a miss of its
        gold class and not one more class."""
        return sorted(k[1] for k in totals if isinstance(k, tuple) and k[0] == "gold" and k[1])

    def holds(self, totals: Mapping[Any, float]) -> bool:
        """Whether the summed parts say anything: an F1 of a label no case
        expected or said is no number, not 0."""
        return self.label is None or _f1_of(totals, self.label) is not None

    def value(self, totals: Mapping[Any, float], classes: Sequence[str] = ()) -> float:
        """The number over the summed parts."""
        if self.kind != "f1":
            return totals.get("n", 0) / (totals.get("d", 0) or 1)
        if self.label is not None:
            got = _f1_of(totals, self.label)
            return 0.0 if got is None else got
        # a resample may miss a class altogether: the mean is over those it holds
        got = [x for x in (_f1_of(totals, c) for c in classes) if x is not None]
        return sum(got) / len(got) if got else 0.0

    def values(
        self, columns: Mapping[Any, Sequence[float]], replicates: int, classes: Sequence[str] = ()
    ) -> Tuple[List[float], Dict[str, List[float]]]:
        """:meth:`value` of every replicate at once (*columns*: each part's
        total per replicate), and for an F1 each of its classes by itself."""
        none = [0] * replicates

        def column(key: Any) -> Sequence[float]:
            return columns.get(key, none)

        if self.kind != "f1":
            return [n / (d or 1) for n, d in zip(column("n"), column("d"))], {}
        each: Dict[str, List[Optional[float]]] = {}
        for c in classes if self.label is None else [self.label]:
            rows = zip(column(("hit", c)), column(("gold", c)), column(("said", c)))
            each[c] = [2 * h / (g + s) if g + s > 0 else None for h, g, s in rows]
        overall = []
        for row in zip(*each.values()) if each else ((),) * replicates:
            got = [x for x in row if x is not None]
            overall.append(sum(got) / len(got) if got else 0.0)
        return overall, {c: [x or 0.0 for x in xs] for c, xs in each.items()}


def _f1_of(totals: Mapping[Any, float], label: str) -> Optional[float]:
    both = totals.get(("gold", label), 0) + totals.get(("said", label), 0)
    return 2 * totals.get(("hit", label), 0) / both if both > 0 else None


def _counted(kind: str, name: str, fn: Callable, better: bool, label: Optional[str] = None):
    fn.eval_name = name
    return Measure(name, kind, name, better, label, fn)


def wer(
    field: Optional[str] = None,
    *,
    normalize: Optional[Callable[[str], str]] = None,
    name: str = "wer",
) -> Measure:
    """Word error rate: all the word errors over all the words expected."""
    return _counted("wer", name, word_errors(field, normalize=normalize), False)


def cer(
    field: Optional[str] = None,
    *,
    normalize: Optional[Callable[[str], str]] = None,
    name: str = "cer",
) -> Measure:
    """Character error rate."""
    return _counted("cer", name, char_errors(field, normalize=normalize), False)


def f1(
    field: Optional[str] = None, *, label: Optional[str] = None, name: Optional[str] = None
) -> Measure:
    """F1 of one *label*, or (without it) macro F1: the mean of the F1 of
    every class the expected values hold. A comparison of the macro one
    reports each class's too."""
    name = name or ("f1" if label is None else f"f1({label})")
    return _counted("f1", name, label_pair(field), True, None if label is None else str(label))


def mean(check: str, *, name: Optional[str] = None, higher_is_better: bool = True) -> Measure:
    """The mean of a check's score over the cases (a yes/no check counts
    as 1 or 0). ``higher_is_better=False`` for a number to keep low."""
    return Measure(name or f"mean({check})", "mean", check, higher_is_better)
