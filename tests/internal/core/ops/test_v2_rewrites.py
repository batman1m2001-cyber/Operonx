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
* qc-snatcher's ``card_number`` and ``hangup`` cases (``src/cases/card_number/
  graph.py``, ``src/cases/hangup/graph.py``), as ``V2_SYSTEM_PLAN.md`` §13.3
  targets them: a check that ends the graph with the exit's result, and the
  normal path giving ``result`` in the same graph (§13.2 C).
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


# ─── qc-snatcher's card_number and hangup: shared stand-ins ─────────────


def exit_result(reason: str = "", violation: bool = False) -> dict:
    """The body of qc-snatcher's ``exit_fn``: one plain function, so every exit is the same."""
    return {"violation": violation, "category": None, "reason": reason, "evidence": None}


@op
def case_exit(reason: str = "", violation: bool = False) -> dict:
    """qc-snatcher's ``exit_fn``."""
    return {"result": exit_result(reason, violation)}


@op
def case_format(conversation: dict) -> dict:
    return {"content": " | ".join(conversation.get("agent", []) + conversation.get("customer", []))}


@op
def expand_evidence(llm_result: dict = None, conversation: dict = None) -> dict:
    """Stand-in for ``expand_evidence_fn``: the cited agent turns, written out."""
    result = dict(llm_result or {})
    turns = conversation.get("agent", [])
    result["evidence"] = " / ".join(turns[i] for i in result.get("idxs", []) if i < len(turns))
    return {"result": result}


def _digits(text: str) -> int:
    return sum(ch.isdigit() for ch in text)


def _card_read(conversation: dict) -> bool:
    """``is_suspicious``, cut to its first rule: a dense digit run beside a card keyword."""
    return any(_digits(t) >= 12 and "card" in t for t in conversation.get("agent", []))


@op
def card_verify(content: str) -> dict:
    """Stand-in for the card_number model: says the agent read the card in turn 0."""
    MODEL_CALLS.append("card_verify")
    return {"result": {"violation": "card" in content, "idxs": [0], "reason": "read it out"}}


@op
def gate_digit_count(llm_result: dict = None, conversation: dict = None) -> dict:
    """``gate_digit_count``, cut: a violation needs 16 digits in the cited turns."""
    result = dict(llm_result or {})
    if result.get("violation"):
        turns = conversation.get("agent", [])
        cited = " ".join(turns[i] for i in result.get("idxs", []) if i < len(turns))
        if _digits(cited) < 16:
            result["violation"] = False
            result["reason"] = f"Gate override: {_digits(cited)} digits"
    return {"result": result}


# ─── card_number, the 1.57 way ──────────────────────────────────────────


@op
def is_suspicious(conversation: dict) -> bool:
    return _card_read(conversation)


@graph
def card_number_157(conversation: dict):
    suspicious = is_suspicious(conversation=conversation)
    exit_verify = case_exit(reason="no card read suspected")
    fmt = case_format(conversation=conversation)
    verify = card_verify(content=fmt["content"])
    gated = gate_digit_count(llm_result=verify["result"], conversation=conversation)
    mapping_result = expand_evidence(llm_result=gated["result"], conversation=conversation)
    START >> suspicious >> if_(suspicious, fmt).else_(exit_verify)
    fmt >> verify >> gated >> mapping_result >> END
    exit_verify >> END


# ─── card_number, with the check that ends it ───────────────────────────


@check
def card_read_suspected(conversation: dict) -> Verdict:
    if not _card_read(conversation):
        return Verdict(False, "no card read", result=exit_result("no card read suspected"))
    return Verdict(True)


@graph
def card_number_v2(conversation: dict):
    suspected = card_read_suspected(conversation=conversation)
    fmt = case_format(conversation=conversation)
    verify = card_verify(content=fmt["content"])
    gated = gate_digit_count(llm_result=verify["result"], conversation=conversation)
    mapping_result = expand_evidence(llm_result=gated["result"], conversation=conversation)
    START >> suspected >> fmt >> verify >> gated >> mapping_result >> END


CARD_TABLE = [
    # agent turns: the path each takes
    ["hello, how are you"],  # not suspected: the exit
    ["your card is 1234 5678 9012 3456"],  # suspected, 16 digits: a violation
    ["card 1234 5678 9012", "thanks"],  # suspected, 12 digits: the gate overrides
]


@pytest.mark.parametrize("agent", CARD_TABLE)
async def test_card_number_rewritten_gives_the_same_row(agent):
    conversation = {"agent": agent, "customer": ["ok"]}
    MODEL_CALLS.clear()
    old = await _run(card_number_157, conversation=conversation)
    old_calls = list(MODEL_CALLS)
    MODEL_CALLS.clear()
    new = await _run(card_number_v2, conversation=conversation)
    assert new["result"] == old["result"]
    assert new["decided"] is (not old_calls)  # ended by the check exactly when no model ran
    assert MODEL_CALLS == old_calls
    built = card_number_v2(conversation=PARENT["conversation"])
    built.build()
    assert len([n for n in built._ops if not n.endswith("__end")]) == 5  # 6 with if_ before


