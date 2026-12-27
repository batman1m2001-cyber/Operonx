"""The closed set of block kinds (operonx 2, ``docs/V2_BLOCKS_PLAN.md`` §1).

A node of a graph is exactly one kind: the role it plays. This module is the
one table of them: for each kind its tier, verbs, resource category (the 1.57
one and the v2 one), the kinds it is built on, a one-line description, and
the op classes that are of it, as dotted names (strings, so the core does not
import ``operonx-agents``).

An op class says its own kind too (``BaseOp.kind_default``; a ``FuncOp`` sets
``kind`` per instance from its door). The tests check that the two agree.
``operonx blocks --json`` prints this table with each class's ports.

The ``OpType`` literal and each op's ``type`` stay as they are in 1.x. A
resource category is the name of its kind (``embed``). ``category_1x`` records the 1.57
names, which operonx 2 does not read: ``operonx migrate`` rewrites them.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

__all__ = [
    "KINDS",
    "REMOVED_OP_TYPES",
    "TIERS",
    "Kind",
    "KindClass",
    "door_of",
    "get_kind",
    "resolve_class",
]

#: ``primitive``: touches the world through one resource. ``composite``: has a
#: meaning of its own and is built on other kinds. ``plain``: names no resource.
TIERS = ("primitive", "composite", "plain")

#: ``OpType`` entries that no class has: not in the registry.
REMOVED_OP_TYPES = ("data", "lambda", "prompt", "doc-processor", "default", "tool-executor", "mcp")


@dataclass(frozen=True)
class KindClass:
    """An op class of a kind. ``verbs`` is ``None`` when it covers all the kind's;
    ``category`` is ``None`` when its resource is of the kind's category. A class on a
    category of its own may have a verb the kind has not (``runs:<job>``'s ``runs``, a
    store read). A ``hidden``
    class is a part of another block that the library adds (a branch's join, a check's
    end): it has the kind, a user never writes it, and ``operonx blocks`` and
    ``operonx know`` leave it out."""

    name: str
    verbs: Optional[Tuple[str, ...]] = None
    category: Optional[str] = None
    hidden: bool = False


@dataclass(frozen=True)
class Kind:
    """One kind of block."""

    name: str
    tier: str
    verbs: Tuple[str, ...]
    description: str
    #: The v2 resource category (``None`` for a plain kind).
    resource_category: Optional[str] = None
    #: The 1.57 categories it reads today (``embedding`` for ``embed``).
    category_1x: Tuple[str, ...] = ()
    built_on: Tuple[str, ...] = ()
    classes: Tuple[KindClass, ...] = ()

    @property
    def status(self) -> str:
        """``built`` when some class is of this kind, else ``planned``."""
        return "built" if self.classes else "planned"

    def class_verbs(self, cls: KindClass) -> Tuple[str, ...]:
        return self.verbs if cls.verbs is None else cls.verbs


_CORE = "operonx.core.ops"
_PROV = "operonx.providers.ops"
_AGENTS = "operonx_agents"
_FUNC = f"{_CORE}.transform.func_op.FuncOp"

KINDS: Tuple[Kind, ...] = (
    # Doors
    Kind(
        "trigger",
        "plain",
        ("http", "websocket", "webhook", "schedule", "queue"),
        "What starts a run and hands it its input, or gives a running graph its items.",
        classes=(KindClass(_FUNC, ("http", "websocket", "webhook", "schedule")),),
    ),
    Kind(
        "reply",
        "plain",
        ("whole", "stream"),
        "The answer to whoever started the run.",
        classes=(
            KindClass(_FUNC),
            KindClass(f"{_CORE}.flow.emit_op.EmitOp", ("stream",)),
        ),
    ),
    Kind(
        "notify",
        "composite",
        ("send",),
        "Tells a person or a system outside, one way; the graph does not use the answer.",
        resource_category="notify",
        built_on=("http", "queue"),
        classes=(KindClass(f"{_PROV}.notify.NotifyOp"),),
    ),
    # Models
    Kind(
        "llm",
        "primitive",
        ("complete", "stream"),
        "Text in, text or parsed fields out.",
        resource_category="llm",
        category_1x=("llm",),
        classes=(
            KindClass(f"{_PROV}.llm.LLMOp"),
            KindClass(f"{_AGENTS}.step.LLMStepOp", ("complete",)),
        ),
    ),
    Kind(
        "embed",
        "primitive",
        ("embed",),
        "Texts to vectors.",
        resource_category="embed",
        category_1x=("embedding",),
        classes=(KindClass(f"{_PROV}.embedding.EmbeddingOp"),),
    ),
    Kind(
        "rerank",
        "primitive",
        ("rerank",),
        "Orders documents by how well they answer a query.",
        resource_category="rerank",
        category_1x=("reranking",),
        classes=(KindClass(f"{_PROV}.rerank.RerankOp"),),
    ),
    Kind(
        "decide",
        "primitive",
        ("decide", "classify"),
        "A trained model that classifies or scores; no free text out.",
        resource_category="decide",
        category_1x=("decision",),
        classes=(KindClass(f"{_PROV}.decision.DecisionOp"),),
    ),
    Kind(
        "speech",
        "primitive",
        ("stt", "tts", "vad"),
        "Audio to text, text to audio, and finding speech in audio.",
        resource_category="speech",
        classes=(KindClass(f"{_PROV}.speech.SpeechOp"),),
    ),
    Kind(
        "ocr",
        "primitive",
        ("read",),
        "An image or a page to text.",
        resource_category="ocr",
        classes=(KindClass(f"{_PROV}.ocr.OcrOp"),),
    ),
    Kind(
        "agent",
        "composite",
        ("run",),
        "A model that picks its own steps among a closed list of tools.",
        resource_category="agent",
        built_on=("llm", "memory"),
        classes=(
            KindClass(f"{_AGENTS}.compose.AgentOp"),
            KindClass(f"{_AGENTS}.serve.AgentDoorOp"),
        ),
    ),
    # Retrieval
    Kind(
        "search",
        "primitive",
        ("search", "upsert", "delete"),
        "Finds by likeness in a vector index, and writes to it.",
        resource_category="vector",
        category_1x=("vector_store",),
        classes=(
            KindClass(f"{_PROV}.vector_search.VectorSearchOp", ("search",)),
            KindClass(f"{_PROV}.vector_write.VectorUpsertOp", ("upsert",)),
            KindClass(f"{_PROV}.vector_write.VectorDeleteOp", ("delete",)),
        ),
    ),
    Kind(
        "fetch",
        "primitive",
        ("fetch",),
        "Documents kept for retrieval, by their ids.",
        resource_category="doc",
        category_1x=("doc_store",),
        classes=(KindClass(f"{_PROV}.doc_fetch.DocFetchOp"),),
    ),
    # Data
    Kind(
        "store",
        "primitive",
        ("read", "write"),
        "The project's own records, read and written by named operations.",
        resource_category="store",
        classes=(
            KindClass(f"{_PROV}.store.StoreOp"),
            # a job's record, `runs:<job>`: the read side only (V2_SYSTEM_PLAN §6 row 5), one
            # run (`read`) or the job's runs (`runs`); the project gives each of its jobs that
            # resource, its record folder
            KindClass("operonx.app.jobs.runs.RunsOp", verbs=("read", "runs"), category="runs"),
        ),
    ),
    Kind(
        "cache",
        "primitive",
        ("get", "set", "drop"),
        "A value that may be lost and has a time to live.",
        resource_category="cache",
        classes=(KindClass(f"{_PROV}.cache.CacheOp"),),
    ),
    Kind(
        "blob",
        "primitive",
        ("put", "get", "list", "drop"),
        "Bytes: a file, a recording, an export.",
        resource_category="blob",
        classes=(
            KindClass(f"{_PROV}.blob.BlobOp"),
            # the files a job run keeps beside its record, `runs:<job>` (V2_SYSTEM_PLAN §13.2 E)
            KindClass(
                "operonx.app.jobs.runs.RunsOp", verbs=("put", "get", "list"), category="runs"
            ),
        ),
    ),
    Kind(
        "queue",
        "primitive",
        ("publish", "consume"),
        "Hands work to another graph, or takes a message inside a run.",
        resource_category="queue",
        classes=(KindClass(f"{_PROV}.queue.QueueOp"),),
    ),
    Kind(
        "memory",
        "composite",
        ("recall", "keep", "forget"),
        "What an agent keeps between runs.",
        # a store the library writes (`Memory(..., resource="store:<name>")`, V2_SYSTEM_PLAN §17):
        # its resource is the store's, so it names no `on:`
        resource_category="store",
        built_on=("store",),
        classes=(KindClass(f"{_AGENTS}.memory.op.MemoryOp"),),
    ),
    Kind(
        "session",
        "composite",
        ("get", "set"),
        "State shared by the blocks of one run and gone when it ends.",
        resource_category="session",
        built_on=("cache",),
        classes=(KindClass("operonx.sessions.SessionOp"),),
    ),
    # Outside
    Kind(
        "http",
        "primitive",
        ("call",),
        "Calls an API the project does not own, and uses the answer.",
        resource_category="http",
        classes=(KindClass(f"{_PROV}.http.HttpOp"),),
    ),
    Kind(
        "tool",
        "primitive",
        ("call",),
        "A tool served by something outside: an MCP server.",
        resource_category="tool",
    ),
    # Control
    Kind(
        "branch",
        "plain",
        ("route",),
        "Chooses the path.",
        classes=(
            KindClass(f"{_CORE}.flow.branch_op.BranchOp"),
            # the join of a branch (`BranchOp.join`), part of it on the picture
            KindClass(f"{_CORE}.flow.branch_op._BranchJoin", hidden=True),
            # `reply.stop` / `.hold` / `.resume` of a lane: made by the lane, never by hand
            KindClass(f"{_CORE}.flow.lane_op.LaneOp", hidden=True),
        ),
    ),
    Kind(
        "map",
        "plain",
        ("each",),
        "One graph or block per item of a list.",
        classes=(KindClass(f"{_CORE}.flow.map_op.MapOp"),),
    ),
    Kind(
        "graph",
        "plain",
        ("run",),
        "A graph of blocks, run as one node.",
        classes=(KindClass(f"{_CORE}.graph.graph_op.GraphOp"),),
    ),
    Kind(
        "human",
        "plain",
        ("ask", "approve"),
        "Waits for a person's answer.",
        classes=(KindClass(f"{_CORE}.flow.interrupt_op.InterruptOp"),),
    ),
    # Guard
    Kind(
        "check",
        "plain",
        (),
        "A rule on the data: yes or no, and why.",
        classes=(
            KindClass(_FUNC),
            # where a check declared `-> Verdict` ends its graph
            KindClass(f"{_CORE}.transform.check._GraphEnd", hidden=True),
        ),
    ),
    Kind(
        "guardrail",
        "composite",
        (),
        "A safety rule on text, in or out.",
        resource_category="guard",
        built_on=("check", "decide", "llm"),
        classes=(KindClass(f"{_PROV}.guardrail.GuardrailOp"),),
    ),
    Kind(
        "auth",
        "composite",
        (),
        "Who may call, and the token to call out with.",
        resource_category="auth",
        category_1x=("keycloak", "oauth2"),
        built_on=("http",),
    ),
    # Pure
    Kind(
        "transform",
        "plain",
        (),
        "Plain code between blocks: shapes data, computes, formats.",
        classes=(KindClass(_FUNC),),
    ),
)

_BY_NAME: Dict[str, Kind] = {k.name: k for k in KINDS}


#: The door each 1.x ``door=`` value is (``@op(door="ingress")`` is a ``trigger``).
_DOORS = {"ingress": "trigger", "egress": "reply"}


def door_of(op: object) -> Optional[str]:
    """The door ``op`` is on its caller's connection: ``"trigger"``, ``"reply"`` or None.

    The one place a door is found (``V2_SYSTEM_PLAN.md`` §6 row 3): the library's
    ``ingress`` / ``egress``, an op written ``@trigger`` / ``@reply``, and the 1.x
    ``@op(door=...)``. An ``EmitOp`` is of kind ``reply`` but is not a door here: what it
    sends goes to whoever follows the run, not to the caller.
    """
    return _DOORS.get(getattr(op, "door", None))


def get_kind(name: str) -> Kind:
    """The kind called ``name``; ``KeyError`` for a name that is not one."""
    return _BY_NAME[name]


def resolve_class(dotted: str) -> Optional[type]:
    """The class a dotted name names; ``None`` when its package is not installed."""
    module, _, name = dotted.rpartition(".")
    try:
        mod = importlib.import_module(module)
    except ModuleNotFoundError as exc:
        if exc.name and module.startswith(exc.name):
            return None  # the package itself is missing, not something it imports
        raise
    return getattr(mod, name)
