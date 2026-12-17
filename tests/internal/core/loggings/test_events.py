"""Tests for shared log event templates and plain-text data formatter."""

from operonx.core.loggings.events import format_data, format_event, get_template

# ── Template loading ─────────────────────────────────────────────────


def test_templates_loaded():
    """All expected templates exist."""
    for name in ["op_done", "op_error", "op_slow", "workflow_start", "workflow_done", "gen_error"]:
        assert get_template(name), f"Missing template: {name}"


# ── format_event ─────────────────────────────────────────────────────
# Note: format_event() escapes non-Rich [brackets] as \[...] for Rich-safe output.


def test_format_event_op_done():
    msg = format_event(
        "op_done",
        request_id="req-1",
        op_type="FUNC",
        full_name="wf.step",
        context="main",
        duration_ms="1.5",
        inputs="{x=5}",
        outputs="{result=10}",
    )
    assert msg == "\\[req-1] FUNC wf.step \\[main] (1.5ms) {x=5} -> {result=10}"


def test_format_event_op_error():
    msg = format_event("op_error", request_id="req-1", name="step", error="division by zero")
    assert msg == "\\[req-1] Error in op step:\ndivision by zero"


def test_format_event_op_slow():
    msg = format_event("op_slow", request_id="req-1", full_name="wf.step", duration_ms="150.3")
    assert msg == "\\[req-1] Slow op wf.step: 150.3ms"


def test_format_event_workflow_start():
    msg = format_event("workflow_start", request_id="req-1", graph_name="my_graph")
    assert msg == "\\[req-1] Running workflow my_graph"


def test_format_event_workflow_done():
    msg = format_event("workflow_done", request_id="req-1", graph_name="my_graph")
    assert msg == "\\[req-1] Workflow my_graph completed"


def test_format_event_gen_error():
    msg = format_event("gen_error", request_id="req-1", name="gen", error="boom")
    assert msg == "\\[req-1] Error in generator op gen:\nboom"


def test_format_event_preserves_rich_tags():
    """Rich markup tags in kwargs should pass through unescaped."""
    msg = format_event(
        "op_done",
        request_id="req-1",
        op_type="FUNC",
        full_name="wf.step",
        context="main",
        duration_ms="1.0",
        inputs="{x=[muted]5[/muted]}",
        outputs="{r=[bold]10[/bold]}",
    )
    # Rich tags preserved, non-Rich brackets escaped
    assert "\\[req-1]" in msg
    assert "\\[main]" in msg
    assert "[muted]" in msg
    assert "[bold]" in msg


# ── format_data: plain text, no Rich markup ──────────────────────────


def test_format_data_none():
    assert format_data(None) == "None"


def test_format_data_bool():
    assert format_data(True) == "True"
    assert format_data(False) == "False"


def test_format_data_number():
    assert format_data(42) == "42"
    assert format_data(3.14) == "3.14"


def test_format_data_string():
    assert format_data("hello") == "'hello'"


def test_format_data_string_truncation():
    long = "a" * 200
    result = format_data(long, max_str=80)
    assert len(result) < 200
    assert result.endswith("...'")
    assert result.startswith("'")


def test_format_data_empty_dict():
    assert format_data({}) == "{}"


def test_format_data_dict():
    result = format_data({"x": 5, "y": "hello"})
    assert "x=5" in result
    assert "y='hello'" in result


def test_format_data_dict_no_rich_tags():
    result = format_data({"key": "value", "num": 42})
    assert "[muted]" not in result
    assert "[str]" not in result
    assert "[value]" not in result
    assert "[title]" not in result
    assert "[highlight]" not in result
    assert "[bold]" not in result


def test_format_data_dict_max_items():
    data = {f"k{i}": i for i in range(20)}
    result = format_data(data, max_items=5)
    assert "+15" in result


def test_format_data_empty_list():
    assert format_data([]) == "[]"


def test_format_data_list():
    assert format_data([1, 2, 3]) == "[1, 2, 3]"


def test_format_data_list_too_long():
    result = format_data(list(range(20)), max_items=8)
    assert result == "<list 20>"


def test_format_data_list_strings():
    result = format_data(["a", "b", "c"])
    assert result == "['a', 'b', 'c']"


def test_format_data_nested_dict():
    result = format_data({"inner": {"a": 1, "b": 2}})
    assert "<dict 2>" in result


