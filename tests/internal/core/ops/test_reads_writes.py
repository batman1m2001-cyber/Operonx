"""`@op(reads=, writes=)` is gone in operonx 2 (V2_SYSTEM_PLAN §5, §11.2): a store is read
and written by its own operations, `@<store>.reads` / `@<store>.writes`."""

import pytest

from operonx import op, transform


def test_an_op_takes_no_store_names():
    for name in ("reads", "writes"):
        with pytest.raises(TypeError, match=name):
            op(**{name: "inbox"})(lambda x: {"y": x})
        with pytest.raises(TypeError, match=name):
            transform(**{name: "inbox"})(lambda x: {"y": x})


def test_a_parameter_of_that_name_is_an_input():
    @op
    def takes(reads: int):
        return {"n": reads}

    o = takes(reads=4)
    assert "reads" in o.inputs and not hasattr(o, "writes")
