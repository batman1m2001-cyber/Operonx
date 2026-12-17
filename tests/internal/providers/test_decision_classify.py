"""``decide`` verb ``classify`` on an ``api_type: onnx`` resource (V2_SYSTEM_PLAN.md 14.2, L1).

The models are written here as ONNX protobuf bytes by hand (the ``onnx`` package is not a
dependency); onnxruntime runs them.
"""

from __future__ import annotations

import asyncio
import json
import math
import struct

import pytest

from operonx import END, PARENT, START, ExecOp, graph
from operonx.core.registry import ResourceHub
from operonx.providers.decisions import DecisionConfig, DecisionType
from operonx.providers.ops import DecisionOp

pytest.importorskip("onnxruntime")
np = pytest.importorskip("numpy")

pytestmark = pytest.mark.unit

# ── a few lines of protobuf, enough for an ONNX model ───────────────────────

FLOAT, INT64 = 1, 7


def _varint(n: int) -> bytes:
    n &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _int(field: int, n: int) -> bytes:
    return _varint(field << 3) + _varint(n)


def _bytes(field: int, data) -> bytes:
    data = data.encode() if isinstance(data, str) else data
    return _varint(field << 3 | 2) + _varint(len(data)) + data


def _value(name: str, elem: int, dims) -> bytes:
    shape = b"".join(_bytes(1, _bytes(2, d) if isinstance(d, str) else _int(1, d)) for d in dims)
    tensor = _int(1, elem) + _bytes(2, shape)
    return _bytes(1, name) + _bytes(2, _bytes(1, tensor))


def _attr_int(name: str, n: int) -> bytes:
    return _bytes(1, name) + _int(3, n) + _int(20, 2)


def _attr_ints(name: str, ns) -> bytes:
    return _bytes(1, name) + b"".join(_int(8, n) for n in ns) + _int(20, 7)


def _attr_float(name: str, f: float) -> bytes:
    return _bytes(1, name) + _varint(2 << 3 | 5) + struct.pack("<f", f) + _int(20, 1)


def _node(op: str, inputs, outputs, *attrs) -> bytes:
    return (
        b"".join(_bytes(1, i) for i in inputs)
        + b"".join(_bytes(2, o) for o in outputs)
        + _bytes(4, op)
        + b"".join(_bytes(5, a) for a in attrs)
    )


def _model(nodes, inputs, outputs) -> bytes:
    g = (
        b"".join(_bytes(1, n) for n in nodes)
        + _bytes(2, "g")
        + b"".join(_bytes(11, i) for i in inputs)
        + b"".join(_bytes(12, o) for o in outputs)
    )
    return _int(1, 7) + _bytes(8, _bytes(1, "") + _int(2, 11)) + _bytes(7, g)


def two_inputs() -> bytes:
    """``idx`` (int64, N x W) and ``cnt`` (float, N x W) to ``main`` = sum(cnt * idx) and
    ``doc`` = -main, one value per row: the prefilter's shape."""
    return _model(
        [
            _node("Cast", ["idx"], ["idxf"], _attr_int("to", FLOAT)),
            _node("Mul", ["idxf", "cnt"], ["prod"]),
            _node(
                "ReduceSum", ["prod"], ["main"], _attr_ints("axes", [1]), _attr_int("keepdims", 0)
            ),
            _node("Neg", ["main"], ["doc"]),
        ],
        [_value("idx", INT64, ["N", "W"]), _value("cnt", FLOAT, ["N", "W"])],
        [_value("main", FLOAT, ["N"]), _value("doc", FLOAT, ["N"])],
    )


def one_input() -> bytes:
    """``x`` (float, 1 x 3) to ``logit`` = sum(x) - 1, one value."""
    return _model(
        [
            _node("Constant", [], ["one"], _attr_float("value_float", 1.0)),
            _node("ReduceSum", ["x"], ["s"], _attr_ints("axes", [1]), _attr_int("keepdims", 0)),
            _node("Sub", ["s", "one"], ["logit"]),
        ],
        [_value("x", FLOAT, [1, 3])],
        [_value("logit", FLOAT, [1])],
    )


# ── the resources ───────────────────────────────────────────────────────────

RESOURCES = """
decide:prefilter:
  api_type: onnx
  model_path: models/two.onnx
  meta: models/two.json
  outputs: [main, doc]
decide:gate:
  api_type: onnx
  model_path: models/one.onnx
  activation: sigmoid
  threshold: 0.5
decide:jev:
  api_type: fake
decide:gone:
  api_type: onnx
  model_path: models/none.onnx
"""


