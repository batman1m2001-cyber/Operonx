"""A real use of a board: the call bot's clock and gate.

The call bot (educa-reminder-agent, ``src/call/ops.py``) decides, for each transcript, whether
to run the workflow and whether to cut the bot's speech. Its ``decide_interrupt`` is handed two
mutable objects, ``CallClock`` and ``ChainGate`` (``src/call/_live.py``), that other ops write
while it runs. Here it becomes one block that takes the board, ``claim_turn``: it holds a short fragment,
reads the gate again, merges the text, and writes clock and gate on the run's board.

The 1.57 code is copied (logging dropped, the clock cut to the fields the decision reads) and
runs beside the rewrite on a table of cases; both give the same decisions and leave clock and
gate the same. The hold is 50 ms here, 700 ms in the bot.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict

import pytest

from operonx import END, PARENT, START, ExecOp, board, graph, op

pytestmark = pytest.mark.unit

# ─── the 1.57 code, copied ─────────────────────────────────────────────


class Phase(Enum):
    IDLE = "idle"
    PROCESSING = "processing"
    SPEAKING = "speaking"
    GREETING = "greeting"


ECHO_GUARD_MS = 300
SHORT_UTTERANCE_HOLD_MS = 50  # 700 in the bot
SHORT_UTTERANCE_MAX_CHARS = 6
MAX_PENDING_CHARS = 500
MAX_PENDING_SEGMENTS = 5
BACKCHANNEL_WORDS = {"ừ", "ừm", "ùm", "ờ", "à", "uh", "uhm"}
BACKCHANNEL_MAX_WORDS = 2
_MEANINGFUL_SINGLETONS = {
    "có", "không", "ok", "vâng", "dạ", "phải", "đúng", "rồi",
    "được", "sai", "nhầm", "alo", "à", "ừ", "ừm", "ờ",
    "hết", "vẫn",
}  # fmt: skip


@dataclass
class AgentState:
    current_state: str = ""
    should_hangup: bool = False
    should_transfer: bool = False

    @property
    def is_final(self) -> bool:
        return self.should_hangup or self.should_transfer


@dataclass
class CallClock:
    phase: Phase = Phase.IDLE
    should_interrupt: bool = False
    speaking_ended_ms: int = 0

    def on_processing(self) -> None:
        if self.phase == Phase.SPEAKING:
            self.should_interrupt = True
        self.phase = Phase.PROCESSING


@dataclass
class ChainGate:
    latest_chain_id: int = 0
    pending_transcript: str = ""
    pending_segments: int = 0
    tts_committed: bool = False

    def claim_chain(self) -> int:
        self.latest_chain_id += 1
        return self.latest_chain_id

    def attach_transcript(self, chain_id: int, text: str) -> str:
        if chain_id != self.latest_chain_id:
            return ""
        text = text.strip() if text else ""
        merged = f"{self.pending_transcript} {text}".strip() if self.pending_transcript else text
        force_commit = (
            len(merged) > MAX_PENDING_CHARS or self.pending_segments + 1 > MAX_PENDING_SEGMENTS
        )
        if self.tts_committed or force_commit:
            self.pending_transcript = text
            self.pending_segments = 1
            self.tts_committed = False
        else:
            self.pending_transcript = merged
            self.pending_segments += 1
        return self.pending_transcript


def is_backchannel(text: str) -> bool:
    if not text:
        return False
    cleaned = text.strip().lower()
    if not cleaned:
        return False
    words = cleaned.split()
    if len(words) > BACKCHANNEL_MAX_WORDS:
        return False
    if cleaned in BACKCHANNEL_WORDS:
        return True
    return all(w in BACKCHANNEL_WORDS for w in words)


def _is_short_uncertain(text: str) -> bool:
    if not text:
        return False
    t = text.strip().lower()
    if not t or len(t) > SHORT_UTTERANCE_MAX_CHARS:
        return False
    return t not in _MEANINGFUL_SINGLETONS


def classify_speech(text, kind, cmc_start_time, agent_state, clock):
    if kind == "silence":
        return True, "silence_prompt"
    if not text or not text.strip():
        return False, "empty"
    if agent_state.is_final or agent_state.current_state in ("FINISH", "TRANSFER_HOTLINE"):
        return False, "is_final_latched"
    if clock.phase == Phase.GREETING:
        return False, "greeting_protected"
    if is_backchannel(text) and clock.phase in (Phase.SPEAKING, Phase.PROCESSING):
        return False, "backchannel"
    if clock.phase == Phase.IDLE and cmc_start_time > 0 and clock.speaking_ended_ms > 0:
        if cmc_start_time < clock.speaking_ended_ms + ECHO_GUARD_MS:
            return False, "echo_suppressed"
    if clock.phase in (Phase.PROCESSING, Phase.SPEAKING):
        clock.should_interrupt = True
        return True, "real_speech"
    return True, "real_speech"


def _utterance(text: str, cmc_start_time: int, chain_id: int) -> dict:
    return {"text": text, "cmc_start_time": cmc_start_time, "chain_id": chain_id}


async def decide_interrupt_157(
    transcript, kind="audio", cmc_start_time=0, turn_id=0, *, agent_state=None, clock, gate
) -> dict:
    agent_state = agent_state or AgentState()
    if kind == "audio" and _is_short_uncertain(transcript):
        initial_chain = gate.latest_chain_id
        await asyncio.sleep(SHORT_UTTERANCE_HOLD_MS / 1000.0)
        if gate.latest_chain_id > initial_chain:
            return {
                "decision": "coalesced_into_newer",
                "should_run_workflow": False,
                "forwarded_transcript": "",
                "chain_id": 0,
                "turn_id": turn_id,
                "utterance": _utterance(transcript, cmc_start_time, 0),
            }
    should_run, _reason = classify_speech(transcript, kind, cmc_start_time, agent_state, clock)
    forwarded = ""
    chain_id = 0
    if should_run:
        if kind == "audio":
            chain_id = gate.claim_chain()
            forwarded = gate.attach_transcript(chain_id, transcript)
            clock.on_processing()
        else:
            forwarded = transcript
            if kind != "silence":
                clock.on_processing()
    return {
        "decision": "real_speech" if should_run else "suppressed",
        "should_run_workflow": should_run,
        "forwarded_transcript": forwarded,
        "chain_id": chain_id,
        "turn_id": turn_id,
        "utterance": _utterance(transcript, cmc_start_time, chain_id),
    }


# ─── operonx 2: one board, one block ────────────────────────────


@board
class CallBoard:
    """One phone call: who speaks, and which chain is latest."""

    clock: CallClock
    gate: ChainGate


@op
async def claim_turn(
    call: CallBoard,
    transcript: str,
    kind: str = "audio",
    cmc_start_time: int = 0,
    turn_id: int = 0,
    agent_state: AgentState = None,
) -> dict:
    """Decide a transcript: hold a short fragment, read the gate again, merge, claim a chain."""
    decided = await decide_interrupt_157(
        transcript, kind, cmc_start_time, turn_id,
        agent_state=agent_state, clock=call.clock, gate=call.gate,
    )  # fmt: skip
    return {"value": decided}


@op
def set_scene(call: CallBoard, scene: dict = None) -> dict:
    """Where the call is when the transcript arrives (a stand-in for the bot's other ops)."""
    _set(call.clock, call.gate, scene or {})
    return {"done": True}


@op
def snapshot(call: CallBoard) -> dict:
    return {"value": _snap(call.clock, call.gate)}


def _set(clock: CallClock, gate: ChainGate, scene: Dict[str, Any]) -> None:
    clock.phase = Phase(scene.get("phase", "idle"))
    clock.speaking_ended_ms = scene.get("ended", 0)
    gate.pending_transcript = scene.get("pending", "")
    gate.pending_segments = scene.get("segments", 0)
    gate.tts_committed = scene.get("committed", False)


def _snap(clock: CallClock, gate: ChainGate) -> dict:
    return {
        "phase": clock.phase.value,
        "should_interrupt": clock.should_interrupt,
        "chain": gate.latest_chain_id,
        "pending": gate.pending_transcript,
        "segments": gate.pending_segments,
    }


@graph
def one_turn(scene: dict, call: dict):
    seeded = set_scene(scene=scene)
    c = claim_turn(
        transcript=call["transcript"], kind=call["kind"], cmc_start_time=call["cmc"],
        agent_state=call["agent_state"],
    )  # fmt: skip
    n = snapshot()
    c["value"] >> PARENT["decided"]
    n["value"] >> PARENT["after"]
    START >> seeded >> c >> n >> END


@op
async def later(ms: int) -> dict:
    await asyncio.sleep(ms / 1000)
    return {"done": True}


@graph
def two_segments(first: str, second: str):
    """VAD split one sentence; the second segment lands while the first is held."""
    a = claim_turn(transcript=first)
    w = later(ms=10)
    b = claim_turn(transcript=second)
    n = snapshot()
    a["value"] >> PARENT["first"]
    b["value"] >> PARENT["second"]
    n["value"] >> PARENT["after"]
    START >> a
    START >> w >> b
    [a, b] >> n >> END


async def _run(g, **inputs):
    return await ExecOp(g, params={k: None for k in inputs}).invoke(inputs)


async def _original(scene, call):
    clock, gate = CallClock(), ChainGate()
    _set(clock, gate, scene)
    decided = await decide_interrupt_157(
        call["transcript"], call["kind"], call["cmc"],
        agent_state=call["agent_state"], clock=clock, gate=gate,
    )  # fmt: skip
    return decided, _snap(clock, gate)


def _call(transcript, kind="audio", cmc=0, agent_state=None):
    return {"transcript": transcript, "kind": kind, "cmc": cmc, "agent_state": agent_state}


CASES = [
    # (scene, call, decision, forwarded)
    ({}, _call("cho mình hỏi học phí"), "real_speech", "cho mình hỏi học phí"),
    ({"phase": "speaking"}, _call("ừ"), "suppressed", ""),  # backchannel while the bot speaks
    ({}, _call("ừ"), "real_speech", "ừ"),  # a bare "ừ" answers a question when idle
    ({"phase": "greeting"}, _call("alo"), "suppressed", ""),
    ({"ended": 10_000}, _call("có", cmc=10_100), "suppressed", ""),  # echo of the bot
    ({"phase": "speaking"}, _call("không phải đâu em"), "real_speech", "không phải đâu em"),
    ({}, _call("thế nhá", agent_state=AgentState(should_hangup=True)), "suppressed", ""),
    ({}, _call("[Silent]", kind="silence"), "real_speech", "[Silent]"),
    ({}, _call(""), "suppressed", ""),
    ({}, _call("là"), "real_speech", "là"),  # held, nothing newer came
    ({"pending": "mức lương", "segments": 1}, _call("bao nhiêu"), "real_speech",
     "mức lương bao nhiêu"),
    ({"pending": "mức lương", "segments": 1, "committed": True}, _call("bao nhiêu"),
     "real_speech", "bao nhiêu"),
]  # fmt: skip


@pytest.mark.parametrize("scene,call,decision,forwarded", CASES)
async def test_claim_turn_decides_as_decide_interrupt_did(scene, call, decision, forwarded):
    out = await _run(one_turn, scene=scene, call=call)
    decided, after = await _original(scene, call)
    assert (out["decided"], out["after"]) == (decided, after)
    assert (decided["decision"], decided["forwarded_transcript"]) == (decision, forwarded)


async def test_a_held_fragment_is_coalesced_into_the_segment_after_it():
    first, second = "là", "mức lương bên mình bao nhiêu vậy em"
    out = await _run(two_segments, first=first, second=second)

    clock, gate = CallClock(), ChainGate()

    async def later_second():
        await asyncio.sleep(0.01)
        return await decide_interrupt_157(second, clock=clock, gate=gate)

    a, b = await asyncio.gather(decide_interrupt_157(first, clock=clock, gate=gate), later_second())
    assert (out["first"], out["second"], out["after"]) == (a, b, _snap(clock, gate))
    assert (a["decision"], b["chain_id"]) == ("coalesced_into_newer", 1)