def test_format_data_nested_list():
    result = format_data({"items": [1, 2, 3]})
    assert "<list 3>" in result


def test_format_data_bytes():
    assert format_data(b"hello") == "<bytes 5>"


def test_a_block_waiting_on_its_resource_is_never_called_slow(caplog, monkeypatch):
    """Round r4: every store read of a batch logged "Slow op" (the gotcha says never for
    a store); a block of a kind with a resource is timed like a model call: not at all."""
    import asyncio
    import logging

    from operonx import END, START, ExecOp, graph, op
    from operonx.core.ops import base

    monkeypatch.setattr(base, "_SLOW_OP_MS", 10.0)

    @op
    async def waits(x: int) -> dict:
        await asyncio.sleep(0.05)
        return {"y": x}

    @graph
    def g(x):
        a = waits(x=x)
        a.kind = "store"
        b = waits(x=a["y"])
        START >> a >> b >> END

    with caplog.at_level(logging.WARNING, logger="operonx"):
        asyncio.run(ExecOp(g, params={"x": None}).run(inputs={"x": 1}))
    slow = [r.getMessage() for r in caplog.records if "Slow op" in r.getMessage()]
    assert len(slow) == 1 and "g.b" in slow[0], slow


# -- a handled failure is one line; an unhandled one keeps its traceback ---------------


def _logged(caplog, g, **inputs):
    import asyncio
    import logging

    from operonx import ExecOp

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="operonx"):
        asyncio.run(ExecOp(g, params={k: None for k in inputs}).run(inputs=inputs))
    return [r.getMessage() for r in caplog.records]


def test_a_failure_an_on_error_handler_takes_is_one_line(caplog):
    """Round r4: a step whose failure its handler took logged a whole traceback, read
    again by every later model call of the agent running the batch."""
    from operonx import END, START, graph, op

    @op
    def falls(x: int) -> dict:
        raise RuntimeError("model down\nsecond line")

    @op
    def noted(failed: dict = None) -> dict:
        return {"why": failed["message"]}

    @graph
    def handled(x):
        f = falls(x=x)
        h = noted()
        f.on_error(h)
        START >> f >> END

    @graph
    def unhandled(x):
        f = falls(x=x)
        START >> f >> END

    lines = _logged(caplog, handled, x=1)
    failed = [m for m in lines if "falls" in m or "f " in m]
    assert any(
        "Op f failed, and its on_error handler takes it: RuntimeError: model down" in m
        for m in lines
    ), lines
    assert not any("Traceback" in m or "second line" in m for m in lines), failed
    lines = _logged(caplog, unhandled, x=1)
    assert any("Error in op f" in m and "Traceback" in m for m in lines), lines


def test_an_item_the_job_tries_again_logs_its_failure_in_one_line(caplog, tmp_path):
    """The attempt the job runs again is one line; the last attempt, failing, keeps the
    traceback."""
    import asyncio
    import logging

    from operonx import END, START, graph, op
    from operonx.app import JobOp
    from operonx.core.policy import Retry

    seen: list = []

    @op
    def flaky(n: int) -> dict:
        seen.append(n)
        if n == 2 and seen.count(2) == 1 or n == 3:
            raise RuntimeError(f"item {n} fails")
        return {"n": n}

    @graph
    def g(n: int):
        f = flaky(n=n)
        START >> f >> END

    retry = Retry(max_attempts=2, initial=0.01, jitter=False)
    job = JobOp("t3_again", graph=g, items=[{"n": 2}, {"n": 3}], key="n", retry=retry)
    with caplog.at_level(logging.WARNING, logger="operonx"):
        run = asyncio.run(job.run(record_dir=tmp_path / "rec"))
    by = {i.key: i.status for i in run.items}
    assert by == {"2": "ok", "3": "failed"}, by
    lines = [r.getMessage() for r in caplog.records]
    again = [m for m in lines if "the job tries" in m]
    assert any("'2' again (attempt 1 of 2): RuntimeError: item 2 fails" in m for m in again)
    assert any("'3' again (attempt 1 of 2): RuntimeError: item 3 fails" in m for m in again)
    tracebacks = [m for m in lines if "Traceback" in m]
    assert len(tracebacks) == 1 and "item 3 fails" in tracebacks[0], tracebacks