@pytest.fixture
def hub(tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    (models / "two.onnx").write_bytes(two_inputs())
    (models / "one.onnx").write_bytes(one_input())
    (models / "two.json").write_text(json.dumps({"cut_doc": 0.25}), encoding="utf-8")
    path = tmp_path / "resources.yaml"
    path.write_text(RESOURCES, encoding="utf-8")
    hub = ResourceHub.from_yaml(path)
    saved = ResourceHub._instance
    ResourceHub.set_instance(hub)
    try:
        yield hub
    finally:
        ResourceHub._instance = saved


@graph
def scored(features):
    s = DecisionOp.of(resource="decide:prefilter", verb="classify", input=features)
    s["scores"] >> PARENT["scores"]
    s["meta"] >> PARENT["meta"]
    s["score"] >> PARENT["score"]
    START >> s >> END


def _run(g, **inputs):
    return asyncio.run(
        ExecOp(g, params={k: None for k in inputs}, errors="raise").run(inputs=inputs)
    )


# ── the tests ───────────────────────────────────────────────────────────────


def test_a_classifier_gives_named_scores_and_its_meta(hub):
    out = _run(scored, features={"idx": [[1, 2], [3, 0]], "cnt": [[1.0, 2.0], [1.0, 0.0]]})
    assert out["scores"] == {"main": [5.0, 3.0], "doc": [-5.0, -3.0]}
    assert out["meta"] == {"cut_doc": 0.25}
    assert out["score"] is None  # the first output holds two values


def test_each_input_is_cast_to_the_dtype_the_model_declares(hub):
    # ints for the float input, floats for the int64 one: cast, not refused
    out = _run(scored, features={"idx": [[1.0, 2.0]], "cnt": [[1, 1]]})
    assert out["scores"]["main"] == [3.0]


def test_an_empty_batch_gives_empty_lists_without_running_the_model(hub):
    op = DecisionOp.of(resource="decide:prefilter", verb="classify")
    op.warmup()
    op.backend.session = None  # running it would fail
    empty = np.zeros((0, 4))
    out = asyncio.run(op.backend.classify({"idx": empty, "cnt": empty}))
    assert out["scores"] == {"main": [], "doc": []}
    assert out["score"] is None and out["label"] is None


def test_one_array_for_a_one_input_model_and_a_label_from_the_threshold(hub):
    op = DecisionOp.of(resource="decide:gate", verb="classify")
    op.warmup()
    high = asyncio.run(op.backend.classify([[1.0, 1.0, 1.0]]))  # sigmoid(2)
    low = asyncio.run(op.backend.classify([[0.0, 0.0, 0.0]]))  # sigmoid(-1)
    assert high["score"] == pytest.approx(1 / (1 + np.exp(-2.0)))
    assert high["label"] is True and low["label"] is False
    assert high["scores"] == {"logit": [pytest.approx(high["score"])]}
    assert high["meta"] is None


def test_the_sigmoid_is_a_float64_one_equal_to_a_python_float_sigmoid(hub):
    op = DecisionOp.of(resource="decide:gate", verb="classify")
    op.warmup()
    for x, logit in (([0.5, 0.25, 0.125], -0.125), ([1.5, 0.75, 0.0625], 1.3125)):
        got = asyncio.run(op.backend.classify([x]))
        assert got["score"] == 1 / (1 + math.exp(-float(np.float32(logit))))
        assert got["scores"] == {"logit": [got["score"]]}


@pytest.mark.parametrize(
    "features, why",
    [
        ({"idx": [[1]], "count": [[1.0]]}, "input names"),
        ([[1.0, 2.0]], "takes 2 inputs"),
        ({"idx": [[1, 2]], "cnt": [[1.0, 2.0, 3.0]]}, "does not take this input"),
    ],
)
def test_input_the_model_does_not_take_fails_invalid(hub, features, why):
    engine = ExecOp(scored, params={"features": None}, errors="record")
    out = asyncio.run(engine.run(inputs={"features": features}))
    (err,) = out["$errors"].values()
    assert why in err["message"]
    assert err["failed"] == "invalid"


def test_the_other_verb_is_refused_at_warmup_naming_it(hub):
    with pytest.raises(ValueError, match="answers verb='classify'"):
        DecisionOp.of(resource="decide:prefilter", state="x", questions={}).warmup()
    with pytest.raises(ValueError, match="answers verb='decide'"):
        DecisionOp.of(resource="decide:jev", verb="classify").warmup()


def test_a_missing_file_fails_the_build_not_found(hub):
    from operonx.core.policy import failed_of

    with pytest.raises(Exception, match="no ONNX file") as caught:
        DecisionOp.of(resource="decide:gone", verb="classify").warmup()
    assert failed_of(caught.value, attempts=1, block="s", kind="decide")["type"] == "not_found"


def test_the_verb_and_its_ports():
    with pytest.raises(ValueError, match="verb is one of decide, classify"):
        DecisionOp.of(resource="decide:x", verb="score")
    assert DecisionOp.static_ports() is None
    assert set(DecisionOp.static_ports("classify")["in"]) == {"input"}
    assert set(DecisionOp.static_ports("classify")["out"]) == {"scores", "score", "label", "meta"}
    assert set(DecisionOp.static_ports("decide")["in"]) == {"state", "questions", "assets"}


def test_the_ir_draws_a_decide_node_with_its_verb_and_meta_port():
    from pathlib import Path

    from operonx.core.ops import GraphOp
    from operonx.ir.extract import _node

    with GraphOp(name="g"):
        d = DecisionOp.of(resource="decide:prefilter", verb="classify", input={"x": [1]})
    node = _node(d, Path("."), {}, "m")
    assert (node["block_kind"], node["verb"], node["resource"]) == (
        "decide", "classify", "decide:prefilter",
    )  # fmt: skip
    assert "meta" in node["outputs"]


def test_an_onnx_resource_needs_its_model_path():
    with pytest.raises(ValueError, match="model_path"):
        DecisionConfig(api_type="onnx")
    c = DecisionConfig(api_type="onnx", model_path="m.onnx")
    assert c.api_type is DecisionType.ONNX and c.activation == "none" and c.threads == 1