# ─── hangup: stand-ins of its models and flags ──────────────────────────


@op
def bot_detector(content: str) -> dict:
    MODEL_CALLS.append("bot_detector")
    is_bot = "assistant" in content
    return {"is_bot": is_bot, "reason": "a bot answered" if is_bot else "a person"}


@op
def implicit_silent(content: str) -> dict:
    MODEL_CALLS.append("implicit_silent")
    quiet = "..." in content
    return {"is_implicit_silent": quiet, "reason": "said nothing real" if quiet else "spoke"}


@op
def verify_silent(content: str) -> dict:
    MODEL_CALLS.append("verify_silent")
    return {"result": {"violation": "bye" not in content, "idxs": [0], "reason": "silent"}}


@op
def verify_intentional(content: str) -> dict:
    MODEL_CALLS.append("verify_intentional")
    return {"result": {"violation": "hang up" in content, "idxs": [0], "reason": "intentional"}}


@op
def gate_flags(conversation: dict) -> dict:
    """``gate_flags``: every silence and bot flag the routing reads."""
    agent = [t for t in conversation.get("agent", []) if t.strip()]
    customer = [t.strip() for t in conversation.get("customer", []) if t.strip()]
    agent_silent = not agent
    customer_silent = bool(conversation.get("customer")) and all(
        len(t.split()) <= 1 for t in conversation.get("customer", [])
    )
    customer_empty = not customer
    customer_bot_only = (not customer_empty) and all("voicemail" in t for t in customer)
    return {
        "agent_silent": agent_silent,
        "customer_silent": customer_silent,
        "customer_empty": customer_empty,
        "customer_bot_only": customer_bot_only,
        "mutual_silence": agent_silent and customer_empty,
        "agent_no_response": agent_silent and not customer_empty,
    }


# ─── hangup, the 1.57 way ───────────────────────────────────────────────


@graph
def detect_intentional_157(conversation: dict, content: str):
    bot = bot_detector(content=content)
    bot_exit = case_exit(reason=bot["reason"])
    silent_check = implicit_silent(content=content)
    silent_exit = case_exit(reason=silent_check["reason"])
    verify = verify_intentional(content=content)
    mapping = expand_evidence(llm_result=verify["result"], conversation=conversation)
    START >> bot >> if_(bot["is_bot"], bot_exit).else_(silent_check)
    silent_check >> if_(silent_check["is_implicit_silent"], silent_exit).else_(verify)
    verify >> mapping >> END
    [bot_exit, silent_exit] >> END


@graph
def detect_silent_157(conversation: dict, content: str):
    bot = bot_detector(content=content)
    bot_exit = case_exit(reason=bot["reason"])
    verify = verify_silent(content=content)
    mapping = expand_evidence(llm_result=verify["result"], conversation=conversation)
    START >> bot >> if_(bot["is_bot"], bot_exit).else_(verify)
    verify >> mapping >> END
    bot_exit >> END


@graph
def hangup_157(conversation: dict, call_code: str, closed_by: str):
    exit_code = case_exit(reason="not a hang-up call")
    fmt = case_format(conversation=conversation)
    flags = gate_flags(conversation=conversation)
    exit_silent = case_exit(reason="the agent hung up silent", violation=True)
    exit_customer = case_exit(reason="the customer hung up")
    exit_no_real = case_exit(reason="no real customer")
    silent = detect_silent_157(conversation=conversation, content=fmt["content"])
    intentional = detect_intentional_157(conversation=conversation, content=fmt["content"])
    START >> fmt >> if_(call_code == "Ngat_may", flags).else_(exit_code)
    flags >> (
        if_(flags["mutual_silence"], exit_no_real)
        .if_(flags["agent_no_response"], exit_silent)
        .if_(closed_by != "AGENT", exit_customer)
        .if_(flags["customer_empty"], silent)
        .if_(flags["customer_bot_only"], exit_no_real)
        .if_(flags["customer_silent"], silent)
        .else_(intentional)
    )
    [exit_silent, exit_customer, exit_no_real, silent, intentional, exit_code] >> END


# ─── hangup, with checks: the constant exits are one check's ────────────


@check
def not_bot(is_bot: bool, reason: str = "") -> Verdict:
    if is_bot:
        return Verdict(False, "a bot answered", result=exit_result(reason))
    return Verdict(True)


@check
def customer_answered(is_implicit_silent: bool, reason: str = "") -> Verdict:
    if is_implicit_silent:
        return Verdict(False, "implicitly silent", result=exit_result(reason))
    return Verdict(True)


