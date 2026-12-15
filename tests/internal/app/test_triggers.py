"""Triggers: a webhook answers before the run.

A webhook sender — a mail server, Slack, a CRM — waits seconds at most,
and the flow it starts can take minutes. An `http` service answered only
when the run ended. A `webhook` answers ``202`` with a run id at once and
the run goes on in the background, traced like any other.

A schedule has no caller at all: it is a job's clock (``JobOp(schedule=)``),
whose ticks, skips and failing runs ``jobs/test_job_schedule.py`` tests.
Here: the ``schedule(...)`` listener reads its clock.
"""

from __future__ import annotations

import asyncio
import time

import pytest
from starlette.testclient import TestClient

from operonx import END, START, graph, op
from operonx.app import ManifestError, ServiceOp, schedule, webhook
from operonx.app.serve import egress, ingress
from operonx.app.serve.app import build_app

pytestmark = pytest.mark.unit

SEEN: list = []


@op
async def slow_record(item: dict = None) -> dict:
    await asyncio.sleep(0.3)
    SEEN.append(item)
    return {"done": item}


@graph
def on_event():
    src = ingress()
    r = slow_record(item=src["item"])
    out = egress(item=r["done"])
    START >> src >> r >> out >> END


@pytest.fixture(autouse=True)
def _clear():
    SEEN.clear()
    yield
    SEEN.clear()


def wait_for(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_webhook_answers_202_before_the_run_finishes():
    app = build_app((ServiceOp("mail", webhook("/mail", port=8811), graph=on_event),))
    with TestClient(app) as client:
        t0 = time.monotonic()
        reply = client.post("/mail", json={"subject": "hello"})
        elapsed = time.monotonic() - t0
        assert reply.status_code == 202
        body = reply.json()
        assert body["accepted"] is True and body["run_id"]
        assert elapsed < 0.3  # the run takes 0.3 s; the answer did not wait for it
        assert wait_for(lambda: SEEN == [{"subject": "hello"}])  # and the run still happened


def test_webhook_keeps_a_run_id_the_sender_chose():
    app = build_app((ServiceOp("mail", webhook("/mail", port=8812), graph=on_event),))
    with TestClient(app) as client:
        reply = client.post("/mail?trace_id=msg-42", json={"subject": "hi"})
        assert reply.json()["run_id"] == "msg-42"


def test_webhook_refuses_beyond_max_inflight():
    asgi_app = build_app(
        (ServiceOp("mail", webhook("/mail", port=8813), graph=on_event, max_inflight=1),)
    )
    with TestClient(asgi_app) as client:
        transport = asgi_app.state.operonx_runners[0].transport
        first = client.post("/mail", json={"n": 1})
        second = client.post("/mail", json={"n": 2})
        assert first.status_code == 202
        assert second.status_code == 429  # one run pending: the sender retries later
        # the session closes just after the op records: wait for the run's end, not the op's
        assert wait_for(lambda: all(s.finished.is_set() for s in transport._pending))
        assert client.post("/mail", json={"n": 3}).status_code == 202  # room again
        assert transport.refused == 1


@pytest.mark.parametrize(
    "kwargs", [{}, {"every": 1, "at": "08:00"}, {"every": "soon"}, {"every": 0}, {"at": "25:00"}]
)
def test_schedule_refuses_a_clock_it_cannot_read(kwargs):
    with pytest.raises((ManifestError, ValueError)):
        schedule(**kwargs)


def test_schedule_reads_every_and_at():
    assert schedule(every="5m").options == {"every": "5m"}
    assert schedule(at="08:00").options == {"at": "08:00"}
