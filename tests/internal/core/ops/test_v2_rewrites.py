"""Two real graphs written twice: the 1.57 way and with the step 4 mechanics.

Copies of the shapes, never the projects: ops that call models are stand-ins,
and each pair must give the same outputs on a table of inputs that takes
every path.

* the root of qc-snatcher's ``sentiment_agent`` (``src/cases/sentiment_agent/
  graph.py``): four layers; a layer that decides stamps an exit, ``is_decided``
  routes past the rest and ``pick_decided`` chooses the verdict for ``l4``.
  Rewritten with ``@check`` ending a layer early and ``routed.join``.
* the call bot's ``is_audio`` route (``src/call/graph.py``): the quiet arm
  ``skip_transcript`` exists only so ``pick_transcript`` fires. Rewritten with
  an arm that does nothing and ``is_audio.join("heard", default=None)``.
"""

from __future__ import annotations

import pytest

from operonx import END, PARENT, START, ExecOp, Verdict, check, graph, op
from operonx.core.ops import if_

pytestmark = pytest.mark.unit

MODEL_CALLS: list = []


async def _run(g, **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors="raise").invoke(inputs)


# ─── sentiment_agent: stand-ins shared by both versions ─────────────────


def _stamp(stage: str, *, violation: bool = False, category: str = None, reason: str = "") -> dict:
    """What ``exit_fn`` returns: a verdict stamped with the gate that ended it."""
    return {
        "violation": violation,
        "category": category,
        "reason": reason,
        "_trace_meta": {"exit": stage},
    }


@op
def format_fn(conversation: dict) -> dict:
    return {"content": conversation["text"], "agent_silent": conversation["silent"]}


@op
def scanner(content: str) -> dict:
    """Stand-in for the scanner model: the words it flags."""
    MODEL_CALLS.append("scanner")
    return {"llm_result": [w for w in ("idiot", "rude") if w in content]}


@op
def decider(llm_result: list) -> dict:
    """Stand-in for the filter decider model: always decides."""
    MODEL_CALLS.append("decider")
    if "idiot" in llm_result:
        return {"result": _stamp("decider", violation=True, category="insult", reason="idiot")}
    return {"result": _stamp("decider", reason="only rude-ish")}


@op
def verify(conversation: dict, result: dict = None) -> dict:
    """Stand-in for l4: a violation said politely is turned over."""
    MODEL_CALLS.append("verify")
    if result and result["violation"] and "polite" in conversation["text"]:
        return {"result": {**result, "violation": False, "reason": "verified polite"}}
    return {"result": result}


# ─── sentiment_agent, the 1.57 way ──────────────────────────────────────


def _has_exit_stamp(result) -> bool:
    return isinstance(result, dict) and bool((result.get("_trace_meta") or {}).get("exit"))


@op
def exit_fn(
    exit_stage: str, category: str = None, reason: str = "", violation: bool = False
) -> dict:
    return {"result": _stamp(exit_stage, violation=violation, category=category, reason=reason)}


@op
def proceed_fn(content: str = "") -> dict:
    return {"result": None, "content": content}


@op
def is_decided(result: dict = None) -> bool:
    return _has_exit_stamp(result)


@op
def found_nothing(llm_result: list) -> dict:
    if not llm_result:
        return {"result": _stamp("scanner", reason="scanner found nothing")}
    return {"result": None, "llm_result": llm_result}


@op
def pick_decided(l1: dict = None, l2: dict = None, l3: dict = None) -> dict:
    for result in (l1, l2):
        if _has_exit_stamp(result):
            return {"result": result}
    return {"result": l3}


@graph
def l1_gates_157(conversation: dict, call_code: str = ""):
    exit_code = exit_fn(exit_stage="scope", reason="third party")
    fmt = format_fn(conversation=conversation)
    quiet = exit_fn(exit_stage="agent_silent", category="im_lang")
    proceed = proceed_fn(content=fmt["content"])
    (
        START
        >> fmt
        >> (if_(call_code == "third", exit_code).if_(fmt["agent_silent"], quiet).else_(proceed))
    )
    [exit_code, quiet, proceed] >> END


