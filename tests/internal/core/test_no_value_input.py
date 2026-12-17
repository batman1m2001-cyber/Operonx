"""A block whose input got no value says which, not Python's "missing positional argument".

A None written to a port is no value, so the function is called without that parameter.
Round r3's arm B read ``gates() missing 1 required positional argument: 'gate'`` and spent
two runs finding that the block before it had returned ``{"gate": None}``.
"""

import asyncio

import pytest

from operonx import END, START, ExecOp, Verdict, check, graph, transform

pytestmark = pytest.mark.unit


@transform
def prepare(x: int) -> dict:
    return {"gate": None, "n": x}


@check
def gates(gate: dict, n: int) -> Verdict:
    "Go on."
    return Verdict(True)


@transform
def body(n: int) -> dict:
    raise TypeError("the body's own error")


@graph
def given_none(x):
    p = prepare(x=x)
    g = gates(gate=p["gate"], n=p["n"])
    START >> p >> g >> END


@graph
def own_error(x):
    p = prepare(x=x)
    b = body(n=p["n"])
    START >> p >> b >> END


def _error(g) -> str:
    out = asyncio.run(ExecOp(g, params={"x": None}).run(inputs={"x": 1}))
    (failed,) = out["$errors"].values()
    return failed["message"]


def test_an_input_with_no_value_is_named_with_the_fix():
    message = _error(given_none)
    assert "no value for 'gate'" in message
    assert "gate=None" in message
    assert "missing 1 required positional argument" not in message


def test_a_type_error_of_the_body_itself_is_left_as_it_is():
    message = _error(own_error)
    assert "the body's own error" in message
    assert "no value for" not in message