@check
def hangup_in_scope(
    call_code: str,
    closed_by: str,
    mutual_silence: bool,
    agent_no_response: bool,
    customer_bot_only: bool,
) -> Verdict:
    """The order of the 1.57 switch; first match wins."""
    if call_code != "Ngat_may":
        return Verdict(False, "not a hang-up call", result=exit_result("not a hang-up call"))
    if mutual_silence:
        return Verdict(False, "no real customer", result=exit_result("no real customer"))
    if agent_no_response:
        said = exit_result("the agent hung up silent", violation=True)
        return Verdict(False, "agent silent", result=said)
    if closed_by != "AGENT":
        return Verdict(False, "customer hung up", result=exit_result("the customer hung up"))
    if customer_bot_only:  # never with an empty customer, which goes to `silent` first
        return Verdict(False, "no real customer", result=exit_result("no real customer"))
    return Verdict(True)


@graph
def detect_intentional_v2(conversation: dict, content: str):
    bot = bot_detector(content=content)
    person = not_bot(is_bot=bot["is_bot"], reason=bot["reason"])
    silent_check = implicit_silent(content=content)
    answered = customer_answered(
        is_implicit_silent=silent_check["is_implicit_silent"], reason=silent_check["reason"]
    )
    verify = verify_intentional(content=content)
    mapping = expand_evidence(llm_result=verify["result"], conversation=conversation)
    START >> bot >> person >> silent_check >> answered >> verify >> mapping >> END


@graph
def detect_silent_v2(conversation: dict, content: str):
    bot = bot_detector(content=content)
    person = not_bot(is_bot=bot["is_bot"], reason=bot["reason"])
    verify = verify_silent(content=content)
    mapping = expand_evidence(llm_result=verify["result"], conversation=conversation)
    START >> bot >> person >> verify >> mapping >> END


@graph
def hangup_v2(conversation: dict, call_code: str, closed_by: str):
    fmt = case_format(conversation=conversation)
    flags = gate_flags(conversation=conversation)
    scope = hangup_in_scope(
        call_code=call_code,
        closed_by=closed_by,
        mutual_silence=flags["mutual_silence"],
        agent_no_response=flags["agent_no_response"],
        customer_bot_only=flags["customer_bot_only"],
    )
    silent = detect_silent_v2(conversation=conversation, content=fmt["content"])
    intentional = detect_intentional_v2(conversation=conversation, content=fmt["content"])
    quiet = (flags["customer_empty"] == True) | (flags["customer_silent"] == True)  # noqa: E712
    route = if_(quiet, silent).else_(intentional)
    route.join("result") >> PARENT["result"]  # the normal path's result, beside the check's
    START >> fmt >> flags >> scope >> route


HANGUP_TABLE = [
    # (call_code, closed_by, agent, customer): the path it takes
    ("Other", "AGENT", ["hi"], ["hello there"]),  # not a hang-up call
    ("Ngat_may", "AGENT", [], []),  # both silent
    ("Ngat_may", "AGENT", [], ["hello there"]),  # the agent said nothing
    ("Ngat_may", "CUSTOMER", ["hi"], ["hello there"]),  # the customer hung up
    ("Ngat_may", "AGENT", ["hi, bye"], []),  # silent path, no violation
    ("Ngat_may", "AGENT", ["hi"], []),  # silent path, a violation
    ("Ngat_may", "AGENT", ["assistant?"], []),  # silent path, a bot
    ("Ngat_may", "AGENT", ["hi"], ["voicemail box", "voicemail again"]),  # only a bot
    ("Ngat_may", "AGENT", ["hi"], ["uh"]),  # the customer is silent: silent path
    ("Ngat_may", "AGENT", ["hi, I hang up"], ["hello there"]),  # intentional, a violation
    ("Ngat_may", "AGENT", ["hi"], ["hello there"]),  # intentional, none
    ("Ngat_may", "AGENT", ["hi"], ["hello ..."]),  # intentional, implicitly silent
    ("Ngat_may", "AGENT", ["hi"], ["an assistant here"]),  # intentional, a bot
]


@pytest.mark.parametrize("call_code,closed_by,agent,customer", HANGUP_TABLE)
async def test_hangup_rewritten_gives_the_same_row(call_code, closed_by, agent, customer):
    inputs = {
        "conversation": {"agent": agent, "customer": customer},
        "call_code": call_code,
        "closed_by": closed_by,
    }
    MODEL_CALLS.clear()
    old = await _run(hangup_157, **inputs)
    old_calls = list(MODEL_CALLS)
    MODEL_CALLS.clear()
    new = await _run(hangup_v2, **inputs)
    assert new["result"] == old["result"]
    assert MODEL_CALLS == old_calls


def test_every_hangup_path_is_taken():
    rows = {(c, b, tuple(a), tuple(u)) for c, b, a, u in HANGUP_TABLE}
    assert len(rows) == len(HANGUP_TABLE)