@graph
def l2_scanner_157(content: str):
    scan = scanner(content=content)
    gate = found_nothing(llm_result=scan["llm_result"])
    START >> scan >> gate >> END


@graph
def l3_decider_157(llm_result: list):
    d = decider(llm_result=llm_result)
    START >> d >> END


@graph
def l4_verify_157(conversation: dict, result: dict = None):
    v = verify(conversation=conversation, result=result)
    START >> v >> END


@graph
def sentiment_157(conversation: dict, call_code: str = ""):
    l1 = l1_gates_157(conversation=conversation, call_code=call_code)
    l2 = l2_scanner_157(content=l1["content"])
    l3 = l3_decider_157(llm_result=l2["llm_result"])
    decided = pick_decided(l1=l1["result"], l2=l2["result"], l3=l3["result"])
    l4 = l4_verify_157(conversation=conversation, result=decided["result"])
    START >> l1 >> if_(is_decided(result=l1["result"]), decided).else_(l2)
    l2 >> if_(is_decided(result=l2["result"]), decided).else_(l3)
    l3 >> decided >> l4 >> END


# ─── sentiment_agent, with checks, ending early and the join ────────────


@check
def in_scope(call_code: str) -> Verdict:
    if call_code == "third":
        return Verdict(False, "third party", result=_stamp("scope", reason="third party"))
    return Verdict(True)


@check
def agent_speaks(agent_silent: bool) -> Verdict:
    if agent_silent:
        return Verdict(False, "agent silent", result=_stamp("agent_silent", category="im_lang"))
    return Verdict(True)


@check
def something_found(llm_result: list) -> Verdict:
    if not llm_result:
        return Verdict(False, "nothing", result=_stamp("scanner", reason="scanner found nothing"))
    return Verdict(True)


@graph
def l1_gates_v2(conversation: dict, call_code: str = ""):
    scope = in_scope(call_code=call_code)
    fmt = format_fn(conversation=conversation)
    quiet = agent_speaks(agent_silent=fmt["agent_silent"])
    fmt["content"] >> PARENT["content"]
    START >> scope >> fmt >> quiet >> END


@graph
def l2_scanner_v2(content: str):
    scan = scanner(content=content)
    found = something_found(llm_result=scan["llm_result"])
    scan["llm_result"] >> PARENT["llm_result"]
    START >> scan >> found >> END


@graph
def l3_decider_v2(llm_result: list):
    d = decider(llm_result=llm_result)
    d["result"] >> PARENT["result"]
    START >> d >> END


@graph
def l4_verify_v2(conversation: dict, result: dict = None):
    v = verify(conversation=conversation, result=result)
    v["result"] >> PARENT["result"]
    START >> v >> END


@graph
def sentiment_v2(conversation: dict, call_code: str = ""):
    l1 = l1_gates_v2(conversation=conversation, call_code=call_code)
    l2 = l2_scanner_v2(content=l1["content"])
    l3 = l3_decider_v2(llm_result=l2["llm_result"])
    after_l2 = if_(l2["decided"] == False, l3).build()  # noqa: E712
    after_l2.join("result", default=l2["result"])
    after_l1 = if_(l1["decided"] == False, l2).build()  # noqa: E712
    l4 = l4_verify_v2(
        conversation=conversation, result=after_l1.join("result", default=l1["result"])
    )
    l4["result"] >> PARENT["result"]
    START >> l1 >> after_l1
    l2 >> after_l2
    l4 >> END


SENTIMENT_TABLE = [
    # (call_code, text, silent): the path it takes
    ("third", "you idiot", False),  # l1: scope
    ("own", "", True),  # l1: agent silent
    ("own", "hello, thanks", False),  # l2: scanner found nothing
    ("own", "you idiot", False),  # l3: violation, l4 keeps it
    ("own", "you idiot, said polite", False),  # l3: violation, l4 turns it over
    ("own", "a bit rude", False),  # l3: no violation
]


