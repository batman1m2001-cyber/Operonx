"""Shared `@op` pool used by every spec fixture's `builder.py`."""

from operonx import board, op


@board
class Notes:
    """What the ops of one fixture's run share."""

    kept: dict


@op
def double(x: int):
    return {"result": x * 2}


@op
def board_write(key: str, value, notes: Notes):
    notes.kept[key] = value
    return {"signal": True}


@op
def board_read(key: str, notes: Notes, _signal=None):
    return {"value": notes.kept[key]}


@op
def passthrough(value):
    return {"value": value}


@op
def add_one(n: int):
    return {"answer": n + 1}


@op
def echo(msg):
    return {"output": msg}


@op
def wrap_user(text: str):
    return {"msg": {"role": "user", "content": text}}


@op
def classify_size(n: int, threshold: int):
    return {"label": "big" if n > threshold else "small"}


@op
def lowercase(text: str):
    return {"result": text.lower()}


@op
def sum_list(xs):
    return {"total": sum(xs)}


@op
def increment(counter: int):
    return {"counter": counter + 1}