@pytest.mark.parametrize("call_code,text,silent", SENTIMENT_TABLE)
async def test_sentiment_agent_rewritten_gives_the_same_verdict(call_code, text, silent):
    conversation = {"text": text, "silent": silent}
    MODEL_CALLS.clear()
    old = await _run(sentiment_157, conversation=conversation, call_code=call_code)
    old_calls = list(MODEL_CALLS)
    MODEL_CALLS.clear()
    new = await _run(sentiment_v2, conversation=conversation, call_code=call_code)
    assert new["result"] == old["result"]
    assert old["result"]["_trace_meta"]["exit"]  # every path ends stamped
    # the same models ran: an early end skips what the 1.57 routing skipped
    assert MODEL_CALLS == old_calls


# ─── the call bot's is_audio route ──────────────────────────────────────


@op
def stt(audio: str) -> dict:
    """Stand-in for ``stt_graph``: text and the denoiser's verdict."""
    MODEL_CALLS.append("stt")
    if audio == "noise":
        return {"heard": {"text": "hmm", "is_speech": False, "speech_prob": 0.1}}
    if audio == "empty":
        return {"heard": {"text": "", "is_speech": True, "speech_prob": 0.9}}
    return {"heard": {"text": audio, "is_speech": True, "speech_prob": 0.97}}


@op
def skip_transcript(kind: str) -> dict:
    return {"kind": kind}


@op
def pick_transcript(
    kind: str, cmc_start_time: int = 0, turn_id: int = 0, heard: dict = None
) -> dict:
    """Copied from the call bot, minus its logging."""
    if kind == "silence":
        return {"text": "[Silent]", "cmc_start_time": 0, "turn_id": 0}
    if kind == "greeting":
        return {"text": "", "cmc_start_time": 0, "turn_id": 0}
    heard = heard or {}
    text = heard.get("text") or ""
    is_speech = heard.get("is_speech", True)
    if text and not is_speech:
        return {"text": "", "cmc_start_time": cmc_start_time, "turn_id": turn_id}
    return {"text": text, "cmc_start_time": cmc_start_time, "turn_id": turn_id}


@graph
def listen_157(kind: str, audio: str = "", cmc_start_time: int = 0, turn_id: int = 0):
    transcribe = stt(audio=audio)
    no_transcript = skip_transcript(kind=kind)
    transcript = pick_transcript(
        kind=kind, cmc_start_time=cmc_start_time, turn_id=turn_id, heard=transcribe["heard"]
    )
    is_audio = if_(PARENT["kind"] == "audio", transcribe).else_(no_transcript)
    START >> is_audio
    is_audio >> transcribe >> transcript
    is_audio >> no_transcript >> transcript
    transcript >> END


@graph
def listen_v2(kind: str, audio: str = "", cmc_start_time: int = 0, turn_id: int = 0):
    transcribe = stt(audio=audio)
    is_audio = if_(PARENT["kind"] == "audio", transcribe).build()
    transcript = pick_transcript(
        kind=kind,
        cmc_start_time=cmc_start_time,
        turn_id=turn_id,
        heard=is_audio.join("heard", default=None),
    )
    START >> is_audio
    transcript >> END


LISTEN_TABLE = [
    # (kind, audio): the path it takes
    ("silence", ""),  # no STT, "[Silent]"
    ("greeting", ""),  # no STT, empty text
    ("audio", "xin chao"),  # STT, speech kept
    ("audio", "noise"),  # STT, text dropped by the denoiser
    ("audio", "empty"),  # STT, nothing heard
]


@pytest.mark.parametrize("kind,audio", LISTEN_TABLE)
async def test_is_audio_route_rewritten_gives_the_same_transcript(kind, audio):
    inputs = {"kind": kind, "audio": audio, "cmc_start_time": 1200, "turn_id": 7}
    MODEL_CALLS.clear()
    old = await _run(listen_157, **inputs)
    old_calls = list(MODEL_CALLS)
    MODEL_CALLS.clear()
    new = await _run(listen_v2, **inputs)
    keys = ("text", "cmc_start_time", "turn_id")
    assert {k: new[k] for k in keys} == {k: old[k] for k in keys}
    assert MODEL_CALLS == old_calls == (["stt"] if kind == "audio" else [])
